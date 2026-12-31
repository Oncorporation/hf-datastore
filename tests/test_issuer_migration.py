from __future__ import annotations

import copy
import warnings

import pytest

from hf_datastore import backend, crypto

SECRET = "issuer-secret-for-tests"
A = "https://example.edu/issuers/1"
B = "https://example.edu/issuers/2"
C = "https://example.edu/issuers/3"


def safe(issuer_id):
    return crypto._safe_issuer_id(issuer_id)


@pytest.fixture
def store(monkeypatch):
    monkeypatch.setenv("HF_DATASTORE_ISSUER_SECRET", SECRET)
    data: dict = {}
    monkeypatch.setattr(backend, "_upload_json_to_repo", lambda d, repo, path, *a: data.__setitem__(path, copy.deepcopy(d)) or True)
    monkeypatch.setattr(backend, "_get_json_from_repo", lambda repo, path, *a: copy.deepcopy(data.get(path, [])))
    return data


def put_legacy(store, issuer_id, public="pub", private="priv-legacy"):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        enc = crypto._encrypt_private_key(private)
    s = safe(issuer_id)
    store[f"keys/issuers/{s}/private_key.json"] = {
        "issuer_id": issuer_id,
        "encrypted_private_key": enc,
        "key_type": "Ed25519VerificationKey2020",
        "created_at": "2026-01-01T00:00:00+00:00",
        "encryption_method": "basic_xor",
    }
    store[f"keys/issuers/{s}/public_key.json"] = {"issuer_id": issuer_id, "public_key": public}
    reg = store.setdefault("keys/global/verification_methods.json", {"verification_methods": []})
    reg["verification_methods"].append({"issuer_id": issuer_id, "safe_issuer_id": s, "public_key": public})


def test_new_keys_are_fernet(store):
    assert crypto.store_issuer_keypair(A, "pub", "priv-new") is True
    rec = store[f"keys/issuers/{safe(A)}/private_key.json"]
    assert rec["encryption_method"] == "fernet_hkdf"
    assert rec["encrypted_private_key"].startswith("gAAAAA")
    assert set(rec) == {"issuer_id", "encrypted_private_key", "key_type", "created_at", "encryption_method"}
    assert "priv-new" not in rec["encrypted_private_key"]
    assert crypto.get_issuer_keypair(A) == ("pub", "priv-new")


def test_new_key_without_secret_fails_closed(store, monkeypatch):
    monkeypatch.delenv("HF_DATASTORE_ISSUER_SECRET")
    assert crypto.store_issuer_keypair(A, "pub", "priv") is False
    assert store == {}


def test_legacy_xor_still_readable_with_warning(store):
    put_legacy(store, A)
    with pytest.warns(DeprecationWarning):
        assert crypto.get_issuer_keypair(A) == ("pub", "priv-legacy")


def test_fernet_read_with_wrong_secret_returns_none(store, monkeypatch):
    crypto.store_issuer_keypair(A, "pub", "priv-new")
    monkeypatch.setenv("HF_DATASTORE_ISSUER_SECRET", "other-secret")
    assert crypto.get_issuer_keypair(A) == (None, None)


def test_format_detection():
    assert crypto.issuer_key_format({"encryption_method": "basic_xor", "encrypted_private_key": "gAAAAAx"}) == "xor"
    assert crypto.issuer_key_format({"encryption_method": "fernet_hkdf"}) == "fernet"
    assert crypto.issuer_key_format({"encryption_method": "other"}) == "unknown"
    assert crypto.issuer_key_format({"encrypted_private_key": "gAAAAAbc"}) == "fernet"
    assert crypto.issuer_key_format({"encrypted_private_key": "QUJD"}) == "xor"


def test_migration_dry_run_changes_nothing(store):
    put_legacy(store, A)
    crypto.store_issuer_keypair(B, "pubB", "privB")
    before = copy.deepcopy(store)
    summary = crypto.migrate_issuer_keys()
    assert summary["dry_run"] is True
    assert summary["migrated"] == [A]
    assert summary["already_fernet"] == [B]
    assert summary["failed"] == []
    assert store == before


def test_migration_rewrites_only_key_fields(store):
    put_legacy(store, A)
    put_legacy(store, B, public="pubB", private="privB")
    crypto.store_issuer_keypair(C, "pubC", "privC")
    before = copy.deepcopy(store)
    summary = crypto.migrate_issuer_keys(dry_run=False)
    assert sorted(summary["migrated"]) == [A, B]
    assert summary["already_fernet"] == [C]
    rec = store[f"keys/issuers/{safe(A)}/private_key.json"]
    old = before[f"keys/issuers/{safe(A)}/private_key.json"]
    assert rec["encryption_method"] == "fernet_hkdf"
    assert rec["encrypted_private_key"] != old["encrypted_private_key"]
    for k in ("issuer_id", "key_type", "created_at"):
        assert rec[k] == old[k]
    assert set(rec) == set(old)
    assert store["keys/global/verification_methods.json"] == before["keys/global/verification_methods.json"]
    assert store[f"keys/issuers/{safe(A)}/public_key.json"] == before[f"keys/issuers/{safe(A)}/public_key.json"]
    assert crypto.get_issuer_keypair(A) == ("pub", "priv-legacy")
    assert crypto.get_issuer_keypair(B) == ("pubB", "privB")
    again = crypto.migrate_issuer_keys(dry_run=False)
    assert again["migrated"] == [] and sorted(again["already_fernet"]) == [A, B, C]


def test_migration_selected_ids_and_failures(store):
    put_legacy(store, A)
    summary = crypto.migrate_issuer_keys(issuer_ids=[A, "https://example.edu/issuers/missing"], dry_run=False)
    assert summary["migrated"] == [A]
    assert summary["failed"] == ["https://example.edu/issuers/missing"]
    assert "not found" in summary["errors"]["https://example.edu/issuers/missing"]


def test_migration_without_secret_does_nothing(store, monkeypatch):
    put_legacy(store, A)
    before = copy.deepcopy(store)
    monkeypatch.delenv("HF_DATASTORE_ISSUER_SECRET")
    summary = crypto.migrate_issuer_keys(dry_run=False)
    assert "error" in summary and store == before


def test_migration_upload_failure_reported(store, monkeypatch):
    put_legacy(store, A)
    monkeypatch.setattr(backend, "_upload_json_to_repo", lambda *a, **k: False)
    summary = crypto.migrate_issuer_keys(dry_run=False)
    assert summary["failed"] == [A] and summary["migrated"] == []


def test_migration_token_override(store, monkeypatch):
    from hf_datastore.config import get_token

    put_legacy(store, A)
    seen = []
    orig = backend._get_json_from_repo

    def spy(*a, **k):
        seen.append(get_token())
        return orig(*a, **k)

    monkeypatch.setattr(backend, "_get_json_from_repo", spy)
    crypto.migrate_issuer_keys(token="hf_migration_token")
    assert seen and all(t == "hf_migration_token" for t in seen)
    assert get_token() != "hf_migration_token"
