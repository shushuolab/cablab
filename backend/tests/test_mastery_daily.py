"""每日预测与冻结队列、实际作答及补充练习切换的 API 回归。"""

import asyncio
from datetime import timedelta
from unittest.mock import AsyncMock
from uuid import UUID

import pytest
import pytest_asyncio
from app.core.clock import now, today
from app.core.database import async_session_factory
from app.models.knowledge_point import KnowledgePoint
from app.models.learning import KpMemoryState
from app.models.outline import Outline
from app.models.plan import Plan
from app.models.session import Session
from app.services import grading, learning
from app.services.plan_service import get_daily_queue
from app.services.session_service import create_session
from sqlalchemy import select

from tests.clock_fixture import set_test_time
from tests.test_learning_evidence_api import env as learning_env
from tests.test_learning_evidence_api import prepare, submit

env = learning_env
pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture(autouse=True)
async def fixed_day():
    set_test_time(now().replace(hour=4, minute=0, second=0, microsecond=0))
    yield
    set_test_time(None)


async def add_plan(ids, queue=None):
    async with async_session_factory() as db:
        plan = Plan(user_id=ids["user"], outline_id=ids["outline"], daily_minutes=10, total_questions=6)
        db.add(plan)
        if queue is not None:
            plan.daily_schedule = {
                "date": today().isoformat(),
                "queue": queue,
                "new_kp_ids": [],
                "pace": 90,
                "answered_before": 0,
                "flexible_from": 0,
            }
        await db.commit()
        return plan.id


async def seed_previous_learning(ids, client, monkeypatch):
    yesterday = now() - timedelta(days=1)
    monkeypatch.setattr(grading, "clock_now", lambda: yesterday)
    monkeypatch.setattr(learning, "now", lambda: yesterday)
    sid, qid = await prepare(ids)
    assert (await submit(client, sid, qid)).status_code == 200
    async with async_session_factory() as db:
        session = await db.get(Session, UUID(sid))
        session.status = "completed"
        await db.commit()
    monkeypatch.setattr(grading, "clock_now", now)
    monkeypatch.setattr(learning, "now", now)


async def test_mastery_first_home_and_concurrent_start_share_frozen_queue(env):
    ids, client = env
    plan_id = await add_plan(ids)
    first = await client.get("/api/v1/stats/mastery")
    assert first.status_code == 200, first.text
    data = first.json()
    assert data["daily_learning"]["status"] == "not_started"
    assert data["goals"][0]["forecast"]["source"] == "daily"
    assert data["goals"][0]["forecast"]["kind"] == "coverage"
    async with async_session_factory() as db:
        plan = await db.get(Plan, plan_id)
        frozen = dict(plan.daily_schedule)
        assert frozen["queue"]
        # 预测只冻结安排, 不写虚构答题和记忆证据。
        assert not list((await db.execute(select(KpMemoryState).where(KpMemoryState.user_id == ids["user"]))).scalars())

    async def load(start=False):
        async with async_session_factory() as db:
            if start:
                session = await create_session(db, ids["user"], plan_id)
                queue = session.kp_queue
            else:
                result = await get_daily_queue(db, plan_id, ids["user"])
                queue = [q["kp_id"] for q in result["queue"]]
            await db.commit()
            return queue

    a, b, response = await asyncio.gather(load(), load(True), client.get("/api/v1/stats/mastery"))
    assert response.status_code == 200, response.text
    assert a == b == frozen["queue"]
    again = (await client.get("/api/v1/stats/mastery")).json()
    assert again["daily_learning"]["status"] == "in_progress"
    assert again["daily_learning"]["remaining_questions"] == len(a)
    # 新的一天重新生成每日安排。
    set_test_time(now() + timedelta(days=1))
    tomorrow = (await client.get("/api/v1/stats/mastery")).json()
    assert tomorrow["daily_learning"]["status"] == "not_started"
    async with async_session_factory() as db:
        assert (await db.get(Plan, plan_id)).daily_schedule["date"] != frozen["date"]


@pytest.mark.parametrize("assisted,answer", [(False, "A"), (True, "A"), (False, "B"), (False, "")])
async def test_daily_prediction_matches_answer_and_completion_restores_supplement(env, monkeypatch, assisted, answer):
    ids, client = env
    await seed_previous_learning(ids, client, monkeypatch)
    plan_id = await add_plan(ids, [str(ids["kp"])])
    async with async_session_factory() as db:
        other = Outline(user_id=ids["user"], domain="未完成目标", status="active")
        db.add(other)
        await db.flush()
        kp = KnowledgePoint(outline_id=other.id, title="待学知识", chapter_index=0, order_index=0)
        db.add(kp)
        await db.flush()
        other_ids = {**ids, "outline": other.id, "kp": kp.id}
        await db.commit()
    await add_plan(other_ids, [str(other_ids["kp"])])
    before = (await client.get("/api/v1/stats/mastery")).json()
    assert before["goals"][0]["forecast"]["kind"] == "improve"
    assert before["goals"][0]["forecast"]["strength"] == 100
    sid, qid = await prepare(ids)
    async with async_session_factory() as db:
        session = await db.get(Session, UUID(sid))
        session.plan_id = plan_id
        session.type = "normal"
        session.started_at = now()
        await db.commit()
    if assisted:
        observed = await client.post(
            f"/api/v1/sessions/{sid}/question-observation", json={"question_id": qid, "assisted": True}
        )
        assert observed.status_code == 200
        pending = (await client.get("/api/v1/stats/mastery")).json()
        assert pending["goals"][0]["forecast"]["kind"] == "coverage"
    if answer:
        result = await submit(client, sid, qid, assisted=assisted, answer=answer)
    else:
        result = await client.post(f"/api/v1/sessions/{sid}/answer", json={"question_id": qid, "is_give_up": True})
    assert result.status_code == 200, result.text
    after = (await client.get("/api/v1/stats/mastery")).json()
    assert after["daily_learning"] == {"status": "in_progress", "remaining_questions": 1}
    assert after["goals"][0]["daily_status"] == "completed"
    assert after["goals"][1]["forecast"]["source"] == "daily"
    assert after["goals"][1]["daily_remaining"] == 1
    assert after["goals"][0]["forecast"]["source"] == "supplement"
    assert after["goals"][0]["strength"] == (100 if not assisted and answer == "A" else 0)


async def test_goals_switch_independently_and_keep_partial_progress(env, monkeypatch):
    ids, client = env
    await seed_previous_learning(ids, client, monkeypatch)
    async with async_session_factory() as db:
        other = Outline(user_id=ids["user"], domain="第二目标", status="active")
        db.add(other)
        await db.flush()
        kp = KnowledgePoint(outline_id=other.id, title="新知识", chapter_index=0, order_index=0)
        db.add(kp)
        await db.flush()
        other_ids = {**ids, "outline": other.id, "kp": kp.id}
        await db.commit()
    # 第一个目标没有剩余任务时独立恢复补充练习, 不受第二个目标影响。
    await add_plan(ids, [])
    await add_plan(other_ids, [str(other_ids["kp"])] * 2)
    data = (await client.get("/api/v1/stats/mastery")).json()
    by_title = {g["title"]: g for g in data["goals"]}
    assert by_title["事务隔离"]["forecast"]["kind"] == "improve"
    assert by_title["事务隔离"]["forecast"]["source"] == "supplement"
    assert by_title["事务隔离"]["daily_status"] == "completed"
    assert by_title["第二目标"]["daily_status"] == "not_started"
    assert next(k for k in data["kps"] if k["id"] == str(ids["kp"]))["forecast"]["source"] == "supplement"
    assert by_title["第二目标"]["daily_remaining"] == 2
    # 修改会话消费一个槽位, 剩余预测不应继续计算已答的题目。
    async with async_session_factory() as db:
        plan = (await db.execute(select(Plan).where(Plan.outline_id == other_ids["outline"]))).scalar_one()
        session = await create_session(db, ids["user"], plan.id)
        session.current_index = 1
        await db.commit()
    partial = (await client.get("/api/v1/stats/mastery")).json()
    assert partial["daily_learning"] == {"status": "in_progress", "remaining_questions": 1}
    assert next(g for g in partial["goals"] if g["title"] == "第二目标")["forecast"]["questions"] == 1
    first = next(g for g in partial["goals"] if g["title"] == "事务隔离")
    assert first == by_title["事务隔离"]
    assert next(g for g in partial["goals"] if g["title"] == "第二目标")["daily_status"] == "in_progress"
    # 另一目标未完成时, 仍可直接开始已完成目标的补充练习。
    review = await client.post("/api/v1/sessions/review", json={"outline_id": str(ids["outline"])})
    assert review.status_code == 200, review.text


async def test_generated_and_prepared_questions_keep_their_assessment_targets(env, monkeypatch):
    from app.models.question import Question

    ids, client = env
    async with async_session_factory() as db:
        kp = await db.get(KnowledgePoint, ids["kp"])
        kp.question_context = {"core_concepts": ["脏读", "幻读"]}
        spec = await learning.ensure_spec(db, kp, "basic")
        ids["version"] = spec.version
        await db.commit()
    await seed_previous_learning(ids, client, monkeypatch)
    # 昨日练习只接触 0; 为第二个考点也建立昨日接触基线。
    async with async_session_factory() as db:
        kp, row = await learning.locked_state(db, ids["user"], ids["kp"])
        data, _ = learning.transition(learning.state_dict(row), {"kind": "exposure"}, now() - timedelta(days=1))
        learning.apply_state(row, data)
        await db.commit()
    plan_id = await add_plan(ids, [str(ids["kp"])] * 2)
    sid, qid = await prepare(ids, "0")
    async with async_session_factory() as db:
        session = await db.get(Session, UUID(sid))
        original = await db.get(Question, UUID(qid))
        prepared = Question(
            outline_id=ids["outline"],
            kp_id=ids["kp"],
            type="choice_single",
            content_json={"stem": "另一变式"},
            standard_answer="A",
            assessment=dict(original.assessment),
        )
        db.add(prepared)
        await db.flush()
        session.plan_id = plan_id
        session.type = "normal"
        session.kp_queue = [str(ids["kp"])] * 2
        session.started_at = now()
        session.pre_generation_status = "completed"
        session.pre_generation_target_kp_id = ids["kp"]
        session.pre_generated_question_id = prepared.id
        await db.commit()
    monkeypatch.setattr("app.services.question_generator.needs_variant_refresh", AsyncMock(return_value=False))
    data = (await client.get("/api/v1/stats/mastery")).json()
    assert data["goals"][0]["forecast"]["strength"] == 50
    # 题目规格过期时两题均为练习, 不能承诺验证当前考点。
    async with async_session_factory() as db:
        for q in (original.id, prepared.id):
            question = await db.get(Question, q)
            question.assessment = {**question.assessment, "spec_version": "old-spec"}
        await db.commit()
    stale = (await client.get("/api/v1/stats/mastery")).json()
    assert stale["goals"][0]["forecast"]["kind"] == "coverage"
