# modules/storage.py
"""<PROJECT> storage helpers, now provided by the hf-datastore package.

Template shim. Copy this file over a project's old, copied ``storage.py`` so
existing ``from .storage import ...`` / ``storage.<name>`` code keeps working
while the real implementation lives in ``hf_datastore``.

Edit the three TODO blocks:
  1. ``__version__``: keep the old module's version string if anything reads it.
  2. Re-exports: keep only the names the project imports (``rg "storage\\."``).
  3. ``_configure_from_constants``: map the project's constants to env vars.

Why a shim instead of rewriting imports:
  * No call sites change, so the migration diff stays small and reviewable.
  * ``hf_hub_download``, ``HfApi`` and ``upload_folder`` stay attributes of this
    module and the package's dataset helpers call through them, so tests that
    monkeypatch ``storage.hf_hub_download`` or ``storage.HfApi`` still work.
  * Constants are mapped to env vars only when unset, so a real environment,
    ``.env`` or Space secret always wins and HF_BUCKET_ID /
    HF_DATASET_WRITE_CACHE routing is left alone.
"""
__version__ = "0.1.10"  # TODO 1: the old storage.py version, or drop it

import os
import sys
from pathlib import Path
from typing import Any

from huggingface_hub import HfApi, hf_hub_download, upload_folder  # noqa: F401
from huggingface_hub.hf_api import RepoFile, RepoFolder  # noqa: F401
from huggingface_hub.utils import EntryNotFoundError, RepositoryNotFoundError  # noqa: F401

import hf_datastore.dataset as _dataset
from hf_datastore import __version__ as HF_DATASTORE_VERSION  # noqa: F401

# TODO 2: keep only the names this project imports from storage.
from hf_datastore.backend import (  # noqa: F401
    _get_files_from_repo,
    _get_json_from_repo,
    _get_text_from_repo,
    _list_repo_files_in_folder,
    _list_repo_folders,
    _upload_json_to_repo,
    _upload_text_to_repo,
    upload_files_to_repo,
)
from hf_datastore.crypto import (  # noqa: F401
    DecryptionError,
    decrypt_text,
    derive_fernet_key,
    encrypt_text,
    get_issuer_keypair,
    get_verification_methods_registry,
    list_issuer_ids,
    store_issuer_keypair,
)
from hf_datastore.errors import STORAGE_UNAVAILABLE_USER_MSG, RepoReadError  # noqa: F401
from hf_datastore.permalink import generate_permalink, generate_permalink_from_urls  # noqa: F401
from hf_datastore.shortener import gen_full_url  # noqa: F401

# TODO 3: import the project's constants, for example:
# from .constants import HF_API_TOKEN, HF_REPO_ID, HF_REPO_ID_WORDLISTS, SHORTENER_JSON_FILE, upload_file_types
HF_API_TOKEN = None
HF_REPO_ID = None
HF_REPO_ID_WORDLISTS = None
SHORTENER_JSON_FILE = None
upload_file_types: list[str] = []


def _configure_from_constants() -> None:
    """Map project constants to hf-datastore settings without overriding existing env vars."""
    mapping = {
        "HF_REPO_ID": HF_REPO_ID,
        "HF_REPO_ID_PUBLIC": HF_REPO_ID_WORDLISTS,
        "SHORTENER_JSON_FILE": SHORTENER_JSON_FILE,
        "UPLOAD_FILE_TYPES": ",".join(upload_file_types),
    }
    if HF_API_TOKEN:
        mapping["HF_TOKEN"] = HF_API_TOKEN
    for name, value in mapping.items():
        if value and name not in os.environ:
            os.environ[name] = str(value)
    # Point the package at the project's .env so both read the same secrets
    # (for example SPACE_SIGNING_SECRET). Adjust the parents[] depth to reach
    # the project root from this file.
    if "HF_DATASTORE_ENV_FILE" not in os.environ and "HF_STORAGE_ENV_FILE" not in os.environ:
        os.environ["HF_DATASTORE_ENV_FILE"] = str(Path(__file__).resolve().parents[2] / ".env")


_configure_from_constants()


class _Forward:
    """Callable that forwards to this module's current attribute ``attr``.

    Looking the name up on every call means a test that monkeypatches
    ``storage.hf_hub_download`` (or ``storage.HfApi`` / ``storage.upload_folder``)
    is honored by the package's dataset helpers.
    """

    def __init__(self, attr: str) -> None:
        self._attr = attr

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        return getattr(sys.modules[__name__], self._attr)(*args, **kwargs)


_dataset.hf_hub_download = _Forward("hf_hub_download")
_dataset.HfApi = _Forward("HfApi")
_dataset.upload_folder = _Forward("upload_folder")
