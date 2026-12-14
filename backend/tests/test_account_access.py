"""账号权限、封禁与密码修改。"""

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


async def _create_temp_user(
    *,
    password: str | None = TEMP_PASSWORD,
    is_banned: bool = False,
) -> User:
    """直接落库创建临时用户, 返回已提交的 User。"""
    username = f"tmp_{_suffix()}"
    async with async_session_factory() as db:
        user = User(
            username=username,
            password_hash=get_password_hash(password) if password else None,
            nickname=username,
            is_banned=is_banned,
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


async def _login(client: AsyncClient, username: str, password: str = TEMP_PASSWORD) -> dict:
    resp = await client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _set_banned(user_id: uuid.UUID, banned: bool) -> None:
    async with async_session_factory() as db:
        user = (await db.execute(select(User).where(User.id == user_id))).scalar_one()
        user.is_banned = banned
        await db.commit()


# ==================== 封禁执行 ====================


@pytest.mark.asyncio
async def test_banned_user_cannot_login():
    """封禁用户密码登录 403, 解封后恢复。"""
    user = await _create_temp_user(is_banned=True)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.post("/api/v1/auth/login", json={"username": user.username, "password": TEMP_PASSWORD})
            assert resp.status_code == 403
            assert resp.json()["detail"] == "账号已被封禁"

            await _set_banned(user.id, False)
            resp = await client.post("/api/v1/auth/login", json={"username": user.username, "password": TEMP_PASSWORD})
            assert resp.status_code == 200
    finally:
        await _delete_temp_user(user.id)


@pytest.mark.asyncio
async def test_banned_user_access_token_rejected():
    """封禁后, 已签发的 access token 立即失效 (get_current_user 拦截)。"""
    user = await _create_temp_user()
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            tokens = await _login(client, user.username)
            headers = {"Authorization": f"Bearer {tokens['access_token']}"}
            assert (await client.get("/api/v1/auth/me", headers=headers)).status_code == 200

            await _set_banned(user.id, True)
            resp = await client.get("/api/v1/auth/me", headers=headers)
            assert resp.status_code == 403
            assert resp.json()["detail"] == "账号已被封禁"
    finally:
        await _delete_temp_user(user.id)


@pytest.mark.asyncio
async def test_banned_user_refresh_rejected():
    """封禁后刷新令牌被拒 (403, 而非 401)。"""
    user = await _create_temp_user()
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            tokens = await _login(client, user.username)
            await _set_banned(user.id, True)
            resp = await client.post("/api/v1/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
            assert resp.status_code == 403
            assert resp.json()["detail"] == "账号已被封禁"
    finally:
        await _delete_temp_user(user.id)


# ==================== 修改密码 ====================


@pytest.mark.asyncio
async def test_change_password_flow():
    """改密: 旧密码错 401; 成功后旧密码失效/旧刷新令牌被撤销/新密码可登录。"""
    user = await _create_temp_user()
    new_password = "new-pass-456"
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            tokens = await _login(client, user.username)
            headers = {"Authorization": f"Bearer {tokens['access_token']}"}

            resp = await client.post(
                "/api/v1/auth/change-password",
                json={"old_password": "wrong-pass", "new_password": new_password},
                headers=headers,
            )
            assert resp.status_code == 401

            resp = await client.post(
                "/api/v1/auth/change-password",
                json={"old_password": TEMP_PASSWORD, "new_password": new_password},
                headers=headers,
            )
            assert resp.status_code == 200, resp.text

            # 旧密码不再能登录, 新密码可以
            resp = await client.post("/api/v1/auth/login", json={"username": user.username, "password": TEMP_PASSWORD})
            assert resp.status_code == 401
            resp = await client.post("/api/v1/auth/login", json={"username": user.username, "password": new_password})
            assert resp.status_code == 200

            # 旧刷新令牌已被撤销
            resp = await client.post("/api/v1/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
            assert resp.status_code == 401

            # 新密码太短 422
            resp = await client.post(
                "/api/v1/auth/change-password",
                json={"old_password": new_password, "new_password": "short"},
                headers=headers,
            )
            assert resp.status_code == 422
    finally:
        await _delete_temp_user(user.id)


@pytest.mark.asyncio
async def test_create_user_command_provisions_a_learner(monkeypatch):
    from app import manage

    username = f"cli_{_suffix()}"
    monkeypatch.setattr(manage, "getpass", lambda _: TEMP_PASSWORD)
    await manage.manage("create-user", username)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            tokens = await _login(client, username)
            response = await client.get(
                "/api/v1/auth/me", headers={"Authorization": f"Bearer {tokens['access_token']}"}
            )
            assert response.status_code == 200
        with pytest.raises(SystemExit, match="用户名已被使用"):
            await manage.manage("create-user", username)
    finally:
        async with async_session_factory.begin() as db:
            user = await db.scalar(select(User).where(User.username == username))
            await db.delete(user)
