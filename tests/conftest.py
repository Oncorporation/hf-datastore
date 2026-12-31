from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import Mock

import pytest
from huggingface_hub.utils import RepositoryNotFoundError

import hf_datastore
from hf_datastore import backend, config, write_queue

STORAGE_ENV = [
    "HF_TOKEN", "HF_API_TOKEN", "HF_REPO_ID", "HF_REPO_ID_PUBLIC", "HF_REPO_ID_WORDLISTS", "HF_BUCKET_ID",
    "HF_DATASET_WRITE_CACHE", "HF_DATASET_WRITE_CACHE_FLUSH_SECONDS", "HF_DATASET_WRITE_CACHE_MAX_FILES",
    "HF_DATASTORE_BUCKET_FALLBACK", "HF_DATASTORE_BUCKET_WRITE_FALLBACK", "SHORTENER_JSON_FILE", "UPLOAD_FILE_TYPES",
    "PERMALINK_VIEWER_URL", "HF_DATASTORE_ENV_FILE", "HF_DATASTORE_CONFIG", "HF_DATASTORE_MAX_WRITE_BYTES",
    "HF_DATASTORE_MCP_PRIVATE_REPO", "HF_DATASTORE_MCP_PUBLIC_REPO", "HF_DATASTORE_MCP_AUTH_TOKEN",
]


@pytest.fixture(autouse=True)
def clean_env(monkeypatch, tmp_path):
    for name in STORAGE_ENV:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HF_REPO_ID", "Surn/Storage")
    monkeypatch.setenv("HF_DATASTORE_ENV_FILE", str(tmp_path / "missing.env"))
    monkeypatch.chdir(tmp_path)
    config.configure(None)
    backend._reset_warning()
    backend.clear_resync_paths()
    write_queue.get_queue().reset()
    yield
    config.configure(None)
    write_queue.get_queue().reset()


def repo_not_found() -> RepositoryNotFoundError:
    response = Mock()
    response.status_code = 404
    response.headers = {}
    response.text = "missing"
    response.request = None
    return RepositoryNotFoundError("missing", response=response)


class FakeHub:
    """In-memory dataset: maps (repo_id, path) -> bytes."""

    def __init__(self) -> None:
        self.files: dict[tuple[str, str], bytes] = {}
        self.downloads: list[tuple[str, str]] = []
        self.uploads: list[tuple[str, str]] = []
        self.fail: Exception | None = None

    def put_json(self, repo, path, data):
        self.files[(repo, path)] = json.dumps(data).encode()

    def hf_hub_download(self, repo_id, filename, repo_type="dataset", token=None):
        from huggingface_hub.utils import EntryNotFoundError

        self.downloads.append((repo_id, filename))
        if self.fail:
            raise self.fail
        if (repo_id, filename) not in self.files:
            raise EntryNotFoundError("missing")
        import tempfile

        fd, p = tempfile.mkstemp()
        with open(fd, "wb") as f:
            f.write(self.files[(repo_id, filename)])
        return p


@pytest.fixture
def hub(monkeypatch):
    from hf_datastore import dataset

    fake = FakeHub()
    monkeypatch.setattr(dataset, "hf_hub_download", fake.hf_hub_download)
    return fake


class FakeBucketApi:
    """Fake HfApi with bucket methods and create_commit."""

    instances: list[FakeBucketApi] = []
    store: dict[str, bytes] = {}
    fail: Exception | None = None
    commits: list[dict] = []
    commit_fail: Exception | None = None

    def __init__(self, token=None):
        self.token = token
        FakeBucketApi.instances.append(self)

    def batch_bucket_files(self, bucket_id, *, add=None, delete=None, token=None):
        if FakeBucketApi.fail:
            raise FakeBucketApi.fail
        for src, path in add or []:
            data = src if isinstance(src, bytes) else Path(src).read_bytes()
            FakeBucketApi.store[path] = data
        for path in delete or []:
            FakeBucketApi.store.pop(path, None)

    def download_bucket_files(self, bucket_id, files, *, raise_on_missing_files=False, token=None):
        from huggingface_hub.utils import EntryNotFoundError

        if FakeBucketApi.fail:
            raise FakeBucketApi.fail
        for path, local in files:
            if path not in FakeBucketApi.store:
                if raise_on_missing_files:
                    raise EntryNotFoundError("missing")
                continue
            Path(local).parent.mkdir(parents=True, exist_ok=True)
            Path(local).write_bytes(FakeBucketApi.store[path])

    def list_bucket_tree(self, bucket_id, prefix=None, *, recursive=False, token=None):
        from huggingface_hub import BucketFile, BucketFolder

        if FakeBucketApi.fail:
            raise FakeBucketApi.fail
        base = (prefix or "").strip("/")
        base = base + "/" if base else ""
        seen_dirs = set()
        for path in sorted(FakeBucketApi.store):
            if not path.startswith(base):
                continue
            rest = path[len(base):]
            first, _, deeper = rest.partition("/")
            if deeper and not recursive:
                d = base + first
                if d not in seen_dirs:
                    seen_dirs.add(d)
                    yield BucketFolder(type="directory", path=d)
            elif deeper and recursive:
                d = base + first
                if d not in seen_dirs:
                    seen_dirs.add(d)
                    yield BucketFolder(type="directory", path=d)
                yield BucketFile(type="file", path=path, size=len(FakeBucketApi.store[path]), xetHash="x")
            else:
                yield BucketFile(type="file", path=path, size=len(FakeBucketApi.store[path]), xetHash="x")

    def create_commit(self, repo_id, repo_type, operations, commit_message):
        if FakeBucketApi.commit_fail:
            raise FakeBucketApi.commit_fail
        FakeBucketApi.commits.append({"repo_id": repo_id, "ops": [(o.path_in_repo, o.path_or_fileobj) for o in operations]})
        return Mock(oid="abc")


@pytest.fixture
def bucket_api(monkeypatch):
    from hf_datastore import bucket, sync

    FakeBucketApi.instances = []
    FakeBucketApi.store = {}
    FakeBucketApi.fail = None
    FakeBucketApi.commits = []
    FakeBucketApi.commit_fail = None
    monkeypatch.setattr(bucket, "HfApi", FakeBucketApi)
    monkeypatch.setattr(sync, "HfApi", FakeBucketApi)
    monkeypatch.setattr(write_queue, "HfApi", FakeBucketApi)
    return FakeBucketApi


__all__ = ["hf_datastore"]
