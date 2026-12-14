"""计划（Plan）模块业务逻辑。

提供 AI 计划生成、CRUD、日常队列预览及减负功能。
"""

import logging
from datetime import date, timedelta
from uuid import UUID, uuid4, uuid5

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import today as clock_today
from app.models.knowledge_point import KnowledgePoint
from app.models.outline import Outline
from app.models.plan import Plan
from app.models.session import Session
from app.prompts.plan_prompts import PLAN_GENERATION_SYSTEM_PROMPT
from app.schemas.ai_response import PlanGenerationResponse
from app.schemas.outline import OutlineStatus
from app.services.ai_call import resolve_and_call_ai_json
from app.services.depth_context import format_depth_context
from app.services.outline_service import get_kps_for_outline

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# AI 计划生成
# ---------------------------------------------------------------------------


def _build_kp_summary(kps: list[KnowledgePoint], chapters_json: list[dict]) -> str:
    """按章节分组构建知识点摘要文本，供 AI 生成计划时使用。"""
    kp_map = {str(kp.id): kp for kp in kps}
    lines: list[str] = []
    for ch_idx, chapter in enumerate(chapters_json):
        ch_title = chapter.get("title", f"第{ch_idx + 1}章")
        lines.append(f"第{ch_idx + 1}章: {ch_title}")
        for kp_id_str in chapter.get("children", []):
            kp = kp_map.get(kp_id_str)
            if kp:
                lines.append(f"  - [{kp.mastery_tag}] {kp.title}: {kp.description}")
        lines.append("")
    return "\n".join(lines)


async def _call_ai_generate_plan(
    db: AsyncSession,
    user_id: UUID,
    domain: str,
    depth_context: str,
    daily_minutes: int,
    kp_summary: str,
    mastered_count: int,
    partial_count: int,
    unknown_count: int,
) -> PlanGenerationResponse:
    """调用 AI 生成学习计划（功能点：学习计划生成）。"""
    prompt = PLAN_GENERATION_SYSTEM_PROMPT.format(
        domain=domain,
        depth_context=depth_context,
        daily_minutes=daily_minutes,
        kp_summary=kp_summary,
        mastered_count=mastered_count,
        partial_count=partial_count,
        unknown_count=unknown_count,
    )
    return await resolve_and_call_ai_json(
        db=db,
        user_id=user_id,
        function_point="study_plan_generation",
        messages=[{"role": "system", "content": prompt}],
        schema=PlanGenerationResponse,
        temperature=0.5,
    )


async def _generate_plan(
    db: AsyncSession,
    user_id: UUID,
    outline_id: UUID,
    daily_minutes: int,
    *,
    prepared_data: PlanGenerationResponse | None = None,
    plan_id: UUID | None = None,
) -> Plan:
    """基于已锁定大纲生成学习计划。

    流程：
    1. 校验大纲状态
    2. 收集知识点信息并构建摘要
    3. 调用 AI 生成计划配置
    4. 创建 Plan 记录
    5. 为已掌握和部分掌握的知识点创建初始复习排期
    """
    logger.info("开始生成计划: user=%s, outline=%s", user_id, outline_id)

    # 获取大纲
    result = await db.execute(select(Outline).where(Outline.id == outline_id))
    outline = result.scalar_one_or_none()
    if outline is None:
        msg = "目标不存在。"
        raise ValueError(msg)
    if outline.user_id != user_id:
        msg = "无权访问该目标。"
        raise ValueError(msg)
    if outline.status not in (
        OutlineStatus.active,
        OutlineStatus.paused,
    ):
        msg = "只能为进行中/已暂停状态的目标生成计划。"
        raise ValueError(msg)

    # 检查是否已有激活计划
    existing = await db.execute(select(Plan).where(Plan.outline_id == outline_id, Plan.status == "active"))
    if existing.scalar_one_or_none() is not None:
        msg = "该目标已有进行中的计划。"
        raise ValueError(msg)

    # 获取知识点并构建摘要
    kps = await get_kps_for_outline(db, outline_id)
    if not kps:
        msg = "目标没有知识点。"
        raise ValueError(msg)

    kp_summary = _build_kp_summary(kps, outline.chapters_json)
    mastered_count = sum(1 for kp in kps if kp.mastery_tag == "mastered")
    partial_count = sum(1 for kp in kps if kp.mastery_tag == "partial")
    unknown_count = sum(1 for kp in kps if kp.mastery_tag == "unknown")

    # 调用 AI
    plan_data = prepared_data
    if plan_data is None:
        plan_data = await _call_ai_generate_plan(
            db=db,
            user_id=user_id,
            domain=outline.domain,
            depth_context=format_depth_context(outline.depth_type, outline.depth_options_json),
            daily_minutes=daily_minutes,
            kp_summary=kp_summary,
            mastered_count=mastered_count,
            partial_count=partial_count,
            unknown_count=unknown_count,
        )

    # 创建 Plan 记录
    estimated_date = plan_data.estimated_completion_date
    if isinstance(estimated_date, str):
        estimated_date = date.fromisoformat(estimated_date)

    # 校验预计完成日期不能在过去；若需要则重新计算
    today = clock_today()
    if estimated_date is None or estimated_date < today:
        total_kps = len(kps)
        daily = max(plan_data.total_daily_questions, 1)
        days_needed = max((total_kps + daily - 1) // daily, 1)
        estimated_date = today + timedelta(days=days_needed)

    from app.services.generation_jobs import generation_jobs

    await generation_jobs.lock(db, user_id)
    plan = Plan(
        id=plan_id or uuid4(),
        outline_id=outline_id,
        user_id=user_id,
        daily_minutes=daily_minutes,
        total_questions=plan_data.total_daily_questions,
        question_strategy=plan_data.question_strategy.model_dump(),
        estimated_completion_date=estimated_date,
        status="active",
    )
    db.add(plan)

    # 排期由真实学习事件建立, 不再由初始标签预填档位。

    await db.flush()
    await db.refresh(plan)
    logger.info(
        "计划生成完成: plan_id=%s, daily_questions=%d, est_date=%s", plan.id, plan.total_questions, estimated_date
    )
    return plan


# ---------------------------------------------------------------------------
# CRUD
# ---------------------------------------------------------------------------


async def get_plan(db: AsyncSession, plan_id: UUID) -> Plan | None:
    """按 ID 获取计划。"""
    result = await db.execute(select(Plan).where(Plan.id == plan_id))
    return result.scalar_one_or_none()


async def get_plan_for_outline(db: AsyncSession, outline_id: UUID) -> Plan | None:
    """获取大纲的激活计划。"""
    result = await db.execute(select(Plan).where(Plan.outline_id == outline_id, Plan.status == "active"))
    return result.scalar_one_or_none()


async def list_plans(db: AsyncSession, user_id: UUID) -> list[Plan]:
    """列出用户的所有计划（按创建时间倒序）。"""
    result = await db.execute(select(Plan).where(Plan.user_id == user_id).order_by(Plan.created_at.desc()))
    return list(result.scalars().all())


async def update_plan(db: AsyncSession, plan: Plan, updates: dict) -> Plan:
    """更新计划配置。"""
    if updates.get("daily_minutes") is not None and plan.daily_minutes != updates["daily_minutes"]:
        plan.daily_minutes = updates["daily_minutes"]
        # 首次安排尚未生成时也应使用新时长；已经冻结的今日安排和题量不重算。
        if plan.daily_target_date is None and not plan.daily_schedule:
            plan.initial_question_count = None
    if "total_questions" in updates and updates["total_questions"] is not None:
        plan.total_questions = updates["total_questions"]
    if "status" in updates and updates["status"] is not None:
        plan.status = updates["status"]
    if "auto_adjust_enabled" in updates and updates["auto_adjust_enabled"] is not None:
        plan.auto_adjust_enabled = updates["auto_adjust_enabled"]
    await db.flush()
    await db.refresh(plan)
    logger.info("计划更新: plan_id=%s, updates=%s", plan.id, updates)
    return plan


# ---------------------------------------------------------------------------
# 复习间隔设置
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 计划执行：日常队列、额外练习、减负
# ---------------------------------------------------------------------------


async def get_daily_queue(db: AsyncSession, plan_id: UUID, user_id: UUID) -> dict:
    """获取已保存的今日安排及剩余进度; 首次访问时生成。"""
    from app.services.daily_schedule import ensure_daily_schedule, remaining_schedule

    plan = await get_plan(db, plan_id)
    if plan is None:
        raise ValueError("计划不存在。")
    if plan.user_id != user_id:
        raise ValueError("无权访问该计划。")
    if plan.status != "active":
        raise ValueError("计划未激活。")

    schedule = await ensure_daily_schedule(db, plan)
    kp_queue = await remaining_schedule(db, plan)

    # 今日剩余时间预算（分钟）— 首页「剩余约 X 分钟」tile 的数据源。
    # 预算耗尽但有保底债时队列非空，remaining 记为 0（债不以时间计）。
    from app.services import kp_scheduler

    remaining_budget = await kp_scheduler.remaining_budget_seconds(db, plan)
    remaining_minutes = round(remaining_budget / 60)

    # enrich with KP details
    if not kp_queue:
        return {"queue": [], "total": 0, "remaining_minutes": remaining_minutes, "estimated_minutes": 0}

    kp_ids = [UUID(kid) for kid in kp_queue]
    result = await db.execute(select(KnowledgePoint).where(KnowledgePoint.id.in_(kp_ids)))
    kps_by_id = {str(kp.id): kp for kp in result.scalars().all()}

    new_kp_ids = set(schedule["new_kp_ids"])

    items = [
        {
            "kp_id": kid_str,
            "title": kps_by_id[kid_str].title,
            "mastery_tag": kps_by_id[kid_str].mastery_tag,
            "chapter_index": kps_by_id[kid_str].chapter_index,
            "is_new": kid_str in new_kp_ids,
        }
        for kid_str in kp_queue
        if kid_str in kps_by_id
    ]
    return {
        "queue": items,
        "total": len(items),
        "remaining_minutes": remaining_minutes,
        "estimated_minutes": kp_scheduler.estimate_round_minutes(len(items), plan),
    }


async def reduce_daily_queue(db: AsyncSession, plan_id: UUID, user_id: UUID, reduce_by: int = 3) -> dict:
    """减少当前进行中会话的尾部题目数量。

    从队列尾部裁剪 min(reduce_by, 剩余未答数) 个槽位 (纯尾裁, 不区分新旧题;
    柔性段的新题/补位天然排在尾部, 头部保底段不会被裁掉)。
    """
    plan = await get_plan(db, plan_id)
    if plan is None:
        msg = "计划不存在。"
        raise ValueError(msg)
    if plan.user_id != user_id:
        msg = "无权访问该计划。"
        raise ValueError(msg)

    from app.services.daily_schedule import ensure_daily_schedule

    schedule = await ensure_daily_schedule(db, plan)

    result = await db.execute(
        select(Session).where(
            Session.plan_id == plan_id,
            Session.user_id == user_id,
            Session.status == "in_progress",
        )
    )
    session = result.scalar_one_or_none()
    if session is None:
        msg = "没有进行中的会话可以减负。"
        raise ValueError(msg)

    queue = session.kp_queue or []
    cut_count = min(reduce_by, max(len(queue) - session.current_index, 0))
    if session.question_slots is not None:
        from app.services.session_navigation import unanswered_indices

        unanswered = set(await unanswered_indices(db, session))
        cut_count = 0
        for index in range(len(queue) - 1, -1, -1):
            if index not in unanswered or cut_count >= reduce_by:
                break
            cut_count += 1
    cut_kp_ids = queue[-cut_count:] if cut_count > 0 else []
    new_queue = queue[: len(queue) - cut_count]

    session.kp_queue = new_queue
    if session.question_slots is not None:
        session.question_slots = {i: qid for i, qid in session.question_slots.items() if int(i) < len(new_queue)}
        if session.current_index >= len(new_queue):
            remaining = [i for i in unanswered if i < len(new_queue)]
            session.current_index = min(remaining) if remaining else len(new_queue)
            next_id = session.question_slots.get(str(session.current_index))
            session.current_question_id = UUID(next_id) if next_id else None
            session.question_delivered_at = None
    if cut_count:
        plan.daily_schedule = {**schedule, "queue": schedule["queue"][:-cut_count]}
    await db.flush()
    if session.question_slots is not None and session.current_index >= len(new_queue):
        from app.services.session_service import complete_session

        await complete_session(db, session)

    logger.info(
        "会话减负: session=%s, 原长度=%d, 新长度=%d, 裁剪=%d", session.id, len(queue), len(new_queue), cut_count
    )
    return {
        "original_total": len(queue),
        "new_total": len(new_queue),
        "cut_count": cut_count,
        "cut_kp_ids": [UUID(kid) for kid in cut_kp_ids],
    }


async def auto_adjust_ratio(db: AsyncSession, plan_id: UUID, user_id: UUID) -> Plan:
    """基于掌握度分布自动调整新题/复习题比例。

    - 掌握度 >= 75%：增加新题比例（最多 90%）
    - 掌握度 < 60%：增加复习比例（最多 90%）

    周一的每小时后台循环会重复调用本函数，因此按本地日期限制每天最多调整一次。
    """
    plan = await get_plan(db, plan_id)
    if plan is None:
        msg = "计划不存在。"
        raise ValueError(msg)
    if not plan.auto_adjust_enabled:
        return plan

    adjust_today = clock_today()
    if plan.last_auto_adjust_date == adjust_today:
        logger.info("计划 %s 今日已自动调整过比例, 跳过 (每日至多一次)", plan_id)
        return plan

    kps = await get_kps_for_outline(db, plan.outline_id)
    total = len(kps)
    if total == 0:
        return plan

    mastered = sum(1 for kp in kps if kp.mastery_tag == "mastered")
    mastered_ratio = mastered / total

    ratio = plan.new_review_ratio or {"new": 0.6, "review": 0.4}
    new_r = ratio.get("new", 0.6)
    review_r = ratio.get("review", 0.4)

    if mastered_ratio >= 0.75:
        new_r = min(new_r + 0.1, 0.9)
        review_r = 1.0 - new_r
        logger.info(
            "计划 %s 自动调整: 掌握度高(%.0f%%), 新题比例升至 %.0f%%", plan_id, mastered_ratio * 100, new_r * 100
        )
    elif mastered_ratio < 0.60:
        review_r = min(review_r + 0.1, 0.9)
        new_r = 1.0 - review_r
        logger.info(
            "计划 %s 自动调整: 掌握度低(%.0f%%), 复习比例升至 %.0f%%", plan_id, mastered_ratio * 100, review_r * 100
        )

    plan.new_review_ratio = {"new": round(new_r, 2), "review": round(review_r, 2)}
    plan.last_auto_adjust_date = adjust_today
    await db.flush()
    await db.refresh(plan)
    return plan


async def generate_plan(
    db: AsyncSession,
    user_id: UUID,
    outline_id: UUID,
    daily_minutes: int,
    *,
    prepared_data: PlanGenerationResponse | None = None,
    request_id: UUID | None = None,
) -> Plan:
    from fastapi import HTTPException

    from app.services.generation_jobs import generation_jobs

    if prepared_data is not None:
        return await _generate_plan(db, user_id, outline_id, daily_minutes, prepared_data=prepared_data)
    if request_id is None:
        raise HTTPException(422, "缺少请求标识")
    outline = await db.get(Outline, outline_id)
    if outline is None or outline.user_id != user_id:
        raise ValueError("学习目标不存在")
    identity = uuid5(user_id, f"plan:{request_id}")
    context = {"outline_id": str(outline_id), "daily_minutes": daily_minutes, "plan_id": str(identity)}
    key = f"plan-create:{request_id}"
    if await generation_jobs.completed(db, user_id, key, context):
        plan = await db.get(Plan, identity)
        if plan is None:
            raise HTTPException(409, "学习计划已删除")
        return plan
    async with generation_jobs.run(db, user_id, "study_plan", key, context=context):
        await generation_jobs.lock_action(db, "plan-create", outline_id)
        return await _generate_plan(db, user_id, outline_id, daily_minutes, plan_id=identity)
