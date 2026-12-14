"""章节结构和知识点是独立交付；批量生成在一笔事务中预留全部章节。"""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.generation import GenerationOperation
from app.services.generation_jobs import generation_jobs


def skeleton_key(draft_id: UUID, revision: int) -> str:
    return f"outline-skeleton:{draft_id}:{revision}"


def chapter_key(draft_id: UUID, revision: int, index: int) -> str:
    return f"outline-chapter:{draft_id}:{revision}:{index}"


def revision_key(draft_id: UUID, revision: int) -> str:
    return f"outline-revision:{draft_id}:{revision}"


async def reserve_chapters(db: AsyncSession, user_id: UUID, draft_id: UUID, revision: int, indices: list[int]) -> None:
    await generation_jobs.lock(db, user_id)
    for index in indices:
        await generation_jobs.reserve_attempt(
            db,
            user_id,
            "outline_generation",
            chapter_key(draft_id, revision, index),
            context={"draft_id": str(draft_id), "chapter_index": index, "revision": revision},
        )


async def release_pending(db: AsyncSession, user_id: UUID, draft_id: UUID) -> None:
    await generation_jobs.lock(db, user_id)
    rows = (
        await db.scalars(
            select(GenerationOperation).where(
                GenerationOperation.user_id == user_id,
                GenerationOperation.status == "reserved",
                GenerationOperation.feature.in_(("outline_skeleton", "outline_generation", "outline_revision")),
                GenerationOperation.context_json["draft_id"].as_string() == str(draft_id),
            )
        )
    ).all()
    for operation in rows:
        await generation_jobs.release(db, user_id, operation.id)
