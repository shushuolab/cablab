"""评分服务 — 规则评分（即时出分，无 AI 调用）。

答案解析在题目生成时一起完成并保存在 question.explanation，
评分时直接读取快照；若解析尚未就绪，前端通过轮询接口获取。

评分后更新会话进度与掌握度。
"""

import logging
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import now as clock_now
from app.models.knowledge_point import KnowledgePoint
from app.models.question import Question
from app.models.response import Response
from app.models.session import Session
from app.schemas.grading import GradingResponse
from app.schemas.question import Answer, normalize_answer
from app.services.ai_tracing import traced_resource
from app.services.mastery import update_mastery_after_answer

logger = logging.getLogger(__name__)


class InvalidAnswerError(ValueError):
    """Malformed submissions must not advance learning state."""


def grade_by_type(question_type: str, content_json: dict, user_answer: Answer, standard_answer: Answer) -> bool:
    return normalize_answer(question_type, content_json, user_answer) == normalize_answer(
        question_type, content_json, standard_answer
    )


@traced_resource("question", "question_id")
async def grade_answer(
    db: AsyncSession,
    session: Session,
    question_id: UUID,
    user_answer: Answer | None,
    is_give_up: bool = False,
    answer_duration_seconds: float | None = None,
) -> Response:
    """评分主入口：规则比对即时出分，创建答题记录并更新学习状态。

    流程：
    1. 加载题目和知识点
    2. 规则评分（放弃作答视为错误）
    3. 创建 Response 记录（解析就绪时一并快照到 ai_grading_json）
    4. 更新会话进度（自动完成会话）
    5. 更新掌握度与复习排期
    """
    logger.info("开始评分: session=%s, question=%s", session.id, question_id)

    from app.services.generation_jobs import generation_jobs

    await generation_jobs.lock(db, session.user_id)
    # 先锁会话, 再检查重复提交。并发请求不能重复推进下标/排期/奖励。
    session = (
        await db.execute(
            select(Session).where(Session.id == session.id).with_for_update().execution_options(populate_existing=True)
        )
    ).scalar_one()
    existing = (
        await db.execute(
            select(Response).where(
                Response.session_id == session.id,
                Response.question_id == question_id,
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        return existing
    if session.status != "in_progress" or session.current_question_id != question_id:
        raise ValueError("只能提交当前正在作答的题目。")

    # 加载题目
    q_result = await db.execute(select(Question).where(Question.id == question_id))
    question = q_result.scalar_one_or_none()
    if question is None:
        msg = "题目不存在。"
        raise ValueError(msg)

    if not is_give_up:
        try:
            user_answer = normalize_answer(question.type, question.content_json, user_answer)
        except ValueError as exc:
            raise InvalidAnswerError(str(exc)) from exc
    else:
        user_answer = None

    # 加载知识点上下文
    kp_result = await db.execute(select(KnowledgePoint).where(KnowledgePoint.id == question.kp_id))
    kp = kp_result.scalar_one_or_none()

    # 解析就绪时快照到评分结果；未就绪则由轮询接口补充
    explanation = question.explanation or ""

    if is_give_up:
        ai_grading = {
            "correct": False,
            "explanation": explanation,
        }
        final_verdict = "gave_up"
        logger.info("用户放弃作答: session=%s, question=%s", session.id, question_id)
    else:
        is_correct = grade_by_type(question.type, question.content_json, user_answer, question.standard_answer)
        ai_grading = {
            "correct": is_correct,
            "explanation": explanation,
        }
        final_verdict = "ai_correct" if is_correct else "ai_incorrect"
        logger.info("规则评分: type=%s, correct=%s", question.type, is_correct)

    # 创建答题记录
    response = Response(
        id=uuid4(),
        question_id=question_id,
        session_id=session.id,
        user_answer=user_answer,
        ai_grading_json=ai_grading,
        final_verdict=final_verdict,
        is_give_up=is_give_up,
        answer_duration_seconds=answer_duration_seconds,
        answered_at=clock_now(),
    )
    db.add(response)

    # 服务端实测投入时长（时间预算记账口径）：题目交付 -> 提交。
    # 交付时刻缺失（旧会话/异常路径）回退前端上报的作答时长；两者皆无则不记账，
    # 预算求和时按配速常数计（见 kp_scheduler.plan_time_consumed_seconds）。
    from app.core.config import get_settings
    from app.services import kp_scheduler

    settings = get_settings()
    delivered_at = session.question_delivered_at
    if delivered_at is not None:
        answered_moment = response.answered_at or clock_now()
        raw_engagement = (answered_moment - delivered_at).total_seconds()
    elif answer_duration_seconds is not None:
        raw_engagement = answer_duration_seconds
    else:
        raw_engagement = None
    if raw_engagement is not None:
        response.engagement_seconds = min(
            max(raw_engagement, settings.engagement_min_seconds),
            settings.engagement_max_seconds,
        )

    # 浏览位置独立于完成数量。跳过的题仍未答, 不能因到达队尾提前结算。
    from app.services.session_navigation import ensure_slots, unanswered_indices

    slots = await ensure_slots(db, session)
    session.question_slots = {**slots, str(session.current_index): str(question_id)}
    session.completed_count += 1
    await db.flush()
    remaining = await unanswered_indices(db, session)
    session.current_index = next(
        (i for i in remaining if i > session.current_index), remaining[0] if remaining else len(session.kp_queue)
    )
    next_id = session.question_slots.get(str(session.current_index))
    session.current_question_id = UUID(next_id) if next_id else None
    session.question_delivered_at = None

    # 日常线会话：在线更新配速 EWMA（内存态改动，随函数末尾统一 flush）。
    # 配速只用于**次日**定今日目标题数 (kp_scheduler.ensure_daily_target)，
    # 当日目标 N 与安排在首次加载时已冻结，故此处不做任何实时停机判断。
    if session.plan_id is not None and response.engagement_seconds is not None:
        from app.models.plan import Plan

        plan = (await db.execute(select(Plan).where(Plan.id == session.plan_id))).scalar_one_or_none()
        if plan is not None:
            kp_scheduler.update_pace_ewma(plan, response.engagement_seconds)

    # 先保存本次作答，再更新知识点记忆状态。
    await db.flush()
    await db.refresh(response)
    if kp:
        await update_mastery_after_answer(db, response, kp, session.user_id)

    # 自动完成会话：答完本轮队列时
    if not remaining:
        session.status = "completed"
        session.ended_at = clock_now()
        # 不再询问用户, 会话完成即后台异步生成 AI 小结
        session.summary_status = "pending"
        logger.info("会话自动完成: session=%s, 总答题数=%d", session.id, session.completed_count)

        # 会话结束: 标记本会话涉及的知识点快照待合并 (答题沉淀)
        from app.services.kp_snapshot import mark_snapshot_dirty_for_session

        await mark_snapshot_dirty_for_session(db, session)

    await db.flush()
    await db.refresh(response)

    return response


def build_grading_response(response, question: Question | None, session: Session) -> GradingResponse:
    """根据答题记录构建评分响应体。"""
    ai_grading = response.ai_grading_json
    grading_detail = None
    if ai_grading:
        from app.schemas.grading import GradingDetail

        grading_detail = GradingDetail(
            correct=ai_grading.get("correct", False),
            explanation=(question.explanation if question and question.explanation_status == "ready" else None)
            or ai_grading.get("explanation", ""),
        )

    is_correct = ai_grading.get("correct", False) if ai_grading else False

    return GradingResponse(
        response_id=response.id,
        question_id=response.question_id,
        final_verdict=response.final_verdict,
        is_correct=is_correct,
        ai_grading=grading_detail,
        standard_answer=question.standard_answer if question else "",
        user_answer=response.user_answer,
        explanation_status=question.explanation_status if question else "failed",
        mastery_score=response.mastery_score,
        learning_result=response.learning_result,
        is_bookmarked=question.is_bookmarked if question else False,
        current_index=session.current_index,
        total_questions=len(session.kp_queue or []),
        session_completed=session.status == "completed",
    )
