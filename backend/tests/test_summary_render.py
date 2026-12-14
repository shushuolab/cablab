"""render_summary_content 纯单元测试 (无 DB, 独立无 fixture 文件)。"""

from app.services.summary_service import render_summary_content


def test_json_slots_render_labeled_lines():
    content = '{"overall": "整体不错", "highlight": "A 全对", "suggestion": "复习 B"}'
    assert render_summary_content(content) == "总评: 整体不错\n亮点: A 全对\n建议: 复习 B"


def test_json_empty_slots_skipped():
    content = '{"overall": "整体不错", "highlight": "", "suggestion": "复习 B"}'
    assert render_summary_content(content) == "总评: 整体不错\n建议: 复习 B"


def test_legacy_markdown_returned_verbatim():
    content = "## 总体评价\n表现不错, 继续保持。"
    assert render_summary_content(content) == content


def test_brace_prefixed_broken_json_returned_verbatim():
    content = "{这不是 JSON"
    assert render_summary_content(content) == content


def test_json_without_slots_returned_verbatim():
    content = '{"foo": "bar"}'
    assert render_summary_content(content) == content


def test_none_and_blank():
    assert render_summary_content(None) == ""
    assert render_summary_content("   ") == ""
