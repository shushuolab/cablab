"""学员背景上下文服务 (lesson_learner_context) 测试。

纯数据库测试, 无 AI 调用; 数据直接用 ORM 创建, 测试前后自底向上清理。
覆盖: 答题历史 / 问一问 / 已收听课堂三个工具函数 + 大纲摘要块。
"""

from datetime import date, timedelta
from uuid import uuid4

import pytest
import pytest_asyncio
from app.core.clock import now as clock_now
from app.core.database import async_session_factory, engine
from app.models.dispute import Dispute
from app.models.easy_lesson import EasyLesson
from app.models.knowledge_point import KnowledgePoint
from app.models.outline import Outline
from app.models.plan import Plan
from app.models.question import Question
from app.models.response import Response
from app.models.session import Session
from app.models.user import User
from app.models.voice_chat import VoiceChatMessage, VoiceChatSession
from app.services.lesson_learner_context import (
    _admit_within_cap,
    _truncate,
    build_learner_summary_block,
    get_answer_history_text,
    get_followup_chats_text,
    get_listened_lessons_text,
    list_voice_chats_text,
    read_lesson_script_text,
    read_voice_chat_transcript_text,
)
from sqlalchemy import delete, select

_TEST_USERNAME = "learner_ctx_test_user"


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
            await db.execute(delete(EasyLesson).where(EasyLesson.user_id == user.id))
            vc_ids = select(VoiceChatSession.id).where(VoiceChatSession.user_id == user.id)
            await db.execute(delete(VoiceChatMessage).where(VoiceChatMessage.session_id.in_(vc_ids)))
            await db.execute(delete(VoiceChatSession).where(VoiceChatSession.user_id == user.id))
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
    return f"题干{n}号"


async def _add_question_with_response(
    db,
    *,
    outline_id,
    kp_id,
    session_id,
    n: int,
    verdict: str,
    is_give_up: bool,
    hours_ago: int,
    stem: str | None = None,
    mastery: float = 60.0,
) -> "Response":
    """创建一道单选题 + 一条答题记录, 返回 Response。"""
    question = Question(
        id=uuid4(),
        outline_id=outline_id,
        kp_id=kp_id,
        type="choice_single",
        content_json={
            "stem": stem if stem is not None else _stem(n),
            "options": [
                {"label": "A", "text": f"标准答案{n}"},
                {"label": "B", "text": f"选项B{n}"},
            ],
            "correct_answer": "A",
        },
        standard_answer="A",
        explanation_status="ready",
    )
    db.add(question)
    await db.flush()
    resp = Response(
        id=uuid4(),
        question_id=question.id,
        session_id=session_id,
        user_answer="" if is_give_up else "A",
        final_verdict=verdict,
        is_give_up=is_give_up,
        mastery_score=mastery,
        answered_at=clock_now() - timedelta(hours=hours_ago),
    )
    db.add(resp)
    await db.flush()
    return resp


@pytest_asyncio.fixture
async def seeded() -> dict:
    """测试数据:

    - KP-A: 7 条答题 (最新 6 条入选工具输出, R1 最早前出局),
      R7 带长题干(截断测试) + 问一问(问候语/跑题/长消息),
      R6 带两条问一问(去重测试, 仅最新保留)
    - KP-B: 1 条答题 + 1 条问一问 + 1 节已收听课堂 (过滤测试)
    - KP-C: 空知识点 (兜底文案测试)
    - KP-A 轻松一课: L1/L2 ready+已收听, L3 ready 未收听, L4 preparing
    """
    async with async_session_factory() as db:
        user = User(
            password_hash="disabled-test-account", id=uuid4(), username=_TEST_USERNAME, nickname="学员上下文测试"
        )
        db.add(user)
        await db.flush()

        outline = Outline(id=uuid4(), user_id=user.id, domain="测试领域")
        db.add(outline)
        await db.flush()

        kps = {}
        for i, name in enumerate(["KP-A", "KP-B", "KP-C"], start=1):
            kp = KnowledgePoint(
                id=uuid4(), outline_id=outline.id, title=name, description=f"{name}描述", chapter_index=1, order_index=i
            )
            db.add(kp)
            kps[name] = kp
        await db.flush()

        plan = Plan(id=uuid4(), outline_id=outline.id, user_id=user.id, daily_minutes=30)
        db.add(plan)
        await db.flush()
        session = Session(id=uuid4(), plan_id=plan.id, user_id=user.id, kp_queue=[])
        db.add(session)
        await db.flush()

        base_time = clock_now()

        # KP-A: R1(最早) ... R7(最新)
        # 判定分布: 正确4 / 错误2 / 放弃1, 近 7 题正确率 4/6 = 67%
        specs = [
            (1, "ai_correct", False, 7),
            (2, "ai_incorrect", False, 6),
            (3, "gave_up", True, 5),
            (4, "ai_correct", False, 4),
            (5, "ai_correct", False, 3),
            (6, "ai_incorrect", False, 2),
            (7, "ai_correct", False, 1),
        ]
        responses: dict[int, Response] = {}
        for n, verdict, is_give_up, hours_ago in specs:
            stem = "超长题干" * 31 if n == 7 else None  # 124 字, 触发 120 字截断
            responses[n] = await _add_question_with_response(
                db,
                outline_id=outline.id,
                kp_id=kps["KP-A"].id,
                session_id=session.id,
                n=n,
                verdict=verdict,
                is_give_up=is_give_up,
                hours_ago=hours_ago,
                stem=stem,
            )

        # R7 的问一问: 问候语 + 用户提问 + 超长 AI 回复 + 跑题内容
        long_reply = "详细" * 200  # 400 字, 应截断为 120 字 + 省略号
        db.add(
            Dispute(
                id=uuid4(),
                response_id=responses[7].id,
                created_at=base_time - timedelta(hours=1),
                dialogue_json=[
                    {"role": "ai", "content": "你好, 这是问候语", "timestamp": base_time.isoformat()},
                    {"role": "user", "content": "为什么不能选B?", "timestamp": base_time.isoformat()},
                    {"role": "ai", "content": long_reply, "timestamp": base_time.isoformat()},
                    {"role": "user", "content": "聊点别的吧", "timestamp": base_time.isoformat()},
                    {
                        "role": "ai",
                        "content": "这条与话题无关",
                        "timestamp": base_time.isoformat(),
                        "off_topic": True,
                    },
                ],
            )
        )
        # R6 的两条问一问: 只保留最新一条
        db.add(
            Dispute(
                id=uuid4(),
                response_id=responses[6].id,
                created_at=base_time - timedelta(hours=4),
                dialogue_json=[
                    {"role": "user", "content": "旧的追问内容", "timestamp": base_time.isoformat()},
                ],
            )
        )
        db.add(
            Dispute(
                id=uuid4(),
                response_id=responses[6].id,
                created_at=base_time - timedelta(hours=3),
                dialogue_json=[
                    {"role": "user", "content": "新的追问内容", "timestamp": base_time.isoformat()},
                ],
            )
        )

        # KP-B 的答题 + 问一问 (过滤测试: 不应出现在 KP-A 的工具输出)
        resp_b = await _add_question_with_response(
            db,
            outline_id=outline.id,
            kp_id=kps["KP-B"].id,
            session_id=session.id,
            n=100,
            verdict="ai_correct",
            is_give_up=False,
            hours_ago=1,
        )
        db.add(
            Dispute(
                id=uuid4(),
                response_id=resp_b.id,
                created_at=base_time - timedelta(hours=1),
                dialogue_json=[{"role": "user", "content": "知识点B的追问", "timestamp": base_time.isoformat()}],
            )
        )

        # KP-A 轻松一课: 两节已收听 + 一节未收听 + 一节准备中
        long_script = "开场白内容" * 30  # 150 字, 摘要应截断为 80 字 + 省略号
        lesson_specs = [
            ("L1", "ready", base_time - timedelta(days=3), date(2026, 8, 20), long_script, 600, 2100),
            ("L2", "ready", base_time - timedelta(days=1), date(2026, 8, 25), long_script, 300, 1050),
            ("L3", "ready", None, date(2026, 8, 26), long_script, 300, 1050),
            ("L4", "preparing", None, date(2026, 8, 27), None, None, None),
        ]
        for _, status, listened_at, lesson_date, script, duration, words in lesson_specs:
            db.add(
                EasyLesson(
                    id=uuid4(),
                    user_id=user.id,
                    outline_id=outline.id,
                    kp_id=kps["KP-A"].id,
                    status=status,
                    script_text=script,
                    word_count=words,
                    duration_seconds=duration,
                    listened_at=listened_at,
                    lesson_date=lesson_date,
                )
            )
        # KP-B 已收听课堂 (过滤测试)
        db.add(
            EasyLesson(
                id=uuid4(),
                user_id=user.id,
                outline_id=outline.id,
                kp_id=kps["KP-B"].id,
                status="ready",
                script_text="知识点B的课堂开头",
                word_count=500,
                duration_seconds=90,
                listened_at=base_time - timedelta(days=2),
                lesson_date=date(2026, 8, 24),
            )
        )
        await db.commit()

        return {
            "user_id": user.id,
            "outline_id": outline.id,
            "kp_a": kps["KP-A"].id,
            "kp_b": kps["KP-B"].id,
            "kp_c": kps["KP-C"].id,
        }


# --- 答题历史 ---


@pytest.mark.asyncio
async def test_answer_history_latest_six_newest_first(seeded: dict) -> None:
    """只返回最近 6 条, 最新在前, 不混入其他知识点。"""
    async with async_session_factory() as db:
        text = await get_answer_history_text(db, seeded["user_id"], seeded["kp_a"])

    # R7..R2 入选且最新在前, R1 被 limit 排除 (R7 题干为超长题干)
    assert text.index("超长题干") < text.index(_stem(6)) < text.index(_stem(5)) < text.index(_stem(2))
    assert _stem(1) not in text
    # KP-B 题目不混入
    assert _stem(100) not in text
    # 判定标签
    assert "verdict=correct" in text
    assert "verdict=incorrect" in text
    assert "verdict=gave up" in text
    # 答案字段
    assert "学员答案: (放弃)" in text
    assert "标准答案7" in text
    assert "<learner_answer_history>" in text


@pytest.mark.asyncio
async def test_answer_history_truncates_long_stem(seeded: dict) -> None:
    """超长题干截断为 120 字 + 省略号。"""
    async with async_session_factory() as db:
        text = await get_answer_history_text(db, seeded["user_id"], seeded["kp_a"])

    assert "超长题干" * 30 + "..." in text
    assert "超长题干" * 31 not in text


@pytest.mark.asyncio
async def test_answer_history_empty_fallback(seeded: dict) -> None:
    """无答题记录的知识点返回兜底文案。"""
    async with async_session_factory() as db:
        assert await get_answer_history_text(db, seeded["user_id"], seeded["kp_c"]) == "(该知识点暂无答题记录)"


# --- 问一问记录 ---


@pytest.mark.asyncio
async def test_followup_chats_dedupe_and_filter(seeded: dict) -> None:
    """同一题只保留最新问一问; 去问候语/跑题; 不混入其他知识点。"""
    async with async_session_factory() as db:
        text = await get_followup_chats_text(db, seeded["user_id"], seeded["kp_a"])

    assert "新的追问内容" in text
    assert "旧的追问内容" not in text  # 同题旧问一问被去重
    assert "你好, 这是问候语" not in text  # 问候语被去掉
    assert "这条与话题无关" not in text  # 跑题回复被跳过
    assert "User: 聊点别的吧" in text  # 跑题的用户消息保留
    assert "知识点B的追问" not in text  # KP-B 被过滤
    assert "<learner_followup_chats>" in text


@pytest.mark.asyncio
async def test_followup_chats_truncate_long_message(seeded: dict) -> None:
    """超长对话消息截断为 120 字 + 省略号。"""
    async with async_session_factory() as db:
        text = await get_followup_chats_text(db, seeded["user_id"], seeded["kp_a"])

    assert "详细" * 60 + "..." in text
    assert "详细" * 61 not in text


@pytest.mark.asyncio
async def test_followup_chats_empty_fallback(seeded: dict) -> None:
    async with async_session_factory() as db:
        assert await get_followup_chats_text(db, seeded["user_id"], seeded["kp_c"]) == "(该知识点暂无问一问记录)"


# --- 已收听课堂 ---


@pytest.mark.asyncio
async def test_listened_lessons_only_ready_and_listened(seeded: dict) -> None:
    """只列 ready 且已收听的课堂, 最新在前, 不混入其他知识点。"""
    async with async_session_factory() as db:
        text = await get_listened_lessons_text(db, seeded["user_id"], seeded["kp_a"])

    # L2(较新) 在 L1(较旧) 前; L3 未收听 / L4 准备中均排除
    assert text.index("2026-08-25") < text.index("2026-08-20")
    assert "2026-08-26" not in text
    assert "2026-08-27" not in text
    # KP-B 课堂被过滤
    assert "知识点B的课堂开头" not in text
    # 时长与字数
    assert "约 10 分钟" in text  # L1: 600s
    assert "约 5 分钟" in text  # L2: 300s
    assert "(2100 字)" in text


@pytest.mark.asyncio
async def test_listened_lessons_excerpt_truncated(seeded: dict) -> None:
    """开头摘要截断为 80 字 + 省略号。"""
    async with async_session_factory() as db:
        text = await get_listened_lessons_text(db, seeded["user_id"], seeded["kp_a"])

    assert "开场白内容" * 16 + "..." in text
    assert "开场白内容" * 17 not in text


@pytest.mark.asyncio
async def test_listened_lessons_empty_fallback(seeded: dict) -> None:
    async with async_session_factory() as db:
        assert (
            await get_listened_lessons_text(db, seeded["user_id"], seeded["kp_c"]) == "(该知识点暂无已收听的轻松一课)"
        )


# --- 大纲摘要块 ---


@pytest.mark.asyncio
async def test_summary_block_empty_when_no_history(seeded: dict) -> None:
    """既无答题也无收听历史时返回空串。"""
    async with async_session_factory() as db:
        assert await build_learner_summary_block(db, seeded["user_id"], seeded["kp_c"]) == ""


@pytest.mark.asyncio
async def test_summary_block_aggregates(seeded: dict) -> None:
    """摘要含答题统计/正确率/问一问数/收听数, 且总体保持极短。"""
    async with async_session_factory() as db:
        block = await build_learner_summary_block(db, seeded["user_id"], seeded["kp_a"])

    assert "<learner_history>" in block
    assert "累计答题: 7 次" in block
    # 近 7 题: 正确 4 / 有效作答 6 = 67%
    assert "67%" in block
    # 最近三次判定 (新→旧): R7 正确, R6 错误, R5 正确
    assert "correct, incorrect, correct" in block
    assert "问一问对话: 2 次" in block
    assert "已收听本知识点轻松一课: 2 节" in block
    # 摘要必须保持极短 (注入大纲提示词)
    assert len(block) < 600


# --- 纯函数辅助 ---


def test_truncate_and_admit_within_cap() -> None:
    """截断与贪心准入的行为。"""
    assert _truncate("abc", 5) == "abc"
    assert _truncate("abcdef", 3) == "abc..."

    # 三条各 60 字, 上限 130: 第 1 条必留, 第 2 条累计 122 可入, 第 3 条超限被拒
    records = ["a" * 60, "b" * 60, "c" * 60]
    kept = _admit_within_cap(records, 130)
    assert kept == records[:2]

    # 单条超限也至少保留一条
    assert _admit_within_cap(["x" * 500], 100) == ["x" * 500]
    assert _admit_within_cap([], 100) == []


# --- 原始数据共享工具: 语音索引 / 转写 / 课堂文稿 ---


async def _add_voice_chat(
    db,
    *,
    user_id,
    outline_id,
    kp_id,
    style: str = "buddy",
    status: str = "ended",
    ended_hours_ago: int = 1,
    messages: list[tuple[str, str]] | None = None,
):
    chat = VoiceChatSession(
        id=uuid4(),
        user_id=user_id,
        outline_id=outline_id,
        kp_id=kp_id,
        style=style,
        status=status,
        turn_count=len(messages or []),
        ended_at=clock_now() - timedelta(hours=ended_hours_ago) if status == "ended" else None,
    )
    db.add(chat)
    await db.flush()
    for i, (role, content) in enumerate(messages or [], start=1):
        db.add(VoiceChatMessage(session_id=chat.id, turn_index=i, role=role, content=content))
    return chat


@pytest.mark.asyncio
async def test_listened_lessons_expose_lesson_id(seeded: dict) -> None:
    """已收听课堂清单暴露 lesson_id (供 read_lesson_script 深读)。"""
    async with async_session_factory() as db:
        text = await get_listened_lessons_text(db, seeded["user_id"], seeded["kp_a"])
        lessons = (
            (
                await db.execute(
                    select(EasyLesson.id).where(
                        EasyLesson.user_id == seeded["user_id"],
                        EasyLesson.kp_id == seeded["kp_a"],
                        EasyLesson.status == "ready",
                        EasyLesson.listened_at.is_not(None),
                    )
                )
            )
            .scalars()
            .all()
        )

    assert lessons
    for lesson_id in lessons:
        assert f"lesson_id={lesson_id}" in text
    assert "read_lesson_script" in text


@pytest.mark.asyncio
async def test_read_lesson_script_listened_only(seeded: dict) -> None:
    """写作 Agent 侧只允许读已收听课堂; 未收听/非法 id 返回提示文本。"""
    async with async_session_factory() as db:
        listened_id = (
            (
                await db.execute(
                    select(EasyLesson.id).where(
                        EasyLesson.user_id == seeded["user_id"],
                        EasyLesson.kp_id == seeded["kp_a"],
                        EasyLesson.status == "ready",
                        EasyLesson.listened_at.is_not(None),
                    )
                )
            )
            .scalars()
            .first()
        )
        unlistened_id = (
            (
                await db.execute(
                    select(EasyLesson.id).where(
                        EasyLesson.user_id == seeded["user_id"],
                        EasyLesson.kp_id == seeded["kp_a"],
                        EasyLesson.status == "ready",
                        EasyLesson.listened_at.is_(None),
                    )
                )
            )
            .scalars()
            .first()
        )

        text = await read_lesson_script_text(db, seeded["user_id"], seeded["kp_a"], str(listened_id))
        assert "开场白内容" in text
        assert "<lesson_script>" in text

        denied = await read_lesson_script_text(db, seeded["user_id"], seeded["kp_a"], str(unlistened_id))
        assert denied.startswith("(未找到该课堂")

        invalid = await read_lesson_script_text(db, seeded["user_id"], seeded["kp_a"], "not-a-uuid")
        assert "不是合法 UUID" in invalid

        # 问一问侧不要求已收听 (listened_only=False)
        from app.services.dispute_context import read_easy_lesson_script_text

        via_wrapper = await read_easy_lesson_script_text(db, seeded["user_id"], seeded["kp_a"], str(unlistened_id))
        assert "开场白内容" in via_wrapper


@pytest.mark.asyncio
async def test_list_voice_chats_index(seeded: dict) -> None:
    """语音索引: 只含本人本知识点的已结束会话, 最新在前, 携带 session_id 与风格。"""
    async with async_session_factory() as db:
        new_chat = await _add_voice_chat(
            db,
            user_id=seeded["user_id"],
            outline_id=seeded["outline_id"],
            kp_id=seeded["kp_a"],
            style="mentor",
            ended_hours_ago=1,
            messages=[("user", "新问题")],
        )
        old_chat = await _add_voice_chat(
            db,
            user_id=seeded["user_id"],
            outline_id=seeded["outline_id"],
            kp_id=seeded["kp_a"],
            ended_hours_ago=5,
            messages=[("user", "旧问题")],
        )
        active_chat = await _add_voice_chat(
            db,
            user_id=seeded["user_id"],
            outline_id=seeded["outline_id"],
            kp_id=seeded["kp_a"],
            status="active",
        )
        other_kp_chat = await _add_voice_chat(
            db,
            user_id=seeded["user_id"],
            outline_id=seeded["outline_id"],
            kp_id=seeded["kp_b"],
            ended_hours_ago=2,
            messages=[("user", "B知识点问题")],
        )
        await db.commit()
        ids = {
            "new": new_chat.id,
            "old": old_chat.id,
            "active": active_chat.id,
            "other": other_kp_chat.id,
        }

        text = await list_voice_chats_text(db, seeded["user_id"], seeded["kp_a"])

    assert f"session_id={ids['new']}" in text
    assert f"session_id={ids['old']}" in text
    assert str(ids["active"]) not in text  # 进行中的不在索引
    assert str(ids["other"]) not in text  # 其他知识点被过滤
    assert text.index(str(ids["new"])) < text.index(str(ids["old"]))  # 最新在前
    assert "导师模式" in text
    assert "<voice_chat_index>" in text
    assert "read_voice_chat_transcript" in text

    async with async_session_factory() as db:
        empty = await list_voice_chats_text(db, seeded["user_id"], seeded["kp_c"])
    assert empty == "(该知识点暂无对答如流会话)"


@pytest.mark.asyncio
async def test_read_voice_chat_transcript(seeded: dict) -> None:
    """按 session_id 读原始转写; 越权/无内容/非法 id 返回提示文本。"""
    async with async_session_factory() as db:
        chat = await _add_voice_chat(
            db,
            user_id=seeded["user_id"],
            outline_id=seeded["outline_id"],
            kp_id=seeded["kp_a"],
            messages=[("user", "复利怎么算?"), ("assistant", "本金乘以利率再滚入。")],
        )
        empty_chat = await _add_voice_chat(
            db,
            user_id=seeded["user_id"],
            outline_id=seeded["outline_id"],
            kp_id=seeded["kp_a"],
            messages=[],
        )
        other_kp_chat = await _add_voice_chat(
            db,
            user_id=seeded["user_id"],
            outline_id=seeded["outline_id"],
            kp_id=seeded["kp_b"],
            messages=[("user", "B的对话")],
        )
        await db.commit()
        chat_id, empty_id, other_id = chat.id, empty_chat.id, other_kp_chat.id

        text = await read_voice_chat_transcript_text(db, seeded["user_id"], seeded["kp_a"], str(chat_id))
        assert "复利怎么算?" in text
        assert "本金乘以利率再滚入。" in text
        assert "<voice_chat_transcript>" in text

        denied = await read_voice_chat_transcript_text(db, seeded["user_id"], seeded["kp_a"], str(other_id))
        assert denied.startswith("(未找到该会话")

        empty = await read_voice_chat_transcript_text(db, seeded["user_id"], seeded["kp_a"], str(empty_id))
        assert empty == "(该会话无对话内容)"

        invalid = await read_voice_chat_transcript_text(db, seeded["user_id"], seeded["kp_a"], "not-a-uuid")
        assert "不是合法 UUID" in invalid
