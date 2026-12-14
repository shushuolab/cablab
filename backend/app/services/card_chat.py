"""卡片对话服务: KP 维度持久 AI 家教对话 + 墓碑清空 + digest 素材纯函数。

结构性隔离红线: 本流程上下文纯 KP 作用域 —— 禁止调用
history.build_kp_review_context (含题干/答案原始记录, dispute 专用), 禁止查询
当前会话的 Question/Response; tests/test_card_chat_api.py 以桩捕获 prompt 断言。

竞态红线 (见 models/knowledge_card.py 模块 docstring): 每轮对话经 _allocate_seqs
独立小事务写 conversation 行 (next_seq + updated_at), 清空同理 — 摘要调度器的
updated_at 复核依赖这一点。
"""

import json
import logging
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import now as clock_now
from app.models.knowledge_card import CardChatConversation, CardChatMessage, KpKnowledgeCard
from app.models.knowledge_point import KnowledgePoint
from app.models.outline import Outline
from app.prompts.knowledge_card_prompts import CARD_CHAT_SYSTEM_PROMPT
from app.schemas.ai_response import CardChatReply, KnowledgeCardAIResponse
from app.schemas.card_diagram import strip_legacy_diagram_icons
from app.schemas.knowledge_card import (
    CardChatMessageResponse,
    CardConversationResponse,
)
from app.services.agent_activity import clear_activity, make_activity_key, mark_tool_start
from app.services.agent_runner import AgentError, AgentRunner
from app.services.ai_call import AIResponseError, strip_json_fence
from app.services.card_research import CardResearchBudget
from app.services.dispute_context import (
    LessonScriptParams,
    NoParams,
    VoiceChatTranscriptParams,
    build_kp_learning_context,
    list_easy_lessons_text,
)
from app.services.generation_jobs import generation_jobs
from app.services.knowledge_card import chapter_title_of, get_card_row, normalize_card
from app.services.lesson_learner_context import (
    list_voice_chats_text,
    read_lesson_script_text,
    read_voice_chat_transcript_text,
)
from app.services.model_resolver import resolve_ai_call
from app.services.web_tools import register_web_tools

logger = logging.getLogger(__name__)

_CARD_CHAT_TEMPERATURE = 0.5
_CARD_CHAT_MAX_ITERATIONS = 12
_CARD_CHAT_REQUEST_TIMEOUT = 25.0

# 聊天上下文窗口: 仅最近 N 条/总字数 (更早内容由 digest→快照通道承载)
_MAX_CONTEXT_MSGS = 30
_MAX_CONTEXT_CHARS = 12000
# digest 素材上限 (单条截断照 dispute 的 1000 字)
_DIGEST_MAX_MSGS = 60
_DIGEST_MAX_CHARS = 16000
_DIGEST_PER_MSG_CHARS = 1000


# ---------------------------------------------------------------------------
# 纯函数 (单测直测)
# ---------------------------------------------------------------------------


def select_visible_messages(msgs: list[CardChatMessage], cleared_upto_seq: int) -> list[CardChatMessage]:
    """墓碑过滤: UI 与 AI 上下文只见 seq > cleared_upto_seq 的消息。"""
    return [m for m in msgs if m.seq > cleared_upto_seq]


def deletable_seq_bound(cleared_upto_seq: int, summary_upto_seq: int) -> int:
    """可物理删除的 seq 上界 = min(墓碑, 摘要水位); 任一为 0 则不删。"""
    if cleared_upto_seq <= 0 or summary_upto_seq <= 0:
        return 0
    return min(cleared_upto_seq, summary_upto_seq)


def build_digest_material(
    msgs: list[CardChatMessage],
    summary_upto_seq: int,
    *,
    max_msgs: int | None = None,
    max_chars: int | None = None,
    per_msg_chars: int | None = None,
) -> tuple[str, int, bool]:
    """渲染水位线之后的新消息为 digest 素材 (含墓碑段 — 消化后才能物理删)。

    返回 (渲染文本, 新水位线, 是否有截断残留): 水位线只推进到最后一条被准入的
    消息 (照 kp_snapshot._admit 精神), 残留部分下个 tick 继续; 至少准入 1 条。
    cap 默认值在调用期读取模块常量 (便于测试 monkeypatch)。
    """
    max_msgs = _DIGEST_MAX_MSGS if max_msgs is None else max_msgs
    max_chars = _DIGEST_MAX_CHARS if max_chars is None else max_chars
    per_msg_chars = _DIGEST_PER_MSG_CHARS if per_msg_chars is None else per_msg_chars
    pending = sorted((m for m in msgs if m.seq > summary_upto_seq), key=lambda m: m.seq)
    admitted: list[str] = []
    total = 0
    new_upto = summary_upto_seq
    for m in pending:
        if len(admitted) >= max_msgs:
            break
        content = m.content or ""
        line = f"{'用户' if m.role == 'user' else 'AI'}: {content[:per_msg_chars]}"
        if len(content) > per_msg_chars:
            line += " …(单条截断)"
        if admitted and total + len(line) > max_chars:
            break
        admitted.append(line)
        total += len(line)
        new_upto = m.seq
    return "\n".join(admitted), new_upto, len(admitted) < len(pending)


def render_card_content(card_json: dict | None, kp: KnowledgePoint) -> str:
    """注入完整可编辑结构（版本、图解与折叠详情）；未 ready 时降级为知识点描述。"""
    if not card_json:
        return f"(知识卡尚未生成, 依据知识点描述讲解) {kp.description or ''}"
    return (
        "<current_card_data>\n"
        + json.dumps(strip_legacy_diagram_icons(card_json), ensure_ascii=False, indent=2)
        + "\n</current_card_data>"
    )


# ---------------------------------------------------------------------------
# 会话行 / seq 分配 / 摘要 stale 标记
# ---------------------------------------------------------------------------


async def get_conversation(db: AsyncSession, kp_id: UUID) -> CardChatConversation | None:
    result = await db.execute(select(CardChatConversation).where(CardChatConversation.kp_id == kp_id))
    return result.scalars().first()


async def get_or_create_conversation(db: AsyncSession, kp_id: UUID, user_id: UUID) -> CardChatConversation:
    conv = await get_conversation(db, kp_id)
    if conv is None:
        from sqlalchemy.dialects.postgresql import insert

        await db.execute(
            insert(CardChatConversation)
            .values(kp_id=kp_id, user_id=user_id)
            .on_conflict_do_nothing(index_elements=["kp_id"])
        )
        conv = await get_conversation(db, kp_id)
    return conv


async def _allocate_seqs(conv_id: UUID) -> tuple[int, int]:
    """原子预占本轮 user/ai 两个 seq (独立小事务; 同事务 touch 行充当竞态依据)。"""
    from app.core.database import async_session_factory

    async with async_session_factory() as db:
        result = await db.execute(
            update(CardChatConversation)
            .where(CardChatConversation.id == conv_id)
            .values(next_seq=CardChatConversation.next_seq + 2, updated_at=clock_now())
            .returning(CardChatConversation.next_seq)
        )
        new_next = result.scalar_one()
        await db.commit()
        return new_next - 2, new_next - 1


def _mark_card_chat_summary_stale(conv: CardChatConversation) -> None:
    """新消息/清空后摘要重置 pending (generating 不动, 靠 updated_at 复核兜底)。"""
    if conv.summary_status in ("ready", "skipped", "failed"):
        conv.summary_status = "pending"
        conv.summary_attempts = 0


async def _load_messages(db: AsyncSession, conv_id: UUID) -> list[CardChatMessage]:
    result = await db.execute(
        select(CardChatMessage).where(CardChatMessage.conversation_id == conv_id).order_by(CardChatMessage.seq)
    )
    return list(result.scalars().all())


def _cap_context(visible: list[CardChatMessage]) -> list[CardChatMessage]:
    """聊天上下文窗口: 最近 N 条 + 总字数贪心 (丢最旧)。"""
    window = visible[-_MAX_CONTEXT_MSGS:]
    total = sum(len(m.content or "") for m in window)
    while total > _MAX_CONTEXT_CHARS and len(window) > 1:
        total -= len(window.pop(0).content or "")
    return window


def _parse_card_chat_reply(final_text: str) -> CardChatReply:
    return CardChatReply.model_validate_json(strip_json_fence(final_text))


async def conversation_payload(db: AsyncSession, kp_id: UUID) -> CardConversationResponse | None:
    conv = await get_conversation(db, kp_id)
    if conv is None:
        return None
    rows = await _load_messages(db, conv.id)
    visible = select_visible_messages(rows, conv.cleared_upto_seq)
    return CardConversationResponse(
        messages=[
            CardChatMessageResponse(
                seq=m.seq, role=m.role, content=m.content, created_at=m.created_at, attachment_ids=m.attachment_ids
            )
            for m in visible
        ],
        cleared_upto_seq=conv.cleared_upto_seq,
    )


# ---------------------------------------------------------------------------
# 对话回合
# ---------------------------------------------------------------------------


async def _chat_card(
    db: AsyncSession, kp_id: UUID, user_id: UUID, message: str, *, attachment_ids: list[str] | None = None
) -> tuple[list[CardChatMessageResponse], int]:
    """一个对话回合: 登记生成任务 → seq 预占 → AgentRunner → 落库两条消息 + 摘要 stale。

    Raises:
        AIResponseError: Agent 循环/契约耗尽 (HTTP 502; 请求事务回滚, 用户消息
            不落库)。
    """

    kp = await db.get(KnowledgePoint, kp_id)
    if kp is None:
        raise ValueError("知识点不存在。")
    outline = await db.get(Outline, kp.outline_id)

    conv = await get_or_create_conversation(db, kp_id, user_id)

    seq_user, seq_ai = await _allocate_seqs(conv.id)

    card_row = await get_card_row(db, kp_id)
    learning_context = await build_kp_learning_context(
        db, user_id, kp_id, include_tools_guide=True, include_reference_links=True
    )
    system = CARD_CHAT_SYSTEM_PROMPT.format(
        kp_title=kp.title,
        kp_description=kp.description or "",
        chapter_title=chapter_title_of(outline, kp) or "(untitled chapter)",
        domain=outline.domain if outline else "",
        card_content=render_card_content(card_row.card_json if card_row else None, kp),
        kp_learning_context=learning_context,
    )

    visible = _cap_context(select_visible_messages(await _load_messages(db, conv.id), conv.cleared_upto_seq))
    messages = [{"role": "system", "content": system}]
    messages += [{"role": "assistant" if m.role == "ai" else "user", "content": m.content} for m in visible]
    messages.append({"role": "user", "content": message})

    reply_text = await _run_card_chat_agent(db, user_id, kp_id, messages)

    db.add(
        CardChatMessage(
            conversation_id=conv.id, seq=seq_user, role="user", content=message, attachment_ids=attachment_ids
        )
    )
    db.add(CardChatMessage(conversation_id=conv.id, seq=seq_ai, role="ai", content=reply_text))
    _mark_card_chat_summary_stale(conv)
    from app.services.learning import record_exposure

    await record_exposure(db, user_id, kp_id, f"card-chat:{conv.id}:{seq_ai}")
    await db.flush()

    rows = await _load_messages(db, conv.id)
    payload = [
        CardChatMessageResponse(
            seq=m.seq, role=m.role, content=m.content, created_at=m.created_at, attachment_ids=m.attachment_ids
        )
        for m in select_visible_messages(rows, conv.cleared_upto_seq)
    ]
    return payload, conv.cleared_upto_seq


async def _run_card_chat_agent(db: AsyncSession, user_id: UUID, kp_id: UUID, messages: list[dict]) -> str:
    """AgentRunner 回合；消息和任务状态在同一事务中，失败由请求回滚。"""
    from app.core.database import async_session_factory

    resolved = await resolve_ai_call(
        db=db,
        user_id=user_id,
        function_point="card_chat",
        temperature=_CARD_CHAT_TEMPERATURE,
    )
    act_key = make_activity_key("card_chat", kp_id)
    research = CardResearchBudget(act_key)
    runner = AgentRunner(
        client=resolved.client,
        model=resolved.model,
        user_profile_block=getattr(resolved, "user_profile_block", ""),
        enable_thinking=resolved.enable_thinking,
        # 百炼 thinking 要求流式: stream 跟随 enable_thinking (dispute 同款)
        stream=resolved.enable_thinking,
        response_format={"type": "json_object"} if not resolved.enable_thinking else None,
        enable_search=False,
        tool_available=research.available,
        request_timeout=_CARD_CHAT_REQUEST_TIMEOUT,
        abort_on_tool_error=frozenset({"update_current_knowledge_card"}),
        tool_error_feedback=lambda name, error: f"工具 {name} 调用失败：{error}。请修正后重新调用，修改尚未保存。",
        max_tool_corrections=2,
    )

    from app.services.chat_attachments import context_block, register_attachment_tools

    register_attachment_tools(runner, "card", kp_id, user_id)
    messages[0]["content"] += await context_block(db, "card", kp_id, user_id)

    # 学员历史工具: 数据严格限定 (当前用户, 当前 KP), 只返回原始数据;
    # 每次工具调用开独立会话, 故障限制在本次工具返回内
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
            return await read_lesson_script_text(tool_db, user_id, kp_id, params.lesson_id)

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

    def register_research(name, description, parameters, handler):
        runner.register_tool(name, description, parameters, research.wrap(name, handler))

    register_web_tools(runner, include_search=True, register_fn=register_research)

    card_row = await get_card_row(db, kp_id)
    initial_revision = card_row.revision if card_row else None
    staged_card: dict | None = None
    length_corrections = 0

    async def handle_update_card(params: KnowledgeCardAIResponse) -> str:
        nonlocal staged_card, length_corrections
        if card_row is None or card_row.status != "ready" or card_row.user_id != user_id:
            raise ValueError("知识卡尚未生成，无法修改。")
        if (card_row.card_json or {}).get("version") == 2 and params.version != 2:
            raise ValueError("当前为交互知识卡，请保留 version=2；移除图解时设置 diagram=null，不要改成旧版讲义。")
        from app.schemas.card_diagram import CARD_BRIEF_TARGET, CARD_TOTAL_TARGET

        brief, total = params.text_lengths()
        if params.version == 2 and (brief > CARD_BRIEF_TARGET or total > CARD_TOTAL_TARGET) and length_corrections < 2:
            length_corrections += 1
            raise ValueError(
                f"当前简述 {brief}/{CARD_BRIEF_TARGET} 字符，整卡 {total}/{CARD_TOTAL_TARGET} 字符，请精简（第{length_corrections}/2次）。"
            )
        staged_card = normalize_card(params)
        mark_tool_start(act_key, "card_editing")
        return "修改已暂存，本轮成功后保存。"

    runner.register_tool(
        "update_current_knowledge_card",
        "Edit ONLY this learner's current knowledge card when explicitly asked to rewrite, correct, "
        "simplify, change diagram steps/groups/comparison, or add node examples. Submit the COMPLETE card "
        "with card fields directly at the argument root: version, one_liner, key_terms, sections, "
        "key_reminder and diagram. Use the current-card data in the conversation as the baseline, "
        "preserving untouched fields and hidden details. Do not wrap the card in current_card_data "
        "or serialize it into a JSON string. "
        "Preserve version=2 and its diagram "
        "when editing an interactive card unless the user asks to remove it. Do not call for ordinary questions. "
        "This never modifies the knowledge point, mastery, or goal.",
        KnowledgeCardAIResponse,
        handle_update_card,
    )
    parsed: CardChatReply | None = None

    async def completion_check(final_text: str) -> list[str] | None:
        """沉默即完成: 最终正文必须是合法 CardChatReply JSON, 否则驳回重跑。"""
        nonlocal parsed
        if not final_text.strip() and staged_card is not None:
            parsed = CardChatReply(response="已更新知识卡。")
            return None
        try:
            parsed = _parse_card_chat_reply(final_text)
            return None
        except Exception as e:
            parsed = None
            logger.warning("卡片对话最终回复 JSON 校验失败, 驳回重跑: %s", e)
            return [
                "The final reply must be a single JSON object exactly matching "
                '{"response": string}, with no tool calls, no markdown fences and '
                f"no extra text. Last error: {e}"
            ]

    from app.services.material_grounding import configure_agent

    evidence = await configure_agent(
        runner,
        db,
        user_id,
        kp_id,
        output=lambda: {"reply": parsed.model_dump() if parsed else None, "card_update": staged_card},
    )
    try:
        result = await runner.run(
            messages=messages,
            max_iterations=_CARD_CHAT_MAX_ITERATIONS,
            temperature=resolved.temperature,
            completion_check=completion_check,
            max_completion_rounds=2,
            finalize_on_budget=True,
        )
    except AgentError as e:
        logger.error("卡片对话 Agent 循环失败: user=%s, kp=%s, %s", user_id, kp_id, e)
        raise AIResponseError(f"卡片对话 AI 调用失败: {e}") from e
    finally:
        clear_activity(act_key)

    await generation_jobs.lock(db, user_id)
    if parsed is None:
        try:
            parsed = _parse_card_chat_reply(result.final_text)
        except Exception as e:
            logger.error("卡片对话最终回复解析失败: user=%s, kp=%s, %s", user_id, kp_id, e)
            raise AIResponseError(f"卡片对话 AI 响应格式不合法: {e}") from e

    if staged_card is not None:
        updated = await db.execute(
            update(KpKnowledgeCard)
            .where(
                KpKnowledgeCard.kp_id == kp_id,
                KpKnowledgeCard.user_id == user_id,
                KpKnowledgeCard.status == "ready",
                KpKnowledgeCard.revision == initial_revision,
            )
            .values(
                card_json=staged_card,
                revision=KpKnowledgeCard.revision + 1,
                evidence_snapshot=evidence.snapshot() if evidence else None,
            )
            .execution_options(synchronize_session=False)
        )
        if updated.rowcount != 1:
            raise ValueError("知识卡已更新，请重新加载后再修改。")
        await db.refresh(card_row)

    logger.info(
        "卡片对话 Agent 完成: user=%s, kp=%s, 迭代=%d, tokens=%d, 校验注入=%d 轮",
        user_id,
        kp_id,
        result.iterations,
        result.total_tokens,
        result.completion_rounds,
    )
    return (parsed.response or "").replace("\\n", "\n").replace("\\t", "\t")


# ---------------------------------------------------------------------------
# 清空 (墓碑)
# ---------------------------------------------------------------------------


async def clear_card_chat(db: AsyncSession, kp_id: UUID, user_id: UUID) -> int:
    """墓碑清空: 不物理删、不触发 AI; 摘要消化后由调度器物理删除。

    必须翻摘要 stale: 否则 ready 状态不会被 claim 过滤器 (pending/failed) 再认领,
    墓碑永远无法消化。幂等: 无可清消息时返回当前水位。
    """
    conv = await get_conversation(db, kp_id)
    if conv is None:
        return 0
    from app.models.chat_attachment import ChatAttachment
    from app.services import attachment_processing

    await attachment_processing.lock_attachment_owner(db, conv.id)
    attachments = list(
        (
            await db.scalars(
                select(ChatAttachment).where(ChatAttachment.card_conversation_id == conv.id).with_for_update()
            )
        ).all()
    )
    for attachment in attachments:
        attachment.attempts += 1
        await attachment_processing.queue_original_deletion(db, attachment.storage_key, attachment.id)
        # Clearing the conversation also hides names and tombstones from its
        # attachment APIs. A missing row makes outstanding worker writes no-ops.
        await db.delete(attachment)
    visible = select_visible_messages(await _load_messages(db, conv.id), conv.cleared_upto_seq)
    if not visible:
        return conv.cleared_upto_seq
    conv.cleared_upto_seq = conv.next_seq - 1
    _mark_card_chat_summary_stale(conv)
    await db.flush()
    logger.info("卡片对话已墓碑清空: user=%s, kp=%s, cleared_upto=%d", user_id, kp_id, conv.cleared_upto_seq)
    return conv.cleared_upto_seq


async def chat_card(
    db: AsyncSession,
    kp_id: UUID,
    user_id: UUID,
    message: str,
    *,
    request_id: UUID,
    attachment_ids: list[str] | None = None,
) -> tuple:
    from fastapi import HTTPException

    owned = await db.scalar(
        select(KnowledgePoint.id)
        .join(Outline)
        .where(
            KnowledgePoint.id == kp_id,
            Outline.user_id == user_id,
        )
    )
    if owned is None:
        raise HTTPException(404, "知识点不存在")
    key = f"card-chat:{kp_id}:{request_id}"
    context = {"kp_id": str(kp_id), "message": message, "attachments": attachment_ids or []}
    if await generation_jobs.completed(db, user_id, key, context):
        conv = await get_conversation(db, kp_id)
        visible = select_visible_messages(await _load_messages(db, conv.id), conv.cleared_upto_seq)
        return (
            [
                CardChatMessageResponse(
                    seq=m.seq, role=m.role, content=m.content, created_at=m.created_at, attachment_ids=m.attachment_ids
                )
                for m in visible
            ],
            conv.cleared_upto_seq,
        )
    await get_or_create_conversation(db, kp_id, user_id)
    async with generation_jobs.run(db, user_id, "card_chat", key, context=context):
        await generation_jobs.lock_action(db, "card-chat", kp_id)
        return await _chat_card(db, kp_id, user_id, message, attachment_ids=attachment_ids)
