"""应用配置模块。

所有配置项通过 pydantic-settings 从进程环境变量和仓库根目录 .env 加载。
容器部署通过 Compose 注入环境变量，无需复制 .env 到镜像。
"""

from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import AliasChoices, Field, SecretStr, ValidationInfo, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


@dataclass(frozen=True)
class ModelEndpoint:
    base_url: str
    model_name: str
    api_key: str = field(repr=False)


class Settings(BaseSettings):
    """应用配置类，进程环境变量优先于仓库根目录 .env。"""

    model_config = SettingsConfigDict(
        env_file=Path(__file__).resolve().parents[3] / ".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",  # 同一文件也包含 Compose 部署配置。
    )

    # --- Application ---
    app_name: str = "CabLab"
    app_environment: Literal["development", "production"] = "development"
    debug: bool = False
    api_prefix: str = "/api/v1"
    ai_trace_namespace: str = Field(
        default="cablab.community", pattern=r"^[a-zA-Z0-9_-]+(?:\.[a-zA-Z0-9_-]+)*$", max_length=24
    )

    # 辩论 Agent 预算：限制检索与模型往返，页面通过后台任务读取进度。
    debate_prepare_iterations: int = Field(default=12, ge=4, le=20)
    debate_prepare_web_calls: int = Field(default=6, ge=0, le=12)
    debate_prepare_timeout: int = Field(default=180, ge=30, le=600)
    debate_judge_iterations: int = Field(
        default=4, ge=2, le=8, validation_alias=AliasChoices("DEBATE_JUDGE_ITERATIONS", "DEBATE_VERIFY_ITERATIONS")
    )
    debate_judge_web_calls: int = Field(
        default=3, ge=0, le=6, validation_alias=AliasChoices("DEBATE_JUDGE_WEB_CALLS", "DEBATE_VERIFY_WEB_CALLS")
    )
    debate_judge_timeout: int = Field(
        default=60, ge=15, le=180, validation_alias=AliasChoices("DEBATE_JUDGE_TIMEOUT", "DEBATE_VERIFY_TIMEOUT")
    )

    # --- User profile (independent rollout switches; no historical backfill) ---
    user_profile_capture_enabled: bool = False
    user_profile_generation_enabled: bool = False
    user_profile_injection_enabled: bool = False
    user_profile_interval_seconds: int = Field(default=60, ge=1)
    user_profile_quiet_seconds: int = Field(default=300, ge=0)
    user_profile_max_wait_seconds: int = Field(default=1800, ge=1)
    user_profile_material_chars: int = Field(default=8000, ge=100)
    user_profile_context_chars: int = Field(default=2000, ge=0)
    user_profile_lease_seconds: int = Field(default=600, ge=60)

    # --- Database ---
    database_url: str = "postgresql+asyncpg://localhost/cablab_community"

    zhihu_access_secret: SecretStr | None = None

    # 实例共用一个文本 LLM；向量和图像接口独立选择模型。
    ai_base_url: str = ""
    ai_api_key: str = ""
    ai_text_model: str = ""
    ai_embedding_model: str = ""
    ai_image_model: str = ""
    ai_embedding_base_url: str = ""
    ai_embedding_api_key: str = ""
    ai_image_base_url: str = ""
    ai_image_api_key: str = ""
    ai_dashscope_extensions: bool | None = None

    def model_endpoint(self, function_point: str) -> ModelEndpoint:
        base_url, key = self.ai_base_url, self.ai_api_key
        model = self.ai_text_model
        if function_point == "text_embedding":
            model = self.ai_embedding_model
            if self.ai_embedding_base_url:
                base_url, key = self.ai_embedding_base_url, self.ai_embedding_api_key
            else:
                key = self.ai_embedding_api_key or key
        elif function_point == "draw_lesson_image":
            model = self.ai_image_model
            if self.ai_image_base_url:
                base_url, key = self.ai_image_base_url, self.ai_image_api_key
            else:
                key = self.ai_image_api_key or key
        return ModelEndpoint(base_url.strip(), model.strip(), key or "local")

    # --- 百炼实时语音；地址和密钥为空时复用百炼文本模型配置。 ---
    voice_model_base_url: str = ""
    voice_model_api_key: str = ""
    voice_asr_model: str = "qwen-audio-3.1-asr-flash-streaming"
    voice_tts_model: str = "qwen-audio-3.1-tts-flash"
    voice_default: str = Field(
        default="xunanchuan_v3.1", validation_alias=AliasChoices("voice_default", "lesson_reserved_voice")
    )
    lesson_tts_model: str = "qwen-audio-3.1-tts-plus"

    @field_validator(
        "voice_asr_model",
        "voice_tts_model",
        "voice_default",
        "lesson_tts_model",
        mode="before",
    )
    @classmethod
    def empty_voice_setting_uses_default(cls, value, info: ValidationInfo):
        if isinstance(value, str) and not value.strip():
            return cls.model_fields[info.field_name].default
        return value

    # --- DashScope MCP (托管联网搜索 / 网页抓取) ---
    # 百炼 MCP 广场服务 (WebFetch / EnhancedSearch) 的独立 key, 与模型服务的密钥独立;
    # 需先在百炼 MCP 广场开通对应服务。未配置时 web 工具优雅降级 (AI 基于已有知识继续)。
    dashscope_mcp_api_key: str = ""

    # --- Easy Lesson (轻松一课) ---
    easy_lesson_max_tokens: int = 16384
    lesson_visual_thinking_budget: int = Field(default=4096, ge=1024, le=32768)
    lesson_visual_director_protocol: int = Field(default=3, ge=2, le=3)
    lesson_min_minutes: int = 5  # 预定课堂时长下限 (分钟)
    lesson_max_minutes: int = 15  # 预定课堂时长上限 (分钟)
    lesson_max_kps: int = 10  # 单节课最多合并的知识点数 (同一目标下)

    # --- Easy Lesson Reservation (轻松一课预定生成) ---
    lesson_reservation_lead_minutes: int = 10  # 收听时间前多少分钟启动生成
    lesson_reservation_min_ahead_minutes: int = 20  # 预定时间至少晚于当前多少分钟
    lesson_reservation_max_days_ahead: int = 7  # 预定时间最远可提前天数
    lesson_reservation_requirement_max_chars: int = 100  # 个性化要求字数上限
    lesson_reservation_stale_generating_minutes: int = 25  # 生成中超过此时长视为卡死
    lesson_reservation_missed_grace_minutes: int = 60  # 错过收听时间超过此时长则标记失败
    lesson_scheduler_interval_seconds: int = 30  # 预定调度器轮询间隔 (秒)
    resource_discovery_enabled: bool = True
    resource_daily_hour: int = Field(default=6, ge=0, le=23)
    resource_scheduler_interval_seconds: int = Field(default=30, ge=5, le=300)

    # --- Content Summary (对答如流摘要 / 轻松一课内容摘要 / 问一问摘要 / 知识点学习快照 定时任务) ---
    content_summary_interval_seconds: int = 60  # 内容摘要调度器轮询间隔 (秒)
    content_summary_stale_generating_minutes: int = 10  # generating 超过此时长视为卡死, 重置回 pending
    content_summary_max_attempts: int = 3  # 单条摘要最大尝试次数 (含失败重试)
    dispute_summary_idle_minutes: int = 10  # 问一问对话静默超过此时长才生成/重生成摘要
    lesson_chat_summary_idle_minutes: int = 10  # 课程答疑静默摘要
    card_chat_summary_idle_minutes: int = 10  # 卡片对话静默超过此时长才生成增量滚动摘要
    knowledge_card_process_timeout_seconds: int = (
        300  # 知识卡生成单次尝试墙钟上限 (秒; MCP 工具耗时在 request_timeout 之外, 镜像章节 KP 300s)
    )

    # --- Review Session (掌握页清欠复习) ---
    review_session_size: int = 10  # 单场清欠会话最多考的逾期知识点数 (控制单次认知负荷)

    # --- Question Generation (出题) ---
    question_dialogue_ratio: float = Field(default=0.5, ge=0.0, le=1.0)

    # --- Daily Pacing (时间预算驱动的每日学习) ---
    # 每日目标 = plan.daily_minutes 的时间预算; 题数是预算 / 实测配速的结果而非承诺。
    # 保底段 (昨日遗留 + 紧急复习: 过期会话遗留 / 24h 内放弃 / 今日到点复习) 不受预算停机影响,
    # 柔性段 (错题重练 / 新题 / 常规复习 / 薄弱补位) 答到预算耗尽即结算会话。
    pace_ewma_alpha: float = 0.25  # 单题耗时 EWMA 平滑系数 (每次答题结算后在线更新)
    pace_default_seconds: float = 105.0  # 冷启动配速常数 (新题 ~120s / 复习 ~60s 的加权中值)
    pace_min_seconds: float = 30.0  # 配速下限 clamp: 防"秒答刷分"把队列长度炸大
    pace_max_seconds: float = 600.0  # 配速上限 clamp: 防挂机把队列缩到 0
    engagement_min_seconds: float = 15.0  # 单题投入记账下限 (秒)
    engagement_max_seconds: float = 900.0  # 单题投入记账上限 (秒): 中途挂起不计入预算
    daily_budget_max_questions: int = 40  # 单日柔性段题数硬上限 (防 AI 成本失控)

    # 课堂和 jingle 使用相同编码；百炼 WebSocket 接口中的码率单位由客户端换算为 kbps。
    lesson_tts_sample_rate: int = 48000
    lesson_tts_bit_rate: int = 160000
    # 预约课堂逐段合成的段尾停顿 (additions.silence_duration, 有声书式段落呼吸)
    lesson_beat_pause_ms: int = 300

    # --- Object Storage (TTS audio files) ---
    storage_type: str = "local"  # "local" | "oss"
    storage_local_path: str = "./storage/audio"

    # Alibaba Cloud OSS (used when storage_type="oss")
    oss_bucket: str = ""
    oss_access_key_id: str = ""
    oss_access_key_secret: str = ""
    oss_internal_endpoint: str = ""  # backend upload, e.g., oss-cn-beijing-internal.aliyuncs.com
    oss_external_endpoint: str = ""  # signed URLs for frontend, e.g., oss-cn-beijing.aliyuncs.com
    oss_audio_prefix: str = "easy-lessons/audio/"
    oss_signed_url_expire_seconds: int = 900  # 15 minutes

    # --- Timezone ---
    default_timezone: str = "Asia/Shanghai"

    # --- Auth (JWT) ---
    secret_key: str = "change-me-in-production"
    access_token_expire_minutes: int = 30
    refresh_token_expire_days: int = 30
    algorithm: str = "HS256"

    registration_enabled: bool = False

    # --- Guided Outline (AI 引导式创建草稿清理) ---
    guided_draft_abandoned_retention_days: int = 1  # 已放弃草稿保留天数
    guided_draft_committed_retention_days: int = 7  # 已提交草稿保留天数(便于排查)
    guided_draft_idle_expire_days: int = 30  # active 草稿闲置超过此天数则清理

    # --- Guided File Materials (引导式创建上传的学习素材) ---
    guided_file_max_bytes: int = 10 * 1024 * 1024  # 单文件大小上限 (10MB)
    material_processing_enabled: bool = True
    material_max_cells: int = 100_000
    material_context_chars: int = 18_000
    guided_files_max_per_draft: int = 10  # 单草稿(会话)文件数上限
    guided_file_extract_max_chars: int = 300_000  # 单文件文本提取字符上限(超出截断并标注)
    guided_file_section_chars: int = 2500  # read_file_section 的分节目标字符数
    guided_file_digest_chunk_chars: int = 24_000  # 消化分段摘要的单段字符数
    guided_file_digest_max_chunks: int = 12  # 进入消化摘要的分段上限(成本护栏)
    guided_file_process_timeout_seconds: int = 300  # 单文件"提取+消化"墙钟上限
    guided_file_oss_prefix: str = "guided-files/"  # OSS 存储前缀(本地模式忽略)

    # --- CORS ---
    cors_origins: list[str] = ["http://localhost:5173", "https://localhost"]

    # --- Logging ---
    log_level: str = "INFO"
    log_dir: str = "./logs"
    log_max_bytes: int = 10_485_760  # 10 MB
    log_backup_count: int = 5

    def validate_auth_config(self) -> None:
        if self.app_environment == "production" and (
            self.secret_key == "change-me-in-production" or len(self.secret_key.encode()) < 32
        ):
            raise ValueError("生产环境需要至少 32 字节的独立 JWT 签名密钥")


@lru_cache
def get_settings() -> Settings:
    """缓存的配置单例，首次加载后复用。"""
    return Settings()
