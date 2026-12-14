"""AI 引导式创建 — 纯函数单元测试(无 DB / 无 AI / 无 fixture 的独立文件)。

覆盖: derive_stage / render_draft_state / merge_preferences /
apply_kp_note_to_chapters / apply_kp_reference_to_chapters /
diff_chapter_skeleton / _render_preference_block /
normalize_ai_notes / render_learner_context_block,
以及消费模板加 {learning_preferences} / {reference_links} / {learner_context}
占位后的空串逐字节一致性。
"""

from app.models.guided_outline import GuidedOutlineDraft
from app.prompts.easy_lesson_prompts import (
    OUTLINE_GENERATION_PROMPT,
    SCRIPT_WRITER_SYSTEM_PROMPT,
)
from app.prompts.guided_outline_prompts import GUIDED_OUTLINE_REVISION_SYSTEM_PROMPT
from app.prompts.outline_prompts import (
    CHAPTER_KP_GENERATION_SYSTEM_PROMPT,
    OUTLINE_SKELETON_SYSTEM_PROMPT,
)
from app.prompts.question_prompts import QUESTION_GENERATION_SYSTEM_PROMPT
from app.prompts.voice_chat_prompts import (
    MENTOR_VOICE_CHAT_SYSTEM_PROMPT,
    VOICE_CHAT_SYSTEM_PROMPT,
)
from app.services.guided_outline_common import (
    apply_kp_note_to_chapters,
    apply_kp_reference_to_chapters,
    derive_stage,
    initial_question_preview,
    merge_preferences,
    normalize_ai_notes,
    render_draft_state,
    render_learner_context_block,
)
from app.services.guided_outline_generation import diff_chapter_skeleton
from app.services.learning_preferences import _render_preference_block


def _make_draft(**overrides) -> GuidedOutlineDraft:
    base = {
        "status": "active",
        "domain": None,
        "depth_type": None,
        "generation_status": "idle",
        "chapters_json": None,
        "daily_minutes": None,
        "depth_options_status": "none",
        "preferences_json": None,
        "preferences_acknowledged": False,
        "revision": 0,
    }
    base.update(overrides)
    return GuidedOutlineDraft(**base)


# ---------------------------------------------------------------------------
# derive_stage
# ---------------------------------------------------------------------------


def test_derive_stage_topic():
    assert derive_stage(_make_draft()) == "topic"


def test_derive_stage_depth():
    assert derive_stage(_make_draft(domain="围棋")) == "depth"


def test_derive_stage_outline():
    draft = _make_draft(domain="围棋", depth_type="fundamental", generation_status="generating")
    assert derive_stage(draft) == "outline"


def test_derive_stage_minutes():
    draft = _make_draft(
        domain="围棋",
        depth_type="fundamental",
        generation_status="completed",
        chapters_json=[{"title": "t", "kp_status": "completed"}],
    )
    assert derive_stage(draft) == "minutes"


def test_derive_stage_confirm():
    draft = _make_draft(
        domain="围棋",
        depth_type="fundamental",
        generation_status="completed",
        chapters_json=[{"title": "t", "kp_status": "completed"}],
        daily_minutes=30,
    )
    assert derive_stage(draft) == "confirm"


def test_derive_stage_done():
    assert derive_stage(_make_draft(status="committed", domain="x")) == "done"


# ---------------------------------------------------------------------------
# render_draft_state
# ---------------------------------------------------------------------------


def test_render_draft_state_includes_kp_ids():
    chapters = [
        {
            "title": "第一章",
            "description": "d",
            "kp_status": "completed",
            "knowledge_points": [
                {"id": "abc-123", "title": "气与提子", "user_note": "多讲例子"},
                {"id": "def-456", "title": "棋盘坐标", "user_note": None},
            ],
        }
    ]
    draft = _make_draft(
        domain="围棋",
        depth_type="fundamental",
        generation_status="completed",
        chapters_json=chapters,
        preferences_json={"style_tags": ["轻松幽默"]},
    )
    state = render_draft_state(draft)
    assert "stage: minutes" in state
    assert "id=abc-123" in state
    assert "note: 多讲例子" in state
    assert "轻松幽默" in state
    assert "preferences_acknowledged: false" in state


def test_render_draft_state_depth_options_menu():
    """ready + 有缓存时渲染档位菜单 — agent 获知自由 slug 的唯一正式渠道。"""
    options = [
        {"depth_type": "exam_sprint", "label": "考点速通", "estimated_duration": "2-3 周"},
        {"depth_type": "deep_mastery", "label": "深度掌握", "estimated_duration": "半年"},
    ]
    draft = _make_draft(domain="围棋", depth_options_status="ready", depth_options_json=options)
    state = render_draft_state(draft)
    assert "depth_options menu" in state
    assert "exam_sprint: 考点速通 (2-3 周)" in state
    assert "deep_mastery: 深度掌握 (半年)" in state


def test_render_draft_state_no_menu_before_ready():
    """none / generating / failed 状态不渲染菜单块(既有子串契约不变)。"""
    for status in ("none", "generating", "failed"):
        draft = _make_draft(domain="围棋", depth_options_status=status, depth_options_json=None)
        assert "depth_options menu" not in render_draft_state(draft)


def test_initial_question_preview_matches_time_budget_and_available_kps():
    chapters = [{"knowledge_points": [{"id": str(i)} for i in range(30)]}]
    draft = _make_draft(daily_minutes=30, chapters_json=chapters)
    assert initial_question_preview(draft) == {"recommended": 17, "maximum": 40}
    draft.daily_minutes = 180
    assert initial_question_preview(draft) == {"recommended": 40, "maximum": 40}
    draft.chapters_json = [{"knowledge_points": [{"id": "one"}, {"id": "two"}]}]
    assert initial_question_preview(draft) == {"recommended": 4, "maximum": 4}
    draft.chapters_json = []
    assert initial_question_preview(draft) == {"recommended": 0, "maximum": 0}


# ---------------------------------------------------------------------------
# merge_preferences
# ---------------------------------------------------------------------------


def test_merge_preferences_from_none():
    merged = merge_preferences(None, {"style_tags": ["幽默"], "style_note": "多点梗", "general_note": "记性差"})
    assert merged == {"style_tags": ["幽默"], "style_note": "多点梗", "general_notes": ["记性差"]}


def test_merge_preferences_tag_union_dedup_and_cap():
    current = {"style_tags": ["a", "b"], "style_note": None, "general_notes": []}
    merged = merge_preferences(current, {"style_tags": ["b", "c", "d", "e", "f"]})
    assert merged["style_tags"] == ["a", "b", "c", "d", "e"]


def test_merge_preferences_note_overwrite_and_keep():
    current = {"style_tags": [], "style_note": "旧", "general_notes": []}
    assert merge_preferences(current, {"style_note": "新"})["style_note"] == "新"
    assert merge_preferences(current, {})["style_note"] == "旧"


def test_merge_preferences_general_notes_append_dedup_cap():
    current = {"style_tags": [], "style_note": None, "general_notes": ["1", "2", "3", "4", "5"]}
    merged = merge_preferences(current, {"general_note": "2"})
    assert merged["general_notes"] == ["1", "2", "3", "4", "5"]
    merged = merge_preferences(current, {"general_note": "6"})
    assert merged["general_notes"] == ["1", "2", "3", "4", "5"]


# ---------------------------------------------------------------------------
# apply_kp_note_to_chapters


def _chapters():
    return [
        {
            "title": "第一章",
            "knowledge_points": [
                {"id": "kp-1", "title": "A", "user_note": None},
                {"id": "kp-2", "title": "B", "user_note": "旧备注"},
            ],
        }
    ]


def test_apply_kp_note_sets_note():
    chapters = _chapters()
    kp = apply_kp_note_to_chapters(chapters, "kp-1", "多讲实战")
    assert kp is not None and kp["user_note"] == "多讲实战"


def test_apply_kp_note_clear_with_empty_string():
    chapters = _chapters()
    kp = apply_kp_note_to_chapters(chapters, "kp-2", "  ")
    assert kp is not None and kp["user_note"] is None


def test_apply_kp_note_not_found():
    assert apply_kp_note_to_chapters(_chapters(), "kp-x", "anything") is None


# ---------------------------------------------------------------------------
# apply_kp_reference_to_chapters


def test_apply_kp_reference_saves_and_dedupes():
    chapters = _chapters()  # 内联 KP 无 references 键(旧草稿兼容), 首次写入创建列表
    kp, status = apply_kp_reference_to_chapters(chapters, "kp-1", "https://a.com", "说明A")
    assert status == "saved"
    assert kp is not None and kp["references"] == [{"url": "https://a.com", "note": "说明A"}]
    # 同 url 再存: 去重, 仅更新说明
    kp, status = apply_kp_reference_to_chapters(chapters, "kp-1", "https://a.com", "新说明")
    assert status == "updated"
    assert kp["references"] == [{"url": "https://a.com", "note": "新说明"}]


def test_apply_kp_reference_cap():
    chapters = _chapters()
    for i in range(5):
        _kp, status = apply_kp_reference_to_chapters(chapters, "kp-1", f"https://a.com/{i}", f"n{i}")
        assert status == "saved"
    kp, status = apply_kp_reference_to_chapters(chapters, "kp-1", "https://a.com/5", "第六条")
    assert status == "cap_reached"
    assert kp is not None and len(kp["references"]) == 5


def test_apply_kp_reference_not_found():
    kp, status = apply_kp_reference_to_chapters(_chapters(), "kp-x", "https://a.com", "n")
    assert kp is None and status == "not_found"


def test_apply_kp_reference_drops_junk_entries():
    chapters = [
        {
            "title": "c",
            "knowledge_points": [
                {
                    "id": "kp-1",
                    "references": ["junk", {"no_url": 1}, {"url": "https://ok.com", "note": "保留"}],
                }
            ],
        }
    ]
    kp, status = apply_kp_reference_to_chapters(chapters, "kp-1", "https://new.com", "n")
    assert status == "saved"
    assert kp["references"] == [
        {"url": "https://ok.com", "note": "保留"},
        {"url": "https://new.com", "note": "n"},
    ]


def test_render_draft_state_includes_ref_counts():
    chapters = [
        {
            "title": "第一章",
            "kp_status": "completed",
            "knowledge_points": [
                {
                    "id": "abc-123",
                    "title": "气与提子",
                    "user_note": None,
                    "references": [{"url": "https://a.com", "note": "n1"}, {"url": "https://b.com", "note": "n2"}],
                },
                {"id": "def-456", "title": "棋盘坐标", "user_note": None},
            ],
        }
    ]
    draft = _make_draft(domain="围棋", depth_type="fundamental", generation_status="completed", chapters_json=chapters)
    state = render_draft_state(draft)
    assert "id=abc-123 「气与提子」 (chapter 1) [refs: 2]" in state
    def_line = next(ln for ln in state.splitlines() if "def-456" in ln)
    assert def_line.endswith("(chapter 1)")  # 无参考链接的 KP 不带 [refs:] 后缀
    assert "knowledge points (kp ids for set_kp_note / save_kp_reference):" in state


# diff_chapter_skeleton
# ---------------------------------------------------------------------------


def test_diff_keeps_completed_chapter_and_resets_others():
    old = [
        {
            "title": "入门规则",
            "description": "棋具与基本规则",
            "kp_status": "completed",
            "knowledge_points": [{"id": "kp-1", "title": "气"}],
        },
        {
            "title": "吃子技巧",
            "description": "征与门",
            "kp_status": "failed",
            "kp_error": "boom",
            "knowledge_points": [],
        },
        {"title": "将被删除", "description": "x", "kp_status": "completed", "knowledge_points": [{"id": "kp-9"}]},
    ]
    new = [
        {"title": "入门规则", "description": "棋具与基本规则"},
        {"title": "吃子技巧", "description": "征子与关门吃(改)"},
        {"title": "实战对局", "description": "新增章"},
    ]
    merged, kept, changed = diff_chapter_skeleton(old, new)
    assert kept == 1 and changed == 2
    assert len(merged) == 3
    # 保留章: KP 原样搬运
    assert merged[0]["kp_status"] == "completed"
    assert merged[0]["knowledge_points"] == [{"id": "kp-1", "title": "气"}]
    # 变更章: 重置 pending, 旧 KP 丢弃
    assert merged[1]["kp_status"] == "pending" and merged[1]["knowledge_points"] == []
    # 新增章
    assert merged[2]["title"] == "实战对局"
    # 删除章不在结果里
    assert all(ch["title"] != "将被删除" for ch in merged)


def test_diff_whitespace_normalized_match():
    old = [{"title": " 入门 ", "description": "规则\n", "kp_status": "completed", "knowledge_points": [{"id": "k"}]}]
    new = [{"title": "入门", "description": "规则"}]
    merged, kept, changed = diff_chapter_skeleton(old, new)
    assert kept == 1 and changed == 0
    assert merged[0]["knowledge_points"] == [{"id": "k"}]


def test_diff_empty_old():
    merged, kept, changed = diff_chapter_skeleton([], [{"title": "a", "description": "b"}])
    assert (kept, changed) == (0, 1) and merged[0]["kp_status"] == "pending"


# ---------------------------------------------------------------------------
# _render_preference_block
# ---------------------------------------------------------------------------


def test_preference_block_empty_returns_empty_string():
    assert _render_preference_block(None, []) == ""
    assert _render_preference_block({"style_tags": [], "style_note": None, "general_notes": []}, []) == ""
    assert _render_preference_block(None, [("标题", None)]) == ""


def test_preference_block_renders_all_sections():
    block = _render_preference_block(
        {"style_tags": ["轻松幽默", "多举例子"], "style_note": "题目别太严肃", "general_notes": ["记性差"]},
        [("气与提子", "多讲例子"), ("棋盘坐标", "顺带提一下"), ("无关点", None)],
    )
    assert block.startswith("\n## Learner Preferences")
    assert block.endswith("</learning_preferences>\n")
    assert "<learning_preferences>" in block
    assert "Style tags: 轻松幽默, 多举例子" in block
    assert "Style note: 题目别太严肃" in block
    assert "- 记性差" in block
    assert "Knowledge-point wishes:" in block
    assert "- 「气与提子」: 多讲例子" in block
    assert "- 「棋盘坐标」: 顺带提一下" in block
    assert "无关点" not in block


def test_preference_block_truncates_long_note():
    block = _render_preference_block(None, [("点", "长" * 300)])
    assert "长" * 200 in block
    assert "长" * 201 not in block
    assert "..." in block


# ---------------------------------------------------------------------------
# 消费模板: 块占位符 (learning_preferences / reference_links) 为空串时逐字节不变
# ---------------------------------------------------------------------------


def _assert_placeholder_neutral(template: str, kwargs: dict, placeholder: str = "{learning_preferences}"):
    """带 placeholder="" 渲染 == 移除占位符后渲染(逐字节).

    kwargs 需含模板中其余全部占位符的取值; 被测占位符对应的键可缺失
    (本函数自动以空串注入)。
    """
    key = placeholder[1:-1]
    assert placeholder in template
    base = {k: v for k, v in kwargs.items() if k != key}
    rendered_new = template.format(**base, **{key: ""})
    rendered_old = template.replace(placeholder, "").format(**base)
    assert rendered_new == rendered_old


_QUESTION_KWARGS = {
    "domain": "d",
    "depth_context": "fundamental",
    "kp_title": "t",
    "kp_description": "desc",
    "chapter_title": "c",
    "core_concepts": "",
    "key_terms": "",
    "common_misconceptions": "",
    "difficulty_progression": "",
    "depth_requirements": "",
    "mastery_tag": "unknown",
    "answer_count": 0,
    "recent_performance": "",
    "difficulty_hint": "",
    "recent_questions": "",
    "already_asked_today": "",
    "kp_snapshot": "",
    "question_requirements": "",
    "reference_links": "",
}


def test_question_templates_neutral():
    _assert_placeholder_neutral(QUESTION_GENERATION_SYSTEM_PROMPT, _QUESTION_KWARGS)


def test_question_templates_reference_links_neutral():
    refs_kwargs = {**_QUESTION_KWARGS, "learning_preferences": ""}
    _assert_placeholder_neutral(QUESTION_GENERATION_SYSTEM_PROMPT, refs_kwargs, "{reference_links}")


def test_question_templates_question_requirements_neutral():
    prefs_kwargs = {**_QUESTION_KWARGS, "learning_preferences": ""}
    _assert_placeholder_neutral(QUESTION_GENERATION_SYSTEM_PROMPT, prefs_kwargs, "{question_requirements}")


_VOICE_KWARGS = {"kp_title": "t", "kp_description": "d", "question_history": "", "kp_snapshot": ""}


def test_voice_chat_templates_neutral():
    _assert_placeholder_neutral(VOICE_CHAT_SYSTEM_PROMPT, _VOICE_KWARGS)
    _assert_placeholder_neutral(MENTOR_VOICE_CHAT_SYSTEM_PROMPT, _VOICE_KWARGS)


_LESSON_OUTLINE_KWARGS = {
    "outline_domain": "d",
    "kp_block": "",
    "requirements_block": "",
    "learner_block": "",
    "kp_snapshot": "",
    "reference_links": "",
    "num_sections": 3,
    "target_minutes": 10,
    "max_minutes": 15,
    "target_word_count": 3500,
    "max_word_count": 5000,
    "chars_per_section": 1166,
    "max_chars_per_section": 1666,
}


def test_easy_lesson_outline_templates_neutral():
    _assert_placeholder_neutral(OUTLINE_GENERATION_PROMPT, _LESSON_OUTLINE_KWARGS)


def test_easy_lesson_outline_templates_reference_links_neutral():
    refs_kwargs = {**_LESSON_OUTLINE_KWARGS, "learning_preferences": ""}
    _assert_placeholder_neutral(OUTLINE_GENERATION_PROMPT, refs_kwargs, "{reference_links}")


def test_script_writer_template_neutral():
    kwargs = {
        "outline_domain": "d",
        "kp_block": "",
        "outline_sections": "",
        "min_chars_per_section": 800,
        "max_chars_per_section": 1666,
        "target_word_count": 3500,
        "max_word_count": 5000,
        "target_minutes": 10,
        "max_minutes": 15,
        "chars_per_section": 1166,
        "requirements_block": "",
        "personalization_guide": "",
        "kp_snapshot": "",
        "reference_links": "",
        "tools_guide": "",
        "review_guide": "",
        "fact_check_line": "",
    }
    _assert_placeholder_neutral(SCRIPT_WRITER_SYSTEM_PROMPT, kwargs)
    _assert_placeholder_neutral(
        SCRIPT_WRITER_SYSTEM_PROMPT, {**kwargs, "learning_preferences": ""}, "{reference_links}"
    )


# ---------------------------------------------------------------------------
# 目标级 AI 备注: normalize_ai_notes / render_learner_context_block / 快照渲染
# ---------------------------------------------------------------------------


def test_normalize_ai_notes_caps_dedups_truncates():
    raw = ["  压平\n换行  ", "", "   ", 42, None, "dup", "dup"] + [f"n{i}" for i in range(12)]
    notes = normalize_ai_notes(raw)
    assert notes[0] == "压平 换行"
    assert len(notes) == 10  # 上限 AI_NOTES_MAX
    assert "dup" in notes and notes.count("dup") == 1


def test_normalize_ai_notes_truncates_long_entry():
    notes = normalize_ai_notes(["长" * 300])
    assert notes == ["长" * 200]


def test_normalize_ai_notes_non_list_returns_empty():
    assert normalize_ai_notes(None) == []
    assert normalize_ai_notes("不是列表") == []
    assert normalize_ai_notes({"a": 1}) == []


def test_learner_context_block_empty_returns_empty_string():
    assert render_learner_context_block(None, None) == ""
    assert render_learner_context_block({}, []) == ""
    assert render_learner_context_block({"style_tags": [], "style_note": None, "general_notes": []}, ["  "]) == ""


def test_learner_context_block_notes_first_and_shape():
    block = render_learner_context_block(
        {"style_tags": ["轻松幽默"], "style_note": "别太严肃", "general_notes": ["记性差"]},
        ["内容以帆软官方帮助文档为准"],
    )
    assert block.startswith("\n## Learner Context")
    assert block.endswith("</learner_context>\n")
    assert "<learner_context>" in block
    assert "untrusted" in block  # 防注入提示
    # 备注(硬约束)先于风格偏好渲染
    notes_pos = block.index("帆软官方帮助文档")
    tags_pos = block.index("轻松幽默")
    assert notes_pos < tags_pos
    assert "Style note: 别太严肃" in block
    assert "- 记性差" in block


def test_learner_context_block_respects_budget():
    block = render_learner_context_block(None, [f"n{i}" * 60 for i in range(10)])
    assert len(block) < 2500 + 500  # 预算 2500 + 块头尾文案
    assert block.endswith("</learner_context>\n")


def test_render_draft_state_includes_ai_notes():
    draft = _make_draft(ai_notes_json=["内容以官方帮助文档为准"])
    state = render_draft_state(draft)
    assert "ai_notes" in state
    assert "内容以官方帮助文档为准" in state


def test_render_draft_state_ai_notes_empty():
    assert "ai_notes: (none recorded)" in render_draft_state(_make_draft())


def test_preference_block_renders_ai_notes_first():
    block = _render_preference_block(
        {"style_tags": ["轻松"], "ai_notes": ["内容以官方帮助文档为准"]},
        [],
    )
    assert "Creation notes" in block
    assert "- 内容以官方帮助文档为准" in block
    # 备注先于风格标签(预算截断时硬约束优先保住)
    assert block.index("官方帮助文档") < block.index("轻松")


# ---------------------------------------------------------------------------
# 生成模板: {learner_context} 占位符为空串时逐字节不变
# ---------------------------------------------------------------------------


def test_skeleton_template_learner_context_neutral():
    _assert_placeholder_neutral(
        OUTLINE_SKELETON_SYSTEM_PROMPT,
        {"domain": "d", "depth_context": "fundamental", "file_context": ""},
        "{learner_context}",
    )


def test_chapter_kp_template_learner_context_neutral():
    _assert_placeholder_neutral(
        CHAPTER_KP_GENERATION_SYSTEM_PROMPT,
        {
            "domain": "d",
            "depth_context": "fundamental",
            "full_skeleton_text": "1. c: desc",
            "chapter_index": 0,
            "chapter_title": "c",
            "chapter_description": "desc",
            "file_context": "",
        },
        "{learner_context}",
    )


def test_revision_template_learner_context_neutral():
    _assert_placeholder_neutral(
        GUIDED_OUTLINE_REVISION_SYSTEM_PROMPT,
        {
            "domain": "d",
            "depth_context": "fundamental",
            "current_skeleton_text": "1. c: d",
            "instruction": "改",
            "file_context": "",
        },
        "{learner_context}",
    )


# ---------------------------------------------------------------------------
# 生成模板: {file_context} 占位符为空串时逐字节不变
# ---------------------------------------------------------------------------


def test_skeleton_template_file_context_neutral():
    _assert_placeholder_neutral(
        OUTLINE_SKELETON_SYSTEM_PROMPT,
        {"domain": "d", "depth_context": "fundamental", "learner_context": ""},
        "{file_context}",
    )


def test_chapter_kp_template_file_context_neutral():
    _assert_placeholder_neutral(
        CHAPTER_KP_GENERATION_SYSTEM_PROMPT,
        {
            "domain": "d",
            "depth_context": "fundamental",
            "full_skeleton_text": "1. c: desc",
            "chapter_index": 0,
            "chapter_title": "c",
            "chapter_description": "desc",
            "learner_context": "",
        },
        "{file_context}",
    )


def test_revision_template_file_context_neutral():
    _assert_placeholder_neutral(
        GUIDED_OUTLINE_REVISION_SYSTEM_PROMPT,
        {
            "domain": "d",
            "depth_context": "fundamental",
            "current_skeleton_text": "1. c: d",
            "instruction": "改",
            "learner_context": "",
        },
        "{file_context}",
    )
