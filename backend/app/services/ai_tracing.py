"""Immutable business identities shared by HTTP turns, background work and model calls."""

from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
from inspect import signature
from uuid import UUID, uuid4

from starlette.types import ASGIApp, Receive, Scope, Send

from app.ai_protocol.context import TraceContext

current_trace: ContextVar[TraceContext | None] = ContextVar("ai_business_trace", default=None)


class TraceScopeMiddleware:
    """隔离每个 HTTP 请求或 WebSocket 连接的业务追踪身份。"""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in {"http", "websocket"}:
            return await self.app(scope, receive, send)
        with trace_scope(None):
            await self.app(scope, receive, send)


class TraceOwnershipError(ValueError):
    pass


def trace_id(kind: str, *keys) -> str:
    from app.core.config import get_settings

    return ".".join((get_settings().ai_trace_namespace, kind, *(str(k) for k in keys)))


@contextmanager
def trace_scope(identity: TraceContext | None):
    token = current_trace.set(identity)
    try:
        yield identity
    finally:
        current_trace.reset(token)


def request_trace(user_id=None, operation_id=None) -> TraceContext:
    operation_id = operation_id or str(uuid4())
    identity = current_trace.get()
    uid = str(user_id) if user_id is not None else identity.user_id if identity else None
    if identity and identity.user_id == uid:
        return TraceContext(identity.trace_id, uid, operation_id, identity.parent_trace_id)
    return TraceContext(trace_id("operation", operation_id or uuid4()), uid, operation_id)


async def resource_trace(db, kind: str, value, *, user_id=None, kp_id=None) -> TraceContext | None:
    from app.models.debate import DebateSession
    from app.models.dispute import Dispute
    from app.models.easy_lesson import EasyLesson
    from app.models.guided_outline import GuidedDraftFile, GuidedOutlineDraft
    from app.models.knowledge_point import KnowledgePoint
    from app.models.lesson_chat import LessonChatConversation
    from app.models.lesson_reservation import LessonReservation
    from app.models.outline import Outline
    from app.models.question import Question
    from app.models.response import Response
    from app.models.session import Session
    from app.models.voice_chat import VoiceChatSession

    if value is None:
        return None
    models = {
        "draft": GuidedOutlineDraft,
        "goal": Outline,
        "study": Session,
        "question": Question,
        "response": Response,
        "dispute": Dispute,
        "lesson": EasyLesson,
        "reservation": LessonReservation,
        "lesson_conversation": LessonChatConversation,
        "voice": VoiceChatSession,
        "debate": DebateSession,
        "attachment": GuidedDraftFile,
    }
    model = models[kind]
    row = value if isinstance(value, model) else await db.get(model, UUID(str(getattr(value, "id", value))))
    if not isinstance(row, model):
        return None
    if kind == "lesson_conversation":
        return await resource_trace(db, "lesson", row.lesson_id, user_id=user_id)
    if kind == "attachment":
        for attribute, target in (
            ("draft_id", "draft"),
            ("outline_id", "goal"),
            ("dispute_id", "dispute"),
            ("lesson_conversation_id", "lesson_conversation"),
        ):
            if key := getattr(row, attribute, None):
                return await resource_trace(db, target, key, user_id=user_id)
        if row.edit_id:
            from app.models.outline_edit import OutlineEdit

            edit = await db.get(OutlineEdit, row.edit_id)
            return await resource_trace(db, "goal", edit.outline_id, user_id=user_id) if edit else None
        return None
    if kind == "response":
        session = await db.get(Session, row.session_id)
        return await resource_trace(db, "question", row.question_id, user_id=session.user_id if session else user_id)
    if kind == "dispute":
        response = await db.get(Response, row.response_id)
        session = await db.get(Session, response.session_id) if response else None
        if response is None or session is None:
            return None
        uid = str(session.user_id)
        if user_id is not None and str(user_id) != uid:
            raise TraceOwnershipError("追踪归属与用户不一致")
        question = await db.get(Question, response.question_id)
        return TraceContext(
            trace_id("question_qa", uid, response.question_id),
            uid,
            parent_trace_id=question.ai_trace_id if question else None,
        )
    if kind == "question":
        uid = str(row.ai_trace_user_id or user_id) if row.ai_trace_user_id or user_id else None
        identity = row.ai_trace_id or trace_id("question", row.id)
    else:
        uid = str(row.user_id)
        if kind in {"draft", "goal"}:
            identity = trace_id("goal", row.ai_trace_key or row.id)
        elif kind in {"lesson", "reservation"}:
            identity = trace_id("lesson", row.ai_trace_key or row.id)
        elif kind == "study":
            kp = await db.get(KnowledgePoint, kp_id) if kp_id else None
            identity = trace_id("study", row.id, kp.outline_id) if kp else trace_id("study", row.id)
        else:
            identity = trace_id(kind, row.id)
    if user_id is not None and uid is not None and str(user_id) != uid:
        raise TraceOwnershipError("追踪归属与用户不一致")
    return TraceContext(identity, uid)


def traced_resource(kind: str, argument: str):
    """Resolve durable ownership on entry, including tasks restarted without an HTTP context."""

    def decorate(fn):
        sig = signature(fn)

        @wraps(fn)
        async def wrapped(*args, **kwargs):
            bound = sig.bind(*args, **kwargs)
            value = bound.arguments.get(argument)
            if value is None:
                return await fn(*args, **kwargs)
            options = {"user_id": bound.arguments.get("user_id"), "kp_id": bound.arguments.get("kp_id")}
            db = bound.arguments.get("db")
            try:
                if db is not None:
                    identity = await resource_trace(db, kind, value, **options)
                else:
                    from app.core.database import async_session_factory

                    async with async_session_factory() as session:
                        identity = await resource_trace(session, kind, value, **options)
            except TraceOwnershipError:
                # Preserve the service's ownership response, without attaching another owner's identity.
                with trace_scope(None):
                    return await fn(*args, **kwargs)
            # A child task can start before its newly created row commits. Its immutable
            # inherited identity already carries the owner; cold recovery resolves the persisted row.
            inherited = current_trace.get()
            if (
                identity is None
                and inherited
                and (options["user_id"] is None or str(options["user_id"]) == inherited.user_id)
            ):
                identity = inherited
            with trace_scope(identity):
                return await fn(*args, **kwargs)

        return wrapped

    return decorate


def lesson_creation(fn):
    """Allocate a durable lesson identity before requirement checks or automatic KP selection."""
    sig = signature(fn)

    @wraps(fn)
    async def wrapped(*args, **kwargs):
        values = sig.bind(*args, **kwargs).arguments
        user = values.get("user")
        uid = str(user.id if user is not None else values["user_id"])
        existing = current_trace.get()
        if existing and existing.user_id == uid and existing.trace_id.startswith(trace_id("lesson") + "."):
            return await fn(*args, **kwargs)
        with trace_scope(TraceContext(trace_id("lesson", uuid4()), uid)):
            return await fn(*args, **kwargs)

    return wrapped


def lesson_trace_key() -> UUID:
    identity = current_trace.get()
    return UUID(identity.trace_id.rsplit(".", 1)[1]) if identity else uuid4()
