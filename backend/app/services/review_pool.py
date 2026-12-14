"""复习池: 排期颜色和学习阶段分别表达, 所有预测来自同一个记忆模型。"""

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import local_date_of, now
from app.models.knowledge_point import KnowledgePoint
from app.models.learning import KpMemoryState
from app.models.outline import Outline
from app.models.plan import Plan
from app.models.question import Question
from app.models.response import Response
from app.models.review_schedule import ReviewSchedule
from app.models.session import Session
from app.services.learning import state_dict
from app.services.learning_engine import (
    ALGORITHM_VERSION,
    STAGE_LABELS,
    assessment_spec,
    curve_points,
    has_assessment,
    learning_stage,
    mastery_at,
    target_retrievability,
)

State = str  # "solid" | "due" | "fading"


class ReviewPoolEmptyError(Exception):
    """欠债为空时请求清欠会话(路由转 409)。"""


@dataclass
class ReviewPoolItem:
    """单个知识点的记忆状态(掌握页一行 / 天际线一根柱)。"""

    kp_id: UUID
    kp_title: str
    domain: str
    outline_id: UUID
    plan_id: UUID | None
    strength: float
    state: State
    last_reviewed_days_ago: int | None
    days_overdue: int
    next_review_at: datetime
    stage: str = "unassessed"
    stage_label: str = "学习中"
    needs_verification: bool = True
    stability_days: float | None = None
    curve: list | None = None
    evidence_days: int = 0
    assessment_available: bool = False
    curve_preliminary: bool = True
    target_details: list | None = None
    recent_attempts: list | None = None


def schedule_bucket(next_review_at: datetime, at: datetime | None = None) -> tuple[str, int]:
    days = (local_date_of(at if at is not None else now()) - local_date_of(next_review_at)).days
    return ("fading" if days > 0 else "due" if days == 0 else "solid", max(days, 0))


def _current_memory(
    kp: KnowledgePoint,
    depth: str,
    memory: KpMemoryState | None,
) -> tuple[KpMemoryState | None, dict | None, dict]:
    version, spec = assessment_spec(kp.title, kp.description or "", kp.question_context or {}, depth)
    if memory and memory.spec_version == version and memory.algorithm_version == ALGORITHM_VERSION:
        return memory, state_dict(memory), spec
    return None, None, spec


async def overall_mastery_strength(db: AsyncSession, user_id: UUID) -> float:
    """首页只读取当前排期中的知识点和记忆状态，逐点舍入与掌握页一致。"""
    at = now()
    rows = await db.execute(
        select(KnowledgePoint, Outline.depth_type, KpMemoryState)
        .join(Outline, Outline.id == KnowledgePoint.outline_id)
        .outerjoin(KpMemoryState, (KpMemoryState.kp_id == KnowledgePoint.id) & (KpMemoryState.user_id == user_id))
        .where(
            Outline.user_id == user_id,
            Outline.status.in_(("active", "paused")),
            KnowledgePoint.removed_at.is_(None),
            KnowledgePoint.has_answer_records.is_(True),
            select(ReviewSchedule.id)
            .where(
                ReviewSchedule.kp_id == KnowledgePoint.id,
                ReviewSchedule.user_id == user_id,
                ReviewSchedule.status == "pending",
            )
            .exists(),
        )
    )
    strengths = []
    for kp, depth, memory in rows:
        _, data, _ = _current_memory(kp, depth, memory)
        strengths.append(round(mastery_at(data, at), 1) if data else 0.0)
    return round(sum(strengths) / len(strengths), 1) if strengths else 0.0


async def compute_review_pool(db: AsyncSession, user_id: UUID, at: datetime | None = None) -> list[ReviewPoolItem]:
    """计算用户当前的记忆状态池,按紧迫度排序(欠得最久、忘得最狠在前)。"""
    at = at if at is not None else now()
    outline_rows = (
        (
            await db.execute(
                select(Outline).where(
                    Outline.user_id == user_id,
                    Outline.status.in_(["active", "paused"]),
                )
            )
        )
        .scalars()
        .all()
    )
    if not outline_rows:
        return []
    outline_map = {o.id: o for o in outline_rows}

    kp_rows = (
        (
            await db.execute(
                select(KnowledgePoint).where(
                    KnowledgePoint.outline_id.in_(list(outline_map)),
                    KnowledgePoint.removed_at.is_(None),
                    KnowledgePoint.has_answer_records.is_(True),
                    KnowledgePoint.removed_at.is_(None),
                )
            )
        )
        .scalars()
        .all()
    )
    if not kp_rows:
        return []
    kp_map = {k.id: k for k in kp_rows}

    schedule_rows = (
        (
            await db.execute(
                select(ReviewSchedule).where(
                    ReviewSchedule.user_id == user_id,
                    ReviewSchedule.kp_id.in_(list(kp_map)),
                    ReviewSchedule.status == "pending",
                )
            )
        )
        .scalars()
        .all()
    )
    schedules_by_kp = {rs.kp_id: rs for rs in schedule_rows}

    plan_rows = (
        (
            await db.execute(
                select(Plan).where(
                    Plan.outline_id.in_(list(outline_map)),
                    Plan.status == "active",
                )
            )
        )
        .scalars()
        .all()
    )
    plan_by_outline: dict[UUID, UUID] = {}
    for p in plan_rows:
        plan_by_outline.setdefault(p.outline_id, p.id)

    states = {
        r.kp_id: r
        for r in (
            await db.execute(
                select(KpMemoryState).where(
                    KpMemoryState.user_id == user_id,
                    KpMemoryState.kp_id.in_(kp_map),
                )
            )
        ).scalars()
    }
    last_answers = dict(
        (
            await db.execute(
                select(Question.kp_id, func.max(Response.answered_at))
                .join(Response, Response.question_id == Question.id)
                .join(Session, Session.id == Response.session_id)
                .where(Session.user_id == user_id, Question.kp_id.in_(kp_map), Response.answered_at <= at)
                .group_by(Question.kp_id)
            )
        ).all()
    )

    local_today = local_date_of(at)
    pool: list[ReviewPoolItem] = []
    for kp_id, kp in kp_map.items():
        rs = schedules_by_kp.get(kp_id)
        if rs is None:
            continue  # 已作答却无排期属数据异常,不入池
        memory, data, spec = _current_memory(kp, outline_map[kp.outline_id].depth_type, states.get(kp_id))
        estimate = mastery_at(data, at) if data else 0.0
        stage = learning_stage(data, at) if data else "unassessed"
        last_answered_at = last_answers.get(kp_id)
        state, days_overdue = schedule_bucket(rs.next_review_at, at)
        outline = outline_map[kp.outline_id]
        pool.append(
            ReviewPoolItem(
                kp_id=kp_id,
                kp_title=kp.title,
                domain=outline.domain or "",
                outline_id=kp.outline_id,
                plan_id=plan_by_outline.get(kp.outline_id),
                strength=round(estimate, 1),
                state=state,
                last_reviewed_days_ago=(local_today - local_date_of(last_answered_at)).days
                if last_answered_at
                else None,
                days_overdue=max(days_overdue, 0),
                next_review_at=rs.next_review_at,
                stage=stage,
                stage_label=STAGE_LABELS[stage],
                needs_verification=memory.needs_verification if memory else True,
                stability_days=min((c["stability"] for c in (memory.card or {}).values()), default=None)
                if memory
                else None,
                curve=curve_points(data, at) if data else [],
                evidence_days=len((memory.evidence or {}).get("delayed_days", [])) if memory else 0,
                assessment_available=has_assessment(data) if data else False,
                curve_preliminary=not data or len(data["evidence"].get("delayed_days", [])) < 2,
                target_details=[
                    {
                        "id": t["id"],
                        "title": t["title"],
                        "verified": bool(data and t["id"] in data["evidence"].get("targets", [])),
                        "strength": round(100 * target_retrievability(data, t["id"], at), 1)
                        if data and target_retrievability(data, t["id"], at) is not None
                        else None,
                    }
                    for t in spec["targets"]
                ],
                recent_attempts=data["evidence"].get("attempts", []) if data else [],
            )
        )

    pool.sort(key=lambda it: (-it.days_overdue, it.strength, it.next_review_at))
    return pool


def fading_queue(pool: list[ReviewPoolItem], limit: int) -> list[ReviewPoolItem]:
    """清欠队列候选:仅过期债,按池序(已按紧迫度排)取前 limit 个。"""
    return [it for it in pool if it.state == "fading"][:limit]
