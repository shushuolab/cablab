"""可复用的手绘对象编译器；不调用AI，不执行模型提供的代码。"""

import gzip
import hashlib
import io
import json
import math
import shutil
import tempfile
import threading
from functools import lru_cache
from pathlib import Path
from xml.sax.saxutils import quoteattr

import cairosvg
import cv2
import numpy as np
import quickjs
from PIL import Image, ImageDraw, ImageFont
from svgpathtools import parse_path

from app.schemas.lesson_scene import ComposeScene, Connector, Diagram, Emphasis, Illustration, Writing
from app.schemas.lesson_visual import SetAnimationParams
from app.services.lesson_text_layout import measure_text
from app.services.lesson_visual_render import preview_frames
from app.services.lesson_visual_timing import scene_window, schedule_animation

WIDTH, HEIGHT = 1280, 720
PALETTE = {"ink": "#343640", "blue": "#596fa0", "red": "#c25e50", "gold": "#c89b52"}
ASSETS = Path(__file__).parents[1] / "assets"
ENGINE = "hybrid-v1"
COMPILER_VERSION = 6
STRUCTURED_COMPILER_VERSION = 14


class SceneCompileError(ValueError):
    def __init__(
        self,
        code: str,
        object_id: str,
        field: str,
        message: str,
        suggestions: list[str],
        issues: list[dict] | None = None,
    ):
        self.detail = {
            "code": code,
            "object_id": object_id,
            "field": field,
            "message": message,
            "suggestions": suggestions,
        }
        if issues:
            self.detail["issues"] = issues
        super().__init__(json.dumps(self.detail, ensure_ascii=False))


_font_storage = tempfile.TemporaryDirectory(prefix="cablab-handwriting-")
_font_threads = threading.local()
_font_file_lock = threading.Lock()


@lru_cache(maxsize=1)
def font_file() -> Path:
    path = Path(_font_storage.name) / "handwriting.ttf"
    with _font_file_lock:
        if not path.exists():
            with gzip.open(ASSETS / "lesson-handwriting.ttf.gz", "rb") as source, path.open("wb") as output:
                shutil.copyfileobj(source, output)
    return path


def handwriting(size: int) -> ImageFont.FreeTypeFont:
    # 从同一文件创建线程私有face；不为每个字号复制完整TTF字节，也不跨线程共享FreeType状态。
    if not hasattr(_font_threads, "fonts"):
        _font_threads.fonts = {}
    if size not in _font_threads.fonts:
        _font_threads.fonts[size] = ImageFont.truetype(str(font_file()), size=size)
    return _font_threads.fonts[size]


@lru_cache(maxsize=1)
def ink_runtime() -> str:
    return (ASSETS / "lesson-ink.js").read_text()


def ink_paths(data: dict) -> list[dict]:
    # 每次编译独享上下文；不跨线程共享QuickJS对象，也不向JS暴露IO或Python回调。
    context = quickjs.Context()
    context.set_memory_limit(32 * 1024 * 1024)
    context.set_max_stack_size(512 * 1024)
    context.set_time_limit(1)
    context.eval(ink_runtime())
    return json.loads(context.eval(f"JSON.stringify(LessonInk.render({json.dumps(data)}))"))


def lesson_cues(section: dict) -> list[dict]:
    cues = []
    for beat in section["beats"]:
        sentences = beat.get("sentences") or [{"text": beat["text"], "start": beat["start"], "end": beat["end"]}]
        cursor = 0
        for index, sentence in enumerate(sentences, 1):
            quote = sentence["text"][: min(240, len(sentence["text"]))]
            position = beat["text"].find(sentence["text"], cursor)
            if position < 0:
                raise ValueError(f"{beat['beat_id']}句级原文无法对应定稿，不能生成虚假cue时间")
            occurrence, found = 1, beat["text"].find(quote)
            while 0 <= found < position:
                occurrence += 1
                found = beat["text"].find(quote, found + 1)
            cursor = position + len(sentence["text"])
            cues.append(
                {
                    "cue_id": f"{beat['beat_id']}_q{index}",
                    "beat_id": beat["beat_id"],
                    "text": sentence["text"],
                    "start": sentence["start"],
                    "end": sentence["end"],
                    "quote": quote,
                    "occurrence": occurrence,
                }
            )
    return cues


def prepare_material(data: bytes) -> bytes:
    """保留有效透明背景；白底只去除连通到画布边缘的近白区域，不做语义识别。"""
    image = Image.open(io.BytesIO(data)).convert("RGBA")
    pixels = np.array(image)
    # 部分图片含轻微波动的 Alpha，却没有有效透明像素，仍应按白底素材处理。
    if not np.any(pixels[:, :, 3] <= 20):
        rgb = pixels[:, :, :3].astype(int)
        white = ((rgb.min(axis=2) >= 242) & (rgb.max(axis=2) - rgb.min(axis=2) < 14)).astype(np.uint8)
        _, labels = cv2.connectedComponents(white, connectivity=4)
        border = np.unique(np.concatenate((labels[0], labels[-1], labels[:, 0], labels[:, -1])))
        border = border[border != 0]
        pixels[np.isin(labels, border), 3] = 0
    alpha = pixels[:, :, 3]
    ratio = float((alpha > 20).mean())
    if not 0.015 < ratio < 0.94:
        raise SceneCompileError(
            "ASSET_BACKGROUND", "", "subject", "素材前景/背景无法可靠分离", ["使用独立主体、留白边缘和纯白背景重新生成"]
        )
    edge = np.concatenate((alpha[0], alpha[-1], alpha[:, 0], alpha[:, -1]))
    if float((edge > 20).mean()) > 0.08:
        raise SceneCompileError(
            "ASSET_CROPPED",
            "",
            "subject",
            "素材主体触及较多画布边缘，可能被截断",
            ["描述完整人物或道具，并在四周保留空白"],
        )
    image = Image.fromarray(pixels)
    bounds = image.getbbox()
    if bounds is None:
        raise ValueError("素材不包含可见内容")
    image = image.crop(bounds)
    output = io.BytesIO()
    image.save(output, "PNG")
    return output.getvalue()


def _box(obj) -> tuple[float, float, float, float]:
    b = obj.box
    return b.x, b.y, b.x + b.width, b.y + b.height


def _polyline(points: list, width: float, draw: bool = True) -> dict:
    return {"points": points, "width": width, "draw": draw, "start": 0, "end": 1}


def _normalize_motion(motions: list[dict]) -> list[dict]:
    lengths = [
        max(1, sum(math.dist(a, b) for a, b in zip(m["points"], m["points"][1:], strict=False))) for m in motions
    ]
    total = sum(lengths)
    cursor = 0.0
    for motion, length in zip(motions, lengths, strict=True):
        motion["start"], motion["end"] = cursor / total, (cursor + length) / total
        cursor += length
    return motions


def _writing(obj: Writing) -> tuple[Image.Image, list[dict], list[float]]:
    b, font = obj.box, handwriting(obj.font_size)
    missing = bytes(font.getmask("\U0010ffff"))
    for char in set(obj.text) - {"\n", " ", "\t"}:
        if bytes(font.getmask(char)) == missing:
            raise SceneCompileError(
                "MISSING_GLYPH",
                obj.object_id,
                "text",
                f"手写字体缺少字符：{char}",
                ["用准确可读的常用文字表达；不得默默丢字"],
            )
    try:
        layout = measure_text(obj.text, font, b.width, obj.protected_terms)
    except ValueError as error:
        raise SceneCompileError(
            "TEXT_OVERFLOW", obj.object_id, "box.width", str(error), ["扩大区域或缩短标签"]
        ) from error
    lines, line_height, required_height = layout.lines, layout.line_height, layout.height
    if required_height > b.height:
        raise SceneCompileError(
            "TEXT_OVERFLOW",
            obj.object_id,
            "box",
            f"文字需要高度{required_height}像素，当前只有{b.height:g}像素（{len(lines)}行）",
            [f"将box.height增至至少{required_height}", "扩大box.width以减少换行", "缩短标签；字号不得低于26"],
        )
    layer = Image.new("RGBA", (WIDTH, HEIGHT))
    draw, motions = ImageDraw.Draw(layer), []
    measured = [b.x, b.y, b.x, b.y + required_height]
    for i, text in enumerate(lines):
        y = b.y + i * line_height
        draw.text((b.x, y), text, font=font, fill=PALETTE[obj.color], anchor="lt")
        length = max(1, font.getlength(text))
        measured[2] = max(measured[2], b.x + length)
        motions.append(
            _polyline([[b.x - 3, y + obj.font_size / 2], [b.x + length + 3, y + obj.font_size / 2]], line_height * 1.25)
        )
    return layer, _normalize_motion(motions), measured


def _paths_layer(paths: list[dict]) -> tuple[Image.Image, list[dict]]:
    markup, motions = [], []
    for part in paths:
        markup.append(
            f"<path d={quoteattr(part['d'])} fill={quoteattr(part.get('fill') or 'none')} "
            f'stroke={quoteattr(part["stroke"])} stroke-width="{part["strokeWidth"]}" '
            'stroke-linecap="round" stroke-linejoin="round"/>'
        )
        if part.get("trajectory"):
            motions.append(_polyline(part["trajectory"], 12))
        elif part["stroke"] != "none":
            path = parse_path(part["d"])
            for subpath in path.continuous_subpaths():
                length = subpath.length()
                count = max(2, min(400, math.ceil(length / 3)))
                points = [subpath.point(i / (count - 1)) for i in range(count)]
                motions.append(_polyline([[p.real, p.imag] for p in points], max(8, part["strokeWidth"] * 3)))
    svg = f'<svg xmlns="http://www.w3.org/2000/svg" width="{WIDTH}" height="{HEIGHT}">{"".join(markup)}</svg>'
    png = cairosvg.svg2png(bytestring=svg.encode())
    return Image.open(io.BytesIO(png)).convert("RGBA"), _normalize_motion(motions)


def _swaths(bounds: list[float]) -> list[dict]:
    left, top, right, bottom = bounds
    height = max(1, (bottom - top) / 9)
    return _normalize_motion(
        [
            _polyline(
                [
                    [right + 8 if i % 2 else left - 8, top + (i + 0.5) * height],
                    [left - 8 if i % 2 else right + 8, top + (i + 0.5) * height],
                ],
                height * 1.35,
            )
            for i in range(9)
        ]
    )


def _edge(bounds: list[float], toward: tuple[float, float]) -> tuple[float, float]:
    x, y, right, bottom = bounds
    cx, cy = (x + right) / 2, (y + bottom) / 2
    dx, dy = toward[0] - cx, toward[1] - cy
    scale = 1 / max(abs(dx) / max(1, (right - x) / 2), abs(dy) / max(1, (bottom - y) / 2), 1e-6)
    return cx + dx * scale, cy + dy * scale


def compile_objects(folder: Path, plan: ComposeScene, section: dict, materials: dict[str, Path]) -> dict:
    folder.mkdir(parents=True, exist_ok=True)
    start, end = scene_window(section, plan.start_beat_id, plan.end_beat_id)
    cue_map = {cue["cue_id"]: cue for cue in lesson_cues(section)}
    layers, geometry, bounds = {}, {}, {}
    writing, issues = {}, []
    for obj in plan.objects:
        if isinstance(obj, Writing):
            try:
                writing[obj.object_id] = _writing(obj)
            except SceneCompileError as error:
                issues.append(error.detail)
    if issues:
        if len(issues) == 1:
            issue = issues[0]
            raise SceneCompileError(**issue)
        raise SceneCompileError(
            "OBJECT_ERRORS", "", "objects", "多处文字排版需修正", ["按issues中的object_id一次修正这些对象"], issues
        )
    # 先处理实体和文字，再按引用生成连接线/圈画；与提交数组顺序无关。
    for obj in plan.objects:
        if isinstance(obj, Writing):
            layer, motions, measured = writing[obj.object_id]
        elif isinstance(obj, Illustration):
            if obj.asset_id not in materials:
                raise SceneCompileError(
                    "UNKNOWN_ASSET", obj.object_id, "asset_id", "素材不存在或生成未成功", list(materials)
                )
            image = Image.open(materials[obj.asset_id]).convert("RGBA")
            b = obj.box
            scale = min(b.width / image.width, b.height / image.height)
            image = image.resize(
                (max(1, round(image.width * scale)), max(1, round(image.height * scale))), Image.Resampling.LANCZOS
            )
            left, top = round(b.x + (b.width - image.width) / 2), round(b.y + (b.height - image.height) / 2)
            layer = Image.new("RGBA", (WIDTH, HEIGHT))
            layer.alpha_composite(image, (left, top))
            measured = [left, top, left + image.width, top + image.height]
            motions = _swaths(measured)
        elif isinstance(obj, Diagram):
            paths = ink_paths(
                {
                    "type": obj.shape,
                    "box": obj.box.model_dump(),
                    "color": PALETTE[obj.color],
                    "seed": int(hashlib.sha256(obj.object_id.encode()).hexdigest()[:7], 16),
                    "filled": obj.filled,
                    "points": [[obj.box.x + p.x * obj.box.width, obj.box.y + p.y * obj.box.height] for p in obj.points],
                }
            )
            layer, motions = _paths_layer(paths)
            measured = list(_box(obj))
        else:
            continue
        layers[obj.object_id], geometry[obj.object_id], bounds[obj.object_id] = layer, motions, measured
    diagnostics = []
    ink_masks = {key: np.array(layer)[:, :, 3] > 32 for key, layer in layers.items()}
    for obj in plan.objects:
        if not isinstance(obj, Writing):
            continue
        text_ink = ink_masks[obj.object_id].astype(np.uint8)
        nearby_text = cv2.dilate(text_ink, np.ones((3, 3), np.uint8)).astype(bool)
        a = bounds[obj.object_id]
        for other in plan.objects:
            if other.object_id in {obj.object_id, obj.label_for} or other.object_id not in bounds:
                continue
            b = bounds[other.object_id]
            intersection = max(0, min(a[2], b[2]) - max(a[0], b[0])) * max(0, min(a[3], b[3]) - max(a[1], b[1]))
            if intersection <= 0:
                continue
            # 曲线/空心节点的外接矩形包含大量空白，只有真实墨迹相撞才算遮挡。
            if int((nearby_text & ink_masks[other.object_id]).sum()) > max(12, int(text_ink.sum() * 0.04)):
                diagnostics.append(
                    {
                        "code": "TEXT_OVERLAP",
                        "object_id": obj.object_id,
                        "other_id": other.object_id,
                        "message": "文字区域与其他对象有明显交叠，请移动或缩短标签；不要缩成小字",
                    }
                )
    for obj in plan.objects:
        if isinstance(obj, Connector):
            a, b = bounds[obj.source_id], bounds[obj.target_id]
            ac, bc = ((a[0] + a[2]) / 2, (a[1] + a[3]) / 2), ((b[0] + b[2]) / 2, (b[1] + b[3]) / 2)
            p, q = _edge(a, bc), _edge(b, ac)
            if math.dist(p, q) < 25:
                raise SceneCompileError(
                    "CONNECTOR_SPACE", obj.object_id, "source_id", "连接端点过近或对象重叠", ["拉开起点和终点对象"]
                )
            points = obj.route or [p, ((p[0] + q[0]) / 2, (p[1] + q[1]) / 2 - min(20, abs(q[0] - p[0]) * 0.05)), q]
            paths = ink_paths(
                {
                    "type": "connector",
                    "points": points,
                    "box": {},
                    "color": PALETTE[obj.color],
                    "seed": 73,
                    "orthogonal": plan.director_protocol == 3,
                }
            )
        elif isinstance(obj, Emphasis):
            a = bounds[obj.target_id]
            box = {"x": a[0] - 10, "y": a[1] - 10, "width": a[2] - a[0] + 20, "height": a[3] - a[1] + 20}
            if obj.mark == "underline":
                box.update(y=a[3] + 4, height=8)
            if (
                box["x"] < 4
                or box["y"] < 4
                or box["x"] + box["width"] > WIDTH - 4
                or box["y"] + box["height"] > HEIGHT - 4
            ):
                raise SceneCompileError(
                    "EMPHASIS_CLIPPED", obj.object_id, "target_id", "强调标记超出画布", ["将被强调对象移入安全边距"]
                )
            paths = ink_paths({"type": obj.mark, "box": box, "color": PALETTE[obj.color], "seed": 79})
        else:
            continue
        layer, motions = _paths_layer(paths)
        layers[obj.object_id], geometry[obj.object_id] = layer, motions
        bounds[obj.object_id] = list(layer.getbbox() or [0, 0, WIDTH, HEIGHT])
    if plan.director_protocol == 3:
        for obj in plan.objects:
            if not isinstance(obj, Connector):
                continue
            ink = np.array(layers[obj.object_id])[:, :, 3] > 32
            for other in plan.objects:
                if isinstance(other, (Connector, Emphasis)):
                    continue
                if int((ink & (np.array(layers[other.object_id])[:, :, 3] > 32)).sum()) > 8:
                    diagnostics.append(
                        {
                            "code": "CONNECTOR_OBSTRUCTION",
                            "object_id": obj.object_id,
                            "other_id": other.object_id,
                            "message": "连线碰到节点文字或非目标图文",
                        }
                    )
    groups, steps, relations = [], [], []
    for i, obj in enumerate(plan.objects):
        cue = cue_map.get(obj.cue_id)
        if not cue or not start <= cue["start"] < end:
            valid = [c["cue_id"] for c in cue_map.values() if start <= c["start"] < end]
            raise SceneCompileError("INVALID_CUE", obj.object_id, "cue_id", "锚点不存在或不在本幕", valid)
        dependencies = list(obj.depends_on)
        if isinstance(obj, Writing) and obj.label_for and obj.label_for not in dependencies:
            dependencies.append(obj.label_for)
        if isinstance(obj, Emphasis) and obj.target_id not in dependencies:
            dependencies.append(obj.target_id)
        groups.append({"group_id": obj.object_id, "name": obj.name, "candidate_ids": [f"c{i + 1}"], "kind": "line_art"})
        steps.append(
            {
                "step_id": obj.object_id,
                "group_id": obj.object_id,
                "cue": {k: cue[k] for k in ("beat_id", "quote", "occurrence")},
                "depends_on": dependencies,
                "effect": "draw",
                "hand": obj.hand,
                "duration_seconds": min(4.5, max(1.2, len(obj.text) * 0.11)) if isinstance(obj, Writing) else 2.4,
            }
        )
        if isinstance(obj, Connector):
            relations.append(
                {
                    "source_group": obj.source_id,
                    "target_group": obj.target_id,
                    "connector_group": obj.object_id,
                    "meaning": obj.meaning,
                }
            )
    schedule_plan = SetAnimationParams.model_validate(
        {
            "scene_id": plan.scene_id,
            "image_revision": ENGINE,
            "groups": groups,
            "steps": steps,
            "relations": relations,
            "ordering_reason": plan.visual_goal,
        }
    )
    ranks = (
        {key: index for index, key in enumerate(plan.layout_metadata.get("teaching_order", []))}
        if plan.director_protocol == 3
        else None
    )
    effects = {obj.object_id: "draw" for obj in plan.objects}
    suppressed_hands: set[str] = set()
    try:
        timings = schedule_animation(schedule_plan, section, start, end, effects, ranks)
    except ValueError:
        optional = {
            obj.object_id
            for obj in plan.objects
            if obj.hand and (isinstance(obj, Connector) or (isinstance(obj, Writing) and obj.font_size < 44))
        }
        if plan.director_protocol != 3 or not optional:
            raise
        # 先消除视觉上的单手排队压力，不删除教学前置、不提前触发，也不缩短自然动作下限。
        parallel = schedule_plan.model_copy(
            update={
                "steps": [
                    step.model_copy(update={"hand": False}) if step.step_id in optional else step
                    for step in schedule_plan.steps
                ]
            }
        )
        timings = schedule_animation(parallel, section, start, end, effects, ranks)
        suppressed_hands = optional
    parts = []
    final = Image.new("RGBA", (WIDTH, HEIGHT), "white")
    # 固定图层顺序；客户端同样按parts顺序合成，出场时间只决定可见性。
    for obj in plan.objects:
        layer, motion = layers[obj.object_id], geometry[obj.object_id]
        timing = timings[obj.object_id]
        image_file, mask_file = f"object-{obj.object_id}.png", f"mask-{obj.object_id}.png"
        layer.save(folder / image_file)
        alpha = np.array(layer)[:, :, 3]
        if not np.any(alpha):
            raise SceneCompileError("EMPTY_OBJECT", obj.object_id, "box", "对象没有可见像素", ["检查文字、图形或素材"])
        mask = Image.new("RGBA", (WIDTH, HEIGHT), "white")
        mask.putalpha(Image.fromarray(np.where(alpha > 0, 255, 0).astype(np.uint8)))
        mask.save(folder / mask_file)
        final.alpha_composite(layer)
        parts.append(
            {
                "name": obj.name,
                "group_id": obj.object_id,
                "action": "sketch",
                "bounds": bounds[obj.object_id],
                "focus_bounds": bounds[obj.object_id],
                "mask": mask_file,
                "image": image_file,
                "motion": motion,
                "start": round(timing.start, 3),
                "end": round(timing.end, 3),
                "direction": "left_to_right",
                "has_hand": obj.hand and obj.object_id not in suppressed_hands,
                "fallback_pixels": 0,
                "fallback_ratio": 0,
                "alignment": timing.alignment,
            }
        )
    final.convert("RGB").save(folder / "image.png")
    return {
        "engine": ENGINE,
        "compiler_version": STRUCTURED_COMPILER_VERSION if plan.director_protocol == 3 else COMPILER_VERSION,
        "width": WIDTH,
        "height": HEIGHT,
        "start": start,
        "end": end,
        "parts": parts,
        "diagnostics": diagnostics,
        "suppressed_hands": sorted(suppressed_hands),
        "pacing_note": plan.pacing_note,
    }


def preview_objects(folder: Path, scene: dict) -> bytes:
    return preview_frames(folder, scene)
