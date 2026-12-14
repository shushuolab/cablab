"""事务内采集新增表达；不扫描旧数据、不调用模型。

挂在 ORM flush 上统一覆盖普通会话和独立语音会话。只观察新增消息或被修改的
特定属性，材料外键仅指向用户，目标删除/原文清理不影响队列。
"""

import hashlib
import json
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import event, inspect, select
from sqlalchemy.dialects.postgresql import Insert, insert
from sqlalchemy.orm import Session

from app.core.clock import local_date_of, now
from app.core.config import get_settings
from app.models.dispute import Dispute
from app.models.easy_lesson import EasyLesson
from app.models.guided_outline import GuidedOutlineDraft, GuidedOutlineMessage
from app.models.knowledge_card import CardChatConversation, CardChatMessage
from app.models.knowledge_point import KnowledgePoint
from app.models.lesson_chat import LessonChatConversation, LessonChatMessage
from app.models.lesson_reservation import LessonReservation
from app.models.outline import Outline
from app.models.outline_edit import OutlineEdit
from app.models.response import Response
from app.models.session import Session as LearningSession
from app.models.user_profile import UserProfileMaterial
from app.models.voice_chat import VoiceChatMessage, VoiceChatSession


def fingerprint(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def enqueue(
    user_id: UUID,
    source: str,
    source_id: Any,
    key: str,
    content: str,
    scope: str,
    context: str = "",
    *,
    behavior: bool = False,
) -> Insert:
    """同步 ORM flush 内与异步服务均可通过各自 session.execute 使用的写入语句。"""
    return (
        insert(UserProfileMaterial)
        .values(
            id=uuid4(),
            user_id=user_id,
            source=source,
            source_id=str(source_id),
            dedupe_key=fingerprint(f"{user_id}:{source}:{source_id}:{key}"),
            content=content,
            context=context,
            scope=scope,
            status="behavior" if behavior else "pending",
            offset=0,
            created_at=now(),
            updated_at=now(),
        )
        .on_conflict_do_nothing(index_elements=["dedupe_key"])
    )


def _find(db: Session, cls: type, key: UUID | None) -> Any:
    if key is None:
        return None
    for row in db.new:
        if isinstance(row, cls) and row.id == key:
            return row
    return db.get(cls, key)


def _old(db: Session, obj: Any, field: str) -> Any:
    if obj in db.new:
        return None
    state = inspect(obj)
    history = state.attrs[field].history
    if not history.has_changes():
        return getattr(obj, field)
    if history.deleted:
        return history.deleted[0]
    return db.execute(select(getattr(type(obj), field)).where(type(obj).id == obj.id)).scalar_one_or_none()


def _context(messages: list[dict]) -> str:
    return json.dumps(messages[-4:], ensure_ascii=False, default=str)[-2000:]


def _record(
    db: Session,
    user_id: UUID | None,
    obj: Any,
    source: str,
    key: str,
    text: str | None,
    scope: str,
    context: str = "",
    *,
    behavior: bool = False,
    source_id: UUID | None = None,
) -> None:
    if not user_id or not text:
        return
    if obj.id is None:
        obj.id = uuid4()
    db.execute(enqueue(user_id, source, source_id or obj.id, key, text, scope, context, behavior=behavior))


def _behavior(db: Session, obj: Any, user_id: UUID, kind: str, **values: Any) -> None:
    moment = now()
    content = json.dumps(
        {
            "kind": kind,
            "date": local_date_of(moment).isoformat(),
            "hour": moment.astimezone(ZoneInfo(get_settings().default_timezone)).hour,
            **values,
        }
    )
    _record(db, user_id, obj, "behavior", kind, content, "objective activity", behavior=True)


@event.listens_for(Session, "before_flush")
def capture_profile_materials(db: Session, flush_context: Any, instances: Any) -> None:
    if not get_settings().user_profile_capture_enabled:
        return
    for obj in list(db.new) + list(db.dirty):
        if obj in db.deleted:
            continue
        if isinstance(obj, GuidedOutlineMessage) and obj in db.new and obj.role == "user":
            draft = _find(db, GuidedOutlineDraft, obj.draft_id)
            if draft:
                previous = (
                    db.execute(
                        select(GuidedOutlineMessage)
                        .where(
                            GuidedOutlineMessage.draft_id == obj.draft_id,
                            GuidedOutlineMessage.seq < obj.seq,
                        )
                        .order_by(GuidedOutlineMessage.seq.desc())
                        .limit(4)
                    )
                    .scalars()
                    .all()
                )
                _record(
                    db,
                    draft.user_id,
                    obj,
                    "guided_chat",
                    str(obj.seq),
                    obj.content,
                    f"goal creation: {obj.draft_id}",
                    _context([{"role": m.role, "content": m.content} for m in reversed(previous)]),
                    source_id=draft.id,
                )
        elif isinstance(obj, LessonChatMessage) and obj in db.new and obj.role == "user":
            conv = _find(db, LessonChatConversation, obj.conversation_id)
            if conv:
                previous = list(
                    db.scalars(
                        select(LessonChatMessage)
                        .where(LessonChatMessage.conversation_id == conv.id, LessonChatMessage.seq < obj.seq)
                        .order_by(LessonChatMessage.seq.desc())
                        .limit(4)
                    ).all()
                )
                _record(
                    db,
                    conv.user_id,
                    obj,
                    "lesson_chat",
                    str(obj.seq),
                    obj.content,
                    f"course discussion: {conv.lesson_id}; kp_ids={obj.kp_ids}",
                    _context([{"role": m.role, "content": m.content} for m in reversed(previous)]),
                    source_id=conv.id,
                )
        elif isinstance(obj, CardChatMessage) and obj in db.new and obj.role == "user":
            conv = _find(db, CardChatConversation, obj.conversation_id)
            if conv:
                previous = (
                    db.execute(
                        select(CardChatMessage)
                        .where(
                            CardChatMessage.conversation_id == conv.id,
                            CardChatMessage.seq > conv.cleared_upto_seq,
                            CardChatMessage.seq < obj.seq,
                        )
                        .order_by(CardChatMessage.seq.desc())
                        .limit(4)
                    )
                    .scalars()
                    .all()
                )
                _record(
                    db,
                    conv.user_id,
                    obj,
                    "card_chat",
                    str(obj.seq),
                    obj.content,
                    f"knowledge point: {conv.kp_id}",
                    _context([{"role": m.role, "content": m.content} for m in reversed(previous)]),
                    source_id=conv.id,
                )
        elif isinstance(obj, VoiceChatMessage) and obj in db.new and obj.role == "user":
            conv = _find(db, VoiceChatSession, obj.session_id)
            if conv:
                previous = (
                    db.execute(
                        select(VoiceChatMessage)
                        .where(
                            VoiceChatMessage.session_id == conv.id,
                            VoiceChatMessage.turn_index < obj.turn_index,
                        )
                        .order_by(VoiceChatMessage.turn_index.desc())
                        .limit(4)
                    )
                    .scalars()
                    .all()
                )
                _record(
                    db,
                    conv.user_id,
                    obj,
                    "voice_chat",
                    str(obj.turn_index),
                    obj.content,
                    f"knowledge point: {conv.kp_id}",
                    _context([{"role": m.role, "content": m.content} for m in reversed(previous)]),
                    source_id=conv.id,
                )
        elif isinstance(obj, (OutlineEdit, Dispute)):
            field = "messages" if isinstance(obj, OutlineEdit) else "dialogue_json"
            if obj not in db.new and not inspect(obj).attrs[field].history.has_changes():
                continue
            old = _old(db, obj, field) or []
            messages = getattr(obj, field) or []
            if isinstance(obj, OutlineEdit):
                owner = _find(db, Outline, obj.outline_id)
                user_id = owner.user_id if owner else None
                scope = f"goal adjustment: {obj.outline_id}"
                source = "outline_edit"
            else:
                response = _find(db, Response, obj.response_id)
                owner = _find(db, LearningSession, response.session_id) if response else None
                user_id = owner.user_id if owner else None
                scope = f"question: {response.question_id}" if response else "question"
                source = "dispute"
            for index, message in enumerate(messages[len(old) :], start=len(old)):
                if message.get("role") != "user":
                    continue
                # 新 JSON 消息补稳定标识；由本次 flush 随业务列一起持久化。
                message.setdefault("id", str(uuid4()))
                _record(
                    db,
                    user_id,
                    obj,
                    source,
                    message["id"],
                    message.get("content", ""),
                    scope,
                    _context(messages[max(0, index - 4) : index]),
                )
        elif isinstance(obj, GuidedOutlineDraft):
            # 只采集用户修改的偏好/知识点备注，不采集 AI 生成的正文、备注和文件。
            for field in ("preferences_json", "chapters_json"):
                if obj not in db.new and not inspect(obj).attrs[field].history.has_changes():
                    continue
                value = getattr(obj, field)
                if field == "chapters_json":
                    old_notes = {
                        k.get("id"): k.get("user_note")
                        for ch in (_old(db, obj, field) or [])
                        for k in ch.get("knowledge_points", [])
                    }
                    value = [
                        {"kp": k.get("id"), "user_note": k.get("user_note")}
                        for ch in (value or [])
                        for k in ch.get("knowledge_points", [])
                        if k.get("user_note") and k.get("user_note") != old_notes.get(k.get("id"))
                    ]
                if value:
                    text = json.dumps(value, ensure_ascii=False)
                    _record(
                        db,
                        obj.user_id,
                        obj,
                        "goal_preferences",
                        fingerprint(text + str(now())),
                        text,
                        f"this goal only: {obj.id}",
                    )
        elif isinstance(obj, KnowledgePoint) and obj not in db.new:
            if inspect(obj).attrs.user_note.history.has_changes():
                owner = _find(db, Outline, obj.outline_id)
                _record(
                    db,
                    owner.user_id if owner else None,
                    obj,
                    "kp_note",
                    str(uuid4()),
                    obj.user_note or "用户撤回了该知识点备注。",
                    f"this knowledge point only: {obj.id}",
                )
        elif isinstance(obj, LessonReservation):
            if obj in db.new or inspect(obj).attrs.requirements.history.has_changes():
                _record(
                    db,
                    obj.user_id,
                    obj,
                    "lesson_requirement",
                    str(uuid4()),
                    obj.requirements,
                    f"this lesson only; goal={obj.outline_id}, kp={obj.kp_id}",
                )
        elif isinstance(obj, Response) and obj in db.new:
            owner = _find(db, LearningSession, obj.session_id)
            if owner:
                _behavior(db, obj, owner.user_id, "answer", seconds=obj.engagement_seconds or 0)
        elif isinstance(obj, LearningSession) and obj.status == "completed":
            if obj in db.new or _old(db, obj, "status") != "completed":
                _behavior(db, obj, obj.user_id, "session_completed")
        elif isinstance(obj, EasyLesson) and obj.listened_at:
            if obj in db.new or _old(db, obj, "listened_at") is None:
                _behavior(db, obj, obj.user_id, "lesson_listened")
