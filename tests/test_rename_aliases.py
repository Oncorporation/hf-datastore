from __future__ import annotations

from hf_datastore.config import load_settings


def test_old_env_names_are_aliases(monkeypatch):
    monkeypatch.setenv("HF_STORAGE_BUCKET_FALLBACK", "false")
    monkeypatch.setenv("HF_STORAGE_MCP_PRIVATE_REPO", "Surn/Old")
    s = load_settings()
    assert s.bucket_fallback is False
    assert s.mcp_private_repo == "Surn/Old"


def test_new_env_names_win_over_old(monkeypatch):
    monkeypatch.setenv("HF_STORAGE_BUCKET_FALLBACK", "false")
    monkeypatch.setenv("HF_DATASTORE_BUCKET_FALLBACK", "true")
    assert load_settings().bucket_fallback is True


def test_old_toml_section_alias(tmp_path, monkeypatch):
    monkeypatch.delenv("HF_REPO_ID")
    (tmp_path / "pyproject.toml").write_text('[tool.hf_storage]\nhf_repo_id = "old/section"\n')
    assert load_settings().hf_repo_id == "old/section"
    (tmp_path / "pyproject.toml").write_text(
        '[tool.hf_storage]\nhf_repo_id = "old/section"\n[tool.hf_datastore]\nhf_repo_id = "new/section"\n'
    )
    assert load_settings().hf_repo_id == "new/section"


def test_old_env_file_alias(tmp_path, monkeypatch):
    monkeypatch.delenv("HF_REPO_ID")
    f = tmp_path / "old.env"
    f.write_text("HF_REPO_ID=from/old-env-file\n")
    monkeypatch.delenv("HF_DATASTORE_ENV_FILE", raising=False)
    monkeypatch.setenv("HF_STORAGE_ENV_FILE", str(f))
    assert load_settings().hf_repo_id == "from/old-env-file"
