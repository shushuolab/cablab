"""历史记录（History）模块 API 路由。

提供答题历史查询接口。
"""

from datetime import datetime, time
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.core.database import get_db
from app.models.user import User
from app.schemas.history import HistoryListResponse, HistorySortBy
from app.services import history

router = APIRouter(prefix="/history", tags=["history"])


@router.get("", response_model=HistoryListResponse)
async def list_history(
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
    session_id: UUID | None = None,
    outline_id: UUID | None = None,
    kp_id: UUID | None = None,
    question_type: str | None = None,
    verdict: str | None = None,
    is_bookmarked: bool | None = None,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    keyword: str | None = None,
    sort_by: HistorySortBy = HistorySortBy.answered_at,
    sort_desc: bool = True,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=20, ge=1, le=100),
) -> HistoryListResponse:
    """分页查询用户的答题历史。

    支持按会话、大纲、知识点、题型、评分结果、收藏状态、日期范围筛选和排序。
    """
    # Normalize date_to to end of day if only date part is provided
    if date_to is not None and date_to.time() == time.min:
        date_to = datetime.combine(date_to.date(), time.max)

    data = await history.list_history(
        db,
        user.id,
        session_id=session_id,
        outline_id=outline_id,
        kp_id=kp_id,
        question_type=question_type,
        verdict=verdict,
        is_bookmarked=is_bookmarked,
        date_from=date_from,
        date_to=date_to,
        keyword=keyword,
        sort_by=sort_by,
        sort_desc=sort_desc,
        offset=offset,
        limit=limit,
    )
    return HistoryListResponse(**data)


@router.get("/{response_id}")
async def get_history_detail(
    response_id: UUID,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """获取单条答题记录的详细信息。"""
    data = await history.get_history_detail(db, user.id, response_id)
    if data is None:
        raise HTTPException(status_code=404, detail="答题记录不存在。")
    return data


@router.post("/{question_id}/bookmark")
async def toggle_bookmark(
    question_id: UUID,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """切换题目的收藏状态。"""
    new_state = await history.toggle_bookmark(db, user.id, question_id)
    if new_state is None:
        raise HTTPException(status_code=404, detail="题目不存在。")
    return {"is_bookmarked": new_state}
