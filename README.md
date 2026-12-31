# hf-storage

Shared, modular Hugging Face storage package for Charles Fettinger's projects (Wrdler, BattleWords, HexaGrid, Unlimited Music Gen and others).

Status: first local draft, version `0.2.0.dev0`. Not published; no GitHub repo yet. The package name and repo name are still to be decided.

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

`import hf_storage` gives the routed functions. Use `hf_storage.dataset` or `hf_storage.bucket` to call one backend directly.

## Backend selection

For calls whose `repo_id` equals `HF_REPO_ID`:

1. `HF_DATASET_WRITE_CACHE=true`: write queue, flushed with `create_commit` to the dataset. Overrides `HF_BUCKET_ID` (one warning if both are set). Reads check the queue first.
2. Otherwise `HF_BUCKET_ID` set: bucket.
3. Otherwise: dataset.

Any other repo (for example `Surn/WordLists`) always uses the dataset.

Bucket reads that fail (network, auth, outage) fall back to the dataset (`HF_STORAGE_BUCKET_FALLBACK`, default true). A file that is merely missing in the bucket returns the normal empty result and does not fall back. A failed bucket write returns the normal failure value unless `HF_STORAGE_BUCKET_WRITE_FALLBACK=true`, which writes to the dataset and records the path for `sync.replay_resync`.

## Install and develop

```bash
uv sync
uv run pytest
uv run ruff check .
uv run mypy
```

Extras: `dotenv`, `mcp`, `gradio`, `streamlit`.

## Migrating a project

Keep a thin `modules/storage.py` shim in the project that re-exports from `hf_storage`, and pass project constants through `hf_storage.configure(Settings(...))` or environment variables. Tests that monkeypatch `storage.hf_hub_download` on the shim must patch `hf_storage.dataset.hf_hub_download` instead.
