"""_verify_script_sections 的纯单元测试。

产物校验是「沉默即完成」协议的裁判: 硬判据只看产物 (节数齐全 / 每节字数 / 总字数),
软提醒 (超长 / 工具卫生 / 疑似正文泄漏) 只用于让反馈文案更精确, 永不单独判死。

本文件是纯同步、无 fixture 的 —— 按项目约定不与触库的异步测试混在同一文件里。
"""

from collections import Counter

from app.schemas.easy_lesson import LessonOutline, SectionBrief
from app.services.script_generator import (
    PROSE_LEAK_MIN_CHARS,
    SECTION_MAX_RATIO,
    SECTION_MIN_RATIO,
    TOTAL_MAX_RATIO,
    TOTAL_MIN_RATIO,
    _verify_script_sections,
)


def _outline(n_sections: int = 2, target_chars: int = 100) -> LessonOutline:
    return LessonOutline(
        overall_theme="测试主题",
        sections=[
            SectionBrief(
                section_index=i,
                title=f"第{i}节",
                key_points=["要点"],
                target_chars=target_chars,
            )
            for i in range(1, n_sections + 1)
        ],
    )


def _text(n: int) -> str:
    """造一段恰好 n 字的中文。"""
    return ("内容" * n)[:n]


# 每节 target=100 -> 下限 80, 上限 120; 总目标 200 -> 下限 180, 上限 266
_OUTLINE = _outline(2, 100)
_ALL_TOOLS = Counter({"get_current_draft": 1, "check_word_count": 1, "finalize_script": 1})


def test_complete_script_within_range_passes() -> None:
    v = _verify_script_sections(_OUTLINE, {1: _text(100), 2: _text(100)}, 200, _ALL_TOOLS)

    assert v.ok is True
    assert v.missing_sections == []
    assert v.hard_deficiencies == []
    assert v.soft_warnings == []
    assert v.section_chars == {1: 100, 2: 100}
    assert v.total_chars == 200
    assert v.target_total == 200


def test_missing_tail_section_is_hard() -> None:
    v = _verify_script_sections(_OUTLINE, {1: _text(100)}, 200, _ALL_TOOLS)

    assert v.ok is False
    assert v.missing_sections == [2]
    assert len(v.hard_deficiencies) >= 1
    assert any("缺少第 2 节" in d and "append_section" in d for d in v.hard_deficiencies)


def test_blank_section_counts_as_missing() -> None:
    v = _verify_script_sections(_OUTLINE, {1: _text(100), 2: "   \n  "}, 200, _ALL_TOOLS)

    assert v.ok is False
    assert v.missing_sections == [2]
    # 空白节不计入字数统计
    assert 2 not in v.section_chars


def test_empty_draft_reports_every_section_missing() -> None:
    v = _verify_script_sections(_OUTLINE, {}, 200, _ALL_TOOLS)

    assert v.ok is False
    assert v.missing_sections == [1, 2]
    assert v.total_chars == 0
    # 一节都没写时, 不应再叠加一条冗余的"总字数不足"
    assert not any("总字数" in d for d in v.hard_deficiencies)


def test_short_section_is_hard_deficiency() -> None:
    floor = int(100 * SECTION_MIN_RATIO)
    v = _verify_script_sections(_OUTLINE, {1: _text(floor - 1), 2: _text(150)}, 200, _ALL_TOOLS)

    assert v.ok is False
    assert v.missing_sections == []
    assert any("第 1 节" in d and "低于下限" in d and "revise_section" in d for d in v.hard_deficiencies)


def test_section_at_exact_floor_passes() -> None:
    floor = int(100 * SECTION_MIN_RATIO)
    v = _verify_script_sections(_OUTLINE, {1: _text(floor), 2: _text(120)}, 200, _ALL_TOOLS)

    assert not any("第 1 节" in d for d in v.hard_deficiencies)


def test_overlong_section_is_soft_only() -> None:
    ceiling = int(100 * SECTION_MAX_RATIO)
    # 总目标 200: 实际 230 字既过总下限 180 也没超总上限 266, 只有单节超长
    v = _verify_script_sections(_OUTLINE, {1: _text(ceiling + 10), 2: _text(100)}, 200, _ALL_TOOLS)

    # 超长不值得让一篇完整的课堂失败
    assert v.ok is True
    assert v.hard_deficiencies == []
    assert any("第 1 节" in w and "超出上限" in w for w in v.soft_warnings)
    assert not any("总字数" in w for w in v.soft_warnings)


def test_total_below_floor_is_hard_even_when_every_section_passes() -> None:
    # 每节恰好踩在下限 80, 单节都合格; 总字数 160 < 180 -> 由总字数闸门拦下
    floor = int(100 * SECTION_MIN_RATIO)
    v = _verify_script_sections(_OUTLINE, {1: _text(floor), 2: _text(floor)}, 200, _ALL_TOOLS)

    assert v.ok is False
    assert v.missing_sections == []
    assert not any("第 1 节" in d or "第 2 节" in d for d in v.hard_deficiencies)
    assert any("总字数" in d and "低于下限" in d for d in v.hard_deficiencies)
    assert v.total_chars == 160
    assert int(200 * TOTAL_MIN_RATIO) == 180


def test_total_above_ceiling_is_soft_only() -> None:
    # 总目标压到 100, 上限 133; 两节各 100 字 -> 总 200 超上限但每节都合格
    v = _verify_script_sections(_OUTLINE, {1: _text(100), 2: _text(100)}, 100, _ALL_TOOLS)

    assert v.ok is True
    assert any("总字数" in w and "超出上限" in w for w in v.soft_warnings)
    assert int(100 * TOTAL_MAX_RATIO) == 133


def test_tool_hygiene_is_soft_and_never_gates() -> None:
    # 产物完全达标, 但一个流程工具都没调过
    v = _verify_script_sections(_OUTLINE, {1: _text(100), 2: _text(100)}, 200, Counter())

    assert v.ok is True
    assert v.hard_deficiencies == []
    joined = "\n".join(v.soft_warnings)
    assert "get_current_draft" in joined
    assert "check_word_count" in joined
    assert "finalize_script" in joined


def test_tool_hygiene_suppressed_when_sections_missing() -> None:
    """缺节时不要再叠加流程提醒, 避免反馈文案淹没真正的硬缺陷。"""
    v = _verify_script_sections(_OUTLINE, {1: _text(100)}, 200, Counter())

    assert v.missing_sections == [2]
    assert not any("get_current_draft" in w for w in v.soft_warnings)


def test_tool_hygiene_skipped_when_counts_not_provided() -> None:
    v = _verify_script_sections(_OUTLINE, {1: _text(100), 2: _text(100)}, 200, None)

    assert v.ok is True
    assert v.soft_warnings == []


def test_prose_leak_is_detected_and_flagged_soft() -> None:
    leaked = "这是一段被模型误写进回复正文而没有走工具的文稿内容" * 12
    assert len(leaked) > PROSE_LEAK_MIN_CHARS

    v = _verify_script_sections(_OUTLINE, {1: _text(100), 2: _text(100)}, 200, _ALL_TOOLS, final_text=leaked)

    assert v.ok is True  # 泄漏只是提醒, 不判死
    assert any("append_section" in w and "不计入文稿" in w for w in v.soft_warnings)


def test_prose_leak_not_flagged_when_text_is_already_in_draft() -> None:
    body = "这段内容已经通过工具正确提交进了文稿所以不算泄漏" * 12
    v = _verify_script_sections(_OUTLINE, {1: body, 2: _text(100)}, 200, _ALL_TOOLS, final_text=body)

    assert not any("不计入文稿" in w for w in v.soft_warnings)


def test_short_final_text_is_not_flagged_as_leak() -> None:
    v = _verify_script_sections(_OUTLINE, {1: _text(100), 2: _text(100)}, 200, _ALL_TOOLS, final_text="写完了。")

    assert not any("不计入文稿" in w for w in v.soft_warnings)


def test_many_soft_warnings_never_flip_ok() -> None:
    """软提醒可以同时命中多条, 但只要产物达标 ok 就必须是 True。"""
    ceiling = int(100 * SECTION_MAX_RATIO)
    v = _verify_script_sections(
        _OUTLINE,
        {1: _text(ceiling + 5), 2: _text(ceiling + 5)},
        100,  # 总上限 133, 实际 250 -> 超长软提醒
        Counter(),  # 流程工具一个没调
        final_text="模型在这里啰嗦了一大段但其实什么也没提交" * 15,
    )

    assert v.ok is True
    assert len(v.soft_warnings) >= 4
