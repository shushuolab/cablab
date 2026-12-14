"""知乎搜索请求与结果。"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class SearchRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True, str_strip_whitespace=True, extra="forbid")

    query: str = Field(alias="Query", min_length=1)
    count: int = Field(default=10, alias="Count", ge=1)


class ZhihuSearchRequest(SearchRequest):
    count: int = Field(default=10, alias="Count", ge=1, le=10)
    sort_by: str | None = Field(default=None, alias="SortBy")


class GlobalSearchRequest(SearchRequest):
    count: int = Field(default=10, alias="Count", ge=1, le=20)
    filter_expression: str | None = Field(default=None, alias="Filter")
    search_db: Literal["all", "realtime", "static"] = Field(default="all", alias="SearchDB")


class SearchComment(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    content: str = Field(alias="Content")


class ZhihuSearchItem(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    title: str = Field(alias="Title")
    content_type: str = Field(alias="ContentType")
    content_id: str = Field(alias="ContentID")
    content_text: str = Field(alias="ContentText")
    url: str = Field(alias="Url")
    # External sites may lack Zhihu-specific metadata; absence is not a zero count.
    comment_count: int | None = Field(default=None, alias="CommentCount")
    vote_up_count: int | None = Field(default=None, alias="VoteUpCount")
    author_name: str | None = Field(default=None, alias="AuthorName")
    author_avatar: str | None = Field(default=None, alias="AuthorAvatar")
    author_badge: str | None = Field(default=None, alias="AuthorBadge")
    author_badge_text: str | None = Field(default=None, alias="AuthorBadgeText")
    headline: str | None = Field(default=None, alias="Headline")
    edit_time: int | None = Field(default=None, alias="EditTime")
    create_time: int | None = Field(default=None, alias="CreateTime")
    authority_level: str | None = Field(default=None, alias="AuthorityLevel")
    ranking_score: float | None = Field(default=None, alias="RankingScore")
    comment_info_list: list[SearchComment] | None = Field(default=None, alias="CommentInfoList")


class ZhihuSearchResult(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    has_more: bool = Field(alias="HasMore")
    items: list[ZhihuSearchItem] = Field(alias="Items")
    search_hash_id: str | None = Field(default=None, alias="SearchHashId")
    empty_reason: str | None = Field(default=None, alias="EmptyReason")
