"""对象协议、实际笔触编译和局部重试；不用数据库或真实AI。"""

import io
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import cv2
import numpy as np
import pytest
from app.schemas.lesson_scene import ComposeScene, PatchScene
from app.schemas.lesson_visual import ReadLessonParams
from app.services.lesson_scene_director import VisualDirector
from app.services.lesson_scene_render import (
    SceneCompileError,
    compile_objects,
    ink_paths,
    lesson_cues,
    prepare_material,
)
from app.services.lesson_visual_render import render_frame
from PIL import Image, ImageDraw
from pydantic import ValidationError


@pytest.fixture
def section():
    return {
        "section_id": "s1",
        "start": 0,
        "end": 30,
        "duration": 30,
        "recommended_scenes": 1,
        "beats": [
            {
                "beat_id": "s1_b1",
                "text": "接口突然变慢。CPU只有30%。再看线程。",
                "start": 0,
                "end": 30,
                "sentences": [
                    {"text": "接口突然变慢。", "start": 0, "end": 8},
                    {"text": "CPU只有30%。", "start": 8, "end": 18},
                    {"text": "再看线程。", "start": 18, "end": 30},
                ],
            }
        ],
    }


@pytest.fixture
def plan():
    return {
        "scene_id": "scene1",
        "section_id": "s1",
        "start_beat_id": "s1_b1",
        "end_beat_id": "s1_b1",
        "visual_goal": "对照响应时间和CPU，理解需要继续观察线程",
        "objects": [
            {
                "kind": "text",
                "object_id": "label",
                "name": "响应时间",
                "cue_id": "s1_b1_q1",
                "text": "接口慢了",
                "box": {"x": 60, "y": 50, "width": 300, "height": 80},
            },
            {
                "kind": "text",
                "object_id": "cpu",
                "name": "CPU数值",
                "cue_id": "s1_b1_q2",
                "text": "CPU 30%",
                "box": {"x": 750, "y": 50, "width": 300, "height": 80},
            },
            {
                "kind": "emphasis",
                "object_id": "mark",
                "name": "强调CPU",
                "cue_id": "s1_b1_q3",
                "target_id": "cpu",
                "mark": "circle",
                "color": "gold",
            },
        ],
    }


def test_cues_have_real_sentence_times_and_repeated_quote_occurrences(section):
    cues = lesson_cues(section)
    assert [c["start"] for c in cues] == [0, 8, 18]
    section["beats"][0]["text"] = "再看线程。再看线程。"
    section["beats"][0]["sentences"] = [
        {"text": "再看线程。", "start": 0, "end": 8},
        {"text": "再看线程。", "start": 8, "end": 30},
    ]
    assert [c["occurrence"] for c in lesson_cues(section)] == [1, 2]


def test_protocol_rejects_unknown_ids_extra_code_and_bad_geometry(plan):
    plan["objects"][2]["target_id"] = "missing"
    with pytest.raises(ValidationError, match="可引用"):
        ComposeScene.model_validate(plan)
    plan["objects"].pop()
    plan["objects"][0]["svg"] = "<script/>"
    with pytest.raises(ValidationError, match="Extra inputs"):
        ComposeScene.model_validate(plan)
    plan["objects"][0].pop("svg")
    plan["objects"][0]["box"]["width"] = 1250
    with pytest.raises(ValidationError):
        ComposeScene.model_validate(plan)


def test_tool_schema_explains_references_defaults_and_timing():
    schema = ComposeScene.model_json_schema()
    element = schema["$defs"]["Writing"]["properties"]
    assert "不要填写秒数" in element["cue_id"]["description"]
    assert "单手排队" in element["depends_on"]["description"]
    assert schema["additionalProperties"] is False


@pytest.mark.parametrize("kind", ["rect", "ellipse", "line", "curve", "circle", "underline", "connector"])
def test_bundled_real_ink_engines_are_deterministic_without_node(kind):
    data = {
        "type": kind,
        "box": {"x": 100, "y": 100, "width": 160, "height": 90},
        "color": "#596fa0",
        "seed": 41,
        "points": [[100, 100], [150, 120], [250, 190]],
    }
    a, b = ink_paths(data), ink_paths(data)
    assert a == b and a and all(p["d"] for p in a)
    if kind in {"circle", "underline"}:
        assert a[0]["trajectory"] and a[0]["fill"] == "#596fa0"


def test_compiled_layers_do_not_reveal_future_ink_and_final_matches_preview(tmp_path, section, plan):
    compiled = compile_objects(tmp_path, ComposeScene.model_validate(plan), section, {})
    assert not compiled["diagnostics"]
    assert len(compiled["parts"]) == 3
    assert all((tmp_path / p["image"]).is_file() for p in compiled["parts"])
    before = render_frame(tmp_path, compiled, 7)
    assert np.all(before[30:160, 720:1120] == 255)  # CPU和圈画尚未出现。
    after = render_frame(tmp_path, compiled, 30)
    expected = cv2.imread(str(tmp_path / "image.png"))
    assert np.max(np.abs(after.astype(int) - expected.astype(int))) <= 2
    assert np.array_equal(render_frame(tmp_path, compiled, 10), render_frame(tmp_path, compiled, 10))


def test_parallel_compiles_keep_font_and_ink_pixels_identical(tmp_path, section, plan):
    from concurrent.futures import ThreadPoolExecutor

    def compile_one(index):
        folder = tmp_path / str(index)
        compile_objects(folder, ComposeScene.model_validate(plan), section, {})
        return (folder / "image.png").read_bytes()

    with ThreadPoolExecutor(max_workers=2) as pool:
        a, b = pool.map(compile_one, [1, 2])
    assert a == b


def test_text_overflow_and_invalid_cue_have_object_specific_feedback(tmp_path, section, plan):
    plan["objects"][0]["box"]["height"] = 16
    with pytest.raises(SceneCompileError) as caught:
        compile_objects(tmp_path, ComposeScene.model_validate(plan), section, {})
    assert caught.value.detail["code"] == "TEXT_OVERFLOW"
    assert caught.value.detail["object_id"] == "label"
    plan["objects"][0]["box"]["height"] = 80
    plan["objects"][0]["cue_id"] = "invented"
    with pytest.raises(SceneCompileError, match="INVALID_CUE"):
        compile_objects(tmp_path, ComposeScene.model_validate(plan), section, {})


def test_overlap_is_reported_but_explicit_owned_label_is_supported(tmp_path, section, plan):
    plan["objects"][1]["box"] = dict(plan["objects"][0]["box"])
    compiled = compile_objects(tmp_path, ComposeScene.model_validate(plan), section, {})
    assert any(d["code"] == "TEXT_OVERLAP" for d in compiled["diagnostics"])


def test_thin_lines_and_sparse_curve_boxes_do_not_cause_false_layout_errors(tmp_path, section, plan):
    plan["objects"] = [
        plan["objects"][0],
        {
            "kind": "shape",
            "shape": "line",
            "object_id": "line",
            "name": "细线",
            "cue_id": "s1_b1_q2",
            "box": {"x": 60, "y": 200, "width": 800, "height": 1},
        },
        {
            "kind": "shape",
            "shape": "curve",
            "object_id": "curve",
            "name": "稀疏曲线",
            "cue_id": "s1_b1_q2",
            "box": {"x": 40, "y": 40, "width": 500, "height": 110},
            "points": [{"x": 0, "y": 1}, {"x": 0.5, "y": 1}, {"x": 1, "y": 0}],
        },
    ]
    compiled = compile_objects(tmp_path, ComposeScene.model_validate(plan), section, {})
    assert not compiled["diagnostics"]


@pytest.mark.asyncio
async def test_simultaneous_duplicate_material_requests_pay_once(director, monkeypatch):
    from contextlib import asynccontextmanager

    from app.schemas.lesson_scene import GenerateAssets
    from app.services import lesson_scene_director as module

    @asynccontextmanager
    async def session():
        yield None

    image = Image.new("RGB", (100, 100), "white")
    ImageDraw.Draw(image).ellipse((20, 20, 80, 80), fill="black")
    data = io.BytesIO()
    image.save(data, "PNG")
    generate = AsyncMock(return_value={"url": "fixture"})
    storage = SimpleNamespace(upload=AsyncMock())
    monkeypatch.setattr(module, "async_session_factory", session)
    monkeypatch.setattr(module, "resolve_and_call_ai_image", generate)
    monkeypatch.setattr(module, "download_generated_image", AsyncMock(return_value=(data.getvalue(), 100, 100)))
    monkeypatch.setattr(module, "get_storage_backend", lambda: storage)
    params = GenerateAssets(
        assets=[{"asset_id": key, "subject": "一个完整的排队人物教学素材，侧面观看"} for key in ["one", "two"]]
    )
    observation = await director.generate(params)
    assert generate.await_count == 1 and director.draft["image_calls"] == 1
    assert len(observation.images) == 1
    assert {a["image_index"] for a in json.loads(observation)["assets"]} == {1}


def test_material_removes_only_border_connected_white_background():
    image = Image.new("RGB", (100, 100), "white")
    draw = ImageDraw.Draw(image)
    draw.rectangle((25, 20, 75, 80), fill="black")
    draw.rectangle((35, 30, 65, 70), fill="white")
    data = io.BytesIO()
    image.save(data, "PNG")
    material = Image.open(io.BytesIO(prepare_material(data.getvalue())))
    assert material.mode == "RGBA" and material.size == (51, 61)
    assert material.getpixel((20, 20)) == (255, 255, 255, 255)  # 封闭的内部白色保留。


@pytest.mark.parametrize("background_alpha", [125, 241, 254])
def test_material_removes_white_background_with_ineffective_alpha(background_alpha):
    image = Image.new("RGBA", (100, 100), (255, 255, 255, background_alpha))
    draw = ImageDraw.Draw(image)
    draw.ellipse((25, 20, 75, 80), fill=(0, 0, 0, 200))
    draw.rectangle((40, 35, 60, 65), fill=(255, 255, 255, 243))
    data = io.BytesIO()
    image.save(data, "PNG")
    material = Image.open(io.BytesIO(prepare_material(data.getvalue())))
    assert material.size == (51, 61)
    assert material.getpixel((0, 0))[3] == 0
    assert material.getpixel((25, 5)) == (0, 0, 0, 200)
    assert material.getpixel((25, 30)) == (255, 255, 255, 243)


def test_material_preserves_existing_transparency_and_translucent_white_details():
    image = Image.new("RGBA", (100, 100), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rectangle((25, 20, 75, 80), fill=(255, 255, 255, 128))
    draw.rectangle((35, 30, 65, 70), fill=(0, 0, 0, 200))
    data = io.BytesIO()
    image.save(data, "PNG")
    material = Image.open(io.BytesIO(prepare_material(data.getvalue())))
    assert material.size == (51, 61)
    assert material.getpixel((0, 0)) == (255, 255, 255, 128)
    assert material.getpixel((25, 30)) == (0, 0, 0, 200)


def test_text_uses_actual_glyph_height_and_reports_all_bad_objects(tmp_path, section, plan):
    plan["objects"][0]["box"]["height"] = 40
    assert not compile_objects(tmp_path, ComposeScene.model_validate(plan), section, {})["diagnostics"]
    for obj in plan["objects"][:2]:
        obj["box"]["height"] = 16
    with pytest.raises(SceneCompileError) as caught:
        compile_objects(tmp_path, ComposeScene.model_validate(plan), section, {})
    assert {issue["object_id"] for issue in caught.value.detail["issues"]} == {"label", "cpu"}
    assert all("至少" in issue["suggestions"][0] for issue in caught.value.detail["issues"])


def test_material_rejects_empty_or_unseparable_background():
    data = io.BytesIO()
    Image.new("RGB", (100, 100), "white").save(data, "PNG")
    with pytest.raises(SceneCompileError, match="ASSET_BACKGROUND"):
        prepare_material(data.getvalue())


@pytest.fixture
def director(tmp_path, section, monkeypatch):
    source = {
        "revision": "revision1",
        "sections": [
            {
                "section_id": "s1",
                "text": section["beats"][0]["text"],
                "beats": [{"beat_id": "s1_b1", "text": section["beats"][0]["text"]}],
            }
        ],
    }
    value = VisualDirector(
        SimpleNamespace(
            id=uuid4(),
            user_id=uuid4(),
            script_json=source,
            timeline_json={"beats": section["beats"]},
            visual_draft={"director_protocol": 2},
        )
    )
    value.root = tmp_path
    monkeypatch.setattr(value, "checkpoint", AsyncMock())
    return value


@pytest.mark.asyncio
async def test_compose_and_patch_are_atomic_versioned_and_return_actual_images(director, plan):
    observation = await director.compose(ComposeScene.model_validate(plan))
    assert len(observation.images) == 2
    previous = director.scene("scene1")
    bad = dict(plan["objects"][0])
    bad["box"] = {**bad["box"], "height": 16}
    with pytest.raises(SceneCompileError):
        await director.patch(PatchScene(scene_id="scene1", revision=previous["revision"], replace_objects=[bad]))
    assert director.scene("scene1")["revision"] == previous["revision"]
    changed = {**plan["objects"][0], "text": "响应变慢"}
    await director.patch(PatchScene(scene_id="scene1", revision=previous["revision"], replace_objects=[changed]))
    assert director.scene("scene1")["revision"] != previous["revision"]
    with pytest.raises(ValueError, match="版本已变化"):
        await director.patch(PatchScene(scene_id="scene1", revision=previous["revision"], replace_objects=[changed]))
    read = json.loads(await director.read(ReadLessonParams()))
    assert read["cues"][1]["start"] == 8


def test_context_compaction_keeps_complete_call_result_pairs(director):
    messages = [{"role": "system", "content": "system"}, {"role": "user", "content": "lesson"}]
    for index in range(8):
        messages.extend(
            [
                {"role": "assistant", "tool_calls": [{"id": str(index)}]},
                {"role": "tool", "tool_call_id": str(index), "content": "saved"},
            ]
        )
    compact = director.compact_history(messages)
    assert compact[:2] == messages[:2]
    calls = {c["id"] for m in compact if m["role"] == "assistant" for c in m["tool_calls"]}
    assert calls == {m["tool_call_id"] for m in compact if m["role"] == "tool"}
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_scene_error_can_be_corrected_by_alternate_mutation_tool():
    from app.services.agent_runner import AgentRunner
    from pydantic import BaseModel

    class Params(BaseModel):
        value: int

    runner = AgentRunner(
        client=MagicMock(),
        model="test",
        abort_on_tool_error={"compose", "patch"},
        max_tool_corrections=2,
        tool_error_feedback=lambda _name, error: error,
        tool_error_groups={"compose": "scene", "patch": "scene"},
    )

    async def bad(_params):
        raise ValueError("invalid object")

    runner.register_tool("compose", "compose", Params, bad)
    runner.register_tool("patch", "patch", Params, AsyncMock(return_value="saved"))
    await runner._execute_tool("compose", '{"value":1}')
    assert runner._pending_tool_errors == {"scene"}
    await runner._execute_tool("patch", '{"value":1}')
    assert not runner._pending_tool_errors


@pytest.mark.asyncio
async def test_director_resumes_from_new_saved_scene_after_budget_once(director, monkeypatch):
    from app.services.agent_runner import AgentBudgetExceededError, AgentResult

    async def read(_params):
        return json.dumps(director.summary())

    monkeypatch.setattr(director, "read", read)
    requests = []

    async def run(**kwargs):
        requests.append(kwargs)
        if len(requests) == 1:
            director.draft["scenes"]["saved"] = {
                "scene_id": "saved",
                "section_id": "s1",
                "diagnostics": [],
                "revision": "r1",
                "start_beat_id": "s1_b1",
                "end_beat_id": "s1_b1",
                "visual_goal": "已通过排版检查的幕",
            }
            raise AgentBudgetExceededError("budget")
        return AgentResult(iterations=2)

    runner = SimpleNamespace(run=run)
    result = await director.direct_section(runner, director.current_section)
    assert result.iterations == 2 and len(requests) == 2
    assert "saved" in requests[1]["user_message"]
    assert "只补齐未覆盖段落" in requests[1]["user_message"]
    assert director.draft["metrics"][-1]["stage"] == "director_resume"


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["empty_budget", "invalid_budget", "transport", "repeated_budget"])
async def test_director_budget_resume_requires_progress_and_remains_bounded(director, monkeypatch, failure):
    from app.services.agent_runner import AgentBudgetExceededError, AgentError

    monkeypatch.setattr(director, "read", AsyncMock(return_value="saved state"))
    requests = []

    async def run(**kwargs):
        requests.append(kwargs)
        if failure in {"invalid_budget", "repeated_budget"}:
            director.draft["scenes"][str(len(requests))] = {
                "scene_id": str(len(requests)),
                "section_id": "s1",
                "diagnostics": ["overlap"] if failure == "invalid_budget" else [],
            }
        if failure == "transport":
            raise AgentError("transport failed")
        raise AgentBudgetExceededError("budget")

    with pytest.raises(AgentError):
        await director.direct_section(SimpleNamespace(run=run), director.current_section)
    assert len(requests) == (2 if failure == "repeated_budget" else 1)


@pytest.mark.asyncio
async def test_material_pixels_change_scene_asset_keys_even_with_identical_prompt_and_layout(director, plan):
    folder = director.root / "materials"
    folder.mkdir()
    material = folder / "same-prompt.png"
    director.draft["assets"]["actor"] = {"fingerprint": "same-prompt"}
    plan["objects"] = [
        {
            "kind": "illustration",
            "object_id": "actor",
            "name": "主体素材",
            "cue_id": "s1_b1_q1",
            "asset_id": "actor",
            "box": {"x": 100, "y": 100, "width": 200, "height": 200},
        }
    ]
    params = ComposeScene.model_validate(plan)
    Image.new("RGBA", (100, 100), "red").save(material)
    await director.compose(params)
    first = director.scene("scene1")["image_key"]
    Image.new("RGBA", (100, 100), "blue").save(material)
    await director.compose(params)
    assert director.scene("scene1")["image_key"] != first
