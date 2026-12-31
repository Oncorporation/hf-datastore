"""Sync between the dataset and the Storage Bucket.

- `sync_bucket_from_dataset`: copy the dataset into the bucket (one-time migration, drift repair).
- `snapshot_bucket_to_dataset`: copy the bucket into the dataset as one commit (daily history).
- `verify_sync`: compare path lists, sizes and sample hashes.
- `replay_resync`: replay paths recorded by the bucket write fallback.

Nothing here runs unless called. Plans are returned as dicts.
"""

from __future__ import annotations

import hashlib
import logging
import os
import tempfile
from typing import Any

from huggingface_hub import CommitOperationAdd, HfApi, snapshot_download

from .config import get_settings, get_token

logger = logging.getLogger(__name__)

_SKIP_NAMES = {".gitattributes"}


def _walk(root: str, prefix: str | None = None) -> dict[str, str]:
    """Map repo-relative path -> local path for files under `root`."""
    out: dict[str, str] = {}
    base = (prefix or "").strip("/")
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in (".cache", ".git")]
        for name in filenames:
            local = os.path.join(dirpath, name)
            rel = os.path.relpath(local, root).replace(os.sep, "/")
            if name in _SKIP_NAMES:
                continue
            if base and not (rel == base or rel.startswith(base + "/")):
                continue
            out[rel] = local
    return out


def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _bucket_files(api: HfApi, bucket_id: str, prefix: str | None, token: str | None) -> dict[str, int]:
    from huggingface_hub import BucketFile

    base = (prefix or "").strip("/") or None
    out: dict[str, int] = {}
    for entry in api.list_bucket_tree(bucket_id, prefix=base, recursive=True, token=token):
        if isinstance(entry, BucketFile):
            out[entry.path] = entry.size
    return out


def _download_bucket(api: HfApi, bucket_id: str, paths: list[str], dest: str, token: str | None) -> dict[str, str]:
    pairs: list[Any] = [(p, os.path.join(dest, p)) for p in paths]
    if pairs:
        api.download_bucket_files(bucket_id, pairs, raise_on_missing_files=True, token=token)
    return {p: local for p, (_, local) in zip(paths, pairs, strict=True)}


def sync_bucket_from_dataset(
    dataset_repo: str,
    bucket_id: str,
    prefix: str | None = None,
    delete: bool = False,
    dry_run: bool = False,
    token: str | None = None,
) -> dict[str, Any]:
    """Copy `dataset_repo` (optionally under `prefix`) into `bucket_id`.

    Returns a plan: `{"added": [...], "updated": [...], "deleted": [...], "skipped": [...], "dry_run": bool}`.
    `delete=True` removes bucket files (under `prefix`) that are not in the dataset.
    """
    tok = get_token(token)
    api = HfApi(token=tok)
    with tempfile.TemporaryDirectory() as tmp:
        snapshot_download(
            repo_id=dataset_repo,
            repo_type="dataset",
            local_dir=tmp,
            allow_patterns=f"{prefix.strip('/')}/*" if prefix else None,
            token=tok,
        )
        local = _walk(tmp, prefix)
        remote = _bucket_files(api, bucket_id, prefix, tok)
        added, updated, skipped = [], [], []
        for path, lp in sorted(local.items()):
            if path not in remote:
                added.append(path)
            elif remote[path] != os.path.getsize(lp):
                updated.append(path)
            else:
                skipped.append(path)
        deleted = sorted(set(remote) - set(local)) if delete else []
        if not dry_run:
            todo = added + updated
            for i in range(0, len(todo), 100):
                batch = todo[i:i + 100]
                api.batch_bucket_files(bucket_id, add=[(local[p], p) for p in batch], token=tok)
            for i in range(0, len(deleted), 100):
                api.batch_bucket_files(bucket_id, delete=deleted[i:i + 100], token=tok)
    return {"added": added, "updated": updated, "deleted": deleted, "skipped": skipped, "dry_run": dry_run}


def snapshot_bucket_to_dataset(
    bucket_id: str,
    dataset_repo: str,
    prefix: str | None = None,
    token: str | None = None,
) -> dict[str, Any]:
    """Copy the bucket into `dataset_repo` as ONE commit. Returns `{"files": [...], "commit": ...}`."""
    tok = get_token(token)
    api = HfApi(token=tok)
    remote = _bucket_files(api, bucket_id, prefix, tok)
    with tempfile.TemporaryDirectory() as tmp:
        local = _download_bucket(api, bucket_id, sorted(remote), tmp, tok)
        ops = [CommitOperationAdd(path_in_repo=p, path_or_fileobj=lp) for p, lp in sorted(local.items())]
        commit = None
        if ops:
            commit = api.create_commit(
                repo_id=dataset_repo,
                repo_type="dataset",
                operations=ops,
                commit_message=f"Snapshot bucket {bucket_id} ({len(ops)} files)",
            )
    return {"files": sorted(remote), "commit": getattr(commit, "oid", None) or (str(commit) if commit else None)}


def verify_sync(
    dataset_repo: str,
    bucket_id: str,
    prefix: str | None = None,
    sample: int = 10,
    token: str | None = None,
) -> dict[str, Any]:
    """Compare dataset and bucket: paths, sizes, and sha256 of up to `sample` files present in both."""
    tok = get_token(token)
    api = HfApi(token=tok)
    with tempfile.TemporaryDirectory() as tmp_ds, tempfile.TemporaryDirectory() as tmp_b:
        snapshot_download(repo_id=dataset_repo, repo_type="dataset", local_dir=tmp_ds, token=tok)
        ds = _walk(tmp_ds, prefix)
        bk = _bucket_files(api, bucket_id, prefix, tok)
        only_dataset = sorted(set(ds) - set(bk))
        only_bucket = sorted(set(bk) - set(ds))
        both = sorted(set(ds) & set(bk))
        size_mismatch = [p for p in both if os.path.getsize(ds[p]) != bk[p]]
        sample_paths = both[: max(sample, 0)]
        bl = _download_bucket(api, bucket_id, sample_paths, tmp_b, tok)
        hash_mismatch = [p for p in sample_paths if _sha256(ds[p]) != _sha256(bl[p])]
    return {
        "in_sync": not (only_dataset or only_bucket or size_mismatch or hash_mismatch),
        "only_dataset": only_dataset,
        "only_bucket": only_bucket,
        "size_mismatch": size_mismatch,
        "hash_mismatch": hash_mismatch,
        "checked_hashes": len(sample_paths),
        "dataset_files": len(ds),
        "bucket_files": len(bk),
    }


def replay_resync(bucket_id: str | None = None, token: str | None = None) -> dict[str, Any]:
    """Copy paths recorded by the bucket write fallback from the dataset into the bucket."""
    from huggingface_hub import hf_hub_download

    from . import backend

    settings = get_settings()
    bid = bucket_id or settings.hf_bucket_id
    if not bid:
        raise ValueError("bucket_id is required")
    tok = get_token(token)
    api = HfApi(token=tok)
    done, failed = [], []
    for repo_id, path in backend.get_resync_paths():
        try:
            local = hf_hub_download(repo_id=repo_id, filename=path, repo_type="dataset", token=tok)
            api.batch_bucket_files(bid, add=[(local, path)], token=tok)
            done.append((repo_id, path))
        except Exception as e:
            logger.error("Resync of %s failed: %s", path, type(e).__name__)
            failed.append((repo_id, path))
    backend.clear_resync_paths(done)
    return {"replayed": done, "failed": failed}
