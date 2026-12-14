"""轻松一课预定服务层。

按请求标识创建持久化制作意图，校验时长与收听时间，先写入生成记录，再调用要求校验和选点模型。
已有课堂不阻止同知识点的新制作；不同制作请求不限制数量和频率。
"""

import logging
from datetime import datetime, timedelta
from uuid import UUID, uuid5
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import now
from app.core.config import get_settings
from app.models.easy_lesson import EasyLesson
from app.models.knowledge_point import KnowledgePoint
from app.models.lesson_reservation import LessonReservation
from app.models.plan import Plan
from app.models.question import Question
from app.models.response import Response
from app.models.session import Session
from app.prompts.easy_lesson_prompts import (
    DAILY_LESSON_KP_SELECT_SYSTEM_PROMPT,
    LESSON_KP_AUTO_SELECT_SYSTEM_PROMPT,
    LESSON_REQUIREMENT_VALIDATION_SYSTEM_PROMPT,
)
from app.schemas.ai_response import GoalValidationAIResponse, LessonKpAutoSelectAIResponse
from app.services.ai_call import resolve_and_call_ai_json
from app.services.ai_tracing import lesson_creation
from app.services.generation_jobs import generation_jobs
from app.services.lesson_kps import validate_kp_set
from app.services.lesson_operations import release_lesson, reserve_lesson
from app.services.lesson_preparation import preparation_lead_minutes
from app.services.summary_service import render_summary_content

logger = logging.getLogger(__name__)


_REQUIREMENT_USER_MSG_TEMPLATE = "请判断下面的课堂要求是否有效：\n<user_input>{requirements}</user_input>"

_FALLBACK_REASON = "这还不像一条课堂要求，换个说法再试试吧。"

# 活跃制作状态，用于查询待交付课堂。
_ACTIVE_STATUSES = ("validating", "pending", "generating")


# ---------------------------------------------------------------------------
# 异常
# ---------------------------------------------------------------------------


class LessonRequirementInvalidError(Exception):
    """用户个性化要求未通过 AI 有效性校验."""

    def __init__(self, reason: str, suggestion: str):
        self.reason = reason
        self.suggestion = suggestion
        super().__init__(f"课堂要求无效: {reason}")


class LessonReservationConflictError(Exception):
    """预定冲突 (409): 重复预定 / 当日已有课堂 / 不可取消."""

    def __init__(self, code: str, detail: str):
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {detail}")


class LessonReservationInvalidError(Exception):
    """预定参数无效 (400): 时间 / 时长 / 数量上限 / 要求超长."""

    def __init__(self, code: str, detail: str):
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {detail}")


# ---------------------------------------------------------------------------
# 校验
# ---------------------------------------------------------------------------


def _normalize_timezone(scheduled_at: datetime) -> datetime:
    """无时区信息的时间按用户时区解释, 统一转为带时区的 UTC 时间。"""
    if scheduled_at.tzinfo is None:
        tz = ZoneInfo(get_settings().default_timezone)
        scheduled_at = scheduled_at.replace(tzinfo=tz)
    return scheduled_at


def validate_scheduled_time(
    scheduled_at: datetime, now_: datetime | None = None, *, duration_minutes: int = 5, presentation_mode: str = "audio"
) -> datetime:
    """校验预定收听时间, 返回归一化后的时间。

    Args:
        scheduled_at: 用户提交的收听时间 (可无时区)。
        now_: 当前时间 (注入便于单测; 默认取当前时间)。

    Raises:
        LessonReservationInvalidError: 时间早于最近可约或晚于最远可约。
    """
    settings = get_settings()
    current = now_ or now()
    scheduled_at = _normalize_timezone(scheduled_at)

    lead_minutes = preparation_lead_minutes(duration_minutes, presentation_mode)
    min_at = current + timedelta(minutes=lead_minutes)
    max_at = current + timedelta(days=settings.lesson_reservation_max_days_ahead)

    if scheduled_at < min_at:
        raise LessonReservationInvalidError(
            "LESSON_RESERVATION_TIME_INVALID",
            f"请至少提前 {lead_minutes} 分钟预约，为备课预留时间。",
        )
    if scheduled_at > max_at:
        raise LessonReservationInvalidError(
            "LESSON_RESERVATION_TIME_INVALID",
            f"收听时间最多只能提前 {settings.lesson_reservation_max_days_ahead} 天。",
        )
    return scheduled_at


def validate_duration_minutes(duration_minutes: int, *, max_minutes: int | None = None) -> None:
    """校验课堂时长在允许范围内。"""
    if duration_minutes not in (5, 10, 15):
        raise LessonReservationInvalidError("LESSON_RESERVATION_DURATION_INVALID", "请选择 5、10 或 15 分钟")


# ---------------------------------------------------------------------------
# AI 要求校验
# ---------------------------------------------------------------------------


async def _validate_requirement(db: AsyncSession, user_id: UUID, requirements: str) -> None:
    """调用 AI 校验用户要求 (功能点: lesson_requirement_validation)。任何异常均放行。"""
    try:
        result = await resolve_and_call_ai_json(
            db=db,
            user_id=user_id,
            function_point="lesson_requirement_validation",
            messages=[
                {"role": "system", "content": LESSON_REQUIREMENT_VALIDATION_SYSTEM_PROMPT},
                {"role": "user", "content": _REQUIREMENT_USER_MSG_TEMPLATE.format(requirements=requirements)},
            ],
            schema=GoalValidationAIResponse,
            temperature=0.1,
            max_tokens=300,
        )
    except Exception:
        logger.exception("课堂要求校验调用失败, 放行请求: requirements=%s", requirements)
        return

    if result is not None and not result.valid:
        logger.info("课堂要求未通过校验: user=%s, reason=%s", user_id, result.reason)
        raise LessonRequirementInvalidError(result.reason or _FALLBACK_REASON, result.suggestion)


# ---------------------------------------------------------------------------
# 对外入口
# ---------------------------------------------------------------------------


@lesson_creation
async def create_reservation(
    db: AsyncSession,
    user_id: UUID,
    *,
    request_id: UUID,
    kp_ids: list[UUID],
    outline_id: UUID,
    scheduled_at: datetime,
    duration_minutes: int = 5,
    requirements: str = "",
    presentation_mode: str = "audio",
    immediate: bool = False,
    selection=None,
    source_session_id: UUID | None = None,
    daily_run_id: UUID | None = None,
    automatic: bool = False,
) -> LessonReservation:
    """幂等创建服务意图，先登记任务，再校验要求，模型调用在事务外执行。"""
    settings = get_settings()
    validate_duration_minutes(duration_minutes)
    if presentation_mode not in ("audio", "illustrated"):
        raise LessonReservationInvalidError("LESSON_PRESENTATION_INVALID", "请选择课堂形式")
    if not immediate and not automatic:
        scheduled_at = validate_scheduled_time(
            scheduled_at, duration_minutes=duration_minutes, presentation_mode=presentation_mode
        )
    requirements = (requirements or "").strip()
    if len(requirements) > settings.lesson_reservation_requirement_max_chars:
        raise LessonReservationInvalidError("LESSON_RESERVATION_TOO_LONG", "课堂要求过长，请精简后重试")
    kp_rows = await validate_kp_set(db, user_id, kp_ids, outline_id)
    ordered_ids = [kp.id for kp in kp_rows]
    reservation_id = uuid5(user_id, f"lesson-reservation:{request_id}")
    specification = {
        "outline_id": str(outline_id),
        "kp_ids": [str(k) for k in ordered_ids] if source_session_id is None and daily_run_id is None else None,
        "source_session_id": str(source_session_id) if source_session_id else None,
        "daily_run_id": str(daily_run_id) if daily_run_id else None,
        "scheduled_at": None if immediate else scheduled_at.isoformat(),
        "minutes": duration_minutes,
        "mode": presentation_mode,
        "requirements": requirements,
        "immediate": immediate,
    }
    await generation_jobs.lock(db, user_id)
    previous = await db.get(LessonReservation, reservation_id, populate_existing=True)
    if previous:
        if previous.request_json != specification:
            raise HTTPException(409, "请求内容已变化，请重新提交")
        return previous
    trace_key = uuid5(reservation_id, "lesson")
    await reserve_lesson(db, user_id, trace_key, duration_minutes, presentation_mode, outline_id=outline_id)
    at = now()
    reservation = LessonReservation(
        id=reservation_id,
        ai_trace_key=trace_key,
        user_id=user_id,
        outline_id=outline_id,
        kp_id=ordered_ids[0],
        kp_ids=[str(k) for k in ordered_ids],
        scheduled_at=scheduled_at,
        start_generation_at=at
        if immediate
        else scheduled_at - timedelta(minutes=preparation_lead_minutes(duration_minutes, presentation_mode)),
        duration_minutes=duration_minutes,
        requirements=requirements or None,
        presentation_mode=presentation_mode,
        status="validating",
        created_at=at,
        updated_at=at,
        request_json=specification,
        delivery_mode="now" if immediate else "scheduled",
    )
    db.add(reservation)
    await db.flush()
    if daily_run_id:
        from sqlalchemy import update

        from app.models.lesson_schedule import LessonScheduleRun

        await db.execute(
            update(LessonScheduleRun).where(LessonScheduleRun.id == daily_run_id).values(reservation_id=reservation.id)
        )
    from app.core.generation_context import use_generation_operation
    from app.services.lesson_operations import component_key

    operation = (await generation_jobs.resource_operations(db, user_id, component_key(trace_key, "audio")))[0]
    selection_reason = None
    await db.commit()
    try:
        from app.ai_protocol.context import TraceContext
        from app.services.ai_tracing import trace_id, trace_scope

        with (
            use_generation_operation(user_id=user_id, operation_id=operation.id),
            trace_scope(TraceContext(trace_id("lesson", trace_key), str(user_id))),
        ):
            if selection:
                picked, selection_reason = await selection(db)
                selected = await validate_kp_set(db, user_id, picked, outline_id)
                ordered_ids = [kp.id for kp in selected]
            if requirements:
                await _validate_requirement(db, user_id, requirements)
        await generation_jobs.lock(db, user_id)
        await db.refresh(reservation, with_for_update=True)
        if reservation.status != "validating":
            raise HTTPException(409, "本次制作已取消")
        if selection:
            reservation.selection_reason = selection_reason or None
        reservation.kp_id = ordered_ids[0]
        reservation.kp_ids = [str(k) for k in ordered_ids]
        reservation.status = "pending"
        reservation.updated_at = now()
        await db.commit()
    except BaseException:
        await db.rollback()
        await generation_jobs.lock(db, user_id)
        row = await db.get(LessonReservation, reservation_id, populate_existing=True)
        if row is not None and row.status == "validating":
            row.status = "failed"
            row.fail_reason = "本次制作未开始，请重新提交"
        await release_lesson(db, user_id, trace_key)
        await db.commit()
        raise
    return reservation


async def cancel_reservation(db: AsyncSession, user_id: UUID, reservation_id: UUID) -> LessonReservation:
    """取消预定 (仅待生成状态可取消)。"""
    await generation_jobs.lock(db, user_id)
    reservation = await db.get(LessonReservation, reservation_id, with_for_update=True)
    if reservation is None or reservation.user_id != user_id:
        raise HTTPException(status_code=404, detail="预定不存在")
    if reservation.status == "cancelled":
        return reservation
    if reservation.status not in ("pending", "validating"):
        raise LessonReservationConflictError("RESERVATION_NOT_CANCELLABLE", "该预定已在生成中或已完成，无法取消。")

    reservation.status = "cancelled"
    await release_lesson(db, user_id, reservation.ai_trace_key)
    await db.commit()
    logger.info("取消轻松一课预定: id=%s, user=%s", reservation_id, user_id)
    return reservation


async def list_reservations(
    db: AsyncSession, user_id: UUID, *, include_cancelled: bool = False
) -> list[LessonReservation]:
    """列出用户的预定 (活跃 + 近 3 天已结), 按收听时间倒序。"""
    cutoff = now() - timedelta(days=3)
    result = await db.execute(
        select(LessonReservation)
        .where(
            and_(
                LessonReservation.user_id == user_id,
                True if include_cancelled else LessonReservation.status != "cancelled",
                or_(
                    LessonReservation.status.in_(_ACTIVE_STATUSES),
                    LessonReservation.updated_at >= cutoff,
                ),
            )
        )
        .order_by(LessonReservation.scheduled_at.desc())
    )
    return list(result.scalars().all())


async def get_reservation_summaries(db: AsyncSession, user_id: UUID) -> list[dict]:
    """供 /easy-lessons/status 使用的预定摘要。

    已就绪的预定不再展示: 课堂完成后只在"今日可收听"列表中呈现。
    调度器传播最多延迟一个轮询周期, 课堂已就绪但预定仍为 generating
    的窗口期内按就绪处理, 避免课堂同时出现在预定列表与"今日可收听"。
    """
    reservations = await list_reservations(db, user_id)

    # 查询 generating 预定关联课堂的实际状态, 课堂已就绪则视同就绪
    generating_lesson_ids = [r.lesson_id for r in reservations if r.status == "generating" and r.lesson_id is not None]
    ready_lesson_ids: set[UUID] = set()
    if generating_lesson_ids:
        rows = (
            (
                await db.execute(
                    select(EasyLesson.id).where(
                        EasyLesson.id.in_(generating_lesson_ids),
                        EasyLesson.status == "ready",
                    )
                )
            )
            .scalars()
            .all()
        )
        ready_lesson_ids = set(rows)

    # 附带知识点标题 (多知识点预定含全部 KP)
    kp_ids = list({kid for r in reservations for kid in r.effective_kp_ids})
    kp_titles: dict[UUID, str] = {}
    if kp_ids:
        rows = (
            await db.execute(select(KnowledgePoint.id, KnowledgePoint.title).where(KnowledgePoint.id.in_(kp_ids)))
        ).all()
        kp_titles = {row[0]: row[1] for row in rows}

    visual_lessons = {
        row.id: row
        for row in (
            await db.execute(
                select(EasyLesson).where(EasyLesson.id.in_([r.lesson_id for r in reservations if r.lesson_id]))
            )
        ).scalars()
    }
    summaries = []
    for r in reservations:
        status = (
            "ready"
            if r.status == "generating" and r.presentation_mode == "audio" and r.lesson_id in ready_lesson_ids
            else r.status
        )
        if status == "ready":
            continue
        summaries.append(
            {
                "id": str(r.id),
                "kp_id": str(r.kp_id),
                "kp_title": kp_titles.get(r.kp_id, ""),
                "kp_ids": [str(kid) for kid in r.effective_kp_ids],
                "kp_titles": [t for t in (kp_titles.get(kid, "") for kid in r.effective_kp_ids) if t],
                "scheduled_at": r.scheduled_at.isoformat(),
                "duration_minutes": r.duration_minutes,
                "status": status,
                "lesson_id": str(r.lesson_id) if r.lesson_id else None,
                "fail_reason": r.fail_reason,
                "requirements": r.requirements,
                "presentation_mode": r.presentation_mode,
                "audio_ready": r.lesson_id in visual_lessons and visual_lessons[r.lesson_id].status == "ready",
                "visual_status": (
                    visual_lessons.get(r.lesson_id).visual_status if r.lesson_id in visual_lessons else "not_requested"
                ),
                "visual_progress": (
                    visual_lessons.get(r.lesson_id).visual_progress if r.lesson_id in visual_lessons else None
                ),
            }
        )
    return summaries


# ---------------------------------------------------------------------------
# 小结页预约: AI 依据本次学习情况自动挑选知识点
# ---------------------------------------------------------------------------

_AUTO_SELECT_SUMMARY_CHARS = 800  # 注入选点提示词的小结摘录截断长度
_AUTO_SELECT_TEMPERATURE = 0.2
_AUTO_SELECT_MAX_TOKENS = 400


async def _rank_session_kps(
    db: AsyncSession, session: Session, outline_id: UUID
) -> list[tuple[KnowledgePoint, str | None]]:
    """本次会话实际作答过的知识点及其最需补学的阶段。

    时间预算停机让 kp_queue 的未消费尾巴变长, 且同一 KP 可因重练/补位在队列中出现
    多次。巩固课堂应针对"这次真练过、且练得最痛"的点, 因此:
    - 候选 = 本会话有 Response 记录的 KP (非整条队列, 避免选到本次没学过的点);
    - 去重后每 KP 按放弃、重学、学习中、已验证、稳定的顺序取最需补学阶段;
    - 仅保留属于该大纲且未移除的 KP; 缺少学习阶段时记为 None;
    - 顺序按 kp_queue 首次出现位置, 保证确定性。
    """
    queue_ids = [UUID(str(k)) for k in (session.kp_queue or [])]
    if not queue_ids:
        return []

    # 本会话所有作答的阶段与放弃记录
    score_rows = (
        await db.execute(
            select(Question.kp_id, Response.learning_result, Response.is_give_up)
            .join(Response, Response.question_id == Question.id)
            .where(Response.session_id == session.id)
        )
    ).all()
    if not score_rows:
        return []

    # 按本次真实学习阶段选补学对象, 不再读取停止产出的旧掌握分。
    priorities = {"gave_up": 0, "relearning": 1, "learning": 2, "verified": 3, "stable": 4, None: 2}
    worst: dict[UUID, str | None] = {}
    for kp_id, evidence, gave_up in score_rows:
        stage = "gave_up" if gave_up else (evidence or {}).get("stage")
        previous = worst.get(kp_id)
        if kp_id not in worst or priorities.get(stage, 2) < priorities.get(previous, 2):
            worst[kp_id] = stage

    answered_ids = set(worst)
    rows = (
        (
            await db.execute(
                select(KnowledgePoint).where(
                    KnowledgePoint.id.in_(answered_ids),
                    KnowledgePoint.outline_id == outline_id,
                    KnowledgePoint.removed_at.is_(None),
                )
            )
        )
        .scalars()
        .all()
    )
    by_id = {kp.id: kp for kp in rows}

    # 按 kp_queue 首次出现顺序排列 (去重), 只保留属于该大纲且作答过的 KP
    ordered: list[UUID] = []
    seen: set[UUID] = set()
    for kid in queue_ids:
        if kid in by_id and kid in answered_ids and kid not in seen:
            seen.add(kid)
            ordered.append(kid)
    # 队列外但作答过的 KP (异常兜底) 追加在后
    for kid in answered_ids:
        if kid in by_id and kid not in seen:
            seen.add(kid)
            ordered.append(kid)

    return [(by_id[i], worst.get(i)) for i in ordered]


async def _ai_pick_kps(
    db: AsyncSession,
    user_id: UUID,
    session: Session,
    candidates: list[tuple[KnowledgePoint, str | None]],
    *,
    daily_context: str | None = None,
) -> tuple[list[UUID], str]:
    """AI 选点 (功能点 lesson_kp_auto_select)。失败/空结果时返回空列表, 由调用方回退。"""
    max_kps = get_settings().lesson_max_kps
    cand_lines = "\n".join(
        f"- id={kp.id} | {kp.title} | learning_stage={score or 'unassessed'}" for kp, score in candidates
    )
    summary_excerpt = ""
    if session.summary_status == "ready" and session.summary_content:
        # 新版 JSON 槽位正文渲染成可读行; 旧版 Markdown 原样保留 (再统一截断)
        summary_excerpt = render_summary_content(session.summary_content)[:_AUTO_SELECT_SUMMARY_CHARS]
    user_msg = (
        f"<candidate_kps>\n{cand_lines}\n</candidate_kps>\n\n"
        f"<session_summary>\n{summary_excerpt or '(本次暂无小结)'}\n</session_summary>"
    )
    prompt = LESSON_KP_AUTO_SELECT_SYSTEM_PROMPT
    if daily_context is not None:
        prompt = DAILY_LESSON_KP_SELECT_SYSTEM_PROMPT
        user_msg += f"\n\n<daily_context>\n{daily_context}\n</daily_context>"
    try:
        result = await resolve_and_call_ai_json(
            db=db,
            user_id=user_id,
            function_point="lesson_kp_auto_select",
            messages=[
                {"role": "system", "content": prompt.format(max_kps=max_kps)},
                {"role": "user", "content": user_msg},
            ],
            schema=LessonKpAutoSelectAIResponse,
            temperature=_AUTO_SELECT_TEMPERATURE,
            max_tokens=_AUTO_SELECT_MAX_TOKENS,
        )
    except Exception:
        logger.exception("小结预约 AI 选点调用失败, 回退确定性选点: session=%s", session.id)
        return [], ""
    if result is None:
        return [], ""

    # 消毒: 仅保留候选集内 id, 去重, 保 AI 顺序, 截断到上限 (幻觉 id 直接丢弃)
    valid = {kp.id for kp, _ in candidates}
    picked: list[UUID] = []
    seen: set[UUID] = set()
    for raw in result.selected_kp_ids:
        try:
            parsed = UUID(str(raw).strip())
        except (ValueError, AttributeError):
            continue
        if parsed in valid and parsed not in seen:
            seen.add(parsed)
            picked.append(parsed)
        if len(picked) >= max_kps:
            break
    return picked, (result.reason or "").strip()[:100]


def _deterministic_pick(candidates: list[tuple[KnowledgePoint, str | None]], max_kps: int) -> list[UUID]:
    """确定性回退选点: 按需补学、未验证、已验证的顺序, 同分按 kp_queue 位置。"""
    ranked = sorted(
        enumerate(candidates),
        key=lambda item: (
            {"gave_up": 0, "relearning": 1, "learning": 2, "verified": 3, "stable": 4}.get(item[1][1], 2),
            item[0],
        ),
    )
    return [candidates[i][0].id for i, _ in ranked[:max_kps]]


@lesson_creation
async def create_reservation_from_session(
    db: AsyncSession,
    user_id: UUID,
    *,
    session_id: UUID,
    request_id: UUID,
    scheduled_at: datetime,
    duration_minutes: int = 5,
    requirements: str = "",
    presentation_mode: str = "audio",
) -> tuple[LessonReservation, str | None]:
    """从今日小结预约巩固课堂: 后端依据本次学习情况自动挑选知识点。

    流程: 会话校验 -> 候选 (kp_queue + 会话内掌握分) -> 收听日 ANY-OVERLAP
    预过滤 (避免 AI 白选不可订的点) -> AI 选点 (失败时确定性最弱优先回退)
    -> 复用 create_reservation 完整校验管线。

    Returns:
        (reservation, selection_reason): reason 为 AI 给出的一句中文选点理由
        (确定性回退时为 None)。
    """
    session = await db.get(Session, session_id)
    if session is None or session.user_id != user_id:
        raise HTTPException(status_code=404, detail="学习记录不存在")
    if session.status != "completed":
        raise LessonReservationConflictError("SESSION_NOT_COMPLETED", "完成今天的学习后才能预定巩固课堂")

    if session.plan_id is None:
        # 清欠会话跨目标, 巩固课堂的 KP 排名按单目标设计, 本版不支持
        raise LessonReservationConflictError("REVIEW_SESSION_UNSUPPORTED", "清欠复习会话暂不支持预定巩固课堂")

    plan = await db.get(Plan, session.plan_id)
    if plan is None:
        raise HTTPException(status_code=404, detail="学习计划不存在")
    outline_id = plan.outline_id

    candidates = await _rank_session_kps(db, session, outline_id)
    if not candidates:
        raise LessonReservationInvalidError("SESSION_NO_KPS", "本次学习没有可用于预约的知识点")

    # 选择知识点也属于本次制作：意图落库并预留成功后才调用模型。
    async def selection(selection_db):
        picked, reason = await _ai_pick_kps(selection_db, user_id, session, candidates)
        if not picked:
            picked = _deterministic_pick(candidates, get_settings().lesson_max_kps)
        return picked, reason

    reservation = await create_reservation(
        db,
        user_id,
        request_id=request_id,
        kp_ids=[kp.id for kp, _score in candidates[: get_settings().lesson_max_kps]],
        selection=selection,
        source_session_id=session_id,
        outline_id=outline_id,
        scheduled_at=scheduled_at,
        duration_minutes=duration_minutes,
        requirements=requirements,
        presentation_mode=presentation_mode,
    )
    return reservation, getattr(reservation, "selection_reason", None)
