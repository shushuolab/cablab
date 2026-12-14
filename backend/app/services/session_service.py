"""会话（Session）模块业务逻辑。

学习会话的创建、生命周期管理及统计摘要。
核心算法：5 级优先级队列构建 + 新旧题交错排列。
"""

import logging
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import now as clock_now
from app.models.knowledge_point import KnowledgePoint
from app.models.outline import Outline
from app.models.plan import Plan
from app.models.response import Response
from app.models.session import Session

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# 队列构建：时间预算驱动 + 边际记忆收益评分（分带见 services/kp_scheduler.py）
# ---------------------------------------------------------------------------


async def _build_kp_queue(
    db: AsyncSession,
    plan: Plan,
    carry_over_kps: list[str] | None = None,
) -> tuple[list[str], int]:
    """按历史表现分配当天题目槽位; 由 daily_schedule 保存结果。"""
    from app.services import kp_scheduler

    bands = await kp_scheduler.rank_daily_candidates(db, plan, carry_over_kps=carry_over_kps)
    remaining = await kp_scheduler.remaining_today(db, plan)
    quotas = await kp_scheduler.historical_question_quotas(db, plan, bands)
    return kp_scheduler.allocate_daily_questions(bands, quotas, remaining, plan.new_review_ratio)


async def _is_daily_target_met(db: AsyncSession, user_id: UUID, plan: Plan) -> bool:
    """当日目标题数完成即达标; 积压不强迫用户额外做题。"""

    from app.services.daily_schedule import remaining_schedule

    return not await remaining_schedule(db, plan)


def _compute_overview(kp_queue: list[str], kps_with_rs: set[UUID], all_kp_ids: set[UUID], pace: float) -> dict:
    """计算会话概览：新题数、复习题数、预计时长。

    预计时长与首页「预计」tile 同源 (kp_scheduler.estimate_minutes_from_pace,
    保底 1 分钟); 旧的"新题 2 分钟/复习 1 分钟、保底 5"常数口径已随
    实测配速上线而移除。
    """
    from app.services.kp_scheduler import estimate_minutes_from_pace

    new_count = 0
    review_count = 0
    for kp_id_str in kp_queue:
        try:
            kp_id = UUID(kp_id_str)
        except ValueError:
            continue
        if kp_id in kps_with_rs:
            review_count += 1
        else:
            new_count += 1
    return {
        "new_count": new_count,
        "review_count": review_count,
        "estimated_minutes": estimate_minutes_from_pace(len(kp_queue), pace),
    }


async def create_session(
    db: AsyncSession,
    user_id: UUID,
    plan_id: UUID,
    session_type: str = "normal",
) -> Session:
    """创建学习会话，含优先级队列。

    若该计划已有进行中的会话，则直接复用。
    """
    from app.services.generation_jobs import generation_jobs

    await generation_jobs.lock(db, user_id)
    # 统一顺序：生成任务锁 -> 目标 -> 计划。
    outline_id = (
        await db.execute(select(Plan.outline_id).where(Plan.id == plan_id, Plan.user_id == user_id))
    ).scalar_one_or_none()
    if outline_id:
        await db.execute(select(Outline.id).where(Outline.id == outline_id).with_for_update(key_share=True))
    result = await db.execute(
        select(Plan).where(Plan.id == plan_id).with_for_update().execution_options(populate_existing=True)
    )
    plan = result.scalar_one_or_none()
    if plan is None:
        msg = "计划不存在。"
        raise ValueError(msg)
    if plan.user_id != user_id:
        msg = "无权访问该计划。"
        raise ValueError(msg)
    if plan.status != "active":
        msg = "计划未激活。"
        raise ValueError(msg)

    # 检查目标是否暂停
    outline_result = await db.execute(select(Outline).where(Outline.id == plan.outline_id))
    outline = outline_result.scalar_one_or_none()
    if outline and outline.status == "paused":
        msg = "无法创建学习会话：学习目标已暂停。"
        raise ValueError(msg)

    from app.services.daily_schedule import ensure_daily_schedule, remaining_schedule

    await ensure_daily_schedule(db, plan)

    # 检查是否已有进行中会话
    existing = await db.execute(
        select(Session).where(
            Session.plan_id == plan_id,
            Session.user_id == user_id,
            Session.status == "in_progress",
        )
    )
    existing_session = existing.scalars().first()
    carry_over_kps: list[str] = []
    if existing_session is not None:
        from app.core.clock import today_start_utc

        if existing_session.started_at < today_start_utc():
            # 昨日遗留会话：提取剩余知识点并入今日队列
            from app.services.session_navigation import unanswered_indices

            indices = (
                list(range(existing_session.current_index, len(existing_session.kp_queue)))
                if existing_session.question_slots is None
                else await unanswered_indices(db, existing_session)
            )
            unfinished = [existing_session.kp_queue[i] for i in indices]
            carry_over_kps = [str(k) for k in unfinished]
            from app.services.question_delivery import release_unseen

            await release_unseen(db, user_id, existing_session.id)
            existing_session.status = "completed"
            existing_session.ended_at = clock_now()
            logger.info(
                "归档昨日会话: session_id=%s, 剩余KP=%d, plan=%s",
                existing_session.id,
                len(carry_over_kps),
                plan_id,
            )
        else:
            # 今日会话直接复用
            logger.info("复用已有会话: session_id=%s, plan=%s", existing_session.id, plan_id)
            return existing_session

    # 校验今日是否已达学习目标
    if await _is_daily_target_met(db, user_id, plan):
        msg = "今日学习目标已完成，请休息或明天再来。"
        raise ValueError(msg)

    from app.services.material_grounding import MaterialUnavailableError, available_queue

    scheduled = await remaining_schedule(db, plan)
    kp_queue = await available_queue(db, user_id, scheduled)
    fixed = scheduled[: plan.daily_schedule.get("flexible_from", 0)]
    flexible_from = len(await available_queue(db, user_id, fixed))
    if scheduled and not kp_queue:
        raise MaterialUnavailableError()
    if not kp_queue:
        msg = "今日暂无可学习的知识点，请休息或明天再来。"
        raise ValueError(msg)

    session = Session(
        id=uuid4(),
        plan_id=plan_id,
        user_id=user_id,
        status="in_progress",
        type=session_type,
        kp_queue=kp_queue,
        current_index=0,
        completed_count=0,
        budget_flexible_from=flexible_from,
    )
    session.started_at = clock_now()
    db.add(session)
    await db.flush()
    await db.refresh(session)

    # 并发保护：若同一计划已存在其他 in_progress 会话，保留最早的，删除当前
    result = await db.execute(
        select(Session).where(
            Session.plan_id == plan_id,
            Session.user_id == user_id,
            Session.status == "in_progress",
        )
    )
    sessions = result.scalars().all()
    if len(sessions) > 1:
        sessions_sorted = sorted(sessions, key=lambda s: (s.created_at, s.id))
        to_keep = sessions_sorted[0]
        if session.id != to_keep.id:
            await db.delete(session)
            await db.flush()
            logger.info(
                "并发创建检测到重复会话，保留最早: %s, 删除: %s",
                to_keep.id,
                session.id,
            )
            return to_keep

    logger.info("会话创建: session_id=%s, plan=%s, queue_len=%d", session.id, plan_id, len(kp_queue))
    return session


async def create_review_session(
    db: AsyncSession,
    user_id: UUID,
    kp_id: UUID | None = None,
    outline_id: UUID | None = None,
) -> Session:
    """创建(或续接)清欠复习会话。

    业务契约(见实施计划「业务流程线」):
    - 队列在创建时**冻结**:仅取 fading(逾期)池前 review_session_size 个;
    - 已有 in_progress 的 review 会话时直接返回(中断可续,队列不变);
    - kp_id 非空 = 针对练习:队列=[该 KP],不要求其在债中;
    - outline_id 非空 = 目标内到期/待验证队列,只续接队列完全属于此目标的会话;
    - 不占每日目标、不碰计划配比;判分和掌握度走既有链路。
    """
    from app.core.config import get_settings
    from app.services.review_pool import ReviewPoolEmptyError, compute_review_pool, fading_queue

    if outline_id is None:
        await db.execute(
            select(Outline.id).where(Outline.user_id == user_id).order_by(Outline.id).with_for_update(key_share=True)
        )
    if kp_id is not None and outline_id is not None:
        raise ValueError("请选择一个知识点或一个目标。")
    if outline_id is not None:
        from app.services.mastery_goals import find_goal_review, goal_review_queue

        outline = (
            await db.execute(
                select(Outline)
                .where(Outline.id == outline_id, Outline.user_id == user_id, Outline.status == "active")
                .with_for_update()
            )
        ).scalar_one_or_none()
        if outline is None:
            raise ValueError("目标不存在或已暂停，请返回首页查看。")
        existing = await find_goal_review(db, user_id, outline_id)
        if existing is not None:
            return existing
        items = goal_review_queue(
            await compute_review_pool(db, user_id), outline_id, get_settings().review_session_size
        )
        if not items:
            raise ReviewPoolEmptyError("这个目标暂时没有需要复习的知识点。")
        queue = [str(it.kp_id) for it in items]
    elif kp_id is None:
        existing = (
            (
                await db.execute(
                    select(Session)
                    .where(
                        Session.user_id == user_id,
                        Session.type == "review",
                        Session.status == "in_progress",
                    )
                    .order_by(Session.started_at.desc())
                    .limit(1)
                )
            )
            .scalars()
            .first()
        )
        if existing is not None:
            return existing

        items = fading_queue(await compute_review_pool(db, user_id), get_settings().review_session_size)
        if not items:
            raise ReviewPoolEmptyError("当前没有超期需要复习的知识点。")
        queue = [str(it.kp_id) for it in items]
    else:
        owned = (
            await db.execute(
                select(KnowledgePoint.id)
                .join(Outline, Outline.id == KnowledgePoint.outline_id)
                .where(KnowledgePoint.id == kp_id, Outline.user_id == user_id, KnowledgePoint.removed_at.is_(None))
            )
        ).scalar_one_or_none()
        if owned is None:
            msg = "知识点不存在。"
            raise ValueError(msg)
        queue = [str(kp_id)]

    from app.services.material_grounding import MaterialUnavailableError, available_queue

    queue = await available_queue(db, user_id, queue)
    if not queue:
        raise MaterialUnavailableError()
    session = Session(
        id=uuid4(),
        plan_id=None,
        user_id=user_id,
        status="in_progress",
        type="review",
        kp_queue=queue,
        current_index=0,
        completed_count=0,
    )
    session.started_at = clock_now()
    db.add(session)
    await db.flush()
    await db.refresh(session)
    logger.info("清欠会话创建: session_id=%s, queue_len=%d, single_kp=%s", session.id, len(queue), kp_id)
    return session


def compute_session_overview(
    session: Session, rs_by_kp: dict, pace: float, remaining_indices: list[int] | None = None
) -> dict:
    """公开包装：基于会话和复习排期查找计算概览。

    仅计算未答知识点概览, 包含游标之前跳过的题。
    pace (秒/题, 来自计划配速 EWMA) 必传 — 预计时长与首页「预计」同源。
    """
    kps_with_rs = set(rs_by_kp.keys())
    queue = session.kp_queue or []
    remaining_queue = (
        [queue[i] for i in remaining_indices] if remaining_indices is not None else queue[session.current_index :]
    )
    return _compute_overview(remaining_queue, kps_with_rs, set(), pace)


# ---------------------------------------------------------------------------
# 会话生命周期
# ---------------------------------------------------------------------------


async def get_session(db: AsyncSession, session_id: UUID) -> Session | None:
    """按 ID 获取会话。"""
    result = await db.execute(select(Session).where(Session.id == session_id))
    return result.scalar_one_or_none()


async def complete_session(db: AsyncSession, session: Session) -> Session:
    """手动完成会话。"""
    from app.services.question_delivery import release_unseen

    await release_unseen(db, session.user_id, session.id)
    session = (
        await db.execute(
            select(Session).where(Session.id == session.id).with_for_update().execution_options(populate_existing=True)
        )
    ).scalar_one()
    if session.status != "in_progress":
        msg = "会话无法完成。"
        raise ValueError(msg)
    session.status = "completed"
    session.ended_at = clock_now()
    await db.flush()
    await db.refresh(session)
    logger.info("会话完成: session_id=%s", session.id)

    # 会话结束: 标记本会话涉及的知识点快照待合并 (答题沉淀)
    from app.services.kp_snapshot import mark_snapshot_dirty_for_session

    await mark_snapshot_dirty_for_session(db, session)

    return session


# ---------------------------------------------------------------------------
# 会话摘要
# ---------------------------------------------------------------------------


async def get_session_summary(db: AsyncSession, session: Session) -> dict:
    """计算会话统计摘要。

    返回：总答题数、正确数、正确率、平均掌握度、已掌握知识点、薄弱知识点。
    """
    from app.models.question import Question

    # 获取会话所有答题记录
    result = await db.execute(select(Response).where(Response.session_id == session.id))
    responses = list(result.scalars().all())

    total = len(responses)
    if total == 0:
        return {
            "total_answered": 0,
            "correct_count": 0,
            "correct_rate": 0.0,
            "avg_mastery_score": None,
            "mastered_kps": [],
            "weak_kps": [],
        }

    correct_count = sum(1 for r in responses if r.final_verdict == "ai_correct")
    latest = {}
    for r in sorted(responses, key=lambda r: r.answered_at):
        q = await db.get(Question, r.question_id)
        if q:
            latest[q.kp_id] = (r.learning_result or {}).get("stage")
    kps = list((await db.execute(select(KnowledgePoint).where(KnowledgePoint.id.in_(latest)))).scalars())
    mastered_kps = [kp.title for kp in kps if latest[kp.id] == "stable"]
    weak_kps = [kp.title for kp in kps if latest[kp.id] == "relearning"]
    avg_mastery = None

    logger.info("会话摘要: session=%s, 答题%d, 正确%d, 掌握%.1f", session.id, total, correct_count, avg_mastery or 0)
    return {
        "total_answered": total,
        "correct_count": correct_count,
        "correct_rate": round(correct_count / total * 100, 1),
        "avg_mastery_score": round(avg_mastery, 1) if avg_mastery else None,
        "mastered_kps": mastered_kps,
        "weak_kps": weak_kps,
    }


# ---------------------------------------------------------------------------
# 题目预生成（后台任务）
# ---------------------------------------------------------------------------


async def review_strength_for(db: AsyncSession, user_id: UUID, kp_id: UUID, session_type: str) -> float | None:
    """清欠会话出题校准:该 KP 当前记忆强度;非 review 会话返回 None。"""
    if session_type != "review":
        return None
    from app.models.learning import KpMemoryState
    from app.services.learning import state_dict
    from app.services.learning_engine import ALGORITHM_VERSION, retrievability

    row = (
        await db.execute(
            select(KpMemoryState).where(
                KpMemoryState.user_id == user_id,
                KpMemoryState.kp_id == kp_id,
            )
        )
    ).scalar_one_or_none()
    value = retrievability(state_dict(row), clock_now()) if row and row.algorithm_version == ALGORITHM_VERSION else None
    return value * 100 if value is not None else None


async def _run_pre_generation(session_id: UUID, kp_id: UUID, plan_id: UUID | None, generation_index: int) -> None:
    """后台任务：为指定知识点生成题目并更新 session 预生成状态。

    使用独立的 DB session，因为请求级 session 在 HTTP 响应后会被关闭。
    plan_id 为 None 表示清欠会话(跨目标、无计划)。
    """
    from sqlalchemy import update

    from app.core.database import async_session_factory
    from app.services.agent_activity import make_activity_key
    from app.services.generation_jobs import generation_jobs
    from app.services.question_delivery import QuestionGenerationBusyError, generate_question

    async with async_session_factory() as db:
        generation_started_at = None
        try:
            session_result = await db.execute(select(Session).where(Session.id == session_id))
            session = session_result.scalar_one_or_none()
            if session is None:
                logger.warning("后台预生成: session %s 不存在", session_id)
                return

            # 再次校验目标是否仍一致，避免竞态重复执行
            if (
                session.pre_generation_status != "pending"
                or session.pre_generation_target_kp_id != kp_id
                or session.pre_generation_target_index != generation_index
            ):
                logger.info("后台预生成: session %s 状态已变更，跳过", session_id)
                return

            generation_started_at = session.pre_generation_started_at
            plan = None
            if plan_id is not None:
                plan_result = await db.execute(select(Plan).where(Plan.id == plan_id))
                plan = plan_result.scalar_one_or_none()
                if plan is None:
                    logger.warning("后台预生成: plan %s 不存在", plan_id)
                    session.pre_generation_status = "failed"
                    await db.commit()
                    return

            # 登记 Agent 活动供前端加载界面轮询 (出题每 session 串行一题, 无并发覆盖)
            question = await generate_question(
                db,
                kp_id,
                session.user_id,
                plan.question_strategy if plan is not None else None,
                activity_key=make_activity_key("question", session_id),
                session_id=session.id,
                generation_index=generation_index,
                prefetch=True,
                review_strength=await review_strength_for(db, session.user_id, kp_id, session.type),
            )
            # 旧任务不能覆盖跳题后新启动的预生成槽位。
            await generation_jobs.lock(db, session.user_id)
            stored = await db.execute(
                update(Session)
                .where(
                    Session.id == session_id,
                    Session.status == "in_progress",
                    Session.pre_generation_target_index == generation_index,
                    Session.pre_generation_status == "pending",
                    Session.pre_generation_target_kp_id == kp_id,
                    Session.pre_generation_started_at == generation_started_at,
                )
                .values(pre_generated_question_id=question.id, pre_generation_status="completed")
            )
            if not stored.rowcount and question.generation_operation_id:
                await generation_jobs.release(db, session.user_id, question.generation_operation_id)
                question.superseded = True
            await db.commit()
            logger.info("后台预生成完成: session=%s, question=%s, kp=%s", session_id, question.id, kp_id)
        except QuestionGenerationBusyError:
            return
        except Exception:
            logger.exception("后台预生成失败: session=%s, kp=%s", session_id, kp_id)
            try:
                session_result = await db.execute(select(Session).where(Session.id == session_id))
                session = session_result.scalar_one_or_none()
                if session is not None:
                    await db.execute(
                        update(Session)
                        .where(
                            Session.id == session_id,
                            Session.pre_generation_status == "pending",
                            Session.pre_generation_target_kp_id == kp_id,
                            Session.pre_generation_started_at == generation_started_at,
                        )
                        .values(pre_generation_status="failed")
                    )
                    await db.commit()
            except Exception:
                logger.exception("后台预生成失败后的状态更新也失败: session=%s", session_id)


async def ensure_next_question_pre_generated(
    db: AsyncSession,
    session: Session,
    plan: Plan | None,
    background_tasks,
) -> None:
    """确保 session 的下一题正在后台预生成中。

    如果下一题已经在 pending/completed 且目标正确，则不重复启动。
    如果是最后一题，则不启动。
    """
    queue = session.kp_queue or []
    next_index = session.current_index + 1
    if next_index >= len(queue):
        return
    if (session.question_slots or {}).get(str(next_index)):
        return

    try:
        next_kp_id = UUID(str(queue[next_index]))
    except (ValueError, TypeError):
        logger.warning("预生成: 队列中的 kp_id 格式无效: %s", queue[next_index])
        return

    from app.services.question_delivery import generation_running

    if session.pre_generation_target_index == next_index:
        if session.pre_generation_status == "completed":
            return
        if session.pre_generation_status == "pending" and await generation_running(session.id):
            return
    session.pre_generation_status = "pending"
    session.pre_generation_target_index = next_index
    session.pre_generation_target_kp_id = next_kp_id
    session.pre_generated_question_id = None
    session.pre_generation_started_at = clock_now()
    await db.commit()

    background_tasks.add_task(
        _run_pre_generation,
        session_id=session.id,
        kp_id=next_kp_id,
        plan_id=plan.id if plan is not None else None,
        generation_index=next_index,
    )
    logger.info("启动后台预生成: session=%s, next_kp=%s", session.id, next_kp_id)
