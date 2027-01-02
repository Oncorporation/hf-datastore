"""Backend selector: the only module that knows which backend a call uses.

Exposes the caller-facing functions with the legacy names and signatures.

For calls whose `repo_id` equals the configured private repo (`HF_REPO_ID`):
1. `HF_DATASET_WRITE_CACHE=true`: write queue (overrides `HF_BUCKET_ID`, one warning if both are set).
   Reads check the queue first, then the dataset.
2. Otherwise `HF_BUCKET_ID` set: bucket.
3. Otherwise: dataset.

Any other repo (for example `Surn/WordLists`) always uses the dataset.

Bucket failure fallback: if a bucket read or listing fails (network, auth,
outage, 5xx), the same path is read from the dataset and a warning is logged
(`HF_DATASTORE_BUCKET_FALLBACK`, default true). A file that is merely missing in
the bucket returns the normal empty result and does not fall back. A failed
bucket write returns the normal failure value, unless
`HF_DATASTORE_BUCKET_WRITE_FALLBACK=true`: then it is written to the dataset and
the path is recorded for `sync.replay_resync`.
"""

from __future__ import annotations

import contextvars
import logging
import os
import threading
from collections.abc import Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Tuple, Union

from . import bucket, dataset, write_queue
from .config import get_settings
from .dataset import upload_files_to_repo as _dataset_upload_files
from .errors import RepoReadError

logger = logging.getLogger(__name__)

DATASET = "dataset"
QUEUE = "queue"
BUCKET = "bucket"

_warned_both = False
_warn_lock = threading.Lock()

_resync_lock = threading.Lock()
_resync: set[tuple[str, str]] = set()


def select_backend(repo_id: str | None) -> str:
    """Return `"dataset"`, `"queue"` or `"bucket"` for `repo_id`."""
    global _warned_both
    settings = get_settings()
    if not repo_id or repo_id != settings.hf_repo_id:
        return DATASET
    if settings.dataset_write_cache:
        if settings.hf_bucket_id and not _warned_both:
            with _warn_lock:
                if not _warned_both:
                    logger.warning(
                        "HF_DATASET_WRITE_CACHE=true overrides HF_BUCKET_ID; using the dataset write queue for %s",
                        repo_id,
                    )
                    _warned_both = True
        return QUEUE
    if settings.hf_bucket_id:
        return BUCKET
    return DATASET


def _reset_warning() -> None:
    global _warned_both
    _warned_both = False


def _bucket_id() -> str:
    bid = get_settings().hf_bucket_id
    assert bid is not None
    return bid


# --------------------------------------------------------------------------
# resync list for bucket write fallback
# --------------------------------------------------------------------------
def record_resync(repo_id: str, path: str) -> None:
    with _resync_lock:
        _resync.add((repo_id, path))


def get_resync_paths(repo_id: str | None = None) -> list[tuple[str, str]]:
    """`(repo_id, path)` pairs written to the dataset by the bucket write fallback."""
    with _resync_lock:
        return sorted(p for p in _resync if repo_id is None or p[0] == repo_id)


def clear_resync_paths(paths: list[tuple[str, str]] | None = None) -> None:
    with _resync_lock:
        if paths is None:
            _resync.clear()
        else:
            _resync.difference_update(paths)


# --------------------------------------------------------------------------
# reads
# --------------------------------------------------------------------------
def _get_json_from_repo(repo_id, json_file_name, repo_type="dataset"):
    """Routed `_get_json_from_repo`. Same contract: missing returns `[]`, other failures raise `RepoReadError`."""
    choice = select_backend(repo_id)
    if choice == QUEUE:
        found, value = write_queue.get_queued_json(repo_id, json_file_name, repo_type)
        if found:
            return value
        return dataset._get_json_from_repo(repo_id, json_file_name, repo_type)
    if choice == BUCKET:
        try:
            return bucket.get_json_from_bucket(_bucket_id(), json_file_name)
        except RepoReadError as e:
            if not get_settings().bucket_fallback:
                raise
            logger.warning("Bucket read of %s failed (%s); falling back to dataset %s", json_file_name, e, repo_id)
            return dataset._get_json_from_repo(repo_id, json_file_name, repo_type)
    return dataset._get_json_from_repo(repo_id, json_file_name, repo_type)


def _workers(max_workers: int | None) -> int:
    workers = get_settings().batch_read_workers if max_workers is None else max_workers
    try:
        return max(1, int(workers))
    except (TypeError, ValueError):
        return 1


def _read_json_each(read: Any, items: Sequence[Any], workers: int) -> list[Any]:
    """Call `read(item)` for each item, in a thread pool of `workers` (1 = sequential). Results keep the input order."""
    if workers <= 1 or len(items) <= 1:
        return [read(item) for item in items]
    with ThreadPoolExecutor(max_workers=min(workers, len(items))) as pool:
        # Each task gets its own copy of the context so a scoped token (use_token) still applies.
        futures = [pool.submit(contextvars.copy_context().run, read, item) for item in items]
        return [f.result() for f in futures]


def _dataset_json_many(repo_id: str, paths: Sequence[str], repo_type: str, workers: int) -> dict[str, Any]:
    # Look the function up on the module at call time so monkeypatches of dataset._get_json_from_repo apply.
    values = _read_json_each(lambda p: dataset._get_json_from_repo(repo_id, p, repo_type), paths, workers)
    return dict(zip(paths, values, strict=True))


def _get_json_many_from_repo(
    repo_id: str,
    paths: Iterable[str],
    repo_type: str = "dataset",
    max_workers: int | None = None,
) -> dict[str, Any]:
    """Opt-in batched `_get_json_from_repo`: read several JSON files and return `{path: value}`.

    One entry per distinct path, in the order given. Each value follows the single-file
    contract: missing is `[]`; a failure raises `RepoReadError` for the whole call.
    Routing is the same as `_get_json_from_repo`:
    - queue: paths held in the write queue come from the queue, the rest from the dataset;
    - bucket: one batched bucket download (`bucket.get_json_many_from_bucket`); on a bucket
      failure the paths are read from the dataset when `bucket_fallback` is true. Files
      missing in the bucket stay `[]` and do not fall back;
    - dataset (and any other repo): the single-file dataset function, run in a thread pool.

    `max_workers` (default `HF_DATASTORE_BATCH_READ_WORKERS`, 8) sizes the dataset thread pool;
    1 reads sequentially. `HF_DATASTORE_BATCH_READS=false` turns batching off: every path is
    read one at a time with the single-file functions.
    """
    wanted = list(dict.fromkeys(paths))
    if not wanted:
        return {}
    settings = get_settings()
    workers = _workers(max_workers)
    batched = settings.batch_reads
    choice = select_backend(repo_id)

    if choice == QUEUE:
        out: dict[str, Any] = {}
        rest: list[str] = []
        for path in wanted:
            found, value = write_queue.get_queued_json(repo_id, path, repo_type)
            if found:
                out[path] = value
            else:
                rest.append(path)
        if rest:
            out.update(_dataset_json_many(repo_id, rest, repo_type, workers if batched else 1))
        return {path: out[path] for path in wanted}

    if choice == BUCKET:
        try:
            if not batched or workers <= 1:
                values = [bucket.get_json_from_bucket(_bucket_id(), path) for path in wanted]
                return dict(zip(wanted, values, strict=True))
            return bucket.get_json_many_from_bucket(_bucket_id(), wanted)
        except RepoReadError as e:
            if not settings.bucket_fallback:
                raise
            logger.warning(
                "Bucket batch read of %d JSON file(s) failed (%s); falling back to dataset %s", len(wanted), e, repo_id
            )
            return _dataset_json_many(repo_id, wanted, repo_type, workers if batched else 1)

    return _dataset_json_many(repo_id, wanted, repo_type, workers if batched else 1)


def _get_text_from_repo(repo_id, file_name, repo_type="dataset", token=None):
    """Routed `_get_text_from_repo`. Missing returns `None`, other failures raise `RepoReadError`."""
    # The write queue does not hold text writes, so queue mode reads the dataset.
    if select_backend(repo_id) == BUCKET:
        try:
            return bucket.get_text_from_bucket(_bucket_id(), file_name, token)
        except RepoReadError as e:
            if not get_settings().bucket_fallback:
                raise
            logger.warning("Bucket read of %s failed (%s); falling back to dataset %s", file_name, e, repo_id)
    return dataset._get_text_from_repo(repo_id, file_name, repo_type, token)


def _get_files_from_repo(repo_id, file_name, repo_type="dataset"):
    """Routed `_get_files_from_repo`.

    The legacy helper returns `None` both for a missing file and for a failure,
    so a bucket `None` is checked against the bucket listing: the dataset is
    tried only when the listing fails or the file is listed but unreadable.
    """
    if select_backend(repo_id) == BUCKET:
        result = bucket.get_files_from_bucket(_bucket_id(), file_name)
        if result is not None or not get_settings().bucket_fallback:
            return result

        folder, _, name = file_name.rpartition("/")
        try:
            listed = bucket.list_bucket_files_in_folder(_bucket_id(), folder)
        except RepoReadError:
            listed = [name]  # listing failed: treat as a bucket failure
        if name not in listed:
            return None  # missing in the bucket (or extension not allowed): no fallback
        logger.warning("Bucket read of %s failed; falling back to dataset %s", file_name, repo_id)
        return dataset._get_files_from_repo(repo_id, file_name, repo_type)
    return dataset._get_files_from_repo(repo_id, file_name, repo_type)


def _list_repo_folders(repo_id: str, path_prefix: str, repo_type: str = "dataset") -> List[str]:
    """Routed `_list_repo_folders`."""
    choice = select_backend(repo_id)
    if choice == QUEUE:
        folders = dataset._list_repo_folders(repo_id, path_prefix, repo_type)
        return write_queue.merge_queued_folders(repo_id, path_prefix, folders, repo_type)
    if choice == BUCKET:
        try:
            return bucket.list_bucket_folders(_bucket_id(), path_prefix)
        except RepoReadError as e:
            if not get_settings().bucket_fallback:
                raise
            logger.warning("Bucket listing of %s failed (%s); falling back to dataset %s", path_prefix, e, repo_id)
    return dataset._list_repo_folders(repo_id, path_prefix, repo_type)


def _list_repo_files_in_folder(repo_id: str, folder_path: str, repo_type: str = "dataset") -> List[str]:
    """Routed `_list_repo_files_in_folder`."""
    choice = select_backend(repo_id)
    if choice == QUEUE:
        files = dataset._list_repo_files_in_folder(repo_id, folder_path, repo_type)
        return write_queue.merge_queued_files(repo_id, folder_path, files, repo_type)
    if choice == BUCKET:
        try:
            return bucket.list_bucket_files_in_folder(_bucket_id(), folder_path)
        except RepoReadError as e:
            if not get_settings().bucket_fallback:
                raise
            logger.warning("Bucket listing of %s failed (%s); falling back to dataset %s", folder_path, e, repo_id)
    return dataset._list_repo_files_in_folder(repo_id, folder_path, repo_type)


# --------------------------------------------------------------------------
# writes
# --------------------------------------------------------------------------
def _write_fallback_allowed() -> bool:
    return get_settings().bucket_write_fallback


def _upload_json_to_repo(data, repo_id, json_file_name, repo_type="dataset"):
    """Routed `_upload_json_to_repo`. Returns `True`/`False` (`True` means "queued" in queue mode)."""
    choice = select_backend(repo_id)
    if choice == QUEUE:
        return write_queue.queue_json_upload(data, repo_id, json_file_name, repo_type)
    if choice == BUCKET:
        if bucket.upload_json_to_bucket(data, _bucket_id(), json_file_name):
            return True
        if _write_fallback_allowed():
            logger.warning("Bucket write of %s failed; writing to dataset %s", json_file_name, repo_id)
            ok = dataset._upload_json_to_repo(data, repo_id, json_file_name, repo_type)
            if ok:
                record_resync(repo_id, json_file_name)
            return ok
        return False
    return dataset._upload_json_to_repo(data, repo_id, json_file_name, repo_type)


def _upload_text_to_repo(text, repo_id, file_name, repo_type="dataset", commit_message=None, token=None):
    """Routed `_upload_text_to_repo`. Text writes are not queued (they commit immediately)."""
    if select_backend(repo_id) == BUCKET:
        if bucket.upload_text_to_bucket(text, _bucket_id(), file_name, commit_message, token):
            return True
        if _write_fallback_allowed():
            logger.warning("Bucket write of %s failed; writing to dataset %s", file_name, repo_id)
            ok = dataset._upload_text_to_repo(text, repo_id, file_name, repo_type, commit_message, token)
            if ok:
                record_resync(repo_id, file_name)
            return ok
        return False
    return dataset._upload_text_to_repo(text, repo_id, file_name, repo_type, commit_message, token)


def upload_files_to_repo(
    files: List[Any],
    repo_id: str,
    folder_name: str,
    create_permalink: bool = False,
    repo_type: str = "dataset",
    permalink_viewer_url: str = "surn-3d-viewer.hf.space",
) -> Union[Dict[str, Any], List[Tuple[Any, str]]]:
    """Routed `upload_files_to_repo`."""
    choice = select_backend(repo_id)
    args = (files, repo_id, folder_name, create_permalink, repo_type, permalink_viewer_url)
    if choice == QUEUE:
        return write_queue.queue_files_upload(*args)
    if choice == BUCKET:
        result = bucket.upload_files_to_bucket(files, _bucket_id(), folder_name, create_permalink, repo_type,
                                               permalink_viewer_url)
        failed = (isinstance(result, list) and not result and bool(files)) or (
            isinstance(result, dict) and str(result.get("response", "")).startswith("Upload failed")
        )
        if failed and _write_fallback_allowed():
            logger.warning("Bucket file upload failed; writing to dataset %s", repo_id)
            result = _dataset_upload_files(*args)
            if not (isinstance(result, list) and not result):

                for f in files:
                    name = f if isinstance(f, str) else getattr(f, "name", None)
                    if name:
                        folder = folder_name.rstrip("/")
                        base = os.path.basename(name)
                        record_resync(repo_id, f"{folder}/{base}" if folder else base)
        return result
    return _dataset_upload_files(*args)
