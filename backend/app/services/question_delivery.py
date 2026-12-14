"""每道题有独立的生成记录，向学习会话交付时标记完成。

独立的事务 advisory lock 只互斥同一学习会话的生成任务。
模型期间生成请求事务已经提交，取消或连接关闭会自动释放此任务互斥锁。
"""

import asyncio
from contextlib import asynccontextmanager
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import async_session_factory
from app.core.generation_context import use_generation_operation
from app.models.generation import GenerationOperation
from app.models.question import Question
from app.models.session import Session
from app.services import question_generator
from app.services.generation_jobs import generation_jobs


class QuestionGenerationBusyError(Exception):
    pass


@asynccontextmanager
async def generation_lock(session_id: UUID):
    async with async_session_factory() as guard:
        acquired = await guard.scalar(
            select(
                func.pg_try_advisory_xact_lock(
                    func.hashtextextended(f"question:{session_id}", 903716),
                )
            )
        )
        if not acquired:
            raise QuestionGenerationBusyError()
        try:
            yield
        finally:
            await guard.rollback()


async def generation_running(session_id: UUID) -> bool:
    try:
        async with generation_lock(session_id):
            return False
    except QuestionGenerationBusyError:
        return True


async def _publish(db: AsyncSession, user_id: UUID, session_id: UUID, index: int, question: Question) -> None:
    await generation_jobs.lock(db, user_id)
    session = await db.get(Session, session_id, populate_existing=True)
    if session is None or session.user_id != user_id or session.status != "in_progress":
        raise ValueError("本次学习已结束")
    session.question_slots = {**(session.question_slots or {}), str(index): str(question.id)}
    if session.current_index == index:
        session.current_question_id = question.id
    if question.generation_operation_id:
        await generation_jobs.finalize(db, user_id, question.generation_operation_id)
    await db.commit()


async def generate_question(
    db: AsyncSession,
    kp_id: UUID,
    user_id: UUID,
    strategy: dict | None = None,
    *,
    session_id: UUID,
    generation_index: int | None = None,
    activity_key: str | None = None,
    review_strength: float | None = None,
    prefetch: bool = False,
    repair: bool = False,
    request_id: UUID | None = None,
    replace_question_id: UUID | None = None,
) -> Question:
    # 制作锁使用独立连接，先结束调用者事务并释放连接。
    await db.commit()
    async with generation_lock(session_id):
        session = await db.get(Session, session_id, populate_existing=True)
        if session is None or session.user_id != user_id or session.status != "in_progress":
            raise ValueError("本次学习已结束")
        index = session.current_index if generation_index is None else generation_index
        if index >= len(session.kp_queue or []) or UUID(str(session.kp_queue[index])) != kp_id:
            raise ValueError("学习内容已更新，请重新打开")
        feature = "question_regen" if replace_question_id is not None else "exercise"
        key = f"exercise:{session_id}:{index}" if request_id is None else f"question-request:{session_id}:{request_id}"
        context = {
            "session_id": str(session_id),
            "index": index,
            "kp_id": str(kp_id),
            "replace_question_id": str(replace_question_id) if replace_question_id else None,
            "outline_id": str(
                await db.scalar(
                    select(question_generator.KnowledgePoint.outline_id).where(
                        question_generator.KnowledgePoint.id == kp_id
                    )
                )
            ),
        }
        previous = await generation_jobs.resource_operations(db, user_id, key)
        accepted = next((op for op in previous if op.status in ("reserved", "settled")), None)
        if accepted is not None and accepted.context_json != context:
            raise ValueError("请求内容已变化，请重新提交")
        existing = (
            await db.scalar(
                select(Question).where(
                    Question.generation_operation_id == accepted.id,
                    Question.superseded.is_(False),
                )
            )
            if accepted
            else None
        )
        if existing is not None and not repair:
            if not prefetch and accepted.status == "reserved":
                await _publish(db, user_id, session_id, index, existing)
            return existing
        if replace_question_id is not None and session.current_question_id != replace_question_id:
            raise ValueError("当前题目已更新，请刷新后重试")
        if existing is not None and repair:
            await generation_jobs.lock(db, user_id)
            await db.refresh(accepted)
            if accepted.status != "reserved":
                return existing
            existing.superseded = True
            existing.generation_operation_id = None
            await db.commit()
        if accepted is None:
            accepted = await generation_jobs.reserve_attempt(db, user_id, feature, key, context=context)
        if accepted.status != "reserved":
            raise ValueError("本次题目已完成，请刷新查看")
        operation_id = accepted.id
        await db.commit()
        try:
            with use_generation_operation(user_id=user_id, operation_id=operation_id):
                question = await question_generator.generate_question(
                    db,
                    kp_id,
                    user_id,
                    strategy,
                    activity_key=activity_key,
                    session_id=session_id,
                    review_strength=review_strength,
                    generation_operation_id=operation_id,
                )
            if prefetch:
                await db.commit()
            else:
                await _publish(db, user_id, session_id, index, question)
            return question
        except BaseException as exc:
            await generation_jobs.rollback_and_release(
                db, user_id, operation_id, failed=not isinstance(exc, asyncio.CancelledError)
            )
            raise


async def release_unseen(db: AsyncSession, user_id: UUID, session_id: UUID) -> None:
    await generation_jobs.lock(db, user_id)
    operations = (
        await db.scalars(
            select(GenerationOperation).where(
                GenerationOperation.user_id == user_id,
                GenerationOperation.status == "reserved",
                GenerationOperation.feature.in_(("exercise", "question_regen")),
                GenerationOperation.context_json["session_id"].as_string() == str(session_id),
            )
        )
    ).all()
    for operation in operations:
        question = await db.scalar(select(Question).where(Question.generation_operation_id == operation.id))
        if question is not None:
            question.superseded = True
        await generation_jobs.release(db, user_id, operation.id)
