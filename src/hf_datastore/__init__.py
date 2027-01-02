"""Shared, modular Hugging Face storage package.

Caller-facing storage functions are the routed versions from
:mod:`hf_datastore.backend`, with the same names, signatures and return shapes as
Wrdler `wrdler/modules/storage.py` 0.1.10.
"""

from __future__ import annotations

from . import backend, bucket, config, crypto, dataset, permalink, shortener, sync, write_queue
from .backend import (
    _get_files_from_repo,
    _get_json_from_repo,
    _get_json_many_from_repo,
    _get_text_from_repo,
    _list_repo_files_in_folder,
    _list_repo_folders,
    _upload_json_to_repo,
    _upload_text_to_repo,
    select_backend,
    upload_files_to_repo,
)
from .bucket import (
    bucket_exists,
    bucket_file_url,
    dataset_url_to_path,
    get_files_from_bucket,
    get_json_from_bucket,
    get_json_many_from_bucket,
    get_text_from_bucket,
    is_bucket_enabled,
    list_bucket_files_in_folder,
    list_bucket_folders,
    upload_files_to_bucket,
    upload_json_to_bucket,
    upload_text_to_bucket,
)
from .config import Settings, configure, get_settings, load_settings
from .crypto import (
    _decrypt_private_key,
    _encrypt_private_key,
    _update_verification_methods_registry,
    decrypt_text,
    derive_fernet_key,
    encrypt_text,
    get_issuer_keypair,
    get_verification_methods_registry,
    list_issuer_ids,
    migrate_issuer_keys,
    store_issuer_keypair,
)
from .errors import (
    STORAGE_UNAVAILABLE_USER_MSG,
    DecryptionError,
    RepoReadError,
    StorageWriteError,
    UnsafePathError,
)
from .permalink import generate_permalink, generate_permalink_from_urls
from .shortener import _add_url_to_json, _find_url_in_json, _generate_short_id, gen_full_url
from .sync import snapshot_bucket_to_dataset, sync_bucket_from_dataset, verify_sync
from .write_queue import (
    flush_uploads,
    get_queued_json,
    merge_queued_files,
    merge_queued_folders,
    queue_files_upload,
    queue_json_upload,
)

__version__ = "0.2.2"

__all__ = [
    "STORAGE_UNAVAILABLE_USER_MSG",
    "DecryptionError",
    "RepoReadError",
    "Settings",
    "StorageWriteError",
    "UnsafePathError",
    "__version__",
    "_add_url_to_json",
    "_decrypt_private_key",
    "_encrypt_private_key",
    "_find_url_in_json",
    "_generate_short_id",
    "_get_files_from_repo",
    "_get_json_from_repo",
    "_get_json_many_from_repo",
    "_get_text_from_repo",
    "_list_repo_files_in_folder",
    "_list_repo_folders",
    "_update_verification_methods_registry",
    "_upload_json_to_repo",
    "_upload_text_to_repo",
    "backend",
    "bucket",
    "bucket_exists",
    "bucket_file_url",
    "config",
    "configure",
    "crypto",
    "dataset",
    "dataset_url_to_path",
    "decrypt_text",
    "derive_fernet_key",
    "encrypt_text",
    "flush_uploads",
    "gen_full_url",
    "generate_permalink",
    "generate_permalink_from_urls",
    "get_files_from_bucket",
    "get_issuer_keypair",
    "get_json_from_bucket",
    "get_json_many_from_bucket",
    "get_queued_json",
    "get_settings",
    "get_text_from_bucket",
    "get_verification_methods_registry",
    "is_bucket_enabled",
    "list_bucket_files_in_folder",
    "list_bucket_folders",
    "list_issuer_ids",
    "migrate_issuer_keys",
    "load_settings",
    "merge_queued_files",
    "merge_queued_folders",
    "permalink",
    "queue_files_upload",
    "queue_json_upload",
    "select_backend",
    "shortener",
    "snapshot_bucket_to_dataset",
    "store_issuer_keypair",
    "sync",
    "sync_bucket_from_dataset",
    "upload_files_to_bucket",
    "upload_files_to_repo",
    "upload_json_to_bucket",
    "upload_text_to_bucket",
    "verify_sync",
    "write_queue",
]


def __getattr__(name: str):  # legacy modules exposed these constants
    if name == "HF_REPO_ID":
        return get_settings().hf_repo_id
    if name == "SHORTENER_JSON_FILE":
        return get_settings().shortener_json_file
    if name in ("HF_API_TOKEN", "HF_TOKEN"):
        return get_settings().hf_token
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
