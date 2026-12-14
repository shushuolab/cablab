"""课程答疑增量摘要：静默收口、逐知识点沉淀、生成期间新消息竞态复核。"""

import json
import logging
from datetime import timedelta
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import now
from app.core.config import get_settings
from app.models.knowledge_point import KnowledgePoint
from app.models.lesson_chat import LessonChatConversation, LessonChatMessage, LessonChatSummary
from app.prompts.lesson_chat_prompts import LESSON_CHAT_DIGEST_PROMPT
from app.schemas.lesson_chat import LessonChatDigest
from app.services.ai_call import resolve_and_call_ai_json
from app.services.ai_tracing import traced_resource
from app.services.kp_snapshot import mark_snapshot_dirty

logger = logging.getLogger(__name__)


def admit_turns(rows: list[LessonChatMessage], budget: int = 24000) -> tuple[list[LessonChatMessage], bool]:
    """完整回合准入，不切断问答对；剩余内容交给下轮，水位只推进到已消化处。"""
    kept = []
    size = 0
    for i in range(0, len(rows), 2):
        pair = rows[i : i + 2]
        cost = sum(len(row.content) + len(row.quote or "") for row in pair)
        if kept and size + cost > budget:
            break
        kept.extend(pair)
        size += cost
        if len(kept) >= 40:
            break
    return kept, len(kept) < len(rows)


@traced_resource("lesson_conversation", "conv")
async def generate_digest(db: AsyncSession, conv: LessonChatConversation) -> tuple[LessonChatDigest, int, bool]:
    rows = list(
        (
            await db.scalars(
                select(LessonChatMessage)
                .where(LessonChatMessage.conversation_id == conv.id, LessonChatMessage.seq > conv.summary_upto_seq)
                .order_by(LessonChatMessage.seq)
            )
        ).all()
    )
    kept, truncated = admit_turns(rows)
    if not kept:
        return LessonChatDigest(summaries=[]), conv.summary_upto_seq, False
    tagged = {UUID(kid) for row in kept for kid in row.kp_ids}
    kps = list((await db.scalars(select(KnowledgePoint).where(KnowledgePoint.id.in_(tagged)))).all())
    expected = {kp.id for kp in kps}
    if not expected:
        return LessonChatDigest(summaries=[]), kept[-1].seq, truncated
    previous = list(
        (
            await db.scalars(
                select(LessonChatSummary).where(
                    LessonChatSummary.conversation_id == conv.id, LessonChatSummary.kp_id.in_(expected)
                )
            )
        ).all()
    )
    material = {
        "knowledge_points": [{"id": str(kp.id), "title": kp.title, "description": kp.description} for kp in kps],
        "previous_summaries": [{"kp_id": str(row.kp_id), "summary": row.summary} for row in previous],
        "new_messages": [
            {"role": row.role, "text": row.content, "quote": row.quote, "kp_ids": row.kp_ids} for row in kept
        ],
    }
    digest = await resolve_and_call_ai_json(
        db=db,
        user_id=conv.user_id,
        function_point="lesson_chat_summary",
        temperature=0.3,
        messages=[
            {
                "role": "system",
                "content": LESSON_CHAT_DIGEST_PROMPT.format(material=json.dumps(material, ensure_ascii=False)),
            }
        ],
        schema=LessonChatDigest,
    )
    ids = [item.kp_id for item in digest.summaries]
    if set(ids) != expected or len(ids) != len(expected) or any(not item.summary.strip() for item in digest.summaries):
        raise ValueError("课程答疑摘要的知识点集合不匹配")
    return digest, kept[-1].seq, truncated


async def run_lesson_chat_summaries(db: AsyncSession) -> int:
    settings = get_settings()
    cutoff = now() - timedelta(minutes=settings.lesson_chat_summary_idle_minutes)
    has_new = (
        select(LessonChatMessage.id)
        .where(
            LessonChatMessage.conversation_id == LessonChatConversation.id,
            LessonChatMessage.seq > LessonChatConversation.summary_upto_seq,
        )
        .exists()
    )
    ids = list(
        (
            await db.scalars(
                select(LessonChatConversation.id)
                .where(
                    LessonChatConversation.updated_at < cutoff,
                    LessonChatConversation.summary_status.in_(["pending", "failed"]),
                    LessonChatConversation.summary_attempts < settings.content_summary_max_attempts,
                    has_new,
                )
                .order_by(LessonChatConversation.updated_at)
            )
        ).all()
    )
    done = 0
    for cid in ids:
        conv = await db.scalar(
            select(LessonChatConversation)
            .where(LessonChatConversation.id == cid)
            .with_for_update(skip_locked=True)
            .execution_options(populate_existing=True)
        )
        if conv is None or conv.summary_status not in ("pending", "failed") or conv.updated_at >= cutoff:
            continue
        conv.summary_status = "generating"
        conv.summary_attempts += 1
        await db.commit()
        await db.refresh(conv)
        claimed_at = conv.updated_at
        try:
            digest, watermark, truncated = await generate_digest(db, conv)
        except Exception:
            logger.exception("课程答疑摘要失败: conversation=%s", cid)
            await db.rollback()
            conv = await db.scalar(
                select(LessonChatConversation)
                .where(LessonChatConversation.id == cid)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            if conv:
                conv.summary_status = "failed" if conv.updated_at == claimed_at else "pending"
                await db.commit()
            continue
        conv = await db.scalar(
            select(LessonChatConversation)
            .where(LessonChatConversation.id == cid)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if conv is None:
            await db.rollback()
            continue
        if conv.updated_at != claimed_at:
            conv.summary_status = "pending"
            await db.commit()
            continue
        for item in digest.summaries:
            await db.execute(
                insert(LessonChatSummary)
                .values(conversation_id=cid, kp_id=item.kp_id, summary=item.summary, summary_generated_at=now())
                .on_conflict_do_update(
                    constraint="uq_lesson_chat_summary_kp",
                    set_={"summary": item.summary, "summary_generated_at": now()},
                )
            )
            await mark_snapshot_dirty(db, conv.user_id, item.kp_id)
        conv.summary_upto_seq = watermark
        conv.summary_status = "pending" if truncated else "ready"
        if truncated:
            conv.summary_attempts = 0
        await db.commit()
        done += 1
    return done
