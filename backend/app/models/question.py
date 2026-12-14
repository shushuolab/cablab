"""Question（题目）模型。

每次学习会话中为某个知识点即时生成的题目，
生成后即归档，不会重复用于后续会话。
支持 pgvector 向量嵌入用于语义去重。
"""

from uuid import UUID

from pgvector.sqlalchemy import Vector
from sqlalchemy import JSON, Boolean, ForeignKey, String, Text
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin

# pgvector 列宽 = embedding 模型的输出维度, 二者必须一致;
# 更换 embedding 模型需要重建向量数据, 不是改配置就完事 (ai_call 同样引用)
EMBEDDING_DIMENSIONS = 2048


class Question(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """题目记录。

    字段说明：
    - outline_id: 所属大纲 ID
    - kp_id: 关联的知识点 ID
    - content_json: 题目内容 JSON（题干、选项、正确答案）
    - type: 题目类型（choice_single / true_false）
    - standard_answer: 标准答案文本
    - explanation: 答案解析（与题目一起生成并保存）
    - explanation_status: 解析可用状态（ready / failed）
    - embedding: 语义向量嵌入（pgvector），用于去重检测
    - is_bookmarked: 是否被用户收藏
    - is_in_error_book: 是否进入错题本
    """

    __tablename__ = "questions"

    generation_operation_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("generation_operations.id", ondelete="SET NULL"), nullable=True, unique=True
    )
    superseded: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")

    ai_trace_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    ai_trace_user_id: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)

    assessment: Mapped[dict | None] = mapped_column(JSON, nullable=True, comment="考察规格/目标/用途/审题结果")

    archive_context: Mapped[dict | None] = mapped_column(JSON, nullable=True, comment="删除目标时保存的历史来源信息")

    outline_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("outlines.id"),
        nullable=True,
        index=True,
        comment="所属学习大纲 ID",
    )
    kp_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("knowledge_points.id"),
        nullable=True,
        index=True,
        comment="关联的知识点 ID",
    )
    content_json: Mapped[dict] = mapped_column(
        JSON,
        nullable=False,
        comment="题目内容 JSON（题干、选项、正确答案）",
    )
    type: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="choice_single",
        comment="题目类型（choice_single / true_false）",
    )
    standard_answer: Mapped[str | list[str] | dict[str, str]] = mapped_column(
        JSON,
        nullable=False,
        comment="结构化标准答案（JSON 字符串、数组或对象）",
    )
    explanation: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
        comment="答案解析（与题目一起生成并保存）",
    )
    explanation_status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="failed",
        server_default="failed",
        comment="解析可用状态：ready（已完成）、failed（无可用解析）",
    )
    embedding: Mapped[list | None] = mapped_column(
        Vector(EMBEDDING_DIMENSIONS),
        nullable=True,
        comment="语义向量嵌入（pgvector），用于相似题目去重",
    )
    is_bookmarked: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        comment="是否被用户收藏",
    )
    is_in_error_book: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        comment="是否已进入错题本",
    )
