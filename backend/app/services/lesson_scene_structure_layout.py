"""v3 分组布局：最多24个确定性候选，失败不拆散教学分组。"""

import math
import re
from dataclasses import dataclass, field
from itertools import pairwise
from pathlib import Path

from PIL import Image

from app.schemas.lesson_scene import ComposeScene
from app.schemas.lesson_scene_structure import StructuredScene
from app.services.lesson_scene_layout import FONT_SIZES, GAP, MARGIN
from app.services.lesson_scene_render import SceneCompileError, handwriting
from app.services.lesson_scene_routing import ROUTING_VERSION, connector_ports, route_connector
from app.services.lesson_text_layout import _TOKEN, measure_text

STRUCTURE_LAYOUT_VERSION = 12
MAX_CANDIDATES = 24


def protected_words(obj) -> list[str]:
    if len(obj.text) <= 8:
        return [obj.text]
    terms = list(obj.protected_terms)
    terms.extend(re.findall(r"(?<![\u4e00-\u9fff])[\u4e00-\u9fff]{2,8}(?![\u4e00-\u9fff])", obj.text))
    parts = [part.strip() for part in re.split("[·、]", obj.text)]
    if len(parts) > 1 and all(re.fullmatch(r"[\u4e00-\u9fff]{1,8}", part) for part in parts):
        terms.extend(parts)
    return list(dict.fromkeys(terms))


@dataclass
class Packed:
    width: float
    height: float
    boxes: dict[str, list[float]] = field(default_factory=dict)
    wraps: int = 0

    def add(self, other: "Packed", x: float, y: float) -> None:
        self.boxes.update({key: [a + x, b + y, w, h] for key, (a, b, w, h) in other.boxes.items()})
        self.wraps += other.wraps


def resolve_structure(design: StructuredScene, brief: dict, materials: dict[str, Path]) -> ComposeScene:
    return structure_candidates(design, brief, materials)[0]


def structure_candidates(design: StructuredScene, brief: dict, materials: dict[str, Path]) -> list[ComposeScene]:
    objects = {obj.object_id: obj for obj in design.objects}
    groups = {group.group_id: group for group in design.groups}
    labels: dict[str, list] = {}
    for obj in design.objects:
        if obj.label_for:
            labels.setdefault(obj.label_for, []).append(obj)

    render_objects = list(design.objects)

    def ordered(key: str) -> list[str]:
        if key in groups:
            group = groups[key]
            return [
                *([group.title_id] if group.title_id else []),
                *[obj for child in group.children for obj in ordered(child)],
            ]
        return [key, *[obj.object_id for obj in labels.get(key, [])]]

    stride = len(render_objects) * 2 + 2
    ranks = {key: index * stride for index, key in enumerate(ordered(design.root_group_id))}
    for index, obj in enumerate(render_objects):
        if obj.kind == "connector":
            endpoints = [obj.source_id, obj.target_id]
            endpoints.extend(label.object_id for key in endpoints[:] for label in labels.get(key, []))
            # 两端完整出现后立即画关系，不能等所有无关主体都画完。
            # 双向连接具有相同端点优先级，保留导演声明顺序，不能按目标ID倒置。
            ranks[obj.object_id] = max(ranks[key] for key in endpoints) + 2 + index
        elif obj.kind == "emphasis":
            ranks[obj.object_id] = ranks[obj.target_id] + 1
    teaching_order = sorted((obj.object_id for obj in render_objects), key=lambda key: (ranks[key], key))
    if len(render_objects) > 24:
        raise SceneCompileError(
            "STRUCTURE_CAPACITY", design.root_group_id, "groups", "同幕对象超过24个", ["减少同幕步骤或拆幕"]
        )
    sizes = {}
    for obj in design.objects:
        if obj.kind == "illustration":
            if obj.asset_id not in materials:
                raise SceneCompileError("UNKNOWN_ASSET", obj.object_id, "asset_id", "素材不存在", [])
            with Image.open(materials[obj.asset_id]) as image:
                sizes[obj.object_id] = image.size
    rejections, candidates = [], []

    def fail(key: str, message: str) -> None:
        raise SceneCompileError(
            "STRUCTURE_CAPACITY", key, "groups", message, ["精简当前分组的标签或按原文段落拆幕；保留正确素材"]
        )

    def align_units(keys: list[str], items: list[Packed]) -> None:
        """同级素材使用一致的主体槽和标签基线，保持图片比例，不拉伸。"""
        pairs = [(key, item) for key, item in zip(keys, items, strict=True) if key in objects]
        if len(pairs) >= 2 and all(objects[key].kind == "text" for key, _ in pairs):
            baselines = {}
            for key, item in pairs:
                obj = objects[key]
                font = handwriting(FONT_SIZES[obj.importance])
                box = item.boxes[key]
                first = measure_text(obj.text, font, box[2], protected_words(obj)).lines[0]
                baselines[key] = box[1] - font.getbbox(first, anchor="ls")[1]
            baseline = max(baselines.values())
            for key, item in pairs:
                shift = baseline - baselines[key]
                for box in item.boxes.values():
                    box[1] += shift
                item.height += shift
            return
        if len(pairs) < 2 or any(objects[key].kind not in {"illustration", "shape"} for key, _ in pairs):
            return
        prefix = max(item.boxes[key][1] for key, item in pairs)
        height = max(item.boxes[key][3] for key, item in pairs)
        suffix = max(item.height - item.boxes[key][1] - item.boxes[key][3] for key, item in pairs)
        uniform_shapes = all(
            objects[key].kind == "shape" and objects[key].shape in {"rect", "ellipse"} for key, _ in pairs
        )
        width = max(item.boxes[key][2] for key, item in pairs)
        for key, item in pairs:
            _, old_y, _, old_h = item.boxes[key]
            shift = prefix + (height - old_h) / 2 - old_y
            if uniform_shapes:
                new_width = max(item.width, width)
                for box in item.boxes.values():
                    box[0] += (new_width - item.width) / 2
                item.width = new_width
            for object_id, box in item.boxes.items():
                obj = objects[object_id]
                if object_id == key and uniform_shapes:
                    box[:] = [(item.width - width) / 2, prefix, width, height]
                elif object_id == key or obj.placement == "inside":
                    box[1] += shift
                elif obj.placement == "below":
                    box[1] += prefix + height - old_y - old_h
            item.height = prefix + height + suffix

    for candidate in range(MAX_CANDIDATES):
        image_height = (280, 220, 160)[candidate // 8]
        variant = candidate % 8

        def text_box(obj, limit: float) -> Packed:
            font = handwriting(FONT_SIZES[obj.importance])
            terms = protected_words(obj)
            minimum = max((font.getlength(token) for token in [*terms, *_TOKEN.findall(obj.text)]), default=0) + 6
            if minimum > limit:
                fail(obj.object_id, f"完整词组需要宽度{minimum:.0f}，可用{limit:.0f}")
            width = min(limit - 6, max(minimum, min(font.getlength(obj.text) + 1, 460)))
            try:
                measured = measure_text(obj.text, font, width, terms)
            except ValueError as error:
                fail(obj.object_id, str(error))
            return Packed(
                measured.width + 6,
                measured.height + 6,
                {obj.object_id: [0, 0, measured.width + 6, measured.height + 6]},
                len(measured.lines) - 1,
            )

        def leaf(key: str, limit: float, image_height: int = image_height) -> Packed:
            obj = objects[key]
            if obj.kind == "text":
                body = text_box(obj, limit)
            elif obj.kind == "illustration":
                iw, ih = sizes[key]
                scale = min(min(limit, 360) / iw, image_height / ih)
                body = Packed(iw * scale, ih * scale, {key: [0, 0, iw * scale, ih * scale]})
            else:
                width, height = {"rect": (190, 100), "ellipse": (190, 104), "line": (190, 2), "curve": (230, 115)}[
                    obj.shape
                ]
                body = Packed(min(limit, width), height, {key: [0, 0, min(limit, width), height]})
            inside = [text_box(label, limit - 64) for label in labels.get(key, []) if label.placement == "inside"]
            if inside:
                needed_w = max(item.width for item in inside) + 64
                needed_h = sum(item.height for item in inside) + 12 * (len(inside) - 1) + 48
                if obj.kind != "shape" and (needed_w > body.width or needed_h > body.height):
                    fail(key, "内部标签无法放入素材，请改为主体下方标签")
                body.width, body.height = max(body.width, needed_w), max(body.height, needed_h)
                body.boxes[key] = [0, 0, body.width, body.height]
                y = (body.height - needed_h + 48) / 2
                for item in inside:
                    body.add(item, (body.width - item.width) / 2, y)
                    y += item.height + 12
            above = [text_box(label, limit) for label in labels.get(key, []) if label.placement == "above"]
            below = [text_box(label, limit) for label in labels.get(key, []) if label.placement == "below"]
            items = [*above, body, *below]
            width = max(item.width for item in items)
            result = Packed(width, sum(item.height for item in items) + 16 * (len(items) - 1))
            y = 0
            for item in items:
                result.add(item, (width - item.width) / 2, y)
                y += item.height + 16
            return result

        def pack(key: str, limit: float, depth: int = 0, variant: int = variant) -> Packed:
            if limit < 64:
                fail(key, "分组可用宽度不足")
            if key not in groups:
                return leaf(key, limit)
            group = groups[key]
            n = len(group.children)
            strategy = (variant // (2 ** min(depth, 2))) % 4
            layout = group.layout
            if layout == "row":
                columns = n if strategy % 2 == 0 else 1
            elif layout == "column":
                columns = [1, 2, 3, 1][strategy]
            elif layout == "flow":
                columns = [n, math.ceil(n / 2), min(3, n), 1][strategy]
            elif layout == "grid":
                columns = min(n, 2 + strategy % 2)
            else:
                columns = 3
            if layout in {"hub", "cycle"}:
                # 等大的外围单元，中心首项只用于汇聚；空间不足由其他候选或拆幕处理。
                side = (limit - 2 * GAP) / 3
                items = [pack(child, side, depth + 1) for child in group.children]
                slots = [(1, 0), (2, 1), (1, 2), (0, 1), (0, 0), (2, 0), (2, 2), (0, 2)]
                if layout == "hub":
                    slots = [(1, 1), *slots]
                if n > len(slots):
                    fail(key, "汇聚或环形节点过多，请分组或拆幕")
                peripheral = 1 if layout == "hub" else 0
                align_units(group.children[peripheral:], items[peripheral:])
                row_heights = [
                    max((item.height for item, (_, r) in zip(items, slots, strict=False) if r == row), default=0)
                    for row in range(3)
                ]
                row_y = [0, row_heights[0] + GAP, row_heights[0] + row_heights[1] + GAP * 2]
                body = Packed(limit, sum(row_heights) + GAP * 2)
                for item, (col, row) in zip(items, slots, strict=False):
                    body.add(
                        item,
                        col * (side + GAP) + (side - item.width) / 2,
                        row_y[row] + (row_heights[row] - item.height) / 2,
                    )
            else:
                cell_w = (limit - GAP * (columns - 1)) / columns
                items = [pack(child, cell_w, depth + 1) for child in group.children]
                if columns > 1:
                    align_units(group.children, items)
                rows = [items[i : i + columns] for i in range(0, n, columns)]
                body = Packed(
                    limit if columns > 1 else max(item.width for item in items),
                    sum(max(item.height for item in row) for row in rows) + GAP * (len(rows) - 1),
                )
                if layout in {"row", "flow", "grid"}:
                    body.wraps += len(rows) - 1
                elif columns > 1:
                    body.wraps += 10 * (columns - 1)
                y = 0
                for row in rows:
                    height = max(item.height for item in row)
                    for col, item in enumerate(row):
                        # 同级单元顶对齐，保持标签与主体内部关系不变。
                        x = (
                            col * (cell_w + GAP) + (cell_w - item.width) / 2
                            if columns > 1
                            else (body.width - item.width) / 2
                        )
                        body.add(item, x, y)
                    y += height + GAP
            if group.title_id:
                title = text_box(objects[group.title_id], limit)
                result = Packed(max(body.width, title.width), title.height + GAP + body.height)
                result.add(title, 0, 0)
                result.add(body, (result.width - body.width) / 2, title.height + GAP)
                return result
            return body

        try:
            packed = pack(design.root_group_id, 1280 - 2 * MARGIN)
            if packed.width > 1280 - 2 * MARGIN or packed.height > 720 - 2 * MARGIN:
                fail(design.root_group_id, f"当前结构需要{packed.width:.0f}×{packed.height:.0f}，画布可用1208×648")
            boxes = {
                key: [round(x + MARGIN, 3), round(y + MARGIN, 3), round(w, 3), round(h, 3)]
                for key, (x, y, w, h) in packed.boxes.items()
            }
            rects = {key: (x, y, x + w, y + h) for key, (x, y, w, h) in boxes.items()}
            for a, rect in rects.items():
                for b, other in rects.items():
                    if a >= b or objects[a].label_for == b or objects[b].label_for == a:
                        continue
                    if max(rect[0], other[0]) < min(rect[2], other[2]) and max(rect[1], other[1]) < min(
                        rect[3], other[3]
                    ):
                        fail(a, f"对象{a}与{b}重叠")
            routes, length = {}, 0.0
            ports = connector_ports(rects, [obj.model_dump() for obj in render_objects if obj.kind == "connector"])
            for obj in render_objects:
                if obj.kind != "connector":
                    continue
                excluded = {obj.source_id, obj.target_id}
                excluded.update(
                    key for key, item in objects.items() if item.label_for in excluded and item.placement == "inside"
                )
                try:
                    path = route_connector(
                        rects[obj.source_id],
                        rects[obj.target_id],
                        [rect for key, rect in rects.items() if key not in excluded],
                        source_ports=ports[obj.object_id][0],
                        target_ports=ports[obj.object_id][1],
                        existing_routes=list(routes.values()),
                    )
                except ValueError as error:
                    fail(obj.object_id, str(error))
                routes[obj.object_id] = path
                length += sum(math.dist(a, b) for a, b in pairwise(path))
            result = []
            for obj in render_objects:
                common = obj.teaching_object().model_dump(exclude={"position", "relative_to", "importance", "trend"})
                common["name"] = (obj.text or obj.meaning or obj.asset_id or obj.object_id)[:80]
                common = {k: v for k, v in common.items() if v is not None}
                if obj.kind in {"text", "illustration", "shape"}:
                    x, y, w, h = boxes[obj.object_id]
                    common["box"] = dict(x=x, y=y, width=w, height=h)
                if obj.kind == "text":
                    common.update(
                        font_size=FONT_SIZES[obj.importance],
                        label_for=obj.label_for,
                        protected_terms=protected_words(obj),
                    )
                elif obj.kind == "connector":
                    common["route"] = routes[obj.object_id]
                elif obj.kind == "shape" and obj.shape == "curve":
                    ys = {
                        "rise": [0.9, 0.75, 0.45, 0.1],
                        "fall": [0.1, 0.45, 0.75, 0.9],
                        "flat": [0.5] * 4,
                        "spike": [0.9, 0.85, 0.1, 0.85],
                    }[obj.trend]
                    common["points"] = [dict(x=i / 3, y=y) for i, y in enumerate(ys)]
                allowed = {"object_id", "name", "kind", "cue_id", "depends_on", "hand", "color"}
                allowed.update(
                    {
                        "text": {"text", "font_size", "box", "label_for", "protected_terms"},
                        "illustration": {"asset_id", "box"},
                        "shape": {"shape", "box", "points"},
                        "connector": {"source_id", "target_id", "meaning", "route"},
                        "emphasis": {"target_id", "mark"},
                    }[obj.kind]
                )
                result.append({k: v for k, v in common.items() if k in allowed})
            plan = ComposeScene.model_validate(
                {**brief, "objects": result, "pacing_note": design.pacing_note, "director_protocol": 3}
            )
            layers = {"illustration": 0, "shape": 0, "text": 1, "connector": 2, "emphasis": 3}
            plan.objects.sort(key=lambda obj: layers[obj.kind])
            # 词组完整、分组归属及避障已作硬约束；剩余项按稳定次序比较。
            reversals = sum(
                b[0] < a[0] and abs(a[1] - b[1]) < 20
                for group in design.groups
                for a, b in zip(
                    [boxes[k] for k in group.children if k in boxes],
                    [boxes[k] for k in group.children if k in boxes][1:],
                    strict=False,
                )
            )
            candidates.append(((packed.wraps, reversals, round(length, 3), candidate), plan))
        except SceneCompileError as error:
            rejections.append({"candidate": candidate, **error.detail})
    if not candidates:
        issue = rejections[-1]
        raise SceneCompileError(
            "STRUCTURE_CAPACITY",
            issue["object_id"],
            "groups",
            issue["message"],
            ["缩短标签、减少同幕任务或调用split_scene按原文段落拆幕"],
            rejections,
        )
    ordered_plans = []
    seen = set()
    for score, plan in sorted(candidates, key=lambda item: item[0]):
        geometry_key = plan.model_dump_json()
        if geometry_key in seen:
            continue
        seen.add(geometry_key)
        plan.layout_metadata = {
            "version": STRUCTURE_LAYOUT_VERSION,
            "routing_version": ROUTING_VERSION,
            "teaching_order": teaching_order,
            "candidate_count": MAX_CANDIDATES,
            "selected_candidate": score[-1],
            "rejections": rejections,
            "score": list(score[:-1]),
        }
        ordered_plans.append(plan)
    return ordered_plans
