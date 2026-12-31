# hf-datastore

![hf-datastore](https://raw.githubusercontent.com/Oncorporation/hf-datastore/master/images/hf_datastore.png)


Shared, modular Hugging Face storage package for Charles Fettinger's projects (Wrdler, BattleWords, HexaGrid, Unlimited Music Gen and others).

Status: first local draft, version `0.2.0.dev0`. Not published. Distribution name `hf-datastore`, import name `hf_datastore`. Repository: https://github.com/Oncorporation/hf-datastore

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
| `crypto.py` | Fernet with HKDF-SHA256, issuer keypairs, legacy XOR (deprecated). |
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

## Install and develop

```bash
uv sync
uv run pytest
uv run ruff check .
uv run mypy
```

Extras: `dotenv`, `mcp`, `gradio`, `streamlit`.

## Migrating a project

Keep a thin `modules/storage.py` shim in the project that re-exports from `hf_datastore`, and pass project constants through `hf_datastore.configure(Settings(...))` or environment variables. Tests that monkeypatch `storage.hf_hub_download` on the shim must patch `hf_datastore.dataset.hf_hub_download` instead.

## Configuration names

Package settings use the `HF_DATASTORE_*` prefix: `HF_DATASTORE_BUCKET_FALLBACK`, `HF_DATASTORE_BUCKET_WRITE_FALLBACK`, `HF_DATASTORE_MAX_WRITE_BYTES`, `HF_DATASTORE_ENV_FILE`, `HF_DATASTORE_CONFIG`, `HF_DATASTORE_MCP_PRIVATE_REPO`, `HF_DATASTORE_MCP_PUBLIC_REPO`, `HF_DATASTORE_MCP_AUTH_TOKEN`, `HF_DATASTORE_MCP_PATH_PREFIXES`, `HF_DATASTORE_MCP_TRUST_LOCAL`. The TOML section is `[tool.hf_datastore]` (or `[hf_datastore]` in `hf_datastore.toml`). The earlier `HF_STORAGE_*` names, `hf_storage.toml` and `[tool.hf_storage]` are still read when the new name is not set.

License: MIT.
