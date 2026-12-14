"""会话小结生成服务。

以 fire-and-forget 方式异步生成 AI 学习小结,
使用独立 DB session, 遵循 question_generator.py 的解析生成模式。
"""

import asyncio
import json
import logging
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.dispute import Dispute
from app.models.knowledge_point import KnowledgePoint
from app.models.outline import Outline
from app.models.plan import Plan
from app.models.question import Question
from app.models.response import Response
from app.models.session import Session
from app.prompts.summary_prompts import (
    ASK_SECTION,
    PREVIOUS_SESSION_SECTION,
    SESSION_SUMMARY_SYSTEM_PROMPT,
)
from app.schemas.ai_response import SessionSummaryAIResponse
from app.services.ai_call import resolve_and_call_ai_json
from app.services.task_guard import worker_action
from app.utils.question_answers import format_answer
from app.utils.question_content import question_context_text

logger = logging.getLogger(__name__)

_background_tasks: set[asyncio.Task] = set()

# 槽位字数上限 (与 prompt 约束一致, 服务端兜底截断)
_SLOT_LIMITS = {"overall": 40, "highlight": 30, "suggestion": 30}
_SLOT_LABELS = (("总评", "overall"), ("亮点", "highlight"), ("建议", "suggestion"))


def render_summary_content(content: str | None) -> str:
    """把存储的小结正文渲染成可读文本 (供注入其他 AI prompt 使用)。

    新版正文为 JSON 槽位字符串 (overall/highlight/suggestion), 渲染为带标签的行;
    旧版数据 (Markdown) 或解析失败的内容原样返回。
    """
    if not content:
        return ""
    text = content.strip()
    if text.startswith("{"):
        try:
            data = json.loads(text)
        except (ValueError, TypeError):
            return text
        if isinstance(data, dict):
            lines = []
            for label, key in _SLOT_LABELS:
                value = str(data.get(key) or "").strip()
                if value:
                    lines.append(f"{label}: {value}")
            if lines:
                return "\n".join(lines)
    return text


_session_summary_tasks: dict[UUID, asyncio.Task] = {}


def schedule_summary_generation(session_id: UUID, user_id: UUID) -> None:
    """以 fire-and-forget 方式启动会话小结的后台生成任务。"""
    active = _session_summary_tasks.get(session_id)
    if active is not None and not active.done():
        return
    task = asyncio.create_task(_run_summary_generation(session_id, user_id))
    _session_summary_tasks[session_id] = task
    task.add_done_callback(
        lambda done: (
            _session_summary_tasks.pop(session_id, None) if _session_summary_tasks.get(session_id) is done else None
        )
    )
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)


async def _gather_session_context(db: AsyncSession, session: Session) -> dict:
    """收集 AI 小结所需的全部上下文数据。"""
    # 加载所有答题记录 + 题目 + 知识点
    result = await db.execute(
        select(Response, Question, KnowledgePoint)
        .join(Question, Response.question_id == Question.id)
        .join(KnowledgePoint, Question.kp_id == KnowledgePoint.id)
        .where(Response.session_id == session.id)
        .order_by(Response.answered_at)
    )
    rows = result.all()

    question_details = []
    for resp, question, kp in rows:
        content = question.content_json or {}
        question_details.append(
            {
                "kp_title": kp.title,
                "stem": question_context_text(content)[:700],
                "user_answer": format_answer(question.type, question.content_json, resp.user_answer),
                "correct_answer": format_answer(question.type, question.content_json, question.standard_answer),
                "question_type": question.type,
                "is_correct": resp.final_verdict == "ai_correct",
                "mastery_score": resp.mastery_score,
                "learning_result": resp.learning_result,
                "duration": resp.answer_duration_seconds,
                "is_give_up": resp.is_give_up,
            }
        )

    # "问一下"对话记录
    response_ids = [r.id for r, _, _ in rows]
    # 构建 question_id -> kp_title 映射
    qid_to_kp_title = {q.id: kp.title for _, q, kp in rows}
    disputes = []
    if response_ids:
        d_result = await db.execute(
            select(Dispute, Response.question_id)
            .join(Response, Dispute.response_id == Response.id)
            .where(Dispute.response_id.in_(response_ids))
        )
        for dispute, q_id in d_result.all():
            disputes.append(
                {
                    "kp_title": qid_to_kp_title.get(q_id, ""),
                    "dialogue": dispute.dialogue_json or [],
                }
            )

    # 同一 plan 上一次已完成且有小结的会话
    prev_result = await db.execute(
        select(Session)
        .where(
            Session.user_id == session.user_id,
            Session.plan_id == session.plan_id,
            Session.ended_at < (session.ended_at or session.started_at),
            Session.status == "completed",
            Session.id != session.id,
            Session.summary_status == "ready",
            Session.summary_content.isnot(None),
        )
        .order_by(Session.ended_at.desc(), Session.id)
        .limit(1)
    )
    prev_session = prev_result.scalar_one_or_none()

    # Plan + Outline
    plan_result = await db.execute(select(Plan).where(Plan.id == session.plan_id))
    plan = plan_result.scalar_one_or_none()
    outline = None
    if plan:
        o_result = await db.execute(select(Outline).where(Outline.id == plan.outline_id))
        outline = o_result.scalar_one_or_none()

    # 统计数据
    total = len(question_details)
    correct = sum(1 for d in question_details if d["is_correct"])
    mastery_scores = [d["mastery_score"] for d in question_details if d["mastery_score"] is not None]
    durations = [d["duration"] for d in question_details if d["duration"] is not None]

    return {
        "outline_domain": outline.domain if outline else "未知",
        "unanswered_count": max(0, len(session.kp_queue or []) - total),
        "total": total,
        "correct": correct,
        "correct_rate": round(correct / total * 100, 1) if total else 0,
        "avg_mastery": round(sum(mastery_scores) / len(mastery_scores), 1) if mastery_scores else None,
        "avg_duration": round(sum(durations) / len(durations), 1) if durations else None,
        "question_details": question_details,
        "disputes": disputes,
        "prev_summary": render_summary_content(prev_session.summary_content) if prev_session else None,
        "prev_session_date": (
            prev_session.ended_at.strftime("%Y-%m-%d %H:%M") if prev_session and prev_session.ended_at else None
        ),
    }


def _build_prompt(ctx: dict) -> str:
    """根据上下文构建 AI prompt 文本。"""
    # 逐题详情文本
    details_lines = []
    for i, d in enumerate(ctx["question_details"], 1):
        verdict = "v" if d["is_correct"] else "x"
        duration_str = f"{d['duration']:.0f}s" if d["duration"] else "-"
        mastery_str = (d.get("learning_result") or {}).get("stage_label", "未验证")
        give_up = " [放弃]" if d["is_give_up"] else ""
        # 判断题答案注入 prompt 前映射为中文展示值 (模型不见裸 true/false)
        user_answer = d["user_answer"]
        correct_answer = d["correct_answer"]
        details_lines.append(
            f"{i}. [{d['kp_title']}] {d['stem']}\n"
            f"   答案: {user_answer}{give_up} | 正确: {correct_answer} | "
            f"{verdict} | 学习阶段: {mastery_str} | 用时: {duration_str}"
        )
    question_details_text = "\n".join(details_lines) if details_lines else "(无答题记录)"

    # "问一下"对话记录
    ask_section = ""
    if ctx["disputes"]:
        ask_lines = []
        for d in ctx["disputes"]:
            msgs = d.get("dialogue", [])
            dialogue_text = "; ".join(
                f"{m.get('role', '?')}: {m.get('content', '')[:80]}"
                for m in msgs[:4]  # 取前 4 条
            )
            ask_lines.append(f"- [{d['kp_title']}]: {dialogue_text}")
        ask_section = ASK_SECTION.format(ask_details="\n".join(ask_lines))

    # 上次学习小结
    previous_session_section = ""
    if ctx["prev_summary"] and ctx["prev_session_date"]:
        previous_session_section = PREVIOUS_SESSION_SECTION.format(
            prev_date=ctx["prev_session_date"],
            prev_content=ctx["prev_summary"],
        )

    avg_mastery_str = f"{ctx['avg_mastery']}" if ctx["avg_mastery"] is not None else "暂无数据"
    avg_duration_str = f"{ctx['avg_duration']}秒" if ctx["avg_duration"] is not None else "暂无数据"

    return SESSION_SUMMARY_SYSTEM_PROMPT.format(
        domain=ctx["outline_domain"],
        total=ctx["total"],
        correct=ctx["correct"],
        correct_rate=ctx["correct_rate"],
        avg_mastery=avg_mastery_str,
        avg_duration=avg_duration_str,
        question_details_text=question_details_text,
        ask_section=ask_section,
        previous_session_section=previous_session_section,
    )


async def request_session_summary(db: AsyncSession, session: Session, *, retry_failed: bool = False) -> None:
    """用条件更新认领请求；并发旧页面不能把已经就绪的小结覆盖回 pending。"""
    eligible = Session.summary_status.is_(None)
    if retry_failed:
        eligible = eligible | (Session.summary_status == "failed")
    queued = await db.scalar(
        update(Session)
        .where(Session.id == session.id, Session.status == "completed", eligible)
        .values(summary_status="pending")
        .returning(Session.id)
    )
    await db.commit()
    if queued:
        schedule_summary_generation(session.id, session.user_id)
    else:
        await db.refresh(session)


async def recover_session_summaries(db: AsyncSession) -> None:
    """启动及定期恢复已提交的生成请求；执行锁随工作进程断开自动释放。"""
    rows = (
        await db.execute(
            select(Session.id, Session.user_id)
            .where(Session.status == "completed", Session.summary_status.in_(("pending", "generating")))
            .order_by(Session.updated_at, Session.id)
            .limit(32)
        )
    ).all()
    await db.commit()
    for session_id, user_id in rows:
        schedule_summary_generation(session_id, user_id)


@worker_action("session-summary")
async def _run_summary_generation(session_id: UUID, user_id: UUID) -> None:
    """后台任务: 为会话生成 AI 小结并写入数据库。

    在请求提交后读取会话；与恢复任务共用跨进程执行锁。
    """
    from app.core.database import async_session_factory

    async with async_session_factory() as db:
        session = await db.get(Session, session_id)
        if (
            session is None
            or session.user_id != user_id
            or session.status != "completed"
            or session.summary_status not in ("pending", "generating")
        ):
            return

        try:
            session.summary_status = "generating"
            await db.commit()

            ctx = await _gather_session_context(db, session)
            prompt = (
                f"本轮另有 {ctx['unanswered_count']} 题未答。以下统计仅来自实际作答，"
                "未答不代表答错或掌握不足，不得对未答知识点作能力推断。\n" + _build_prompt(ctx)
            )
            if not ctx["total"]:
                from app.core.clock import now as clock_now

                session.summary_content = json.dumps(
                    {"overall": "本轮未作答，暂无评估结果。", "highlight": "", "suggestion": "下次可继续练习未答题。"},
                    ensure_ascii=False,
                )
                session.summary_status = "ready"
                session.summary_generated_at = clock_now()
                await db.commit()
                return

            result = await resolve_and_call_ai_json(
                db=db,
                user_id=user_id,
                function_point="session_summary",
                messages=[{"role": "system", "content": prompt}],
                schema=SessionSummaryAIResponse,
                temperature=0.4,
                max_tokens=300,
            )

            # 槽位字数服务端兜底截断 (prompt 已约束, 超长时宁可截断也不整体失败)
            slots = {key: getattr(result, key).strip()[:limit] for key, limit in _SLOT_LIMITS.items()}
            if not slots["overall"]:
                raise ValueError("AI 小结 overall 槽位为空")

            from app.core.clock import now as clock_now

            session.summary_content = json.dumps(slots, ensure_ascii=False)
            session.summary_status = "ready"
            session.summary_generated_at = clock_now()
            await db.commit()
            logger.info("小结生成完成: session=%s", session_id)
        except Exception:
            logger.exception("小结生成失败: session=%s", session_id)
            try:
                await db.rollback()
                s_result = await db.execute(select(Session).where(Session.id == session_id))
                session = s_result.scalar_one_or_none()
                if session is not None:
                    session.summary_status = "failed"
                    await db.commit()
            except Exception:
                logger.exception("小结生成失败后的状态更新也失败: session=%s", session_id)


async def get_session_detail_summary(db: AsyncSession, session: Session) -> dict:
    """获取会话的详细摘要(含逐题详情和用时)。"""
    outline_id = await db.scalar(select(Plan.outline_id).where(Plan.id == session.plan_id)) if session.plan_id else None
    # 加载所有答题记录 + 题目 + 知识点
    result = await db.execute(
        select(Response, Question, KnowledgePoint)
        .join(Question, Response.question_id == Question.id)
        .join(KnowledgePoint, Question.kp_id == KnowledgePoint.id)
        .where(Response.session_id == session.id)
        .order_by(Response.answered_at)
    )
    rows = result.all()

    question_details = []
    mastered_kps = []
    weak_kps = []
    mastery_scores = []

    for resp, question, kp in rows:
        content = question.content_json or {}
        is_correct = resp.final_verdict == "ai_correct"
        question_details.append(
            {
                "question_id": question.id,
                "kp_title": kp.title,
                "stem": content.get("stem", "")[:100],
                "user_answer": format_answer(question.type, question.content_json, resp.user_answer),
                "correct_answer": format_answer(question.type, question.content_json, question.standard_answer),
                "is_correct": is_correct,
                "mastery_score": resp.mastery_score,
                "learning_result": resp.learning_result,
                "answer_duration_seconds": resp.answer_duration_seconds,
            }
        )
        if resp.mastery_score is not None:
            mastery_scores.append(resp.mastery_score)

    stages = {kp.title: (resp.learning_result or {}).get("stage") for resp, _, kp in rows}
    mastered_kps = [title for title, stage in stages.items() if stage == "stable"]
    weak_kps = [title for title, stage in stages.items() if stage == "relearning"]

    total = len(question_details)
    correct = sum(1 for d in question_details if d["is_correct"])

    return {
        "outline_id": outline_id,
        "unanswered_count": max(0, len(session.kp_queue or []) - total),
        "total_answered": total,
        "correct_count": correct,
        "correct_rate": round(correct / total * 100, 1) if total else 0,
        "avg_mastery_score": round(sum(mastery_scores) / len(mastery_scores), 1) if mastery_scores else None,
        "mastered_kps": mastered_kps,
        "weak_kps": weak_kps,
        "question_details": question_details,
    }
