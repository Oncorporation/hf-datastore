"""Storage Bucket versions of the dataset helpers.

`wrdler/modules/storage_bucket.py` does not exist in Wrdler (checked on every
branch on 2026-12-31). This module is written from its spec,
`wrdler/modules/storage_bucket.md`, against the bucket APIs in
`huggingface_hub` 2.x (`batch_bucket_files`, `download_bucket_files`,
`list_bucket_tree`). Each function mirrors its `dataset.py` twin, with the same
arguments and return shape. `bucket_id` replaces `repo_id`; paths in the bucket
are the same paths used in the dataset. There is no routing logic here.

Exercised against a real bucket by the opt-in tests in `tests/integration`.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import tempfile
import warnings
from collections.abc import Iterable
from typing import Any

from huggingface_hub import BucketFile, BucketFolder, HfApi
from huggingface_hub.utils import EntryNotFoundError

from .config import check_write_size, get_settings, get_token, tmp_dir, validate_path
from .errors import RepoReadError

logger = logging.getLogger(__name__)

try:  # pragma: no cover - depends on huggingface_hub version
    from huggingface_hub.utils import BucketNotFoundError
except ImportError:  # pragma: no cover
    BucketNotFoundError = EntryNotFoundError  # type: ignore[assignment,misc]

__all__ = [
    "bucket_exists",
    "bucket_file_url",
    "dataset_url_to_path",
    "get_files_from_bucket",
    "get_json_from_bucket",
    "get_json_many_from_bucket",
    "get_text_from_bucket",
    "is_bucket_enabled",
    "list_bucket_files_in_folder",
    "list_bucket_folders",
    "upload_files_to_bucket",
    "upload_json_to_bucket",
    "upload_text_to_bucket",
]

_MISSING = (EntryNotFoundError, BucketNotFoundError, FileNotFoundError)


def _api(token: str | None = None) -> HfApi:
    return HfApi(token=get_token(token))


def _download(bucket_id: str, path: str, token: str | None = None) -> str:
    """Download one bucket file to a new temp file and return its path.

    Raises `EntryNotFoundError` when the file is missing.
    """
    fd, local = tempfile.mkstemp(dir=tmp_dir(), suffix=os.path.splitext(path)[1] or ".bin")
    os.close(fd)
    try:
        _api(token).download_bucket_files(
            bucket_id,
            [(path, local)],
            raise_on_missing_files=True,
            token=get_token(token),
        )
    except BaseException:
        _remove(local)
        raise
    return local


def _remove(path: str | None) -> None:
    if path:
        try:
            os.remove(path)
        except OSError:
            pass


def bucket_exists(bucket_id: str, token: str | None = None) -> bool:
    """`True` if `bucket_id` exists and the token can see it; `False` if it is missing or inaccessible.

    Other failures of the check (network, 5xx) are raised.
    """
    try:
        _api(token).bucket_info(bucket_id, token=get_token(token))
        return True
    except BucketNotFoundError:
        return False


def _log_write_failure(bucket_id: str, error: Exception, token: str | None, fallback_message: str, *args: Any) -> None:
    """Log a failed bucket write. Only after a failure, check once whether the bucket exists.

    Logs the error type only, never the token or file contents.
    """
    missing = isinstance(error, BucketNotFoundError)
    if not missing:
        try:
            missing = not bucket_exists(bucket_id, token)
        except Exception:
            missing = False  # the check itself failed: keep the original error
    if missing:
        logger.error("Bucket %s not found (or no access)", bucket_id)
    else:
        logger.error(fallback_message, *args, type(error).__name__)


def _put(bucket_id: str, items: list[Any], token: str | None = None) -> None:
    _api(token).batch_bucket_files(bucket_id, add=items, token=get_token(token))


def upload_files_to_bucket(
    files: list[Any],
    bucket_id: str,
    folder_name: str,
    create_permalink: bool = False,
    repo_type: str = "dataset",
    permalink_viewer_url: str = "surn-3d-viewer.hf.space",
) -> dict[str, Any] | list[tuple[Any, str]]:
    """Bucket version of `upload_files_to_repo` (spec 4.1).

    Filters by the configured upload file types, writes the valid files with one
    `batch_bucket_files` call and returns the same dataset-form links.
    `repo_type` is accepted for signature compatibility and ignored.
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
        adds: list[tuple[str | bytes, str]] = []
        for file_path in valid_files:
            filename = os.path.basename(file_path)
            validate_path(f"{folder_name}/{filename}" if folder_name else filename)
            check_write_size(os.path.getsize(file_path))
            adds.append((file_path, f"{folder_name}/{filename}" if folder_name else filename))
        _put(bucket_id, adds)
        response: Any = "bucket upload ok"
    except Exception as e:
        _log_write_failure(bucket_id, e, None, "Bucket upload failed: %s")
        return {"response": f"Upload failed: {e}", "permalink": None, "short_permalink": None} if create_permalink else []

    base_url_external = f"https://huggingface.co/datasets/{settings.hf_repo_id}/resolve/main/{folder_name}"
    individual_links = [f"{base_url_external}/{os.path.basename(p)}" for p in valid_files]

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


def get_json_from_bucket(bucket_id: str, json_file_name: str) -> Any:
    """Bucket version of `_get_json_from_repo`: a missing file returns `[]`; a missing bucket or any other failure raises `RepoReadError`."""
    local = None
    try:
        local = _download(bucket_id, json_file_name)
        with open(local) as f:
            return json.load(f)
    except BucketNotFoundError:
        # The bucket itself is missing or inaccessible: a failure, so backend can fall back.
        logger.error("Bucket %s not found while reading %s.", bucket_id, json_file_name)
        raise RepoReadError(f"BucketNotFoundError reading {json_file_name}") from None
    except _MISSING:
        logger.warning("JSON file %s not found in bucket %s.", json_file_name, bucket_id)
        return []
    except Exception as e:
        logger.error("Error reading %s from bucket %s: %s", json_file_name, bucket_id, type(e).__name__)
        raise RepoReadError(f"{type(e).__name__} reading {json_file_name}") from None
    finally:
        _remove(local)


def get_json_many_from_bucket(
    bucket_id: str, paths: Iterable[str], token: str | None = None
) -> dict[str, Any]:
    """Read several JSON files from a bucket with one `download_bucket_files` call.

    Returns `{path: decoded JSON}` with one entry per distinct requested path, in the
    order given. Same contract per path as `get_json_from_bucket`: a missing file is
    `[]`. A missing bucket or any other failure (including invalid JSON in any file)
    raises `RepoReadError`, so `backend` can fall back to the dataset.

    `download_bucket_files` resolves every path with one `paths-info` request (per
    1000 paths), fetches the download metadata once and downloads the files together.
    With `HF_DATASTORE_BATCH_READS=false` the files are read one at a time with
    `get_json_from_bucket` instead.
    """
    wanted = list(dict.fromkeys(paths))
    if not wanted:
        return {}
    if not get_settings().batch_reads:
        return {path: get_json_from_bucket(bucket_id, path) for path in wanted}
    tmp = tempfile.mkdtemp(dir=tmp_dir())
    try:
        locals_ = {path: os.path.join(tmp, f"{i}.json") for i, path in enumerate(wanted)}
        try:
            with warnings.catch_warnings():
                # Missing files are reported per path below, as the single-file read does.
                warnings.filterwarnings("ignore", message="File '.*' not found in bucket", category=UserWarning)
                _api(token).download_bucket_files(
                    bucket_id,
                    list(locals_.items()),
                    raise_on_missing_files=False,
                    token=get_token(token),
                )
        except BucketNotFoundError:
            logger.error("Bucket %s not found while reading %d JSON file(s).", bucket_id, len(wanted))
            raise RepoReadError(f"BucketNotFoundError reading {len(wanted)} JSON file(s)") from None
        except Exception as e:
            logger.error("Error reading %d JSON file(s) from bucket %s: %s", len(wanted), bucket_id, type(e).__name__)
            raise RepoReadError(f"{type(e).__name__} reading {len(wanted)} JSON file(s)") from None
        out: dict[str, Any] = {}
        for path, local in locals_.items():
            if not os.path.exists(local):  # skipped by the download: missing in the bucket
                logger.warning("JSON file %s not found in bucket %s.", path, bucket_id)
                out[path] = []
                continue
            try:
                with open(local) as f:
                    out[path] = json.load(f)
            except Exception as e:
                logger.error("Error reading %s from bucket %s: %s", path, bucket_id, type(e).__name__)
                raise RepoReadError(f"{type(e).__name__} reading {path}") from None
        return out
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def upload_json_to_bucket(data: Any, bucket_id: str, json_file_name: str) -> bool:
    """Bucket version of `_upload_json_to_repo`. Returns `True`/`False`."""
    try:
        validate_path(json_file_name)
        payload = json.dumps(data, indent=2).encode("utf-8")
        check_write_size(len(payload))
        _put(bucket_id, [(payload, json_file_name)])
        return True
    except Exception as e:
        _log_write_failure(bucket_id, e, None, "Failed to upload %s to bucket %s: %s", json_file_name, bucket_id)
        return False


def get_text_from_bucket(bucket_id: str, file_name: str, token: str | None = None) -> str | None:
    """Bucket version of `_get_text_from_repo`: missing file returns `None`; anything else raises `RepoReadError`."""
    local = None
    try:
        local = _download(bucket_id, file_name, token)
    except EntryNotFoundError as e:
        if isinstance(e, BucketNotFoundError):
            raise RepoReadError(f"{type(e).__name__} reading {file_name}") from None
        return None
    except Exception as e:
        raise RepoReadError(f"{type(e).__name__} reading {file_name}") from None
    try:
        with open(local, encoding="utf-8") as f:
            return f.read()
    except Exception as e:
        raise RepoReadError(f"{type(e).__name__} reading {file_name}") from None
    finally:
        _remove(local)


def upload_text_to_bucket(
    text: str,
    bucket_id: str,
    file_name: str,
    commit_message: str | None = None,
    token: str | None = None,
) -> bool:
    """Bucket version of `_upload_text_to_repo`. `commit_message` is accepted and ignored."""
    try:
        validate_path(file_name)
        payload = text.encode("utf-8")
        check_write_size(len(payload))
        _put(bucket_id, [(payload, file_name)], token)
        return True
    except Exception as e:
        _log_write_failure(bucket_id, e, token, "Failed to upload %s to bucket %s: %s", file_name, bucket_id)
        return False


def get_files_from_bucket(bucket_id: str, file_name: str) -> str | None:
    """Bucket version of `_get_files_from_repo`: local path, or `None` when not allowed, missing or failed."""
    ext = os.path.splitext(file_name)[1].lower()
    if ext not in get_settings().upload_file_types:
        logger.error("File %s with extension %s is not allowed for upload.", os.path.basename(file_name), ext)
        return None
    try:
        return _download(bucket_id, file_name)
    except Exception as e:
        logger.error("Error fetching %s from bucket %s: %s", file_name, bucket_id, type(e).__name__)
        return None


def _list(bucket_id: str, path: str | None, want_folders: bool) -> list[str]:
    prefix = (path or "").strip("/")
    entries = list(_api().list_bucket_tree(bucket_id, prefix=prefix or None, recursive=False, token=get_token()))
    base = prefix + "/" if prefix else ""
    names = set()
    for entry in entries:
        p = entry.path.rstrip("/")
        if base and not p.startswith(base):
            continue
        rest = p[len(base):]
        if not rest:
            continue
        first, _, deeper = rest.partition("/")
        if want_folders:
            if isinstance(entry, BucketFolder) or deeper:
                names.add(first)
        elif isinstance(entry, BucketFile) and not deeper:
            names.add(first)
    return sorted(names)


def list_bucket_folders(bucket_id: str, path_prefix: str) -> list[str]:
    """Bucket version of `_list_repo_folders`: sorted direct child folder names; a missing folder returns `[]`; a missing bucket raises `RepoReadError`."""
    try:
        return _list(bucket_id, path_prefix, True)
    except BucketNotFoundError:
        # The bucket itself is missing or inaccessible: a failure, so backend can fall back.
        logger.error("Bucket %s not found.", bucket_id)
        raise RepoReadError(f"BucketNotFoundError listing {path_prefix}") from None
    except _MISSING:
        return []
    except Exception as e:
        logger.error("Error listing folders in bucket %s/%s: %s", bucket_id, path_prefix, type(e).__name__)
        raise RepoReadError(f"{type(e).__name__} listing {path_prefix}") from None


def list_bucket_files_in_folder(bucket_id: str, folder_path: str) -> list[str]:
    """Bucket version of `_list_repo_files_in_folder`: sorted direct child file names."""
    try:
        return _list(bucket_id, folder_path, False)
    except BucketNotFoundError:
        # The bucket itself is missing or inaccessible: a failure, so backend can fall back.
        logger.error("Bucket %s not found.", bucket_id)
        raise RepoReadError(f"BucketNotFoundError listing {folder_path}") from None
    except _MISSING:
        return []
    except Exception as e:
        logger.error("Error listing files in bucket %s/%s: %s", bucket_id, folder_path, type(e).__name__)
        raise RepoReadError(f"{type(e).__name__} listing {folder_path}") from None


def is_bucket_enabled() -> bool:
    """`True` when `HF_BUCKET_ID` is set and not empty."""
    return bool(get_settings().hf_bucket_id)


def dataset_url_to_path(url: str) -> str | None:
    """Path after `/resolve/main/` in a dataset-form URL, or `None`."""
    marker = "/resolve/main/"
    if not url or not url.startswith("https://huggingface.co/datasets/") or marker not in url:
        return None
    path = url.split(marker, 1)[1]
    return path or None


def bucket_file_url(bucket_id: str, path: str) -> str:
    """`https://huggingface.co/buckets/{bucket_id}/resolve/{path}` (tools and debugging only)."""
    return f"https://huggingface.co/buckets/{bucket_id}/resolve/{path.lstrip('/')}"


