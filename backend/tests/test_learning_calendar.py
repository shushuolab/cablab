"""自然日规则通过测试时钟、数据库和 API 的集成验证。"""

from datetime import UTC, datetime, timedelta

import pytest
from app.core.clock import now, today_start_utc
from app.core.database import async_session_factory
from app.models.knowledge_point import KnowledgePoint
from app.models.learning import KpLearningEvent, KpMemoryState
from app.models.plan import Plan
from app.models.question import Question
from app.models.review_schedule import ReviewSchedule
from app.services.kp_scheduler import rank_daily_candidates
from sqlalchemy import select

from tests.clock_fixture import set_test_time
from tests.test_learning_evidence_api import env as learning_env
from tests.test_learning_evidence_api import prepare, submit

env = learning_env
pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize("minutes", [5, 22 * 60])
async def test_clock_first_verification_retention_and_decay(env, minutes):
    ids, client = env
    start = datetime(2026, 1, 1, 15, 58, tzinfo=UTC) if minutes == 5 else datetime(2026, 1, 1, 3, tzinfo=UTC)
    set_test_time(start)
    sid, qid = await prepare(ids)
    async with async_session_factory() as db:
        question = await db.get(Question, qid)
        question.assessment = {**question.assessment, "purpose": "training"}
        await db.commit()
    assert (await submit(client, sid, qid)).json()["learning_result"]["kind"] == "practice"

    at = start + timedelta(minutes=minutes)
    set_test_time(at)
    sid, qid = await prepare(ids)
    response = await submit(client, sid, qid)
    assert response.status_code == 200, response.text
    result = response.json()["learning_result"]
    assert result["eligible_retest"]
    assert result["gap_seconds"] == minutes * 60
    assert result["predicted_before"] is None
    dashboard = (await client.get("/api/v1/stats/mastery")).json()
    assert datetime.fromisoformat(dashboard["overview"]["updated_at"]) == at
    assert dashboard["overview"]["assessment_available"]
    assert dashboard["retention"]["current"] == 100
    strength = dashboard["overview"]["overall_strength"]

    set_test_time(at + timedelta(days=7))
    future = (await client.get("/api/v1/stats/mastery")).json()
    assert future["overview"]["overall_strength"] < strength
    assert future["kps"][0]["curve"][0]["value"] == future["kps"][0]["strength"]
    assert future["kps"][0]["state"] == "fading"
    sid, qid = await prepare(ids)
    response = await submit(client, sid, qid)
    assert response.status_code == 200, response.text
    async with async_session_factory() as db:
        state = (await db.execute(select(KpMemoryState).where(KpMemoryState.user_id == ids["user"]))).scalar_one()
        revision = state.revision
    # 读取过去不重写当前模型; 回拨后尝试写入必须明确拒绝。
    set_test_time(start)
    assert (await client.get("/api/v1/stats/mastery")).status_code == 200
    sid, qid = await prepare(ids)
    response = await submit(client, sid, qid)
    assert response.status_code == 409, response.text
    assert "学习时间早于已有记录" in response.text
    async with async_session_factory() as db:
        state = (await db.execute(select(KpMemoryState).where(KpMemoryState.user_id == ids["user"]))).scalar_one()
        assert state.revision == revision
    set_test_time(None)
    assert now() > at


async def test_tomorrow_midnight_is_not_due_today(env):
    ids, _ = env
    set_test_time(datetime(2026, 1, 2, 1, tzinfo=UTC))
    async with async_session_factory() as db:
        plan = Plan(
            user_id=ids["user"],
            outline_id=ids["outline"],
            daily_minutes=30,
            total_questions=10,
            question_strategy={},
            status="active",
        )
        db.add(plan)
        for index, due in enumerate((today_start_utc(), today_start_utc() + timedelta(days=1))):
            kp = KnowledgePoint(
                outline_id=ids["outline"],
                chapter_index=0,
                title=f"日期边界{index}",
                description="日期",
                order_index=index + 1,
                has_answer_records=True,
            )
            db.add(kp)
            await db.flush()
            db.add(
                ReviewSchedule(
                    user_id=ids["user"],
                    outline_id=ids["outline"],
                    kp_id=kp.id,
                    next_review_at=due,
                    interval_days=1,
                    completed_count=0,
                    status="pending",
                )
            )
            if index == 0:
                today_kp = kp.id
            else:
                tomorrow_kp = kp.id
        await db.flush()
        bands = await rank_daily_candidates(db, plan)
        assert today_kp in [candidate.kp_id for candidate in bands.urgent]
        assert tomorrow_kp not in [candidate.kp_id for candidate in bands.urgent]


async def test_old_policy_events_do_not_enter_current_statistics(env):
    ids, client = env
    start = datetime(2026, 1, 1, 3, tzinfo=UTC)
    for day in (0, 1):
        set_test_time(start + timedelta(days=day))
        sid, qid = await prepare(ids)
        assert (await submit(client, sid, qid)).status_code == 200
    async with async_session_factory() as db:
        events = (await db.execute(select(KpLearningEvent).where(KpLearningEvent.user_id == ids["user"]))).scalars()
        for event in events:
            event.payload = {**event.payload, "result": {**event.payload["result"], "algorithm_version": "old-policy"}}
        await db.commit()
    dashboard = (await client.get("/api/v1/stats/mastery")).json()
    assert dashboard["retention"]["current"] is None


async def test_giveup_uses_yesterday_and_today_answers_are_excluded(env):
    from app.models.response import Response
    from app.services.kp_scheduler import _giveup_kp_times

    ids, _ = env
    set_test_time(datetime(2026, 1, 2, 13, tzinfo=UTC))  # 北京时间 21:00
    sid, qid = await prepare(ids)
    async with async_session_factory() as db:
        plan = Plan(
            user_id=ids["user"],
            outline_id=ids["outline"],
            daily_minutes=30,
            total_questions=10,
            question_strategy={},
            status="active",
        )
        db.add(plan)
        # 昨天 01:00 距现在 44 小时, 仍属于昨天自然日。
        db.add(
            Response(
                question_id=qid,
                session_id=sid,
                user_answer="",
                final_verdict="ai_incorrect",
                is_give_up=True,
                answered_at=today_start_utc() - timedelta(hours=23),
            )
        )
        await db.flush()
        yesterday = await _giveup_kp_times(db, plan, ids["outline"], today_start_utc() - timedelta(days=1))
        assert ids["kp"] in yesterday
        bands = await rank_daily_candidates(db, plan)
        assert ids["kp"] in [candidate.kp_id for candidate in bands.urgent if candidate.kind == "giveup"]
        db.add(
            Response(
                question_id=qid,
                session_id=sid,
                user_answer="A",
                final_verdict="ai_correct",
                is_give_up=False,
                answered_at=now(),
            )
        )
        await db.flush()
        bands = await rank_daily_candidates(db, plan)
        all_candidates = [*bands.urgent, *bands.relearn, *bands.new, *bands.review, *bands.filler]
        assert ids["kp"] not in [candidate.kp_id for candidate in all_candidates]


async def test_login_and_refresh_survive_clock_changes(env):
    ids, client = env
    from app.models.user import User

    async with async_session_factory() as db:
        username = (await db.get(User, ids["user"])).username
    set_test_time(datetime(2020, 1, 1, tzinfo=UTC))
    login = await client.post("/api/v1/auth/login", json={"username": username, "password": "test_pass_123"})
    assert login.status_code == 200, login.text
    tokens = login.json()
    client.headers["Authorization"] = "Bearer " + tokens["access_token"]
    assert (await client.get("/api/v1/auth/me")).status_code == 200
    set_test_time(datetime(2040, 1, 1, tzinfo=UTC))
    refreshed = await client.post("/api/v1/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
    assert refreshed.status_code == 200, refreshed.text
    client.headers["Authorization"] = "Bearer " + refreshed.json()["access_token"]
    assert (await client.get("/api/v1/auth/me")).status_code == 200
    set_test_time(None)
    assert (await client.get("/api/v1/auth/me")).status_code == 200
