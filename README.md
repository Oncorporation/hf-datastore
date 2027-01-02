# hf-datastore

![hf-datastore](https://raw.githubusercontent.com/Oncorporation/hf-datastore/master/images/hf_datastore.png)


Shared, modular Hugging Face storage package for Charles Fettinger's projects (Wrdler, BattleWords, HexaGrid, Unlimited Music Gen and others).

Status: version `0.2.2`, published on PyPI as `hf-datastore`. Distribution name `hf-datastore`, import name `hf_datastore`. Repository: https://github.com/Oncorporation/hf-datastore

## How it works

![hf-datastore data flow](https://raw.githubusercontent.com/Oncorporation/hf-datastore/master/images/hf_datastore_dataflow.gif)

hf-datastore runs inside your app. Mobile and web clients call your app's API, and AI agents call the optional MCP server. Both go through one backend selector, which sends writes to the write queue (batched into one dataset commit), to the Storage Bucket when `HF_BUCKET_ID` is set, or to the private dataset by default and as the fallback. The public dataset is read-only. Sync seeds or repairs the bucket from the private dataset and takes a daily snapshot back. Crypto (Fernet) and the URL shortener are helpers the selector uses.

Static version: [images/hf_datastore_architecture.png](https://github.com/Oncorporation/hf-datastore/blob/master/images/hf_datastore_architecture.png)

## For AI agents

[SKILL.md](SKILL.md) explains how AI agents and harnesses (Claude Code, Cursor, Codex, Grok Bot, Hermes, MCP clients) install, configure and use hf-datastore.

## Origin

- `dataset.py` is a port of Wrdler `wrdler/modules/storage.py` version 0.1.10 (dataset reads, writes, uploads and listings). Behavior and error contract are unchanged, and there is no routing in it.
- `bucket.py` is written from the spec `wrdler/modules/storage_bucket.md`. `storage_bucket.py` does not exist in Wrdler yet.
- `write_queue.py` and the routing in `backend.py` follow the "Planned 0.2.0" section of `wrdler/modules/storage.md`.

## Modules

| Module | Responsibility |
|---|---|
| `config.py` | `Settings`, `configure()`, `load_settings()`; explicit args > `configure()` > env > `.env` > TOML > defaults. |
| `errors.py` | `RepoReadError`, `DecryptionError`, `StorageWriteError`, `UnsafePathError`, `STORAGE_UNAVAILABLE_USER_MSG`. |
| `dataset.py` | Per-commit dataset functions (`upload_files_to_repo`, `_get_json_from_repo`, ...). |
| `bucket.py` | Storage Bucket versions (`upload_files_to_bucket`, `get_json_from_bucket`, ...). |
| `write_queue.py` | In-memory write queue flushed with `create_commit`, read overlay, `atexit` flush. |
| `backend.py` | The only selector. Caller-facing functions with the legacy names route to dataset, queue or bucket. |
| `shortener.py` | `gen_full_url` and helpers, through `backend`. |
| `permalink.py` | 3D viewer permalinks; viewer host from `PERMALINK_VIEWER_URL`. |
| `crypto.py` | Fernet with HKDF-SHA256, issuer keypairs (Fernet for new keys, legacy XOR read-only), `migrate_issuer_keys`, legacy XOR (deprecated). |
| `sync.py` | `sync_bucket_from_dataset`, `snapshot_bucket_to_dataset`, `verify_sync`, `replay_resync`. |
| `mcp_server.py` | Optional MCP server (stdio or Gradio Space), allowlist of one private and one public dataset. |

`import hf_datastore` gives the routed functions. Use `hf_datastore.dataset` or `hf_datastore.bucket` to call one backend directly.

## Backend selection

For calls whose `repo_id` equals `HF_REPO_ID`:

1. `HF_DATASET_WRITE_CACHE=true`: write queue, flushed with `create_commit` to the dataset. Overrides `HF_BUCKET_ID` (one warning if both are set). Reads check the queue first.
2. Otherwise `HF_BUCKET_ID` set: bucket.
3. Otherwise: dataset.

Any other repo (for example `Surn/WordLists`) always uses the dataset.

Bucket reads that fail (network, auth, outage) fall back to the dataset (`HF_DATASTORE_BUCKET_FALLBACK`, default true). A file that is merely missing in the bucket returns the normal empty result and does not fall back. A failed bucket write returns the normal failure value unless `HF_DATASTORE_BUCKET_WRITE_FALLBACK=true`, which writes to the dataset and records the path for `sync.replay_resync`.

### Batched JSON reads (opt-in)

`_get_json_many_from_repo(repo_id, paths, repo_type="dataset", max_workers=None)` reads several JSON files and returns `{path: value}`, one entry per distinct path in the order given. Each value follows the single-file contract (missing is `[]`; a failure raises `RepoReadError` for the whole call). Routing is the same as `_get_json_from_repo`: queued writes overlay first, the bucket is used when `HF_BUCKET_ID` is set, and any other repo uses the dataset. On the bucket route all paths are fetched with one `download_bucket_files` call, which resolves them with a single `paths-info` request (per 1000 paths) instead of three round trips per file. If that bucket read fails, the paths are read from the dataset when fallback is on; files merely missing in the bucket stay `[]`. On the dataset route the existing single-file dataset function runs in a thread pool. The single-file functions are unchanged; batching only happens when you call the batch function.

- `bucket.get_json_many_from_bucket(bucket_id, paths, token=None)` is the bucket-only version.
- `HF_DATASTORE_BATCH_READ_WORKERS` (default 8, alias `HF_STORAGE_BATCH_READ_WORKERS`) sets the dataset thread pool size when `max_workers` is `None`. `1` reads sequentially, and on the bucket route it also reads one file at a time.
- `HF_DATASTORE_BATCH_READS=false` (default true, alias `HF_STORAGE_BATCH_READS`) is a kill switch: the batch functions read every path one at a time with the single-file functions.
- Streamlit: `hf_datastore.streamlit.cached_get_json_many(repo_id, paths, repo_type="dataset", max_workers=None, *, ttl=None)` caches the result like `cached_get_json`, and bypasses the cache when the write queue holds any of the paths.

## Security checks

Path and size checks (no `..`, backslash, `%` or leading `/`; `HF_DATASTORE_MAX_WRITE_BYTES`) apply to bucket writes, queued writes and the MCP server. They stay OFF for the legacy dataset writes, so those behave exactly as in `storage.py` 0.1.10.

## Issuer keys

`store_issuer_keypair` writes new issuer private keys encrypted with Fernet. The Fernet key is derived with HKDF-SHA256 from the issuer secret, using a salt and info reserved for issuer keys (different from the salt and info Wrdler uses for `users.csv`, so the derived keys never collide even when both use `SPACE_SIGNING_SECRET`). The issuer secret is resolved in this order: `configure(issuer_secret=...)`; then `HF_DATASTORE_ISSUER_SECRET` (environment, `.env` or TOML); then `SPACE_SIGNING_SECRET`, which Hugging Face sets on every Space and which can also be set locally, including in `.env`. At debug level the package logs which source was used, by name only, never the value. The stored `private_key.json` keeps the legacy fields and sets `encryption_method` to `fernet_hkdf`. If neither variable is set, `store_issuer_keypair` returns `False` and writes nothing, and the error names both variables.

Warning: changing or rotating `SPACE_SIGNING_SECRET`, or running locally with a different value than the Space has, makes issuer keys stored under the other value undecryptable. Locally, set the same value the Space has if both read the same keys.

`get_issuer_keypair` reads both formats. It uses `encryption_method` to tell them apart (`basic_xor` is legacy; a file without the field is treated as Fernet only if the value starts with `gAAAAA`). Legacy XOR decryption is deprecated and kept only for reading old files. If a Fernet key cannot be decrypted (wrong or missing secret), it returns `(None, None)`.

### Migrating issuer keys

`migrate_issuer_keys(repo_id=None, issuer_ids=None, dry_run=True, token=None)` re-encrypts legacy XOR issuer keys as Fernet.

- `dry_run=True` (the default) only reports what would change.
- `issuer_ids=None` migrates every issuer listed in `keys/global/verification_methods.json`.
- It returns `{"dry_run": ..., "migrated": [...], "already_fernet": [...], "failed": [...], "errors": {...}}`.
- Only `encrypted_private_key` and `encryption_method` in each `private_key.json` change. The other fields, `public_key.json` and the verification-methods registry stay as they are.
- Each migrated key is decrypted again and compared before it is written.
- Set the issuer secret (`HF_DATASTORE_ISSUER_SECRET` or `SPACE_SIGNING_SECRET`) first and keep it: changing it makes the Fernet keys unreadable.

```python
from hf_datastore import migrate_issuer_keys

print(migrate_issuer_keys())               # dry run: report only
print(migrate_issuer_keys(dry_run=False))  # re-encrypt legacy keys
```

## MCP server auth

Local stdio (`hf-datastore-mcp`) trusts the local process by default. Set `HF_DATASTORE_MCP_TRUST_LOCAL=false` (alias `HF_STORAGE_MCP_TRUST_LOCAL`) to require the bearer token there too. HTTP/SSE transports and the Gradio Space mode always require the bearer token for private-dataset tools, and `HF_DATASTORE_MCP_AUTH_TOKEN` must be set there.

## Streamlit

`hf_datastore.streamlit` (extra `streamlit`) loads settings from `st.secrets` and caches reads. Streamlit is imported only when one of its functions is called; if it is missing, the call raises `ImportError` suggesting `pip install hf-datastore[streamlit]`.

- `configure_from_secrets(keys=None, prefix=None, override=False)` copies known keys from `st.secrets` into `os.environ`, once per process (`st.cache_resource`). It does not overwrite env vars that are already set unless `override=True`, so explicit arguments, `configure()` and existing env vars keep precedence. A missing `secrets.toml` does nothing. Values are never logged.
- Cached reads with `st.cache_data`: `cached_get_json`, `cached_get_text`, `cached_list_folders`, `cached_list_files_in_folder`, `cached_get_files`. They have the same signatures and return shapes as the backend functions, plus a keyword-only `ttl` (default `HF_DATASTORE_STREAMLIT_CACHE_TTL`, 300 seconds). The `token` argument of `cached_get_text` is not part of the cache key. `cached_get_files` caches the bytes and returns a new temp file path on each call. Errors are not cached.
- `clear_cache(functions=None)` clears all cached reads or only the named ones. Backend writes never clear the cache; call it after a write that changes a cached file or listing, or use `write_json_and_clear` / `write_text_and_clear`.
- `safe_get_json(..., default=None)` returns `default` and shows `st.warning` on `RepoReadError`.
- Never use the cached reads for read-modify-write paths; read those with the uncached backend functions.
- Write queue: `cached_get_json`, `cached_list_folders`, `cached_list_files_in_folder` and `cached_get_files` bypass the cache when the queue holds the path (or anything under the listed folder), so queued writes stay visible. `cached_get_text` does not need this, because text writes are not queued.

## Planned: time-series module

A `timeseries` module is in specification development and is not part of the package yet. The working direction:

- Append-only Parquet chunks in a Storage Bucket, partitioned by series and time (for example `ts/{series}/date=YYYY-MM-DD/hour=HH/{id}.parquet`), so nothing is rewritten in place.
- Buffered writes flushed every N seconds or rows, reusing the write queue, plus a compaction step that merges small chunks into daily files.
- Queries through DuckDB or Polars (`query(series, start, end)`), as an optional extra (`hf-datastore[timeseries]`).
- Daily snapshots to a dataset for version history, reusing `sync`.

Open questions before implementation: first data source, write rate, query range, and whether DuckDB can read bucket paths directly. Feedback is welcome in the issues.

## Install and develop

```bash
uv sync
uv run pytest
uv run ruff check .
uv run mypy
```

Extras: `dotenv`, `mcp`, `gradio`, `streamlit`.

## Troubleshooting

### `RecursionError` on every Hub call (Windows)

Symptom: every read or listing fails within milliseconds and the log shows `Error listing folders in <repo>/<path>: RecursionError`. The traceback ends in `ssl.py` `verify_mode` repeating until the recursion limit.

Cause: the `pip-system-certs` package installs a `pip_system_certs.pth` file that patches `ssl.SSLContext` with pip's bundled copy of `truststore` every time Python starts. `huggingface_hub` 2.x uses `httpx2`, which brings in the standalone `truststore`, and the two patches call each other. `huggingface_hub` 0.x used `requests`, so the problem only shows up after upgrading. It is not caused by your token or repo type.

Check: `py -c "import ssl; print(ssl.SSLContext.__module__)"` prints `pip._vendor.truststore._api` instead of `ssl`.

Fix:

```
py -m pip uninstall -y pip-system-certs
```

If pip reports it is not installed, delete `pip_system_certs.pth` and the `pip_system_certs` folder from that Python's `site-packages`. Run the check again; it should print `ssl`. Windows certificates still work, because the standalone `truststore` reads the Windows store. Each Python install (for example 3.10 and 3.12) has its own `site-packages`, so clean every one you use. A project virtual environment (`uv sync`, `uv run ...`) does not load the global `.pth` files.

## Migrating a project

Copy [templates/storage_shim.py](templates/storage_shim.py) over the project's old `modules/storage.py` and fill in its TODO blocks. Existing imports and tests that monkeypatch `storage.hf_hub_download` or `storage.HfApi` keep working, and project constants are passed to the package as env vars only when not already set. [SKILL.md](SKILL.md#why-a-shim) explains when to use it and when to skip it.

## Configuration names

Package settings use the `HF_DATASTORE_*` prefix: `HF_DATASTORE_BUCKET_FALLBACK`, `HF_DATASTORE_BUCKET_WRITE_FALLBACK`, `HF_DATASTORE_MAX_WRITE_BYTES`, `HF_DATASTORE_ENV_FILE`, `HF_DATASTORE_CONFIG`, `HF_DATASTORE_MCP_PRIVATE_REPO`, `HF_DATASTORE_MCP_PUBLIC_REPO`, `HF_DATASTORE_MCP_AUTH_TOKEN`, `HF_DATASTORE_MCP_PATH_PREFIXES`, `HF_DATASTORE_MCP_TRUST_LOCAL`. The TOML section is `[tool.hf_datastore]` (or `[hf_datastore]` in `hf_datastore.toml`). The earlier `HF_STORAGE_*` names, `hf_storage.toml` and `[tool.hf_storage]` are still read when the new name is not set.

License: MIT.

## Releasing

Releases go to PyPI through `.github/workflows/release.yml` with PyPI trusted publishing (no token stored).

1. One-time: on PyPI, add a pending publisher for project `hf-datastore` (owner `Oncorporation`, repository `hf-datastore`, workflow `release.yml`, environment `pypi`).
2. Set the same version in `pyproject.toml` and `src/hf_datastore/__init__.py`, and update `CHANGELOG.md`.
3. Tag and push: `git tag v0.2.2 && git push origin v0.2.2`. The workflow checks that the tag matches the version, runs lint, type checks and tests, builds, and publishes.
