"""预约动画导演和独立视觉任务。音频成功后按真实时间轴制作，可独立重试。"""

import asyncio
import logging
from pathlib import Path
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select, update

from app.core.clock import now
from app.core.config import get_settings
from app.core.database import async_session_factory
from app.models.easy_lesson import EasyLesson
from app.models.lesson_reservation import LessonReservation
from app.services.ai_tracing import traced_resource
from app.services.generation_jobs import generation_jobs
from app.services.lesson_operations import component_key, finish_visual
from app.services.lesson_scene_director import VisualDirector
from app.services.storage import get_storage_backend
from app.services.task_guard import worker_action

logger = logging.getLogger(__name__)
_tasks: dict[UUID, asyncio.Task] = {}


def launch_visual_job(lesson_id: UUID) -> None:
    if lesson_id in _tasks:
        return
    task = asyncio.create_task(_run_visual_job(lesson_id))
    _tasks[lesson_id] = task

    def finished(done: asyncio.Task):
        _tasks.pop(lesson_id, None)
        if not done.cancelled() and done.exception():
            logger.error("动画任务异常: %s", lesson_id, exc_info=done.exception())

    task.add_done_callback(finished)


@traced_resource("lesson", "lesson_id")
async def _run_visual_job_inner(lesson_id: UUID) -> None:
    async with async_session_factory() as db:
        source = await db.get(EasyLesson, lesson_id)
        if source is None:
            return
        user_id, trace_key = source.user_id, source.ai_trace_key
        await generation_jobs.require_active(db, user_id, component_key(trace_key, "visual"))
        claimed = await db.execute(
            update(EasyLesson)
            .where(
                EasyLesson.id == lesson_id,
                EasyLesson.status == "ready",
                EasyLesson.visual_status == "queued",
            )
            .values(visual_status="generating", visual_started_at=now(), visual_attempts=EasyLesson.visual_attempts + 1)
        )
        await db.commit()
        if not claimed.rowcount:
            return
        lesson = await db.get(EasyLesson, lesson_id)
        director = None
        try:
            director = VisualDirector(lesson)
            async with asyncio.timeout(3600):
                manifest = await director.run()
            await db.refresh(lesson)
            if lesson.visual_status != "generating" or lesson.script_json["revision"] != manifest["script_revision"]:
                return
            if getattr(lesson, "evidence_snapshot", None):
                from uuid import UUID

                from app.services.material_grounding import load_context, review_output

                evidence = await load_context(
                    db,
                    lesson.user_id,
                    [UUID(str(k)) for k in (lesson.kp_ids or [lesson.kp_id]) if k],
                    snapshot=lesson.evidence_snapshot,
                )
                if evidence:
                    evidence.prompt()
                    issues = await review_output(
                        evidence,
                        {"storyboards": director.draft.get("storyboards"), "designs": director.draft.get("designs")},
                    )
                    if issues:
                        raise ValueError("图解资料事实校验未通过：" + "；".join(issues))
            await generation_jobs.lock(db, user_id)
            await db.refresh(lesson, with_for_update=True)
            if lesson.visual_status != "generating" or lesson.script_json["revision"] != manifest["script_revision"]:
                return
            lesson.visual_manifest = manifest
            lesson.visual_status = "ready"
            lesson.visual_error = None
            lesson.visual_progress = None
            await db.execute(
                update(LessonReservation)
                .where(
                    LessonReservation.lesson_id == lesson_id,
                    LessonReservation.status == "generating",
                )
                .values(status="ready", fail_reason=None)
            )
            await finish_visual(db, user_id, trace_key)
            await db.commit()
        except asyncio.CancelledError:
            await db.rollback()
            await db.execute(
                update(EasyLesson)
                .where(
                    EasyLesson.id == lesson_id,
                    EasyLesson.visual_status == "generating",
                )
                .values(visual_status="queued", visual_progress="图解等待继续")
            )
            await db.commit()
            raise
        except Exception:
            logger.exception("图解制作失败，保留音频与原文: %s", lesson_id)
            await db.rollback()
            await generation_jobs.lock(db, user_id)
            await generation_jobs.finish_resource(db, user_id, component_key(trace_key, "visual"), cancelled=True)
            await db.execute(
                update(EasyLesson)
                .where(EasyLesson.id == lesson_id)
                .values(
                    visual_status="failed",
                    visual_error="图解未能完成，可查看原文或重试图解",
                    visual_progress=None,
                )
            )
            await db.execute(
                update(LessonReservation)
                .where(
                    LessonReservation.lesson_id == lesson_id,
                    LessonReservation.status == "generating",
                )
                .values(status="failed", fail_reason="图解未能完成，语音和原文已保留")
            )
            await db.commit()


async def resume_visual_jobs() -> None:
    from datetime import timedelta

    async with async_session_factory() as db:
        # 只恢复过期租约，超过1小时制作预算后再留5分钟余量，避免抢走仍然存活的任务。
        await db.execute(
            update(EasyLesson)
            .where(
                EasyLesson.visual_status == "generating",
                EasyLesson.visual_started_at < now() - timedelta(minutes=65),
            )
            .values(visual_status="queued")
        )
        await db.commit()
        ids = (
            (
                await db.execute(
                    select(EasyLesson.id)
                    .where(
                        EasyLesson.status == "ready",
                        EasyLesson.visual_status == "queued",
                    )
                    .limit(4)
                )
            )
            .scalars()
            .all()
        )
    for lesson_id in ids:
        launch_visual_job(lesson_id)


async def retry_visual(user_id: UUID, lesson_id: UUID) -> None:
    async with async_session_factory() as db:
        await generation_jobs.lock(db, user_id)
        lesson = await db.get(EasyLesson, lesson_id, with_for_update=True)
        if not lesson or lesson.user_id != user_id:
            raise HTTPException(404, "课堂不存在")
        if lesson.presentation_mode != "illustrated" or lesson.status != "ready" or not lesson.script_json:
            raise HTTPException(409, "此课堂暂无可重试的图解")
        if lesson.visual_status in {"queued", "generating", "ready"}:
            return
        if lesson.visual_attempts >= 3:
            raise HTTPException(409, "图解重试次数已达上限")
        reservation = await db.scalar(
            select(LessonReservation).where(LessonReservation.lesson_id == lesson_id).limit(1)
        )
        if reservation is None:
            raise HTTPException(409, "请重新制作这节图解课堂")
        await generation_jobs.reserve_attempt(
            db,
            user_id,
            "lesson_visual",
            component_key(lesson.ai_trace_key, "visual"),
            context={"minutes": reservation.duration_minutes, "outline_id": str(reservation.outline_id)},
        )
        lesson.visual_status = "queued"
        lesson.visual_error = None
        await db.execute(
            update(LessonReservation)
            .where(
                LessonReservation.lesson_id == lesson_id,
                LessonReservation.status == "failed",
            )
            .values(status="generating", fail_reason=None)
        )
        await db.commit()
    launch_visual_job(lesson_id)


async def stop_visual_jobs() -> None:
    tasks = list(_tasks.values())
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


async def cancel_visual(user_id: UUID, lesson_id: UUID) -> None:
    async with async_session_factory() as db:
        await generation_jobs.lock(db, user_id)
        lesson = await db.get(EasyLesson, lesson_id, with_for_update=True)
        if not lesson or lesson.user_id != user_id:
            raise HTTPException(404, "课堂不存在")
        if lesson.visual_status not in {"queued", "generating"}:
            return
        await generation_jobs.finish_resource(db, user_id, component_key(lesson.ai_trace_key, "visual"), cancelled=True)
        lesson.visual_status = "cancelled"
        lesson.visual_progress = None
        await db.execute(
            update(LessonReservation)
            .where(
                LessonReservation.lesson_id == lesson_id,
                LessonReservation.status == "generating",
            )
            .values(status="cancelled")
        )
        await db.commit()
    if task := _tasks.get(lesson_id):
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def purge_visual_assets(db, lesson: EasyLesson) -> None:
    """删除课堂时清理图解。不能在持有删除事务锁时等待生成任务退出。"""
    import shutil

    lesson.visual_status = "cancelled"
    await db.flush()
    if task := _tasks.get(lesson.id):
        task.cancel()
    keys = set((lesson.visual_draft or {}).get("asset_keys", []))
    for scene in [
        *(lesson.visual_manifest or {}).get("scenes", []),
        *(lesson.visual_draft or {}).get("scenes", {}).values(),
    ]:
        if scene.get("image_key"):
            keys.add(scene["image_key"])
        keys.update(part["mask_key"] for part in scene.get("parts", []) if part.get("mask_key"))
        keys.update(part["image_key"] for part in scene.get("parts", []) if part.get("image_key"))
    root = Path(get_settings().storage_local_path) / "lesson-visual-cache" / str(lesson.id)
    # 同机缓存也包含尚未发布的旧版本，清理升级前没有账本的资源。
    for image in root.glob("*/*/image.png"):
        relative = image.relative_to(root).as_posix()
        keys.add(f"lesson-visuals/{lesson.user_id}/{lesson.id}/{relative}")
    for key in keys:
        try:
            await get_storage_backend().delete(key)
        except Exception:
            logger.warning("图解资源清理失败: %s", lesson.id, exc_info=True)
    await asyncio.to_thread(shutil.rmtree, root, True)


@worker_action("lesson-visual")
async def _run_visual_job(lesson_id: UUID) -> None:
    async with async_session_factory() as db:
        row = await db.get(EasyLesson, lesson_id)
        if row is None:
            return
        user_id, key = row.user_id, component_key(row.ai_trace_key, "visual")
    async with generation_jobs.active_resource(user_id, key):
        await _run_visual_job_inner(lesson_id)
