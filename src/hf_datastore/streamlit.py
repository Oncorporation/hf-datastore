"""Streamlit helpers: load settings from `st.secrets` and cache reads.

Streamlit is imported lazily, so the core package never requires it. Install it
with `pip install hf-datastore[streamlit]`.

- `configure_from_secrets()`: copy known keys from `st.secrets` into `os.environ`
  once per process, without overwriting env vars that are already set.
- Cached reads (`st.cache_data`): `cached_get_json`, `cached_get_text`,
  `cached_list_folders`, `cached_list_files_in_folder`, `cached_get_files`.
  Same signatures and return shapes as the backend functions, plus `ttl`.
- `clear_cache()`: drop cached reads, all or by function.
- `safe_get_json()`: fail open with `st.warning` on `RepoReadError`.
- `write_json_and_clear()`, `write_text_and_clear()`: write, then clear the cache on success.

Never cache read-modify-write paths: read those with the uncached backend functions.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Iterable, Mapping
from typing import Any

from . import backend, config, write_queue
from .errors import RepoReadError

logger = logging.getLogger(__name__)

DEFAULT_CACHE_TTL = 300.0

# Secret names copied from st.secrets (plus HF_STORAGE_* aliases and HF_DATASET_WRITE_CACHE*).
SECRET_KEYS: tuple[str, ...] = (
    "HF_TOKEN",
    "HF_API_TOKEN",
    "HF_REPO_ID",
    "HF_REPO_ID_PUBLIC",
    "HF_REPO_ID_WORDLISTS",
    "HF_BUCKET_ID",
    "HF_DATASET_WRITE_CACHE",
    "HF_DATASET_WRITE_CACHE_FLUSH_SECONDS",
    "HF_DATASET_WRITE_CACHE_MAX_FILES",
    "SHORTENER_JSON_FILE",
    "UPLOAD_FILE_TYPES",
    "PERMALINK_VIEWER_URL",
    "HF_DATASTORE_BUCKET_FALLBACK",
    "HF_DATASTORE_BUCKET_WRITE_FALLBACK",
    "HF_DATASTORE_MAX_WRITE_BYTES",
    "HF_DATASTORE_MCP_PRIVATE_REPO",
    "HF_DATASTORE_MCP_PUBLIC_REPO",
    "HF_DATASTORE_MCP_AUTH_TOKEN",
    "HF_DATASTORE_MCP_PATH_PREFIXES",
    "HF_DATASTORE_MCP_TRUST_LOCAL",
    "HF_DATASTORE_ISSUER_SECRET",
    "HF_DATASTORE_STREAMLIT_CACHE_TTL",
    "HF_STORAGE_BUCKET_FALLBACK",
    "HF_STORAGE_BUCKET_WRITE_FALLBACK",
    "HF_STORAGE_MAX_WRITE_BYTES",
    "HF_STORAGE_MCP_PRIVATE_REPO",
    "HF_STORAGE_MCP_PUBLIC_REPO",
    "HF_STORAGE_MCP_AUTH_TOKEN",
    "HF_STORAGE_MCP_PATH_PREFIXES",
    "HF_STORAGE_MCP_TRUST_LOCAL",
)

_MISSING_STREAMLIT = "Streamlit is not installed. Install it with: pip install hf-datastore[streamlit]"


def _st() -> Any:
    try:
        import streamlit
    except ImportError:
        raise ImportError(_MISSING_STREAMLIT) from None
    return streamlit


def cache_ttl() -> float:
    """Default cache TTL in seconds: `HF_DATASTORE_STREAMLIT_CACHE_TTL`, else 300."""
    raw = os.environ.get("HF_DATASTORE_STREAMLIT_CACHE_TTL")
    if raw is None or raw.strip() == "":
        return DEFAULT_CACHE_TTL
    try:
        return float(raw)
    except ValueError:
        logger.warning("Ignoring invalid HF_DATASTORE_STREAMLIT_CACHE_TTL")
        return DEFAULT_CACHE_TTL


# ---------------------------------------------------------------------------
# secrets
# ---------------------------------------------------------------------------
def _flatten(secrets: Any, prefix: str | None) -> dict[str, Any]:
    """Top-level scalar keys, plus keys inside sections (section prefix stripped when `prefix` is given)."""
    source = secrets
    if prefix:
        try:
            source = secrets[prefix]
        except Exception:
            source = secrets
    out: dict[str, Any] = {}
    try:
        items = dict(source).items()
    except Exception:
        return out
    for key, value in items:
        if isinstance(value, Mapping) or hasattr(value, "items"):
            if prefix and source is secrets:
                continue
            for sub_key, sub_value in dict(value).items():
                if not (isinstance(sub_value, Mapping) or hasattr(sub_value, "items")):
                    out.setdefault(str(sub_key), sub_value)
        else:
            out[str(key)] = value
    return out


def _apply_secrets(keys: tuple[str, ...] | None, prefix: str | None, override: bool) -> tuple[str, ...]:
    st = _st()
    try:
        flat = _flatten(st.secrets, prefix)
    except Exception as e:  # no secrets.toml, parse error, ...
        logger.debug("Streamlit secrets not available: %s", type(e).__name__)
        return ()
    wanted = set(keys) if keys is not None else set(SECRET_KEYS)
    applied: list[str] = []
    for key, value in flat.items():
        if key not in wanted or value is None:
            continue
        if key in os.environ and not override:
            continue
        if isinstance(value, (list, tuple)):
            os.environ[key] = ",".join(str(v) for v in value)
        elif isinstance(value, bool):
            os.environ[key] = "true" if value else "false"
        else:
            os.environ[key] = str(value)
        applied.append(key)
    if applied:
        logger.info("Loaded %d setting(s) from Streamlit secrets: %s", len(applied), ", ".join(sorted(applied)))
    return tuple(sorted(applied))


_secrets_runner: Any = None


def configure_from_secrets(
    keys: Iterable[str] | None = None,
    prefix: str | None = None,
    override: bool = False,
) -> tuple[str, ...]:
    """Copy hf-datastore settings from `st.secrets` into the environment, once per process.

    Args:
        keys: Secret names to copy. Default: the known hf-datastore names (`SECRET_KEYS`).
        prefix: Name of a `st.secrets` section that holds the keys, for example
            `prefix="hf"` for a `[hf]` table. Without it, top-level keys and keys
            inside any section are used.
        override: Replace env vars that are already set. Default `False`.

    Returns:
        The names of the env vars that were set (never the values).

    Values go into `os.environ`, which is below explicit arguments and
    `configure()` in the precedence order. A missing `secrets.toml` does nothing.
    The result is cached with `st.cache_resource`, so later calls in the same
    process do nothing.
    """
    global _secrets_runner
    st = _st()
    if _secrets_runner is None:
        _secrets_runner = st.cache_resource(show_spinner=False)(_apply_secrets)
    return tuple(_secrets_runner(tuple(keys) if keys is not None else None, prefix, override))


# ---------------------------------------------------------------------------
# cached reads
# ---------------------------------------------------------------------------
_CACHE_FUNCS = (
    "cached_get_json",
    "cached_get_json_many",
    "cached_get_text",
    "cached_list_folders",
    "cached_list_files_in_folder",
    "cached_get_files",
)
_caches: dict[tuple[str, float | None], Any] = {}


def _cached(name: str, fn: Any, ttl: float | None) -> Any:
    effective = cache_ttl() if ttl is None else ttl
    key = (name, effective)
    if key not in _caches:
        st = _st()
        _caches[key] = st.cache_data(ttl=effective, show_spinner=False)(fn)
    return _caches[key]


def _queue_has(repo_id: str, repo_type: str, path: str | None = None, folder: str | None = None) -> bool:
    """True when the write queue holds `path`, or anything under `folder`."""
    if backend.select_backend(repo_id) != backend.QUEUE:
        return False
    paths = write_queue.get_queue().paths(repo_id, repo_type)
    if path is not None:
        return path in paths
    base = (folder or "").strip("/")
    base = base + "/" if base else ""
    return any(p.strip("/").startswith(base) for p in paths)


def _read_json(repo_id: str, json_file_name: str, repo_type: str = "dataset") -> Any:
    return backend._get_json_from_repo(repo_id, json_file_name, repo_type)


def _read_json_many(
    repo_id: str, paths: tuple[str, ...], repo_type: str = "dataset", max_workers: int | None = None
) -> dict[str, Any]:
    return backend._get_json_many_from_repo(repo_id, paths, repo_type, max_workers)


def _read_text(repo_id: str, file_name: str, repo_type: str = "dataset", _token: str | None = None) -> str | None:
    return backend._get_text_from_repo(repo_id, file_name, repo_type, _token)


def _read_folders(repo_id: str, path_prefix: str, repo_type: str = "dataset") -> list[str]:
    return list(backend._list_repo_folders(repo_id, path_prefix, repo_type))


def _read_files_in_folder(repo_id: str, folder_path: str, repo_type: str = "dataset") -> list[str]:
    return list(backend._list_repo_files_in_folder(repo_id, folder_path, repo_type))


def _read_file(repo_id: str, file_name: str, repo_type: str = "dataset") -> bytes | None:
    """Download through the backend and return the bytes (the local copy is removed)."""
    local = backend._get_files_from_repo(repo_id, file_name, repo_type)
    if not local:
        return None
    try:
        with open(local, "rb") as f:
            return f.read()
    except OSError:
        return None


def cached_get_json(repo_id, json_file_name, repo_type="dataset", *, ttl: float | None = None):
    """Cached `_get_json_from_repo`. Same return shape and `RepoReadError` contract.

    Bypasses the cache when the write queue holds this path, so queued writes are visible.
    """
    _st()
    if _queue_has(repo_id, repo_type, path=json_file_name):
        return _read_json(repo_id, json_file_name, repo_type)
    return _cached("cached_get_json", _read_json, ttl)(repo_id, json_file_name, repo_type)


def cached_get_json_many(
    repo_id: str,
    paths: Iterable[str],
    repo_type: str = "dataset",
    max_workers: int | None = None,
    *,
    ttl: float | None = None,
) -> dict[str, Any]:
    """Cached `_get_json_many_from_repo`. Same return shape and `RepoReadError` contract.

    Bypasses the cache when the write queue holds any of `paths`, so queued writes are visible.
    """
    _st()
    wanted = tuple(dict.fromkeys(paths))
    if any(_queue_has(repo_id, repo_type, path=path) for path in wanted):
        return _read_json_many(repo_id, wanted, repo_type, max_workers)
    return dict(_cached("cached_get_json_many", _read_json_many, ttl)(repo_id, wanted, repo_type, max_workers))


def cached_get_text(repo_id, file_name, repo_type="dataset", token=None, *, ttl: float | None = None):
    """Cached `_get_text_from_repo`. The token is not part of the cache key."""
    _st()
    return _cached("cached_get_text", _read_text, ttl)(repo_id, file_name, repo_type, _token=token)


def cached_list_folders(repo_id: str, path_prefix: str, repo_type: str = "dataset", *, ttl: float | None = None):
    """Cached `_list_repo_folders`. Bypasses the cache when the queue holds anything under `path_prefix`."""
    _st()
    if _queue_has(repo_id, repo_type, folder=path_prefix):
        return _read_folders(repo_id, path_prefix, repo_type)
    return list(_cached("cached_list_folders", _read_folders, ttl)(repo_id, path_prefix, repo_type))


def cached_list_files_in_folder(
    repo_id: str, folder_path: str, repo_type: str = "dataset", *, ttl: float | None = None
):
    """Cached `_list_repo_files_in_folder`. Bypasses the cache when the queue holds anything under `folder_path`."""
    _st()
    if _queue_has(repo_id, repo_type, folder=folder_path):
        return _read_files_in_folder(repo_id, folder_path, repo_type)
    return list(_cached("cached_list_files_in_folder", _read_files_in_folder, ttl)(repo_id, folder_path, repo_type))


def cached_get_files(repo_id, file_name, repo_type="dataset", *, ttl: float | None = None) -> str | None:
    """Cached `_get_files_from_repo`.

    The bytes are cached, and each call writes them to a new temp file and
    returns its path, like the uncached function. Returns `None` when the
    uncached function would.
    """
    import tempfile

    _st()
    if _queue_has(repo_id, repo_type, path=file_name):
        data = _read_file(repo_id, file_name, repo_type)
    else:
        data = _cached("cached_get_files", _read_file, ttl)(repo_id, file_name, repo_type)
    if data is None:
        return None
    fd, local = tempfile.mkstemp(dir=config.tmp_dir(), suffix=os.path.splitext(file_name)[1])
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    return local


def clear_cache(functions: str | Iterable[str] | None = None) -> None:
    """Clear cached reads: all of them, or only the named ones (for example `"cached_get_json"`).

    Call it after a write that changes a cached file or listing. Backend write
    helpers never call it.
    """
    if functions is None:
        names = set(_CACHE_FUNCS)
    elif isinstance(functions, str):
        names = {functions}
    else:
        names = set(functions)
    unknown = names - set(_CACHE_FUNCS)
    if unknown:
        raise ValueError(f"unknown cached function(s): {', '.join(sorted(unknown))}")
    for (name, _ttl), cached in _caches.items():
        if name in names:
            cached.clear()


# ---------------------------------------------------------------------------
# fail-open and convenience writes
# ---------------------------------------------------------------------------
def safe_get_json(
    repo_id,
    json_file_name,
    repo_type="dataset",
    default: Any = None,
    *,
    cached: bool = True,
    message: str | None = None,
) -> Any:
    """Read JSON; on `RepoReadError` show `st.warning` and return `default`.

    Uses `cached_get_json` unless `cached=False`. A missing file returns `[]`,
    as the backend does.
    """
    st = _st()
    reader = cached_get_json if cached else backend._get_json_from_repo
    try:
        return reader(repo_id, json_file_name, repo_type)
    except RepoReadError as e:
        logger.warning("Storage read failed for %s: %s", json_file_name, e)
        st.warning(message or backend_unavailable_message())
        return default


def backend_unavailable_message() -> str:
    from .errors import STORAGE_UNAVAILABLE_USER_MSG

    return STORAGE_UNAVAILABLE_USER_MSG


def write_json_and_clear(data, repo_id, json_file_name, repo_type="dataset") -> bool:
    """`_upload_json_to_repo`, then `clear_cache()` if the write succeeded."""
    ok = backend._upload_json_to_repo(data, repo_id, json_file_name, repo_type)
    if ok:
        clear_cache()
    return bool(ok)


def write_text_and_clear(text, repo_id, file_name, repo_type="dataset", commit_message=None, token=None) -> bool:
    """`_upload_text_to_repo`, then `clear_cache()` if the write succeeded."""
    ok = backend._upload_text_to_repo(text, repo_id, file_name, repo_type, commit_message, token)
    if ok:
        clear_cache()
    return bool(ok)


__all__ = [
    "DEFAULT_CACHE_TTL",
    "SECRET_KEYS",
    "cache_ttl",
    "cached_get_files",
    "cached_get_json",
    "cached_get_text",
    "cached_list_files_in_folder",
    "cached_list_folders",
    "clear_cache",
    "configure_from_secrets",
    "safe_get_json",
    "write_json_and_clear",
    "write_text_and_clear",
]
