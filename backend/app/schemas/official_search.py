"""Server-owned search jobs and bounded, auditable AI selection."""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field, model_validator


class OfficialSearchRequest(BaseModel):
    user_id: UUID
    query: str = Field(min_length=1, max_length=150)
    limit: int = Field(default=4, ge=1, le=10)
    candidate_limit: int = Field(default=20, ge=10, le=20)
    requirements: str = Field(default="", max_length=4000)
    exclude_urls: list[str] = Field(default_factory=list, max_length=500)


class OfficialFilterDecision(BaseModel):
    selected_ids: list[str] = Field(max_length=20)
    next_action: Literal["stop", "rewrite"]
    next_query: str | None = Field(min_length=1, max_length=150)

    @model_validator(mode="after")
    def valid_decision(self):
        if len(set(self.selected_ids)) != len(self.selected_ids):
            raise ValueError("候选选择不能重复")
        if self.next_action == "rewrite":
            if self.next_query is None:
                raise ValueError("改词必须提供关键词")
            self.next_query = self.next_query.strip()
            if not self.next_query or any(ord(c) < 32 for c in self.next_query):
                raise ValueError("搜索词不能为空或包含控制字符")
        elif self.next_query is not None:
            raise ValueError("只有改词决策可以提供新关键词")
        return self


class OfficialCandidate(BaseModel):
    candidate_id: str
    source: Literal["zhihu", "web", "wechat", "bilibili"]
    title: str = Field(min_length=1, max_length=1000)
    publisher: str = Field(default="", max_length=300)
    url: str = Field(max_length=4000)
    metadata: dict = Field(default_factory=dict)
    search_round: int = Field(ge=1, le=2)
    search_rank: int = Field(ge=1, le=10)


class OfficialRound(BaseModel):
    query: str
    requested: int = Field(ge=1, le=10)
    api_started: bool = False
    rows: list[OfficialCandidate] | None = None
    ai_started: bool = False
    decision: OfficialFilterDecision | None = None


class OfficialSearchResult(BaseModel):
    source: Literal["zhihu", "web"]
    query: str
    requested: int = Field(ge=1, le=10)
    complete: bool
    items: list[OfficialCandidate] = Field(max_length=10)
    rounds: list[OfficialRound] = Field(max_length=2)
    warnings: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def valid_selection(self):
        selected = []
        for index, entry in enumerate(self.rounds):
            if not entry.decision:
                continue
            if not entry.api_started or not entry.ai_started or entry.rows is None:
                raise ValueError("筛选缺少执行记录")
            candidates = {item.candidate_id: item for item in entry.rows}
            if len(candidates) != len(entry.rows) or len(candidates) > entry.requested:
                raise ValueError("本轮候选数量无效")
            if any(identity not in candidates for identity in entry.decision.selected_ids):
                raise ValueError("选择不属于本轮候选")
            selected.extend(candidates[identity] for identity in entry.decision.selected_ids)
            if index == 1 and entry.decision.next_action != "stop":
                raise ValueError("第二轮必须停止")
            if (
                index == 0
                and len(self.rounds) == 2
                and (entry.decision.next_action != "rewrite" or self.rounds[1].query != entry.decision.next_query)
            ):
                raise ValueError("第二轮关键词与改写决策不一致")
        selected.sort(key=lambda item: (item.search_round, item.search_rank))
        if self.items != selected or len(selected) > self.requested:
            raise ValueError("最终资料与筛选决策不一致")
        if len({item.url for item in selected}) != len(selected):
            raise ValueError("最终资料重复")
        if self.complete != (len(selected) == self.requested):
            raise ValueError("完成状态与数量不一致")
        return self
