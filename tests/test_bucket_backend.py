from __future__ import annotations

import json
import logging
from unittest.mock import Mock

import pytest

from hf_datastore import backend, bucket, config
from hf_datastore.errors import RepoReadError

B = "Surn/wrdler-storage"


def test_bucket_json_roundtrip(bucket_api):
    assert bucket.upload_json_to_bucket({"a": 1}, B, "a.json") is True
    assert bucket_api.store["a.json"].decode() == json.dumps({"a": 1}, indent=2)
    assert bucket.get_json_from_bucket(B, "a.json") == {"a": 1}


def test_bucket_json_missing_empty(bucket_api):
    assert bucket.get_json_from_bucket(B, "nope.json") == []


def test_bucket_json_failure_raises(bucket_api):
    bucket_api.fail = ConnectionError("token=hf_SECRET")
    with pytest.raises(RepoReadError) as ei:
        bucket.get_json_from_bucket(B, "a.json")
    assert "hf_SECRET" not in str(ei.value)


def test_bucket_json_invalid_raises(bucket_api):
    bucket_api.store["bad.json"] = b"{bad"
    with pytest.raises(RepoReadError):
        bucket.get_json_from_bucket(B, "bad.json")


def test_bucket_json_write_failure_false(bucket_api):
    bucket_api.fail = ConnectionError("x")
    assert bucket.upload_json_to_bucket({}, B, "a.json") is False


def test_bucket_text(bucket_api):
    assert bucket.get_text_from_bucket(B, "u.csv") is None
    assert bucket.upload_text_to_bucket("a\r\nb", B, "u.csv", commit_message="ignored") is True
    assert bucket_api.store["u.csv"] == b"a\r\nb"
    assert bucket.get_text_from_bucket(B, "u.csv") == "a\nb"  # universal newlines, as dataset text reads


def test_bucket_text_failure_raises(bucket_api):
    bucket_api.fail = ConnectionError("x")
    with pytest.raises(RepoReadError):
        bucket.get_text_from_bucket(B, "u.csv")


def test_bucket_files(bucket_api, tmp_path):
    assert bucket.get_files_from_bucket(B, "x.exe") is None
    assert bucket.get_files_from_bucket(B, "x.png") is None
    bucket_api.store["x.png"] = b"png"
    p = bucket.get_files_from_bucket(B, "x.png")
    assert p and open(p, "rb").read() == b"png"


def test_bucket_listing(bucket_api):
    bucket_api.store.update({"lb/a/1.json": b"1", "lb/b/2.json": b"2", "lb/top.json": b"3", "other/z": b""})
    assert bucket.list_bucket_folders(B, "lb") == ["a", "b"]
    assert bucket.list_bucket_files_in_folder(B, "lb") == ["top.json"]
    assert bucket.list_bucket_folders(B, "") == ["lb", "other"]
    assert bucket.list_bucket_folders(B, "missing") == []


def test_bucket_listing_failure_raises(bucket_api):
    bucket_api.fail = ConnectionError("x")
    with pytest.raises(RepoReadError):
        bucket.list_bucket_folders(B, "lb")
    with pytest.raises(RepoReadError):
        bucket.list_bucket_files_in_folder(B, "lb")


def test_bucket_upload_files_links_use_dataset_form(bucket_api, tmp_path):
    a = tmp_path / "a.png"
    a.write_bytes(b"png")
    b = tmp_path / "b.exe"
    b.write_bytes(b"x")
    res = bucket.upload_files_to_bucket([str(a), str(b)], B, "img/")
    assert res == [("bucket upload ok", "https://huggingface.co/datasets/Surn/Storage/resolve/main/img/a.png")]
    assert bucket_api.store["img/a.png"] == b"png"
    assert bucket.upload_files_to_bucket([str(b)], B, "img") == []


def test_bucket_upload_files_failure(bucket_api, tmp_path):
    bucket_api.fail = ConnectionError("down")
    a = tmp_path / "a.png"
    a.write_bytes(b"png")
    assert bucket.upload_files_to_bucket([str(a)], B, "img") == []
    res = bucket.upload_files_to_bucket([str(a)], B, "img", create_permalink=True)
    assert res["permalink"] is None and res["response"].startswith("Upload failed")


def test_unsafe_write_path_rejected(bucket_api):
    assert bucket.upload_json_to_bucket({}, B, "../x.json") is False
    assert bucket_api.store == {}


def test_url_helpers(monkeypatch):
    assert bucket.dataset_url_to_path("https://huggingface.co/datasets/Surn/Storage/resolve/main/a/b.json") == "a/b.json"
    assert bucket.dataset_url_to_path("https://example.com/x") is None
    assert bucket.bucket_file_url(B, "/p/q") == "https://huggingface.co/buckets/Surn/wrdler-storage/resolve/p/q"
    assert bucket.is_bucket_enabled() is False
    monkeypatch.setenv("HF_BUCKET_ID", B)
    assert bucket.is_bucket_enabled() is True


# --- backend selection -------------------------------------------------------
def test_selection_default_dataset():
    assert backend.select_backend("Surn/Storage") == "dataset"


def test_selection_bucket(monkeypatch):
    monkeypatch.setenv("HF_BUCKET_ID", B)
    assert backend.select_backend("Surn/Storage") == "bucket"
    assert backend.select_backend("Surn/WordLists") == "dataset"


def test_selection_queue_overrides_bucket_with_one_warning(monkeypatch, caplog):
    monkeypatch.setenv("HF_BUCKET_ID", B)
    monkeypatch.setenv("HF_DATASET_WRITE_CACHE", "true")
    with caplog.at_level(logging.WARNING):
        assert backend.select_backend("Surn/Storage") == "queue"
        assert backend.select_backend("Surn/Storage") == "queue"
    assert sum("overrides HF_BUCKET_ID" in r.message for r in caplog.records) == 1
    assert backend.select_backend("Surn/WordLists") == "dataset"


def test_empty_bucket_id_is_dataset(monkeypatch):
    monkeypatch.setenv("HF_BUCKET_ID", "")
    assert backend.select_backend("Surn/Storage") == "dataset"


# --- fallback ----------------------------------------------------------------
def test_bucket_read_failure_falls_back_to_dataset(monkeypatch, hub, bucket_api, caplog):
    monkeypatch.setenv("HF_BUCKET_ID", B)
    bucket_api.fail = ConnectionError("down")
    hub.put_json("Surn/Storage", "a.json", {"from": "dataset"})
    with caplog.at_level(logging.WARNING):
        assert backend._get_json_from_repo("Surn/Storage", "a.json") == {"from": "dataset"}
    assert "falling back" in caplog.text


def test_bucket_missing_file_does_not_fall_back(monkeypatch, hub, bucket_api):
    monkeypatch.setenv("HF_BUCKET_ID", B)
    hub.put_json("Surn/Storage", "deleted.json", {"old": True})
    assert backend._get_json_from_repo("Surn/Storage", "deleted.json") == []
    assert hub.downloads == []


def test_bucket_fallback_disabled(monkeypatch, hub, bucket_api):
    monkeypatch.setenv("HF_BUCKET_ID", B)
    monkeypatch.setenv("HF_DATASTORE_BUCKET_FALLBACK", "false")
    bucket_api.fail = ConnectionError("down")
    with pytest.raises(RepoReadError):
        backend._get_json_from_repo("Surn/Storage", "a.json")


def test_bucket_listing_failure_falls_back(monkeypatch, bucket_api):
    monkeypatch.setenv("HF_BUCKET_ID", B)
    bucket_api.fail = ConnectionError("down")
    monkeypatch.setattr(backend.dataset, "_list_repo_folders", lambda *a, **k: ["from-dataset"])
    assert backend._list_repo_folders("Surn/Storage", "lb") == ["from-dataset"]


def test_bucket_listing_reads_bucket(monkeypatch, bucket_api):
    monkeypatch.setenv("HF_BUCKET_ID", B)
    bucket_api.store["lb/a/x.json"] = b"1"
    assert backend._list_repo_folders("Surn/Storage", "lb") == ["a"]


def test_other_repo_never_uses_bucket(monkeypatch, hub, bucket_api):
    monkeypatch.setenv("HF_BUCKET_ID", B)
    bucket_api.store["w.json"] = b"[9]"
    hub.put_json("Surn/WordLists", "w.json", [1])
    assert backend._get_json_from_repo("Surn/WordLists", "w.json") == [1]


def test_text_missing_in_bucket_no_fallback(monkeypatch, hub, bucket_api):
    monkeypatch.setenv("HF_BUCKET_ID", B)
    hub.files[("Surn/Storage", "u.csv")] = b"old"
    assert backend._get_text_from_repo("Surn/Storage", "u.csv") is None
    assert hub.downloads == []


def test_text_bucket_failure_falls_back(monkeypatch, hub, bucket_api):
    monkeypatch.setenv("HF_BUCKET_ID", B)
    bucket_api.fail = ConnectionError("down")
    hub.files[("Surn/Storage", "u.csv")] = b"old"
    assert backend._get_text_from_repo("Surn/Storage", "u.csv") == "old"


def test_bucket_write_goes_to_bucket(monkeypatch, bucket_api):
    monkeypatch.setenv("HF_BUCKET_ID", B)
    assert backend._upload_json_to_repo({"a": 1}, "Surn/Storage", "a.json") is True
    assert "a.json" in bucket_api.store


def test_bucket_write_failure_returns_false_by_default(monkeypatch, bucket_api):
    monkeypatch.setenv("HF_BUCKET_ID", B)
    bucket_api.fail = ConnectionError("down")
    assert backend._upload_json_to_repo({"a": 1}, "Surn/Storage", "a.json") is False
    assert backend.get_resync_paths() == []


def test_bucket_write_fallback_records_resync(monkeypatch, bucket_api, upload_capture):
    monkeypatch.setenv("HF_BUCKET_ID", B)
    monkeypatch.setenv("HF_DATASTORE_BUCKET_WRITE_FALLBACK", "true")
    bucket_api.fail = ConnectionError("down")
    assert backend._upload_json_to_repo({"a": 1}, "Surn/Storage", "a.json") is True
    assert backend.get_resync_paths() == [("Surn/Storage", "a.json")]


@pytest.fixture
def upload_capture(monkeypatch):
    from hf_datastore import dataset

    calls = []

    class Api:
        def __init__(self, token=None):
            pass

        def upload_file(self, path_or_fileobj, path_in_repo, repo_id, repo_type, commit_message=None):
            calls.append((repo_id, path_in_repo))

    monkeypatch.setattr(dataset, "HfApi", Api)
    return calls


def test_configure_overrides_env(monkeypatch):
    monkeypatch.setenv("HF_BUCKET_ID", B)
    config.configure(hf_bucket_id=None, hf_repo_id="Surn/Storage")
    # configure() stores the Settings object; None means "not set" only for load_settings overrides
    assert config.get_settings().hf_repo_id == "Surn/Storage"


# --- missing bucket on writes -------------------------------------------------
def _bucket_not_found():
    from huggingface_hub.utils import BucketNotFoundError

    response = Mock()
    response.status_code = 404
    response.headers = {}
    response.text = "missing"
    response.request = None
    try:
        return BucketNotFoundError("missing", response=response)
    except TypeError:
        return BucketNotFoundError("missing")


def _with_bucket_info(bucket_api, monkeypatch, outcome):
    calls = []

    def bucket_info(self, bucket_id, *, token=None):
        calls.append((bucket_id, token))
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(bucket_api, "bucket_info", bucket_info, raising=False)
    return calls


def test_successful_write_does_not_check_bucket(bucket_api, monkeypatch):
    from hf_datastore import bucket

    calls = _with_bucket_info(bucket_api, monkeypatch, object())
    assert bucket.upload_json_to_bucket({"a": 1}, B, "a.json") is True
    assert calls == []


def test_failed_write_to_missing_bucket_logs_not_found(bucket_api, monkeypatch, caplog):
    from hf_datastore import bucket

    bucket_api.fail = ConnectionError("bare")
    calls = _with_bucket_info(bucket_api, monkeypatch, _bucket_not_found())
    with caplog.at_level("ERROR"):
        assert bucket.upload_json_to_bucket({"a": 1}, "Surn/Nope", "a.json") is False
        assert bucket.upload_text_to_bucket("x", "Surn/Nope", "a.txt", token="tok") is False
    assert len(calls) == 2
    assert calls[1] == ("Surn/Nope", "tok")
    assert caplog.text.count("Bucket Surn/Nope not found (or no access)") == 2
    assert "tok" not in caplog.text


def test_failed_file_upload_to_missing_bucket(bucket_api, monkeypatch, caplog, tmp_path):
    from hf_datastore import bucket

    img = tmp_path / "p.png"
    img.write_bytes(b"png")
    bucket_api.fail = ConnectionError("bare")
    _with_bucket_info(bucket_api, monkeypatch, _bucket_not_found())
    with caplog.at_level("ERROR"):
        assert bucket.upload_files_to_bucket([str(img)], "Surn/Nope", "f") == []
        res = bucket.upload_files_to_bucket([str(img)], "Surn/Nope", "f", create_permalink=True)
    assert isinstance(res, dict) and str(res["response"]).startswith("Upload failed")
    assert "Bucket Surn/Nope not found (or no access)" in caplog.text


def test_failed_write_existing_bucket_keeps_type_log(bucket_api, monkeypatch, caplog):
    from hf_datastore import bucket

    bucket_api.fail = ConnectionError("down")
    calls = _with_bucket_info(bucket_api, monkeypatch, object())
    with caplog.at_level("ERROR"):
        assert bucket.upload_json_to_bucket({"a": 1}, B, "a.json") is False
    assert len(calls) == 1
    assert "not found (or no access)" not in caplog.text
    assert "ConnectionError" in caplog.text


def test_bucket_exists(bucket_api, monkeypatch):
    from hf_datastore import bucket

    _with_bucket_info(bucket_api, monkeypatch, object())
    assert bucket.bucket_exists(B) is True
    _with_bucket_info(bucket_api, monkeypatch, _bucket_not_found())
    assert bucket.bucket_exists("Surn/Nope") is False


def test_missing_bucket_write_uses_write_fallback(monkeypatch, bucket_api, upload_capture, caplog):
    monkeypatch.setenv("HF_BUCKET_ID", "Surn/Nope")
    monkeypatch.setenv("HF_DATASTORE_BUCKET_WRITE_FALLBACK", "true")
    bucket_api.fail = ConnectionError("bare")
    _with_bucket_info(bucket_api, monkeypatch, _bucket_not_found())
    with caplog.at_level("ERROR"):
        assert backend._upload_json_to_repo({"a": 1}, "Surn/Storage", "a.json") is True
    assert backend.get_resync_paths() == [("Surn/Storage", "a.json")]
    assert "Bucket Surn/Nope not found (or no access)" in caplog.text
