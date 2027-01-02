"""Settings object and loader.

Precedence, highest first: explicit arguments to :func:`load_settings`,
:func:`configure`, environment variables, a ``.env`` file (read with
python-dotenv if installed; path from ``HF_DATASTORE_ENV_FILE``, default
``./.env``), an optional TOML file (``HF_DATASTORE_CONFIG``, or
``[tool.hf_datastore]`` in ``./pyproject.toml``), then defaults.

The earlier names ``HF_STORAGE_*``, ``hf_storage.toml`` and ``[tool.hf_storage]``
are still read as aliases when the ``HF_DATASTORE_*`` name is not set.

Tokens are never logged or written anywhere by this module.

Issuer-key secret (`resolve_issuer_secret`): `configure(issuer_secret=...)`, then
`HF_DATASTORE_ISSUER_SECRET` (environment, `.env`, TOML), then `SPACE_SIGNING_SECRET`
(environment, `.env`, TOML). Warning: changing or rotating ``SPACE_SIGNING_SECRET``, or running
locally with a different value than the Space has, makes issuer keys stored under the other value
undecryptable. Locally, set the same value the Space has if both read the same keys.
"""

from __future__ import annotations

import contextvars
import logging
import os
import threading
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field, fields, replace
from pathlib import Path
from typing import Any

from .errors import UnsafePathError

logger = logging.getLogger(__name__)

DEFAULT_MODEL_EXTENSIONS = frozenset({".glb", ".gltf", ".obj", ".ply"})
DEFAULT_IMAGE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".webp"})
DEFAULT_AUDIO_EXTENSIONS = frozenset({".mp3", ".wav", ".ogg", ".flac"})
DEFAULT_VIDEO_EXTENSIONS = frozenset({".mp4"})
DEFAULT_DOC_EXTENSIONS = frozenset({".json"})
# Same order as wrdler/modules/constants.py upload_file_types.
DEFAULT_UPLOAD_FILE_TYPES: tuple[str, ...] = (
    ".glb", ".gltf", ".obj", ".ply",
    ".png", ".jpg", ".jpeg", ".webp",
    ".mp3", ".wav", ".ogg", ".flac",
    ".mp4",
    ".json",
)
DEFAULT_PERMALINK_VIEWER_URL = "surn-3d-viewer.hf.space"

_TRUE = {"true", "1", "yes", "on"}
_FALSE = {"false", "0", "no", "off", ""}


def parse_bool(value: Any, default: bool = False) -> bool:
    """Parse ``true/false/1/0/yes/no`` (also ``on/off``). Unknown values give ``default``."""
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in _TRUE:
        return True
    if text in _FALSE:
        return False
    return default


@dataclass(frozen=True)
class Settings:
    """All package settings. Frozen; use :func:`dataclasses.replace` to change one."""

    hf_token: str | None = field(default=None, repr=False)
    hf_repo_id: str = "Surn/Storage"
    hf_repo_id_public: str | None = None
    hf_bucket_id: str | None = None
    dataset_write_cache: bool = False
    write_cache_flush_seconds: float = 30.0
    write_cache_max_files: int = 25
    bucket_fallback: bool = True
    bucket_write_fallback: bool = False
    shortener_json_file: str = "shortener.json"
    upload_file_types: tuple[str, ...] = DEFAULT_UPLOAD_FILE_TYPES
    model_extensions: frozenset[str] = DEFAULT_MODEL_EXTENSIONS
    image_extensions: frozenset[str] = DEFAULT_IMAGE_EXTENSIONS
    audio_extensions: frozenset[str] = DEFAULT_AUDIO_EXTENSIONS
    video_extensions: frozenset[str] = DEFAULT_VIDEO_EXTENSIONS
    doc_extensions: frozenset[str] = DEFAULT_DOC_EXTENSIONS
    permalink_viewer_url: str = DEFAULT_PERMALINK_VIEWER_URL
    tmpdir: str | None = None
    max_write_bytes: int | None = None
    mcp_private_repo: str | None = None
    mcp_public_repo: str | None = None
    mcp_auth_token: str | None = field(default=None, repr=False)
    mcp_path_prefixes: tuple[str, ...] = ()
    issuer_secret: str | None = field(default=None, repr=False)
    batch_read_workers: int = 8
    batch_reads: bool = True


# field name -> (environment variable names in priority order, kind)
_ENV_MAP: dict[str, tuple[tuple[str, ...], str]] = {
    "hf_token": (("HF_TOKEN", "HF_API_TOKEN"), "str"),
    "hf_repo_id": (("HF_REPO_ID",), "str"),
    "hf_repo_id_public": (("HF_REPO_ID_PUBLIC", "HF_REPO_ID_WORDLISTS"), "str"),
    "hf_bucket_id": (("HF_BUCKET_ID",), "str"),
    "dataset_write_cache": (("HF_DATASET_WRITE_CACHE",), "bool"),
    "write_cache_flush_seconds": (("HF_DATASET_WRITE_CACHE_FLUSH_SECONDS",), "float"),
    "write_cache_max_files": (("HF_DATASET_WRITE_CACHE_MAX_FILES",), "int"),
    "bucket_fallback": (("HF_DATASTORE_BUCKET_FALLBACK", "HF_STORAGE_BUCKET_FALLBACK"), "bool"),
    "bucket_write_fallback": (("HF_DATASTORE_BUCKET_WRITE_FALLBACK", "HF_STORAGE_BUCKET_WRITE_FALLBACK"), "bool"),
    "shortener_json_file": (("SHORTENER_JSON_FILE",), "str"),
    "upload_file_types": (("UPLOAD_FILE_TYPES",), "tuple"),
    "permalink_viewer_url": (("PERMALINK_VIEWER_URL",), "str"),
    "tmpdir": (("TMPDIR",), "str"),
    "max_write_bytes": (("HF_DATASTORE_MAX_WRITE_BYTES", "HF_STORAGE_MAX_WRITE_BYTES"), "int"),
    "mcp_private_repo": (("HF_DATASTORE_MCP_PRIVATE_REPO", "HF_STORAGE_MCP_PRIVATE_REPO"), "str"),
    "mcp_public_repo": (("HF_DATASTORE_MCP_PUBLIC_REPO", "HF_STORAGE_MCP_PUBLIC_REPO"), "str"),
    "mcp_auth_token": (("HF_DATASTORE_MCP_AUTH_TOKEN", "HF_STORAGE_MCP_AUTH_TOKEN"), "str"),
    "mcp_path_prefixes": (("HF_DATASTORE_MCP_PATH_PREFIXES", "HF_STORAGE_MCP_PATH_PREFIXES"), "tuple"),
    "issuer_secret": (("HF_DATASTORE_ISSUER_SECRET",), "str"),
    "batch_read_workers": (("HF_DATASTORE_BATCH_READ_WORKERS", "HF_STORAGE_BATCH_READ_WORKERS"), "int"),
    "batch_reads": (("HF_DATASTORE_BATCH_READS", "HF_STORAGE_BATCH_READS"), "bool"),
}

_configured: Settings | None = None
_lock = threading.Lock()


def configure(settings: Settings | None = None, **overrides: Any) -> Settings:
    """Set process-wide settings at startup. ``configure(None)`` clears them.

    ``overrides`` are applied on top of ``settings`` (or the current configured settings).
    Returns the effective settings.
    """
    global _configured
    with _lock:
        if settings is None and not overrides:
            _configured = None
        else:
            base = settings if settings is not None else (_configured or Settings())
            _configured = replace(base, **overrides) if overrides else base
    return get_settings()


def _coerce(kind: str, value: Any) -> Any:
    if kind == "bool":
        return parse_bool(value)
    if kind == "int":
        return int(value)
    if kind == "float":
        return float(value)
    if kind == "tuple":
        if isinstance(value, (list, tuple, set, frozenset)):
            return tuple(str(v).strip() for v in value if str(v).strip())
        return tuple(v.strip() for v in str(value).split(",") if v.strip())
    return str(value)


def _from_mapping(values: Mapping[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for name, (envs, kind) in _ENV_MAP.items():
        for env in envs:
            if env in values and values[env] is not None:
                raw = values[env]
                if kind == "str" and str(raw).strip() == "" and name == "hf_bucket_id":
                    out[name] = None
                    break
                try:
                    out[name] = _coerce(kind, raw)
                except (TypeError, ValueError):
                    logger.warning("Ignoring invalid value for setting %s", name)
                break
    return out


def _read_dotenv(environ: Mapping[str, str]) -> dict[str, Any]:
    path = environ.get("HF_DATASTORE_ENV_FILE") or environ.get("HF_STORAGE_ENV_FILE", ".env")
    if not Path(path).is_file():
        return {}
    try:
        from dotenv import dotenv_values
    except ImportError:
        logger.debug("python-dotenv is not installed; .env file not read")
        return {}
    return {k: v for k, v in dotenv_values(path).items() if v is not None}


def _read_toml(environ: Mapping[str, str]) -> dict[str, Any]:
    explicit = environ.get("HF_DATASTORE_CONFIG") or environ.get("HF_STORAGE_CONFIG")
    candidates = [explicit] if explicit else ["hf_datastore.toml", "hf_storage.toml", "pyproject.toml"]
    for cand in candidates:
        if not cand or not Path(cand).is_file():
            continue
        try:
            with open(cand, "rb") as f:
                data = tomllib.load(f)
        except (OSError, tomllib.TOMLDecodeError):
            logger.warning("Could not read TOML config %s", cand)
            continue
        if explicit and Path(cand).name != "pyproject.toml":
            tool = data.get("tool", {})
            section = (
                data.get("hf_datastore") or data.get("hf_storage")
                or tool.get("hf_datastore") or tool.get("hf_storage") or data
            )
        else:
            tool = data.get("tool", {})
            section = tool.get("hf_datastore") or tool.get("hf_storage", {})
        if isinstance(section, dict) and section:
            # TOML keys may be field names or environment variable names.
            normalized: dict[str, Any] = {}
            for name, (envs, _kind) in _ENV_MAP.items():
                if name in section:
                    normalized[envs[0]] = section[name]
                    continue
                for env in envs:
                    if env in section:
                        normalized[env] = section[env]
                        break
            return normalized
    return {}


def load_settings(environ: Mapping[str, str] | None = None, **overrides: Any) -> Settings:
    """Build settings from all sources. ``overrides`` are explicit arguments (highest).

    When ``environ`` is given, :func:`configure` is not applied (used by tests).
    """
    env: Mapping[str, str] = os.environ if environ is None else environ
    merged: dict[str, Any] = {}
    if environ is None:
        merged.update(_from_mapping(_read_toml(env)))
        merged.update(_from_mapping(_read_dotenv(env)))
    merged.update(_from_mapping(env))
    if environ is None and _configured is not None:
        for f in fields(_configured):
            merged[f.name] = getattr(_configured, f.name)
    for key, value in overrides.items():
        if value is not None:
            merged[key] = value
    return Settings(**merged)


def _nonempty(values: Mapping[str, Any], name: str) -> str | None:
    value = values.get(name)
    if value is None or str(value) == "":
        return None
    return str(value)


def resolve_issuer_secret() -> tuple[str | None, str | None]:
    """Issuer-key Fernet secret and the name of the source it came from.

    Precedence:
    1. ``configure(issuer_secret=...)`` (or a ``Settings`` passed to ``configure``) when that value is set.
    2. ``HF_DATASTORE_ISSUER_SECRET`` from the environment, then the ``.env`` file, then TOML.
    3. ``SPACE_SIGNING_SECRET`` (set automatically on Hugging Face Spaces; a local variable or
       ``.env`` entry of the same name also works), from the environment, then ``.env``, then TOML.

    Returns ``(None, None)`` when no source is set. The value is never logged.
    """
    if _configured is not None and _configured.issuer_secret:
        return _configured.issuer_secret, "configure()"
    env: Mapping[str, str] = os.environ
    dotenv = _read_dotenv(env)
    toml = _read_toml(env)
    for name in ("HF_DATASTORE_ISSUER_SECRET", "SPACE_SIGNING_SECRET"):
        for source, values in ((name, env), (f"{name} (.env)", dotenv), (f"{name} (TOML)", toml)):
            value = _nonempty(values, name)
            if value is not None:
                return value, source
    return None, None


def get_settings() -> Settings:
    """Current settings (re-read from the environment on every call)."""
    return load_settings()


_token_override: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "hf_datastore_token_override", default=None
)


def get_token(token: str | None = None) -> str | None:
    """Explicit token if given, else a scoped override (see :func:`use_token`), else ``HF_TOKEN`` / ``HF_API_TOKEN``."""
    if token:
        return token
    return _token_override.get() or get_settings().hf_token


def use_token(token: str | None):
    """Context manager: use ``token`` for Hub calls made inside the block (no effect if ``token`` is None)."""
    import contextlib

    @contextlib.contextmanager
    def _cm():
        if not token:
            yield
            return
        reset = _token_override.set(token)
        try:
            yield
        finally:
            _token_override.reset(reset)

    return _cm()


def tmp_dir() -> str:
    """Temp directory: ``TMPDIR`` setting, else the system temp dir (created if missing)."""
    import tempfile

    path = get_settings().tmpdir or tempfile.gettempdir()
    os.makedirs(path, exist_ok=True)
    return path


def validate_path(path: str | None, *, allow_empty: bool = False) -> str:
    """Return ``path`` if it is a safe repo-relative path, else raise :class:`UnsafePathError`.

    Rejects ``..`` segments, backslashes, ``%``, a leading ``/`` and NUL.
    """
    if path is None or str(path) == "":
        if allow_empty:
            return ""
        raise UnsafePathError("path is required")
    text = str(path)
    if text.startswith("/") or "\\" in text or "%" in text or "\x00" in text:
        raise UnsafePathError("unsafe path")
    if any(part == ".." for part in text.split("/")):
        raise UnsafePathError("unsafe path")
    return text


def check_write_size(size: int) -> None:
    """Raise :class:`ValueError` if ``size`` exceeds ``max_write_bytes`` (when set)."""
    cap = get_settings().max_write_bytes
    if cap is not None and size > cap:
        raise ValueError("write exceeds the configured size cap")
