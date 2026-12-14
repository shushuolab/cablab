"""掌握页: 考点记忆强度、按自然日判定的保持率和版本一致的历史对比。"""

from datetime import UTC, date, datetime, timedelta
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import local_date_of, local_now, now
from app.core.config import get_settings
from app.models.knowledge_point import KnowledgePoint
from app.models.learning import KpLearningEvent
from app.models.outline import Outline
from app.schemas.mastery import (
    DueTodayOutline,
    KpMasteryResponse,
    MasteryCounts,
    MasteryDashboardResponse,
    MasteryMilestoneResponse,
    MasteryOverviewResponse,
    RetentionPointResponse,
    RetentionTrendResponse,
)
from app.services.learning_engine import ALGORITHM_VERSION, mastery_at
from app.services.review_pool import compute_review_pool

_RETENTION_WINDOW_DAYS = 56
_OUTLINE_RECOVERY_MIN_PP = 3.0


def _week_start(d: date) -> date:
    return d - timedelta(days=d.weekday())


async def _retention_trend(db: AsyncSession, user_id: UUID, at: datetime) -> RetentionTrendResponse:
    """周度重测正确率序列(仅含有数据的周)。"""
    since = at - timedelta(days=_RETENTION_WINDOW_DAYS)
    events = (
        await db.execute(
            select(KpLearningEvent)
            .where(
                KpLearningEvent.user_id == user_id,
                KpLearningEvent.kind == "answer",
                KpLearningEvent.occurred_at >= since,
                KpLearningEvent.occurred_at <= at,
            )
            .order_by(KpLearningEvent.occurred_at)
        )
    ).scalars()
    rows = []
    seen = set()
    for event in events:
        result = event.payload["result"]
        key = (event.kp_id, local_date_of(event.occurred_at))
        if result.get("algorithm_version") != ALGORITHM_VERSION or not result.get("eligible_retest") or key in seen:
            continue
        seen.add(key)
        rows.append(("ai_correct" if result["correct"] else "ai_incorrect", event.occurred_at))
    buckets: dict[date, list[bool]] = {}
    for verdict, answered_at in rows:
        buckets.setdefault(_week_start(local_date_of(answered_at)), []).append(verdict == "ai_correct")
    points = [
        RetentionPointResponse(week_label=f"{w.month}.{w.day}", value=round(sum(v) / len(v) * 100, 1))
        for w, v in sorted(buckets.items())
    ]
    current = points[-1].value if points else None
    delta_month = round(current - points[-5].value, 1) if current is not None and len(points) >= 5 else None
    return RetentionTrendResponse(points=points, current=current, delta_month_pp=delta_month)


async def _milestones(
    db: AsyncSession,
    user_id: UUID,
    pool_strength_by_outline: dict[UUID, list[float]],
    asof_strengths: dict[UUID, float],
    kp_outline: dict[UUID, UUID],
    kp_title_by_outline: dict[UUID, str],
    retention: RetentionTrendResponse,
    at: datetime,
) -> list[MasteryMilestoneResponse]:
    miles: list[MasteryMilestoneResponse] = []

    local = local_now(at)
    monday_utc = (
        (local - timedelta(days=local.weekday())).replace(hour=0, minute=0, second=0, microsecond=0).astimezone(UTC)
    )
    # 按本周进入稳定掌握状态的知识点去重统计。
    mastered = (
        await db.execute(
            select(func.count(func.distinct(KpLearningEvent.kp_id))).where(
                KpLearningEvent.user_id == user_id,
                KpLearningEvent.kind == "answer",
                KpLearningEvent.payload["result"]["stage"].as_string() == "stable",
                func.coalesce(KpLearningEvent.payload["before"]["stage"].as_string(), "") != "stable",
                KpLearningEvent.occurred_at >= monday_utc,
                KpLearningEvent.occurred_at <= at,
            )
        )
    ).scalar_one()
    if mastered:
        miles.append(
            MasteryMilestoneResponse(
                icon="🎯",
                title=f"攻克 {mastered} 个薄弱点",
                desc="本周有知识点达到已掌握",
            )
        )

    if (
        retention.current is not None
        and len(retention.points) >= 4
        and retention.current == max(p.value for p in retention.points)
    ):
        miles.append(
            MasteryMilestoneResponse(
                icon="📈",
                title="保持率创新高",
                desc=f"重测正确率 {retention.current:.0f}%,近 8 周最高",
            )
        )

    best_delta = 0.0
    best_outline: UUID | None = None
    for outline_id, strengths in pool_strength_by_outline.items():
        asof_vals = [asof_strengths[kp] for kp, ol in kp_outline.items() if ol == outline_id and kp in asof_strengths]
        if not asof_vals or not strengths:
            continue
        delta = sum(strengths) / len(strengths) - sum(asof_vals) / len(asof_vals)
        if delta >= _OUTLINE_RECOVERY_MIN_PP and delta > best_delta:
            best_delta = delta
            best_outline = outline_id
    if best_outline is not None:
        miles.append(
            MasteryMilestoneResponse(
                icon="🧠",
                title=f"「{kp_title_by_outline[best_outline]}」在恢复",
                desc=f"掌握度较上周 +{best_delta:.0f} 个百分点",
            )
        )
    return miles[:3]


async def get_mastery_dashboard(db: AsyncSession, user_id: UUID) -> MasteryDashboardResponse:
    at = now()
    pool = await compute_review_pool(db, user_id, at)
    from app.services.mastery_goals import build_goal_mastery

    goals, forecasts, daily = await build_goal_mastery(db, user_id, pool, at)

    counts = MasteryCounts(
        solid=sum(1 for it in pool if it.state == "solid"),
        due=sum(1 for it in pool if it.state == "due"),
        fading=sum(1 for it in pool if it.state == "fading"),
    )
    overall = round(sum(it.strength for it in pool) / len(pool), 1) if pool else 0.0

    # 同一知识点集合、同一算法版本下比较历史状态, 不使用未来作答重算过去。
    from app.models.learning import KpLearningEvent, KpMemoryState

    cutoff = at - timedelta(days=7)
    asof_strengths: dict[UUID, float] = {}
    assessed_ids = [item.kp_id for item in pool if item.stage != "unassessed"]
    if assessed_ids:
        after = KpLearningEvent.payload["after"]
        snapshots = await db.execute(
            select(KpLearningEvent.kp_id, after)
            .join(
                KpMemoryState,
                (KpMemoryState.kp_id == KpLearningEvent.kp_id) & (KpMemoryState.user_id == KpLearningEvent.user_id),
            )
            .where(
                KpLearningEvent.user_id == user_id,
                KpLearningEvent.kp_id.in_(assessed_ids),
                KpLearningEvent.occurred_at <= cutoff,
                KpMemoryState.algorithm_version == ALGORITHM_VERSION,
                after["algorithm_version"].as_string() == ALGORITHM_VERSION,
                after["spec_version"].as_string() == KpMemoryState.spec_version,
            )
            .distinct(KpLearningEvent.kp_id)
            .order_by(
                KpLearningEvent.kp_id,
                KpLearningEvent.occurred_at.desc(),
                KpLearningEvent.created_at.desc(),
                KpLearningEvent.id.desc(),
            )
        )
        asof_strengths = {kp_id: mastery_at(snapshot, cutoff) for kp_id, snapshot in snapshots}
    paired = [it for it in pool if it.kp_id in asof_strengths]
    delta_week = (
        round(
            sum(it.strength - asof_strengths[it.kp_id] for it in paired) / len(paired),
            1,
        )
        if paired
        else None
    )

    active_outline_ids = select(Outline.id).where(
        Outline.user_id == user_id,
        Outline.status.in_(["active", "paused"]),
    )
    unstarted = (
        await db.execute(
            select(func.count(KnowledgePoint.id)).where(
                KnowledgePoint.outline_id.in_(active_outline_ids),
                KnowledgePoint.removed_at.is_(None),
                KnowledgePoint.has_answer_records.is_(False),
            )
        )
    ).scalar_one()

    due_by_outline: dict[UUID, DueTodayOutline] = {}
    for it in pool:
        if it.state != "due":
            continue
        entry = due_by_outline.get(it.outline_id)
        if entry is None:
            entry = DueTodayOutline(
                outline_id=it.outline_id,
                title=it.domain,
                plan_id=it.plan_id,
                count=0,
            )
            due_by_outline[it.outline_id] = entry
        entry.count += 1

    retention = await _retention_trend(db, user_id, at)

    pool_strength_by_outline: dict[UUID, list[float]] = {}
    kp_outline: dict[UUID, UUID] = {}
    kp_title_by_outline: dict[UUID, str] = {}
    for it in pool:
        if it.kp_id in asof_strengths:
            pool_strength_by_outline.setdefault(it.outline_id, []).append(it.strength)
        kp_outline[it.kp_id] = it.outline_id
        kp_title_by_outline.setdefault(it.outline_id, it.domain)

    milestones = await _milestones(
        db, user_id, pool_strength_by_outline, asof_strengths, kp_outline, kp_title_by_outline, retention, at
    )

    overview = MasteryOverviewResponse(
        overall_strength=overall,
        assessment_available=any(it.assessment_available for it in pool),
        delta_week_pp=delta_week,
        total_kps=len(pool),
        active_outlines=len({it.outline_id for it in pool}),
        unstarted_count=unstarted or 0,
        review_round_size=get_settings().review_session_size,
        counts=counts,
        due_today_by_outline=list(due_by_outline.values()),
        updated_at=at,
    )
    kps = [
        KpMasteryResponse(
            id=it.kp_id,
            title=it.kp_title,
            domain=it.domain,
            outline_id=it.outline_id,
            strength=it.strength,
            state=it.state,
            last_reviewed_days_ago=it.last_reviewed_days_ago,
            days_overdue=it.days_overdue,
            stage=it.stage,
            stage_label=it.stage_label,
            needs_verification=it.needs_verification,
            stability_days=it.stability_days,
            curve=it.curve or [],
            evidence_days=it.evidence_days,
            assessment_available=it.assessment_available,
            curve_preliminary=it.curve_preliminary,
            next_review_at=it.next_review_at,
            target_details=it.target_details or [],
            recent_attempts=it.recent_attempts or [],
            forecast=forecasts.get(it.kp_id),
        )
        for it in pool
    ]
    return MasteryDashboardResponse(
        overview=overview, kps=kps, retention=retention, milestones=milestones, goals=goals, daily_learning=daily
    )
