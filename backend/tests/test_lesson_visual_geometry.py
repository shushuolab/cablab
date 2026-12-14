"""正式课堂的 SVG 候选与笔尖轨迹回归；不依赖演示素材。"""

from itertools import pairwise

import numpy as np
import pytest
from app.schemas.lesson_visual import SvgSemanticMap
from app.services.lesson_visual_motion import make_motion
from app.services.lesson_visual_svg import compact_d, extract_atoms, make_candidates, validate_region_candidates
from svgpathtools import parse_path


def test_multiple_moveto_commands_are_split_into_real_segments(tmp_path):
    image = np.full((40, 80, 3), 255, np.uint8)
    image[10, 5:31] = 0
    image[30, 45:71] = 0
    (tmp_path / "centerline.svg").write_text('<svg><path d="M5 10 L30 10 M45 30 L70 30"/></svg>')
    (tmp_path / "outline.svg").write_text("<svg/>")
    atoms = extract_atoms(image, tmp_path)
    assert len(atoms) == 2
    assert len({atom["id"] for atom in atoms}) == 2
    assert np.count_nonzero(atoms[0]["mask"] & atoms[1]["mask"]) == 0
    candidates = make_candidates(atoms, image)
    assert {candidate["id"] for candidate in candidates} == {"c1", "c2"}


def test_compacted_svg_is_parseable_and_preserves_geometry():
    original = parse_path("M 1.234 2.345 C 5.678 9.876 20.012 15.678 30.987 31.123")
    result = parse_path(compact_d(original))
    assert max(abs(original.point(t) - result.point(t)) for t in np.linspace(0, 1, 20)) < 0.1


def test_disconnected_strokes_insert_a_pen_lift_without_an_ink_width():
    part = {
        "paths": [
            {"points": [[10, 10], [20, 10]], "width": 3, "length": 10},
            {"points": [[70, 70], [90, 70]], "width": 3, "length": 20},
        ]
    }
    motion = make_motion(part, [0, 0, 100, 100])
    lifts = [item for item in motion if not item["draw"]]
    assert len(lifts) == 1
    assert lifts[0]["width"] == 0
    assert motion[0]["start"] == 0
    assert motion[-1]["end"] == 1
    assert all(a["end"] == b["start"] for a, b in pairwise(motion))


def test_region_assignments_must_select_real_candidates():
    plan = SvgSemanticMap(
        regions={"r1": {"name": "人物", "kind": "line_art"}, "r2": {"name": "标签", "kind": "text"}},
        assignments={"c1": "r1", "c999": "r2"},
    )
    with pytest.raises(ValueError, match="c999"):
        validate_region_candidates(plan, {"c1", "c2"})


@pytest.mark.asyncio
async def test_region_model_observes_actual_images_and_returns_assignment_map(tmp_path, monkeypatch):
    from contextlib import asynccontextmanager
    from uuid import uuid4

    import cv2
    from app.services import lesson_visual_svg as svg

    image = np.full((20, 40, 3), 255, np.uint8)
    for page in range(4):
        cv2.imwrite(str(tmp_path / f"ids-{page}.png"), image)
    owner = uuid4()

    @asynccontextmanager
    async def session():
        yield None

    async def call(_db, user_id, function, messages, schema, **_kwargs):
        assert user_id == owner
        assert function == "draw_lesson_animation"
        assert schema is SvgSemanticMap
        assert "assignments" in messages[0]["content"]
        assert len([item for item in messages[1]["content"] if item["type"] == "image_url"]) == 5
        assert "解释当前节点" in messages[1]["content"][0]["text"]
        return SvgSemanticMap(
            regions={"r1": {"name": "节点", "kind": "line_art"}, "r2": {"name": "标签", "kind": "text"}},
            assignments={"c1": "r1", "c2": "r2"},
        )

    monkeypatch.setattr(svg, "async_session_factory", session)
    monkeypatch.setattr(svg, "resolve_and_call_ai_json_schema", call)
    result = await svg.identify_regions(
        image, tmp_path, "<svg/>", [{"id": "c1"}, {"id": "c2"}], user_id=owner, context="解释当前节点"
    )
    assert result.assignments == {"c1": "r1", "c2": "r2"}
