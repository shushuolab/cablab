"""用户设置模块 API 路由。

提供用户偏好设置、激活大纲等接口。
"""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.core.database import get_db
from app.models.outline import Outline
from app.models.user import User
from app.schemas.plan import ActiveOutlineRequest, UserSettingsResponse

router = APIRouter(prefix="/settings", tags=["settings"])


@router.get("", response_model=UserSettingsResponse)
async def get_settings(
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> UserSettingsResponse:
    """获取当前用户设置。"""
    result = await db.execute(select(User).where(User.id == user.id))
    db_user = result.scalar_one()
    return UserSettingsResponse.model_validate(db_user)


@router.put("/active-outline", response_model=UserSettingsResponse)
async def set_active_outline(
    body: ActiveOutlineRequest,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> UserSettingsResponse:
    """设置用户当前激活的大纲。"""
    result = await db.execute(select(User).where(User.id == user.id))
    db_user = result.scalar_one()

    if body.outline_id is not None:
        outline = await db.execute(select(Outline).where(Outline.id == body.outline_id, Outline.user_id == user.id))
        if outline.scalar_one_or_none() is None:
            raise HTTPException(status_code=404, detail="目标不存在或无权限访问。")

    db_user.active_outline_id = body.outline_id
    await db.flush()
    await db.refresh(db_user)
    return UserSettingsResponse.model_validate(db_user)
