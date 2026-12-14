"""受控视觉标注：将几何碎片归并为少量语义候选，导演无需操作数百笔画。"""

import asyncio
import json
from pathlib import Path
from uuid import UUID

import numpy as np

from app.services.lesson_visual_image import read_image
from app.services.lesson_visual_motion import bounds_for
from app.services.lesson_visual_svg import export_candidates, identify_regions


async def annotate_regions(folder: Path, user_id: UUID, goal: str) -> None:
    raw_path = folder / "raw-candidates.json"
    if not raw_path.exists():
        raw_path.write_bytes((folder / "candidates.json").read_bytes())
        (folder / "raw-masks.npz").write_bytes((folder / "masks.npz").read_bytes())
    raw = json.loads(raw_path.read_text())
    arrays = np.load(folder / "raw-masks.npz")
    try:
        candidates = [{**c, "mask": arrays[c["id"]]} for c in raw]
    finally:
        arrays.close()
    image = read_image(folder / "image.png")
    markup, manifest = await asyncio.to_thread(export_candidates, candidates, image, folder)
    plan = await identify_regions(
        image,
        folder,
        markup,
        manifest,
        user_id=user_id,
        context="这张图用于解释：" + goal + "\n请完整识别人物、节点、标签、连接线等语义区域。"
        "重要内容必须覆盖；不确定的碎片明确说明，不要把未知内容全部归入一个杂项组。"
        "这里仅做区域标注，出场顺序由导演结合原文另行决定。",
    )
    lookup = {c["id"]: c for c in candidates}
    regions, masks = [], {}
    for region_id, group in plan.regions.items():
        selected = [lookup[key] for key, target in plan.assignments.items() if target == region_id]
        if not selected:
            continue
        mask = np.maximum.reduce([c["mask"] for c in selected])
        key = f"c{len(regions) + 1}"
        regions.append(
            {
                "id": key,
                "semantic_name": group.name,
                "uncertainty": group.uncertainty,
                "bounds": bounds_for(mask),
                "kind": "fill" if group.kind == "filled" else "stroke",
                "atoms": [atom for c in selected for atom in c["atoms"]],
            }
        )
        masks[key] = mask
    # 最后写完成标记。中断后仍能从 raw 文件重建，不把半写状态当作有效候选。
    np.savez_compressed(folder / "masks.npz", **masks)
    (folder / "candidates.json").write_text(json.dumps(regions), encoding="utf-8")
    (folder / "semantic-regions.json").write_text(plan.model_dump_json(), encoding="utf-8")
