"""按考点维护记忆; 学习接触不替代独立作答, 汇总评分随时间变化。"""

import hashlib
import json
from datetime import UTC, datetime, timedelta
from functools import lru_cache

from fsrs import Card, Rating, Scheduler

from app.core.clock import local_date_of

ALGORITHM_VERSION = "fsrs-6.3.2/policy-4"
STAGE_LABELS = {
    "unassessed": "学习中",
    "learning": "学习中",
    "verified": "已巩固",
    "stable": "保持稳定",
    "relearning": "需要补学",
}


@lru_cache(maxsize=16)
def scheduler(retention: float = 0.9) -> Scheduler:
    return Scheduler(
        desired_retention=retention, learning_steps=(), relearning_steps=(), maximum_interval=365, enable_fuzzing=False
    )


def assessment_spec(kp_title: str, description: str, context: dict, depth: str) -> tuple[str, dict]:
    concepts = context.get("core_concepts") or [kp_title]
    if not isinstance(concepts, list):
        concepts = [str(concepts)]
    titles = list(dict.fromkeys(str(c).strip()[:240] for c in concepts if str(c).strip()))[:5]
    targets = [{"id": str(i), "title": title} for i, title in enumerate(titles)]
    content = {
        "title": kp_title,
        "description": description,
        "depth": depth,
        "targets": targets or [{"id": "0", "title": kp_title}],
        "reference_types": ["choice_single", "sequence", "locate_correct", "classification"],
        "policy": 2,
    }
    version = hashlib.sha256(json.dumps(content, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:24]
    return version, content


def fresh_state(spec_version: str, required_targets: list[str] | None = None) -> dict:
    return {
        "spec_version": spec_version,
        "algorithm_version": ALGORITHM_VERSION,
        "card": {},
        "evidence": {"required_targets": required_targets or ["0"], "by_target": {}, "attempts": []},
        "stage": "learning",
        "needs_verification": True,
        "last_exposure_at": None,
    }


def _required(state: dict) -> list[str]:
    return state.get("evidence", {}).get("required_targets", ["0"])


def _meta(state: dict, target_id: str) -> dict:
    return state.get("evidence", {}).get("by_target", {}).get(target_id, {})


def target_retrievability(state: dict, target_id: str, at: datetime) -> float | None:
    value = (state.get("card") or {}).get(target_id)
    if not value:
        return None
    card = Card.from_dict(value)
    if card.last_review is None or at < card.last_review:
        return None
    return float(scheduler().get_card_retrievability(card, current_datetime=at.astimezone(UTC)))


def mastery_at(state: dict, at: datetime) -> float:
    """只有已验证考点贡献分数; 未验证部分不推断为已掌握。"""
    required = _required(state)
    return (
        100
        * sum(
            (target_retrievability(state, tid, at) or 0) if _meta(state, tid).get("verified") else 0 for tid in required
        )
        / len(required)
    )


def has_assessment(state: dict) -> bool:
    return any(_meta(state, tid).get("verified") or _meta(state, tid).get("failed") for tid in _required(state))


def retrievability(state: dict, at: datetime) -> float | None:
    return mastery_at(state, at) / 100 if has_assessment(state) else None


def learning_stage(state: dict, at: datetime) -> str:
    targets = [_meta(state, tid) for tid in _required(state)]
    if any(t.get("failed") for t in targets):
        return "relearning"
    if not all(t.get("verified") for t in targets):
        return "learning"
    stable = all(
        len(t.get("days", [])) >= 3
        and len(t.get("delayed_days", [])) >= 2
        and t.get("long_success")
        and ((state.get("card") or {}).get(tid) or {}).get("stability", 0) >= 14
        for tid, t in zip(_required(state), targets, strict=True)
    )
    return "stable" if stable and mastery_at(state, at) >= 90 else "verified"


def scheduled_due(card: dict, retention: float) -> datetime:
    decay = scheduler(retention).parameters[-1]
    factor = 0.9 ** (-1 / decay) - 1
    interval = max(1, min(365, round(card["stability"] / factor * (retention ** (-1 / decay) - 1))))
    return datetime.fromisoformat(card["last_review"]) + timedelta(days=interval)


def next_due(state: dict, at: datetime) -> datetime:
    dates = [
        datetime.fromisoformat(card["due"])
        for tid, card in (state.get("card") or {}).items()
        if tid in _required(state) and _meta(state, tid).get("verified")
    ]
    if any(not _meta(state, tid).get("verified") for tid in _required(state)):
        dates.append(at + timedelta(days=1))
    return min(dates) if dates else at + timedelta(days=1)


def select_target(state: dict | None, target_ids: list[str], at: datetime) -> str:
    """先覆盖未测考点, 再检查失败/未验证考点, 最后按实际到期时间复习。"""
    state = state or {}

    def priority(tid: str) -> tuple:
        card = (state.get("card") or {}).get(tid)
        meta = _meta(state, tid)
        band = 0 if not card else 1 if not meta.get("verified") else 2
        due = datetime.fromisoformat(card["due"]) if card else at
        return band, due, target_ids.index(tid)

    return min(target_ids, key=priority)


def _refresh(state: dict, at: datetime) -> None:
    metas = [_meta(state, tid) for tid in _required(state)]
    state["evidence"]["days"] = sorted({d for m in metas for d in m.get("days", [])})
    state["evidence"]["delayed_days"] = sorted({d for m in metas for d in m.get("delayed_days", [])})
    state["evidence"]["targets"] = [tid for tid in _required(state) if _meta(state, tid).get("verified")]
    state["stage"] = learning_stage(state, at)
    state["needs_verification"] = not all(m.get("verified") for m in metas)


def transition(state: dict, event: dict, at: datetime, retention: float = 0.9) -> tuple[dict, dict]:
    state = json.loads(json.dumps(state))
    required = event.get("required_targets") or _required(state)
    state["evidence"]["required_targets"] = list(dict.fromkeys(str(t) for t in required))
    required = _required(state)
    tid = str(event.get("target_id", required[0]))
    if tid not in required:
        raise ValueError("题目考点已变化, 请重新获取题目。")
    clocks = [c["last_review"] for c in (state.get("card") or {}).values() if c.get("last_review")]
    clocks += [state["last_exposure_at"]] if state.get("last_exposure_at") else []
    clocks += [m["last_exposure_at"] for m in state["evidence"]["by_target"].values() if m.get("last_exposure_at")]
    if any(at < datetime.fromisoformat(t) for t in clocks):
        raise ValueError("学习时间早于已有记录, 请恢复时间后重试。")
    result = {
        "algorithm_version": ALGORITHM_VERSION,
        "predicted_before": target_retrievability(state, tid, at),
        "eligible_retest": False,
        "gap_seconds": None,
        "correct": event.get("correct"),
    }
    if event["kind"] == "exposure":
        state["last_exposure_at"] = at.isoformat()
        for target_id in required:
            state["evidence"]["by_target"].setdefault(target_id, {})["last_exposure_at"] = at.isoformat()
        _refresh(state, at)
        return state, {**result, "kind": "exposure", "stage": state["stage"]}

    meta = state["evidence"]["by_target"].setdefault(tid, {})
    exposure = datetime.fromisoformat(meta["last_exposure_at"]) if meta.get("last_exposure_at") else None
    previous = (state.get("card") or {}).get(tid)
    last_review = datetime.fromisoformat(previous["last_review"]) if previous else None
    baseline = max(t for t in (last_review, exposure) if t is not None) if last_review or exposure else None
    cross_day = baseline is not None and local_date_of(at) > local_date_of(baseline)
    valid = (
        event.get("reference")
        and event.get("observed")
        and not event.get("assisted")
        and (baseline is None or cross_day)
    )
    if not valid:
        meta["last_exposure_at"] = at.isoformat()
        result["kind"] = "assisted" if event.get("assisted") else "practice"
    else:
        card = Card.from_dict(previous) if previous else Card(card_id=0, due=at)
        interrupted = exposure is not None and last_review is not None and exposure > last_review
        gap = (at - baseline).total_seconds() if baseline else None
        eligible = cross_day
        # 第一次学习后的验证没有可比较的旧预测; 不用于预测校准。
        if interrupted:
            result["predicted_before"] = None
        correct = bool(event["correct"])
        card, log = scheduler(retention).review_card(
            card, Rating.Good if correct else Rating.Again, review_datetime=at.astimezone(UTC)
        )
        if interrupted and correct:
            card.stability, card.difficulty = previous["stability"], previous["difficulty"]
            value = card.to_dict()
            value["due"] = scheduled_due(value, retention).isoformat()
            card = Card.from_dict(value)
        days = set(meta.get("days", [])) if correct else set()
        delayed_days = set(meta.get("delayed_days", [])) if correct else set()
        if correct:
            days.add(local_date_of(at).isoformat())
            if eligible:
                delayed_days.add(local_date_of(at).isoformat())
        meta.update(
            days=sorted(days),
            delayed_days=sorted(delayed_days),
            verified=correct and (meta.get("verified", False) or eligible),
            failed=not correct,
            long_success=correct
            and (
                meta.get("long_success", False)
                or (eligible and (local_date_of(at) - local_date_of(baseline)).days >= 7)
            ),
        )
        state["card"][tid] = card.to_dict()
        result.update(
            kind="reference",
            eligible_retest=eligible,
            gap_seconds=gap,
            review_log=log.to_dict(),
            stability_days=card.stability,
        )
    state["evidence"]["attempts"] = [
        *state["evidence"].get("attempts", []),
        {"at": at.isoformat(), "correct": bool(event.get("correct")), "kind": result["kind"], "target_id": tid},
    ][-10:]
    _refresh(state, at)
    result.update(stage=state["stage"], candidate_due_at=next_due(state, at).isoformat())
    return state, result


def curve_points(state: dict, at: datetime) -> list[dict]:
    if not state.get("card"):
        return []
    assessed = has_assessment(state)

    def value(moment: datetime) -> float:
        if assessed:
            return mastery_at(state, moment)
        return (
            100
            * sum(target_retrievability(state, tid, moment) or 0 for tid in _required(state))
            / len(_required(state))
        )

    return [{"days": d, "value": round(value(at + timedelta(days=d)), 1)} for d in (0, 1, 2, 3, 5, 7, 10, 14)]
