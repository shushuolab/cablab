"""纯内核的行为约束, 不依赖数据库或 AI。"""

from datetime import UTC, datetime, timedelta

import pytest
from app.services.learning_engine import (
    assessment_spec,
    curve_points,
    fresh_state,
    has_assessment,
    mastery_at,
    select_target,
    transition,
)

T0 = datetime(2026, 1, 1, 8, tzinfo=UTC)


def answer(**overrides):
    return {
        "kind": "answer",
        "reference": True,
        "observed": True,
        "assisted": False,
        "correct": True,
        "target_id": "0",
        "required_targets": ["0"],
        **overrides,
    }


def test_first_success_is_not_mastery_and_does_not_modify_input():
    original = fresh_state("v1")
    current, result = transition(original, answer(), T0)
    assert original["card"] == {}
    assert current["stage"] == "learning"
    assert result["predicted_before"] is None
    assert not result["eligible_retest"]
    assert datetime.fromisoformat(current["card"]["0"]["due"]) > T0


def test_same_day_repetitions_never_become_cross_day_evidence():
    state = fresh_state("v1")
    for i in range(25):
        state, result = transition(state, answer(), T0 + timedelta(minutes=i * 10))
        assert not result["eligible_retest"]
    assert state["stage"] == "learning"
    assert len(state["evidence"]["days"]) == 1
    assert state["evidence"]["delayed_days"] == []


def test_calendar_boundary_defines_delay():
    state, _ = transition(fresh_state("v1"), answer(), T0)
    state, result = transition(state, answer(), T0 + timedelta(hours=23))
    assert result["eligible_retest"]
    state, result = transition(state, answer(), T0 + timedelta(hours=47))
    assert result["eligible_retest"]
    assert state["stage"] == "verified"


def test_memory_estimate_decays_without_new_answers():
    state, _ = transition(fresh_state("v1"), answer(), T0)
    assert curve_points(state, T0)[1]["value"] > curve_points(state, T0)[5]["value"]
    assert len(curve_points(state, T0)) == 8


@pytest.mark.parametrize("extra", [{"assisted": True}, {"observed": False}, {"reference": False}])
def test_assistance_or_non_reference_preserves_existing_memory(extra):
    state, _ = transition(fresh_state("v1"), answer(), T0)
    state, _ = transition(state, answer(), T0 + timedelta(days=2))
    previous_card = state["card"]
    state, result = transition(state, answer(**extra), T0 + timedelta(days=7))
    assert not result["eligible_retest"]
    assert state["card"] == previous_card
    assert has_assessment(state)
    stability = state["card"]["0"]["stability"]
    state, result = transition(state, answer(), T0 + timedelta(days=8))
    assert result["eligible_retest"]
    assert result["gap_seconds"] == 86400
    assert result["predicted_before"] is None
    assert state["card"]["0"]["stability"] == stability


def test_passive_learning_never_creates_success_or_postpones_model_due():
    state, _ = transition(fresh_state("v1"), answer(), T0)
    previous_card = state["card"]
    state, _ = transition(state, {"kind": "exposure"}, T0 + timedelta(days=5))
    assert state["card"] == previous_card
    assert state["needs_verification"]
    assert state["evidence"]["delayed_days"] == []


def test_failure_invalidates_success_streak_and_requires_relearning():
    state = fresh_state("v1")
    for d in (0, 1, 8, 20):
        state, _ = transition(state, answer(), T0 + timedelta(days=d))
    assert state["stage"] == "stable"
    state, result = transition(state, answer(correct=False), T0 + timedelta(days=50))
    assert result["eligible_retest"]
    assert state["stage"] == "relearning"
    assert state["evidence"]["targets"] == []


def test_missing_required_target_prevents_stable_stage():
    state = fresh_state("v1")
    for d in (0, 1, 8, 20):
        state, _ = transition(state, answer(required_targets=["0", "1"]), T0 + timedelta(days=d))
    assert state["stage"] == "learning"
    assert mastery_at(state, T0 + timedelta(days=20)) == 50
    state, _ = transition(state, answer(target_id="1", required_targets=["0", "1"]), T0 + timedelta(days=50))
    assert state["stage"] == "learning"


def test_prediction_is_made_before_answer_is_seen():
    state, _ = transition(fresh_state("v1"), answer(), T0)
    _, correct = transition(state, answer(), T0 + timedelta(days=7))
    _, wrong = transition(state, answer(correct=False), T0 + timedelta(days=7))
    assert correct["predicted_before"] == wrong["predicted_before"]


def test_higher_retention_schedules_earlier():
    _, more = transition(fresh_state("v1"), answer(), T0, 0.95)
    _, less = transition(fresh_state("v1"), answer(), T0, 0.85)
    assert more["candidate_due_at"] <= less["candidate_due_at"]


def test_reversed_time_is_rejected():
    state, _ = transition(fresh_state("v1"), answer(), T0)
    with pytest.raises(ValueError):
        transition(state, answer(), T0 - timedelta(days=1))


def test_spec_version_tracks_meaning_not_json_order():
    v1, content = assessment_spec("t", "d", {"core_concepts": ["a", "b"]}, "basic")
    assert len(content["targets"]) == 2
    assert v1 == assessment_spec("t", "d", {"core_concepts": ["a", "b"]}, "basic")[0]
    assert v1 != assessment_spec("t", "changed", {"core_concepts": ["a", "b"]}, "basic")[0]


def test_mastery_decays_and_partial_targets_cannot_score_full_marks():
    state = fresh_state("v1", ["0", "1", "2", "3", "4"])
    event = answer(required_targets=["0", "1", "2", "3", "4"])
    state, _ = transition(state, event, T0)
    assert not has_assessment(state)
    state, _ = transition(state, event, T0 + timedelta(days=2))
    assert mastery_at(state, T0 + timedelta(days=2)) == 20
    assert mastery_at(state, T0 + timedelta(days=32)) < 20
    assert select_target(state, ["0", "1", "2", "3", "4"], T0) == "1"


def test_stable_memory_survives_reading_without_fast_confirmation_or_reset():
    state = fresh_state("v1")
    for d in (0, 1, 8, 20):
        state, _ = transition(state, answer(), T0 + timedelta(days=d))
    at = T0 + timedelta(days=21)
    previous = state["card"]
    previous_score = mastery_at(state, at)
    state, _ = transition(state, {"kind": "exposure"}, at)
    assert state["card"] == previous
    assert mastery_at(state, at) == previous_score
    state, result = transition(state, answer(), at + timedelta(minutes=1))
    assert result["kind"] == "practice"
    assert state["card"] == previous
    state, result = transition(state, answer(), at + timedelta(days=2))
    assert result["predicted_before"] is None
    assert state["card"]["0"]["stability"] == previous["0"]["stability"]


def test_failure_only_removes_the_failed_targets_contribution():
    state = fresh_state("v1", ["0", "1"])
    for day, tid in ((0, "0"), (1, "1"), (2, "0"), (3, "1")):
        state, _ = transition(state, answer(target_id=tid, required_targets=["0", "1"]), T0 + timedelta(days=day))
    other = state["card"]["1"]
    state, _ = transition(state, answer(correct=False, required_targets=["0", "1"]), T0 + timedelta(days=4))
    assert state["card"]["1"] == other
    assert state["evidence"]["targets"] == ["1"]
    assert 0 < mastery_at(state, T0 + timedelta(days=4)) <= 50
    assert state["stage"] == "relearning"


def test_first_wrong_answer_is_known_failure_not_full_recall():
    state, _ = transition(fresh_state("v1"), answer(correct=False), T0)
    assert has_assessment(state)
    assert mastery_at(state, T0) == 0


@pytest.mark.parametrize("correct", [True, False])
@pytest.mark.parametrize("start,minutes", [(datetime(2026, 1, 1, 15, 58, tzinfo=UTC), 5), (T0, 22 * 60)])
def test_first_cross_day_verification_uses_exposure(start, minutes, correct):
    state, _ = transition(fresh_state("v1"), answer(reference=False), start)
    assert not state["card"]
    state, result = transition(state, answer(correct=correct), start + timedelta(minutes=minutes))
    assert result["kind"] == "reference"
    assert result["eligible_retest"]
    assert result["gap_seconds"] == minutes * 60
    assert result["predicted_before"] is None
    assert has_assessment(state)
    assert state["stage"] == ("verified" if correct else "relearning")
    assert datetime.fromisoformat(state["card"]["0"]["last_review"]) == start + timedelta(minutes=minutes)


def test_same_local_day_reference_is_practice_and_preserves_card():
    state, _ = transition(fresh_state("v1"), answer(), T0)
    previous = state["card"]
    state, result = transition(state, answer(), T0 + timedelta(hours=1))
    assert result["kind"] == "practice"
    assert state["card"] == previous
    assert not result["eligible_retest"]
    state, result = transition(state, answer(), T0 + timedelta(hours=22))
    assert result["eligible_retest"]
    assert result["predicted_before"] is None
    assert state["card"]["0"]["stability"] == previous["0"]["stability"]


def test_seven_day_success_uses_local_dates():
    start = datetime(2026, 1, 1, 15, 58, tzinfo=UTC)
    state, _ = transition(fresh_state("v1"), answer(), start)
    state, result = transition(state, answer(), start + timedelta(days=7, minutes=-5))
    assert result["gap_seconds"] < 7 * 86400
    assert state["evidence"]["by_target"]["0"]["long_success"]


def test_crossing_utc_midnight_is_not_crossing_product_day():
    start = datetime(2026, 1, 1, 23, 58, tzinfo=UTC)
    state, _ = transition(fresh_state("v1"), answer(reference=False), start)
    state, result = transition(state, answer(), start + timedelta(minutes=5))
    assert result["kind"] == "practice"
    assert not state["card"]


@pytest.mark.parametrize("missing", ["days", "delayed_days", "long_success", "stability", "coverage"])
def test_stable_requires_each_product_threshold(missing):
    from app.services.learning_engine import learning_stage

    state = fresh_state("v1")
    for day in (0, 1, 8, 20):
        state, _ = transition(state, answer(), T0 + timedelta(days=day))
    assert state["stage"] == "stable"
    meta = state["evidence"]["by_target"]["0"]
    if missing == "days":
        meta["days"] = meta["days"][:2]
    elif missing == "delayed_days":
        meta["delayed_days"] = meta["delayed_days"][:1]
    elif missing == "long_success":
        meta["long_success"] = False
    elif missing == "stability":
        state["card"]["0"]["stability"] = 13.9
    else:
        state["evidence"]["required_targets"].append("1")
    assert learning_stage(state, T0 + timedelta(days=20)) != "stable"


def test_unverified_target_is_scheduled_for_next_day_after_practice():
    state, _ = transition(fresh_state("v1"), answer(), T0)
    at = T0 + timedelta(hours=1)
    state, result = transition(state, answer(), at)
    assert datetime.fromisoformat(result["candidate_due_at"]) == at + timedelta(days=1)
