"""轻松一课"听完"上报接口测试 (POST /easy-lessons/{id}/complete)。

覆盖: 首次上报写入听完时间和学习接触记录、重复上报幂等、归属校验 404、
未生成完成 409、请求体校验 422。

约定: 纯 async; 真实 DB (get_db 不 override, 只 override 认证),
每个测试前清理数据, 测试后释放连接池 (asyncpg 约定)。
"""

from datetime import date
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from app.api import deps
from app.core.database import async_session_factory, engine
from app.main import app
from app.models.easy_lesson import EasyLesson
from app.models.knowledge_point import KnowledgePoint
from app.models.outline import Outline
from app.models.user import User
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, func, select

_TEST_USERNAME = "lesson_complete_test_user"


class _FakeUser:
    def __init__(self, user_id: UUID) -> None:
        self.id = user_id


async def _purge_users(usernames: list[str]) -> None:
    async with async_session_factory() as db:
        for username in usernames:
            user_result = await db.execute(select(User).where(User.username == username))
            user = user_result.scalar_one_or_none()
            if user is not None:
                await db.execute(delete(EasyLesson).where(EasyLesson.user_id == user.id))
                outline_ids = select(Outline.id).where(Outline.user_id == user.id)
                await db.execute(delete(KnowledgePoint).where(KnowledgePoint.outline_id.in_(outline_ids)))
                await db.execute(delete(Outline).where(Outline.user_id == user.id))
                await db.execute(delete(User).where(User.id == user.id))
        await db.commit()


async def _purge_test_data() -> None:
    await _purge_users([_TEST_USERNAME])


@pytest_asyncio.fixture(autouse=True)
async def _clean():
    await _purge_test_data()
    original_overrides = dict(app.dependency_overrides)
    yield
    app.dependency_overrides.clear()
    app.dependency_overrides.update(original_overrides)
    await _purge_test_data()
    await engine.dispose()


@pytest_asyncio.fixture
async def seeded() -> dict:
    """创建测试用户 + 大纲 + 知识点 + 一节 ready 课堂 (未听完)。"""
    async with async_session_factory() as db:
        user = User(password_hash="disabled-test-account", id=uuid4(), username=_TEST_USERNAME, nickname="听完测试")
        db.add(user)
        await db.flush()
        outline = Outline(id=uuid4(), user_id=user.id, domain="听完测试领域")
        db.add(outline)
        await db.flush()
        kp = KnowledgePoint(
            id=uuid4(), outline_id=outline.id, title="听完知识点", description="描述", chapter_index=1, order_index=1
        )
        db.add(kp)
        await db.flush()
        lesson = EasyLesson(
            id=uuid4(),
            user_id=user.id,
            outline_id=outline.id,
            kp_id=kp.id,
            status="ready",
            script_text="完整文稿",
            word_count=4,
            duration_seconds=900,
            lesson_date=date.today(),
        )
        db.add(lesson)
        await db.commit()
        app.dependency_overrides[deps.get_current_user] = lambda: _FakeUser(user.id)
        return {"user_id": user.id, "lesson_id": lesson.id}


def _client() -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def _exposure_count(user_id: UUID) -> int:
    from app.models.learning import KpLearningEvent

    async with async_session_factory() as db:
        return await db.scalar(
            select(func.count(KpLearningEvent.id)).where(
                KpLearningEvent.user_id == user_id, KpLearningEvent.kind == "exposure"
            )
        )


@pytest.mark.asyncio
async def test_complete_sets_listened_at_and_records_exposure_once(seeded):
    """首次上报保存听完时间和学习记录；重复上报保持幂等。"""
    payload = {"covered_ratio": 0.93, "covered_seconds": 837, "duration_seconds": 900}
    async with _client() as client:
        resp = await client.post(f"/api/v1/easy-lessons/{seeded['lesson_id']}/complete", json=payload)
    assert resp.status_code == 200
    assert resp.json() == {"ok": True, "already": False}

    async with async_session_factory() as db:
        lesson = await db.get(EasyLesson, seeded["lesson_id"])
        assert lesson.listened_at is not None
    assert await _exposure_count(seeded["user_id"]) == 1

    # 重复上报不会重复记录学习接触。
    async with _client() as client:
        resp2 = await client.post(f"/api/v1/easy-lessons/{seeded['lesson_id']}/complete", json=payload)
    assert resp2.status_code == 200
    assert resp2.json() == {"ok": True, "already": True}
    assert await _exposure_count(seeded["user_id"]) == 1


@pytest.mark.asyncio
async def test_complete_404_for_missing_lesson(seeded):
    async with _client() as client:
        resp = await client.post(f"/api/v1/easy-lessons/{uuid4()}/complete", json={})
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_complete_404_for_other_users_lesson(seeded):
    """他人课堂不可见 (get_lesson_detail 校验归属) -> 404。"""
    async with async_session_factory() as db:
        intruder = User(
            password_hash="disabled-test-account", id=uuid4(), username=_TEST_USERNAME + "_x", nickname="入侵者"
        )
        db.add(intruder)
        await db.flush()
        other_outline = Outline(id=uuid4(), user_id=intruder.id, domain="别人领域")
        db.add(other_outline)
        await db.flush()
        other_kp = KnowledgePoint(
            id=uuid4(), outline_id=other_outline.id, title="别人知识点", chapter_index=1, order_index=1
        )
        db.add(other_kp)
        await db.flush()
        other_lesson = EasyLesson(
            id=uuid4(),
            user_id=intruder.id,
            outline_id=other_outline.id,
            kp_id=other_kp.id,
            status="ready",
            lesson_date=date.today(),
        )
        db.add(other_lesson)
        await db.commit()
        other_lesson_id = other_lesson.id
        other_outline_id = other_outline.id
        intruder_id = intruder.id

    try:
        # 当前认证用户仍是 seeded 用户, 上报他人课堂 -> 404
        async with _client() as client:
            resp = await client.post(f"/api/v1/easy-lessons/{other_lesson_id}/complete", json={})
        assert resp.status_code == 404
        async with async_session_factory() as db:
            lesson = await db.get(EasyLesson, other_lesson_id)
            assert lesson.listened_at is None
    finally:
        async with async_session_factory() as db:
            await db.execute(delete(EasyLesson).where(EasyLesson.user_id == intruder_id))
            await db.execute(delete(KnowledgePoint).where(KnowledgePoint.outline_id == other_outline_id))
            await db.execute(delete(Outline).where(Outline.id == other_outline_id))
            await db.execute(delete(User).where(User.id == intruder_id))
            await db.commit()


@pytest.mark.asyncio
async def test_complete_409_when_lesson_not_ready(seeded):
    """生成中 (preparing) 的课堂不能标记听完 -> 409 (前端会延时重试)。"""
    async with async_session_factory() as db:
        lesson = await db.get(EasyLesson, seeded["lesson_id"])
        lesson.status = "preparing"
        await db.commit()

    async with _client() as client:
        resp = await client.post(f"/api/v1/easy-lessons/{seeded['lesson_id']}/complete", json={})
    assert resp.status_code == 409
    assert await _exposure_count(seeded["user_id"]) == 0


@pytest.mark.asyncio
async def test_complete_rejects_invalid_payload(seeded):
    """覆盖率越界 -> 422 (Pydantic 校验)。"""
    async with _client() as client:
        resp = await client.post(
            f"/api/v1/easy-lessons/{seeded['lesson_id']}/complete",
            json={"covered_ratio": 1.5},
        )
    assert resp.status_code == 422
