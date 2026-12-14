"""预测遵循考点选择和跨日证据，不改变真实记忆。"""

from copy import deepcopy
from datetime import UTC, datetime, timedelta

from app.services.learning_engine import fresh_state, transition
from app.services.mastery_goals import predict_answer

AT = datetime(2026, 10, 30, 1, tzinfo=UTC)


def test_prediction_after_exposure_matches_real_answer_and_preserves_input():
    data, _ = transition(fresh_state("v1", ["0", "1", "2", "3"]), {"kind": "exposure"}, AT - timedelta(days=1))
    before = deepcopy(data)
    assert predict_answer(data, AT, 0.9) == 25
    assert data == before
    assert predict_answer(data, AT - timedelta(days=1), 0.9) == 0


def test_unseen_target_is_covered_before_retesting_success():
    data, _ = transition(
        fresh_state("v1", ["0", "1"]),
        {"kind": "answer", "correct": True, "reference": True, "observed": True, "assisted": False},
        AT - timedelta(days=2),
    )
    # 下题选未覆盖的 1 而不是已答对的 0，因此不能承诺跨日涨分。
    assert predict_answer(data, AT, 0.9) == 0


def test_failure_can_recover_only_with_independent_cross_day_success():
    data, _ = transition(
        fresh_state("v1"),
        {"kind": "answer", "correct": False, "reference": True, "observed": True, "assisted": False},
        AT,
    )
    assert predict_answer(data, AT, 0.9) == 0
    assert predict_answer(data, AT + timedelta(days=1), 0.9) == 100


def test_daily_prediction_simulates_repeats_without_mutating_memory():
    from app.services.learning_engine import mastery_at
    from app.services.mastery_daily import predict_daily_queue

    data, _ = transition(fresh_state("v1", ["0", "1"]), {"kind": "exposure"}, AT - timedelta(days=1))
    before = deepcopy(data)
    forecast, kps = predict_daily_queue({"kp": data}, {"kp": 0}, ["kp", "kp", "kp"], AT, 0.9)
    # 前两题分别验证两个考点; 第三题同日重复不能再叠加。
    assert forecast.source == "daily"
    assert forecast.strength == kps["kp"].strength == 100
    assert forecast.questions == 3
    assert data == before
    actual = data
    for _ in range(3):
        from app.services.learning_engine import select_target

        actual, _ = transition(
            actual,
            {
                "kind": "answer",
                "correct": True,
                "reference": True,
                "observed": True,
                "target_id": select_target(actual, ["0", "1"], AT),
            },
            AT,
        )
    assert forecast.strength == round(mastery_at(actual, AT), 1)


def test_daily_new_learning_enters_denominator_without_claiming_verification():
    from app.services.mastery_daily import predict_daily_queue

    verified, _ = transition(fresh_state("v1"), {"kind": "exposure"}, AT - timedelta(days=2))
    verified, _ = transition(verified, {"kind": "answer", "correct": True, "reference": True, "observed": True}, AT)
    forecast, kps = predict_daily_queue(
        {"old": verified, "new": fresh_state("v1")}, {"old": 100}, ["new", "new"], AT, 0.9
    )
    assert forecast.kind == "coverage"
    assert forecast.strength == 50
    assert kps["new"].strength == 0


def test_daily_bound_assisted_or_stale_question_cannot_promise_improvement():
    from app.services.mastery_daily import predict_daily_queue

    data, _ = transition(fresh_state("v1"), {"kind": "exposure"}, AT - timedelta(days=1))
    for override in ({"assisted": True}, {"reference": False}):
        forecast, _ = predict_daily_queue({"kp": data}, {"kp": 0}, ["kp"], AT, 0.9, {0: override})
        assert forecast.kind == "coverage"
        assert forecast.strength == 0


def test_daily_prediction_only_includes_remaining_scheduled_targets():
    from app.services.mastery_daily import predict_daily_queue

    data, _ = transition(fresh_state("v1", ["0", "1"]), {"kind": "exposure"}, AT - timedelta(days=1))
    forecast, kps = predict_daily_queue({"kp": data}, {"kp": 0}, [], AT, 0.9)
    assert forecast.kind == "not_scheduled"
    assert not kps
    forecast, _ = predict_daily_queue(
        {"kp": data}, {"kp": 0}, ["kp", "kp"], AT, 0.9, {0: {"target_id": "0"}, 1: {"target_id": "0"}}
    )
    assert forecast.strength == 50  # 两张已生成的题都考 0, 不能假定第二题验证 1。
