"""正式课堂图片下载、读取与像素遮罩。"""

import base64
import binascii
import struct
from pathlib import Path
from urllib.parse import urlparse

import cv2
import httpx
import numpy as np

from app.services.ai_call import AIResponseError

_PNG = b"\x89PNG\r\n\x1a\n"


async def download_generated_image(url: str) -> tuple[bytes, int, int]:
    prefix = "data:image/png;base64,"
    if url.startswith(prefix):
        if len(url) > 24 * 1024 * 1024:
            raise AIResponseError("图片服务返回的文件过大")
        try:
            data = base64.b64decode(url[len(prefix) :], validate=True)
        except (ValueError, binascii.Error) as exc:
            raise AIResponseError("图片服务没有返回有效的 PNG 图片") from exc
        return _validate_png(data)
    parsed = urlparse(url)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or not parsed.hostname.endswith(".aliyuncs.com")
        or parsed.username
        or parsed.password
        or parsed.port not in {None, 443}
    ):
        raise AIResponseError("图片服务返回了不支持的下载地址")
    async with httpx.AsyncClient(timeout=60, follow_redirects=False) as client, client.stream("GET", url) as response:
        response.raise_for_status()
        data = bytearray()
        async for chunk in response.aiter_bytes():
            data.extend(chunk)
            if len(data) > 16 * 1024 * 1024:
                raise AIResponseError("图片服务返回的文件过大")
    return _validate_png(bytes(data))


def _validate_png(data: bytes) -> tuple[bytes, int, int]:
    if len(data) > 16 * 1024 * 1024:
        raise AIResponseError("图片服务返回的文件过大")
    if len(data) < 33 or not data.startswith(_PNG) or data[12:16] != b"IHDR":
        raise AIResponseError("图片服务没有返回有效的 PNG 图片")
    width, height = struct.unpack(">II", data[16:24])
    if not 1 <= width <= 4096 or not 1 <= height <= 4096:
        raise AIResponseError("图片尺寸不符合课堂要求")
    return data, width, height


def save_mask(path: Path, mask: np.ndarray) -> None:
    white = np.full_like(mask, 255)
    cv2.imwrite(str(path), cv2.merge([white, white, white, mask * 255]))


def read_image(path: Path) -> np.ndarray:
    image = cv2.imread(str(path), cv2.IMREAD_COLOR)
    if image is None:
        raise ValueError(f"图片无法读取: {path}")
    if max(image.shape[:2]) > 1600:
        raise ValueError("课堂图片长边不得超过 1600 像素")
    return image


def ink_mask(image: np.ndarray) -> np.ndarray:
    """用颜色最小通道保留浅彩色块; 不把白纸背景算作可识别对象。"""
    return (image.min(axis=2) < 235).astype(np.uint8)
