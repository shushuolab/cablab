"""每日预约规则管理。"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.core.database import get_db
from app.models.lesson_schedule import LessonSchedule
from app.models.user import User
from app.schemas.lesson_schedule import LessonScheduleRequest
from app.services import lesson_schedule as service
from app.services.outline_edit import owned_outline

router = APIRouter(prefix="/lesson-schedules", tags=["lesson-schedules"])
Db = Annotated[AsyncSession, Depends(get_db)]
CurrentUser = Annotated[User, Depends(get_current_user)]


@router.get("")
async def list_schedules(db: Db, user: CurrentUser):
    rows = (
        await db.execute(
            select(LessonSchedule).where(LessonSchedule.user_id == user.id).order_by(LessonSchedule.created_at)
        )
    ).scalars()
    return {"schedules": [await service.payload(db, row) for row in rows]}


@router.put("/{outline_id}")
async def save_schedule(outline_id: UUID, body: LessonScheduleRequest, db: Db, user: CurrentUser):
    outline = await owned_outline(db, outline_id, user.id, lock=True)
    return await service.payload(db, await service.save(db, user, outline, body))


@router.delete("/{outline_id}")
async def delete_schedule(outline_id: UUID, db: Db, user: CurrentUser):
    await owned_outline(db, outline_id, user.id, lock=True)
    row = (
        await db.execute(select(LessonSchedule).where(LessonSchedule.outline_id == outline_id).with_for_update())
    ).scalar_one_or_none()
    if row:
        await service.cancel_pending(db, row.id)
        await db.delete(row)
    return {"ok": True}


@router.get("/{outline_id}/today")
async def today_lesson(outline_id: UUID, db: Db, user: CurrentUser):
    from zoneinfo import ZoneInfo

    from app.core.clock import now
    from app.models.easy_lesson import EasyLesson
    from app.models.lesson_reservation import LessonReservation
    from app.models.lesson_schedule import LessonScheduleRun

    await owned_outline(db, outline_id, user.id)
    rule = (
        await db.execute(select(LessonSchedule).where(LessonSchedule.outline_id == outline_id))
    ).scalar_one_or_none()
    if rule is None:
        return {"status": "unavailable", "lesson_id": None, "message": "每日预约已删除"}
    day = now().astimezone(ZoneInfo(rule.timezone)).date()
    run = (
        await db.execute(
            select(LessonScheduleRun).where(
                LessonScheduleRun.schedule_id == rule.id, LessonScheduleRun.local_date == day
            )
        )
    ).scalar_one_or_none()
    if run is None:
        return {"status": "pending", "lesson_id": None, "message": "今日课堂尚未开始准备"}
    reservation = await db.get(LessonReservation, run.reservation_id) if run.reservation_id else None
    if reservation is None:
        return {
            "status": "skipped",
            "lesson_id": None,
            "message": None if run.result == service.SKIPPED_UNPLAYED_PREVIOUS else run.result,
        }
    lesson = await db.get(EasyLesson, reservation.lesson_id) if reservation.lesson_id else None
    if (
        lesson
        and lesson.status == "ready"
        and lesson.presentation_mode == "illustrated"
        and lesson.visual_status != "ready"
    ):
        failed = lesson.visual_status in {"failed", "cancelled"}
        return {
            "status": "failed" if failed else "preparing",
            "lesson_id": str(lesson.id),
            "message": "图解未能完成，可先查看原文" if failed else "图解准备中，可先查看原文",
        }
    return {
        "status": lesson.status if lesson else reservation.status,
        "lesson_id": str(lesson.id) if lesson else None,
        "message": reservation.fail_reason
        or ("课堂准备中" if not lesson or lesson.status != "ready" else "课堂已备好"),
    }
