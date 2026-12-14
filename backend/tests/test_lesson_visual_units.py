"""图解的时间锚点、质量优先节奏规则和出场依赖，使用独立几何夹具。"""

import json
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np
import pytest
from app.schemas.lesson_visual import SetAnimationParams
from app.services.lesson_visual_render import compile_scene, render_frame
from app.services.lesson_visual_timing import (
    cue_time,
    freeze_script,
    pacing_report,
    schedule_animation,
    timed_sections,
    validate_section_coverage,
)
from pydantic import ValidationError


def section():
    return {
        "section_id": "s1",
        "start": 3.0,
        "end": 363.0,
        "duration": 360.0,
        "recommended_scenes": 5,
        "beats": [
            {
                "beat_id": "s1_b1",
                "text": "先看起点。再看分支。",
                "start": 3.0,
                "end": 183.0,
                "sentences": [
                    {"text": "先看起点。", "start": 3.0, "end": 10.0},
                    {"text": "再看分支。", "start": 100.0, "end": 120.0},
                ],
            },
            {
                "beat_id": "s1_b2",
                "text": "最后解释结论。",
                "start": 183.0,
                "end": 363.0,
                "sentences": [{"text": "最后解释结论。", "start": 270.0, "end": 280.0}],
            },
        ],
    }


def test_frozen_original_has_stable_ids_and_matches_tts():
    sections = [SimpleNamespace(text="第一段。\n \n第二段。", beats=[])]
    frozen = freeze_script(sections)
    assert frozen == freeze_script(sections)
    assert [b["beat_id"] for b in frozen["sections"][0]["beats"]] == ["s1_b1", "s1_b2"]
    beats = [
        {"beat_id": b["beat_id"], "text": b["text"], "start": i * 10, "end": (i + 1) * 10}
        for i, b in enumerate(frozen["sections"][0]["beats"])
    ]
    assert timed_sections(frozen, {"beats": beats})[0]["duration"] == 20
    beats[0]["text"] = "另一个版本"
    with pytest.raises(ValueError, match="不匹配"):
        timed_sections(frozen, {"beats": beats})


def test_anchor_uses_real_sentence_time_and_rejects_invented_quote():
    assert cue_time(section(), "s1_b1", "再看分支") == (100.0, "sentence")
    with pytest.raises(ValueError, match="触发引文"):
        cue_time(section(), "s1_b1", "模型另写的脚本")
    current = section()
    current["beats"][0]["sentences"] = []
    assert cue_time(current, "s1_b1", "再看分支") == (3.0, "beat")


def test_six_minute_section_does_not_finish_all_visuals_in_ten_seconds():
    scene = {
        "start": 3.0,
        "start_beat_id": "s1_b1",
        "end_beat_id": "s1_b2",
        "parts": [{"start": 4.0, "end": 6.0}, {"start": 9.0, "end": 11.0}],
    }
    report = pacing_report(section(), [scene])
    assert report["recommended_scenes"] == 5
    assert report["warnings"]
    assert validate_section_coverage(section(), [scene])
    # 有清晰教学理由的静止不被机械拒绝；质量优先，不强制动作占满时长。
    scene["pacing_note"] = "后半节逐句分析同一张证明图，保持最终图便于对照原文中的各个条件。"
    assert not validate_section_coverage(section(), [scene])
    scene.pop("pacing_note")
    scene["parts"].extend([{"start": t, "end": t + 2} for t in (90, 175, 260, 340)])
    assert not validate_section_coverage(section(), [scene])


def test_section_windows_must_cover_original_without_duplicates():
    a = {"start": 3.0, "start_beat_id": "s1_b1", "end_beat_id": "s1_b1", "parts": []}
    assert validate_section_coverage(section(), [a])
    assert validate_section_coverage(section(), [a, a])


@pytest.fixture
def geometry(tmp_path):
    image = np.full((80, 120, 3), 255, np.uint8)
    masks = {}
    candidates = []
    for i in range(3):
        mask = np.zeros((80, 120), np.uint8)
        cv2.rectangle(mask, (5 + i * 38, 20), (28 + i * 38, 50), 1, 2)
        image[mask > 0] = 0
        masks[f"c{i + 1}"] = mask
        candidates.append(
            {
                "id": f"c{i + 1}",
                "kind": "stroke",
                "atoms": [
                    {"kind": "stroke", "points": [[5 + i * 38, 20], [28 + i * 38, 50]], "width": 3, "length": 40},
                ],
            }
        )
    cv2.imwrite(str(tmp_path / "image.png"), image)
    np.savez_compressed(tmp_path / "masks.npz", **masks)
    (tmp_path / "candidates.json").write_text(json.dumps(candidates))
    return tmp_path


def plan():
    return {
        "scene_id": "scene1",
        "image_revision": "rev1",
        "ordering_reason": "依照原文，先起点再分支最后解释结论",
        "groups": [
            {"group_id": f"g{i}", "name": f"对象{i}", "kind": "line_art", "candidate_ids": [f"c{i}"]} for i in (1, 2, 3)
        ],
        "steps": [
            {
                "step_id": "first",
                "group_id": "g1",
                "cue": {"beat_id": "s1_b1", "quote": "先看起点"},
                "effect": "fade",
                "duration_seconds": 2,
            },
            {
                "step_id": "second",
                "group_id": "g2",
                "cue": {"beat_id": "s1_b1", "quote": "再看分支"},
                "effect": "draw",
                "hand": True,
                "duration_seconds": 2,
                "depends_on": ["first"],
            },
            {
                "step_id": "third",
                "group_id": "g3",
                "cue": {"beat_id": "s1_b2", "quote": "最后解释"},
                "effect": "wipe",
                "duration_seconds": 2,
                "depends_on": ["second"],
            },
        ],
    }


def test_compiler_preserves_semantic_order_not_candidate_order(geometry):
    data = plan()
    data["steps"].reverse()
    scene = compile_scene(geometry, SetAnimationParams.model_validate(data), section(), 3, 363)
    assert [p["group_id"] for p in scene["parts"]] == ["g1", "g2", "g3"]
    assert [p["start"] for p in scene["parts"]] == [3, 100, 270]
    assert scene["parts"][1]["has_hand"]


def test_dependency_cycle_and_early_connector_are_rejected(geometry):
    data = plan()
    data["steps"][0]["depends_on"] = ["third"]
    with pytest.raises(ValueError, match="循环"):
        compile_scene(geometry, SetAnimationParams.model_validate(data), section(), 3, 363)
    data = plan()
    data["relations"] = [{"source_group": "g3", "target_group": "g2", "connector_group": "g1", "meaning": "先有源节点"}]
    with pytest.raises(ValueError, match=r"最早于|循环"):
        compile_scene(geometry, SetAnimationParams.model_validate(data), section(), 3, 363)


def test_duplicate_candidate_cannot_leak_into_two_groups():
    data = plan()
    data["groups"][1]["candidate_ids"] = ["c1"]
    with pytest.raises(ValidationError, match="候选归属"):
        SetAnimationParams.model_validate(data)


def test_semantic_assignment_map_has_unique_ownership_and_known_regions():
    from app.schemas.lesson_visual import SvgSemanticMap

    data = {
        "regions": {"origin": {"name": "起点", "kind": "line_art"}, "label": {"name": "标签", "kind": "text"}},
        "assignments": {"c1": "origin", "c2": "origin", "c3": "label"},
    }
    mapping = SvgSemanticMap.model_validate(data)
    assert mapping.assignments == {"c1": "origin", "c2": "origin", "c3": "label"}
    data["assignments"]["c3"] = "missing"
    with pytest.raises(ValidationError, match="不存在的语义区域"):
        SvgSemanticMap.model_validate(data)


@pytest.mark.asyncio
async def test_region_annotation_reduces_geometry_to_semantic_choices(geometry, monkeypatch):
    from uuid import uuid4

    from app.schemas.lesson_visual import SvgSemanticMap
    from app.services import lesson_visual_regions as regions

    monkeypatch.setattr(regions, "export_candidates", lambda *args: ("<svg/>", []))
    owner = uuid4()

    async def annotate(*args, **kwargs):
        assert kwargs["user_id"] == owner
        return SvgSemanticMap.model_validate(
            {
                "regions": {
                    "r1": {"name": "共同起点", "kind": "line_art"},
                    "r2": {"name": "结论标签", "kind": "text"},
                },
                "assignments": {"c1": "r1", "c2": "r1", "c3": "r2"},
            }
        )

    monkeypatch.setattr(regions, "identify_regions", annotate)
    await regions.annotate_regions(geometry, owner, "解释起点与结论")
    semantic = json.loads((geometry / "candidates.json").read_text())
    assert len(semantic) == 2
    assert semantic[0]["semantic_name"] == "共同起点"
    assert len(semantic[0]["atoms"]) == 2
    assert len(json.loads((geometry / "raw-candidates.json").read_text())) == 3
    assert (geometry / "semantic-regions.json").is_file()


def test_dependent_actions_can_finish_after_sentence_with_bounded_adjustment(geometry):
    data = plan()
    data["steps"][1]["cue"] = {"beat_id": "s1_b1", "quote": "先看起点"}
    scene = compile_scene(geometry, SetAnimationParams.model_validate(data), section(), 3, 363)
    assert [p["start"] for p in scene["parts"]] == [3, 5, 270]
    data["steps"][2]["cue"] = {"beat_id": "s1_b1", "quote": "先看起点"}
    data["steps"][2]["duration_seconds"] = 8
    scene = compile_scene(geometry, SetAnimationParams.model_validate(data), section(), 3, 363)
    assert scene["compiler_version"] == 3
    assert scene["parts"][-1]["start"] >= scene["parts"][1]["end"]
    assert scene["parts"][-1]["end"] == pytest.approx(14, abs=0.001)


def schedule_fixture():
    current = {
        "beats": [
            {
                "beat_id": "s1_b1",
                "text": "先看起点。再看分支。",
                "start": 0,
                "end": 20,
                "sentences": [
                    {"text": "先看起点。", "start": 0, "end": 2.015},
                    {"text": "再看分支。", "start": 5, "end": 8},
                ],
            }
        ]
    }
    data = plan()
    for step in data["steps"]:
        step["cue"] = {"beat_id": "s1_b1", "quote": "先看起点"}
        step.pop("duration_seconds", None)
        step["depends_on"] = []
    return current, data


def scheduled(data, current, end=20):
    return schedule_animation(
        SetAnimationParams.model_validate(data), current, 0, end, {s["step_id"]: s["effect"] for s in data["steps"]}
    )


def test_short_real_sentence_is_an_anchor_not_a_drawing_deadline():
    current, data = schedule_fixture()
    result = scheduled(data, current)
    assert result["second"].start == 0
    assert result["second"].end == 2.8
    assert result["second"].end > result["second"].cue_end


def test_scheduler_serializes_hands_and_preserves_natural_durations():
    current, data = schedule_fixture()
    data["steps"][0].update(effect="draw", hand=True)
    result = scheduled(data, current)
    assert result["first"].end <= result["second"].start
    assert result["first"].end == 2.8
    assert result["second"].end - result["second"].start == pytest.approx(2.8)


def test_only_conflicting_chain_is_compressed_and_hand_remains_natural():
    current, data = schedule_fixture()
    data["steps"][0].update(effect="draw", hand=True)
    data["steps"][2].update(effect="fade", duration_seconds=2)
    result = scheduled(data, current, end=2.4)
    assert result["first"].end == pytest.approx(1.2)
    assert result["second"].start == pytest.approx(1.2)
    assert result["second"].end == pytest.approx(2.4)
    assert result["third"].end == 2  # 独立对象保持时长。


@pytest.mark.parametrize("boundary", ["scene", "beat", "sentence"])
def test_infeasible_timing_reports_exact_conflict_without_crossing_boundaries(boundary):
    current, data = schedule_fixture()
    data["steps"][0].update(effect="draw", hand=True)
    end = 1.5 if boundary == "scene" else 20
    if boundary == "beat":
        current["beats"][0]["end"] = 1.5
    if boundary == "sentence":
        current["beats"][0]["sentences"][0]["end"] = 0.1
        # 前置内容到第5秒才讲到，不能提前显示，也不能令当前动作跨句延后超过4秒。
        data["steps"][0].update(effect="fade", hand=False)
        data["steps"][1]["depends_on"] = ["first"]
        data["steps"][0]["cue"]["quote"] = "再看分支"
    with pytest.raises(ValueError, match=r"最早于.*前置步骤") as error:
        scheduled(data, current, end=end)
    message = str(error.value)
    assert "锚点" in message and "秒前完成" in message
    assert "无需手算时长" in message


def test_connector_waits_for_target_without_changing_teaching_dependencies():
    current, data = schedule_fixture()
    data["steps"][2]["cue"]["quote"] = "再看分支"
    data["relations"] = [
        {"source_group": "g1", "target_group": "g3", "connector_group": "g2", "meaning": "由起点进入分支"}
    ]
    result = scheduled(data, current)
    assert result["second"].start >= result["first"].end
    assert result["second"].end >= result["third"].start
    assert result["third"].start == 5


def test_connector_can_complete_exactly_as_dependent_target_appears():
    current, data = schedule_fixture()
    data["steps"][2]["depends_on"] = ["second"]
    data["relations"] = [
        {"source_group": "g1", "target_group": "g3", "connector_group": "g2", "meaning": "沿箭头进入分支"}
    ]
    result = scheduled(data, current)
    assert result["second"].start >= result["first"].end
    assert result["second"].end == result["third"].start


def test_impossible_connector_cycle_has_actionable_feedback():
    current, data = schedule_fixture()
    data["groups"].append({"group_id": "g4", "name": "中间对象", "kind": "text", "candidate_ids": ["c4"]})
    data["steps"].append(
        {
            "step_id": "fourth",
            "group_id": "g4",
            "cue": {"beat_id": "s1_b1", "quote": "先看起点"},
            "effect": "fade",
            "depends_on": ["second"],
        }
    )
    data["steps"][2]["depends_on"] = ["fourth"]
    data["relations"] = [{"source_group": "g1", "target_group": "g3", "connector_group": "g2", "meaning": "进入分支"}]
    with pytest.raises(ValueError, match="相互等待"):
        scheduled(data, current)


def test_unknown_step_and_missing_group_feedback_identifies_bad_ids():
    current, data = schedule_fixture()
    data["steps"][0]["depends_on"] = ["missing"]
    with pytest.raises(ValueError, match=r"missing.*有效步骤"):
        scheduled(data, current)
    data["steps"].pop(0)
    with pytest.raises(ValueError, match=r"缺少步骤的分组=.*g1"):
        scheduled(data, current)


def test_drawn_text_uses_wipe_timing_without_reserving_a_hand(geometry):
    current, data = schedule_fixture()
    for step, group in zip(data["steps"], data["groups"], strict=True):
        step.update(effect="draw", hand=True)
        group["kind"] = "text"
    scene = compile_scene(geometry, SetAnimationParams.model_validate(data), current, 0, 20)
    assert all(p["start"] == 0 and p["end"] == 1.4 for p in scene["parts"])
    assert all(p["action"] == "wipe" and not p["has_hand"] for p in scene["parts"])


def test_auto_scheduled_hands_render_and_preserve_the_complete_picture(geometry):
    current, data = schedule_fixture()
    data["steps"][0].update(effect="draw", hand=True)
    scene = compile_scene(geometry, SetAnimationParams.model_validate(data), current, 0, 20)
    hands = [p for p in scene["parts"] if p["has_hand"]]
    assert len(hands) == 2 and hands[0]["end"] <= hands[1]["start"]
    assert np.all(render_frame(geometry, scene, -1) == 255)
    assert np.any(render_frame(geometry, scene, 0.5) < 255)
    assert np.array_equal(render_frame(geometry, scene, 20), cv2.imread(str(geometry / "image.png")))


def test_bundled_drawing_tools_have_transparency_and_the_marker_tip_matches_its_anchor():
    root = Path(__file__).parents[2]
    server_assets = root / "backend/app/assets"
    app_assets = root / "frontend/src/assets"
    metadata = json.loads((server_assets / "lesson-tools.json").read_text())
    assert (server_assets / "lesson-tools.json").read_bytes() == (app_assets / "lesson-tools.json").read_bytes()
    for name in ("hand", "eraser"):
        tool = metadata[name]
        assert (server_assets / tool["file"]).read_bytes() == (app_assets / tool["file"]).read_bytes()
        image = cv2.imread(str(server_assets / tool["file"]), cv2.IMREAD_UNCHANGED)
        assert image.shape == (tool["height"], tool["width"], 4)
        assert image[0, -1, 3] == 0
        assert image[:, :, 3].max() >= 250
    hand = cv2.imread(str(server_assets / metadata["hand"]["file"]), cv2.IMREAD_UNCHANGED)
    anchor = metadata["hand"]["anchor"]
    x, y = round(anchor["x"]), round(anchor["y"])
    tip = hand[max(0, y - 2) : y + 3, max(0, x - 2) : x + 3]
    assert np.any((tip[:, :, 3] > 100) & (tip[:, :, :3].max(axis=2) < 100))
