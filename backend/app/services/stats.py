"""统计服务 — 学习数据聚合计算。

提供仪表盘统计和进度统计，包括连续学习天数（streak）、
答题正确率、掌握度分布、薄弱知识点等。
"""

from datetime import date, timedelta
from uuid import UUID

from sqlalchemy import Integer, case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import local_date_col, local_now, today, today_start_utc
from app.core.config import get_settings
from app.models.knowledge_point import KnowledgePoint
from app.models.outline import Outline
from app.models.plan import Plan
from app.models.question import Question
from app.models.response import Response
from app.models.session import Session
from app.models.user import User


async def get_check_in_calendar(db: AsyncSession, user: User) -> dict:
    """按完成会话的本地日期打卡，同一天多次完成只记一次。"""
    current_date = today()
    start_month = current_date.year * 12 + current_date.month - 1 - 2
    start_date = date(start_month // 12, start_month % 12 + 1, 1)
    dates = await _completed_dates(db, user.id, current_date)
    streak, _ = _streaks(dates, current_date)
    return {
        "today": current_date,
        "timezone": get_settings().default_timezone,
        "checked_dates": [day for day in dates if day >= start_date],
        "current_streak": streak,
    }


async def get_dashboard_stats(db: AsyncSession, user: User) -> dict:
    """计算首页仪表盘统计数据。

    返回：
    - streak: 当前连续学习天数与最长记录
    - total_answers: 累计答题数
    - total_correct_rate: 累计正确率（%）
    - overall_mastery: 平均掌握度分数
    - today_completed_count: 今日已完成答题数
    - today_target_questions: 今日目标题数（各活跃计划 N 之和）
    - active_outlines_count: 激活/暂停中的大纲数
    """
    _today = today()

    streak_current, streak_longest = _streaks(await _completed_dates(db, user.id, _today), _today)

    # 累计答题数与正确率
    is_correct = case((Response.final_verdict == "ai_correct", 1), else_=0)
    total_result = await db.execute(
        select(
            func.count(Response.id),
            func.avg(is_correct.cast(Integer)) * 100,
        ).where(
            Response.session_id.in_(
                select(Session.id).where(Session.user_id == user.id),
            )
        )
    )
    total_row = total_result.one()
    total_answers = total_row[0] or 0
    total_correct_rate = round(total_row[1] or 0.0, 1)

    from app.services.review_pool import overall_mastery_strength

    overall_mastery = await overall_mastery_strength(db, user.id)

    # 今日完成数（按用户时区计算）
    today_start = today_start_utc()
    today_result = await db.execute(
        select(func.count(Response.id)).where(
            Response.session_id.in_(
                select(Session.id).where(
                    Session.user_id == user.id,
                    Session.plan_id.in_(select(Plan.id).where(Plan.user_id == user.id, Plan.status == "active")),
                ),
            ),
            Response.answered_at >= today_start,
        )
    )
    today_completed = today_result.scalar() or 0

    # 激活/暂停中的大纲数
    active_result = await db.execute(
        select(func.count(Outline.id)).where(
            Outline.user_id == user.id,
            Outline.status.in_(["active", "paused"]),
        )
    )
    active_outlines = active_result.scalar() or 0

    # 首页与实际安排共用分母; 上限不足以全部使用时不显示不存在的题目。
    from app.services.daily_schedule import scheduled_question_count

    active_plans = (
        (await db.execute(select(Plan).where(Plan.user_id == user.id, Plan.status == "active").order_by(Plan.id)))
        .scalars()
        .all()
    )
    today_target = 0
    for p in active_plans:
        today_target += await scheduled_question_count(db, p)

    return {
        "streak": {"current": streak_current, "longest": streak_longest},
        "total_answers": total_answers,
        "total_correct_rate": total_correct_rate,
        "overall_mastery": overall_mastery,
        "today_completed_count": today_completed,
        "today_target_questions": today_target,
        "active_outlines_count": active_outlines,
    }


async def get_progress_stats(
    db: AsyncSession,
    user: User,
    days: int = 30,
) -> dict:
    """计算进度页详细统计。

    返回：
    - mastery_distribution: 知识点掌握度分布
    - daily_study: 最近 N 天每日学习记录
    - weak_points: 薄弱知识点列表
    - total_study_minutes: 总学习时长（分钟）
    """
    # 掌握度分布：按激活/暂停大纲内的知识点统计
    dist_result = await db.execute(
        select(
            KnowledgePoint.mastery_tag,
            func.count(KnowledgePoint.id),
        )
        .join(Outline, KnowledgePoint.outline_id == Outline.id)
        .where(
            Outline.user_id == user.id,
            Outline.status.in_(["active", "paused"]),
        )
        .where(KnowledgePoint.removed_at.is_(None))
        .group_by(KnowledgePoint.mastery_tag)
    )
    dist_rows = dist_result.all()
    mastery_dist = {"mastered": 0, "partial": 0, "unknown": 0}
    for tag, cnt in dist_rows:
        if tag in mastery_dist:
            mastery_dist[tag] = cnt
        else:
            mastery_dist["unknown"] += cnt

    # 最近 N 天每日学习记录
    daily_records = await _compute_daily_study(db, user.id, days)

    # 总学习时长
    total_minutes = sum(r["minutes"] for r in daily_records)

    # 薄弱知识点（非 mastered，按最近得分排序）
    weak_points = await _get_weak_points(db, user.id, limit=20)

    return {
        "mastery_distribution": mastery_dist,
        "daily_study": daily_records,
        "weak_points": weak_points,
        "total_study_minutes": round(total_minutes, 1),
    }


async def _completed_dates(db: AsyncSession, user_id: UUID, through: date) -> list[date]:
    local_date = local_date_col(Session.ended_at)
    return list(
        await db.scalars(
            select(local_date)
            .where(Session.user_id == user_id, Session.status == "completed", local_date <= through)
            .distinct()
            .order_by(local_date)
        )
    )


def _streaks(dates: list[date], through: date) -> tuple[int, int]:
    current = longest = 0
    previous = None
    for day in dates:
        current = current + 1 if previous and day == previous + timedelta(days=1) else 1
        longest = max(longest, current)
        previous = day
    if previous is None or previous < through - timedelta(days=1):
        current = 0
    return current, longest


async def _compute_daily_study(db: AsyncSession, user_id: UUID, days: int) -> list[dict]:
    """获取最近 N 天每日学习记录（补全无学习日期）。"""
    _local_now = local_now()
    start_date = (_local_now - timedelta(days=days - 1)).date()
    local_date = local_date_col(Response.answered_at)
    settings = get_settings()
    # 历史记录优先用实际作答耗时，两种计时均缺失时只计题数。
    legacy_seconds = case(
        (
            Response.answer_duration_seconds.is_not(None),
            func.least(settings.engagement_max_seconds, func.greatest(0.0, Response.answer_duration_seconds)),
        ),
        else_=0.0,
    )
    start = _local_now.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=days - 1)
    rows = await db.execute(
        select(
            local_date, func.count(Response.id), func.sum(func.coalesce(Response.engagement_seconds, legacy_seconds))
        )
        .join(Session, Session.id == Response.session_id)
        .where(Session.user_id == user_id, Response.answered_at >= start, Response.answered_at <= _local_now)
        .group_by(local_date)
    )
    study_map = {
        str(day): {"date": str(day), "minutes": round(seconds / 60.0, 1), "answers": answers}
        for day, answers, seconds in rows
    }

    records = []
    current = start_date
    while current <= _local_now.date():
        key = str(current)
        records.append(study_map.get(key, {"date": key, "minutes": 0.0, "answers": 0}))
        current += timedelta(days=1)

    return records


async def _get_weak_points(db: AsyncSession, user_id: UUID, limit: int = 20) -> list[dict]:
    """获取薄弱知识点列表（非 mastered，按最近得分从低到高排序）。"""
    result = await db.execute(
        select(
            KnowledgePoint.id,
            KnowledgePoint.title,
            KnowledgePoint.mastery_tag,
            KnowledgePoint.outline_id,
            Outline.domain.label("outline_domain"),
        )
        .join(Outline, KnowledgePoint.outline_id == Outline.id)
        .where(
            Outline.user_id == user_id,
            Outline.status.in_(["active", "paused"]),
            KnowledgePoint.has_answer_records.is_(True),
            KnowledgePoint.removed_at.is_(None),
            KnowledgePoint.mastery_tag != "mastered",
        )
        .order_by(KnowledgePoint.mastery_tag, KnowledgePoint.title)
        .limit(limit)
    )
    rows = result.all()

    weak_points = []
    for row in rows:
        kp_id = row[0]
        avg_score = None
        recent_scores = []

        weak_points.append(
            {
                "id": kp_id,
                "title": row[1],
                "mastery_score": avg_score,
                "mastery_tag": row[2],
                "outline_id": row[3],
                "outline_domain": row[4],
                "recent_scores": recent_scores,
            }
        )

    # 按平均分从低到高排序（最弱的排在前面）
    weak_points.sort(key=lambda x: x["mastery_score"] or 999)
    return weak_points


async def get_plan_today_stats(db: AsyncSession, user_id: UUID, plan_id: UUID) -> dict:
    """计算指定 plan 今日的学习统计。

    返回：
    - answered: 今日答题数
    - correct_rate: 今日正确率（%）
    - new_count: 今日新学题数（当天开始时未学过的知识点）
    - review_count: 今日复习题数
    """
    today_start = today_start_utc()

    # 今日该 plan 的所有答题记录
    responses_result = await db.execute(
        select(Response, Question.kp_id)
        .join(Session, Response.session_id == Session.id)
        .join(Question, Response.question_id == Question.id)
        .where(
            Session.user_id == user_id,
            Session.plan_id == plan_id,
            Response.answered_at >= today_start,
        )
    )
    rows = responses_result.all()

    if not rows:
        return {"answered": 0, "correct_rate": 0.0, "new_count": 0, "review_count": 0}

    answered = len(rows)
    correct_count = sum(1 for r, _ in rows if r.final_verdict == "ai_correct")
    correct_rate = round(correct_count / answered * 100, 1) if answered > 0 else 0.0

    kp_ids = {kp_id for _, kp_id in rows}
    historical_ids = set(
        (
            await db.execute(
                select(Question.kp_id)
                .join(Response, Response.question_id == Question.id)
                .join(Session, Response.session_id == Session.id)
                .where(
                    Session.user_id == user_id,
                    Question.kp_id.in_(kp_ids),
                    Response.answered_at < today_start,
                )
                .distinct()
            )
        ).scalars()
    )
    new_ids = {str(kid) for kid in kp_ids - historical_ids}
    plan = await db.get(Plan, plan_id)
    schedule = plan.daily_schedule if plan else None
    if schedule and schedule.get("date") == today().isoformat():
        allocated_ids = set(schedule["queue"])
        new_ids = (new_ids - allocated_ids) | set(schedule["new_kp_ids"])
    # 统计题目槽位, 多道新学题不会答完后变成一条知识点记录。
    new_count = sum(str(kp_id) in new_ids for _, kp_id in rows)
    review_count = answered - new_count

    # 查询今日最新已完成会话的小结状态
    today_session_info = await db.execute(
        select(Session)
        .where(
            Session.plan_id == plan_id,
            Session.user_id == user_id,
            Session.status == "completed",
            Session.ended_at >= today_start,
        )
        .order_by(Session.ended_at.desc())
        .limit(1)
    )
    today_session = today_session_info.scalar_one_or_none()

    result: dict = {
        "answered": answered,
        "correct_rate": correct_rate,
        "new_count": new_count,
        "review_count": review_count,
    }
    if today_session:
        result["today_session_id"] = str(today_session.id)
        result["today_session_summary_status"] = today_session.summary_status

    return result
