"""存储抽象层。

支持本地文件系统和阿里云 OSS 两种后端, 通过 storage_type 配置切换。
"""

import abc
import asyncio
import logging
from pathlib import Path

from app.core.config import get_settings

logger = logging.getLogger(__name__)
settings = get_settings()


class StorageBackend(abc.ABC):
    """存储后端抽象基类。"""

    @abc.abstractmethod
    async def upload(self, key: str, data: bytes) -> None:
        """上传二进制数据到指定 key。"""

    @abc.abstractmethod
    async def get_download_url(self, key: str) -> str | None:
        """获取可直接下载的 URL。

        本地模式返回 None, 由调用方回退到 FileResponse。
        OSS 模式返回带签名的临时 URL。
        """

    @abc.abstractmethod
    def get_local_path(self, key: str) -> str | None:
        """获取本地文件路径（仅本地存储有效）。"""

    @abc.abstractmethod
    async def download(self, key: str, dest_path: str) -> None:
        """将 key 对应的对象下载到本地路径。"""

    @abc.abstractmethod
    async def get_upload_url(
        self,
        key: str,
        content_type: str,
        headers: dict | None = None,
    ) -> dict:
        """获取前端直传的预签名上传信息。

        返回字典至少包含 upload_url 和 expires_in。
        本地存储返回特殊标记，由调用方回退到普通上传接口。
        """

    @abc.abstractmethod
    async def delete(self, key: str) -> None:
        """删除指定 key 的对象。对象不存在时静默成功。"""

    @abc.abstractmethod
    async def append(self, key: str, data: bytes, position: int) -> None:
        """追加二进制数据到指定 key 的 position 位置。

        OSS 模式下使用 AppendObject；本地模式下以 append 方式写入文件。
        """

    @abc.abstractmethod
    async def put_empty(self, key: str) -> None:
        """创建一个空对象（用于 .done 标记等场景）。"""


class LocalStorageBackend(StorageBackend):
    """本地文件存储。"""

    def __init__(self, base_path: str) -> None:
        self.base_path = Path(base_path)

    async def upload(self, key: str, data: bytes) -> None:
        path = self.base_path / key
        path.parent.mkdir(parents=True, exist_ok=True)
        await asyncio.to_thread(path.write_bytes, data)
        logger.info("音频已保存到本地: %s", path)

    async def get_download_url(self, _key: str) -> str | None:
        return None

    def get_local_path(self, key: str) -> str | None:
        path = self.base_path / key
        if path.exists():
            return str(path)
        return None

    async def download(self, key: str, dest_path: str) -> None:
        src = self.base_path / key
        if not src.exists():
            msg = f"本地文件不存在: {src}"
            raise FileNotFoundError(msg)
        dest = Path(dest_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        await asyncio.to_thread(_copy_file, src, dest)

    async def get_upload_url(
        self,
        key: str,
        content_type: str,
        headers: dict | None = None,
    ) -> dict:
        """本地存储不使用预签名 URL，返回标记供调用方回退到普通上传接口。"""
        return {
            "type": "local",
            "key": key,
            "content_type": content_type,
            "local_upload_path": "/api/v1/knowledge-base/upload-local",
        }

    async def delete(self, key: str) -> None:
        """删除本地文件，文件不存在时静默成功。"""
        path = self.base_path / key
        await asyncio.to_thread(path.unlink, missing_ok=True)
        logger.info("本地文件已删除: %s", path)

    async def append(self, key: str, data: bytes, position: int) -> None:
        """以追加方式写入本地文件（position 参数在本地模式下用于 seek）。"""
        path = self.base_path / key
        path.parent.mkdir(parents=True, exist_ok=True)

        def _append():
            mode = "r+b" if path.exists() else "wb"
            with open(path, mode) as f:
                if mode == "r+b":
                    f.seek(position)
                f.write(data)

        await asyncio.to_thread(_append)
        logger.info("本地文件已追加: %s, %d bytes at position %d", path, len(data), position)

    async def put_empty(self, key: str) -> None:
        """创建空本地文件。"""
        path = self.base_path / key
        path.parent.mkdir(parents=True, exist_ok=True)
        await asyncio.to_thread(path.write_bytes, b"")
        logger.info("本地空文件已创建: %s", path)


class OSSStorageBackend(StorageBackend):
    """阿里云 OSS 存储。

    后端上传使用内网 endpoint 节省流量, 签名 URL 使用外网 endpoint 供前端访问。
    """

    def __init__(
        self,
        access_key_id: str,
        access_key_secret: str,
        bucket_name: str,
        internal_endpoint: str,
        external_endpoint: str,
        prefix: str,
        signed_url_expire: int,
    ) -> None:
        # 延迟导入, 本地开发不装 oss2 也能运行
        import oss2

        self._oss2 = oss2
        self.auth = oss2.Auth(access_key_id, access_key_secret)

        internal_endpoint = _normalize_endpoint(internal_endpoint)
        external_endpoint = _normalize_endpoint(external_endpoint)

        # 上传用内网 endpoint
        self._upload_bucket = oss2.Bucket(self.auth, internal_endpoint, bucket_name)
        # 签名 URL 用外网 endpoint
        self._sign_bucket = oss2.Bucket(self.auth, external_endpoint, bucket_name)
        self.bucket_name = bucket_name
        self.prefix = prefix
        self.signed_url_expire = signed_url_expire

    def _full_key(self, key: str) -> str:
        return f"{self.prefix}{key}"

    async def upload(self, key: str, data: bytes) -> None:
        full_key = self._full_key(key)
        await asyncio.to_thread(self._upload_bucket.put_object, full_key, data)
        logger.info("音频已上传到 OSS: %s/%s", self.bucket_name, full_key)

    async def get_download_url(self, key: str) -> str | None:
        full_key = self._full_key(key)
        exists = await asyncio.to_thread(self._upload_bucket.object_exists, full_key)
        if not exists:
            return None

        url = await asyncio.to_thread(
            self._sign_bucket.sign_url,
            "GET",
            full_key,
            self.signed_url_expire,
            slash_safe=True,
        )
        return str(url)

    def get_local_path(self, _key: str) -> str | None:
        return None

    async def download(self, key: str, dest_path: str) -> None:
        """使用内网 endpoint 下载对象到本地。"""
        full_key = self._full_key(key)
        exists = await asyncio.to_thread(self._upload_bucket.object_exists, full_key)
        if not exists:
            msg = f"OSS 对象不存在: {full_key}"
            raise FileNotFoundError(msg)

        dest = Path(dest_path)
        dest.parent.mkdir(parents=True, exist_ok=True)

        def _download() -> None:
            result = self._upload_bucket.get_object(full_key)
            with dest.open("wb") as f:
                for chunk in result:
                    f.write(chunk)

        await asyncio.to_thread(_download)

    async def get_upload_url(
        self,
        key: str,
        content_type: str,
        headers: dict | None = None,
    ) -> dict:
        """签发 PUT 预签名上传 URL，默认开启 OSS 服务端加密。"""
        full_key = self._full_key(key)
        default_headers = {
            "Content-Type": content_type,
            "x-oss-server-side-encryption": "AES256",
        }
        if headers:
            default_headers.update(headers)

        url = await asyncio.to_thread(
            self._sign_bucket.sign_url,
            "PUT",
            full_key,
            self.signed_url_expire,
            headers=default_headers,
            slash_safe=True,
        )
        return {
            "type": "oss",
            "upload_url": str(url),
            "key": key,
            "headers": default_headers,
            "expires_in": self.signed_url_expire,
        }

    async def delete(self, key: str) -> None:
        """删除 OSS 对象, 对象不存在时静默成功。"""
        full_key = self._full_key(key)
        await asyncio.to_thread(self._upload_bucket.delete_object, full_key)
        logger.info("OSS 对象已删除: %s/%s", self.bucket_name, full_key)

    async def append(self, key: str, data: bytes, position: int) -> None:
        """使用 OSS AppendObject 追加数据到指定对象。"""
        full_key = self._full_key(key)
        await asyncio.to_thread(self._upload_bucket.append_object, full_key, position, data)
        logger.info(
            "OSS AppendObject: %s/%s, %d bytes at position %d",
            self.bucket_name,
            full_key,
            len(data),
            position,
        )

    async def put_empty(self, key: str) -> None:
        """创建空 OSS 对象（用于 .done 标记）。"""
        full_key = self._full_key(key)
        await asyncio.to_thread(self._upload_bucket.put_object, full_key, b"")
        logger.info("OSS 空对象已创建: %s/%s", self.bucket_name, full_key)


def _normalize_endpoint(endpoint: str) -> str:
    """统一 endpoint 格式, 默认 HTTPS 且不带 trailing slash。"""
    endpoint = endpoint.strip()
    if not endpoint:
        return endpoint
    if endpoint.startswith("http://") or endpoint.startswith("https://"):
        return endpoint.rstrip("/")
    return f"https://{endpoint.rstrip('/')}"


def _copy_file(src: Path, dest: Path) -> None:
    """复制文件（用于 async.to_thread）。"""
    import shutil

    shutil.copy2(src, dest)


def _oss_configured() -> bool:
    """检查 OSS 必需配置是否完整。"""
    return all(
        [
            settings.oss_bucket,
            settings.oss_access_key_id,
            settings.oss_access_key_secret,
            settings.oss_internal_endpoint,
            settings.oss_external_endpoint,
        ]
    )


def get_storage_backend(prefix: str | None = None) -> StorageBackend:
    """根据配置返回对应的存储后端实例。"""
    effective_prefix = prefix if prefix is not None else settings.oss_audio_prefix
    if settings.storage_type == "oss":
        if not _oss_configured():
            logger.warning("OSS 配置不完整, 回退到本地存储")
            return LocalStorageBackend(settings.storage_local_path)
        return OSSStorageBackend(
            access_key_id=settings.oss_access_key_id,
            access_key_secret=settings.oss_access_key_secret,
            bucket_name=settings.oss_bucket,
            internal_endpoint=settings.oss_internal_endpoint,
            external_endpoint=settings.oss_external_endpoint,
            prefix=effective_prefix,
            signed_url_expire=settings.oss_signed_url_expire_seconds,
        )
    return LocalStorageBackend(settings.storage_local_path)
