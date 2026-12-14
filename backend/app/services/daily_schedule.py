"""每日安排的唯一来源: 首页首次加载冻结, 会话只消费, 答题不追加。"""

import logging
from collections import Counter

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import now as clock_now
from app.core.clock import today, today_start_utc
from app.models.plan import Plan
from app.models.question import Question
from app.models.response import Response
from app.models.review_schedule import ReviewSchedule
from app.models.session import Session
from app.services import kp_scheduler

logger = logging.getLogger(__name__)


async def _remaining_indices(db: AsyncSession, session: Session) -> list[int]:
    # 旧客户端只能顺序作答; 新会话按实际提交位置消费每日安排。
    if session.question_slots is None:
        return list(range(session.current_index, len(session.kp_queue or [])))
    from app.services.session_navigation import unanswered_indices

    return await unanswered_indices(db, session)


async def ensure_daily_schedule(db: AsyncSession, plan: Plan) -> dict:
    date_key = today().isoformat()
    if plan.daily_schedule and plan.daily_schedule.get("date") == date_key:
        return plan.daily_schedule

    # 首页统计、卡片和直接开始学习可以并发, 由同一计划行锁保证只生成一次。
    plan = (
        await db.execute(
            select(Plan).where(Plan.id == plan.id).with_for_update().execution_options(populate_existing=True)
        )
    ).scalar_one()
    if plan.daily_schedule and plan.daily_schedule.get("date") == date_key:
        return plan.daily_schedule

    await kp_scheduler.ensure_daily_target(db, plan)
    answered = await kp_scheduler.plan_questions_answered_today(db, plan)
    sessions = (
        (
            await db.execute(
                select(Session)
                .where(Session.plan_id == plan.id, Session.user_id == plan.user_id, Session.status == "in_progress")
                .order_by(Session.started_at)
            )
        )
        .scalars()
        .all()
    )
    active = sessions[0] if sessions else None
    carry = []
    if active and active.started_at < today_start_utc():
        carry = [active.kp_queue[i] for i in await _remaining_indices(db, active)]

    from app.services.session_service import _build_kp_queue

    if active and not carry and active.started_at >= today_start_utc():
        # 升级时接管已经开始的会话, 不改正在学习的题目。
        indices = await _remaining_indices(db, active)
        queue = [active.kp_queue[i] for i in indices]
        flexible_from = sum(i < (active.budget_flexible_from or 0) for i in indices)
    elif answered and not active:
        # 旧版本今天已完成的用户不被重新加题; 新规则从下一日开始。
        queue, flexible_from = [], 0
    else:
        queue, flexible_from = await _build_kp_queue(db, plan, carry_over_kps=carry)

    review_ids = set(
        (
            await db.execute(
                select(ReviewSchedule.kp_id).where(
                    ReviewSchedule.outline_id == plan.outline_id,
                    ReviewSchedule.user_id == plan.user_id,
                )
            )
        ).scalars()
    )
    review_keys = {str(k) for k in review_ids}
    schedule = {
        "date": date_key,
        "queue": queue,
        "new_kp_ids": sorted({kid for kid in queue if kid not in review_keys}),
        "pace": kp_scheduler.pace_seconds(plan),
        "answered_before": answered,
        "flexible_from": flexible_from,
    }
    plan.daily_schedule = schedule
    await db.flush()
    logger.info(
        "每日安排冻结: plan=%s, date=%s, 上限=%s, 已答=%d, 剩余=%d, 新学=%d, 配速=%.1fs",
        plan.id,
        date_key,
        plan.daily_target_questions,
        answered,
        len(queue),
        sum(kid in schedule["new_kp_ids"] for kid in queue),
        schedule["pace"],
    )
    return schedule


async def remaining_schedule(db: AsyncSession, plan: Plan) -> list[str]:
    schedule = await ensure_daily_schedule(db, plan)
    active = (
        await db.execute(
            select(Session)
            .where(
                Session.plan_id == plan.id,
                Session.user_id == plan.user_id,
                Session.status == "in_progress",
                Session.started_at >= today_start_utc(),
            )
            .order_by(Session.started_at)
            .limit(1)
        )
    ).scalar_one_or_none()
    if active:
        return [active.kp_queue[i] for i in await _remaining_indices(db, active)]
    # 部分完成的会话可以从任意位置作答, 因此不能按已答数量裁掉队首。
    rows = (
        (
            await db.execute(
                select(Question.kp_id)
                .join(Response, Response.question_id == Question.id)
                .join(Session, Response.session_id == Session.id)
                .where(
                    Session.plan_id == plan.id,
                    Session.user_id == plan.user_id,
                    Response.answered_at >= today_start_utc(),
                    Response.answered_at <= clock_now(),
                )
                .order_by(Response.answered_at, Response.id)
            )
        )
        .scalars()
        .all()
    )
    consumed = Counter(str(kid) for kid in rows[schedule["answered_before"] :])
    remaining = []
    for kid in schedule["queue"]:
        if consumed[kid] > 0:
            consumed[kid] -= 1
        else:
            remaining.append(kid)
    return remaining


async def scheduled_question_count(db: AsyncSession, plan: Plan) -> int:
    schedule = await ensure_daily_schedule(db, plan)
    return schedule["answered_before"] + len(schedule["queue"])
