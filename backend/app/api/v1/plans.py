"""计划（Plan）模块 API 路由。

提供学习计划的生成、CRUD、日常队列预览及减负接口。
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.core.database import get_db
from app.models.user import User
from app.schemas.plan import (
    DailyQueueResponse,
    PlanGenerateRequest,
    PlanGenerateResponse,
    PlanResponse,
    PlanSummaryResponse,
    PlanUpdateRequest,
    ReduceRequest,
    ReduceResponse,
)
from app.services import plan_service

router = APIRouter(prefix="/plans", tags=["plans"])


# --- 计划 CRUD ---


@router.post("/generate", response_model=PlanGenerateResponse)
async def generate_plan(
    body: PlanGenerateRequest,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> PlanGenerateResponse:
    """基于已锁定的大纲生成学习计划。"""
    try:
        plan = await plan_service.generate_plan(
            db, user.id, body.outline_id, body.daily_minutes, request_id=body.request_id
        )
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    return PlanGenerateResponse(
        plan=PlanResponse.model_validate(plan),
        message="计划生成成功。",
    )


@router.get("", response_model=list[PlanSummaryResponse])
async def list_plans(
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> list[PlanSummaryResponse]:
    """获取当前用户的所有计划摘要列表。"""
    plans = await plan_service.list_plans(db, user.id)
    return [PlanSummaryResponse.model_validate(p) for p in plans]


@router.get("/outline/{outline_id}", response_model=PlanResponse | None)
async def get_plan_for_outline(
    outline_id: UUID,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> PlanResponse | None:
    """获取指定大纲的激活计划。"""
    plan = await plan_service.get_plan_for_outline(db, outline_id)
    if plan is None:
        return None
    if plan.user_id != user.id:
        raise HTTPException(status_code=403, detail="无权访问该计划。")
    return PlanResponse.model_validate(plan)


@router.get("/{plan_id}", response_model=PlanResponse)
async def get_plan(
    plan_id: UUID,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> PlanResponse:
    """获取单个计划的详细信息。"""
    plan = await plan_service.get_plan(db, plan_id)
    if plan is None:
        raise HTTPException(status_code=404, detail="计划不存在。")
    if plan.user_id != user.id:
        raise HTTPException(status_code=403, detail="无权访问该计划。")
    return PlanResponse.model_validate(plan)


@router.put("/{plan_id}", response_model=PlanResponse)
async def update_plan(
    plan_id: UUID,
    body: PlanUpdateRequest,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> PlanResponse:
    """更新计划配置（如每日时长、题数、状态、自动调整开关）。"""
    plan = await plan_service.get_plan(db, plan_id)
    if plan is None:
        raise HTTPException(status_code=404, detail="计划不存在。")
    if plan.user_id != user.id:
        raise HTTPException(status_code=403, detail="无权访问该计划。")

    updates = body.model_dump(exclude_none=True)
    plan = await plan_service.update_plan(db, plan, updates)
    return PlanResponse.model_validate(plan)


# --- 计划执行 ---


@router.get("/{plan_id}/daily-queue", response_model=DailyQueueResponse)
async def get_daily_queue(
    plan_id: UUID,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> DailyQueueResponse:
    """预览今日知识点队列（不创建会话）。"""
    try:
        result = await plan_service.get_daily_queue(db, plan_id, user.id)
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    return DailyQueueResponse(**result)


@router.post("/{plan_id}/reduce", response_model=ReduceResponse)
async def reduce_queue(
    plan_id: UUID,
    body: ReduceRequest,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> ReduceResponse:
    """减少当前进行中日程队列的尾部题目。"""
    try:
        result = await plan_service.reduce_daily_queue(db, plan_id, user.id, body.reduce_by)
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    return ReduceResponse(**result)
