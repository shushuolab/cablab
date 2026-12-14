"""文件安全审计模型(上传/解析/合规拒绝事件留痕)。

安全拒绝必须可举证: 每次因伪装/炸弹/宏/合规等原因拒绝文件时写一行,
独立会话提交(拒绝路径的主事务会回滚, 审计不能跟着丢)。sha256 供未来
哈希黑名单与滥用关联分析使用。
"""

from uuid import UUID

from sqlalchemy import ForeignKey, String
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class FileSecurityEvent(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """文件安全拒绝事件(审计留痕, 只增不改)。

    字段说明:
    - user_id: 触发拒绝的用户
    - filename: 原始文件名(展示/审计用, 截断保存)
    - sha256: 被拒绝文件的哈希(上传前拒绝也有; 解析期拒绝取落库值)
    - kind: upload_reject(上传时结构/伪装/炸弹拒绝) / parse_reject(解析期
      安全拒绝, 如页数超限) / compliance_reject(内容合规拒绝)
    - reason: 用户可读的中文拒绝原因
    """

    __tablename__ = "file_security_events"

    user_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id"),
        nullable=False,
        index=True,
        comment="触发拒绝的用户 ID",
    )
    filename: Mapped[str] = mapped_column(String(255), nullable=False, comment="原始文件名")
    sha256: Mapped[str | None] = mapped_column(
        String(64), nullable=True, index=True, comment="被拒绝文件的 SHA256(可供黑名单)"
    )
    kind: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        comment="拒绝类型: upload_reject / parse_reject / compliance_reject",
    )
    reason: Mapped[str] = mapped_column(String(500), nullable=False, comment="用户可读的中文拒绝原因")
