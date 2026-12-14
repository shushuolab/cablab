"""知识卡研究预算：搜索和抓取共用额度，用完后撤下工具并转入生成。"""

from collections.abc import Awaitable, Callable

from pydantic import BaseModel

from app.services.agent_activity import mark_tool_start

WEB_TOOL_NAMES = frozenset({"web_search", "web_fetch"})
CARD_RESEARCH_LIMIT = 5


class CardResearchBudget:
    def __init__(
        self, activity_key: str | None, limit: int = CARD_RESEARCH_LIMIT, writing_activity: str | None = "card_writing"
    ) -> None:
        self.activity_key = activity_key
        self.limit = limit
        self.used = 0
        self.writing_activity = writing_activity

    def _mark(self, activity: str | None) -> None:
        if self.activity_key is not None and activity is not None:
            mark_tool_start(self.activity_key, activity)

    def available(self, name: str) -> bool:
        return name not in WEB_TOOL_NAMES or self.used < self.limit

    def wrap(self, name: str, handler: Callable[[BaseModel], Awaitable[str]]) -> Callable[[BaseModel], Awaitable[str]]:
        async def wrapped(params: BaseModel) -> str:
            if not self.available(name):
                return "Research budget exhausted. Generate from the available evidence; do not search or fetch again."
            self.used += 1
            self._mark(name)
            try:
                result = await handler(params)
            except BaseException:
                self._mark(self.writing_activity)
                raise
            if self.used >= self.limit:
                self._mark(self.writing_activity)
                result += f"\n\nResearch budget ({self.limit} search/fetch calls) is exhausted. These tools will be removed. Produce the final artifact from available evidence now; omit unsupported details rather than inventing them."
            return result

        return wrapped
