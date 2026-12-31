# Changelog

## 0.2.0.dev0 (2026-12-31)

- Renamed the package to `hf-datastore` (import `hf_datastore`). `HF_STORAGE_*` env vars became `HF_DATASTORE_*`, and `[tool.hf_storage]` became `[tool.hf_datastore]`; the old names are still read as aliases. License: MIT.

First local draft.

- Ported the dataset helpers from Wrdler `storage.py` 0.1.10 into `dataset.py`.
- Added `bucket.py` from the `storage_bucket.md` spec (no `storage_bucket.py` exists yet).
- Added `config`, `errors`, `write_queue`, `backend` (selection, queue overlay, bucket failure fallback), `shortener`, `permalink`, `crypto`, `sync` and an optional `mcp_server`.
- Tests mock `HfApi`, `hf_hub_download` and the bucket calls; no network.
