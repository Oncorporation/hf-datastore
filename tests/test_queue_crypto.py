from __future__ import annotations

import base64
import json

import pytest

from hf_datastore import backend, crypto, permalink, shortener, write_queue
from hf_datastore.write_queue import get_queue

SALT = b"test-salt"
INFO = b"test purpose v1"
SECRET = "a-long-random-secret-for-tests"


# --- write queue -------------------------------------------------------------
@pytest.fixture
def queue_mode(monkeypatch, bucket_api):
    monkeypatch.setenv("HF_DATASET_WRITE_CACHE", "true")
    monkeypatch.setenv("HF_DATASET_WRITE_CACHE_FLUSH_SECONDS", "3600")
    return bucket_api


def test_queue_json_overlay(queue_mode, hub):
    hub.put_json("Surn/Storage", "a.json", {"old": 1})
    assert backend._upload_json_to_repo({"new": 2}, "Surn/Storage", "a.json") is True
    assert backend._get_json_from_repo("Surn/Storage", "a.json") == {"new": 2}
    assert hub.downloads == []
    assert queue_mode.commits == []


def test_queue_coalesces_and_flushes_one_commit(queue_mode):
    for i in range(3):
        backend._upload_json_to_repo({"i": i}, "Surn/Storage", "a.json")
    backend._upload_json_to_repo({"b": 1}, "Surn/Storage", "b.json")
    assert get_queue().pending_count() == 2
    assert write_queue.flush_uploads() is True
    assert len(queue_mode.commits) == 1
    ops = dict(queue_mode.commits[0]["ops"])
    assert json.loads(ops["a.json"]) == {"i": 2}
    assert queue_mode.commits[0]["repo_id"] == "Surn/Storage"
    assert get_queue().pending_count() == 0


def test_queue_failed_flush_requeues_and_keeps_newer(queue_mode):
    backend._upload_json_to_repo({"v": 1}, "Surn/Storage", "a.json")
    queue_mode.commit_fail = ConnectionError("down")
    assert write_queue.flush_uploads() is False
    assert get_queue().pending_count() == 1
    queue_mode.commit_fail = None
    assert write_queue.flush_uploads() is True
    assert json.loads(dict(queue_mode.commits[0]["ops"])["a.json"]) == {"v": 1}


def test_queue_restore_does_not_overwrite_newer(queue_mode):
    q = get_queue()
    q.put("Surn/Storage", "dataset", "a.json", b"old")
    taken = q._take(None)
    q.put("Surn/Storage", "dataset", "a.json", b"new")
    q._restore(("Surn/Storage", "dataset"), taken[("Surn/Storage", "dataset")])
    assert q.get("Surn/Storage", "a.json") == b"new"


def test_queue_listing_overlay(queue_mode, monkeypatch):
    monkeypatch.setattr(backend.dataset, "_list_repo_folders", lambda *a, **k: ["2026-01-01"])
    monkeypatch.setattr(backend.dataset, "_list_repo_files_in_folder", lambda *a, **k: ["a.json"])
    write_queue.queue_json_upload({}, "Surn/Storage", "lb/2026-01-02/b.json")
    write_queue.queue_json_upload({}, "Surn/Storage", "lb/c.json")
    assert backend._list_repo_folders("Surn/Storage", "lb") == ["2026-01-01", "2026-01-02"]
    assert backend._list_repo_files_in_folder("Surn/Storage", "lb") == ["a.json", "c.json"]


def test_queue_files_snapshot_bytes(queue_mode, tmp_path):
    f = tmp_path / "a.png"
    f.write_bytes(b"png-bytes")
    res = backend.upload_files_to_repo([str(f)], "Surn/Storage", "img")
    assert res == [("queued", "https://huggingface.co/datasets/Surn/Storage/resolve/main/img/a.png")]
    f.unlink()
    assert get_queue().get("Surn/Storage", "img/a.png") == b"png-bytes"


def test_text_writes_not_queued(queue_mode, monkeypatch):
    calls = []
    monkeypatch.setattr(backend.dataset, "_upload_text_to_repo", lambda *a, **k: calls.append(a) or True)
    assert backend._upload_text_to_repo("x", "Surn/Storage", "u.csv") is True
    assert calls and get_queue().pending_count() == 0


def test_other_repo_not_queued(queue_mode, monkeypatch):
    calls = []
    monkeypatch.setattr(backend.dataset, "_upload_json_to_repo", lambda *a, **k: calls.append(a) or True)
    backend._upload_json_to_repo({}, "Surn/WordLists", "w.json")
    assert calls and get_queue().pending_count() == 0


def test_max_files_setting(queue_mode, monkeypatch):
    monkeypatch.setenv("HF_DATASET_WRITE_CACHE_MAX_FILES", "2")
    from hf_datastore import config

    assert config.get_settings().write_cache_max_files == 2


# --- crypto ------------------------------------------------------------------
def test_fernet_roundtrip_and_wrong_key():
    tok = crypto.encrypt_text("hello ✓", SECRET, salt=SALT, info=INFO)
    assert tok.startswith("gAAAAA")
    assert crypto.decrypt_text(tok, SECRET, salt=SALT, info=INFO) == "hello ✓"
    with pytest.raises(crypto.DecryptionError):
        crypto.decrypt_text(tok, "wrong", salt=SALT, info=INFO)
    with pytest.raises(crypto.DecryptionError):
        crypto.decrypt_text(tok, SECRET, salt=b"other", info=INFO)
    with pytest.raises(ValueError):
        crypto.derive_fernet_key("", salt=SALT, info=INFO)


def test_legacy_users_csv_token_still_decrypts():
    legacy = (
        "gAAAAABrE_YwmPWMw3_xvUUePLdq7dOBJ2NigOK2hoq8YkAZhc0wxRQkasNrqm0iDfswL2lWpZ2YywHWQMvhks8TkYvoqEuH0J"
        "_AUvn6tbFa-cy5f-VuKitMumM0sRl11ysRCS4UX9u_l_xgbsD95505shNdpFJmWg=="
    )
    out = crypto.decrypt_text(legacy, "compat-secret", salt=b"wrdler-users-csv", info=b"wrdler users.csv token encryption v1")
    assert out == "alice:wrdler_" + "a" * 43


def test_xor_legacy_unchanged_and_deprecated():
    with pytest.warns(DeprecationWarning):
        enc = crypto._encrypt_private_key("abc", "k")
    assert enc == base64.b64encode(bytes([ord("a") ^ ord("k"), ord("b") ^ ord("k"), ord("c") ^ ord("k")])).decode()
    with pytest.warns(DeprecationWarning):
        assert crypto._decrypt_private_key(enc, "k") == "abc"


def test_issuer_keypair_roundtrip_through_backend(monkeypatch):
    monkeypatch.setenv("HF_DATASTORE_ISSUER_SECRET", "issuer-secret-for-tests")
    store: dict = {}
    monkeypatch.setattr(backend, "_upload_json_to_repo", lambda data, repo, path, *a: store.__setitem__((repo, path), data) or True)
    monkeypatch.setattr(backend, "_get_json_from_repo", lambda repo, path, *a: store.get((repo, path), []))
    assert crypto.store_issuer_keypair("https://example.edu/issuers/1", "pub", "priv") is True
    assert store[("Surn/Storage", "keys/issuers/example.edu_issuers_1/private_key.json")]["encryption_method"] == "fernet_hkdf"
    assert ("Surn/Storage", "keys/issuers/example.edu_issuers_1/private_key.json") in store
    assert crypto.get_issuer_keypair("https://example.edu/issuers/1") == ("pub", "priv")
    assert crypto.list_issuer_ids() == ["https://example.edu/issuers/1"]
    assert crypto.get_issuer_keypair("https://example.edu/issuers/2") == (None, None)
    with pytest.raises(ValueError):
        crypto.store_issuer_keypair("", "a", "b")


# --- shortener and permalink -------------------------------------------------
def test_shortener(monkeypatch):
    store = {"data": []}
    monkeypatch.setattr(backend, "_get_json_from_repo", lambda *a: list(store["data"]))
    monkeypatch.setattr(backend, "_upload_json_to_repo", lambda data, *a: store.__setitem__("data", data) or True)
    assert shortener.gen_full_url() == ("error_repo_id_missing", None)
    assert shortener.gen_full_url(repo_id="Surn/Storage") == ("error_no_input", None)
    assert shortener.gen_full_url(full_url="https://x") == ("error_repo_id_missing", None)
    status, sid = shortener.gen_full_url(full_url="https://x", repo_id="Surn/Storage")
    assert status == "created_short" and len(sid) == 8
    assert shortener.gen_full_url(full_url="https://x", repo_id="Surn/Storage") == ("success_retrieved_short", sid)
    assert shortener.gen_full_url(short_url=sid, repo_id="Surn/Storage") == ("success_retrieved_full", "https://x")
    assert shortener.gen_full_url(short_url="nope", repo_id="Surn/Storage") == ("not_found_short", None)
    assert shortener.gen_full_url(sid, "https://x", repo_id="Surn/Storage") == ("exists_match", sid)
    assert shortener.gen_full_url(sid, "https://y", repo_id="Surn/Storage")[0] == "error_conflict_short_exists_different_full"


def test_permalinks(monkeypatch):
    files = ["m.glb", "a.png", "b.png"]
    url = permalink.generate_permalink(files, "https://base")
    assert url == "https://surn-3d-viewer.hf.space/?3d=https%3A%2F%2Fbase%2Fm.glb&hm=https%3A%2F%2Fbase%2Fa.png&image=https%3A%2F%2Fbase%2Fb.png"
    assert permalink.generate_permalink(["m.glb"], "https://base") is None
    monkeypatch.setenv("PERMALINK_VIEWER_URL", "viewer.example")
    assert permalink.generate_permalink_from_urls("m", "h", "i").startswith("https://viewer.example/?")
    assert permalink.generate_permalink_from_urls("m", "h", "i", "other.example").startswith("https://other.example/?")
