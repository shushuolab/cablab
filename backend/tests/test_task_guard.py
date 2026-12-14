"""Independent tasks have no capacity quota; duplicate tasks retain their lock."""

import asyncio
from uuid import uuid4

import pytest
from app.services.task_guard import ActionBusyError, action_guard


@pytest.mark.asyncio
async def test_distinct_tasks_do_not_share_a_concurrency_cap():
    scope = f"test-{uuid4()}"
    ready = asyncio.Event()
    active = 0

    async def run():
        nonlocal active
        async with action_guard(scope, uuid4()):
            active += 1
            if active == 8:
                ready.set()
            await ready.wait()

    async with asyncio.timeout(10):
        await asyncio.gather(*(run() for _ in range(8)))
    assert active == 8


@pytest.mark.asyncio
async def test_duplicate_task_is_excluded_and_cancellation_releases_lock():
    scope, identity = f"test-{uuid4()}", uuid4()
    started = asyncio.Event()

    async def hold():
        async with action_guard(scope, identity):
            started.set()
            await asyncio.Event().wait()

    task = asyncio.create_task(hold())
    try:
        async with asyncio.timeout(10):
            await started.wait()
        with pytest.raises(ActionBusyError):
            async with action_guard(scope, identity):
                pytest.fail("Duplicate task acquired an occupied lock")
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    async with action_guard(scope, identity):
        pass
