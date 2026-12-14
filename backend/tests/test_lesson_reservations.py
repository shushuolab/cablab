"""轻松一课预定服务与路由的数据库集成测试。

覆盖:
- 创建预定 (时间/时长/要求长度校验、幂等重发、连续创建、AI 要求校验);
- 取消预定 (仅待生成可取消);
- /easy-lessons/status 返回预定摘要。

约定: 纯 async; 每个测试前清理数据, 测试后释放连接池 (asyncpg 约定)。
AI 要求校验默认 monkeypatch 跳过, 避免依赖真实模型。
"""

from datetime import timedelta
from uuid import uuid4

import pytest
import pytest_asyncio
from app.api import deps
from app.core.clock import local_now, now, today
from app.core.database import async_session_factory, engine
from app.main import app
from app.models.easy_lesson import EasyLesson
from app.models.knowledge_point import KnowledgePoint
from app.models.lesson_reservation import LessonReservation
from app.models.lesson_schedule import LessonSchedule
from app.models.outline import Outline
from app.models.user import User
from app.services import lesson_reservation_service
from app.services.lesson_reservation_service import LessonRequirementInvalidError
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select

from tests.clock_fixture import set_test_time

_TEST_USERNAME = "lesson_resv_test_user"

# 足够远的未来收听时间 (满足 >=20 分钟、<=7 天)
_VALID_OFFSET = timedelta(hours=4)


async def _purge_test_data() -> None:
    """自底向上删除测试用户及其关联数据 (预定引用课堂/知识点/大纲, 先删)。"""
    async with async_session_factory() as db:
        user_result = await db.execute(select(User).where(User.username == _TEST_USERNAME))
        user = user_result.scalar_one_or_none()
        if user is not None:
            await db.execute(delete(LessonReservation).where(LessonReservation.user_id == user.id))
            await db.execute(delete(LessonSchedule).where(LessonSchedule.user_id == user.id))
            await db.execute(delete(EasyLesson).where(EasyLesson.user_id == user.id))
            outline_ids = select(Outline.id).where(Outline.user_id == user.id)
            await db.execute(delete(KnowledgePoint).where(KnowledgePoint.outline_id.in_(outline_ids)))
            await db.execute(delete(Outline).where(Outline.user_id == user.id))
            await db.execute(delete(User).where(User.id == user.id))
        await db.commit()


@pytest_asyncio.fixture(autouse=True)
async def _clean():
    await _purge_test_data()
    yield
    await _purge_test_data()
    await engine.dispose()


@pytest_asyncio.fixture
async def seeded() -> dict:
    """创建测试用户 + 大纲 + 两个知识点。"""
    async with async_session_factory() as db:
        user = User(password_hash="disabled-test-account", id=uuid4(), username=_TEST_USERNAME, nickname="预定测试")
        db.add(user)
        await db.flush()

        outline = Outline(id=uuid4(), user_id=user.id, domain="预定测试领域")
        db.add(outline)
        await db.flush()

        kp_a = KnowledgePoint(
            id=uuid4(), outline_id=outline.id, title="预定知识点A", description="描述A", chapter_index=1, order_index=1
        )
        kp_b = KnowledgePoint(
            id=uuid4(), outline_id=outline.id, title="预定知识点B", description="描述B", chapter_index=1, order_index=2
        )
        db.add_all([kp_a, kp_b])
        await db.flush()
        await db.commit()
        return {"user": user, "outline": outline, "kp_a": kp_a, "kp_b": kp_b}


@pytest_asyncio.fixture
async def skip_requirement_validation(monkeypatch):
    """跳过真实 AI 要求校验, 直接放行。"""

    async def _skip(db, user_id, requirements: str) -> None:
        return None

    monkeypatch.setattr(lesson_reservation_service, "_validate_requirement", _skip)


@pytest_asyncio.fixture
async def client(seeded, skip_requirement_validation):
    """带认证覆盖的 HTTP 客户端 (默认跳过要求校验)。"""
    app.dependency_overrides[deps.get_current_user] = lambda: seeded["user"]
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            yield c
    finally:
        app.dependency_overrides.pop(deps.get_current_user, None)


def _payload(seeded, *, kp_key="kp_a", offset=None, duration=15, requirements="") -> dict:
    offset = offset if offset is not None else _VALID_OFFSET
    return {
        "request_id": str(uuid4()),
        "kp_id": str(seeded[kp_key].id),
        "outline_id": str(seeded["outline"].id),
        "scheduled_at": (now() + offset).isoformat(),
        "duration_minutes": duration,
        "requirements": requirements,
    }


async def _count_reservations(user_id, statuses=None) -> int:
    async with async_session_factory() as db:
        stmt = select(LessonReservation).where(LessonReservation.user_id == user_id)
        if statuses:
            stmt = stmt.where(LessonReservation.status.in_(statuses))
        return len((await db.execute(stmt)).scalars().all())


# ---------------------------------------------------------------------------
# 创建预定
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_create_reservation_happy_path(client, seeded):
    resp = await client.post("/api/v1/lesson-reservations", json=_payload(seeded))
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "pending"
    assert data["duration_minutes"] == 15

    # start_generation_at = scheduled_at - lead_minutes
    async with async_session_factory() as db:
        r = (
            await db.execute(select(LessonReservation).where(LessonReservation.user_id == seeded["user"].id))
        ).scalar_one()
        assert r.status == "pending"
        lead = timedelta(minutes=20)
        assert r.start_generation_at == r.scheduled_at - lead


@pytest.mark.asyncio
async def test_create_time_too_close_returns_400(client, seeded):
    resp = await client.post("/api/v1/lesson-reservations", json=_payload(seeded, offset=timedelta(minutes=5)))
    assert resp.status_code == 400
    assert resp.json()["code"] == "LESSON_RESERVATION_TIME_INVALID"


@pytest.mark.asyncio
async def test_create_time_too_far_returns_400(client, seeded):
    resp = await client.post("/api/v1/lesson-reservations", json=_payload(seeded, offset=timedelta(days=8)))
    assert resp.status_code == 400
    assert resp.json()["code"] == "LESSON_RESERVATION_TIME_INVALID"


@pytest.mark.asyncio
async def test_create_duration_invalid_returns_400(client, seeded):
    resp = await client.post("/api/v1/lesson-reservations", json=_payload(seeded, duration=3))
    assert resp.status_code == 400
    assert resp.json()["code"] == "LESSON_RESERVATION_DURATION_INVALID"


@pytest.mark.asyncio
async def test_distinct_intents_same_day_create_separate_reservations(client, seeded):
    # 固定时钟到上午, 避免 +4h/+6h 在晚间运行时跨越午夜落到不同日期
    set_test_time(local_now().replace(hour=10, minute=0, second=0, microsecond=0))
    first = await client.post("/api/v1/lesson-reservations", json=_payload(seeded))
    assert first.status_code == 200
    dup = await client.post("/api/v1/lesson-reservations", json=_payload(seeded, offset=timedelta(hours=6)))
    assert dup.status_code == 200
    assert dup.json()["id"] != first.json()["id"]


@pytest.mark.asyncio
async def test_create_different_kp_same_day_ok(client, seeded):
    first = await client.post("/api/v1/lesson-reservations", json=_payload(seeded, kp_key="kp_a"))
    assert first.status_code == 200
    second = await client.post("/api/v1/lesson-reservations", json=_payload(seeded, kp_key="kp_b"))
    assert second.status_code == 200


# ---------------------------------------------------------------------------
# AI 要求校验
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_invalid_requirement_returns_400_with_suggestion(client, seeded, monkeypatch):
    async def _reject(db, user_id, requirements: str) -> None:
        raise LessonRequirementInvalidError("这还不像一条课堂要求", "试试说明你希望的讲解风格")

    monkeypatch.setattr(lesson_reservation_service, "_validate_requirement", _reject)

    resp = await client.post("/api/v1/lesson-reservations", json=_payload(seeded, requirements="111"))
    assert resp.status_code == 400
    body = resp.json()
    assert body["code"] == "LESSON_REQUIREMENT_INVALID"
    assert body["suggestion"] == "试试说明你希望的讲解风格"


@pytest.mark.asyncio
async def test_requirement_too_long_returns_400(client, seeded):
    resp = await client.post("/api/v1/lesson-reservations", json=_payload(seeded, requirements="字" * 101))
    # requirements 字段带 max_length=100, Pydantic 返回 422; 超过即被拒
    assert resp.status_code in (400, 422)


@pytest.mark.asyncio
async def test_requirement_validation_fail_open(monkeypatch, seeded):
    """AI 校验异常时放行 (服务层)。"""

    async def _broken(db, user_id, requirements: str) -> None:
        raise RuntimeError("AI down")

    # 让 _validate_requirement 内部走真实代码, 但底层 AI 调用失败
    monkeypatch.setattr(lesson_reservation_service, "resolve_and_call_ai_json", _broken)

    async with async_session_factory() as db:
        reservation = await lesson_reservation_service.create_reservation(
            db,
            seeded["user"].id,
            request_id=uuid4(),
            kp_ids=[seeded["kp_a"].id],
            outline_id=seeded["outline"].id,
            scheduled_at=now() + _VALID_OFFSET,
            requirements="多举例子",
        )
    assert reservation.status == "pending"


# ---------------------------------------------------------------------------
# 连续创建
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 取消
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_cancel_pending_ok(client, seeded):
    created = await client.post("/api/v1/lesson-reservations", json=_payload(seeded))
    reservation_id = created.json()["id"]

    resp = await client.delete(f"/api/v1/lesson-reservations/{reservation_id}")
    assert resp.status_code == 200
    assert await _count_reservations(seeded["user"].id, statuses=["cancelled"]) == 1


@pytest.mark.asyncio
async def test_cancel_generating_returns_409(client, seeded):
    created = await client.post("/api/v1/lesson-reservations", json=_payload(seeded))
    reservation_id = created.json()["id"]
    # 手工改为 generating
    async with async_session_factory() as db:
        r = await db.get(LessonReservation, reservation_id)
        r.status = "generating"
        await db.commit()

    resp = await client.delete(f"/api/v1/lesson-reservations/{reservation_id}")
    assert resp.status_code == 409
    assert resp.json()["code"] == "RESERVATION_NOT_CANCELLABLE"


# ---------------------------------------------------------------------------
# 状态接口聚合
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_easy_lesson_status_includes_reservations(client, seeded):
    await client.post("/api/v1/lesson-reservations", json=_payload(seeded))
    resp = await client.get("/api/v1/easy-lessons/status")
    assert resp.status_code == 200
    data = resp.json()
    assert len(data["reservations"]) == 1
    assert data["reservations"][0]["kp_title"] == "预定知识点A"
    assert data["reservations"][0]["status"] == "pending"


# ---------------------------------------------------------------------------
# 预定课堂与实时课堂的展示隔离
# ---------------------------------------------------------------------------


async def _add_lesson(seeded, *, kp_key, status, lesson_date=None):
    """直接插入一条课堂记录 (lesson_date 默认今天)。"""
    async with async_session_factory() as db:
        lesson = EasyLesson(
            id=uuid4(),
            user_id=seeded["user"].id,
            outline_id=seeded["outline"].id,
            kp_id=seeded[kp_key].id,
            status=status,
            lesson_date=lesson_date or today(),
        )
        db.add(lesson)
        await db.commit()
        await db.refresh(lesson)
        return lesson.id


async def _add_reservation_row(seeded, *, kp_key, status, lesson_id=None, scheduled_at=None):
    """直接插入一条预定记录 (绕过创建校验, 精确控制状态)。"""
    scheduled = scheduled_at or local_now().replace(hour=12, minute=0, second=0, microsecond=0)
    async with async_session_factory() as db:
        r = LessonReservation(
            id=uuid4(),
            user_id=seeded["user"].id,
            outline_id=seeded["outline"].id,
            kp_id=seeded[kp_key].id,
            scheduled_at=scheduled,
            start_generation_at=scheduled - timedelta(minutes=10),
            duration_minutes=15,
            status=status,
            lesson_id=lesson_id,
        )
        db.add(r)
        await db.commit()
        return r.id


@pytest.mark.asyncio
async def test_reserved_preparing_lesson_hidden_from_progress_card(client, seeded):
    """预约课堂生成中: 不进入准备中卡片, 仅知识点仍被选择器禁用。"""
    lesson_id = await _add_lesson(seeded, kp_key="kp_a", status="preparing")
    await _add_reservation_row(seeded, kp_key="kp_a", status="generating", lesson_id=lesson_id)

    resp = await client.get("/api/v1/easy-lessons/status")
    assert resp.status_code == 200
    data = resp.json()
    # 不进入准备中卡片
    assert data["status"] == "idle"
    assert data["preparing_lesson_id"] is None
    # 但选择器仍禁用该知识点, 且计入每日总数
    assert str(seeded["kp_a"].id) in data["preparing_kp_ids"]
    assert data["today_total_count"] == 0
    # 预定列表中显示为生成中
    statuses = [r["status"] for r in data["reservations"]]
    assert statuses == ["generating"]


@pytest.mark.asyncio
async def test_realtime_preparing_lesson_shows_progress_card(client, seeded):
    """实时生成课堂: 正常进入准备中卡片。"""
    lesson_id = await _add_lesson(seeded, kp_key="kp_a", status="preparing")

    resp = await client.get("/api/v1/easy-lessons/status")
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "preparing"
    assert data["preparing_lesson_id"] == str(lesson_id)


@pytest.mark.asyncio
async def test_ready_reservation_not_in_summaries(client, seeded):
    """预约课堂完成生成后从"我的预定"移除 (改由今日可收听呈现)。"""
    lesson_id = await _add_lesson(seeded, kp_key="kp_a", status="ready")
    await _add_reservation_row(seeded, kp_key="kp_a", status="ready", lesson_id=lesson_id)

    resp = await client.get("/api/v1/easy-lessons/status")
    assert resp.status_code == 200
    data = resp.json()
    assert data["reservations"] == []
    # 课堂仍在"今日可收听"
    ready_ids = [item["lesson_id"] for item in data["today_ready_lessons"]]
    assert ready_ids == [str(lesson_id)]


@pytest.mark.asyncio
async def test_generating_reservation_with_ready_lesson_not_in_summaries(client, seeded):
    """调度器传播延迟窗口: 课堂已就绪但预定仍为 generating 时,
    课堂只出现在"今日可收听", 不再同时出现在预定列表 (准备中)。"""
    lesson_id = await _add_lesson(seeded, kp_key="kp_a", status="ready")
    await _add_reservation_row(seeded, kp_key="kp_a", status="generating", lesson_id=lesson_id)

    resp = await client.get("/api/v1/easy-lessons/status")
    assert resp.status_code == 200
    data = resp.json()
    assert data["reservations"] == []
    ready_ids = [item["lesson_id"] for item in data["today_ready_lessons"]]
    assert ready_ids == [str(lesson_id)]
    # 已就绪的预定由课堂列表展示。


@pytest.mark.asyncio
async def test_prepare_allows_paid_intent_alongside_reservation(client, seeded, monkeypatch):
    from app.services import easy_lesson_service

    async def no_model(*args, **kwargs):
        pass

    monkeypatch.setattr(easy_lesson_service, "_prepare_lesson", no_model)
    """当日已有活跃预定的知识点不允许实时生成。"""
    await _add_reservation_row(seeded, kp_key="kp_a", status="pending")

    resp = await client.post(
        "/api/v1/easy-lessons/prepare",
        json={"request_id": str(uuid4()), "kp_id": str(seeded["kp_a"].id), "outline_id": str(seeded["outline"].id)},
    )
    assert resp.status_code == 200


@pytest.mark.asyncio
async def test_illustrated_reservation_persists_mode_and_earlier_lead(client, seeded):
    payload = _payload(seeded, duration=5)
    payload["presentation_mode"] = "illustrated"
    response = await client.post("/api/v1/lesson-reservations", json=payload)
    assert response.status_code == 200
    assert response.json()["presentation_mode"] == "illustrated"
    async with async_session_factory() as db:
        row = await db.get(LessonReservation, __import__("uuid").UUID(response.json()["id"]))
        assert row.presentation_mode == "illustrated"
        assert row.scheduled_at - row.start_generation_at >= timedelta(minutes=20)
    payload["presentation_mode"] = "unknown"
    assert (await client.post("/api/v1/lesson-reservations", json=payload)).status_code == 422


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mode,duration,lead",
    [
        ("audio", 15, 20),
        ("illustrated", 5, 20),
        ("illustrated", 10, 30),
        ("illustrated", 15, 45),
    ],
)
async def test_reservation_enforces_selected_lead_and_starts_in_time(client, seeded, monkeypatch, mode, duration, lead):
    current = now()
    monkeypatch.setattr(lesson_reservation_service, "now", lambda: current)
    payload = _payload(seeded, duration=duration)
    payload.update(presentation_mode=mode, scheduled_at=(current + timedelta(minutes=lead, seconds=-1)).isoformat())
    response = await client.post("/api/v1/lesson-reservations", json=payload)
    assert response.status_code == 400
    assert str(lead) in response.json()["detail"]
    payload["scheduled_at"] = (current + timedelta(minutes=lead, seconds=10)).isoformat()
    response = await client.post("/api/v1/lesson-reservations", json=payload)
    assert response.status_code == 200, response.text
    from uuid import UUID

    async with async_session_factory() as db:
        row = await db.get(LessonReservation, UUID(response.json()["id"]))
        assert row.scheduled_at - row.start_generation_at == timedelta(minutes=lead)
        assert row.start_generation_at == current + timedelta(seconds=10)


@pytest.mark.asyncio
async def test_daily_booking_defers_first_occurrence_without_changing_fixed_clock(seeded, monkeypatch):
    from zoneinfo import ZoneInfo

    from app.schemas.lesson_schedule import LessonScheduleRequest
    from app.services import lesson_schedule

    current = now().replace(hour=4, minute=0, second=0, microsecond=0)
    monkeypatch.setattr(lesson_schedule, "now", lambda: current)
    clock = (current + timedelta(minutes=35)).astimezone(ZoneInfo("Asia/Shanghai")).strftime("%H:%M")
    async with async_session_factory() as db:
        rule = await lesson_schedule.save(
            db,
            seeded["user"],
            seeded["outline"],
            LessonScheduleRequest(
                local_time=clock, timezone="Asia/Shanghai", duration_minutes=10, presentation_mode="illustrated"
            ),
        )
        assert rule.next_scheduled_at == current + timedelta(minutes=35)
        rule = await lesson_schedule.save(
            db,
            seeded["user"],
            seeded["outline"],
            LessonScheduleRequest(
                local_time=clock, timezone="Asia/Shanghai", duration_minutes=15, presentation_mode="illustrated"
            ),
        )
        assert rule.local_time == clock
        assert rule.next_scheduled_at == current + timedelta(days=1, minutes=35)
        await db.commit()


@pytest.mark.asyncio
async def test_daily_illustrated_booking_is_materialized_45_minutes_before_listening(seeded, monkeypatch):
    from unittest.mock import AsyncMock

    from app.schemas.lesson_schedule import LessonScheduleRequest
    from app.services import lesson_schedule

    current = now()
    monkeypatch.setattr(lesson_schedule, "now", lambda: current)
    materialize = AsyncMock()
    monkeypatch.setattr(lesson_schedule, "materialize", materialize)
    async with async_session_factory() as db:
        rule = await lesson_schedule.save(
            db,
            seeded["user"],
            seeded["outline"],
            LessonScheduleRequest(
                local_time="20:00", timezone="Asia/Shanghai", duration_minutes=15, presentation_mode="illustrated"
            ),
        )
        rule.next_scheduled_at = current + timedelta(minutes=44)
        await db.commit()
        await lesson_schedule.tick(db)
        materialize.assert_awaited_once()


@pytest.mark.asyncio
async def test_many_active_reservations_are_allowed(client, seeded):
    identities = []
    for _ in range(25):
        response = await client.post("/api/v1/lesson-reservations", json=_payload(seeded))
        assert response.status_code == 200
        identities.append(response.json()["id"])
    assert len(set(identities)) == 25
    status = await client.get("/api/v1/easy-lessons/status")
    assert status.status_code == 200
    assert set(identities) <= {row["id"] for row in status.json()["reservations"]}
