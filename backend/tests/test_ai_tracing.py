"""Business scope persistence, concurrent ownership, fallback isolation and worker call identities."""

import asyncio
from contextlib import asynccontextmanager
from uuid import uuid4

import pytest
from app.ai_protocol.context import TraceContext
from app.models.debate import DebateSession
from app.models.dispute import Dispute
from app.models.easy_lesson import EasyLesson
from app.models.guided_outline import GuidedOutlineDraft
from app.models.knowledge_point import KnowledgePoint
from app.models.lesson_reservation import LessonReservation
from app.models.outline import Outline
from app.models.outline_edit import OutlineEdit
from app.models.question import Question
from app.models.response import Response
from app.models.session import Session
from app.models.voice_chat import VoiceChatSession
from app.services.ai_tracing import current_trace, request_trace, resource_trace, trace_id, trace_scope, traced_resource


class Rows:
    def __init__(self, *rows):
        self.rows = {(type(r), r.id): r for r in rows}

    async def get(self, model, key):
        return self.rows.get((model, key))


@pytest.mark.asyncio
async def test_goal_commit_and_clearing_editor_keep_identity_after_draft_disappears():
    owner = uuid4()
    draft = GuidedOutlineDraft(id=uuid4(), user_id=owner, ai_trace_key=uuid4())
    outline = Outline(id=uuid4(), user_id=owner, ai_trace_key=draft.ai_trace_key)
    db = Rows(draft, outline)
    before = await resource_trace(db, "draft", draft.id, user_id=owner)
    # Editor state has its own ID and can be cleared/recreated independently of the goal.
    edit = OutlineEdit(id=uuid4(), outline_id=outline.id, messages=[{"content": "调整目标"}])
    edit.messages = []
    db.rows.pop((GuidedOutlineDraft, draft.id))
    after = await resource_trace(db, "goal", outline, user_id=owner)
    assert before == after
    other = Outline(id=uuid4(), user_id=owner, ai_trace_key=uuid4())
    assert (await resource_trace(db, "goal", other)).trace_id != before.trace_id


@pytest.mark.asyncio
async def test_study_background_explanation_and_question_specific_followup():
    owner = uuid4()
    session = Session(id=uuid4(), user_id=owner)
    kp = KnowledgePoint(id=uuid4(), outline_id=uuid4())
    db = Rows(session, kp)
    study = await resource_trace(db, "study", session.id, user_id=owner, kp_id=kp.id)
    assert study.trace_id == trace_id("study", session.id, kp.outline_id)
    question = Question(id=uuid4(), ai_trace_id=study.trace_id, ai_trace_user_id=owner)
    response = Response(id=uuid4(), question_id=question.id, session_id=session.id)
    dispute = Dispute(id=uuid4(), response_id=response.id)
    db.rows.update(Rows(question, response, dispute).rows)
    assert await resource_trace(db, "question", question.id) == study
    followup = await resource_trace(db, "dispute", dispute.id)
    assert followup.trace_id == trace_id("question_qa", owner, question.id)
    assert followup.parent_trace_id == study.trace_id
    dispute.dialogue_json = []
    assert await resource_trace(db, "dispute", dispute.id) == followup
    next_session = Session(id=uuid4(), user_id=owner)
    assert (await resource_trace(db, "study", next_session, kp_id=kp.id)).trace_id != study.trace_id
    with pytest.raises(ValueError, match="归属"):
        await resource_trace(db, "study", session.id, user_id=uuid4(), kp_id=kp.id)


@pytest.mark.asyncio
async def test_reservation_and_recreated_lesson_use_same_business_identity():
    owner, key = uuid4(), uuid4()
    reservation = LessonReservation(id=uuid4(), user_id=owner, ai_trace_key=key)
    old = EasyLesson(id=uuid4(), user_id=owner, ai_trace_key=key)
    new = EasyLesson(id=uuid4(), user_id=owner, ai_trace_key=key)
    db = Rows()
    assert await resource_trace(db, "reservation", reservation) == await resource_trace(db, "lesson", old)
    assert await resource_trace(db, "lesson", new) == await resource_trace(db, "lesson", old)


def test_another_user_does_not_inherit_the_current_users_trace():
    identity = TraceContext(trace_id("goal", uuid4()), str(uuid4()))
    with trace_scope(identity):
        other = request_trace(uuid4())
        assert other.trace_id != identity.trace_id
        assert other.user_id != identity.user_id


@pytest.mark.asyncio
async def test_child_started_before_question_commit_keeps_immutable_parent_identity(monkeypatch):
    identity = TraceContext(trace_id("study", uuid4(), uuid4()), str(uuid4()))

    @asynccontextmanager
    async def factory():
        yield Rows()  # The row is not yet visible to this child's independent transaction.

    monkeypatch.setattr("app.core.database.async_session_factory", factory)

    @traced_resource("question", "question_id")
    async def child(question_id, user_id):
        await asyncio.sleep(0)
        return current_trace.get()

    with trace_scope(identity):
        task = asyncio.create_task(child(uuid4(), identity.user_id))
    assert current_trace.get() is None
    assert await task == identity


@pytest.mark.asyncio
async def test_voice_and_debate_cold_recovery_and_new_sessions():
    owner = uuid4()
    voice = VoiceChatSession(id=uuid4(), user_id=owner)
    debate = DebateSession(id=uuid4(), user_id=owner)
    db = Rows(voice, debate)
    for kind, row in (("voice", voice), ("debate", debate)):
        first = await resource_trace(db, kind, row.id)
        assert first.trace_id == trace_id(kind, row.id) and first.user_id == str(owner)
        assert await resource_trace(db, kind, row.id) == first
        other = type(row)(id=uuid4(), user_id=owner)
        assert (await resource_trace(db, kind, other)).trace_id != first.trace_id


@pytest.fixture(autouse=True)
def funded_sdk_unit_context(monkeypatch):
    from unittest.mock import AsyncMock

    monkeypatch.setattr("app.core.generation_context.assert_active_call", AsyncMock())
