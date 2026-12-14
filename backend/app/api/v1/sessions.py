"""会话（Session）模块 API 路由。

提供学习会话的创建、生命周期管理、下一题获取及会话摘要接口。
"""

import logging
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.core.clock import now as clock_now
from app.core.clock import today as clock_today
from app.core.database import get_db
from app.models.knowledge_point import KnowledgePoint
from app.models.plan import Plan
from app.models.question import Question
from app.models.response import Response
from app.models.review_schedule import ReviewSchedule
from app.models.session import Session
from app.models.user import User
from app.schemas.agent_activity import AgentActivityResponse
from app.schemas.session import (
    NextQuestionResponse,
    PollNextQuestionResponse,
    QuestionRegenerationRequest,
    ReviewSessionCreateRequest,
    SessionCardsResponse,
    SessionCreateRequest,
    SessionDetailSummary,
    SessionOverview,
    SessionResponse,
    SessionSummaryResponse,
    SummaryGenerateResponse,
    SummaryPollResponse,
)
from app.services import (
    question_delivery,
    question_generator,
    session_service,
    summary_service,
)
from app.services.agent_activity import get_activity, make_activity_key
from app.services.generation_jobs import generation_jobs
from app.services.review_pool import ReviewPoolEmptyError, compute_review_pool
from app.services.session_navigation import kp_domain_and_mode as _kp_domain_and_mode
from app.services.session_navigation import question_target_title
from app.services.session_navigation import show_card_first as _show_card_first

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/sessions", tags=["sessions"])


class QuestionObservation(BaseModel):
    question_id: UUID
    assisted: bool = False


@router.post("/{session_id}/question-observation")
async def observe_question(
    session_id: UUID,
    body: QuestionObservation,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    from app.models.learning import QuestionAttempt
    from app.services.learning import record_exposure

    session = await _get_owned_session(session_id, user, db)
    session = (
        await db.execute(
            select(Session).where(Session.id == session.id).with_for_update().execution_options(populate_existing=True)
        )
    ).scalar_one()
    if session.status != "in_progress" or session.current_question_id != body.question_id:
        raise HTTPException(status_code=409, detail="当前题目已变化, 请重新打开。")
    attempt = (
        await db.execute(
            select(QuestionAttempt).where(
                QuestionAttempt.session_id == session.id,
                QuestionAttempt.question_id == body.question_id,
            )
        )
    ).scalar_one_or_none()
    if attempt is None:
        raise HTTPException(status_code=409, detail="题目尚未交付。")
    attempt.assistance_observed = True
    if body.assisted and not attempt.assisted:
        attempt.assisted = True
        await record_exposure(db, user.id, attempt.kp_id, f"attempt:{attempt.id}:card")
    await db.commit()
    return {"assisted": attempt.assisted}


def _verify_owner(session_user_id: UUID, user: User) -> None:
    """校验会话归属权，不匹配则抛出 403。"""
    if session_user_id != user.id:
        raise HTTPException(status_code=403, detail="无权访问该会话。")


async def _get_owned_session(session_id: UUID, user: User, db: AsyncSession) -> Session:
    """获取用户拥有的会话。"""
    session = await session_service.get_session(db, session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="会话不存在。")
    _verify_owner(session.user_id, user)
    return session


def _build_session_response(session: Session, db: AsyncSession | None = None) -> SessionResponse:
    """将会话 ORM 对象转换为响应模型，包含派生字段。"""
    queue = session.kp_queue or []
    return SessionResponse(
        id=session.id,
        plan_id=session.plan_id,
        user_id=session.user_id,
        started_at=session.started_at,
        ended_at=session.ended_at,
        completed_count=session.completed_count,
        status=session.status,
        type=session.type,
        total_questions=len(queue),
        current_index=session.current_index,
        summary_status=session.summary_status,
        created_at=session.created_at,
        updated_at=session.updated_at,
    )


@router.post("", response_model=SessionResponse)
async def create_session(
    body: SessionCreateRequest,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> SessionResponse:
    """创建新的学习会话（日常学习类型）。

    若该计划已有进行中的会话，则直接返回已有会话。
    """
    try:
        session = await session_service.create_session(db, user.id, body.plan_id, body.type)
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e

    resp = _build_session_response(session)

    # 计算概览：需要 outline_id 以确定复习排期范围; pace 用计划实测配速
    plan_result = await db.execute(select(Plan).where(Plan.id == session.plan_id))
    plan = plan_result.scalars().first()
    if plan is not None:
        rs_result = await db.execute(select(ReviewSchedule.kp_id).where(ReviewSchedule.outline_id == plan.outline_id))
        rs_kp_ids = {row[0] for row in rs_result.all()}
        if plan.daily_schedule and plan.daily_schedule.get("date") == clock_today().isoformat():
            new_ids = set(plan.daily_schedule["new_kp_ids"])
            rs_kp_ids = {UUID(kid) for kid in session.kp_queue if kid not in new_ids}
    else:
        rs_kp_ids = set()
    from app.core.config import get_settings
    from app.services.kp_scheduler import daily_pace_seconds
    from app.services.session_navigation import unanswered_indices

    overview = session_service.compute_session_overview(
        session,
        {kp_id: True for kp_id in rs_kp_ids},
        remaining_indices=await unanswered_indices(db, session),
        pace=daily_pace_seconds(plan) if plan is not None else get_settings().pace_default_seconds,
    )
    await db.refresh(session)
    resp.overview = SessionOverview(**overview)
    return resp


async def _load_plan_or_none(db: AsyncSession, session: Session) -> Plan | None:
    """清欠会话 plan_id 为 NULL; 日常会话必有计划。"""
    if session.plan_id is None:
        return None
    return (await db.execute(select(Plan).where(Plan.id == session.plan_id))).scalars().first()


async def _mark_delivered(db: AsyncSession, session: Session) -> None:
    """记录题目交付时刻 — engagement（交付->提交）计时起点。

    在题目真正返回给前端的每个路径调用；pending 轮询（题目未交付）不调用。
    重复获取同一题（页面重载/换一题回退）会重置计时，符合"重新读题"的语义。

    ⚠️ 必须 **commit**（而非 flush）：本函数在 `ensure_next_question_pre_generated`
    之后调用，预生成后台任务会在响应返回后 `UPDATE sessions`。若这里只 flush，
    sessions 行锁会一直持有到请求结束（get_db 提交在后台任务之后），与后台任务
    争锁形成死锁。commit 立即释放行锁（与 ensure_next 内部的 commit 同一模式）。
    """
    await generation_jobs.lock(db, session.user_id)
    question = await db.get(Question, session.current_question_id, populate_existing=True)
    if question is None or question.superseded:
        raise HTTPException(409, "题目已更新，请重新打开")
    if question.generation_operation_id:
        await generation_jobs.finalize(db, session.user_id, question.generation_operation_id)
    from app.services.session_navigation import ensure_slots

    slots = await ensure_slots(db, session)
    session.question_slots = {**slots, str(session.current_index): str(session.current_question_id)}
    session.question_delivered_at = clock_now()
    from app.services.learning import deliver_attempt

    await deliver_attempt(db, session)
    await db.commit()


class CardNavigationRequest(BaseModel):
    index: int = Field(ge=0)


@router.get("/{session_id}/cards", response_model=SessionCardsResponse)
async def get_session_cards(
    session_id: UUID,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    from app.services.session_navigation import build_cards

    session = await _get_owned_session(session_id, user, db)
    cards = await build_cards(db, session)
    await db.refresh(session)
    return {"session": _build_session_response(session), "cards": cards}


@router.post("/{session_id}/navigate", response_model=SessionResponse)
async def navigate_session_card(
    session_id: UUID,
    body: CardNavigationRequest,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    from app.services.session_navigation import activate_card

    await generation_jobs.lock(db, user.id)
    session = await _get_owned_session(session_id, user, db)
    session = (
        await db.execute(
            select(Session).where(Session.id == session.id).with_for_update().execution_options(populate_existing=True)
        )
    ).scalar_one()
    try:
        await activate_card(db, session, body.index)
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    if session.current_question_id is not None:
        await _mark_delivered(db, session)
    else:
        await db.commit()
    await db.refresh(session)
    return _build_session_response(session)


@router.post("/review", response_model=SessionResponse)
async def create_review_session(
    body: ReviewSessionCreateRequest,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> SessionResponse:
    """创建(或续接)清欠复习会话。

    队列在创建时冻结(逾期池前 review_session_size 个); 已有进行中的清欠会话
    时直接返回该会话(中断可续)。overview.pool_total 携带创建时刻的欠债总数,
    供预览/结算对账。欠债为空返回 409。
    """
    try:
        session = await session_service.create_review_session(db, user.id, body.kp_id, body.outline_id)
    except ReviewPoolEmptyError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e

    resp = _build_session_response(session)
    pool = await compute_review_pool(db, user.id)
    fading = sum(1 for it in pool if it.state == "fading")
    queue_len = len(session.kp_queue or [])
    resp.overview = SessionOverview(
        new_count=0,
        review_count=queue_len,
        estimated_minutes=max(queue_len, 5),
        pool_total=fading,
    )
    return resp


@router.get("/{session_id}", response_model=SessionResponse)
async def get_session(
    session_id: UUID,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> SessionResponse:
    """获取单个会话的状态信息。"""
    session = await _get_owned_session(session_id, user, db)
    return _build_session_response(session)


@router.post("/{session_id}/reset-question-timer")
async def reset_question_timer(
    session_id: UUID,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """知识卡面翻回题目面时重置 engagement 计时起点 (卡面学习时间不计入配速)。

    复用 _mark_delivered 的 commit 语义 (死锁红线); 幂等 — 重复调用=重复重置,
    engagement 只会更短且有 min clamp, 无刷分向量。前端 fire-and-forget。
    """
    session = await _get_owned_session(session_id, user, db)
    if session.status != "in_progress":
        raise HTTPException(status_code=409, detail="会话未在进行中。")
    if session.current_question_id is None:
        raise HTTPException(status_code=409, detail="当前没有已交付的题目。")
    await _mark_delivered(db, session)
    return {"reset_at": session.question_delivered_at}


@router.post("/{session_id}/complete", response_model=SessionResponse)
async def complete_session(
    session_id: UUID,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> SessionResponse:
    """完成会话（标记为已完成并记录结束时间）。"""
    session = await _get_owned_session(session_id, user, db)
    try:
        session = await session_service.complete_session(db, session)
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    # 会话完成即后台异步生成 AI 小结
    if session.summary_status is None:
        session.summary_status = "pending"
        await db.flush()
        await db.refresh(session)
        await db.commit()
        summary_service.schedule_summary_generation(session.id, session.user_id)
    return _build_session_response(session)


@router.post("/{session_id}/regenerate-question", response_model=NextQuestionResponse)
async def regenerate_question(
    session_id: UUID,
    body: QuestionRegenerationRequest,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
    background_tasks: BackgroundTasks,
) -> NextQuestionResponse:
    session = await _get_owned_session(session_id, user, db)
    index = session.current_index
    if session.status != "in_progress" or index >= len(session.kp_queue or []):
        raise HTTPException(409, "本次学习已结束")
    kp_id = UUID(str(session.kp_queue[index]))
    plan = await _load_plan_or_none(db, session)
    try:
        question = await question_delivery.generate_question(
            db,
            kp_id,
            user.id,
            plan.question_strategy if plan else None,
            session_id=session.id,
            generation_index=index,
            request_id=body.request_id,
            replace_question_id=body.question_id,
            review_strength=await session_service.review_strength_for(db, user.id, kp_id, session.type),
        )
    except question_delivery.QuestionGenerationBusyError as exc:
        raise HTTPException(409, "正在准备题目，请稍候") from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    await db.refresh(session)
    if session.current_index != index:
        raise HTTPException(409, "学习位置已改变，请重新打开")
    await _mark_delivered(db, session)
    await session_service.ensure_next_question_pre_generated(db, session, plan, background_tasks)
    kp = await db.get(KnowledgePoint, kp_id)
    domain, mode = await _kp_domain_and_mode(db, question)
    return NextQuestionResponse(
        question_id=question.id,
        kp_id=kp_id,
        kp_title=kp.title if kp else "",
        kp_domain=domain,
        target_title=await question_target_title(db, question),
        show_card_first=await _show_card_first(db, session, kp_id, question.outline_id, mode),
        type=question.type,
        content=question_generator.strip_answer_for_frontend(question),
        question_index=index + 1,
        total_questions=len(session.kp_queue),
    )


@router.get("/{session_id}/next-question-poll", response_model=PollNextQuestionResponse)
async def poll_next_question(
    session_id: UUID,
    user: Annotated[User, Depends(get_current_user)] = None,
    db: Annotated[AsyncSession, Depends(get_db)] = None,
    background_tasks: BackgroundTasks = None,
) -> PollNextQuestionResponse:
    """轮询获取下一道题目。

    - 如果后台预生成已完成，直接返回题目。
    - 如果后台仍在生成中，返回 { status: "pending" }。
    - 如果后台任务失败/丢失，走同步生成（recovery），返回题目。
    """
    session = await _get_owned_session(session_id, user, db)

    if session.status != "in_progress":
        raise HTTPException(status_code=409, detail="会话未在进行中。")

    queue = session.kp_queue or []
    if session.current_index >= len(queue):
        raise HTTPException(status_code=409, detail="该会话没有更多题目了。")

    kp_id = UUID(str(queue[session.current_index]))

    plan = await _load_plan_or_none(db, session)

    # 情况 0：断点恢复 — 当前槽位还挂着未作答题 (用户中途退出未提交)。
    # 原样复现该题: 轮询端点只认预生成槽位 (目标为 current_index+1, 与当前
    # 下标不匹配), 恢复时会落到同步生成换一道新题, 用户正在看的题被静默丢弃。
    # 已作答的题不复用 (清欠会话可能连续同 KP), 推进路径行为不变。
    if session.current_question_id is not None:
        cached_result = await db.execute(select(Question).where(Question.id == session.current_question_id))
        cached = cached_result.scalar_one_or_none()
        if cached is not None and cached.kp_id == kp_id:
            answered_result = await db.execute(select(Response.id).where(Response.question_id == cached.id).limit(1))
            if answered_result.scalar_one_or_none() is None:
                kp_result = await db.execute(select(KnowledgePoint).where(KnowledgePoint.id == kp_id))
                kp = kp_result.scalar_one_or_none()
                kp_title = kp.title if kp else "Unknown"
                safe_content = question_generator.strip_answer_for_frontend(cached)
                await _mark_delivered(db, session)
                await session_service.ensure_next_question_pre_generated(db, session, plan, background_tasks)
                return PollNextQuestionResponse(
                    question_id=cached.id,
                    kp_id=kp_id,
                    kp_title=kp_title,
                    kp_domain=(dm := await _kp_domain_and_mode(db, cached))[0],
                    target_title=await question_target_title(db, cached),
                    show_card_first=await _show_card_first(db, session, cached.kp_id, cached.outline_id, dm[1]),
                    type=cached.type,
                    content=safe_content,
                    question_index=session.current_index + 1,
                    total_questions=len(queue),
                )

    repair = False
    # 情况 1：后台预生成已完成且目标匹配
    if (
        session.pre_generation_status == "completed"
        and session.pre_generation_target_kp_id == kp_id
        and session.pre_generation_target_index == session.current_index
        and session.pre_generated_question_id is not None
    ):
        q_result = await db.execute(select(Question).where(Question.id == session.pre_generated_question_id))
        question = q_result.scalar_one_or_none()
        if question is not None and await question_generator.needs_variant_refresh(db, session.user_id, question):
            # The preceding delivered question changed after pre-generation (e.g. 换一题).
            # Fall through to synchronous generation using the latest delivered history.
            question = None
            repair = True
            session.pre_generation_status = "idle"
            session.pre_generated_question_id = None
            session.pre_generation_target_kp_id = None
            await db.flush()
        if question is not None:
            # 将预生成题目提升为当前题目，并清空预生成槽位
            session.current_question_id = question.id
            session.pre_generation_status = "idle"
            session.pre_generated_question_id = None
            session.pre_generation_target_kp_id = None
            await db.flush()

            kp_result = await db.execute(select(KnowledgePoint).where(KnowledgePoint.id == kp_id))
            kp = kp_result.scalar_one_or_none()
            kp_title = kp.title if kp else "Unknown"
            safe_content = question_generator.strip_answer_for_frontend(question)

            # 启动下一题的后台预生成
            await _mark_delivered(db, session)
            await session_service.ensure_next_question_pre_generated(db, session, plan, background_tasks)

            return PollNextQuestionResponse(
                question_id=question.id,
                kp_id=kp_id,
                kp_title=kp_title,
                kp_domain=(dm := await _kp_domain_and_mode(db, question))[0],
                target_title=await question_target_title(db, question),
                show_card_first=await _show_card_first(db, session, question.kp_id, question.outline_id, dm[1]),
                type=question.type,
                content=safe_content,
                question_index=session.current_index + 1,
                total_questions=len(queue),
            )

    # 任务互斥是运行中的唯一依据；业务时钟跳转不会再启动第二次同槽位生成。
    if (
        session.pre_generation_status == "pending"
        and session.pre_generation_target_index == session.current_index
        and await question_delivery.generation_running(session.id)
    ):
        kp = await db.get(KnowledgePoint, kp_id)
        return PollNextQuestionResponse(
            status="pending",
            kp_id=kp_id,
            kp_title=kp.title if kp else None,
            question_index=session.current_index + 1,
            total_questions=len(queue),
        )

    # 情况 3：异常恢复（failed / idle / target 不匹配 / 题目缺失）
    # 注: 预生成超时降级时, 被弃的后台任务理论上可能仍在跑并短暂共用同一活动
    # key — 既有竞态, 仅装饰性影响 (120s TTL 兜底), 不在此处理
    index = session.current_index
    try:
        question = await question_delivery.generate_question(
            db,
            kp_id,
            session.user_id,
            plan.question_strategy if plan else None,
            activity_key=make_activity_key("question", session_id),
            session_id=session.id,
            generation_index=index,
            repair=repair,
            review_strength=await session_service.review_strength_for(db, session.user_id, kp_id, session.type),
        )
    except question_delivery.QuestionGenerationBusyError:
        return PollNextQuestionResponse(
            status="pending", kp_id=kp_id, question_index=index + 1, total_questions=len(queue)
        )
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    await db.refresh(session)
    if session.current_index != index:
        raise HTTPException(409, "学习位置已改变，请重新打开")
    kp_result = await db.execute(select(KnowledgePoint).where(KnowledgePoint.id == kp_id))
    kp = kp_result.scalar_one_or_none()
    kp_title = kp.title if kp else "Unknown"
    safe_content = question_generator.strip_answer_for_frontend(question)

    # 启动下一题的后台预生成
    await _mark_delivered(db, session)
    await session_service.ensure_next_question_pre_generated(db, session, plan, background_tasks)

    return PollNextQuestionResponse(
        question_id=question.id,
        kp_id=kp_id,
        kp_title=kp_title,
        kp_domain=(dm := await _kp_domain_and_mode(db, question))[0],
        target_title=await question_target_title(db, question),
        show_card_first=await _show_card_first(db, session, question.kp_id, question.outline_id, dm[1]),
        type=question.type,
        content=safe_content,
        question_index=session.current_index + 1,
        total_questions=len(queue),
    )


@router.get("/{session_id}/agent-activity", response_model=AgentActivityResponse)
async def session_agent_activity(
    session_id: UUID,
    user: Annotated[User, Depends(get_current_user)] = None,
    db: Annotated[AsyncSession, Depends(get_db)] = None,
) -> AgentActivityResponse:
    """轮询出题 Agent 的 web 工具活动 (web_search / web_fetch / null)。

    出题每 session 串行一题, 活动以 session id 登记 (预生成后台任务 / 同步兜底 /
    首题阻塞生成); 无活动或条目过期 (120s TTL) 返回 null。镜像 guided/dispute 的
    agent-activity 端点; 当前无前端消费方 (加载骨架屏不展示状态文案), 保留为数据接口。
    """
    await _get_owned_session(session_id, user, db)
    return AgentActivityResponse(activity=get_activity(make_activity_key("question", session_id)))


@router.get("/{session_id}/summary", response_model=SessionSummaryResponse)
async def get_session_summary(
    session_id: UUID,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> SessionSummaryResponse:
    """获取会话完成后的统计摘要。"""
    session = await _get_owned_session(session_id, user, db)
    summary = await session_service.get_session_summary(db, session)
    return SessionSummaryResponse(**summary)


@router.post("/{session_id}/summary/generate", response_model=SummaryGenerateResponse)
async def generate_summary(
    session_id: UUID,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> SummaryGenerateResponse:
    """触发 AI 小结生成(异步)。

    会话必须已完成。幂等: 如果已在生成或已完成, 直接返回当前状态。
    """
    session = await _get_owned_session(session_id, user, db)

    if session.status != "completed":
        raise HTTPException(status_code=409, detail="会话尚未完成。")

    # 幂等: 已在生成或已完成时不重复触发
    if session.summary_status in ("pending", "generating", "ready"):
        return SummaryGenerateResponse(status=session.summary_status)

    await summary_service.request_session_summary(db, session, retry_failed=True)
    return SummaryGenerateResponse(status=session.summary_status)


@router.get("/{session_id}/summary/status", response_model=SummaryPollResponse)
async def poll_summary_status(
    session_id: UUID,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> SummaryPollResponse:
    """轮询 AI 小结生成状态。"""
    session = await _get_owned_session(session_id, user, db)

    if session.summary_status == "ready":
        return SummaryPollResponse(
            status="ready",
            content=session.summary_content,
            generated_at=session.summary_generated_at,
        )

    if session.summary_status == "failed":
        return SummaryPollResponse(status="failed")

    return SummaryPollResponse(status=session.summary_status or "pending")


@router.get("/{session_id}/summary/detail", response_model=SessionDetailSummary)
async def get_session_detail_summary(
    session_id: UUID,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> SessionDetailSummary:
    """获取会话小结页的全部数据(统计数据 + AI 小结状态/内容)。

    AI 小结已生成时一并返回内容; 未生成时前端可继续轮询 summary/status。
    """
    session = await _get_owned_session(session_id, user, db)

    # 懒触发: 会话已完成但从未生成过小结(如旧数据), 打开小结页时自动开始生成
    if session.status == "completed" and session.summary_status is None:
        await summary_service.request_session_summary(db, session)

    detail = await summary_service.get_session_detail_summary(db, session)
    is_ready = session.summary_status == "ready"

    # 清欠会话: 结算时刻重算剩余欠债(继续清欠按钮的依据)
    review_pool_remaining = None
    if session.type == "review":
        pool = await compute_review_pool(db, session.user_id)
        review_pool_remaining = sum(1 for it in pool if it.state == "fading")

    return SessionDetailSummary(
        **detail,
        summary_status=session.summary_status or "pending",
        summary_content=session.summary_content if is_ready else None,
        summary_generated_at=session.summary_generated_at if is_ready else None,
        session_type=session.type,
        review_pool_remaining=review_pool_remaining,
    )
