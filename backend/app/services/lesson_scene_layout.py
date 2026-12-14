"""把区域、相对关系和文字层级编译为可验证的像素布局。无AI调用。"""

import re
from collections import defaultdict
from pathlib import Path

from PIL import Image

from app.schemas.lesson_scene import ComposeScene
from app.schemas.lesson_scene_design import DesignScene, TeachingObject
from app.services.lesson_scene_render import SceneCompileError, handwriting
from app.services.lesson_text_layout import measure_text

MARGIN, GAP = 36, 32
LAYOUT_VERSION = 2
FONT_SIZES = {"key": 44, "normal": 36, "note": 30}


def _error(message: str, ids: list[str]) -> SceneCompileError:
    return SceneCompileError(
        "LAYOUT_DENSE",
        ",".join(ids),
        "objects",
        message,
        ["精简标签或减少重复对象", "调整position/relative_to表达更清楚的布局关系；不用填写尺寸"],
    )


def resolve_layout(design: DesignScene, brief: dict, materials: dict[str, Path]) -> ComposeScene:
    objects = {obj.object_id: obj for obj in design.objects}
    drawable = [obj for obj in design.objects if obj.kind in {"illustration", "text", "shape"}]
    children: dict[str, list[TeachingObject]] = defaultdict(list)
    for obj in drawable:
        if obj.relative_to:
            children[obj.relative_to].append(obj)
    # 独立校验布局依赖，不把位置参照误当作动画时序依赖。
    for obj in drawable:
        seen = {obj.object_id}
        current = obj
        while current.relative_to:
            if current.relative_to in seen:
                raise _error("相对位置形成循环，请指定独立主体作为布局根", sorted(seen))
            seen.add(current.relative_to)
            current = objects[current.relative_to]
    roots = [obj for obj in drawable if not obj.relative_to]
    if not roots:
        raise _error("至少需要一个独立教学实体", list(objects))
    dimensions = {}
    for obj in drawable:
        if obj.kind == "illustration":
            if obj.asset_id not in materials:
                raise SceneCompileError(
                    "UNKNOWN_ASSET", obj.object_id, "asset_id", "只能引用已成功生成的素材", list(materials)
                )
            with Image.open(materials[obj.asset_id]) as image:
                dimensions[obj.object_id] = image.size

    def cluster(
        obj: TeachingObject, limit: float, image_height: float, flow: bool = False
    ) -> tuple[dict, float, float]:
        grouped: dict[str, list] = defaultdict(list)
        for child in children[obj.object_id]:
            if flow and child.position != "inside":
                continue
            grouped[child.position if child.position != "auto" else "below"].append(child)
        horizontal = int(bool(grouped["left"])) + int(bool(grouped["right"]))
        lane = (limit - horizontal * GAP) / (horizontal + 1)
        if lane < 70:
            raise _error("横向关系过多，请改成上下关系或精简标签", [obj.object_id])
        if obj.kind == "text":
            try:
                measured = measure_text(obj.text, handwriting(FONT_SIZES[obj.importance]), lane - 6)
            except ValueError as error:
                raise _error(str(error), [obj.object_id]) from error
            width, height = measured.width + 6, measured.height + 6
        elif obj.kind == "illustration":
            iw, ih = dimensions[obj.object_id]
            scale = min(min(lane, 360) / iw, image_height / ih)
            width, height = max(1, iw * scale), max(1, ih * scale)
        else:
            width = min(lane, 230 if obj.shape in {"line", "curve"} else 190)
            height = {"line": 2, "curve": 115, "rect": 100, "ellipse": 104}[obj.shape]
        inside_padding = 64 if obj.kind == "shape" and obj.shape == "ellipse" else 36
        inside = [cluster(child, max(65, lane - inside_padding), image_height, flow) for child in grouped["inside"]]
        if inside:
            inner_width = max(w for _, w, _ in inside)
            inner_height = sum(h for _, _, h in inside) + 12 * (len(inside) - 1)
            if obj.kind == "shape" and obj.shape in {"rect", "ellipse"}:
                # 椭圆边缘向内收缩，给内部标签比矩形更多留白。
                padding = 64 if obj.shape == "ellipse" else 36
                width, height = max(width, inner_width + padding), max(height, inner_height + padding)
            elif inner_width > width - 16 or inner_height > height - 16:
                raise _error("内部标签超过主体可用空间，请使用外侧标签", [obj.object_id])
        body: dict[str, list[float]] = {obj.object_id: [0, 0, width, height]}
        iy = (height - (sum(h for _, _, h in inside) + 12 * max(0, len(inside) - 1))) / 2
        for rects, cw, ch in inside:
            for key, (x, y, w, h) in rects.items():
                body[key] = [x + (width - cw) / 2, y + iy, w, h]
            iy += ch + 12
        for side in ["left", "right", "above", "below"]:
            prepared = [
                cluster(child, lane if side in {"left", "right"} else limit, image_height, flow)
                for child in grouped[side]
            ]
            total_height = sum(h for _, _, h in prepared) + GAP * max(0, len(prepared) - 1)
            cursor = (
                (height - total_height) / 2
                if side in {"left", "right"}
                else -total_height - GAP
                if side == "above"
                else height + GAP
            )
            for rects, cw, ch in prepared:
                cx = -cw - GAP if side == "left" else width + GAP if side == "right" else (width - cw) / 2
                for key, (x, y, w, h) in rects.items():
                    body[key] = [x + cx, y + cursor, w, h]
                cursor += ch + GAP
        left = min(r[0] for r in body.values())
        top = min(r[1] for r in body.values())
        right = max(r[0] + r[2] for r in body.values())
        bottom = max(r[1] + r[3] for r in body.values())
        body = {key: [x - left, y - top, w, h] for key, (x, y, w, h) in body.items()}
        if right - left > limit + 0.1:
            raise _error("该组对象的横向关系过宽，请改成上下关系或缩短标签", list(body))
        return body, right - left, bottom - top

    def pack(
        items: list[TeachingObject],
        zone: tuple[float, float, float, float],
        image_height: float = 280,
        *,
        flow: bool = False,
    ) -> tuple[dict, float]:
        if not items:
            return {}, 0
        x0, y0, width, height = zone
        last_error = None
        for columns in range(1, min(3, len(items)) + 1):
            column_width = (width - GAP * (columns - 1)) / columns
            heights = [0.0] * columns
            placed = {}
            current_column = 0
            try:
                for obj in items:
                    rects, cw, ch = cluster(obj, column_width, image_height, flow)
                    if flow:
                        if heights[current_column] and heights[current_column] + ch > height:
                            current_column += 1
                        if current_column >= columns:
                            raise _error("本栏已满，需要更多列", [obj.object_id])
                        column = current_column
                    else:
                        column = min(range(columns), key=lambda n: (heights[n], n))
                    dx = x0 + column * (column_width + GAP)
                    # 图片在所属列中居中，文字保持自然的左对齐。
                    if obj.kind == "illustration":
                        dx += (column_width - cw) / 2
                    dy = y0 + heights[column]
                    for key, (x, y, w, h) in rects.items():
                        placed[key] = [x + dx, y + dy, w, h]
                    heights[column] += ch + GAP
                used = max(heights) - GAP
                if used <= height + 0.1:
                    return placed, used
            except SceneCompileError as error:
                last_error = error
        if last_error:
            raise last_error
        raise _error("当前幕信息密度过高，正常字号和留白无法容纳", [obj.object_id for obj in items])

    def preferred_layout() -> dict:
        above = [obj for obj in roots if obj.position == "above"]
        below = [obj for obj in roots if obj.position == "below"]
        main = [obj for obj in roots if obj.position not in {"above", "below"}]
        available_width = 1280 - MARGIN * 2
        boxes, top_height = pack(above, (MARGIN, MARGIN, available_width, 150), 120)
        bottom_boxes, bottom_height = pack(below, (MARGIN, 0, available_width, 160), 120)
        for key, (x, y, w, h) in bottom_boxes.items():
            boxes[key] = [x, y + 720 - MARGIN - bottom_height, w, h]
        y0 = MARGIN + (top_height + GAP if above else 0)
        available_height = 720 - MARGIN - y0 - (bottom_height + GAP if below else 0)
        explicit = any(obj.position in {"left", "right"} for obj in main)
        pictures = [obj for obj in main if obj.kind == "illustration"]
        if explicit or (pictures and len(main) > len(pictures)):
            left = [
                obj for obj in main if obj.position == "left" or (obj.position == "auto" and obj.kind == "illustration")
            ]
            right = [obj for obj in main if obj not in left]
            # 纯左右图示对半；人物侧留更窄区域，把阅读宽度交给文字。
            left_width = (
                390 if left and all(obj.kind == "illustration" for obj in left) else (available_width - GAP) / 2
            )
            if not left or not right:
                main_boxes, _ = pack(main, (MARGIN, y0, available_width, available_height))
            else:
                try:
                    main_boxes, _ = pack(
                        left,
                        (MARGIN, y0, left_width, available_height),
                        min(280, available_height / max(1, len(pictures)) - GAP),
                    )
                    other, _ = pack(
                        right, (MARGIN + left_width + GAP, y0, available_width - left_width - GAP, available_height)
                    )
                    main_boxes.update(other)
                except SceneCompileError:
                    # 区域是构图偏好，空间不足时可自动重排；相对关系和完整术语始终保留。
                    main_boxes, _ = pack(main, (MARGIN, y0, available_width, available_height), 220)
        else:
            main_boxes, _ = pack(main, (MARGIN, y0, available_width, available_height))
        boxes.update(main_boxes)
        return boxes

    try:
        boxes = preferred_layout()
    except SceneCompileError:
        # 位置是构图偏好。密集/多级关系改用按锚点顺序的连续分栏；内部标签归属保持不变。
        # 不修改文字、字号、连接引用或出场锚点，也不向AI反复索要像素尺寸。
        flow_items = [obj for obj in drawable if obj.position != "inside"]
        indexed = {obj.object_id: index for index, obj in enumerate(drawable)}
        flow_items.sort(key=lambda obj: (tuple(int(n) for n in re.findall(r"\d+", obj.cue_id)), indexed[obj.object_id]))
        headings = [obj for obj in flow_items if obj.position == "above" and not obj.relative_to]
        footers = [obj for obj in flow_items if obj.position == "below" and not obj.relative_to]
        main = [obj for obj in flow_items if obj not in headings and obj not in footers]
        width = 1280 - 2 * MARGIN
        boxes, top_height = pack(headings, (MARGIN, MARGIN, width, 150), 120, flow=True)
        bottom, bottom_height = pack(footers, (MARGIN, 0, width, 160), 120, flow=True)
        for key, (x, y, w, h) in bottom.items():
            boxes[key] = [x, y + 720 - MARGIN - bottom_height, w, h]
        y0 = MARGIN + (top_height + GAP if headings else 0)
        height = 720 - MARGIN - y0 - (bottom_height + GAP if footers else 0)
        body, _ = pack(main, (MARGIN, y0, width, height), 220, flow=True)
        boxes.update(body)
    result = []
    for obj in design.objects:
        common = {
            "object_id": obj.object_id,
            "name": (obj.text or obj.meaning or obj.asset_id or obj.object_id)[:80],
            "cue_id": obj.cue_id,
            "depends_on": obj.depends_on,
            "hand": obj.hand,
            "color": obj.color,
            "kind": obj.kind,
        }
        if obj.kind in {"text", "shape", "illustration"}:
            x, y, w, h = boxes[obj.object_id]
            common["box"] = {"x": round(x, 3), "y": round(y, 3), "width": round(w, 3), "height": round(h, 3)}
        if obj.kind == "text":
            common.update(
                text=obj.text,
                font_size=FONT_SIZES[obj.importance],
                label_for=obj.relative_to if obj.position == "inside" else None,
            )
        elif obj.kind == "illustration":
            common["asset_id"] = obj.asset_id
        elif obj.kind == "shape":
            common["shape"] = obj.shape
            if obj.shape == "curve":
                ys = {
                    "rise": [0.9, 0.75, 0.45, 0.1],
                    "fall": [0.1, 0.45, 0.75, 0.9],
                    "flat": [0.5] * 4,
                    "spike": [0.9, 0.85, 0.1, 0.85],
                }[obj.trend]
                common["points"] = [{"x": i / 3, "y": value} for i, value in enumerate(ys)]
        elif obj.kind == "connector":
            common.update(source_id=obj.source_id, target_id=obj.target_id, meaning=obj.meaning)
        else:
            common.update(target_id=obj.target_id, mark=obj.mark)
        result.append(common)
    order = {"illustration": 0, "shape": 0, "connector": 1, "text": 2, "emphasis": 3}
    result.sort(key=lambda obj: order[obj["kind"]])
    return ComposeScene.model_validate({**brief, "objects": result, "pacing_note": design.pacing_note})
