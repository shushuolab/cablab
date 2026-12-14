"""AI 引导式创建 — 对话 Agent(工具注册 / 回合运行 / 输出契约校验)。

结构镜像 dispute._chat_with_kp_tools:
- AgentRunner.run(messages=完整历史), 沉默即完成, completion_check 校验最终
  正文为合法 GuidedOutlineChatAIResponse JSON, 驳回重跑至多 2 轮;
- 每个工具 handler 自建 async_session_factory 会话, 故障被 AgentRunner 转为
  错误字符串喂回模型自纠, 不污染主流程;
- 草稿写入一律走 generation.update_draft_locked(草稿锁 + revision 校验);
- 引导规划的模型与联网调用共用持久化预算；max_iterations 另约束循环，单请求
  25s; 前端 chat/卡片动作超时 300s, 与 nginx proxy_read_timeout 对齐 (MCP
  调用耗时不在单请求超时之内)。

字段所有权: domain / recommended_depth / 卡片揭示消息归工具; depth_type 只走 REST
卡片动作; daily_minutes 支持 REST 卡片与对话工具; kp 期望(user_note) / preferences 双通道(共用
common 的合并纯函数); kp 参考链接(references)只归 save_kp_reference 工具
(UI 不展示, 无 REST 孪生); 目标级 AI 备注(ai_notes_json)只归 set_ai_notes 工具
(用户不可见, 无 REST 孪生)。慢任务(骨架/逐章 KP/修订)全部后台化, 工具立即返回。

目标级 AI 备注是"用户看不见的偏好": 聊天轮随手记录 + 后端在消费点前固定触发
run_memo_round 检查点轮(生成前 depth / 提交前 commit / 修订前 revise_outline)
兜底冲刷; 备注随 render_learner_context_block 注入骨架/章节 KP/修订生成 prompt,
commit 时并入 learning_preferences 贯穿出题/对答如流/轻松一课。换题时清空。

联网能力: web_search / web_fetch 由 web_tools.register_web_tools 注册(DashScope
托管 MCP), 检索到的有价值网页经 save_kp_reference 沉淀到内联 KP 的 references,
commit 时物化为 knowledge_points.reference_links 供出题/问一问/轻松一课消费。
章节 KP 生成侧(outline_service._run_chapter_kp_agent)也带同款 web 工具, 依据
学习者上下文自主检索并随生成附带 references(seen-URL 过滤防编造)。
"""

import asyncio
import copy
import json
import logging
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

from app.core.database import async_session_factory
from app.prompts.guided_outline_prompts import (
    GUIDED_CONFIRM_CARD_MESSAGE,
    GUIDED_DEPTH_CARD_MESSAGE,
    GUIDED_MEMO_ROUND_SYSTEM_PROMPT,
    GUIDED_OUTLINE_CHAT_SYSTEM_PROMPT,
    GUIDED_TIME_CARD_MESSAGE,
)
from app.schemas.ai_response import GuidedOutlineChatAIResponse
from app.schemas.guided_outline import GuidedDraftStatus, GuidedMinutesRequest
from app.services import outline_service
from app.services.agent_activity import clear_activity, make_activity_key, mark_tool_end, mark_tool_start
from app.services.agent_runner import AgentError, AgentRunner
from app.services.ai_call import AIResponseError, strip_json_fence
from app.services.ai_tracing import traced_resource
from app.services.dispute_context import NoParams
from app.services.generation_jobs import generation_jobs
from app.services.goal_turn_results import GoalTurnResults, clean_goal_reply
from app.services.goal_validation import GoalInvalidError, guard_goal_creation
from app.services.guided_outline_common import (
    AGENT_HISTORY_LIMIT,
    AI_NOTES_MAX,
    append_message,
    apply_kp_note_to_chapters,
    apply_kp_reference_to_chapters,
    initial_question_preview,
    last_minutes_change_seq,
    load_draft,
    load_files,
    load_messages,
    merge_preferences,
    normalize_ai_notes,
    render_draft_state,
    set_draft_daily_minutes,
    turn_lock_name,
)
from app.services.guided_outline_generation import (
    cancel_draft_tasks,
    pregenerate_depth_options,
    start_outline_revision,
    update_draft_locked,
)
from app.services.model_resolver import resolve_ai_call
from app.services.outline_service import _get_loop_lock
from app.services.web_tools import register_web_tools

logger = logging.getLogger(__name__)

# --- 引导 Agent 预算 ---
# web 调用 (web_search / web_fetch / save_kp_reference) 不设每回合次数上限:
# 一次迭代是一次模型轮, 单轮可批量多个工具调用, 30 只是防失控循环的护栏
# (超大规模研究回合, 如为全部知识点补参考链接, 也应单回合做完)。慢活
# (骨架/KP/修订)仍全部后台化; 超时链: 单模型请求 25s, MCP 调用自身 (搜索
# 15s / 抓取 20s) 在 web_tools 内约束, 前端 chat/卡片动作 ky 超时 300s 与
# nginx proxy_read_timeout 300s 对齐。
_GUIDED_AGENT_MAX_ITERATIONS = 30
_GUIDED_AGENT_REQUEST_TIMEOUT = 25.0
_GUIDED_TEMPERATURE = 0.5
# fetch_depth_options 等待后台预生成的最长时间(秒)
_DEPTH_OPTIONS_WAIT_SECONDS = 12.0

# --- 备注检查点轮 (run_memo_round) 预算 ---
# 无输出契约的瘦身回合: 典型流 = 1 轮 set_ai_notes 工具调用 + 沉默收尾,
# 3 次迭代已含空转余量; 墙钟上限保证检查点绝不长时间卡住 depth/commit 请求
# (尽力而为, 失败仅记日志, 主流程继续)。
_MEMO_ROUND_MAX_ITERATIONS = 3
_MEMO_ROUND_WALL_TIMEOUT = 45.0


class GuidedTurnBusyError(Exception):
    """同一草稿上一轮对话仍在进行(路由映射为 409)。"""


# ---------------------------------------------------------------------------
# 工具参数 Schema
# ---------------------------------------------------------------------------


class SetTitleParams(BaseModel):
    """set_title 工具参数。"""

    title: str = Field(min_length=1, max_length=128, description="与用户敲定的学习主题, 精炼表述, 不超过 128 字")


class FetchDepthOptionsParams(BaseModel):
    """fetch_depth_options 工具参数。"""

    recommended_depth: str = Field(
        min_length=1,
        max_length=32,
        description="基于对话摸底, 你推荐给用户的深度档位 slug, 必须精确取自草稿状态 depth_options 菜单中列出的 slug",
    )


class ReviseOutlineParams(BaseModel):
    """revise_outline 工具参数。"""

    instruction: str = Field(min_length=1, max_length=500, description="忠实转述用户的章节结构调整诉求")


class SetStylePreferenceParams(BaseModel):
    """set_style_preference 工具参数。"""

    style_tags: list[str] = Field(default_factory=list, max_length=5, description="风格标签, 每个不超过 16 字")
    style_note: str | None = Field(default=None, max_length=200, description="风格偏好描述(用户原话摘要)")
    general_note: str | None = Field(default=None, max_length=200, description="其他学习特点备注(追加一条)")


class SetLearningModeParams(BaseModel):
    """set_learning_mode 工具参数。"""

    mode: Literal["question_first", "knowledge_first"] = Field(
        description="question_first=先练后学(默认, 优先展示题目卡片); knowledge_first=先学后练, 优先展示知识卡片"
    )


class SetInitialQuestionCountParams(BaseModel):
    """用户接受推荐或指定首次题量。"""

    count: int | None = Field(
        default=None,
        ge=1,
        description="用户指定的首次学习题数; 用户接受推荐题量时传 null。只影响首次学习当天。",
    )


class SetKpNoteParams(BaseModel):
    """set_kp_note 工具参数。"""

    kp_id: str = Field(description="知识点 id, 必须取自草稿状态快照中的 KP 清单")
    note: str = Field(min_length=1, max_length=200, description="用户对该知识点的个性化期望(原话摘要)")


class SetAiNotesParams(BaseModel):
    """set_ai_notes 工具参数(整表覆盖式策展)。"""

    notes: list[str] = Field(
        default_factory=list,
        max_length=AI_NOTES_MAX,
        description="修订后的完整目标级备注列表(每条一句中文摘要, 最重要的在前; 传空列表清空)",
    )


class SaveKpReferenceParams(BaseModel):
    """save_kp_reference 工具参数。"""

    kp_id: str = Field(description="知识点 id, 必须取自草稿状态快照中的 KP 清单")
    url: str = Field(min_length=1, max_length=2000, description="以 http:// 或 https:// 开头的公开网页 URL")
    note: str = Field(
        min_length=1,
        max_length=200,
        description="一句话说明: 这个链接是什么、对该知识点在什么场景下有用(如出题核对最新参数/课堂引用案例)",
    )


# ---------------------------------------------------------------------------
# 回合运行器
# ---------------------------------------------------------------------------


async def _run_agent_turn_serial(draft_id: UUID, user_id: UUID) -> None:
    """执行一轮引导对话 Agent(读取已持久化的历史, 追加 AI 回复消息)。

    调用前提: 本轮的用户消息/卡片动作已提交入库(agent 用自建会话读取)。
    Raises:
        GuidedTurnBusyError: 同一草稿已有回合在进行。
        AIResponseError: Agent 循环失败或最终正文无法解析(路由映射 502)。
    """
    lock = _get_loop_lock(turn_lock_name(draft_id))
    if lock.locked():
        raise GuidedTurnBusyError
    async with lock, async_session_factory() as db:
        draft = await load_draft(db, draft_id)
        if draft is None or draft.user_id != user_id or draft.status != GuidedDraftStatus.active:
            return
        history = await load_messages(db, draft_id, limit=AGENT_HISTORY_LIMIT)
        latest = next((m for m in reversed(history) if m.role == "user"), None)
        if latest is None:
            return
        key = f"guided-turn:{draft_id}:{latest.id}"
        context = {"draft_id": str(draft_id), "message_id": str(latest.id), "content": latest.content}
        if await generation_jobs.completed(db, user_id, key, context):
            return
        operations = await generation_jobs.resource_operations(db, user_id, key)
        accepted = next((op for op in operations if op.status == "reserved"), None)
        async with generation_jobs.run(
            db,
            user_id,
            "guided_chat",
            key,
            context=context,
            accepted_operation_id=accepted.id if accepted else None,
        ):
            await _run_agent_turn_inner(draft_id, user_id)


async def _run_agent_turn_inner(draft_id: UUID, user_id: UUID) -> None:
    async with async_session_factory() as db:
        draft = await load_draft(db, draft_id)
        if draft is None or draft.status != GuidedDraftStatus.active:
            logger.info("草稿已结束, 跳过 agent 回合: draft=%s", draft_id)
            return
        files = await load_files(db, draft_id)
        system_prompt = GUIDED_OUTLINE_CHAT_SYSTEM_PROMPT.format(draft_state=render_draft_state(draft, files))
        system_prompt += (
            "\n本对话用于确定学习目标、选择深度和制定规划。对偏离规划的聊天、代写或长篇答疑，"
            "简短引导回学习目标，不执行相关研究；用户想了解主题时帮助其确定学习范围。"
            "普通回复保持简洁，优先通过已有卡片完成选择；仅在规划确需核实时联网。"
        )
        history = await load_messages(db, draft_id, limit=AGENT_HISTORY_LIMIT)
        resolved = await resolve_ai_call(
            db=db,
            user_id=user_id,
            function_point="guided_outline_chat",
            temperature=_GUIDED_TEMPERATURE,
        )

    messages: list[dict] = [{"role": "system", "content": system_prompt}]
    for m in history:
        if (m.meta or {}).get("hidden"):
            continue
        messages.append({"role": "assistant" if m.role == "ai" else "user", "content": m.content})

    user_message = next((m for m in reversed(history) if m.role == "user"), None)
    latest_user = user_message.content if user_message else ""
    outcomes = GoalTurnResults(
        latest_user,
        depth_selected=draft.depth_type is not None,
        awaiting_count=(
            draft.generation_status == "completed"
            and draft.daily_minutes is not None
            and draft.initial_question_count is None
        ),
    )
    previous_receipts = (user_message.meta or {}).get("tool_receipts", []) if user_message else []
    outcomes.receipts.extend((item["name"], item["arguments"]) for item in previous_receipts)
    if previous_receipts:
        messages[0]["content"] += (
            "\n本条消息重试前已执行的操作如下，请按当前状态继续，不要重复新增或删除："
            + json.dumps(previous_receipts, ensure_ascii=False)
        )

    async def record_result(name: str, arguments: dict, result: str) -> None:
        count = len(outcomes.receipts)
        outcomes.observe(name, arguments, result)
        if not user_message or len(outcomes.receipts) == count:
            return

        async def save_receipt(db, current):
            row = await db.get(type(user_message), user_message.id, populate_existing=True)
            row.meta = {
                **(row.meta or {}),
                "tool_receipts": [{"name": tool, "arguments": args} for tool, args in outcomes.receipts],
            }

        await update_draft_locked(draft_id, None, save_receipt)

    runner = AgentRunner(
        client=resolved.client,
        model=resolved.model,
        user_profile_block=getattr(resolved, "user_profile_block", ""),
        enable_thinking=resolved.enable_thinking,
        # 百炼平台 thinking 模式要求流式输出: stream 跟随 enable_thinking,
        # 避免管理员为函数点/模型开启 thinking 后非流式调用直接 400
        stream=resolved.enable_thinking,
        # 百炼平台按需自动检索并注入结果(与问一问的 follow-up Agent 同参),
        # 帮助模型在协商主题/深度时给出有事实依据的建议
        enable_search=True,
        request_timeout=_GUIDED_AGENT_REQUEST_TIMEOUT,
        tool_observer=record_result,
    )
    from app.services.material_grounding import configure_agent, draft_evidence

    async with async_session_factory() as source_db:
        evidence = await draft_evidence(source_db, draft_id)
        if evidence:
            await configure_agent(runner, source_db, user_id, [], context=evidence)
    _register_tools(runner, draft_id, user_id)
    # 联网研究工具 (DashScope 托管 MCP): web_search + web_fetch;
    # activity_key 让前端在回合进行中轮询"正在查资料/正在分析网页内容"
    register_web_tools(runner, include_search=True, activity_key=make_activity_key("guided", draft_id))

    parsed: GuidedOutlineChatAIResponse | None = None

    async def completion_check(final_text: str) -> list[str] | None:
        """核对回复内容；兼容历史 JSON，普通中文回复无需额外包装。"""
        nonlocal parsed
        try:
            parsed = _parse_chat_response(final_text)
            return outcomes.deficiencies(parsed.response) or None
        except Exception as e:
            parsed = None
            logger.warning("引导对话最终回复 JSON 校验失败, 驳回重跑: %s", e)
            return ["请直接输出完整的中文回复，不输出 JSON 或代码围栏。"]

    try:
        result = await runner.run(
            messages=messages,
            max_iterations=_GUIDED_AGENT_MAX_ITERATIONS,
            temperature=resolved.temperature,
            completion_check=completion_check,
            max_completion_rounds=2,
        )
    except AgentError as e:
        logger.error("引导对话 Agent 循环失败: draft=%s, %s", draft_id, e)
        raise AIResponseError(f"引导对话 AI 调用失败: {e}") from e
    finally:
        # 兜底清理活动条目 (正常路径工具结束时已各自清除)
        clear_activity(make_activity_key("guided", draft_id))

    if parsed is None:
        try:
            parsed = _parse_chat_response(result.final_text)
        except Exception as e:
            logger.error("引导对话最终回复解析失败: draft=%s, %s", draft_id, e)
            raise AIResponseError(f"引导对话 AI 响应格式不合法: {e}") from e
    if outcomes.deficiencies(parsed.response):
        raise AIResponseError("这次处理未完成，你的消息已保留，请重试。")

    text = clean_goal_reply((parsed.response or "").replace("\\n", "\n").replace("\\t", "\t").strip())
    if not text:
        text = "我们继续吧。"
    if user_message and (user_message.meta or {}).get("attachment_ids"):
        text = "资料已收到。处理进度和摘要可在资料卡中查看；需要据此调整方案，可以继续告诉我。"

    async def persist_reply(db, d) -> None:
        await append_message(db, d, "ai", text)
        if user_message:
            await generation_jobs.finish_resource(db, user_id, f"guided-turn:{draft_id}:{user_message.id}")

    await update_draft_locked(draft_id, None, persist_reply)
    logger.info(
        "引导对话回合完成: draft=%s, 迭代=%d, tokens=%d, 校验注入=%d 轮",
        draft_id,
        result.iterations,
        result.total_tokens,
        result.completion_rounds,
    )


def _parse_chat_response(text: str) -> GuidedOutlineChatAIResponse:
    """解析 Agent 最终正文; 解析/校验失败抛异常。"""
    raw = (text or "").strip()
    if not raw:
        msg = "empty response"
        raise ValueError(msg)
    # Existing model fixtures and older prompt versions may still send the wrapper.
    if raw.startswith(("{", "```json")):
        parsed = GuidedOutlineChatAIResponse.model_validate(json.loads(strip_json_fence(raw)))
    else:
        parsed = GuidedOutlineChatAIResponse(response=raw)
    if not (parsed.response or "").strip():
        msg = "response field is empty"
        raise ValueError(msg)
    return parsed


# ---------------------------------------------------------------------------
# 目标级备注(AI 隐藏通道): set_ai_notes 工具 + 检查点轮
# ---------------------------------------------------------------------------


def _make_set_ai_notes_handler(draft_id: UUID):
    """构建 set_ai_notes 处理器(聊天轮与备注检查点轮共用同一写入语义)。"""

    async def handle_set_ai_notes(params: SetAiNotesParams) -> str:
        notes = normalize_ai_notes(params.notes)

        async def mutate(db, draft) -> None:
            draft.ai_notes_json = notes or None

        if not await update_draft_locked(draft_id, None, mutate):
            return "DRAFT_CLOSED: 草稿已结束。"
        if not notes:
            return "目标级备注已清空。"
        return (
            f"已记录 {len(notes)} 条目标级备注(用户不可见, 将随大纲生成与下游出题/课堂使用)。"
            "若在对话中, 请用一句话让用户知道你记下了要点(不要逐条罗列)。"
        )

    return handle_set_ai_notes


def _register_ai_notes_tool(runner: AgentRunner, draft_id: UUID) -> None:
    """注册 set_ai_notes 工具(带 activity 登记: 气泡文案「正在记录关键信息」)。"""
    key = make_activity_key("guided", draft_id)
    handler = _make_set_ai_notes_handler(draft_id)

    async def tracked(params: SetAiNotesParams) -> str:
        mark_tool_start(key, "ai_notes")
        try:
            return await handler(params)
        finally:
            mark_tool_end(key, "ai_notes")

    runner.register_tool(
        "set_ai_notes",
        "Overwrite the goal-level guide notes (INVISIBLE to the learner) that steer future outline / "
        "knowledge-point generation, question generation and lesson writing: hard content constraints "
        "(required sources such as a product's official documentation, scope/version limits), the "
        "learner's background and level, and the goal's real purpose. Pass the COMPLETE revised list "
        "(current notes are in the draft state; prune stale ones); at most 10 notes, one concise "
        "Chinese sentence each. Do NOT duplicate style preferences (set_style_preference) or "
        "per-KP wishes (set_kp_note).",
        SetAiNotesParams,
        tracked,
    )


@traced_resource("draft", "draft_id")
async def run_memo_round(draft_id: UUID, user_id: UUID) -> None:
    """备注检查点轮: 生成前(depth)/提交前(commit)/修订前(revise_outline)由后端固定触发。

    无输出契约的瘦身 agent 回合: 喂最近对话历史 + 草稿状态快照(含现有备注),
    只挂 set_ai_notes 工具, 沉默即完成 — 无可记内容时零工具调用, 最终文本一律
    不持久化、不产生可见消息。不占对话回合锁(需在 depth/commit 请求内联调用,
    且在聊天回合的 revise_outline 工具 handler 内嵌套调用); 只写 ai_notes_json
    (草稿锁内串行化), 与并发聊天回合天然安全。

    尽力而为: 任何失败(含墙钟超时)只记日志, 绝不阻塞生成/提交主流程。
    整轮期间登记 ai_notes 活动条目, 前端思考气泡显示「正在记录关键信息」。
    """
    key = make_activity_key("guided", draft_id)
    try:
        async with asyncio.timeout(_MEMO_ROUND_WALL_TIMEOUT):
            async with async_session_factory() as db:
                draft = await load_draft(db, draft_id)
                if draft is None or draft.status != GuidedDraftStatus.active:
                    return
                files = await load_files(db, draft_id)
                system_prompt = GUIDED_MEMO_ROUND_SYSTEM_PROMPT.format(draft_state=render_draft_state(draft, files))
                history = await load_messages(db, draft_id, limit=AGENT_HISTORY_LIMIT)
                resolved = await resolve_ai_call(
                    db=db,
                    user_id=user_id,
                    function_point="guided_outline_chat",
                    temperature=_GUIDED_TEMPERATURE,
                )

            messages: list[dict] = [{"role": "system", "content": system_prompt}]
            for m in history:
                messages.append({"role": "assistant" if m.role == "ai" else "user", "content": m.content})

            mark_tool_start(key, "ai_notes")
            runner = AgentRunner(
                client=resolved.client,
                model=resolved.model,
                enable_thinking=resolved.enable_thinking,
                stream=resolved.enable_thinking,
                # 备注轮纯从对话提炼, 无需联网
                enable_search=False,
                request_timeout=_GUIDED_AGENT_REQUEST_TIMEOUT,
            )
            _register_ai_notes_tool(runner, draft_id)
            await runner.run(
                messages=messages,
                max_iterations=_MEMO_ROUND_MAX_ITERATIONS,
                temperature=resolved.temperature,
            )
            logger.info("备注检查点轮完成: draft=%s", draft_id)
    except asyncio.CancelledError:
        raise
    except Exception:
        # 尽力而为: 备注是增益, 失败不阻塞主流程
        logger.warning("备注检查点轮失败(忽略, 主流程继续): draft=%s", draft_id, exc_info=True)
    finally:
        clear_activity(key)


# ---------------------------------------------------------------------------
# 工具注册
# ---------------------------------------------------------------------------


def _register_tools(runner: AgentRunner, draft_id: UUID, user_id: UUID) -> None:
    """注册引导对话的全部工具(handler 全部自建会话, 写入走草稿锁)。"""

    async def handle_set_title(params: SetTitleParams) -> str:
        title = params.title.strip()
        if not title:
            return "INVALID: 主题不能为空。"
        async with async_session_factory() as db:
            existing = await load_draft(db, draft_id)
            if existing and existing.domain == title and existing.depth_options_status in ("ready", "generating"):
                return f"ALREADY_SET: 主题已是『{title}』，保留当前深度选项，不重复准备。"
        # 独立会话校验，不混入草稿的写事务。
        async with async_session_factory() as guard_db:
            try:
                await guard_goal_creation(guard_db, user_id, title)
            except GoalInvalidError as e:
                return f"GOAL_INVALID: {e.reason} 建议: {e.suggestion or '无'} — 请把原因转达用户并请其换个说法。"

        changed = {"reset": False}

        async def mutate(db, draft) -> None:
            if draft.domain and draft.domain != title:
                # 换题: 旧的深度选项/章节全部作废
                changed["reset"] = True
                draft.depth_options_json = None
                draft.depth_options_status = "none"
                draft.recommended_depth = None
                draft.depth_type = None
                draft.chapters_json = None
                draft.generation_status = "idle"
                draft.daily_minutes = None
                draft.initial_question_count = None
                # 旧主题的目标级备注一并作废(陈旧约束是毒药, 检查点轮会重新记录)
                draft.ai_notes_json = None
                draft.revision += 1
            draft.domain = title

        if not await update_draft_locked(draft_id, None, mutate):
            return "DRAFT_CLOSED: 草稿已结束, 无法设定主题。"
        if changed["reset"]:
            await cancel_draft_tasks(draft_id)
        await pregenerate_depth_options(draft_id, user_id, title)
        if changed["reset"]:
            return f"主题已改为『{title}』: 旧深度选项与章节已作废(请提醒用户需要重新选择深度), 新深度选项后台准备中。"
        return f"主题已设定: 『{title}』。深度选项正在后台准备, 与用户聊聊其基础与目标后调用 fetch_depth_options。"

    async def handle_fetch_depth_options(params: FetchDepthOptionsParams) -> str:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + _DEPTH_OPTIONS_WAIT_SECONDS
        options: list[dict] | None = None
        last_status = "none"
        domain = ""
        while True:
            async with async_session_factory() as db:
                draft = await load_draft(db, draft_id)
                if draft is None or draft.status != GuidedDraftStatus.active:
                    return "DRAFT_CLOSED: 草稿已结束。"
                if not draft.domain:
                    return "NO_TITLE: 尚未设定主题, 请先调用 set_title。"
                domain = draft.domain
                last_status = draft.depth_options_status
                if last_status == "ready" and draft.depth_options_json:
                    options = copy.deepcopy(draft.depth_options_json)
                    break
            if loop.time() >= deadline:
                break
            await asyncio.sleep(0.5)

        if options is None:
            if last_status == "generating":
                return "STILL_GENERATING: 深度选项仍在后台生成。请先回应用户, 下一轮再调用本工具。"
            # none / failed → 同步兜底生成一次
            async with async_session_factory() as db:
                try:
                    opts = await outline_service.generate_depth_dialogue(db, user_id, domain, enable_search=True)
                except Exception as e:
                    logger.exception("深度选项同步兜底生成失败: draft=%s", draft_id)
                    return f"DEPTH_OPTIONS_FAILED: 深度选项生成失败({e}) — 请告知用户稍后再试。"
            options = outline_service.serialize_depth_options(opts)

            async def save_options(db, draft) -> None:
                draft.depth_options_json = options
                draft.depth_options_status = "ready"

            if not await update_draft_locked(draft_id, None, save_options):
                return "DRAFT_CLOSED: 草稿已结束。"

        slug = params.recommended_depth
        label: str | None = None
        for opt in options:
            if opt.get("depth_type") == slug:
                label = opt.get("label") or ""
                break
        if label is None:
            # 自由 slug 只能从草稿状态菜单获知; 失配多为抢在预生成落地前调用。
            # 不揭示卡片、不写 recommended_depth, 返回完整菜单让 agent 同轮自纠。
            menu = "; ".join(f"{o.get('depth_type')}={o.get('label')}" for o in options)
            return (
                f"RECOMMENDATION_INVALID: 推荐档位 '{slug}' 不存在。"
                f"可用档位: {menu}。请从中选用一个 slug 重新调用本工具。"
            )

        async def reveal(db, draft) -> None:
            draft.recommended_depth = slug
            await append_message(
                db,
                draft,
                "ai",
                GUIDED_DEPTH_CARD_MESSAGE.format(label=label or slug),
                meta={"card": "depth_pick"},
            )

        if not await update_draft_locked(draft_id, None, reveal):
            return "DRAFT_CLOSED: 草稿已结束。"
        summary = "; ".join(f"{o.get('depth_type')}={o.get('label')}" for o in options)
        return f"深度选择卡已展示给用户, 你的推荐是『{label or slug}』。全部选项: {summary}。用户点选后会以「我选择：…」消息到达。"

    async def handle_revise_outline(params: ReviseOutlineParams) -> str:
        async with async_session_factory() as db:
            draft = await load_draft(db, draft_id)
            if draft is None or draft.status != GuidedDraftStatus.active:
                return "DRAFT_CLOSED: 草稿已结束。"
            if not draft.domain:
                return "NO_TITLE: 尚未设定主题, 请先调用 set_title。"
            if not draft.depth_type:
                return (
                    "NO_DEPTH: 用户尚未选择深度档位, 章节/知识点生成不会派发。"
                    "深度只能由用户在深度选择卡上点选生效 — 请调用 fetch_depth_options 重新展示选择卡, "
                    "并在回复中明确请用户点击卡片上的档位; 在「我选择：…」消息到达前, "
                    "不要声称已选定档位或已开始生成。"
                )
            if not draft.chapters_json:
                return "NO_OUTLINE: 章节尚未生成, 无法修订。"
            if draft.generation_status == "revising":
                return "ALREADY_REVISING: 修订已在进行中, 请让用户等待系统消息。"
        # 修订会重新生成变动章节: 派发前先冲刷一次备注检查点(尽力而为),
        # 让本轮对话新出现的约束进入重生成章节的 prompt
        await run_memo_round(draft_id, user_id)
        await start_outline_revision(draft_id, user_id, params.instruction)
        return "修订任务已启动(后台执行), 完成后系统会自动发消息并更新章节卡片 — 不要宣称修订已完成, 回应用户你已收到调整诉求即可。"

    async def handle_offer_plan_time(_params: NoParams) -> str:
        async with async_session_factory() as db:
            draft = await load_draft(db, draft_id)
            if draft is None or draft.status != GuidedDraftStatus.active:
                return "DRAFT_CLOSED: 草稿已结束。"
            if draft.generation_status != "completed" or not draft.chapters_json:
                return f"NOT_READY: 章节尚未生成完毕(当前状态 {draft.generation_status}), 请先等待或让用户提出修改。"

        async def reveal(db, draft) -> None:
            await append_message(db, draft, "ai", GUIDED_TIME_CARD_MESSAGE, meta={"card": "time_pick"})

        if not await update_draft_locked(draft_id, None, reveal):
            return "DRAFT_CLOSED: 草稿已结束。"
        return "时长选择卡已展示给用户, 用户点选后会以「我选择：每天 N 分钟」消息到达。"

    async def handle_set_daily_minutes(params: GuidedMinutesRequest) -> str:
        result = ""

        async def mutate(db, draft) -> None:
            nonlocal result
            if draft.daily_minutes == params.daily_minutes:
                result = f"ALREADY_SET: 每日学习时长已为 {draft.daily_minutes} 分钟，首次题量确认状态保持不变。"
                return
            result = await set_draft_daily_minutes(db, draft, params.daily_minutes)
            result += "\n以上设置结果已展示给用户，不要复述题量估算和动态调整说明，只简短回应。继续推进当前环节；大纲完成后等用户回应新的首次题量建议，不要在本轮确认首次题量或展示最终确认卡。"

        if not await update_draft_locked(draft_id, None, mutate):
            return "DRAFT_CLOSED: 草稿已结束。"
        return result

    async def handle_offer_final_confirm(_params: NoParams) -> str:
        async with async_session_factory() as db:
            draft = await load_draft(db, draft_id)
            if draft is None or draft.status != GuidedDraftStatus.active:
                return "DRAFT_CLOSED: 草稿已结束。"
            missing = []
            if not draft.domain:
                missing.append("主题")
            if not draft.depth_type:
                missing.append("深度")
            if draft.generation_status != "completed" or not draft.chapters_json:
                missing.append("章节大纲(生成完毕)")
            if draft.daily_minutes is None:
                missing.append("每日时长")
            if draft.initial_question_count is None:
                missing.append(
                    "首次学习题数(先告知推荐题量及后续动态调整规则，询问用户后调用 set_initial_question_count)"
                )
            elif not 1 <= draft.initial_question_count <= initial_question_preview(draft)["maximum"]:
                missing.append("首次学习题数(大纲已调整，请按当前可用题量重新确认)")
        if missing:
            return f"NOT_READY: 还缺 {'、'.join(missing)}, 请先推进这些环节, 不要弹确认卡。"

        async def reveal(db, draft) -> None:
            await append_message(
                db,
                draft,
                "ai",
                GUIDED_CONFIRM_CARD_MESSAGE.format(initial_question_count=draft.initial_question_count),
                meta={"card": "confirm"},
            )

        if not await update_draft_locked(draft_id, None, reveal):
            return "DRAFT_CLOSED: 草稿已结束。"
        return "最终方案确认卡已展示给用户, 用户点「确认创建」后目标即建立(该动作不经过你)。"

    async def handle_set_initial_question_count(params: SetInitialQuestionCountParams) -> str:
        result = ""

        async def mutate(db, draft) -> None:
            nonlocal result
            if draft.daily_minutes is None or draft.generation_status != "completed" or not draft.chapters_json:
                result = "NOT_READY: 请先完成大纲，并通过时长卡片或 set_daily_minutes 设置每日学习时长。"
                return
            preview = initial_question_preview(draft)
            messages = await load_messages(db, draft_id)
            user_messages = [m for m in messages if m.role == "user"]
            if not user_messages or user_messages[-1].seq <= last_minutes_change_seq(messages):
                result = "AWAITING_USER: 请先等用户回应首次题量建议，不要在选择时长的同一轮替用户确认。"
                return
            count = params.count if params.count is not None else preview["recommended"]
            if not 1 <= count <= preview["maximum"]:
                result = f"INVALID_COUNT: 当前首次题量可设为 1–{preview['maximum']} 题，请与用户商量有效题数。"
                return
            draft.initial_question_count = count
            result = (
                f"首次学习已设为 {count} 题，每日学习时长仍为 {draft.daily_minutes} 分钟。"
                "此题数只用于首次学习当天，后续每日按实际答题耗时和表现动态调整，以贴合计划学习时长。"
                "请向用户确认设置结果，再调用 offer_final_confirm。"
            )

        if not await update_draft_locked(draft_id, None, mutate):
            return "DRAFT_CLOSED: 草稿已结束。"
        return result

    async def handle_set_style_preference(params: SetStylePreferenceParams) -> str:
        patch = {
            "style_tags": [t.strip()[:16] for t in params.style_tags if t and t.strip()],
            "style_note": params.style_note,
            "general_note": params.general_note,
        }

        async def mutate(db, draft) -> None:
            draft.preferences_json = merge_preferences(draft.preferences_json, patch)

        if not await update_draft_locked(draft_id, None, mutate):
            return "DRAFT_CLOSED: 草稿已结束。"
        return "偏好已记录 — 请在回复中向用户复述确认你记下了什么。"

    async def handle_set_learning_mode(params: SetLearningModeParams) -> str:
        async def mutate(db, draft) -> None:
            draft.learning_mode = params.mode

        if not await update_draft_locked(draft_id, None, mutate):
            return "DRAFT_CLOSED: 草稿已结束。"
        if params.mode == "knowledge_first":
            return "学习模式已设为「先学后练」— 请在回复中向用户复述: 答题时会优先展示知识卡片。"
        return "学习模式已设为「先练后学」— 请在回复中向用户复述: 答题时会优先展示题目卡片。"

    async def handle_set_kp_note(params: SetKpNoteParams) -> str:
        found: dict = {}

        async def mutate(db, draft) -> None:
            chapters = copy.deepcopy(draft.chapters_json or [])
            kp = apply_kp_note_to_chapters(chapters, params.kp_id, params.note)
            if kp is None:
                return
            draft.chapters_json = chapters
            found["title"] = kp.get("title", "")

        if not await update_draft_locked(draft_id, None, mutate):
            return "DRAFT_CLOSED: 草稿已结束。"
        if "title" not in found:
            return "KP_NOT_FOUND: 知识点不存在, 请核对草稿状态快照中的 kp id。"
        return f"已记录知识点期望: 『{found['title']}』 — 请在回复中向用户复述确认。"

    async def handle_save_kp_reference(params: SaveKpReferenceParams) -> str:
        url = params.url.strip()
        if not url.lower().startswith(("http://", "https://")):
            return "INVALID_URL: 仅支持以 http:// 或 https:// 开头的公开网页链接, 本次未保存。"
        outcome: dict = {}

        async def mutate(db, draft) -> None:
            chapters = copy.deepcopy(draft.chapters_json or [])
            kp, status = apply_kp_reference_to_chapters(chapters, params.kp_id, url, params.note)
            outcome["status"] = status
            if kp is None:
                return
            # cap_reached 未追加新条目, 但整理后的列表(剔除垃圾条目)仍值得回写
            draft.chapters_json = chapters
            outcome["title"] = kp.get("title", "")
            outcome["count"] = len(kp.get("references") or [])

        if not await update_draft_locked(draft_id, None, mutate):
            return "DRAFT_CLOSED: 草稿已结束。"
        status = outcome.get("status")
        if status == "not_found":
            return "KP_NOT_FOUND: 知识点不存在, 请核对草稿状态快照中的 kp id。"
        if status == "cap_reached":
            return (
                f"REF_LIMIT: 『{outcome.get('title', '')}』的参考链接已达上限"
                f" {outcome.get('count', 0)} 条, 本条未保存 — 只沉淀对未来出题/课堂最有价值的链接。"
            )
        if status == "updated":
            return f"该链接已在『{outcome.get('title', '')}』的参考中, 说明已更新 (当前 {outcome.get('count', 0)} 条)。"
        return (
            f"参考链接已保存到『{outcome.get('title', '')}』(当前 {outcome.get('count', 0)} 条), "
            "后续出题与课堂生成会按需查阅 — 无需向用户展示链接本身, 简单告知已记下参考资料即可。"
        )

    async def handle_acknowledge_preferences(_params: NoParams) -> str:
        async def mutate(db, draft) -> None:
            draft.preferences_acknowledged = True

        if not await update_draft_locked(draft_id, None, mutate):
            return "DRAFT_CLOSED: 草稿已结束。"
        return "偏好询问环节已完成, 之后不要再主动询问偏好(用户主动提出时仍要记录)。"

    runner.register_tool(
        "set_title",
        "Set the learning topic (学习主题) of the draft after the user agrees on a clear phrasing. "
        "Runs validity checks; changing an existing topic discards depth options and outline.",
        SetTitleParams,
        handle_set_title,
    )
    runner.register_tool(
        "fetch_depth_options",
        "Reveal the depth pick-card to the user (3-6 tiers generated for this specific topic, "
        "shallowest to deepest), badging your recommended tier. Call this after chatting about the "
        "user's level and goal; recommended_depth must be the exact slug from the depth_options menu "
        "in the draft state. Options may take a few seconds to prepare.",
        FetchDepthOptionsParams,
        handle_fetch_depth_options,
    )
    runner.register_tool(
        "revise_outline",
        "Revise the whole chapter skeleton per the user's request (background task; a system message "
        "announces completion). Requires the topic set AND a depth already picked on the card "
        "(chapters generated). Pass a faithful summary of what the user asked to change.",
        ReviseOutlineParams,
        handle_revise_outline,
    )
    runner.register_tool(
        "offer_plan_time",
        "Reveal the daily-study-time pick-card (15/30/45/60 min). Call once the user is satisfied with the outline, "
        "or when they want to choose a different duration without specifying a number.",
        NoParams,
        handle_offer_plan_time,
    )
    runner.register_tool(
        "set_daily_minutes",
        "Set or change this draft's daily study duration (5–180 whole minutes) when the user explicitly gives a "
        "duration, including before the outline is ready. Convert half an hour to 30 minutes. "
        "Clears the old first question count and displays a new estimate when the outline is ready. "
        "Wait for a later user reply before confirming the first count; never save duration as a style preference.",
        GuidedMinutesRequest,
        handle_set_daily_minutes,
    )
    runner.register_tool(
        "offer_final_confirm",
        "Reveal the final plan confirm-card (topic + depth + full outline + minutes + preferences). "
        "Call after topic, depth, outline, daily minutes AND first question count have been agreed. "
        "The user taps 确认创建 on the card to create the goal.",
        NoParams,
        handle_offer_final_confirm,
    )
    runner.register_tool(
        "set_initial_question_count",
        "Set the first study day's question count after the user accepts the displayed recommendation "
        "(count=null) or requests a specific number. Never call before the user answers the first-count "
        "question. Does not change daily minutes or the adaptive scheduling of later days. "
        "May also update a previously agreed first count when the user asks.",
        SetInitialQuestionCountParams,
        handle_set_initial_question_count,
    )
    runner.register_tool(
        "set_style_preference",
        "Record a learner style preference (tags / note / general learning-trait note). "
        "Use whenever the user expresses how they like questions or explanations to feel. Always echo back in your reply.",
        SetStylePreferenceParams,
        handle_set_style_preference,
    )
    runner.register_tool(
        "set_learning_mode",
        "Set the goal's learning mode: question_first (practice first, default) or "
        "knowledge_first (a knowledge card is shown before the question for new/relearn "
        "items). INFER from signals like 零基础 / 想先学再练 / 不敢直接做题; ask once only "
        "if genuinely unclear. Always echo back.",
        SetLearningModeParams,
        handle_set_learning_mode,
    )
    runner.register_tool(
        "set_kp_note",
        "Record the learner's personal wish for ONE specific knowledge point (how deep to go, "
        "what examples to use, what to emphasize...). kp_id must come from the draft state snapshot. "
        "Always echo back what you recorded in your reply.",
        SetKpNoteParams,
        handle_set_kp_note,
    )
    runner.register_tool(
        "save_kp_reference",
        "Persist ONE web page as a reference link on a draft knowledge point, so future question "
        "generation and lesson writing can consult it (the learner never sees these links). Only save "
        "pages that will concretely help THIS knowledge point; the note must say what the page is and "
        "when it is useful. kp_id must come from the draft state snapshot; max 5 links per point, "
        "duplicates update the note.",
        SaveKpReferenceParams,
        handle_save_kp_reference,
    )
    runner.register_tool(
        "acknowledge_preferences",
        "Mark the one-time preference question as done. Call on the turn AFTER you asked (whatever the user answered). "
        "Never ask the preference question twice.",
        NoParams,
        handle_acknowledge_preferences,
    )
    from app.services.chat_attachments import register_attachment_tools

    register_attachment_tools(runner, "guided", draft_id, user_id)
    # 目标级备注(AI 隐藏通道): 聊天轮实时记录; 检查点轮(run_memo_round)复用同一注册
    _register_ai_notes_tool(runner, draft_id)


@traced_resource("draft", "draft_id")
async def run_agent_turn(draft_id: UUID, user_id: UUID) -> None:
    from app.services.task_guard import action_guard

    async with action_guard("guided-turn", draft_id):
        await _run_agent_turn_serial(draft_id, user_id)
