"""把导演的真实候选绑定编译成遮罩和运动；不猜测语义或重排分支。"""

import json
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np

from app.schemas.lesson_visual import SetAnimationParams
from app.services.lesson_visual_image import ink_mask, read_image, save_mask
from app.services.lesson_visual_motion import bounds_for, make_motion
from app.services.lesson_visual_timing import schedule_animation


@lru_cache(maxsize=1)
def _hand_sprite() -> tuple[np.ndarray, tuple[float, float]]:
    """与手机使用相同透明素材和笔尖位置，预览时仅解码缩放一次。"""
    folder = Path(__file__).parents[1] / "assets"
    tool = json.loads((folder / "lesson-tools.json").read_text())["hand"]
    image = cv2.imread(str(folder / tool["file"]), cv2.IMREAD_UNCHANGED)
    if image is None or image.shape[2] != 4:
        raise ValueError("执笔手素材缺失或不含透明通道")
    scale = tool["displayWidth"] / tool["width"]
    hand = cv2.resize(image, (tool["displayWidth"], round(tool["height"] * scale)), interpolation=cv2.INTER_AREA)
    return hand, (tool["anchor"]["x"] * scale, tool["anchor"]["y"] * scale)


def prepare_candidates(folder: Path) -> list[dict]:
    from app.services.lesson_visual_svg import convert_svg, extract_atoms, make_candidates

    image = read_image(folder / "image.png")
    convert_svg(folder / "image.png", folder, image)
    candidates = make_candidates(extract_atoms(image, folder), image)
    np.savez_compressed(folder / "masks.npz", **{c["id"]: c["mask"] for c in candidates})
    metadata = [
        {
            k: ([{a: v for a, v in atom.items() if a != "mask"} for atom in value] if k == "atoms" else value)
            for k, value in c.items()
            if k != "mask"
        }
        for c in candidates
    ]
    (folder / "candidates.json").write_text(json.dumps(metadata), encoding="utf-8")
    return metadata


def candidate_page(folder: Path, page: int, selected: list[str]) -> tuple[bytes, list[dict]]:
    candidates = json.loads((folder / "candidates.json").read_text())
    if selected:
        known = {c["id"] for c in candidates}
        if set(selected) - known:
            raise ValueError("候选编号不存在")
        chosen = [c for c in candidates if c["id"] in selected]
    else:
        chosen = candidates[page * 50 : (page + 1) * 50]
    if not chosen:
        raise ValueError("该候选页为空")
    image = read_image(folder / "image.png")
    image = cv2.resize(image, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
    for c in chosen:
        left, top, right, bottom = [round(v * 2) for v in c["bounds"]]
        cv2.rectangle(image, (left, top), (right, bottom), (200, 140, 90), 1)
        point = (max(2, left), max(20, top))
        cv2.putText(image, c["id"], point, cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 255), 4)
        cv2.putText(image, c["id"], point, cv2.FONT_HERSHEY_SIMPLEX, 0.5, (150, 60, 10), 1)
    if selected:
        boxes = np.array([c["bounds"] for c in chosen]) * 2
        left, top = np.maximum(boxes[:, :2].min(axis=0) - 30, 0)
        right, bottom = np.minimum(boxes[:, 2:].max(axis=0) + 30, [image.shape[1], image.shape[0]])
        image = image[top:bottom, left:right]
    return cv2.imencode(".png", image)[1].tobytes(), [
        {
            "id": c["id"],
            "bounds": c["bounds"],
            "kind": c["kind"],
            "paths": len(c["atoms"]),
            "name": c.get("semantic_name", ""),
            "uncertainty": c.get("uncertainty", ""),
        }
        for c in chosen
    ]


def compile_scene(folder: Path, plan: SetAnimationParams, section: dict, start: float, end: float) -> dict:
    candidates = {c["id"]: c for c in json.loads((folder / "candidates.json").read_text())}
    groups = {g.group_id: g for g in plan.groups}
    effects = {}
    for step in plan.steps:
        group = groups.get(step.group_id)
        if group is None:
            # 调度器会返回包含缺失分组的准确反馈。
            effects[step.step_id] = step.effect
            continue
        if unknown := set(group.candidate_ids) - set(candidates):
            raise ValueError(f"分组 {group.group_id} 引用了不存在的候选={sorted(unknown)}")
        paths = [a for c in group.candidate_ids for a in candidates[c]["atoms"] if a["kind"] == "stroke"]
        effects[step.step_id] = (
            "wipe" if step.effect == "draw" and (group.kind != "line_art" or not paths) else step.effect
        )
    timings = schedule_animation(plan, section, start, end, effects)
    order = {key: index for index, key in enumerate(timings)}
    image = read_image(folder / "image.png")
    ink = ink_mask(image)
    masks = np.load(folder / "masks.npz")
    available = np.maximum.reduce([masks[c] for c in candidates]) & ink
    owned = np.zeros_like(ink)
    parts = []
    hand_intervals = []
    try:
        for step in sorted(plan.steps, key=lambda s: (timings[s.step_id].start, order[s.step_id])):
            group = groups[step.group_id]
            if any(c not in candidates for c in group.candidate_ids):
                raise ValueError("不能引用图片中不存在的候选")
            mask = np.maximum.reduce([masks[c] for c in group.candidate_ids]) & ink
            # 仅补一像素邻域的轮廓/抗锯齿边缘；所有其他已识别区域预先保护，不做远距离归属猜测。
            raw_pixels = int(mask.sum())
            mask |= cv2.dilate(mask, np.ones((3, 3), np.uint8)) & (1 - available)
            local_pixels = int((mask & ink).sum()) - raw_pixels
            # 消除候选中心线相交处的重复像素；不把未知墨迹最近邻填进其他语义组。
            mask &= 1 - owned
            if not np.any(mask):
                raise ValueError(f"分组 {group.name} 没有独立可见像素")
            owned |= mask
            bounds = bounds_for(mask)
            atoms = [a for c in group.candidate_ids for a in candidates[c]["atoms"]]
            paths = [a for a in atoms if a["kind"] == "stroke"]
            action = effects[step.step_id]
            render_action = "sketch" if action == "draw" else action
            origin = (bounds[0], bounds[1])
            relation = next((r for r in plan.relations if r.connector_group == group.group_id), None)
            if relation:
                source_mask = np.maximum.reduce([masks[c] for c in groups[relation.source_group].candidate_ids])
                left, top, right, bottom = bounds_for(source_mask)
                origin = ((left + right) / 2, (top + bottom) / 2)
            motion = make_motion({"paths": paths, "motion_origin": origin}, bounds) if action == "draw" else []
            if action == "draw" and not motion:
                render_action = "wipe"
            timing = timings[step.step_id]
            begin, finish, granularity = timing.start, timing.end, timing.alignment
            has_hand = step.hand and render_action == "sketch"
            if has_hand:
                if any(begin < b - 1e-8 and finish > a + 1e-8 for a, b in hand_intervals):
                    raise ValueError("两个手部绘制动作同时发生；请使用不同原文触发点或仅保留一只手")
                hand_intervals.append((begin, finish))
            filename = f"mask-{group.group_id}.png"
            save_mask(folder / filename, mask)
            parts.append(
                {
                    "name": group.name,
                    "group_id": group.group_id,
                    "action": render_action,
                    "bounds": bounds,
                    "focus_bounds": bounds,
                    "mask": filename,
                    "motion": motion,
                    "start": round(begin, 3),
                    "end": round(finish, 3),
                    "direction": step.direction,
                    "has_hand": has_hand,
                    "fallback_pixels": local_pixels,
                    "fallback_ratio": round(local_pixels / max(1, raw_pixels), 4),
                    "alignment": granularity,
                }
            )
    finally:
        masks.close()
    return {
        "policy": "lesson-visual-v1",
        "compiler_version": 3,
        "timing_adjustments": [
            {
                "step_id": step.step_id,
                "delay_seconds": round(timings[step.step_id].start - timings[step.step_id].cue_start, 3),
                "duration_seconds": round(timings[step.step_id].end - timings[step.step_id].start, 3),
            }
            for step in plan.steps
        ],
        "unassigned_regions": [
            {"id": key, "name": c.get("semantic_name", key)}
            for key, c in candidates.items()
            if key not in {ref for g in plan.groups for ref in g.candidate_ids}
        ],
        "width": image.shape[1],
        "height": image.shape[0],
        "start": start,
        "end": end,
        "duration": end - start,
        "parts": parts,
        "assigned_ink_ratio": round(float((owned & ink).sum() / max(1, ink.sum())), 4),
        "candidate_coverage_ratio": round(float((owned & available).sum() / max(1, available.sum())), 4),
        "pacing_note": plan.pacing_note,
    }


def _ease(value: float) -> float:
    value = max(0.0, min(1.0, value))
    return value * value * (3 - 2 * value)


def render_frame(folder: Path, scene: dict, seconds: float) -> np.ndarray:
    """与客户端共用的运动协议：提笔不揭示，补全只在本组遮罩内发生。"""
    image = read_image(folder / "image.png")
    frame = np.full_like(image, 255)
    pen = None
    for part in scene["parts"]:
        if seconds <= part["start"]:
            continue
        progress = min(1.0, (seconds - part["start"]) / (part["end"] - part["start"]))
        mask = cv2.imread(str(folder / part["mask"]), cv2.IMREAD_UNCHANGED)[:, :, 3] / 255.0
        alpha = 1.0
        if progress < 1:
            if part["action"] == "fade":
                alpha = _ease(progress / 0.82)
            elif part["action"] == "wipe":
                left, top, right, bottom = part["bounds"]
                if part["direction"] == "top_to_bottom":
                    mask[int(top + (bottom - top) * _ease(progress / 0.88)) :, :] = 0
                else:
                    mask[:, int(left + (right - left) * _ease(progress / 0.88)) :] = 0
            else:
                reveal = np.zeros(mask.shape, np.uint8)
                motion_time = max(0.0, min(1.0, (progress - 0.04) / 0.78))
                for motion in part["motion"]:
                    local = max(0.0, min(1.0, (motion_time - motion["start"]) / (motion["end"] - motion["start"])))
                    points = np.asarray(motion["points"], dtype=float)
                    lengths = np.linalg.norm(np.diff(points, axis=0), axis=1)
                    remaining = float(lengths.sum()) * local
                    visible = [points[0]]
                    for index, length in enumerate(lengths):
                        if length > remaining:
                            visible.append(points[index] + (points[index + 1] - points[index]) * remaining / length)
                            break
                        visible.append(points[index + 1])
                        remaining -= length
                    if motion["draw"] and local > 0:
                        cv2.polylines(
                            reveal,
                            [np.rint(visible).astype(np.int32)],
                            False,
                            255,
                            max(1, round(motion["width"])),
                            cv2.LINE_AA,
                        )
                        radius = max(1, round(motion["width"] / 2))
                        for point in (visible[0], visible[-1]):
                            cv2.circle(reveal, tuple(np.rint(point).astype(int)), radius, 255, -1)
                    if part["has_hand"] and motion["start"] <= motion_time <= motion["end"]:
                        opacity = (
                            (1.0 if motion["draw"] else 0.25)
                            * _ease(progress / 0.07)
                            * (1 - _ease((progress - 0.8) / 0.12))
                        )
                        pen = (*visible[-1], opacity)
                tail = _ease((progress - 0.78) / 0.18)
                mask *= reveal / 255.0 + (1 - reveal / 255.0) * tail
        source = image
        if part.get("image"):
            rgba = cv2.imread(str(folder / part["image"]), cv2.IMREAD_UNCHANGED)
            source = rgba[:, :, :3]
            mask *= rgba[:, :, 3] / 255.0
        mask = (mask * alpha)[:, :, None]
        frame = (frame * (1 - mask) + source * mask).astype(np.uint8)
    if pen and pen[2] > 0.01:
        hand, anchor = _hand_sprite()
        x, y = round(pen[0] - anchor[0]), round(pen[1] - anchor[1])
        left, top, right, bottom = (
            max(0, x),
            max(0, y),
            min(frame.shape[1], x + hand.shape[1]),
            min(frame.shape[0], y + hand.shape[0]),
        )
        if right > left and bottom > top:
            patch = hand[top - y : bottom - y, left - x : right - x]
            alpha = patch[:, :, 3:] / 255.0 * pen[2]
            frame[top:bottom, left:right] = frame[top:bottom, left:right] * (1 - alpha) + patch[:, :, :3] * alpha
    return frame


def preview_frames(folder: Path, scene: dict) -> bytes:
    times = sorted(
        {scene["start"], scene["end"], *[t for p in scene["parts"] for t in ((p["start"] + p["end"]) / 2, p["end"])]}
    )
    if len(times) > 12:
        times = [times[i] for i in np.linspace(0, len(times) - 1, 12).astype(int)]
    frames = []
    for seconds in times:
        frame = render_frame(folder, scene, seconds)
        thumb = cv2.resize(frame, (384, round(frame.shape[0] * 384 / frame.shape[1])))
        cv2.putText(thumb, f"{seconds:.1f}s", (8, 20), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (100, 70, 40), 1)
        frames.append(thumb)
    while len(frames) % 3:
        frames.append(np.full_like(frames[0], 255))
    sheet = np.vstack([np.hstack(frames[i : i + 3]) for i in range(0, len(frames), 3)])
    return cv2.imencode(".png", sheet)[1].tobytes()
