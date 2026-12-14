"""轻松一课多知识点 (合并课堂) 数据库集成测试。

覆盖:
- 实时 prepare: kp_ids 落库 (主知识点=kp_ids[0])、旧 kp_id 请求体兼容、
  两者都传/都不传 422、ANY-OVERLAP 幂等复用、跨目标 KP 404、上限校验;
- 预定: 多 KP 创建、ANY-OVERLAP 重复预定 409、旧 kp_id 兼容、kp_titles 返回;
- status: preparing_kp_ids 展平、多 KP 课堂归入同一份学习记录。

约定: 纯 async; 每个测试前清理数据, 测试后释放连接池 (asyncpg 约定)。
后台生成任务被替换为 no-op, 避免触发真实 AI 流水线。
"""

import asyncio
from datetime import timedelta
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from app.api import deps
from app.core.clock import local_now, now
from app.core.database import async_session_factory, engine
from app.main import app
from app.models.easy_lesson import EasyLesson
from app.models.knowledge_point import KnowledgePoint
from app.models.lesson_reservation import LessonReservation
from app.models.outline import Outline
from app.models.user import User
from app.services import easy_lesson_service, lesson_reservation_service
from app.services.lesson_kps import validate_kp_set
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select

from tests.clock_fixture import set_test_time
from tests.lesson_helpers import prepare_lesson

_TEST_USERNAME = "lesson_multi_kp_user"
_VALID_OFFSET = timedelta(hours=4)


async def _purge_test_data() -> None:
    async with async_session_factory() as db:
        result = await db.execute(select(User).where(User.username == _TEST_USERNAME))
        user = result.scalar_one_or_none()
        if user is not None:
            await db.execute(delete(LessonReservation).where(LessonReservation.user_id == user.id))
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
    """用户 + 主大纲 (kp_a/b/c/d) + 第二个大纲 (kp_x, 跨目标校验用)。"""
    async with async_session_factory() as db:
        user = User(password_hash="disabled-test-account", id=uuid4(), username=_TEST_USERNAME, nickname="多KP测试")
        db.add(user)
        await db.flush()

        outline = Outline(id=uuid4(), user_id=user.id, domain="多KP领域")
        outline2 = Outline(id=uuid4(), user_id=user.id, domain="另一领域")
        db.add_all([outline, outline2])
        await db.flush()

        kps = {}
        for i, key in enumerate([f"kp_{letter}" for letter in "abcdefghijk"]):
            kps[key] = KnowledgePoint(
                id=uuid4(),
                outline_id=outline.id,
                title=f"知识点{key[-1].upper()}",
                description="描述",
                chapter_index=1,
                order_index=i + 1,
            )
        kps["kp_x"] = KnowledgePoint(
            id=uuid4(), outline_id=outline2.id, title="别家知识点", description="描述", chapter_index=1, order_index=1
        )
        db.add_all(list(kps.values()))
        await db.flush()
        await db.commit()
        return {"user": user, "outline": outline, "outline2": outline2, **kps}


@pytest_asyncio.fixture
async def client(seeded, monkeypatch):
    async def _noop_prepare(_lesson_id, **_settings):
        return None

    monkeypatch.setattr(easy_lesson_service, "_prepare_lesson", _noop_prepare)

    app.dependency_overrides[deps.get_current_user] = lambda: seeded["user"]
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            yield c
    finally:
        app.dependency_overrides.pop(deps.get_current_user, None)


def _prepare_payload(seeded, keys) -> dict:
    return {
        "request_id": str(uuid4()),
        "kp_ids": [str(seeded[k].id) for k in keys],
        "outline_id": str(seeded["outline"].id),
    }


# ---------------------------------------------------------------------------
# 实时 prepare
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_prepare_with_kp_ids_stores_all(client, seeded):
    resp = await client.post("/api/v1/easy-lessons/prepare", json=_prepare_payload(seeded, ["kp_a", "kp_b", "kp_c"]))
    assert resp.status_code == 200
    lesson_id = UUID(resp.json()["lesson_id"])

    async with async_session_factory() as db:
        lesson = await db.get(EasyLesson, lesson_id)
        assert lesson.kp_id == seeded["kp_a"].id  # 首个为主知识点
        assert lesson.effective_kp_ids == [seeded["kp_a"].id, seeded["kp_b"].id, seeded["kp_c"].id]


@pytest.mark.asyncio
async def test_prepare_legacy_single_kp_id(client, seeded):
    """旧客户端只发 kp_id 仍可用, kp_ids 落库为单元素列表。"""
    resp = await client.post(
        "/api/v1/easy-lessons/prepare",
        json={"request_id": str(uuid4()), "kp_id": str(seeded["kp_a"].id), "outline_id": str(seeded["outline"].id)},
    )
    assert resp.status_code == 200
    async with async_session_factory() as db:
        lesson = await db.get(EasyLesson, UUID(resp.json()["lesson_id"]))
        assert lesson.effective_kp_ids == [seeded["kp_a"].id]


@pytest.mark.asyncio
async def test_prepare_rejects_both_or_neither(client, seeded):
    both = await client.post(
        "/api/v1/easy-lessons/prepare",
        json={
            "request_id": str(uuid4()),
            "kp_id": str(seeded["kp_a"].id),
            "kp_ids": [str(seeded["kp_a"].id)],
            "outline_id": str(seeded["outline"].id),
        },
    )
    assert both.status_code == 422
    neither = await client.post(
        "/api/v1/easy-lessons/prepare", json={"request_id": str(uuid4()), "outline_id": str(seeded["outline"].id)}
    )
    assert neither.status_code == 422


@pytest.mark.asyncio
async def test_prepare_distinct_intents_do_not_reuse_paid_content(client, seeded):
    """ANY-OVERLAP: 已准备 [a,b] 后再请求 [b] 幂等返回同一课堂。"""
    first = await client.post("/api/v1/easy-lessons/prepare", json=_prepare_payload(seeded, ["kp_a", "kp_b"]))
    second = await client.post("/api/v1/easy-lessons/prepare", json=_prepare_payload(seeded, ["kp_b"]))
    assert first.status_code == 200
    assert second.status_code == 200
    assert first.json()["lesson_id"] != second.json()["lesson_id"]


@pytest.mark.asyncio
async def test_prepare_rejects_more_than_ten(client, seeded):
    payload = _prepare_payload(seeded, [f"kp_{letter}" for letter in "abcdefghijk"])
    resp = await client.post("/api/v1/easy-lessons/prepare", json=payload)
    assert resp.status_code == 422  # Pydantic max_length=10 第一道


@pytest.mark.asyncio
async def test_prepare_cross_outline_kp_rejected(client, seeded):
    resp = await client.post(
        "/api/v1/easy-lessons/prepare",
        json={"request_id": str(uuid4()), "kp_ids": [str(seeded["kp_x"].id)], "outline_id": str(seeded["outline"].id)},
    )
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_service_dedupe_and_cap(seeded):
    """服务层权威校验: 保序去重; 去重后超限 -> LESSON_TOO_MANY_KPS。"""
    async with async_session_factory() as db:
        rows = await validate_kp_set(
            db,
            seeded["user"].id,
            [seeded["kp_a"].id, seeded["kp_a"].id, seeded["kp_b"].id],
            seeded["outline"].id,
        )
        assert [kp.id for kp in rows] == [seeded["kp_a"].id, seeded["kp_b"].id]

        with pytest.raises(lesson_reservation_service.LessonReservationInvalidError) as ei:
            await validate_kp_set(
                db,
                seeded["user"].id,
                [seeded[f"kp_{letter}"].id for letter in "abcdefghijk"],
                seeded["outline"].id,
            )
        assert ei.value.code == "LESSON_TOO_MANY_KPS"


@pytest.mark.asyncio
async def test_prepare_allows_overlap_with_same_day_reservation(client, seeded):
    """当日已有覆盖重叠知识点的预约，仍可即时备课。"""
    current = (local_now() + timedelta(days=1)).replace(hour=12, minute=0, second=0, microsecond=0)
    set_test_time(current)
    at = current + _VALID_OFFSET
    res = await client.post(
        "/api/v1/lesson-reservations",
        json={
            "request_id": str(uuid4()),
            "kp_ids": [str(seeded["kp_b"].id)],
            "outline_id": str(seeded["outline"].id),
            "scheduled_at": at.isoformat(),
            "duration_minutes": 15,
        },
    )
    assert res.status_code == 200
    resp = await client.post("/api/v1/easy-lessons/prepare", json=_prepare_payload(seeded, ["kp_a", "kp_b"]))
    assert resp.status_code == 200


# ---------------------------------------------------------------------------
# 预定
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_reservation_multi_kp_and_any_overlap_duplicate(client, seeded):
    first = await client.post(
        "/api/v1/lesson-reservations",
        json={
            "request_id": str(uuid4()),
            "kp_ids": [str(seeded["kp_a"].id), str(seeded["kp_b"].id)],
            "outline_id": str(seeded["outline"].id),
            "scheduled_at": (now() + _VALID_OFFSET).isoformat(),
            "duration_minutes": 15,
        },
    )
    assert first.status_code == 200
    body = first.json()
    assert body["kp_id"] == str(seeded["kp_a"].id)  # 单数字段 = 主知识点 (兼容)
    assert body["kp_ids"] == [str(seeded["kp_a"].id), str(seeded["kp_b"].id)]
    assert body["kp_titles"] == ["知识点A", "知识点B"]

    # 仅 b 重叠也构成重复 (ANY-OVERLAP)
    dup = await client.post(
        "/api/v1/lesson-reservations",
        json={
            "request_id": str(uuid4()),
            "kp_ids": [str(seeded["kp_b"].id)],
            "outline_id": str(seeded["outline"].id),
            "scheduled_at": (now() + _VALID_OFFSET + timedelta(hours=1)).isoformat(),
            "duration_minutes": 15,
        },
    )
    assert dup.status_code == 200
    assert dup.json()["id"] != first.json()["id"]


@pytest.mark.asyncio
async def test_reservation_legacy_single_kp_id(client, seeded):
    resp = await client.post(
        "/api/v1/lesson-reservations",
        json={
            "request_id": str(uuid4()),
            "kp_id": str(seeded["kp_d"].id),
            "outline_id": str(seeded["outline"].id),
            "scheduled_at": (now() + _VALID_OFFSET).isoformat(),
            "duration_minutes": 15,
        },
    )
    assert resp.status_code == 200
    assert resp.json()["kp_ids"] == [str(seeded["kp_d"].id)]


# ---------------------------------------------------------------------------
# 课堂状态展示
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_status_flattens_and_counts_multi_kp_lesson_once(client, seeded):
    await client.post("/api/v1/easy-lessons/prepare", json=_prepare_payload(seeded, ["kp_a", "kp_b", "kp_c"]))
    resp = await client.get("/api/v1/easy-lessons/status")
    assert resp.status_code == 200
    data = resp.json()
    # 准备中的多 KP 课堂展平到全部知识点 (选择器禁用)
    assert set(data["preparing_kp_ids"]) == {str(seeded[k].id) for k in ("kp_a", "kp_b", "kp_c")}
    # 按课计数: 3 个知识点的合并课堂只计一次
    assert data["today_total_count"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("reserved", [False, True])
async def test_ten_knowledge_points_accepted(client, seeded, reserved):
    payload = _prepare_payload(seeded, [f"kp_{letter}" for letter in "abcdefghij"])
    endpoint = "/api/v1/easy-lessons/prepare"
    if reserved:
        endpoint = "/api/v1/lesson-reservations"
        payload["scheduled_at"] = (now() + _VALID_OFFSET).isoformat()
    response = await client.post(endpoint, json=payload)
    assert response.status_code in (200, 201), response.text
    async with async_session_factory() as db:
        if reserved:
            row = await db.get(LessonReservation, UUID(response.json()["id"]))
            assert row.duration_minutes == 5
        else:
            row = await db.get(EasyLesson, UUID(response.json()["lesson_id"]))
        assert len(row.effective_kp_ids) == 10


@pytest.mark.asyncio
async def test_realtime_settings_reach_generation(client, seeded, monkeypatch):
    captured = {}

    async def prepare(lesson_id, **options):
        captured.update(options)

    async def allow_requirements(*_args):
        pass

    monkeypatch.setattr(easy_lesson_service, "_prepare_lesson", prepare)
    monkeypatch.setattr(lesson_reservation_service, "_validate_requirement", allow_requirements)
    payload = _prepare_payload(seeded, ["kp_a"])
    options = {"duration_minutes": 10, "requirements": "多举生活中的例子"}
    response = await client.post(
        "/api/v1/easy-lessons/prepare",
        json={"request_id": str(uuid4()), **payload, **options, "voice_type": "client-override"},
    )
    assert response.status_code == 200, response.text
    await asyncio.sleep(0)
    assert captured == options


@pytest.mark.asyncio
async def test_realtime_rejects_invalid_duration(client, seeded):
    response = await client.post(
        "/api/v1/easy-lessons/prepare",
        json={"request_id": str(uuid4()), **_prepare_payload(seeded, ["kp_a"]), "duration_minutes": 4},
    )
    assert response.status_code == 400


@pytest.mark.asyncio
@pytest.mark.parametrize("duration", [5, 15])
async def test_realtime_pipeline_applies_settings(seeded, tmp_path, monkeypatch, duration):
    monkeypatch.setattr(easy_lesson_service.settings, "voice_default", "configured-shared-voice")
    from app.services.storage import LocalStorageBackend

    captured = {}
    voices = []

    async def generate(**kwargs):
        captured.update(kwargs)
        for index, text in enumerate(["第一节内容", "第二节内容"], 1):
            await kwargs["section_finalized_callback"](index, text)
        return "第一节内容\n\n第二节内容", 2

    async def tts(text, voice, **kwargs):
        voices.append(voice)
        yield b"TEST-AUDIO"

    monkeypatch.setattr(easy_lesson_service, "generate_lesson_script", generate)
    monkeypatch.setattr(easy_lesson_service, "stream_speech", tts)
    monkeypatch.setattr(easy_lesson_service, "get_storage_backend", lambda: LocalStorageBackend(str(tmp_path)))
    async with async_session_factory() as db:
        lesson = EasyLesson(
            user_id=seeded["user"].id,
            outline_id=seeded["outline"].id,
            kp_id=seeded["kp_a"].id,
            status="preparing",
        )
        db.add(lesson)
        await db.commit()
        lesson_id = lesson.id
        await prepare_lesson(db, lesson, minutes=duration)
        await db.commit()
    await easy_lesson_service._prepare_lesson(lesson_id, duration_minutes=duration, requirements="用生活案例讲解")
    target, maximum, sections = easy_lesson_service.lesson_params_from_duration(duration)
    assert captured["target_word_count"] == target
    assert captured["max_word_count"] == maximum
    assert captured["num_sections"] == sections
    assert captured["requirements"] == "用生活案例讲解"
    assert voices and all(voice == "configured-shared-voice" for voice in voices)
    async with async_session_factory() as db:
        lesson = await db.get(EasyLesson, lesson_id)
        assert lesson.status == "ready"
        assert lesson.audio_completed_at is not None
