"""真实开发数据库 + HTTP, 模拟 AI 以外的完整学习链路。"""

from datetime import timedelta
from uuid import uuid4

import pytest
import pytest_asyncio
from app.core.clock import now
from app.core.database import async_session_factory, engine
from app.core.security import get_password_hash
from app.main import app
from app.models.knowledge_point import KnowledgePoint
from app.models.learning import KpLearningEvent, KpMemoryState, QuestionAttempt
from app.models.outline import Outline
from app.models.plan import Plan
from app.models.question import Question
from app.models.response import Response
from app.models.review_schedule import ReviewSchedule
from app.models.session import Session
from app.models.user import User
from app.services import grading, learning, summary_service
from app.services.learning import deliver_attempt, ensure_spec
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def env(monkeypatch):
    monkeypatch.setattr(summary_service, "schedule_summary_generation", lambda *args: None)
    username = "learning_" + uuid4().hex[:12]
    async with async_session_factory() as db:
        user = User(username=username, nickname=username, password_hash=get_password_hash("test_pass_123"))
        db.add(user)
        await db.flush()
        outline = Outline(
            user_id=user.id, domain="事务隔离", depth_type="basic", chapters_json=[], status="active", is_locked=True
        )
        db.add(outline)
        await db.flush()
        kp = KnowledgePoint(outline_id=outline.id, chapter_index=0, title="脏读", description="识别脏读", order_index=0)
        db.add(kp)
        await db.flush()
        spec = await ensure_spec(db, kp, "basic")
        ids = {"user": user.id, "kp": kp.id, "outline": outline.id, "version": spec.version}
        await db.commit()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        login = await client.post("/api/v1/auth/login", json={"username": username, "password": "test_pass_123"})
        assert login.status_code == 200, login.text
        client.headers["Authorization"] = "Bearer " + login.json()["access_token"]
        yield ids, client
    from app.services.account_service import delete_account

    async with async_session_factory() as db:
        user = await db.get(User, ids["user"])
        await delete_account(db, user)
        await db.commit()
    await engine.dispose()


async def prepare(ids, target_id="0"):
    async with async_session_factory() as db:
        question = Question(
            outline_id=ids["outline"],
            kp_id=ids["kp"],
            type="choice_single",
            content_json={
                "stem": "哪个是脏读？",
                "options": [{"label": label, "text": label} for label in "ABCD"],
            },
            standard_answer="A",
            explanation="读取未提交数据。",
            explanation_status="ready",
            assessment={
                "spec_version": ids["version"],
                "target_id": target_id,
                "required_targets": ["0"],
                "purpose": "reference",
            },
        )
        db.add(question)
        await db.flush()
        session = Session(
            user_id=ids["user"],
            type="review",
            kp_queue=[str(ids["kp"])],
            current_index=0,
            current_question_id=question.id,
            question_delivered_at=now(),
        )
        db.add(session)
        await db.flush()
        await deliver_attempt(db, session)
        await db.commit()
        return str(session.id), str(question.id)


async def submit(client, session_id, question_id, assisted=False, answer="A"):
    observe = await client.post(
        f"/api/v1/sessions/{session_id}/question-observation", json={"question_id": question_id, "assisted": assisted}
    )
    assert observe.status_code == 200, observe.text
    return await client.post(
        f"/api/v1/sessions/{session_id}/answer", json={"question_id": question_id, "user_answer": answer}
    )


@pytest.mark.parametrize("qtype,answer", [("choice_single", "A"), ("true_false", "true")])
async def test_dialogue_delivery_answer_retry_and_history(env, qtype, answer):
    from tests.test_question_dialogue_units import DIALOGUE

    ids, client = env
    sid, qid = await prepare(ids)
    async with async_session_factory() as db:
        question = await db.get(Question, qid)
        question.type = qtype
        question.standard_answer = answer
        question.content_json = {**question.content_json, "dialogue": DIALOGUE}
        if qtype == "true_false":
            question.content_json = {k: v for k, v in question.content_json.items() if k != "options"}
        await db.commit()
    for endpoint in ["next-question-poll"]:
        delivered = await client.get(f"/api/v1/sessions/{sid}/{endpoint}")
        assert delivered.status_code == 200, delivered.text
        assert delivered.json()["content"]["dialogue"] == DIALOGUE
        assert "correct_answer" not in delivered.json()["content"]
        assert delivered.json()["question_id"] == qid
    result = await submit(client, sid, qid, answer=answer)
    assert result.status_code == 200, result.text
    assert result.json()["is_correct"]
    repeated = await client.post(f"/api/v1/sessions/{sid}/answer", json={"question_id": qid, "user_answer": answer})
    assert repeated.json()["response_id"] == result.json()["response_id"]
    history = await client.get(f"/api/v1/history/{result.json()['response_id']}")
    assert history.status_code == 200, history.text
    assert history.json()["question_content"]["dialogue"] == DIALOGUE
    search = await client.get("/api/v1/history", params={"keyword": "回滚"})
    assert search.status_code == 200, search.text
    assert any(item["question_id"] == qid for item in search.json()["items"])


async def test_variant_history_ignores_unused_generation_and_separates_assessment_type(env):
    from app.services.question_generator import _previous_question_variant

    from tests.test_question_dialogue_units import DIALOGUE

    ids, _ = env
    _, qid = await prepare(ids)
    async with async_session_factory() as db:
        first = await db.get(Question, qid)
        unused = Question(
            outline_id=ids["outline"],
            kp_id=ids["kp"],
            type="true_false",
            standard_answer="true",
            content_json={"stem": "未交付的对话题", "dialogue": DIALOGUE},
            assessment={"purpose": "training"},
        )
        db.add(unused)
        await db.flush()
        assert await _previous_question_variant(db, ids["user"]) == ("choice_single", False)
        assert await _previous_question_variant(db, ids["user"], is_reference=False) is None
        first.content_json = {**first.content_json, "dialogue": DIALOGUE}
        await db.flush()
        assert await _previous_question_variant(db, ids["user"], is_reference=True) == ("choice_single", True)


@pytest.mark.parametrize("prepared_dialogue", [False, True])
async def test_prepared_variant_is_rechecked_after_predecessor_changes(env, monkeypatch, prepared_dialogue):
    from unittest.mock import AsyncMock

    from app.services import question_generator

    from tests.test_question_dialogue_units import DIALOGUE

    ids, client = env
    sid, qid = await prepare(ids)
    async with async_session_factory() as db:
        session = await db.get(Session, sid)
        session.kp_queue = [str(ids["kp"]), str(ids["kp"])]
        await db.commit()
    result = await submit(client, sid, qid)
    assert result.status_code == 200, result.text
    async with async_session_factory() as db:
        old = await db.get(Question, qid)
        prepared = Question(
            outline_id=ids["outline"],
            kp_id=ids["kp"],
            type="choice_single",
            standard_answer="A",
            explanation="读取未提交的数据。",
            explanation_status="ready",
            content_json={**old.content_json, **({"dialogue": DIALOGUE} if prepared_dialogue else {})},
            assessment=old.assessment,
        )
        replacement = Question(
            outline_id=ids["outline"],
            kp_id=ids["kp"],
            type="choice_single",
            standard_answer="A",
            explanation="读取未提交的数据。",
            explanation_status="ready",
            content_json={**old.content_json, "dialogue": DIALOGUE},
            assessment=old.assessment,
        )
        db.add_all([prepared, replacement])
        await db.flush()
        expected_id = str(prepared.id if prepared_dialogue else replacement.id)
        session = await db.get(Session, sid)
        session.pre_generation_status = "completed"
        session.pre_generation_target_index = session.current_index
        session.pre_generation_target_kp_id = ids["kp"]
        session.pre_generated_question_id = prepared.id
        await db.commit()
        generated = AsyncMock(return_value=replacement)
        monkeypatch.setattr(question_generator, "generate_question", generated)
        monkeypatch.setattr(question_generator.get_settings(), "question_dialogue_ratio", 0.5)
        delivered = await client.get(f"/api/v1/sessions/{sid}/next-question-poll")
        assert delivered.status_code == 200, delivered.text
        assert delivered.json()["question_id"] == expected_id
        assert generated.await_count == (0 if prepared_dialogue else 1)


async def test_answer_state_schedule_and_duplicate_are_atomic(env):
    ids, client = env
    sid, qid = await prepare(ids)
    first = await submit(client, sid, qid)
    assert first.status_code == 200, first.text
    assert first.json()["learning_result"]["stage"] == "learning"
    assert first.json()["mastery_score"] is None
    second = await client.post(f"/api/v1/sessions/{sid}/answer", json={"question_id": qid, "user_answer": "A"})
    assert second.status_code == 200, second.text
    assert second.json()["response_id"] == first.json()["response_id"]
    async with async_session_factory() as db:
        count = await db.scalar(select(func.count(Response.id)).where(Response.session_id == sid))
        assert count == 1
        session = await db.get(Session, sid)
        assert session.current_index == session.completed_count == 1
        state = (await db.execute(select(KpMemoryState).where(KpMemoryState.kp_id == ids["kp"]))).scalar_one()
        schedule = (await db.execute(select(ReviewSchedule).where(ReviewSchedule.kp_id == ids["kp"]))).scalar_one()
        assert state.card
        assert schedule.next_review_at == schedule.memory_due_at


async def test_assistance_is_sticky_and_never_independent_evidence(env):
    ids, client = env
    sid, qid = await prepare(ids)
    await client.post(f"/api/v1/sessions/{sid}/question-observation", json={"question_id": qid, "assisted": True})
    result = await submit(client, sid, qid, assisted=False)
    assert result.status_code == 200, result.text
    assert result.json()["learning_result"]["kind"] == "assisted"
    async with async_session_factory() as db:
        state = (await db.execute(select(KpMemoryState).where(KpMemoryState.kp_id == ids["kp"]))).scalar_one()
        assert state.card == {}
        assert state.needs_verification
        attempt = (await db.execute(select(QuestionAttempt).where(QuestionAttempt.question_id == qid))).scalar_one()
        assert attempt.assisted


async def test_question_invalidation_is_not_available(env):
    ids, client = env
    sid, qid = await prepare(ids)
    result = await client.post(f"/api/v1/admin/ops/questions/{qid}/invalidate", json={"reason": "答案有歧义"})
    assert result.status_code == 404
    answer = await submit(client, sid, qid)
    assert answer.status_code == 200, answer.text
    assert answer.json()["learning_result"]["kind"] == "reference"


async def test_delayed_test_dashboard_retention(env, monkeypatch):
    ids, client = env
    start = now() - timedelta(days=9)
    for day in (0, 1, 8):
        at = start + timedelta(days=day)
        monkeypatch.setattr(grading, "clock_now", lambda at=at: at)
        monkeypatch.setattr(learning, "now", lambda at=at: at)
        sid, qid = await prepare(ids)
        response = await submit(client, sid, qid)
        assert response.status_code == 200, response.text
    dashboard = await client.get("/api/v1/stats/mastery")
    assert dashboard.status_code == 200, dashboard.text
    body = dashboard.json()
    assert 0 < body["overview"]["overall_strength"] < 100
    assert body["overview"]["overall_strength"] == body["kps"][0]["strength"]
    assert body["kps"][0]["evidence_days"] == 2
    assert body["kps"][0]["stage"] in ("verified", "stable")
    assert body["retention"]["current"] == 100


async def test_wrong_question_and_foreign_observation_are_rejected(env):
    ids, client = env
    sid, qid = await prepare(ids)
    result = await client.post(f"/api/v1/sessions/{sid}/answer", json={"question_id": str(uuid4()), "user_answer": "A"})
    assert result.status_code == 409
    result = await client.post(
        f"/api/v1/sessions/{sid}/question-observation", json={"question_id": str(uuid4()), "assisted": True}
    )
    assert result.status_code == 409
    result = await client.post(f"/api/v1/sessions/{uuid4()}/question-observation", json={"question_id": qid})
    assert result.status_code == 404


async def test_internal_review_policy_recomputes_from_last_review(env):
    ids, client = env
    sid, qid = await prepare(ids)
    await submit(client, sid, qid)
    async with async_session_factory() as db:
        state = (await db.execute(select(KpMemoryState).where(KpMemoryState.kp_id == ids["kp"]))).scalar_one()
        old_due = state.card["0"]["due"]
        last_review = state.card["0"]["last_review"]
        await learning.update_review_policy(db, ids["user"], 0.95)
        await db.refresh(state)
        assert state.card["0"]["last_review"] == last_review
        assert state.card["0"]["due"] <= old_due
        assert (await db.get(User, ids["user"])).desired_retention == 0.95
        await db.commit()


async def test_daily_budget_caps_due_backlog(env):
    ids, _ = env
    from app.services.session_service import _build_kp_queue

    async with async_session_factory() as db:
        plan = Plan(
            user_id=ids["user"],
            outline_id=ids["outline"],
            daily_minutes=1,
            total_questions=1,
            question_strategy={},
            status="active",
            new_review_ratio={"new": 0.6, "review": 0.4},
        )
        db.add(plan)
        for i in range(8):
            kp = KnowledgePoint(
                outline_id=ids["outline"], chapter_index=0, title=f"积压{i}", description="d", order_index=i + 1
            )
            db.add(kp)
            await db.flush()
            db.add(
                ReviewSchedule(
                    user_id=ids["user"],
                    outline_id=ids["outline"],
                    kp_id=kp.id,
                    next_review_at=now() - timedelta(days=1),
                    interval_days=1,
                    completed_count=0,
                    status="pending",
                )
            )
        await db.flush()
        queue, _ = await _build_kp_queue(db, plan)
        assert len(queue) == 1


async def test_concurrent_retries_have_one_effect(env):
    import asyncio

    ids, client = env
    sid, qid = await prepare(ids)
    response = await client.post(f"/api/v1/sessions/{sid}/question-observation", json={"question_id": qid})
    assert response.status_code == 200
    results = await asyncio.gather(
        *[
            client.post(f"/api/v1/sessions/{sid}/answer", json={"question_id": qid, "user_answer": "A"})
            for _ in range(2)
        ]
    )
    assert all(r.status_code == 200 for r in results), [r.text for r in results]
    assert results[0].json()["response_id"] == results[1].json()["response_id"]
    async with async_session_factory() as db:
        assert (
            await db.scalar(
                select(func.count(KpLearningEvent.id)).where(
                    KpLearningEvent.kp_id == ids["kp"],
                    KpLearningEvent.kind == "answer",
                )
            )
            == 1
        )


@pytest.mark.parametrize("previous_dialogue", [False, True])
async def test_reference_question_uses_fixed_spec_without_extra_ai_review(env, monkeypatch, previous_dialogue):
    from unittest.mock import AsyncMock

    from app.schemas.question import GeneratedQuestion
    from app.services import question_generator

    from tests.test_question_dialogue_units import DIALOGUE

    ids, client = env
    sid, qid = await prepare(ids)
    if previous_dialogue:
        async with async_session_factory() as db:
            previous = await db.get(Question, qid)
            previous.content_json = {**previous.content_json, "dialogue": DIALOGUE}
            await db.commit()
    response = await submit(client, sid, qid)
    assert response.status_code == 200
    monkeypatch.setattr(question_generator, "_semantic_dedup_search", AsyncMock(return_value="无历史相似题"))
    monkeypatch.setattr(question_generator, "_generate_embedding", AsyncMock(return_value=[0.0] * 2048))
    selection = AsyncMock(return_value="choice_single")
    monkeypatch.setattr(question_generator, "_select_question_type", selection)
    monkeypatch.setattr(question_generator.get_settings(), "question_dialogue_ratio", 0.5)
    prompts = []

    async def fake_ai(db, user_id, prompt, **kwargs):
        prompts.append(prompt)
        assert kwargs["allowed_types"] == ("choice_single",)
        assert kwargs["question_type"] == "choice_single"
        assert kwargs["dialogue_required"] is not previous_dialogue
        return GeneratedQuestion.model_validate(
            {
                "explanation": "结合题设条件与知识点说明正确解法。",
                "type": "choice_single",
                "content": {
                    "stem": "脏读是什么？",
                    "options": [{"label": label, "text": label} for label in "ABCD"],
                    **({"dialogue": DIALOGUE} if not previous_dialogue else {}),
                },
                "standard_answer": "A",
            }
        )

    monkeypatch.setattr(question_generator, "_run_question_agent", fake_ai)
    async with async_session_factory() as db:
        question = await question_generator.generate_question(db, ids["kp"], ids["user"])
        assert question.assessment["purpose"] == "reference"
        assert "quality" not in question.assessment
        await db.rollback()
    assert "Standard concept understanding" in prompts[0]
    assert len(prompts) == 1
    assert selection.call_args.args[3] == ("choice_single", "sequence", "locate_correct", "classification")


async def test_review_summary_uses_only_prior_history_of_same_owner(env):
    ids, _ = env
    at = now()
    async with async_session_factory() as db:
        other = User(password_hash="disabled-test-account", username=f"summary_{uuid4().hex}", nickname="其他学员")
        db.add(other)
        await db.flush()
        current = Session(user_id=ids["user"], type="review", status="completed", ended_at=at)
        db.add(current)
        for owner, hours, content in (
            (other.id, -1, "其他账号的小结"),
            (ids["user"], -2, "本人上一场"),
            (ids["user"], 1, "之后完成的小结"),
        ):
            db.add(
                Session(
                    user_id=owner,
                    type="review",
                    status="completed",
                    summary_status="ready",
                    ended_at=at + timedelta(hours=hours),
                    summary_content=content,
                )
            )
        await db.flush()
        prompt = summary_service._build_prompt(await summary_service._gather_session_context(db, current))
        assert "本人上一场" in prompt
        assert "其他账号的小结" not in prompt and "之后完成的小结" not in prompt


@pytest.mark.parametrize("interrupted", ["pending", "generating"])
async def test_session_summary_recovers_once(env, monkeypatch, interrupted):
    import asyncio
    from unittest.mock import AsyncMock
    from uuid import UUID

    from app.schemas.ai_response import SessionSummaryAIResponse

    ids, client = env
    sid, qid = await prepare(ids)
    assert (await submit(client, sid, qid)).status_code == 200
    identity = UUID(sid)
    ai = AsyncMock(
        return_value=SessionSummaryAIResponse(overall="测试总评", highlight="测试亮点", suggestion="测试建议")
    )
    monkeypatch.setattr(summary_service, "resolve_and_call_ai_json", ai)
    scheduled = []
    monkeypatch.setattr(summary_service, "schedule_summary_generation", lambda *args: scheduled.append(args))
    async with async_session_factory() as db:
        session = await db.get(Session, identity)
        session.summary_status = interrupted
        await db.commit()
        await summary_service.recover_session_summaries(db)
    assert (identity, ids["user"]) in scheduled
    await asyncio.gather(*(summary_service._run_summary_generation(identity, ids["user"]) for _ in range(2)))
    result = (await client.get(f"/api/v1/sessions/{sid}/summary/status")).json()
    assert result["status"] == "ready" and "测试总评" in result["content"]
    ai.assert_awaited_once()


async def test_daily_study_credits_answers_to_their_local_day(env, monkeypatch):
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from app.services import stats

    ids, _ = env
    local = ZoneInfo("Asia/Shanghai")
    at = datetime(2026, 12, 4, 8, tzinfo=local)
    monkeypatch.setattr(stats, "local_now", lambda: at)
    sid, qid = await prepare(ids)
    async with async_session_factory() as db:
        session = await db.get(Session, sid)
        session.started_at = at - timedelta(hours=12)
        session.ended_at, session.status = at, "completed"
        empty = Session(user_id=ids["user"], started_at=session.started_at, ended_at=at, status="completed")
        db.add(empty)
        for hour, engagement, client_time in ((9, 60, 500), (7, None, 120), (6, None, None)):
            db.add(
                Response(
                    session_id=session.id,
                    question_id=qid,
                    answered_at=at - timedelta(hours=hour),
                    user_answer="A",
                    engagement_seconds=engagement,
                    answer_duration_seconds=client_time,
                )
            )
        await db.flush()
        assert await stats._compute_daily_study(db, ids["user"], 2) == [
            {"date": "2026-12-03", "answers": 1, "minutes": 1.0},
            {"date": "2026-12-04", "answers": 2, "minutes": 2.0},
        ]


async def test_legacy_summary_request_and_stale_retry_keep_published_result(env):
    ids, client = env
    sid, qid = await prepare(ids)
    assert (await submit(client, sid, qid)).status_code == 200
    async with async_session_factory() as db:
        old = await db.get(Session, sid)
        old.summary_status = None
        await db.commit()
        detail = await client.get(f"/api/v1/sessions/{sid}/summary/detail")
        assert detail.status_code == 200 and detail.json()["summary_status"] == "pending"
        async with async_session_factory() as worker:
            published = await worker.get(Session, sid)
            published.summary_status, published.summary_content = "ready", "已完成"
            await worker.commit()
        await summary_service.request_session_summary(db, old, retry_failed=True)
        assert old.summary_status == "ready" and old.summary_content == "已完成"
