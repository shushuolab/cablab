"""课堂按交付部件结算：音频完成后可用，图解失败仅释放图解部分。"""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.generation_jobs import generation_jobs


def component_key(trace_key: UUID, component: str) -> str:
    return f"lesson-{component}:{trace_key}"


async def reserve_lesson(
    db: AsyncSession,
    user_id: UUID,
    trace_key: UUID,
    minutes: int,
    mode: str,
    *,
    outline_id: UUID | None = None,
) -> None:
    await generation_jobs.lock(db, user_id)
    context = {"minutes": minutes, "outline_id": str(outline_id) if outline_id else None}
    await generation_jobs.reserve_attempt(
        db,
        user_id,
        "lesson_audio",
        component_key(trace_key, "audio"),
        context=context,
    )
    if mode == "illustrated":
        await generation_jobs.reserve_attempt(
            db,
            user_id,
            "lesson_visual",
            component_key(trace_key, "visual"),
            context=context,
        )


async def release_lesson(db: AsyncSession, user_id: UUID, trace_key: UUID, *, failed: bool = False) -> None:
    for component in ("audio", "visual"):
        await generation_jobs.finish_resource(
            db, user_id, component_key(trace_key, component), cancelled=True, failed=failed
        )


async def finish_audio(db: AsyncSession, user_id: UUID, trace_key: UUID) -> None:
    await generation_jobs.finish_resource(db, user_id, component_key(trace_key, "audio"))


async def finish_visual(db: AsyncSession, user_id: UUID, trace_key: UUID) -> None:
    await generation_jobs.finish_resource(db, user_id, component_key(trace_key, "visual"))
