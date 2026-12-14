"""Site icons must be sharp at display size and never fetch private network resources."""

import io
import socket

import pytest
from app.services.resource_icons import IconLinks, normalize_icon, public_fetch
from PIL import Image


@pytest.mark.parametrize(
    "address", ["127.0.0.1", "10.0.0.1", "192.168.1.10", "169.254.169.254", "::1", "::ffff:127.0.0.1"]
)
def test_icon_fetch_rejects_non_public_dns(monkeypatch, address):
    monkeypatch.setattr(
        socket, "getaddrinfo", lambda *args, **kwargs: [(socket.AF_INET, socket.SOCK_STREAM, 0, "", (address, 443))]
    )
    with pytest.raises(ValueError, match="非公网"):
        public_fetch("https://example.com/favicon.ico")


@pytest.mark.parametrize(
    "url",
    [
        "http://example.com/icon.png",
        "https://user:pass@example.com/icon.png",
        "https://example.com:8443/icon.png",
        "file:///etc/passwd",
    ],
)
def test_icon_url_boundary(url):
    with pytest.raises(ValueError):
        public_fetch(url)


@pytest.mark.parametrize(
    "size,accepted", [((16, 16), False), ((32, 32), False), ((64, 64), True), ((180, 180), True), ((300, 30), False)]
)
def test_icon_resolution_threshold_and_no_upscale(size, accepted):
    body = io.BytesIO()
    Image.new("RGBA", size, (20, 80, 180, 128)).save(body, "PNG")
    if not accepted:
        with pytest.raises(ValueError):
            normalize_icon(body.getvalue())
        return
    result, width, height = normalize_icon(body.getvalue())
    assert (width, height) == size
    with Image.open(io.BytesIO(result)) as image:
        assert image.format == "JPEG"
        assert image.width <= min(128, width) and image.height <= min(128, height)


def test_icon_links_resolve_relative_urls_and_ignore_page_scripts():
    parser = IconLinks("https://example.com/articles/one")
    parser.feed(
        '<script>fetch("https://private/")</script><link rel="apple-touch-icon" href="/icon180.png"><link rel="icon" href="../icon.png">'
    )
    assert parser.links == ["https://example.com/icon180.png", "https://example.com/icon.png"]
