"""语音对话 WebSocket 接口。

完整流程：
前端流式发送 PCM 音频 -> 后端流式转发给 ASR -> 等识别完成后调 LLM -> TTS 合成语音 -> 返回前端。

对话原始文本逐轮入库 (voice_chat_sessions / voice_chat_messages);
连接断开时会话收敛为 ended, 由内容摘要定时任务 (content_summary) 生成对话摘要。
"""

import asyncio
import base64
import contextlib
import json
import logging
import time
from uuid import UUID, uuid4

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from sqlalchemy import select

from app.api.deps import get_current_user_ws
from app.core.config import get_settings
from app.core.database import async_session_factory
from app.models.knowledge_point import KnowledgePoint
from app.models.outline import Outline
from app.models.user import User
from app.prompts.voice_chat_prompts import (
    MENTOR_VOICE_CHAT_SYSTEM_PROMPT,
    VOICE_CHAT_SYSTEM_PROMPT,
)
from app.services.ai_call import call_ai
from app.services.asr_client import AsrClient
from app.services.generation_jobs import generation_jobs
from app.services.history import build_kp_review_context
from app.services.kp_snapshot import build_kp_snapshot_block
from app.services.learning_preferences import build_preference_block
from app.services.model_resolver import resolve_ai_call
from app.services.voice_chat_audio import stream_voice_reply
from app.services.voice_chat_service import (
    append_voice_chat_message,
    create_voice_chat_session,
    end_voice_chat_session,
    persist_voice_reply,
)

router = APIRouter()
logger = logging.getLogger(__name__)
settings = get_settings()

# 未收到有效音频时的弱提醒话术（静音/发送失败均复用）
NO_AUDIO_HINT = "抱歉，我没听清，请再说一次～"


async def _get_system_prompt(outline_id: str, kp_id: str, user: User, style: str = "buddy") -> str | None:
    """根据知识点 ID 查询标题和描述，填充 prompt 模板。style 决定使用哪种对话风格。

    查询时校验 user_id 确保数据所有权；不属于当前用户返回 None。
    """
    async with async_session_factory() as db:
        result = await db.execute(
            select(KnowledgePoint.title, KnowledgePoint.description)
            .join(Outline, KnowledgePoint.outline_id == Outline.id)
            .where(
                KnowledgePoint.id == UUID(kp_id),
                KnowledgePoint.outline_id == UUID(outline_id),
                Outline.user_id == user.id,
            )
        )
        row = result.first()
        if row is None:
            return None
        kp_title = row[0]
        kp_description = row[1]

        # 注入该知识点的近期答题历史(最近 3 题及结果, 含问一问对话)
        question_history = await build_kp_review_context(db, user.id, UUID(kp_id))

        # 注入该知识点的学习快照(滚动更新的唯一摘要来源; 无快照时渲染为空)
        kp_snapshot = await build_kp_snapshot_block(db, user.id, UUID(kp_id))

        # 注入学习偏好(引导式创建时采集; 无偏好时渲染为空)
        learning_prefs = await build_preference_block(db, user.id, UUID(kp_id))
        from app.services.user_profile import build_user_profile_block

        profile_block = await build_user_profile_block(db, user.id)

    template = MENTOR_VOICE_CHAT_SYSTEM_PROMPT if style == "mentor" else VOICE_CHAT_SYSTEM_PROMPT
    return (
        template.format(
            kp_title=kp_title,
            kp_description=kp_description,
            question_history=question_history,
            kp_snapshot=kp_snapshot,
            learning_preferences=learning_prefs,
        )
        + profile_block
    )


async def _chat_with_llm(
    messages: list[dict[str, str]],
    user_id: UUID,
    style: str = "buddy",
    kp_id: UUID | None = None,
    evidence_snapshot: dict | None = None,
) -> str:
    """调用语音对话模型生成回答（功能点: voice_chat），支持用户自定义模型配置。

    mentor 风格使用更低的 temperature 以获得更稳定专注的回答。
    """
    temperature = 0.5 if style == "mentor" else 0.7
    async with async_session_factory() as db:
        if kp_id is not None:
            from app.services.material_grounding import generate_grounded, load_context

            evidence = await load_context(db, user_id, kp_id, snapshot=evidence_snapshot)
            if evidence is not None:
                text, _ = await generate_grounded(
                    db,
                    user_id,
                    kp_id,
                    "voice_chat",
                    messages,
                    temperature=temperature,
                    max_tokens=512,
                    context=evidence,
                )
                return text
        resolved = await resolve_ai_call(
            db=db,
            user_id=user_id,
            function_point="voice_chat",
            temperature=temperature,
        )
        logger.info(
            "语音对话 LLM 开始生成 (model=%s, temperature=%.1f, 历史消息数=%d)",
            resolved.model,
            resolved.temperature,
            len(messages),
        )
        start = time.monotonic()
        text = await call_ai(
            client=resolved.client,
            model=resolved.model,
            messages=messages,
            temperature=resolved.temperature,
            enable_thinking=resolved.enable_thinking,
            max_tokens=512,
        )
        logger.info(
            "语音对话 LLM 生成完成 (model=%s, 耗时 %.2fs, %d 字)",
            resolved.model,
            time.monotonic() - start,
            len(text),
        )
        return text


class VoiceTurnSkippedError(Exception):
    generation_failure = False


async def _handle_turn(
    websocket: WebSocket,
    first_chunk: bytes,
    history: list[dict[str, str]],
    user_id: UUID,
    style: str = "buddy",
    turn_index: int = 0,
    chat_session_id: UUID | None = None,
    kp_id: UUID | None = None,
    evidence_snapshot: dict | None = None,
) -> None:
    if not first_chunk or len(first_chunk) > 65536 or len(first_chunk) % 2:
        raise ValueError("录音数据无效，请重试")
    key = f"voice:{chat_session_id or uuid4()}:{turn_index}"
    try:
        async with (
            async_session_factory() as db,
            generation_jobs.run(
                db,
                user_id,
                "voice",
                key,
                context={
                    "kp_id": str(kp_id) if kp_id else None,
                    "session_id": str(chat_session_id) if chat_session_id else None,
                },
            ) as operation,
        ):
            from app.core.generation_context import assert_active_call

            await assert_active_call(str(user_id))
            async with asyncio.timeout(180):
                completed = await _process_voice_turn(
                    websocket,
                    first_chunk,
                    history,
                    user_id,
                    style,
                    turn_index,
                    chat_session_id,
                    kp_id,
                    evidence_snapshot,
                    operation_db=db,
                    operation_id=operation.id,
                )
            if not completed:
                raise VoiceTurnSkippedError()
    except VoiceTurnSkippedError:
        return


async def _process_voice_turn(
    websocket: WebSocket,
    first_chunk: bytes,
    history: list[dict[str, str]],
    user_id: UUID,
    style: str = "buddy",
    turn_index: int = 0,
    chat_session_id: UUID | None = None,
    kp_id: UUID | None = None,
    evidence_snapshot: dict | None = None,
    *,
    operation_db,
    operation_id: UUID,
) -> bool:
    """处理一轮完整的对话：ASR 流式转发 -> LLM -> TTS。

    chat_session_id 非空时, 本轮的用户话语与 AI 回复原始文本逐条入库
    (voice_chat_messages), 供结束后的摘要定时任务使用; 入库失败不阻断对话。
    """
    prefix = f"[语音对话][第{turn_index}轮]"
    turn_start = time.monotonic()
    checkpoint = turn_start

    def _log_step(message: str, *args: object) -> None:
        # 输出节点日志, 附带本步耗时与累计耗时
        nonlocal checkpoint
        now = time.monotonic()
        logger.info("%s " + message + " (本步 %.2fs / 累计 %.2fs)", prefix, *args, now - checkpoint, now - turn_start)
        checkpoint = now

    _log_step("开始处理, 收到首个音频块 (%d bytes)", len(first_chunk))

    if len(first_chunk) > 65536:
        raise ValueError("录音数据过大")
    asr_client = AsrClient()

    asr_task = None
    try:
        # 建立 ASR 连接 + 发送配置
        await asr_client.connect()
        _log_step("ASR 连接建立完成")
        await asr_client.send_config()
        _log_step("ASR 配置发送完成")

        # 发送第一个 PCM chunk
        await asr_client.send_chunk(first_chunk)

        # 后台收集 ASR 结果
        asr_text = ""

        async def _collect_asr_results() -> None:
            nonlocal asr_text
            async for text in asr_client.recv_results(require_final=True):
                logger.info("%s ASR 返回累计文本: %s", prefix, text)
                # result_type=full：每包是累计全文，包含重复推送及对先前文本的修正。
                asr_text = text

        asr_task = asyncio.create_task(_collect_asr_results())

        cancelled = False
        chunk_count = 1
        audio_bytes = len(first_chunk)

        # 继续接收前端音频，流式转发给 ASR
        try:
            while True:
                msg = await asyncio.wait_for(websocket.receive_text(), timeout=15)
                data = json.loads(msg)
                msg_type = data.get("type")

                if msg_type == "audio_chunk":
                    chunk = base64.b64decode(data["data"], validate=True)
                    chunk_count += 1
                    audio_bytes += len(chunk)
                    if not chunk or len(chunk) % 2 or len(chunk) > 65536 or audio_bytes > 32000 * 65:
                        cancelled = True
                        raise ValueError("单次录音最长 60 秒")
                    await asr_client.send_chunk(chunk)

                elif msg_type == "audio_cancel":
                    _log_step("用户取消本轮录音, 已转发 %d 块音频 (%d bytes)", chunk_count, audio_bytes)
                    cancelled = True
                    break

                elif msg_type == "audio_end":
                    _log_step(
                        "收到音频结束信号, 共转发 %d 块 (%d bytes, 约 %.1f 秒), 等待 ASR 最终结果",
                        chunk_count,
                        audio_bytes,
                        audio_bytes / 32000,
                    )
                    # 发送最后一帧，标记音频结束
                    await asr_client.send_chunk(b"", is_last=True)
                    break

        finally:
            if cancelled:
                # 立即中止 ASR，不等待结果
                asr_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await asr_task
            else:
                # 正常流程：等待 ASR 所有结果返回
                await asyncio.wait_for(asr_task, timeout=15)
                _log_step("ASR 结果全部返回")

        if cancelled:
            _log_step("本轮已取消, 流程结束")
            return False

        # ASR 文本到齐，发给 LLM
        asr_text = asr_text.strip()
        _log_step("ASR 识别完成, 文本: %s", asr_text or "(空)")
        await websocket.send_json({"type": "asr_text", "data": asr_text})

        # 识别结果为空（用户未说话/纯静音）：弱提醒后直接结束本轮，
        # 不调 LLM，避免前端空等
        if not asr_text:
            _log_step("ASR 结果为空, 发送弱提醒后结束本轮")
            await websocket.send_json({"type": "no_audio", "data": NO_AUDIO_HINT})
            return False

        # 原始文本入库：用户话语先落库，后续生成失败仍保留真实对话。
        if chat_session_id is not None:
            await append_voice_chat_message(chat_session_id, turn_index, "user", asr_text)

        # LLM 生成回答（带对话历史）
        await websocket.send_json({"type": "status", "data": "正在思考..."})
        history.append({"role": "user", "content": asr_text})
        llm_text = await _chat_with_llm(history, user_id, style, kp_id=kp_id, evidence_snapshot=evidence_snapshot)
        history.append({"role": "assistant", "content": llm_text})
        # 原始文本入库: AI 回复
        if chat_session_id is not None:
            await generation_jobs.lock(operation_db, user_id)
        await persist_voice_reply(operation_db, chat_session_id, turn_index, llm_text)
        await generation_jobs.finalize(operation_db, user_id, operation_id)
        await operation_db.commit()
        _log_step("LLM 回答生成完成 (%d 字): %s", len(llm_text), llm_text)
        await websocket.send_json({"type": "llm_text", "data": llm_text})

        # TTS 流式合成，攒够一定大小再发，避免前端播放时一段一段卡顿
        _log_step("开始 TTS 流式合成")
        flush_count, sent_bytes = await stream_voice_reply(llm_text, websocket.send_json)
        _log_step("TTS 音频全部发送完毕, 共 %d 段 (%d bytes)", flush_count, sent_bytes)
        _log_step("本轮对话全部完成")
        return True

    finally:
        if asr_task is not None and not asr_task.done():
            asr_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await asr_task
        await asr_client.close()


@router.websocket("/ws/voice-chat")
async def voice_chat_ws(
    websocket: WebSocket,
    outline_id: str = "",
    kp_id: str = "",
    style: str = "buddy",
) -> None:
    """语音对话 WebSocket 端点。

    通过 query params 传入知识点上下文和对话风格；音色由实例配置决定。
    """
    # 鉴权：验证 JWT token
    async with async_session_factory() as db:
        user = await get_current_user_ws(websocket, db)

    if user is None:
        await websocket.close(code=4001, reason="Unauthorized")
        return

    # 构建 system prompt（含数据所有权校验）
    system_prompt = await _get_system_prompt(outline_id, kp_id, user, style)
    if system_prompt is None:
        await websocket.close(code=4003, reason="Forbidden")
        return

    await websocket.accept()
    logger.info(
        "语音对话 WebSocket 已连接 (user=%s, outline=%s, kp=%s, style=%s)",
        user.id,
        outline_id,
        kp_id,
        style,
    )

    # 对话持久化: accept 之后再建会话行 (accept 失败则不产生孤儿 active 记录),
    # 原始文本逐轮入库; 失败返回 None, 只降级不阻断对话
    chat_session_id = await create_voice_chat_session(user.id, UUID(outline_id), UUID(kp_id), style)
    if chat_session_id is None:
        await websocket.send_json({"type": "error", "data": "暂时无法开始对话，请稍后重试"})
        await websocket.close(code=1011)
        return
    from app.ai_protocol.context import TraceContext
    from app.services.ai_tracing import current_trace, trace_id

    # TraceScopeMiddleware restores the request's trace context when the WebSocket ends.
    current_trace.set(TraceContext(trace_id("voice", chat_session_id or uuid4()), str(user.id)))

    evidence_snapshot = None
    if chat_session_id:
        from app.models.voice_chat import VoiceChatSession

        async with async_session_factory() as db:
            source_session = await db.get(VoiceChatSession, chat_session_id)
            evidence_snapshot = source_session.evidence_snapshot if source_session else None
    history: list[dict[str, str]] = [{"role": "system", "content": system_prompt}]
    turn_count = 0

    try:
        while True:
            msg = await websocket.receive_text()
            data = json.loads(msg)
            msg_type = data.get("type")

            if msg_type == "audio_chunk":
                first_chunk = base64.b64decode(data["data"], validate=True)
                await websocket.send_json({"type": "status", "data": "正在识别语音..."})
                await _handle_turn(
                    websocket,
                    first_chunk,
                    history,
                    user.id,
                    style,
                    turn_index=turn_count + 1,
                    chat_session_id=chat_session_id,
                    kp_id=UUID(kp_id),
                    evidence_snapshot=evidence_snapshot,
                )
                turn_count += 1

            elif msg_type == "audio_end":
                # 轮次内的 audio_end 由 _handle_turn 消费；到达外层说明本轮
                # 没有任何音频送达（前端发送失败等），回弱提醒避免前端空等
                logger.info("[语音对话] 外层收到 audio_end, 本轮无音频送达, 发送弱提醒 (user=%s)", user.id)
                await websocket.send_json({"type": "no_audio", "data": NO_AUDIO_HINT})

    except WebSocketDisconnect:
        logger.info("语音对话 WebSocket 已断开 (user=%s, 共 %d 轮)", user.id, turn_count)
        # 收敛会话: 标记 ended, 交由内容摘要定时任务生成对话摘要
        await end_voice_chat_session(chat_session_id, turn_count)
    except Exception:
        logger.exception("语音对话 WebSocket 异常")
        # 异常断开同样收敛会话, 已入库的原始文本不丢失
        await end_voice_chat_session(chat_session_id, turn_count)
        with contextlib.suppress(Exception):
            await websocket.send_json({"type": "error", "data": "服务器内部错误"})
