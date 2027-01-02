# Changelog

## 0.2.2 (2027-01-01)

- Added opt-in batched JSON reads: `backend._get_json_many_from_repo(repo_id, paths, repo_type="dataset", max_workers=None)` and `bucket.get_json_many_from_bucket(bucket_id, paths, token=None)`, plus Streamlit `cached_get_json_many`. The bucket route fetches all paths in one `download_bucket_files` call; the dataset route uses a thread pool. New settings `HF_DATASTORE_BATCH_READ_WORKERS` (default 8, `1` = sequential) and `HF_DATASTORE_BATCH_READS` (default true; `false` reads one file at a time). Single-file functions are unchanged.
- Add `templates/storage_shim.py`, a drop-in shim for projects migrating from a copied `storage.py`, and explain it in SKILL.md and README.
- README: animated data-flow diagram in a new "How it works" section.

## 0.2.1 (2026-12-31)

First public release on PyPI. (The `v0.2.0` tag was never published: its release build failed on an outdated version test.)

## 0.2.0 (2026-12-31)

- Issuer keys: the Fernet secret now resolves as `configure(issuer_secret=...)`, then `HF_DATASTORE_ISSUER_SECRET` (env, `.env`, TOML), then `SPACE_SIGNING_SECRET` (env, `.env`, TOML). The source is logged at debug level by name only. If neither is set, `store_issuer_keypair` still returns `False` and writes nothing, and the error names both variables. Warning: changing `SPACE_SIGNING_SECRET`, or using a different local value than the Space, makes keys stored under the other value undecryptable.

- Bucket writes: after a failed write, `bucket.py` checks once with `bucket_info` whether the bucket exists. If it is missing or inaccessible, it logs `Bucket <id> not found (or no access)`. Return values are unchanged. New helper `bucket_exists(bucket_id, token=None) -> bool`.

- Fixed `bucket.py`: a missing or inaccessible bucket (`BucketNotFoundError`) on a JSON read or a listing was treated as a missing file and returned `[]`, so `backend` never fell back to the dataset. It now raises `RepoReadError`. A missing file still returns the empty result.
- Added opt-in live integration tests in `tests/integration/` (skipped unless `HF_DATASTORE_INTEGRATION=1`; ids from `HF_DATASTORE_IT_DATASET` and `HF_DATASTORE_IT_BUCKET`).

- Added `hf_datastore.streamlit` (extra `streamlit`): `configure_from_secrets`, cached reads (`cached_get_json`, `cached_get_text`, `cached_list_folders`, `cached_list_files_in_folder`, `cached_get_files`) with `HF_DATASTORE_STREAMLIT_CACHE_TTL` (default 300 s), `clear_cache`, `safe_get_json`, `write_json_and_clear` and `write_text_and_clear`.

- Issuer keys: `store_issuer_keypair` now writes new private keys with Fernet (HKDF-derived from `HF_DATASTORE_ISSUER_SECRET`, `encryption_method` = `fernet_hkdf`). `get_issuer_keypair` reads both Fernet and legacy `basic_xor` files; the XOR helpers are deprecated and read-only. New `migrate_issuer_keys(repo_id=None, issuer_ids=None, dry_run=True, token=None)` re-encrypts legacy keys as Fernet.
- MCP server: local stdio is trusted by default (`HF_DATASTORE_MCP_TRUST_LOCAL`, default true, alias `HF_STORAGE_MCP_TRUST_LOCAL`). HTTP/SSE and Gradio Space modes still require the bearer token for private tools.
- Docs: bucket read fallback happens only on failures, never for missing files; path and size checks stay off for legacy dataset writes.

- Renamed the package to `hf-datastore` (import `hf_datastore`). `HF_STORAGE_*` env vars became `HF_DATASTORE_*`, and `[tool.hf_storage]` became `[tool.hf_datastore]`; the old names are still read as aliases. License: MIT.

First local draft.

- Ported the dataset helpers from Wrdler `storage.py` 0.1.10 into `dataset.py`.
- Added `bucket.py` from the `storage_bucket.md` spec (no `storage_bucket.py` exists yet).
- Added `config`, `errors`, `write_queue`, `backend` (selection, queue overlay, bucket failure fallback), `shortener`, `permalink`, `crypto`, `sync` and an optional `mcp_server`.
- Tests mock `HfApi`, `hf_hub_download` and the bucket calls; no network.
