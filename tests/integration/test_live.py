"""Live round-trips against the test dataset and the bucket. See it_env.py."""

from __future__ import annotations

import warnings

import it_env
import pytest
from it_env import _TOKEN, BUCKET, DATASET, PREFIX, bucket_paths, dataset_paths, live_env, live_session  # noqa: F401

if not (it_env._ENABLED and DATASET and BUCKET and it_env._TOKEN):
    pytest.skip(
        "live tests: set HF_DATASTORE_INTEGRATION=1, HF_DATASTORE_IT_DATASET, HF_DATASTORE_IT_BUCKET and HF_TOKEN",
        allow_module_level=True,
    )
if DATASET in it_env.FORBIDDEN:
    pytest.skip(f"refusing to run against {DATASET}", allow_module_level=True)

from hf_datastore import backend, bucket, crypto, dataset, shortener, sync, write_queue
from hf_datastore.errors import DecryptionError, RepoReadError

PNG = b"\x89PNG\r\n\x1a\n" + bytes(range(64))


def p(name: str) -> str:
    path = f"{PREFIX}/{name}"
    assert path.startswith("_hf_datastore_it/")
    return path


def commits() -> int:
    from huggingface_hub import HfApi

    return len(HfApi(token=_TOKEN).list_repo_commits(DATASET, repo_type="dataset"))


# ---------------------------------------------------------------- dataset
def test_dataset_json_text_roundtrip_and_missing(tmp_path):
    assert dataset._upload_json_to_repo({"k": [1, 2], "u": "é"}, DATASET, p("ds/data.json")) is True
    assert dataset._get_json_from_repo(DATASET, p("ds/data.json")) == {"k": [1, 2], "u": "é"}
    assert dataset._upload_text_to_repo("line1\r\nline2\n", DATASET, p("ds/note.txt")) is True
    # Legacy behavior: the text is read in universal-newline mode, so CRLF comes back as LF.
    assert dataset._get_text_from_repo(DATASET, p("ds/note.txt")) == "line1\nline2\n"
    assert dataset._get_json_from_repo(DATASET, p("ds/missing.json")) == []
    assert dataset._get_text_from_repo(DATASET, p("ds/missing.txt")) is None
    assert dataset._get_files_from_repo(DATASET, p("ds/missing.png")) is None


def test_dataset_files_and_listings(tmp_path):
    img = tmp_path / "pic.png"
    img.write_bytes(PNG)
    js = tmp_path / "a.json"
    js.write_text("{}")
    res = dataset.upload_files_to_repo([str(img), str(js)], DATASET, p("ds/files"))
    assert isinstance(res, list) and len(res) == 2
    links = sorted(link for _, link in res)
    assert links == [
        f"https://huggingface.co/datasets/{DATASET}/resolve/main/{p('ds/files')}/a.json",
        f"https://huggingface.co/datasets/{DATASET}/resolve/main/{p('ds/files')}/pic.png",
    ]
    local = dataset._get_files_from_repo(DATASET, p("ds/files/pic.png"))
    assert local and open(local, "rb").read() == PNG
    assert dataset._list_repo_files_in_folder(DATASET, p("ds/files")) == ["a.json", "pic.png"]
    assert dataset._list_repo_folders(DATASET, p("ds")) == ["files"]
    assert dataset._list_repo_folders(DATASET, p("nope")) == []
    assert dataset._list_repo_files_in_folder(DATASET, p("nope")) == []


def test_dataset_missing_repo_returns_empty():
    # Legacy contract: a missing repository or file returns the empty result.
    assert dataset._get_json_from_repo("Surn/hf-datastore-it-no-such-repo-xyz", p("x.json")) == []


# ---------------------------------------------------------------- bucket
def test_bucket_json_text_roundtrip_and_missing():
    assert bucket.upload_json_to_bucket({"b": True}, BUCKET, p("bk/data.json")) is True
    assert bucket.get_json_from_bucket(BUCKET, p("bk/data.json")) == {"b": True}
    assert bucket.upload_text_to_bucket("alpha\nbeta\n", BUCKET, p("bk/note.txt")) is True
    assert bucket.get_text_from_bucket(BUCKET, p("bk/note.txt")) == "alpha\nbeta\n"
    assert bucket.get_json_from_bucket(BUCKET, p("bk/missing.json")) == []
    assert bucket.get_text_from_bucket(BUCKET, p("bk/missing.txt")) is None
    assert bucket.get_files_from_bucket(BUCKET, p("bk/missing.png")) is None


def test_bucket_files_listings_and_urls(tmp_path):
    img = tmp_path / "pic.png"
    img.write_bytes(PNG)
    res = bucket.upload_files_to_bucket([str(img)], BUCKET, p("bk/files/inner"))
    assert res == [("bucket upload ok", f"https://huggingface.co/datasets/{DATASET}/resolve/main/{p('bk/files/inner')}/pic.png")]
    assert bucket.bucket_file_url(BUCKET, p("bk/files/inner/pic.png")) == (
        f"https://huggingface.co/buckets/{BUCKET}/resolve/{p('bk/files/inner/pic.png')}"
    )
    local = bucket.get_files_from_bucket(BUCKET, p("bk/files/inner/pic.png"))
    assert local and open(local, "rb").read() == PNG
    assert bucket.list_bucket_files_in_folder(BUCKET, p("bk/files/inner")) == ["pic.png"]
    assert bucket.list_bucket_folders(BUCKET, p("bk/files")) == ["inner"]
    assert bucket.list_bucket_folders(BUCKET, p("bk")) == ["files"]
    assert "data.json" in bucket.list_bucket_files_in_folder(BUCKET, p("bk"))
    assert bucket.list_bucket_folders(BUCKET, p("nope")) == []
    assert bucket.list_bucket_files_in_folder(BUCKET, p("nope")) == []


def test_bucket_missing_bucket_is_a_failure_not_missing():
    bad = "Surn/hf-datastore-it-no-such-bucket-xyz"
    with pytest.raises(RepoReadError):
        bucket.get_json_from_bucket(bad, p("x.json"))
    with pytest.raises(RepoReadError):
        bucket.get_text_from_bucket(bad, p("x.txt"))
    with pytest.raises(RepoReadError):
        bucket.list_bucket_folders(bad, PREFIX)
    with pytest.raises(RepoReadError):
        bucket.list_bucket_files_in_folder(bad, PREFIX)
    assert bucket.upload_json_to_bucket({}, bad, p("never.json")) is False


def test_bucket_file_urls_are_fetchable():
    import urllib.request

    assert bucket.upload_json_to_bucket({"u": 1}, BUCKET, p("bk/url.json")) is True
    url = bucket.bucket_file_url(BUCKET, p("bk/url.json"))
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {_TOKEN}"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        assert resp.status == 200
        assert b'"u": 1' in resp.read()


# ---------------------------------------------------------------- backend
def test_backend_bucket_selection(monkeypatch):
    monkeypatch.setenv("HF_BUCKET_ID", BUCKET)
    assert backend.select_backend(DATASET) == backend.BUCKET
    assert backend.select_backend("Surn/SomeOtherRepo") == backend.DATASET
    assert backend._upload_json_to_repo({"via": "backend"}, DATASET, p("be/data.json")) is True
    assert p("be/data.json") in bucket_paths()
    assert p("be/data.json") not in dataset_paths()
    assert backend._get_json_from_repo(DATASET, p("be/data.json")) == {"via": "backend"}
    assert backend._list_repo_files_in_folder(DATASET, p("be")) == ["data.json"]


def test_backend_missing_in_bucket_does_not_fall_back(monkeypatch):
    # Present only in the dataset; missing in the bucket must stay missing.
    assert dataset._upload_json_to_repo({"only": "dataset"}, DATASET, p("be/only_ds.json")) is True
    assert dataset._upload_text_to_repo("only dataset", DATASET, p("be/only_ds.txt")) is True
    monkeypatch.setenv("HF_BUCKET_ID", BUCKET)
    assert backend._get_json_from_repo(DATASET, p("be/only_ds.json")) == []
    assert backend._get_text_from_repo(DATASET, p("be/only_ds.txt")) is None
    assert backend._get_files_from_repo(DATASET, p("be/only_ds.json")) is None
    assert backend._list_repo_files_in_folder(DATASET, p("be/none")) == []


def test_backend_bad_bucket_falls_back_to_dataset(monkeypatch):
    assert dataset._upload_json_to_repo({"only": "dataset"}, DATASET, p("be/only_ds.json")) is True
    assert dataset._upload_text_to_repo("only dataset", DATASET, p("be/only_ds.txt")) is True
    monkeypatch.setenv("HF_BUCKET_ID", "Surn/hf-datastore-it-no-such-bucket-xyz")
    assert backend._get_json_from_repo(DATASET, p("be/only_ds.json")) == {"only": "dataset"}
    assert backend._get_text_from_repo(DATASET, p("be/only_ds.txt")) == "only dataset"
    assert "only_ds.json" in backend._list_repo_files_in_folder(DATASET, p("be"))
    local = backend._get_files_from_repo(DATASET, p("be/only_ds.json"))
    assert local and b"only" in open(local, "rb").read()
    monkeypatch.setenv("HF_DATASTORE_BUCKET_FALLBACK", "false")
    with pytest.raises(RepoReadError):
        backend._get_json_from_repo(DATASET, p("be/only_ds.json"))


def test_backend_transport_error_falls_back(monkeypatch):
    assert dataset._upload_json_to_repo({"only": "dataset"}, DATASET, p("be/only_ds.json")) is True
    monkeypatch.setenv("HF_BUCKET_ID", BUCKET)

    def boom(*a, **k):
        raise ConnectionError("simulated transport error")

    monkeypatch.setattr(bucket._api(None).__class__, "download_bucket_files", boom)
    monkeypatch.setattr(bucket.HfApi, "download_bucket_files", boom)
    assert backend._get_json_from_repo(DATASET, p("be/only_ds.json")) == {"only": "dataset"}


def test_write_queue_flush_is_one_commit(monkeypatch):
    monkeypatch.setenv("HF_DATASET_WRITE_CACHE", "true")
    monkeypatch.setenv("HF_BUCKET_ID", BUCKET)
    assert backend.select_backend(DATASET) == backend.QUEUE
    before = commits()
    for i in range(3):
        assert backend._upload_json_to_repo({"i": i}, DATASET, p(f"q/f{i}.json")) is True
    assert backend._get_json_from_repo(DATASET, p("q/f2.json")) == {"i": 2}  # overlay
    assert p("q/f2.json") not in dataset_paths()
    assert write_queue.flush_uploads(DATASET) is True
    assert commits() == before + 1
    assert sorted(x for x in dataset_paths() if x.startswith(p("q/"))) == [p(f"q/f{i}.json") for i in range(3)]
    assert not any(x.startswith(p("q/")) for x in bucket_paths())
    assert dataset._get_json_from_repo(DATASET, p("q/f1.json")) == {"i": 1}


# ---------------------------------------------------------------- sync
def test_sync_and_verify(monkeypatch):
    for name, data in [("s1.json", {"s": 1}), ("sub/s2.json", {"s": 2})]:
        assert dataset._upload_json_to_repo(data, DATASET, p(f"sync/{name}")) is True
    plan = sync.sync_bucket_from_dataset(DATASET, BUCKET, prefix=p("sync"), dry_run=True)
    assert sorted(plan["added"]) == [p("sync/s1.json"), p("sync/sub/s2.json")]
    assert not any(x.startswith(p("sync/")) for x in bucket_paths())
    plan = sync.sync_bucket_from_dataset(DATASET, BUCKET, prefix=p("sync"))
    assert sorted(plan["added"]) == [p("sync/s1.json"), p("sync/sub/s2.json")]
    assert bucket.get_json_from_bucket(BUCKET, p("sync/sub/s2.json")) == {"s": 2}
    v = sync.verify_sync(DATASET, BUCKET, prefix=p("sync"))
    assert v["in_sync"] is True, v
    # Change the bucket copy, verify notices, then re-sync repairs it.
    assert bucket.upload_json_to_bucket({"s": "changed"}, BUCKET, p("sync/s1.json")) is True
    v = sync.verify_sync(DATASET, BUCKET, prefix=p("sync"))
    assert v["in_sync"] is False and (v["size_mismatch"] or v["hash_mismatch"])
    plan = sync.sync_bucket_from_dataset(DATASET, BUCKET, prefix=p("sync"))
    assert plan["updated"] == [p("sync/s1.json")]
    assert sync.verify_sync(DATASET, BUCKET, prefix=p("sync"))["in_sync"] is True
    # Snapshot bucket -> dataset under a different folder is not possible (paths are kept),
    # so snapshot into the same paths: content identical, still one commit at most.
    before = commits()
    snap = sync.snapshot_bucket_to_dataset(BUCKET, DATASET, prefix=p("sync"))
    assert sorted(snap["files"]) == [p("sync/s1.json"), p("sync/sub/s2.json")]
    assert commits() <= before + 1
    assert dataset._get_json_from_repo(DATASET, p("sync/s1.json")) == {"s": 1}


# ---------------------------------------------------------------- shortener and crypto
def test_shortener_against_test_dataset():
    jf = p("short/shortener.json")
    status, sid = shortener.gen_full_url(full_url="https://example.com/a", repo_id=DATASET, json_file=jf)
    assert status == "created_short" and sid
    assert shortener.gen_full_url(short_url=sid, repo_id=DATASET, json_file=jf) == ("success_retrieved_full", "https://example.com/a")
    assert shortener.gen_full_url(full_url="https://example.com/a", repo_id=DATASET, json_file=jf) == ("success_retrieved_short", sid)
    assert jf in dataset_paths()


def test_crypto_roundtrip_under_prefix():
    secret = "integration-test-secret-" + PREFIX
    token = crypto.encrypt_text("private-material", secret, salt=b"it", info=b"it")
    path = p("crypto/secret.json")
    assert dataset._upload_json_to_repo({"token": token}, DATASET, path) is True
    stored = dataset._get_json_from_repo(DATASET, path)
    assert crypto.decrypt_text(stored["token"], secret, salt=b"it", info=b"it") == "private-material"
    with pytest.raises(DecryptionError):
        crypto.decrypt_text(stored["token"], "wrong", salt=b"it", info=b"it")

    # Issuer keys: store_issuer_keypair writes keys/issuers/, outside the prefix, so
    # write the same record shape under the prefix and read it back through the same decrypt path.
    enc = crypto.encrypt_issuer_private_key("z3u2fakePrivate")
    rec = {"issuer_id": "it", "encrypted_private_key": enc, "encryption_method": crypto.FERNET_METHOD}
    assert dataset._upload_json_to_repo(rec, DATASET, p("crypto/issuer/private_key.json")) is True
    got = dataset._get_json_from_repo(DATASET, p("crypto/issuer/private_key.json"))
    assert crypto.issuer_key_format(got) == "fernet"
    assert crypto.decrypt_issuer_private_key(got["encrypted_private_key"]) == "z3u2fakePrivate"

    # migrate_issuer_keys always reads keys/issuers/, so it is not run live. Check the
    # legacy XOR -> Fernet conversion it performs, on fake data stored under the prefix.
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        legacy = crypto._encrypt_private_key("z3u2legacyFake")
    lpath = p("crypto/issuer/legacy_private_key.json")
    assert dataset._upload_json_to_repo({"encrypted_private_key": legacy, "encryption_method": crypto.LEGACY_XOR_METHOD}, DATASET, lpath)
    lrec = dataset._get_json_from_repo(DATASET, lpath)
    assert crypto.issuer_key_format(lrec) == "xor"
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        plain = crypto._decrypt_private_key(lrec["encrypted_private_key"])
    migrated = dict(lrec, encrypted_private_key=crypto.encrypt_issuer_private_key(plain), encryption_method=crypto.FERNET_METHOD)
    assert dataset._upload_json_to_repo(migrated, DATASET, lpath) is True
    again = dataset._get_json_from_repo(DATASET, lpath)
    assert crypto.issuer_key_format(again) == "fernet"
    assert crypto.decrypt_issuer_private_key(again["encrypted_private_key"]) == "z3u2legacyFake"


def test_bad_bucket_upload_returns_false_and_logs_not_found(caplog):
    bad = "Surn/hf-datastore-it-no-such-bucket-xyz"
    with caplog.at_level("ERROR", logger="hf_datastore.bucket"):
        assert bucket.upload_json_to_bucket({"x": 1}, bad, p("never.json")) is False
        assert bucket.upload_text_to_bucket("x", bad, p("never.txt")) is False
    assert caplog.text.count(f"Bucket {bad} not found (or no access)") == 2
    assert bucket.bucket_exists(bad) is False
    assert bucket.bucket_exists(BUCKET) is True
    assert not any("never." in x for x in bucket_paths())


def test_bucket_batch_read_many(monkeypatch):
    import logging
    import time

    paths = [p(f"batch/{i}/settings.json") for i in range(5)]
    for i, path in enumerate(paths):
        assert bucket.upload_json_to_bucket({"i": i}, BUCKET, path) is True
    expected = {path: {"i": i} for i, path in enumerate(paths)}

    records: list[str] = []

    class Grab(logging.Handler):
        def emit(self, record):
            records.append(record.getMessage())

    handler = Grab()
    http_log = logging.getLogger("httpx2")
    http_log.addHandler(handler)
    old_level = http_log.level
    http_log.setLevel(logging.INFO)
    try:
        t0 = time.perf_counter()
        seq = {path: bucket.get_json_from_bucket(BUCKET, path) for path in paths}
        t_seq = time.perf_counter() - t0
        seq_reqs = list(records)
        records.clear()
        t0 = time.perf_counter()
        many = bucket.get_json_many_from_bucket(BUCKET, paths)
        t_many = time.perf_counter() - t0
        many_reqs = list(records)
    finally:
        http_log.removeHandler(handler)
        http_log.setLevel(old_level)

    assert seq == expected
    assert many == expected
    missing = p("batch/none/settings.json")
    assert bucket.get_json_many_from_bucket(BUCKET, [paths[0], missing]) == {paths[0]: {"i": 0}, missing: []}

    monkeypatch.setenv("HF_BUCKET_ID", BUCKET)
    assert backend._get_json_many_from_repo(DATASET, [*paths, missing]) == {**expected, missing: []}
    assert dataset._upload_json_to_repo({"only": "dataset"}, DATASET, missing) is True
    monkeypatch.setenv("HF_BUCKET_ID", BUCKET)
    # Missing in the bucket stays missing, even though the dataset has it.
    assert backend._get_json_many_from_repo(DATASET, [paths[0], missing]) == {paths[0]: {"i": 0}, missing: []}
    monkeypatch.setenv("HF_BUCKET_ID", "Surn/hf-datastore-it-no-such-bucket-xyz")
    assert backend._get_json_many_from_repo(DATASET, [paths[0], missing]) == {paths[0]: [], missing: {"only": "dataset"}}

    def short(msgs):
        return [m.split("huggingface.co", 1)[-1].split("?")[0][:90] for m in msgs if "HTTP Request" in m]

    print(f"\nsequential: {t_seq:.2f}s, {len(short(seq_reqs))} requests: {short(seq_reqs)}")
    print(f"batched:    {t_many:.2f}s, {len(short(many_reqs))} requests: {short(many_reqs)}")
