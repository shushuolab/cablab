"""学习事件入口。锁定知识点后串行更新事实、模型和排期; 不在服务内提交事务。"""

from datetime import datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import now
from app.models.knowledge_point import KnowledgePoint
from app.models.learning import KpAssessmentSpec, KpLearningEvent, KpMemoryState, QuestionAttempt
from app.models.outline import Outline
from app.models.question import Question
from app.models.response import Response
from app.models.review_schedule import ReviewSchedule
from app.models.session import Session
from app.models.user import User
from app.services.learning_engine import (
    ALGORITHM_VERSION,
    STAGE_LABELS,
    assessment_spec,
    fresh_state,
    scheduled_due,
    transition,
)


def state_dict(row: KpMemoryState) -> dict:
    return {
        "spec_version": row.spec_version,
        "algorithm_version": row.algorithm_version,
        "card": row.card,
        "evidence": row.evidence,
        "stage": row.stage,
        "needs_verification": row.needs_verification,
        "last_exposure_at": row.last_exposure_at.isoformat() if row.last_exposure_at else None,
    }


def apply_state(row: KpMemoryState, value: dict) -> None:
    for key in ("spec_version", "algorithm_version", "card", "evidence", "stage", "needs_verification"):
        setattr(row, key, value[key])
    row.last_exposure_at = datetime.fromisoformat(value["last_exposure_at"]) if value["last_exposure_at"] else None
    row.revision = (row.revision or 0) + 1


async def ensure_spec(db: AsyncSession, kp: KnowledgePoint, depth: str) -> KpAssessmentSpec:
    basis = kp.assessment_basis
    if basis is None:
        basis = {
            "title": kp.title,
            "description": kp.description or "",
            "context": kp.question_context or {},
            "depth": depth,
        }
        kp.assessment_basis = basis
    version, content = assessment_spec(basis["title"], basis["description"], kp.question_context or {}, depth)
    await db.execute(
        insert(KpAssessmentSpec)
        .values(id=uuid4(), kp_id=kp.id, version=version, content=content)
        .on_conflict_do_nothing(index_elements=["kp_id", "version"])
    )
    return (
        await db.execute(
            select(KpAssessmentSpec).where(KpAssessmentSpec.kp_id == kp.id, KpAssessmentSpec.version == version)
        )
    ).scalar_one()


async def locked_state(db: AsyncSession, user_id: UUID, kp_id: UUID) -> tuple[KnowledgePoint, KpMemoryState]:
    kp = (await db.execute(select(KnowledgePoint).where(KnowledgePoint.id == kp_id).with_for_update())).scalar_one()
    outline = await db.get(Outline, kp.outline_id)
    if outline is None or outline.user_id != user_id:
        raise ValueError("无权访问该知识点。")
    spec = await ensure_spec(db, kp, outline.depth_type)
    row = (
        await db.execute(select(KpMemoryState).where(KpMemoryState.user_id == user_id, KpMemoryState.kp_id == kp_id))
    ).scalar_one_or_none()
    if row is None:
        row = KpMemoryState(user_id=user_id, kp_id=kp_id, revision=0)
        apply_state(row, fresh_state(spec.version, [t["id"] for t in spec.content["targets"]]))
        db.add(row)
    elif row.spec_version != spec.version or row.algorithm_version != ALGORITHM_VERSION:
        apply_state(row, fresh_state(spec.version, [t["id"] for t in spec.content["targets"]]))
    await db.flush()
    return kp, row


async def deliver_attempt(db: AsyncSession, session: Session) -> None:
    if session.current_question_id is None:
        return
    q = await db.get(Question, session.current_question_id)
    if q is None:
        return
    await db.execute(
        insert(QuestionAttempt)
        .values(
            id=uuid4(),
            user_id=session.user_id,
            kp_id=q.kp_id,
            session_id=session.id,
            question_id=q.id,
            delivered_at=now(),
            assistance_observed=False,
            assisted=False,
        )
        .on_conflict_do_nothing(index_elements=["session_id", "question_id"])
    )


async def record_exposure(db: AsyncSession, user_id: UUID, kp_id: UUID, source_key: str) -> None:
    _, row = await locked_state(db, user_id, kp_id)
    existing = (
        await db.execute(
            select(KpLearningEvent.id).where(
                KpLearningEvent.user_id == user_id,
                KpLearningEvent.kp_id == kp_id,
                KpLearningEvent.source_key == source_key,
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        return
    at = now()
    current = state_dict(row)
    if row.last_exposure_at and row.last_exposure_at > at:
        raise ValueError("学习时间早于已有记录, 请恢复时间后重试。")
    value, result = transition(current, {"kind": "exposure"}, at)
    apply_state(row, value)
    db.add(
        KpLearningEvent(
            user_id=user_id,
            kp_id=kp_id,
            source_key=source_key,
            kind="exposure",
            occurred_at=at,
            payload={"input": {"kind": "exposure"}, "before": current, "after": value, "result": result},
        )
    )
    await db.flush()


async def process_answer(db: AsyncSession, response: Response, question: Question, user_id: UUID) -> dict:
    kp, row = await locked_state(db, user_id, question.kp_id)
    user = await db.get(User, user_id)
    attempt = (
        await db.execute(
            select(QuestionAttempt).where(
                QuestionAttempt.session_id == response.session_id,
                QuestionAttempt.question_id == question.id,
            )
        )
    ).scalar_one_or_none()
    meta = question.assessment or {}
    current = state_dict(row)
    required_targets = current["evidence"]["required_targets"]
    target_id = str(meta.get("target_id", required_targets[0]))
    current_spec = meta.get("spec_version") == row.spec_version and target_id in required_targets
    event = {
        "kind": "answer",
        "question_type": question.type,
        "correct": response.final_verdict == "ai_correct" and not response.is_give_up,
        "reference": meta.get("purpose") == "reference" and current_spec,
        "observed": bool(attempt and attempt.assistance_observed),
        "assisted": bool(attempt and attempt.assisted),
        "target_id": target_id if current_spec else required_targets[0],
        "required_targets": required_targets,
    }
    retention = user.desired_retention
    value, result = transition(current, event, response.answered_at, retention)
    apply_state(row, value)
    result["assisted"] = event["assisted"]
    result["spec_version"] = row.spec_version
    result["stage"] = row.stage
    result["stage_label"] = STAGE_LABELS[row.stage]
    result["next_review_at"] = None
    if attempt:
        attempt.answered_at = response.answered_at
    # 辅助学习和非参考题安排后续验证, 不把答对当记忆成功。
    rs = (
        await db.execute(
            select(ReviewSchedule)
            .where(
                ReviewSchedule.kp_id == kp.id,
                ReviewSchedule.user_id == user_id,
            )
            .order_by(ReviewSchedule.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if rs is None:
        rs = ReviewSchedule(outline_id=kp.outline_id, kp_id=kp.id, user_id=user_id, completed_count=0)
        db.add(rs)
    candidate = result.get("candidate_due_at")
    due = datetime.fromisoformat(candidate) if candidate else response.answered_at + timedelta(days=1)
    rs.memory_due_at = due
    rs.next_review_at = due
    rs.interval_days = max(0, round((due - response.answered_at).total_seconds() / 86400))
    rs.status = "pending"
    result["next_review_at"] = due.isoformat()
    kp.mastery_tag = "mastered" if row.stage == "stable" else ("unknown" if row.stage == "relearning" else "partial")
    kp.has_answer_records = True
    response.learning_result = result
    response.mastery_score = None
    db.add(
        KpLearningEvent(
            user_id=user_id,
            kp_id=kp.id,
            source_key=f"response:{response.id}",
            kind="answer",
            occurred_at=response.answered_at,
            payload={"input": event, "retention": retention, "before": current, "after": value, "result": result},
        )
    )
    await db.flush()
    return result


async def update_review_policy(db: AsyncSession, user_id: UUID, retention: float) -> None:
    """从上次实际复习时间重新推导日期, 不从修改设置的时刻延长排期。"""
    rows = list(
        (
            await db.execute(
                select(KpMemoryState)
                .where(
                    KpMemoryState.user_id == user_id,
                )
                .order_by(KpMemoryState.kp_id)
            )
        ).scalars()
    )
    for row in rows:
        await db.execute(select(KnowledgePoint.id).where(KnowledgePoint.id == row.kp_id).with_for_update())
        await db.refresh(row)
        if row.algorithm_version != ALGORITHM_VERSION or not row.card:
            continue
        cards = {tid: {**card, "due": scheduled_due(card, retention).isoformat()} for tid, card in row.card.items()}
        row.card = cards
        due = min(datetime.fromisoformat(card["due"]) for card in cards.values())
        interval = min(
            max(
                1,
                round(
                    (datetime.fromisoformat(c["due"]) - datetime.fromisoformat(c["last_review"])).total_seconds()
                    / 86400
                ),
            )
            for c in cards.values()
        )
        schedules = (
            await db.execute(
                select(ReviewSchedule).where(
                    ReviewSchedule.user_id == user_id,
                    ReviewSchedule.kp_id == row.kp_id,
                )
            )
        ).scalars()
        for rs in schedules:
            rs.memory_due_at = rs.next_review_at = due
            rs.interval_days = max(1, round(interval))
    user = await db.get(User, user_id)
    user.desired_retention = retention
    await db.flush()
