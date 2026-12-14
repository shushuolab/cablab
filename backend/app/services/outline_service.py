"""大纲（Outline）模块业务逻辑。

提供大纲的 AI 生成(AI 引导式创建复用)与生命周期管理功能。
"""

import asyncio
import json
import logging
import re
from datetime import timedelta
from uuid import UUID

from sqlalchemy import case, delete, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import now as clock_now
from app.models.dispute import Dispute
from app.models.easy_lesson import EasyLesson
from app.models.knowledge_point import KnowledgePoint
from app.models.lesson_reservation import LessonReservation
from app.models.outline import Outline
from app.models.plan import Plan
from app.models.question import Question
from app.models.response import Response
from app.models.review_schedule import ReviewSchedule
from app.models.session import Session
from app.models.user import User
from app.prompts.outline_prompts import (
    CHAPTER_KP_GENERATION_SYSTEM_PROMPT,
    DEPTH_DIALOGUE_SYSTEM_PROMPT,
    OUTLINE_SKELETON_SYSTEM_PROMPT,
)
from app.schemas.ai_response import (
    ChapterKPGenerationResponse,
    ChapterSkeletonResponse,
    DepthDialogueResponse,
)
from app.schemas.outline import (
    ChapterGenerationStatus,
    ChapterGenerationStatusItem,
    DepthOptionResponse,
    KnowledgePointResponse,
    KnowledgePointStats,
    LearningSummaryItem,
    MasteryTag,
    OutlineLearningSummaryResponse,
    OutlineResponse,
    OutlineStatus,
    OutlineSummaryResponse,
    QuestionContextResponse,
)
from app.services.agent_runner import AgentError, AgentRunner
from app.services.ai_call import AIResponseError, resolve_and_call_ai_json, strip_json_fence
from app.services.depth_context import compute_depth_label
from app.services.model_resolver import resolve_ai_call
from app.services.voice_chat_service import delete_voice_chat_data_by_outline
from app.services.web_tools import register_web_tools

logger = logging.getLogger(__name__)

# --- 章节知识点生成 Agent 预算 ---
# 引导式创建的章节 KP 生成走 AgentRunner(web_search/web_fetch 工具), 后台任务
# 无前端同步窗口, 预算比出题 Agent(4)宽: 典型研究流 = 1-2 轮搜索 + 2-4 轮抓取
# + 收尾, 留 2 轮 JSON 驳回余量。request_timeout 只约束单次模型调用, MCP 工具
# 耗时(搜索 15s/抓取 20s)在其外, 故另设整循环墙钟硬上限; 超时/循环失败映射
# AIResponseError, 由章节 worker 走既有的 failed + 重试按钮路径。
#
# 流式调用的 request_timeout 限制读取响应时的空闲时间，阻塞调用需要等待完整响应。
# 阻塞模式使用较长的时限，为生成完整的章节 JSON 留出时间。SDK 重试也受整轮时限约束。
_CHAPTER_KP_AGENT_MAX_ITERATIONS = 15
_CHAPTER_KP_AGENT_REQUEST_TIMEOUT_STREAM = 25.0
_CHAPTER_KP_AGENT_REQUEST_TIMEOUT_BLOCKING = 90.0
_CHAPTER_KP_AGENT_WALL_TIMEOUT = 300.0

# 从工具结果文本提取 http(s) URL (seen-URL 过滤: 模型编造的链接一律丢弃)
_URL_RE = re.compile(r"https?://[^\s)\]}>\"'，。;；]+")

# 按事件循环隔离的锁与信号量，避免测试/不同循环间绑定错误
_loop_locks: dict[str, dict[asyncio.AbstractEventLoop, asyncio.Lock]] = {}


def _get_loop_lock(name: str) -> asyncio.Lock:
    """获取绑定到当前事件循环的锁。"""
    loop = asyncio.get_running_loop()
    locks = _loop_locks.setdefault(name, {})
    if loop not in locks:
        locks[loop] = asyncio.Lock()
    return locks[loop]


async def generate_depth_dialogue(
    db: AsyncSession, user_id: UUID, domain: str, enable_search: bool = False
) -> list[DepthOptionResponse]:
    """调用实例 LLM 生成某领域的深度选项描述。

    enable_search: 是否启用联网搜索(百炼平台自动检索注入)。默认关闭;
    AI 引导式创建路径显式开启。
    """
    logger.info("生成深度选项: domain=%s", domain)
    prompt = DEPTH_DIALOGUE_SYSTEM_PROMPT.format(domain=domain)
    data = await resolve_and_call_ai_json(
        db=db,
        user_id=user_id,
        function_point="outline_depth_dialogue",
        messages=[{"role": "system", "content": prompt}],
        schema=DepthDialogueResponse,
        temperature=0.7,
        enable_search=enable_search,
    )
    return data.options


async def generate_outline_skeleton(
    db: AsyncSession,
    user_id: UUID,
    domain: str,
    depth_context: str,
    enable_search: bool = False,
    learner_context: str = "",
    file_context: str = "",
    material_draft_id: UUID | None = None,
) -> list[dict]:
    """调用实例 LLM 生成章节骨架（仅章节标题和描述，不含知识点）。

    depth_context: 所选深度档位的富化文本(services/depth_context.format_depth_context
    产出, 派发点计算一次); 无选项缓存时退化为裸 slug。
    enable_search: 联网搜索开关, 语义同 generate_depth_dialogue(引导式创建开启)。
    learner_context: 引导式创建的学习者上下文注入块(common.render_learner_context_block
    产出, 含 AI 备注与风格偏好); 空串时 prompt 与无此参数逐字节一致。
    file_context: 引导式创建的文件素材注入块(common.render_file_context_block 产出);
    空串时 prompt 与无此参数逐字节一致。
    """
    logger.info("生成大纲骨架: domain=%s, depth=%s", domain, depth_context)
    prompt = OUTLINE_SKELETON_SYSTEM_PROMPT.format(
        domain=domain, depth_context=depth_context, learner_context=learner_context, file_context=file_context
    )
    from app.services.material_grounding import draft_evidence, generate_grounded

    evidence = await draft_evidence(db, material_draft_id) if material_draft_id else None
    if evidence:
        data, _ = await generate_grounded(
            db,
            user_id,
            [],
            "outline_skeleton",
            [{"role": "system", "content": prompt}],
            schema=ChapterSkeletonResponse,
            context=evidence,
            temperature=0.7,
        )
        return [{"title": ch.title, "description": ch.description, "children": []} for ch in data.chapters]
    data = await resolve_and_call_ai_json(
        db=db,
        user_id=user_id,
        function_point="outline_skeleton",
        messages=[{"role": "system", "content": prompt}],
        schema=ChapterSkeletonResponse,
        temperature=0.7,
        enable_search=enable_search,
    )
    chapters_json = [
        {"title": chapter.title, "description": chapter.description, "children": []} for chapter in data.chapters
    ]
    logger.info("大纲骨架生成完成: %d 章", len(chapters_json))
    return chapters_json


async def generate_chapter_kps(
    db: AsyncSession,
    user_id: UUID,
    domain: str,
    depth_context: str,
    chapters_json: list[dict],
    chapter_index: int,
    learner_context: str = "",
    file_context: str = "",
    material_draft_id: UUID | None = None,
) -> list[dict]:
    """为单个章节生成知识点列表(引导式创建走小型 Agent 路径)。

    返回的每个 dict 包含: title, description, order_index, question_context,
    references(原样透传模型输出, 规范化由调用方 normalize_reference_links 完成)。

    Agent 路径(镜像 question_generator._run_question_agent): 注册 web_search /
    web_fetch 工具, 学习者上下文含来源约束或主题需要事实依据时模型自主检索并为
    KP 附带参考链接; 无需研究时零工具调用直接作答(延迟与旧单发路径一致)。
    同一函数点 outline_chapter_kps; 工具联网替代平台级 enable_search(不再传)。
    沉默即完成: completion_check 校验最终正文为合法 ChapterKPGenerationResponse
    JSON。AgentRunner 路径没有 response_format=json_object, 靠 prompt 纪律 +
    驳回重跑(至多 2 轮)补偿 — 与出题 Agent 相同的已验证取舍。

    learner_context: 语义同 generate_outline_skeleton。
    file_context: 语义同 generate_outline_skeleton。

    Raises:
        AIResponseError: Agent 循环失败/超时或最终正文无法解析。
    """
    chapter = chapters_json[chapter_index]
    full_skeleton_text = "\n".join(f"{i + 1}. {ch['title']}：{ch['description']}" for i, ch in enumerate(chapters_json))
    prompt = CHAPTER_KP_GENERATION_SYSTEM_PROMPT.format(
        domain=domain,
        depth_context=depth_context,
        learner_context=learner_context,
        file_context=file_context,
        full_skeleton_text=full_skeleton_text,
        chapter_index=chapter_index,
        chapter_title=chapter["title"],
        chapter_description=chapter["description"],
    )
    data = await _run_chapter_kp_agent(db, user_id, prompt, material_draft_id=material_draft_id)
    kps: list[dict] = []
    for kp_idx, kp in enumerate(data.knowledge_points):
        qc = kp.question_context
        kps.append(
            {
                "title": kp.title,
                "description": kp.description,
                "order_index": kp_idx,
                "question_context": {
                    "core_concepts": qc.get("core_concepts", []),
                    "key_terms": qc.get("key_terms", []),
                    "common_misconceptions": qc.get("common_misconceptions", []),
                },
                "references": [r.model_dump() for r in kp.references],
                "material_references": kp.material_references,
            }
        )
    logger.info("章节知识点生成完成: chapter=%d, kps=%d", chapter_index, len(kps))
    return kps


def _parse_chapter_kp_response(text: str) -> ChapterKPGenerationResponse:
    """解析章节 KP Agent 最终正文; 解析/校验失败抛异常(契约同系统提示的 JSON 结构)。"""
    raw = strip_json_fence(text)
    if not raw:
        msg = "empty response"
        raise ValueError(msg)
    return ChapterKPGenerationResponse.model_validate(json.loads(raw))


async def _run_chapter_kp_agent(
    db: AsyncSession, user_id: UUID, prompt: str, *, material_draft_id: UUID | None = None
) -> ChapterKPGenerationResponse:
    """章节知识点生成的 Agent 路径(镜像 question_generator._run_question_agent)。

    额外机制(防编造链接, 两层):
    - seen-URL 收集: 经 register_fn 包装 web 工具 handler, 收集工具结果文本中出现的
      URL 与 web_fetch 入参; completion_check 校验 references 全部落在集合内,
      否则驳回重跑(迫使模型真的检索或放弃引用 — 生产实测模型会跳过工具直接
      输出"记得"的官方文档 URL, 静默过滤只会得到零链接)。
    - 终局过滤: 驳回预算(2 轮)耗尽后 AgentRunner 接受产物, 兜底把仍不在 seen
      集合的链接丢弃(未调工具时集合为空 -> references 全滤, 语义正确)。
    - 墙钟硬上限: MCP 工具耗时在 request_timeout 之外, asyncio.timeout 兜底防
      病态循环长时间占用 guided_ai 信号量槽。
    - 不登记 agent_activity: 并发章节 worker 会互相覆盖注册表条目, 且生成期间
      前端展示的是章节卡片 spinner, 不轮询 activity。
    """
    resolved = await resolve_ai_call(
        db=db,
        user_id=user_id,
        function_point="outline_chapter_kps",
        temperature=0.7,
    )
    research_calls = {"web_search": 0, "web_fetch": 0}
    research_limits = {"web_search": 2, "web_fetch": 4}
    runner = AgentRunner(
        client=resolved.client,
        model=resolved.model,
        user_profile_block=getattr(resolved, "user_profile_block", ""),
        enable_thinking=resolved.enable_thinking,
        # 百炼平台 thinking 模式要求流式输出: stream 跟随 enable_thinking
        stream=resolved.enable_thinking,
        # 工具联网(web_search/web_fetch)替代平台级搜索, 检索行为由模型显式决策
        enable_search=False,
        # 流式=块间空闲超时(短), 阻塞=单次完整生成总时限(长) — 见常量处注释
        request_timeout=(
            _CHAPTER_KP_AGENT_REQUEST_TIMEOUT_STREAM
            if resolved.enable_thinking
            else _CHAPTER_KP_AGENT_REQUEST_TIMEOUT_BLOCKING
        ),
        tool_available=lambda name: research_calls.get(name, 0) < research_limits.get(name, 1),
    )

    seen_urls: set[str] = set()

    def _capturing_register(name: str, description: str, parameters, handler) -> None:
        async def wrapped(params) -> str:
            research_calls[name] = research_calls.get(name, 0) + 1
            if name == "web_fetch":
                url = str(getattr(params, "url", "") or "").strip()
                if url:
                    seen_urls.add(url)
            result = await handler(params)
            seen_urls.update(_URL_RE.findall(result or ""))
            return result

        runner.register_tool(name, description, parameters, wrapped)

    register_web_tools(runner, include_search=True, register_fn=_capturing_register)

    from app.services.material_grounding import configure_agent, draft_evidence

    evidence = await draft_evidence(db, material_draft_id) if material_draft_id else None
    if evidence:
        await configure_agent(runner, db, user_id, [], context=evidence, output=lambda: parsed)
        prompt += "\nFor each knowledge point, include material_references: actual saved evidence reference IDs supporting its targets. In materials mode every point needs source coverage. Do not expand the selected material scope."
    parsed: ChapterKPGenerationResponse | None = None

    async def completion_check(final_text: str) -> list[str] | None:
        nonlocal parsed
        try:
            candidate = _parse_chapter_kp_response(final_text)
        except Exception as e:
            parsed = None
            logger.warning("章节 KP Agent 最终回复 JSON 校验失败, 驳回重跑: %s", e)
            return [
                "The final reply must be a single JSON object exactly matching the structure in "
                'the system prompt: {"knowledge_points": [{"title": ..., "description": ..., '
                '"question_context": {"core_concepts": [...], "key_terms": [...], '
                '"common_misconceptions": [...]}, "references": [{"url": ..., "note": ...}]}]}, '
                f"with no tool calls, no markdown fences and no extra text. Last error: {e}"
            ]
        if evidence:
            invalid = [
                kp.title
                for kp in candidate.knowledge_points
                if set(kp.material_references) - evidence.observed
                or (evidence.restricted and not kp.material_references)
            ]
            if invalid:
                return ["请读取依据，并为这些知识点提供真实 material_references：" + "、".join(invalid)]
        # 依据校验: references 必须是工具结果中真实出现过的 URL。凭记忆编造的链接
        # 直接驳回(而非静默丢弃), 迫使模型真的去检索或放弃引用 — 生产实测模型会
        # 跳过工具直接输出"记得"的官方文档 URL, 静默过滤只会得到零链接。
        ungrounded = [
            r.url.strip() for kp in candidate.knowledge_points for r in kp.references if r.url.strip() not in seen_urls
        ]
        if ungrounded:
            parsed = None
            logger.warning("章节 KP Agent 输出 %d 条无依据链接, 驳回重跑: %s", len(ungrounded), ungrounded[:3])
            return [
                f"{len(ungrounded)} reference URL(s) (e.g. {ungrounded[0]}) never appeared in any "
                "tool result — they look recalled from memory and are unusable. Either call "
                "web_search / web_fetch NOW to ground your references in real pages (required when "
                "the learner context demands specific sources), or output an empty references list "
                "for every knowledge point. Then reply again with the complete JSON object."
            ]
        parsed = candidate
        return None

    try:
        async with asyncio.timeout(_CHAPTER_KP_AGENT_WALL_TIMEOUT):
            result = await runner.run(
                messages=[{"role": "system", "content": prompt}],
                max_iterations=_CHAPTER_KP_AGENT_MAX_ITERATIONS,
                temperature=resolved.temperature,
                completion_check=completion_check,
                max_completion_rounds=2,
            )
    except TimeoutError as e:
        logger.error("章节 KP Agent 整循环超时(%.0fs): user=%s", _CHAPTER_KP_AGENT_WALL_TIMEOUT, user_id)
        raise AIResponseError("章节知识点生成超时, 请点击重试。") from e
    except AgentError as e:
        logger.error("章节 KP Agent 循环失败: user=%s, %s", user_id, e)
        raise AIResponseError(f"章节知识点 AI 调用失败: {e}") from e

    if parsed is None:
        # completion_check 注入轮数耗尽后仍可能沉默通过, 兜底再解析一次
        try:
            parsed = _parse_chapter_kp_response(result.final_text)
        except Exception as e:
            logger.error("章节 KP Agent 最终回复解析失败: user=%s, %s", user_id, e)
            raise AIResponseError(f"章节知识点 AI 响应格式不合法: {e}") from e

    # seen-URL 过滤: 只保留工具结果中真实出现过/实际抓取过的链接
    for kp in parsed.knowledge_points:
        if kp.references:
            before = len(kp.references)
            kp.references = [r for r in kp.references if r.url.strip() in seen_urls]
            dropped = before - len(kp.references)
            if dropped:
                logger.warning("章节 KP Agent 丢弃未在工具结果中出现的链接: %d 条", dropped)
    return parsed


def serialize_depth_options(options: list[DepthOptionResponse] | list[dict]) -> list[dict]:
    """将深度选项序列化为可持久化的 JSON 列表（兼容测试 mock 返回的 dict）。"""
    return [
        opt.model_dump(mode="json")
        if isinstance(opt, DepthOptionResponse)
        else DepthOptionResponse.model_validate(opt).model_dump(mode="json")
        for opt in options
    ]


# ---------------------------------------------------------------------------
# CRUD 辅助
# ---------------------------------------------------------------------------


async def get_outline_with_kps(db: AsyncSession, outline_id: UUID) -> Outline | None:
    """获取单个大纲（不含知识点列表，仅大纲本身）。"""
    result = await db.execute(select(Outline).where(Outline.id == outline_id))
    return result.scalar_one_or_none()


async def get_kps_for_outline(db: AsyncSession, outline_id: UUID) -> list[KnowledgePoint]:
    """获取大纲下所有知识点，按章节和位置排序。"""
    result = await db.execute(
        select(KnowledgePoint)
        .where(KnowledgePoint.outline_id == outline_id, KnowledgePoint.removed_at.is_(None))
        .order_by(KnowledgePoint.chapter_index, KnowledgePoint.order_index)
    )
    return list(result.scalars().all())


async def list_outlines_for_user(db: AsyncSession, user_id: UUID) -> list[OutlineSummaryResponse]:
    """列出用户的所有大纲摘要（含知识点统计）。"""
    result = await db.execute(select(Outline).where(Outline.user_id == user_id).order_by(Outline.created_at.desc()))
    outlines = list(result.scalars().all())

    summaries = []
    for outline in outlines:
        kps = await get_kps_for_outline(db, outline.id)
        mastered = sum(1 for kp in kps if kp.mastery_tag == MasteryTag.mastered)
        partial = sum(1 for kp in kps if kp.mastery_tag == MasteryTag.partial)
        unknown = sum(1 for kp in kps if kp.mastery_tag == MasteryTag.unknown)
        # has_answer_records flips on every graded answer (even a failed first
        # answer keeps mastery_tag "unknown"), so it is the reliable signal
        # for "this goal has been studied before".
        answered = sum(1 for kp in kps if kp.has_answer_records)
        summaries.append(
            OutlineSummaryResponse(
                id=outline.id,
                domain=outline.domain,
                depth_type=outline.depth_type,
                depth_label=compute_depth_label(outline.depth_type, outline.depth_options_json),
                status=OutlineStatus(outline.status),
                is_locked=outline.is_locked,
                learning_mode=outline.learning_mode,
                kp_stats=KnowledgePointStats(
                    total=len(kps), mastered=mastered, partial=partial, unknown=unknown, answered=answered
                ),
                created_at=outline.created_at,
                updated_at=outline.updated_at,
            )
        )
    return summaries


def build_outline_response(outline: Outline, kps: list[KnowledgePoint]) -> OutlineResponse:
    """将 Outline ORM 对象及其知识点列表构建为完整响应模型。"""
    kp_map = {str(kp.id): kp for kp in kps}
    kp_responses = [
        KnowledgePointResponse(
            id=kp.id,
            chapter_index=kp.chapter_index,
            title=kp.title,
            description=kp.description,
            mastery_tag=MasteryTag(kp.mastery_tag),
            question_context=QuestionContextResponse(**(kp.question_context or {})),
            order_index=kp.order_index,
            has_answer_records=kp.has_answer_records,
        )
        for kp in kps
    ]

    chapters = []
    for ch in outline.chapters_json:
        children = [UUID(cid) for cid in ch.get("children", []) if cid in kp_map]
        chapters.append(
            {
                "title": ch["title"],
                "description": ch.get("description", ""),
                "children": children,
            }
        )

    generation_status = []
    chapters_raw = outline.chapters_json
    if isinstance(chapters_raw, list):
        # 创建已全面引导式: KP 在 commit 时全部物化, 章节生成状态直接按数据库计算
        for idx, ch in enumerate(chapters_raw):
            children = ch.get("children") or []
            completed = bool(children) and all(cid in kp_map for cid in children)
            generation_status.append(
                ChapterGenerationStatusItem(
                    chapter_index=idx,
                    status=ChapterGenerationStatus.completed if completed else ChapterGenerationStatus.failed,
                    error_message=None if completed else "章节知识点缺失。",
                )
            )

    return OutlineResponse(
        id=outline.id,
        user_id=outline.user_id,
        domain=outline.domain,
        depth_type=outline.depth_type,
        learning_mode=outline.learning_mode,
        depth_label=compute_depth_label(outline.depth_type, outline.depth_options_json),
        chapters_json=chapters,
        status=OutlineStatus(outline.status),
        is_locked=outline.is_locked,
        knowledge_points=kp_responses,
        chapter_generation_status=generation_status,
        created_at=outline.created_at,
        updated_at=outline.updated_at,
    )


# ---------------------------------------------------------------------------
# 编辑与生命周期
# ---------------------------------------------------------------------------


async def pause_outline(db: AsyncSession, outline: Outline) -> Outline:
    """暂停大纲，并冻结所有待复习排期。"""
    if outline.status != OutlineStatus.active:
        msg = "只有进行中的目标可以暂停。"
        raise ValueError(msg)
    outline.status = OutlineStatus.paused
    await db.flush()

    # 冻结该大纲下所有 pending 的复习排期
    await db.execute(
        update(ReviewSchedule)
        .where(ReviewSchedule.outline_id == outline.id)
        .where(ReviewSchedule.status == "pending")
        .values(status="frozen")
    )
    await db.flush()
    logger.info("大纲暂停: outline_id=%s", outline.id)

    await db.refresh(outline)
    return outline


async def resume_outline(db: AsyncSession, outline: Outline) -> Outline:
    """恢复已暂停大纲，逐步释放冻结的复习排期。

    对已过期排期：分散到未来 5 天内；
    对未来排期：直接解冻。
    """
    if outline.status != OutlineStatus.paused:
        msg = "只有已暂停的目标可以恢复。"
        raise ValueError(msg)
    outline.status = OutlineStatus.active
    await db.flush()

    # 解冻复习排期
    rs_result = await db.execute(
        select(ReviewSchedule)
        .where(ReviewSchedule.outline_id == outline.id)
        .where(ReviewSchedule.status == "frozen")
        .order_by(ReviewSchedule.next_review_at)
    )
    frozen_schedules = list(rs_result.scalars().all())

    now = clock_now()
    overdue = [rs for rs in frozen_schedules if rs.next_review_at <= now]
    future = [rs for rs in frozen_schedules if rs.next_review_at > now]

    # 已过期知识点：分散到最多 5 天内，最过期的优先
    overdue.sort(key=lambda rs: rs.next_review_at)
    spread_days = min(len(overdue), 5) if overdue else 1
    for i, rs in enumerate(overdue):
        rs.status = "pending"
        rs.next_review_at = now + timedelta(days=i % spread_days)

    # 未来知识点：直接解冻
    for rs in future:
        rs.status = "pending"

    await db.flush()
    logger.info(
        "大纲恢复: outline_id=%s, 解冻 %d 个排期(过期%d/未来%d)",
        outline.id,
        len(frozen_schedules),
        len(overdue),
        len(future),
    )
    await db.refresh(outline)
    return outline


async def archive_outline(db: AsyncSession, outline: Outline) -> Outline:
    """归档大纲。"""
    if outline.status == OutlineStatus.archived:
        msg = "目标已归档。"
        raise ValueError(msg)

    outline.status = OutlineStatus.archived
    await db.flush()
    await db.refresh(outline)
    logger.info("大纲归档: outline_id=%s", outline.id)

    return outline


async def get_weakest_kp_for_user(db: AsyncSession, user_id: UUID) -> dict | None:
    """查找用户掌握度最低的知识点（unknown 优先于 partial）。"""
    mastery_order = case(
        (KnowledgePoint.mastery_tag == "unknown", 0),
        (KnowledgePoint.mastery_tag == "partial", 1),
        else_=2,
    )
    result = await db.execute(
        select(
            Outline.id,
            Outline.domain,
            KnowledgePoint.id,
            KnowledgePoint.title,
            KnowledgePoint.description,
        )
        .join(KnowledgePoint, KnowledgePoint.outline_id == Outline.id)
        .where(
            Outline.user_id == user_id,
            Outline.status == "active",
            KnowledgePoint.mastery_tag.in_(["unknown", "partial"]),
            KnowledgePoint.removed_at.is_(None),
        )
        .order_by(mastery_order, KnowledgePoint.chapter_index, KnowledgePoint.order_index)
        .limit(1)
    )
    row = result.first()
    if row is None:
        return None
    return {
        "outline_id": row[0],
        "outline_domain": row[1],
        "kp_id": row[2],
        "kp_title": row[3],
        "kp_description": row[4],
    }


async def delete_outline(db: AsyncSession, outline_id: UUID, user_id: UUID, *, preserve_history: bool = True) -> str:
    """Delete a learning target, retaining questions, answers and listened lessons.

    Historical content is detached from the target with source metadata snapshots.
    Account deletion passes preserve_history=False to remove all content instead.
    Does not commit; the caller owns the transaction.
    """
    # Step 0: Verify ownership & fetch outline
    outline = await db.execute(select(Outline).where(Outline.id == outline_id))
    outline_obj = outline.scalar_one_or_none()
    if outline_obj is None:
        msg = "Outline not found."
        raise ValueError(msg)
    if outline_obj.user_id != user_id:
        msg = "No permission to delete this outline."
        raise ValueError(msg)
    domain = outline_obj.domain
    from app.services.cancel_generation import release_outline

    await release_outline(db, user_id, outline_id)

    from app.services.chat_attachments import purge_outline_objects
    from app.services.learning_materials import purge_workspace_objects

    await purge_workspace_objects(db, outline_id=outline_id)
    await purge_outline_objects(db, outline_id)

    # Snapshot source labels before removing their live learning data.
    kps = (await db.execute(select(KnowledgePoint).where(KnowledgePoint.outline_id == outline_id))).scalars().all()
    title_map = {kp.id: kp.title for kp in kps}
    questions = (await db.execute(select(Question).where(Question.outline_id == outline_id))).scalars().all()
    question_ids = [question.id for question in questions]
    plan_ids = list((await db.execute(select(Plan.id).where(Plan.outline_id == outline_id))).scalars())
    session_ids = list((await db.execute(select(Session.id).where(Session.plan_id.in_(plan_ids)))).scalars())

    if preserve_history:
        for question in questions:
            question.archive_context = {
                "user_id": str(user_id),
                "outline_id": str(outline_id),
                "outline_domain": domain,
                "kp_id": str(question.kp_id),
                "kp_title": title_map.get(question.kp_id, "未知知识点"),
            }
            question.outline_id = None
            question.kp_id = None
        # Keep sessions as ownership anchors for answers and bookmarks.
        if session_ids:
            await db.execute(update(Session).where(Session.id.in_(session_ids)).values(plan_id=None))
    else:
        response_ids = list(
            (
                await db.execute(
                    select(Response.id).where(
                        or_(Response.question_id.in_(question_ids), Response.session_id.in_(session_ids))
                    )
                )
            ).scalars()
        )
        await db.execute(delete(Dispute).where(Dispute.response_id.in_(response_ids)))
        await db.execute(delete(Response).where(Response.id.in_(response_ids)))

    # Retire sessions touching this target, including cross-target review queues,
    # so no in-flight attempt can continue against removed knowledge points.
    affected_sessions = list((await db.execute(select(Session).where(Session.user_id == user_id))).scalars())
    kp_ids = {str(kp.id) for kp in kps}
    for session in affected_sessions:
        if (
            session.id in session_ids
            or kp_ids.intersection(str(kid) for kid in (session.kp_queue or []))
            or session.current_question_id in question_ids
            or session.pre_generated_question_id in question_ids
        ):
            session.current_question_id = None
            session.pre_generated_question_id = None
            session.pre_generation_target_kp_id = None
            session.pre_generation_status = "idle"
            if session.status == "in_progress":
                session.status = "expired"
                session.ended_at = clock_now()
    await db.flush()
    if not preserve_history:
        await db.execute(delete(Session).where(Session.id.in_(session_ids)))
        await db.execute(delete(Question).where(Question.outline_id == outline_id))

    # Step 8.5: Delete LessonReservations (reference kp/lesson, must go before them)
    await db.execute(delete(LessonReservation).where(LessonReservation.outline_id == outline_id))

    # Step 8.6: Delete voice chat sessions + messages (reference kp, must go before them)
    await delete_voice_chat_data_by_outline(db, outline_id)

    # Keep completed listening history and its audio; remove unused lessons.
    lessons = list((await db.execute(select(EasyLesson).where(EasyLesson.outline_id == outline_id))).scalars())
    removed_lesson_ids = []
    for lesson in lessons:
        if (
            preserve_history
            and lesson.status == "ready"
            and (lesson.audio_completed_at is not None or lesson.listened_at is not None)
        ):
            lesson.archive_context = {
                "outline_id": str(outline_id),
                "outline_domain": domain,
                "kp_id": str(lesson.kp_id),
                "kp_titles": {str(kid): title_map.get(kid, "未知知识点") for kid in lesson.effective_kp_ids},
            }
            # Preserve all KP identifiers for multi-topic history and playback.
            lesson.kp_ids = [str(kid) for kid in lesson.effective_kp_ids]
            lesson.kp_id = None
            lesson.outline_id = None
        else:
            removed_lesson_ids.append(lesson.id)
            from app.services.lesson_visual import purge_visual_assets

            await purge_visual_assets(db, lesson)
            if lesson.audio_filename:
                from app.services.storage import get_storage_backend

                storage = get_storage_backend()
                try:
                    await storage.delete(lesson.audio_filename)
                    await storage.delete(f"{lesson.audio_filename}.done")
                except Exception:
                    logger.warning("Failed to delete easy lesson audio: %s", lesson.id, exc_info=True)
    await db.flush()
    from app.services.chat_attachments import purge_lesson_files

    await purge_lesson_files(db, removed_lesson_ids)
    await db.execute(delete(EasyLesson).where(EasyLesson.id.in_(removed_lesson_ids)))

    # Step 10: Delete ReviewSchedules
    await db.execute(delete(ReviewSchedule).where(ReviewSchedule.outline_id == outline_id))

    # Step 11: Delete Plans
    if plan_ids:
        await db.execute(delete(Plan).where(Plan.id.in_(plan_ids)))

    # Step 12: Delete KnowledgePoints
    await db.execute(delete(KnowledgePoint).where(KnowledgePoint.outline_id == outline_id))

    # Step 13: Nullify User.active_outline_id if it points to this outline
    await db.execute(update(User).where(User.active_outline_id == outline_id).values(active_outline_id=None))

    # Step 14: Delete the Outline itself
    from app.models.guided_outline import GuidedOutlineDraft

    await db.execute(delete(GuidedOutlineDraft).where(GuidedOutlineDraft.committed_outline_id == outline_id))
    await db.execute(delete(Outline).where(Outline.id == outline_id))

    logger.info("Outline deleted: outline_id=%s, domain=%s, user=%s", outline_id, domain, user_id)
    return domain


async def get_learning_summaries(db: AsyncSession, outline: Outline) -> OutlineLearningSummaryResponse:
    """批量读取目标当前小结，保留更新中或失败时的上次成功正文。"""
    from app.models.kp_snapshot import KpLearningSnapshot

    kps = await get_kps_for_outline(db, outline.id)
    rows = await db.execute(
        select(KpLearningSnapshot).where(
            KpLearningSnapshot.user_id == outline.user_id,
            KpLearningSnapshot.kp_id.in_([kp.id for kp in kps]),
        )
    )
    snapshots = {row.kp_id: row for row in rows.scalars()}
    chapters = outline.chapters_json or []
    items = []
    for kp in kps:
        snap = snapshots.get(kp.id)
        summary = ((snap.summary or "").strip() or None) if snap else None
        processing = bool(
            snap
            and snap.summary_status != "failed"
            and (snap.merge_pending or snap.summary_status in ("pending", "generating"))
        )
        status = "ready" if summary else "empty"
        if not summary and processing:
            status = "processing"
        elif not summary and snap and snap.summary_status == "failed":
            status = "failed"
        chapter = chapters[kp.chapter_index] if 0 <= kp.chapter_index < len(chapters) else {}
        items.append(
            LearningSummaryItem(
                kp_id=kp.id,
                title=kp.title,
                chapter_index=kp.chapter_index,
                chapter_title=chapter.get("title"),
                summary=summary,
                status=status,
                updating=processing,
                record_updated_at=snap.updated_at if snap else None,
            )
        )
    return OutlineLearningSummaryResponse(outline_id=outline.id, domain=outline.domain, items=items)
