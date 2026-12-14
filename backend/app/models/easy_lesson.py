"""EasyLesson(轻松一课)模型。

每个知识点每日可生成一次语音课堂，包含 AI 生成的文稿和 TTS 合成的音频文件。
"""

from datetime import date, datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    JSON,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class EasyLesson(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """轻松一课 — 知识点语音课堂。

    支持多知识点合并课堂: kp_id 为主知识点 (唯一约束与旧客户端兼容锚点),
    kp_ids 为全部知识点列表 (NULL 视为 [kp_id])。集合级"每 KP 每日一课"
    由服务层 ANY-OVERLAP 检查保证 (非主 KP 的窄竞态窗口已知并接受)。

    字段说明：
    - user_id: 用户 ID
    - outline_id: 所属大纲 ID
    - kp_id: 主知识点 ID
    - kp_ids: 本课全部知识点 ID 列表（JSON 字符串数组；NULL 视为 [kp_id]）
    - status: 状态（preparing / ready / failed）
    - script_text: AI 生成的课堂文稿
    - audio_filename: 音频文件名（存储在 storage_local_path 下）
    - word_count: 文稿字数
    - duration_seconds: 预估播放时长（秒）
    - lesson_date: 课堂日期（用于每日限制）
    - timeline_json: 播放时间轴（句级时间戳，同步文稿高亮；生成期随节增量写入）
    - summary / summary_status: 课堂内容摘要（生成完成后由定时任务生成）
    """

    presentation_mode: Mapped[str] = mapped_column(String(16), default="audio", server_default="audio")

    __tablename__ = "easy_lessons"

    ai_trace_key: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), default=uuid4, server_default=func.gen_random_uuid()
    )

    user_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id"),
        nullable=False,
        index=True,
        comment="用户 ID",
    )
    archive_context: Mapped[dict | None] = mapped_column(JSON, nullable=True, comment="删除目标时保存的历史来源信息")

    outline_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("outlines.id"),
        nullable=True,
        comment="所属大纲 ID",
    )
    kp_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("knowledge_points.id"),
        nullable=True,
        index=True,
        comment="主知识点 ID",
    )
    kp_ids: Mapped[list[str] | None] = mapped_column(
        JSON,
        nullable=True,
        comment="本课全部知识点 ID 列表 (JSON 字符串数组; NULL 视为 [kp_id])",
    )
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="preparing",
        comment="状态：preparing（准备中）、ready（就绪）、failed（失败）",
    )
    evidence_snapshot: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    script_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    tts_metadata: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    visual_status: Mapped[str] = mapped_column(
        String(20), default="not_requested", server_default="not_requested", index=True
    )
    visual_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    visual_progress: Mapped[str | None] = mapped_column(String(128), nullable=True)
    visual_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    visual_attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    visual_draft: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    visual_manifest: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    script_text: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
        comment="AI 生成的课堂文稿",
    )
    audio_filename: Mapped[str | None] = mapped_column(
        String(255),
        nullable=True,
        comment="音频文件 key（本地为文件名，OSS 模式下为对象 key）",
    )
    word_count: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
        comment="文稿字数",
    )
    duration_seconds: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
        comment="预估播放时长（秒）",
    )
    progress_stage: Mapped[str | None] = mapped_column(
        String(32),
        nullable=True,
        comment="当前进度阶段标识",
    )
    progress_message: Mapped[str | None] = mapped_column(
        String(128),
        nullable=True,
        comment="进度显示文案",
    )
    progress_pct: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
        comment="进度百分比 (0-100)",
    )
    audio_completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    playback_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    listened_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        comment="首次收听时间",
    )
    lesson_date: Mapped[date] = mapped_column(
        Date,
        nullable=False,
        server_default=func.current_date(),
        comment="课堂日期，用于每日生成限制",
    )
    # --- 渐进式音频字段 ---
    sections_finalized: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
        comment="已定稿的节数（用于渐进式音频生成）",
    )
    total_sections: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
        comment="总节数（大纲生成后填入）",
    )
    audio_size_bytes: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
        comment="当前已追加到 OSS 的音频字节数",
    )
    timeline_json: Mapped[dict | None] = mapped_column(
        JSON,
        nullable=True,
        comment=(
            "播放时间轴 (句级时间戳, 同步文稿高亮用): "
            "{version, beats: [{text, start, end, sentences: [{text, start, end}]}]}; "
            "生成期随节增量写入, NULL = 旧课堂无时间轴 (前端回落静态文稿)"
        ),
    )
    # --- 内容摘要字段 (生成完成后由内容摘要定时任务填写) ---
    summary_status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="pending",
        server_default="pending",
        comment="内容摘要状态: pending / generating / ready / failed / skipped",
    )
    summary_attempts: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
        comment="摘要生成尝试次数(用于限制重试)",
    )
    summary: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
        comment="AI 生成的课堂内容摘要",
    )
    summary_generated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        comment="摘要生成完成时间",
    )

    @property
    def effective_kp_ids(self) -> list[UUID]:
        """本课覆盖的全部知识点 (kp_ids 为 NULL 时回退到主知识点)。"""
        if self.kp_ids:
            return [UUID(str(k)) for k in self.kp_ids]
        return [self.kp_id] if self.kp_id else [UUID(self.archive_context["kp_id"])]

    @property
    def source_kp_id(self) -> UUID:
        """Historical source identifier, also available after target deletion."""
        return self.kp_id or UUID(self.archive_context["kp_id"])

    @property
    def source_outline_id(self) -> UUID:
        """Historical source target identifier."""
        return self.outline_id or UUID(self.archive_context["outline_id"])

    @property
    def archived_kp_titles(self) -> dict[UUID, str]:
        """Topic labels saved before target deletion."""
        return {UUID(k): v for k, v in (self.archive_context or {}).get("kp_titles", {}).items()}
