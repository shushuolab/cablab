"""课堂描画的局部包围框和共用笔尖运动轨迹。"""

import math
from itertools import pairwise

import cv2
import numpy as np


def bounds_for(mask: np.ndarray) -> list[int]:
    ys, xs = np.nonzero(mask)
    return [int(xs.min()), int(ys.min()), int(xs.max() + 1), int(ys.max() + 1)]


def make_motion(part: dict, focus: list[int]) -> list[dict]:
    left, top, right, bottom = focus
    strokes = []
    raw = [p for p in part["paths"] if p["length"] > 3]
    raw = [p for p in raw if any(left - 3 <= x <= right + 3 and top - 3 <= y <= bottom + 3 for x, y in p["points"])]
    raw = sorted(raw, key=lambda p: p["length"], reverse=True)[:7]
    current = part.get("motion_origin", (left, top))
    remaining = list(raw)
    while remaining:
        path = min(
            remaining, key=lambda p: min(math.dist(current, p["points"][0]), math.dist(current, p["points"][-1]))
        )
        remaining.remove(path)
        points = path["points"]
        if math.dist(current, points[-1]) < math.dist(current, points[0]):
            points = list(reversed(points))
        points = cv2.approxPolyDP(np.array(points, np.float32), 1.8, False).reshape(-1, 2).astype(float).tolist()
        if len(points) < 2:
            continue
        pen_width = max(12, min(26, path["width"] * 2.2))
        strokes.append({"points": points, "width": pen_width})
        current = points[-1]
    motion = []
    for stroke in strokes:
        points = stroke["points"]
        if motion and math.dist(motion[-1]["points"][-1], points[0]) > 5:
            start = motion[-1]["points"][-1]
            motion.append(
                {
                    "points": [start, points[0]],
                    "width": 0,
                    "draw": False,
                    "weight": min(90, max(24, math.dist(start, points[0]) * 0.32)),
                }
            )
        length = sum(math.dist(a, b) for a, b in pairwise(points))
        motion.append({**stroke, "draw": True, "weight": max(8, length)})
    total = sum(stroke["weight"] for stroke in motion)
    position = 0.0
    for stroke in motion:
        stroke["start"] = position / total
        position += stroke.pop("weight")
        stroke["end"] = position / total
    return motion
