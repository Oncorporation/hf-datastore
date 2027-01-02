from __future__ import annotations

import json
import threading
from unittest.mock import Mock

import pytest
from huggingface_hub.utils import EntryNotFoundError

from hf_datastore import backend, bucket, config, dataset, write_queue
from hf_datastore.errors import RepoReadError

B = "Surn/wrdler-storage"
PATHS = [f"lb/{i}/settings.json" for i in range(5)]


class CountingBucketApi:
    """Fake HfApi recording download_bucket_files calls."""

    store: dict[str, bytes] = {}
    calls: list[list[str]] = []
    fail: Exception | None = None

    def __init__(self, token=None):
        pass

    def download_bucket_files(self, bucket_id, files, *, raise_on_missing_files=False, token=None):
        from pathlib import Path

        CountingBucketApi.calls.append([p for p, _ in files])
        if CountingBucketApi.fail:
            raise CountingBucketApi.fail
        missing = [p for p, _ in files if p not in CountingBucketApi.store]
        if missing and raise_on_missing_files:
            raise EntryNotFoundError("missing")
        for path, local in files:
            if path in CountingBucketApi.store:
                Path(local).parent.mkdir(parents=True, exist_ok=True)
                Path(local).write_bytes(CountingBucketApi.store[path])


@pytest.fixture
def cbucket(monkeypatch):
    CountingBucketApi.store = {p: json.dumps({"i": i}).encode() for i, p in enumerate(PATHS)}
    CountingBucketApi.calls = []
    CountingBucketApi.fail = None
    monkeypatch.setattr(bucket, "HfApi", CountingBucketApi)
    return CountingBucketApi


def _bucket_not_found():
    response = Mock()
    response.status_code = 404
    response.headers = {}
    response.text = "missing"
    response.request = None
    return bucket.BucketNotFoundError("missing", response=response)


# --- bucket ---------------------------------------------------------------
def test_bucket_many_one_download_call(cbucket):
    out = bucket.get_json_many_from_bucket(B, PATHS)
    assert out == {p: {"i": i} for i, p in enumerate(PATHS)}
    assert list(out) == PATHS
    assert cbucket.calls == [PATHS]


def test_bucket_many_missing_file_is_empty_list(cbucket):
    out = bucket.get_json_many_from_bucket(B, [PATHS[0], "lb/none/settings.json"])
    assert out == {PATHS[0]: {"i": 0}, "lb/none/settings.json": []}
    assert len(cbucket.calls) == 1


def test_bucket_many_duplicates_and_empty(cbucket):
    assert bucket.get_json_many_from_bucket(B, []) == {}
    assert cbucket.calls == []
    assert bucket.get_json_many_from_bucket(B, [PATHS[1], PATHS[1]]) == {PATHS[1]: {"i": 1}}
    assert cbucket.calls == [[PATHS[1]]]


def test_bucket_many_missing_bucket_raises(cbucket):
    cbucket.fail = _bucket_not_found()
    with pytest.raises(RepoReadError):
        bucket.get_json_many_from_bucket(B, PATHS)


def test_bucket_many_invalid_json_raises(cbucket):
    cbucket.store[PATHS[2]] = b"{bad"
    with pytest.raises(RepoReadError):
        bucket.get_json_many_from_bucket(B, PATHS)


def test_bucket_many_kill_switch_reads_singly(monkeypatch, cbucket):
    monkeypatch.setenv("HF_DATASTORE_BATCH_READS", "false")
    out = bucket.get_json_many_from_bucket(B, PATHS[:3])
    assert out == {p: {"i": i} for i, p in enumerate(PATHS[:3])}
    assert cbucket.calls == [[p] for p in PATHS[:3]]


# --- backend: bucket route ------------------------------------------------
def test_backend_bucket_route_batches(monkeypatch, cbucket, hub):
    monkeypatch.setenv("HF_BUCKET_ID", B)
    out = backend._get_json_many_from_repo("Surn/Storage", PATHS)
    assert out == {p: {"i": i} for i, p in enumerate(PATHS)}
    assert cbucket.calls == [PATHS]
    assert hub.downloads == []


def test_backend_bucket_not_found_falls_back_to_dataset(monkeypatch, cbucket, hub):
    monkeypatch.setenv("HF_BUCKET_ID", "Surn/no-such-bucket")
    cbucket.fail = _bucket_not_found()
    for i, p in enumerate(PATHS):
        hub.put_json("Surn/Storage", p, {"ds": i})
    out = backend._get_json_many_from_repo("Surn/Storage", PATHS)
    assert out == {p: {"ds": i} for i, p in enumerate(PATHS)}
    monkeypatch.setenv("HF_DATASTORE_BUCKET_FALLBACK", "false")
    with pytest.raises(RepoReadError):
        backend._get_json_many_from_repo("Surn/Storage", PATHS)


def test_backend_bucket_missing_file_does_not_fall_back(monkeypatch, cbucket, hub):
    monkeypatch.setenv("HF_BUCKET_ID", B)
    hub.put_json("Surn/Storage", "lb/gone.json", {"only": "dataset"})
    out = backend._get_json_many_from_repo("Surn/Storage", [PATHS[0], "lb/gone.json"])
    assert out == {PATHS[0]: {"i": 0}, "lb/gone.json": []}
    assert hub.downloads == []


def test_backend_bucket_workers_one_is_sequential(monkeypatch, cbucket):
    monkeypatch.setenv("HF_BUCKET_ID", B)
    out = backend._get_json_many_from_repo("Surn/Storage", PATHS, max_workers=1)
    assert out == {p: {"i": i} for i, p in enumerate(PATHS)}
    assert cbucket.calls == [[p] for p in PATHS]


# --- backend: dataset route -----------------------------------------------
def test_backend_dataset_route_and_other_repo(monkeypatch, hub):
    for i, p in enumerate(PATHS):
        hub.put_json("Surn/Storage", p, {"ds": i})
    hub.put_json("Surn/WordLists", PATHS[0], {"public": True})
    assert backend._get_json_many_from_repo("Surn/Storage", [*PATHS, "missing.json"]) == {
        **{p: {"ds": i} for i, p in enumerate(PATHS)},
        "missing.json": [],
    }
    monkeypatch.setenv("HF_BUCKET_ID", B)
    assert backend._get_json_many_from_repo("Surn/WordLists", [PATHS[0]]) == {PATHS[0]: {"public": True}}


def test_backend_dataset_uses_monkeypatched_single_read(monkeypatch):
    seen: list[str] = []
    lock = threading.Lock()

    def fake(repo_id, path, repo_type="dataset"):
        with lock:
            seen.append(path)
        return {"patched": path}

    monkeypatch.setattr(dataset, "_get_json_from_repo", fake)
    out = backend._get_json_many_from_repo("Surn/Storage", PATHS)
    assert out == {p: {"patched": p} for p in PATHS}
    assert sorted(seen) == sorted(PATHS)


def test_backend_dataset_workers_one_sequential_env(monkeypatch):
    monkeypatch.setenv("HF_DATASTORE_BATCH_READ_WORKERS", "1")
    threads: set[int] = set()

    def fake(repo_id, path, repo_type="dataset"):
        threads.add(threading.get_ident())
        return path

    monkeypatch.setattr(dataset, "_get_json_from_repo", fake)
    assert backend._get_json_many_from_repo("Surn/Storage", PATHS) == {p: p for p in PATHS}
    assert threads == {threading.get_ident()}


def test_backend_dataset_failure_raises(monkeypatch, hub):
    hub.fail = ConnectionError("down")
    with pytest.raises(RepoReadError):
        backend._get_json_many_from_repo("Surn/Storage", PATHS)


# --- backend: queue route -------------------------------------------------
def test_backend_queue_overlay(monkeypatch, hub):
    monkeypatch.setenv("HF_DATASET_WRITE_CACHE", "true")
    monkeypatch.setenv("HF_BUCKET_ID", B)
    for i, p in enumerate(PATHS):
        hub.put_json("Surn/Storage", p, {"ds": i})
    assert write_queue.queue_json_upload({"queued": True}, "Surn/Storage", PATHS[1]) is True
    out = backend._get_json_many_from_repo("Surn/Storage", PATHS[:3])
    assert out == {PATHS[0]: {"ds": 0}, PATHS[1]: {"queued": True}, PATHS[2]: {"ds": 2}}


def test_settings_defaults_and_alias(monkeypatch):
    s = config.load_settings()
    assert s.batch_read_workers == 8 and s.batch_reads is True
    monkeypatch.setenv("HF_STORAGE_BATCH_READ_WORKERS", "3")
    monkeypatch.setenv("HF_STORAGE_BATCH_READS", "false")
    s = config.load_settings()
    assert s.batch_read_workers == 3 and s.batch_reads is False


def test_exported():
    import hf_datastore

    assert hf_datastore._get_json_many_from_repo is backend._get_json_many_from_repo
    assert hf_datastore.get_json_many_from_bucket is bucket.get_json_many_from_bucket
