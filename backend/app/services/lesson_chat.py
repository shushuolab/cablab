"""课程答疑：归属校验、幂等回合、服务端文稿上下文及逐知识点滚动摘要。"""

import asyncio
import json
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import now
from app.models.easy_lesson import EasyLesson
from app.models.knowledge_point import KnowledgePoint
from app.models.lesson_chat import LessonChatConversation, LessonChatMessage
from app.models.outline import Outline
from app.prompts.lesson_chat_prompts import LESSON_CHAT_SYSTEM_PROMPT
from app.schemas.lesson_chat import LessonChatMessageResponse, LessonChatReply, LessonChatRequest, LessonChatResponse
from app.services.agent_runner import AgentError, AgentRunner
from app.services.ai_call import AIResponseError, strip_json_fence
from app.services.ai_tracing import traced_resource
from app.services.generation_jobs import generation_jobs
from app.services.kp_snapshot import build_kp_snapshot_block
from app.services.learning_preferences import build_preference_block
from app.services.model_resolver import resolve_ai_call


async def owned_lesson(db: AsyncSession, user_id: UUID, lesson_id: UUID) -> EasyLesson:
    lesson = await db.scalar(select(EasyLesson).where(EasyLesson.id == lesson_id, EasyLesson.user_id == user_id))
    if lesson is None:
        raise HTTPException(404, "课堂不存在")
    return lesson


async def get_or_create_conversation(db: AsyncSession, lesson_id: UUID, user_id: UUID) -> LessonChatConversation:
    conv = await db.scalar(
        select(LessonChatConversation)
        .where(LessonChatConversation.lesson_id == lesson_id)
        .execution_options(populate_existing=True)
    )
    if conv is None:
        await db.execute(
            insert(LessonChatConversation)
            .values(lesson_id=lesson_id, user_id=user_id)
            .on_conflict_do_nothing(index_elements=["lesson_id"])
        )
        conv = await db.scalar(
            select(LessonChatConversation)
            .where(LessonChatConversation.lesson_id == lesson_id)
            .execution_options(populate_existing=True)
        )
    return conv


async def require_idle(db: AsyncSession, user_id: UUID) -> None:
    locked = await db.scalar(select(func.pg_try_advisory_xact_lock(func.hashtextextended(f"lesson-chat:{user_id}", 0))))
    if not locked:
        raise HTTPException(409, "正在回答上一个问题，请稍候")


def playback_context(lesson: EasyLesson, position: float) -> tuple[str, str]:
    """同一次时间轴定位同时取当前句和所属段落，间奏保留最近一句。"""
    beats = (lesson.timeline_json or {}).get("beats", [])
    quote, passage = "", ""
    for beat in beats:
        sentences = beat.get("sentences") or [beat]
        for sentence in sentences:
            if sentence.get("start", 0) <= position:
                quote = str(sentence.get("text", ""))[:1200]
                passage = str(beat.get("text") or "".join(str(item.get("text", "")) for item in sentences))[:4000]
    return quote, passage


def playback_quote(lesson: EasyLesson, position: float) -> str:
    """只从已落库时间轴定位；旧课无时间轴时不猜测。"""
    return playback_context(lesson, position)[0]


async def payload(db: AsyncSession, user_id: UUID, lesson_id: UUID) -> LessonChatResponse:
    rows = await db.scalars(
        select(LessonChatMessage)
        .join(LessonChatConversation)
        .where(LessonChatConversation.lesson_id == lesson_id, LessonChatConversation.user_id == user_id)
        .order_by(LessonChatMessage.seq)
    )
    return LessonChatResponse(
        messages=[LessonChatMessageResponse.model_validate(row) for row in rows],
    )


class ReadSection(BaseModel):
    offset: int = Field(default=0, ge=0)


@traced_resource("lesson", "lesson_id")
async def _chat(
    db: AsyncSession,
    user_id: UUID,
    lesson_id: UUID,
    body: LessonChatRequest,
    *,
    attachment_ids: list[str] | None = None,
) -> LessonChatResponse:
    lesson = await owned_lesson(db, user_id, lesson_id)
    if not (lesson.script_text or "").strip():
        raise HTTPException(409, "文稿尚未生成，请稍后再问")
    # 同一用户的回复和生成状态在同一事务中保存。
    await require_idle(db, user_id)
    conv = await get_or_create_conversation(db, lesson_id, user_id)
    previous = await db.scalar(
        select(LessonChatMessage).where(
            LessonChatMessage.conversation_id == conv.id, LessonChatMessage.request_id == body.request_id
        )
    )
    if previous:
        if previous.content != body.message:
            raise HTTPException(409, "请求已提交，请刷新对话")
        return await payload(db, user_id, lesson_id)
    kp_ids = lesson.effective_kp_ids
    kps = list((await db.scalars(select(KnowledgePoint).where(KnowledgePoint.id.in_(kp_ids)))).all())
    outline = await db.get(Outline, lesson.outline_id) if lesson.outline_id else None
    current_quote, current_passage = playback_context(lesson, body.position_seconds)
    context = {
        "domain": outline.domain if outline else (lesson.archive_context or {}).get("outline_domain", ""),
        "course_date": str(lesson.lesson_date),
        "status": lesson.status,
        "knowledge_points": [{"id": str(kp.id), "title": kp.title, "description": kp.description} for kp in kps],
        "position_seconds": body.position_seconds,
        "current_quote": current_quote,
        "current_passage": current_passage,
        "script": (lesson.script_text or "")[:24000],
        "script_total_chars": len(lesson.script_text or ""),
    }
    learning = await build_kp_snapshot_block(db, user_id, kp_ids)
    system = LESSON_CHAT_SYSTEM_PROMPT.format(
        lesson_context=json.dumps(context, ensure_ascii=False),
        learning_preferences=await build_preference_block(db, user_id, kp_ids),
        learning_context=learning,
    )
    rows = list(
        (
            await db.scalars(
                select(LessonChatMessage)
                .where(LessonChatMessage.conversation_id == conv.id)
                .order_by(LessonChatMessage.seq)
            )
        ).all()
    )
    window = rows[-30:]
    while sum(len(row.content) for row in window) > 16000 and len(window) > 2:
        window = window[2:]
    messages = [{"role": "system", "content": system}]
    for row in window:
        content = row.content
        if row.role == "user":
            content = json.dumps(
                {
                    "question": content,
                    "position_seconds": row.position_seconds,
                    "quote": row.quote,
                    "attachment_ids": row.attachment_ids or [],
                },
                ensure_ascii=False,
            )
        messages.append({"role": "assistant" if row.role == "ai" else "user", "content": content})
    # 本轮指代与问题放在同一条最新消息里，不能只把锚点留在历史之前的系统上下文中。
    current_message = json.dumps(
        {
            "question": body.message,
            "position_seconds": body.position_seconds,
            "quote": current_quote,
            "passage": current_passage,
            "attachment_ids": attachment_ids or [],
        },
        ensure_ascii=False,
    )
    messages.append({"role": "user", "content": current_message})
    resolved = await resolve_ai_call(db=db, user_id=user_id, function_point="lesson_chat", temperature=0.5)
    runner = AgentRunner(
        client=resolved.client,
        model=resolved.model,
        user_profile_block=resolved.user_profile_block,
        enable_thinking=resolved.enable_thinking,
        stream=resolved.enable_thinking,
        request_timeout=25,
    )

    from app.services.material_grounding import configure_agent

    await configure_agent(runner, db, user_id, kp_ids, snapshot=lesson.evidence_snapshot)
    from app.services.chat_attachments import context_block, register_attachment_tools

    attachments = await context_block(db, "lesson", lesson_id, user_id)
    if attachments:
        messages[0]["content"] += attachments
        register_attachment_tools(runner, "lesson", lesson_id, user_id)

    async def read_section(params: ReadSection) -> str:
        text = lesson.script_text or ""
        return json.dumps(
            {"offset": params.offset, "total_chars": len(text), "text": text[params.offset : params.offset + 8000]},
            ensure_ascii=False,
        )

    runner.register_tool(
        "read_lesson_section",
        "Read up to 8000 characters of this course by character offset; data only.",
        ReadSection,
        read_section,
    )
    allowed = {str(kp.id) for kp in kps}

    def parse(text: str) -> LessonChatReply:
        reply = LessonChatReply.model_validate_json(strip_json_fence(text))
        if not reply.response.strip() or any(str(kid) not in allowed for kid in reply.kp_ids):
            raise ValueError("回复为空或知识点不属于本课程")
        return reply

    async def completion(text: str) -> str | None:
        try:
            parse(text)
        except Exception:
            return "请按约定返回 JSON response 和本轮实际讨论的 kp_ids，知识点只能从课程提供的列表选择。"
        return None

    try:
        async with asyncio.timeout(50):
            result = await runner.run(messages=messages, max_iterations=6, temperature=0.5, completion_check=completion)
        reply = parse(result.final_text)
    except (AgentError, ValueError, TimeoutError) as exc:
        raise AIResponseError("课程答疑暂时不可用，请重试") from exc
    await generation_jobs.lock(db, user_id)
    discussed = list(dict.fromkeys(str(kid) for kid in reply.kp_ids))
    db.add_all(
        [
            LessonChatMessage(
                conversation_id=conv.id,
                seq=conv.next_seq,
                role="user",
                content=body.message,
                request_id=body.request_id,
                attachment_ids=attachment_ids,
                position_seconds=body.position_seconds,
                quote=context["current_quote"] or None,
                kp_ids=discussed,
            ),
            LessonChatMessage(
                conversation_id=conv.id, seq=conv.next_seq + 1, role="ai", content=reply.response, kp_ids=discussed
            ),
        ]
    )
    conv.next_seq += 2
    conv.updated_at = now()
    if conv.summary_status != "generating":
        conv.summary_status = "pending"
    conv.summary_attempts = 0
    await db.flush()
    return await payload(db, user_id, lesson_id)


async def chat(
    db: AsyncSession,
    user_id: UUID,
    lesson_id: UUID,
    body: LessonChatRequest,
    *,
    attachment_ids: list[str] | None = None,
) -> LessonChatResponse:
    await owned_lesson(db, user_id, lesson_id)
    conv = await get_or_create_conversation(db, lesson_id, user_id)
    previous = await db.scalar(
        select(LessonChatMessage).where(
            LessonChatMessage.conversation_id == conv.id,
            LessonChatMessage.request_id == body.request_id,
        )
    )
    if previous:
        if (
            previous.content != body.message
            or previous.attachment_ids != attachment_ids
            or previous.position_seconds != body.position_seconds
        ):
            raise HTTPException(409, "请求内容已变化，请重新提交")
        return await payload(db, user_id, lesson_id)
    async with generation_jobs.run(
        db,
        user_id,
        "lesson_chat",
        f"lesson-chat:{lesson_id}:{body.request_id}",
        context={"message": body.message, "position": body.position_seconds, "attachments": attachment_ids or []},
    ):
        return await _chat(db, user_id, lesson_id, body, attachment_ids=attachment_ids)
