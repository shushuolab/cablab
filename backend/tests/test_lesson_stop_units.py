"""Cancellation closes the actual Agent runner's stream without a retry."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from app.services.agent_runner import AgentRunner


@pytest.mark.asyncio
async def test_agent_cancellation_closes_stream_and_does_not_retry():
    entered, closed = asyncio.Event(), asyncio.Event()

    class Stream:
        def __aiter__(self):
            return self

        async def __anext__(self):
            entered.set()
            await asyncio.Event().wait()
            raise StopAsyncIteration

        async def close(self):
            closed.set()

    create = AsyncMock(return_value=Stream())
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    runner = AgentRunner(client=client, model="test", stream=True, max_turn_retries=2)
    task = asyncio.create_task(runner.run(system_prompt="test", user_message="test"))
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert closed.is_set()
    assert create.await_count == 1


@pytest.mark.asyncio
async def test_duplicate_launch_cannot_orphan_a_running_agent():
    from uuid import uuid4

    from app.services import lesson_tasks

    entered = asyncio.Event()

    async def work():
        entered.set()
        await asyncio.Event().wait()

    lesson_id = uuid4()
    original = lesson_tasks.launch(lesson_id, work())
    await entered.wait()
    assert lesson_tasks.launch(lesson_id, work()) is original
    await lesson_tasks.cancel_and_wait(lesson_id)
    assert original.cancelled()
