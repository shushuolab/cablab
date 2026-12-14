"""KnowledgePoint（知识点）模型。

知识点的原子单元，属于某个学习大纲（Outline），
是生成题目和安排复习计划的最小粒度。
"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class KnowledgePoint(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """知识点。

    字段说明：
    - outline_id: 所属大纲 ID
    - chapter_index: 在大纲中的章节序号，用于排序和分组
    - title: 知识点标题（如 "Python 列表推导式"）
    - description: 详细描述，作为 AI 生成题目的上下文依据
    - mastery_tag: 掌握度标签（unknown / partial / mastered）
    - question_context: AI 生成题目时使用的额外上下文 JSON
    - order_index: 同一章节内的排序序号
    - has_answer_records: 是否已有答题记录（加速统计）
    - user_note: 用户对该知识点的个性化期望（引导式创建时采集）
    - reference_links: AI 引导式创建对话中沉淀的参考资料链接（[{url, note}]，
      note 说明链接是什么/什么时候有用；供出题/问一问/轻松一课按链接抓取最新
      信息，不对前端展示）
    """

    __tablename__ = "knowledge_points"

    removed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    assessment_basis: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    outline_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("outlines.id"),
        nullable=False,
        index=True,
        comment="所属学习大纲 ID",
    )
    chapter_index: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        comment="章节序号，用于按章分组和排序",
    )
    title: Mapped[str] = mapped_column(
        String(256),
        nullable=False,
        comment="知识点标题",
    )
    description: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default="",
        comment="知识点详细描述，供 AI 生成题目时参考",
    )
    mastery_tag: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="unknown",
        comment="掌握度标签：unknown（未学）、partial（部分掌握）、mastered（已掌握）",
    )
    question_context: Mapped[dict] = mapped_column(
        JSON,
        nullable=False,
        default=dict,
        comment="生成题目时的额外上下文（JSON 对象）",
    )
    order_index: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        comment="章节内排序序号",
    )
    has_answer_records: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        comment="是否已有答题记录（用于快速统计）",
    )
    user_note: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
        comment="用户对该知识点的个性化期望(引导式创建时采集), 注入出题/轻松一课/对答如流",
    )
    reference_links: Mapped[list | None] = mapped_column(
        JSON,
        nullable=True,
        comment="AI 引导式创建时沉淀的参考资料链接 [{url, note}], 供出题/问一问/轻松一课抓取最新信息; 不对外展示",
    )
