"""知识卡片与卡片对话模型 (Knowledge Card & Card Chat)。

知识卡 = 每 KP 一张的 AI 生成知识讲义 (首次翻面懒生成 + 落库缓存, 内容固定);
卡片对话 = KP 维度单条持久 AI 家教对话 (结构性隔离: 对话上下文不含任何题目),
消息以会话内单调 seq 排序, 清空走墓碑水位 (cleared_upto_seq), 增量滚动摘要
(summary_upto_seq 水位) 经 content_summary 调度器消化后汇入知识点学习快照
(第 5 个材料源), 墓碑消息在摘要消化后才物理删除。

红线 (竞态复核依据): CardChatConversation.updated_at (TimestampMixin onupdate)
是摘要调度器判定"AI 生成期间有新消息/清空"的依据 -- 每轮对话与清空操作都必须
触碰 conversation 行 (next_seq 原子分配 / 水位写入天然保证), 不得新增绕过该行
写入的消息路径, 否则竞态复核失效。
"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import JSON, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class KpKnowledgeCard(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """知识卡: 每 KP 一张, 懒生成后内容固定 (缓存)。

    字段说明:
    - kp_id: 每 KP 一卡 (KP 删除时级联删除)
    - user_id: 知识卡所属用户，用于归属校验和账号注销清理
    - status: 生成状态 pending / generating / ready / failed
    - card_json: 结构化卡片 {version, one_liner, key_terms, sections[{heading, body_markdown}]}
    - attempts / error_message: 重试计数与最近失败原因 (观测用, 不面向用户)
    - generated_at: ready 时刻
    """

    __tablename__ = "kp_knowledge_cards"

    evidence_snapshot: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    revision: Mapped[int] = mapped_column(Integer, default=0, server_default="0")

    kp_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("knowledge_points.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
        index=True,
        comment="知识点 ID (每 KP 一卡, KP 删除级联)",
    )
    user_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id"),
        nullable=False,
        index=True,
        comment="知识卡所属用户，用于归属校验和账号注销清理",
    )
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="pending",
        server_default="pending",
        comment="生成状态: pending / generating / ready / failed",
    )
    card_json: Mapped[dict | None] = mapped_column(
        JSON,
        nullable=True,
        comment="结构化卡片内容 (ready 时非空)",
    )
    attempts: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
        comment="生成尝试次数 (失败自动退避重试 +1)",
    )
    error_message: Mapped[str | None] = mapped_column(
        String(500),
        nullable=True,
        comment="最近失败原因 (观测用; 失败自动重试, 不面向用户)",
    )
    generated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        comment="ready 时刻",
    )


class CardChatConversation(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """KP 维度单条持久卡片对话 (首聊才建行)。

    字段说明:
    - summary_status / summary_attempts / summary / summary_generated_at:
      增量滚动摘要状态机 (dispute 同款列语义; 快照第 5 源水位线依据)
    - summary_upto_seq: digest 已消化的消息水位 (seq <= 此值已进入摘要)
    - cleared_upto_seq: 墓碑水位 (UI 与 AI 上下文只见 seq > 此值; 摘要消化后物理删)
    - next_seq: seq 原子分配器 (会话内单调; 允许空洞, 失败回合不回退)

    红线: updated_at 是摘要竞态复核依据, 见模块 docstring。
    """

    __tablename__ = "card_chat_conversations"

    kp_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("knowledge_points.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
        index=True,
        comment="知识点 ID (每 KP 一条对话, KP 删除级联)",
    )
    user_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id"),
        nullable=False,
        index=True,
        comment="归属 (摘要管线/orphan 扫描/注销清理)",
    )
    summary_status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="pending",
        server_default="pending",
        comment="摘要状态: pending / generating / ready / failed / skipped",
    )
    summary_attempts: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
        comment="摘要生成尝试次数 (受 content_summary_max_attempts 约束)",
    )
    summary: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
        comment="滚动 digest 正文 (增量合并, 非追加)",
    )
    summary_generated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        comment="摘要完成时间 (快照第 5 源水位线依据)",
    )
    summary_upto_seq: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
        comment="digest 已消化水位 (seq <= 此值已进入摘要; 0=从未)",
    )
    cleared_upto_seq: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
        comment="墓碑水位 (UI/AI 只见 seq > 此值; 摘要消化后物理删)",
    )
    next_seq: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=1,
        server_default="1",
        comment="seq 原子分配器 (会话内单调, 允许空洞)",
    )


class CardChatMessage(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """卡片对话消息行 (会话内 seq 单调)。

    seq 仅用于排序与水位线比较; 失败回合已预占的 seq 不回退 (空洞无害)。
    墓碑消息 (seq <= cleared_upto_seq) 在摘要消化后由调度器物理删除。
    """

    __tablename__ = "card_chat_messages"
    attachment_ids: Mapped[list | None] = mapped_column(JSON, nullable=True)
    __table_args__ = (UniqueConstraint("conversation_id", "seq", name="uq_card_chat_message_conv_seq"),)

    conversation_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("card_chat_conversations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        comment="所属对话 (删除级联)",
    )
    seq: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        comment="会话内单调序号 (从 1 起, 允许空洞)",
    )
    role: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        comment="角色: user / ai",
    )
    content: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        comment="消息正文 (markdown)",
    )
