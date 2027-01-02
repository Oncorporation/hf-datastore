from __future__ import annotations

import os
import sys

import pytest

pytest.importorskip("streamlit")

import streamlit as st  # noqa: E402

from hf_datastore import backend, write_queue  # noqa: E402
from hf_datastore import streamlit as hst
from hf_datastore.errors import RepoReadError  # noqa: E402


@pytest.fixture(autouse=True)
def reset_streamlit_state(monkeypatch):
    monkeypatch.delenv("HF_DATASTORE_STREAMLIT_CACHE_TTL", raising=False)
    hst.clear_cache()
    hst._caches.clear()
    hst._secrets_runner = None
    try:
        st.cache_data.clear()
        st.cache_resource.clear()
    except Exception:
        pass
    yield
    hst.clear_cache()
    hst._caches.clear()
    hst._secrets_runner = None


class FakeSecrets(dict):
    pass


def use_secrets(monkeypatch, data):
    monkeypatch.setattr(st, "secrets", FakeSecrets(data))


def test_secrets_copied_without_overwriting_env(monkeypatch):
    use_secrets(monkeypatch, {"HF_REPO_ID": "secret/repo", "HF_BUCKET_ID": "secret/bucket", "UNRELATED": "x"})
    monkeypatch.setenv("HF_REPO_ID", "env/repo")
    monkeypatch.delenv("HF_BUCKET_ID", raising=False)
    applied = hst.configure_from_secrets()
    assert applied == ("HF_BUCKET_ID",)
    assert os.environ["HF_REPO_ID"] == "env/repo"
    assert os.environ["HF_BUCKET_ID"] == "secret/bucket"
    assert "UNRELATED" not in os.environ


def test_secrets_override_when_told(monkeypatch):
    use_secrets(monkeypatch, {"HF_REPO_ID": "secret/repo"})
    monkeypatch.setenv("HF_REPO_ID", "env/repo")
    hst.configure_from_secrets(override=True)
    assert os.environ["HF_REPO_ID"] == "secret/repo"


def test_secrets_run_once_per_process(monkeypatch):
    use_secrets(monkeypatch, {"HF_BUCKET_ID": "first"})
    monkeypatch.delenv("HF_BUCKET_ID", raising=False)
    hst.configure_from_secrets()
    use_secrets(monkeypatch, {"HF_BUCKET_ID": "second"})
    monkeypatch.delenv("HF_BUCKET_ID", raising=False)
    hst.configure_from_secrets()
    assert "HF_BUCKET_ID" not in os.environ


def test_secrets_section_and_aliases(monkeypatch):
    use_secrets(monkeypatch, {"hf": {"HF_STORAGE_BUCKET_FALLBACK": False, "HF_DATASET_WRITE_CACHE": True}})
    monkeypatch.delenv("HF_STORAGE_BUCKET_FALLBACK", raising=False)
    monkeypatch.delenv("HF_DATASET_WRITE_CACHE", raising=False)
    applied = hst.configure_from_secrets(prefix="hf")
    assert applied == ("HF_DATASET_WRITE_CACHE", "HF_STORAGE_BUCKET_FALLBACK")
    assert os.environ["HF_STORAGE_BUCKET_FALLBACK"] == "false"
    from hf_datastore import config

    assert config.get_settings().bucket_fallback is False


def test_secrets_keys_filter(monkeypatch):
    use_secrets(monkeypatch, {"HF_REPO_ID": "a/b", "HF_BUCKET_ID": "c/d"})
    monkeypatch.delenv("HF_REPO_ID", raising=False)
    monkeypatch.delenv("HF_BUCKET_ID", raising=False)
    assert hst.configure_from_secrets(keys=["HF_BUCKET_ID"]) == ("HF_BUCKET_ID",)
    assert "HF_REPO_ID" not in os.environ


def test_missing_secrets_does_nothing(monkeypatch):
    class Boom:
        def __getitem__(self, key):
            raise FileNotFoundError("No secrets found")

        def __iter__(self):
            raise FileNotFoundError("No secrets found")

    monkeypatch.setattr(st, "secrets", Boom())
    assert hst.configure_from_secrets() == ()


def test_missing_secrets_real_streamlit(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    try:
        result = hst.configure_from_secrets()
    except Exception as e:  # pragma: no cover
        pytest.fail(f"configure_from_secrets raised {type(e).__name__}")
    assert isinstance(result, tuple)


def test_missing_streamlit_raises_clear_error(monkeypatch):
    monkeypatch.setitem(sys.modules, "streamlit", None)
    with pytest.raises(ImportError, match=r"hf-datastore\[streamlit\]"):
        hst.cached_get_json("Surn/Storage", "a.json")
    with pytest.raises(ImportError, match=r"hf-datastore\[streamlit\]"):
        hst.configure_from_secrets()


def test_cached_json_reads_once(monkeypatch):
    calls = []
    monkeypatch.setattr(backend, "_get_json_from_repo", lambda *a: calls.append(a) or {"n": len(calls)})
    assert hst.cached_get_json("Surn/Storage", "a.json") == {"n": 1}
    assert hst.cached_get_json("Surn/Storage", "a.json") == {"n": 1}
    assert len(calls) == 1
    hst.clear_cache("cached_get_json")
    assert hst.cached_get_json("Surn/Storage", "a.json") == {"n": 2}


def test_cached_json_many_reads_once_and_bypasses_queue(monkeypatch):
    calls = []

    def fake(repo_id, paths, repo_type="dataset", max_workers=None):
        calls.append(tuple(paths))
        return {p: len(calls) for p in paths}

    monkeypatch.setattr(backend, "_get_json_many_from_repo", fake)
    assert hst.cached_get_json_many("Surn/Storage", ["a.json", "b.json"]) == {"a.json": 1, "b.json": 1}
    assert hst.cached_get_json_many("Surn/Storage", ("a.json", "b.json")) == {"a.json": 1, "b.json": 1}
    assert len(calls) == 1
    monkeypatch.setenv("HF_DATASET_WRITE_CACHE", "true")
    write_queue.get_queue().put("Surn/Storage", "dataset", "b.json", b'{"v": 9}')
    assert hst.cached_get_json_many("Surn/Storage", ["a.json", "b.json"]) == {"a.json": 2, "b.json": 2}
    write_queue.get_queue().reset()
    hst.clear_cache("cached_get_json_many")
    assert hst.cached_get_json_many("Surn/Storage", ["a.json"]) == {"a.json": 3}


def test_clear_cache_by_function_and_unknown(monkeypatch):
    calls = {"json": 0, "folders": 0}

    def rj(*a):
        calls["json"] += 1
        return []

    def rf(*a):
        calls["folders"] += 1
        return []

    monkeypatch.setattr(backend, "_get_json_from_repo", rj)
    monkeypatch.setattr(backend, "_list_repo_folders", rf)
    hst.cached_get_json("r/x", "a.json")
    hst.cached_list_folders("r/x", "lb")
    hst.clear_cache(["cached_list_folders"])
    hst.cached_get_json("r/x", "a.json")
    hst.cached_list_folders("r/x", "lb")
    assert calls == {"json": 1, "folders": 2}
    hst.clear_cache()
    hst.cached_get_json("r/x", "a.json")
    assert calls["json"] == 2
    with pytest.raises(ValueError):
        hst.clear_cache("nope")


def test_cached_text_token_not_in_key(monkeypatch):
    calls = []

    def rt(repo_id, file_name, repo_type="dataset", token=None):
        calls.append(token)
        return "text"

    monkeypatch.setattr(backend, "_get_text_from_repo", rt)
    assert hst.cached_get_text("r/x", "u.csv", token="hf_token_one") == "text"
    assert hst.cached_get_text("r/x", "u.csv", token="hf_token_two") == "text"
    assert calls == ["hf_token_one"]  # second call served from cache


def test_cached_listings_and_files(monkeypatch, tmp_path):
    monkeypatch.setattr(backend, "_list_repo_files_in_folder", lambda *a: ["a.json"])
    assert hst.cached_list_files_in_folder("r/x", "lb") == ["a.json"]
    src = tmp_path / "img.png"
    src.write_bytes(b"png")
    monkeypatch.setattr(backend, "_get_files_from_repo", lambda *a: str(src))
    p1 = hst.cached_get_files("r/x", "img.png")
    src.write_bytes(b"changed")
    p2 = hst.cached_get_files("r/x", "img.png")
    assert p1 != p2
    assert open(p2, "rb").read() == b"png"
    monkeypatch.setattr(backend, "_get_files_from_repo", lambda *a: None)
    hst.clear_cache("cached_get_files")
    assert hst.cached_get_files("r/x", "img.png") is None


def test_errors_are_not_cached(monkeypatch):
    calls = []

    def rj(*a):
        calls.append(1)
        if len(calls) == 1:
            raise RepoReadError("down")
        return {"ok": True}

    monkeypatch.setattr(backend, "_get_json_from_repo", rj)
    with pytest.raises(RepoReadError):
        hst.cached_get_json("r/x", "a.json")
    assert hst.cached_get_json("r/x", "a.json") == {"ok": True}


def test_queue_bypass(monkeypatch):
    monkeypatch.setenv("HF_DATASET_WRITE_CACHE", "true")
    values = iter([{"v": 1}, {"v": 2}, {"v": 3}])
    monkeypatch.setattr(backend, "_get_json_from_repo", lambda *a: next(values))
    assert hst.cached_get_json("Surn/Storage", "a.json") == {"v": 1}
    write_queue.get_queue().put("Surn/Storage", "dataset", "a.json", b'{"v": 9}')
    assert hst.cached_get_json("Surn/Storage", "a.json") == {"v": 2}  # bypass, not cached
    write_queue.get_queue().reset()
    assert hst.cached_get_json("Surn/Storage", "a.json") == {"v": 1}  # cached value again


def test_ttl_setting(monkeypatch):
    assert hst.cache_ttl() == 300
    monkeypatch.setenv("HF_DATASTORE_STREAMLIT_CACHE_TTL", "60")
    assert hst.cache_ttl() == 60
    monkeypatch.setenv("HF_DATASTORE_STREAMLIT_CACHE_TTL", "bad")
    assert hst.cache_ttl() == 300


def test_safe_get_json_fails_open(monkeypatch):
    warnings = []
    monkeypatch.setattr(st, "warning", lambda msg: warnings.append(msg))

    def boom(*a):
        raise RepoReadError("ConnectionError reading a.json")

    monkeypatch.setattr(backend, "_get_json_from_repo", boom)
    assert hst.safe_get_json("r/x", "a.json", default={"d": 1}) == {"d": 1}
    assert warnings == ["Couldn't reach storage, try again"]


def test_write_json_and_clear(monkeypatch):
    reads = []
    monkeypatch.setattr(backend, "_get_json_from_repo", lambda *a: reads.append(1) or {"n": len(reads)})
    hst.cached_get_json("r/x", "a.json")
    monkeypatch.setattr(backend, "_upload_json_to_repo", lambda *a: True)
    assert hst.write_json_and_clear({"x": 1}, "r/x", "a.json") is True
    assert hst.cached_get_json("r/x", "a.json") == {"n": 2}
    monkeypatch.setattr(backend, "_upload_json_to_repo", lambda *a: False)
    hst.cached_get_json("r/x", "a.json")
    assert hst.write_json_and_clear({}, "r/x", "a.json") is False
    assert hst.cached_get_json("r/x", "a.json") == {"n": 2}


def test_backend_writes_do_not_clear_cache(monkeypatch):
    reads = []
    monkeypatch.setattr(backend, "_get_json_from_repo", lambda *a: reads.append(1) or {"n": len(reads)})
    hst.cached_get_json("r/x", "a.json")
    hst.cached_get_json("r/x", "a.json")
    assert len(reads) == 1


def test_apptest_app():
    from streamlit.testing.v1 import AppTest

    def app():
        import streamlit as st

        from hf_datastore import backend
        from hf_datastore import streamlit as hst

        backend._get_json_from_repo = lambda *a: {"hello": "world"}
        st.write(str(hst.cached_get_json("Surn/Storage", "a.json")))
        st.write(str(hst.configure_from_secrets()))

    at = AppTest.from_function(app).run()
    assert not at.exception
    assert "hello" in at.markdown[0].value or any("hello" in str(m.value) for m in at.markdown)
