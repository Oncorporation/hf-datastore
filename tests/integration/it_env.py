"""Shared setup for the live integration tests (imported by test_live.py). Skipped unless HF_DATASTORE_INTEGRATION=1.

Repo ids come from the environment, never hard-coded:
- HF_DATASTORE_IT_DATASET: a throwaway private dataset (writes only under _hf_datastore_it/<run-id>/)
- HF_DATASTORE_IT_BUCKET: a bucket (writes only under _hf_datastore_it/<run-id>/)

Every write is confined to the run prefix, and the session fixture deletes the
prefix afterwards: one batch_bucket_files delete for the bucket and one delete
commit for the dataset.
"""

from __future__ import annotations

import os
import uuid

import pytest

# Captured at collection time, before the root conftest clears HF_TOKEN.
_TOKEN = os.environ.get("HF_TOKEN") or os.environ.get("HF_API_TOKEN")
_ENABLED = os.environ.get("HF_DATASTORE_INTEGRATION") == "1"
DATASET = os.environ.get("HF_DATASTORE_IT_DATASET", "")
BUCKET = os.environ.get("HF_DATASTORE_IT_BUCKET", "")
RUN_ID = uuid.uuid4().hex[:10]
PREFIX = f"_hf_datastore_it/{RUN_ID}"

FORBIDDEN = {"Surn/Storage", "Surn/WordLists"}


def pytest_collection_modifyitems(config, items):
    if _ENABLED and DATASET and BUCKET and _TOKEN:
        return
    skip = pytest.mark.skip(reason="live tests: set HF_DATASTORE_INTEGRATION=1, HF_DATASTORE_IT_DATASET, HF_DATASTORE_IT_BUCKET and HF_TOKEN")
    for item in items:
        if "integration" in str(item.fspath):
            item.add_marker(skip)


def _api():
    from huggingface_hub import HfApi

    return HfApi(token=_TOKEN)


def bucket_paths(prefix: str = PREFIX) -> list[str]:
    from huggingface_hub import BucketFile

    return sorted(
        e.path for e in _api().list_bucket_tree(BUCKET, prefix=prefix, recursive=True) if isinstance(e, BucketFile)
    )


def dataset_paths(prefix: str = PREFIX) -> list[str]:
    return sorted(p for p in _api().list_repo_files(DATASET, repo_type="dataset") if p == prefix or p.startswith(prefix + "/"))


def cleanup() -> dict[str, list[str]]:
    """Delete everything under the run prefix in the test dataset and the bucket."""
    from huggingface_hub import CommitOperationDelete

    api = _api()
    result: dict[str, list[str]] = {}
    bpaths = [p for p in bucket_paths() if p.startswith(PREFIX + "/")]
    if bpaths:
        api.batch_bucket_files(BUCKET, delete=bpaths, token=_TOKEN)
    result["bucket_deleted"] = bpaths
    dpaths = [p for p in dataset_paths() if p.startswith(PREFIX + "/")]
    if dpaths:
        api.create_commit(
            repo_id=DATASET,
            repo_type="dataset",
            operations=[CommitOperationDelete(path_in_repo=p) for p in dpaths],
            commit_message=f"hf-datastore integration cleanup {RUN_ID}",
        )
    result["dataset_deleted"] = dpaths
    return result


@pytest.fixture(scope="session", autouse=True)
def live_session():
    if not (_ENABLED and DATASET and BUCKET and _TOKEN):
        yield
        return
    if DATASET in FORBIDDEN:
        pytest.exit(f"refusing to run against {DATASET}")
    print(f"\nintegration run prefix: {PREFIX}")
    try:
        yield
    finally:
        from hf_datastore import write_queue

        write_queue.get_queue().reset()
        res = cleanup()
        left_b = bucket_paths()
        left_d = dataset_paths()
        print(f"cleanup: bucket deleted {len(res['bucket_deleted'])}, dataset deleted {len(res['dataset_deleted'])}")
        print(f"remaining under prefix: bucket={left_b} dataset={left_d}")
        if left_b or left_d:
            raise RuntimeError("integration cleanup left files behind")


@pytest.fixture(autouse=True)
def live_env(monkeypatch, tmp_path):
    """Runs after the root clean_env fixture: restore the token and point config at the test dataset."""
    if not (_ENABLED and DATASET and BUCKET and _TOKEN):
        yield
        return
    monkeypatch.setenv("HF_TOKEN", _TOKEN)
    monkeypatch.setenv("HF_REPO_ID", DATASET)
    monkeypatch.setenv("HF_DATASTORE_ISSUER_SECRET", "integration-test-secret-" + RUN_ID)
    # Keep the background flusher from committing on its own during a test.
    monkeypatch.setenv("HF_DATASET_WRITE_CACHE_FLUSH_SECONDS", "3600")
    monkeypatch.setenv("HF_DATASET_WRITE_CACHE_MAX_FILES", "1000")
    yield
