"""存储抽象层单元测试。"""

from pathlib import Path
from unittest.mock import MagicMock

import pytest
from app.services.storage import LocalStorageBackend, OSSStorageBackend, get_storage_backend


@pytest.mark.asyncio
async def test_local_storage_upload_and_read(tmp_path: Path) -> None:
    backend = LocalStorageBackend(str(tmp_path))
    await backend.upload("test.mp3", b"fake audio")
    assert (tmp_path / "test.mp3").read_bytes() == b"fake audio"
    assert backend.get_local_path("test.mp3") == str(tmp_path / "test.mp3")


@pytest.mark.asyncio
async def test_local_storage_delete(tmp_path: Path) -> None:
    backend = LocalStorageBackend(str(tmp_path))
    await backend.upload("kb/test.pdf", b"fake pdf")
    assert (tmp_path / "kb" / "test.pdf").exists()

    await backend.delete("kb/test.pdf")
    assert not (tmp_path / "kb" / "test.pdf").exists()


@pytest.mark.asyncio
async def test_local_storage_delete_missing_file(tmp_path: Path) -> None:
    backend = LocalStorageBackend(str(tmp_path))
    await backend.delete("kb/missing.pdf")
    assert not (tmp_path / "kb" / "missing.pdf").exists()


@pytest.mark.asyncio
async def test_local_storage_download_url_returns_none(tmp_path: Path) -> None:
    backend = LocalStorageBackend(str(tmp_path))
    assert await backend.get_download_url("test.mp3") is None


@pytest.mark.asyncio
async def test_local_storage_missing_file(tmp_path: Path) -> None:
    backend = LocalStorageBackend(str(tmp_path))
    assert backend.get_local_path("missing.mp3") is None


def test_get_storage_backend_local(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.services.storage.settings.storage_type", "local")
    backend = get_storage_backend()
    assert isinstance(backend, LocalStorageBackend)


def test_get_storage_backend_oss_fallback_when_config_incomplete(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.services.storage.settings.storage_type", "oss")
    monkeypatch.setattr("app.services.storage.settings.oss_bucket", "")
    backend = get_storage_backend()
    assert isinstance(backend, LocalStorageBackend)


def test_oss_storage_backend_init_with_complete_config() -> None:
    backend = OSSStorageBackend(
        access_key_id="ak",
        access_key_secret="sk",
        bucket_name="test-bucket",
        internal_endpoint="oss-cn-beijing-internal.aliyuncs.com",
        external_endpoint="https://oss-cn-beijing.aliyuncs.com",
        prefix="easy-lessons/audio/",
        signed_url_expire=900,
    )
    assert backend.bucket_name == "test-bucket"
    assert backend.prefix == "easy-lessons/audio/"
    assert backend.signed_url_expire == 900


def test_oss_storage_backend_full_key() -> None:
    backend = OSSStorageBackend(
        access_key_id="ak",
        access_key_secret="sk",
        bucket_name="test-bucket",
        internal_endpoint="oss-cn-beijing-internal.aliyuncs.com",
        external_endpoint="oss-cn-beijing.aliyuncs.com",
        prefix="easy-lessons/audio/",
        signed_url_expire=900,
    )
    assert backend._full_key("lesson-123.mp3") == "easy-lessons/audio/lesson-123.mp3"


@pytest.mark.asyncio
async def test_oss_upload_url_encryption_header() -> None:
    backend = OSSStorageBackend(
        access_key_id="ak",
        access_key_secret="sk",
        bucket_name="test-bucket",
        internal_endpoint="oss-cn-beijing-internal.aliyuncs.com",
        external_endpoint="oss-cn-beijing.aliyuncs.com",
        prefix="easy-lessons/audio/",
        signed_url_expire=900,
    )
    info = await backend.get_upload_url("kb/test.pdf", "application/pdf")
    assert info["headers"]["Content-Type"] == "application/pdf"
    assert info["headers"]["x-oss-server-side-encryption"] == "AES256"


@pytest.mark.asyncio
async def test_oss_storage_backend_delete() -> None:
    backend = OSSStorageBackend(
        access_key_id="ak",
        access_key_secret="sk",
        bucket_name="test-bucket",
        internal_endpoint="oss-cn-beijing-internal.aliyuncs.com",
        external_endpoint="oss-cn-beijing.aliyuncs.com",
        prefix="easy-lessons/audio/",
        signed_url_expire=900,
    )
    backend._upload_bucket = MagicMock()

    await backend.delete("alice/test.pdf")

    backend._upload_bucket.delete_object.assert_called_once_with("easy-lessons/audio/alice/test.pdf")


@pytest.mark.asyncio
async def test_local_storage_download(tmp_path: Path) -> None:
    backend = LocalStorageBackend(str(tmp_path))
    await backend.upload("test.mp3", b"fake audio")
    dest = tmp_path / "downloaded.mp3"
    await backend.download("test.mp3", str(dest))
    assert dest.read_bytes() == b"fake audio"


@pytest.mark.asyncio
async def test_local_storage_get_upload_url_returns_local_marker(tmp_path: Path) -> None:
    backend = LocalStorageBackend(str(tmp_path))
    info = await backend.get_upload_url("kb/test.pdf", "application/pdf")
    assert info["type"] == "local"
    assert info["key"] == "kb/test.pdf"


def test_get_storage_backend_with_custom_prefix(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.services.storage.settings.storage_type", "local")
    backend = get_storage_backend(prefix="easy-lessons/audio/")
    assert isinstance(backend, LocalStorageBackend)
