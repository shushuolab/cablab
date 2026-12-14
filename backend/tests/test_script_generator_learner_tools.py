"""预定轻松一课学员工具接线测试。

覆盖:
1. 大纲提示词注入学员背景块与学习快照 (free + KB 两个模板)
2. 预定 (批量) Agent 回路注册学员工具 (含语音索引/转写与课堂文稿深读), 工具输出进入对话上下文
3. 实时 (渐进式) 模式不注册学员工具, 但大纲注入学习快照
4. 参考链接: 预定流水线构建 refs_block 并注入大纲与写作 Agent, 写作 Agent
   注册 web_fetch (仅 fetch 无搜索); 实时模式两者皆无
"""

import json
from datetime import date, timedelta
from unittest.mock import AsyncMock, MagicMock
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
from app.schemas.easy_lesson import LessonOutline, SectionBrief
from app.services import script_generator, web_tools
from app.services.model_resolver import ResolvedAICall
from sqlalchemy import delete, select

_TEST_USERNAME = "learner_tools_wiring_user"


async def _purge_test_data() -> None:
    async with async_session_factory() as db:
        user_result = await db.execute(select(User).where(User.username == _TEST_USERNAME))
        user = user_result.scalar_one_or_none()
        if user is not None:
            outline_ids = select(Outline.id).where(Outline.user_id == user.id)
            question_ids = select(Question.id).where(Question.outline_id.in_(outline_ids))
            response_ids = select(Response.id).where(Response.question_id.in_(question_ids))
            await db.execute(delete(Dispute).where(Dispute.response_id.in_(response_ids)))
            await db.execute(delete(EasyLesson).where(EasyLesson.user_id == user.id))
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
    await _purge_test_data()
    yield
    await _purge_test_data()
    await engine.dispose()


@pytest_asyncio.fixture
async def seeded() -> dict:
    """最小数据: 1 题 + 1 答 + 1 问一问 + 1 节已收听课堂。"""
    async with async_session_factory() as db:
        user = User(password_hash="disabled-test-account", id=uuid4(), username=_TEST_USERNAME, nickname="接线测试")
        db.add(user)
        await db.flush()
        outline = Outline(id=uuid4(), user_id=user.id, domain="接线领域")
        db.add(outline)
        await db.flush()
        kp = KnowledgePoint(
            id=uuid4(), outline_id=outline.id, title="接线知识点", description="描述", chapter_index=1, order_index=1
        )
        db.add(kp)
        await db.flush()
        plan = Plan(id=uuid4(), outline_id=outline.id, user_id=user.id, daily_minutes=30)
        db.add(plan)
        await db.flush()
        session = Session(id=uuid4(), plan_id=plan.id, user_id=user.id, kp_queue=[])
        db.add(session)
        await db.flush()

        question = Question(
            id=uuid4(),
            outline_id=outline.id,
            kp_id=kp.id,
            type="choice_single",
            content_json={
                "stem": "接线测试题干",
                "options": [{"label": "A", "text": "选项A"}, {"label": "B", "text": "选项B"}],
                "correct_answer": "A",
            },
            standard_answer="标准答案",
            explanation_status="ready",
        )
        db.add(question)
        await db.flush()
        resp = Response(
            id=uuid4(),
            question_id=question.id,
            session_id=session.id,
            user_answer="B",
            final_verdict="ai_incorrect",
            answered_at=clock_now() - timedelta(hours=2),
        )
        db.add(resp)
        await db.flush()
        db.add(
            Dispute(
                id=uuid4(),
                response_id=resp.id,
                dialogue_json=[{"role": "user", "content": "接线测试追问", "timestamp": clock_now().isoformat()}],
            )
        )
        db.add(
            EasyLesson(
                id=uuid4(),
                user_id=user.id,
                outline_id=outline.id,
                kp_id=kp.id,
                status="ready",
                script_text="接线测试课堂的开头内容",
                word_count=1000,
                duration_seconds=180,
                listened_at=clock_now() - timedelta(days=1),
                lesson_date=date(2026, 8, 30),
            )
        )
        await db.commit()
        return {"user_id": user.id, "outline_id": outline.id, "kp_id": kp.id}


# --- Mock AI 响应构造 (与 test_agent_runner.py 同模式) ---


def _make_response(content="", tool_calls=None, total_tokens=10):
    resp = MagicMock()
    choice = MagicMock()
    message = MagicMock()
    message.content = content
    message.tool_calls = tool_calls
    choice.message = message
    resp.choices = [choice]
    resp.usage = MagicMock()
    resp.usage.total_tokens = total_tokens
    return resp


def _make_tool_call(call_id, func_name, func_args):
    tc = MagicMock()
    tc.id = call_id
    tc.function = MagicMock()
    tc.function.name = func_name
    tc.function.arguments = json.dumps(func_args) if isinstance(func_args, dict) else func_args
    return tc


def _two_section_outline() -> LessonOutline:
    return LessonOutline(
        overall_theme="测试主题",
        sections=[
            SectionBrief(section_index=1, title="第一节", key_points=["要点"], target_chars=100),
            SectionBrief(section_index=2, title="第二节", key_points=["要点"], target_chars=100),
        ],
    )


def _kp(kp_id, mastery: str = "unknown") -> script_generator.LessonKp:
    """单知识点 LessonKp (新签名 kps=[...] 的测试便捷构造)。"""
    return script_generator.LessonKp(id=kp_id, title="T", description="DD", mastery=mastery)


# 预定 (batch) 模式现在会在模型沉默时校验产物, 夹具内容必须真的达到字数下限:
# 每节 target_chars=100 -> 下限 80 字; 总目标 200 -> 下限 180 字
_SECTION_TEXT_1 = "第一节内容" * 20  # 100 字
_SECTION_TEXT_2 = "第二节内容" * 20  # 100 字


# --- 大纲注入 ---


@pytest.mark.asyncio
async def test_generate_outline_injects_learner_block(monkeypatch, seeded: dict) -> None:
    """大纲模板渲染学员背景块与学习快照块。"""
    captured: dict = {}

    async def fake_resolve(**kwargs):
        captured["messages"] = kwargs["messages"]
        return _two_section_outline()

    monkeypatch.setattr(script_generator, "resolve_and_call_ai_json_schema", fake_resolve)

    common = dict(
        db=None,
        user_id=seeded["user_id"],
        domain="D",
        kps=[_kp(seeded["kp_id"])],
        target_word_count=1000,
        num_sections=2,
        learner_block="LEARNER_BLOCK_MARKER",
        snapshot_block="SNAPSHOT_BLOCK_MARKER",
    )
    await script_generator._generate_outline(**common)
    assert "LEARNER_BLOCK_MARKER" in captured["messages"][0]["content"]
    assert "SNAPSHOT_BLOCK_MARKER" in captured["messages"][0]["content"]


# --- Agent 回路接线 ---


@pytest.mark.asyncio
async def test_batch_agent_registers_and_uses_learner_tools(monkeypatch, seeded: dict) -> None:
    """预定模式: 注册 6 个学员工具 (含深读原始数据), 工具查询真实数据并进入对话上下文。"""
    mock_client = MagicMock()
    responses = [
        # turn 1: 并发调用学员工具 (含语音原始索引)
        _make_response(
            tool_calls=[
                _make_tool_call("t1", "get_answer_history", {}),
                _make_tool_call("t2", "get_followup_chats", {}),
                _make_tool_call("t3", "get_listened_lessons", {}),
                _make_tool_call("t7", "list_voice_chats", {}),
            ]
        ),
        # turn 2-3: 逐节写入
        _make_response(
            tool_calls=[_make_tool_call("t4", "append_section", {"section_index": 1, "content": _SECTION_TEXT_1})]
        ),
        _make_response(
            tool_calls=[_make_tool_call("t5", "append_section", {"section_index": 2, "content": _SECTION_TEXT_2})]
        ),
        # turn 4: 定稿, turn 5: 沉默收尾 (无 tool_calls 即声明完工)
        _make_response(tool_calls=[_make_tool_call("t6", "finalize_script", {})]),
        _make_response(content="完成"),
    ]

    # AgentRunner 复用同一个 messages 列表, call_args_list 只能看到最终累积态,
    # 因此用 spy 对每轮入参做快照
    snapshots: list[dict] = []
    resp_iter = iter(responses)

    async def create_spy(**kwargs):
        snapshots.append({"messages": list(kwargs["messages"]), "tools": kwargs.get("tools")})
        return next(resp_iter)

    mock_client.chat.completions.create = AsyncMock(side_effect=create_spy)

    async def fake_resolve(db, user_id, function_point, temperature=None):
        return ResolvedAICall(client=mock_client, model="test-model", temperature=0.8, enable_thinking=False)

    monkeypatch.setattr(script_generator, "resolve_ai_call", fake_resolve)

    sections = await script_generator._agent_write_script(
        db=None,
        user_id=seeded["user_id"],
        outline=_two_section_outline(),
        domain="D",
        kps=[_kp(seeded["kp_id"], mastery="partial")],
        target_word_count=200,
        max_word_count=266,
        progressive=False,
        snapshot_block="WRITER_SNAPSHOT_MARKER",
    )
    assert sections == [_SECTION_TEXT_1, _SECTION_TEXT_2]

    # 首轮: 系统提示词含个性化指南与学习快照, 工具定义含 6 个学员工具
    system_prompt = snapshots[0]["messages"][0]["content"]
    assert "Learner Personalization" in system_prompt
    assert "WRITER_SNAPSHOT_MARKER" in system_prompt
    assert "get_answer_history" in system_prompt  # TOOLS_GUIDE_BATCH 同步更新
    assert "read_voice_chat_transcript" in system_prompt
    assert "read_lesson_script" in system_prompt
    tool_names = {t["function"]["name"] for t in snapshots[0]["tools"]}
    assert {
        "get_answer_history",
        "get_followup_chats",
        "get_listened_lessons",
        "list_voice_chats",
        "read_voice_chat_transcript",
        "read_lesson_script",
    } <= tool_names
    assert "done" not in tool_names  # 协议已改为沉默即完成, 不再有内置 done 工具

    # 第二轮: 学员工具的真实查询结果进入对话上下文
    tool_messages = [m for m in snapshots[1]["messages"] if m.get("role") == "tool"]
    assert len(tool_messages) == 4
    tool_text = "\n".join(m["content"] for m in tool_messages)
    assert "接线测试题干" in tool_text  # 答题历史
    assert "接线测试追问" in tool_text  # 问一问
    assert "接线测试课堂的开头内容" in tool_text  # 已收听课堂 (含 lesson_id 供深读)
    assert "lesson_id=" in tool_text
    assert "(该知识点暂无对答如流会话)" in tool_text  # 语音索引兜底


@pytest.mark.asyncio
async def test_progressive_mode_excludes_learner_tools(monkeypatch, seeded: dict) -> None:
    """实时 (渐进式) 模式即使传入 kp_id 也不注册学员工具。"""
    mock_client = MagicMock()
    responses = [
        _make_response(tool_calls=[_make_tool_call("t1", "get_current_draft", {})]),
        _make_response(
            tool_calls=[_make_tool_call("t2", "append_section", {"section_index": 1, "content": "第一节内容"})]
        ),
        _make_response(
            tool_calls=[_make_tool_call("t3", "append_section", {"section_index": 2, "content": "第二节内容"})]
        ),
        _make_response(tool_calls=[_make_tool_call("t4", "finalize_script", {})]),
        # 沉默收尾
        _make_response(content="完成"),
    ]
    mock_client.chat.completions.create = AsyncMock(side_effect=responses)

    async def fake_resolve(db, user_id, function_point, temperature=None):
        return ResolvedAICall(client=mock_client, model="test-model", temperature=0.8, enable_thinking=False)

    monkeypatch.setattr(script_generator, "resolve_ai_call", fake_resolve)

    await script_generator._agent_write_script(
        db=None,
        user_id=seeded["user_id"],
        outline=_two_section_outline(),
        domain="D",
        kps=[_kp(seeded["kp_id"], mastery="partial")],
        target_word_count=200,
        max_word_count=266,
        progressive=True,
    )

    first_kwargs = mock_client.chat.completions.create.call_args_list[0][1]
    tool_names = {t["function"]["name"] for t in first_kwargs["tools"]}
    assert "get_answer_history" not in tool_names
    assert "list_voice_chats" not in tool_names
    assert "read_voice_chat_transcript" not in tool_names
    assert "read_lesson_script" not in tool_names
    assert "web_fetch" not in tool_names  # 实时模式无联网抓取 (延迟优先)
    assert "web_search" not in tool_names
    assert "done" not in tool_names
    assert "Learner Personalization" not in first_kwargs["messages"][0]["content"]


@pytest.mark.asyncio
async def test_realtime_outline_injects_snapshot(monkeypatch, seeded: dict) -> None:
    """实时流水线传入 kp_id 时, 学习快照注入大纲提示词 (写作 Agent 不注入)。"""
    from app.models.kp_snapshot import KpLearningSnapshot

    async with async_session_factory() as db:
        db.add(
            KpLearningSnapshot(
                id=uuid4(),
                user_id=seeded["user_id"],
                kp_id=seeded["kp_id"],
                summary="实时注入快照标记: 用户刚学完复利基础。",
                summary_status="ready",
            )
        )
        await db.commit()

    captured: dict = {}

    async def fake_resolve(db, user_id, function_point, messages, **kwargs):
        captured["outline_prompt"] = messages[0]["content"]
        return _two_section_outline()

    monkeypatch.setattr(script_generator, "resolve_and_call_ai_json_schema", fake_resolve)

    writer_kwargs: dict = {}

    async def fake_writer(**kwargs):
        writer_kwargs.update(kwargs)
        return ["第一节内容", "第二节内容"]

    monkeypatch.setattr(script_generator, "_agent_write_script", fake_writer)

    async with async_session_factory() as db:
        script, total = await script_generator.generate_lesson_script(
            db=db,
            user_id=seeded["user_id"],
            domain="D",
            kps=[_kp(seeded["kp_id"])],
        )

    assert total == 2
    assert script
    assert "实时注入快照标记" in captured["outline_prompt"]
    assert "<kp_learning_snapshot>" in captured["outline_prompt"]
    # 实时写作 Agent 不注入快照 (延迟优先), 也不启用学员工具
    assert writer_kwargs.get("snapshot_block", "") == ""
    # 实时流水线不注入参考链接 (无 web_fetch 工具, 链接只会是噪音)
    assert writer_kwargs.get("refs_block", "") == ""


# --- 参考链接 (kp_references) 接线 ---


@pytest.mark.asyncio
async def test_generate_outline_injects_refs_block(monkeypatch, seeded: dict) -> None:
    """大纲模板渲染参考链接块。"""
    captured: dict = {}

    async def fake_resolve(**kwargs):
        captured["messages"] = kwargs["messages"]
        return _two_section_outline()

    monkeypatch.setattr(script_generator, "resolve_and_call_ai_json_schema", fake_resolve)

    common = dict(
        db=None,
        user_id=seeded["user_id"],
        domain="D",
        kps=[_kp(seeded["kp_id"])],
        target_word_count=1000,
        num_sections=2,
        refs_block="REFS_OUTLINE_MARKER",
    )
    await script_generator._generate_outline(**common)
    assert "REFS_OUTLINE_MARKER" in captured["messages"][0]["content"]


@pytest.mark.asyncio
async def test_batch_agent_registers_web_fetch_and_uses_refs(monkeypatch, seeded: dict) -> None:
    """预定模式: 注册 web_fetch (仅 fetch 无 web_search), refs 块进系统提示, 抓取结果进上下文。"""

    async def fake_mcp(endpoint_url, tool_name, args, timeout):
        assert tool_name == "web_fetch"
        return f"MOCK_PAGE of {args['url']}"

    monkeypatch.setattr(web_tools, "_mcp_call", fake_mcp)

    mock_client = MagicMock()
    responses = [
        _make_response(tool_calls=[_make_tool_call("w1", "web_fetch", {"url": "https://ref.example.com/x"})]),
        _make_response(
            tool_calls=[_make_tool_call("t4", "append_section", {"section_index": 1, "content": _SECTION_TEXT_1})]
        ),
        _make_response(
            tool_calls=[_make_tool_call("t5", "append_section", {"section_index": 2, "content": _SECTION_TEXT_2})]
        ),
        _make_response(tool_calls=[_make_tool_call("t6", "finalize_script", {})]),
        _make_response(content="完成"),
    ]
    snapshots: list[dict] = []
    resp_iter = iter(responses)

    async def create_spy(**kwargs):
        snapshots.append({"messages": list(kwargs["messages"]), "tools": kwargs.get("tools")})
        return next(resp_iter)

    mock_client.chat.completions.create = AsyncMock(side_effect=create_spy)

    async def fake_resolve(db, user_id, function_point, temperature=None):
        return ResolvedAICall(client=mock_client, model="test-model", temperature=0.8, enable_thinking=False)

    monkeypatch.setattr(script_generator, "resolve_ai_call", fake_resolve)

    sections = await script_generator._agent_write_script(
        db=None,
        user_id=seeded["user_id"],
        outline=_two_section_outline(),
        domain="D",
        kps=[_kp(seeded["kp_id"])],
        target_word_count=200,
        max_word_count=266,
        progressive=False,
        refs_block="REFS_WRITER_MARKER",
    )
    assert sections == [_SECTION_TEXT_1, _SECTION_TEXT_2]

    system_prompt = snapshots[0]["messages"][0]["content"]
    assert "REFS_WRITER_MARKER" in system_prompt
    assert "web_fetch" in system_prompt  # TOOLS_GUIDE_BATCH 的 Web reference tool 小节
    tool_names = {t["function"]["name"] for t in snapshots[0]["tools"]}
    assert "web_fetch" in tool_names
    assert "web_search" not in tool_names  # 写作 Agent 只抓取不开放搜索

    # 抓取结果以工具消息回喂
    tool_messages = [m for m in snapshots[1]["messages"] if m.get("role") == "tool"]
    assert any(m["content"] == "MOCK_PAGE of https://ref.example.com/x" for m in tool_messages)


@pytest.mark.asyncio
async def test_reserved_pipeline_builds_and_passes_refs_block(monkeypatch, seeded: dict) -> None:
    """预定流水线从 DB 构建 refs_block (多 KP 合并课堂口径) 并同传给大纲与写作 Agent。"""
    async with async_session_factory() as db:
        kp = (await db.execute(select(KnowledgePoint).where(KnowledgePoint.id == seeded["kp_id"]))).scalar_one()
        kp.reference_links = [{"url": "https://ref.example.com/x", "note": "预定参考, 课堂举例用"}]
        await db.commit()

    outline_kwargs: dict = {}
    writer_kwargs: dict = {}

    async def fake_outline(**kwargs):
        outline_kwargs.update(kwargs)
        return _two_section_outline()

    async def fake_writer(**kwargs):
        writer_kwargs.update(kwargs)
        return ["s1", "s2"]

    monkeypatch.setattr(script_generator, "_generate_outline", fake_outline)
    monkeypatch.setattr(script_generator, "_agent_write_script", fake_writer)

    async with async_session_factory() as db:
        await script_generator.generate_reserved_lesson_script(
            db=db,
            user_id=seeded["user_id"],
            domain="D",
            kps=[_kp(seeded["kp_id"])],
        )

    assert "<reference_links>" in outline_kwargs["refs_block"]
    assert "https://ref.example.com/x — 预定参考, 课堂举例用" in outline_kwargs["refs_block"]
    assert writer_kwargs["refs_block"] == outline_kwargs["refs_block"]
