"""掌握页复用每日冻结安排, 仅在副本中模拟剩余题目的学习结果。"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import today_start_utc
from app.models.knowledge_point import KnowledgePoint
from app.models.learning import KpMemoryState, QuestionAttempt
from app.models.outline import Outline
from app.models.plan import Plan
from app.models.question import Question
from app.models.session import Session
from app.schemas.mastery import DailyLearningStatus, GoalMasteryResponse, MasteryForecast
from app.services.daily_schedule import _remaining_indices, ensure_daily_schedule, remaining_schedule
from app.services.learning import state_dict
from app.services.learning_engine import (
    ALGORITHM_VERSION,
    assessment_spec,
    fresh_state,
    mastery_at,
    select_target,
    transition,
)


def predict_daily_queue(
    states: dict[str, dict],
    strengths: dict[str, float],
    queue: list[str],
    at: datetime,
    retention: float,
    bound_events: dict[int, dict] | None = None,
) -> tuple[MasteryForecast, dict[str, MasteryForecast]]:
    """按剩余槽位逐题模拟; 新学纳入分母, 同日重复作答遵循真实证据规则。"""
    simulated = dict(states)
    values = dict(strengths)
    learned = set(strengths)
    touched = set()
    for index, kid in enumerate(queue):
        if kid not in simulated:
            continue
        data = simulated[kid]
        event = {
            "kind": "answer",
            "correct": True,
            "reference": kid in learned,
            "observed": True,
            "assisted": False,
            "target_id": select_target(data, data["evidence"]["required_targets"], at),
        }
        event.update((bound_events or {}).get(index, {}))
        try:
            after, _ = transition(data, event, at, retention)
        except ValueError:
            # 预测时间早于已有证据时，不计算提升。
            after = data
        simulated[kid] = after
        values[kid] = round(mastery_at(after, at), 1)
        learned.add(kid)
        touched.add(kid)
    kp_forecasts = {
        kid: MasteryForecast(
            source="daily",
            kind="improve" if values[kid] > strengths.get(kid, 0) else "coverage",
            questions=queue.count(kid),
            strength=values[kid],
        )
        for kid in touched
    }
    before = round(sum(strengths.values()) / len(strengths), 1) if strengths else 0.0
    after = round(sum(values.values()) / len(values), 1) if values else 0.0
    return (
        MasteryForecast(
            source="daily",
            kind="improve" if after > before else "coverage" if touched else "not_scheduled",
            questions=len(queue) or None,
            strength=after,
        ),
        kp_forecasts,
    )


async def apply_daily_forecasts(
    db: AsyncSession,
    user_id: UUID,
    goals: list[GoalMasteryResponse],
    forecasts: dict[UUID, MasteryForecast],
    kps: dict[UUID, KnowledgePoint],
    outlines: dict[UUID, Outline],
    at: datetime,
    retention: float,
) -> DailyLearningStatus:
    active_ids = [g.outline_id for g in goals if g.status == "active"]
    plans = list(
        (
            await db.execute(
                select(Plan)
                .where(Plan.user_id == user_id, Plan.outline_id.in_(active_ids), Plan.status == "active")
                .order_by(Plan.id)
            )
        ).scalars()
    )
    daily_queues: dict[UUID, list[str]] = {}
    bound: dict[UUID, dict[int, dict]] = {}
    started_goals: set[UUID] = set()
    memories = {
        row.kp_id: row
        for row in (
            await db.execute(
                select(KpMemoryState).where(KpMemoryState.user_id == user_id, KpMemoryState.kp_id.in_(kps))
            )
        ).scalars()
    }
    states = {}
    for kid, kp in kps.items():
        version, spec = assessment_spec(
            kp.title, kp.description or "", kp.question_context or {}, outlines[kp.outline_id].depth_type
        )
        memory = memories.get(kid)
        states[str(kid)] = (
            state_dict(memory)
            if memory and memory.spec_version == version and memory.algorithm_version == ALGORITHM_VERSION
            else fresh_state(version, [t["id"] for t in spec["targets"]])
        )
    for plan in plans:
        schedule = await ensure_daily_schedule(db, plan)
        queue = await remaining_schedule(db, plan)
        daily_queues.setdefault(plan.outline_id, []).extend(queue)
        if schedule["answered_before"] or len(queue) < len(schedule["queue"]):
            started_goals.add(plan.outline_id)
        active = (
            await db.execute(
                select(Session)
                .where(
                    Session.plan_id == plan.id,
                    Session.user_id == user_id,
                    Session.status == "in_progress",
                    Session.started_at >= today_start_utc(),
                )
                .order_by(Session.started_at)
                .limit(1)
            )
        ).scalar_one_or_none()
        if active is None:
            continue
        started_goals.add(plan.outline_id)
        indices = await _remaining_indices(db, active)
        slots = dict(active.question_slots or {})
        if active.current_question_id and str(active.current_index) not in slots:
            slots[str(active.current_index)] = str(active.current_question_id)
        if active.pre_generation_status == "completed" and active.pre_generated_question_id:
            from app.services.question_generator import needs_variant_refresh

            prepared = await db.get(Question, active.pre_generated_question_id)
            if prepared and not await needs_variant_refresh(db, user_id, prepared):
                # 预生成题也已绑定考点, 不能假定它随前一题结果重新选考点。
                next_slot = next(
                    (i for i in indices if str(i) not in slots and active.kp_queue[i] == str(prepared.kp_id)),
                    None,
                )
                if next_slot is not None:
                    slots[str(next_slot)] = str(prepared.id)
        questions = {
            str(q.id): q
            for q in (
                await db.execute(select(Question).where(Question.id.in_([UUID(qid) for qid in slots.values()])))
            ).scalars()
        }
        assisted = {
            str(a.question_id)
            for a in (
                await db.execute(select(QuestionAttempt).where(QuestionAttempt.session_id == active.id))
            ).scalars()
            if a.assisted
        }
        offset = len(daily_queues[plan.outline_id]) - len(queue)
        events = bound.setdefault(plan.outline_id, {})
        for position, index in enumerate(indices):
            qid = slots.get(str(index))
            question = questions.get(qid)
            if question is None:
                continue
            data = states.get(str(question.kp_id))
            if data is None:
                continue
            meta = question.assessment or {}
            target = str(meta.get("target_id", data["evidence"]["required_targets"][0]))
            valid = meta.get("spec_version") == data["spec_version"] and target in data["evidence"]["required_targets"]
            events[offset + position] = {
                "reference": meta.get("purpose") == "reference" and valid,
                "target_id": target if valid else data["evidence"]["required_targets"][0],
                "assisted": qid in assisted,
            }
    remaining = sum(len(q) for q in daily_queues.values())
    status = DailyLearningStatus(
        status=("in_progress" if started_goals else "not_started")
        if remaining
        else "completed"
        if plans
        else "unavailable",
        remaining_questions=remaining,
    )
    # 每个目标独立切换; 全局状态仅汇总进度, 不控制其他目标的预测。
    for goal in goals:
        queue = daily_queues.get(goal.outline_id, [])
        goal.daily_remaining = len(queue)
        goal.daily_status = (
            ("in_progress" if goal.outline_id in started_goals else "not_started")
            if queue
            else "completed"
            if goal.outline_id in daily_queues
            else "unavailable"
        )
        if not queue:
            continue
        for kid in forecasts:
            if kps[kid].outline_id == goal.outline_id:
                forecasts[kid] = MasteryForecast(source="daily", kind="not_scheduled")
        strengths = {
            str(kid): round(mastery_at(states[str(kid)], at), 1)
            for kid, kp in kps.items()
            if kp.outline_id == goal.outline_id and kp.has_answer_records
        }
        goal.forecast, kp_forecasts = predict_daily_queue(
            {str(kid): states[str(kid)] for kid, kp in kps.items() if kp.outline_id == goal.outline_id},
            strengths,
            queue,
            at,
            retention,
            bound.get(goal.outline_id),
        )
        for kid, forecast in kp_forecasts.items():
            if UUID(kid) in forecasts:
                forecasts[UUID(kid)] = forecast
    return status
