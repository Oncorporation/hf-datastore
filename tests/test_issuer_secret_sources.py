"""Issuer-key secret precedence: configure() > HF_DATASTORE_ISSUER_SECRET > SPACE_SIGNING_SECRET."""

from __future__ import annotations

import logging

import pytest

from hf_datastore import config, crypto
from hf_datastore.config import resolve_issuer_secret

ISSUER = "issuer-secret-value"
SPACE = "space-signing-value"


@pytest.fixture(autouse=True)
def no_secrets(monkeypatch):
    monkeypatch.delenv("HF_DATASTORE_ISSUER_SECRET", raising=False)
    monkeypatch.delenv("SPACE_SIGNING_SECRET", raising=False)
    config.configure(None)


def test_configure_beats_both_env(monkeypatch):
    monkeypatch.setenv("HF_DATASTORE_ISSUER_SECRET", ISSUER)
    monkeypatch.setenv("SPACE_SIGNING_SECRET", SPACE)
    config.configure(issuer_secret="configured-value")
    assert resolve_issuer_secret() == ("configured-value", "configure()")


def test_issuer_env_beats_space_env(monkeypatch):
    monkeypatch.setenv("HF_DATASTORE_ISSUER_SECRET", ISSUER)
    monkeypatch.setenv("SPACE_SIGNING_SECRET", SPACE)
    assert resolve_issuer_secret() == (ISSUER, "HF_DATASTORE_ISSUER_SECRET")


def test_issuer_dotenv_beats_space_env(monkeypatch, tmp_path):
    env_file = tmp_path / "it.env"
    env_file.write_text(f"HF_DATASTORE_ISSUER_SECRET={ISSUER}\n")
    monkeypatch.setenv("HF_DATASTORE_ENV_FILE", str(env_file))
    monkeypatch.setenv("SPACE_SIGNING_SECRET", SPACE)
    assert resolve_issuer_secret() == (ISSUER, "HF_DATASTORE_ISSUER_SECRET (.env)")


def test_issuer_toml_beats_space(monkeypatch, tmp_path):
    (tmp_path / "hf_datastore.toml").write_text(f'[tool.hf_datastore]\nHF_DATASTORE_ISSUER_SECRET = "{ISSUER}"\n')
    monkeypatch.setenv("SPACE_SIGNING_SECRET", SPACE)
    assert resolve_issuer_secret() == (ISSUER, "HF_DATASTORE_ISSUER_SECRET (TOML)")


def test_space_env_fallback(monkeypatch):
    monkeypatch.setenv("SPACE_SIGNING_SECRET", SPACE)
    assert resolve_issuer_secret() == (SPACE, "SPACE_SIGNING_SECRET")
    assert crypto._issuer_secret() == SPACE


def test_space_dotenv_fallback(monkeypatch, tmp_path):
    env_file = tmp_path / "it.env"
    env_file.write_text(f"SPACE_SIGNING_SECRET={SPACE}\n")
    monkeypatch.setenv("HF_DATASTORE_ENV_FILE", str(env_file))
    assert resolve_issuer_secret() == (SPACE, "SPACE_SIGNING_SECRET (.env)")


def test_space_env_beats_space_dotenv(monkeypatch, tmp_path):
    env_file = tmp_path / "it.env"
    env_file.write_text("SPACE_SIGNING_SECRET=from-dotenv\n")
    monkeypatch.setenv("HF_DATASTORE_ENV_FILE", str(env_file))
    monkeypatch.setenv("SPACE_SIGNING_SECRET", SPACE)
    assert resolve_issuer_secret() == (SPACE, "SPACE_SIGNING_SECRET")


def test_absent_secret_fails_closed(monkeypatch, caplog):
    assert resolve_issuer_secret() == (None, None)
    with pytest.raises(crypto.IssuerSecretMissing) as exc:
        crypto._issuer_secret()
    assert "HF_DATASTORE_ISSUER_SECRET" in str(exc.value)
    assert "SPACE_SIGNING_SECRET" in str(exc.value)


def test_debug_log_names_source_not_value(monkeypatch, caplog):
    monkeypatch.setenv("SPACE_SIGNING_SECRET", SPACE)
    with caplog.at_level(logging.DEBUG, logger="hf_datastore.crypto"):
        crypto._issuer_secret()
    assert "Issuer secret source: SPACE_SIGNING_SECRET" in caplog.text
    assert SPACE not in caplog.text


def test_domain_separation_from_wrdler_users_csv():
    # Wrdler wrdler/modules/user_tokens.py (7b67379): users.csv HKDF parameters.
    wrdler_salt = b"wrdler-users-csv"
    wrdler_info = b"wrdler users.csv token encryption v1"
    assert crypto.ISSUER_KEY_SALT != wrdler_salt
    assert crypto.ISSUER_KEY_INFO != wrdler_info
    issuer_key = crypto.derive_fernet_key(SPACE, salt=crypto.ISSUER_KEY_SALT, info=crypto.ISSUER_KEY_INFO)
    users_key = crypto.derive_fernet_key(SPACE, salt=wrdler_salt, info=wrdler_info)
    assert issuer_key != users_key
    token = crypto.encrypt_text("secret", SPACE, salt=wrdler_salt, info=wrdler_info)
    with pytest.raises(crypto.DecryptionError):
        crypto.decrypt_text(token, SPACE, salt=crypto.ISSUER_KEY_SALT, info=crypto.ISSUER_KEY_INFO)
