"""Initial community schema.

Revision ID: 0001
Revises: None
Create Date: 2026-12-14 14:31:58.115361
"""

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.create_table(
        "background_jobs",
        sa.Column("task_type", sa.String(length=64), nullable=False),
        sa.Column("business_key", sa.String(length=180), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("checkpoint", sa.JSON(), nullable=False),
        sa.Column("deadline", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False, comment="全局唯一标识符（UUID），作为主键"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录创建时间",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录最后更新时间",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("business_key"),
    )
    op.create_index(op.f("ix_background_jobs_status"), "background_jobs", ["status"], unique=False)
    op.create_table(
        "pending_storage_deletions",
        sa.Column("storage_key", sa.Text(), nullable=False),
        sa.Column("attachment_id", sa.UUID(), nullable=True),
        sa.Column("retry_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("storage_key"),
    )
    op.create_index(
        op.f("ix_pending_storage_deletions_retry_at"), "pending_storage_deletions", ["retry_at"], unique=False
    )
    op.create_table(
        "resource_site_icons",
        sa.Column("host", sa.String(length=253), nullable=False),
        sa.Column("storage_key", sa.String(length=200), nullable=True),
        sa.Column("sha256", sa.String(length=64), nullable=True),
        sa.Column("width", sa.Integer(), nullable=True),
        sa.Column("height", sa.Integer(), nullable=True),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录创建时间",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录最后更新时间",
        ),
        sa.PrimaryKeyConstraint("host"),
    )
    op.create_table(
        "users",
        sa.Column("desired_retention", sa.Float(), server_default="0.9", nullable=False),
        sa.Column("username", sa.String(length=64), nullable=False, comment="登录用户名"),
        sa.Column("password_hash", sa.String(length=255), nullable=False),
        sa.Column("nickname", sa.String(length=64), nullable=False, comment="用户昵称"),
        sa.Column("daily_minutes", sa.Integer(), nullable=False, comment="默认每日学习时长（分钟）"),
        sa.Column("review_intervals", sa.JSON(), nullable=False, comment="复习间隔天数列表（按完成次数递增）"),
        sa.Column("voice_speed", sa.Float(), nullable=False, comment="语音播放倍速"),
        sa.Column("voice_auto_play", sa.Boolean(), nullable=False, comment="是否自动播放语音"),
        sa.Column("active_outline_id", sa.Uuid(), nullable=True, comment="当前激活的学习大纲 ID"),
        sa.Column(
            "is_banned",
            sa.Boolean(),
            server_default="false",
            nullable=False,
            comment="是否封禁（登录/刷新/接口访问均被拒绝）",
        ),
        sa.Column("id", sa.Uuid(), nullable=False, comment="全局唯一标识符（UUID），作为主键"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录创建时间",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录最后更新时间",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("username"),
    )
    op.create_table(
        "zhihu_api_config",
        sa.Column("id", sa.Integer(), autoincrement=False, nullable=False),
        sa.Column("access_secret", sa.String(length=512), nullable=False, comment="仅供后端使用的 Access Secret"),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("timeout_seconds", sa.Integer(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录创建时间",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录最后更新时间",
        ),
        sa.CheckConstraint("id = 1", name="ck_zhihu_api_config_singleton"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "chat_attachment_batches",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("scope", sa.String(length=16), nullable=False),
        sa.Column("owner_id", sa.UUID(), nullable=False),
        sa.Column("file_ids", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False, comment="全局唯一标识符（UUID），作为主键"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录创建时间",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录最后更新时间",
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_chat_attachment_batches_owner_id"), "chat_attachment_batches", ["owner_id"], unique=False)
    op.create_index(op.f("ix_chat_attachment_batches_user_id"), "chat_attachment_batches", ["user_id"], unique=False)
    op.create_table(
        "file_security_events",
        sa.Column("user_id", sa.UUID(), nullable=False, comment="触发拒绝的用户 ID"),
        sa.Column("filename", sa.String(length=255), nullable=False, comment="原始文件名"),
        sa.Column("sha256", sa.String(length=64), nullable=True, comment="被拒绝文件的 SHA256(可供黑名单)"),
        sa.Column(
            "kind",
            sa.String(length=24),
            nullable=False,
            comment="拒绝类型: upload_reject / parse_reject / compliance_reject",
        ),
        sa.Column("reason", sa.String(length=500), nullable=False, comment="用户可读的中文拒绝原因"),
        sa.Column("id", sa.Uuid(), nullable=False, comment="全局唯一标识符（UUID），作为主键"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录创建时间",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录最后更新时间",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_file_security_events_sha256"), "file_security_events", ["sha256"], unique=False)
    op.create_index(op.f("ix_file_security_events_user_id"), "file_security_events", ["user_id"], unique=False)
    op.create_table(
        "generation_operations",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("request_key", sa.String(length=180), nullable=False),
        sa.Column("feature", sa.String(length=48), nullable=False),
        sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("failed", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("provider_calls", sa.Integer(), server_default="0", nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("context_json", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False, comment="全局唯一标识符（UUID），作为主键"),
        sa.CheckConstraint("status IN ('reserved', 'settled', 'released')", name="ck_generation_status"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", "request_key", name="uq_generation_request_key"),
    )
    op.create_index(op.f("ix_generation_operations_user_id"), "generation_operations", ["user_id"], unique=False)
    op.create_table(
        "guided_outline_drafts",
        sa.Column("ai_trace_key", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False, comment="用户 ID"),
        sa.Column(
            "status",
            sa.String(length=16),
            server_default="active",
            nullable=False,
            comment="草稿状态: active(进行中) / committed(已提交) / abandoned(已放弃)",
        ),
        sa.Column("domain", sa.String(length=128), nullable=True, comment="学习主题(set_title 工具校验通过后写入)"),
        sa.Column("depth_type", sa.String(length=32), nullable=True, comment="已选深度类型(卡片选择后写入)"),
        sa.Column("recommended_depth", sa.String(length=32), nullable=True, comment="AI 推荐的深度档位(渲染推荐角标)"),
        sa.Column("depth_options_json", sa.JSON(), nullable=True, comment="五档深度选项缓存(复用自由输入序列化格式)"),
        sa.Column(
            "depth_options_status",
            sa.String(length=16),
            server_default="none",
            nullable=False,
            comment="深度选项状态: none / generating / ready / failed",
        ),
        sa.Column(
            "chapters_json",
            sa.JSON(),
            nullable=True,
            comment="章节草稿 JSON(内联知识点与每章生成状态, 形状见类 docstring)",
        ),
        sa.Column(
            "generation_status",
            sa.String(length=32),
            server_default="idle",
            nullable=False,
            comment="大纲生成状态: idle / awaiting_confirmation / generating / revising / completed / failed",
        ),
        sa.Column(
            "revision",
            sa.Integer(),
            server_default="0",
            nullable=False,
            comment="大纲修订计数(骨架被接受写入时 +1, 后台写入者以此防陈旧覆盖)",
        ),
        sa.Column("daily_minutes", sa.Integer(), nullable=True, comment="每日学习分钟数(时长卡片选择后写入)"),
        sa.Column(
            "initial_question_count", sa.Integer(), nullable=True, comment="用户确认的首次学习题数; NULL 表示尚未确认"
        ),
        sa.Column(
            "preferences_json",
            sa.JSON(),
            nullable=True,
            comment="目标级学习偏好: {style_tags, style_note, general_notes}",
        ),
        sa.Column(
            "preferences_acknowledged",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
            comment="是否已完成一次性偏好询问(绝不问第二次)",
        ),
        sa.Column(
            "ai_notes_json",
            sa.JSON(),
            nullable=True,
            comment="引导 AI 记录的目标级备注(用户不可见, 随 commit 并入 learning_preferences)",
        ),
        sa.Column(
            "learning_mode",
            sa.String(length=24),
            server_default="question_first",
            nullable=False,
            comment="学习模式: question_first(先练后学) / knowledge_first(先学后练), commit 时复制到 Outline",
        ),
        sa.Column(
            "committed_outline_id",
            sa.UUID(),
            nullable=True,
            comment="commit 后生成的 Outline ID(无外键, 目标可能先被删除)",
        ),
        sa.Column("id", sa.Uuid(), nullable=False, comment="全局唯一标识符（UUID），作为主键"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录创建时间",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录最后更新时间",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_guided_outline_drafts_user_id"), "guided_outline_drafts", ["user_id"], unique=False)
    op.create_index(
        "uq_guided_drafts_active_user",
        "guided_outline_drafts",
        ["user_id"],
        unique=True,
        postgresql_where=sa.text("status = 'active'"),
    )
    op.create_table(
        "material_embeddings",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("model_key", sa.String(length=64), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column("embedding", Vector(2048), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False, comment="全局唯一标识符（UUID），作为主键"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录创建时间",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录最后更新时间",
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", "model_key", "content_hash", name="uq_material_embedding"),
    )
    op.create_index(op.f("ix_material_embeddings_user_id"), "material_embeddings", ["user_id"], unique=False)
    op.create_table(
        "outlines",
        sa.Column("revision", sa.Integer(), server_default="0", nullable=False),
        sa.Column("ai_trace_key", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False, comment="创建者用户 ID"),
        sa.Column("domain", sa.String(length=128), nullable=False, comment="知识领域名称（如 Python、机器学习）"),
        sa.Column(
            "depth_type",
            sa.String(length=32),
            nullable=False,
            comment="深度类型：fundamental（基础）、standard（标准）、advanced（进阶）",
        ),
        sa.Column(
            "chapters_json", sa.JSON(), nullable=False, comment="章节结构 JSON（包含各章标题及下属知识点 ID 列表）"
        ),
        sa.Column(
            "status",
            sa.String(length=32),
            nullable=False,
            comment="大纲状态：active（进行中）、paused（已暂停）、archived（已归档）",
        ),
        sa.Column(
            "is_locked", sa.Boolean(), nullable=False, comment="是否已锁定（锁定后禁止修改章节结构，可生成计划）"
        ),
        sa.Column(
            "depth_options_json", sa.JSON(), nullable=True, comment="深度选项缓存（AI 引导式创建 commit 时从草稿写入）"
        ),
        sa.Column(
            "learning_preferences",
            sa.JSON(),
            nullable=True,
            comment="学习偏好(风格标签/备注, 引导式创建时采集), 未填写时为 NULL",
        ),
        sa.Column(
            "learning_mode",
            sa.String(length=24),
            server_default="question_first",
            nullable=False,
            comment="学习模式: question_first(先练后学) / knowledge_first(先学后练)",
        ),
        sa.Column("id", sa.Uuid(), nullable=False, comment="全局唯一标识符（UUID），作为主键"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录创建时间",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录最后更新时间",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_outlines_user_id"), "outlines", ["user_id"], unique=False)
    op.create_table(
        "refresh_tokens",
        sa.Column("user_id", sa.Uuid(), nullable=False, comment="Token owner user ID"),
        sa.Column("token_hash", sa.String(length=64), nullable=False, comment="SHA-256 hash of the raw token"),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False, comment="Token expiration time"),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True, comment="Revocation time, NULL means valid"),
        sa.Column("family_id", sa.String(length=64), nullable=False, comment="Token family ID for rotation grouping"),
        sa.Column("user_agent", sa.String(length=512), nullable=True, comment="Client User-Agent"),
        sa.Column("id", sa.Uuid(), nullable=False, comment="全局唯一标识符（UUID），作为主键"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录创建时间",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录最后更新时间",
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_refresh_tokens_family_id", "refresh_tokens", ["family_id"], unique=False)
    op.create_index(op.f("ix_refresh_tokens_token_hash"), "refresh_tokens", ["token_hash"], unique=True)
    op.create_index("ix_refresh_tokens_user_id", "refresh_tokens", ["user_id"], unique=False)
    op.create_table(
        "user_profile_materials",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("source", sa.String(length=40), nullable=False),
        sa.Column("source_id", sa.String(length=100), nullable=False),
        sa.Column("dedupe_key", sa.String(length=64), nullable=False),
        sa.Column("scope", sa.String(length=200), nullable=False),
        sa.Column("content", sa.Text(), nullable=True),
        sa.Column("context", sa.Text(), nullable=True),
        sa.Column("status", sa.String(length=16), server_default="pending", nullable=False),
        sa.Column("offset", sa.Integer(), server_default="0", nullable=False),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False, comment="全局唯一标识符（UUID），作为主键"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录创建时间",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录最后更新时间",
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("dedupe_key"),
    )
    op.create_index(
        "ix_profile_material_pending", "user_profile_materials", ["status", "user_id", "created_at"], unique=False
    )
    op.create_index(op.f("ix_user_profile_materials_user_id"), "user_profile_materials", ["user_id"], unique=False)
    op.create_table(
        "user_profile_revisions",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("old_text", sa.Text(), nullable=False),
        sa.Column("new_text", sa.Text(), nullable=False),
        sa.Column("material_ids", sa.JSON(), nullable=False),
        sa.Column("evidence_ids", sa.JSON(), nullable=False),
        sa.Column("reason", sa.String(length=500), nullable=False),
        sa.Column("model", sa.String(length=200), nullable=False),
        sa.Column("prompt_version", sa.String(length=40), nullable=False),
        sa.Column("usage", sa.JSON(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False, comment="全局唯一标识符（UUID），作为主键"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录创建时间",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录最后更新时间",
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_user_profile_revisions_user_id"), "user_profile_revisions", ["user_id"], unique=False)
    op.create_table(
        "user_profiles",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("text", sa.Text(), server_default="", nullable=False),
        sa.Column("version", sa.Integer(), server_default="0", nullable=False),
        sa.Column("lease_token", sa.String(length=36), nullable=True),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("retry_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("status", sa.String(length=16), server_default="pending", nullable=False),
        sa.Column("last_reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("behavior_day", sa.Date(), nullable=True),
        sa.Column("behavior_hash", sa.String(length=64), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录创建时间",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录最后更新时间",
        ),
        sa.CheckConstraint("char_length(text) <= 400", name="ck_user_profile_text_length"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("user_id"),
    )
    op.create_table(
        "debate_sessions",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("outline_id", sa.Uuid(), nullable=True),
        sa.Column("request_id", sa.UUID(), nullable=False),
        sa.Column("goal_name", sa.String(length=128), nullable=False),
        sa.Column("custom_title", sa.String(length=48), nullable=True),
        sa.Column("round_limit", sa.Integer(), nullable=True),
        sa.Column("score_events", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("phase", sa.String(length=24), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("user_side", sa.String(length=8), nullable=True),
        sa.Column("user_mascot", sa.String(length=16), nullable=False),
        sa.Column("opponent_mascot", sa.String(length=16), nullable=False),
        sa.Column("opponent_level", sa.String(length=16), server_default="standard", nullable=False),
        sa.Column("topic", sa.JSON(), nullable=True),
        sa.Column("sources", sa.JSON(), nullable=False),
        sa.Column("ledger", sa.JSON(), nullable=False),
        sa.Column("balance", sa.Integer(), nullable=False),
        sa.Column("match_point", sa.String(length=8), nullable=True),
        sa.Column("winner", sa.String(length=8), nullable=True),
        sa.Column("finish_reason", sa.String(length=24), nullable=True),
        sa.Column("assists_used", sa.Integer(), nullable=False),
        sa.Column("pending_request", sa.UUID(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("recap", sa.JSON(), nullable=True),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False, comment="全局唯一标识符（UUID），作为主键"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录创建时间",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录最后更新时间",
        ),
        sa.ForeignKeyConstraint(["outline_id"], ["outlines.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", "request_id", name="uq_debate_create_request"),
    )
    op.create_index(op.f("ix_debate_sessions_outline_id"), "debate_sessions", ["outline_id"], unique=False)
    op.create_index(op.f("ix_debate_sessions_user_id"), "debate_sessions", ["user_id"], unique=False)
    op.create_table(
        "guided_outline_messages",
        sa.Column("draft_id", sa.UUID(), nullable=False, comment="所属引导草稿 ID"),
        sa.Column("role", sa.String(length=16), nullable=False, comment="角色: user / ai"),
        sa.Column("content", sa.Text(), nullable=False, comment="消息文本"),
        sa.Column(
            "meta",
            sa.JSON(),
            nullable=True,
            comment='卡片标记: {"card": "depth_pick|outline|time_pick|confirm"}, 普通消息为 NULL',
        ),
        sa.Column("seq", sa.Integer(), nullable=False, comment="草稿内消息序号(从 1 递增)"),
        sa.Column("id", sa.Uuid(), nullable=False, comment="全局唯一标识符（UUID），作为主键"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录创建时间",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录最后更新时间",
        ),
        sa.ForeignKeyConstraint(["draft_id"], ["guided_outline_drafts.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_guided_outline_messages_draft_id"), "guided_outline_messages", ["draft_id"], unique=False)
    op.create_table(
        "knowledge_points",
        sa.Column("removed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("assessment_basis", sa.JSON(), nullable=True),
        sa.Column("outline_id", sa.UUID(), nullable=False, comment="所属学习大纲 ID"),
        sa.Column("chapter_index", sa.Integer(), nullable=False, comment="章节序号，用于按章分组和排序"),
        sa.Column("title", sa.String(length=256), nullable=False, comment="知识点标题"),
        sa.Column("description", sa.Text(), nullable=False, comment="知识点详细描述，供 AI 生成题目时参考"),
        sa.Column(
            "mastery_tag",
            sa.String(length=32),
            nullable=False,
            comment="掌握度标签：unknown（未学）、partial（部分掌握）、mastered（已掌握）",
        ),
        sa.Column("question_context", sa.JSON(), nullable=False, comment="生成题目时的额外上下文（JSON 对象）"),
        sa.Column("order_index", sa.Integer(), nullable=False, comment="章节内排序序号"),
        sa.Column("has_answer_records", sa.Boolean(), nullable=False, comment="是否已有答题记录（用于快速统计）"),
        sa.Column(
            "user_note",
            sa.Text(),
            nullable=True,
            comment="用户对该知识点的个性化期望(引导式创建时采集), 注入出题/轻松一课/对答如流",
        ),
        sa.Column(
            "reference_links",
            sa.JSON(),
            nullable=True,
            comment="AI 引导式创建时沉淀的参考资料链接 [{url, note}], 供出题/问一问/轻松一课抓取最新信息; 不对外展示",
        ),
        sa.Column("id", sa.Uuid(), nullable=False, comment="全局唯一标识符（UUID），作为主键"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录创建时间",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录最后更新时间",
        ),
        sa.ForeignKeyConstraint(
            ["outline_id"],
            ["outlines.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_knowledge_points_outline_id"), "knowledge_points", ["outline_id"], unique=False)
    op.create_index(op.f("ix_knowledge_points_removed_at"), "knowledge_points", ["removed_at"], unique=False)
    op.create_table(
        "lesson_schedules",
        sa.Column("presentation_mode", sa.String(length=16), server_default="audio", nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("outline_id", sa.Uuid(), nullable=False),
        sa.Column("local_time", sa.String(length=5), nullable=False),
        sa.Column("timezone", sa.String(length=64), nullable=False),
        sa.Column("duration_minutes", sa.Integer(), nullable=False),
        sa.Column("requirements", sa.String(length=100), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("next_scheduled_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_result", sa.String(length=100), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False, comment="全局唯一标识符（UUID），作为主键"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录创建时间",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录最后更新时间",
        ),
        sa.ForeignKeyConstraint(["outline_id"], ["outlines.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("outline_id"),
    )
    op.create_index(op.f("ix_lesson_schedules_user_id"), "lesson_schedules", ["user_id"], unique=False)
    op.create_table(
        "material_workspaces",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("draft_id", sa.Uuid(), nullable=True),
        sa.Column("outline_id", sa.Uuid(), nullable=True),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("mode", sa.String(length=16), nullable=False),
        sa.Column("published_mode", sa.String(length=16), nullable=False),
        sa.Column("dirty", sa.Boolean(), nullable=False),
        sa.Column("reviewed_revision", sa.Integer(), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False, comment="全局唯一标识符（UUID），作为主键"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录创建时间",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录最后更新时间",
        ),
        sa.CheckConstraint("num_nonnulls(draft_id, outline_id) = 1", name="ck_material_workspace_owner"),
        sa.ForeignKeyConstraint(["draft_id"], ["guided_outline_drafts.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["outline_id"], ["outlines.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("draft_id"),
        sa.UniqueConstraint("outline_id"),
    )
    op.create_index(op.f("ix_material_workspaces_user_id"), "material_workspaces", ["user_id"], unique=False)
    op.create_table(
        "outline_edits",
        sa.Column("outline_id", sa.Uuid(), nullable=False),
        sa.Column("base_revision", sa.Integer(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("chapters", sa.JSON(), nullable=False),
        sa.Column("messages", sa.JSON(), nullable=False),
        sa.Column("history", sa.JSON(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False, comment="全局唯一标识符（UUID），作为主键"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录创建时间",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录最后更新时间",
        ),
        sa.ForeignKeyConstraint(["outline_id"], ["outlines.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("outline_id"),
    )
    op.create_table(
        "plans",
        sa.Column(
            "initial_question_count",
            sa.Integer(),
            nullable=True,
            comment="首次生成每日安排时使用的题数; 后续按实际配速计算",
        ),
        sa.Column(
            "daily_schedule",
            sa.JSON(),
            nullable=True,
            comment="每日冻结安排：日期、题目槽位、新学分类、配速及迁移前已答数",
        ),
        sa.Column("outline_id", sa.UUID(), nullable=False, comment="关联的学习大纲 ID"),
        sa.Column("user_id", sa.UUID(), nullable=False, comment="用户 ID"),
        sa.Column("daily_minutes", sa.Integer(), nullable=False, comment="每日目标学习时长（分钟）"),
        sa.Column("total_questions", sa.Integer(), nullable=False, comment="每天生成的题目总数"),
        sa.Column("question_strategy", sa.JSON(), nullable=False, comment="出题策略配置 JSON（难度分布、考察角度等）"),
        sa.Column("estimated_completion_date", sa.Date(), nullable=True, comment="预计完成日期（AI 生成计划时估算）"),
        sa.Column(
            "status",
            sa.String(length=32),
            nullable=False,
            comment="计划状态：active（进行中）、completed（已完成）、paused（已暂停）",
        ),
        sa.Column(
            "new_review_ratio", sa.JSON(), nullable=False, comment="新题与复习题比例（如 {'new': 0.6, 'review': 0.4}）"
        ),
        sa.Column("auto_adjust_enabled", sa.Boolean(), nullable=False, comment="是否启用每周自动调整新旧题比例"),
        sa.Column(
            "last_auto_adjust_date",
            sa.Date(),
            nullable=True,
            comment="最近一次自动比例调整的本地日期; 同一天重复触发直接跳过",
        ),
        sa.Column(
            "pace_seconds_ewma",
            sa.Float(),
            nullable=True,
            comment="单题耗时 EWMA(秒) — 实测答题配速滚动估计; NULL=尚未校准, 队列构建用默认常数",
        ),
        sa.Column(
            "daily_target_date",
            sa.Date(),
            nullable=True,
            comment="daily_target_questions 对应的本地日期; 跨天后首次访问每日安排重算上限",
        ),
        sa.Column(
            "daily_target_questions",
            sa.Integer(),
            nullable=True,
            comment="今日目标题数 = round(daily_minutes*60/配速), 每天首次加载安排时按历史配速定; 当天固定",
        ),
        sa.Column("id", sa.Uuid(), nullable=False, comment="全局唯一标识符（UUID），作为主键"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录创建时间",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录最后更新时间",
        ),
        sa.ForeignKeyConstraint(
            ["outline_id"],
            ["outlines.id"],
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_plans_outline_id"), "plans", ["outline_id"], unique=False)
    op.create_index(op.f("ix_plans_user_id"), "plans", ["user_id"], unique=False)
    op.create_table(
        "resource_collections",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("outline_id", sa.Uuid(), nullable=True),
        sa.Column("outline_revision", sa.Integer(), nullable=True),
        sa.Column("business_key", sa.String(length=160), nullable=False),
        sa.Column("trigger", sa.String(length=16), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("lease_token", sa.Uuid(), nullable=True),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("context_hash", sa.String(length=64), nullable=True),
        sa.Column("context", sa.JSON(), nullable=True),
        sa.Column("plan", sa.JSON(), nullable=True),
        sa.Column("error", sa.String(length=500), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False, comment="全局唯一标识符（UUID），作为主键"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录创建时间",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录最后更新时间",
        ),
        sa.ForeignKeyConstraint(["outline_id"], ["outlines.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("business_key"),
    )
    op.create_index(
        "ix_resource_collections_pending", "resource_collections", ["status", "next_attempt_at"], unique=False
    )
    op.create_index(op.f("ix_resource_collections_user_id"), "resource_collections", ["user_id"], unique=False)
    op.create_table(
        "card_chat_conversations",
        sa.Column("kp_id", sa.UUID(), nullable=False, comment="知识点 ID (每 KP 一条对话, KP 删除级联)"),
        sa.Column("user_id", sa.UUID(), nullable=False, comment="归属 (摘要管线/orphan 扫描/注销清理)"),
        sa.Column(
            "summary_status",
            sa.String(length=16),
            server_default="pending",
            nullable=False,
            comment="摘要状态: pending / generating / ready / failed / skipped",
        ),
        sa.Column(
            "summary_attempts",
            sa.Integer(),
            server_default="0",
            nullable=False,
            comment="摘要生成尝试次数 (受 content_summary_max_attempts 约束)",
        ),
        sa.Column("summary", sa.Text(), nullable=True, comment="滚动 digest 正文 (增量合并, 非追加)"),
        sa.Column(
            "summary_generated_at",
            sa.DateTime(timezone=True),
            nullable=True,
            comment="摘要完成时间 (快照第 5 源水位线依据)",
        ),
        sa.Column(
            "summary_upto_seq",
            sa.Integer(),
            server_default="0",
            nullable=False,
            comment="digest 已消化水位 (seq <= 此值已进入摘要; 0=从未)",
        ),
        sa.Column(
            "cleared_upto_seq",
            sa.Integer(),
            server_default="0",
            nullable=False,
            comment="墓碑水位 (UI/AI 只见 seq > 此值; 摘要消化后物理删)",
        ),
        sa.Column(
            "next_seq",
            sa.Integer(),
            server_default="1",
            nullable=False,
            comment="seq 原子分配器 (会话内单调, 允许空洞)",
        ),
        sa.Column("id", sa.Uuid(), nullable=False, comment="全局唯一标识符（UUID），作为主键"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录创建时间",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录最后更新时间",
        ),
        sa.ForeignKeyConstraint(["kp_id"], ["knowledge_points.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_card_chat_conversations_kp_id"), "card_chat_conversations", ["kp_id"], unique=True)
    op.create_index(op.f("ix_card_chat_conversations_user_id"), "card_chat_conversations", ["user_id"], unique=False)
    op.create_table(
        "debate_messages",
        sa.Column("session_id", sa.Uuid(), nullable=False),
        sa.Column("request_id", sa.UUID(), nullable=False),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("side", sa.String(length=8), nullable=False),
        sa.Column("origin", sa.String(length=16), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("judgment", sa.JSON(), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False, comment="全局唯一标识符（UUID），作为主键"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录创建时间",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录最后更新时间",
        ),
        sa.ForeignKeyConstraint(["session_id"], ["debate_sessions.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("session_id", "request_id", name="uq_debate_message_request"),
        sa.UniqueConstraint("session_id", "sequence", name="uq_debate_message_sequence"),
    )
    op.create_index(op.f("ix_debate_messages_session_id"), "debate_messages", ["session_id"], unique=False)
    op.create_table(
        "debate_summaries",
        sa.Column("session_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("kp_id", sa.Uuid(), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("summary_generated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False, comment="全局唯一标识符（UUID），作为主键"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录创建时间",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录最后更新时间",
        ),
        sa.ForeignKeyConstraint(["kp_id"], ["knowledge_points.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["session_id"], ["debate_sessions.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("session_id", "kp_id", name="uq_debate_summary_kp"),
    )
    op.create_index(op.f("ix_debate_summaries_kp_id"), "debate_summaries", ["kp_id"], unique=False)
    op.create_index(op.f("ix_debate_summaries_session_id"), "debate_summaries", ["session_id"], unique=False)
    op.create_index(op.f("ix_debate_summaries_user_id"), "debate_summaries", ["user_id"], unique=False)
    op.create_table(
        "easy_lessons",
        sa.Column("presentation_mode", sa.String(length=16), server_default="audio", nullable=False),
        sa.Column("ai_trace_key", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False, comment="用户 ID"),
        sa.Column("archive_context", sa.JSON(), nullable=True, comment="删除目标时保存的历史来源信息"),
        sa.Column("outline_id", sa.UUID(), nullable=True, comment="所属大纲 ID"),
        sa.Column("kp_id", sa.UUID(), nullable=True, comment="主知识点 ID"),
        sa.Column(
            "kp_ids", sa.JSON(), nullable=True, comment="本课全部知识点 ID 列表 (JSON 字符串数组; NULL 视为 [kp_id])"
        ),
        sa.Column(
            "status",
            sa.String(length=16),
            nullable=False,
            comment="状态：preparing（准备中）、ready（就绪）、failed（失败）",
        ),
        sa.Column("evidence_snapshot", sa.JSON(), nullable=True),
        sa.Column("script_json", sa.JSON(), nullable=True),
        sa.Column("tts_metadata", sa.JSON(), nullable=True),
        sa.Column("visual_status", sa.String(length=20), server_default="not_requested", nullable=False),
        sa.Column("visual_error", sa.Text(), nullable=True),
        sa.Column("visual_progress", sa.String(length=128), nullable=True),
        sa.Column("visual_started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("visual_attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("visual_draft", sa.JSON(), nullable=True),
        sa.Column("visual_manifest", sa.JSON(), nullable=True),
        sa.Column("script_text", sa.Text(), nullable=True, comment="AI 生成的课堂文稿"),
        sa.Column(
            "audio_filename",
            sa.String(length=255),
            nullable=True,
            comment="音频文件 key（本地为文件名，OSS 模式下为对象 key）",
        ),
        sa.Column("word_count", sa.Integer(), nullable=True, comment="文稿字数"),
        sa.Column("duration_seconds", sa.Integer(), nullable=True, comment="预估播放时长（秒）"),
        sa.Column("progress_stage", sa.String(length=32), nullable=True, comment="当前进度阶段标识"),
        sa.Column("progress_message", sa.String(length=128), nullable=True, comment="进度显示文案"),
        sa.Column("progress_pct", sa.Integer(), nullable=True, comment="进度百分比 (0-100)"),
        sa.Column("audio_completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("playback_started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("listened_at", sa.DateTime(timezone=True), nullable=True, comment="首次收听时间"),
        sa.Column(
            "lesson_date",
            sa.Date(),
            server_default=sa.text("CURRENT_DATE"),
            nullable=False,
            comment="课堂日期，用于每日生成限制",
        ),
        sa.Column(
            "sections_finalized",
            sa.Integer(),
            server_default="0",
            nullable=False,
            comment="已定稿的节数（用于渐进式音频生成）",
        ),
        sa.Column("total_sections", sa.Integer(), nullable=True, comment="总节数（大纲生成后填入）"),
        sa.Column(
            "audio_size_bytes",
            sa.Integer(),
            server_default="0",
            nullable=False,
            comment="当前已追加到 OSS 的音频字节数",
        ),
        sa.Column(
            "timeline_json",
            sa.JSON(),
            nullable=True,
            comment="播放时间轴 (句级时间戳, 同步文稿高亮用): {version, beats: [{text, start, end, sentences: [{text, start, end}]}]}; 生成期随节增量写入, NULL = 旧课堂无时间轴 (前端回落静态文稿)",
        ),
        sa.Column(
            "summary_status",
            sa.String(length=16),
            server_default="pending",
            nullable=False,
            comment="内容摘要状态: pending / generating / ready / failed / skipped",
        ),
        sa.Column(
            "summary_attempts",
            sa.Integer(),
            server_default="0",
            nullable=False,
            comment="摘要生成尝试次数(用于限制重试)",
        ),
        sa.Column("summary", sa.Text(), nullable=True, comment="AI 生成的课堂内容摘要"),
        sa.Column("summary_generated_at", sa.DateTime(timezone=True), nullable=True, comment="摘要生成完成时间"),
        sa.Column("id", sa.Uuid(), nullable=False, comment="全局唯一标识符（UUID），作为主键"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录创建时间",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录最后更新时间",
        ),
        sa.ForeignKeyConstraint(
            ["kp_id"],
            ["knowledge_points.id"],
        ),
        sa.ForeignKeyConstraint(
            ["outline_id"],
            ["outlines.id"],
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_easy_lessons_kp_id"), "easy_lessons", ["kp_id"], unique=False)
    op.create_index(op.f("ix_easy_lessons_user_id"), "easy_lessons", ["user_id"], unique=False)
    op.create_index(op.f("ix_easy_lessons_visual_status"), "easy_lessons", ["visual_status"], unique=False)
    op.create_table(
        "kp_assessment_specs",
        sa.Column("kp_id", sa.Uuid(), nullable=False),
        sa.Column("version", sa.String(length=64), nullable=False),
        sa.Column("content", sa.JSON(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False, comment="全局唯一标识符（UUID），作为主键"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录创建时间",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录最后更新时间",
        ),
        sa.ForeignKeyConstraint(["kp_id"], ["knowledge_points.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("kp_id", "version"),
    )
    op.create_index(op.f("ix_kp_assessment_specs_kp_id"), "kp_assessment_specs", ["kp_id"], unique=False)
    op.create_table(
        "kp_knowledge_cards",
        sa.Column("evidence_snapshot", sa.JSON(), nullable=True),
        sa.Column("revision", sa.Integer(), server_default="0", nullable=False),
        sa.Column("kp_id", sa.UUID(), nullable=False, comment="知识点 ID (每 KP 一卡, KP 删除级联)"),
        sa.Column("user_id", sa.UUID(), nullable=False, comment="知识卡所属用户，用于归属校验和账号注销清理"),
        sa.Column(
            "status",
            sa.String(length=16),
            server_default="pending",
            nullable=False,
            comment="生成状态: pending / generating / ready / failed",
        ),
        sa.Column("card_json", sa.JSON(), nullable=True, comment="结构化卡片内容 (ready 时非空)"),
        sa.Column(
            "attempts", sa.Integer(), server_default="0", nullable=False, comment="生成尝试次数 (失败自动退避重试 +1)"
        ),
        sa.Column(
            "error_message",
            sa.String(length=500),
            nullable=True,
            comment="最近失败原因 (观测用; 失败自动重试, 不面向用户)",
        ),
        sa.Column("generated_at", sa.DateTime(timezone=True), nullable=True, comment="ready 时刻"),
        sa.Column("id", sa.Uuid(), nullable=False, comment="全局唯一标识符（UUID），作为主键"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录创建时间",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录最后更新时间",
        ),
        sa.ForeignKeyConstraint(["kp_id"], ["knowledge_points.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_kp_knowledge_cards_kp_id"), "kp_knowledge_cards", ["kp_id"], unique=True)
    op.create_index(op.f("ix_kp_knowledge_cards_user_id"), "kp_knowledge_cards", ["user_id"], unique=False)
    op.create_table(
        "kp_learning_events",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("kp_id", sa.Uuid(), nullable=False),
        sa.Column("source_key", sa.String(length=160), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False, comment="全局唯一标识符（UUID），作为主键"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录创建时间",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录最后更新时间",
        ),
        sa.ForeignKeyConstraint(["kp_id"], ["knowledge_points.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", "kp_id", "source_key"),
    )
    op.create_index(op.f("ix_kp_learning_events_kp_id"), "kp_learning_events", ["kp_id"], unique=False)
    op.create_index(op.f("ix_kp_learning_events_occurred_at"), "kp_learning_events", ["occurred_at"], unique=False)
    op.create_index(op.f("ix_kp_learning_events_user_id"), "kp_learning_events", ["user_id"], unique=False)
    op.create_table(
        "kp_learning_snapshots",
        sa.Column("user_id", sa.UUID(), nullable=False, comment="用户 ID"),
        sa.Column("kp_id", sa.UUID(), nullable=False, comment="知识点 ID"),
        sa.Column("summary", sa.Text(), nullable=True, comment="AI 滚动合并生成的学习快照正文"),
        sa.Column(
            "summary_status",
            sa.String(length=16),
            server_default="pending",
            nullable=False,
            comment="快照合并状态: pending / generating / ready / failed / skipped",
        ),
        sa.Column(
            "summary_attempts",
            sa.Integer(),
            server_default="0",
            nullable=False,
            comment="合并尝试次数(用于限制重试, 新沉淀标脏时重置)",
        ),
        sa.Column(
            "merge_pending", sa.Boolean(), server_default="false", nullable=False, comment="是否有未合并的新沉淀(脏标)"
        ),
        sa.Column(
            "question_requirements",
            sa.JSON(),
            nullable=True,
            comment="AI 整合后的滚动出题要求列表 [str] (来自历次问一问提取, 上限 5 条); NULL = 无",
        ),
        sa.Column(
            "merged_response_until",
            sa.DateTime(timezone=True),
            nullable=True,
            comment="答题记录合并水位线 (Response.answered_at)",
        ),
        sa.Column(
            "merged_voice_chat_until",
            sa.DateTime(timezone=True),
            nullable=True,
            comment="对答如流摘要合并水位线 (VoiceChatSession.summary_generated_at)",
        ),
        sa.Column(
            "merged_lesson_until",
            sa.DateTime(timezone=True),
            nullable=True,
            comment="轻松一课摘要合并水位线 (EasyLesson.summary_generated_at)",
        ),
        sa.Column(
            "merged_dispute_until",
            sa.DateTime(timezone=True),
            nullable=True,
            comment="问一问摘要合并水位线 (Dispute.summary_generated_at)",
        ),
        sa.Column(
            "merged_card_chat_until",
            sa.DateTime(timezone=True),
            nullable=True,
            comment="卡片对话摘要合并水位线 (CardChatConversation.summary_generated_at)",
        ),
        sa.Column("merged_lesson_chat_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("merged_debate_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False, comment="全局唯一标识符（UUID），作为主键"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录创建时间",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录最后更新时间",
        ),
        sa.ForeignKeyConstraint(["kp_id"], ["knowledge_points.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", "kp_id", name="uq_kp_snapshot_user_kp"),
    )
    op.create_index(op.f("ix_kp_learning_snapshots_kp_id"), "kp_learning_snapshots", ["kp_id"], unique=False)
    op.create_index(op.f("ix_kp_learning_snapshots_user_id"), "kp_learning_snapshots", ["user_id"], unique=False)
    op.create_index("ix_kp_snapshot_claim", "kp_learning_snapshots", ["merge_pending", "summary_status"], unique=False)
    op.create_table(
        "kp_memory_states",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("kp_id", sa.Uuid(), nullable=False),
        sa.Column("spec_version", sa.String(length=64), nullable=False),
        sa.Column("algorithm_version", sa.String(length=32), nullable=False),
        sa.Column("card", sa.JSON(), nullable=True),
        sa.Column("evidence", sa.JSON(), nullable=False),
        sa.Column("stage", sa.String(length=32), nullable=False),
        sa.Column("needs_verification", sa.Boolean(), server_default="true", nullable=False),
        sa.Column("last_exposure_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revision", sa.Integer(), server_default="0", nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False, comment="全局唯一标识符（UUID），作为主键"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录创建时间",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录最后更新时间",
        ),
        sa.ForeignKeyConstraint(["kp_id"], ["knowledge_points.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", "kp_id"),
    )
    op.create_index(op.f("ix_kp_memory_states_kp_id"), "kp_memory_states", ["kp_id"], unique=False)
    op.create_index(op.f("ix_kp_memory_states_user_id"), "kp_memory_states", ["user_id"], unique=False)
    op.create_table(
        "material_evidence_issues",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("kp_id", sa.Uuid(), nullable=False),
        sa.Column("context_token", sa.String(length=24), nullable=False),
        sa.Column("target_title", sa.String(length=240), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False, comment="全局唯一标识符（UUID），作为主键"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录创建时间",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录最后更新时间",
        ),
        sa.ForeignKeyConstraint(["kp_id"], ["knowledge_points.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("kp_id", "context_token", "target_title", name="uq_material_evidence_issue"),
    )
    op.create_index(op.f("ix_material_evidence_issues_kp_id"), "material_evidence_issues", ["kp_id"], unique=False)
    op.create_index(op.f("ix_material_evidence_issues_user_id"), "material_evidence_issues", ["user_id"], unique=False)
    op.create_table(
        "questions",
        sa.Column("generation_operation_id", sa.Uuid(), nullable=True),
        sa.Column("superseded", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("ai_trace_id", sa.String(length=128), nullable=True),
        sa.Column("ai_trace_user_id", sa.UUID(), nullable=True),
        sa.Column("assessment", sa.JSON(), nullable=True, comment="考察规格/目标/用途/审题结果"),
        sa.Column("archive_context", sa.JSON(), nullable=True, comment="删除目标时保存的历史来源信息"),
        sa.Column("outline_id", sa.UUID(), nullable=True, comment="所属学习大纲 ID"),
        sa.Column("kp_id", sa.UUID(), nullable=True, comment="关联的知识点 ID"),
        sa.Column("content_json", sa.JSON(), nullable=False, comment="题目内容 JSON（题干、选项、正确答案）"),
        sa.Column("type", sa.String(length=32), nullable=False, comment="题目类型（choice_single / true_false）"),
        sa.Column("standard_answer", sa.JSON(), nullable=False, comment="结构化标准答案（JSON 字符串、数组或对象）"),
        sa.Column("explanation", sa.Text(), nullable=True, comment="答案解析（与题目一起生成并保存）"),
        sa.Column(
            "explanation_status",
            sa.String(length=16),
            server_default="failed",
            nullable=False,
            comment="解析可用状态：ready（已完成）、failed（无可用解析）",
        ),
        sa.Column("embedding", Vector(2048), nullable=True, comment="语义向量嵌入（pgvector），用于相似题目去重"),
        sa.Column("is_bookmarked", sa.Boolean(), nullable=False, comment="是否被用户收藏"),
        sa.Column("is_in_error_book", sa.Boolean(), nullable=False, comment="是否已进入错题本"),
        sa.Column("id", sa.Uuid(), nullable=False, comment="全局唯一标识符（UUID），作为主键"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录创建时间",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录最后更新时间",
        ),
        sa.ForeignKeyConstraint(["generation_operation_id"], ["generation_operations.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(
            ["kp_id"],
            ["knowledge_points.id"],
        ),
        sa.ForeignKeyConstraint(
            ["outline_id"],
            ["outlines.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("generation_operation_id"),
    )
    op.create_index(op.f("ix_questions_kp_id"), "questions", ["kp_id"], unique=False)
    op.create_index(op.f("ix_questions_outline_id"), "questions", ["outline_id"], unique=False)
    op.create_table(
        "resource_items",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("collection_id", sa.Uuid(), nullable=True),
        sa.Column("identity", sa.String(length=64), nullable=False),
        sa.Column("source", sa.String(length=16), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("publisher", sa.String(length=200), nullable=False),
        sa.Column("source_metadata", sa.JSON(none_as_null=True), nullable=True),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("cover_key", sa.String(length=200), nullable=True),
        sa.Column("cover_hash", sa.String(length=64), nullable=True),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("collected_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False, comment="全局唯一标识符（UUID），作为主键"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录创建时间",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录最后更新时间",
        ),
        sa.ForeignKeyConstraint(["collection_id"], ["resource_collections.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", "identity", name="uq_resource_item_user_identity"),
    )
    op.create_index(
        "ix_resource_items_feed", "resource_items", ["user_id", "published_at", "position", "id"], unique=False
    )
    op.create_index(op.f("ix_resource_items_user_id"), "resource_items", ["user_id"], unique=False)
    op.create_table(
        "resource_searches",
        sa.Column("collection_id", sa.Uuid(), nullable=False),
        sa.Column("source", sa.String(length=16), nullable=False),
        sa.Column("query", sa.String(length=150), nullable=False),
        sa.Column("task_id", sa.Uuid(), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False, comment="全局唯一标识符（UUID），作为主键"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录创建时间",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录最后更新时间",
        ),
        sa.ForeignKeyConstraint(["collection_id"], ["resource_collections.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["task_id"], ["background_jobs.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("collection_id", "source", name="uq_resource_search_source"),
        sa.UniqueConstraint("task_id"),
    )
    op.create_index(op.f("ix_resource_searches_collection_id"), "resource_searches", ["collection_id"], unique=False)
    op.create_index(op.f("ix_resource_searches_status"), "resource_searches", ["status"], unique=False)
    op.create_table(
        "review_schedules",
        sa.Column("memory_due_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("outline_id", sa.UUID(), nullable=False, comment="所属学习大纲 ID"),
        sa.Column("kp_id", sa.UUID(), nullable=False, comment="关联的知识点 ID"),
        sa.Column("user_id", sa.UUID(), nullable=False, comment="用户 ID"),
        sa.Column("next_review_at", sa.DateTime(timezone=True), nullable=False, comment="下次应复习时间"),
        sa.Column("interval_days", sa.Integer(), nullable=False, comment="本次复习间隔天数"),
        sa.Column("completed_count", sa.Integer(), nullable=False, comment="已完成复习次数（决定下一次间隔档位）"),
        sa.Column(
            "status",
            sa.String(length=32),
            nullable=False,
            comment="排期状态：pending（待复习）、completed（已完成）、skipped（已跳过）",
        ),
        sa.Column(
            "last_counted_date",
            sa.Date(),
            nullable=True,
            comment="最近一次计入升档的本地日期 — 同日升档守卫: 同一 (user, kp) 每个本地日最多升档一次",
        ),
        sa.Column("id", sa.Uuid(), nullable=False, comment="全局唯一标识符（UUID），作为主键"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录创建时间",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录最后更新时间",
        ),
        sa.ForeignKeyConstraint(
            ["kp_id"],
            ["knowledge_points.id"],
        ),
        sa.ForeignKeyConstraint(
            ["outline_id"],
            ["outlines.id"],
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_review_schedules_kp_id"), "review_schedules", ["kp_id"], unique=False)
    op.create_index(op.f("ix_review_schedules_outline_id"), "review_schedules", ["outline_id"], unique=False)
    op.create_index(op.f("ix_review_schedules_user_id"), "review_schedules", ["user_id"], unique=False)
    op.create_table(
        "voice_chat_sessions",
        sa.Column("evidence_snapshot", sa.JSON(), nullable=True),
        sa.Column("user_id", sa.UUID(), nullable=False, comment="用户 ID"),
        sa.Column("outline_id", sa.UUID(), nullable=False, comment="所属大纲 ID"),
        sa.Column("kp_id", sa.UUID(), nullable=False, comment="知识点 ID"),
        sa.Column(
            "style",
            sa.String(length=16),
            server_default="buddy",
            nullable=False,
            comment="对话风格: buddy(学伴) / mentor(导师)",
        ),
        sa.Column(
            "status",
            sa.String(length=16),
            server_default="active",
            nullable=False,
            comment="会话状态: active(进行中) / ended(已结束)",
        ),
        sa.Column("turn_count", sa.Integer(), server_default="0", nullable=False, comment="完成的有效对话轮数"),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True, comment="会话结束时间"),
        sa.Column(
            "summary_status",
            sa.String(length=16),
            server_default="pending",
            nullable=False,
            comment="摘要状态: pending / generating / ready / failed / skipped",
        ),
        sa.Column(
            "summary_attempts",
            sa.Integer(),
            server_default="0",
            nullable=False,
            comment="摘要生成尝试次数(用于限制重试)",
        ),
        sa.Column("summary", sa.Text(), nullable=True, comment="AI 生成的对话摘要"),
        sa.Column("summary_generated_at", sa.DateTime(timezone=True), nullable=True, comment="摘要生成完成时间"),
        sa.Column("id", sa.Uuid(), nullable=False, comment="全局唯一标识符（UUID），作为主键"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录创建时间",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录最后更新时间",
        ),
        sa.ForeignKeyConstraint(
            ["kp_id"],
            ["knowledge_points.id"],
        ),
        sa.ForeignKeyConstraint(
            ["outline_id"],
            ["outlines.id"],
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_voice_chat_sessions_kp_id"), "voice_chat_sessions", ["kp_id"], unique=False)
    op.create_index(op.f("ix_voice_chat_sessions_user_id"), "voice_chat_sessions", ["user_id"], unique=False)
    op.create_table(
        "card_chat_messages",
        sa.Column("attachment_ids", sa.JSON(), nullable=True),
        sa.Column("conversation_id", sa.UUID(), nullable=False, comment="所属对话 (删除级联)"),
        sa.Column("seq", sa.Integer(), nullable=False, comment="会话内单调序号 (从 1 起, 允许空洞)"),
        sa.Column("role", sa.String(length=16), nullable=False, comment="角色: user / ai"),
        sa.Column("content", sa.Text(), nullable=False, comment="消息正文 (markdown)"),
        sa.Column("id", sa.Uuid(), nullable=False, comment="全局唯一标识符（UUID），作为主键"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录创建时间",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录最后更新时间",
        ),
        sa.ForeignKeyConstraint(["conversation_id"], ["card_chat_conversations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("conversation_id", "seq", name="uq_card_chat_message_conv_seq"),
    )
    op.create_index(
        op.f("ix_card_chat_messages_conversation_id"), "card_chat_messages", ["conversation_id"], unique=False
    )
    op.create_table(
        "lesson_chat_conversations",
        sa.Column("lesson_id", sa.UUID(), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("next_seq", sa.Integer(), server_default="1", nullable=False),
        sa.Column("summary_status", sa.String(length=16), server_default="pending", nullable=False),
        sa.Column("summary_attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("summary_upto_seq", sa.Integer(), server_default="0", nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False, comment="全局唯一标识符（UUID），作为主键"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录创建时间",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录最后更新时间",
        ),
        sa.ForeignKeyConstraint(["lesson_id"], ["easy_lessons.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("lesson_id"),
    )
    op.create_index(
        op.f("ix_lesson_chat_conversations_user_id"), "lesson_chat_conversations", ["user_id"], unique=False
    )
    op.create_table(
        "lesson_reservations",
        sa.Column("request_json", sa.JSON(), server_default="{}", nullable=False),
        sa.Column("delivery_mode", sa.String(length=16), server_default="scheduled", nullable=False),
        sa.Column("presentation_mode", sa.String(length=16), server_default="audio", nullable=False),
        sa.Column("ai_trace_key", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False, comment="用户 ID"),
        sa.Column("outline_id", sa.UUID(), nullable=False, comment="所属大纲 ID"),
        sa.Column("kp_id", sa.UUID(), nullable=False, comment="主知识点 ID"),
        sa.Column(
            "kp_ids",
            sa.JSON(),
            nullable=True,
            comment="本次预定全部知识点 ID 列表 (JSON 字符串数组; NULL 视为 [kp_id])",
        ),
        sa.Column("scheduled_at", sa.DateTime(timezone=True), nullable=False, comment="用户期望收听时间 (UTC)"),
        sa.Column(
            "start_generation_at",
            sa.DateTime(timezone=True),
            nullable=False,
            comment="生成启动时间 (收听时间倒推生成耗时)",
        ),
        sa.Column(
            "duration_minutes", sa.Integer(), server_default="15", nullable=False, comment="课堂时长 (分钟, 5~30)"
        ),
        sa.Column("requirements", sa.Text(), nullable=True, comment="用户对课堂的个性化要求 (<=100 字)"),
        sa.Column(
            "status",
            sa.String(length=16),
            nullable=False,
            comment="状态：pending(待生成)/generating(生成中)/ready(已就绪)/failed(失败)/cancelled(已取消)",
        ),
        sa.Column("lesson_id", sa.UUID(), nullable=True, comment="关联的课堂记录 (生成启动后写入)"),
        sa.Column("fail_reason", sa.String(length=255), nullable=True, comment="失败原因 (面向用户的中文文案)"),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False, comment="生成尝试次数"),
        sa.Column("id", sa.Uuid(), nullable=False, comment="全局唯一标识符（UUID），作为主键"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录创建时间",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录最后更新时间",
        ),
        sa.ForeignKeyConstraint(
            ["kp_id"],
            ["knowledge_points.id"],
        ),
        sa.ForeignKeyConstraint(["lesson_id"], ["easy_lessons.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(
            ["outline_id"],
            ["outlines.id"],
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_lesson_reservations_status_start", "lesson_reservations", ["status", "start_generation_at"], unique=False
    )
    op.create_index("ix_lesson_reservations_user_status", "lesson_reservations", ["user_id", "status"], unique=False)
    op.create_table(
        "sessions",
        sa.Column("pre_generation_target_index", sa.Integer(), nullable=True),
        sa.Column("question_slots", sa.JSON(), nullable=True),
        sa.Column(
            "plan_id",
            sa.UUID(),
            nullable=True,
            comment="关联的学习计划 ID（review 清欠会话为 NULL：跨目标、不属于任何计划）",
        ),
        sa.Column("user_id", sa.UUID(), nullable=False, comment="用户 ID"),
        sa.Column(
            "started_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="会话开始时间",
        ),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True, comment="会话结束时间（完成时填充）"),
        sa.Column("completed_count", sa.Integer(), nullable=False, comment="已完成答题数量"),
        sa.Column(
            "status",
            sa.String(length=32),
            nullable=False,
            comment="会话状态：in_progress（进行中）、completed（已完成）、expired（已过期）",
        ),
        sa.Column(
            "type",
            sa.String(length=32),
            nullable=False,
            comment="会话类型：normal（日常学习）、practice（专项练习）、error_review（错题复习）、review（清欠复习：跨目标清偿逾期复习债）",
        ),
        sa.Column("kp_queue", sa.JSON(), nullable=False, comment="知识点 ID 队列（JSON 列表），按 5 级优先级排序"),
        sa.Column("current_index", sa.Integer(), nullable=False, comment="当前答题索引，指向 kp_queue 中的位置"),
        sa.Column(
            "current_question_id", sa.UUID(), nullable=True, comment="当前正在展示的题目 ID，用于离开后返回时复用"
        ),
        sa.Column("pre_generated_question_id", sa.UUID(), nullable=True, comment="后台预生成的下一题题目 ID"),
        sa.Column(
            "pre_generation_status",
            sa.String(length=16),
            nullable=False,
            comment="预生成状态：idle、pending、completed、failed",
        ),
        sa.Column("pre_generation_target_kp_id", sa.UUID(), nullable=True, comment="后台预生成任务对应的知识点 ID"),
        sa.Column(
            "pre_generation_started_at", sa.DateTime(timezone=True), nullable=True, comment="后台预生成任务开始时间"
        ),
        sa.Column(
            "summary_status",
            sa.String(length=16),
            nullable=True,
            comment="AI 小结生成状态: pending/generating/ready/failed",
        ),
        sa.Column(
            "summary_content",
            sa.Text(),
            nullable=True,
            comment="AI 小结正文(新版为 JSON 槽位字符串, 旧数据为 Markdown)",
        ),
        sa.Column("summary_generated_at", sa.DateTime(timezone=True), nullable=True, comment="AI 小结生成完成时间"),
        sa.Column(
            "question_delivered_at",
            sa.DateTime(timezone=True),
            nullable=True,
            comment="当前题目交付给前端的时间 — 服务端 engagement 计时起点",
        ),
        sa.Column(
            "budget_flexible_from",
            sa.Integer(),
            nullable=True,
            comment="时间预算柔性槽位起始下标: 之前的槽位为保底段(遗留+紧急复习), 不受预算停机影响; NULL=旧会话, 整队视为柔性",
        ),
        sa.Column("id", sa.Uuid(), nullable=False, comment="全局唯一标识符（UUID），作为主键"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录创建时间",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录最后更新时间",
        ),
        sa.ForeignKeyConstraint(
            ["current_question_id"],
            ["questions.id"],
        ),
        sa.ForeignKeyConstraint(
            ["plan_id"],
            ["plans.id"],
        ),
        sa.ForeignKeyConstraint(
            ["pre_generated_question_id"],
            ["questions.id"],
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_sessions_plan_id"), "sessions", ["plan_id"], unique=False)
    op.create_index(
        "ix_sessions_summary_recovery",
        "sessions",
        ["updated_at", "id"],
        unique=False,
        postgresql_where=sa.text("status = 'completed' AND summary_status IN ('pending', 'generating')"),
    )
    op.create_index(op.f("ix_sessions_user_id"), "sessions", ["user_id"], unique=False)
    op.create_table(
        "voice_chat_messages",
        sa.Column("session_id", sa.UUID(), nullable=False, comment="所属语音对话会话 ID"),
        sa.Column("turn_index", sa.Integer(), nullable=False, comment="轮次序号(从 1 开始)"),
        sa.Column("role", sa.String(length=16), nullable=False, comment="角色: user / assistant"),
        sa.Column("content", sa.Text(), nullable=False, comment="消息原始文本"),
        sa.Column("id", sa.Uuid(), nullable=False, comment="全局唯一标识符（UUID），作为主键"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录创建时间",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录最后更新时间",
        ),
        sa.ForeignKeyConstraint(["session_id"], ["voice_chat_sessions.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_voice_chat_messages_session_id"), "voice_chat_messages", ["session_id"], unique=False)
    op.create_table(
        "lesson_chat_messages",
        sa.Column("conversation_id", sa.UUID(), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("role", sa.String(length=16), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("attachment_ids", sa.JSON(), nullable=True),
        sa.Column("request_id", sa.UUID(), nullable=True),
        sa.Column("position_seconds", sa.Float(), nullable=True),
        sa.Column("quote", sa.Text(), nullable=True),
        sa.Column("kp_ids", sa.JSON(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False, comment="全局唯一标识符（UUID），作为主键"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录创建时间",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录最后更新时间",
        ),
        sa.ForeignKeyConstraint(["conversation_id"], ["lesson_chat_conversations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("conversation_id", "request_id", name="uq_lesson_chat_request"),
        sa.UniqueConstraint("conversation_id", "seq", name="uq_lesson_chat_seq"),
    )
    op.create_index(
        op.f("ix_lesson_chat_messages_conversation_id"), "lesson_chat_messages", ["conversation_id"], unique=False
    )
    op.create_table(
        "lesson_chat_summaries",
        sa.Column("conversation_id", sa.UUID(), nullable=False),
        sa.Column("kp_id", sa.UUID(), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("summary_generated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False, comment="全局唯一标识符（UUID），作为主键"),
        sa.ForeignKeyConstraint(["conversation_id"], ["lesson_chat_conversations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["kp_id"], ["knowledge_points.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("conversation_id", "kp_id", name="uq_lesson_chat_summary_kp"),
    )
    op.create_index(
        op.f("ix_lesson_chat_summaries_conversation_id"), "lesson_chat_summaries", ["conversation_id"], unique=False
    )
    op.create_index(op.f("ix_lesson_chat_summaries_kp_id"), "lesson_chat_summaries", ["kp_id"], unique=False)
    op.create_table(
        "lesson_schedule_runs",
        sa.Column("schedule_id", sa.Uuid(), nullable=False),
        sa.Column("local_date", sa.Date(), nullable=False),
        sa.Column("reservation_id", sa.Uuid(), nullable=True),
        sa.Column("result", sa.String(length=100), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False, comment="全局唯一标识符（UUID），作为主键"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录创建时间",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录最后更新时间",
        ),
        sa.ForeignKeyConstraint(["reservation_id"], ["lesson_reservations.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["schedule_id"], ["lesson_schedules.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("schedule_id", "local_date"),
    )
    op.create_index(op.f("ix_lesson_schedule_runs_schedule_id"), "lesson_schedule_runs", ["schedule_id"], unique=False)
    op.create_table(
        "question_attempts",
        sa.Column("delivery_sequence", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("kp_id", sa.Uuid(), nullable=False),
        sa.Column("session_id", sa.Uuid(), nullable=False),
        sa.Column("question_id", sa.Uuid(), nullable=False),
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("answered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("assistance_observed", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("assisted", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False, comment="全局唯一标识符（UUID），作为主键"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录创建时间",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录最后更新时间",
        ),
        sa.ForeignKeyConstraint(["kp_id"], ["knowledge_points.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["question_id"], ["questions.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["session_id"], ["sessions.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("delivery_sequence"),
        sa.UniqueConstraint("session_id", "question_id"),
    )
    op.create_index(op.f("ix_question_attempts_kp_id"), "question_attempts", ["kp_id"], unique=False)
    op.create_index(op.f("ix_question_attempts_user_id"), "question_attempts", ["user_id"], unique=False)
    op.create_table(
        "responses",
        sa.Column("learning_result", sa.JSON(), nullable=True, comment="版本化学习证据与作答前预测"),
        sa.Column("question_id", sa.UUID(), nullable=False, comment="关联的题目 ID"),
        sa.Column("session_id", sa.UUID(), nullable=False, comment="关联的会话 ID"),
        sa.Column("user_answer", sa.JSON(), nullable=False, comment="结构化用户答案（JSON）；放弃时为 null"),
        sa.Column(
            "ai_grading_json", sa.JSON(), nullable=True, comment="AI 评分返回的原始 JSON（含评分理由、细分项等）"
        ),
        sa.Column(
            "final_verdict",
            sa.String(length=32),
            nullable=False,
            comment="最终判定：ai_correct（AI 判对）、ai_incorrect（AI 判错）、pending（待评分）、disputed（申诉中）",
        ),
        sa.Column("mastery_score", sa.Float(), nullable=True, comment="掌握度分数（0–100），用于更新知识点掌握状态"),
        sa.Column(
            "answered_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="答题提交时间",
        ),
        sa.Column("is_give_up", sa.Boolean(), nullable=False, comment="用户是否放弃作答"),
        sa.Column(
            "answer_duration_seconds",
            sa.Float(),
            nullable=True,
            comment="用户答题耗时(秒), 从前端展示题目到提交答案的时间差",
        ),
        sa.Column(
            "engagement_seconds",
            sa.Float(),
            nullable=True,
            comment="服务端实测本题投入时长(秒): 题目交付到提交, 已 clamp; 时间预算与配速 EWMA 的记账口径",
        ),
        sa.Column("id", sa.Uuid(), nullable=False, comment="全局唯一标识符（UUID），作为主键"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录创建时间",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录最后更新时间",
        ),
        sa.ForeignKeyConstraint(
            ["question_id"],
            ["questions.id"],
        ),
        sa.ForeignKeyConstraint(
            ["session_id"],
            ["sessions.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_responses_question_id"), "responses", ["question_id"], unique=False)
    op.create_index(op.f("ix_responses_session_id"), "responses", ["session_id"], unique=False)
    op.create_table(
        "disputes",
        sa.Column("response_id", sa.UUID(), nullable=False, comment="关联的答题记录 ID"),
        sa.Column("dialogue_json", sa.JSON(), nullable=False, comment="追问对话历史（多轮 AI 与用户对话的 JSON 数组）"),
        sa.Column(
            "summary_status",
            sa.String(length=16),
            server_default="pending",
            nullable=False,
            comment="摘要状态: pending / generating / ready / failed / skipped",
        ),
        sa.Column(
            "summary_attempts",
            sa.Integer(),
            server_default="0",
            nullable=False,
            comment="摘要生成尝试次数(用于限制重试)",
        ),
        sa.Column("summary", sa.Text(), nullable=True, comment="AI 生成的追问对话摘要"),
        sa.Column("summary_generated_at", sa.DateTime(timezone=True), nullable=True, comment="摘要生成完成时间"),
        sa.Column(
            "question_requirements",
            sa.JSON(),
            nullable=True,
            comment="从本场问一问对话提取的用户出题要求 [str] (随摘要重新生成而覆盖); NULL = 未提取到",
        ),
        sa.Column("id", sa.Uuid(), nullable=False, comment="全局唯一标识符（UUID），作为主键"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录创建时间",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录最后更新时间",
        ),
        sa.ForeignKeyConstraint(
            ["response_id"],
            ["responses.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_disputes_response_id"), "disputes", ["response_id"], unique=False)
    op.create_table(
        "guided_draft_files",
        sa.Column("edit_id", sa.Uuid(), nullable=True),
        sa.Column("card_conversation_id", sa.Uuid(), nullable=True),
        sa.Column("dispute_id", sa.Uuid(), nullable=True),
        sa.Column("lesson_conversation_id", sa.Uuid(), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("draft_id", sa.UUID(), nullable=True, comment="所属引导草稿 ID(commit 后置 NULL)"),
        sa.Column("outline_id", sa.UUID(), nullable=True, comment="commit 后关联的学习目标 ID(与目标同生命周期)"),
        sa.Column("user_id", sa.UUID(), nullable=False, comment="用户 ID"),
        sa.Column("filename", sa.String(length=255), nullable=False, comment="原始文件名(展示用)"),
        sa.Column("source_url", sa.Text(), nullable=True),
        sa.Column("file_type", sa.String(length=16), nullable=False, comment="文件类型: pdf/docx/xlsx/txt"),
        sa.Column("size_bytes", sa.Integer(), nullable=False, comment="原始文件字节数"),
        sa.Column("storage_key", sa.String(length=512), nullable=True, comment="原始文件对象 key(清除后置 NULL)"),
        sa.Column(
            "status",
            sa.String(length=16),
            server_default="parsing",
            nullable=False,
            comment="状态: parsing / digesting / ready / failed",
        ),
        sa.Column("error_message", sa.String(length=500), nullable=True, comment="失败原因(用户可读)"),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False, comment="处理尝试次数"),
        sa.Column("extracted_text", sa.Text(), nullable=True, comment="提取的正文文本(截断上限内)"),
        sa.Column("char_count", sa.Integer(), nullable=False, comment="提取文本字符数"),
        sa.Column("truncated", sa.Boolean(), server_default=sa.text("false"), nullable=False, comment="提取是否被截断"),
        sa.Column("sections_json", sa.JSON(), nullable=True, comment="分节索引 [{index, label, start, end}]"),
        sa.Column("digest", sa.Text(), nullable=True, comment="消化摘要(markdown, 用户可读=实际注入的同一份)"),
        sa.Column("digest_summary", sa.String(length=300), nullable=True, comment="一句话预览"),
        sa.Column("user_note", sa.String(length=200), nullable=True, comment="用户对素材的补充说明"),
        sa.Column("sha256", sa.String(length=64), nullable=True, comment="原始文件 SHA256(安全审计/未来黑名单用)"),
        sa.Column(
            "original_purged",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
            comment="原始文件对象是否已清除(commit 后即清, 提取文本保留)",
        ),
        sa.Column("id", sa.Uuid(), nullable=False, comment="全局唯一标识符（UUID），作为主键"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录创建时间",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录最后更新时间",
        ),
        sa.CheckConstraint(
            "num_nonnulls(draft_id, outline_id, edit_id, card_conversation_id, dispute_id, lesson_conversation_id) = 1",
            name="ck_attachment_owner",
        ),
        sa.ForeignKeyConstraint(["card_conversation_id"], ["card_chat_conversations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["dispute_id"], ["disputes.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["draft_id"], ["guided_outline_drafts.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["edit_id"], ["outline_edits.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["lesson_conversation_id"], ["lesson_chat_conversations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["outline_id"], ["outlines.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_guided_draft_files_card_conversation_id"), "guided_draft_files", ["card_conversation_id"], unique=False
    )
    op.create_index(op.f("ix_guided_draft_files_dispute_id"), "guided_draft_files", ["dispute_id"], unique=False)
    op.create_index(op.f("ix_guided_draft_files_draft_id"), "guided_draft_files", ["draft_id"], unique=False)
    op.create_index(op.f("ix_guided_draft_files_edit_id"), "guided_draft_files", ["edit_id"], unique=False)
    op.create_index(
        op.f("ix_guided_draft_files_lesson_conversation_id"),
        "guided_draft_files",
        ["lesson_conversation_id"],
        unique=False,
    )
    op.create_index(op.f("ix_guided_draft_files_outline_id"), "guided_draft_files", ["outline_id"], unique=False)
    op.create_index(op.f("ix_guided_draft_files_user_id"), "guided_draft_files", ["user_id"], unique=False)
    op.create_table(
        "learning_materials",
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("attachment_id", sa.Uuid(), nullable=True),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("file_type", sa.String(length=16), nullable=False),
        sa.Column("source_url", sa.Text(), nullable=True),
        sa.Column("storage_key", sa.Text(), nullable=True),
        sa.Column("source_hash", sa.String(length=64), nullable=True),
        sa.Column("source_json", sa.JSON(), nullable=True),
        sa.Column("blocks_json", sa.JSON(), nullable=False),
        sa.Column("proposals_json", sa.JSON(), nullable=False),
        sa.Column("role", sa.String(length=16), nullable=False),
        sa.Column("selected", sa.Boolean(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("published_revision", sa.Integer(), nullable=True),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("stage", sa.String(length=24), nullable=False),
        sa.Column("completed_units", sa.Integer(), nullable=False),
        sa.Column("total_units", sa.Integer(), nullable=False),
        sa.Column("error_message", sa.String(length=500), nullable=True),
        sa.Column("task_id", sa.Uuid(), nullable=True),
        sa.Column("generation", sa.Integer(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False, comment="全局唯一标识符（UUID），作为主键"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录创建时间",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录最后更新时间",
        ),
        sa.ForeignKeyConstraint(["attachment_id"], ["guided_draft_files.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["task_id"], ["background_jobs.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["workspace_id"], ["material_workspaces.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("workspace_id", "attachment_id", name="uq_material_attachment"),
    )
    op.create_index(op.f("ix_learning_materials_workspace_id"), "learning_materials", ["workspace_id"], unique=False)
    op.create_table(
        "material_edit_turns",
        sa.Column("material_id", sa.Uuid(), nullable=False),
        sa.Column("base_revision", sa.Integer(), nullable=False),
        sa.Column("suggestion_revision", sa.Integer(), nullable=True),
        sa.Column("user_message", sa.Text(), nullable=False),
        sa.Column("assistant_message", sa.Text(), nullable=True),
        sa.Column("suggested_blocks", sa.JSON(), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False, comment="全局唯一标识符（UUID），作为主键"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录创建时间",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录最后更新时间",
        ),
        sa.ForeignKeyConstraint(["material_id"], ["learning_materials.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_material_edit_turns_material_id"), "material_edit_turns", ["material_id"], unique=False)
    op.create_table(
        "material_versions",
        sa.Column("material_id", sa.Uuid(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("role", sa.String(length=16), nullable=False),
        sa.Column("selected", sa.Boolean(), nullable=False),
        sa.Column("source_hash", sa.String(length=64), nullable=True),
        sa.Column("blocks_json", sa.JSON(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False, comment="全局唯一标识符（UUID），作为主键"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录创建时间",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="记录最后更新时间",
        ),
        sa.ForeignKeyConstraint(["material_id"], ["learning_materials.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("material_id", "revision", name="uq_material_version"),
    )
    op.create_index(op.f("ix_material_versions_material_id"), "material_versions", ["material_id"], unique=False)

    op.create_foreign_key("fk_users_active_outline", "users", "outlines", ["active_outline_id"], ["id"])


def downgrade() -> None:
    op.drop_constraint("fk_users_active_outline", "users", type_="foreignkey")
    op.drop_index(op.f("ix_material_versions_material_id"), table_name="material_versions")
    op.drop_table("material_versions")
    op.drop_index(op.f("ix_material_edit_turns_material_id"), table_name="material_edit_turns")
    op.drop_table("material_edit_turns")
    op.drop_index(op.f("ix_learning_materials_workspace_id"), table_name="learning_materials")
    op.drop_table("learning_materials")
    op.drop_index(op.f("ix_guided_draft_files_user_id"), table_name="guided_draft_files")
    op.drop_index(op.f("ix_guided_draft_files_outline_id"), table_name="guided_draft_files")
    op.drop_index(op.f("ix_guided_draft_files_lesson_conversation_id"), table_name="guided_draft_files")
    op.drop_index(op.f("ix_guided_draft_files_edit_id"), table_name="guided_draft_files")
    op.drop_index(op.f("ix_guided_draft_files_draft_id"), table_name="guided_draft_files")
    op.drop_index(op.f("ix_guided_draft_files_dispute_id"), table_name="guided_draft_files")
    op.drop_index(op.f("ix_guided_draft_files_card_conversation_id"), table_name="guided_draft_files")
    op.drop_table("guided_draft_files")
    op.drop_index(op.f("ix_disputes_response_id"), table_name="disputes")
    op.drop_table("disputes")
    op.drop_index(op.f("ix_responses_session_id"), table_name="responses")
    op.drop_index(op.f("ix_responses_question_id"), table_name="responses")
    op.drop_table("responses")
    op.drop_index(op.f("ix_question_attempts_user_id"), table_name="question_attempts")
    op.drop_index(op.f("ix_question_attempts_kp_id"), table_name="question_attempts")
    op.drop_table("question_attempts")
    op.drop_index(op.f("ix_lesson_schedule_runs_schedule_id"), table_name="lesson_schedule_runs")
    op.drop_table("lesson_schedule_runs")
    op.drop_index(op.f("ix_lesson_chat_summaries_kp_id"), table_name="lesson_chat_summaries")
    op.drop_index(op.f("ix_lesson_chat_summaries_conversation_id"), table_name="lesson_chat_summaries")
    op.drop_table("lesson_chat_summaries")
    op.drop_index(op.f("ix_lesson_chat_messages_conversation_id"), table_name="lesson_chat_messages")
    op.drop_table("lesson_chat_messages")
    op.drop_index(op.f("ix_voice_chat_messages_session_id"), table_name="voice_chat_messages")
    op.drop_table("voice_chat_messages")
    op.drop_index(op.f("ix_sessions_user_id"), table_name="sessions")
    op.drop_index(
        "ix_sessions_summary_recovery",
        table_name="sessions",
        postgresql_where=sa.text("status = 'completed' AND summary_status IN ('pending', 'generating')"),
    )
    op.drop_index(op.f("ix_sessions_plan_id"), table_name="sessions")
    op.drop_table("sessions")
    op.drop_index("ix_lesson_reservations_user_status", table_name="lesson_reservations")
    op.drop_index("ix_lesson_reservations_status_start", table_name="lesson_reservations")
    op.drop_table("lesson_reservations")
    op.drop_index(op.f("ix_lesson_chat_conversations_user_id"), table_name="lesson_chat_conversations")
    op.drop_table("lesson_chat_conversations")
    op.drop_index(op.f("ix_card_chat_messages_conversation_id"), table_name="card_chat_messages")
    op.drop_table("card_chat_messages")
    op.drop_index(op.f("ix_voice_chat_sessions_user_id"), table_name="voice_chat_sessions")
    op.drop_index(op.f("ix_voice_chat_sessions_kp_id"), table_name="voice_chat_sessions")
    op.drop_table("voice_chat_sessions")
    op.drop_index(op.f("ix_review_schedules_user_id"), table_name="review_schedules")
    op.drop_index(op.f("ix_review_schedules_outline_id"), table_name="review_schedules")
    op.drop_index(op.f("ix_review_schedules_kp_id"), table_name="review_schedules")
    op.drop_table("review_schedules")
    op.drop_index(op.f("ix_resource_searches_status"), table_name="resource_searches")
    op.drop_index(op.f("ix_resource_searches_collection_id"), table_name="resource_searches")
    op.drop_table("resource_searches")
    op.drop_index(op.f("ix_resource_items_user_id"), table_name="resource_items")
    op.drop_index("ix_resource_items_feed", table_name="resource_items")
    op.drop_table("resource_items")
    op.drop_index(op.f("ix_questions_outline_id"), table_name="questions")
    op.drop_index(op.f("ix_questions_kp_id"), table_name="questions")
    op.drop_table("questions")
    op.drop_index(op.f("ix_material_evidence_issues_user_id"), table_name="material_evidence_issues")
    op.drop_index(op.f("ix_material_evidence_issues_kp_id"), table_name="material_evidence_issues")
    op.drop_table("material_evidence_issues")
    op.drop_index(op.f("ix_kp_memory_states_user_id"), table_name="kp_memory_states")
    op.drop_index(op.f("ix_kp_memory_states_kp_id"), table_name="kp_memory_states")
    op.drop_table("kp_memory_states")
    op.drop_index("ix_kp_snapshot_claim", table_name="kp_learning_snapshots")
    op.drop_index(op.f("ix_kp_learning_snapshots_user_id"), table_name="kp_learning_snapshots")
    op.drop_index(op.f("ix_kp_learning_snapshots_kp_id"), table_name="kp_learning_snapshots")
    op.drop_table("kp_learning_snapshots")
    op.drop_index(op.f("ix_kp_learning_events_user_id"), table_name="kp_learning_events")
    op.drop_index(op.f("ix_kp_learning_events_occurred_at"), table_name="kp_learning_events")
    op.drop_index(op.f("ix_kp_learning_events_kp_id"), table_name="kp_learning_events")
    op.drop_table("kp_learning_events")
    op.drop_index(op.f("ix_kp_knowledge_cards_user_id"), table_name="kp_knowledge_cards")
    op.drop_index(op.f("ix_kp_knowledge_cards_kp_id"), table_name="kp_knowledge_cards")
    op.drop_table("kp_knowledge_cards")
    op.drop_index(op.f("ix_kp_assessment_specs_kp_id"), table_name="kp_assessment_specs")
    op.drop_table("kp_assessment_specs")
    op.drop_index(op.f("ix_easy_lessons_visual_status"), table_name="easy_lessons")
    op.drop_index(op.f("ix_easy_lessons_user_id"), table_name="easy_lessons")
    op.drop_index(op.f("ix_easy_lessons_kp_id"), table_name="easy_lessons")
    op.drop_table("easy_lessons")
    op.drop_index(op.f("ix_debate_summaries_user_id"), table_name="debate_summaries")
    op.drop_index(op.f("ix_debate_summaries_session_id"), table_name="debate_summaries")
    op.drop_index(op.f("ix_debate_summaries_kp_id"), table_name="debate_summaries")
    op.drop_table("debate_summaries")
    op.drop_index(op.f("ix_debate_messages_session_id"), table_name="debate_messages")
    op.drop_table("debate_messages")
    op.drop_index(op.f("ix_card_chat_conversations_user_id"), table_name="card_chat_conversations")
    op.drop_index(op.f("ix_card_chat_conversations_kp_id"), table_name="card_chat_conversations")
    op.drop_table("card_chat_conversations")
    op.drop_index(op.f("ix_resource_collections_user_id"), table_name="resource_collections")
    op.drop_index("ix_resource_collections_pending", table_name="resource_collections")
    op.drop_table("resource_collections")
    op.drop_index(op.f("ix_plans_user_id"), table_name="plans")
    op.drop_index(op.f("ix_plans_outline_id"), table_name="plans")
    op.drop_table("plans")
    op.drop_table("outline_edits")
    op.drop_index(op.f("ix_material_workspaces_user_id"), table_name="material_workspaces")
    op.drop_table("material_workspaces")
    op.drop_index(op.f("ix_lesson_schedules_user_id"), table_name="lesson_schedules")
    op.drop_table("lesson_schedules")
    op.drop_index(op.f("ix_knowledge_points_removed_at"), table_name="knowledge_points")
    op.drop_index(op.f("ix_knowledge_points_outline_id"), table_name="knowledge_points")
    op.drop_table("knowledge_points")
    op.drop_index(op.f("ix_guided_outline_messages_draft_id"), table_name="guided_outline_messages")
    op.drop_table("guided_outline_messages")
    op.drop_index(op.f("ix_debate_sessions_user_id"), table_name="debate_sessions")
    op.drop_index(op.f("ix_debate_sessions_outline_id"), table_name="debate_sessions")
    op.drop_table("debate_sessions")
    op.drop_table("user_profiles")
    op.drop_index(op.f("ix_user_profile_revisions_user_id"), table_name="user_profile_revisions")
    op.drop_table("user_profile_revisions")
    op.drop_index(op.f("ix_user_profile_materials_user_id"), table_name="user_profile_materials")
    op.drop_index("ix_profile_material_pending", table_name="user_profile_materials")
    op.drop_table("user_profile_materials")
    op.drop_index("ix_refresh_tokens_user_id", table_name="refresh_tokens")
    op.drop_index(op.f("ix_refresh_tokens_token_hash"), table_name="refresh_tokens")
    op.drop_index("ix_refresh_tokens_family_id", table_name="refresh_tokens")
    op.drop_table("refresh_tokens")
    op.drop_index(op.f("ix_outlines_user_id"), table_name="outlines")
    op.drop_table("outlines")
    op.drop_index(op.f("ix_material_embeddings_user_id"), table_name="material_embeddings")
    op.drop_table("material_embeddings")
    op.drop_index(
        "uq_guided_drafts_active_user",
        table_name="guided_outline_drafts",
        postgresql_where=sa.text("status = 'active'"),
    )
    op.drop_index(op.f("ix_guided_outline_drafts_user_id"), table_name="guided_outline_drafts")
    op.drop_table("guided_outline_drafts")
    op.drop_index(op.f("ix_generation_operations_user_id"), table_name="generation_operations")
    op.drop_table("generation_operations")
    op.drop_index(op.f("ix_file_security_events_user_id"), table_name="file_security_events")
    op.drop_index(op.f("ix_file_security_events_sha256"), table_name="file_security_events")
    op.drop_table("file_security_events")
    op.drop_index(op.f("ix_chat_attachment_batches_user_id"), table_name="chat_attachment_batches")
    op.drop_index(op.f("ix_chat_attachment_batches_owner_id"), table_name="chat_attachment_batches")
    op.drop_table("chat_attachment_batches")
    op.drop_table("zhihu_api_config")
    op.drop_table("users")
    op.drop_table("resource_site_icons")
    op.drop_index(op.f("ix_pending_storage_deletions_retry_at"), table_name="pending_storage_deletions")
    op.drop_table("pending_storage_deletions")
    op.drop_index(op.f("ix_background_jobs_status"), table_name="background_jobs")
    op.drop_table("background_jobs")
