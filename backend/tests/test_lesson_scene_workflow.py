"""语义布局、逐幕工具边界与真实预览确认；不调用外部AI。"""

import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from app.schemas.lesson_scene_design import DesignScene, NoSceneParams, PatchCurrentScene, PlanScenes
from app.services.agent_runner import AgentBudgetExceededError, AgentError, AgentRunner
from app.services.lesson_scene_director import VisualDirector
from app.services.lesson_scene_layout import resolve_layout
from app.services.lesson_scene_render import SceneCompileError, compile_objects, handwriting
from app.services.lesson_text_layout import measure_text
from PIL import Image

PREFERENCES = {
    "version": 1,
    "requirements": "本课少文字，使用流程图",
    "learning_preferences": "Knowledge-point wishes:\n- 「线程等待」: 强调等待关系\nStyle note: 多用人物",
    "script_style_guidance": "文稿专用开场策略，不应交给导演",
}


def assert_preference_context(messages):
    context = json.loads(messages[1]["content"].split("\n", 1)[1])
    assert context["learner_preferences"] == {key: PREFERENCES[key] for key in ("requirements", "learning_preferences")}
    assert PREFERENCES["script_style_guidance"] not in messages[1]["content"]


@pytest.fixture
def director(tmp_path, monkeypatch):
    beats = [
        {
            "beat_id": "s1_b1",
            "text": "接口变慢。CPU只有30%。",
            "start": 0,
            "end": 30,
            "sentences": [
                {"text": "接口变慢。", "start": 0, "end": 12},
                {"text": "CPU只有30%。", "start": 12, "end": 30},
            ],
        },
        {
            "beat_id": "s1_b2",
            "text": "检查线程状态。观察等待关系。",
            "start": 30,
            "end": 60,
            "sentences": [
                {"text": "检查线程状态。", "start": 30, "end": 45},
                {"text": "观察等待关系。", "start": 45, "end": 60},
            ],
        },
    ]
    value = VisualDirector(
        SimpleNamespace(
            id=uuid4(),
            user_id=uuid4(),
            script_json={
                "revision": "r1",
                "sections": [
                    {
                        "section_id": "s1",
                        "text": "".join(b["text"] for b in beats),
                        "beats": [{"beat_id": b["beat_id"], "text": b["text"]} for b in beats],
                    }
                ],
            },
            timeline_json={"beats": beats},
            visual_draft={"director_protocol": 2},
        )
    )
    value.root = tmp_path
    monkeypatch.setattr(value, "checkpoint", AsyncMock())
    return value


def design(cue="s1_b1_q1", text="响应变慢"):
    return DesignScene(
        objects=[{"object_id": "label", "kind": "text", "cue_id": cue, "text": text, "importance": "key"}]
    )


async def prepare(director):
    await director.plan_current_section(
        PlanScenes(scenes=[{"end_beat_id": "s1_b2", "visual_goal": "对照响应速度与线程等待关系"}])
    )
    director._active_scene_id = "s1_scene1"


def observe(director, observation):
    messages = [
        {"role": "system", "content": "system"},
        {"role": "user", "content": "current scene"},
        {"role": "assistant", "tool_calls": [{"id": "c1"}]},
        {"role": "tool", "tool_call_id": "c1", "content": str(observation)},
        {"role": "user", "content": [{"type": "image_url", "image_url": {"url": url}} for url in observation.images]},
    ]
    return director.workflow_history(messages)


def test_public_schema_has_semantic_instructions_and_no_pixel_or_version_fields():
    schema = DesignScene.model_json_schema()
    props = schema["$defs"]["TeachingObject"]["properties"]
    assert all(value.get("description") for value in props.values())
    assert not {"box", "font_size", "scene_id", "revision"} & set(props)
    assert "程序" in props["importance"]["description"]
    assert not {"scene_id", "revision"} & set(PatchCurrentScene.model_json_schema()["properties"])
    assert len(json.dumps(schema, ensure_ascii=False)) < 6500


def test_wrapping_preserves_terms_and_balances_chinese_last_line():
    font = handwriting(36)
    measured = measure_text("状态 TIMED_WAITING 可见", font, 310)
    assert any("TIMED_WAITING" in line for line in measured.lines)
    measured = measure_text("先保护入口，再考虑扩容", font, 380)
    assert len(measured.lines[-1]) >= 3
    assert "".join(measured.lines) == "先保护入口，再考虑扩容"
    with pytest.raises(ValueError, match="完整术语"):
        measure_text("TIMED_WAITING", font, 50)


@pytest.mark.asyncio
async def test_storyboard_assigns_ids_and_rejects_gaps_order_and_replanning(director):
    with pytest.raises(ValueError, match="最后一段"):
        await director.plan_current_section(
            PlanScenes(scenes=[{"end_beat_id": "s1_b1", "visual_goal": "只画第一段是不完整的"}])
        )
    assert not director.draft["storyboards"]
    await prepare(director)
    assert director.current_brief()["start_beat_id"] == "s1_b1"
    assert director.current_brief()["end_beat_id"] == "s1_b2"
    with pytest.raises(ValueError, match="不能调用"):
        await director.plan_current_section(
            PlanScenes(scenes=[{"end_beat_id": "s1_b2", "visual_goal": "再次覆盖已经规划的分镜"}])
        )


@pytest.mark.asyncio
async def test_auto_layout_sizes_text_and_places_material_relative_labels(director, tmp_path):
    await prepare(director)
    material = tmp_path / "material.png"
    Image.new("RGBA", (300, 240), "#7899aa").save(material)
    data = DesignScene(
        objects=[
            {
                "kind": "illustration",
                "object_id": "person",
                "asset_id": "actor",
                "cue_id": "s1_b1_q1",
                "position": "left",
            },
            {
                "kind": "text",
                "object_id": "cpu",
                "text": "CPU 30%",
                "cue_id": "s1_b1_q2",
                "relative_to": "person",
                "position": "right",
            },
            {
                "kind": "text",
                "object_id": "title",
                "text": "先保护入口，再考虑扩容",
                "cue_id": "s1_b1_q1",
                "position": "above",
                "importance": "key",
                "hand": False,
            },
        ]
    )
    plan = resolve_layout(data, director.current_brief(), {"actor": material})
    compiled = compile_objects(tmp_path / "compiled", plan, director.current_section, {"actor": material})
    assert not compiled["diagnostics"]
    entries = {obj.object_id: obj for obj in plan.objects}
    assert entries["cpu"].box.x > entries["person"].box.x + entries["person"].box.width
    assert entries["title"].font_size == 44
    assert all(obj.box.x >= 24 and obj.box.y + obj.box.height <= 696 for obj in plan.objects if hasattr(obj, "box"))


@pytest.mark.asyncio
async def test_inside_labels_size_their_shape_and_layout_cycles_are_rejected(director):
    await prepare(director)
    data = DesignScene(
        objects=[
            {
                "kind": "text",
                "object_id": "label",
                "text": "TIMED_WAITING",
                "cue_id": "s1_b1_q2",
                "relative_to": "node",
                "position": "inside",
            },
            {"kind": "shape", "shape": "ellipse", "object_id": "node", "cue_id": "s1_b1_q1"},
        ]
    )
    plan = resolve_layout(data, director.current_brief(), {})
    label = next(obj for obj in plan.objects if obj.object_id == "label")
    node = next(obj for obj in plan.objects if obj.object_id == "node")
    assert label.label_for == "node" and node.box.width > label.box.width
    assert plan.objects[0].object_id == "node"  # 内部文字始终在图形上方。
    broken = DesignScene(
        objects=[
            {"kind": "text", "object_id": "a", "text": "甲", "cue_id": "s1_b1_q1", "relative_to": "b"},
            {"kind": "text", "object_id": "b", "text": "乙", "cue_id": "s1_b1_q1", "relative_to": "a"},
        ]
    )
    with pytest.raises(SceneCompileError, match="循环"):
        resolve_layout(broken, director.current_brief(), {})


@pytest.mark.asyncio
async def test_dense_labels_reflow_into_columns_without_shrinking_text(director):
    await prepare(director)
    data = DesignScene(
        objects=[
            {
                "kind": "text",
                "object_id": f"label{i}",
                "text": f"第{i}项观察信号：等待与饱和度变化",
                "cue_id": "s1_b1_q1",
            }
            for i in range(14)
        ]
    )
    plan = resolve_layout(data, director.current_brief(), {})
    assert all(obj.font_size == 36 for obj in plan.objects)
    assert len({obj.box.x for obj in plan.objects}) >= 2
    for obj in plan.objects:
        assert obj.box.x >= 24 and obj.box.y >= 24
        assert obj.box.x + obj.box.width <= 1256 and obj.box.y + obj.box.height <= 696


@pytest.mark.asyncio
async def test_failed_initial_layout_is_editable_and_does_not_repaint_materials(director, monkeypatch):
    from app.services import lesson_scene_workflow as module

    await prepare(director)
    actual = module.resolve_layout
    monkeypatch.setattr(
        module,
        "resolve_layout",
        MagicMock(side_effect=SceneCompileError("LAYOUT_DENSE", "label", "text", "需要精简标签", ["缩短文字"])),
    )
    result = await director.compose_current(design())
    assert json.loads(result)["status"] == "needs_repair"
    assert director.workflow_available("patch_scene") and not director.workflow_available("compose_scene")
    monkeypatch.setattr(module, "resolve_layout", actual)
    observation = await director.patch_current(PatchCurrentScene(replace_objects=design(text="RT变慢").objects))
    assert len(observation.images) == 2
    assert director.draft["image_calls"] == 0


@pytest.mark.asyncio
async def test_accept_requires_images_sent_to_model_and_latest_good_draft(director):
    await prepare(director)
    observation = await director.compose_current(design())
    with pytest.raises(ValueError, match="实际预览"):
        await director.accept_current(NoSceneParams())
    observe(director, observation)
    # 布局失败保留上一版合格图，但不能凭旧图确认新草稿。
    bad = DesignScene(
        objects=[
            {"kind": "text", "object_id": "a", "text": "甲", "cue_id": "s1_b1_q1", "relative_to": "b"},
            {"kind": "text", "object_id": "b", "text": "乙", "cue_id": "s1_b1_q1", "relative_to": "a"},
        ]
    )
    revision = director.draft["scenes"][director._active_scene_id]["revision"]
    await director.patch_current(PatchCurrentScene(replace_objects=bad.objects, remove_ids=["label"]))
    assert director.draft["scenes"][director._active_scene_id]["revision"] == revision
    with pytest.raises(ValueError, match="不能调用"):
        await director.accept_current(NoSceneParams())
    observation = await director.patch_current(
        PatchCurrentScene(replace_objects=design(text="CPU正常").objects, remove_ids=["a", "b"])
    )
    with pytest.raises(ValueError, match="实际预览"):
        await director.accept_current(NoSceneParams())
    observe(director, observation)
    await director.accept_current(NoSceneParams())
    assert director.workflow_task_done()
    with pytest.raises(ValueError, match="不能调用"):
        await director.compose_current(design())


@pytest.mark.asyncio
async def test_actual_agent_flow_uses_narrow_tools_and_stops_after_each_accept(director, monkeypatch):
    from app.services import lesson_scene_workflow as module

    director.draft["preferences"] = PREFERENCES.copy()

    @asynccontextmanager
    async def session():
        yield None

    monkeypatch.setattr(module, "async_session_factory", session)
    monkeypatch.setattr(
        module,
        "resolve_ai_call",
        AsyncMock(return_value=SimpleNamespace(client=MagicMock(), model="test", enable_thinking=False, extra_body={})),
    )
    captured = []

    async def respond(_runner, kwargs, _iteration):
        assert_preference_context(kwargs["messages"])
        tools = {tool["function"]["name"] for tool in kwargs["tools"]}
        captured.append(tools)
        assert not {"compose_scene", "patch_scene"} <= tools
        if "plan_scenes" in tools:
            name, args = (
                "plan_scenes",
                {
                    "scenes": [
                        {"end_beat_id": "s1_b1", "visual_goal": "对照变慢与CPU指标"},
                        {"end_beat_id": "s1_b2", "visual_goal": "解释线程状态和等待关系"},
                    ]
                },
            )
        elif "compose_scene" in tools:
            name = "compose_scene"
            args = design(cue=director.current_cues()[0]["cue_id"]).model_dump(exclude_defaults=True)
        else:
            name, args = "accept_scene", {}
            assert "accept_scene" in tools
            assert any(
                isinstance(m.get("content"), list) and any(p.get("type") == "image_url" for p in m["content"])
                for m in kwargs["messages"]
            )
        return {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": str(len(captured)),
                    "type": "function",
                    "function": {"name": name, "arguments": json.dumps(args)},
                }
            ],
        }, 100

    monkeypatch.setattr(AgentRunner, "_run_stream_turn", respond)
    monkeypatch.setattr(director, "publish", AsyncMock(return_value={"status": "ready"}))
    assert await director.run() == {"status": "ready"}
    assert len(captured) == 5
    assert len(director.draft["accepted"]) == 2
    assert [m["iterations"] for m in director.draft["metrics"] if m["stage"] == "director_task"] == [1, 2, 2]


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["progress", "empty", "transport", "repeated"])
async def test_scene_task_context_resume_is_bounded_and_requires_saved_progress(director, mode):
    await prepare(director)
    director.draft["preferences"] = PREFERENCES.copy()
    if mode == "repeated":
        director.max_scenes = 1  # 没有分镜余量时，第二次耗尽必须明确失败。
    calls = []

    async def run(**kwargs):
        assert_preference_context(kwargs["messages"])
        calls.append(kwargs)
        if mode == "transport":
            raise AgentError("network failed")
        if mode in {"progress", "repeated"}:
            director.draft["designs"][director._active_scene_id] = {
                "status": "repair",
                "design": design(text=f"第{len(calls)}版").model_dump(),
            }
        if mode == "progress" and len(calls) == 2:
            director.draft["scenes"][director._active_scene_id] = {"revision": "r1"}
            director.draft["designs"][director._active_scene_id].update(status="compiled", compiled_revision="r1")
            director.draft["accepted"][director._active_scene_id] = "r1"
            return SimpleNamespace(iterations=1, total_tokens=10)
        raise AgentBudgetExceededError("budget")

    runner = SimpleNamespace(run=run)
    if mode == "progress":
        await director.run_workflow_task(runner)
    else:
        with pytest.raises(AgentError):
            await director.run_workflow_task(runner)
    assert len(calls) == (2 if mode in {"progress", "repeated"} else 1)


@pytest.mark.asyncio
async def test_program_leaves_enough_space_between_connected_nodes(director, tmp_path):
    await prepare(director)
    data = DesignScene(
        objects=[
            {"kind": "shape", "shape": "ellipse", "object_id": "a", "cue_id": "s1_b1_q1"},
            {"kind": "shape", "shape": "ellipse", "object_id": "b", "cue_id": "s1_b1_q2"},
            {
                "kind": "connector",
                "object_id": "arrow",
                "source_id": "a",
                "target_id": "b",
                "meaning": "原文描述的等待方向",
                "cue_id": "s1_b2_q1",
            },
        ]
    )
    plan = resolve_layout(data, director.current_brief(), {})
    compiled = compile_objects(tmp_path / "nodes", plan, director.current_section, {})
    assert not compiled["diagnostics"]


@pytest.mark.asyncio
async def test_restored_unaccepted_scene_receives_preview_without_inspect_round(director, monkeypatch):
    await prepare(director)
    await director.compose_current(design())
    director._pending_preview = None
    director._observed_previews.clear()
    runner = AgentRunner(
        client=MagicMock(),
        model="test",
        stream=True,
        tool_available=director.workflow_available,
        history_transform=director.workflow_history,
    )
    runner.register_tool("accept_scene", "accept current preview", NoSceneParams, director.accept_current)

    async def respond(kwargs, _iteration):
        assert ("s1_scene1", director.draft["scenes"]["s1_scene1"]["revision"]) in director._observed_previews
        assert any(isinstance(m.get("content"), list) for m in kwargs["messages"])
        return {
            "role": "assistant",
            "tool_calls": [
                {"id": "accept", "type": "function", "function": {"name": "accept_scene", "arguments": "{}"}}
            ],
        }, 20

    monkeypatch.setattr(runner, "_run_stream_turn", respond)
    result = await director.run_workflow_task(runner)
    assert result.iterations == 1 and director.workflow_task_done()


def test_temporal_dependency_can_follow_connector_but_layout_cannot_reference_it():
    data = [
        {"kind": "text", "object_id": "a", "text": "起点", "cue_id": "s1_b1_q1"},
        {"kind": "text", "object_id": "b", "text": "终点", "cue_id": "s1_b1_q2"},
        {
            "kind": "connector",
            "object_id": "arrow",
            "source_id": "a",
            "target_id": "b",
            "meaning": "等待关系",
            "cue_id": "s1_b2_q1",
        },
        {"kind": "text", "object_id": "result", "text": "观察结论", "cue_id": "s1_b2_q2", "depends_on": ["arrow"]},
    ]
    DesignScene(objects=data)
    data[-1]["relative_to"] = "arrow"
    with pytest.raises(ValueError, match="有效实体ID"):
        DesignScene(objects=data)


@pytest.mark.asyncio
async def test_noop_patch_reuses_observed_preview_without_recompile(director, monkeypatch):
    await prepare(director)
    source = design()
    observation = await director.compose_current(source)
    observe(director, observation)
    compile_again = AsyncMock(side_effect=AssertionError("No-op must not recompile"))
    monkeypatch.setattr(director, "save_design", compile_again)
    result = await director.patch_current(PatchCurrentScene(replace_objects=source.objects))
    assert json.loads(result)["status"] == "unchanged"
    assert compile_again.await_count == 0
    await director.accept_current(NoSceneParams())
    assert director.workflow_task_done()


@pytest.mark.asyncio
@pytest.mark.parametrize("explicit", [None, 3500])
async def test_thinking_budget_changes_by_phase_and_respects_explicit_model_settings(director, monkeypatch, explicit):
    from app.services import lesson_scene_workflow as module

    @asynccontextmanager
    async def session():
        yield None

    monkeypatch.setattr(module, "async_session_factory", session)
    monkeypatch.setattr(
        module,
        "resolve_ai_call",
        AsyncMock(
            return_value=SimpleNamespace(
                client=MagicMock(),
                model="qwen-test",
                enable_thinking=True,
                extra_body={} if explicit is None else {"thinking_budget": explicit},
            )
        ),
    )
    runner = await director.workflow_runner()
    if explicit is not None:
        assert runner._extra_body["thinking_budget"] == explicit and runner._extra_body_factory is None
    else:
        assert runner._extra_body_factory()["thinking_budget"] <= 1536
        await prepare(director)
        assert runner._extra_body_factory()["thinking_budget"] <= 2560
        await director.compose_current(design())
        assert runner._extra_body_factory()["thinking_budget"] <= 1024


@pytest.mark.asyncio
@pytest.mark.parametrize("direction", ["right", "below"])
async def test_long_relative_chains_reflow_without_abbreviating_technical_terms(director, direction):
    await prepare(director)
    labels = [
        "业务线程池",
        "Tomcat容器池",
        "ForkJoinPool",
        "拒绝策略触发链",
        "①队列满",
        "②创建非核心线程",
        "③最大线程也满",
        "④CallerRuns弹回",
        "队列选择陷阱",
        "SynchronousQueue",
        "LinkedBlockingQueue",
        "容量不只看CPU",
    ]
    items = [
        {
            "kind": "text",
            "object_id": "heading",
            "text": "线程池耗尽的排查",
            "importance": "key",
            "position": "above",
            "cue_id": "s1_b1_q1",
        }
    ]
    for index, text in enumerate(labels):
        item = {
            "kind": "text",
            "object_id": f"label{index}",
            "text": text,
            "cue_id": "s1_b1_q1",
            "position": "left" if index == 0 else direction,
        }
        if index:
            item["relative_to"] = f"label{index - 1}"
        items.append(item)
    plan = resolve_layout(DesignScene(objects=items), director.current_brief(), {})
    assert {obj.text for obj in plan.objects if obj.kind == "text"} == set(labels) | {"线程池耗尽的排查"}
    assert len({obj.box.x for obj in plan.objects if obj.kind == "text"}) >= 2
    assert all(obj.font_size >= 36 for obj in plan.objects)
    assert all(obj.box.x + obj.box.width <= 1256 and obj.box.y + obj.box.height <= 696 for obj in plan.objects)


@pytest.mark.asyncio
async def test_flow_fallback_preserves_inside_ownership_and_rendered_pixels(director, tmp_path):
    await prepare(director)
    items = [
        {
            "kind": "shape",
            "shape": "ellipse",
            "object_id": "node",
            "cue_id": "s1_b1_q1",
            "position": "left",
            "hand": False,
        },
        {
            "kind": "text",
            "object_id": "inside",
            "text": "SynchronousQueue",
            "cue_id": "s1_b1_q1",
            "relative_to": "node",
            "position": "inside",
            "hand": False,
        },
    ]
    for index in range(10):
        items.append(
            {
                "kind": "text",
                "object_id": f"item{index}",
                "text": f"第{index}个观察信号",
                "cue_id": "s1_b1_q1",
                "relative_to": "node" if index == 0 else f"item{index - 1}",
                "position": "right",
                "hand": False,
            }
        )
    plan = resolve_layout(DesignScene(objects=items), director.current_brief(), {})
    assert next(obj for obj in plan.objects if obj.object_id == "inside").label_for == "node"
    compiled = compile_objects(tmp_path / "flow", plan, director.current_section, {})
    assert not compiled["diagnostics"]


@pytest.mark.asyncio
async def test_scene_context_only_exposes_its_own_source_sentences(director):
    await director.plan_current_section(
        PlanScenes(
            scenes=[
                {"end_beat_id": "s1_b1", "visual_goal": "对照响应速度与CPU"},
                {"end_beat_id": "s1_b2", "visual_goal": "解释线程状态和等待"},
            ]
        )
    )
    director._active_scene_id = "s1_scene1"
    context = json.loads(director.workflow_context())
    assert "full_script" not in context
    assert all(cue["cue_id"].startswith("s1_b1_") for cue in context["cues"])
    assert "检查线程状态。" not in json.dumps(context, ensure_ascii=False)


@pytest.mark.asyncio
async def test_split_preserves_assets_and_source_but_archives_only_unaccepted_draft(director):
    await prepare(director)
    await director.compose_current(design())
    old_script = json.dumps(director.script, ensure_ascii=False)
    director.draft["assets"]["saved_actor"] = {"subject": "已生成的完整教学人物", "key": "private/material.png"}
    assert await director.split_overloaded_scene()
    briefs = director.draft["storyboards"]["s1"]
    assert [brief["scene_id"] for brief in briefs] == ["s1_scene1_a", "s1_scene1_b"]
    assert [(brief["start_beat_id"], brief["end_beat_id"]) for brief in briefs] == [
        ("s1_b1", "s1_b1"),
        ("s1_b2", "s1_b2"),
    ]
    assert "s1_scene1" not in director.draft["scenes"]
    assert director.draft["superseded_scenes"]["s1_scene1"]["compiled_scene"]
    assert "saved_actor" in director.draft["assets"] and director.draft["image_calls"] == 0
    assert json.dumps(director.script, ensure_ascii=False) == old_script
    director._active_scene_id = "s1_scene1_a"
    director._task_split = False
    assert not await director.split_overloaded_scene()  # 单段落不再继续拆分。


@pytest.mark.asyncio
async def test_resumed_overloaded_scene_splits_before_ai_and_completes_narrow_tasks(director, monkeypatch):
    from app.services import lesson_scene_workflow as module

    await prepare(director)
    director.draft["preferences"] = PREFERENCES.copy()
    await director.compose_current(design())
    director.draft["metrics"].extend([{"stage": "director_resume", "scene_id": "s1_scene1"}] * 2)

    @asynccontextmanager
    async def session():
        yield None

    monkeypatch.setattr(module, "async_session_factory", session)
    monkeypatch.setattr(
        module,
        "resolve_ai_call",
        AsyncMock(return_value=SimpleNamespace(client=MagicMock(), model="test", enable_thinking=False, extra_body={})),
    )
    calls = []

    async def respond(_runner, kwargs, _iteration):
        assert_preference_context(kwargs["messages"])
        assert director._active_scene_id in {"s1_scene1_a", "s1_scene1_b"}
        names = {tool["function"]["name"] for tool in kwargs["tools"]}
        if "compose_scene" in names:
            name = "compose_scene"
            args = design(cue=director.current_cues()[0]["cue_id"]).model_dump(exclude_defaults=True)
        else:
            name, args = "accept_scene", {}
        calls.append(name)
        return {
            "role": "assistant",
            "tool_calls": [
                {"id": str(len(calls)), "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}
            ],
        }, 10

    monkeypatch.setattr(AgentRunner, "_run_stream_turn", respond)
    monkeypatch.setattr(director, "publish", AsyncMock(return_value={"status": "ready"}))
    assert await director.run() == {"status": "ready"}
    assert calls == ["compose_scene", "accept_scene", "compose_scene", "accept_scene"]
    assert set(director.draft["accepted"]) == {"s1_scene1_a", "s1_scene1_b"}


@pytest.mark.asyncio
async def test_preferences_survive_initialization_and_repair_without_changing_source(director, monkeypatch):
    restored = VisualDirector(
        SimpleNamespace(
            id=director.lesson_id,
            user_id=director.user_id,
            script_json=director.script,
            timeline_json={"beats": director.sections[0]["beats"]},
            visual_draft={"director_protocol": 2, "preferences": PREFERENCES.copy()},
        )
    )
    restored.root = director.root
    monkeypatch.setattr(restored, "checkpoint", AsyncMock())
    assert restored.draft["preferences"] == PREFERENCES
    source = json.dumps(restored.script, ensure_ascii=False)
    await prepare(restored)
    bad = DesignScene(
        objects=[
            {"kind": "text", "object_id": "a", "text": "甲", "cue_id": "s1_b1_q1", "relative_to": "b"},
            {"kind": "text", "object_id": "b", "text": "乙", "cue_id": "s1_b1_q1", "relative_to": "a"},
        ]
    )
    await restored.compose_current(bad)
    assert restored.workflow_phase() == "repair"
    context = json.loads(restored.workflow_context())
    assert context["learner_preferences"]["requirements"] == PREFERENCES["requirements"]
    assert "script_style_guidance" not in context["learner_preferences"]
    assert json.dumps(restored.script, ensure_ascii=False) == source
