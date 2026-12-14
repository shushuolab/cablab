"""每日学习调度器。

按遗留任务、到期复习、新知识点和常规复习构建每日队列。
首次加载时按历史表现分配同一知识点的题量, 当天固定且不超过每日上限。
当天答案不触发追加, 候选容量不足时以实际安排为准。
"""

import logging
from dataclasses import dataclass, field
from datetime import timedelta
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import now as clock_now
from app.core.clock import today as clock_today
from app.core.clock import today_start_utc
from app.core.config import get_settings
from app.models.knowledge_point import KnowledgePoint
from app.models.plan import Plan
from app.models.question import Question
from app.models.response import Response
from app.models.review_schedule import ReviewSchedule
from app.models.session import Session

logger = logging.getLogger(__name__)

# 分带常量 (band), 见模块 docstring
BAND_CARRY = 1200
BAND_OVERDUE = 1000
BAND_GIVEUP = 900
BAND_DUE = 800
BAND_RELEARN = 500
BAND_NEW = 300
BAND_REVIEW = 200
BAND_FILLER = 50

# 保底带阈值: band >= 该值的槽位不受预算停机影响 (债必须当天出得完)
GUARANTEED_BAND = BAND_DUE

# 视为"答对"的最终判定 (争议改判 = 对)
_CORRECT_VERDICTS = {"ai_correct", "user_forced_correct"}


@dataclass
class KpCandidate:
    kp_id: UUID
    band: int
    kind: str  # carry/overdue/giveup/due/relearn/new/review/filler


@dataclass
class SchedulerBands:
    """分带调度结果; 每带内部已按各自紧迫度排好序, 带间不相交。"""

    carry: list[UUID] = field(default_factory=list)
    urgent: list[KpCandidate] = field(default_factory=list)  # overdue + giveup + due, 保底
    relearn: list[KpCandidate] = field(default_factory=list)
    new: list[KpCandidate] = field(default_factory=list)
    review: list[KpCandidate] = field(default_factory=list)
    filler: list[KpCandidate] = field(default_factory=list)

    @property
    def guaranteed_ids(self) -> list[UUID]:
        return [*self.carry, *(c.kp_id for c in self.urgent)]


# ---------------------------------------------------------------------------
# 时间账本: 配速 / 今日已耗 / 剩余预算
# ---------------------------------------------------------------------------


def pace_seconds(plan: Plan) -> float:
    """该计划的单题配速估计 (秒): EWMA 实测值, 未校准时用冷启动常数; 两端 clamp。"""
    settings = get_settings()
    raw = plan.pace_seconds_ewma if plan.pace_seconds_ewma is not None else settings.pace_default_seconds
    return min(max(raw, settings.pace_min_seconds), settings.pace_max_seconds)


async def plan_time_consumed_seconds(db: AsyncSession, plan: Plan) -> float:
    """今日该计划日常学习线已消耗的时间 (秒)。

    记账口径 = 每题 engagement_seconds (服务端实测交付->提交); 缺失时回退前端上报的
    answer_duration_seconds; 两者都缺 (旧数据) 按当前配速常数计。只统计日常线会话
    (Session.plan_id == plan.id) — 清欠/场景功能是预算之外的自选动作。
    """
    today_start = today_start_utc()
    per_question_default = pace_seconds(plan)
    result = await db.execute(
        select(
            func.sum(
                func.coalesce(
                    Response.engagement_seconds,
                    Response.answer_duration_seconds,
                    per_question_default,
                )
            )
        )
        .select_from(Response)
        .join(Session, Session.id == Response.session_id)
        .where(
            Session.plan_id == plan.id,
            Session.user_id == plan.user_id,
            Response.answered_at >= today_start,
            Response.answered_at <= clock_now(),
        )
    )
    return float(result.scalar() or 0.0)


async def remaining_budget_seconds(db: AsyncSession, plan: Plan) -> float:
    """今日剩余时间预算 (秒), 最小 0。"""
    consumed = await plan_time_consumed_seconds(db, plan)
    return max(0.0, plan.daily_minutes * 60 - consumed)


def update_pace_ewma(plan: Plan, engagement_seconds: float) -> None:
    """答题结算后在线更新配速 EWMA (调用方负责 flush)。"""
    settings = get_settings()
    alpha = settings.pace_ewma_alpha
    clamped = min(max(engagement_seconds, settings.engagement_min_seconds), settings.pace_max_seconds)
    if plan.pace_seconds_ewma is None:
        plan.pace_seconds_ewma = clamped
    else:
        plan.pace_seconds_ewma = alpha * clamped + (1 - alpha) * plan.pace_seconds_ewma


# ---------------------------------------------------------------------------
# 候选评分
# ---------------------------------------------------------------------------


async def _today_answer_state(db: AsyncSession, plan: Plan, outline_id: UUID) -> dict[UUID, dict]:
    """今日该大纲每 KP 的作答状态: 最后一次判定 / 最后作答时间 / 当日最低掌握分。"""
    today_start = today_start_utc()
    result = await db.execute(
        select(
            Question.kp_id,
            Response.final_verdict,
            Response.answered_at,
            Response.mastery_score,
        )
        .join(Response, Response.question_id == Question.id)
        .join(Session, Session.id == Response.session_id)
        .where(
            Question.outline_id == outline_id,
            Session.user_id == plan.user_id,
            Response.answered_at >= today_start,
            Response.answered_at <= clock_now(),
        )
        .order_by(Response.answered_at)
    )
    state: dict[UUID, dict] = {}
    for kp_id, verdict, answered_at, score in result.all():
        entry = state.setdefault(kp_id, {"last_verdict": None, "last_answered_at": None, "min_score": None})
        entry["last_verdict"] = verdict
        entry["last_answered_at"] = answered_at
        if score is not None:
            entry["min_score"] = score if entry["min_score"] is None else min(entry["min_score"], float(score))
    return state


async def classify_card_first_band(db: AsyncSession, user_id: UUID, kp_id: UUID, outline_id: UUID) -> str | None:
    """show_card_first 的逐题轻量判定 (知识优先模式: 仅 new/relearn 卡面先行)。

    new 表示无排期且今天没答过; relearn 仅供已有会话判断卡片展示方式,
    不会使当天已答过的知识点重新进入每日队列。其余情况直接展示题目。
    """
    has_schedule = (
        await db.execute(
            select(ReviewSchedule.id)
            .where(
                ReviewSchedule.outline_id == outline_id,
                ReviewSchedule.user_id == user_id,
                ReviewSchedule.kp_id == kp_id,
            )
            .limit(1)
        )
    ).scalar_one_or_none()
    last_verdict = (
        await db.execute(
            select(Response.final_verdict)
            .join(Question, Response.question_id == Question.id)
            .join(Session, Session.id == Response.session_id)
            .where(
                Question.kp_id == kp_id,
                Question.outline_id == outline_id,
                Session.user_id == user_id,
                Response.answered_at >= today_start_utc(),
                Response.answered_at <= clock_now(),
            )
            .order_by(Response.answered_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if last_verdict is not None:
        return "relearn" if last_verdict not in _CORRECT_VERDICTS else None
    return "new" if has_schedule is None else None


async def _giveup_kp_times(db: AsyncSession, plan: Plan, outline_id: UUID, since) -> dict[UUID, object]:
    """昨天有放弃记录的 KP -> 最近放弃时间。"""
    result = await db.execute(
        select(Question.kp_id, func.max(Response.answered_at))
        .join(Response, Response.question_id == Question.id)
        .join(Session, Session.id == Response.session_id)
        .where(
            Question.outline_id == outline_id,
            Session.user_id == plan.user_id,
            Response.is_give_up == True,  # noqa: E712
            Response.answered_at >= since,
            Response.answered_at < today_start_utc(),
        )
        .group_by(Question.kp_id)
    )
    return {row[0]: row[1] for row in result.all()}


async def _expired_session_kp_ids(db: AsyncSession, outline_id: UUID) -> list[UUID]:
    """过期会话中未完成的 KP (保持队列序; 与旧 Tier 1 同口径)。"""
    plan_result = await db.execute(select(Plan.id).where(Plan.outline_id == outline_id))
    plan_ids = [row[0] for row in plan_result.all()]
    if not plan_ids:
        return []
    expired_sessions = await db.execute(
        select(Session).where(
            Session.plan_id.in_(plan_ids),
            Session.status == "expired",
        )
    )
    ids: list[UUID] = []
    for session in expired_sessions.scalars().all():
        queue = session.kp_queue or []
        from app.services.session_navigation import unanswered_indices

        indices = (
            list(range(session.current_index, len(queue)))
            if session.question_slots is None
            else await unanswered_indices(db, session)
        )
        for index in indices:
            kp_id_str = queue[index]
            try:
                kid = UUID(kp_id_str) if isinstance(kp_id_str, str) else UUID(str(kp_id_str))
            except (ValueError, AttributeError, TypeError):
                continue
            if kid not in ids:
                ids.append(kid)
    return ids


async def rank_daily_candidates(
    db: AsyncSession,
    plan: Plan,
    *,
    carry_over_kps: list[str] | None = None,
) -> SchedulerBands:
    """对计划所属大纲的全部 KP 分带排序 (见模块 docstring 的分带表)。"""
    now = clock_now()
    outline_id = plan.outline_id
    bands = SchedulerBands()

    kp_result = await db.execute(
        select(KnowledgePoint)
        .where(KnowledgePoint.outline_id == outline_id, KnowledgePoint.removed_at.is_(None))
        .order_by(KnowledgePoint.chapter_index, KnowledgePoint.order_index)
    )
    all_kps = list(kp_result.scalars().all())
    all_kp_ids = {kp.id for kp in all_kps}
    if not all_kps:
        return bands

    rs_result = await db.execute(
        select(ReviewSchedule).where(
            ReviewSchedule.outline_id == outline_id,
            ReviewSchedule.user_id == plan.user_id,
        )
    )
    schedules = {rs.kp_id: rs for rs in rs_result.scalars().all()}

    today_state = await _today_answer_state(db, plan, outline_id)

    claimed: set[UUID] = set()

    # --- carry (1200): 昨日遗留, 调用方给定顺序 ---
    for kp_str in carry_over_kps or []:
        try:
            kid = UUID(str(kp_str))
        except (ValueError, TypeError):
            continue
        if kid in all_kp_ids and kid not in claimed and kid not in today_state:
            bands.carry.append(kid)
            claimed.add(kid)

    # --- overdue (1000): 过期会话遗留; 今天已作答的视为债已还 ---
    for kid in await _expired_session_kp_ids(db, outline_id):
        if kid in all_kp_ids and kid not in claimed and kid not in today_state:
            bands.urgent.append(KpCandidate(kid, BAND_OVERDUE, "overdue"))
            claimed.add(kid)

    # --- giveup (900): 昨天放弃且今天尚未作答 (今日放弃不触发追加) ---
    giveup_times = await _giveup_kp_times(db, plan, outline_id, today_start_utc(now) - timedelta(days=1))
    for kid, _gave_at in sorted(giveup_times.items(), key=lambda kv: kv[1], reverse=True):
        if kid in all_kp_ids and kid not in claimed and kid not in today_state:
            bands.urgent.append(KpCandidate(kid, BAND_GIVEUP, "giveup"))
            claimed.add(kid)

    # --- due (800): 今天结束前到点的复习 (与掌握页「今天该复习」同口径), 按到点先后 ---
    end_of_today = today_start_utc() + timedelta(days=1)
    due_schedules = sorted(
        (rs for rs in schedules.values() if rs.next_review_at < end_of_today),
        key=lambda rs: rs.next_review_at,
    )
    for rs in due_schedules:
        kid = rs.kp_id
        if kid in all_kp_ids and kid not in claimed and kid not in today_state:
            bands.urgent.append(KpCandidate(kid, BAND_DUE, "due"))
            claimed.add(kid)

    # 初次生成/升级接管时排除当天已答点; 已保存安排中的重复槽位不经过这里。

    # --- new (300): 从未作答 (无复习排期且今天没答过), 按大纲顺序推进 ---
    for kp in all_kps:
        if kp.id not in claimed and kp.id not in schedules and kp.id not in today_state:
            bands.new.append(KpCandidate(kp.id, BAND_NEW, "new"))
            claimed.add(kp.id)

    # --- review (200): 未到点的常规复习, 到点近的在前 ---
    # 今天已作答的 KP 不再进入常规复习带。
    future_schedules = sorted(
        (rs for rs in schedules.values() if rs.next_review_at >= end_of_today),
        key=lambda rs: rs.next_review_at,
    )
    for rs in future_schedules:
        if rs.kp_id in all_kp_ids and rs.kp_id not in claimed and rs.kp_id not in today_state:
            bands.review.append(KpCandidate(rs.kp_id, BAND_REVIEW, "review"))
            claimed.add(rs.kp_id)

    # 已答对的点不再为了填满时间而反复出现; 复习由实际到期时间驱动。

    logger.info(
        "调度分带完成: plan=%s, carry=%d, urgent=%d, relearn=%d, new=%d, review=%d, filler=%d",
        plan.id,
        len(bands.carry),
        len(bands.urgent),
        len(bands.relearn),
        len(bands.new),
        len(bands.review),
        len(bands.filler),
    )
    return bands


async def count_guaranteed_remaining(db: AsyncSession, plan: Plan) -> int:
    """尚未服务的保底候选数 (过期遗留 + 24h 放弃 + 今日到点复习)。

    每日目标判定用: 预算耗尽但保底债还在时, 仍然放行创建会话 (债必须当天出得完)。
    不含 carry_over — 昨日遗留只在 create_session 归档旧会话时才可见, 那条路径
    本来就无条件放行。
    """
    bands = await rank_daily_candidates(db, plan)
    return len(bands.urgent)


async def historical_question_quotas(db: AsyncSession, plan: Plan, bands: SchedulerBands) -> dict[UUID, int]:
    """只读今天之前的表现: 新知 2 题, 薄弱/上次答错 3 题, 其余复习 1 题。

    这是有限的练习量分配, 不把同日多次答对当作跨日掌握证据。
    """
    from app.models.learning import KpMemoryState

    ids = set(bands.guaranteed_ids) | {c.kp_id for c in bands.new + bands.review}
    if not ids:
        return {}
    latest = (
        await db.execute(
            select(Question.kp_id, Response.final_verdict, Response.mastery_score)
            .join(Response, Response.question_id == Question.id)
            .join(Session, Session.id == Response.session_id)
            .where(Session.user_id == plan.user_id, Question.kp_id.in_(ids), Response.answered_at < today_start_utc())
            .distinct(Question.kp_id)
            .order_by(Question.kp_id, Response.answered_at.desc(), Response.id)
        )
    ).all()
    quotas = {kid: 1 for kid in ids}
    quotas.update({c.kp_id: 2 for c in bands.new})
    for kid, verdict, score in latest:
        if verdict not in _CORRECT_VERDICTS or (score is not None and score < 60):
            quotas[kid] = 3
    # 记忆阶段只使用昨天结束前的状态; 当天自选练习不改变每日分配依据。
    weak_ids = (
        await db.execute(
            select(KpMemoryState.kp_id).where(
                KpMemoryState.user_id == plan.user_id,
                KpMemoryState.kp_id.in_(ids),
                KpMemoryState.stage.in_(["learning", "relearning"]),
                KpMemoryState.last_exposure_at < today_start_utc(),
            )
        )
    ).scalars()
    quotas.update({kid: 3 for kid in weak_ids})
    return quotas


def allocate_daily_questions(
    bands: SchedulerBands, quotas: dict[UUID, int], limit: int, ratio: dict | None
) -> tuple[list[str], int]:
    """先覆盖积压/到期点, 再按新学比例分配槽位; 重复题按轮穿插, 每点至多 3 题。"""
    new_ids = {c.kp_id for c in bands.new}
    guaranteed = bands.guaranteed_ids[:limit]
    queue = list(guaranteed)
    used = {kid: 1 for kid in guaranteed}
    new_ratio = min(1.0, max(0.0, (ratio or {"new": 0.6}).get("new", 0.6)))

    def pool(ids: list[UUID]) -> list[UUID]:
        return [kid for turn in range(3) for kid in ids if used.get(kid, 0) + turn < min(3, quotas.get(kid, 1))]

    news = pool([c.kp_id for c in bands.new])
    reviews = pool(list(dict.fromkeys([*bands.guaranteed_ids, *(c.kp_id for c in bands.review)])))
    new_count = sum(kid in new_ids for kid in queue)
    while len(queue) < limit and (news or reviews):
        take_new = bool(news) and (not reviews or new_count < round((len(queue) + 1) * new_ratio))
        candidates = news if take_new else reviews
        # 优先错开同一知识点; 仅有一个候选时允许相邻。
        index = next((i for i, kid in enumerate(candidates) if not queue or kid != queue[-1]), 0)
        queue.append(candidates.pop(index))
        new_count += int(take_new)
    return [str(kid) for kid in queue], len(guaranteed)


def compute_daily_target(plan: Plan) -> int:
    """按当前配速把每日时长预算换算成目标题数: N = round(daily_minutes*60 / pace)。

    受 [1, daily_budget_max_questions] 约束。纯函数 (不触库)。
    """
    settings = get_settings()
    pace = pace_seconds(plan)
    raw = round(plan.daily_minutes * 60 / pace)
    return min(max(raw, 1), settings.daily_budget_max_questions)


async def ensure_daily_target(db: AsyncSession, plan: Plan) -> int:
    """返回今日目标题数; 跨天(或首次)时按当前配速重算并写回 plan (调用方负责 flush/commit)。

    首次安排优先使用创建目标时确认的题量(即使隔天才开始学习)。
    后续 N 在当天首次访问每日安排时按上一次(含昨日)配速冻结,
    日内不再随实时耗时变化 — 目标稳定、可预期, 配速只影响明天。
    """
    today = clock_today()
    if plan.daily_target_date != today or plan.daily_target_questions is None:
        first_count = plan.initial_question_count if plan.daily_target_date is None else None
        plan.daily_target_date = today
        plan.daily_target_questions = (
            min(max(first_count, 1), get_settings().daily_budget_max_questions)
            if first_count is not None
            else compute_daily_target(plan)
        )
        logger.info(
            "每日目标题数重算: plan=%s, date=%s, N=%d, pace=%.0fs",
            plan.id,
            today,
            plan.daily_target_questions,
            pace_seconds(plan),
        )
    return plan.daily_target_questions


async def remaining_today(db: AsyncSession, plan: Plan) -> int:
    """今日剩余目标题数 = N(当日固定) - 今日已答。"""
    target = await ensure_daily_target(db, plan)
    answered = await plan_questions_answered_today(db, plan)
    return max(0, target - answered)


def estimate_minutes_from_pace(queue_len: int, pace: float) -> int:
    """队列预计时长(分钟) = round(len*pace/60), 非空保底 1, 空队列 0。

    纯函数、全 app 单一口径 — 首页「预计」tile 与会话 overview 共用,
    此前两处各自拍了不同保底(1 vs 5 分钟)导致同一队列显示不一致。
    """
    return max(round(queue_len * pace / 60), 1) if queue_len > 0 else 0


def estimate_round_minutes(queue_len: int, plan: Plan) -> int:
    """本轮/剩余队列的预计时长 (分钟), 用当日配速口径 — 首页「预计」tile 数据源。"""
    return estimate_minutes_from_pace(queue_len, daily_pace_seconds(plan))


def daily_pace_seconds(plan: Plan) -> float:
    schedule = plan.daily_schedule or {}
    if schedule.get("date") == clock_today().isoformat():
        return schedule["pace"]
    return pace_seconds(plan)


async def plan_questions_answered_today(db: AsyncSession, plan: Plan) -> int:
    """今日该计划日常线已答题数 (硬上限护栏与前端展示共用)。"""
    today_start = today_start_utc()
    result = await db.execute(
        select(func.count(Response.id))
        .select_from(Response)
        .join(Session, Session.id == Response.session_id)
        .where(
            Session.plan_id == plan.id,
            Session.user_id == plan.user_id,
            Response.answered_at >= today_start,
            Response.answered_at <= clock_now(),
        )
    )
    return int(result.scalar() or 0)
