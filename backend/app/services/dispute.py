"""追问服务 — 多轮 AI 解答。

用户在查看评分结果后，可针对题目和答案进行追问，
AI 以解答者身份帮助用户理解知识点。

上下文与工具:
- system prompt 注入该知识点的学习快照 (kp_snapshot, 滚动更新的唯一摘要,
  经 dispute_context.build_kp_learning_context); 追问轮另注入参考链接块
  (kp_references, 引导式创建沉淀, 问候语轮无工具故不注入)。
- 追问对话轮通过 AgentRunner 为 AI 注册工具, 可按需查询该知识点的原始数据:
  对答如流会话索引与转写全文 / 轻松一课清单与完整文稿; 以及联网工具
  web_search / web_fetch (web_tools, DashScope MCP) 检索最新外部信息,
  参考链接块中的 url 可经 web_fetch 抓取正文。最终回复仍须为
  FollowUpResponse JSON, 由 completion_check 程序校验并驳回重试。
- 对话追加新用户消息时, 既有单项摘要被重置为 pending (等待静默窗口后
  由内容摘要定时任务重新生成, 见 content_summary._run_dispute_summaries)。
"""

import json
import logging
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import now as clock_now
from app.core.database import async_session_factory
from app.models.dispute import Dispute
from app.models.question import Question
from app.models.response import Response
from app.prompts.dispute_prompts import FOLLOW_UP_SYSTEM_PROMPT
from app.schemas.ai_response import FollowUpResponse
from app.services.agent_activity import clear_activity, make_activity_key
from app.services.agent_runner import AgentError, AgentRunner
from app.services.ai_call import AIResponseError, json_schema_response_format, strip_json_fence
from app.services.ai_tracing import traced_resource
from app.services.dispute_context import (
    LessonScriptParams,
    NoParams,
    VoiceChatTranscriptParams,
    build_kp_learning_context,
    list_easy_lessons_text,
    read_easy_lesson_script_text,
)
from app.services.generation_jobs import generation_jobs
from app.services.history import build_kp_review_context
from app.services.lesson_learner_context import (
    list_voice_chats_text,
    read_voice_chat_transcript_text,
)
from app.services.model_resolver import resolve_ai_call
from app.services.web_tools import register_web_tools
from app.utils.question_answers import format_answer
from app.utils.question_content import question_context_text

logger = logging.getLogger(__name__)


def _prompt_answers(question: Question | None, response: Response | None) -> tuple[str, str]:
    """取注入 prompt 的标准答案与用户答案; 判断题映射为中文展示值 (模型不见裸 true/false)。"""
    if question is None:
        return "未作答", "未作答"
    return (
        format_answer(question.type, question.content_json, question.standard_answer),
        format_answer(question.type, question.content_json, response.user_answer if response else None),
    )


# --- 追问 Agent (工具轮) 预算 ---
# 查询、结构化作答及格式纠错共享六轮预算。25 秒超时仅用于单次模型请求。
_DISPUTE_AGENT_MAX_ITERATIONS = 6
_DISPUTE_AGENT_REQUEST_TIMEOUT = 25.0
_DISPUTE_TEMPERATURE = 0.3


def _mark_dispute_summary_stale(dispute: Dispute) -> None:
    """新用户消息使既有单项摘要过期: 重置为 pending 等待重新生成。

    用户可从答题历史随时重入同一题目的问一问对话, 摘要必须反映最新对话。
    attempts 一并清零 (新对话内容 = 全新的重试预算)。generating 中的记录
    不在此重置 — 由调度器生成后的 updated_at 复核兜底
    (content_summary._run_dispute_summaries)。
    """
    if dispute.summary_status in ("ready", "skipped", "failed"):
        dispute.summary_status = "pending"
        dispute.summary_attempts = 0


async def get_dispute_by_response(db: AsyncSession, response_id: UUID) -> Dispute | None:
    """根据 response_id 查找已有的追问记录。"""
    result = await db.execute(
        select(Dispute).where(Dispute.response_id == response_id).order_by(Dispute.created_at.desc())
    )
    return result.scalar_one_or_none()


async def create_dispute(
    db: AsyncSession,
    response_id: UUID,
) -> Dispute:
    """创建空的追问记录（不调用 AI，问候语由 generate_greeting 异步生成）。"""
    logger.info("创建追问记录: response_id=%s", response_id)

    # 验证答题记录存在
    r_result = await db.execute(select(Response).where(Response.id == response_id))
    response = r_result.scalar_one_or_none()
    if response is None:
        msg = "答题记录不存在。"
        raise ValueError(msg)

    # 创建空的追问记录
    dispute = Dispute(
        id=uuid4(),
        response_id=response_id,
        dialogue_json=[],
    )
    db.add(dispute)
    await db.flush()
    await db.refresh(dispute)
    logger.info("追问记录创建完成: dispute_id=%s", dispute.id)
    return dispute


@traced_resource("dispute", "dispute_id")
async def generate_greeting(
    db: AsyncSession,
    dispute_id: UUID,
    user_id: UUID,
) -> Dispute:
    """为追问记录生成 AI 问候语并追加到对话中。"""
    logger.info("生成追问问候语: dispute_id=%s", dispute_id)

    d_result = await db.execute(
        select(Dispute).where(Dispute.id == dispute_id).execution_options(populate_existing=True)
    )
    dispute = d_result.scalar_one_or_none()
    if dispute is None:
        msg = "追问记录不存在。"
        raise ValueError(msg)

    # 如果已经有问候语（对话非空），直接返回
    if dispute.dialogue_json:
        logger.info("追问记录已有对话，跳过问候生成: dispute_id=%s", dispute_id)
        return dispute

    greeting_text = "关于这道题，你想进一步了解什么？"

    dialogue: list[dict] = list(dispute.dialogue_json or [])
    if greeting_text:
        dialogue.append({"role": "ai", "content": greeting_text, "timestamp": clock_now().isoformat()})

    dispute.dialogue_json = dialogue

    await db.flush()
    await db.refresh(dispute)
    logger.info("追问问候语生成完成: dispute_id=%s", dispute.id)
    return dispute


@traced_resource("dispute", "dispute_id")
async def _chat_dispute(
    db: AsyncSession,
    dispute_id: UUID,
    user_message: str,
    user_id: UUID,
    *,
    attachment_ids: list[str] | None = None,
) -> Dispute:
    """继续追问对话，追加用户消息后请求 AI 解答。"""
    logger.info("继续追问对话: dispute_id=%s", dispute_id)

    d_result = await db.execute(
        select(Dispute).where(Dispute.id == dispute_id).execution_options(populate_existing=True)
    )
    dispute = d_result.scalar_one_or_none()
    if dispute is None:
        msg = "追问记录不存在。"
        raise ValueError(msg)

    # 加载答题记录和题目上下文
    r_result = await db.execute(select(Response).where(Response.id == dispute.response_id))
    response = r_result.scalar_one_or_none()
    q_result = await db.execute(select(Question).where(Question.id == response.question_id))
    question = q_result.scalar_one_or_none()

    # 追加用户消息 (同时使既有单项摘要过期, 静默后由定时任务重新生成)
    dialogue = list(dispute.dialogue_json or [])
    dialogue.append(
        {
            "role": "user",
            "content": user_message,
            "timestamp": clock_now().isoformat(),
            "attachment_ids": attachment_ids,
        }
    )
    _mark_dispute_summary_stale(dispute)

    # 构建 messages: system prompt + 历史对话轮次 + 当前用户消息
    content = question.content_json or {} if question else {}
    kp_id = question.kp_id if question is not None else None
    # 注入该知识点的近期答题历史(排除当前题目, 其内容已在 prompt 中)
    question_history = ""
    kp_learning_context = ""
    if kp_id is not None:
        question_history = await build_kp_review_context(
            db, user_id, kp_id, exclude_response_id=response.id if response else None
        )
        # 注入该知识点的学习快照 (唯一摘要来源) 与参考链接块, 并声明可用工具
        kp_learning_context = await build_kp_learning_context(
            db, user_id, kp_id, include_tools_guide=True, include_reference_links=True
        )
    standard_answer_text, user_answer_text = _prompt_answers(question, response)
    system_prompt = FOLLOW_UP_SYSTEM_PROMPT.format(
        question_stem=question_context_text(content),
        standard_answer=standard_answer_text,
        user_answer=user_answer_text,
        original_grading=json.dumps(response.ai_grading_json or {}, ensure_ascii=False) if response else "{}",
        question_history=question_history,
        kp_learning_context=kp_learning_context,
    )

    messages: list[dict] = [{"role": "system", "content": system_prompt}]
    recent = list(dispute.dialogue_json or [])[-12:]
    while sum(len(m.get("content", "")) for m in recent) > 16000 and len(recent) > 2:
        recent = recent[2:]
    if dispute.summary:
        messages[0]["content"] += "\n此前讨论摘要：" + dispute.summary[:2000]
    for msg in recent:
        role = "assistant" if msg.get("role") == "ai" else "user"
        messages.append({"role": role, "content": msg.get("content", "")})
    # 当前用户消息
    messages.append({"role": "user", "content": user_message})

    data = await _chat_with_kp_tools(db, user_id, kp_id, messages, dispute_id=dispute.id)

    logger.info("追问用户消息: %s", user_message)

    ai_response_text = data.response
    # 某些模型返回的是转义字符（如 \\n），需还原为真正的换行/制表符
    ai_response_text = ai_response_text.replace("\\n", "\n").replace("\\t", "\t")
    logger.info("追问AI回复: %s, off_topic=%s", ai_response_text, data.off_topic)
    ai_msg: dict = {"role": "ai", "content": ai_response_text, "timestamp": clock_now().isoformat()}
    if data.off_topic:
        ai_msg["off_topic"] = True
    dialogue.append(ai_msg)

    # 更新对话
    dispute.dialogue_json = dialogue

    if kp_id is not None and not data.off_topic:
        from app.services.learning import record_exposure

        await record_exposure(db, user_id, kp_id, f"followup:{dispute.id}:{len(dialogue)}")

    await db.flush()
    await db.refresh(dispute)
    return dispute


# ---------------------------------------------------------------------------
# 带知识点查询工具的追问 Agent
# ---------------------------------------------------------------------------


def _strip_code_fence(text: str) -> str:
    """剥离代码围栏(实现已提取到 ai_call.strip_json_fence, 保留旧名兼容测试)。"""
    return strip_json_fence(text)


def _parse_follow_up_json(text: str) -> FollowUpResponse:
    """解析模型最终正文为 FollowUpResponse; 解析/校验失败时抛异常。"""
    raw = _strip_code_fence(text)
    if not raw:
        msg = "empty response"
        raise ValueError(msg)
    return FollowUpResponse.model_validate(json.loads(raw))


async def _chat_with_kp_tools(
    db: AsyncSession,
    user_id: UUID,
    kp_id: UUID | None,
    messages: list[dict],
    *,
    dispute_id: UUID | None = None,
) -> FollowUpResponse:
    """通过 AgentRunner 执行带知识点查询工具的追问轮。

    学员历史工具数据严格限定在 (当前用户, 当前知识点) 范围内, 且只返回原始数据
    (摘要信息看 prompt 中的学习快照):
    - list_voice_chats: 对答如流会话原始索引 (日期/风格/轮数/session_id)
    - read_voice_chat_transcript: 按 session_id 读取语音对话原始转写全文
    - list_easy_lessons: 轻松一课原始清单 (日期/时长/是否已听/lesson_id)
    - read_easy_lesson_script: 按 lesson_id 读取课堂完整文稿

    联网工具 (web_tools.register_web_tools, DashScope MCP) 用于最新外部信息:
    - web_search: 实时网页搜索 (结果含 url, 可再 web_fetch 细读)
    - web_fetch: 抓取单个公开网页正文 (参考链接块中的 url 优先)

    模型的最终正文必须是合法 FollowUpResponse JSON: completion_check
    程序校验, 不合格即驳回重跑; 循环结束后仍不合格则抛 AIResponseError
    (HTTP 502, 与原有 call_ai_json 重试耗尽的行为一致)。
    """
    resolved = await resolve_ai_call(
        db=db,
        user_id=user_id,
        function_point="dispute_chat",
        temperature=_DISPUTE_TEMPERATURE,
    )
    runner = AgentRunner(
        client=resolved.client,
        model=resolved.model,
        user_profile_block=getattr(resolved, "user_profile_block", ""),
        enable_thinking=resolved.enable_thinking,
        # 百炼平台 thinking 模式要求流式输出: stream 跟随 enable_thinking,
        # 避免管理员为函数点/模型开启 thinking 后非流式调用直接 400
        stream=resolved.enable_thinking,
        request_timeout=_DISPUTE_AGENT_REQUEST_TIMEOUT,
    )

    from app.services.material_grounding import configure_agent

    frozen = None
    if dispute_id is not None:
        dispute_row = await db.get(Dispute, dispute_id)
        if dispute_row:
            from app.models.question import Question
            from app.models.response import Response

            original_question = await db.scalar(
                select(Question).join(Response).where(Response.id == dispute_row.response_id)
            )
            frozen = (original_question.assessment or {}).get("material_evidence") if original_question else None
    await configure_agent(runner, db, user_id, kp_id, snapshot=frozen)
    if dispute_id is not None:
        from app.services.chat_attachments import context_block, register_attachment_tools

        register_attachment_tools(runner, "dispute", dispute_id, user_id)
        messages[0]["content"] += await context_block(db, "dispute", dispute_id, user_id)

    # 每次工具调用开独立数据库会话: 查询若异常, 故障被限制在本次工具返回内
    # (AgentRunner 会把异常转为错误字符串给模型自纠), 不污染追问主会话
    async def handle_list_voice_chats(_params: NoParams) -> str:
        async with async_session_factory() as tool_db:
            return await list_voice_chats_text(tool_db, user_id, kp_id)

    async def handle_read_voice_chat_transcript(params: VoiceChatTranscriptParams) -> str:
        async with async_session_factory() as tool_db:
            return await read_voice_chat_transcript_text(tool_db, user_id, kp_id, params.session_id)

    async def handle_list_easy_lessons(_params: NoParams) -> str:
        async with async_session_factory() as tool_db:
            return await list_easy_lessons_text(tool_db, user_id, kp_id)

    async def handle_read_easy_lesson_script(params: LessonScriptParams) -> str:
        async with async_session_factory() as tool_db:
            return await read_easy_lesson_script_text(tool_db, user_id, kp_id, params.lesson_id)

    runner.register_tool(
        "list_voice_chats",
        "Index of ALL past voice-chat ('对答如流') sessions of this learner on this "
        "knowledge point (date, style, turns, session_id), latest first. Raw index — "
        "use read_voice_chat_transcript for the actual conversation.",
        NoParams,
        handle_list_voice_chats,
    )
    runner.register_tool(
        "read_voice_chat_transcript",
        "Read the FULL raw transcript of one voice-chat session by session_id (ids come from list_voice_chats).",
        VoiceChatTranscriptParams,
        handle_read_voice_chat_transcript,
    )
    runner.register_tool(
        "list_easy_lessons",
        "Index of ALL past easy lessons ('轻松一课') of this learner on this knowledge "
        "point (date, length, listened status, lesson_id — raw index, no summaries).",
        NoParams,
        handle_list_easy_lessons,
    )
    runner.register_tool(
        "read_easy_lesson_script",
        "Read the FULL script text of one easy lesson by lesson_id (ids come from list_easy_lessons).",
        LessonScriptParams,
        handle_read_easy_lesson_script,
    )
    # 联网工具 (DashScope MCP): web_search + web_fetch, 用于最新外部信息;
    # 参考链接块 (prompt 注入) 中的 url 优先经 web_fetch 抓取。
    # activity_key 让前端在回合进行中轮询"正在查资料/正在分析网页内容"
    act_key = make_activity_key("dispute", dispute_id) if dispute_id is not None else None
    # 显式联网工具的结果会随历史传入最后一轮结构化回答。
    register_web_tools(runner, include_search=True, activity_key=act_key)

    parsed: FollowUpResponse | None = None

    async def completion_check(final_text: str) -> list[str] | None:
        """沉默即完成: 最终正文必须是合法 FollowUpResponse JSON, 否则驳回重跑。"""
        nonlocal parsed
        try:
            parsed = _parse_follow_up_json(final_text)
            return None
        except Exception as e:
            parsed = None
            logger.warning("追问最终回复 JSON 校验失败, 驳回重跑: %s", e)
            return [
                "The final reply must be a single JSON object exactly matching "
                '{"response": string, "off_topic": boolean}, with no tool calls, '
                f"no markdown fences and no extra text. Last error: {e}"
            ]

    try:
        result = await runner.run(
            messages=messages,
            max_iterations=_DISPUTE_AGENT_MAX_ITERATIONS,
            temperature=resolved.temperature,
            final_response_format=json_schema_response_format(FollowUpResponse),
            completion_check=completion_check,
            max_completion_rounds=2,
        )
    except AgentError as e:
        logger.error("追问 Agent 循环失败: user=%s, kp=%s, %s", user_id, kp_id, e)
        raise AIResponseError(f"追问 AI 调用失败: {e}") from e
    finally:
        # 兜底清理活动条目 (正常路径工具结束时已各自清除)
        if act_key is not None:
            clear_activity(act_key)

    await generation_jobs.lock(db, user_id)
    if parsed is None:
        # 校验注入轮次耗尽后 AgentRunner 会直接接受当前正文, 这里做最终解析
        try:
            parsed = _parse_follow_up_json(result.final_text)
        except Exception as e:
            logger.error("追问最终回复解析失败: user=%s, kp=%s, %s", user_id, kp_id, e)
            raise AIResponseError(f"追问 AI 响应格式不合法: {e}") from e

    logger.info(
        "追问 Agent 完成: user=%s, kp=%s, 迭代=%d, tokens=%d, 校验注入=%d 轮",
        user_id,
        kp_id,
        result.iterations,
        result.total_tokens,
        result.completion_rounds,
    )
    return parsed


async def chat_dispute(
    db: AsyncSession,
    dispute_id: UUID,
    user_message: str,
    user_id: UUID,
    *,
    request_id: UUID,
    attachment_ids: list[str] | None = None,
) -> Dispute:
    from fastapi import HTTPException

    from app.models.session import Session

    row = await db.scalar(
        select(Dispute)
        .join(Response, Response.id == Dispute.response_id)
        .join(Session, Session.id == Response.session_id)
        .where(Dispute.id == dispute_id, Session.user_id == user_id)
    )
    if row is None:
        raise HTTPException(404, "对话不存在")
    for msg in row.dialogue_json or []:
        if msg.get("request_id") == str(request_id):
            if msg.get("content") != user_message or msg.get("attachment_ids") != attachment_ids:
                raise HTTPException(409, "请求内容已变化，请重新提交")
            return row
    async with generation_jobs.run(
        db,
        user_id,
        "dispute",
        f"dispute:{dispute_id}:{request_id}",
        context={"message": user_message, "attachments": attachment_ids or []},
    ):
        await generation_jobs.lock_action(db, "dispute", dispute_id)
        result = await _chat_dispute(db, dispute_id, user_message, user_id, attachment_ids=attachment_ids)
        dialogue = [dict(m) for m in result.dialogue_json]
        for msg in reversed(dialogue):
            if msg.get("role") == "user":
                msg["request_id"] = str(request_id)
                break
        result.dialogue_json = dialogue
        await db.flush()
        return result
