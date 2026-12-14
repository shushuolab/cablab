"""目标删除先停止制作，再原子结算已交付部分并释放未交付预留。"""

from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import now
from app.core.database import async_session_factory
from app.models.debate import DebateMessage, DebateSession
from app.models.easy_lesson import EasyLesson
from app.models.generation import GenerationOperation
from app.models.guided_outline import GuidedDraftFile, GuidedOutlineDraft
from app.models.knowledge_card import KpKnowledgeCard
from app.models.knowledge_point import KnowledgePoint
from app.models.learning_material import LearningMaterial, MaterialWorkspace
from app.models.lesson_reservation import LessonReservation
from app.models.outline_edit import OutlineEdit
from app.models.question import Question
from app.services.generation_jobs import generation_jobs


async def stop_outline_work(user_id: UUID, outline_id: UUID) -> None:
    """使用现有停止协议，在删除事务开始前等待音频与图解写入退出。"""
    from app.services.easy_lesson_service import stop_lesson_preparation
    from app.services.lesson_visual import cancel_visual

    async with async_session_factory() as db:
        rows = (
            await db.execute(
                select(EasyLesson.id, EasyLesson.status, EasyLesson.visual_status).where(
                    EasyLesson.user_id == user_id,
                    EasyLesson.outline_id == outline_id,
                )
            )
        ).all()
    for identity, status, visual in rows:
        if status in ("preparing", "stopping"):
            await stop_lesson_preparation(user_id, identity)
        elif visual in ("queued", "generating"):
            await cancel_visual(user_id, identity)


async def release_outline(db: AsyncSession, user_id: UUID, outline_id: UUID) -> None:
    """调用者提交；整次删除与生成状态更新处在同一事务。"""
    await generation_jobs.lock(db, user_id)
    kp_ids = select(KnowledgePoint.id).where(KnowledgePoint.outline_id == outline_id)
    kp_strings = {str(i) for i in await db.scalars(kp_ids)}
    cards = (await db.scalars(select(KpKnowledgeCard).where(KpKnowledgeCard.kp_id.in_(kp_ids)))).all()
    edit_ids = select(OutlineEdit.id).where(OutlineEdit.outline_id == outline_id)
    from app.models.knowledge_card import CardChatConversation

    conversations = select(CardChatConversation.id).where(CardChatConversation.kp_id.in_(kp_ids))
    drafts = select(GuidedOutlineDraft.id).where(GuidedOutlineDraft.committed_outline_id == outline_id)
    from sqlalchemy import or_

    file_ids = set(
        str(i)
        for i in await db.scalars(
            select(GuidedDraftFile.id).where(
                or_(
                    GuidedDraftFile.outline_id == outline_id,
                    GuidedDraftFile.edit_id.in_(edit_ids),
                    GuidedDraftFile.card_conversation_id.in_(conversations),
                    GuidedDraftFile.draft_id.in_(drafts),
                )
            )
        )
    )
    material_ids = set(
        str(i)
        for i in await db.scalars(
            select(LearningMaterial.id)
            .join(MaterialWorkspace)
            .where(
                MaterialWorkspace.outline_id == outline_id,
            )
        )
    )
    reservations = (await db.scalars(select(LessonReservation).where(LessonReservation.outline_id == outline_id))).all()
    lesson_traces = {str(r.ai_trace_key) for r in reservations}
    debates = (await db.scalars(select(DebateSession).where(DebateSession.outline_id == outline_id))).all()
    debate_by_id = {str(row.id): row for row in debates}
    card_prefixes = tuple(f"knowledge-card:{row.id}:" for row in cards)
    operations = (
        await db.scalars(
            select(GenerationOperation).where(
                GenerationOperation.user_id == user_id,
                GenerationOperation.status == "reserved",
            )
        )
    ).all()
    for operation in operations:
        ctx = operation.context_json
        belongs = ctx.get("outline_id") == str(outline_id) or ctx.get("kp_id") in kp_strings
        belongs = belongs or ctx.get("file_id") in file_ids or ctx.get("material_id") in material_ids
        belongs = belongs or operation.request_key.startswith(card_prefixes)
        belongs = belongs or any(
            operation.request_key.startswith(f"lesson-{part}:{trace}")
            for trace in lesson_traces
            for part in ("audio", "visual")
        )
        debate = debate_by_id.get(ctx.get("session_id")) if operation.feature.startswith("debate_") else None
        belongs = belongs or debate is not None
        if not belongs:
            continue
        delivered = False
        if debate and operation.feature == "debate_match":
            replies = await db.scalar(
                select(func.count())
                .select_from(DebateMessage)
                .where(
                    DebateMessage.session_id == debate.id,
                    DebateMessage.origin == "opponent",
                )
            )
            if (replies or 0) > 0 or debate.assists_used > 0:
                delivered = True
        await generation_jobs.finalize(db, user_id, operation.id, cancelled=not delivered)
        if operation.feature in ("exercise", "question_regen"):
            question = await db.scalar(select(Question).where(Question.generation_operation_id == operation.id))
            if question is not None:
                question.superseded = True
    for debate in debates:
        if debate.status in ("preparing", "ready", "active"):
            debate.status, debate.phase = "finished", "complete"
            debate.finish_reason, debate.ended_at = "goal_deleted", now()
            debate.pending_request = None
            debate.revision += 1
