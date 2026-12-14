"""历史记录服务 — 答题历史查询与收藏管理。

提供分页查询、收藏切换等功能。
"""

import logging
from datetime import datetime
from uuid import UUID

from sqlalchemy import String, and_, cast, desc, func, or_, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.dispute import Dispute
from app.models.knowledge_point import KnowledgePoint
from app.models.outline import Outline
from app.models.question import Question
from app.models.response import Response
from app.models.session import Session
from app.services import question_generator
from app.utils.question_answers import format_answer
from app.utils.question_content import question_context_text

logger = logging.getLogger(__name__)


async def list_history(
    db: AsyncSession,
    user_id: UUID,
    *,
    session_id: UUID | None = None,
    outline_id: UUID | None = None,
    kp_id: UUID | None = None,
    question_type: str | None = None,
    verdict: str | None = None,
    is_bookmarked: bool | None = None,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    keyword: str | None = None,
    sort_by: str = "answered_at",
    sort_desc: bool = True,
    offset: int = 0,
    limit: int = 20,
) -> dict:
    """分页查询答题历史，支持多维筛选。

    返回：
    - items: 答题记录列表
    - total: 总记录数
    - offset / limit: 分页参数
    """
    # 基础过滤：只查当前用户的答题记录
    base_where = [
        Response.session_id.in_(select(Session.id).where(Session.user_id == user_id)),
    ]

    if session_id is not None:
        base_where.append(Response.session_id == session_id)
    if outline_id is not None:
        base_where.append(
            Response.question_id.in_(
                select(Question.id).where(
                    or_(
                        Question.outline_id == outline_id,
                        Question.archive_context["outline_id"].as_string() == str(outline_id),
                    )
                )
            )
        )
    if kp_id is not None:
        base_where.append(
            Response.question_id.in_(
                select(Question.id).where(
                    or_(Question.kp_id == kp_id, Question.archive_context["kp_id"].as_string() == str(kp_id))
                )
            )
        )
    if question_type is not None:
        base_where.append(Response.question_id.in_(select(Question.id).where(Question.type == question_type)))
    if verdict is not None:
        base_where.append(Response.final_verdict == verdict)
    if is_bookmarked is not None:
        base_where.append(Response.question_id.in_(select(Question.id).where(Question.is_bookmarked == is_bookmarked)))
    if date_from is not None:
        base_where.append(Response.answered_at >= date_from)
    if date_to is not None:
        base_where.append(Response.answered_at <= date_to)
    if keyword:
        base_where.append(
            Response.question_id.in_(
                select(Question.id).where(
                    or_(
                        cast(Question.content_json["stem"], String).ilike(f"%{keyword}%"),
                        cast(cast(Question.content_json["dialogue"], JSONB), String).ilike(f"%{keyword}%"),
                    )
                )
            )
        )

    where_clause = and_(*base_where)

    # 统计总数
    count_result = await db.execute(select(func.count(Response.id)).where(where_clause))
    total = count_result.scalar() or 0

    # 排序
    sort_col = Response.answered_at
    if sort_by == "mastery_score":
        sort_col = Response.mastery_score
    order = desc(sort_col) if sort_desc else sort_col.asc()

    # 分页查询
    result = await db.execute(select(Response).where(where_clause).order_by(order).offset(offset).limit(limit))
    responses = result.scalars().all()

    items = []
    for resp in responses:
        item = await _build_history_item(db, resp)
        if item is not None:
            items.append(item)

    logger.info("查询答题历史: user=%s, total=%d, offset=%d, limit=%d", user_id, total, offset, limit)
    return {"items": items, "total": total, "offset": offset, "limit": limit}


async def get_history_detail(db: AsyncSession, user_id: UUID, response_id: UUID) -> dict | None:
    """获取单条答题记录的详细信息，包含申诉对话。"""
    result = await db.execute(select(Response).where(Response.id == response_id))
    resp = result.scalar_one_or_none()
    if resp is None:
        return None

    # 校验归属权
    session_result = await db.execute(select(Session.user_id).where(Session.id == resp.session_id))
    owner = session_result.scalar_one_or_none()
    if owner != user_id:
        return None

    item = await _build_history_item(db, resp, include_dispute=True)
    return item


async def toggle_bookmark(db: AsyncSession, user_id: UUID, question_id: UUID) -> bool | None:
    """切换题目的收藏状态。

    返回：新的收藏状态（True/False），若题目不存在或无权访问则返回 None。
    """
    # 校验归属权
    result = await db.execute(
        select(Response.id)
        .where(
            Response.question_id == question_id,
            Response.session_id.in_(select(Session.id).where(Session.user_id == user_id)),
        )
        .limit(1)
    )
    if result.scalar_one_or_none() is None:
        return None

    q_result = await db.execute(select(Question).where(Question.id == question_id))
    question = q_result.scalar_one_or_none()
    if question is None:
        return None

    question.is_bookmarked = not question.is_bookmarked
    await db.flush()
    logger.info("用户 %s 切换题目 %s 收藏状态为 %s", user_id, question_id, question.is_bookmarked)
    return question.is_bookmarked


async def _build_history_item(db: AsyncSession, resp: Response, *, include_dispute: bool = False) -> dict | None:
    """将答题记录 ORM 对象构建为历史详情字典。"""
    # 题目信息
    q_result = await db.execute(select(Question).where(Question.id == resp.question_id))
    question = q_result.scalar_one_or_none()
    if question is None:
        return None

    # 知识点标题
    kp_result = await db.execute(select(KnowledgePoint.title).where(KnowledgePoint.id == question.kp_id))
    kp_title = kp_result.scalar_one_or_none() or (question.archive_context or {}).get("kp_title", "未知")

    # 大纲领域
    o_result = await db.execute(select(Outline.domain).where(Outline.id == question.outline_id))
    outline_domain = o_result.scalar_one_or_none() or (question.archive_context or {}).get("outline_domain", "未知")

    # 申诉对话（若需要）
    dispute_messages = []
    if include_dispute:
        d_result = await db.execute(select(Dispute.dialogue_json).where(Dispute.response_id == resp.id))
        dialogue = d_result.scalar_one_or_none()
        if dialogue:
            for msg in dialogue:
                dispute_messages.append(
                    {
                        "role": msg.get("role", ""),
                        "content": msg.get("content", ""),
                    }
                )

    # 去除答案信息后的安全内容（前端展示用）
    safe_content = question_generator.strip_answer_for_frontend(question)

    return {
        "response_id": resp.id,
        "question_id": question.id,
        "kp_id": question.kp_id or (question.archive_context or {}).get("kp_id"),
        "kp_title": kp_title,
        "outline_id": question.outline_id or (question.archive_context or {}).get("outline_id"),
        "outline_domain": outline_domain,
        "question_type": question.type,
        "question_content": safe_content,
        "user_answer": resp.user_answer,
        "standard_answer": question.standard_answer,
        "final_verdict": resp.final_verdict,
        "mastery_score": resp.mastery_score,
        "learning_result": resp.learning_result,
        "ai_grading": resp.ai_grading_json,
        "is_give_up": resp.is_give_up,
        "is_bookmarked": question.is_bookmarked,
        "answered_at": resp.answered_at,
        "dispute_messages": dispute_messages,
    }


# ---------------------------------------------------------------------------
# 知识点近期答题历史上下文(注入语音对话/问一问的 system prompt)
# ---------------------------------------------------------------------------

_REVIEW_CONTEXT_MAX_DIALOGUE_MESSAGES = 8
_REVIEW_CONTEXT_MAX_MESSAGE_CHARS = 300

_VERDICT_LABELS = {
    "ai_correct": "correct",
    "ai_incorrect": "incorrect",
    "gave_up": "gave up",
    "disputed": "verdict disputed",
}


async def build_kp_review_context(
    db: AsyncSession,
    user_id: UUID,
    kp_id: UUID,
    *,
    limit: int = 3,
    exclude_response_id: UUID | None = None,
) -> str:
    """构建知识点近期答题历史文本, 用于注入 system prompt.

    取用户在该知识点最近 `limit` 条答题记录(最新在前), 附带各自的
    问一问对话(不含问候语与跑题回复); 无记录时返回空字符串.

    `exclude_response_id` 用于排除当前题目(问一问场景避免重复).
    """
    where_clause = [Question.kp_id == kp_id, Session.user_id == user_id]
    if exclude_response_id is not None:
        where_clause.append(Response.id != exclude_response_id)

    result = await db.execute(
        select(Response, Question)
        .join(Question, Response.question_id == Question.id)
        .join(Session, Response.session_id == Session.id)
        .where(*where_clause)
        .order_by(Response.answered_at.desc())
        .limit(limit)
    )
    rows = result.all()
    if not rows:
        return ""

    # 批量取问一问记录(同一 response 有多条时只保留最新一条)
    response_ids = [resp.id for resp, _ in rows]
    dispute_map: dict[UUID, list[dict]] = {}
    d_result = await db.execute(
        select(Dispute).where(Dispute.response_id.in_(response_ids)).order_by(Dispute.created_at.desc())
    )
    for dispute in d_result.scalars().all():
        dispute_map.setdefault(dispute.response_id, dispute.dialogue_json or [])

    sections = [
        _format_review_question(index, resp, question, dispute_map.get(resp.id))
        for index, (resp, question) in enumerate(rows, start=1)
    ]

    header = (
        f"## Recent Answers on This Knowledge Point (latest {len(rows)})\n"
        "Below are the practice questions the user most recently answered on this knowledge point. "
        "You may naturally reference this history when it helps the conversation, "
        "but do not recite it unprompted.\n"
    )
    # 首尾换行由返回值自带, 模板中占位符前后无需空行; 无记录时返回空串, 不产生多余空行
    return "\n" + header + "\n".join(sections)


def _format_review_question(index: int, resp: Response, question: Question, dialogue: list[dict] | None) -> str:
    """渲染单条历史答题记录(含问一问对话)为 prompt 文本."""
    verdict = "gave up" if resp.is_give_up else _VERDICT_LABELS.get(resp.final_verdict or "", "pending")
    answered_date = resp.answered_at.date().isoformat() if resp.answered_at else "unknown date"
    content = question.content_json or {}

    lines = [f"### Question {index} ({verdict}, {answered_date})"]
    lines.append(f"Stem: {question_context_text(content)}")
    options = content.get("options") or []
    if options:
        options_text = " | ".join(f"{opt.get('label', '')} {opt.get('text', '')}".strip() for opt in options)
        lines.append(f"Options: {options_text}")
    # 判断题答案注入 prompt 前映射为中文展示值 (模型不见裸 true/false)
    user_answer = format_answer(question.type, question.content_json, resp.user_answer)
    standard_answer = format_answer(question.type, question.content_json, question.standard_answer)
    lines.append(f"User's answer: {user_answer}")
    lines.append(f"Correct answer: {standard_answer}")

    dialogue_lines = format_review_dialogue(dialogue)
    if dialogue_lines:
        lines.append("Follow-up discussion:")
        lines.extend(dialogue_lines)

    return "\n".join(lines) + "\n"


def format_review_dialogue(
    dialogue: list[dict] | None,
    *,
    max_msgs: int | None = _REVIEW_CONTEXT_MAX_DIALOGUE_MESSAGES,
    max_chars: int = _REVIEW_CONTEXT_MAX_MESSAGE_CHARS,
) -> list[str]:
    """提取问一问对话: 去掉问候语(第一条用户消息之前的内容), 跳过跑题回复, 截断过长内容.

    max_msgs=None 表示不限条数(问一问单项摘要需要完整对话)。
    """
    if not dialogue:
        return []
    # 第一条用户消息之前的内容视为问候语, 全部丢弃
    start = next((i for i, msg in enumerate(dialogue) if msg.get("role") == "user"), None)
    if start is None:
        return []
    lines: list[str] = []
    for msg in dialogue[start:]:
        if msg.get("off_topic"):
            continue
        speaker = "User" if msg.get("role") == "user" else "Assistant"
        text = (msg.get("content") or "").strip()
        if not text:
            continue
        if len(text) > max_chars:
            text = text[:max_chars] + "..."
        lines.append(f"{speaker}: {text}")
    return lines if max_msgs is None else lines[-max_msgs:]
