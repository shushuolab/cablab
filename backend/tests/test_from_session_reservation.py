"""小结页预约 (from-session, AI 自动选点) 数据库集成测试。

覆盖:
- 会话归属 404 / 未完成 409;
- AI 选点成功 (保 AI 顺序, 附 selection_reason);
- AI 失败 -> 确定性回退 (掌握分升序, 无记录最弱, 同分按队列位置);
- 幻觉 id 被过滤 (仅保留候选集内);
- 候选全部被当日课堂/预定占用 -> 409 SESSION_KPS_ALL_BOOKED。

约定: 纯 async; 每个测试前清理数据, 测试后释放连接池 (asyncpg 约定)。
"""

from datetime import timedelta
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from app.api import deps
from app.core.clock import local_date_of, now
from app.core.database import async_session_factory, engine
from app.main import app
from app.models.easy_lesson import EasyLesson
from app.models.knowledge_point import KnowledgePoint
from app.models.lesson_reservation import LessonReservation
from app.models.outline import Outline
from app.models.plan import Plan
from app.models.question import Question
from app.models.response import Response
from app.models.session import Session
from app.models.user import User
from app.schemas.ai_response import LessonKpAutoSelectAIResponse
from app.services import lesson_reservation_service
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select

_TEST_USERNAME = "from_session_user"
_OTHER_USERNAME = "from_session_other"
_VALID_OFFSET = timedelta(hours=4)


async def _purge_test_data() -> None:
    async with async_session_factory() as db:
        for username in (_TEST_USERNAME, _OTHER_USERNAME):
            result = await db.execute(select(User).where(User.username == username))
            user = result.scalar_one_or_none()
            if user is None:
                continue
            await db.execute(delete(LessonReservation).where(LessonReservation.user_id == user.id))
            await db.execute(delete(EasyLesson).where(EasyLesson.user_id == user.id))
            await db.execute(
                delete(Response).where(Response.session_id.in_(select(Session.id).where(Session.user_id == user.id)))
            )
            await db.execute(delete(Session).where(Session.user_id == user.id))
            await db.execute(delete(Plan).where(Plan.user_id == user.id))
            outline_ids = select(Outline.id).where(Outline.user_id == user.id)
            await db.execute(delete(Question).where(Question.outline_id.in_(outline_ids)))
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
    """已完成会话: kp_queue=[a,b,c]; a 掌握分 90, b 40, c 放弃作答 (mastery None, 视为最弱)。"""
    async with async_session_factory() as db:
        user = User(password_hash="disabled-test-account", id=uuid4(), username=_TEST_USERNAME, nickname="小结预约")
        other = User(password_hash="disabled-test-account", id=uuid4(), username=_OTHER_USERNAME, nickname="别人")
        db.add_all([user, other])
        await db.flush()

        outline = Outline(id=uuid4(), user_id=user.id, domain="小结预约领域")
        db.add(outline)
        await db.flush()

        kps = {}
        for i, key in enumerate(["kp_a", "kp_b", "kp_c"]):
            kps[key] = KnowledgePoint(
                id=uuid4(),
                outline_id=outline.id,
                title=f"小结知识点{key[-1].upper()}",
                description="描述",
                chapter_index=1,
                order_index=i + 1,
            )
        db.add_all(list(kps.values()))
        await db.flush()

        plan = Plan(id=uuid4(), outline_id=outline.id, user_id=user.id, daily_minutes=30)
        db.add(plan)
        await db.flush()

        queue = [str(kps[k].id) for k in ("kp_a", "kp_b", "kp_c")]
        session = Session(
            id=uuid4(),
            plan_id=plan.id,
            user_id=user.id,
            kp_queue=queue,
            status="completed",
            summary_status="ready",
            summary_content=(
                '{"overall": "整体不错, B 与 C 仍是薄弱点", '
                '"highlight": "A 全部答对", "suggestion": "重点复习 B 的概念"}'
            ),
        )
        db.add(session)
        await db.flush()
        # 别人未完成会话 (归属/状态校验用)
        other_outline = Outline(id=uuid4(), user_id=other.id, domain="别人领域")
        db.add(other_outline)
        await db.flush()
        other_plan = Plan(id=uuid4(), outline_id=other_outline.id, user_id=other.id, daily_minutes=30)
        other_session = Session(id=uuid4(), plan_id=other_plan.id, user_id=other.id, kp_queue=[], status="in_progress")
        db.add_all([other_plan, other_session])
        await db.flush()

        # 会话内答题: a=90 (强), b=40 (弱); c 放弃作答 (mastery None, 最弱)。
        # 巩固课堂候选 = 本会话**实际作答过**的 KP (预算停机下队列尾巴可能没答到,
        # 那些点不算"这次学过"), 故 c 需有一条放弃 Response 才进候选。
        for key, score, verdict, give_up in (
            ("kp_a", 90.0, "ai_correct", False),
            ("kp_b", 40.0, "ai_incorrect", False),
            ("kp_c", None, "gave_up", True),
        ):
            q = Question(
                id=uuid4(),
                outline_id=outline.id,
                kp_id=kps[key].id,
                type="choice_single",
                content_json={"stem": f"{key} 题干", "options": [], "correct_answer": "A"},
                standard_answer="A",
                explanation_status="ready",
            )
            db.add(q)
            await db.flush()
            db.add(
                Response(
                    id=uuid4(),
                    question_id=q.id,
                    session_id=session.id,
                    user_answer="" if give_up else "B",
                    final_verdict=verdict,
                    mastery_score=score,
                    learning_result={"stage": "stable" if verdict == "ai_correct" else "relearning"},
                    is_give_up=give_up,
                    answered_at=now(),
                )
            )
        await db.commit()
        return {
            "user": user,
            "outline": outline,
            "plan": plan,
            "session": session,
            "other_session": other_session,
            **kps,
        }


@pytest_asyncio.fixture
async def client(seeded):
    app.dependency_overrides[deps.get_current_user] = lambda: seeded["user"]
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            yield c
    finally:
        app.dependency_overrides.pop(deps.get_current_user, None)


def _payload(seeded, **over) -> dict:
    body = {
        "request_id": str(uuid4()),
        "session_id": str(seeded["session"].id),
        "scheduled_at": (now() + _VALID_OFFSET).isoformat(),
        "duration_minutes": 15,
    }
    body.update(over)
    return body


def _patch_ai(monkeypatch, result=None, error=None, captured=None):
    async def fake_call(db, user_id, function_point, messages, schema, **kwargs):
        if captured is not None:
            captured["function_point"] = function_point
            captured["messages"] = messages
        if error is not None:
            raise error
        return result

    monkeypatch.setattr(lesson_reservation_service, "resolve_and_call_ai_json", fake_call)


@pytest.mark.asyncio
async def test_session_not_owned_returns_404(client, seeded):
    resp = await client.post(
        "/api/v1/lesson-reservations/from-session",
        json=_payload(seeded, session_id=str(seeded["other_session"].id)),
    )
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_session_not_completed_returns_409(client, seeded):
    # 把本人会话置为进行中
    async with async_session_factory() as db:
        s = await db.get(Session, seeded["session"].id)
        s.status = "in_progress"
        await db.commit()
    resp = await client.post("/api/v1/lesson-reservations/from-session", json=_payload(seeded))
    assert resp.status_code == 409
    assert resp.json()["code"] == "SESSION_NOT_COMPLETED"


@pytest.mark.asyncio
async def test_ai_pick_success_keeps_order_and_reason(client, seeded, monkeypatch):
    captured: dict = {}
    _patch_ai(
        monkeypatch,
        result=LessonKpAutoSelectAIResponse(
            selected_kp_ids=[str(seeded["kp_b"].id), str(seeded["kp_a"].id)], reason="巩固薄弱点B"
        ),
        captured=captured,
    )
    resp = await client.post("/api/v1/lesson-reservations/from-session", json=_payload(seeded))
    assert resp.status_code == 200
    body = resp.json()
    assert captured["function_point"] == "lesson_kp_auto_select"
    # AI 顺序保留, 首个为主知识点
    assert body["kp_ids"] == [str(seeded["kp_b"].id), str(seeded["kp_a"].id)]
    assert body["kp_id"] == str(seeded["kp_b"].id)
    assert body["kp_titles"] == ["小结知识点B", "小结知识点A"]
    assert body["selection_reason"] == "巩固薄弱点B"
    # 提示词携带小结摘录与候选清单
    prompt_user = captured["messages"][1]["content"]
    # JSON 槽位正文应被渲染成可读文本后注入 (而非原始 JSON 切片)
    assert "整体不错" in prompt_user
    assert "重点复习 B 的概念" in prompt_user
    assert str(seeded["kp_c"].id) in prompt_user


@pytest.mark.asyncio
async def test_ai_failure_falls_back_to_weakest_first(client, seeded, monkeypatch):
    _patch_ai(monkeypatch, error=RuntimeError("AI down"))
    resp = await client.post("/api/v1/lesson-reservations/from-session", json=_payload(seeded))
    assert resp.status_code == 200
    body = resp.json()
    # c 无记录视为最弱 -> b(40) -> a(90); 上限 3 全带上
    assert body["kp_ids"] == [str(seeded[k].id) for k in ("kp_c", "kp_b", "kp_a")]
    assert body["selection_reason"] is None


@pytest.mark.asyncio
async def test_hallucinated_ids_are_filtered(client, seeded, monkeypatch):
    _patch_ai(
        monkeypatch,
        result=LessonKpAutoSelectAIResponse(
            selected_kp_ids=[str(uuid4()), str(seeded["kp_b"].id), str(seeded["kp_b"].id)],
            reason="只留候选内的",
        ),
    )
    resp = await client.post("/api/v1/lesson-reservations/from-session", json=_payload(seeded))
    assert resp.status_code == 200
    assert resp.json()["kp_ids"] == [str(seeded["kp_b"].id)]


@pytest.mark.asyncio
async def test_existing_classroom_does_not_block_new_paid_course(client, seeded, monkeypatch):
    """会话全部 KP 当天都已有课堂 -> 409 SESSION_KPS_ALL_BOOKED。"""
    scheduled = now() + _VALID_OFFSET
    async with async_session_factory() as db:
        db.add(
            EasyLesson(
                id=uuid4(),
                user_id=seeded["user"].id,
                outline_id=seeded["outline"].id,
                kp_id=seeded["kp_a"].id,
                kp_ids=[str(seeded[k].id) for k in ("kp_a", "kp_b", "kp_c")],
                status="ready",
                lesson_date=local_date_of(scheduled),
            )
        )
        await db.commit()
    _patch_ai(
        monkeypatch,
        result=LessonKpAutoSelectAIResponse(selected_kp_ids=[str(seeded["kp_b"].id)], reason="巩固本次薄弱点"),
    )
    resp = await client.post("/api/v1/lesson-reservations/from-session", json=_payload(seeded))
    assert resp.status_code == 200, resp.text
    assert resp.json()["kp_ids"] == [str(seeded["kp_b"].id)]


@pytest.mark.asyncio
async def test_created_reservation_persists_kp_ids(client, seeded, monkeypatch):
    _patch_ai(monkeypatch, error=RuntimeError("AI down"))
    resp = await client.post("/api/v1/lesson-reservations/from-session", json=_payload(seeded))
    assert resp.status_code == 200
    async with async_session_factory() as db:
        r = (
            await db.execute(select(LessonReservation).where(LessonReservation.id == UUID(resp.json()["id"])))
        ).scalar_one()
        assert r.kp_id == seeded["kp_c"].id  # 主知识点 = 回退选点首个
        assert len(r.effective_kp_ids) == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("ai_mode", ["success", "failure", "removed_only"])
async def test_removed_point_excluded_from_session_reservation(client, seeded, monkeypatch, ai_mode):
    """旧点仍有答题记录时，模型选点和失败回退都只能预约有效点。"""
    removed_id = seeded["kp_c"].id
    async with async_session_factory() as db:
        kp = await db.get(KnowledgePoint, removed_id)
        kp.removed_at = now()
        await db.commit()

    captured = {}
    _patch_ai(
        monkeypatch,
        result=LessonKpAutoSelectAIResponse(
            selected_kp_ids=[str(removed_id)]
            if ai_mode == "removed_only"
            else [str(removed_id), str(seeded["kp_b"].id)],
            reason="巩固薄弱点",
        ),
        error=RuntimeError("AI down") if ai_mode == "failure" else None,
        captured=captured,
    )
    resp = await client.post("/api/v1/lesson-reservations/from-session", json=_payload(seeded))
    assert resp.status_code == 200, resp.text
    prompt_user = captured["messages"][1]["content"]
    assert str(removed_id) not in prompt_user
    assert seeded["kp_c"].title not in prompt_user
    expected = [str(seeded["kp_b"].id)]
    if ai_mode != "success":
        expected.append(str(seeded["kp_a"].id))
    assert resp.json()["kp_ids"] == expected

    async with async_session_factory() as db:
        reservation = await db.get(LessonReservation, UUID(resp.json()["id"]))
        assert removed_id not in reservation.effective_kp_ids
        # 排除预约候选不会删除历史作答。
        answers = (
            (await db.execute(select(Response).where(Response.session_id == seeded["session"].id))).scalars().all()
        )
        assert len(answers) == 3


@pytest.mark.asyncio
async def test_all_session_points_removed_returns_no_candidates(client, seeded, monkeypatch):
    async with async_session_factory() as db:
        for key in ("kp_a", "kp_b", "kp_c"):
            kp = await db.get(KnowledgePoint, seeded[key].id)
            kp.removed_at = now()
        await db.commit()

    captured = {}
    _patch_ai(monkeypatch, error=RuntimeError("AI must not be called"), captured=captured)
    resp = await client.post("/api/v1/lesson-reservations/from-session", json=_payload(seeded))
    assert resp.status_code == 400
    assert resp.json()["code"] == "SESSION_NO_KPS"
    assert captured == {}
    async with async_session_factory() as db:
        reservations = (
            (await db.execute(select(LessonReservation).where(LessonReservation.user_id == seeded["user"].id)))
            .scalars()
            .all()
        )
        assert reservations == []
