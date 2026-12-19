import hashlib

import boto3
import pytest
from moto import mock_aws

from app.core.config import Settings
from app.core.errors import ObjectExistsError, StorageError
from app.storage import LocalStorage, S3Storage, build_storage


@pytest.fixture
def s3():
    with mock_aws():
        client = boto3.client("s3", region_name="ap-south-1")
        client.create_bucket(Bucket="traceipo-test", CreateBucketConfiguration={"LocationConstraint": "ap-south-1"})
        yield S3Storage("traceipo-test", prefix="env/test", client=client)


@pytest.fixture(params=["local", "s3"])
def storage(request, tmp_path):
    if request.param == "local":
        return LocalStorage(tmp_path)
    return request.getfixturevalue("s3")


def test_roundtrip_exists_delete(storage):
    data = b"%PDF-1.7 hello"
    obj = storage.put("cases/1/rhp.pdf", data, "application/pdf")
    assert obj.size_bytes == len(data) and obj.sha256 == hashlib.sha256(data).hexdigest()
    assert storage.exists("cases/1/rhp.pdf")
    assert storage.get("cases/1/rhp.pdf") == data
    storage.delete("cases/1/rhp.pdf")
    assert not storage.exists("cases/1/rhp.pdf")
    storage.delete("cases/1/rhp.pdf")  # idempotent


def test_get_missing_raises(storage):
    with pytest.raises(StorageError):
        storage.get("nope/missing.bin")


def test_overwrite(storage):
    storage.put("a/b.txt", b"one")
    storage.put("a/b.txt", b"two")
    assert storage.get("a/b.txt") == b"two"


def test_check_ok(storage):
    storage.check()


@pytest.mark.parametrize("key", ["../etc/passwd", "/abs/path", "a/../../b", "a//b", "", "a\\b", "./x"])
def test_unsafe_keys_rejected(storage, key):
    with pytest.raises(StorageError):
        storage.put(key, b"x")


def test_s3_prefix_applied(s3):
    s3.put("k.txt", b"v")
    keys = [o["Key"] for o in s3.client.list_objects_v2(Bucket="traceipo-test")["Contents"]]
    assert keys == ["env/test/k.txt"]


def test_s3_check_fails_for_missing_bucket():
    with mock_aws():
        broken = S3Storage("does-not-exist", client=boto3.client("s3", region_name="ap-south-1"))
        with pytest.raises(StorageError):
            broken.check()


def test_factory_selects_backend(tmp_path):
    base = dict(secret_key="k" * 40, database_url="postgresql+psycopg://x/y")
    assert isinstance(build_storage(Settings(**base, local_storage_path=tmp_path)), LocalStorage)
    with mock_aws():
        s = build_storage(Settings(**base, storage_backend="s3", s3_bucket="traceipo-test"))
        assert isinstance(s, S3Storage)


def test_no_overwrite_mode_is_immutable(storage):
    storage.put("imm/original.pdf", b"first", overwrite=False)
    with pytest.raises(ObjectExistsError):
        storage.put("imm/original.pdf", b"second", overwrite=False)
    assert storage.get("imm/original.pdf") == b"first"


def test_streams_and_download_to_file(storage, tmp_path):
    import io

    payload = b"x" * (3 * 1024 * 1024 + 17)
    obj = storage.put("big/file.bin", io.BytesIO(payload))
    assert obj.size_bytes == len(payload) and obj.sha256 == hashlib.sha256(payload).hexdigest()
    dest = tmp_path / "copy.bin"
    storage.get_to_file("big/file.bin", dest)
    assert dest.read_bytes() == payload
    with pytest.raises(StorageError):
        storage.get_to_file("missing/file.bin", tmp_path / "nope.bin")
