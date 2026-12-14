"""登录会话相互独立，刷新令牌只能轮换一次。"""

import uuid

import pytest
import pytest_asyncio
from app.core.database import async_session_factory, engine
from app.core.security import get_password_hash
from app.main import app
from app.models.user import User
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

TEMP_PASSWORD = "temp-pass-123"


@pytest_asyncio.fixture(autouse=True)
async def _dispose_pool():
    """每个用例后释放连接池 (asyncpg 跨事件循环复用会报 InterfaceError)。"""
    yield
    await engine.dispose()


def _suffix() -> str:
    return uuid.uuid4().hex[:12]


async def _create_temp_user() -> User:
    """直接落库创建临时用户, 返回已提交的 User。"""
    username = f"tmp_{_suffix()}"
    async with async_session_factory() as db:
        user = User(
            username=username,
            password_hash=get_password_hash(TEMP_PASSWORD),
            nickname=username,
        )
        db.add(user)
        await db.commit()
        await db.refresh(user)
        user_id = user.id
    async with async_session_factory() as db:
        return (await db.execute(select(User).where(User.id == user_id))).scalar_one()


async def _delete_temp_user(user_id: uuid.UUID) -> None:
    async with async_session_factory() as db:
        user = (await db.execute(select(User).where(User.id == user_id))).scalar_one_or_none()
        if user is not None:
            await db.delete(user)  # refresh_tokens 等级联由 DB CASCADE 处理
            await db.commit()


async def _login(client: AsyncClient, username: str) -> dict:
    resp = await client.post("/api/v1/auth/login", json={"username": username, "password": TEMP_PASSWORD})
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _refresh_status(client: AsyncClient, refresh_token: str) -> int:
    resp = await client.post("/api/v1/auth/refresh", json={"refresh_token": refresh_token})
    return resp.status_code


@pytest.mark.asyncio
async def test_separate_logins_can_both_refresh():
    """两次密码登录各自持有可轮换的会话。"""
    user = await _create_temp_user()
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            first = await _login(client, user.username)
            second = await _login(client, user.username)

            assert await _refresh_status(client, first["refresh_token"]) == 200
            assert await _refresh_status(client, second["refresh_token"]) == 200
    finally:
        await _delete_temp_user(user.id)


@pytest.mark.asyncio
async def test_old_access_token_survives_until_expiry():
    """旧设备的 access token 是无状态 JWT: 撤销刷新令牌后仍在有效期内可用。

    这是单设备登录的既定宽限窗口 (access_token_expire_minutes), 旧设备
    最迟在 access token 过期后尝试续期时被登出。
    """
    user = await _create_temp_user()
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            first = await _login(client, user.username)
            await _login(client, user.username)  # 第二台设备登录, 撤销 first 的刷新令牌

            resp = await client.get(
                "/api/v1/auth/me",
                headers={"Authorization": f"Bearer {first['access_token']}"},
            )
            assert resp.status_code == 200, resp.text
    finally:
        await _delete_temp_user(user.id)


@pytest.mark.asyncio
async def test_concurrent_rotation_persists_family_revocation():
    import asyncio

    from app.models.refresh_token import RefreshToken

    user = await _create_temp_user()
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            first = await _login(client, user.username)
            results = await asyncio.gather(*(_refresh_status(client, first["refresh_token"]) for _ in range(2)))
            assert sorted(results) == [200, 401]
        async with async_session_factory() as db:
            tokens = list(await db.scalars(select(RefreshToken).where(RefreshToken.user_id == user.id)))
            assert len(tokens) == 2
            assert all(token.revoked_at is not None for token in tokens)
    finally:
        await _delete_temp_user(user.id)


@pytest.mark.asyncio
async def test_optional_registration_and_duplicate_username(monkeypatch):
    from app.core.config import get_settings

    name = f"社区_{_suffix()}"
    credentials = {"username": name, "password": "使用长密码" * 17}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        monkeypatch.setattr(get_settings(), "registration_enabled", False)
        assert (await client.get("/api/v1/auth/options")).json() == {"registration_enabled": False}
        assert (await client.post("/api/v1/auth/register", json=credentials)).status_code == 403
        monkeypatch.setattr(get_settings(), "registration_enabled", True)
        response = await client.post("/api/v1/auth/register", json={**credentials, "username": f" {name} "})
        assert response.status_code == 201, response.text
        profile = (
            await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {response.json()['access_token']}"})
        ).json()
        try:
            assert profile["username"] == name
            assert (await client.post("/api/v1/auth/register", json=credentials)).status_code == 409
            assert (await client.post("/api/v1/auth/login", json=credentials)).status_code == 200
            assert (
                await client.post(
                    "/api/v1/auth/login", json={**credentials, "password": credentials["password"] + "错"}
                )
            ).status_code == 401
        finally:
            await _delete_temp_user(uuid.UUID(profile["id"]))
