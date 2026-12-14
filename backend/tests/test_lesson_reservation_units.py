"""轻松一课预定功能纯单元测试 (无 DB / 无 fixture)。

覆盖:
- 时长 -> 字数/节数换算 (lesson_params_from_duration)
- 用户要求提示词注入块 (format_requirements_block)
- 预定时间边界校验 (validate_scheduled_time)

按项目约定, 纯单元测试单独放在无 fixture 的文件, 避免与 async DB fixture 混用。
"""

from datetime import UTC, datetime, timedelta

import pytest
from app.services.lesson_reservation_service import (
    LessonReservationInvalidError,
    validate_duration_minutes,
    validate_scheduled_time,
)
from app.services.script_generator import format_requirements_block, lesson_params_from_duration

# 固定基准时间 (带时区, 避免依赖全局时钟)
_NOW = datetime(2026, 9, 1, 16, 0, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    "mode,duration,lead",
    [
        ("audio", 5, 20),
        ("audio", 10, 20),
        ("audio", 15, 20),
        ("illustrated", 5, 20),
        ("illustrated", 10, 30),
        ("illustrated", 15, 45),
    ],
)
def test_preparation_time_boundary_matches_mode_and_duration(mode, duration, lead):
    from app.services.lesson_preparation import preparation_lead_minutes

    assert preparation_lead_minutes(duration, mode) == lead
    earliest = _NOW + timedelta(minutes=lead)
    assert validate_scheduled_time(earliest, now_=_NOW, duration_minutes=duration, presentation_mode=mode) == earliest
    with pytest.raises(LessonReservationInvalidError, match=str(lead)):
        validate_scheduled_time(
            earliest - timedelta(seconds=1), now_=_NOW, duration_minutes=duration, presentation_mode=mode
        )


# ---------------------------------------------------------------------------
# 时长 -> 字数/节数换算
# ---------------------------------------------------------------------------


def test_lesson_params_5_minutes():
    target, max_words, sections = lesson_params_from_duration(5)
    assert target == 1750
    assert sections == 2
    assert max_words == int(1750 * (7000 / 5250))


def test_lesson_params_15_minutes_matches_realtime():
    target, max_words, sections = lesson_params_from_duration(15)
    assert target == 5250
    assert max_words == 7000
    assert sections == 5


def test_lesson_params_30_minutes():
    target, max_words, sections = lesson_params_from_duration(30)
    assert target == 10500
    assert max_words == int(10500 * (7000 / 5250))
    assert sections == 10


def test_lesson_params_section_count_clamped():
    # 极短时长也至少 2 节
    _, _, sections = lesson_params_from_duration(1)
    assert sections == 2


# ---------------------------------------------------------------------------
# 用户要求提示词注入块
# ---------------------------------------------------------------------------


def test_requirements_block_empty():
    assert format_requirements_block("") == ""
    assert format_requirements_block("   ") == ""


def test_requirements_block_wraps_in_tag():
    block = format_requirements_block("多举例子")
    assert "<custom_requirements>" in block
    assert "多举例子" in block
    assert "</custom_requirements>" in block


# ---------------------------------------------------------------------------
# 预定时间边界校验
# ---------------------------------------------------------------------------


def test_time_too_close_rejected():
    # 默认 min_ahead=20 分钟, +5 分钟应被拒
    with pytest.raises(LessonReservationInvalidError) as exc_info:
        validate_scheduled_time(_NOW + timedelta(minutes=5), now_=_NOW)
    assert exc_info.value.code == "LESSON_RESERVATION_TIME_INVALID"


def test_time_too_far_rejected():
    # 默认 max_days_ahead=7 天, +8 天应被拒
    with pytest.raises(LessonReservationInvalidError) as exc_info:
        validate_scheduled_time(_NOW + timedelta(days=8), now_=_NOW)
    assert exc_info.value.code == "LESSON_RESERVATION_TIME_INVALID"


def test_valid_time_passes():
    result = validate_scheduled_time(_NOW + timedelta(hours=4), now_=_NOW)
    assert result == _NOW + timedelta(hours=4)


def test_naive_time_interpreted_as_user_timezone():
    # 无时区时间应被解释为用户时区 (不抛异常即可)
    naive = datetime(2026, 9, 2, 10, 0, 0)
    result = validate_scheduled_time(naive, now_=_NOW)
    assert result.tzinfo is not None


# ---------------------------------------------------------------------------
# 时长边界校验
# ---------------------------------------------------------------------------


def test_duration_below_min_rejected():
    with pytest.raises(LessonReservationInvalidError) as exc_info:
        validate_duration_minutes(4)
    assert exc_info.value.code == "LESSON_RESERVATION_DURATION_INVALID"


@pytest.mark.parametrize("duration", [16, 20, 30, 31])
def test_duration_above_max_rejected(duration):
    with pytest.raises(LessonReservationInvalidError) as exc_info:
        validate_duration_minutes(duration)
    assert exc_info.value.code == "LESSON_RESERVATION_DURATION_INVALID"


def test_duration_in_range_passes():
    validate_duration_minutes(5)
    validate_duration_minutes(15)
    validate_duration_minutes(10)


# ---------------------------------------------------------------------------
# 多知识点提示词块渲染 (format_kp_block)
# ---------------------------------------------------------------------------

from types import SimpleNamespace  # noqa: E402
from uuid import uuid4  # noqa: E402

from app.services.lesson_reservation_service import _deterministic_pick  # noqa: E402
from app.services.script_generator import LessonKp, format_kp_block, joined_kp_titles  # noqa: E402


def _lesson_kp(title="T", description="DD", mastery="unknown") -> LessonKp:
    return LessonKp(id=uuid4(), title=title, description=description, mastery=mastery)


def test_format_kp_block_single_is_byte_identical_to_legacy_lines():
    """黄金测试: 单知识点渲染必须与历史模板三行逐字节一致 (零提示词回归)。"""
    block = format_kp_block([_lesson_kp(title="复利", description="利滚利", mastery="partial")])
    assert block == ("- **Title**: 复利\n- **Description**: 利滚利\n- **User's current mastery level**: partial")


def test_format_kp_block_multi_has_lead_in_and_numbered_entries():
    kps = [_lesson_kp(title="A"), _lesson_kp(title="B", mastery="mastered")]
    block = format_kp_block(kps)
    assert "covers 2 related knowledge points" in block
    assert "ONE coherent episode" in block
    assert "1. **Title**: A" in block
    assert "2. **Title**: B" in block
    assert "- **User's current mastery level**: mastered" in block


def test_joined_kp_titles():
    assert joined_kp_titles([_lesson_kp(title="A"), _lesson_kp(title="B")]) == "A、B"


# ---------------------------------------------------------------------------
# 小结预约确定性回退选点 (_deterministic_pick)
# ---------------------------------------------------------------------------


def test_deterministic_pick_weakest_first_then_queue_order():
    kp_weak = SimpleNamespace(id=uuid4())
    kp_none = SimpleNamespace(id=uuid4())  # 无掌握分 -> 视为最弱
    kp_mid = SimpleNamespace(id=uuid4())
    kp_strong = SimpleNamespace(id=uuid4())
    candidates = [
        (kp_strong, "stable"),
        (kp_mid, "verified"),
        (kp_none, None),
        (kp_weak, "relearning"),
    ]
    picked = _deterministic_pick(candidates, 3)
    # 需重学优先，其次未评估，再已巩固；保持稳定的点不占本轮名额。
    assert picked == [kp_weak.id, kp_none.id, kp_mid.id]


def test_deterministic_pick_tie_breaks_by_queue_position():
    kp_a = SimpleNamespace(id=uuid4())
    kp_b = SimpleNamespace(id=uuid4())
    picked = _deterministic_pick([(kp_a, 40.0), (kp_b, 40.0)], 2)
    assert picked == [kp_a.id, kp_b.id]


def test_deterministic_pick_respects_cap():
    candidates = [(SimpleNamespace(id=uuid4()), float(i)) for i in range(5)]
    assert len(_deterministic_pick(candidates, 2)) == 2


def test_realtime_duration_uses_its_own_limit():
    for duration in (5, 10, 15):
        validate_duration_minutes(duration)
    for duration in (4, 6, 20, 30):
        with pytest.raises(LessonReservationInvalidError):
            validate_duration_minutes(duration)
