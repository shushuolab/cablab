"""深度档位自由化 — 纯单元测试(无 DB / 无 AI / 无 fixture 的独立文件)。

覆盖: services/depth_context 三个 helper 的全分支(命中/缺字段/未命中/脏缓存),
以及 schema 层护栏: DepthOptionResponse 的 slug pattern / 长度 / 空白规范化 /
旧五枚举值回归, DepthDialogueResponse 的档数(3-6)与 slug 唯一性校验。
"""

import json

import pytest
from app.schemas.ai_response import DepthDialogueResponse
from app.schemas.outline import DepthOptionResponse
from app.services.depth_context import compute_depth_label, find_depth_option, format_depth_context
from pydantic import ValidationError

_OPTIONS = [
    {"depth_type": "exam_sprint", "label": "考点速通", "description": "只背高频考点", "estimated_duration": "2-3 周"},
    {"depth_type": "deep_mastery", "label": "深度掌握", "description": "原理级理解", "estimated_duration": "半年"},
]


# ---------------------------------------------------------------------------
# find_depth_option
# ---------------------------------------------------------------------------


def test_find_hit_and_miss():
    assert find_depth_option("exam_sprint", _OPTIONS)["label"] == "考点速通"
    assert find_depth_option("nope", _OPTIONS) is None
    assert find_depth_option(None, _OPTIONS) is None
    assert find_depth_option("", _OPTIONS) is None


def test_find_tolerates_dirty_caches():
    assert find_depth_option("a", None) is None
    assert find_depth_option("a", []) is None
    assert find_depth_option("a", "not json") is None
    assert find_depth_option("a", {"not": "a list"}) is None
    assert find_depth_option("a", ["junk", 42, None]) is None
    # JSON 字符串形态的缓存也可读
    assert find_depth_option("exam_sprint", json.dumps(_OPTIONS))["label"] == "考点速通"


# ---------------------------------------------------------------------------
# format_depth_context
# ---------------------------------------------------------------------------


def test_format_full_hit():
    assert (
        format_depth_context("exam_sprint", _OPTIONS) == "「考点速通」(exam_sprint): 只背高频考点, 预计学习时长 2-3 周"
    )


def test_format_partial_fields():
    assert (
        format_depth_context("x", [{"depth_type": "x", "label": "甲", "description": "", "estimated_duration": ""}])
        == "「甲」(x)"
    )
    assert (
        format_depth_context("x", [{"depth_type": "x", "label": "", "description": "描述", "estimated_duration": ""}])
        == "x: 描述"
    )
    assert (
        format_depth_context(
            "x", [{"depth_type": "x", "label": "甲", "description": None, "estimated_duration": "1 周"}]
        )
        == "「甲」(x), 预计学习时长 1 周"
    )


def test_format_fallback_bare_slug():
    # 未命中 / 无缓存 / 脏数据 → 裸 slug(= 旧行为, 存量数据零回归)
    assert format_depth_context("fundamental", None) == "fundamental"
    assert format_depth_context("basic", _OPTIONS) == "basic"
    assert format_depth_context("deep_dive", "junk") == "deep_dive"


def test_format_falsy_depth():
    assert format_depth_context(None, _OPTIONS) == ""
    assert format_depth_context("", _OPTIONS) == ""


# ---------------------------------------------------------------------------
# compute_depth_label
# ---------------------------------------------------------------------------


def test_compute_label():
    assert compute_depth_label("deep_mastery", _OPTIONS) == "深度掌握"
    assert compute_depth_label("nope", _OPTIONS) is None
    assert compute_depth_label(None, _OPTIONS) is None
    assert compute_depth_label("fundamental", None) is None


# ---------------------------------------------------------------------------
# DepthOptionResponse: slug pattern / 规范化 / 旧值回归
# ---------------------------------------------------------------------------


def _opt(**overrides) -> dict:
    base = {"depth_type": "exam_sprint", "label": "考点速通", "description": "d", "estimated_duration": "2-3 周"}
    base.update(overrides)
    return base


def test_option_legacy_enum_values_still_valid():
    """旧五档枚举值与测试库里的 'basic' 都必须继续合法(存量兼容护栏)。"""
    for slug in ("fundamental", "deep_dive", "hands_on", "theoretical", "comprehensive", "basic"):
        assert DepthOptionResponse.model_validate(_opt(depth_type=slug)).depth_type == slug


def test_option_slug_normalization_and_pattern():
    assert DepthOptionResponse.model_validate(_opt(depth_type=" Deep_Dive ")).depth_type == "deep_dive"
    for bad in ("Level-1", "1abc", "", "level_1!", "a" * 33, "带中文"):
        with pytest.raises(ValidationError):
            DepthOptionResponse.model_validate(_opt(depth_type=bad))


def test_option_text_whitespace_collapsed():
    opt = DepthOptionResponse.model_validate(_opt(label="  考点\n速通  ", description="多行\n\n描述"))
    assert opt.label == "考点 速通"
    assert opt.description == "多行 描述"


def test_option_length_caps():
    with pytest.raises(ValidationError):
        DepthOptionResponse.model_validate(_opt(label="长" * 41))
    with pytest.raises(ValidationError):
        DepthOptionResponse.model_validate(_opt(description="长" * 401))


# ---------------------------------------------------------------------------
# DepthDialogueResponse: 档数 3-6 + slug 唯一
# ---------------------------------------------------------------------------


def _dialogue(slugs: list[str]) -> DepthDialogueResponse:
    return DepthDialogueResponse.model_validate(
        {"options": [_opt(depth_type=s, label=f"档{i}") for i, s in enumerate(slugs)]}
    )


def test_dialogue_count_bounds():
    for n in (3, 4, 5, 6):
        assert len(_dialogue([f"tier_{i}" for i in range(n)]).options) == n
    with pytest.raises(ValidationError, match="3-6"):
        _dialogue(["a", "b"])
    with pytest.raises(ValidationError, match="3-6"):
        _dialogue([f"tier_{i}" for i in range(7)])


def test_dialogue_slug_uniqueness():
    with pytest.raises(ValidationError, match="唯一"):
        _dialogue(["dup", "dup", "other"])
