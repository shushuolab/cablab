"""Ownership and cancellation of lesson generation tasks in the API worker."""

import asyncio
from collections.abc import Awaitable
from uuid import UUID

_tasks: dict[UUID, asyncio.Task] = {}
_owners: dict[UUID, UUID] = {}


def running(lesson_id: UUID) -> bool:
    task = _tasks.get(lesson_id)
    return task is not None and not task.done()


def launch(lesson_id: UUID, work: Awaitable) -> asyncio.Task:
    existing = _tasks.get(lesson_id)
    if existing is not None and not existing.done():
        close = getattr(work, "close", None)
        if close is not None:
            close()
        return existing
    task = asyncio.create_task(work)
    _tasks[lesson_id] = task

    def finished(done: asyncio.Task) -> None:
        if _tasks.get(lesson_id) is done:
            _tasks.pop(lesson_id, None)
            _owners.pop(lesson_id, None)
        if not done.cancelled():
            done.exception()

    task.add_done_callback(finished)
    return task


async def cancel_and_wait(lesson_id: UUID) -> None:
    task = _tasks.get(lesson_id)
    if task is None:
        return
    if not task.done() and not task.cancelling():
        task.cancel()
    # A cancelled HTTP request must not interrupt the generator's cleanup.
    await asyncio.shield(asyncio.gather(task, return_exceptions=True))


async def finish_write[T](work: Awaitable[T]) -> T:
    """Cancellation cannot interrupt a thread-backed write that would outlive deletion."""
    task = asyncio.ensure_future(work)
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await asyncio.gather(task, return_exceptions=True)
        raise


def set_owner(lesson_id: UUID, user_id: UUID) -> None:
    if _tasks.get(lesson_id) is asyncio.current_task():
        _owners[lesson_id] = user_id


def owned_by(lesson_id: UUID, user_id: UUID) -> bool:
    return _owners.get(lesson_id) == user_id
