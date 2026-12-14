"""课堂偏好一次取数、写作共享与默认策略隔离；不调用外部AI。"""

from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from app.schemas.easy_lesson import LessonOutline, SectionBrief
from app.services import lesson_preferences, script_generator
from app.services.learning_preferences import render_preference_text


@pytest.mark.asyncio
async def test_freeze_reuses_snapshot_after_preference_and_requirement_changes(monkeypatch):
    lesson = SimpleNamespace(user_id=uuid4(), effective_kp_ids=[uuid4()], visual_draft={"asset_keys": ["saved"]})
    db = SimpleNamespace(flush=AsyncMock())
    load = AsyncMock(
        return_value=(
            {"style_note": "多用人物示意", "ai_notes": ["以官方资料为准"]},
            [("线程等待", "少文字，多流程图")],
        )
    )
    monkeypatch.setattr(lesson_preferences, "load_preference_data", load)
    snapshot = await lesson_preferences.freeze_lesson_preferences(db, lesson, "  本课不用人物  ")
    assert snapshot["requirements"] == "本课不用人物"
    assert "「线程等待」: 少文字，多流程图" in snapshot["learning_preferences"]
    assert "以官方资料为准" in snapshot["learning_preferences"]
    assert snapshot["script_style_guidance"] == ""
    assert lesson.visual_draft["asset_keys"] == ["saved"]
    load.assert_awaited_once_with(db, lesson.user_id, lesson.effective_kp_ids)
    load.side_effect = AssertionError("续跑不得重新读取偏好")
    again = await lesson_preferences.freeze_lesson_preferences(db, lesson, "改用新要求")
    assert again == snapshot
    snapshot["requirements"] = "调用方误改"
    assert lesson.visual_draft["preferences"]["requirements"] == "本课不用人物"
    db.flush.assert_awaited_once()


@pytest.mark.asyncio
async def test_default_writing_guidance_is_separate_from_user_preferences(monkeypatch):
    lesson = SimpleNamespace(user_id=uuid4(), effective_kp_ids=[uuid4()], visual_draft=None)
    monkeypatch.setattr(lesson_preferences, "load_preference_data", AsyncMock(return_value=(None, [("锁", None)])))
    snapshot = await lesson_preferences.freeze_lesson_preferences(SimpleNamespace(flush=AsyncMock()), lesson, "")
    assert snapshot["requirements"] == snapshot["learning_preferences"] == ""
    assert "Adaptive lesson presentation" in snapshot["script_style_guidance"]
    assert lesson_preferences.script_preference_block(snapshot) == snapshot["script_style_guidance"]


@pytest.mark.asyncio
@pytest.mark.parametrize("reserved", [False, True])
async def test_outline_and_writer_use_frozen_preferences_without_rereading_database(monkeypatch, reserved):
    snapshot = {
        "version": 1,
        "requirements": "本课少文字",
        "learning_preferences": "Knowledge-point wishes:\n- 「线程」: 多用关系图\nStyle note: 多用人物",
        "script_style_guidance": "",
    }
    outline = AsyncMock(
        return_value=LessonOutline(
            overall_theme="线程等待",
            sections=[SectionBrief(section_index=1, title="等待关系", key_points=["等待原因"], target_chars=100)],
        )
    )
    writer = AsyncMock(return_value=["冻结的文稿"])
    monkeypatch.setattr(script_generator, "_generate_outline", outline)
    monkeypatch.setattr(script_generator, "_agent_write_script", writer)
    monkeypatch.setattr(
        script_generator, "build_preference_block", AsyncMock(side_effect=AssertionError("不得重读最新偏好"))
    )
    for name in ("build_kp_snapshot_block", "build_learner_summary_block", "build_reference_links_block"):
        monkeypatch.setattr(script_generator, name, AsyncMock(return_value=""))
    generate = script_generator.generate_reserved_lesson_script if reserved else script_generator.generate_lesson_script
    await generate(
        db=None,
        user_id=uuid4(),
        domain="测试",
        kps=[script_generator.LessonKp(id=uuid4(), title="线程", description="等待关系", mastery="unknown")],
        requirements="之后修改的新要求",
        preference_snapshot=snapshot,
    )
    for call in (outline.await_args, writer.await_args):
        assert call.kwargs["requirements"] == "本课少文字"
        block = call.kwargs["pref_block"]
        assert snapshot["learning_preferences"] in block
        assert "custom requirements take precedence" in block
        assert "之后修改的新要求" not in block


def test_snapshot_text_keeps_existing_size_limit_and_source_labels():
    text = render_preference_text(
        {"style_note": "流程图", "general_notes": ["长要求" * 100] * 5}, [("线程", "仅限线程示例")], budget=350
    )
    assert len(text) <= 353
    assert "Style note: 流程图" in text
    assert "<learning_preferences>" not in text
