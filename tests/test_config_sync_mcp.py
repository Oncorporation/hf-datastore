from __future__ import annotations

import os

import pytest

from hf_datastore import config, sync
from hf_datastore.config import UnsafePathError, load_settings, parse_bool, validate_path
from hf_datastore.mcp_server import NotAllowed, StorageTools


@pytest.mark.parametrize("value,expected", [("true", True), ("1", True), ("YES", True), ("false", False), ("0", False), ("no", False), ("", False)])
def test_parse_bool(value, expected):
    assert parse_bool(value) is expected


def test_precedence_env_over_toml_and_configure_over_env(tmp_path, monkeypatch):
    monkeypatch.delenv("HF_REPO_ID")
    (tmp_path / "pyproject.toml").write_text('[tool.hf_datastore]\nhf_repo_id = "toml/repo"\nshortener_json_file = "t.json"\n')
    assert load_settings().hf_repo_id == "toml/repo"
    assert load_settings().shortener_json_file == "t.json"
    monkeypatch.setenv("HF_REPO_ID", "env/repo")
    assert load_settings().hf_repo_id == "env/repo"
    config.configure(hf_repo_id="configured/repo")
    assert load_settings().hf_repo_id == "configured/repo"
    assert load_settings(hf_repo_id="explicit/repo").hf_repo_id == "explicit/repo"
    config.configure(None)
    assert load_settings().hf_repo_id == "env/repo"


def test_dotenv_between_env_and_toml(tmp_path, monkeypatch):
    monkeypatch.delenv("HF_REPO_ID")
    (tmp_path / "pyproject.toml").write_text('[tool.hf_datastore]\nhf_repo_id = "toml/repo"\nHF_BUCKET_ID = "toml/bucket"\n')
    env_file = tmp_path / "custom.env"
    env_file.write_text("HF_REPO_ID=dotenv/repo\n")
    monkeypatch.setenv("HF_DATASTORE_ENV_FILE", str(env_file))
    s = load_settings()
    assert s.hf_repo_id == "dotenv/repo"
    assert s.hf_bucket_id == "toml/bucket"
    monkeypatch.setenv("HF_REPO_ID", "env/repo")
    assert load_settings().hf_repo_id == "env/repo"


def test_token_alias_and_repr_hides_token(monkeypatch):
    monkeypatch.setenv("HF_API_TOKEN", "hf_SECRET")
    s = load_settings()
    assert s.hf_token == "hf_SECRET"
    assert "hf_SECRET" not in repr(s)
    monkeypatch.setenv("HF_TOKEN", "hf_OTHER")
    assert load_settings().hf_token == "hf_OTHER"


def test_wordlists_alias(monkeypatch):
    monkeypatch.setenv("HF_REPO_ID_WORDLISTS", "Surn/WordLists")
    assert load_settings().hf_repo_id_public == "Surn/WordLists"


@pytest.mark.parametrize("bad", ["../x", "a/../b", "/abs", "a\\b", "a%2e", "", None])
def test_validate_path_rejects(bad):
    with pytest.raises(UnsafePathError):
        validate_path(bad)


def test_validate_path_accepts():
    assert validate_path("wrdler/players.json") == "wrdler/players.json"
    assert validate_path("", allow_empty=True) == ""


# --- sync --------------------------------------------------------------------
@pytest.fixture
def sync_env(monkeypatch, bucket_api, tmp_path):
    ds = tmp_path / "dataset_snapshot"
    ds.mkdir()
    (ds / "a.json").write_text("{}")
    (ds / "sub").mkdir()
    (ds / "sub" / "b.txt").write_text("hello")
    (ds / ".gitattributes").write_text("x")

    def fake_snapshot(repo_id, repo_type, local_dir, allow_patterns=None, token=None):
        import shutil

        for item in ds.iterdir():
            dest = os.path.join(local_dir, item.name)
            if item.is_dir():
                shutil.copytree(item, dest)
            else:
                shutil.copy(item, dest)
        return local_dir

    monkeypatch.setattr(sync, "snapshot_download", fake_snapshot)
    return bucket_api


def test_sync_plan_and_apply(sync_env):
    sync_env.store["a.json"] = b"different-size"
    sync_env.store["gone.txt"] = b"x"
    plan = sync.sync_bucket_from_dataset("Surn/Storage", "Surn/b", dry_run=True)
    assert plan["added"] == ["sub/b.txt"]
    assert plan["updated"] == ["a.json"]
    assert plan["deleted"] == []
    assert "gone.txt" in sync_env.store
    plan = sync.sync_bucket_from_dataset("Surn/Storage", "Surn/b", delete=True)
    assert plan["deleted"] == ["gone.txt"]
    assert sync_env.store["sub/b.txt"] == b"hello"
    assert "gone.txt" not in sync_env.store
    again = sync.sync_bucket_from_dataset("Surn/Storage", "Surn/b", dry_run=True)
    assert again["added"] == [] and again["updated"] == [] and sorted(again["skipped"]) == ["a.json", "sub/b.txt"]


def test_verify_sync(sync_env):
    sync.sync_bucket_from_dataset("Surn/Storage", "Surn/b")
    report = sync.verify_sync("Surn/Storage", "Surn/b")
    assert report["in_sync"] is True and report["checked_hashes"] == 2
    sync_env.store["extra"] = b"e"
    report = sync.verify_sync("Surn/Storage", "Surn/b")
    assert report["in_sync"] is False and report["only_bucket"] == ["extra"]


def test_snapshot_bucket_to_dataset_one_commit(sync_env):
    sync_env.store.update({"a.json": b"{}", "sub/b.txt": b"hello"})
    result = sync.snapshot_bucket_to_dataset("Surn/b", "Surn/Storage")
    assert result["files"] == ["a.json", "sub/b.txt"]
    assert len(sync_env.commits) == 1
    assert result["commit"] == "abc"


# --- MCP tools ---------------------------------------------------------------
@pytest.fixture
def tools():
    return StorageTools(private_repo="Surn/Storage", public_repo="Surn/WordLists", auth_token="mcp-secret")


def test_mcp_public_read(tools, hub):
    hub.put_json("Surn/WordLists", "w.json", [1, 2])
    assert tools.read_json("w.json") == [1, 2]
    assert tools.file_url("w.json") == "https://huggingface.co/datasets/Surn/WordLists/resolve/main/w.json"


def test_mcp_private_requires_auth(tools, hub):
    hub.put_json("Surn/Storage", "p.json", {"p": 1})
    with pytest.raises(NotAllowed):
        tools.read_json("p.json", repo="private")
    with pytest.raises(NotAllowed):
        tools.read_json("p.json", repo="private", token="wrong")
    assert tools.read_json("p.json", repo="private", token="mcp-secret") == {"p": 1}


def test_mcp_rejects_other_repos_and_unsafe_paths(tools):
    with pytest.raises(NotAllowed):
        tools.read_json("x.json", repo="Someone/Else")
    with pytest.raises(NotAllowed):
        tools.read_json("../secrets.json")


def test_mcp_writes_only_private_with_auth(tools, monkeypatch):
    from hf_datastore import backend

    calls = []
    monkeypatch.setattr(backend, "_upload_json_to_repo", lambda data, repo, path, *a: calls.append((repo, path)) or True)
    with pytest.raises(NotAllowed):
        tools.write_json("p.json", {}, token=None)
    assert tools.write_json("p.json", {"a": 1}, token="mcp-secret") is True
    assert calls == [("Surn/Storage", "p.json")]


def test_mcp_prefix_restriction():
    t = StorageTools(private_repo="Surn/Storage", public_repo="Surn/WordLists", auth_token="s", path_prefixes=("wrdler",))
    with pytest.raises(NotAllowed):
        t.read_json("keys/issuers/x/private_key.json", repo="private", token="s")


def test_mcp_no_auth_token_configured_denies_private():
    t = StorageTools(private_repo="Surn/Storage", public_repo="Surn/WordLists", auth_token=None)
    with pytest.raises(NotAllowed):
        t.sync_status(token=None)
