"""管理知识卡的生成、重试和已保存内容。"""

import asyncio
import logging
import random
import re
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import now as clock_now
from app.core.config import get_settings
from app.models.knowledge_card import KpKnowledgeCard
from app.models.knowledge_point import KnowledgePoint
from app.models.outline import Outline
from app.prompts.knowledge_card_prompts import KNOWLEDGE_CARD_GENERATION_PROMPT
from app.schemas.ai_response import KnowledgeCardAIResponse
from app.services.agent_activity import clear_activity, make_activity_key, mark_tool_start
from app.services.agent_runner import AgentError, AgentRunner
from app.services.ai_call import AIResponseError
from app.services.card_research import CardResearchBudget
from app.services.depth_context import format_depth_context
from app.services.generation_jobs import generation_jobs
from app.services.kp_references import build_reference_links_block
from app.services.learning_preferences import build_preference_block
from app.services.model_resolver import resolve_ai_call
from app.services.task_guard import worker_action
from app.services.web_tools import register_web_tools

logger = logging.getLogger(__name__)

# 处理中的状态集合 (恢复扫描共用; ready 之外的处理中行一律可重派发, 兼容旧版 failed 行)
PROCESSING_STATUSES = ("pending", "generating")

_QUESTION_CONTEXT_LABELS = (
    ("core_concepts", "Core concepts"),
    ("key_terms", "Key terms"),
    ("common_misconceptions", "Common misconceptions"),
)

# Agent 预算 (镜像 question_generator._run_question_agent / 章节 KP Agent)
_CARD_AGENT_MAX_ITERATIONS = 14
_CARD_AGENT_REQUEST_TIMEOUT_STREAM = 25.0
_CARD_AGENT_REQUEST_TIMEOUT_BLOCKING = 90.0

# 三次制作尝试之间的退避（秒），带 ±20% jitter。
_BACKOFF_SECONDS = (30, 120, 600, 1800, 3600)

# 从工具结果文本提取 http(s) URL (seen-URL 过滤: 模型编造的链接一律驳回/剥离)
_URL_RE = re.compile(r"https?://[^\s)\]}>\"'，。;；]+")
# markdown 链接 [text](url)
_MD_LINK_RE = re.compile(r"\[([^\]]*)\]\((https?://[^)\s]+)\)")
# 剥离 URL 后只剩 bullet 标记的空行
_BARE_BULLET_RE = re.compile(r"^\s*[-*+•]\s*$")


# ---------------------------------------------------------------------------
# 任务注册表 (进程内; 重启后启动清扫/读时恢复兜底重派发)
# ---------------------------------------------------------------------------

_card_tasks: dict[UUID, set[asyncio.Task]] = {}


def _spawn_card_task(kp_id: UUID, coro) -> asyncio.Task:
    task = asyncio.create_task(coro)
    _card_tasks.setdefault(kp_id, set()).add(task)
    task.add_done_callback(_card_tasks.setdefault(kp_id, set()).discard)
    return task


def has_live_card_task(kp_id: UUID) -> bool:
    """该 KP 是否有在途生成任务 (同步读, 单事件循环内安全)。"""
    return bool(_card_tasks.get(kp_id))


def dispatch_card_generation(card_id: UUID, kp_id: UUID, user_id: UUID) -> None:
    """卡片行落库 (commit 后) 派发后台生成任务。"""
    _spawn_card_task(kp_id, _generate_card_worker(card_id, kp_id, user_id))


# ---------------------------------------------------------------------------
# 读取 / 恢复 / 触发
# ---------------------------------------------------------------------------


async def get_card_row(db: AsyncSession, kp_id: UUID) -> KpKnowledgeCard | None:
    result = await db.execute(select(KpKnowledgeCard).where(KpKnowledgeCard.kp_id == kp_id))
    return result.scalars().first()


async def recover_stale_cards(db: AsyncSession, kp_id: UUID) -> bool:
    """读时恢复: 处理中但无在途任务的行重置 pending (返回 True 供路由 commit 后重派发)。

    只修改 ORM 不 commit (与 get_db 请求尾提交解耦 — 路由须在 dispatch 前显式 commit,
    防 worker 独立会话读到旧状态空转)。ready 行不动; 旧版 failed 行一并复活。
    """
    row = await get_card_row(db, kp_id)
    if row is None or has_live_card_task(kp_id) or row.status not in PROCESSING_STATUSES:
        return False
    from app.services.task_guard import action_running

    if await action_running("knowledge-card", row.id):
        return False
    await generation_jobs.lock(db, row.user_id)
    await db.refresh(row, with_for_update=True)
    if row.status not in PROCESSING_STATUSES or await action_running("knowledge-card", row.id):
        return False
    operations = await generation_jobs.resource_operations(db, row.user_id, f"knowledge-card:{row.id}:{row.revision}")
    if any(operation.status == "reserved" for operation in operations):
        row.status = "pending"
    elif row.card_json and any(operation.status == "settled" for operation in operations):
        row.status = "ready"
    else:
        row.status = "failed"
        row.error_message = "制作已中断，可以重新生成"
    return True


async def recover_all_stale_cards() -> None:
    """只恢复仍有预留且没有其他进程执行的卡片，已完成内容直接恢复显示。"""
    from app.core.database import async_session_factory

    async with async_session_factory() as db:
        identities = list(
            await db.scalars(select(KpKnowledgeCard.kp_id).where(KpKnowledgeCard.status.in_(PROCESSING_STATUSES)))
        )
    for kp_id in identities:
        async with async_session_factory() as db:
            changed = await recover_stale_cards(db, kp_id)
            row = await get_card_row(db, kp_id)
            await db.commit()
            if changed and row is not None and row.status == "pending":
                dispatch_card_generation(row.id, kp_id, row.user_id)


async def start_or_retry_generation(db: AsyncSession, kp_id: UUID, user_id: UUID) -> KpKnowledgeCard:
    """首次触发与重试合一; 路由 commit 后按 has_live_card_task 决定是否派发。

    Raises:
        ValueError: 卡片已 ready (路由映射 409)。
    """
    await generation_jobs.lock(db, user_id)
    row = await get_card_row(db, kp_id)
    if row is None:
        row = KpKnowledgeCard(kp_id=kp_id, user_id=user_id, status="pending")
        db.add(row)
        await db.flush()
        await db.refresh(row)
    if row.status == "ready":
        raise ValueError("知识卡已生成。")
    if row.status == "failed":
        row.status = "pending"
        row.attempts = 0
        row.error_message = None
    await generation_jobs.reserve_attempt(db, user_id, "knowledge_card", f"knowledge-card:{row.id}:{row.revision}")
    await db.flush()
    return row


# ---------------------------------------------------------------------------
# 生成素材与产物规范化
# ---------------------------------------------------------------------------


def render_question_context(question_context: dict | None) -> str:
    """KP 结构化教学笔记渲染 (空安全)。"""
    if not question_context:
        return "(none)"
    lines = []
    for key, label in _QUESTION_CONTEXT_LABELS:
        items = question_context.get(key) or []
        if items:
            lines.append(f"{label}: " + "; ".join(str(i) for i in items))
    return "\n".join(lines) or "(none)"


def chapter_title_of(outline: Outline | None, kp: KnowledgePoint) -> str:
    """KP 所属章节标题 (chapters_json 按 chapter_index 取, 防御性空安全)。"""
    chapters = (outline.chapters_json or []) if outline else []
    chapter = chapters[kp.chapter_index] if 0 <= kp.chapter_index < len(chapters) else None
    return (chapter or {}).get("title", "") if isinstance(chapter, dict) else ""


def curated_urls_of(kp: KnowledgePoint) -> set[str]:
    """KP 策展参考链接 URL 集合 (上游引导创建已验证, 预置进 seen 集合免检索引用)。"""
    return {
        str(item.get("url", "")).strip()
        for item in (kp.reference_links or [])
        if isinstance(item, dict) and str(item.get("url", "")).strip()
    }


async def build_generation_prompt(db: AsyncSession, kp: KnowledgePoint, user_id: UUID) -> str:
    """组装知识卡生成 system prompt (注入块全部复用现成空安全函数)。"""
    outline = await db.get(Outline, kp.outline_id)
    chapter_title = chapter_title_of(outline, kp)
    depth_context = format_depth_context(
        outline.depth_type if outline else None,
        outline.depth_options_json if outline else None,
    )
    preference_block = await build_preference_block(db, user_id, kp.id)
    reference_block = await build_reference_links_block(db, user_id, kp.id)
    return KNOWLEDGE_CARD_GENERATION_PROMPT.format(
        kp_title=kp.title,
        kp_description=kp.description or "",
        chapter_title=chapter_title or "(untitled chapter)",
        domain=outline.domain if outline else "",
        depth_context=depth_context or "(unspecified depth)",
        question_context=render_question_context(kp.question_context),
        learning_preferences=preference_block or "(none)",
        reference_links=reference_block or "(none)",
    )


def normalize_card(data: KnowledgeCardAIResponse) -> dict:
    """AI 产物规范化：旧版保留讲义；新版保留受控图解和简短概览。

    不做任何截断 — 长度边界由 schema 硬校验 + Agent completion_check 驳回保证,
    截断只会切烂英文长术语 (生产实测 UseContainerSupport -> UseContainerSupp)。
    """
    key_terms: list[str] = []
    for term in data.key_terms:
        t = (term or "").strip()
        if t and t not in key_terms:
            key_terms.append(t)
    sections = []
    for sec in data.sections:
        heading = (sec.heading or "").strip().replace("\n", " ")
        body = (sec.body_markdown or "").strip()
        if heading and body:
            sections.append({"heading": heading, "body_markdown": body})
    if data.version == 1 and len(sections) < 3:
        raise ValueError("知识卡节数不足")
    card = {
        "version": data.version,
        "one_liner": (data.one_liner or "").strip(),
        "key_terms": key_terms,
        "sections": sections,
    }
    if data.version == 2:
        card["diagram"] = data.diagram.model_dump() if data.diagram else None
        card["key_reminder"] = data.key_reminder.strip()
    return card


# ---------------------------------------------------------------------------
# seen-URL 防编造 (镜像 outline_service._run_chapter_kp_agent 两层机制)
# ---------------------------------------------------------------------------


def strip_ungrounded_urls(text: str, seen: set[str]) -> str:
    """剥离未在 seen 集合出现的 URL: markdown 链接降级为纯文本, 裸 URL 删除,
    剥离后只剩 bullet 标记的空行丢弃 (终局降级用, 不失败)。"""
    if not text:
        return text

    def _sub_md(m: re.Match) -> str:
        return m.group(0) if m.group(2).strip() in seen else m.group(1)

    def _sub_bare(m: re.Match) -> str:
        return m.group(0) if m.group(0) in seen else ""

    text = _MD_LINK_RE.sub(_sub_md, text)
    text = _URL_RE.sub(_sub_bare, text)
    lines = [ln for ln in text.split("\n") if not _BARE_BULLET_RE.match(ln)]
    return "\n".join(lines).strip()


def _card_urls(data: KnowledgeCardAIResponse) -> set[str]:
    """提取卡片全部文本字段中的 URL (completion_check 依据校验用)。"""
    urls: set[str] = set()
    urls.update(_URL_RE.findall(data.one_liner or ""))
    for term in data.key_terms:
        urls.update(_URL_RE.findall(term or ""))
    from app.schemas.card_diagram import diagram_texts

    urls.update(_URL_RE.findall(data.key_reminder))
    for text in diagram_texts(data.diagram):
        urls.update(_URL_RE.findall(text))
    for sec in data.sections:
        urls.update(_URL_RE.findall(sec.heading or ""))
        urls.update(_URL_RE.findall(sec.body_markdown or ""))
    return urls


def _strip_card_urls(data: KnowledgeCardAIResponse, seen: set[str]) -> KnowledgeCardAIResponse:
    """驳回预算耗尽后的终局降级: 剥离卡片中无依据 URL (原地修改并返回)。"""
    if data.version == 2:

        def clean(value):
            if isinstance(value, str):
                return strip_ungrounded_urls(value, seen)
            if isinstance(value, list):
                return [clean(item) for item in value]
            if isinstance(value, dict):
                return {key: clean(item) for key, item in value.items()}
            return value

        return KnowledgeCardAIResponse.model_validate(clean(data.model_dump()))
    data.one_liner = strip_ungrounded_urls(data.one_liner, seen)
    data.key_terms = [strip_ungrounded_urls(t, seen) for t in data.key_terms]
    for sec in data.sections:
        sec.heading = strip_ungrounded_urls(sec.heading, seen)
        sec.body_markdown = strip_ungrounded_urls(sec.body_markdown, seen)
    return data


async def _run_card_agent(
    db: AsyncSession,
    user_id: UUID,
    prompt: str,
    *,
    curated_urls: set[str],
    kp_id: UUID | None = None,
) -> KnowledgeCardAIResponse:
    """知识卡生成 Agent 路径 (镜像章节 KP / 出题 Agent; enable_search + web 工具)。

    - 四个受控工具构建 CardDraft，正文不作为产物；所有写入只暂存，成功完工才交 worker 保存。
    - seen-URL 收集: register_fn 包装 web 工具 handler, 收集工具结果文本与
      web_fetch 入参中的 URL, 并预置策展 reference_links URL (上游已验证,
      允许免检索逐字引用); completion_check 发现集合外 URL 直接驳回重跑 —
      生产实测模型会跳过工具凭记忆编 URL, 静默过滤只会得到零链接。
    - 终局降级: 驳回预算 (2 轮) 耗尽后兜底剥离无依据链接 (降级不失败)。
    - 失败抛 AIResponseError, 由 worker 重试环统一接住退避重试。
    - card_generation 独立活动域，首次生成骨架显示资料阶段；不与 card_chat 气泡状态混用。
    """
    from app.services.card_diagram_tools import CARD_TOOL_NAMES, CardDraft

    activity_key = make_activity_key("card_generation", kp_id or user_id)
    research = CardResearchBudget(activity_key)
    draft = CardDraft(on_change=lambda: mark_tool_start(activity_key, "card_writing"))
    resolved = await resolve_ai_call(
        db=db,
        user_id=user_id,
        function_point="knowledge_card_generation",
        temperature=0.4,
    )
    runner = AgentRunner(
        client=resolved.client,
        model=resolved.model,
        user_profile_block=getattr(resolved, "user_profile_block", ""),
        enable_thinking=resolved.enable_thinking,
        # 百炼平台 thinking 模式要求流式输出: stream 跟随 enable_thinking
        stream=resolved.enable_thinking,
        # 只通过有预算的显式工具联网，避免平台隐式搜索绕过次数限制。
        enable_search=False,
        tool_available=research.available,
        abort_on_tool_error=CARD_TOOL_NAMES,
        tool_error_feedback=lambda name, error: f"工具 {name} 参数有误：{error}。请修正后重新调用；尚未保存。",
        max_tool_corrections=2,
        # 流式=块间空闲超时(短), 阻塞=单次完整生成总时限(长) — 镜像章节 KP Agent
        request_timeout=(
            _CARD_AGENT_REQUEST_TIMEOUT_STREAM if resolved.enable_thinking else _CARD_AGENT_REQUEST_TIMEOUT_BLOCKING
        ),
    )

    seen_urls: set[str] = set(curated_urls)

    def _capturing_register(name: str, description: str, parameters, handler) -> None:
        async def wrapped(params) -> str:
            if name == "web_fetch":
                url = str(getattr(params, "url", "") or "").strip()
                if url:
                    seen_urls.add(url)
            result = await handler(params)
            seen_urls.update(_URL_RE.findall(result or ""))
            return result

        runner.register_tool(name, description, parameters, research.wrap(name, wrapped))

    register_web_tools(runner, include_search=True, register_fn=_capturing_register)
    draft.register(runner)

    evidence = None
    if kp_id is not None:
        from app.services.material_grounding import configure_agent

        evidence = await configure_agent(runner, db, user_id, kp_id, output=lambda: draft.build(enforce_length=False))
    parsed: KnowledgeCardAIResponse | None = None
    length_corrections = 0

    async def completion_check(final_text: str) -> list[str] | None:
        nonlocal parsed, length_corrections
        from app.schemas.card_diagram import CARD_BRIEF_TARGET, CARD_TOTAL_TARGET

        try:
            candidate = KnowledgeCardAIResponse.model_validate(draft.build(enforce_length=False))
        except Exception as e:
            parsed = None
            logger.warning("知识卡 Agent 草稿校验失败, 驳回修正: %s", e)
            return [
                f"请使用 set_card_overview / add_steps / add_groups / add_comparison 修复草稿。{e}。"
                "最终正文不会保存为卡片，必须通过工具提交。"
            ]
        brief, total = candidate.text_lengths()
        if (brief > CARD_BRIEF_TARGET or total > CARD_TOTAL_TARGET) and length_corrections < 2:
            length_corrections += 1
            parsed = None
            return [
                f"当前简述 {brief}/{CARD_BRIEF_TARGET} 字符，整卡 {total}/{CARD_TOTAL_TARGET} 字符；请通过工具精简重复表达，这是第{length_corrections}/2次篇幅调整。结构和安全上限仍须满足。"
            ]
        if brief > CARD_BRIEF_TARGET or total > CARD_TOTAL_TARGET:
            logger.info("知识卡篇幅调整两次后按安全上限放行: brief=%d total=%d", brief, total)
        # 依据校验: 卡片中的 URL 必须落在 seen 集合 (策展块或工具结果真实出现过)。
        ungrounded = sorted(u for u in _card_urls(candidate) if u not in seen_urls)
        if ungrounded:
            parsed = None
            logger.warning("知识卡 Agent 输出 %d 条无依据链接, 驳回重跑: %s", len(ungrounded), ungrounded[:3])
            resolution = (
                "Use web_search / web_fetch to verify them, or remove them using the card tools."
                if research.available("web_search")
                else "Research budget is exhausted. Remove the unverified URLs using the card tools; do not search again."
            )
            return [
                f"{len(ungrounded)} URL(s) (e.g. {ungrounded[0]}) never appeared in curated references or tool results. "
                + resolution
                + " Then finish without tool calls."
            ]
        parsed = candidate
        return None

    try:
        await runner.run(
            messages=[{"role": "system", "content": prompt}],
            max_iterations=_CARD_AGENT_MAX_ITERATIONS,
            temperature=resolved.temperature,
            completion_check=completion_check,
            max_completion_rounds=4,
            finalize_on_budget=True,
        )
    except AgentError as e:
        logger.error("知识卡 Agent 循环失败: user=%s, %s", user_id, e)
        raise AIResponseError(f"知识卡 AI 调用失败: {e}") from e
    finally:
        clear_activity(activity_key)

    if parsed is None:
        # completion_check 注入轮数耗尽后仍可能沉默通过, 兜底解析 + 剥离无依据链接
        try:
            parsed = _strip_card_urls(
                KnowledgeCardAIResponse.model_validate(draft.build(enforce_length=False)), seen_urls
            )
        except Exception as e:
            logger.error("知识卡 Agent 最终回复解析失败: user=%s, %s", user_id, e)
            raise AIResponseError(f"知识卡 AI 响应格式不合法: {e}") from e
    logger.info(
        "知识卡工具生成完成: tools=%s, kind=%s, research_calls=%d, length_corrections=%d, chars=%s",
        draft.calls,
        parsed.diagram.kind if parsed.diagram else "text",
        research.used,
        length_corrections,
        parsed.text_lengths(),
    )
    if evidence:
        parsed._material_evidence = evidence.snapshot()
    return parsed


# ---------------------------------------------------------------------------
# worker（最多三次尝试，失败释放本次预留）
# ---------------------------------------------------------------------------


def _backoff_delay(failures: int) -> float:
    """退避时长: 序列封顶 60m, ±20% jitter。"""
    base = _BACKOFF_SECONDS[min(failures - 1, len(_BACKOFF_SECONDS) - 1)] if failures > 0 else _BACKOFF_SECONDS[0]
    return base * random.uniform(0.8, 1.2)


async def _record_attempt_failure(card_id: UUID, message: str) -> None:
    """失败记账 (独立会话: 失败尝试的会话可能已不可用): attempts+1, 回到 pending。"""
    from app.core.database import async_session_factory

    try:
        async with async_session_factory() as db:
            owner = await db.scalar(select(KpKnowledgeCard.user_id).where(KpKnowledgeCard.id == card_id))
            if owner is None:
                return
            await generation_jobs.lock(db, owner)
            row = await db.get(KpKnowledgeCard, card_id)
            if row is None:
                return
            row.attempts += 1
            row.status = "failed" if row.attempts >= 3 else "pending"
            row.error_message = "暂时未能生成，请稍后重试" if row.attempts >= 3 else message
            if row.attempts >= 3:
                await generation_jobs.finish_resource(
                    db, row.user_id, f"knowledge-card:{row.id}:{row.revision}", cancelled=True, failed=True
                )
            await db.commit()
    except Exception:
        logger.exception("知识卡失败记账失败 (下轮重试继续): card=%s", card_id)


async def _generate_card_worker_inner(card_id: UUID, kp_id: UUID, user_id: UUID) -> None:
    """生成重试环: 最多三次尝试；失败后释放预留，用户可主动重试。

    循环开头重读行做存活自检: 行被级联删除 (目标删除/账号注销) 或 KP 不存在
    时静默退出, 不做无谓重试; CancelledError (进程关停) 直接退出, 重启后由
    启动清扫/读时恢复重派发。
    """
    from app.core.database import async_session_factory

    settings = get_settings()
    failures = 0
    activity_key = make_activity_key("card_generation", kp_id)
    while True:
        try:
            async with asyncio.timeout(settings.knowledge_card_process_timeout_seconds):
                async with async_session_factory() as db:
                    row = await db.get(KpKnowledgeCard, card_id, populate_existing=True)
                    if row is None or row.status in ("ready", "failed"):
                        return
                    failures = max(failures, row.attempts)
                    generation_key = f"knowledge-card:{row.id}:{row.revision}"
                    try:
                        await generation_jobs.require_active(db, user_id, generation_key)
                    except Exception:
                        row.status = "failed"
                        row.error_message = "请重新开始生成"
                        await db.commit()
                        return
                    kp = await db.get(KnowledgePoint, kp_id)
                    if kp is None:
                        logger.warning("知识卡所属知识点不存在, 停止重试: kp=%s", kp_id)
                        return
                    initial_revision = row.revision
                    row.status = "generating"
                    mark_tool_start(activity_key, "card_planning")
                    await db.commit()
                    prompt = await build_generation_prompt(db, kp, user_id)
                    data = await _run_card_agent(db, user_id, prompt, curated_urls=curated_urls_of(kp), kp_id=kp_id)
                    card = normalize_card(data)
                    await generation_jobs.lock(db, user_id)
                    await db.refresh(row, with_for_update=True)
                    if row.revision != initial_revision:
                        # A source publication or user edit supersedes this in-flight artifact.
                        await db.rollback()
                        await generation_jobs.finish_resource(db, user_id, generation_key, cancelled=True)
                        await db.commit()
                        return
                    row.evidence_snapshot = data._material_evidence
                    row.card_json = card
                    row.status = "ready"
                    row.generated_at = clock_now()
                    row.error_message = None
                    await generation_jobs.finish_resource(db, user_id, generation_key)
                    await db.commit()
                    logger.info(
                        "知识卡生成完成: kp=%s, sections=%d, terms=%d, 失败重试=%d",
                        kp_id,
                        len(card["sections"]),
                        len(card["key_terms"]),
                        failures,
                    )
                    return
        except asyncio.CancelledError:
            return
        except TimeoutError:
            failures += 1
            logger.warning("知识卡生成超时 (第 %d 次失败): kp=%s", failures, kp_id)
            await _record_attempt_failure(card_id, "知识卡生成超时, 系统自动重试中。")
        except (AIResponseError, ValueError) as e:
            failures += 1
            logger.warning("知识卡生成失败 (第 %d 次): kp=%s, %s", failures, kp_id, e)
            await _record_attempt_failure(card_id, "知识卡生成失败, 系统自动重试中。")
        except Exception:
            failures += 1
            logger.exception("知识卡生成异常 (第 %d 次): kp=%s", failures, kp_id)
            await _record_attempt_failure(card_id, "知识卡生成失败, 系统自动重试中。")
        finally:
            clear_activity(activity_key)
        if failures >= 3:
            return
        delay = _backoff_delay(failures)
        logger.info("知识卡生成将于 %.0f 秒后重试: kp=%s", delay, kp_id)
        try:
            await asyncio.sleep(delay)
        except asyncio.CancelledError:
            return


@worker_action("knowledge-card")
async def _generate_card_worker(card_id: UUID, kp_id: UUID, user_id: UUID) -> None:
    from app.core.database import async_session_factory

    async with async_session_factory() as db:
        row = await db.get(KpKnowledgeCard, card_id)
        if row is None:
            return
        key = f"knowledge-card:{row.id}:{row.revision}"
    async with generation_jobs.active_resource(user_id, key):
        await _generate_card_worker_inner(card_id, kp_id, user_id)
