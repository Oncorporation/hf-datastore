from __future__ import annotations

import pytest

from hf_datastore import mcp_server
from hf_datastore.mcp_server import LOCAL_TRUST, NotAllowed, StorageTools


@pytest.fixture
def tools():
    return StorageTools(private_repo="Surn/Storage", public_repo="Surn/WordLists", auth_token="mcp-secret")


def test_stdio_trusted_by_default(monkeypatch):
    monkeypatch.delenv("HF_DATASTORE_MCP_TRUST_LOCAL", raising=False)
    monkeypatch.delenv("HF_STORAGE_MCP_TRUST_LOCAL", raising=False)
    assert mcp_server.local_stdio_trusted() is True
    assert mcp_server._local_token() is LOCAL_TRUST


@pytest.mark.parametrize("value", ["false", "0", "no"])
def test_stdio_trust_can_be_disabled(monkeypatch, value):
    monkeypatch.setenv("HF_DATASTORE_MCP_TRUST_LOCAL", value)
    assert mcp_server._local_token() is None


def test_stdio_trust_old_alias(monkeypatch):
    monkeypatch.delenv("HF_DATASTORE_MCP_TRUST_LOCAL", raising=False)
    monkeypatch.setenv("HF_STORAGE_MCP_TRUST_LOCAL", "false")
    assert mcp_server._local_token() is None


def test_local_trust_allows_private_without_auth_token(hub):
    hub.put_json("Surn/Storage", "p.json", {"p": 1})
    t = StorageTools(private_repo="Surn/Storage", public_repo="Surn/WordLists", auth_token=None)
    assert t.read_json("p.json", repo="private", token=LOCAL_TRUST) == {"p": 1}


def test_remote_modes_still_need_bearer_token(tools, hub):
    hub.put_json("Surn/Storage", "p.json", {"p": 1})
    with pytest.raises(NotAllowed):
        tools.read_json("p.json", repo="private", token=None)
    with pytest.raises(NotAllowed):
        tools.read_json("p.json", repo="private", token="<local stdio trust>")
    assert tools.read_json("p.json", repo="private", token="mcp-secret") == {"p": 1}
    no_secret = StorageTools(private_repo="Surn/Storage", public_repo="Surn/WordLists", auth_token=None)
    with pytest.raises(NotAllowed):
        no_secret.read_json("p.json", repo="private", token="anything")


def test_gradio_app_does_not_use_local_trust():
    import inspect

    src = inspect.getsource(mcp_server.build_gradio_app)
    assert "_local_token" not in src and "LOCAL_TRUST" not in src
