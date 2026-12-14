"""学习模式 (learning_mode) / show_card_first / 计时重置 DB+API 测试。

覆盖: 迁移默认值 / PUT 全语义 / classify_card_first_band 四态 /
_show_card_first 短路+清欠整队 / reset-question-timer 全语义。
show_card_first 的 HTTP 交付点字段为 additive (旧客户端忽略), 交付路径由
服务级判定覆盖, 不跑真实出题 AI。
"""

import uuid
from datetime import timedelta

import pytest
import pytest_asyncio
from app.api.v1.sessions import _show_card_first
from app.core.clock import now as clock_now
from app.core.database import async_session_factory, engine
from app.core.security import get_password_hash
from app.main import app
from app.models.knowledge_point import KnowledgePoint
from app.models.outline import Outline
from app.models.question import Question
from app.models.response import Response
from app.models.review_schedule import ReviewSchedule
from app.models.session import Session
from app.models.user import User
from app.services import kp_scheduler
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

TEMP_PASSWORD = "tmp_pass_123"

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture(autouse=True)
async def _dispose_pool():
    yield
    await engine.dispose()


def _suffix() -> str:
    return uuid.uuid4().hex[:12]


@pytest_asyncio.fixture
async def env():
    """临时用户 + 两个目标 (A/B) 各 1 KP — 混合清欠队列逐题模式用。"""
    username = f"tmp_lm_{_suffix()}"
    async with async_session_factory() as db:
        user = User(username=username, password_hash=get_password_hash(TEMP_PASSWORD), nickname=username)
        db.add(user)
        await db.flush()
        ids = {}
        for tag in ("a", "b"):
            outline = Outline(
                id=uuid.uuid4(),
                user_id=user.id,
                domain=f"lm{tag}_{_suffix()}",
                depth_type="basic",
                chapters_json=[],
                status="active",
                is_locked=True,
            )
            db.add(outline)
            await db.flush()
            kp = KnowledgePoint(
                id=uuid.uuid4(),
                outline_id=outline.id,
                chapter_index=0,
                title=f"模式知识点{tag}_{_suffix()}",
                description="d",
                order_index=0,
                mastery_tag="unknown",
            )
            db.add(kp)
            await db.flush()
            ids[f"outline_{tag}"] = outline.id
            ids[f"kp_{tag}"] = kp.id
        ids["user_id"] = user.id
        ids["username"] = username
        await db.commit()
    yield ids
    from app.services.account_service import delete_account

    async with async_session_factory() as db:
        row = (await db.execute(select(User).where(User.id == ids["user_id"]))).scalar_one_or_none()
        if row is not None:
            await delete_account(db, row)
            await db.commit()


@pytest_asyncio.fixture
async def client(env):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        resp = await c.post("/api/v1/auth/login", json={"username": env["username"], "password": TEMP_PASSWORD})
        assert resp.status_code == 200, resp.text
        c.headers["Authorization"] = f"Bearer {resp.json()['access_token']}"
        yield c


@pytest_asyncio.fixture
async def other_client():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        resp = await c.post("/api/v1/auth/login", json={"username": "bob", "password": "123456"})
        assert resp.status_code == 200
        c.headers["Authorization"] = f"Bearer {resp.json()['access_token']}"
        yield c


async def _set_mode(outline_id, mode: str) -> None:
    from sqlalchemy import update

    async with async_session_factory() as db:
        await db.execute(update(Outline).where(Outline.id == outline_id).values(learning_mode=mode))
        await db.commit()


async def _answer_today(env, tag: str, verdict: str) -> None:
    """给 KP[tag] 记一笔今日作答 (question/session/response 最小行)。"""
    async with async_session_factory() as db:
        q = Question(
            id=uuid.uuid4(),
            outline_id=env[f"outline_{tag}"],
            kp_id=env[f"kp_{tag}"],
            content_json={"stem": "s", "options": [], "correct_answer": "A"},
            standard_answer="A",
        )
        db.add(q)
        await db.flush()
        sess = Session(
            id=uuid.uuid4(),
            plan_id=None,
            user_id=env["user_id"],
            started_at=clock_now(),
            status="completed",
            kp_queue=[str(env[f"kp_{tag}"])],
        )
        db.add(sess)
        await db.flush()
        db.add(
            Response(
                id=uuid.uuid4(),
                question_id=q.id,
                session_id=sess.id,
                user_answer="A",
                final_verdict=verdict,
                answered_at=clock_now(),
            )
        )
        await db.commit()


async def _add_schedule(env, tag: str) -> None:
    async with async_session_factory() as db:
        db.add(
            ReviewSchedule(
                id=uuid.uuid4(),
                outline_id=env[f"outline_{tag}"],
                kp_id=env[f"kp_{tag}"],
                user_id=env["user_id"],
                next_review_at=clock_now() + timedelta(days=3),
            )
        )
        await db.commit()


# --- PUT 端点 ---


async def test_default_mode_and_put_roundtrip(client, env):
    resp = await client.get(f"/api/v1/outlines/{env['outline_a']}")
    assert resp.json()["learning_mode"] == "question_first"  # 迁移默认

    resp = await client.put(f"/api/v1/outlines/{env['outline_a']}", json={"learning_mode": "knowledge_first"})
    assert resp.status_code == 200, resp.text
    assert resp.json()["learning_mode"] == "knowledge_first"

    resp = await client.get("/api/v1/outlines")
    modes = {o["id"]: o["learning_mode"] for o in resp.json()["outlines"]}
    assert modes[str(env["outline_a"])] == "knowledge_first"
    assert modes[str(env["outline_b"])] == "question_first"


async def test_put_validation_and_ownership(client, other_client, env):
    resp = await client.put(f"/api/v1/outlines/{env['outline_a']}", json={"learning_mode": "nope"})
    assert resp.status_code == 422
    resp = await other_client.put(f"/api/v1/outlines/{env['outline_a']}", json={"learning_mode": "knowledge_first"})
    assert resp.status_code == 403
    resp = await client.put(f"/api/v1/outlines/{uuid.uuid4()}", json={"learning_mode": "knowledge_first"})
    assert resp.status_code == 404


# --- classify_card_first_band ---


async def test_classify_band_four_states(env):
    async with async_session_factory() as db:
        # new: 无排期无作答
        assert await kp_scheduler.classify_card_first_band(db, env["user_id"], env["kp_a"], env["outline_a"]) == "new"
    await _add_schedule(env, "b")
    async with async_session_factory() as db:
        # 有排期 (未到点) 且今日无作答 → review 语义 → None
        assert await kp_scheduler.classify_card_first_band(db, env["user_id"], env["kp_b"], env["outline_b"]) is None
    await _answer_today(env, "a", "ai_incorrect")
    await _answer_today(env, "b", "ai_correct")
    async with async_session_factory() as db:
        # relearn: 今日最后一答为错
        assert (
            await kp_scheduler.classify_card_first_band(db, env["user_id"], env["kp_a"], env["outline_a"]) == "relearn"
        )
        # 今日答对 → None (filler 语义, 不卡面先行)
        assert await kp_scheduler.classify_card_first_band(db, env["user_id"], env["kp_b"], env["outline_b"]) is None


# --- _show_card_first ---


async def _session_row(env, *, review: bool) -> Session:
    async with async_session_factory() as db:
        sess = Session(
            id=uuid.uuid4(),
            plan_id=None,
            user_id=env["user_id"],
            started_at=clock_now(),
            status="in_progress",
            type="review" if review else "normal",
            kp_queue=[],
        )
        db.add(sess)
        await db.commit()
        await db.refresh(sess)
        return sess


async def test_show_card_first_short_circuits_and_review(env):
    daily = await _session_row(env, review=False)
    review = await _session_row(env, review=True)
    async with async_session_factory() as db:
        # 默认模式短路: 零额外查询语义 (直接 False)
        assert await _show_card_first(db, daily, env["kp_a"], env["outline_a"], "question_first") is False
        assert await _show_card_first(db, review, env["kp_a"], env["outline_a"], "question_first") is False
        # 清欠会话整队卡面先行
        assert await _show_card_first(db, review, env["kp_a"], env["outline_a"], "knowledge_first") is False
        # 日常会话: new 带卡面先行
        assert await _show_card_first(db, daily, env["kp_a"], env["outline_a"], "knowledge_first") is True
    await _answer_today(env, "b", "ai_correct")
    async with async_session_factory() as db:
        # 答对的 KP 不先行
        assert await _show_card_first(db, daily, env["kp_b"], env["outline_b"], "knowledge_first") is False


# --- reset-question-timer ---


async def test_reset_question_timer_semantics(client, other_client, env):
    # 无当前题 → 409
    sess = await _session_row(env, review=False)
    resp = await client.post(f"/api/v1/sessions/{sess.id}/reset-question-timer")
    assert resp.status_code == 409

    async with async_session_factory() as db:
        q = Question(
            id=uuid.uuid4(),
            outline_id=env["outline_a"],
            kp_id=env["kp_a"],
            content_json={"stem": "s", "options": [], "correct_answer": "A"},
            standard_answer="A",
        )
        db.add(q)
        await db.flush()
        from sqlalchemy import update

        await db.execute(update(Session).where(Session.id == sess.id).values(current_question_id=q.id))
        await db.commit()

    resp = await client.post(f"/api/v1/sessions/{sess.id}/reset-question-timer")
    assert resp.status_code == 200
    first = resp.json()["reset_at"]
    resp = await client.post(f"/api/v1/sessions/{sess.id}/reset-question-timer")
    assert resp.json()["reset_at"] >= first  # 幂等: 重复重置只前进

    resp = await other_client.post(f"/api/v1/sessions/{sess.id}/reset-question-timer")
    assert resp.status_code == 403

    async with async_session_factory() as db:
        from sqlalchemy import update as upd

        await db.execute(upd(Session).where(Session.id == sess.id).values(status="completed"))
        await db.commit()
    resp = await client.post(f"/api/v1/sessions/{sess.id}/reset-question-timer")
    assert resp.status_code == 409
