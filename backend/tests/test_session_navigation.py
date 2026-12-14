"""跳题、回看与结算的真实数据库/API 回归。"""

from uuid import UUID, uuid4

import pytest
from app.core.database import async_session_factory
from app.models.learning import KpLearningEvent, QuestionAttempt
from app.models.outline import Outline
from app.models.plan import Plan
from app.models.question import Question
from app.models.response import Response
from app.models.session import Session
from sqlalchemy import func, select

from tests.test_learning_evidence_api import env as env
from tests.test_learning_evidence_api import prepare, submit

pytestmark = pytest.mark.asyncio


async def three_cards(ids):
    sid, first = await prepare(ids)
    async with async_session_factory() as db:
        original = await db.get(Question, UUID(first))
        questions = [first]
        for i in range(2):
            q = Question(
                outline_id=original.outline_id,
                kp_id=original.kp_id,
                type=original.type,
                content_json={**original.content_json, "stem": f"第 {i + 2} 题"},
                standard_answer="A",
                explanation="解析",
                explanation_status="ready",
                assessment=original.assessment,
            )
            db.add(q)
            await db.flush()
            questions.append(str(q.id))
        session = await db.get(Session, UUID(sid))
        session.kp_queue = [str(ids["kp"])] * 3
        session.question_slots = {str(i): qid for i, qid in enumerate(questions)}
        await db.commit()
    return sid, questions


async def navigate(client, sid, index):
    response = await client.post(f"/api/v1/sessions/{sid}/navigate", json={"index": index})
    assert response.status_code == 200, response.text
    delivered = await client.get(f"/api/v1/sessions/{sid}/next-question-poll")
    assert delivered.status_code == 200, delivered.text
    return delivered.json()


async def test_skip_tail_answer_return_and_complete(env):
    ids, client = env
    sid, questions = await three_cards(ids)
    observed = await client.post(
        f"/api/v1/sessions/{sid}/question-observation", json={"question_id": questions[0], "assisted": True}
    )
    assert observed.status_code == 200
    last = await navigate(client, sid, 2)
    assert last["question_id"] == questions[2]
    result = await submit(client, sid, questions[2])
    assert result.status_code == 200, result.text
    assert not result.json()["session_completed"]
    assert result.json()["current_index"] == 0

    snapshot = (await client.get(f"/api/v1/sessions/{sid}/cards")).json()
    assert snapshot["session"]["completed_count"] == 1
    assert [c["grading"] is not None for c in snapshot["cards"]] == [False, False, True]
    assert all("correct_answer" not in c["question"]["content"] for c in snapshot["cards"])

    returned = await navigate(client, sid, 0)
    assert returned["question_id"] == questions[0]
    wrong = await submit(client, sid, questions[0], answer="B")
    assert wrong.status_code == 200, wrong.text
    assert wrong.json()["learning_result"]["assisted"]
    assert not wrong.json()["session_completed"]
    assert (await navigate(client, sid, 1))["question_id"] == questions[1]
    last_answer = await submit(client, sid, questions[1])
    assert last_answer.json()["session_completed"]

    repeated = await submit_answer_only(client, sid, questions[1])
    assert repeated.json()["response_id"] == last_answer.json()["response_id"]
    summary = (await client.get(f"/api/v1/sessions/{sid}/summary/detail")).json()
    assert summary["total_answered"] == 3
    assert summary["unanswered_count"] == 0
    assert summary["correct_count"] == 2


async def submit_answer_only(client, sid, qid):
    return await client.post(f"/api/v1/sessions/{sid}/answer", json={"question_id": qid, "user_answer": "A"})


@pytest.mark.parametrize("with_plan", [True, False])
async def test_summary_goal_entry_uses_session_plan_instead_of_another_goal(env, with_plan):
    ids, client = env
    sid, _ = await prepare(ids)
    async with async_session_factory() as db:
        other = Outline(user_id=ids["user"], domain="其他目标", depth_type="basic", chapters_json=[], status="active")
        db.add(other)
        await db.flush()
        db.add(Plan(user_id=ids["user"], outline_id=other.id, daily_minutes=30))
        if with_plan:
            plan = Plan(user_id=ids["user"], outline_id=ids["outline"], daily_minutes=15)
            db.add(plan)
            await db.flush()
            session = await db.get(Session, UUID(sid))
            session.plan_id = plan.id
            session.type = "normal"
        await db.commit()
    response = await client.get(f"/api/v1/sessions/{sid}/summary/detail")
    assert response.status_code == 200, response.text
    assert response.json()["outline_id"] == (str(ids["outline"]) if with_plan else None)


async def test_skipping_changes_neither_evidence_nor_completion(env):
    ids, client = env
    sid, questions = await three_cards(ids)
    for index in (1, 2, 0, 2):
        await navigate(client, sid, index)
    async with async_session_factory() as db:
        assert (await db.execute(select(func.count(Response.id)).where(Response.session_id == UUID(sid)))).scalar() == 0
        assert (
            await db.execute(select(func.count(KpLearningEvent.id)).where(KpLearningEvent.user_id == ids["user"]))
        ).scalar() == 0
        session = await db.get(Session, UUID(sid))
        assert session.completed_count == 0
        assert session.status == "in_progress"
        attempts = (
            (await db.execute(select(QuestionAttempt).where(QuestionAttempt.session_id == UUID(sid)))).scalars().all()
        )
        assert all(a.answered_at is None for a in attempts)
    completed = await client.post(f"/api/v1/sessions/{sid}/complete")
    assert completed.status_code == 200, completed.text
    summary = (await client.get(f"/api/v1/sessions/{sid}/summary/detail")).json()
    assert summary["total_answered"] == 0
    assert summary["unanswered_count"] == len(questions)
    assert summary["mastered_kps"] == summary["weak_kps"] == []
    from unittest.mock import AsyncMock

    from app.services import summary_service

    ai = AsyncMock(side_effect=AssertionError("全未答会话不应调用 AI"))
    original_ai = summary_service.resolve_and_call_ai_json
    summary_service.resolve_and_call_ai_json = ai
    try:
        await summary_service._run_summary_generation(UUID(sid), ids["user"])
    finally:
        summary_service.resolve_and_call_ai_json = original_ai
    ai.assert_not_awaited()
    async with async_session_factory() as db:
        session = await db.get(Session, UUID(sid))
        assert session.summary_status == "ready"
        assert "暂无评估结果" in session.summary_content


async def test_partial_completion_and_invalid_navigation(env):
    ids, client = env
    sid, questions = await three_cards(ids)
    assert (await client.post(f"/api/v1/sessions/{sid}/navigate", json={"index": 3})).status_code == 409
    assert (await client.post(f"/api/v1/sessions/{sid}/navigate", json={"index": -1})).status_code == 422
    await navigate(client, sid, 1)
    assert (await submit_answer_only(client, sid, questions[0])).status_code == 409
    assert (await submit(client, sid, questions[1])).status_code == 200
    assert (await client.post(f"/api/v1/sessions/{sid}/complete")).status_code == 200
    snapshot = (await client.get(f"/api/v1/sessions/{sid}/cards")).json()
    assert snapshot["cards"][1]["user_answer"] == "A"
    assert snapshot["cards"][1]["grading"]["is_correct"]
    summary = (await client.get(f"/api/v1/sessions/{sid}/summary/detail")).json()
    assert summary["total_answered"] == 1
    assert summary["correct_rate"] == 100
    assert summary["unanswered_count"] == 2
    assert (await client.post(f"/api/v1/sessions/{sid}/navigate", json={"index": 0})).status_code == 409


async def test_new_cards_are_persisted_and_regeneration_replaces_only_its_slot(env, monkeypatch):
    from unittest.mock import AsyncMock

    from app.services import question_generator, session_service

    ids, client = env
    sid, questions = await three_cards(ids)
    async with async_session_factory() as db:
        session = await db.get(Session, UUID(sid))
        session.question_slots = {"0": questions[0]}
        second = await db.get(Question, UUID(questions[1]))
        third = await db.get(Question, UUID(questions[2]))
        await db.commit()
    generate = AsyncMock(side_effect=[second, third])
    monkeypatch.setattr(question_generator, "generate_question", generate)
    monkeypatch.setattr(session_service, "ensure_next_question_pre_generated", AsyncMock())
    assert (await navigate(client, sid, 1))["question_id"] == questions[1]
    assert (await navigate(client, sid, 0))["question_id"] == questions[0]
    assert generate.await_count == 1
    refreshed = await client.post(
        f"/api/v1/sessions/{sid}/regenerate-question", json={"request_id": str(uuid4()), "question_id": questions[0]}
    )
    assert refreshed.status_code == 200, refreshed.text
    assert refreshed.json()["question_id"] == questions[2]
    assert (await navigate(client, sid, 1))["question_id"] == questions[1]
    snapshot = (await client.get(f"/api/v1/sessions/{sid}/cards")).json()
    assert [card["question"]["question_id"] for card in snapshot["cards"]] == [questions[2], questions[1]]
    assert snapshot["session"]["completed_count"] == 0


async def test_card_endpoints_enforce_session_ownership(env):
    ids, client = env
    sid, _ = await three_cards(ids)
    login = await client.post("/api/v1/auth/login", json={"username": "alice", "password": "123456"})
    assert login.status_code == 200
    client.headers["Authorization"] = "Bearer " + login.json()["access_token"]
    assert (await client.get(f"/api/v1/sessions/{sid}/cards")).status_code == 403
    assert (await client.post(f"/api/v1/sessions/{sid}/navigate", json={"index": 1})).status_code == 403


async def test_snapshot_loads_all_existing_answers_and_dialogue_together(env):
    from app.models.dispute import Dispute

    ids, client = env
    sid, questions = await three_cards(ids)
    first = await submit(client, sid, questions[0])
    await navigate(client, sid, 1)
    second = await submit(client, sid, questions[1], answer="B")
    async with async_session_factory() as db:
        for result in (first, second):
            db.add(
                Dispute(
                    response_id=UUID(result.json()["response_id"]),
                    dialogue_json=[
                        {
                            "role": "ai",
                            "content": "已有讲解",
                            "timestamp": "2026-10-29T00:00:00+00:00",
                        }
                    ],
                )
            )
        await db.commit()
    snapshot = await client.get(f"/api/v1/sessions/{sid}/cards")
    assert snapshot.status_code == 200, snapshot.text
    cards = snapshot.json()["cards"]
    assert len(cards) == 3
    assert cards[0]["grading"]["is_correct"]
    assert not cards[1]["grading"]["is_correct"]
    assert cards[1]["user_answer"] == "B"
    assert cards[2]["grading"] is None
    assert [c["dispute"]["dialogue"][0]["content"] for c in cards[:2]] == ["已有讲解", "已有讲解"]
    assert cards[2]["dispute"] is None
    assert all("correct_answer" not in c["question"]["content"] for c in cards)


async def test_question_target_title_uses_bound_spec_for_poll_and_history(env):
    """知识点编辑后, 当前题与历史卡片仍显示出题时绑定的考点。"""
    from app.models.knowledge_point import KnowledgePoint
    from app.services.learning import ensure_spec

    ids, client = env
    sid, _ = await prepare(ids)
    async with async_session_factory() as db:
        kp = await db.get(KnowledgePoint, ids["kp"])
        kp.question_context = {"core_concepts": ["新的考点"]}
        await ensure_spec(db, kp, "basic")
        await db.commit()
    poll = await client.get(f"/api/v1/sessions/{sid}/next-question-poll")
    assert poll.status_code == 200, poll.text
    assert poll.json()["target_title"] == "脏读"
    cards = await client.get(f"/api/v1/sessions/{sid}/cards")
    assert cards.status_code == 200, cards.text
    assert cards.json()["cards"][0]["question"]["target_title"] == "脏读"
