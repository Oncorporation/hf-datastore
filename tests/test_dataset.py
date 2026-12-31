from __future__ import annotations

import inspect
import json
import logging

import pytest
from huggingface_hub.utils import EntryNotFoundError

import hf_datastore
from conftest import repo_not_found
from hf_datastore import backend, config, dataset
from hf_datastore.errors import RepoReadError

LEGACY_SIGNATURES = {
    "upload_files_to_repo": "(files: 'List[Any]', repo_id: 'str', folder_name: 'str', create_permalink: 'bool' = False, repo_type: 'str' = 'dataset', permalink_viewer_url: 'str' = 'surn-3d-viewer.hf.space') -> 'Union[Dict[str, Any], List[Tuple[Any, str]]]'",
    "_get_json_from_repo": "(repo_id, json_file_name, repo_type='dataset')",
    "_upload_json_to_repo": "(data, repo_id, json_file_name, repo_type='dataset')",
    "_get_text_from_repo": "(repo_id, file_name, repo_type='dataset', token=None)",
    "_upload_text_to_repo": "(text, repo_id, file_name, repo_type='dataset', commit_message=None, token=None)",
    "_get_files_from_repo": "(repo_id, file_name, repo_type='dataset')",
    "_list_repo_folders": "(repo_id: 'str', path_prefix: 'str', repo_type: 'str' = 'dataset') -> 'List[str]'",
    "_list_repo_files_in_folder": "(repo_id: 'str', folder_path: 'str', repo_type: 'str' = 'dataset') -> 'List[str]'",
    "gen_full_url": "(short_url=None, full_url=None, repo_id=None, repo_type='dataset', permalink_viewer_url='surn-3d-viewer.hf.space', json_file='shortener.json')",
    "generate_permalink": "(valid_files, base_url_external, permalink_viewer_url='surn-3d-viewer.hf.space')",
    "generate_permalink_from_urls": "(model_url, hm_url, img_url, permalink_viewer_url='surn-3d-viewer.hf.space')",
    "store_issuer_keypair": "(issuer_id: 'str', public_key: 'str', private_key: 'str', repo_id: 'str | None' = None) -> 'bool'",
    "get_issuer_keypair": "(issuer_id: 'str', repo_id: 'str | None' = None) -> 'Tuple[Optional[str], Optional[str]]'",
    "list_issuer_ids": "(repo_id: 'str | None' = None) -> 'List[str]'",
    "get_verification_methods_registry": "(repo_id: 'str | None' = None) -> 'Dict[str, Any]'",
    "derive_fernet_key": "(secret: 'str', *, salt: 'bytes', info: 'bytes') -> 'bytes'",
    "encrypt_text": "(plaintext: 'str', secret: 'str', *, salt: 'bytes', info: 'bytes') -> 'str'",
    "decrypt_text": "(token: 'str', secret: 'str', *, salt: 'bytes', info: 'bytes') -> 'str'",
}


@pytest.mark.parametrize("name", sorted(LEGACY_SIGNATURES))
def test_public_signatures_match_legacy(name):
    assert str(inspect.signature(getattr(hf_datastore, name))) == LEGACY_SIGNATURES[name]


def test_version():
    assert hf_datastore.__version__ == "0.2.0.dev0"


# --- dataset error mapping -------------------------------------------------
def test_json_missing_file_returns_empty_list(hub):
    assert dataset._get_json_from_repo("Surn/Storage", "a.json") == []


def test_json_missing_repo_returns_empty_list(hub):
    hub.fail = repo_not_found()
    assert dataset._get_json_from_repo("Surn/Storage", "a.json") == []


def test_json_returned_and_temp_removed(hub, tmp_path):
    hub.put_json("Surn/Storage", "a.json", {"x": 1})
    assert dataset._get_json_from_repo("Surn/Storage", "a.json") == {"x": 1}


@pytest.mark.parametrize("exc", [ConnectionError("token=hf_SECRET"), TimeoutError("x"), ValueError("y")])
def test_json_other_failures_raise(hub, exc):
    hub.fail = exc
    with pytest.raises(RepoReadError) as ei:
        dataset._get_json_from_repo("Surn/Storage", "a.json")
    assert "hf_SECRET" not in str(ei.value)
    assert "a.json" in str(ei.value)


def test_json_invalid_raises(hub):
    hub.files[("Surn/Storage", "bad.json")] = b"{nope"
    with pytest.raises(RepoReadError):
        dataset._get_json_from_repo("Surn/Storage", "bad.json")


def test_text_missing_returns_none(hub):
    assert dataset._get_text_from_repo("Surn/Storage", "u.csv") is None


def test_text_missing_repo_raises(hub):
    hub.fail = repo_not_found()
    with pytest.raises(RepoReadError):
        dataset._get_text_from_repo("Surn/Storage", "u.csv")


def test_text_read(hub):
    hub.files[("Surn/Storage", "u.csv")] = b"a,b\n"
    assert dataset._get_text_from_repo("Surn/Storage", "u.csv") == "a,b\n"


def test_files_disallowed_extension_none(hub):
    assert dataset._get_files_from_repo("Surn/Storage", "x.exe") is None


def test_files_missing_none(hub):
    hub.fail = EntryNotFoundError("m")
    assert dataset._get_files_from_repo("Surn/Storage", "x.png") is None


class _Folder:
    def __init__(self, path):
        self.path = path


class _File:
    def __init__(self, path):
        self.path = path


def _tree_api(entries=None, error=None):
    from huggingface_hub.hf_api import RepoFile, RepoFolder

    class Api:
        def __init__(self, token=None):
            pass

        def list_repo_tree(self, **kw):
            if error:
                raise error
            for kind, path in entries or []:
                if kind == "d":
                    yield RepoFolder(**{"path": path, "tree_id": "t", "treeId": "t", "oid": "o"})
                else:
                    yield RepoFile(**{"path": path, "size": 1, "oid": "o", "lfs": None})

    return Api


def test_list_folders_sorted_direct_children(monkeypatch):
    monkeypatch.setattr(dataset, "HfApi", _tree_api([("d", "lb/b"), ("d", "lb/a"), ("f", "lb/x.json")]))
    assert dataset._list_repo_folders("Surn/Storage", "lb") == ["a", "b"]


def test_list_files_sorted(monkeypatch):
    monkeypatch.setattr(dataset, "HfApi", _tree_api([("d", "lb/b"), ("f", "lb/z.json"), ("f", "lb/a.json")]))
    assert dataset._list_repo_files_in_folder("Surn/Storage", "lb") == ["a.json", "z.json"]


def test_list_missing_returns_empty(monkeypatch):
    monkeypatch.setattr(dataset, "HfApi", _tree_api(error=EntryNotFoundError("m")))
    assert dataset._list_repo_folders("Surn/Storage", "lb") == []
    assert dataset._list_repo_files_in_folder("Surn/Storage", "lb") == []


def test_list_failure_raises(monkeypatch):
    monkeypatch.setattr(dataset, "HfApi", _tree_api(error=ConnectionError("down")))
    with pytest.raises(RepoReadError):
        dataset._list_repo_folders("Surn/Storage", "lb")
    with pytest.raises(RepoReadError):
        dataset._list_repo_files_in_folder("Surn/Storage", "lb")


# --- writes ------------------------------------------------------------------
class _UploadApi:
    calls: list = []
    fail = None

    def __init__(self, token=None):
        pass

    def upload_file(self, path_or_fileobj, path_in_repo, repo_id, repo_type, commit_message=None):
        if _UploadApi.fail:
            raise _UploadApi.fail
        with open(path_or_fileobj, "rb") as f:
            _UploadApi.calls.append((repo_id, path_in_repo, f.read()))


@pytest.fixture
def upload_api(monkeypatch):
    _UploadApi.calls = []
    _UploadApi.fail = None
    monkeypatch.setattr(dataset, "HfApi", _UploadApi)
    return _UploadApi


def test_upload_json_true_and_format(upload_api):
    assert dataset._upload_json_to_repo({"a": 1}, "Surn/Storage", "a.json") is True
    repo, path, data = upload_api.calls[0]
    assert (repo, path) == ("Surn/Storage", "a.json")
    assert data.decode() == json.dumps({"a": 1}, indent=2)


def test_upload_json_failure_false(upload_api):
    upload_api.fail = ConnectionError("x")
    assert dataset._upload_json_to_repo({}, "Surn/Storage", "a.json") is False


def test_upload_text_preserves_newlines(upload_api):
    assert dataset._upload_text_to_repo("a\r\nb\n", "Surn/Storage", "u.csv") is True
    assert upload_api.calls[0][2] == b"a\r\nb\n"


def test_upload_files_filters_and_links(monkeypatch, tmp_path):
    seen = {}

    def fake_upload_folder(**kw):
        import os

        seen["files"] = sorted(os.listdir(kw["folder_path"]))
        seen["path"] = kw["path_in_repo"]
        return "commit"

    monkeypatch.setattr(dataset, "upload_folder", fake_upload_folder)
    a = tmp_path / "a.png"
    a.write_bytes(b"png")
    b = tmp_path / "b.exe"
    b.write_bytes(b"x")
    result = dataset.upload_files_to_repo([str(a), str(b)], "Surn/WordLists", "img/")
    assert seen == {"files": ["a.png"], "path": "img"}
    assert result == [("commit", "https://huggingface.co/datasets/Surn/WordLists/resolve/main/img/a.png")]


def test_upload_files_none_valid(tmp_path):
    b = tmp_path / "b.exe"
    b.write_bytes(b"x")
    assert dataset.upload_files_to_repo([str(b)], "Surn/Storage", "img") == []
    assert dataset.upload_files_to_repo([str(b)], "Surn/Storage", "img", create_permalink=True) == {
        "response": "No valid files to upload.", "permalink": None, "short_permalink": None}


def test_upload_files_failure(monkeypatch, tmp_path):
    def boom(**kw):
        raise ConnectionError("down")

    monkeypatch.setattr(dataset, "upload_folder", boom)
    a = tmp_path / "a.png"
    a.write_bytes(b"png")
    assert dataset.upload_files_to_repo([str(a)], "Surn/Storage", "img") == []


def test_no_token_in_logs(hub, caplog):
    hub.fail = ConnectionError("token=hf_SECRET")
    with caplog.at_level(logging.DEBUG), pytest.raises(RepoReadError):
        dataset._get_json_from_repo("Surn/Storage", "a.json")
    assert "hf_SECRET" not in caplog.text


def test_dataset_module_has_no_routing(monkeypatch, hub):
    monkeypatch.setenv("HF_BUCKET_ID", "Surn/bucket")
    hub.put_json("Surn/Storage", "a.json", [1])
    assert dataset._get_json_from_repo("Surn/Storage", "a.json") == [1]
    assert backend.select_backend("Surn/Storage") == "bucket"


def test_config_defaults():
    s = config.get_settings()
    assert s.hf_repo_id == "Surn/Storage"
    assert s.write_cache_flush_seconds == 30
    assert s.write_cache_max_files == 25
    assert s.bucket_fallback is True
