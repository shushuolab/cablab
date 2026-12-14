"""账号注销服务。

删除用户账号及其全部关联数据(自底向上, 单事务)。
"""

import logging

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.dispute import Dispute
from app.models.easy_lesson import EasyLesson
from app.models.knowledge_card import CardChatConversation, KpKnowledgeCard
from app.models.kp_snapshot import KpLearningSnapshot
from app.models.lesson_reservation import LessonReservation
from app.models.outline import Outline
from app.models.question import Question
from app.models.response import Response
from app.models.review_schedule import ReviewSchedule
from app.models.session import Session
from app.models.user import User
from app.services.guided_outline_service import delete_guided_draft_data_by_user
from app.services.outline_service import delete_outline
from app.services.storage import get_storage_backend
from app.services.token_service import revoke_all_user_tokens
from app.services.voice_chat_service import delete_voice_chat_data_by_user

logger = logging.getLogger(__name__)


async def delete_account(db: AsyncSession, user: User) -> None:
    """Delete the user account and all associated data.

    Deletion order (bottom-up to avoid FK violations):
    1. Outlines — reuses delete_outline cascade (questions, sessions, responses,
       disputes, easy lessons + audio files, review schedules, plans, KPs).
    2. Defensive sweeps for user-scoped leftovers (sessions, review schedules,
       easy lessons + audio, voice chat sessions/messages).
    3. Revoke refresh tokens, then delete the user row.

    Does not commit; the caller commits the transaction.
    """
    user_id = user.id
    from app.services.generation_jobs import generation_jobs

    await generation_jobs.lock(db, user_id)

    # Persist cleanup keys before owner rows cascade away (including card/edit attachments).
    from app.services.attachment_processing import purge_files_for_user

    await purge_files_for_user(db, user_id)

    # Step 1: cascade-delete every outline
    result = await db.execute(select(Outline.id).where(Outline.user_id == user_id))
    outline_ids = [row[0] for row in result.all()]
    for outline_id in outline_ids:
        await delete_outline(db, outline_id, user_id, preserve_history=False)

    # Step 2: defensive sweeps for user-scoped leftovers
    # Lesson reservations (delete_outline already removed outline-scoped ones; this is a safety net)
    await db.execute(delete(LessonReservation).where(LessonReservation.user_id == user_id))

    # Voice chat sessions + messages (delete_outline already removed outline-scoped ones; safety net)
    await delete_voice_chat_data_by_user(db, user_id)

    # Guided outline drafts + messages (messages go via DB-level ON DELETE CASCADE)
    await delete_guided_draft_data_by_user(db, user_id)

    session_result = await db.execute(select(Session.id).where(Session.user_id == user_id))
    session_ids = [row[0] for row in session_result.all()]
    if session_ids:
        # Previously deleted targets left historical questions attached to these sessions.
        question_ids = list(
            (await db.execute(select(Response.question_id).where(Response.session_id.in_(session_ids)))).scalars()
        )
        response_ids = select(Response.id).where(Response.session_id.in_(session_ids))
        await db.execute(delete(Dispute).where(Dispute.response_id.in_(response_ids)))
        await db.execute(delete(Response).where(Response.session_id.in_(session_ids)))
        await db.execute(
            update(Session)
            .where(Session.id.in_(session_ids))
            .values(current_question_id=None, pre_generated_question_id=None)
        )
        await db.execute(delete(Session).where(Session.id.in_(session_ids)))
        await db.execute(delete(Question).where(Question.id.in_(question_ids)))

    # Also remove generated historical questions that never received an answer.
    await db.execute(delete(Question).where(Question.archive_context["user_id"].as_string() == str(user_id)))

    lesson_result = await db.execute(select(EasyLesson).where(EasyLesson.user_id == user_id))
    lessons = lesson_result.scalars().all()
    if lessons:
        audio_storage = get_storage_backend()
        for lesson in lessons:
            from app.services.lesson_visual import purge_visual_assets

            await purge_visual_assets(db, lesson)
            lesson_id, audio_filename = lesson.id, lesson.audio_filename
            if audio_filename:
                try:
                    await audio_storage.delete(audio_filename)
                    await audio_storage.delete(f"{audio_filename}.done")
                except Exception:
                    logger.warning("Failed to delete easy lesson audio (continuing): %s", lesson_id, exc_info=True)
        await db.execute(delete(EasyLesson).where(EasyLesson.user_id == user_id))

    await db.execute(delete(ReviewSchedule).where(ReviewSchedule.user_id == user_id))
    # kp_learning_snapshots: kp_id FK 带 ON DELETE CASCADE (delete_outline 已级联); 用户级兜底
    await db.execute(delete(KpLearningSnapshot).where(KpLearningSnapshot.user_id == user_id))
    # 知识卡/卡片对话: 同上 kp_id FK 级联, 用户级兜底防孤儿 (消息行随对话级联)
    await db.execute(delete(KpKnowledgeCard).where(KpKnowledgeCard.user_id == user_id))
    await db.execute(delete(CardChatConversation).where(CardChatConversation.user_id == user_id))

    # Step 3: revoke refresh tokens and delete the user row
    await revoke_all_user_tokens(db, user_id)
    await db.delete(user)

    logger.info("账号已注销: user_id=%s, outlines=%d", user_id, len(outline_ids))
