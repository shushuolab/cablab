"""每日预约：按用户时区执行、临近生成才选课、不补历史课堂。"""

import asyncio
import logging
from datetime import UTC, date, datetime, timedelta
from uuid import UUID, uuid4, uuid5
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import local_date_of, now
from app.core.config import get_settings
from app.models.easy_lesson import EasyLesson
from app.models.knowledge_point import KnowledgePoint
from app.models.learning import KpMemoryState
from app.models.lesson_reservation import LessonReservation
from app.models.lesson_schedule import LessonSchedule, LessonScheduleRun
from app.models.outline import Outline
from app.models.question import Question
from app.models.response import Response
from app.models.review_schedule import ReviewSchedule
from app.models.session import Session
from app.models.user import User
from app.schemas.lesson_schedule import LessonScheduleRequest
from app.services.generation_jobs import generation_jobs
from app.services.lesson_operations import release_lesson
from app.services.lesson_preparation import preparation_lead_minutes
from app.services.lesson_reservation_service import _ai_pick_kps, create_reservation, validate_duration_minutes

logger = logging.getLogger(__name__)
SKIPPED_UNPLAYED_PREVIOUS = "skipped_unplayed_previous"


def next_occurrence(local_time: str, timezone: str, after: datetime) -> datetime:
    tz = ZoneInfo(timezone)
    local = after.astimezone(tz)
    hour, minute = map(int, local_time.split(":"))
    # 逐自然日构造，不用 UTC + 24h；不存在的本地时间顺延至有效时间。
    candidate = local.replace(hour=hour, minute=minute, second=0, microsecond=0, fold=0)
    if candidate.astimezone(UTC) <= after:
        candidate = (local + timedelta(days=1)).replace(hour=hour, minute=minute, second=0, microsecond=0, fold=0)
    return candidate.astimezone(UTC)


async def cancel_pending(db: AsyncSession, schedule_id: UUID) -> None:
    ids = select(LessonScheduleRun.reservation_id).where(LessonScheduleRun.schedule_id == schedule_id)
    for row in (
        await db.execute(
            select(LessonReservation)
            .where(LessonReservation.id.in_(ids), LessonReservation.status.in_(("pending", "validating")))
            .with_for_update()
        )
    ).scalars():
        row.status = "cancelled"
        row.fail_reason = "每日预约已调整"
        await release_lesson(db, row.user_id, row.ai_trace_key)


async def save(db: AsyncSession, user: User, outline: Outline, body: LessonScheduleRequest) -> LessonSchedule:
    await generation_jobs.lock(db, user.id)
    validate_duration_minutes(body.duration_minutes)
    row = (
        await db.execute(select(LessonSchedule).where(LessonSchedule.outline_id == outline.id).with_for_update())
    ).scalar_one_or_none()
    created = row is None
    if row is None:
        row = LessonSchedule(id=uuid4(), user_id=user.id, outline_id=outline.id)
        db.add(row)
    else:
        await cancel_pending(db, row.id)
    for key, value in body.model_dump().items():
        if key == "presentation_mode" and not created and key not in body.model_fields_set:
            continue
        setattr(row, key, value)
    margin = preparation_lead_minutes(row.duration_minutes, row.presentation_mode)
    row.next_scheduled_at = next_occurrence(row.local_time, row.timezone, now() + timedelta(minutes=margin))
    row.last_result = None
    await db.flush()
    return row


async def payload(db: AsyncSession, row: LessonSchedule) -> dict:
    outline = await db.get(Outline, row.outline_id)
    return {
        "id": str(row.id),
        "outline_id": str(row.outline_id),
        "domain": outline.domain if outline else "",
        "local_time": row.local_time,
        "timezone": row.timezone,
        "duration_minutes": min(row.duration_minutes, get_settings().lesson_max_minutes),
        "requirements": row.requirements,
        "presentation_mode": row.presentation_mode,
        "enabled": row.enabled,
        "next_scheduled_at": row.next_scheduled_at,
        "last_result": row.last_result,
        "target_active": outline is not None and outline.status == "active",
    }


async def select_kps(db: AsyncSession, rule: LessonSchedule) -> list[UUID]:
    current = now()
    candidates = list(
        (
            await db.execute(
                select(KnowledgePoint)
                .where(KnowledgePoint.outline_id == rule.outline_id, KnowledgePoint.removed_at.is_(None))
                .order_by(KnowledgePoint.chapter_index, KnowledgePoint.order_index)
            )
        ).scalars()
    )
    day = local_date_of(rule.next_scheduled_at)
    lessons = list(
        (
            await db.execute(
                select(EasyLesson).where(
                    EasyLesson.user_id == rule.user_id,
                    EasyLesson.lesson_date == day,
                    EasyLesson.status.in_(("preparing", "ready")),
                )
            )
        ).scalars()
    )
    reservations = list(
        (
            await db.execute(
                select(LessonReservation).where(
                    LessonReservation.user_id == rule.user_id,
                    LessonReservation.status.in_(("pending", "generating", "ready")),
                )
            )
        ).scalars()
    )
    occupied = {k for les in lessons for k in les.effective_kp_ids}
    occupied.update(k for r in reservations if local_date_of(r.scheduled_at) == day for k in r.effective_kp_ids)
    states = {
        s.kp_id: s
        for s in (await db.execute(select(KpMemoryState).where(KpMemoryState.user_id == rule.user_id))).scalars()
    }
    due_times = {
        s.kp_id: s.next_review_at
        for s in (
            await db.execute(
                select(ReviewSchedule).where(ReviewSchedule.user_id == rule.user_id, ReviewSchedule.status == "pending")
            )
        ).scalars()
    }
    due = {kid for kid, at in due_times.items() if at <= current}
    recent = (
        await db.execute(
            select(Question.kp_id, Response.final_verdict, Response.is_give_up, Response.answered_at)
            .join(Response, Response.question_id == Question.id)
            .join(Session, Session.id == Response.session_id)
            .where(
                Question.outline_id == rule.outline_id,
                Session.user_id == rule.user_id,
                Response.answered_at >= current - timedelta(days=7),
            )
            .order_by(Response.answered_at.desc())
        )
    ).all()
    latest: dict[UUID, tuple[bool, datetime]] = {}
    for kid, verdict, gave_up, answered_at in recent:
        latest.setdefault(kid, (gave_up or verdict in ("ai_incorrect", "gave_up"), answered_at))
    # 只把成功生成的课堂作为覆盖记录，失败任务不阻止次日补课。
    history = list(
        (
            await db.execute(
                select(EasyLesson).where(
                    EasyLesson.user_id == rule.user_id,
                    EasyLesson.outline_id == rule.outline_id,
                    EasyLesson.status == "ready",
                    EasyLesson.lesson_date >= day - timedelta(days=7),
                    EasyLesson.lesson_date < day,
                )
            )
        ).scalars()
    )
    covered: dict[UUID, date] = {}
    heard: dict[UUID, datetime] = {}
    for lesson in history:
        for kid in lesson.effective_kp_ids:
            covered[kid] = max(covered.get(kid, lesson.lesson_date), lesson.lesson_date)
            if lesson.listened_at:
                heard[kid] = max(heard.get(kid, lesson.listened_at), lesson.listened_at)
    available = [k for k in candidates if k.id not in occupied]

    def needs_revisit(kid: UUID) -> bool:
        last_heard = heard.get(kid)
        answer = latest.get(kid)
        # 旧错题和早已逾期的复习不能每天绕过轮换；需要听课后的新证据。
        return bool(
            last_heard
            and ((answer and answer[0] and answer[1] > last_heard) or (kid in due and due_times[kid] > last_heard))
        )

    fresh = [k for k in available if k.id not in covered or needs_revisit(k.id)]
    if fresh:
        available = fresh
    elif covered:
        # 小目标全部讲过时先轮到最久未讲的，保证 AI 和失败回退都不会总选同一组。
        oldest = min(covered[k.id] for k in available) if available else None
        available = [k for k in available if covered[k.id] == oldest]

    def priority(k: KnowledgePoint) -> int:
        state = states.get(k.id)
        return (
            0
            if (latest.get(k.id) and latest[k.id][0]) or (state and state.stage == "relearning")
            else 1
            if k.id in due
            else 2
            if not state or not state.card
            else 3
        )

    available.sort(key=priority)
    if not available:
        return []
    ranked = [(k, states[k.id].stage if k.id in states else None) for k in available[:40]]
    synthetic = Session(
        kp_queue=[str(k.id) for k, _ in ranked],
        summary_status="ready",
        summary_content="根据当前目标近期薄弱点和复习需要安排今日课堂。",
        id=uuid4(),
    )
    context_lines = []
    for k, stage in ranked:
        answer = latest.get(k.id)
        context_lines.append(
            f"id={k.id} | stage={stage or 'unassessed'} | due={k.id in due} | "
            f"latest_answer_wrong={answer[0] if answer else None} | "
            f"latest_answer_at={answer[1].isoformat() if answer else None} | recently_covered={covered.get(k.id)} | "
            f"last_listened={heard.get(k.id)} | needs_revisit={needs_revisit(k.id)}"
        )
    daily_context = "\n".join(context_lines)
    try:
        picked, reason = await asyncio.wait_for(
            _ai_pick_kps(db, rule.user_id, synthetic, ranked, daily_context=daily_context), timeout=45
        )
    except TimeoutError:
        picked = []
    selected = picked or [k.id for k, _ in ranked[: get_settings().lesson_max_kps]]
    logger.info(
        "每日课堂选点: schedule=%s, kps=%s, ai=%s, reason=%s",
        rule.id,
        selected,
        bool(picked),
        reason if picked else "轮换回退",
    )
    return selected


async def latest_unplayed_daily_lesson(db: AsyncSession, rule: LessonSchedule) -> EasyLesson | None:
    """只检查该目标最后成功的每日课堂；旧课堂的收听完成记录同样有效。"""
    latest = (
        await db.execute(
            select(EasyLesson)
            .join(LessonReservation, LessonReservation.lesson_id == EasyLesson.id)
            .join(LessonScheduleRun, LessonScheduleRun.reservation_id == LessonReservation.id)
            .join(LessonSchedule, LessonSchedule.id == LessonScheduleRun.schedule_id)
            .where(
                LessonSchedule.user_id == rule.user_id,
                LessonSchedule.outline_id == rule.outline_id,
                LessonReservation.user_id == rule.user_id,
                LessonReservation.outline_id == rule.outline_id,
                EasyLesson.user_id == rule.user_id,
                EasyLesson.outline_id == rule.outline_id,
                EasyLesson.status == "ready",
            )
            .order_by(
                func.coalesce(EasyLesson.audio_completed_at, EasyLesson.created_at).desc(),
                EasyLesson.created_at.desc(),
                EasyLesson.id.desc(),
            )
            .limit(1)
        )
    ).scalar_one_or_none()
    return latest if latest and latest.playback_started_at is None and latest.listened_at is None else None


async def materialize(db: AsyncSession, rule: LessonSchedule, outline: Outline) -> None:
    current, scheduled = now(), rule.next_scheduled_at
    user_id, rule_id, outline_id = rule.user_id, rule.id, rule.outline_id
    day = scheduled.astimezone(ZoneInfo(rule.timezone)).date()
    previous = await db.scalar(
        select(LessonScheduleRun).where(
            LessonScheduleRun.schedule_id == rule_id,
            LessonScheduleRun.local_date == day,
        )
    )
    if previous:
        if rule.next_scheduled_at <= scheduled:
            rule.next_scheduled_at = next_occurrence(rule.local_time, rule.timezone, max(current, scheduled))
        await db.commit()
        return
    result = "已安排"
    if current > scheduled + timedelta(minutes=get_settings().lesson_reservation_missed_grace_minutes):
        result = "已跳过过期课堂"
    elif outline.status != "active":
        result = "目标已暂停" if outline.status == "paused" else "目标已归档"
    elif (unplayed := await latest_unplayed_daily_lesson(db, rule)) is not None:
        result = SKIPPED_UNPLAYED_PREVIOUS
        logger.info("%s user=%s outline=%s schedule=%s lesson=%s", result, user_id, outline_id, rule_id, unplayed.id)
    run = LessonScheduleRun(id=uuid4(), schedule_id=rule_id, local_date=day, result=result)
    db.add(run)
    run_id = run.id
    config = (rule.duration_minutes, rule.presentation_mode, rule.requirements, rule.local_time, rule.timezone)
    await db.commit()  # 持久化当日认领，其他 tick 不会再次选课或生成。
    reservation = None
    if result == "已安排":
        placeholder = list(
            (
                await db.scalars(
                    select(KnowledgePoint.id)
                    .where(
                        KnowledgePoint.outline_id == outline_id,
                        KnowledgePoint.removed_at.is_(None),
                    )
                    .order_by(KnowledgePoint.order_index, KnowledgePoint.id)
                    .limit(get_settings().lesson_max_kps)
                )
            ).all()
        )
        if not placeholder:
            result = "暂无可安排的知识点"
        else:

            async def selection(selection_db):
                ids = await select_kps(selection_db, rule)
                if not ids:
                    from app.services.lesson_reservation_service import LessonReservationInvalidError

                    raise LessonReservationInvalidError("SCHEDULE_NO_KPS", "暂无可安排的知识点")
                return ids, None

            try:
                reservation = await create_reservation(
                    db,
                    user_id,
                    request_id=uuid5(rule_id, day.isoformat()),
                    kp_ids=placeholder,
                    outline_id=outline_id,
                    scheduled_at=scheduled,
                    duration_minutes=config[0],
                    presentation_mode=config[1],
                    requirements=config[2] or "",
                    selection=selection,
                    daily_run_id=run_id,
                    automatic=True,
                )
            except Exception:
                logger.exception("每日预约未能完成: schedule=%s day=%s", rule_id, day)
                result = "本次未能安排"
                await db.rollback()
    await generation_jobs.lock(db, user_id)
    rule = await db.get(LessonSchedule, rule_id, populate_existing=True, with_for_update=True)
    run = await db.get(LessonScheduleRun, run_id, populate_existing=True)
    if rule is None or run is None:
        return
    if reservation is not None:
        await db.refresh(reservation)
        latest_config = (
            rule.duration_minutes,
            rule.presentation_mode,
            rule.requirements,
            rule.local_time,
            rule.timezone,
        )
        if not rule.enabled or latest_config != config:
            if reservation.status in ("pending", "validating"):
                reservation.status = "cancelled"
                await release_lesson(db, user_id, reservation.ai_trace_key)
            result = "每日预约已调整"
        run.reservation_id = reservation.id
    run.result = result
    rule.last_result = None if result == SKIPPED_UNPLAYED_PREVIOUS else result
    if rule.next_scheduled_at <= scheduled:
        rule.next_scheduled_at = next_occurrence(rule.local_time, rule.timezone, max(now(), scheduled))
    await db.commit()


async def tick(db: AsyncSession) -> None:
    cutoff = now() + timedelta(minutes=preparation_lead_minutes(get_settings().lesson_max_minutes, "illustrated"))
    ids = list(
        (
            await db.execute(
                select(LessonSchedule.id).where(
                    LessonSchedule.enabled.is_(True), LessonSchedule.next_scheduled_at <= cutoff
                )
            )
        ).scalars()
    )
    for rid in ids:
        try:
            # 统一目标 -> 规则 -> 预约锁顺序。
            oid = (
                await db.execute(select(LessonSchedule.outline_id).where(LessonSchedule.id == rid))
            ).scalar_one_or_none()
            if oid is None:
                continue
            owner_id = await db.scalar(select(LessonSchedule.user_id).where(LessonSchedule.id == rid))
            if owner_id is None:
                continue
            await generation_jobs.lock(db, owner_id)
            outline = (
                await db.execute(
                    select(Outline).where(Outline.id == oid).with_for_update(skip_locked=True, key_share=True)
                )
            ).scalar_one_or_none()
            if outline is None:
                await db.rollback()
                continue
            rule = (
                await db.execute(
                    select(LessonSchedule)
                    .where(LessonSchedule.id == rid)
                    .with_for_update(skip_locked=True)
                    .execution_options(populate_existing=True)
                )
            ).scalar_one_or_none()
            lead = preparation_lead_minutes(rule.duration_minutes, rule.presentation_mode) if rule else 0
            if rule and rule.enabled and rule.next_scheduled_at <= now() + timedelta(minutes=lead):
                await materialize(db, rule, outline)
            else:
                await db.rollback()
        except Exception:
            logger.exception("每日预约执行失败: schedule=%s", rid)
            await db.rollback()
