"""引导式创建 Agent 的 save_kp_reference / set_ai_notes / web 工具接线测试 (DB 级, 不跑真实 AI)。

种子是一条 active 草稿 (kp1 带一条既有参考, kp2 无 references 键 = 旧草稿兼容),
用真 AgentRunner + MagicMock client 组装工具面, 直接驱动 handler:
- 注册面: _register_tools (10, 含 set_ai_notes) + register_web_tools (2) = 12 个工具名
- save_kp_reference: 保存 / 同 url 去重更新说明 / cap 拒绝 / KP_NOT_FOUND /
  INVALID_URL, 持久化经 load_draft 以 DB 最新行核验
- set_ai_notes: 整表覆盖 / 空列表清空 / 规范化(截断+cap) / 换题(set_title reset)清空
- run_memo_round: 备注检查点轮写入 ai_notes_json; 失败尽力而为不上抛
"""

import json
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
import pytest_asyncio
from app.core.database import async_session_factory, engine
from app.models.guided_outline import GuidedOutlineDraft
from app.models.user import User
from app.schemas.guided_outline import GuidedMinutesRequest
from app.services import guided_outline_agent as agent_mod
from app.services.agent_runner import AgentRunner
from app.services.dispute_context import NoParams
from app.services.guided_outline_agent import (
    FetchDepthOptionsParams,
    ReviseOutlineParams,
    SaveKpReferenceParams,
    SetAiNotesParams,
    SetInitialQuestionCountParams,
    SetLearningModeParams,
    SetTitleParams,
    _register_tools,
    run_memo_round,
)
from app.services.guided_outline_common import append_message, load_draft, load_messages, render_draft_state
from app.services.guided_outline_service import apply_minutes_choice, ensure_confirm_card_revealed
from app.services.model_resolver import ResolvedAICall
from app.services.web_tools import register_web_tools
from sqlalchemy import delete, select


@pytest_asyncio.fixture(autouse=True)
async def _dispose_pool():
    yield
    await engine.dispose()


@pytest_asyncio.fixture
async def seeded_draft():
    """独立用户和 active 草稿，避免影响开发环境的真实对话。"""
    kp1, kp2 = str(uuid4()), str(uuid4())
    async with async_session_factory() as db:
        user = User(
            password_hash="disabled-test-account",
            id=uuid4(),
            username=f"guided_tools_{uuid4().hex[:12]}",
            nickname="工具测试",
        )
        db.add(user)
        await db.flush()
        draft = GuidedOutlineDraft(
            user_id=user.id,
            status="active",
            domain="agent工具测试围棋",
            generation_status="completed",
            revision=1,
            chapters_json=[
                {
                    "title": "入门规则",
                    "kp_status": "completed",
                    "knowledge_points": [
                        {
                            "id": kp1,
                            "title": "气与提子",
                            "references": [{"url": "https://old.example.com", "note": "既有参考"}],
                        },
                        # 旧草稿兼容: 无 references 键
                        {"id": kp2, "title": "棋盘坐标"},
                    ],
                }
            ],
        )
        db.add(draft)
        await db.commit()
        yield user.id, draft.id, kp1, kp2

        # teardown 先于 _dispose_pool 执行(LIFO), 此处访问 DB 安全
        await db.execute(delete(GuidedOutlineDraft).where(GuidedOutlineDraft.id == draft.id))
        await db.execute(delete(User).where(User.id == user.id))
        await db.commit()


def _make_runner(draft_id, user_id) -> AgentRunner:
    runner = AgentRunner(client=MagicMock(), model="test-model")
    _register_tools(runner, draft_id, user_id)
    register_web_tools(runner, include_search=True)
    return runner


async def _refs_of(draft_id, kp_id) -> list[dict]:
    """从 DB 最新行读取内联 KP 的 references (load_draft 强制 populate_existing)。"""
    async with async_session_factory() as db:
        draft = await load_draft(db, draft_id)
        for ch in draft.chapters_json or []:
            for kp in ch.get("knowledge_points") or []:
                if str(kp.get("id")) == str(kp_id):
                    return kp.get("references") or []
    return []


@pytest.mark.asyncio
async def test_registration_surface_is_seventeen_tools(seeded_draft):
    user_id, draft_id, _kp1, _kp2 = seeded_draft
    runner = _make_runner(draft_id, user_id)
    names = {t["function"]["name"] for t in runner._build_tool_definitions()}
    assert names == {
        "set_title",
        "fetch_depth_options",
        "revise_outline",
        "offer_plan_time",
        "offer_final_confirm",
        "set_style_preference",
        "set_learning_mode",
        "set_initial_question_count",
        "set_daily_minutes",
        "set_kp_note",
        "save_kp_reference",
        "acknowledge_preferences",
        "set_ai_notes",
        "get_file_digest",
        "read_file_section",
        "web_search",
        "web_fetch",
    }


@pytest.mark.asyncio
async def test_save_reference_appends_and_persists(seeded_draft):
    user_id, draft_id, _kp1, kp2 = seeded_draft
    runner = _make_runner(draft_id, user_id)
    out = await runner._handlers["save_kp_reference"](
        SaveKpReferenceParams(kp_id=kp2, url="https://new.example.com/coords", note="坐标口诀, 课堂引用用")
    )
    assert "已保存" in out and "1 条" in out
    assert await _refs_of(draft_id, kp2) == [{"url": "https://new.example.com/coords", "note": "坐标口诀, 课堂引用用"}]


@pytest.mark.asyncio
async def test_save_reference_dedupe_updates_note(seeded_draft):
    user_id, draft_id, kp1, _kp2 = seeded_draft
    runner = _make_runner(draft_id, user_id)
    out = await runner._handlers["save_kp_reference"](
        SaveKpReferenceParams(kp_id=kp1, url="https://old.example.com", note="新说明")
    )
    assert "说明已更新" in out
    refs = await _refs_of(draft_id, kp1)
    assert refs == [{"url": "https://old.example.com", "note": "新说明"}]


@pytest.mark.asyncio
async def test_save_reference_cap_rejected(seeded_draft):
    user_id, draft_id, _kp1, kp2 = seeded_draft
    runner = _make_runner(draft_id, user_id)
    for i in range(5):
        out = await runner._handlers["save_kp_reference"](
            SaveKpReferenceParams(kp_id=kp2, url=f"https://a.example.com/{i}", note=f"n{i}")
        )
        assert "已保存" in out, out
    out = await runner._handlers["save_kp_reference"](
        SaveKpReferenceParams(kp_id=kp2, url="https://a.example.com/5", note="超限")
    )
    assert "REF_LIMIT" in out
    refs = await _refs_of(draft_id, kp2)
    assert len(refs) == 5
    assert all(r["url"] != "https://a.example.com/5" for r in refs)


@pytest.mark.asyncio
async def test_save_reference_kp_not_found(seeded_draft):
    user_id, draft_id, _kp1, _kp2 = seeded_draft
    runner = _make_runner(draft_id, user_id)
    out = await runner._handlers["save_kp_reference"](
        SaveKpReferenceParams(kp_id=str(uuid4()), url="https://a.example.com", note="n")
    )
    assert "KP_NOT_FOUND" in out


@pytest.mark.asyncio
async def test_save_reference_invalid_url_rejected_before_db(seeded_draft):
    user_id, draft_id, _kp1, kp2 = seeded_draft
    runner = _make_runner(draft_id, user_id)
    out = await runner._handlers["save_kp_reference"](
        SaveKpReferenceParams(kp_id=kp2, url="ftp://a.example.com/file", note="n")
    )
    assert "INVALID_URL" in out
    assert await _refs_of(draft_id, kp2) == []


# ---------------------------------------------------------------------------
# set_ai_notes: 整表覆盖 / 清空 / 规范化 / 换题作废
# ---------------------------------------------------------------------------


async def _notes_of(draft_id) -> list | None:
    async with async_session_factory() as db:
        draft = await load_draft(db, draft_id)
        return draft.ai_notes_json


@pytest.mark.asyncio
async def test_set_ai_notes_overwrites_and_persists(seeded_draft):
    user_id, draft_id, _kp1, _kp2 = seeded_draft
    runner = _make_runner(draft_id, user_id)

    out = await runner._handlers["set_ai_notes"](
        SetAiNotesParams(notes=["内容必须以帆软官方帮助文档为准", "用户有 FineReport 经验"])
    )
    assert "2 条" in out
    assert await _notes_of(draft_id) == ["内容必须以帆软官方帮助文档为准", "用户有 FineReport 经验"]

    # 整表覆盖: 第二次调用替换全部旧备注
    await runner._handlers["set_ai_notes"](SetAiNotesParams(notes=["只保留这一条"]))
    assert await _notes_of(draft_id) == ["只保留这一条"]


@pytest.mark.asyncio
async def test_set_ai_notes_empty_clears(seeded_draft):
    user_id, draft_id, _kp1, _kp2 = seeded_draft
    runner = _make_runner(draft_id, user_id)
    await runner._handlers["set_ai_notes"](SetAiNotesParams(notes=["先记一条"]))
    out = await runner._handlers["set_ai_notes"](SetAiNotesParams(notes=[]))
    assert "清空" in out
    assert await _notes_of(draft_id) is None


@pytest.mark.asyncio
async def test_set_ai_notes_normalized(seeded_draft):
    user_id, draft_id, _kp1, _kp2 = seeded_draft
    runner = _make_runner(draft_id, user_id)
    # schema 层 max_length=10 先拦超长列表; handler 规范化负责压平/去空/去重/截断
    junk = ["  压平\n换行  ", "", "   ", "长" * 300, "dup", "dup"]
    await runner._handlers["set_ai_notes"](SetAiNotesParams(notes=junk))
    notes = await _notes_of(draft_id)
    assert notes == ["压平 换行", "长" * 200, "dup"]


@pytest.mark.asyncio
async def test_set_title_reset_clears_ai_notes(seeded_draft, monkeypatch):
    """换题(set_title reset)时旧主题备注一并作废。"""
    user_id, draft_id, _kp1, _kp2 = seeded_draft

    async def noop_guard(db, uid, title):
        return None

    async def noop_pregen(draft_id_, user_id_, domain):
        return None

    async def noop_cancel(draft_id_):
        return None

    monkeypatch.setattr(agent_mod, "guard_goal_creation", noop_guard)
    monkeypatch.setattr(agent_mod, "pregenerate_depth_options", noop_pregen)
    monkeypatch.setattr(agent_mod, "cancel_draft_tasks", noop_cancel)

    runner = _make_runner(draft_id, user_id)
    await runner._handlers["set_ai_notes"](SetAiNotesParams(notes=["旧主题的约束"]))
    out = await runner._handlers["set_title"](SetTitleParams(title="换一个新主题"))
    assert "已改为" in out
    assert await _notes_of(draft_id) is None


# ---------------------------------------------------------------------------
# run_memo_round: 备注检查点轮 (mock client, 不跑真实 AI)
# ---------------------------------------------------------------------------


def _mock_response(content="", tool_calls=None):
    resp = MagicMock()
    choice = MagicMock()
    message = MagicMock()
    message.content = content
    message.tool_calls = tool_calls
    message.reasoning_content = None
    choice.message = message
    resp.choices = [choice]
    resp.usage = MagicMock()
    resp.usage.total_tokens = 10
    return resp


def _mock_tool_call(call_id, func_name, func_args):
    tc = MagicMock()
    tc.id = call_id
    tc.function = MagicMock()
    tc.function.name = func_name
    tc.function.arguments = json.dumps(func_args, ensure_ascii=False)
    return tc


def _patch_memo_resolver(monkeypatch, mock_client):
    async def fake_resolve(db, user_id, function_point, temperature):
        assert function_point == "guided_outline_chat"
        return ResolvedAICall(client=mock_client, model="fake-model", temperature=temperature, enable_thinking=False)

    monkeypatch.setattr(agent_mod, "resolve_ai_call", fake_resolve)


@pytest.mark.asyncio
async def test_memo_round_records_notes(seeded_draft, monkeypatch):
    user_id, draft_id, _kp1, _kp2 = seeded_draft
    mock_client = MagicMock()
    resp_tool = _mock_response(
        tool_calls=[
            _mock_tool_call("tc1", "set_ai_notes", {"notes": ["内容以官方帮助文档为准", "用户零基础上手"]}),
        ]
    )
    resp_final = _mock_response(content="(silent)")
    mock_client.chat.completions.create = AsyncMock(side_effect=[resp_tool, resp_final])
    _patch_memo_resolver(monkeypatch, mock_client)

    await run_memo_round(draft_id, user_id)

    assert await _notes_of(draft_id) == ["内容以官方帮助文档为准", "用户零基础上手"]
    # 检查点轮不产生任何可见消息
    async with async_session_factory() as db:
        from app.models.guided_outline import GuidedOutlineMessage

        count = len(
            (await db.execute(select(GuidedOutlineMessage).where(GuidedOutlineMessage.draft_id == draft_id)))
            .scalars()
            .all()
        )
    assert count == 0


@pytest.mark.asyncio
async def test_memo_round_silent_no_write(seeded_draft, monkeypatch):
    """无可记内容: 零工具调用沉默收尾, ai_notes_json 保持 NULL。"""
    user_id, draft_id, _kp1, _kp2 = seeded_draft
    mock_client = MagicMock()
    mock_client.chat.completions.create = AsyncMock(return_value=_mock_response(content="(nothing to note)"))
    _patch_memo_resolver(monkeypatch, mock_client)

    await run_memo_round(draft_id, user_id)

    assert await _notes_of(draft_id) is None
    assert mock_client.chat.completions.create.call_count == 1


@pytest.mark.asyncio
async def test_memo_round_best_effort_on_failure(seeded_draft, monkeypatch):
    """检查点轮失败(解析/网络/超时)绝不上抛 — 主流程(depth/commit)不被阻塞。"""
    user_id, draft_id, _kp1, _kp2 = seeded_draft

    async def boom(db, user_id, function_point, temperature):
        msg = "AI 服务不可用"
        raise RuntimeError(msg)

    monkeypatch.setattr(agent_mod, "resolve_ai_call", boom)
    await run_memo_round(draft_id, user_id)  # 不抛异常即通过
    assert await _notes_of(draft_id) is None


# ---------------------------------------------------------------------------
# fetch_depth_options: 自由 slug 档位的揭示 / 失配护栏 / 同步兜底 / 生成中
# ---------------------------------------------------------------------------

_FREE_OPTIONS = [
    {"depth_type": "exam_sprint", "label": "考点速通", "description": "只背高频考点", "estimated_duration": "2-3 周"},
    {
        "depth_type": "daily_working",
        "label": "日常应用",
        "description": "覆盖日常操作",
        "estimated_duration": "1-2 个月",
    },
    {"depth_type": "deep_mastery", "label": "深度掌握", "description": "原理级理解", "estimated_duration": "半年"},
]


async def _set_depth_state(draft_id, *, status: str, options: list | None) -> None:
    async with async_session_factory() as db:
        draft = await load_draft(db, draft_id)
        draft.depth_options_status = status
        draft.depth_options_json = options
        await db.commit()


async def _depth_state(draft_id) -> tuple:
    async with async_session_factory() as db:
        draft = await load_draft(db, draft_id)
        return draft.recommended_depth, draft.depth_options_status, draft.depth_options_json


async def _depth_cards(draft_id) -> list:
    from app.models.guided_outline import GuidedOutlineMessage

    async with async_session_factory() as db:
        msgs = (
            (await db.execute(select(GuidedOutlineMessage).where(GuidedOutlineMessage.draft_id == draft_id)))
            .scalars()
            .all()
        )
        return [m for m in msgs if m.meta and m.meta.get("card") == "depth_pick"]


@pytest.mark.asyncio
async def test_fetch_depth_options_happy_path(seeded_draft):
    """预生成就绪 + 合法自由 slug: 揭示卡片, 写 recommended_depth, 文案含 label。"""
    user_id, draft_id, _kp1, _kp2 = seeded_draft
    await _set_depth_state(draft_id, status="ready", options=_FREE_OPTIONS)
    runner = _make_runner(draft_id, user_id)

    out = await runner._handlers["fetch_depth_options"](FetchDepthOptionsParams(recommended_depth="daily_working"))

    assert "深度选择卡已展示" in out and "日常应用" in out
    cards = await _depth_cards(draft_id)
    assert len(cards) == 1
    assert "日常应用" in cards[0].content
    recommended, status, _options = await _depth_state(draft_id)
    assert recommended == "daily_working" and status == "ready"


@pytest.mark.asyncio
async def test_fetch_depth_options_invalid_recommendation_self_corrects(seeded_draft):
    """失配护栏: 幻觉 slug → RECOMMENDATION_INVALID + 完整菜单, 不揭示不写库;
    按菜单重选后同轮自纠成功。"""
    user_id, draft_id, _kp1, _kp2 = seeded_draft
    await _set_depth_state(draft_id, status="ready", options=_FREE_OPTIONS)
    runner = _make_runner(draft_id, user_id)

    out = await runner._handlers["fetch_depth_options"](FetchDepthOptionsParams(recommended_depth="hallucinated"))
    assert "RECOMMENDATION_INVALID" in out
    assert "exam_sprint=考点速通" in out and "deep_mastery=深度掌握" in out
    assert await _depth_cards(draft_id) == []
    recommended, _status, _options = await _depth_state(draft_id)
    assert recommended is None

    out = await runner._handlers["fetch_depth_options"](FetchDepthOptionsParams(recommended_depth="deep_mastery"))
    assert "深度选择卡已展示" in out and "深度掌握" in out
    assert len(await _depth_cards(draft_id)) == 1
    recommended, _status, _options = await _depth_state(draft_id)
    assert recommended == "deep_mastery"


@pytest.mark.asyncio
async def test_fetch_depth_options_sync_fallback_on_failed(seeded_draft, monkeypatch):
    """预生成 failed/none: handler 内同步兜底生成一次并缓存为 ready。"""
    user_id, draft_id, _kp1, _kp2 = seeded_draft
    await _set_depth_state(draft_id, status="failed", options=None)

    from app.schemas.outline import DepthOptionResponse

    calls = []

    async def fake_dialogue(db, uid, domain, enable_search=False):
        calls.append(domain)
        return [DepthOptionResponse.model_validate(o) for o in _FREE_OPTIONS]

    monkeypatch.setattr(agent_mod.outline_service, "generate_depth_dialogue", fake_dialogue)
    runner = _make_runner(draft_id, user_id)

    out = await runner._handlers["fetch_depth_options"](FetchDepthOptionsParams(recommended_depth="exam_sprint"))

    assert "深度选择卡已展示" in out and calls == ["agent工具测试围棋"]
    _recommended, status, options = await _depth_state(draft_id)
    assert status == "ready"
    assert [o["depth_type"] for o in options] == ["exam_sprint", "daily_working", "deep_mastery"]
    assert len(await _depth_cards(draft_id)) == 1


@pytest.mark.asyncio
async def test_fetch_depth_options_still_generating(seeded_draft, monkeypatch):
    """预生成在途且等待超时: 返回 STILL_GENERATING, 不揭示不写库。"""
    user_id, draft_id, _kp1, _kp2 = seeded_draft
    await _set_depth_state(draft_id, status="generating", options=None)
    monkeypatch.setattr(agent_mod, "_DEPTH_OPTIONS_WAIT_SECONDS", 0.0)
    runner = _make_runner(draft_id, user_id)

    out = await runner._handlers["fetch_depth_options"](FetchDepthOptionsParams(recommended_depth="exam_sprint"))

    assert "STILL_GENERATING" in out
    assert await _depth_cards(draft_id) == []
    recommended, _status, _options = await _depth_state(draft_id)
    assert recommended is None


@pytest.mark.asyncio
async def test_set_learning_mode_writes_draft_and_echoes(seeded_draft):
    user_id, draft_id, _kp1, _kp2 = seeded_draft
    runner = _make_runner(draft_id, user_id)
    out = await runner._handlers["set_learning_mode"](SetLearningModeParams(mode="knowledge_first"))
    assert "先学后练" in out
    async with async_session_factory() as db:
        draft = await load_draft(db, draft_id)
        assert draft.learning_mode == "knowledge_first"
    out = await runner._handlers["set_learning_mode"](SetLearningModeParams(mode="question_first"))
    assert "先练后学" in out
    async with async_session_factory() as db:
        draft = await load_draft(db, draft_id)
        assert draft.learning_mode == "question_first"


@pytest.mark.asyncio
@pytest.mark.parametrize("requested,expected", [(None, 4), (1, 1), (3, 3), (4, 4)])
async def test_first_count_requires_reply_then_persists_without_changing_minutes(seeded_draft, requested, expected):
    user_id, draft_id, _kp1, _kp2 = seeded_draft
    runner = _make_runner(draft_id, user_id)
    async with async_session_factory() as db:
        draft = await load_draft(db, draft_id)
        draft.depth_type = "basic"
        await apply_minutes_choice(db, draft, 30)
        await db.commit()
        state = render_draft_state(draft)
        assert "initial_questions_recommended: 4" in state
        assert "initial_questions_maximum: 4" in state
        assert await ensure_confirm_card_revealed(db, draft_id) is False

    params = SetInitialQuestionCountParams(count=requested)
    assert "AWAITING_USER" in await runner._handlers["set_initial_question_count"](params)
    assert "NOT_READY" in await runner._handlers["offer_final_confirm"](NoParams())
    async with async_session_factory() as db:
        draft = await load_draft(db, draft_id)
        await append_message(db, draft, "user", "就按推荐" if requested is None else f"首次做 {requested} 题")
        await db.commit()
    out = await runner._handlers["set_initial_question_count"](params)
    assert f"已设为 {expected} 题" in out
    async with async_session_factory() as db:
        draft = await load_draft(db, draft_id)
        assert draft.initial_question_count == expected
        assert draft.daily_minutes == 30
        assert await ensure_confirm_card_revealed(db, draft_id) is True
        await db.commit()
        assert await ensure_confirm_card_revealed(db, draft_id) is False
        # 重新选时长须重新确认, 旧选择不能沿用。
        await apply_minutes_choice(db, draft, 5)
        await db.commit()
        assert draft.initial_question_count is None
        assert "initial_questions_recommended: 3" in render_draft_state(draft)
        assert await ensure_confirm_card_revealed(db, draft_id) is False


@pytest.mark.asyncio
async def test_first_count_rejects_unavailable_capacity_and_closed_draft(seeded_draft):
    user_id, draft_id, _kp1, _kp2 = seeded_draft
    runner = _make_runner(draft_id, user_id)
    handler = runner._handlers["set_initial_question_count"]
    assert "NOT_READY" in await handler(SetInitialQuestionCountParams(count=3))
    async with async_session_factory() as db:
        draft = await load_draft(db, draft_id)
        await apply_minutes_choice(db, draft, 30)
        await append_message(db, draft, "user", "首次做 20 题")
        await db.commit()
    assert "INVALID_COUNT" in await handler(SetInitialQuestionCountParams(count=20))
    async with async_session_factory() as db:
        draft = await load_draft(db, draft_id)
        assert draft.initial_question_count is None
        draft.status = "abandoned"
        await db.commit()
    assert "DRAFT_CLOSED" in await handler(SetInitialQuestionCountParams(count=3))


@pytest.mark.asyncio
async def test_conversation_minutes_reset_first_count_require_new_reply_and_reveal_confirm(seeded_draft):
    user_id, draft_id, _kp1, _kp2 = seeded_draft
    runner = _make_runner(draft_id, user_id)
    async with async_session_factory() as db:
        draft = await load_draft(db, draft_id)
        draft.depth_type = "basic"
        await apply_minutes_choice(db, draft, 30)
        await append_message(db, draft, "user", "首次做 2 题")
        await db.commit()
    await runner._handlers["set_initial_question_count"](SetInitialQuestionCountParams(count=2))
    assert "已展示" in await runner._handlers["offer_final_confirm"](NoParams())
    async with async_session_factory() as db:
        draft = await load_draft(db, draft_id)
        await append_message(db, draft, "user", "每天改成 5 分钟")
        await db.commit()
    out = await runner._handlers["set_daily_minutes"](GuidedMinutesRequest(daily_minutes=5))
    assert "首次学习预计安排 3 题" in out
    assert "AWAITING_USER" in await runner._handlers["set_initial_question_count"](SetInitialQuestionCountParams())
    assert "NOT_READY" in await runner._handlers["offer_final_confirm"](NoParams())
    async with async_session_factory() as db:
        draft = await load_draft(db, draft_id)
        assert draft.daily_minutes == 5 and draft.initial_question_count is None
        messages = await load_messages(db, draft_id)
        assert [m.content for m in messages if m.role == "user"][-1] == "每天改成 5 分钟"
        assert (messages[-1].meta or {})["daily_minutes_changed"] == 5
        assert await ensure_confirm_card_revealed(db, draft_id) is False
        await append_message(db, draft, "user", "可以，按推荐开始")
        await db.commit()
    assert "已设为 3 题" in await runner._handlers["set_initial_question_count"](SetInitialQuestionCountParams())
    async with async_session_factory() as db:
        assert await ensure_confirm_card_revealed(db, draft_id) is True
        await db.commit()
        assert await ensure_confirm_card_revealed(db, draft_id) is False
    # 重复相同设置不抹去已确认的首次题量。
    assert "ALREADY_SET" in await runner._handlers["set_daily_minutes"](GuidedMinutesRequest(daily_minutes=5))
    async with async_session_factory() as db:
        assert (await load_draft(db, draft_id)).initial_question_count == 3


@pytest.mark.asyncio
async def test_conversation_minutes_can_be_set_before_outline_and_reject_closed_draft(seeded_draft):
    user_id, draft_id, _kp1, _kp2 = seeded_draft
    runner = _make_runner(draft_id, user_id)
    async with async_session_factory() as db:
        draft = await load_draft(db, draft_id)
        draft.chapters_json = None
        draft.generation_status = "none"
        await append_message(db, draft, "user", "我每天可以学半小时")
        await db.commit()
    handler = runner._handlers["set_daily_minutes"]
    assert "大纲完成后" in await handler(GuidedMinutesRequest(daily_minutes=30))
    async with async_session_factory() as db:
        draft = await load_draft(db, draft_id)
        assert draft.daily_minutes == 30 and draft.initial_question_count is None
        draft.status = "abandoned"
        await db.commit()
    assert "DRAFT_CLOSED" in await handler(GuidedMinutesRequest(daily_minutes=20))


@pytest.mark.asyncio
async def test_minutes_card_can_be_reopened_after_setting_duration(seeded_draft):
    user_id, draft_id, _kp1, _kp2 = seeded_draft
    runner = _make_runner(draft_id, user_id)
    await runner._handlers["set_daily_minutes"](GuidedMinutesRequest(daily_minutes=20))
    out = await runner._handlers["offer_plan_time"](NoParams())
    assert "时长选择卡已展示" in out
    async with async_session_factory() as db:
        draft = await load_draft(db, draft_id)
        assert draft.daily_minutes == 20
        assert (await load_messages(db, draft_id))[-1].meta["card"] == "time_pick"


@pytest.mark.asyncio
async def test_preselected_minutes_get_first_count_prompt_when_generation_finishes(seeded_draft, monkeypatch):
    from app.services.guided_outline_generation import _chapter_kp_worker

    user_id, draft_id, _kp1, _kp2 = seeded_draft
    runner = _make_runner(draft_id, user_id)
    async with async_session_factory() as db:
        draft = await load_draft(db, draft_id)
        draft.depth_type = "basic"
        draft.generation_status = "generating"
        draft.chapters_json = [{"title": "入门规则", "kp_status": "queued", "knowledge_points": []}]
        await append_message(db, draft, "user", "每天学 20 分钟")
        await db.commit()
    await runner._handlers["set_daily_minutes"](GuidedMinutesRequest(daily_minutes=20))
    monkeypatch.setattr(
        agent_mod.outline_service,
        "generate_chapter_kps",
        AsyncMock(return_value=[{"title": "气与提子", "description": "棋子规则"}]),
    )
    from app.services.chapter_tasks import reserve_chapters

    async with async_session_factory() as db:
        await reserve_chapters(db, user_id, draft_id, 1, [0])
        await db.commit()
    await _chapter_kp_worker(draft_id, user_id, "围棋", "basic", [{"title": "入门规则"}], 0, revision=1)
    async with async_session_factory() as db:
        draft = await load_draft(db, draft_id)
        assert draft.daily_minutes == 20 and draft.generation_status == "completed"
        messages = await load_messages(db, draft_id)
        assert "沿用你之前的设置" in messages[-2].content
        assert "首次学习预计安排 2 题" in messages[-1].content
        assert "每天学多久" not in messages[-2].content
    # 用户尚未回应新估算，不能把生成前的时长声明当作首次题量确认。
    out = await runner._handlers["set_initial_question_count"](SetInitialQuestionCountParams())
    assert "AWAITING_USER" in out


@pytest.mark.asyncio
async def test_render_draft_state_includes_learning_mode(seeded_draft):
    from app.services.guided_outline_common import render_draft_state

    _user_id, draft_id, _kp1, _kp2 = seeded_draft
    async with async_session_factory() as db:
        draft = await load_draft(db, draft_id)
        text = render_draft_state(draft, [])
    assert "learning_mode: question_first" in text


# ---------------------------------------------------------------------------
# revise_outline 派发校验: 必须有主题且已选深度 (生成只能由卡片点选触发)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_revise_outline_requires_title(seeded_draft):
    user_id, draft_id, _kp1, _kp2 = seeded_draft
    async with async_session_factory() as db:
        draft = await load_draft(db, draft_id)
        draft.domain = None
        await db.commit()
    runner = _make_runner(draft_id, user_id)
    out = await runner._handlers["revise_outline"](ReviseOutlineParams(instruction="加一章"))
    assert out.startswith("NO_TITLE")


@pytest.mark.asyncio
async def test_revise_outline_requires_depth_and_guides_card_tap(seeded_draft):
    """种子草稿有主题无深度: 拒绝派发, 指引重新弹卡 + 明确请用户点卡。"""
    user_id, draft_id, _kp1, _kp2 = seeded_draft
    runner = _make_runner(draft_id, user_id)
    out = await runner._handlers["revise_outline"](ReviseOutlineParams(instruction="加一章"))
    assert out.startswith("NO_DEPTH")
    assert "fetch_depth_options" in out
    assert "卡片" in out
    # 深度仍为空, 未派发任何生成
    async with async_session_factory() as db:
        draft = await load_draft(db, draft_id)
        assert draft.depth_type is None


@pytest.mark.asyncio
async def test_revise_outline_dispatches_with_title_and_depth(seeded_draft, monkeypatch):
    user_id, draft_id, _kp1, _kp2 = seeded_draft
    async with async_session_factory() as db:
        draft = await load_draft(db, draft_id)
        draft.depth_type = "advanced"
        await db.commit()

    memo = AsyncMock()
    start = AsyncMock()
    monkeypatch.setattr(agent_mod, "run_memo_round", memo)
    monkeypatch.setattr(agent_mod, "start_outline_revision", start)

    runner = _make_runner(draft_id, user_id)
    out = await runner._handlers["revise_outline"](ReviseOutlineParams(instruction="加一章进阶内容"))
    assert "修订任务已启动" in out
    memo.assert_awaited_once()
    start.assert_awaited_once_with(draft_id, user_id, "加一章进阶内容")
