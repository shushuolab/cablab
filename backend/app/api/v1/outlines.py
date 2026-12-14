"""大纲（Outline）模块 API 路由。

提供学习大纲的读取与生命周期管理接口。
创建统一走 AI 引导式 (/outlines/guided, 见 guided_outlines.py), commit 时物化大纲。
"""

import logging
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.core.database import get_db
from app.models.user import User
from app.schemas.outline import (
    OutlineLearningSummaryResponse,
    OutlineListResponse,
    OutlineResponse,
    OutlineUpdateRequest,
    WeakKpResponse,
)
from app.services import outline_service

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/outlines", tags=["outlines"])


def _verify_owner(outline_user_id: UUID, user: User) -> None:
    """校验大纲归属权，不匹配则抛出 403。"""
    if outline_user_id != user.id:
        raise HTTPException(status_code=403, detail="无权访问该目标。")


async def _get_owned_outline(outline_id: UUID, user: User, db: AsyncSession):
    """获取用户拥有的大纲，含知识点列表。"""
    outline = await outline_service.get_outline_with_kps(db, outline_id)
    if outline is None:
        raise HTTPException(status_code=404, detail="目标不存在。")
    _verify_owner(outline.user_id, user)
    return outline


# --- 读取 ---


@router.get("/weak-kp", response_model=WeakKpResponse | None)
async def get_weak_kp(
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> WeakKpResponse | None:
    """获取用户掌握度最低的知识点（用于语音对话场景自动选题）。"""
    result = await outline_service.get_weakest_kp_for_user(db, user.id)
    if result is None:
        return None
    return WeakKpResponse(**result)


@router.get("", response_model=OutlineListResponse)
async def list_outlines(
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> OutlineListResponse:
    """获取当前用户的所有大纲摘要列表。"""
    summaries = await outline_service.list_outlines_for_user(db, user.id)
    return OutlineListResponse(outlines=summaries)


@router.get("/{outline_id}", response_model=OutlineResponse)
async def get_outline(
    outline_id: UUID,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> OutlineResponse:
    """获取单个大纲的完整信息（含知识点详情）。"""
    outline = await _get_owned_outline(outline_id, user, db)
    kps = await outline_service.get_kps_for_outline(db, outline.id)
    return outline_service.build_outline_response(outline, kps)


@router.get("/{outline_id}/learning-summaries", response_model=OutlineLearningSummaryResponse)
async def get_learning_summaries(
    outline_id: UUID,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> OutlineLearningSummaryResponse:
    """读取本人目标下各知识点的当前学习小结。"""
    outline = await _get_owned_outline(outline_id, user, db)
    return await outline_service.get_learning_summaries(db, outline)


@router.put("/{outline_id}", response_model=OutlineResponse)
async def update_outline(
    outline_id: UUID,
    body: OutlineUpdateRequest,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> OutlineResponse:
    """目标级设置更新 (学习模式: 题目优先/知识优先), 中文审计日志 house 风格。"""
    outline = await _get_owned_outline(outline_id, user, db)
    outline.learning_mode = body.learning_mode
    await db.flush()
    await db.refresh(outline)
    logger.info("用户 %s 将目标 %s 的学习模式设为 %s", user.username, outline_id, body.learning_mode)
    kps = await outline_service.get_kps_for_outline(db, outline.id)
    return outline_service.build_outline_response(outline, kps)


# --- 生命周期 ---


@router.post("/{outline_id}/pause", response_model=OutlineResponse)
async def pause_outline(
    outline_id: UUID,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> OutlineResponse:
    """暂停大纲（暂停后无法创建新会话）。"""
    outline = await _get_owned_outline(outline_id, user, db)
    try:
        outline = await outline_service.pause_outline(db, outline)
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    kps = await outline_service.get_kps_for_outline(db, outline.id)
    return outline_service.build_outline_response(outline, kps)


@router.post("/{outline_id}/resume", response_model=OutlineResponse)
async def resume_outline(
    outline_id: UUID,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> OutlineResponse:
    """恢复已暂停的大纲。"""
    outline = await _get_owned_outline(outline_id, user, db)
    try:
        outline = await outline_service.resume_outline(db, outline)
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    kps = await outline_service.get_kps_for_outline(db, outline.id)
    return outline_service.build_outline_response(outline, kps)


@router.post("/{outline_id}/archive", response_model=OutlineResponse)
async def archive_outline(
    outline_id: UUID,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> OutlineResponse:
    """归档大纲（归档后不再参与日常学习）。"""
    outline = await _get_owned_outline(outline_id, user, db)
    try:
        outline = await outline_service.archive_outline(db, outline)
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    kps = await outline_service.get_kps_for_outline(db, outline.id)
    return outline_service.build_outline_response(outline, kps)


@router.delete("/{outline_id}")
async def delete_outline(
    outline_id: UUID,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> dict:
    """删除目标及学习计划，保留答题历史、收藏题目和已收听课堂。"""
    await _get_owned_outline(outline_id, user, db)
    await db.commit()
    from app.services.cancel_generation import stop_outline_work

    await stop_outline_work(user.id, outline_id)
    try:
        domain = await outline_service.delete_outline(db, outline_id, user.id)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    await db.commit()
    return {"message": f"「{domain}」已删除。"}
