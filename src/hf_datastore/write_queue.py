"""In-memory dataset write queue flushed with `HfApi.create_commit`.

Implements the "Dataset write queue functions" of the Planned 0.2.0 section of
Wrdler `wrdler/modules/storage.md`:

- `queue_json_upload`, `queue_files_upload`: snapshot content as bytes and queue it.
- `get_queued_json`, `merge_queued_folders`, `merge_queued_files`: read overlay.
- `flush_uploads`: commit now; also registered with `atexit`.

A newer write to the same path replaces the older queued one (coalescing). The
background flusher commits when `HF_DATASET_WRITE_CACHE_FLUSH_SECONDS` have
passed since the oldest queued write, or when `HF_DATASET_WRITE_CACHE_MAX_FILES`
paths are queued. A failed commit puts its batch back (unless a newer write to
the same path is queued) and is retried with backoff.

Only one writer process per repo is supported. A crash loses queued writes.
"""

from __future__ import annotations

import atexit
import json
import logging
import os
import threading
import time
from dataclasses import dataclass
from typing import Any

from huggingface_hub import CommitOperationAdd, HfApi

from .config import check_write_size, get_settings, get_token, validate_path

logger = logging.getLogger(__name__)

QUEUED_STATUS = "queued"


@dataclass
class _Entry:
    data: bytes
    seq: int
    queued_at: float


class WriteQueue:
    """Queue of pending dataset writes, keyed by `(repo_id, repo_type)` then path."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._pending: dict[tuple[str, str], dict[str, _Entry]] = {}
        self._seq = 0
        self._thread: threading.Thread | None = None
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._failures = 0
        self._last_failure = 0.0
        atexit.register(self._atexit)

    # -- queueing -----------------------------------------------------------
    def put(self, repo_id: str, repo_type: str, path: str, data: bytes) -> None:
        validate_path(path)
        check_write_size(len(data))
        with self._lock:
            self._seq += 1
            self._pending.setdefault((repo_id, repo_type), {})[path] = _Entry(bytes(data), self._seq, time.monotonic())
            count = len(self._pending[(repo_id, repo_type)])
        self._ensure_thread()
        if count >= get_settings().write_cache_max_files:
            self._wake.set()

    def pending_count(self, repo_id: str | None = None) -> int:
        with self._lock:
            return sum(len(v) for (rid, _), v in self._pending.items() if repo_id is None or rid == repo_id)

    def get(self, repo_id: str, path: str, repo_type: str = "dataset") -> bytes | None:
        with self._lock:
            entry = self._pending.get((repo_id, repo_type), {}).get(path)
            return entry.data if entry else None

    def paths(self, repo_id: str, repo_type: str = "dataset") -> list[str]:
        with self._lock:
            return list(self._pending.get((repo_id, repo_type), {}).keys())

    # -- flushing -----------------------------------------------------------
    def _take(self, repo_id: str | None) -> dict[tuple[str, str], dict[str, _Entry]]:
        with self._lock:
            taken = {}
            for key in list(self._pending):
                if repo_id is None or key[0] == repo_id:
                    taken[key] = self._pending.pop(key)
            return taken

    def _restore(self, key: tuple[str, str], batch: dict[str, _Entry]) -> None:
        with self._lock:
            current = self._pending.setdefault(key, {})
            for path, entry in batch.items():
                newer = current.get(path)
                if newer is None or newer.seq < entry.seq:
                    current[path] = entry

    def flush(self, repo_id: str | None = None) -> bool:
        """Commit queued writes now. Returns `True` if every commit succeeded (or nothing was queued)."""
        taken = self._take(repo_id)
        ok = True
        for key, batch in taken.items():
            if not batch:
                continue
            rid, rtype = key
            try:
                ops = [CommitOperationAdd(path_in_repo=p, path_or_fileobj=e.data) for p, e in sorted(batch.items())]
                HfApi(token=get_token()).create_commit(
                    repo_id=rid,
                    repo_type=rtype,
                    operations=ops,
                    commit_message=f"hf_datastore write queue: {len(ops)} file(s)",
                )
                logger.info("Write queue committed %d file(s) to %s", len(ops), rid)
            except Exception as e:
                ok = False
                self._failures += 1
                self._last_failure = time.monotonic()
                logger.error(
                    "Write queue commit to %s failed (%s); %d file(s) requeued", rid, type(e).__name__, len(batch)
                )
                self._restore(key, batch)
        if ok:
            self._failures = 0
        return ok

    def _backoff(self) -> float:
        if not self._failures:
            return 0.0
        return min(300.0, 2.0 ** min(self._failures, 8))

    def _due(self) -> bool:
        settings = get_settings()
        now = time.monotonic()
        if self._failures and now - self._last_failure < self._backoff():
            return False
        with self._lock:
            for batch in self._pending.values():
                if not batch:
                    continue
                if len(batch) >= settings.write_cache_max_files:
                    return True
                oldest = min(e.queued_at for e in batch.values())
                if now - oldest >= settings.write_cache_flush_seconds:
                    return True
        return False

    def _run(self) -> None:
        while not self._stop.is_set():
            self._wake.wait(timeout=1.0)
            self._wake.clear()
            try:
                if self._due():
                    self.flush()
            except Exception as e:  # never kill the flusher
                logger.error("Write queue flusher error: %s", type(e).__name__)

    def _ensure_thread(self) -> None:
        with self._lock:
            if self._thread is None or not self._thread.is_alive():
                self._stop.clear()
                self._thread = threading.Thread(target=self._run, name="hf_datastore-write-queue", daemon=True)
                self._thread.start()

    def _atexit(self) -> None:
        self._stop.set()
        self._wake.set()
        if self.pending_count():
            self.flush()

    def reset(self) -> None:
        """Drop all queued writes (tests)."""
        with self._lock:
            self._pending.clear()
            self._failures = 0


_queue = WriteQueue()


def get_queue() -> WriteQueue:
    return _queue


def queue_json_upload(data, repo_id, json_file_name, repo_type="dataset") -> bool:
    """Serialize `data` like `_upload_json_to_repo` and queue it. Returns `True` when queued."""
    try:
        payload = json.dumps(data, indent=2).encode("utf-8")
        _queue.put(repo_id, repo_type, json_file_name, payload)
        return True
    except Exception as e:
        logger.error("Failed to queue %s for %s: %s", json_file_name, repo_id, type(e).__name__)
        return False


def _read_bytes(f: Any) -> bytes:
    if isinstance(f, (str, os.PathLike)):
        with open(f, "rb") as fh:
            return fh.read()
    if isinstance(f, (bytes, bytearray)):
        return bytes(f)
    if hasattr(f, "getvalue"):
        value = f.getvalue()
        return value if isinstance(value, bytes) else str(value).encode("utf-8")
    if hasattr(f, "read"):
        value = f.read()
        return value if isinstance(value, bytes) else str(value).encode("utf-8")
    raise TypeError("unsupported file object")


def queue_files_upload(
    files: list[Any],
    repo_id: str,
    folder_name: str,
    create_permalink: bool = False,
    repo_type: str = "dataset",
    permalink_viewer_url: str = "surn-3d-viewer.hf.space",
) -> dict[str, Any] | list[tuple[Any, str]]:
    """Queue version of `upload_files_to_repo`: same filtering, shapes and dataset-form links.

    File bytes are copied into memory now, because the caller's temp folder may
    be deleted before the flush. The first element of each tuple is `"queued"`.
    """
    settings = get_settings()
    folder_name = folder_name.rstrip("/")
    valid_files = []
    permalink_short = None
    for f in files:
        file_name = f if isinstance(f, str) else f.name if hasattr(f, "name") else None
        if file_name is None:
            continue
        ext = os.path.splitext(file_name)[1].lower()
        if ext in settings.upload_file_types:
            valid_files.append(f)

    if not valid_files:
        logger.warning("No valid files to upload")
        if create_permalink:
            return {"response": "No valid files to upload.", "permalink": None, "short_permalink": None}
        return []

    try:
        for f in valid_files:
            filename = os.path.basename(f if isinstance(f, str) else f.name)
            path = f"{folder_name}/{filename}" if folder_name else filename
            _queue.put(repo_id, repo_type, path, _read_bytes(f))
    except Exception as e:
        logger.error("Queueing files for %s failed: %s", repo_id, type(e).__name__)
        if create_permalink:
            return {"response": f"Upload failed: {e}", "permalink": None, "short_permalink": None}
        return []

    response = QUEUED_STATUS
    base_url_external = f"https://huggingface.co/datasets/{repo_id}/resolve/main/{folder_name}"
    individual_links = [
        f"{base_url_external}/{os.path.basename(p if isinstance(p, str) else p.name)}" for p in valid_files
    ]

    if create_permalink:
        from .permalink import generate_permalink
        from .shortener import gen_full_url

        permalink = generate_permalink(valid_files, base_url_external, permalink_viewer_url)
        if permalink:
            status, short_id = gen_full_url(
                full_url=permalink,
                repo_id=settings.hf_repo_id,
                json_file=settings.shortener_json_file,
            )
            if status in ["created_short", "success_retrieved_short", "exists_match"]:
                permalink_short = f"https://{permalink_viewer_url}/?sid={short_id}"
            return {"response": response, "permalink": permalink, "short_permalink": permalink_short}
        return {"response": response, "permalink": None, "short_permalink": None}

    return [(response, link) for link in individual_links]


def get_queued_json(repo_id: str, json_file_name: str, repo_type: str = "dataset") -> tuple[bool, Any]:
    """`(True, value)` with the decoded queued copy if the path is queued, else `(False, None)`."""
    data = _queue.get(repo_id, json_file_name, repo_type)
    if data is None:
        return False, None
    try:
        return True, json.loads(data.decode("utf-8"))
    except Exception as e:
        from .errors import RepoReadError

        raise RepoReadError(f"{type(e).__name__} reading queued {json_file_name}") from None


def _queued_children(repo_id: str, folder: str | None, repo_type: str, want_folders: bool) -> set[str]:
    prefix = (folder or "").strip("/")
    base = prefix + "/" if prefix else ""
    names: set[str] = set()
    for path in _queue.paths(repo_id, repo_type):
        p = path.strip("/")
        if base and not p.startswith(base):
            continue
        rest = p[len(base):]
        if not rest:
            continue
        first, _, deeper = rest.partition("/")
        if want_folders:
            if deeper:
                names.add(first)
        elif not deeper:
            names.add(first)
    return names


def merge_queued_folders(repo_id: str, path_prefix: str, folders: list[str], repo_type: str = "dataset") -> list[str]:
    """Add folders that exist only in the queue to a dataset folder listing (sorted)."""
    return sorted(set(folders) | _queued_children(repo_id, path_prefix, repo_type, True))


def merge_queued_files(repo_id: str, folder_path: str, files: list[str], repo_type: str = "dataset") -> list[str]:
    """Add files that exist only in the queue to a dataset file listing (sorted)."""
    return sorted(set(files) | _queued_children(repo_id, folder_path, repo_type, False))


def flush_uploads(repo_id: str | None = None) -> bool:
    """Commit the queue now, for one repo or all. Registered with `atexit`."""
    return _queue.flush(repo_id)
