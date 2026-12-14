"""Real API/DB: delivery, invalid submissions, replay, history and cross-day evidence."""

from datetime import timedelta

import pytest
from app.core.clock import now
from app.core.database import async_session_factory
from app.models.learning import KpLearningEvent
from app.models.question import Question
from app.models.response import Response
from app.services import grading, learning
from sqlalchemy import func, select

from tests import test_learning_evidence_api as evidence_api
from tests.test_learning_evidence_api import prepare, submit
from tests.test_question_interactions import CASES

env = evidence_api.env
pytestmark = pytest.mark.asyncio


async def prepared(ids, qtype, content, answer):
    sid, qid = await prepare(ids)
    async with async_session_factory() as db:
        question = await db.get(Question, qid)
        question.type, question.content_json, question.standard_answer = qtype, content, answer
        await db.commit()
    return sid, qid


@pytest.mark.parametrize("qtype,content,answer,wrong", CASES)
async def test_delivery_validation_retry_history_and_delayed_learning(env, monkeypatch, qtype, content, answer, wrong):
    ids, client = env
    start = now() - timedelta(days=3)
    for index in (0, 1):
        at = start + timedelta(days=index)
        monkeypatch.setattr(grading, "clock_now", lambda at=at: at)
        monkeypatch.setattr(learning, "now", lambda at=at: at)
        sid, qid = await prepared(ids, qtype, content, answer)
        for endpoint in ("next-question-poll", "cards"):
            response = await client.get(f"/api/v1/sessions/{sid}/{endpoint}")
            assert response.status_code == 200, response.text
            assert '"standard_answer"' not in response.text
        invalid = await client.post(
            f"/api/v1/sessions/{sid}/answer", json={"question_id": qid, "user_answer": {"unknown": "unknown"}}
        )
        assert invalid.status_code == 422, invalid.text
        async with async_session_factory() as db:
            assert not await db.scalar(select(func.count()).select_from(Response).where(Response.question_id == qid))
        response = await submit(client, sid, qid, answer=answer)
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["is_correct"] and body["user_answer"] == answer
        replay = await client.post(f"/api/v1/sessions/{sid}/answer", json={"question_id": qid, "user_answer": wrong})
        assert replay.json()["response_id"] == body["response_id"]
        assert replay.json()["user_answer"] == answer
        history = await client.get(f"/api/v1/history/{body['response_id']}")
        assert history.json()["standard_answer"] == answer
        summary = await client.get(f"/api/v1/sessions/{sid}/summary/detail")
        assert summary.status_code == 200, summary.text
        assert isinstance(summary.json()["question_details"][0]["user_answer"], str)
        assert body["learning_result"]["eligible_retest"] == bool(index)
    async with async_session_factory() as db:
        events = (
            await db.scalars(
                select(KpLearningEvent).where(KpLearningEvent.kp_id == ids["kp"], KpLearningEvent.kind == "answer")
            )
        ).all()
        assert len(events) == 2
        assert all(event.payload["input"]["question_type"] == qtype for event in events)


@pytest.mark.parametrize("qtype,content,answer,wrong", CASES)
@pytest.mark.parametrize("mode", ["wrong", "give_up", "assisted"])
async def test_wrong_give_up_and_assistance_keep_single_question_semantics(env, qtype, content, answer, wrong, mode):
    ids, client = env
    sid, qid = await prepared(ids, qtype, content, answer)
    observe = await client.post(
        f"/api/v1/sessions/{sid}/question-observation", json={"question_id": qid, "assisted": mode == "assisted"}
    )
    assert observe.status_code == 200
    response = await client.post(
        f"/api/v1/sessions/{sid}/answer",
        json={
            "question_id": qid,
            "user_answer": None if mode == "give_up" else wrong if mode == "wrong" else answer,
            "is_give_up": mode == "give_up",
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["is_correct"] == (mode == "assisted")
    assert body["learning_result"]["eligible_retest"] is False
    if mode == "assisted":
        assert body["learning_result"]["kind"] == "assisted"
    if mode == "give_up":
        assert body["user_answer"] is None
    async with async_session_factory() as db:
        assert await db.scalar(select(func.count()).select_from(Response).where(Response.question_id == qid)) == 1
