"""Tests for the health-check endpoint."""

import pytest
from app.main import app
from httpx import ASGITransport, AsyncClient


@pytest.mark.asyncio
async def test_health_check() -> None:
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        resp = await client.get("/api/v1/health")
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "ok"
    assert data["version"] == "1.0.0"


@pytest.mark.asyncio
async def test_client_release_headers_do_not_replace_authentication_or_restore_update_endpoint() -> None:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        for version in (None, "0.0.1", "99.0.0", "unknown"):
            headers = {"X-App-Version": version} if version is not None else {}
            response = await client.get("/api/v1/settings", headers=headers)
            assert response.status_code == 401
            health = await client.get("/api/v1/health", headers=headers)
            assert health.json() == {"status": "ok", "version": "1.0.0"}
        assert (await client.get("/api/v1/app/version")).status_code == 404
