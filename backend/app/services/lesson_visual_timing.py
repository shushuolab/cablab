"""冻结原文、真实 TTS 锚点和节奏检查。无模型调用、无 IO。"""

import hashlib
import json
import math
import re
from dataclasses import dataclass
from heapq import heapify, heappop, heappush
from itertools import pairwise

from app.schemas.lesson_visual import SetAnimationParams


def freeze_script(sections: list) -> dict:
    result = []
    for index, section in enumerate(sections, 1):
        texts = [b.text.strip() for b in section.beats if b.text.strip()] if section.beats else []
        if not texts:
            texts = [p.strip() for p in re.split(r"\n\s*\n", section.text) if p.strip()]
        result.append(
            {
                "section_id": f"s{index}",
                "text": section.text,
                "beats": [{"beat_id": f"s{index}_b{j}", "text": text} for j, text in enumerate(texts, 1)],
            }
        )
    revision = hashlib.sha256(json.dumps(result, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    return {"version": 1, "revision": revision, "sections": result}


def timed_sections(script: dict, timeline: dict) -> list[dict]:
    lookup = {beat.get("beat_id"): beat for beat in timeline.get("beats", [])}
    result = []
    for section in script["sections"]:
        beats = []
        for source in section["beats"]:
            beat = lookup.get(source["beat_id"])
            if not beat or beat["text"].strip() != source["text"].strip() or beat["end"] <= beat["start"]:
                raise ValueError(f"原文与语音版本不匹配或时间轴缺失: {source['beat_id']}")
            beats.append({**source, **beat})
        duration = beats[-1]["end"] - beats[0]["start"]
        result.append(
            {
                **section,
                "beats": beats,
                "start": beats[0]["start"],
                "end": beats[-1]["end"],
                "duration": round(duration, 3),
                "recommended_scenes": max(1, min(6, math.ceil(duration / 75))),
                "pacing_guidance": "建议每幕承载约45–90秒讲解；动作保持自然，按原文逐步补充，允许理解停留。",
            }
        )
    return result


def scene_window(section: dict, start_id: str, end_id: str) -> tuple[float, float]:
    ids = [b["beat_id"] for b in section["beats"]]
    if start_id not in ids or end_id not in ids or ids.index(start_id) > ids.index(end_id):
        raise ValueError("场景起止段落必须来自同一节且按原文顺序")
    return section["beats"][ids.index(start_id)]["start"], section["beats"][ids.index(end_id)]["end"]


def cue_window(section: dict, beat_id: str, quote: str, occurrence: int = 1) -> tuple[float, float, str]:
    beat = next((b for b in section["beats"] if b["beat_id"] == beat_id), None)
    if beat is None:
        raise ValueError(f"段落不存在: {beat_id}")
    offset = -1
    for _ in range(occurrence):
        offset = beat["text"].find(quote, offset + 1)
        if offset < 0:
            raise ValueError(
                f"触发引文不在原文或出现次数不匹配: {quote}；段落 {beat_id} 的原文为：{beat['text']}；"
                "请直接复制其中的短引文，不要改写"
            )
    # 字幕文本来自 TTS 的原文还原；用字符位置区分同一句引文的重复出现。
    cursor = 0
    for sentence in beat.get("sentences", []):
        pos = beat["text"].find(sentence["text"], cursor)
        if pos < 0:
            continue
        if pos <= offset < pos + len(sentence["text"]):
            return sentence["start"], sentence["end"], "sentence"
        cursor = pos + len(sentence["text"])
    return beat["start"], beat["end"], "beat"


def cue_time(section: dict, beat_id: str, quote: str, occurrence: int = 1) -> tuple[float, str]:
    start, _end, precision = cue_window(section, beat_id, quote, occurrence)
    return start, precision


@dataclass(frozen=True)
class ScheduledVisualStep:
    start: float
    end: float
    cue_start: float
    cue_end: float
    alignment: str


def schedule_animation(
    plan: SetAnimationParams,
    section: dict,
    start: float,
    end: float,
    effects: dict[str, str],
    teaching_order: dict[str, int] | None = None,
) -> dict[str, ScheduledVisualStep]:
    """句首是出场锚点而非完成死线；在段落/场景内调度，最多跨句延后4秒。

    保留语义依赖、箭头连接条件和单手约束。仅压缩冲突链上的动作，
    不提前揭示内容、不改变模型指定的依赖，也不把无法安排的动作塞到幕尾。
    """
    steps = {s.step_id: s for s in plan.steps}
    groups = {g.group_id: g for g in plan.groups}
    group_steps = {s.group_id: s.step_id for s in plan.steps}
    missing = sorted(set(groups) - set(group_steps))
    unknown = sorted(set(group_steps) - set(groups))
    if missing or unknown:
        raise ValueError(f"每个分组必须恰好有一个出场步骤；缺少步骤的分组={missing}；步骤引用未知分组={unknown}")
    cues, deadlines, preferred, minimum = {}, {}, {}, {}
    beats = {b["beat_id"]: b for b in section["beats"]}
    dependencies = {s.step_id: set(s.depends_on) for s in plan.steps}
    for key, step in steps.items():
        when, until, precision = cue_window(section, **step.cue.model_dump())
        if when < start - 0.01 or when >= end:
            raise ValueError(f"{key} 的触发原文不在场景范围 {start:.3f}–{end:.3f} 秒内，请改用本幕原文")
        cues[key] = (max(start, when), until, precision)
        deadlines[key] = min(end, beats[step.cue.beat_id]["end"], until + 4.0)
        effect = effects[key]
        minimum[key] = {"fade": 0.35, "wipe": 0.6, "draw": 1.2}[effect]
        default = {"fade": 0.7, "wipe": 1.4, "draw": 2.8 if step.hand else 2.4}[effect]
        preferred[key] = max(minimum[key], step.duration_seconds or default)
        if unknown_steps := dependencies[key] - set(steps):
            raise ValueError(f"步骤 {key} 依赖不存在的 step_id={sorted(unknown_steps)}；有效步骤={list(steps)}")
    connectors = []
    for relation in plan.relations:
        refs = [relation.source_group, relation.target_group]
        if relation.connector_group:
            refs.append(relation.connector_group)
        if unknown_groups := set(refs) - set(groups):
            raise ValueError(f"内容关系引用了未知分组={sorted(unknown_groups)}；有效分组={list(groups)}")
        if relation.connector_group:
            source, target, connector = [group_steps[g] for g in refs]
            dependencies[connector].add(source)
            connectors.append((target, connector))

    # 先按语义依赖、再按讲解锚点排序，同一只手沿此顺序绘制。
    pending = {key: len(parents) for key, parents in dependencies.items()}
    children = {key: set() for key in steps}
    for key, parents in dependencies.items():
        for parent in parents:
            children[parent].add(key)
    ranks = teaching_order or {}
    ready = [(cues[key][0], ranks.get(key, 0), key) for key, count in pending.items() if count == 0]
    heapify(ready)
    order = []
    while ready:
        _, _, key = heappop(ready)
        order.append(key)
        for child in sorted(children[key]):
            pending[child] -= 1
            if not pending[child]:
                heappush(ready, (cues[child][0], ranks.get(child, 0), child))
    if len(order) != len(steps):
        raise ValueError(f"出场依赖或源节点关系包含循环：{sorted(key for key, count in pending.items() if count)}")
    hands = [key for key in order if steps[key].hand and effects[key] == "draw"]
    for previous, current in pairwise(hands):
        dependencies[current].add(previous)

    def solve(durations: dict[str, float]) -> tuple[dict[str, float], list[str], bool]:
        # start(child) >= end(parent)。目标可在箭头绘制过程中出现，但不能晚于箭头完成。
        edges = [(p, key, durations[p]) for key in order for p in sorted(dependencies[key])]
        edges.extend((target, connector, -durations[connector]) for target, connector in connectors)
        times = {key: cues[key][0] for key in order}
        changed = []
        for _ in steps:
            changed = []
            for parent, child, distance in edges:
                candidate = times[parent] + distance
                if candidate > times[child] + 1e-8:
                    times[child] = candidate
                    changed.append(child)
            if not changed:
                break
        conflicts = [key for key in order if times[key] + durations[key] > deadlines[key] + 1e-8]
        return times, conflicts or changed, bool(changed)

    durations = preferred.copy()
    times, conflicts, cycle = solve(durations)
    if conflicts:
        # 找出冲突的所有前置约束；其他独立对象保持原来时长。
        parents = {key: set(value) for key, value in dependencies.items()}
        for target, connector in connectors:
            parents[connector].add(target)
        affected = set()
        for _ in steps:
            stack = list(conflicts)
            while stack:
                key = stack.pop()
                if key not in affected:
                    affected.add(key)
                    stack.extend(parents[key])
            durations = {key: minimum[key] if key in affected else preferred[key] for key in order}
            times, conflicts, cycle = solve(durations)
            if not conflicts or set(conflicts) <= affected:
                break
        if conflicts:
            key = conflicts[0]
            when, until, _ = cues[key]
            reason = "节点、连接线与出场依赖相互等待" if cycle else "最短自然时长仍无法放入讲解窗口"
            raise ValueError(
                f"步骤 {key}（{groups[steps[key].group_id].name}）{reason}："
                f"锚点 {when:.3f}–{until:.3f} 秒，段落/场景及延后限制要求 {deadlines[key]:.3f} 秒前完成，"
                f"按最短动作 {durations[key]:.3f} 秒计算仍最早于 {times[key] + durations[key]:.3f} 秒完成；"
                f"前置步骤={sorted(parents[key])}。请改用更合适的原文锚点、合并对象或移除不必要的依赖；无需手算时长"
            )
        # 在可行范围内尽量保留自然时长，避免一次冲突令整幕动作变快。
        low, high = 0.0, 1.0
        for _ in range(16):
            scale = (low + high) / 2
            trial = {
                key: minimum[key] + (preferred[key] - minimum[key]) * scale if key in affected else preferred[key]
                for key in order
            }
            _, errors, _ = solve(trial)
            if errors:
                high = scale
            else:
                low = scale
        durations = {
            key: minimum[key] + (preferred[key] - minimum[key]) * low if key in affected else preferred[key]
            for key in order
        }
        times, _, _ = solve(durations)
    return {key: ScheduledVisualStep(times[key], times[key] + durations[key], *cues[key]) for key in order}


def pacing_report(section: dict, scenes: list[dict]) -> dict:
    events = sorted(
        {round(p["start"], 3) for scene in scenes for p in scene.get("parts", [])}
        | {round(scene["start"], 3) for scene in scenes}
    )
    checkpoints = [section["start"], *events, section["end"]]
    max_gap = max((b - a for a, b in pairwise(checkpoints)), default=section["duration"])
    last_update = max(events, default=section["start"])
    warnings = []
    if section["duration"] >= 120 and last_update < section["start"] + section["duration"] * 0.6:
        warnings.append(
            "主要画面变化全部发生在本节前60%，后续长时间只有已完成画面；请后移原文触发点、增加有解释力的幕，或说明停留理由。"
        )
    if max_gap > 100:
        warnings.append(f"最长无新内容间隔{max_gap:.0f}秒，检查是否需要分幕或后续补充；不要靠放慢绘制填满。")
    return {
        "duration": section["duration"],
        "scene_count": len(scenes),
        "recommended_scenes": section["recommended_scenes"],
        "last_visual_update": round(last_update - section["start"], 3),
        "longest_still_seconds": round(max_gap, 3),
        "warnings": warnings,
    }


def validate_section_coverage(section: dict, scenes: list[dict], *, strict_pacing: bool = True) -> list[str]:
    if not scenes:
        return [f"{section['section_id']} 缺少动画"]
    ids = [b["beat_id"] for b in section["beats"]]
    ordered = sorted(scenes, key=lambda s: s["start"])
    covered = []
    for scene in ordered:
        covered.extend(ids[ids.index(scene["start_beat_id"]) : ids.index(scene["end_beat_id"]) + 1])
    if covered != ids:
        return [f"{section['section_id']} 场景必须按顺序连续覆盖本节段落，不能遗漏或重复"]
    report = pacing_report(section, ordered)
    if strict_pacing and report["warnings"] and not any(len(s.get("pacing_note", "").strip()) >= 15 for s in ordered):
        return [f"{section['section_id']}: {w}" for w in report["warnings"]]
    return []
