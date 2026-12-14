"""答题提交（Response）模块 API 路由。

处理用户在学习会话中提交的答案。评分为规则比对、即时出分；
题目与解析一并生成；解析接口只读取已交付练习的缓存。
"""

import logging
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.core.database import get_db
from app.models.learning import QuestionAttempt
from app.models.question import Question
from app.models.response import Response as AnswerResponse
from app.models.session import Session
from app.models.user import User
from app.schemas.grading import AnswerSubmitRequest, ExplanationPollResponse, GradingResponse
from app.services import grading, session_service
from app.services.grading import build_grading_response as _build_grading_response

router = APIRouter(prefix="/sessions", tags=["responses"])

logger = logging.getLogger(__name__)


async def _get_owned_session(session_id: UUID, user: User, db: AsyncSession) -> Session:
    """获取用户拥有的会话，校验归属权。"""
    session = await session_service.get_session(db, session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="会话不存在。")
    if session.user_id != user.id:
        raise HTTPException(status_code=403, detail="无权访问该会话。")
    return session


@router.post("/{session_id}/answer", response_model=GradingResponse)
async def submit_answer(
    session_id: UUID,
    body: AnswerSubmitRequest,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> GradingResponse:
    """提交答案并触发评分流程。

    规则评分即时出分，返回生成题目时保存的解析。
    """
    session = await _get_owned_session(session_id, user, db)

    try:
        response = await grading.grade_answer(
            db,
            session,
            body.question_id,
            body.user_answer,
            body.is_give_up,
            answer_duration_seconds=body.answer_duration_seconds,
        )
    except grading.InvalidAnswerError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e

    q_result = await db.execute(select(Question).where(Question.id == response.question_id))
    question = q_result.scalar_one_or_none()

    payload = _build_grading_response(response, question, session)
    await db.commit()
    if session.status == "completed" and session.summary_status == "pending":
        from app.services.summary_service import schedule_summary_generation

        schedule_summary_generation(session.id, session.user_id)
    return payload


@router.get("/{session_id}/questions/{question_id}/explanation", response_model=ExplanationPollResponse)
async def poll_explanation(
    session_id: UUID,
    question_id: UUID,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> ExplanationPollResponse:
    """轮询答案解析的生成状态。

    - ready: 返回解析文本
    - failed: 该题没有可用解析；查看不会重新调用模型
    """
    session = await _get_owned_session(session_id, user, db)

    from sqlalchemy import exists, or_

    question = await db.scalar(
        select(Question).where(
            Question.id == question_id,
            or_(
                exists(
                    select(QuestionAttempt.id).where(
                        QuestionAttempt.session_id == session.id,
                        QuestionAttempt.user_id == user.id,
                        QuestionAttempt.question_id == question_id,
                    )
                ),
                exists(
                    select(AnswerResponse.id).where(
                        AnswerResponse.session_id == session.id, AnswerResponse.question_id == question_id
                    )
                ),
            ),
        )
    )
    if question is None or question.superseded:
        raise HTTPException(404, "题目不存在")

    if question.explanation_status == "ready":
        return ExplanationPollResponse(status="ready", explanation=question.explanation or "")

    return ExplanationPollResponse(status="failed")
