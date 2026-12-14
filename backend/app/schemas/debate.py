"""辩论请求与可验证的 AI 产物。"""

from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, field_validator, model_validator

from app.schemas.web_evidence import WebEvidence

Side = Literal["pro", "con"]
Mascot = Literal["glyph", "fold", "hollow"]
OpponentLevel = Literal["beginner", "standard", "expert"]


class DebateCreate(BaseModel):
    outline_id: UUID
    request_id: UUID
    mascot: Mascot = "glyph"
    round_limit: Literal[3, 5, 7] = 5
    custom_title: str | None = Field(default=None, min_length=1, max_length=48)

    @field_validator("custom_title", mode="before")
    @classmethod
    def trim_title(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value


class DebateSetup(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    context: str = Field(min_length=1, max_length=200)
    boundaries: list[str] = Field(min_length=1, max_length=5)

    @field_validator("boundaries")
    @classmethod
    def clean_boundaries(cls, value: list[str]) -> list[str]:
        lines = [line.strip() for line in value]
        if any(not line or len(line) > 160 for line in lines):
            raise ValueError("每条讨论边界需为 1–160 字")
        return lines


class DebateCustomCheck(BaseModel):
    suitable: bool
    reason: str = Field(default="", max_length=140)
    suggested_title: str = Field(default="", max_length=48)

    @model_validator(mode="after")
    def explain_rejection(self):
        if not self.suitable and not self.reason.strip():
            raise ValueError("不适合辩论时需说明原因")
        return self


class DebateStart(BaseModel):
    side: Side
    opponent_level: OpponentLevel = "standard"


class DebateSend(BaseModel):
    request_id: UUID
    content: str = Field(min_length=1, max_length=2000)

    @field_validator("content")
    @classmethod
    def strip_content(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("发言不能为空")
        return value.strip()


class DebateAssist(BaseModel):
    request_id: UUID


class DebateSource(BaseModel):
    url: str = Field(default="", max_length=2000)
    material_reference: str | None = Field(
        default=None,
        max_length=180,
        description="Exact application-provided saved material reference, or null for a web source. Never invent IDs.",
    )
    title: str = Field(min_length=1, max_length=160)
    fact: str = Field(min_length=1, max_length=600)

    @field_validator("url")
    @classmethod
    def public_url(cls, value: str) -> str:
        if not value:
            return ""
        parsed = urlsplit(value.strip())
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise ValueError("来源需要有效的 HTTP(S) 链接")
        return value.strip()

    @model_validator(mode="after")
    def has_source(self):
        if not self.url and not self.material_reference:
            raise ValueError("请提供已读取的网页或学习资料引用")
        return self


class DebateTopic(BaseModel):
    model_config = ConfigDict(extra="forbid")
    _web_evidence: tuple[WebEvidence, ...] = PrivateAttr(default=())

    suitable: bool
    reason: str = Field(default="", max_length=140)
    suggested_title: str = Field(default="", max_length=48)
    title: str = Field(default="", max_length=48)
    context: str = Field(default="", max_length=200)
    context_label: str = Field(default="", max_length=36)
    pro_position: str = Field(default="", max_length=48)
    con_position: str = Field(default="", max_length=48)
    boundaries: list[str] = Field(default_factory=list, max_length=5)
    kp_ids: list[UUID] = Field(default_factory=list, max_length=3)
    facts: list[str] = Field(default_factory=list, max_length=8)
    sources: list[DebateSource] = Field(default_factory=list, max_length=6)

    @model_validator(mode="after")
    def complete_topic(self):
        if len(set(self.kp_ids)) != len(self.kp_ids):
            raise ValueError("关联知识点不能重复")
        if self.suitable:
            missing = [
                name
                for name in ("title", "context", "pro_position", "con_position", "kp_ids")
                if not getattr(self, name)
            ]
            if missing:
                raise ValueError("辩题缺少字段：" + ", ".join(missing))
        if not self.suitable and not self.reason:
            raise ValueError("不适合辩论时需说明原因")
        return self


class DebateTopicReview(BaseModel):
    title_proposal: str = Field(min_length=1, max_length=180)
    pro_meaning: str = Field(min_length=1, max_length=180)
    con_meaning: str = Field(min_length=1, max_length=180)
    pro_case: str = Field(max_length=300)
    con_case: str = Field(max_length=300)
    decisive_tradeoff: str = Field(max_length=240)
    genuine_tradeoff: bool
    same_scenario: bool
    defensible_sides: bool
    aligned_stances: bool
    neutral_facts: bool
    focused_and_concise: bool
    distinct_from_recent: bool
    issues: list[str] = Field(max_length=6)

    @property
    def approved(self) -> bool:
        return (
            all(
                value.strip() if isinstance(value, str) else value
                for key, value in self.model_dump().items()
                if key != "issues"
            )
            and not self.issues
        )

    @model_validator(mode="after")
    def explain_rejection(self):
        if not self.approved and not self.issues:
            raise ValueError("Rejected topics need concrete review issues")
        return self


class DebateSpeech(BaseModel):
    content: str = Field(min_length=1, max_length=120)

    @field_validator("content")
    @classmethod
    def strip_content(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("发言不能为空")
        return value.strip()


class DebateSpeechReview(BaseModel):
    draft_conclusion: str = Field(max_length=180)
    stance_consistent: bool
    issues: list[str] = Field(max_length=4)

    @property
    def approved(self) -> bool:
        return bool(self.draft_conclusion.strip()) and self.stance_consistent and not self.issues

    @model_validator(mode="after")
    def explain_rejection(self):
        if not self.approved and not self.issues:
            raise ValueError("Rejected speeches need concrete correction issues")
        return self


class DebateVerification(BaseModel):
    findings: str = Field(min_length=1, max_length=1500)
    verdict: Literal["supported", "refuted", "uncertain"]
    sources: list[DebateSource] = Field(default_factory=list, max_length=3)


class DebateJudgment(BaseModel):
    _web_evidence: tuple[WebEvidence, ...] = PrivateAttr(default=())

    model_config = {"extra": "forbid"}

    impact: int = Field(ge=-3, le=3)
    reason: str = Field(min_length=1, max_length=60)
    evidence_message_ids: list[UUID] = Field(default_factory=list, max_length=6)
    verification: DebateVerification | None = None


class DebateLearningItem(BaseModel):
    kp_id: UUID
    summary: str = Field(min_length=1, max_length=1000)


class DebateRecap(BaseModel):
    key_argument: str = Field(min_length=1, max_length=120)
    improvement: str = Field(min_length=1, max_length=120)
    takeaway: str = Field(min_length=1, max_length=140)
    learning_items: list[DebateLearningItem] = Field(default_factory=list, max_length=3)
