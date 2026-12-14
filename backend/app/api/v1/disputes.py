"""追问（Follow-up Q&A）模块 API 路由。

用户在查看评分结果后，可针对题目和答案进行追问，
AI 以解答者身份帮助用户理解知识点。
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.core.database import get_db
from app.models.dispute import Dispute
from app.models.response import Response
from app.models.user import User
from app.schemas.agent_activity import AgentActivityResponse
from app.schemas.grading import (
    DisputeChatRequest,
    DisputeResponse,
)
from app.services import dispute as dispute_service
from app.services.agent_activity import get_activity, make_activity_key

router = APIRouter(prefix="/disputes", tags=["disputes"])


async def _get_owned_response(response_id: UUID, user: User, db: AsyncSession) -> Response:
    """验证答题记录归属权, 返回记录或抛出 404/403。"""
    from sqlalchemy import select

    from app.models.response import Response
    from app.models.session import Session

    r_result = await db.execute(
        select(Response)
        .join(Session, Response.session_id == Session.id)
        .where(Response.id == response_id, Session.user_id == user.id)
    )
    response = r_result.scalar_one_or_none()
    if response is None:
        raise HTTPException(status_code=404, detail="答题记录不存在。")
    return response


async def _get_owned_dispute(dispute_id: UUID, user: User, db: AsyncSession) -> Dispute:
    """验证追问记录归属权, 返回记录或抛出 404/403。"""
    from sqlalchemy import select

    from app.models.session import Session

    d_result = await db.execute(select(Dispute).where(Dispute.id == dispute_id))
    dispute = d_result.scalar_one_or_none()
    if dispute is None:
        raise HTTPException(status_code=404, detail="追问记录不存在。")
    # 通过 response -> session 链路校验归属权
    r_result = await db.execute(
        select(Response)
        .join(Session, Response.session_id == Session.id)
        .where(Response.id == dispute.response_id, Session.user_id == user.id)
    )
    response = r_result.scalar_one_or_none()
    if response is None:
        raise HTTPException(status_code=403, detail="无权访问该追问。")
    return dispute


@router.get("/by-response/{response_id}", response_model=DisputeResponse)
async def get_dispute_by_response(
    response_id: UUID,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> DisputeResponse:
    """获取指定答题记录的追问记录, 若不存在则返回 404。"""
    await _get_owned_response(response_id, user, db)
    dispute = await dispute_service.get_dispute_by_response(db, response_id)
    if dispute is None:
        raise HTTPException(status_code=404, detail="追问记录不存在。")
    return DisputeResponse(
        id=dispute.id,
        response_id=dispute.response_id,
        dialogue=dispute.dialogue_json or [],
    )


@router.post("/from-response/{response_id}", response_model=DisputeResponse, status_code=201)
async def create_dispute_for_response(
    response_id: UUID,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> DisputeResponse:
    """为指定答题记录创建追问记录。"""
    await _get_owned_response(response_id, user, db)
    try:
        dispute = await dispute_service.create_dispute(db, response_id)
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e

    return DisputeResponse(
        id=dispute.id,
        response_id=dispute.response_id,
        dialogue=dispute.dialogue_json or [],
    )


@router.post("/{dispute_id}/greeting", response_model=DisputeResponse)
async def generate_greeting(
    dispute_id: UUID,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> DisputeResponse:
    """为追问记录生成 AI 问候语。"""
    await _get_owned_dispute(dispute_id, user, db)
    try:
        dispute = await dispute_service.generate_greeting(db, dispute_id, user.id)
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e

    return DisputeResponse(
        id=dispute.id,
        response_id=dispute.response_id,
        dialogue=dispute.dialogue_json or [],
    )


@router.post("/{dispute_id}/chat", response_model=DisputeResponse)
async def chat_dispute(
    dispute_id: UUID,
    body: DisputeChatRequest,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> DisputeResponse:
    """继续追问对话。"""
    await _get_owned_dispute(dispute_id, user, db)
    try:
        dispute = await dispute_service.chat_dispute(db, dispute_id, body.message, user.id, request_id=body.request_id)
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e

    return DisputeResponse(
        id=dispute.id,
        response_id=dispute.response_id,
        dialogue=dispute.dialogue_json or [],
    )


@router.get("/{dispute_id}/agent-activity", response_model=AgentActivityResponse)
async def dispute_agent_activity(
    dispute_id: UUID,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> AgentActivityResponse:
    """查询追问回合中正在执行的 web 工具 (前端回合进行中轮询)。

    activity 为 web_search / web_fetch / null; 前端映射为思考气泡旁文案
    (正在查资料 / 正在分析网页内容)。进程内内存态, 读操作无副作用。
    """
    await _get_owned_dispute(dispute_id, user, db)
    return AgentActivityResponse(activity=get_activity(make_activity_key("dispute", dispute_id)))
