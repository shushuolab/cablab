"""卡片搜索与抓取共享预算、错误计数和活动隔离。"""

from unittest.mock import AsyncMock

import pytest
from app.services.agent_activity import clear_activity, get_activity
from app.services.card_research import CardResearchBudget
from pydantic import BaseModel


class NoParams(BaseModel):
    pass


@pytest.mark.asyncio
async def test_shared_budget_and_activity_isolation():
    generation = CardResearchBudget("card_generation:test", limit=2)
    chat = CardResearchBudget("card_chat:test", limit=2)
    handler = AsyncMock(return_value="资料内容")
    try:
        await generation.wrap("web_search", handler)(NoParams())
        assert get_activity(generation.activity_key) == "web_search"
        await chat.wrap("web_fetch", handler)(NoParams())
        assert chat.used == 1 and generation.used == 1
        await generation.wrap("web_fetch", handler)(NoParams())
        assert not generation.available("web_search")
        assert not generation.available("web_fetch")
        assert generation.available("set_card_overview")
        assert get_activity(generation.activity_key) == "card_writing"
        result = await generation.wrap("web_search", handler)(NoParams())
        assert "budget exhausted" in result
        assert handler.await_count == 3
    finally:
        clear_activity(generation.activity_key)
        clear_activity(chat.activity_key)


@pytest.mark.asyncio
async def test_failed_network_call_consumes_budget():
    budget = CardResearchBudget("card_generation:error", limit=1)
    handler = AsyncMock(side_effect=RuntimeError("网络异常"))
    try:
        with pytest.raises(RuntimeError):
            await budget.wrap("web_fetch", handler)(NoParams())
        assert budget.used == 1
        assert not budget.available("web_search")
        assert get_activity(budget.activity_key) == "card_writing"
    finally:
        clear_activity(budget.activity_key)
