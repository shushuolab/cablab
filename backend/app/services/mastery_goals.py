"""目标掌握度: 每日任务优先, 完成后切换为目标补充练习预测。"""

from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.models.knowledge_point import KnowledgePoint
from app.models.learning import KpMemoryState
from app.models.outline import Outline
from app.models.plan import Plan
from app.models.session import Session
from app.schemas.mastery import DailyLearningStatus, GoalMasteryResponse, MasteryForecast
from app.services.learning import state_dict
from app.services.learning_engine import assessment_spec, fresh_state, mastery_at, select_target, transition
from app.services.review_pool import ReviewPoolItem


def goal_review_queue(pool: list[ReviewPoolItem], outline_id: UUID, limit: int) -> list[ReviewPoolItem]:
    candidates = [it for it in pool if it.outline_id == outline_id and (it.state != "solid" or it.needs_verification)]
    # 加上最终排序键，让统计预测和稍后创建的真实队列在同分同时间时也一致。
    candidates.sort(key=lambda it: (-it.days_overdue, it.strength, it.next_review_at, str(it.kp_id)))
    return candidates[:limit]


async def find_goal_review(db: AsyncSession, user_id: UUID, outline_id: UUID) -> Session | None:
    """仅续接队列全部属于此目标的复习，避免跳到其他目标或全局清欠。"""
    ids = {
        str(kid)
        for kid in (
            await db.execute(
                select(KnowledgePoint.id).where(
                    KnowledgePoint.outline_id == outline_id, KnowledgePoint.removed_at.is_(None)
                )
            )
        ).scalars()
    }
    sessions = (
        await db.execute(
            select(Session)
            .where(Session.user_id == user_id, Session.type == "review", Session.status == "in_progress")
            .order_by(Session.started_at.desc())
        )
    ).scalars()
    return next((s for s in sessions if s.kp_queue and set(s.kp_queue) <= ids), None)


def predict_answer(data: dict, at: datetime, retention: float) -> float:
    targets = data["evidence"]["required_targets"]
    after, _ = transition(
        data,
        {
            "kind": "answer",
            "correct": True,
            "reference": True,
            "observed": True,
            "assisted": False,
            "target_id": select_target(data, targets, at),
        },
        at,
        retention,
    )
    return round(mastery_at(after, at), 1)


async def build_goal_mastery(
    db: AsyncSession, user_id: UUID, pool: list[ReviewPoolItem], at: datetime
) -> tuple[list[GoalMasteryResponse], dict[UUID, MasteryForecast], DailyLearningStatus]:
    from app.models.user import User
    from app.services.learning_engine import ALGORITHM_VERSION

    user = await db.get(User, user_id)
    outlines = list(
        (
            await db.execute(
                select(Outline)
                .where(Outline.user_id == user_id, Outline.status.in_(["active", "paused"]))
                .order_by(Outline.created_at, Outline.id)
            )
        ).scalars()
    )
    outline_ids = [o.id for o in outlines]
    totals = dict(
        (
            await db.execute(
                select(KnowledgePoint.outline_id, func.count(KnowledgePoint.id))
                .where(KnowledgePoint.outline_id.in_(outline_ids), KnowledgePoint.removed_at.is_(None))
                .group_by(KnowledgePoint.outline_id)
            )
        ).all()
    )
    plans = {}
    for p in (
        await db.execute(
            select(Plan)
            .where(Plan.outline_id.in_(outline_ids), Plan.status == "active")
            .order_by(Plan.created_at.desc())
        )
    ).scalars():
        plans.setdefault(p.outline_id, p.id)
    memories = {
        row.kp_id: row
        for row in (
            await db.execute(
                select(KpMemoryState).where(
                    KpMemoryState.user_id == user_id, KpMemoryState.kp_id.in_([it.kp_id for it in pool])
                )
            )
        ).scalars()
    }
    kps = {
        kp.id: kp
        for kp in (
            await db.execute(
                select(KnowledgePoint).where(
                    KnowledgePoint.outline_id.in_(outline_ids), KnowledgePoint.removed_at.is_(None)
                )
            )
        ).scalars()
    }
    sessions = list(
        (
            await db.execute(
                select(Session)
                .where(Session.user_id == user_id, Session.type == "review", Session.status == "in_progress")
                .order_by(Session.started_at.desc())
            )
        ).scalars()
    )
    outline_map = {o.id: o for o in outlines}
    forecasts: dict[UUID, MasteryForecast] = {}
    predicted: dict[UUID, float] = {}
    for it in pool:
        kp = kps[it.kp_id]
        version, spec = assessment_spec(
            kp.title, kp.description or "", kp.question_context or {}, outline_map[it.outline_id].depth_type
        )
        memory = memories.get(it.kp_id)
        data = (
            state_dict(memory)
            if memory and memory.spec_version == version and memory.algorithm_version == ALGORITHM_VERSION
            else fresh_state(version, [t["id"] for t in spec["targets"]])
        )
        # transition 深拷贝输入，不写记忆状态、学习事件或排期。
        clocks = [c["last_review"] for c in (data["card"] or {}).values() if c.get("last_review")]
        clocks += [m["last_exposure_at"] for m in data["evidence"]["by_target"].values() if m.get("last_exposure_at")]
        if data.get("last_exposure_at"):
            clocks.append(data["last_exposure_at"])
        if it.last_reviewed_days_ago is None or any(datetime.fromisoformat(c) > at for c in clocks):
            forecasts[it.kp_id] = MasteryForecast(kind="coverage")
            predicted[it.kp_id] = it.strength
            continue
        value = predict_answer(data, at, user.desired_retention)
        predicted[it.kp_id] = value
        if value > it.strength:
            forecast = MasteryForecast(kind="improve", questions=1, strength=value)
        elif predict_answer(data, at + timedelta(days=1), user.desired_retention) > mastery_at(
            data, at + timedelta(days=1)
        ):
            forecast = MasteryForecast(kind="tomorrow")
        else:
            forecast = MasteryForecast(kind="coverage" if it.needs_verification else "maintain")
        forecasts[it.kp_id] = forecast

    goals = []
    limit = get_settings().review_session_size
    for outline in outlines:
        items = [it for it in pool if it.outline_id == outline.id]
        queue = goal_review_queue(pool, outline.id, limit)
        strength = round(sum(it.strength for it in items) / len(items), 1) if items else 0.0
        forecast = MasteryForecast(kind="unstarted" if not items else "maintain")
        if queue:
            forecast = MasteryForecast(
                kind="tomorrow" if any(forecasts[it.kp_id].kind == "tomorrow" for it in queue) else "coverage"
            )
            total = sum(it.strength for it in items)
            for n, it in enumerate(queue, 1):
                total += predicted[it.kp_id] - it.strength
                value = round(total / len(items), 1)
                if value > strength:
                    forecast = MasteryForecast(kind="improve", questions=n, strength=value)
                    break
        ids = {str(kp.id) for kp in kps.values() if kp.outline_id == outline.id}
        existing = next((s for s in sessions if s.kp_queue and set(s.kp_queue) <= ids), None)
        if existing:
            # 已生成题目可能绑定旧考点，续学时不承诺新队列的预测。
            forecast = MasteryForecast(kind="resume")
        goals.append(
            GoalMasteryResponse(
                outline_id=outline.id,
                title=outline.domain,
                status=outline.status,
                plan_id=plans.get(outline.id),
                total_kps=totals.get(outline.id, 0),
                practiced_kps=len(items),
                strength=strength,
                assessment_available=any(it.assessment_available for it in items),
                review_count=sum(it.state != "solid" for it in items),
                review_questions=len(queue),
                next_review_at=min((it.next_review_at for it in items), default=None),
                review_session_id=existing.id if existing else None,
                forecast=forecast,
            )
        )
    from app.services.mastery_daily import apply_daily_forecasts

    daily = await apply_daily_forecasts(db, user_id, goals, forecasts, kps, outline_map, at, user.desired_retention)
    return goals, forecasts, daily
