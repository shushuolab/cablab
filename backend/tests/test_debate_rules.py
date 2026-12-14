"""辩论赛点规则不依赖数据库。"""

import pytest
from app.services.debate_rules import opposite, score_turn


@pytest.mark.parametrize("side,impact,expected", [("pro", 3, 12), ("con", 3, -12), ("pro", -2, -8), ("con", -2, 8)])
def test_impact_is_relative_to_speaker(side, impact, expected):
    assert score_turn(0, side, impact, None) == (expected, None, None)


def test_reaching_threshold_gives_opponent_one_response():
    assert score_turn(52, "pro", 2, None) == (60, "pro", None)
    assert score_turn(60, "con", 0, "pro") == (60, None, "pro")
    assert score_turn(60, "con", 1, "pro") == (56, None, None)


def test_both_sides_and_failed_rebuttal():
    assert score_turn(-56, "con", 1, None) == (-60, "con", None)
    assert score_turn(-60, "pro", -1, "con") == (-64, None, "con")
    assert score_turn(-60, "pro", 2, "con") == (-52, None, None)


def test_self_defeating_argument_and_bounds():
    assert score_turn(56, "con", -2, None) == (64, "pro", None)
    assert score_turn(99, "pro", 3, None)[0] == 100
    assert score_turn(-99, "con", 3, None)[0] == -100
    assert opposite("pro") == "con"


def test_invalid_impact_is_rejected():
    with pytest.raises(ValueError):
        score_turn(0, "pro", 4, None)


@pytest.mark.parametrize("side", ["pro", "con"])
@pytest.mark.parametrize("impact", range(-3, 4))
def test_score_ball_conserves_signed_advantage(side, impact):
    from app.services.debate_rules import score_award, score_totals

    recipient, points = score_award(side, impact)
    totals = score_totals([{"side": recipient, "points": points}])
    assert totals[side] - totals[opposite(side)] == impact
    assert points == abs(impact)
    assert (recipient is None) == (impact == 0)
