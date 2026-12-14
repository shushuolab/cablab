"""轻松一课预定调度器。

独立模块管理预定任务的生命周期, 由 main.py 生命周期以固定间隔驱动:
  传播 -> 清扫 -> 更新准备时间 -> 认领

- 传播: 把已关联课堂的 generating 预定按课堂状态收敛 (ready/失败后重试或 failed)。
- 清扫: 处理卡死 (generating 但课堂长时间 preparing) 与孤儿 (lesson_id 为空) 记录。
- 准备时间: 按课堂形式和时长更新提前准备时间。
- 认领: 到达启动时间的 pending 预定创建课堂并启动后台生成任务。

预约时间按统一时钟计算。
"""

import asyncio
import logging
from datetime import timedelta

from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import now, real_now
from app.core.config import get_settings
from app.core.database import async_session_factory
from app.models.easy_lesson import EasyLesson
from app.models.lesson_reservation import LessonReservation
from app.services import lesson_tasks
from app.services.easy_lesson_service import (
    create_reserved_lesson,
    prepare_reserved_lesson_task,
    resume_stopping_lessons,
)
from app.services.generation_jobs import generation_jobs
from app.services.lesson_operations import release_lesson
from app.services.lesson_preparation import preparation_lead_minutes

logger = logging.getLogger(__name__)

# 跟踪已启动的生成任务, 防止被垃圾回收
_background_tasks: set[asyncio.Task] = set()


def _launch_generation(lesson_id, reservation_id) -> None:
    """启动预定课堂后台生成任务。"""
    task = lesson_tasks.launch(lesson_id, prepare_reserved_lesson_task(lesson_id, reservation_id))
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)


# ---------------------------------------------------------------------------
# 阶段一: 传播课堂状态
# ---------------------------------------------------------------------------


async def _propagate_lesson_states(db: AsyncSession) -> None:
    """分别处理每个预约，先锁定生成任务再锁定预约。终止的任务由用户主动重试。"""
    rows = (
        await db.scalars(
            select(LessonReservation).where(
                LessonReservation.status == "generating",
            )
        )
    ).all()
    identities = [(r.id, r.user_id) for r in rows]
    await db.commit()
    for identity, user_id in identities:
        await generation_jobs.lock(db, user_id)
        r = await db.get(LessonReservation, identity, populate_existing=True, with_for_update=True)
        if r is None or r.status != "generating":
            await db.commit()
            continue
        lesson = await db.get(EasyLesson, r.lesson_id) if r.lesson_id else None
        if lesson and lesson.status == "ready":
            if r.presentation_mode == "illustrated" and lesson.visual_status not in ("ready", "failed"):
                await db.commit()
                continue
            r.status = (
                "failed" if r.presentation_mode == "illustrated" and lesson.visual_status == "failed" else "ready"
            )
            r.fail_reason = "图解未完成，音频和文稿已保留" if r.status == "failed" else None
        elif lesson is None or lesson.status == "failed":
            r.status, r.fail_reason = "failed", "课堂未完成，可重新制作"
            await release_lesson(db, user_id, r.ai_trace_key)
        await db.commit()


async def _sweep_stale_generating(db: AsyncSession) -> None:
    """活跃任务不受业务时间跳转影响；进程中断后的孤立任务退回原预留。"""
    threshold = real_now() - timedelta(minutes=get_settings().lesson_reservation_stale_generating_minutes)
    rows = (
        await db.scalars(
            select(LessonReservation).where(
                LessonReservation.status.in_(("generating", "validating")),
            )
        )
    ).all()
    identities = [(r.id, r.user_id, r.lesson_id) for r in rows]
    await db.commit()
    for identity, user_id, lesson_id in identities:
        from app.services.task_guard import action_running

        if lesson_id and (lesson_tasks.running(lesson_id) or await action_running("lesson-audio", lesson_id)):
            continue
        await generation_jobs.lock(db, user_id)
        r = await db.get(LessonReservation, identity, populate_existing=True, with_for_update=True)
        if r is None or r.status not in ("generating", "validating") or r.updated_at >= threshold:
            await db.commit()
            continue
        lesson = await db.get(EasyLesson, r.lesson_id) if r.lesson_id else None
        if lesson and lesson.status in ("ready", "failed", "stopping"):
            await db.commit()
            continue
        if lesson:
            lesson.status = "failed"
            lesson.progress_stage = lesson.progress_message = lesson.progress_pct = None
        r.status, r.fail_reason = "failed", "制作已中断，可以重新制作"
        await release_lesson(db, user_id, r.ai_trace_key)
        await db.commit()


# ---------------------------------------------------------------------------
# 阶段三: 更新准备时间
# ---------------------------------------------------------------------------


async def _refresh_preparation_times(db: AsyncSession) -> None:
    """按课堂形式和时长更新提前准备时间，不按批次错峰。"""
    current = now()
    rows = (
        (
            await db.execute(
                select(LessonReservation).where(
                    LessonReservation.status == "pending",
                    LessonReservation.attempts == 0,
                    LessonReservation.scheduled_at > current,
                )
            )
        )
        .scalars()
        .all()
    )
    for row in rows:
        target = max(
            current,
            row.scheduled_at - timedelta(minutes=preparation_lead_minutes(row.duration_minutes, row.presentation_mode)),
        )
        if target < row.start_generation_at:
            row.start_generation_at = target
    await db.commit()


# ---------------------------------------------------------------------------
# 阶段四: 认领到期预定
# ---------------------------------------------------------------------------


async def _claim_due(db: AsyncSession) -> None:
    """认领到达启动时间的 pending 预定, 创建课堂并启动生成。

    先收集到期预定 ID, 再逐条重新加锁获取并处理 —— 避免在循环内提交后,
    已加载的 ORM 对象过期导致异步懒加载 (MissingGreenlet)。
    """
    current = now()

    result = await db.execute(
        select(LessonReservation.id)
        .where(
            and_(
                LessonReservation.status == "pending",
                LessonReservation.start_generation_at <= current,
            )
        )
        .order_by(LessonReservation.start_generation_at, LessonReservation.created_at)
    )
    due_ids = [row[0] for row in result.all()]

    for rid in due_ids:
        await _claim_one(db, rid, current)


async def _claim_one(db: AsyncSession, reservation_id, current) -> None:
    """处理单条到期预定，独立认领并启动制作。"""
    settings = get_settings()
    missed_grace = timedelta(minutes=settings.lesson_reservation_missed_grace_minutes)

    from app.models.outline import Outline

    outline_id = (
        await db.execute(select(LessonReservation.outline_id).where(LessonReservation.id == reservation_id))
    ).scalar_one_or_none()
    if outline_id is None:
        return
    owner_id = await db.scalar(select(LessonReservation.user_id).where(LessonReservation.id == reservation_id))
    if owner_id is None:
        return
    await generation_jobs.lock(db, owner_id)
    acquired = (
        await db.execute(
            select(Outline.id).where(Outline.id == outline_id).with_for_update(skip_locked=True, key_share=True)
        )
    ).scalar_one_or_none()
    if acquired is None:
        return
    # 重新加锁获取该行 (其他进程已锁定则跳过), 保证拿到最新状态
    locked = await db.execute(
        select(LessonReservation)
        .where(LessonReservation.id == reservation_id)
        .with_for_update(skip_locked=True)
        .execution_options(populate_existing=True)
    )
    r = locked.scalar_one_or_none()
    if r is None or r.status != "pending":
        return

    # 错过时限: 超出宽限期则标记失败
    if current > r.scheduled_at + missed_grace:
        r.status = "failed"
        r.fail_reason = "已错过预定时间"
        await release_lesson(db, r.user_id, r.ai_trace_key)
        logger.info("预定已错过时限: reservation=%s", r.id)
        await db.commit()
        return

    lesson, needs_generation = await create_reserved_lesson(db, r)

    # 同事务内翻转状态并关联课堂
    r.lesson_id = lesson.id
    r.attempts += 1
    if needs_generation:
        r.status = "generating"
    elif lesson.status == "ready" and (r.presentation_mode == "audio" or lesson.visual_status == "ready"):
        r.status = "ready"
    else:  # preparing: 关联已有生成任务, 由传播阶段收敛
        r.status = "generating"
    lesson_id = lesson.id
    rid = r.id
    await db.commit()

    if needs_generation:
        logger.info("认领预定并启动生成: reservation=%s, lesson=%s", rid, lesson_id)
        _launch_generation(lesson_id, rid)
    return


# ---------------------------------------------------------------------------
# 对外入口
# ---------------------------------------------------------------------------


async def _resume_speech(db: AsyncSession) -> None:
    """Reattach frozen reserved lessons after an API process restart, without repeating the writer."""
    rows = await db.execute(
        select(EasyLesson, LessonReservation.id)
        .join(LessonReservation, LessonReservation.lesson_id == EasyLesson.id)
        .where(
            EasyLesson.status == "preparing",
            LessonReservation.status == "generating",
            EasyLesson.script_json.is_not(None),
            EasyLesson.tts_metadata.is_not(None),
        )
    )
    recover = []
    for lesson, reservation_id in rows:
        if (
            isinstance(lesson.script_json, dict)
            and isinstance(lesson.tts_metadata, dict)
            and lesson.script_json.get("revision")
            and lesson.tts_metadata.get("script_revision") == lesson.script_json.get("revision")
            and not lesson_tasks.running(lesson.id)
        ):
            lesson.progress_stage = "resuming_tts"
            lesson.progress_message = "正在恢复课堂语音..."
            lesson.updated_at = now()
            recover.append((lesson.id, reservation_id))
    if recover:
        await db.commit()
        for lesson_id, reservation_id in recover:
            _launch_generation(lesson_id, reservation_id)


async def tick() -> None:
    """执行一轮调度: 传播 -> 清扫 -> 更新准备时间 -> 认领。每个阶段独立容错。"""
    async with async_session_factory() as db:
        from app.services.lesson_schedule import tick as schedule_tick
        from app.services.lesson_visual import resume_visual_jobs

        await resume_stopping_lessons()
        await resume_visual_jobs()
        await schedule_tick(db)
        try:
            await _propagate_lesson_states(db)
        except Exception:
            logger.exception("预定调度传播阶段异常")
            await db.rollback()

        try:
            await _resume_speech(db)
            await _sweep_stale_generating(db)
        except Exception:
            logger.exception("预定调度清扫阶段异常")
            await db.rollback()

        try:
            await _refresh_preparation_times(db)
        except Exception:
            logger.exception("预定调度准备时间更新异常")
            await db.rollback()

        try:
            await _claim_due(db)
        except Exception:
            logger.exception("预定调度认领阶段异常")
            await db.rollback()


async def scheduler_loop() -> None:
    """调度器主循环: 先执行一次 (重启恢复), 之后按固定间隔轮询。"""
    settings = get_settings()
    interval = settings.lesson_scheduler_interval_seconds
    logger.info("轻松一课预定调度器已启动, 周期 %d 秒", interval)
    while True:
        try:
            await tick()
        except asyncio.CancelledError:
            logger.info("预定调度器收到取消信号, 正在退出")
            raise
        except Exception:
            logger.exception("预定调度器循环异常")

        await asyncio.sleep(interval)
