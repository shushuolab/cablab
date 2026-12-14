"""预约流水线「程序裁判完工」的集成测试。

覆盖: 生产故障回归 (首轮零产出即声明完工)、level-a 同会话修补、level-b 缺节独立补写、
降级闸门接受/拒绝、AgentError 后仍能补写, 以及实时 (渐进式) 路径的行为保持不变。

不触库: db=None, AI 调用在 resolve_ai_call 接缝处 mock (批量模式会注册学员工具,
但 mock 模型从不调用它们, 工具查询不会触库)。
"""

import json
import logging
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from app.schemas.easy_lesson import LessonOutline, SectionBrief
from app.services import script_generator
from app.services.agent_runner import AgentError
from app.services.model_resolver import ResolvedAICall


@pytest.fixture(autouse=True)
def no_database_materials(monkeypatch):
    from app.services import material_grounding

    monkeypatch.setattr(material_grounding, "load_context", AsyncMock(return_value=None))


# --- Mock AI 响应构造 (与 test_agent_runner.py 同模式) ---


def _make_response(content="", tool_calls=None, total_tokens=10):
    resp = MagicMock()
    message = MagicMock()
    message.content = content
    message.tool_calls = tool_calls
    choice = MagicMock()
    choice.message = message
    resp.choices = [choice]
    resp.usage = MagicMock()
    resp.usage.total_tokens = total_tokens
    return resp


def _silent(content="", total_tokens=10):
    """无 tool_calls 的响应 —— 新协议下即声明完工。"""
    return _make_response(content=content, tool_calls=None, total_tokens=total_tokens)


def _tool_call(call_id, name, args):
    tc = MagicMock()
    tc.id = call_id
    tc.function = MagicMock()
    tc.function.name = name
    tc.function.arguments = json.dumps(args, ensure_ascii=False)
    return tc


def _append(idx, text, call_id=None):
    return _make_response(
        tool_calls=[_tool_call(call_id or f"a{idx}", "append_section", {"section_index": idx, "content": text})]
    )


def _revise(idx, text, call_id=None):
    return _make_response(
        tool_calls=[_tool_call(call_id or f"r{idx}", "revise_section", {"section_index": idx, "content": text})]
    )


def _finalize(call_id="fin"):
    return _make_response(tool_calls=[_tool_call(call_id, "finalize_script", {})])


def _text(n: int) -> str:
    """造一段恰好 n 字的中文。"""
    return ("内容" * n)[:n]


def _outline(titles: list[str], target_chars: int) -> LessonOutline:
    return LessonOutline(
        overall_theme="测试主题",
        sections=[
            SectionBrief(section_index=i + 1, title=t, key_points=["要点"], target_chars=target_chars)
            for i, t in enumerate(titles)
        ],
    )


def _install_agent(monkeypatch, responses) -> list[dict]:
    """装上假模型并返回每轮入参快照。

    主会话与补写会话共用同一个 client (都来自同一个 resolved), 因此共用响应脚本,
    快照列表里能依次看到两条会话的全部轮次。
    """
    client = MagicMock()
    snapshots: list[dict] = []
    it = iter(responses)

    async def create_spy(**kwargs):
        snapshots.append({"messages": list(kwargs["messages"]), "tools": kwargs.get("tools")})
        item = next(it)
        if isinstance(item, BaseException):
            raise item
        return item

    client.chat.completions.create = AsyncMock(side_effect=create_spy)

    async def fake_resolve(db, user_id, function_point, temperature=None):
        return ResolvedAICall(client=client, model="test-model", temperature=0.8, enable_thinking=False)

    monkeypatch.setattr(script_generator, "resolve_ai_call", fake_resolve)
    return snapshots


async def _write(outline, responses, monkeypatch, *, target=200, progressive=False, finalized_cb=None):
    """装 mock 并跑一次 _agent_write_script, 返回文稿节列表。"""
    _install_agent(monkeypatch, responses)
    return await script_generator._agent_write_script(
        db=None,
        user_id=uuid4(),
        outline=outline,
        domain="D",
        kps=[script_generator.LessonKp(id=uuid4(), title="T", description="DD", mastery="partial")],
        target_word_count=target,
        max_word_count=int(target * 1.333),
        progressive=progressive,
        section_finalized_callback=finalized_cb,
    )


def _tool_names(snapshot) -> set[str]:
    return {t["function"]["name"] for t in snapshot["tools"]}


# ---------------------------------------------------------------------------
# 生产故障回归
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_first_turn_hallucinated_completion_is_rejected(monkeypatch, caplog) -> None:
    """回归 2026-09-04 生产故障: 首轮零产出即声明完工, 必须被驳回并救回来。"""
    caplog.set_level(logging.INFO)
    outline = _outline(["开篇", "收尾"], 100)
    hallucination = "未撰写任何内容。会话因重复空工具调用被终止。需要重新发起请求并立即开始调用工具撰写文稿。"

    responses = [
        _silent(hallucination),  # 第 1 轮就沉默, 一节没写 —— 旧协议下这里直接判失败
        _append(1, _text(100)),
        _append(2, _text(100)),
        _finalize(),
        _silent("全部写完"),
    ]
    sections = await _write(outline, responses, monkeypatch, target=200)

    assert sections == [_text(100), _text(100)]
    assert "产物校验未通过" in caplog.text
    assert "缺少第 1 节《开篇》" in caplog.text


@pytest.mark.asyncio
async def test_deficiency_list_is_injected_into_same_conversation(monkeypatch) -> None:
    """驳回时把具体缺陷回注到同一会话, 而不是新开一轮或发泛泛提醒。"""
    outline = _outline(["开篇", "收尾"], 100)
    responses = [_silent("写完了"), _append(1, _text(100)), _append(2, _text(100)), _finalize(), _silent()]

    snapshots = _install_agent(monkeypatch, responses)
    await script_generator._agent_write_script(
        db=None,
        user_id=uuid4(),
        outline=outline,
        domain="D",
        kps=[script_generator.LessonKp(id=uuid4(), title="T", description="DD", mastery="partial")],
        target_word_count=200,
        max_word_count=266,
        progressive=False,
    )

    # 第二次请求必须带上注入的缺陷清单
    injected = [m for m in snapshots[1]["messages"] if m.get("role") == "user"][-1]["content"]
    assert "系统校验结果" in injected
    assert "缺少第 1 节《开篇》" in injected
    assert "缺少第 2 节《收尾》" in injected
    assert "不计入产物" in injected


# ---------------------------------------------------------------------------
# level-a: 同会话修补
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_level_a_repairs_short_section_in_same_conversation(monkeypatch, caplog) -> None:
    """节数齐全但某节字数不足 -> 同会话注入, 模型 revise 后通过, 不触发独立补写。"""
    caplog.set_level(logging.INFO)
    outline = _outline(["开篇", "收尾"], 100)
    responses = [
        _append(1, _text(50)),  # 低于下限 80
        _append(2, _text(150)),
        _silent("写完了"),
        _revise(1, _text(100)),
        _finalize(),
        _silent("改好了"),
    ]
    sections = await _write(outline, responses, monkeypatch, target=200)

    assert sections == [_text(100), _text(150)]
    assert "低于下限" in caplog.text
    assert "进入独立补写" not in caplog.text


# ---------------------------------------------------------------------------
# level-b: 缺节独立补写
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_level_b_uses_narrow_toolset_after_level_a_exhausted(monkeypatch, caplog) -> None:
    """同会话驳回 2 轮后仍缺整节 -> 另开窄工具会话补写。"""
    caplog.set_level(logging.INFO)
    outline = _outline(["开篇", "收尾"], 100)
    section1 = _text(100)
    responses = [
        _append(1, section1),
        _silent("写完了"),  # 注入第 1 轮
        _silent("真的写完了"),  # 注入第 2 轮
        _silent("确定写完了"),  # 注入额度用尽, 主循环接受
        # --- 以下是补写会话 ---
        _append(2, _text(100), call_id="repair2"),
        _silent("补完了"),
    ]
    snapshots = _install_agent(monkeypatch, responses)
    sections = await script_generator._agent_write_script(
        db=None,
        user_id=uuid4(),
        outline=outline,
        domain="D",
        kps=[script_generator.LessonKp(id=uuid4(), title="T", description="DD", mastery="partial")],
        target_word_count=200,
        max_word_count=266,
        progressive=False,
    )

    assert sections == [section1, _text(100)]
    assert "进入独立补写" in caplog.text
    assert "独立补写结束" in caplog.text

    # 补写会话是第 5 次 create 调用, 工具集必须收窄到两个
    repair_snapshot = snapshots[4]
    assert _tool_names(repair_snapshot) == {"get_current_draft", "append_section"}

    # 补写系统提示词是精简版, 不是完整写作提示词
    repair_system = repair_snapshot["messages"][0]["content"]
    assert "INCOMPLETE" in repair_system
    assert "Final Checklist" not in repair_system

    # 补写任务描述要带上缺失节的标题/目标字数, 以及上一节结尾用于衔接
    repair_task = repair_snapshot["messages"][1]["content"]
    assert "第 2 节: 收尾" in repair_task
    assert "目标 100 字" in repair_task
    assert section1[-20:] in repair_task


@pytest.mark.asyncio
async def test_level_b_crash_is_swallowed_and_gate_rejects(monkeypatch, caplog) -> None:
    """补写会话自己崩了也不冒泡; 字数达不到降级门槛则由闸门判失败。"""
    caplog.set_level(logging.INFO)
    outline = _outline(["开篇", "收尾"], 100)
    responses = [
        _append(1, _text(100)),
        _silent(),
        _silent(),
        _silent(),
        # 补写会话三次 API 失败 (AGENT_TURN_RETRIES=2 -> 共 3 次尝试)
        ConnectionError("补写挂了"),
        ConnectionError("补写挂了"),
        ConnectionError("补写挂了"),
    ]
    _install_agent(monkeypatch, responses)

    # 缺 1 节, 总字数 100 < 门槛 int(0.75*200)=150 -> 闸门拒绝
    with pytest.raises(AgentError, match="校验未通过"):
        await script_generator._agent_write_script(
            db=None,
            user_id=uuid4(),
            outline=outline,
            domain="D",
            kps=[script_generator.LessonKp(id=uuid4(), title="T", description="DD", mastery="partial")],
            target_word_count=200,
            max_word_count=266,
            progressive=False,
        )

    assert "独立补写失败" in caplog.text


# ---------------------------------------------------------------------------
# 降级闸门
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_degradation_gate_accepts_single_missing_section(monkeypatch, caplog) -> None:
    """缺 1 节但总字数达标 -> 降级接受, 不整条判失败。"""
    caplog.set_level(logging.INFO)
    outline = _outline(["开篇", "展开", "收尾"], 100)
    responses = [
        _append(1, _text(150)),
        _append(2, _text(150)),
        _silent(),
        _silent(),
        _silent(),
        # 补写会话也没能补上第 3 节 (max_completion_rounds=1 -> 2 轮)
        _silent(),
        _silent(),
    ]
    sections = await _write(outline, responses, monkeypatch, target=300)

    assert sections == [_text(150), _text(150)]
    assert "降级接受部分文稿" in caplog.text


@pytest.mark.asyncio
async def test_gate_rejects_when_too_many_sections_missing(monkeypatch) -> None:
    """缺 2 节超出降级容忍 -> 抛 AgentError, 让课堂判失败交给调度器重试。"""
    outline = _outline(["开篇", "展开", "收尾"], 100)
    responses = [
        _append(1, _text(150)),
        _silent(),
        _silent(),
        _silent(),
        _silent(),
        _silent(),
    ]
    _install_agent(monkeypatch, responses)

    with pytest.raises(AgentError, match="校验未通过"):
        await script_generator._agent_write_script(
            db=None,
            user_id=uuid4(),
            outline=outline,
            domain="D",
            kps=[script_generator.LessonKp(id=uuid4(), title="T", description="DD", mastery="partial")],
            target_word_count=300,
            max_word_count=400,
            progressive=False,
        )


@pytest.mark.asyncio
async def test_gate_rejects_when_total_word_count_far_short(monkeypatch) -> None:
    """节数齐但总字数远低于门槛 -> 不降级, 判失败。"""
    outline = _outline(["开篇", "收尾"], 100)
    responses = [_append(1, _text(30)), _append(2, _text(30)), _silent(), _silent(), _silent()]
    _install_agent(monkeypatch, responses)

    with pytest.raises(AgentError, match="校验未通过"):
        await script_generator._agent_write_script(
            db=None,
            user_id=uuid4(),
            outline=outline,
            domain="D",
            kps=[script_generator.LessonKp(id=uuid4(), title="T", description="DD", mastery="partial")],
            target_word_count=200,
            max_word_count=266,
            progressive=False,
        )


@pytest.mark.asyncio
async def test_agent_error_then_level_b_recovers(monkeypatch, caplog) -> None:
    """主循环 API 挂了但已写第 1 节 -> 补写会话补上第 2 节, 最终校验通过。"""
    caplog.set_level(logging.INFO)
    outline = _outline(["开篇", "收尾"], 100)
    responses = [
        _append(1, _text(100)),
        ConnectionError("stream stalled"),
        ConnectionError("stream stalled"),
        ConnectionError("stream stalled"),
        # --- 补写会话 ---
        _append(2, _text(100), call_id="repair2"),
        _silent("补完了"),
    ]
    sections = await _write(outline, responses, monkeypatch, target=200)

    assert sections == [_text(100), _text(100)]
    assert "Agent 循环异常终止" in caplog.text
    assert "独立补写结束" in caplog.text


# ---------------------------------------------------------------------------
# 实时 (渐进式) 路径: 行为必须保持不变
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_progressive_salvage_accepts_partial_without_gate(monkeypatch, caplog) -> None:
    """实时课堂音频已推出, 不做产物校验: 有内容就采用。"""
    caplog.set_level(logging.INFO)
    finalized: list[int] = []

    async def on_finalized(idx, text):
        finalized.append(idx)

    outline = _outline(["开篇", "展开", "收尾"], 100)
    responses = [
        _append(1, _text(50)),  # 远低于任何门槛
        ConnectionError("boom"),
        ConnectionError("boom"),
        ConnectionError("boom"),
    ]
    sections = await _write(outline, responses, monkeypatch, target=300, progressive=True, finalized_cb=on_finalized)

    assert sections == [_text(50)]
    assert finalized == [1]
    assert "使用部分文稿" in caplog.text
    assert "降级接受部分文稿" not in caplog.text
    assert "校验未通过" not in caplog.text


@pytest.mark.asyncio
async def test_progressive_raises_when_nothing_written(monkeypatch) -> None:
    """实时课堂一节都没写 -> 仍然抛错。"""
    responses = [ConnectionError("boom"), ConnectionError("boom"), ConnectionError("boom")]
    _install_agent(monkeypatch, responses)

    with pytest.raises(AgentError):
        await script_generator._agent_write_script(
            db=None,
            user_id=uuid4(),
            outline=_outline(["开篇", "收尾"], 100),
            domain="D",
            kps=[script_generator.LessonKp(id=uuid4(), title="T", description="DD", mastery="partial")],
            target_word_count=200,
            max_word_count=266,
            progressive=True,
        )


@pytest.mark.asyncio
async def test_progressive_finalizes_last_section_when_model_skips_finalize(monkeypatch) -> None:
    """决策 6 的 bug 修复: 模型跳过 finalize_script 时最后一节也要定稿触发 TTS。"""
    finalized: list[int] = []

    async def on_finalized(idx, text):
        finalized.append(idx)

    outline = _outline(["开篇", "收尾"], 100)
    # 写完两节后直接沉默, 从不调用 finalize_script
    responses = [_append(1, _text(100)), _append(2, _text(100)), _silent("写完了")]
    sections = await _write(outline, responses, monkeypatch, target=200, progressive=True, finalized_cb=on_finalized)

    assert sections == [_text(100), _text(100)]
    # 第 1 节由 append 立即定稿, 第 2 节由成功路径的定稿补齐兜住
    assert sorted(finalized) == [1, 2]


@pytest.mark.asyncio
async def test_progressive_does_not_verify_on_silence(monkeypatch) -> None:
    """实时路径不传 completion_check: 首次沉默即返回, 不浪费轮次。"""
    outline = _outline(["开篇", "收尾"], 100)
    responses = [_append(1, _text(30)), _silent("就这样")]
    sections = await _write(outline, responses, monkeypatch, target=200, progressive=True)

    # 30 字远低于下限, 但实时路径不校验
    assert sections == [_text(30)]
