"""轻松一课"听过"列表接口测试 (GET /easy-lessons/listened)。

覆盖: 只返回本人 ready+已听完的课堂、按 listened_at 倒序、多知识点标题、
分页参数校验、路由不被 /{lesson_id} 遮蔽、详情响应含 listened_at。

约定: 纯 async; 真实 DB (get_db 不 override, 只 override 认证),
每个测试前清理数据, 测试后释放连接池 (asyncpg 约定)。
"""

from datetime import UTC, date, datetime, timedelta
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from app.api import deps
from app.core.database import async_session_factory, engine
from app.main import app
from app.models.easy_lesson import EasyLesson
from app.models.knowledge_point import KnowledgePoint
from app.models.lesson_reservation import LessonReservation
from app.models.outline import Outline
from app.models.user import User
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select

_TEST_USERNAME = "listened_lessons_test_user"
_INTRUDER_USERNAME = _TEST_USERNAME + "_x"


class _FakeUser:
    def __init__(self, user_id: UUID) -> None:
        self.id = user_id


async def _purge_users(usernames: list[str]) -> None:
    async with async_session_factory() as db:
        for username in usernames:
            user_result = await db.execute(select(User).where(User.username == username))
            user = user_result.scalar_one_or_none()
            if user is not None:
                await db.execute(delete(LessonReservation).where(LessonReservation.user_id == user.id))
                await db.execute(delete(EasyLesson).where(EasyLesson.user_id == user.id))
                outline_ids = select(Outline.id).where(Outline.user_id == user.id)
                await db.execute(delete(KnowledgePoint).where(KnowledgePoint.outline_id.in_(outline_ids)))
                await db.execute(delete(Outline).where(Outline.user_id == user.id))
                await db.execute(delete(User).where(User.id == user.id))
        await db.commit()


async def _purge_test_data() -> None:
    await _purge_users([_TEST_USERNAME, _INTRUDER_USERNAME])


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
    """创建测试用户 + 大纲 + 2 个知识点 + 各种状态/听完组合的课堂 + 他人已听课堂。

    已听完 (应出现在列表, 按 listened_at 倒序):
      l2 (1小时前, 多知识点) > l6 (1天前) > l1 (2天前)
    不应出现:
      l3 (ready 未听完) / l4 (preparing) / l5 (failed) / intruder (他人)
    """
    now = datetime.now(UTC)
    async with async_session_factory() as db:
        user = User(password_hash="disabled-test-account", id=uuid4(), username=_TEST_USERNAME, nickname="听过测试")
        db.add(user)
        await db.flush()
        outline = Outline(id=uuid4(), user_id=user.id, domain="听过测试领域")
        db.add(outline)
        await db.flush()
        kp1 = KnowledgePoint(
            id=uuid4(), outline_id=outline.id, title="知识点甲", description="描述", chapter_index=1, order_index=1
        )
        kp2 = KnowledgePoint(
            id=uuid4(), outline_id=outline.id, title="知识点乙", description="描述", chapter_index=1, order_index=2
        )
        db.add_all([kp1, kp2])
        await db.flush()

        def _lesson(
            kp: KnowledgePoint,
            *,
            status: str,
            listened_at: datetime | None,
            day_offset: int,
            kp_ids: list[str] | None = None,
        ) -> EasyLesson:
            return EasyLesson(
                id=uuid4(),
                user_id=user.id,
                outline_id=outline.id,
                kp_id=kp.id,
                kp_ids=kp_ids,
                status=status,
                script_text="完整文稿",
                word_count=5250,
                duration_seconds=900,
                lesson_date=date.today() - timedelta(days=day_offset),
                listened_at=listened_at,
            )

        l1 = _lesson(kp1, status="ready", listened_at=now - timedelta(days=2), day_offset=2)
        l2 = _lesson(
            kp2,
            status="ready",
            listened_at=now - timedelta(hours=1),
            day_offset=0,
            kp_ids=[str(kp1.id), str(kp2.id)],
        )
        l3 = _lesson(kp1, status="ready", listened_at=None, day_offset=0)
        l4 = _lesson(kp1, status="preparing", listened_at=now - timedelta(days=1), day_offset=1)
        l5 = _lesson(kp2, status="failed", listened_at=now - timedelta(days=1), day_offset=1)
        l6 = _lesson(kp2, status="ready", listened_at=now - timedelta(days=1), day_offset=2)
        db.add_all([l1, l2, l3, l4, l5, l6])
        await db.flush()

        # 他人的已听完课堂 (归属隔离)
        intruder = User(
            password_hash="disabled-test-account", id=uuid4(), username=_INTRUDER_USERNAME, nickname="入侵者"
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
        intruder_lesson = EasyLesson(
            id=uuid4(),
            user_id=intruder.id,
            outline_id=other_outline.id,
            kp_id=other_kp.id,
            status="ready",
            lesson_date=date.today(),
            listened_at=now,
        )
        db.add(intruder_lesson)
        await db.commit()

        app.dependency_overrides[deps.get_current_user] = lambda: _FakeUser(user.id)
        return {
            "user_id": user.id,
            "kp1_id": kp1.id,
            "kp2_id": kp2.id,
            "l1_id": l1.id,
            "l2_id": l2.id,
            "l3_id": l3.id,
            "l4_id": l4.id,
            "l5_id": l5.id,
            "l6_id": l6.id,
            "intruder_lesson_id": intruder_lesson.id,
        }


def _client() -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


@pytest.mark.asyncio
async def test_listened_returns_only_ready_listened_own_lessons(seeded):
    """只返回本人 ready+已听完的课堂, 按 listened_at 倒序。"""
    async with _client() as client:
        resp = await client.get("/api/v1/easy-lessons/listened")
    assert resp.status_code == 200
    data = resp.json()
    assert data["total"] == 3
    assert data["offset"] == 0
    assert data["limit"] == 20
    ids = [item["lesson_id"] for item in data["items"]]
    assert ids == [str(seeded["l2_id"]), str(seeded["l6_id"]), str(seeded["l1_id"])]
    assert str(seeded["intruder_lesson_id"]) not in ids

    item = data["items"][0]
    assert item["kp_title"] == "知识点乙"
    assert item["duration_seconds"] == 900
    assert item["lesson_date"]
    # listened_at 为可解析的 ISO 时间, 且约等于 1 小时前
    parsed = datetime.fromisoformat(item["listened_at"])
    assert parsed < datetime.now(UTC)
    assert parsed > datetime.now(UTC) - timedelta(hours=2)


@pytest.mark.asyncio
async def test_listened_multi_kp_titles(seeded):
    """多知识点课堂: kp_ids/kp_titles 覆盖全部知识点, kp_title 为主知识点。"""
    async with _client() as client:
        resp = await client.get("/api/v1/easy-lessons/listened")
    assert resp.status_code == 200
    l2_item = next(i for i in resp.json()["items"] if i["lesson_id"] == str(seeded["l2_id"]))
    assert l2_item["kp_id"] == str(seeded["kp2_id"])
    assert l2_item["kp_ids"] == [str(seeded["kp1_id"]), str(seeded["kp2_id"])]
    assert l2_item["kp_titles"] == ["知识点甲", "知识点乙"]


@pytest.mark.asyncio
async def test_listened_pagination(seeded):
    """offset/limit 分页与参数校验。"""
    async with _client() as client:
        resp = await client.get("/api/v1/easy-lessons/listened", params={"offset": 1, "limit": 1})
        assert resp.status_code == 200
        data = resp.json()
        assert data["total"] == 3
        assert data["offset"] == 1
        assert data["limit"] == 1
        assert [i["lesson_id"] for i in data["items"]] == [str(seeded["l6_id"])]

        assert (await client.get("/api/v1/easy-lessons/listened", params={"limit": 101})).status_code == 422
        assert (await client.get("/api/v1/easy-lessons/listened", params={"offset": -1})).status_code == 422


@pytest.mark.asyncio
async def test_listened_route_not_shadowed_by_uuid_param(seeded):
    """/listened 声明在 /{lesson_id} 之前, 不会被 UUID 路径参数吞掉 (422)。"""
    async with _client() as client:
        resp = await client.get("/api/v1/easy-lessons/listened")
    assert resp.status_code == 200


@pytest.mark.asyncio
async def test_detail_includes_listened_at(seeded):
    """详情响应含 listened_at; 未听完课堂为 null, 上报后写入并进入听过列表。"""
    async with _client() as client:
        resp = await client.get(f"/api/v1/easy-lessons/{seeded['l1_id']}")
        assert resp.status_code == 200
        assert resp.json()["listened_at"] is not None
        datetime.fromisoformat(resp.json()["listened_at"])

        resp = await client.get(f"/api/v1/easy-lessons/{seeded['l3_id']}")
        assert resp.status_code == 200
        assert resp.json()["listened_at"] is None

        # 听完上报后: 详情出现 listened_at, 且进入听过列表
        resp = await client.post(f"/api/v1/easy-lessons/{seeded['l3_id']}/complete", json={})
        assert resp.status_code == 200

        resp = await client.get(f"/api/v1/easy-lessons/{seeded['l3_id']}")
        assert resp.json()["listened_at"] is not None

        resp = await client.get("/api/v1/easy-lessons/listened")
        data = resp.json()
        assert data["total"] == 4
        assert str(seeded["l3_id"]) in [i["lesson_id"] for i in data["items"]]
        # 刚听完的排最前
        assert data["items"][0]["lesson_id"] == str(seeded["l3_id"])


@pytest.mark.asyncio
async def test_library_includes_failures_without_duplicate_reservations(seeded):
    timestamp = datetime.now(UTC)
    async with async_session_factory() as db:
        ready = await db.get(EasyLesson, seeded["l3_id"])
        ready.audio_completed_at = timestamp - timedelta(hours=5)
        failed = await db.get(EasyLesson, seeded["l5_id"])
        failed.created_at = timestamp - timedelta(hours=2)
        failed.kp_ids = [str(seeded["kp1_id"]), str(seeded["kp2_id"])]
        pending = await db.get(EasyLesson, seeded["l4_id"])
        other = await db.get(EasyLesson, seeded["intruder_lesson_id"])
        other.status = "failed"

        def reservation(*, status="failed", lesson=None, owner=ready, created_at=timestamp):
            return LessonReservation(
                user_id=owner.user_id,
                outline_id=owner.outline_id,
                kp_id=owner.kp_id,
                status=status,
                lesson_id=lesson.id if lesson else None,
                scheduled_at=timestamp + timedelta(hours=1),
                start_generation_at=timestamp,
                created_at=created_at,
                fail_reason="生成失败",
            )

        orphan = reservation(created_at=timestamp - timedelta(hours=1))
        pre_creation = reservation(lesson=pending, created_at=timestamp - timedelta(hours=3))
        db.add_all(
            [
                orphan,
                pre_creation,
                reservation(lesson=failed),
                reservation(lesson=ready),
                reservation(status="pending"),
                reservation(status="cancelled"),
                reservation(owner=other),
            ]
        )
        await db.commit()
        orphan_id, pre_creation_id = orphan.id, pre_creation.id

    async with _client() as client:
        response = await client.get("/api/v1/easy-lessons/library", params={"include_failed": True})
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["total"] == 4
        assert [item["id"] for item in body["items"]] == [
            f"reservation:{orphan_id}",
            f"lesson:{seeded['l5_id']}",
            f"reservation:{pre_creation_id}",
            f"lesson:{seeded['l3_id']}",
        ]
        assert [item["status"] for item in body["items"]] == ["failed", "failed", "failed", "ready"]
        assert body["items"][0]["lesson_id"] is None
        assert body["items"][0]["created_at"]
        assert body["items"][1]["kp_titles"] == ["知识点甲", "知识点乙"]
        assert body["items"][1]["listened_at"] is None
        assert str(seeded["intruder_lesson_id"]) not in [item["lesson_id"] for item in body["items"]]
        pages = []
        for offset in range(4):
            page = await client.get(
                "/api/v1/easy-lessons/library", params={"offset": offset, "limit": 1, "include_failed": True}
            )
            assert page.status_code == 200
            assert page.json()["total"] == 4
            pages.extend(page.json()["items"])
        assert [item["id"] for item in pages] == [item["id"] for item in body["items"]]
        legacy = await client.get("/api/v1/easy-lessons/library")
        assert legacy.status_code == 200
        assert legacy.json()["total"] == 1
        assert legacy.json()["items"][0]["lesson_id"] == str(seeded["l3_id"])
        assert legacy.json()["items"][0]["status"] == "ready"
        listened = (await client.get("/api/v1/easy-lessons/listened")).json()
        assert listened["total"] == 3
        assert str(seeded["l5_id"]) not in [item["lesson_id"] for item in listened["items"]]
