"""Optional MCP server for the storage package (extra `mcp`, or `gradio` for a Space).

Allowlist: one private dataset (`HF_DATASTORE_MCP_PRIVATE_REPO`, default the
configured `HF_REPO_ID`, for example `Surn/Storage`) and one public dataset
(`HF_DATASTORE_MCP_PUBLIC_REPO`, default `HF_REPO_ID_PUBLIC`, for example
`Surn/WordLists`). No arbitrary repo ids.

- Public dataset: read-only (`list_folder`, `read_json`, `read_text`, `file_url`).
- Private dataset: `read_*`, `write_json`, `write_text`, `list_*`, `sync_status`; requires auth.

Auth: a caller is authenticated when it presents the bearer token configured as
`HF_DATASTORE_MCP_AUTH_TOKEN`. Over local stdio (`hf-datastore-mcp`) the local
process is trusted by default (`HF_DATASTORE_MCP_TRUST_LOCAL`, default true;
set it to false to require the bearer token there too). HTTP/SSE transports and
the Gradio Space mode always require the bearer token for private tools, so
`HF_DATASTORE_MCP_AUTH_TOKEN` must be set there. On a Space, keep the Space
private or require the bearer token header.

The tool functions (`StorageTools`) do not depend on the MCP SDK, so they can be
tested and reused. Decrypted keys and secrets are never returned.
"""

from __future__ import annotations

import hmac
import logging
import os
import threading
import time
from typing import Any

from . import backend, sync
from .config import get_settings, parse_bool, validate_path
from .errors import RepoReadError, UnsafePathError

logger = logging.getLogger(__name__)


class NotAllowed(PermissionError):
    """The request is outside the allowlist, unauthenticated, or uses an unsafe path."""


class StorageTools:
    """Allowlisted storage operations used by the MCP tools."""

    def __init__(
        self,
        private_repo: str | None = None,
        public_repo: str | None = None,
        auth_token: str | None = None,
        path_prefixes: tuple[str, ...] | None = None,
        writes_per_minute: int = 30,
    ) -> None:
        settings = get_settings()
        self.private_repo = private_repo or settings.mcp_private_repo or settings.hf_repo_id
        self.public_repo = public_repo or settings.mcp_public_repo or settings.hf_repo_id_public
        self._auth_token = auth_token if auth_token is not None else settings.mcp_auth_token
        self.path_prefixes = tuple(path_prefixes if path_prefixes is not None else settings.mcp_path_prefixes)
        self.writes_per_minute = writes_per_minute
        self._writes: list[float] = []
        self._lock = threading.Lock()

    # -- checks -------------------------------------------------------------
    def _repo(self, repo: str) -> tuple[str, bool]:
        """Return `(repo_id, is_private)` for `"private"`, `"public"` or an allowlisted id."""
        if repo in ("private", self.private_repo) and self.private_repo:
            return self.private_repo, True
        if repo in ("public", self.public_repo) and self.public_repo:
            return self.public_repo, False
        raise NotAllowed("repo is not on the allowlist")

    def _auth(self, is_private: bool, token: Any) -> None:
        if not is_private:
            return
        if token is LOCAL_TRUST:
            return
        if self._auth_token and token and hmac.compare_digest(str(token), str(self._auth_token)):
            return
        raise NotAllowed("authentication required for the private dataset")

    def _path(self, path: str, *, allow_empty: bool = False) -> str:
        try:
            clean = validate_path(path, allow_empty=allow_empty)
        except UnsafePathError:
            raise NotAllowed("unsafe path") from None
        if self.path_prefixes and not any(
            clean == p.strip("/") or clean.startswith(p.strip("/") + "/") for p in self.path_prefixes
        ):
            raise NotAllowed("path is outside the configured prefixes")
        return clean

    def _rate_limit(self) -> None:
        now = time.monotonic()
        with self._lock:
            self._writes = [t for t in self._writes if now - t < 60]
            if len(self._writes) >= self.writes_per_minute:
                raise NotAllowed("write rate limit exceeded")
            self._writes.append(now)

    def _access(self, repo: str, path: str, token: str | None, *, allow_empty: bool = False) -> tuple[str, str]:
        repo_id, private = self._repo(repo)
        self._auth(private, token)
        return repo_id, self._path(path, allow_empty=allow_empty)

    # -- reads (public and private) -----------------------------------------
    def list_folder(self, repo: str = "public", path: str = "", token: str | None = None) -> dict[str, list[str]]:
        repo_id, clean = self._access(repo, path, token, allow_empty=True)
        return {
            "folders": backend._list_repo_folders(repo_id, clean),
            "files": backend._list_repo_files_in_folder(repo_id, clean),
        }

    def read_json(self, path: str, repo: str = "public", token: str | None = None) -> Any:
        repo_id, clean = self._access(repo, path, token)
        return backend._get_json_from_repo(repo_id, clean)

    def read_text(self, path: str, repo: str = "public", token: str | None = None) -> str | None:
        repo_id, clean = self._access(repo, path, token)
        return backend._get_text_from_repo(repo_id, clean)

    def file_url(self, path: str, repo: str = "public", token: str | None = None) -> str:
        repo_id, clean = self._access(repo, path, token)
        return f"https://huggingface.co/datasets/{repo_id}/resolve/main/{clean}"

    # -- private writes -----------------------------------------------------
    def write_json(self, path: str, data: Any, token: str | None = None) -> bool:
        repo_id, clean = self._access("private", path, token)
        self._rate_limit()
        return bool(backend._upload_json_to_repo(data, repo_id, clean))

    def write_text(self, path: str, text: str, token: str | None = None) -> bool:
        repo_id, clean = self._access("private", path, token)
        self._rate_limit()
        return bool(backend._upload_text_to_repo(text, repo_id, clean))

    def sync_status(self, token: str | None = None, sample: int = 5) -> dict[str, Any]:
        self._auth(True, token)
        settings = get_settings()
        if not settings.hf_bucket_id:
            return {"bucket": None, "detail": "no bucket configured"}
        return sync.verify_sync(self.private_repo, settings.hf_bucket_id, sample=sample)


class _LocalTrust:
    """Marker: the caller is the trusted local stdio process."""

    def __repr__(self) -> str:
        return "<local stdio trust>"


LOCAL_TRUST = _LocalTrust()


def local_stdio_trusted() -> bool:
    """``HF_DATASTORE_MCP_TRUST_LOCAL`` (alias ``HF_STORAGE_MCP_TRUST_LOCAL``), default true."""
    value = os.getenv("HF_DATASTORE_MCP_TRUST_LOCAL") or os.getenv("HF_STORAGE_MCP_TRUST_LOCAL")
    if value is None or value.strip() == "":
        return True
    return parse_bool(value, default=False)


def _local_token() -> Any:
    """stdio: the local-trust marker when trusted, else ``None``."""
    return LOCAL_TRUST if local_stdio_trusted() else None


def build_mcp_server(tools: StorageTools | None = None) -> Any:
    """Create a FastMCP server with the storage tools (requires the `mcp` extra)."""
    try:
        from mcp.server.fastmcp import FastMCP
    except ImportError as e:  # pragma: no cover
        raise ImportError("Install hf-datastore[mcp] to run the MCP server") from e

    t = tools or StorageTools()
    server = FastMCP("hf-datastore")

    @server.tool()
    def list_folder(repo: str = "public", path: str = "") -> dict[str, list[str]]:
        """List folders and files directly under a path."""
        return t.list_folder(repo, path, _local_token())

    @server.tool()
    def read_json(path: str, repo: str = "public") -> Any:
        """Read a JSON file."""
        return t.read_json(path, repo, _local_token())

    @server.tool()
    def read_text(path: str, repo: str = "public") -> str | None:
        """Read a text file."""
        return t.read_text(path, repo, _local_token())

    @server.tool()
    def file_url(path: str, repo: str = "public") -> str:
        """Dataset URL of a file."""
        return t.file_url(path, repo, _local_token())

    @server.tool()
    def write_json(path: str, data: Any, auth_token: str = "") -> bool:
        """Write JSON to the private dataset (auth required)."""
        return t.write_json(path, data, auth_token or _local_token())

    @server.tool()
    def write_text(path: str, text: str, auth_token: str = "") -> bool:
        """Write text to the private dataset (auth required)."""
        return t.write_text(path, text, auth_token or _local_token())

    @server.tool()
    def sync_status(auth_token: str = "") -> dict[str, Any]:
        """Compare the private dataset with the bucket (auth required)."""
        return t.sync_status(auth_token or _local_token())

    return server


def build_gradio_app(tools: StorageTools | None = None) -> Any:
    """Gradio UI exposing the same tools; launch with `mcp_server=True` on a Space (requires `gradio`)."""
    try:
        import gradio as gr
    except ImportError as e:  # pragma: no cover
        raise ImportError("Install hf-datastore[gradio] to build the Gradio app") from e

    t = tools or StorageTools()

    def _call(fn: Any, *args: Any) -> Any:
        try:
            return fn(*args)
        except (NotAllowed, RepoReadError) as e:
            return {"error": str(e)}

    with gr.Blocks(title="hf-datastore") as app:
        repo = gr.Dropdown(["public", "private"], value="public", label="repo")
        path = gr.Textbox(label="path")
        auth = gr.Textbox(label="auth token (private)", type="password")
        out = gr.JSON(label="result")
        gr.Button("List folder").click(lambda r, p, a: _call(t.list_folder, r, p, a or None), [repo, path, auth], out)
        gr.Button("Read JSON").click(lambda r, p, a: _call(t.read_json, p, r, a or None), [repo, path, auth], out)
        gr.Button("Read text").click(lambda r, p, a: _call(t.read_text, p, r, a or None), [repo, path, auth], out)
        gr.Button("File URL").click(lambda r, p, a: _call(t.file_url, p, r, a or None), [repo, path, auth], out)
        data = gr.Textbox(label="JSON or text to write (private)")
        gr.Button("Write text (private)").click(
            lambda p, d, a: _call(t.write_text, p, d, a or None), [path, data, auth], out
        )
        gr.Button("Sync status").click(lambda a: _call(t.sync_status, a or None), [auth], out)
    return app


def main() -> None:
    """Run the MCP server over stdio."""
    build_mcp_server().run()


if __name__ == "__main__":  # pragma: no cover
    main()
