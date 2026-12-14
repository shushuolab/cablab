"""统计模块 API 路由。

提供仪表盘统计和学习进度统计接口。
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.core.database import get_db
from app.models.user import User
from app.schemas.mastery import MasteryDashboardResponse
from app.schemas.stats import CheckInCalendar, DashboardStats, PlanTodayStats, ProgressStats
from app.services import mastery_stats, stats

router = APIRouter(prefix="/stats", tags=["stats"])


@router.get("/check-ins", response_model=CheckInCalendar)
async def get_check_ins(
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> CheckInCalendar:
    """获取当前用户最近三个自然月的打卡日期。"""
    return CheckInCalendar(**await stats.get_check_in_calendar(db, user))


@router.get("/dashboard", response_model=DashboardStats)
async def get_dashboard(
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> DashboardStats:
    """获取用户仪表盘统计数据。"""
    data = await stats.get_dashboard_stats(db, user)
    return DashboardStats(**data)


@router.get("/progress", response_model=ProgressStats)
async def get_progress(
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
    days: int = Query(default=30, ge=7, le=90),
) -> ProgressStats:
    """获取用户最近 N 天的学习进度统计。

    参数:
    - days: 统计天数范围（7–90，默认 30）
    """
    data = await stats.get_progress_stats(db, user, days)
    return ProgressStats(**data)


@router.get("/mastery", response_model=MasteryDashboardResponse)
async def get_mastery_dashboard(
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> MasteryDashboardResponse:
    """获取掌握页 dashboard:记忆状态三档、保持率序列与里程碑。

    掌握页与清欠会话的单一数据来源;欠债数 = counts.fading。
    """
    return await mastery_stats.get_mastery_dashboard(db, user.id)


@router.get("/plans/{plan_id}/today", response_model=PlanTodayStats)
async def get_plan_today(
    plan_id: UUID,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> PlanTodayStats:
    """获取指定 plan 今日的学习统计。"""
    data = await stats.get_plan_today_stats(db, user.id, plan_id)
    return PlanTodayStats(**data)
