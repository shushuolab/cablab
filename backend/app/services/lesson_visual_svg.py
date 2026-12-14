"""正式课堂的 SVG 几何候选提取和受控语义标注。"""

import base64
import json
import math
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from uuid import UUID

import cairosvg
import cv2
import numpy as np
import vtracer
from autotrace import Bitmap
from svgpathtools import Path as SvgPath
from svgpathtools import parse_path
from svgpathtools.parser import parse_transform
from svgpathtools.path import transform

from app.core.database import async_session_factory
from app.prompts.lesson_visual_prompts import LESSON_VISUAL_REGIONS_PROMPT
from app.schemas.lesson_visual import SvgSemanticMap
from app.services.ai_call import resolve_and_call_ai_json_schema
from app.services.lesson_visual_image import ink_mask


def svg_document(content: str, width: int, height: int) -> str:
    return f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">{content}</svg>'


def compact_d(path: SvgPath) -> str:
    return re.sub(r"-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?", lambda m: f"{float(m[0]):.1f}".rstrip("0").rstrip("."), path.d())


def render_fill(d: str, width: int, height: int) -> np.ndarray:
    png = cairosvg.svg2png(bytestring=svg_document(f'<path d="{d}" fill="black"/>', width, height).encode())
    return (cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_UNCHANGED)[:, :, 3] > 64).astype(np.uint8)


def convert_svg(source: Path, output: Path, image: np.ndarray) -> dict:
    output.mkdir(parents=True, exist_ok=True)
    outline = output / "outline.svg"
    centerline = output / "centerline.svg"
    vtracer.convert_image_to_svg_py(
        str(source), str(outline), colormode="color", mode="spline", filter_speckle=2, color_precision=4
    )
    binary = np.repeat(np.where(image.min(axis=2) < 210, 0, 255).astype(np.uint8)[:, :, None], 3, axis=2)
    vector = Bitmap(binary).trace(centerline=True, background_color=(255, 255, 255), despeckle_level=1)
    vector.save(str(centerline))
    return {"outline_paths": len(list(ET.parse(outline).getroot())), "centerline_subpaths": len(vector.paths)}


def extract_atoms(image: np.ndarray, output: Path) -> list[dict]:
    """按转换器现有曲线段切开, 不让模型创造坐标。色块保留完整复合路径与孔洞。"""
    height, width = image.shape[:2]
    ink = ink_mask(image)
    radius = cv2.distanceTransform(ink, cv2.DIST_L2, 5)
    atoms = []
    root = ET.parse(output / "centerline.svg").getroot()
    for element in root:
        if not element.tag.endswith("path"):
            continue
        path = parse_path(element.attrib["d"])
        for segment in path:
            length = segment.length()
            if length < 1:
                continue
            values = [segment.point(t) for t in np.linspace(0, 1, max(2, min(180, math.ceil(length / 2))))]
            points = np.array([[p.real, p.imag] for p in values], dtype=np.float64)
            pixels = np.rint(points).astype(np.int32)
            pixels[:, 0] = np.clip(pixels[:, 0], 0, width - 1)
            pixels[:, 1] = np.clip(pixels[:, 1], 0, height - 1)
            pen = min(14.0, max(3.0, float(np.percentile(radius[pixels[:, 1], pixels[:, 0]], 85)) * 2 + 2))
            mask = np.zeros_like(ink)
            cv2.polylines(mask, [pixels], False, 1, math.ceil(pen))
            for endpoint in [pixels[0], pixels[-1]]:
                cv2.circle(mask, tuple(endpoint), math.ceil(pen / 2), 1, -1)
            mask &= ink
            if not np.any(mask):
                continue
            atoms.append(
                {
                    "id": f"s{len(atoms) + 1}",
                    "kind": "stroke",
                    "d": compact_d(SvgPath(segment)),
                    "points": np.round(points, 2).tolist(),
                    "width": round(pen, 2),
                    "length": round(length, 2),
                    "mask": mask,
                    "color": "#202020",
                }
            )
    # 只补入有明显色彩且有面积的轮廓, 黑色线稿使用中心线, 白色纸张不作为候选。
    for element in ET.parse(output / "outline.svg").getroot():
        color = element.attrib.get("fill", "#ffffff")
        if not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
            continue
        rgb = [int(color[i : i + 2], 16) for i in (1, 3, 5)]
        if max(rgb) - min(rgb) < 35:
            continue
        path = transform(parse_path(element.attrib["d"]), parse_transform(element.attrib.get("transform", "")))
        d = compact_d(path)
        mask = render_fill(d, width, height) & ink
        if np.count_nonzero(mask) < 250:
            continue
        atoms.append({"id": f"s{len(atoms) + 1}", "kind": "fill", "d": d, "mask": mask, "color": color})
    return atoms


def make_candidates(atoms: list[dict], image: np.ndarray) -> list[dict]:
    """仅按几何邻近聚合细碎线段, 保留每条源路径 ID, 不预填对象语义。"""
    short = []
    small_ink = np.zeros(image.shape[:2], np.uint8)
    for index, atom in enumerate(atoms):
        if atom["kind"] == "fill":
            continue
        points = np.array(atom["points"])
        extent = np.ptp(points, axis=0)
        if extent[0] <= 28 and extent[1] <= 22 and atom["length"] <= 38:
            short.append(index)
            cv2.polylines(small_ink, [np.rint(points).astype(np.int32)], False, 1, 1)
    labels = cv2.connectedComponents(cv2.dilate(small_ink, np.ones((3, 5), np.uint8)), connectivity=8)[1]
    clusters: dict[str, list[dict]] = {}
    short_set = set(short)
    for index, atom in enumerate(atoms):
        if index in short_set:
            midpoint = atom["points"][len(atom["points"]) // 2]
            x = int(np.clip(round(midpoint[0]), 0, image.shape[1] - 1))
            y = int(np.clip(round(midpoint[1]), 0, image.shape[0] - 1))
            key = f"small-{labels[y, x]}"
        else:
            key = f"single-{index}"
        clusters.setdefault(key, []).append(atom)
    candidates = []
    for members in clusters.values():
        mask = np.maximum.reduce([atom["mask"] for atom in members])
        ys, xs = np.nonzero(mask)
        candidates.append(
            {
                "atoms": members,
                "mask": mask,
                "bounds": [int(xs.min()), int(ys.min()), int(xs.max() + 1), int(ys.max() + 1)],
                "kind": "fill" if members[0]["kind"] == "fill" else "stroke",
            }
        )
    candidates.sort(key=lambda item: (item["bounds"][1] // 28, item["bounds"][0]))
    for index, candidate in enumerate(candidates):
        candidate["id"] = f"c{index + 1}"
    return candidates


def candidate_markup(candidate: dict) -> str:
    paths = []
    for atom in candidate["atoms"]:
        paint = (
            f'fill="{atom["color"]}"'
            if atom["kind"] == "fill"
            else f'fill="none" stroke="{atom["color"]}" stroke-width="{atom["width"]}" stroke-linecap="round"'
        )
        paths.append(f'<path id="{atom["id"]}" d="{atom["d"]}" {paint}/>')
    return f'<g id="{candidate["id"]}">' + "".join(paths) + "</g>"


def export_candidates(candidates: list[dict], image: np.ndarray, output: Path) -> tuple[str, list[dict]]:
    height, width = image.shape[:2]
    markup = svg_document(
        "".join(candidate_markup(candidate) for candidate in sorted(candidates, key=lambda c: c["kind"] != "fill")),
        width,
        height,
    )
    (output / "candidates.svg").write_text(markup, encoding="utf-8")
    cairosvg.svg2png(bytestring=markup.encode(), write_to=str(output / "vector.png"))
    manifest = [
        {"id": c["id"], "bbox": c["bounds"], "kind": c["kind"], "source_ids": [atom["id"] for atom in c["atoms"]]}
        for c in candidates
    ]
    (output / "candidates.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    # 按四个象限放大编号, 每张只画候选的局部支持像素, 留住长路径的跨区属性。
    for page in range(4):
        left, top = (page % 2) * width // 2, (page // 2) * height // 2
        zoom = cv2.resize(image[top : top + height // 2, left : left + width // 2], (width * 2, height * 2))
        occupied = []
        for candidate in candidates:
            ys, xs = np.nonzero(candidate["mask"])
            valid = (xs >= left) & (xs < left + width // 2) & (ys >= top) & (ys < top + height // 2)
            if not np.any(valid):
                continue
            x, y = round(float(np.median(xs[valid]) - left) * 4), round(float(np.median(ys[valid]) - top) * 4)
            for delta in [0, 18, -18, 36, -36, 54, -54]:
                position = (int(np.clip(x, 25, width * 2 - 50)), int(np.clip(y + delta, 22, height * 2 - 10)))
                if all(abs(position[0] - a) > 46 or abs(position[1] - b) > 17 for a, b in occupied):
                    break
            occupied.append(position)
            cv2.line(zoom, (x, y), position, (190, 160, 80), 1)
            cv2.putText(zoom, candidate["id"], position, cv2.FONT_HERSHEY_SIMPLEX, 0.48, (255, 255, 255), 4)
            cv2.putText(zoom, candidate["id"], position, cv2.FONT_HERSHEY_SIMPLEX, 0.48, (180, 60, 15), 1)
        cv2.imwrite(str(output / f"ids-{page}.png"), zoom)
    return markup, manifest


async def identify_regions(
    image: np.ndarray,
    output: Path,
    svg: str,
    manifest: list[dict],
    *,
    user_id: UUID,
    context: str = "",
) -> SvgSemanticMap:
    images = [cv2.imencode(".png", image)[1].tobytes()] + [
        (output / f"ids-{page}.png").read_bytes() for page in range(4)
    ]
    schema = SvgSemanticMap
    async with async_session_factory() as db:
        plan = await resolve_and_call_ai_json_schema(
            db,
            user_id,
            "draw_lesson_animation",
            [
                {
                    "role": "system",
                    "content": LESSON_VISUAL_REGIONS_PROMPT,
                },
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "text",
                            "text": context
                            + "\n图1是原图，图2–5依次是左上、右上、左下、右下候选编号图。以下是真实候选清单与完整候选 SVG 源码。请只选择已有 c 编号。\n清单:\n"
                            + json.dumps(manifest, ensure_ascii=False)
                            + "\nSVG:\n"
                            + svg,
                        },
                        *[
                            {
                                "type": "image_url",
                                "image_url": {"url": "data:image/png;base64," + base64.b64encode(data).decode()},
                            }
                            for data in images
                        ],
                    ],
                },
            ],
            schema,
            temperature=0.1,
            enable_thinking=True,
        )
    validate_region_candidates(plan, {item["id"] for item in manifest})
    return plan


def validate_region_candidates(plan: SvgSemanticMap, known_ids: set[str]) -> None:
    unknown = set(plan.assignments) - known_ids
    if unknown:
        raise ValueError(f"模型引用了不存在的 SVG 候选: {sorted(unknown)}")
