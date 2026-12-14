"""内容摘要定时任务。

为已结束的对答如流(语音对话)会话、已听完的轻松一课与静默的问一问对话生成
单项摘要, 并把各知识点的学习快照合并推进, 由 main.py 生命周期以固定间隔驱动
(镜像 lesson_scheduler 的结构):
  清扫卡死 -> 对答如流摘要 -> 轻松一课摘要 -> 问一问摘要 -> 卡片对话摘要 -> 知识点快照合并

轻松一课只为 listened_at 非空 (用户听完, 由 /easy-lessons/{id}/complete
写入) 的课堂生成摘要: 摘要代表用户真正听过的内容。问一问对话没有"结束"
信号, 以静默超过 dispute_summary_idle_minutes 且有实质追问作为生成门槛;
对话新增用户消息时摘要会被重置为 pending 等待重新生成 (dispute.py)。

摘要用途: 单项摘要不直接注入任何 prompt, 而是作为知识点学习快照
(kp_snapshot) 的合并材料; 快照是注入出题/对答如流/问一问/轻松一课
system prompt 的唯一摘要来源。每类单项摘要 ready 时在同一事务内标记对应
知识点快照待合并 (kp_snapshot.mark_snapshot_dirty)。

认领机制: 每轮按批取 summary_status in (pending, failed) 且尝试次数未达
上限的记录, 行级锁 (FOR UPDATE SKIP LOCKED) 翻转为 generating 后提交,
再执行 AI 调用; 成功写 ready, 失败写 failed (下一轮重试, 直至上限)。
generating 卡死 (进程崩溃) 由清扫阶段重置回 pending。

摘要日期按统一时钟计算。
"""

import asyncio
import logging
from datetime import timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import and_, delete, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import local_date_of
from app.core.clock import now as clock_now
from app.core.config import get_settings
from app.core.database import async_session_factory
from app.models.dispute import Dispute
from app.models.easy_lesson import EasyLesson
from app.models.knowledge_card import CardChatConversation, CardChatMessage
from app.models.knowledge_point import KnowledgePoint
from app.models.lesson_chat import LessonChatConversation
from app.models.outline import Outline
from app.models.question import Question
from app.models.response import Response
from app.models.session import Session
from app.models.voice_chat import VoiceChatSession
from app.prompts.knowledge_card_prompts import CARD_CHAT_DIGEST_PROMPT
from app.prompts.summary_prompts import (
    DISPUTE_SUMMARY_PROMPT,
    LESSON_SUMMARY_PROMPT,
    VOICE_CHAT_SUMMARY_PROMPT,
)
from app.schemas.ai_response import CardChatDigestAIResponse, DisputeSummaryAIResponse
from app.services import card_chat
from app.services.ai_call import resolve_and_call_ai_json, resolve_and_call_ai_text
from app.services.ai_tracing import traced_resource
from app.services.history import format_review_dialogue
from app.services.kp_snapshot import mark_snapshot_dirty, run_snapshot_merges
from app.services.lesson_chat_summary import run_lesson_chat_summaries
from app.services.question_requirements import normalize_question_requirements
from app.services.voice_chat_service import build_dialogue_text
from app.utils.question_content import question_context_text

logger = logging.getLogger(__name__)

# 摘要生成温度: 追求忠实概括, 用低温度
_SUMMARY_TEMPERATURE = 0.3

_STYLE_LABELS = {
    "buddy": "学伴模式(轻松平等的复习闲聊)",
    "mentor": "导师模式(深度追问式引导)",
}

# 对话文本注入摘要 prompt 的总长度上限 (超长会话截尾保头, 摘要仍可靠)
_MAX_DIALOGUE_CHARS = 20000
_MAX_SCRIPT_CHARS = 20000

# 问一问摘要: 单条消息截断长度与题干截断长度 (摘要需要完整对话, 条数不设限)
_DISPUTE_MSG_CHARS = 1000
_DISPUTE_STEM_CHARS = 200


# ---------------------------------------------------------------------------
# 摘要生成
# ---------------------------------------------------------------------------


@traced_resource("voice", "chat_session")
async def generate_voice_chat_summary(db: AsyncSession, chat_session: VoiceChatSession) -> str | None:
    """为单个已结束语音对话会话生成摘要, 返回摘要文本; 无有效内容返回 None。

    调用方负责认领 (summary_status/summary_attempts) 与结果落库。
    """
    dialogue_text = await build_dialogue_text(db, chat_session.id)
    if not dialogue_text.strip():
        return None
    if len(dialogue_text) > _MAX_DIALOGUE_CHARS:
        dialogue_text = dialogue_text[:_MAX_DIALOGUE_CHARS] + "\n...(后续对话已截断)"

    kp_result = await db.execute(
        select(KnowledgePoint.title, KnowledgePoint.description).where(KnowledgePoint.id == chat_session.kp_id)
    )
    kp_row = kp_result.first()
    kp_title = kp_row[0] if kp_row else "(未知知识点)"
    kp_description = (kp_row[1] if kp_row else "") or ""

    prompt = VOICE_CHAT_SUMMARY_PROMPT.format(
        kp_title=kp_title,
        kp_description=kp_description,
        style_label=_STYLE_LABELS.get(chat_session.style, chat_session.style),
        chat_date=local_date_of(chat_session.created_at).isoformat(),
        dialogue_text=dialogue_text,
    )
    summary = await resolve_and_call_ai_text(
        db=db,
        user_id=chat_session.user_id,
        function_point="voice_chat_summary",
        messages=[{"role": "system", "content": prompt}],
        temperature=_SUMMARY_TEMPERATURE,
    )
    return summary.strip()


@traced_resource("lesson", "lesson")
async def generate_lesson_summary(db: AsyncSession, lesson: EasyLesson) -> str | None:
    """为单个已就绪轻松一课生成内容摘要, 返回摘要文本; 无文稿返回 None。

    调用方负责认领 (summary_status/summary_attempts) 与结果落库。
    """
    script_text = (lesson.script_text or "").strip()
    if not script_text:
        return None
    if len(script_text) > _MAX_SCRIPT_CHARS:
        script_text = script_text[:_MAX_SCRIPT_CHARS] + "\n...(后续文稿已截断)"

    # 多知识点课堂: 标题为全部 KP 的顿号连接 (LESSON_SUMMARY_PROMPT 模板不变)
    all_kp_ids = lesson.effective_kp_ids
    title_rows = (
        await db.execute(select(KnowledgePoint.id, KnowledgePoint.title).where(KnowledgePoint.id.in_(all_kp_ids)))
    ).all()
    title_map = {**lesson.archived_kp_titles, **{row[0]: row[1] for row in title_rows}}
    kp_title = "、".join(t for t in (title_map.get(kid, "") for kid in all_kp_ids) if t) or "(未知知识点)"

    domain = (await db.execute(select(Outline.domain).where(Outline.id == lesson.outline_id))).scalar_one_or_none()

    prompt = LESSON_SUMMARY_PROMPT.format(
        kp_title=kp_title,
        domain=domain or (lesson.archive_context or {}).get("outline_domain", "(未知领域)"),
        lesson_date=lesson.lesson_date.isoformat(),
        script_text=script_text,
    )
    summary = await resolve_and_call_ai_text(
        db=db,
        user_id=lesson.user_id,
        function_point="lesson_summary",
        messages=[{"role": "system", "content": prompt}],
        temperature=_SUMMARY_TEMPERATURE,
    )
    return summary.strip()


@traced_resource("dispute", "dispute")
async def generate_dispute_summary(
    db: AsyncSession, dispute: Dispute
) -> tuple[str | None, list[Any] | None, UUID | None, UUID | None]:
    """为单条问一问对话生成摘要, 同一次 AI 调用提取用户对出题的明确要求。

    返回 (摘要文本, 出题要求列表, user_id, kp_id); 无实质追问 (仅问候语或
    全部跑题) 时摘要为 None (调用方写 skipped)。出题要求为 None 表示 AI
    未返回该字段 (调用方保留旧值, 失败解耦); 空列表表示确认无要求。
    列表元素未清洗 (schema 刻意宽松), 落库前必须过 normalize_question_requirements。
    调用方负责认领与结果落库。
    """
    row = (
        await db.execute(
            select(Session.user_id, Question.kp_id, Question.content_json)
            .select_from(Response)
            .join(Session, Response.session_id == Session.id)
            .join(Question, Response.question_id == Question.id)
            .where(Response.id == dispute.response_id)
        )
    ).first()
    if row is None:
        return None, None, None, None
    user_id, kp_id, content = row

    # 完整对话 (条数不设限), 去掉问候语与跑题回复; 空 = 无实质追问
    dialogue_lines = format_review_dialogue(dispute.dialogue_json, max_msgs=None, max_chars=_DISPUTE_MSG_CHARS)
    if not dialogue_lines:
        return None, None, user_id, kp_id
    dialogue_text = "\n".join(dialogue_lines)
    if len(dialogue_text) > _MAX_DIALOGUE_CHARS:
        dialogue_text = dialogue_text[:_MAX_DIALOGUE_CHARS] + "\n...(后续对话已截断)"

    kp_title = "(未知知识点)"
    if kp_id is not None:
        kp_title = (
            await db.execute(select(KnowledgePoint.title).where(KnowledgePoint.id == kp_id))
        ).scalar_one_or_none() or "(未知知识点)"

    stem = question_context_text(content or {})
    if len(stem) > _DISPUTE_STEM_CHARS:
        stem = stem[:_DISPUTE_STEM_CHARS] + "..."

    prompt = DISPUTE_SUMMARY_PROMPT.format(
        kp_title=kp_title,
        question_stem=stem or "(未知题干)",
        dispute_date=local_date_of(dispute.created_at).isoformat(),
        dialogue_text=dialogue_text,
    )
    data = await resolve_and_call_ai_json(
        db=db,
        user_id=user_id,
        function_point="dispute_summary",
        messages=[{"role": "system", "content": prompt}],
        schema=DisputeSummaryAIResponse,
        temperature=_SUMMARY_TEMPERATURE,
    )
    return data.summary.strip(), data.question_requirements, user_id, kp_id


# ---------------------------------------------------------------------------
# 调度: 清扫 -> 认领生成
# ---------------------------------------------------------------------------


async def _sweep_stale_generating(db: AsyncSession) -> None:
    """把卡在 generating 超过阈值的记录重置回 pending (进程崩溃恢复)。"""
    settings = get_settings()
    stale_threshold = clock_now() - timedelta(minutes=settings.content_summary_stale_generating_minutes)

    for model in (VoiceChatSession, EasyLesson, Dispute, CardChatConversation, LessonChatConversation):
        result = await db.execute(
            update(model)
            .where(
                and_(
                    model.summary_status == "generating",
                    model.updated_at < stale_threshold,
                )
            )
            .values(summary_status="pending")
        )
        if result.rowcount:
            logger.info("摘要清扫: %s 有 %d 条卡死记录重置回 pending", model.__tablename__, result.rowcount)
    await db.commit()


def _claimable_filter(model) -> list:
    """可认领条件: pending/failed 且尝试次数未达上限。"""
    settings = get_settings()
    return [
        model.summary_status.in_(("pending", "failed")),
        model.summary_attempts < settings.content_summary_max_attempts,
    ]


async def _claim(db: AsyncSession, model, row_id: UUID) -> bool:
    """行级锁认领单条记录: 复核状态后翻转为 generating 并累计尝试次数。

    返回是否认领成功 (被其他进程锁定或状态已变化时返回 False)。
    """
    locked = await db.execute(select(model).where(model.id == row_id).with_for_update(skip_locked=True))
    row = locked.scalar_one_or_none()
    if row is None or row.summary_status not in ("pending", "failed"):
        return False
    row.summary_status = "generating"
    row.summary_attempts += 1
    await db.commit()
    return True


async def _run_voice_chat_summaries(db: AsyncSession) -> int:
    """认领并生成一批对答如流对话摘要, 返回完成条数。"""
    result = await db.execute(
        select(VoiceChatSession.id)
        .where(
            and_(
                VoiceChatSession.status == "ended",
                *_claimable_filter(VoiceChatSession),
            )
        )
        .order_by(VoiceChatSession.ended_at.desc())
    )
    candidate_ids = [row[0] for row in result.all()]

    done = 0
    for cid in candidate_ids:
        if not await _claim(db, VoiceChatSession, cid):
            continue
        chat_session = await db.get(VoiceChatSession, cid)
        if chat_session is None:
            continue
        try:
            summary = await generate_voice_chat_summary(db, chat_session)
        except Exception:
            logger.exception("对答如流摘要生成失败: session=%s, attempts=%d", cid, chat_session.summary_attempts)
            chat_session.summary_status = "failed"
            await db.commit()
            continue
        if summary is None:
            chat_session.summary_status = "skipped"
        else:
            chat_session.summary = summary
            chat_session.summary_status = "ready"
            chat_session.summary_generated_at = clock_now()
            # 同一事务内标记知识点快照待合并
            await mark_snapshot_dirty(db, chat_session.user_id, chat_session.kp_id)
            done += 1
            logger.info("对答如流摘要生成完成: session=%s, %d 字", cid, len(summary))
        await db.commit()
    return done


async def _run_lesson_summaries(db: AsyncSession) -> int:
    """认领并生成一批轻松一课内容摘要, 返回完成条数。

    只为"已听完"的课堂生成摘要 (listened_at 非空, 由 /complete 接口写入):
    摘要代表用户真正听过的内容, 未听完的课堂不消耗 AI 成本。
    """
    result = await db.execute(
        select(EasyLesson.id)
        .where(
            and_(
                EasyLesson.status == "ready",
                EasyLesson.listened_at.is_not(None),
                *_claimable_filter(EasyLesson),
            )
        )
        .order_by(EasyLesson.created_at.desc())
    )
    candidate_ids = [row[0] for row in result.all()]

    done = 0
    for lid in candidate_ids:
        if not await _claim(db, EasyLesson, lid):
            continue
        lesson = await db.get(EasyLesson, lid)
        if lesson is None:
            continue
        try:
            summary = await generate_lesson_summary(db, lesson)
        except Exception:
            logger.exception("轻松一课摘要生成失败: lesson=%s, attempts=%d", lid, lesson.summary_attempts)
            lesson.summary_status = "failed"
            await db.commit()
            continue
        if summary is None:
            lesson.summary_status = "skipped"
        else:
            lesson.summary = summary
            lesson.summary_status = "ready"
            lesson.summary_generated_at = clock_now()
            # 同一事务内标记知识点快照待合并 (多知识点课堂逐个标脏)
            for kp_id in lesson.effective_kp_ids:
                await mark_snapshot_dirty(db, lesson.user_id, kp_id)
            done += 1
            logger.info("轻松一课摘要生成完成: lesson=%s, %d 字", lid, len(summary))
        await db.commit()
    return done


async def _run_dispute_summaries(db: AsyncSession) -> int:
    """认领并生成一批问一问对话摘要, 返回完成条数。

    问一问对话没有"结束"信号 (append-only, 用户可从答题历史随时重入),
    以静默超过 dispute_summary_idle_minutes 作为生成门槛; 生成后复核
    updated_at, 若生成期间有新消息写入则丢弃本次结果等待下个静默窗口
    (chat_dispute 追加消息时也会把既有摘要显式重置回 pending)。
    """
    settings = get_settings()
    idle_before = clock_now() - timedelta(minutes=settings.dispute_summary_idle_minutes)
    result = await db.execute(
        select(Dispute.id)
        .where(
            and_(
                Dispute.updated_at < idle_before,
                *_claimable_filter(Dispute),
            )
        )
        .order_by(Dispute.updated_at.desc())
    )
    candidate_ids = [row[0] for row in result.all()]

    done = 0
    for did in candidate_ids:
        if not await _claim(db, Dispute, did):
            continue
        dispute = await db.get(Dispute, did)
        if dispute is None:
            continue
        claimed_updated_at = dispute.updated_at
        try:
            summary, requirements, user_id, kp_id = await generate_dispute_summary(db, dispute)
        except Exception:
            logger.exception("问一问摘要生成失败: dispute=%s, attempts=%d", did, dispute.summary_attempts)
            dispute.summary_status = "failed"
            await db.commit()
            continue
        # 竞态复核: AI 调用期间对话有新消息 (updated_at 变化) 则不写回过期摘要
        await db.refresh(dispute)
        if dispute.updated_at != claimed_updated_at:
            logger.info("问一问摘要生成期间有新消息, 丢弃本次结果: dispute=%s", did)
            dispute.summary_status = "pending"
            await db.commit()
            continue
        if summary is None:
            dispute.summary_status = "skipped"
        else:
            dispute.summary = summary
            # 出题要求提取: 字段缺失 (None) 保留旧值 (失败解耦); 列表 (含空) 覆盖 —
            # 空列表是"对话定稿后确认无要求/已撤回"的正常语义
            if requirements is not None:
                dispute.question_requirements = normalize_question_requirements(requirements)
            dispute.summary_status = "ready"
            dispute.summary_generated_at = clock_now()
            # 同一事务内标记知识点快照待合并 (无 kp 的题目不标)
            if user_id is not None and kp_id is not None:
                await mark_snapshot_dirty(db, user_id, kp_id)
            done += 1
            logger.info("问一问摘要生成完成: dispute=%s, %d 字", did, len(summary))
        await db.commit()
    return done


async def generate_card_chat_digest(db: AsyncSession, conv: CardChatConversation) -> tuple[str | None, int, bool]:
    """增量滚动 digest: previous digest + 水位线后新消息 (含墓碑段)。

    返回 (digest 或 None=无材料, 新水位线, 是否截断残留): 墓碑只影响聊天上下文
    与 UI, digest 必须消化它们之后调度器才能物理删除 (清空语义红线)。
    """
    kp = await db.get(KnowledgePoint, conv.kp_id)
    kp_title = kp.title if kp is not None else "(已删除知识点)"
    rows = await db.execute(
        select(CardChatMessage).where(CardChatMessage.conversation_id == conv.id).order_by(CardChatMessage.seq)
    )
    material, new_upto, truncated = card_chat.build_digest_material(list(rows.scalars().all()), conv.summary_upto_seq)
    if not material:
        return None, conv.summary_upto_seq, False
    prompt = CARD_CHAT_DIGEST_PROMPT.format(
        kp_title=kp_title,
        previous_digest=conv.summary or "(首次摘要, 无历史)",
        new_messages=material,
    )
    data = await resolve_and_call_ai_json(
        db=db,
        user_id=conv.user_id,
        function_point="card_chat_summary",
        messages=[{"role": "system", "content": prompt}],
        schema=CardChatDigestAIResponse,
        temperature=0.3,
    )
    digest = (data.digest or "").strip()
    if not digest:
        return None, conv.summary_upto_seq, False
    return digest, new_upto, truncated


async def _run_card_chat_summaries(db: AsyncSession) -> int:
    """认领并生成一批卡片对话增量滚动 digest, 返回完成条数。

    门槛 = 静默超 card_chat_summary_idle_minutes 且 (水位线后有未消化新消息
    或 cleared_upto_seq > summary_upto_seq 的未消化墓碑); ready 行不可再认领
    (一切新增材料路径 -- 新消息/清空 -- 都会翻回 pending)。
    digest ready 时同一事务内: 标快照脏 + 物理删除已消化墓碑消息。
    """
    settings = get_settings()
    idle_before = clock_now() - timedelta(minutes=settings.card_chat_summary_idle_minutes)
    has_new_messages = (
        select(CardChatMessage.id)
        .where(
            CardChatMessage.conversation_id == CardChatConversation.id,
            CardChatMessage.seq > CardChatConversation.summary_upto_seq,
        )
        .exists()
    )
    has_tombstones = CardChatConversation.cleared_upto_seq > CardChatConversation.summary_upto_seq
    result = await db.execute(
        select(CardChatConversation.id)
        .where(
            and_(
                CardChatConversation.updated_at < idle_before,
                *_claimable_filter(CardChatConversation),
                or_(has_new_messages, has_tombstones),
            )
        )
        .order_by(CardChatConversation.updated_at.desc())
    )
    candidate_ids = [row[0] for row in result.all()]

    done = 0
    for cid in candidate_ids:
        # 行级锁认领 (照 _claim 写法, 门槛已在候选查询复核): 翻转 generating 先提交
        locked = await db.execute(
            select(CardChatConversation).where(CardChatConversation.id == cid).with_for_update(skip_locked=True)
        )
        claimed = locked.scalar_one_or_none()
        if claimed is None or claimed.summary_status not in ("pending", "failed"):
            continue
        claimed.summary_status = "generating"
        claimed.summary_attempts += 1
        await db.commit()

        # updated_at 带 onupdate: commit 后属性过期, 必须 refresh 再读 (竞态基准)
        conv = claimed
        await db.refresh(conv)
        claimed_updated_at = conv.updated_at
        try:
            digest, new_upto, truncated = await generate_card_chat_digest(db, conv)
        except Exception:
            logger.exception("卡片对话 digest 生成失败: conv=%s, attempts=%d", cid, conv.summary_attempts)
            conv.summary_status = "failed"
            await db.commit()
            continue
        # 竞态复核: AI 调用期间有新消息/清空 (updated_at 变化) 则丢弃本次结果
        await db.refresh(conv)
        if conv.updated_at != claimed_updated_at:
            logger.info("卡片对话 digest 生成期间有新消息/清空, 丢弃本次结果: conv=%s", cid)
            conv.summary_status = "pending"
            await db.commit()
            continue
        if digest is None:
            conv.summary_status = "skipped"
        else:
            conv.summary = digest
            conv.summary_generated_at = clock_now()
            conv.summary_upto_seq = new_upto
            # 截断残留: 回 pending 等下个静默窗续 merge (水位线只到准入项, 不丢数据)
            conv.summary_status = "pending" if truncated else "ready"
            await mark_snapshot_dirty(db, conv.user_id, conv.kp_id)
            bound = card_chat.deletable_seq_bound(conv.cleared_upto_seq, conv.summary_upto_seq)
            if bound > 0:
                await db.execute(
                    delete(CardChatMessage).where(
                        CardChatMessage.conversation_id == conv.id,
                        CardChatMessage.seq <= bound,
                    )
                )
                logger.info("卡片对话墓碑消息已物理删除: conv=%s, seq<=%d", cid, bound)
            done += 1
            logger.info("卡片对话 digest 生成完成: conv=%s, %d 字, 水位=%d", cid, len(digest), new_upto)
        await db.commit()
    return done


async def tick() -> None:
    """执行一轮内容摘要调度: 清扫 -> 对答如流 -> 轻松一课 -> 问一问 -> 卡片对话 -> 快照合并。

    每阶段独立容错; 阶段顺序保证本 tick 内 ready 的单项摘要立即被快照阶段合并。
    """
    async with async_session_factory() as db:
        try:
            await _sweep_stale_generating(db)
        except Exception:
            logger.exception("内容摘要清扫阶段异常")
            await db.rollback()

        try:
            await _run_voice_chat_summaries(db)
        except Exception:
            logger.exception("对答如流摘要阶段异常")
            await db.rollback()

        try:
            await _run_lesson_summaries(db)
        except Exception:
            logger.exception("轻松一课摘要阶段异常")
            await db.rollback()

        try:
            await _run_dispute_summaries(db)
        except Exception:
            logger.exception("问一问摘要阶段异常")
            await db.rollback()

        try:
            await _run_card_chat_summaries(db)
        except Exception:
            logger.exception("卡片对话摘要阶段异常")
            await db.rollback()

        try:
            await run_lesson_chat_summaries(db)
        except Exception:
            logger.exception("课程答疑摘要阶段异常")
            await db.rollback()

        try:
            await run_snapshot_merges(db)
        except Exception:
            logger.exception("知识点快照合并阶段异常")
            await db.rollback()


async def summary_scheduler_loop() -> None:
    """内容摘要调度器主循环: 先执行一次 (重启恢复), 之后按固定间隔轮询。"""
    settings = get_settings()
    interval = settings.content_summary_interval_seconds
    logger.info("内容摘要调度器已启动, 周期 %d 秒", interval)
    while True:
        try:
            await tick()
        except asyncio.CancelledError:
            logger.info("内容摘要调度器收到取消信号, 正在退出")
            raise
        except Exception:
            logger.exception("内容摘要调度器循环异常")

        await asyncio.sleep(interval)
