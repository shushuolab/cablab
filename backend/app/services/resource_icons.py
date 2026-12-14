"""Bounded public-HTTPS favicon discovery, quality checks and durable per-host cache."""

import asyncio
import hashlib
import http.client
import io
import ipaddress
import socket
import ssl
from datetime import UTC, datetime, timedelta
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

from PIL import Image
from sqlalchemy.dialects.postgresql import insert

from app.core.database import async_session_factory
from app.models.resource import ResourceSiteIcon
from app.services.storage import get_storage_backend

LIMIT = 1024 * 1024


def public_fetch(url: str, max_bytes: int = LIMIT, redirects: int = 2) -> tuple[bytes, str]:
    """Resolve and connect to the same public IP, preserving original TLS SNI/Host."""
    parsed = urlsplit(url)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.port not in (None, 443)
    ):
        raise ValueError("仅允许公开HTTPS图标")
    host = parsed.hostname.encode("idna").decode("ascii")
    addresses = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    if not addresses or any(not ipaddress.ip_address(row[4][0]).is_global for row in addresses):
        raise ValueError("禁止访问非公网地址")
    connection = http.client.HTTPSConnection(host, timeout=5)
    try:
        raw = socket.create_connection((addresses[0][4][0], 443), timeout=5)
        try:
            connection.sock = ssl.create_default_context().wrap_socket(raw, server_hostname=host)
        except BaseException:
            raw.close()
            raise
        path = parsed.path or "/"
        if parsed.query:
            path += "?" + parsed.query
        connection.request(
            "GET", path, headers={"User-Agent": "CabLab/1.0 (+site-icon)", "Accept-Encoding": "identity"}
        )
        response = connection.getresponse()
        if response.status in (301, 302, 303, 307, 308) and redirects:
            return public_fetch(urljoin(url, response.getheader("Location", "")), max_bytes, redirects - 1)
        if response.status != 200:
            raise ValueError("图标请求失败")
        body = response.read(max_bytes + 1)
        if len(body) > max_bytes:
            raise ValueError("图标响应过大")
        return body, response.getheader("Content-Type", "")
    finally:
        connection.close()


class IconLinks(HTMLParser):
    def __init__(self, url: str):
        super().__init__()
        self.url = url
        self.links = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if (
            tag == "link"
            and attrs.get("rel", "").lower()
            in ("icon", "shortcut icon", "apple-touch-icon", "apple-touch-icon-precomposed")
            and attrs.get("href")
        ):
            self.links.append(urljoin(self.url, attrs["href"]))


def normalize_icon(body: bytes) -> tuple[bytes, int, int]:
    with Image.open(io.BytesIO(body)) as image:
        if image.format == "ICO":
            image = image.ico.getimage(max(image.ico.sizes(), key=lambda size: size[0] * size[1]))
        if min(image.size) < 64 or max(image.size) > 2048 or max(image.size) / min(image.size) > 2:
            raise ValueError("图标分辨率或比例不合适")
        image.load()
        width, height = image.size
        rgba = image.convert("RGBA")
        rgba.thumbnail((128, 128), Image.Resampling.LANCZOS)
        canvas = Image.new("RGB", rgba.size, "white")
        canvas.paste(rgba, mask=rgba.getchannel("A"))
        output = io.BytesIO()
        canvas.save(output, "JPEG", quality=92)
        return output.getvalue(), width, height


def discover_icon(url: str) -> tuple[bytes, int, int] | None:
    host = urlsplit(url).hostname
    origin = f"https://{host}"
    links = []
    try:
        body, _ = public_fetch(url, 256 * 1024)
        parser = IconLinks(url)
        parser.feed(body.decode("utf-8", errors="replace"))
        links = parser.links
    except Exception:
        pass
    links = list(dict.fromkeys([*reversed(links), origin + "/apple-touch-icon.png", origin + "/favicon.ico"]))[:6]
    best = None
    for link in links:
        try:
            body, _ = public_fetch(link)
            icon = normalize_icon(body)
            if best is None or min(icon[1:]) > min(best[1:]):
                best = icon
            if min(icon[1:]) >= 128:
                break
        except Exception:
            continue
    return best


async def site_icon(url: str) -> dict:
    host = urlsplit(url).hostname
    now = datetime.now(UTC)
    async with async_session_factory() as db:
        cached = await db.get(ResourceSiteIcon, host)
        if cached and cached.checked_at > now - timedelta(days=7 if cached.storage_key else 1):
            return {"key": cached.storage_key, "hash": cached.sha256, "width": cached.width, "height": cached.height}
    icon = await asyncio.to_thread(discover_icon, url)
    key, sha, width, height = None, None, None, None
    if icon:
        body, width, height = icon
        sha = hashlib.sha256(body).hexdigest()
        key = f"resources/icons/{sha}.jpg"
        await get_storage_backend().upload(key, body)
    async with async_session_factory() as db:
        values = dict(host=host, storage_key=key, sha256=sha, width=width, height=height, checked_at=now)
        await db.execute(
            insert(ResourceSiteIcon)
            .values(**values)
            .on_conflict_do_update(index_elements=[ResourceSiteIcon.host], set_=values)
        )
        await db.commit()
    return {"key": key, "hash": sha, "width": width, "height": height}
