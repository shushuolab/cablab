"""对答如流(语音对话)持久化服务。

负责语音对话会话与原始消息的入库:
- create_voice_chat_session: WebSocket 连接建立后创建会话行
- append_voice_chat_message: 每轮对话把 ASR 文本 / AI 回复逐条入库
- end_voice_chat_session: 连接断开时收敛会话 (无消息则删除, 否则标记 ended)
- build_dialogue_text: 把会话消息渲染为摘要用对话文本

所有函数使用独立 DB session, 尽力而为: 持久化失败只记日志,
绝不阻断语音对话本身。会话结束后由 content_summary 定时任务生成摘要。
"""

import logging
from uuid import UUID

from sqlalchemy import case, delete, func, select

from app.core.clock import now as clock_now
from app.core.database import async_session_factory
from app.models.voice_chat import VoiceChatMessage, VoiceChatSession

logger = logging.getLogger(__name__)

_VALID_STYLES = ("buddy", "mentor")


async def create_voice_chat_session(
    user_id: UUID,
    outline_id: UUID,
    kp_id: UUID,
    style: str = "buddy",
) -> UUID | None:
    """创建语音对话会话行, 返回会话 ID; 失败返回 None (后续持久化跳过)。"""
    if style not in _VALID_STYLES:
        style = "buddy"
    try:
        async with async_session_factory() as db:
            from app.services.material_grounding import load_context

            evidence = await load_context(db, user_id, kp_id)
            if evidence:
                evidence.prompt()
            session = VoiceChatSession(
                user_id=user_id,
                outline_id=outline_id,
                kp_id=kp_id,
                style=style,
                evidence_snapshot=evidence.snapshot() if evidence else None,
                status="active",
            )
            db.add(session)
            await db.commit()
            logger.info("语音对话会话已入库: session=%s, user=%s, kp=%s, style=%s", session.id, user_id, kp_id, style)
            return session.id
    except Exception:
        logger.exception("语音对话会话入库失败: user=%s, kp=%s", user_id, kp_id)
        return None


async def append_voice_chat_message(
    chat_session_id: UUID,
    turn_index: int,
    role: str,
    content: str,
) -> None:
    """追加一条原始对话消息 (role: user / assistant)。失败只记日志。"""
    try:
        async with async_session_factory() as db:
            db.add(
                VoiceChatMessage(
                    session_id=chat_session_id,
                    turn_index=turn_index,
                    role=role,
                    content=content,
                )
            )
            if role == "assistant":
                session = await db.get(VoiceChatSession, chat_session_id)
                if session is not None and session.kp_id is not None:
                    from app.services.learning import record_exposure

                    await record_exposure(db, session.user_id, session.kp_id, f"voice:{chat_session_id}:{turn_index}")
            await db.commit()
    except Exception:
        logger.exception("语音对话消息入库失败: session=%s, turn=%d, role=%s", chat_session_id, turn_index, role)


async def end_voice_chat_session(chat_session_id: UUID | None, turn_count: int) -> None:
    """收敛语音对话会话: 无任何消息则删除空会话, 否则标记 ended 供摘要任务处理。"""
    if chat_session_id is None:
        return
    try:
        async with async_session_factory() as db:
            session = await db.get(VoiceChatSession, chat_session_id)
            if session is None:
                return
            count_result = await db.execute(
                select(func.count(VoiceChatMessage.id)).where(VoiceChatMessage.session_id == chat_session_id)
            )
            message_count = count_result.scalar() or 0
            if message_count == 0:
                # 空会话 (连接后立即断开/全部轮次失败): 无原始文本可保存, 直接删除
                await db.delete(session)
                await db.commit()
                logger.info("语音对话空会话已删除: session=%s", chat_session_id)
                return
            if session.status != "ended":
                session.status = "ended"
                session.ended_at = clock_now()
                session.turn_count = turn_count
                await db.commit()
                logger.info(
                    "语音对话会话已结束: session=%s, 轮数=%d, 消息数=%d",
                    chat_session_id,
                    turn_count,
                    message_count,
                )
    except Exception:
        logger.exception("语音对话会话收敛失败: session=%s", chat_session_id)


async def build_dialogue_text(db, chat_session_id: UUID, *, max_chars_per_message: int = 500) -> str:
    """把会话全部消息渲染为 "User: ... / Assistant: ..." 形式的对话文本 (摘要输入)。

    按 (turn_index, 角色, created_at) 排序: 同一轮内 user 恒在 assistant 前,
    不依赖插入时间; 单条消息超长时截断。
    """
    role_order = case((VoiceChatMessage.role == "user", 0), else_=1)
    result = await db.execute(
        select(VoiceChatMessage)
        .where(VoiceChatMessage.session_id == chat_session_id)
        .order_by(VoiceChatMessage.turn_index, role_order, VoiceChatMessage.created_at)
    )
    messages = result.scalars().all()
    lines: list[str] = []
    for msg in messages:
        speaker = "User" if msg.role == "user" else "Assistant"
        text = (msg.content or "").strip()
        if len(text) > max_chars_per_message:
            text = text[:max_chars_per_message] + "..."
        lines.append(f"{speaker}: {text}")
    return "\n".join(lines)


async def delete_voice_chat_data_by_outline(db, outline_id: UUID) -> None:
    """删除某大纲下全部语音对话会话及消息 (delete_outline 级联用, 不提交)。"""
    session_ids = select(VoiceChatSession.id).where(VoiceChatSession.outline_id == outline_id)
    await db.execute(delete(VoiceChatMessage).where(VoiceChatMessage.session_id.in_(session_ids)))
    await db.execute(delete(VoiceChatSession).where(VoiceChatSession.outline_id == outline_id))


async def delete_voice_chat_data_by_user(db, user_id: UUID) -> None:
    """删除某用户全部语音对话会话及消息 (账号注销兜底用, 不提交)。"""
    session_ids = select(VoiceChatSession.id).where(VoiceChatSession.user_id == user_id)
    await db.execute(delete(VoiceChatMessage).where(VoiceChatMessage.session_id.in_(session_ids)))
    await db.execute(delete(VoiceChatSession).where(VoiceChatSession.user_id == user_id))


async def persist_voice_reply(db, chat_session_id: UUID, turn_index: int, content: str) -> None:
    """回复与生成状态在同一事务内写入；提交后才向客户端发布。"""
    session = await db.get(VoiceChatSession, chat_session_id)
    if session is None:
        raise ValueError("对话已结束")
    db.add(VoiceChatMessage(session_id=chat_session_id, turn_index=turn_index, role="assistant", content=content))
    if session.kp_id is not None:
        from app.services.learning import record_exposure

        await record_exposure(db, session.user_id, session.kp_id, f"voice:{chat_session_id}:{turn_index}")
    await db.flush()
