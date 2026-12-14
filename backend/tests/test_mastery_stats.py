"""掌握统计只消费独立测验事件, 不把历史分数或辅助练习当作验证。"""

from datetime import UTC, timedelta

import pytest
from app.core.clock import local_now, now
from app.core.database import async_session_factory
from app.models.knowledge_point import KnowledgePoint
from app.models.learning import KpMemoryState
from app.services import grading, learning, mastery_stats, review_pool
from sqlalchemy import select

from tests.test_learning_evidence_api import env as learning_env
from tests.test_learning_evidence_api import prepare, submit

env = learning_env

pytestmark = pytest.mark.asyncio


async def test_retention_delta_uses_same_kps_and_historical_states(env, monkeypatch):
    ids, client = env
    start = now() - timedelta(days=18)
    for day, answer in ((0, "A"), (7, "A"), (16, "B")):
        at = start + timedelta(days=day)
        monkeypatch.setattr(grading, "clock_now", lambda at=at: at)
        monkeypatch.setattr(learning, "now", lambda at=at: at)
        sid, qid = await prepare(ids)
        result = await submit(client, sid, qid, answer=answer)
        assert result.status_code == 200, result.text
    response = await client.get("/api/v1/stats/mastery")
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["overview"]["overall_strength"] == 0
    assert data["overview"]["delta_week_pp"] < 0
    assert data["kps"][0]["stage"] == "relearning"
    assert data["retention"]["points"][-1]["value"] == 0
    assert data["retention"]["points"][0]["value"] == 100


async def test_assisted_and_same_day_answers_do_not_inflate_retention(env, monkeypatch):
    ids, client = env
    local_noon = local_now().replace(hour=12, minute=0, second=0, microsecond=0)
    start = local_noon.astimezone(UTC) - timedelta(days=18)
    for day, assisted in ((0, False), (1, True), (8, False), (16, False), (16.1, False)):
        at = start + timedelta(days=day)
        monkeypatch.setattr(grading, "clock_now", lambda at=at: at)
        monkeypatch.setattr(learning, "now", lambda at=at: at)
        sid, qid = await prepare(ids)
        result = await submit(client, sid, qid, assisted=assisted)
        assert result.status_code == 200, result.text
    data = (await client.get("/api/v1/stats/mastery")).json()
    assert data["retention"]["current"] == 100
    assert data["kps"][0]["evidence_days"] == 2


async def test_time_alone_reduces_the_same_score_on_home_detail_and_curve(env, monkeypatch):
    ids, client = env
    start = now() - timedelta(days=20)
    for day in (0, 7):
        at = start + timedelta(days=day)
        monkeypatch.setattr(grading, "clock_now", lambda at=at: at)
        monkeypatch.setattr(learning, "now", lambda at=at: at)
        sid, qid = await prepare(ids)
        response = await submit(client, sid, qid)
        assert response.status_code == 200, response.text

    strengths = []
    for day in (8, 18):
        at = start + timedelta(days=day)
        monkeypatch.setattr(review_pool, "now", lambda at=at: at)
        monkeypatch.setattr(mastery_stats, "now", lambda at=at: at)
        response = await client.get("/api/v1/stats/mastery")
        assert response.status_code == 200, response.text
        data = response.json()
        kp = data["kps"][0]
        strength = data["overview"]["overall_strength"]
        assert kp["assessment_available"]
        assert strength == kp["strength"] == kp["curve"][0]["value"]
        home = await client.get("/api/v1/stats/dashboard")
        assert home.status_code == 200, home.text
        assert home.json()["overall_mastery"] == strength
        strengths.append(strength)
    assert 0 < strengths[1] < strengths[0] < 100


async def test_partial_coverage_and_failure_are_isolated_to_one_target(env, monkeypatch):
    ids, client = env
    async with async_session_factory() as db:
        kp = await db.get(KnowledgePoint, ids["kp"])
        kp.question_context = {"core_concepts": ["脏读", "不可重复读", "幻读"]}
        spec = await learning.ensure_spec(db, kp, "basic")
        ids["version"] = spec.version
        await db.commit()
    start = now() - timedelta(days=8)
    for day, target, answer in ((0, "0", "A"), (0, "1", "A"), (2, "0", "A"), (2, "1", "A"), (4, "1", "B")):
        at = start + timedelta(days=day)
        monkeypatch.setattr(grading, "clock_now", lambda at=at: at)
        monkeypatch.setattr(learning, "now", lambda at=at: at)
        sid, qid = await prepare(ids, target)
        result = await submit(client, sid, qid, answer=answer)
        assert result.status_code == 200, result.text
    data = (await client.get("/api/v1/stats/mastery")).json()
    kp = data["kps"][0]
    assert 0 < kp["strength"] <= 33.4
    assert [t["verified"] for t in kp["target_details"]] == [True, False, False]
    assert kp["stage"] == "relearning"
    assert len(kp["recent_attempts"]) == 5


async def test_stale_question_cannot_replace_current_target_coverage(env):
    ids, client = env
    sid, qid = await prepare(ids, "4")
    async with async_session_factory() as db:
        kp = await db.get(KnowledgePoint, ids["kp"])
        kp.question_context = {"core_concepts": ["脏读", "幻读"]}
        await db.commit()
    result = await submit(client, sid, qid)
    assert result.status_code == 200, result.text
    assert result.json()["learning_result"]["kind"] == "practice"
    async with async_session_factory() as db:
        state = (await db.execute(select(KpMemoryState).where(KpMemoryState.kp_id == ids["kp"]))).scalar_one()
        assert state.evidence["required_targets"] == ["0", "1"]
        assert state.card == {}


async def test_changed_spec_is_not_compared_against_old_weekly_evidence(env, monkeypatch):
    ids, client = env
    start = now() - timedelta(days=20)
    for day in (0, 7):
        at = start + timedelta(days=day)
        monkeypatch.setattr(grading, "clock_now", lambda at=at: at)
        monkeypatch.setattr(learning, "now", lambda at=at: at)
        sid, qid = await prepare(ids)
        assert (await submit(client, sid, qid)).status_code == 200
    async with async_session_factory() as db:
        kp = await db.get(KnowledgePoint, ids["kp"])
        kp.description = "知识点范围已改变"
        await db.commit()
    data = (await client.get("/api/v1/stats/mastery")).json()
    assert not data["overview"]["assessment_available"]
    assert data["overview"]["delta_week_pp"] is None
    assert data["kps"][0]["curve"] == []


async def test_goal_prediction_matches_answer_and_dashboard_is_read_only(env, monkeypatch):
    from app.models.session import Session
    from sqlalchemy import text

    ids, client = env
    start = now() - timedelta(days=2)
    monkeypatch.setattr(grading, "clock_now", lambda: start)
    sid, qid = await prepare(ids)
    assert (await submit(client, sid, qid)).status_code == 200
    async with async_session_factory() as db:
        previous = await db.get(Session, sid)
        previous.status = "completed"
        before = (await db.execute(select(KpMemoryState).where(KpMemoryState.kp_id == ids["kp"]))).scalar_one()
        revision = before.revision
        await db.commit()
    at = now()
    monkeypatch.setattr(grading, "clock_now", lambda: at)
    monkeypatch.setattr(mastery_stats, "now", lambda: at)
    # 服务可在数据库只读事务里运行，绝不写预测事件。
    async with async_session_factory() as db:
        await db.execute(text("SET TRANSACTION READ ONLY"))
        data = await mastery_stats.get_mastery_dashboard(db, ids["user"])
        goal = data.goals[0]
        assert goal.forecast.kind == "improve"
        assert goal.forecast.questions == 1
        assert goal.forecast.strength == 100
        after = (await db.execute(select(KpMemoryState).where(KpMemoryState.kp_id == ids["kp"]))).scalar_one()
        assert after.revision == revision
    sid, qid = await prepare(ids)
    assert (await submit(client, sid, qid)).status_code == 200
    result = (await client.get("/api/v1/stats/mastery")).json()
    assert result["goals"][0]["strength"] == goal.forecast.strength


async def test_goals_include_unstarted_and_paused_without_archived_or_foreign(env):
    from app.models.outline import Outline

    ids, client = env
    async with async_session_factory() as db:
        for title, status in (("尚未开始", "active"), ("暂停目标", "paused"), ("归档目标", "archived")):
            db.add(Outline(user_id=ids["user"], domain=title, status=status))
        await db.commit()
    data = (await client.get("/api/v1/stats/mastery")).json()
    assert {g["title"] for g in data["goals"]} == {"事务隔离", "尚未开始", "暂停目标"}
    assert all(g["practiced_kps"] == 0 and not g["assessment_available"] for g in data["goals"])
    assert all(g["forecast"]["kind"] == "unstarted" for g in data["goals"])


async def test_scoped_review_is_isolated_and_concurrent_start_resumes(env):
    import asyncio
    from uuid import UUID, uuid4

    from app.models.outline import Outline
    from app.models.session import Session

    ids, client = env
    sid, qid = await prepare(ids)
    assert (await submit(client, sid, qid)).status_code == 200
    async with async_session_factory() as db:
        previous = await db.get(Session, sid)
        previous.status = "completed"
        other = Outline(user_id=ids["user"], domain="其他目标", status="active")
        db.add(other)
        await db.flush()
        other_id = str(other.id)
        await db.commit()
    # 今天刚测完、还未验证的知识点也可进行目标练习，不混入其他目标。
    a, b = await asyncio.gather(
        *[client.post("/api/v1/sessions/review", json={"outline_id": str(ids["outline"])}) for _ in range(2)]
    )
    assert a.status_code == b.status_code == 200
    assert a.json()["id"] == b.json()["id"]
    async with async_session_factory() as db:
        session = await db.get(Session, UUID(a.json()["id"]))
        assert session.kp_queue == [str(ids["kp"])]
        assert session.plan_id is None
    empty = await client.post("/api/v1/sessions/review", json={"outline_id": other_id})
    assert empty.status_code == 409
    unknown = await client.post("/api/v1/sessions/review", json={"outline_id": str(uuid4())})
    assert unknown.status_code == 409
    both = await client.post(
        "/api/v1/sessions/review", json={"outline_id": str(ids["outline"]), "kp_id": str(ids["kp"])}
    )
    assert both.status_code == 409
    dashboard = (await client.get("/api/v1/stats/mastery")).json()
    goals = {goal["outline_id"]: goal for goal in dashboard["goals"]}
    active = goals[str(ids["outline"])]
    assert active["review_session_id"] == a.json()["id"]
    assert active["forecast"]["kind"] == "resume"
    assert goals[other_id]["review_session_id"] is None
    async with async_session_factory() as db:
        outline = await db.get(Outline, ids["outline"])
        outline.status = "paused"
        await db.commit()
    paused = await client.post("/api/v1/sessions/review", json={"outline_id": str(ids["outline"])})
    assert paused.status_code == 409


async def test_weekly_mastery_uses_learning_events_without_duplicate_or_cross_user_progress(env):
    from uuid import uuid4

    from app.models.learning import KpLearningEvent
    from app.schemas.mastery import RetentionTrendResponse

    ids, _ = env
    at = now().replace(hour=12, minute=0, second=0, microsecond=0)
    async with async_session_factory() as db:
        past = KnowledgePoint(outline_id=ids["outline"], title="上周掌握", chapter_index=1, order_index=0)
        future = KnowledgePoint(outline_id=ids["outline"], title="未来记录", chapter_index=1, order_index=1)
        db.add_all([past, future])
        await db.flush()
        for key, kp_id, occurred_at, before in (
            ("first", ids["kp"], at - timedelta(hours=1), "verified"),
            ("repeat", ids["kp"], at - timedelta(minutes=30), "stable"),
            ("relearned", ids["kp"], at - timedelta(minutes=10), "learning"),
            ("past", past.id, at - timedelta(days=8), "learning"),
            ("future", future.id, at + timedelta(days=1), "learning"),
        ):
            db.add(
                KpLearningEvent(
                    user_id=ids["user"],
                    kp_id=kp_id,
                    source_key=f"weekly-check:{key}",
                    kind="answer",
                    occurred_at=occurred_at,
                    payload={"before": {"stage": before}, "result": {"stage": "stable"}},
                )
            )
        await db.flush()
        milestones = await mastery_stats._milestones(db, ids["user"], {}, {}, {}, {}, RetentionTrendResponse(), at)
        assert [item.title for item in milestones] == ["攻克 1 个薄弱点"]
        assert await mastery_stats._milestones(db, uuid4(), {}, {}, {}, {}, RetentionTrendResponse(), at) == []
        await db.commit()
