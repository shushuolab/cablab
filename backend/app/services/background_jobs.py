"""单机后台任务。数据库记录负责恢复，任务锁阻止多个 API 进程重复执行。"""

import asyncio
import logging
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import async_session_factory
from app.models.background_job import BackgroundJob
from app.services.task_guard import ActionBusyError, action_guard

logger = logging.getLogger(__name__)
INTERNAL_SEARCH_TASKS = {"zhihu_search": "zhihu", "web_search": "web"}
MATERIAL_TASK = "material_normalize"


def utcnow() -> datetime:
    return datetime.now(UTC)


async def enqueue(db: AsyncSession, task_type: str, payload: dict, business_key: str, deadline: datetime) -> UUID:
    identity = await db.scalar(
        insert(BackgroundJob)
        .values(task_type=task_type, payload=payload, business_key=business_key, deadline=deadline)
        .on_conflict_do_nothing(index_elements=[BackgroundJob.business_key])
        .returning(BackgroundJob.id)
    )
    if identity is None:
        identity = await db.scalar(select(BackgroundJob.id).where(BackgroundJob.business_key == business_key))
    return identity


async def cancel(identity: UUID) -> None:
    async with async_session_factory.begin() as db:
        await db.execute(
            update(BackgroundJob)
            .where(BackgroundJob.id == identity, BackgroundJob.status.in_(("pending", "running")))
            .values(status="cancelled")
        )


async def active(db: AsyncSession, identity: UUID) -> BackgroundJob:
    job = await db.get(BackgroundJob, identity, with_for_update=True, populate_existing=True)
    if job is None or job.status != "running" or job.deadline <= utcnow():
        raise ValueError("后台任务已结束")
    return job


async def execute(identity: UUID) -> bool:
    from app.services import material_pipeline, official_search, resources

    try:
        async with action_guard("background-job", identity):
            async with async_session_factory.begin() as db:
                job = await db.get(BackgroundJob, identity, with_for_update=True)
                if job is None or job.status not in ("pending", "running"):
                    return False
                job.status = "running"
            try:
                remaining = (job.deadline - utcnow()).total_seconds()
                async with asyncio.timeout(remaining):
                    if remaining <= 0:
                        raise TimeoutError("任务超时")
                    if job.task_type == MATERIAL_TASK:
                        result = await material_pipeline.normalize_material(job)
                    else:
                        result = await official_search.filter_search(job)
                        result = await resources.prepare_official_result(job.business_key, job.task_type, result)
                    async with async_session_factory.begin() as db:
                        row = await active(db, identity)
                        if job.task_type == MATERIAL_TASK:
                            await material_pipeline.accept_material_result(db, row, result)
                        else:
                            await resources.accept_result(db, row, result)
                        row.status = "succeeded"
            except Exception:
                logger.exception("后台任务未完成 job=%s", identity)
                if job.task_type == MATERIAL_TASK:
                    await material_pipeline.mark_failed(job, "资料整理未完成，已完成的内容已保留，可重新尝试。")
                async with async_session_factory.begin() as db:
                    await db.execute(
                        update(BackgroundJob)
                        .where(BackgroundJob.id == identity, BackgroundJob.status == "running")
                        .values(status="failed")
                    )
            return True
    except ActionBusyError:
        return False


async def run_queue(task_types: tuple[str, ...]) -> None:
    while True:
        settings = get_settings()
        enabled = (
            settings.material_processing_enabled if MATERIAL_TASK in task_types else settings.resource_discovery_enabled
        )
        try:
            if enabled:
                async with async_session_factory() as db:
                    identities = list(
                        await db.scalars(
                            select(BackgroundJob.id)
                            .where(
                                BackgroundJob.task_type.in_(task_types),
                                BackgroundJob.status.in_(("pending", "running")),
                            )
                            .order_by(BackgroundJob.created_at)
                            .limit(16)
                        )
                    )
                for identity in identities:
                    if await execute(identity):
                        break
        except Exception:
            logger.exception("读取后台任务失败")
        await asyncio.sleep(1)
