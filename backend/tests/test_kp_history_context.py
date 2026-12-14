"""知识点近期答题历史上下文 (build_kp_review_context) 测试。

纯数据库测试, 无 AI 调用; 数据直接用 ORM 创建, 测试前后自底向上清理。
"""

from datetime import timedelta
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from app.core.clock import now as clock_now
from app.core.database import async_session_factory, engine
from app.models.dispute import Dispute
from app.models.knowledge_point import KnowledgePoint
from app.models.outline import Outline
from app.models.plan import Plan
from app.models.question import Question
from app.models.response import Response
from app.models.session import Session
from app.models.user import User
from app.services.history import build_kp_review_context
from sqlalchemy import delete, select

_TEST_USERNAME = "kp_ctx_test_user"


async def _purge_test_data() -> None:
    """自底向上删除测试用户及其全部关联数据。"""
    async with async_session_factory() as db:
        user_result = await db.execute(select(User).where(User.username == _TEST_USERNAME))
        user = user_result.scalar_one_or_none()
        if user is not None:
            outline_ids = select(Outline.id).where(Outline.user_id == user.id)
            question_ids = select(Question.id).where(Question.outline_id.in_(outline_ids))
            response_ids = select(Response.id).where(Response.question_id.in_(question_ids))
            await db.execute(delete(Dispute).where(Dispute.response_id.in_(response_ids)))
            await db.execute(delete(Response).where(Response.id.in_(response_ids)))
            await db.execute(delete(Question).where(Question.id.in_(question_ids)))
            await db.execute(delete(KnowledgePoint).where(KnowledgePoint.outline_id.in_(outline_ids)))
            await db.execute(delete(Session).where(Session.user_id == user.id))
            await db.execute(delete(Plan).where(Plan.user_id == user.id))
            await db.execute(delete(Outline).where(Outline.user_id == user.id))
            await db.execute(delete(User).where(User.id == user.id))
        await db.commit()


@pytest_asyncio.fixture(autouse=True)
async def _clean_test_data():
    """每个测试前清理残留数据, 测试后清理并释放连接池。"""
    await _purge_test_data()
    yield
    await _purge_test_data()
    await engine.dispose()


def _stem(n: int) -> str:
    return f"题目{n}的题干"


@pytest_asyncio.fixture
async def seeded() -> dict:
    """创建测试数据: 1 用户 + 1 大纲 + 3 知识点; KP-A 下 4 题(最新 3 题被选中), KP-B 下 1 题。

    R4(最新, 答对) / R3(答错) / R2(放弃, 带问一问对话) / R1(最早, 答对)。
    """
    async with async_session_factory() as db:
        user = User(password_hash="disabled-test-account", id=uuid4(), username=_TEST_USERNAME, nickname="上下文测试")
        db.add(user)
        await db.flush()

        outline = Outline(id=uuid4(), user_id=user.id, domain="测试领域")
        db.add(outline)
        await db.flush()

        kp_a = KnowledgePoint(
            id=uuid4(), outline_id=outline.id, title="知识点A", description="描述A", chapter_index=1, order_index=1
        )
        kp_b = KnowledgePoint(
            id=uuid4(), outline_id=outline.id, title="知识点B", description="描述B", chapter_index=1, order_index=2
        )
        kp_c = KnowledgePoint(
            id=uuid4(), outline_id=outline.id, title="知识点C", description="描述C", chapter_index=1, order_index=3
        )
        db.add_all([kp_a, kp_b, kp_c])
        await db.flush()

        plan = Plan(id=uuid4(), outline_id=outline.id, user_id=user.id, daily_minutes=30)
        db.add(plan)
        await db.flush()

        session = Session(id=uuid4(), plan_id=plan.id, user_id=user.id, kp_queue=[])
        db.add(session)
        await db.flush()

        # KP-A 下 4 题 + 答题记录, answered_at 从早到晚: R1 < R2 < R3 < R4
        base_time = clock_now()
        specs = [
            (1, "ai_correct", False, 4),
            (2, "gave_up", True, 3),
            (3, "ai_incorrect", False, 2),
            (4, "ai_correct", False, 1),
        ]
        response_ids: dict[int, UUID] = {}
        for n, verdict, is_give_up, hours_ago in specs:
            question = Question(
                id=uuid4(),
                outline_id=outline.id,
                kp_id=kp_a.id,
                type="choice_single",
                content_json={
                    "stem": _stem(n),
                    "options": [
                        {"label": "A", "text": f"选项A{n}"},
                        {"label": "B", "text": f"选项B{n}"},
                    ],
                },
                standard_answer="A",
                explanation_status="ready",
            )
            db.add(question)
            await db.flush()
            response = Response(
                id=uuid4(),
                question_id=question.id,
                session_id=session.id,
                user_answer="" if is_give_up else "A",
                final_verdict=verdict,
                is_give_up=is_give_up,
                answered_at=base_time - timedelta(hours=hours_ago),
            )
            db.add(response)
            await db.flush()
            response_ids[n] = response.id

        # R2 带问一问对话: [问候语, user, ai, user(跑题), ai(跑题标记)]
        long_reply = "详细" * 200  # 超过 300 字, 应被截断
        dispute = Dispute(
            id=uuid4(),
            response_id=response_ids[2],
            dialogue_json=[
                {"role": "ai", "content": "你好! 这是问候语", "timestamp": base_time.isoformat()},
                {"role": "user", "content": "为什么答案是A?", "timestamp": base_time.isoformat()},
                {"role": "ai", "content": long_reply, "timestamp": base_time.isoformat()},
                {"role": "user", "content": "聊点别的吧", "timestamp": base_time.isoformat()},
                {
                    "role": "ai",
                    "content": "这条消息与当前话题无关",
                    "timestamp": base_time.isoformat(),
                    "off_topic": True,
                },
            ],
        )
        db.add(dispute)

        # KP-B 下 1 题, 用于验证知识点过滤
        question_b = Question(
            id=uuid4(),
            outline_id=outline.id,
            kp_id=kp_b.id,
            type="choice_single",
            content_json={"stem": "知识点B的题干", "options": [], "correct_answer": "A"},
            standard_answer="B答案",
            explanation_status="ready",
        )
        db.add(question_b)
        await db.flush()
        db.add(
            Response(
                id=uuid4(),
                question_id=question_b.id,
                session_id=session.id,
                user_answer="A",
                final_verdict="ai_correct",
                answered_at=base_time,
            )
        )
        await db.commit()

        return {
            "user_id": user.id,
            "kp_a_id": kp_a.id,
            "kp_b_id": kp_b.id,
            "kp_c_id": kp_c.id,
            "response_ids": response_ids,
        }


@pytest.mark.asyncio
async def test_latest_three_newest_first(seeded: dict) -> None:
    """只返回目标知识点最近 3 条记录, 最新在前, 不混入其他知识点。"""
    async with async_session_factory() as db:
        ctx = await build_kp_review_context(db, seeded["user_id"], seeded["kp_a_id"])

    # R4/R3/R2 入选且最新在前, R1(最早) 落选
    assert ctx.index(_stem(4)) < ctx.index(_stem(3)) < ctx.index(_stem(2))
    assert _stem(1) not in ctx
    assert "知识点B的题干" not in ctx

    # 判定标签
    assert "### Question 1 (correct," in ctx
    assert "### Question 2 (incorrect," in ctx
    assert "### Question 3 (gave up," in ctx

    # 题目内容字段
    assert "User's answer: A" in ctx
    assert "Correct answer: A. 选项A4" in ctx
    assert "Options: A 选项A4 | B 选项B4" in ctx


@pytest.mark.asyncio
async def test_dispute_dialogue_excludes_greeting_and_off_topic(seeded: dict) -> None:
    """问一问对话注入时去掉问候语、跳过跑题回复, 超长内容截断。"""
    async with async_session_factory() as db:
        ctx = await build_kp_review_context(db, seeded["user_id"], seeded["kp_a_id"])

    assert "你好! 这是问候语" not in ctx
    assert "Follow-up discussion:" in ctx
    assert "User: 为什么答案是A?" in ctx
    # 跑题的用户消息保留, 跑题的 AI 回复被跳过
    assert "User: 聊点别的吧" in ctx
    assert "这条消息与当前话题无关" not in ctx
    # 超长回复被截断为 300 字 + 省略号
    assert "详细" * 150 + "..." in ctx
    assert "详细" * 151 not in ctx


@pytest.mark.asyncio
async def test_exclude_response_id(seeded: dict) -> None:
    """exclude_response_id 排除当前题目(问一问场景)。"""
    async with async_session_factory() as db:
        ctx = await build_kp_review_context(
            db, seeded["user_id"], seeded["kp_a_id"], exclude_response_id=seeded["response_ids"][4]
        )

    assert _stem(4) not in ctx
    assert _stem(3) in ctx
    assert _stem(1) in ctx  # R4 被排除后, R1 递补入选


@pytest.mark.asyncio
async def test_empty_for_kp_without_responses(seeded: dict) -> None:
    """无答题记录的知识点返回空字符串。"""
    async with async_session_factory() as db:
        assert await build_kp_review_context(db, seeded["user_id"], seeded["kp_c_id"]) == ""
        assert "## Recent Answers" in await build_kp_review_context(db, seeded["user_id"], seeded["kp_b_id"])
