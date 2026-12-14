"""辩论持久化状态机。AI 调用不持行锁；每个阶段按 revision 原子写回。"""

import asyncio
import logging
import random
from collections.abc import Callable
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import now
from app.core.database import async_session_factory
from app.models.debate import DebateMessage, DebateSession, DebateSummary
from app.models.knowledge_point import KnowledgePoint
from app.models.outline import Outline
from app.schemas.debate import DebateJudgment, DebateSetup, DebateTopic
from app.services import debate_ai
from app.services.ai_call import AIResponseError
from app.services.ai_tracing import traced_resource
from app.services.debate_rules import ASSIST_LIMIT, BUSY_PHASES, opposite, score_award, score_totals, score_turn
from app.services.generation_jobs import generation_jobs
from app.services.kp_snapshot import build_kp_snapshot_block, mark_snapshot_dirty
from app.services.learning_preferences import build_preference_block
from app.services.task_guard import action_running, worker_action
from app.services.web_evidence import public_topic, with_web_sources

logger = logging.getLogger(__name__)
_tasks: dict[UUID, asyncio.Task] = {}


def has_live_task(session_id: UUID) -> bool:
    task = _tasks.get(session_id)
    return task is not None and not task.done()


async def owned(db: AsyncSession, session_id: UUID, user_id: UUID, *, lock: bool = False) -> DebateSession:
    if lock:
        await generation_jobs.lock(db, user_id)
    query = select(DebateSession).where(DebateSession.id == session_id, DebateSession.user_id == user_id)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    row = (await db.scalars(query)).one_or_none()
    if row is None:
        raise HTTPException(404, "辩论不存在")
    return row


async def list_sessions(db: AsyncSession, user_id: UUID, category: str | None, offset: int, limit: int):
    query = select(DebateSession).where(DebateSession.user_id == user_id)
    if category == "ongoing":
        query = query.where(DebateSession.status.in_(("preparing", "ready", "active")))
    elif category == "finished":
        query = query.where(DebateSession.status == "finished")
    rows = list(
        (
            await db.scalars(
                query.order_by(DebateSession.created_at.desc(), DebateSession.id.desc()).offset(offset).limit(limit + 1)
            )
        ).all()
    )
    return {
        "sessions": [await payload(db, row, with_messages=False) for row in rows[:limit]],
        "has_more": len(rows) > limit,
    }


async def delete_ongoing(db: AsyncSession, session_id: UUID, user_id: UUID):
    row = await owned(db, session_id, user_id, lock=True)
    if row.status not in ("preparing", "ready", "active"):
        raise HTTPException(409, "只能删除进行中的辩论")
    await generation_jobs.finish_resource(db, user_id, f"debate-prepare:{row.id}", cancelled=True)
    delivered = await db.scalar(
        select(DebateMessage.id)
        .where(
            DebateMessage.session_id == row.id,
            DebateMessage.origin.in_(("opponent", "assist")),
        )
        .limit(1)
    )
    await generation_jobs.finish_resource(db, user_id, f"debate-match:{row.id}", cancelled=not delivered)
    await db.delete(row)
    await db.commit()
    # 先提交删除，再停止后台调用；其他进程的阶段写回会因记录不存在而失效。
    cancel_task(session_id)


async def messages(db: AsyncSession, session_id: UUID, *, before: int | None = None, limit: int = 12):
    query = select(DebateMessage).where(DebateMessage.session_id == session_id)
    if before is not None:
        query = query.where(DebateMessage.sequence < before)
    rows = list((await db.scalars(query.order_by(DebateMessage.sequence.desc()).limit(limit))).all())
    return list(reversed(rows))


def message_payload(row: DebateMessage) -> dict:
    return {
        "id": str(row.id),
        "sequence": row.sequence,
        "side": row.side,
        "origin": row.origin,
        "content": row.content,
        "judgment": row.judgment,
    }


async def payload(db: AsyncSession, row: DebateSession, *, with_messages: bool = True) -> dict:
    return {
        "id": str(row.id),
        "outline_id": str(row.outline_id) if row.outline_id else None,
        "goal_name": row.goal_name,
        "custom_title": row.custom_title,
        "round_limit": row.round_limit,
        "round_number": min(row.round_limit, len(row.score_events) // 2 + 1) if row.round_limit else None,
        "scored_turns": len(row.score_events),
        "score_events": row.score_events,
        "scores": score_totals(row.score_events),
        "status": row.status,
        "phase": row.phase,
        "user_side": row.user_side,
        "user_mascot": row.user_mascot,
        "opponent_mascot": row.opponent_mascot,
        "opponent_level": row.opponent_level,
        "topic": public_topic(row.topic),
        "sources": row.sources,
        "balance": row.balance,
        "match_point": row.match_point,
        "winner": row.winner,
        "finish_reason": row.finish_reason,
        "assists_remaining": ASSIST_LIMIT - row.assists_used,
        "error": row.error,
        "recap": row.recap,
        "messages": [message_payload(m) for m in await messages(db, row.id)] if with_messages else [],
        "created_at": row.created_at.isoformat(),
    }


async def recover(db: AsyncSession, row: DebateSession) -> None:
    """与现有单 worker 任务机制一致；服务重启后可从持久化阶段重试。"""
    if row.phase not in BUSY_PHASES or row.error or row.id in _tasks or await action_running("debate", row.id):
        return
    locked = await owned(db, row.id, row.user_id, lock=True)
    if locked.phase in BUSY_PHASES and not locked.error and locked.id not in _tasks:
        locked.revision += 1  # 让旧进程/旧阶段结果失效
        locked.error = "准备已中断，可点击重试继续" if locked.status == "preparing" else "处理已中断，可点击重试继续"
        await db.commit()


async def lock_creation(db: AsyncSession, user_id: UUID) -> None:
    await db.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(str(user_id), 42107))))


async def create(db: AsyncSession, user_id: UUID, body) -> DebateSession:
    # 同一用户的首次创建串行化，连点和网络重发只创建一个任务。
    await lock_creation(db, user_id)
    existing = await db.scalar(
        select(DebateSession).where(
            DebateSession.user_id == user_id,
            DebateSession.request_id == body.request_id,
        )
    )
    if existing:
        if (
            existing.outline_id != body.outline_id
            or existing.custom_title != body.custom_title
            or (existing.round_limit is not None and existing.round_limit != body.round_limit)
        ):
            raise HTTPException(409, "请求内容已变化，请重新提交")
        return existing
    return await _create_session(db, user_id, body)


async def _create_session(db: AsyncSession, user_id: UUID, body) -> DebateSession:
    outline = await db.scalar(select(Outline).where(Outline.id == body.outline_id, Outline.user_id == user_id))
    if not outline:
        raise HTTPException(404, "学习目标不存在")
    if not await db.scalar(
        select(KnowledgePoint.id)
        .where(
            KnowledgePoint.outline_id == outline.id,
            KnowledgePoint.removed_at.is_(None),
        )
        .limit(1)
    ):
        raise HTTPException(409, "这个目标还没有知识点，请先完善学习目标")
    row = DebateSession(
        user_id=user_id,
        outline_id=outline.id,
        goal_name=outline.domain,
        custom_title=body.custom_title,
        round_limit=body.round_limit,
        request_id=body.request_id,
        user_mascot=body.mascot,
        opponent_mascot=random.choice([m for m in ("glyph", "fold", "hollow") if m != body.mascot]),
    )
    db.add(row)
    await db.flush()
    await generation_jobs.reserve(
        db, user_id, "debate_prepare", f"debate-prepare:{row.id}", context={"session_id": str(row.id)}
    )
    return row


async def add_message(db, row, *, content: str, origin: str, side: str, request_id: UUID):
    latest = await db.scalar(select(func.max(DebateMessage.sequence)).where(DebateMessage.session_id == row.id))
    message = DebateMessage(
        session_id=row.id,
        sequence=(latest or 0) + 1,
        content=content,
        origin=origin,
        side=side,
        request_id=request_id,
    )
    db.add(message)
    await db.flush()
    return message


async def start(db: AsyncSession, row: DebateSession, side: str, opponent_level: str = "standard"):
    if row.status == "active" and row.user_side == side and row.opponent_level == opponent_level:
        return
    if row.status != "ready":
        raise HTTPException(409, "辩题尚未就绪或已开始")
    if row.custom_title and row.phase != "choosing":
        raise HTTPException(409, "请先确认场景与讨论边界")
    await generation_jobs.reserve(
        db,
        row.user_id,
        "debate_match",
        f"debate-match:{row.id}",
        context={"session_id": str(row.id), "rounds": row.round_limit or 5},
    )
    row.user_side = side
    row.opponent_level = opponent_level
    row.status = "active"
    row.phase = "awaiting_user" if side == "pro" else "opponent"
    row.revision += 1


async def confirm_setup(row: DebateSession, body: DebateSetup) -> None:
    if not row.custom_title or row.status != "ready" or row.phase not in {"editing", "choosing"}:
        raise HTTPException(409, "当前无法编辑本场场景")
    topic = dict(row.topic)
    unchanged = topic["context"] == body.context and topic["boundaries"] == body.boundaries
    if row.phase == "choosing":
        if unchanged:
            return
        raise HTTPException(409, "本场场景已确认，请刷新后继续")
    topic.update(context=body.context, context_label="", boundaries=body.boundaries)
    if not unchanged:
        topic["facts"] = []  # 场景已由用户调整，不再沿用旧场景的假设。
    row.topic = topic
    row.phase = "choosing"
    row.revision += 1


async def send(db: AsyncSession, row: DebateSession, body, *, assist: bool = False):
    existing = await db.scalar(
        select(DebateMessage.id).where(
            DebateMessage.session_id == row.id,
            DebateMessage.request_id == body.request_id,
        )
    )
    if existing or row.pending_request == body.request_id:
        return
    if row.status != "active" or row.phase != "awaiting_user" or row.error:
        raise HTTPException(409, "请等待当前发言处理完成")
    if assist and row.assists_used >= ASSIST_LIMIT:
        raise HTTPException(409, "本场 AI 帮忙次数已用完")
    row.revision += 1
    row.pending_request = body.request_id
    row.phase = "assisting" if assist else "judging"
    if not assist:
        await add_message(db, row, content=body.content, origin="user", side=row.user_side, request_id=body.request_id)


async def mutate(session_id: UUID, revision: int, change: Callable) -> bool:
    async with async_session_factory() as db:
        owner = await db.scalar(select(DebateSession.user_id).where(DebateSession.id == session_id))
        if owner is None:
            return False
        await generation_jobs.lock(db, owner)
        row = await db.scalar(select(DebateSession).where(DebateSession.id == session_id).with_for_update())
        if row is None or row.revision != revision:
            return False
        result = change(db, row)
        if asyncio.iscoroutine(result):
            await result
        await db.commit()
        return True


async def stage(session_id: UUID, revision: int, phase: str):
    await mutate(session_id, revision, lambda _db, row: setattr(row, "phase", phase))


async def prepare_session(db: AsyncSession, row: DebateSession, revision: int):
    candidates = list(
        (
            await db.scalars(
                select(KnowledgePoint)
                .where(
                    KnowledgePoint.outline_id == row.outline_id,
                    KnowledgePoint.removed_at.is_(None),
                )
                .order_by(KnowledgePoint.chapter_index, KnowledgePoint.order_index)
            )
        ).all()
    )
    # 所有标题可供选择；描述预算有界，避免大目标把整个上下文挤满。
    if len(candidates) > 120:
        # 大目标均匀选取章节位置，避免始终只覆盖最前面的知识。
        candidates = [candidates[round(i * (len(candidates) - 1) / 119)] for i in range(120)]
    ids = [kp.id for kp in candidates]
    recent = list(
        (
            await db.scalars(
                select(DebateSession.topic)
                .where(
                    DebateSession.user_id == row.user_id,
                    DebateSession.outline_id == row.outline_id,
                    DebateSession.topic.is_not(None),
                )
                .order_by(DebateSession.created_at.desc())
                .limit(8)
            )
        ).all()
    )
    context = {
        "goal": row.goal_name,
        "knowledge_points": [
            {
                "id": str(kp.id),
                "title": kp.title,
                "description": kp.description[:600],
                "references": kp.reference_links or [],
            }
            for kp in candidates
        ],
        "preferences": await build_preference_block(db, row.user_id, ids),
        "learning_snapshot": await build_kp_snapshot_block(db, row.user_id, ids),
        "recent_topics": [topic.get("title", "") for topic in recent],
    }
    if row.custom_title:
        context.update(custom_title=row.custom_title, recent_topics=[])
        check = await debate_ai.check_custom_topic(db, row.user_id, context)
        if not check.suitable:
            topic = DebateTopic(suitable=False, reason=check.reason, suggested_title=check.suggested_title)
        else:
            topic = await debate_ai.prepare(db, row.user_id, context, lambda phase: stage(row.id, revision, phase))
            if topic.suitable and (topic.title != row.custom_title or not topic.boundaries):
                raise AIResponseError("AI 未保留原辩题或未补充讨论边界，请重试")
    else:
        topic = await debate_ai.prepare(db, row.user_id, context, lambda phase: stage(row.id, revision, phase))

    from app.services.material_grounding import load_context

    evidence = await load_context(db, row.user_id, ids)
    if evidence:
        evidence.prompt()

    async def save(_db, current):
        await generation_jobs.finish_resource(_db, current.user_id, f"debate-prepare:{current.id}")
        current.topic = topic.model_dump(mode="json")
        current.topic = with_web_sources(current.topic, topic._web_evidence)
        if evidence:
            current.topic["material_evidence"] = evidence.snapshot()
        titles = {str(kp.id): kp.title for kp in candidates}
        current.topic["knowledge_points"] = [{"id": str(kid), "title": titles[str(kid)]} for kid in topic.kp_ids]
        current.sources = topic.model_dump(mode="json")["sources"]
        current.status = "ready" if topic.suitable else "unsupported"
        current.phase = ("editing" if row.custom_title else "choosing") if topic.suitable else "unsupported"

    await mutate(row.id, revision, save)


async def context_for(db: AsyncSession, row: DebateSession, *, learning: bool = False) -> dict:
    transcript = list(
        (
            await db.scalars(
                select(DebateMessage).where(DebateMessage.session_id == row.id).order_by(DebateMessage.sequence)
            )
        ).all()
    )

    def public(m):
        value = {"id": str(m.id), "sequence": m.sequence, "side": m.side, "content": m.content}
        if learning:
            value["origin"] = m.origin
        return value

    public_topic = {key: value for key, value in row.topic.items() if key != "reason"}
    return {
        "topic": public_topic,
        "sources": row.sources[-18:],
        "recent_messages": [public(m) for m in transcript],
        "previous_verifications": [
            {"message_id": str(m.id), **m.judgment["verification"]}
            for m in transcript
            if m.judgment and m.judgment.get("verification")
        ],
    }


def validate_judgment(value: DebateJudgment, allowed: set[str]) -> None:
    if not {str(mid) for mid in value.evidence_message_ids}.issubset(allowed):
        raise AIResponseError("裁判引用了不存在的本场发言")


async def judge_message(db: AsyncSession, row: DebateSession, revision: int):
    latest = (await messages(db, row.id, limit=1))[0]
    if latest.judgment is not None:
        raise AIResponseError("当前发言已评分，请恢复下一阶段")
    context = await context_for(db, row)
    context.update(current_message_id=str(latest.id), current_message=context["recent_messages"][-1])
    all_ids = {m["id"] for m in context["recent_messages"]}
    duplicate = await db.scalar(
        select(DebateMessage.id)
        .where(
            DebateMessage.session_id == row.id,
            DebateMessage.sequence < latest.sequence,
            DebateMessage.side == latest.side,
            DebateMessage.content == latest.content,
        )
        .limit(1)
    )
    if duplicate:
        value = DebateJudgment(
            impact=0,
            reason="这条观点已经表达，尚未带来新的论证",
            evidence_message_ids=[duplicate, latest.id],
        )
    else:
        value = await debate_ai.judge(db, row.user_id, context)
    validate_judgment(value, all_ids)
    verification = value.verification

    async def save(write_db, current):
        message = await write_db.get(DebateMessage, latest.id)
        if not message or message.judgment is not None:
            return
        round_finished = False
        if current.round_limit:
            awarded_side, points = score_award(message.side, value.impact)
            current.score_events = [
                *current.score_events,
                {
                    "id": str(message.id),
                    "sequence": message.sequence,
                    "side": awarded_side,
                    "points": points,
                },
            ]
            totals = score_totals(current.score_events)
            difference = totals["pro"] - totals["con"]
            balance, match_point = max(-100, min(100, difference * 4)), None
            round_finished = len(current.score_events) >= current.round_limit * 2
            winner = ("pro" if difference > 0 else "con" if difference < 0 else None) if round_finished else None
        else:
            balance, match_point, winner = score_turn(current.balance, message.side, value.impact, current.match_point)
        message.judgment = {
            "impact": value.impact,
            "reason": value.reason,
            "balance": balance,
            "evidence_message_ids": [str(mid) for mid in value.evidence_message_ids],
            "verification": verification.model_dump(mode="json") if verification else None,
            "prompt_version": debate_ai.PROMPT_VERSION,
        }
        current.topic = with_web_sources(current.topic, value._web_evidence)
        current.balance, current.match_point = balance, match_point
        if verification:
            current.sources = [*current.sources, *[s.model_dump() for s in verification.sources]][-24:]
        current.pending_request = None
        if winner or round_finished:
            current.winner = winner
            current.finish_reason = ("round_limit" if winner else "draw") if round_finished else "threshold"
            current.status, current.phase, current.ended_at = "finished", "recap", now()
        else:
            next_side = opposite(match_point) if match_point else opposite(message.side)
            current.phase = "awaiting_user" if next_side == current.user_side else "opponent"

    await mutate(row.id, revision, save)


async def generate_speech(db: AsyncSession, row: DebateSession, revision: int, *, assist: bool):
    context = await context_for(db, row)
    side = row.user_side if assist else opposite(row.user_side)
    context.update(
        side=side,
        last_response=bool(row.match_point)
        or bool(row.round_limit and len(row.score_events) >= row.round_limit * 2 - 2),
    )
    if row.round_limit:
        context.update(round_number=min(row.round_limit, len(row.score_events) // 2 + 1), round_limit=row.round_limit)
    if not assist:
        context["opponent_level"] = row.opponent_level
    value = await debate_ai.speech(db, row.user_id, context, assist=assist)

    async def save(write_db, current):
        request_id = current.pending_request if assist else uuid4()
        await add_message(
            write_db,
            current,
            content=value.content,
            origin="assist" if assist else "opponent",
            side=side,
            request_id=request_id,
        )
        if assist:
            current.assists_used += 1
        current.phase = "judging"

    await mutate(row.id, revision, save)


async def generate_recap(db: AsyncSession, row: DebateSession, revision: int):
    context = await context_for(db, row, learning=True)
    context.update(winner=row.winner, user_side=row.user_side, finish_reason=row.finish_reason)
    if row.round_limit:
        context.update(round_limit=row.round_limit, scores=score_totals(row.score_events))
    context["speech_counts"] = dict(
        (
            await db.execute(
                select(DebateMessage.origin, func.count())
                .where(
                    DebateMessage.session_id == row.id,
                )
                .group_by(DebateMessage.origin)
            )
        ).all()
    )
    value = await debate_ai.recap(db, row.user_id, context)
    allowed = set(row.topic["kp_ids"])
    if not {str(item.kp_id) for item in value.learning_items}.issubset(allowed):
        raise AIResponseError("复盘关联了本场之外的知识点")
    if len({item.kp_id for item in value.learning_items}) != len(value.learning_items):
        raise AIResponseError("复盘知识点重复")

    async def save(write_db, current):
        await generation_jobs.finish_resource(write_db, current.user_id, f"debate-match:{current.id}")
        current.recap = value.model_dump(mode="json")
        current.phase = "complete"
        for item in value.learning_items:
            kp = await write_db.get(KnowledgePoint, item.kp_id)
            if kp is None or kp.removed_at is not None or kp.outline_id != current.outline_id:
                continue
            write_db.add(
                DebateSummary(
                    session_id=row.id,
                    user_id=row.user_id,
                    kp_id=item.kp_id,
                    summary=item.summary,
                    summary_generated_at=now(),
                )
            )
            await mark_snapshot_dirty(write_db, row.user_id, item.kp_id)

    await mutate(row.id, revision, save)


@traced_resource("debate", "session_id")
async def _run(session_id: UUID, revision: int):
    try:
        while True:
            async with async_session_factory() as db:
                row = await db.get(DebateSession, session_id)
                if row is None or row.revision != revision or row.error:
                    return
                if row.status == "preparing":
                    await generation_jobs.require_active(db, row.user_id, f"debate-prepare:{row.id}")
                elif row.status == "active" or (row.status == "finished" and row.recap is None):
                    await generation_jobs.require_active(db, row.user_id, f"debate-match:{row.id}")
                if row.status == "preparing":
                    await prepare_session(db, row, revision)
                elif row.phase == "assisting":
                    await generate_speech(db, row, revision, assist=True)
                elif row.phase == "opponent":
                    await generate_speech(db, row, revision, assist=False)
                elif row.phase in {"judging", "verifying"}:
                    await judge_message(db, row, revision)
                elif row.status == "finished" and row.recap is None:
                    await generate_recap(db, row, revision)
                else:
                    return
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.exception("辩论阶段失败: session=%s revision=%s", session_id, revision)
        await mutate(session_id, revision, lambda _db, row: setattr(row, "error", "AI 暂时未能完成，请重试继续"))


def dispatch(row: DebateSession):
    if row.error or row.phase not in BUSY_PHASES:
        return
    existing = _tasks.get(row.id)
    if existing and not existing.done():
        return
    task = asyncio.create_task(run(row.id, row.revision))
    _tasks[row.id] = task

    def done(finished):
        if _tasks.get(row.id) is finished:
            _tasks.pop(row.id, None)

    task.add_done_callback(done)


def cancel_task(session_id: UUID):
    task = _tasks.pop(session_id, None)
    if task:
        task.cancel()


@worker_action("debate")
async def run(session_id: UUID, revision: int):
    async with async_session_factory() as db:
        row = await db.get(DebateSession, session_id)
        if (
            row is None
            or row.error
            or row.status not in {"preparing", "active", "finished"}
            or row.phase in {"complete", "awaiting_user"}
        ):
            return
        user_id = row.user_id
        key = f"debate-prepare:{row.id}" if row.status == "preparing" else f"debate-match:{row.id}"
    async with generation_jobs.active_resource(user_id, key):
        await _run(session_id, revision)
