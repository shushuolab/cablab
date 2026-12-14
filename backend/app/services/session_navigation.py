"""会话卡片位置。跳题仅移动游标, 不产生评估证据或答题记录。"""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.dispute import Dispute
from app.models.knowledge_point import KnowledgePoint
from app.models.learning import KpAssessmentSpec
from app.models.outline import Outline
from app.models.question import Question
from app.models.response import Response
from app.models.session import Session
from app.schemas.session import NextQuestionResponse
from app.services import kp_scheduler, question_generator
from app.services.grading import build_grading_response


async def ensure_slots(db: AsyncSession, session: Session) -> dict[str, str]:
    """首次使用时按历史顺序恢复旧会话; NULL 与空字典区分旧/新会话。"""
    if session.question_slots is not None:
        return session.question_slots
    rows = (
        (
            await db.execute(
                select(Response.question_id).where(Response.session_id == session.id).order_by(Response.answered_at)
            )
        )
        .scalars()
        .all()
    )
    slots = {str(i): str(qid) for i, qid in enumerate(rows)}
    if session.current_index < len(session.kp_queue or []) and session.current_question_id is not None:
        qid = str(session.current_question_id)
        if qid not in slots.values():
            slots[str(session.current_index)] = qid
    session.question_slots = slots
    await db.flush()
    return slots


async def unanswered_indices(db: AsyncSession, session: Session) -> list[int]:
    slots = await ensure_slots(db, session)
    answered = {
        str(qid)
        for qid in (await db.execute(select(Response.question_id).where(Response.session_id == session.id))).scalars()
    }
    return [i for i in range(len(session.kp_queue or [])) if slots.get(str(i)) not in answered]


async def activate_card(db: AsyncSession, session: Session, index: int) -> None:
    """仅未答卡成为服务端作答目标; 已答卡由客户端只读回看。调用方持有会话锁。"""
    if session.status != "in_progress":
        raise ValueError("会话已结束。")
    if index < 0 or index >= len(session.kp_queue or []):
        raise ValueError("题号超出范围。")
    slots = await ensure_slots(db, session)
    qid = slots.get(str(index))
    if (
        qid
        and (
            await db.execute(
                select(Response.id).where(Response.session_id == session.id, Response.question_id == UUID(qid))
            )
        ).scalar_one_or_none()
    ):
        return
    session.current_index = index
    session.current_question_id = UUID(qid) if qid else None
    session.question_delivered_at = None
    await db.flush()


async def delivered_cards(db: AsyncSession, session: Session) -> list[tuple[int, Question, Response | None]]:
    slots = await ensure_slots(db, session)
    if not slots:
        return []
    questions = {
        str(q.id): q
        for q in (
            await db.execute(select(Question).where(Question.id.in_([UUID(qid) for qid in slots.values()])))
        ).scalars()
    }
    responses = {
        str(r.question_id): r
        for r in (await db.execute(select(Response).where(Response.session_id == session.id))).scalars()
    }
    return [
        (int(index), questions[qid], responses.get(qid))
        for index, qid in sorted(slots.items(), key=lambda item: int(item[0]))
        if qid in questions
    ]


async def question_target_title(db: AsyncSession, question: Question) -> str | None:
    """从题目绑定的历史规格读取考点, 避免知识点更新后错配名称。"""
    assessment = question.assessment or {}
    version = assessment.get("spec_version")
    target_id = assessment.get("target_id")
    if not version or target_id is None:
        return None
    spec = (
        await db.execute(
            select(KpAssessmentSpec).where(
                KpAssessmentSpec.kp_id == question.kp_id, KpAssessmentSpec.version == version
            )
        )
    ).scalar_one_or_none()
    if spec is None:
        return None
    return next(
        (target["title"] for target in spec.content.get("targets", []) if str(target["id"]) == str(target_id)),
        None,
    )


async def kp_domain_and_mode(db: AsyncSession, question: Question) -> tuple[str | None, str]:
    """题目 KP 所属大纲的 domain + learning_mode (单查询; show_card_first 依赖)。

    清欠队列可跨多个 outline, 故模式逐题取自 KP 所属 outline (目标级设置语义)。
    """
    row = (
        await db.execute(select(Outline.domain, Outline.learning_mode).where(Outline.id == question.outline_id))
    ).one_or_none()
    if row is None:
        return None, "question_first"
    return row[0], row[1] or "question_first"


async def show_card_first(db: AsyncSession, session: Session, kp_id: UUID, outline_id: UUID, mode: str) -> bool:
    """知识优先模式的初始面: 日常会话仅 new/relearn 带; 复习会话始终先出题。

    默认模式短路返回 False — 多数用户零额外查询。
    """
    if mode != "knowledge_first":
        return False
    if session.type == "review":
        return False
    band = await kp_scheduler.classify_card_first_band(db, session.user_id, kp_id, outline_id)
    return band in ("new", "relearn")


async def build_cards(db: AsyncSession, session: Session) -> list[dict]:
    disputes = {
        d.response_id: d
        for d in (
            await db.execute(
                select(Dispute)
                .join(Response, Dispute.response_id == Response.id)
                .where(Response.session_id == session.id)
            )
        ).scalars()
    }
    cards = []
    for index, question, response in await delivered_cards(db, session):
        kp = await db.get(KnowledgePoint, question.kp_id)
        domain, mode = await kp_domain_and_mode(db, question)
        cards.append(
            {
                "index": index,
                "question": NextQuestionResponse(
                    question_id=question.id,
                    kp_id=question.kp_id,
                    kp_title=kp.title if kp else "",
                    kp_domain=domain,
                    target_title=await question_target_title(db, question),
                    type=question.type,
                    content=question_generator.strip_answer_for_frontend(question),
                    question_index=index + 1,
                    total_questions=len(session.kp_queue or []),
                    show_card_first=await show_card_first(db, session, question.kp_id, question.outline_id, mode),
                ),
                "grading": build_grading_response(response, question, session) if response else None,
                "user_answer": response.user_answer if response else None,
                "dispute": {
                    "id": disputes[response.id].id,
                    "response_id": response.id,
                    "dialogue": disputes[response.id].dialogue_json or [],
                }
                if response and response.id in disputes
                else None,
            }
        )
    return cards
