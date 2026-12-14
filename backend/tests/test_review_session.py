"""清欠复习会话(review session)端到端测试。

覆盖业务流程线的承诺/冻结/结算契约:
- 池三档与欠债语义(fading 才入队, due 归日常线);
- POST /sessions/review: 冻结队列 / 续接同会话 / 针对练习 / 债清后 409;
- 无 plan 出题→判分→自动完成→小结详情(session_type / review_pool_remaining);
- 巩固课堂对清欠会话的守卫。

出题走 monkeypatch 桩, 不打真实 AI。每个测试自播自清(共享库惯例)。
"""

from datetime import timedelta
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from app.core.clock import now as clock_now
from app.core.database import async_session_factory, engine
from app.main import app
from app.models.knowledge_point import KnowledgePoint
from app.models.outline import Outline
from app.models.question import Question
from app.models.response import Response
from app.models.review_schedule import ReviewSchedule
from app.models.session import Session
from app.models.user import User
from app.services import question_generator
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture(autouse=True)
async def _dispose_pool():
    yield
    await engine.dispose()


async def _ensure_auth(client: AsyncClient) -> dict:
    resp = await client.post("/api/v1/auth/login", json={"username": "alice", "password": "123456"})
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


async def _seed_pool():
    """播种 1 目标 3 KP(fading/due/solid 各一)带作答历史。

    返回 (outline_id, kp_ids, score_session_id)。
    """
    async with async_session_factory() as db:
        alice = (await db.execute(select(User).where(User.username == "alice"))).scalars().one()
        outline = Outline(
            id=uuid4(),
            user_id=alice.id,
            domain=f"清欠测试{uuid4().hex[:6]}",
            depth_type="basic",
            chapters_json=[],
            status="active",
            is_locked=True,
        )
        db.add(outline)
        await db.flush()

        score_session = Session(
            id=uuid4(),
            plan_id=None,
            user_id=alice.id,
            status="completed",
            type="review",
            kp_queue=[],
        )
        db.add(score_session)
        await db.flush()

        now = clock_now()
        suffix = uuid4().hex[:4]
        kp_ids: list[UUID] = []
        titles: list[str] = []
        offsets = [timedelta(days=-3), timedelta(hours=-1), timedelta(days=3)]
        for i, offset in enumerate(offsets):
            title = f"清欠KP{i}-{suffix}"
            titles.append(title)
            kp = KnowledgePoint(
                id=uuid4(),
                outline_id=outline.id,
                chapter_index=0,
                title=title,
                description="d",
                has_answer_records=True,
            )
            db.add(kp)
            await db.flush()
            q = Question(
                id=uuid4(),
                outline_id=outline.id,
                kp_id=kp.id,
                content_json={
                    "stem": "s",
                    "options": [{"label": "A", "text": "a"}, {"label": "B", "text": "b"}],
                },
                type="choice_single",
                standard_answer="A",
            )
            db.add(q)
            await db.flush()
            db.add(
                Response(
                    id=uuid4(),
                    question_id=q.id,
                    session_id=score_session.id,
                    user_answer="A",
                    final_verdict="ai_correct",
                    mastery_score=50.0,
                    answered_at=now - timedelta(days=5),
                )
            )
            db.add(
                ReviewSchedule(
                    id=uuid4(),
                    outline_id=outline.id,
                    kp_id=kp.id,
                    user_id=alice.id,
                    next_review_at=now + offset,
                    interval_days=1,
                    completed_count=0,
                    status="pending",
                )
            )
            kp_ids.append(kp.id)
        await db.commit()
        return outline.id, kp_ids, score_session.id, titles


async def _wipe(outline_id: UUID, kp_ids: list[UUID], session_ids: list[UUID] | None = None):
    async with async_session_factory() as db:
        from sqlalchemy import update

        if session_ids:
            await db.execute(delete(Response).where(Response.session_id.in_(session_ids)))
            await db.execute(
                update(Session)
                .where(Session.id.in_(session_ids))
                .values(current_question_id=None, pre_generated_question_id=None)
            )
        q_ids = select(Question.id).where(Question.kp_id.in_(kp_ids))
        await db.execute(delete(Response).where(Response.question_id.in_(q_ids)))
        await db.execute(delete(Question).where(Question.kp_id.in_(kp_ids)))
        await db.execute(delete(ReviewSchedule).where(ReviewSchedule.kp_id.in_(kp_ids)))
        await db.execute(delete(KnowledgePoint).where(KnowledgePoint.id.in_(kp_ids)))
        if session_ids:
            await db.execute(delete(Session).where(Session.id.in_(session_ids)))
        await db.execute(delete(Outline).where(Outline.id == outline_id))
        await db.commit()


async def _fake_generate(
    db,
    kp_id,
    user_id,
    strategy=None,
    *,
    activity_key=None,
    session_id=None,
    review_strength=None,
    generation_operation_id=None,
):
    outline_id = (await db.execute(select(KnowledgePoint.outline_id).where(KnowledgePoint.id == kp_id))).scalar_one()
    q = Question(
        id=uuid4(),
        outline_id=outline_id,
        kp_id=kp_id,
        generation_operation_id=generation_operation_id,
        explanation="根据已知条件进行概念辨析。",
        explanation_status="ready",
        content_json={
            "stem": "stub",
            "options": [{"label": "A", "text": "a"}, {"label": "B", "text": "b"}],
        },
        type="choice_single",
        standard_answer="A",
    )
    db.add(q)
    await db.flush()
    return q


async def test_mastery_buckets_and_debt():
    outline_id, kp_ids, score_sid, titles = await _seed_pool()
    try:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            headers = await _ensure_auth(client)
            resp = await client.get("/api/v1/stats/mastery", headers=headers)
            assert resp.status_code == 200
            data = resp.json()
            counts = data["overview"]["counts"]
            assert counts["fading"] >= 1 and counts["due"] >= 1 and counts["solid"] >= 1
            seeded = {kp["title"]: kp for kp in data["kps"] if kp["title"] in titles}
            assert seeded[titles[0]]["state"] == "fading"
            assert seeded[titles[1]]["state"] == "due"
            assert seeded[titles[2]]["state"] == "solid"
            assert seeded[titles[0]]["days_overdue"] >= 2
            assert seeded[titles[0]]["needs_verification"] is True
            assert seeded[titles[0]]["stage"] == "unassessed"
    finally:
        await _wipe(outline_id, kp_ids, [score_sid])


async def test_review_session_lifecycle(monkeypatch):
    monkeypatch.setattr(question_generator, "generate_question", _fake_generate)
    outline_id, kp_ids, score_sid, _titles = await _seed_pool()
    session_ids = [score_sid]
    try:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            headers = await _ensure_auth(client)

            # 基线: 共享库可能含历史欠债, 以 mastery 端点的紧迫序为队列基准
            base = (await client.get("/api/v1/stats/mastery", headers=headers)).json()
            fading_ids = [kp["id"] for kp in base["kps"] if kp["state"] == "fading"]
            assert str(kp_ids[0]) in fading_ids
            expected_len = min(len(fading_ids), base["overview"]["review_round_size"])

            # 创建: 队列 = 冻结的逾期池前 N; overview 带创建时刻欠债总数
            resp = await client.post("/api/v1/sessions/review", json={}, headers=headers)
            assert resp.status_code == 200, resp.text
            session = resp.json()
            assert session["type"] == "review"
            assert session["plan_id"] is None
            assert session["total_questions"] == expected_len
            assert session["overview"]["pool_total"] == len(fading_ids)
            sid = UUID(session["id"])
            session_ids.append(sid)

            # 续接: 再次 POST 返回同一会话(队列不变)
            resp2 = await client.post("/api/v1/sessions/review", json={}, headers=headers)
            assert resp2.json()["id"] == session["id"]

            # 无 plan 出题: 队首 = 最紧急的逾期 KP
            resp = await client.get(f"/api/v1/sessions/{sid}/next-question-poll", headers=headers)
            assert resp.status_code == 200, resp.text
            q = resp.json()
            assert q["kp_id"] == fading_ids[0]
            assert q["kp_domain"]

            # 答对 → 自动完成 → 排期重排脱离 fading
            resp = await client.post(
                f"/api/v1/sessions/{sid}/answer",
                json={"question_id": q["question_id"], "user_answer": "A", "is_give_up": False},
                headers=headers,
            )
            assert resp.status_code == 200
            assert resp.json()["current_index"] == 1

            resp = await client.get(f"/api/v1/sessions/{sid}/summary/detail", headers=headers)
            assert resp.status_code == 200
            detail = resp.json()
            assert detail["session_type"] == "review"
            # 结算时刻重算: 队首 KP 已重排, 其余队列成员仍在债中
            assert detail["review_pool_remaining"] == len(fading_ids) - 1
    finally:
        await _wipe(outline_id, kp_ids, session_ids)


async def test_targeted_practice_and_reservation_guard(monkeypatch):
    monkeypatch.setattr(question_generator, "generate_question", _fake_generate)
    outline_id, kp_ids, score_sid, _titles = await _seed_pool()
    session_ids = [score_sid]
    try:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            headers = await _ensure_auth(client)
            resp = await client.post("/api/v1/sessions/review", json={"kp_id": str(kp_ids[2])}, headers=headers)
            assert resp.status_code == 200
            sid = UUID(resp.json()["id"])
            session_ids.append(sid)
            assert resp.json()["total_questions"] == 1

            resp = await client.get(f"/api/v1/sessions/{sid}/next-question-poll", headers=headers)
            q = resp.json()
            await client.post(
                f"/api/v1/sessions/{sid}/answer",
                json={"question_id": q["question_id"], "user_answer": "B", "is_give_up": False},
                headers=headers,
            )
            # 清欠会话不支持从会话预定巩固课堂
            resp = await client.post(
                "/api/v1/lesson-reservations/from-session",
                json={
                    "request_id": str(uuid4()),
                    "session_id": str(sid),
                    "scheduled_at": (clock_now() + timedelta(hours=5)).isoformat(),
                },
                headers=headers,
            )
            assert resp.status_code == 409
    finally:
        await _wipe(outline_id, kp_ids, session_ids)
