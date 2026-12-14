"""轻松一课预定 API 路由。

提供预定的创建、列表查询与取消接口。
"""

import logging
from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field, model_validator
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.core.database import get_db
from app.models.user import User
from app.schemas.lesson_visual import PresentationMode
from app.services import lesson_reservation_service

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/lesson-reservations", tags=["lesson-reservations"])


class CreateReservationRequest(BaseModel):
    request_id: UUID

    """创建预定请求。

    新客户端发 kp_ids (多知识点合并课堂, 首个为主知识点);
    旧客户端仍发 kp_id — 两者恰好传其一 (服务端为最终校验权威)。
    """

    kp_id: UUID | None = None
    kp_ids: list[UUID] | None = Field(default=None, min_length=1, max_length=10)
    outline_id: UUID
    scheduled_at: datetime  # ISO 8601; 无时区按用户时区解释
    duration_minutes: int = Field(default=5)
    requirements: str = Field(default="", max_length=100)
    presentation_mode: PresentationMode = "audio"

    @model_validator(mode="after")
    def _check_one_of(self) -> "CreateReservationRequest":
        if bool(self.kp_id) == bool(self.kp_ids):
            raise ValueError("kp_id 与 kp_ids 必须恰好传一个")
        return self

    @property
    def resolved_kp_ids(self) -> list[UUID]:
        return list(self.kp_ids) if self.kp_ids else [self.kp_id]  # type: ignore[list-item]


class CreateReservationFromSessionRequest(BaseModel):
    request_id: UUID

    """今日小结页预约请求 (知识点由后端 AI 依据本次学习情况自动挑选)。"""

    session_id: UUID
    scheduled_at: datetime  # ISO 8601; 无时区按用户时区解释
    duration_minutes: int = Field(default=5)
    requirements: str = Field(default="", max_length=100)
    presentation_mode: PresentationMode = "audio"


class ReservationResponse(BaseModel):
    """预定记录响应。"""

    id: str
    daily_schedule_id: str | None = None
    kp_id: str
    kp_title: str
    # 多知识点预定: 全量列表 (单数 kp_id/kp_title 保留为主知识点, 兼容旧客户端)
    kp_ids: list[str] = []
    kp_titles: list[str] = []
    outline_id: str
    scheduled_at: datetime
    start_generation_at: datetime
    duration_minutes: int
    status: str
    requirements: str | None = None
    presentation_mode: PresentationMode = "audio"
    audio_ready: bool = False
    visual_status: str = "not_requested"
    visual_progress: str | None = None
    lesson_id: str | None = None
    fail_reason: str | None = None
    created_at: datetime


class FromSessionReservationResponse(ReservationResponse):
    """小结页预约响应: 附带 AI 自动选点的一句中文理由。"""

    selection_reason: str | None = None


class ReservationListResponse(BaseModel):
    """预定列表响应。"""

    reservations: list[ReservationResponse]


async def _to_response(db: AsyncSession, r) -> ReservationResponse:
    from sqlalchemy import select

    from app.models.knowledge_point import KnowledgePoint
    from app.models.lesson_schedule import LessonScheduleRun

    all_kp_ids = r.effective_kp_ids
    kp_rows = (
        await db.execute(select(KnowledgePoint.id, KnowledgePoint.title).where(KnowledgePoint.id.in_(all_kp_ids)))
    ).all()
    title_map = {row[0]: row[1] for row in kp_rows}
    kp_title = title_map.get(r.kp_id, "")
    kp_titles = [t for t in (title_map.get(kid, "") for kid in all_kp_ids) if t]
    schedule_id = (
        await db.execute(select(LessonScheduleRun.schedule_id).where(LessonScheduleRun.reservation_id == r.id))
    ).scalar_one_or_none()
    from app.models.easy_lesson import EasyLesson

    lesson = await db.get(EasyLesson, r.lesson_id) if r.lesson_id else None
    return ReservationResponse(
        id=str(r.id),
        daily_schedule_id=str(schedule_id) if schedule_id else None,
        kp_id=str(r.kp_id),
        kp_title=kp_title,
        kp_ids=[str(kid) for kid in all_kp_ids],
        kp_titles=kp_titles,
        outline_id=str(r.outline_id),
        scheduled_at=r.scheduled_at,
        start_generation_at=r.start_generation_at,
        duration_minutes=r.duration_minutes,
        status=r.status,
        audio_ready=lesson is not None and lesson.status == "ready",
        visual_status=lesson.visual_status if lesson else "not_requested",
        visual_progress=lesson.visual_progress if lesson else None,
        requirements=r.requirements,
        presentation_mode=r.presentation_mode,
        lesson_id=str(r.lesson_id) if r.lesson_id else None,
        fail_reason=r.fail_reason,
        created_at=r.created_at,
    )


@router.post("", response_model=ReservationResponse)
async def create_reservation(
    body: CreateReservationRequest,
    db: Annotated[AsyncSession, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> ReservationResponse:
    """创建轻松一课预定 (支持多知识点合并课堂)。

    校验: 时间边界 / 时长 / 归属+知识点集合 / 要求长度 / 重复(ANY-OVERLAP) /
    请求幂等 / 参数与归属检查 / AI 要求校验。
    """
    reservation = await lesson_reservation_service.create_reservation(
        db=db,
        user_id=current_user.id,
        request_id=body.request_id,
        kp_ids=body.resolved_kp_ids,
        outline_id=body.outline_id,
        scheduled_at=body.scheduled_at,
        duration_minutes=body.duration_minutes,
        requirements=body.requirements,
        presentation_mode=body.presentation_mode,
    )
    return await _to_response(db, reservation)


@router.post("/from-session", response_model=FromSessionReservationResponse)
async def create_reservation_from_session(
    body: CreateReservationFromSessionRequest,
    db: Annotated[AsyncSession, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> FromSessionReservationResponse:
    """从今日小结预约巩固课堂: AI 依据本次学习情况自动挑选知识点 (用户不选 KP)。

    会话必须已完成; 候选来自会话 kp_queue, 先按收听日 ANY-OVERLAP 预过滤,
    再由 AI (功能点 lesson_kp_auto_select, 失败时确定性最弱优先回退) 挑选
    ≤ lesson_max_kps 个知识点, 随后走与手动预定完全相同的校验管线。
    """
    reservation, reason = await lesson_reservation_service.create_reservation_from_session(
        db=db,
        user_id=current_user.id,
        request_id=body.request_id,
        session_id=body.session_id,
        scheduled_at=body.scheduled_at,
        duration_minutes=body.duration_minutes,
        requirements=body.requirements,
        presentation_mode=body.presentation_mode,
    )
    resp = await _to_response(db, reservation)
    return FromSessionReservationResponse(**resp.model_dump(), selection_reason=reason)


@router.get("", response_model=ReservationListResponse)
async def list_reservations(
    db: Annotated[AsyncSession, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
    include_cancelled: bool = False,
) -> ReservationListResponse:
    """查询当前用户的预定列表 (活跃 + 近期已结)。"""
    reservations = await lesson_reservation_service.list_reservations(
        db, current_user.id, include_cancelled=include_cancelled
    )
    items = [await _to_response(db, r) for r in reservations]
    return ReservationListResponse(reservations=items)


@router.delete("/{reservation_id}")
async def cancel_reservation(
    reservation_id: UUID,
    db: Annotated[AsyncSession, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> dict:
    """取消预定 (仅待生成状态可取消)。"""
    await lesson_reservation_service.cancel_reservation(db, current_user.id, reservation_id)
    return {"ok": True}
