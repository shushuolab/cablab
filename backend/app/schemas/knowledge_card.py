"""知识卡片 API schemas (snake_case 原样透传, house 约定)。"""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, Field, field_validator

from app.schemas.card_diagram import CardDiagram, strip_legacy_diagram_icons


class CardSectionResponse(BaseModel):
    heading: str
    body_markdown: str


class CardContentResponse(BaseModel):
    version: int
    diagram: CardDiagram | None = None
    key_reminder: str = ""
    one_liner: str
    key_terms: list[str] = Field(default_factory=list)
    sections: list[CardSectionResponse] = Field(default_factory=list)

    @field_validator("diagram", mode="before")
    @classmethod
    def discard_legacy_icons(cls, value):
        return strip_legacy_diagram_icons(value)


class CardChatMessageResponse(BaseModel):
    attachment_ids: list[str] | None = None
    seq: int
    role: str
    content: str
    created_at: datetime


class CardConversationResponse(BaseModel):
    """仅含可见消息 (seq > cleared_upto_seq, 服务端已过滤)。"""

    messages: list[CardChatMessageResponse] = Field(default_factory=list)
    cleared_upto_seq: int = 0


class KnowledgeCardBundleResponse(BaseModel):
    """GET /knowledge-cards/{kp_id} 的只读 bundle。

    status: not_generated (无卡行) / pending / generating / ready / failed。
    conversation: 从未聊过的 KP 为 None (对话行首聊才建)。
    """

    kp_id: UUID
    status: str
    card: CardContentResponse | None = None
    revision: int = 0
    error_message: str | None = None
    generated_at: datetime | None = None
    generation_activity: str | None = None
    sources: list[dict] = Field(default_factory=list)
    conversation: CardConversationResponse | None = None


class CardChatRequest(BaseModel):
    request_id: UUID
    message: str = Field(min_length=1, max_length=2000)


class CardChatTurnResponse(BaseModel):
    """回合后的全部可见消息 (服务端权威, 前端整体替换)。"""

    card: CardContentResponse | None = None
    sources: list[dict] = Field(default_factory=list)
    revision: int = 0
    messages: list[CardChatMessageResponse]
    cleared_upto_seq: int


class CardChatClearResponse(BaseModel):
    cleared_upto_seq: int
