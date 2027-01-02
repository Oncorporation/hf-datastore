---
name: hf-datastore
description: Use when reading or writing Hugging Face dataset or Storage Bucket data through the hf-datastore Python package, configuring it, running its MCP server, or migrating a project from a copied storage.py.
---

# hf-datastore

Shared, modular Hugging Face storage for Python apps (Wrdler, BattleWords, HexaGrid, Unlimited Music Gen and others).
Distribution name `hf-datastore`, import name `hf_datastore`. Repo: https://github.com/Oncorporation/hf-datastore. Version in source: `0.2.2`.

## Install

Published on PyPI as [`hf-datastore`](https://pypi.org/project/hf-datastore/) (first release 0.2.1). Pin a compatible range:

```bash
pip install "hf-datastore>=0.2.2,<0.3"
uv add "hf-datastore>=0.2.2,<0.3"
```

To use unreleased changes, install from git pinned to a tag or commit: `uv add "hf-datastore @ git+https://github.com/Oncorporation/hf-datastore.git@v0.2.2"`.

Extras: `dotenv` (read `.env`), `mcp` (stdio MCP server), `gradio` (Space mode), `streamlit` (`hf_datastore.streamlit`: secrets and cached reads).

```bash
pip install "hf-datastore[mcp,dotenv]>=0.2.2,<0.3"
```

Requires Python >= 3.11 and `huggingface_hub>=2.5` (bucket APIs). Core dependency: `cryptography>=42`.

## Configuration

Precedence, highest first:

1. Explicit keyword arguments to `load_settings(**overrides)`.
2. `hf_datastore.configure(Settings(...))` or `configure(field=value)` at startup. `configure(None)` clears it.
3. Environment variables.
4. A `.env` file, read only if `python-dotenv` is installed (path from `HF_DATASTORE_ENV_FILE`, default `./.env`).
5. TOML: the file named by `HF_DATASTORE_CONFIG`, else `./hf_datastore.toml`, else `[tool.hf_datastore]` in `./pyproject.toml`. TOML keys may be field names or env var names.
6. Defaults.

Booleans accept `true/false/1/0/yes/no` (also `on/off`). Streamlit secrets and Space secrets reach the package as environment variables.

| Setting | Env var (alias) | Default | Meaning |
|---|---|---|---|
| `hf_token` | `HF_TOKEN` (`HF_API_TOKEN`) | unset | Token passed to every Hub call. |
| `hf_repo_id` | `HF_REPO_ID` | `Surn/Storage` | Private dataset. Only this repo is routed to the queue or bucket. |
| `hf_repo_id_public` | `HF_REPO_ID_PUBLIC` (`HF_REPO_ID_WORDLISTS`) | unset | Public dataset, used as the MCP public allowlist default. |
| `hf_bucket_id` | `HF_BUCKET_ID` | unset | Storage Bucket for `HF_REPO_ID` data. |
| `dataset_write_cache` | `HF_DATASET_WRITE_CACHE` | false | Send `HF_REPO_ID` writes to the write queue. |
| `write_cache_flush_seconds` | `HF_DATASET_WRITE_CACHE_FLUSH_SECONDS` | 30 | Flush when the oldest queued write is this old. |
| `write_cache_max_files` | `HF_DATASET_WRITE_CACHE_MAX_FILES` | 25 | Flush when this many distinct paths are queued. |
| `bucket_fallback` | `HF_DATASTORE_BUCKET_FALLBACK` (`HF_STORAGE_BUCKET_FALLBACK`) | true | On a bucket read failure, read the dataset instead. |
| `bucket_write_fallback` | `HF_DATASTORE_BUCKET_WRITE_FALLBACK` (`HF_STORAGE_BUCKET_WRITE_FALLBACK`) | false | On a bucket write failure, write the dataset and record the path for resync. |
| `shortener_json_file` | `SHORTENER_JSON_FILE` | `shortener.json` | Shortener JSON used by `upload_files_to_repo` permalinks. |
| `upload_file_types` | `UPLOAD_FILE_TYPES` | model, image, audio, video and `.json` extensions | Extensions accepted by the file upload helpers. |
| `permalink_viewer_url` | `PERMALINK_VIEWER_URL` | `surn-3d-viewer.hf.space` | Viewer host, used when the caller keeps the default argument. |
| `tmpdir` | `TMPDIR` | system temp dir | Temp folder for uploads and downloads. |
| `max_write_bytes` | `HF_DATASTORE_MAX_WRITE_BYTES` (`HF_STORAGE_MAX_WRITE_BYTES`) | unset (no cap) | Size cap for bucket and queued writes. |
| `mcp_private_repo` | `HF_DATASTORE_MCP_PRIVATE_REPO` (`HF_STORAGE_MCP_PRIVATE_REPO`) | `HF_REPO_ID` | MCP private dataset. |
| `mcp_public_repo` | `HF_DATASTORE_MCP_PUBLIC_REPO` (`HF_STORAGE_MCP_PUBLIC_REPO`) | `HF_REPO_ID_PUBLIC` | MCP public dataset. |
| `mcp_auth_token` | `HF_DATASTORE_MCP_AUTH_TOKEN` (`HF_STORAGE_MCP_AUTH_TOKEN`) | unset | Bearer token required for private MCP tools. |
| `mcp_path_prefixes` | `HF_DATASTORE_MCP_PATH_PREFIXES` (`HF_STORAGE_MCP_PATH_PREFIXES`) | empty (all paths) | Comma-separated path prefixes the MCP tools may touch. |
| `issuer_secret` | `HF_DATASTORE_ISSUER_SECRET`, then `SPACE_SIGNING_SECRET` | unset | Secret for Fernet issuer keys. Order: `configure(issuer_secret=...)`, `HF_DATASTORE_ISSUER_SECRET` (env, `.env`, TOML), `SPACE_SIGNING_SECRET` (env, `.env`, TOML; set automatically on Spaces). Without either, storing new issuer keys fails. |
| (MCP stdio) | `HF_DATASTORE_MCP_TRUST_LOCAL` (`HF_STORAGE_MCP_TRUST_LOCAL`) | true | Trust the local stdio process for private tools. |
| (config files) | `HF_DATASTORE_ENV_FILE` (`HF_STORAGE_ENV_FILE`), `HF_DATASTORE_CONFIG` (`HF_STORAGE_CONFIG`) | `.env`, auto | Where to read `.env` and TOML. |

The old `HF_STORAGE_*` names, `hf_storage.toml` and `[tool.hf_storage]` are still read when the new name is not set.

```python
import hf_datastore
from hf_datastore import Settings

hf_datastore.configure(Settings(hf_repo_id="Surn/Storage", hf_bucket_id="Surn/wrdler-storage"))
```

## Backend selection

`hf_datastore.backend` is the only selector. `import hf_datastore` gives the routed functions. `select_backend(repo_id)` returns `"dataset"`, `"queue"` or `"bucket"`.

For calls whose `repo_id` equals `HF_REPO_ID`:

1. `HF_DATASET_WRITE_CACHE=true`: write queue, flushed with `create_commit` to the dataset. It overrides `HF_BUCKET_ID` and logs one warning if both are set. Reads check the queue first, then the dataset.
2. Otherwise, `HF_BUCKET_ID` set: bucket.
3. Otherwise: dataset.

Any other repo (for example `Surn/WordLists`) always uses the dataset.

Bucket fallback:

- Reads and listings: if the bucket call fails (network, auth, outage, 5xx), the same path is read from the dataset and a warning is logged, unless `HF_DATASTORE_BUCKET_FALLBACK=false`.
- A file that is merely missing in the bucket returns the normal empty result and does not fall back, so files deleted in the bucket do not reappear from the dataset.
- Writes: a failed bucket write returns the normal failure value. With `HF_DATASTORE_BUCKET_WRITE_FALLBACK=true`, it is written to the dataset and the path is recorded; `sync.replay_resync()` copies recorded paths into the bucket.

`hf_datastore.dataset` and `hf_datastore.bucket` call one backend directly, with no routing.

## Core API

Caller-facing functions keep the names, signatures and return shapes of Wrdler `storage.py` 0.1.10.

| Function | Returns |
|---|---|
| `upload_files_to_repo(files, repo_id, folder_name, create_permalink=False, repo_type="dataset", permalink_viewer_url="surn-3d-viewer.hf.space")` | List of `(response, link)` tuples with dataset-form links. With `create_permalink=True`: `{"response", "permalink", "short_permalink"}`. Failure: `[]`, or that dict with `None` links. |
| `_get_json_from_repo(repo_id, json_file_name, repo_type="dataset")` | Decoded JSON. Missing repo or file: `[]`. Other failures, including invalid JSON: raises `RepoReadError`. |
| `_upload_json_to_repo(data, repo_id, json_file_name, repo_type="dataset")` | `True` / `False`. |
| `_get_text_from_repo(repo_id, file_name, repo_type="dataset", token=None)` | Text. Missing file: `None`. Missing repo or other failure: raises `RepoReadError`. |
| `_upload_text_to_repo(text, repo_id, file_name, repo_type="dataset", commit_message=None, token=None)` | `True` / `False`. |
| `_get_files_from_repo(repo_id, file_name, repo_type="dataset")` | Local path, or `None` if the extension is not allowed, the file is missing, or the download fails. |
| `_list_repo_folders(repo_id, path_prefix, repo_type="dataset")` | Sorted direct child folder names. Missing: `[]`. Other failures: raises `RepoReadError`. |
| `_list_repo_files_in_folder(repo_id, folder_path, repo_type="dataset")` | Sorted direct child file names. Same contract as folders. |

Error contract: missing returns the empty value (`[]`, or `None` for text and files); anything else raises `RepoReadError`. Treat `RepoReadError` as "storage unavailable", not as empty data. `STORAGE_UNAVAILABLE_USER_MSG` is the user-facing message for that case. Writers do not raise; they return `False` or an empty result.

```python
import hf_datastore as ds
from hf_datastore import RepoReadError

try:
    board = ds._get_json_from_repo("Surn/Storage", "wrdler/players.json")
except RepoReadError:
    board = None  # storage unavailable; do not overwrite

if ds._upload_json_to_repo({"players": []}, "Surn/Storage", "wrdler/players.json"):
    ...
folders = ds._list_repo_folders("Surn/Storage", "leaderboards/daily")
```

Batched JSON reads (opt-in, for callers that read many small files such as leaderboards): `_get_json_many_from_repo(repo_id, paths, repo_type="dataset", max_workers=None)` returns `{path: value}` with the same per-path contract and routing as `_get_json_from_repo`. On the bucket route it downloads all paths in one `download_bucket_files` call; on the dataset route it reads with a thread pool of `max_workers` (default `HF_DATASTORE_BATCH_READ_WORKERS`, 8; `1` = sequential). `HF_DATASTORE_BATCH_READS=false` makes it read one file at a time. Bucket-only twin: `bucket.get_json_many_from_bucket(bucket_id, paths, token=None)`. Single-file calls are unchanged.

Bucket twins, same shapes: `upload_files_to_bucket`, `get_json_from_bucket`, `upload_json_to_bucket`, `get_text_from_bucket`, `upload_text_to_bucket`, `get_files_from_bucket`, `list_bucket_folders`, `list_bucket_files_in_folder`. Helpers: `is_bucket_enabled()`, `dataset_url_to_path(url)`, `bucket_file_url(bucket_id, path)`.

## Write queue

Turned on by `HF_DATASET_WRITE_CACHE=true` for `HF_REPO_ID` only.

- Queued: `_upload_json_to_repo` and `upload_files_to_repo`. `_upload_text_to_repo` commits immediately.
- A queued write returns the normal shape, but `True` means "queued", not "committed". Queued file uploads return `"queued"` as the first tuple element.
- Content is copied into memory when queued. A newer write to the same path replaces the older one.
- A background daemon thread flushes with one `create_commit` when the flush interval passes or the max file count is reached. A failed commit is requeued and retried with backoff. `atexit` flushes on normal shutdown. A crash loses writes still queued.
- `flush_uploads(repo_id=None) -> bool` commits now.
- Overlay helpers: `get_queued_json`, `merge_queued_folders`, `merge_queued_files`. The routed readers already use them.
- One writer process per repo. The queue lives in memory in one process.

## Shortener and permalinks

- `gen_full_url(short_url=None, full_url=None, repo_id=None, repo_type="dataset", permalink_viewer_url="surn-3d-viewer.hf.space", json_file="shortener.json")` returns `(status, value)`. Statuses include `created_short`, `success_retrieved_short`, `success_retrieved_full`, `not_found_short`, `exists_match`, `error_conflict_short_exists_different_full`, `error_conflict_full_exists_different_short`, `error_upload`, `error_repo_id_missing`, `error_no_input`. It reads and writes through the selected backend.
- `generate_permalink(valid_files, base_url_external, permalink_viewer_url=...)` returns a viewer URL when the files are exactly 1 model and 2 images, else `None`.
- `generate_permalink_from_urls(model_url, hm_url, img_url, permalink_viewer_url=...)` builds the viewer URL directly.
- The viewer host comes from `PERMALINK_VIEWER_URL` unless the caller passes a different `permalink_viewer_url`.

## Crypto and issuer keys

- `derive_fernet_key(secret, *, salt, info)`, `encrypt_text(plaintext, secret, *, salt, info)`, `decrypt_text(token, secret, *, salt, info)`. Fernet with an HKDF-SHA256 key. Use a different salt/info per purpose. `decrypt_text` raises `DecryptionError` on a wrong secret or bad token; an empty secret raises `ValueError`.
- `store_issuer_keypair(issuer_id, public_key, private_key, repo_id=None) -> bool` writes new private keys with Fernet (`encryption_method` = `fernet_hkdf`) using the issuer secret (`configure(issuer_secret=...)`, then `HF_DATASTORE_ISSUER_SECRET`, then `SPACE_SIGNING_SECRET`). Without either variable it returns `False` and writes nothing. Warning: changing or rotating `SPACE_SIGNING_SECRET`, or running locally with a different value than the Space has, makes issuer keys stored under the other value undecryptable. Locally, set the same value the Space has if both read the same keys. Store keys only in a private repo.
- `get_issuer_keypair(issuer_id, repo_id=None)` returns `(public_key, private_key)` or `(None, None)`. It reads Fernet and legacy `basic_xor` files.
- `list_issuer_ids(repo_id=None)`, `get_verification_methods_registry(repo_id=None)`.
- `_encrypt_private_key` / `_decrypt_private_key`: legacy XOR, deprecated, for reading old data only.
- `migrate_issuer_keys(repo_id=None, issuer_ids=None, dry_run=True, token=None)` re-encrypts legacy XOR keys as Fernet. It returns `{"dry_run", "migrated", "already_fernet", "failed", "errors"}`. Only `encrypted_private_key` and `encryption_method` change. Run it with the default `dry_run=True` first and review the summary.

```python
from hf_datastore import migrate_issuer_keys

print(migrate_issuer_keys())               # dry run
# print(migrate_issuer_keys(dry_run=False))  # only after reviewing the dry run
```

## Sync helpers

- `sync_bucket_from_dataset(dataset_repo, bucket_id, prefix=None, delete=False, dry_run=False, token=None)`: copies the dataset into the bucket. Returns `{"added", "updated", "deleted", "skipped", "dry_run"}`.
- `snapshot_bucket_to_dataset(bucket_id, dataset_repo, prefix=None, token=None)`: copies the bucket into the dataset as one commit. Returns `{"files", "commit"}`.
- `verify_sync(dataset_repo, bucket_id, prefix=None, sample=10, token=None)`: compares paths, sizes and sample hashes. Returns `{"in_sync", ...}`.
- `sync.replay_resync(bucket_id=None, token=None)`: copies paths recorded by the bucket write fallback from the dataset into the bucket.

## MCP server

Tools: `list_folder`, `read_json`, `read_text`, `file_url` (public and private), `write_json`, `write_text`, `sync_status` (private only).

Allowlist: one private dataset (`HF_DATASTORE_MCP_PRIVATE_REPO`, default `HF_REPO_ID`) and one public dataset (`HF_DATASTORE_MCP_PUBLIC_REPO`, default `HF_REPO_ID_PUBLIC`). Tools take `repo` as `"private"`, `"public"` or the allowlisted id; anything else is refused. Public tools are read-only. Paths with `..`, backslash, `%` or a leading `/` are refused, and `HF_DATASTORE_MCP_PATH_PREFIXES` can restrict paths further. Writes are limited to 30 per minute.

Auth:

- Private tools need the bearer token `HF_DATASTORE_MCP_AUTH_TOKEN`, passed as the `auth_token` argument of the write and status tools.
- Local stdio trusts the local process by default (`HF_DATASTORE_MCP_TRUST_LOCAL`, default true).
- Caveat: stdio trust is decided from the environment, not the transport. If `build_mcp_server()` is served over HTTP/SSE, set `HF_DATASTORE_MCP_TRUST_LOCAL=false`.
- The Gradio Space mode never uses local trust, so private tools there always need the bearer token.

Stdio, with the `mcp` extra installed:

```bash
hf-datastore-mcp
```

Example MCP client config:

```json
{
  "mcpServers": {
    "hf-datastore": {
      "command": "hf-datastore-mcp",
      "env": {
        "HF_REPO_ID": "Surn/Storage",
        "HF_DATASTORE_MCP_PUBLIC_REPO": "Surn/WordLists",
        "HF_DATASTORE_MCP_AUTH_TOKEN": "<set in the client, never commit>"
      }
    }
  }
}
```

`HF_TOKEN` must also be available to the server process.

Gradio Space mode: `build_gradio_app()` returns a Gradio Blocks app with the same tools. Launch it with `mcp_server=True` (needs the `gradio` extra). Keep the Space private or require a bearer token, and store `HF_TOKEN` as a Space secret.

## Streamlit

`hf_datastore.streamlit` needs the `streamlit` extra. It imports Streamlit lazily; if Streamlit is missing, calls raise `ImportError` suggesting `pip install hf-datastore[streamlit]`.

- `configure_from_secrets(keys=None, prefix=None, override=False) -> tuple[str, ...]`: copies known keys from `st.secrets` into `os.environ`, once per process (`st.cache_resource`). Existing env vars are kept unless `override=True`. Precedence stays explicit args > `configure()` > env. `prefix` names a secrets section. Missing `secrets.toml` does nothing. Returns the names set, never values.
- Cached reads (`st.cache_data`), same signatures and return shapes as the backend functions, plus keyword-only `ttl` (default `HF_DATASTORE_STREAMLIT_CACHE_TTL`, 300 s): `cached_get_json`, `cached_get_text` (its `token` is not part of the cache key), `cached_list_folders`, `cached_list_files_in_folder`, `cached_get_files` (caches bytes, returns a new temp path each call). `RepoReadError` is not cached.
- `clear_cache(functions=None)`: clear all cached reads or the named functions. Backend writes do not clear the cache; call it after a write that changes cached data, or use `write_json_and_clear(data, repo_id, json_file_name, repo_type="dataset")` / `write_text_and_clear(text, repo_id, file_name, repo_type="dataset", commit_message=None, token=None)`.
- `safe_get_json(repo_id, json_file_name, repo_type="dataset", default=None, *, cached=True, message=None)`: returns `default` and shows `st.warning` on `RepoReadError`.
- Do not use cached reads for read-modify-write paths.
- Write queue: the JSON, listing and file cached reads bypass the cache when the queue holds that path or folder, so queued writes are not hidden.

```python
from hf_datastore import streamlit as hst

hst.configure_from_secrets()
board = hst.safe_get_json("Surn/Storage", "wrdler/players.json", default={})
```

## Migrating a project from a copied storage.py

1. Add the dependency, pinned: `uv add "hf-datastore>=0.2.2,<0.3"` (add extras such as `[streamlit]` as needed).
2. Require `huggingface_hub>=2.5`. Older versions (for example Wrdler's locked 0.36.0) do not have the bucket APIs.
3. Replace the project's `modules/storage.py` with a shim built from [templates/storage_shim.py](templates/storage_shim.py). Edit its three TODO blocks: the old `__version__`, the re-exports the project actually imports (find them with `rg "storage\."`), and the mapping from the project's constants to env vars.
4. Run the project's tests before and after. The failure set should be identical.

### Why a shim

Most projects that copied `storage.py` import it from many places and have tests that monkeypatch `storage.hf_hub_download` or `storage.HfApi`. A shim keeps all of that working:

- **No call sites change.** The migration is one dependency line plus one file, so the diff is small and easy to review or revert.
- **Monkeypatches still apply.** `hf_hub_download`, `HfApi` and `upload_folder` stay attributes of the shim, and the shim points the package's dataset helpers at them through a forwarding callable, so tests do not need rewriting.
- **The environment wins.** Project constants are copied to env vars only when the variable is unset, so a real env var, `.env` entry or Space secret always takes priority. `HF_BUCKET_ID` and `HF_DATASET_WRITE_CACHE` are never set by the shim, so backend routing stays under the deployer's control.
- **One `.env`.** The shim points `HF_DATASTORE_ENV_FILE` at the project's `.env`, so the package reads the same secrets (for example `SPACE_SIGNING_SECRET`) as the app.

Skip the shim when the project is new, or small enough to change its imports to `hf_datastore` directly. Once every caller imports `hf_datastore`, the shim can be deleted.

Notes:

- The package never imports the host project. Pass constants through the shim, `hf_datastore.configure(...)` or env vars.
- Without the shim, tests that monkeypatch `storage.hf_hub_download` or `storage.HfApi` must patch `hf_datastore.dataset` instead.
- `HF_REPO_ID` and `SHORTENER_JSON_FILE` are available as attributes of `hf_datastore`.
- Worked example: Wrdler branch `hf-datastore-migration`, file `wrdler/modules/storage.py`.

## Rules for agents

- Never log, print or commit tokens, secrets or private file contents. `Settings` hides tokens in `repr`, but do not print settings blindly.
- Tokens are passed explicitly to Hub calls by the package. Do not call `login()`.
- One writer process per repo. Last write wins on buckets and the queue.
- Validate paths before writing (`hf_datastore.config.validate_path`). Path and size checks apply to bucket writes, queued writes and the MCP server; they are off for legacy dataset writes.
- Do not run `migrate_issuer_keys` without a dry run first. Do not run sync or migration against a real repo unless asked.
- Run tests with `uv run pytest`. Tests use fakes and no network.
- A `RecursionError` on every Hub call on Windows is the `pip-system-certs` / `truststore` conflict, not a package bug. See README "Troubleshooting"; the fix is `py -m pip uninstall -y pip-system-certs`.

## Repo layout and dev commands

```
pyproject.toml  README.md  CHANGELOG.md  SKILL.md  LICENSE
src/hf_datastore/  __init__.py config.py errors.py dataset.py bucket.py write_queue.py
                   backend.py shortener.py permalink.py crypto.py sync.py mcp_server.py
templates/  storage_shim.py (copy over a project's old storage.py)
tests/
.github/workflows/ci.yml
```

```bash
uv sync
uv run pytest
uv run ruff check .
uv run mypy
uv build
```
