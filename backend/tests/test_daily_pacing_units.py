"""daily pacing 纯函数单元测试 (配速/EWMA/每日目标题数 + 同日去重块渲染)。

同步纯单测, 不触库, 无 fixture (遵循 sync 测试独立成文件的约定)。
队列分带/同日升档守卫的 DB 级测试见 test_daily_pacing.py。
"""

from types import SimpleNamespace
from uuid import uuid4

from app.core.config import get_settings
from app.services.kp_scheduler import (
    BAND_DUE,
    KpCandidate,
    SchedulerBands,
    compute_daily_target,
    estimate_round_minutes,
    pace_seconds,
    update_pace_ewma,
)
from app.services.question_generator import render_already_asked_today_block


def _plan(ewma=None, daily_minutes=30):
    return SimpleNamespace(pace_seconds_ewma=ewma, daily_schedule=None, daily_minutes=daily_minutes)


# ---------------------------------------------------------------------------
# pace_seconds — 未校准用默认常数, 两端 clamp
# ---------------------------------------------------------------------------


def test_pace_default_when_uncalibrated():
    s = get_settings()
    assert pace_seconds(_plan(None)) == s.pace_default_seconds


def test_pace_uses_ewma():
    assert pace_seconds(_plan(80.0)) == 80.0


def test_pace_clamped_low():
    s = get_settings()
    assert pace_seconds(_plan(1.0)) == s.pace_min_seconds


def test_pace_clamped_high():
    s = get_settings()
    assert pace_seconds(_plan(1e9)) == s.pace_max_seconds


# ---------------------------------------------------------------------------
# update_pace_ewma — 首次校准直接取值(clamp), 之后按 alpha 平滑
# ---------------------------------------------------------------------------


def test_ewma_first_value_clamped_to_engagement_floor():
    s = get_settings()
    p = _plan(None)
    update_pace_ewma(p, 1.0)  # 低于下限 → clamp 到 engagement_min_seconds
    assert p.pace_seconds_ewma == s.engagement_min_seconds


def test_ewma_smooths_with_alpha():
    s = get_settings()
    p = _plan(100.0)
    update_pace_ewma(p, 200.0)
    a = s.pace_ewma_alpha
    expected = a * 200.0 + (1 - a) * 100.0
    assert abs(p.pace_seconds_ewma - expected) < 1e-6


def test_ewma_upper_clamp_is_pace_max_not_engagement_max():
    """EWMA 首值 clamp 上界是 pace_max_seconds(600), 不是 engagement_max_seconds(900).

    engagement 记账允许到 900s, 但配速估计封顶 600s — 防挂机把明日队列缩没。
    """
    s = get_settings()
    p = _plan(None)
    update_pace_ewma(p, 850.0)  # 介于 pace_max(600) 与 engagement_max(900) 之间
    assert p.pace_seconds_ewma == s.pace_max_seconds


# ---------------------------------------------------------------------------
# compute_daily_target — N = round(daily_minutes*60 / pace), 受 [1, 硬上限] 约束
# ---------------------------------------------------------------------------


def test_target_from_calibrated_pace():
    p = _plan(60.0, daily_minutes=10)  # 600s / 60s = 10 题
    assert compute_daily_target(p) == 10


def test_target_uses_default_pace_when_uncalibrated():
    s = get_settings()
    p = _plan(None, daily_minutes=10)  # 600s / 105s ≈ 5.71 → 6
    assert compute_daily_target(p) == round(600 / s.pace_default_seconds)


def test_target_rounds():
    p = _plan(105.0, daily_minutes=10)  # 600/105 = 5.71 → 6
    assert compute_daily_target(p) == 6
    p2 = _plan(150.0, daily_minutes=10)  # 600/150 = 4 → 4
    assert compute_daily_target(p2) == 4


def test_target_clamped_to_hard_cap():
    s = get_settings()
    p = _plan(30.0, daily_minutes=180)  # 10800/30 = 360 → 封顶
    assert compute_daily_target(p) == s.daily_budget_max_questions


def test_target_floor_one():
    p = _plan(600.0, daily_minutes=5)  # 300/600 = 0.5 → round 0 → 兜底 1
    assert compute_daily_target(p) == 1


# ---------------------------------------------------------------------------
# render_already_asked_today_block — 空渲染逐字节中性, 非空含题干 + 数据标签
# ---------------------------------------------------------------------------


def test_already_asked_empty_is_neutral():
    assert render_already_asked_today_block([]) == ""
    assert render_already_asked_today_block(["", "   "]) == ""


def test_already_asked_renders_stems():
    block = render_already_asked_today_block(["1+1 等于?", "2+2 等于?"])
    assert "<already_asked_today>" in block
    assert "1+1 等于?" in block
    assert "2+2 等于?" in block
    assert block.endswith("</already_asked_today>\n")


# ---------------------------------------------------------------------------
# estimate_round_minutes — 预计时长 = round(len * pace / 60), 非空队列保底 1
# ---------------------------------------------------------------------------


def test_estimate_round_minutes_rounds():
    # 5 题 * 100s / 60 = 8.33 → 8 (避开 .5 银行家舍入边界)
    assert estimate_round_minutes(5, _plan(100.0)) == 8


def test_estimate_round_minutes_floor_one():
    # 1 题 * 30s(下限配速) / 60 = 0.5 → round=0 → max(..,1)=1
    assert estimate_round_minutes(1, _plan(30.0)) == 1


def test_estimate_round_minutes_zero_len():
    # 空队列不进 max 分支, 直接 0
    assert estimate_round_minutes(0, _plan(100.0)) == 0


# ---------------------------------------------------------------------------
# SchedulerBands.guaranteed_ids — 保底段 = carry 在前 + urgent 在后, 保序拼接
# ---------------------------------------------------------------------------


def test_bands_guaranteed_ids_concat_order():
    c1, c2, u1, u2 = uuid4(), uuid4(), uuid4(), uuid4()
    bands = SchedulerBands(
        carry=[c1, c2],
        urgent=[KpCandidate(u1, BAND_DUE, "due"), KpCandidate(u2, BAND_DUE, "due")],
    )
    assert bands.guaranteed_ids == [c1, c2, u1, u2]
