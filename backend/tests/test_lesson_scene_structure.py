"""v3 分组、避障、复核门禁与兼容性回归；不调用外部模型。"""

import json
from contextlib import asynccontextmanager
from itertools import pairwise
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from app.core.config import get_settings
from app.schemas.lesson_scene_design import NoSceneParams, PlanScenes
from app.schemas.lesson_scene_structure import PatchStructuredScene, SplitCurrentScene, StructuredScene
from app.services.agent_runner import AgentError
from app.services.ai_call import AIResponseError
from app.services.lesson_scene_director import VisualDirector
from app.services.lesson_scene_render import SceneCompileError, compile_objects, handwriting
from app.services.lesson_scene_review import ReviewResult, review_frames, review_key, review_scene
from app.services.lesson_scene_routing import crosses, route_connector
from app.services.lesson_scene_structure_layout import resolve_structure
from app.services.lesson_text_layout import measure_text
from PIL import Image


@pytest.fixture
def director(tmp_path, monkeypatch):
    beats = [
        {
            "beat_id": f"s1_b{i}",
            "text": text,
            "start": (i - 1) * 60,
            "end": i * 60,
            "sentences": [{"text": text, "start": (i - 1) * 60, "end": i * 60}],
        }
        for i, text in enumerate(["先呈递，再决断。", "盖玺后百官执行。"], 1)
    ]
    value = VisualDirector(
        SimpleNamespace(
            id=uuid4(),
            user_id=uuid4(),
            script_json={
                "revision": "frozen",
                "sections": [
                    {
                        "section_id": "s1",
                        "text": "".join(b["text"] for b in beats),
                        "beats": [{"beat_id": b["beat_id"], "text": b["text"]} for b in beats],
                    }
                ],
            },
            timeline_json={"beats": beats},
            visual_draft={"director_protocol": 3},
        )
    )
    value.root = tmp_path
    monkeypatch.setattr(value, "checkpoint", AsyncMock())

    async def passed(owner, scene, _design, **_options):
        key = review_key(scene, owner.script["revision"])
        result = {"revision": scene["revision"], "passed": True, "needs_split": False, "issues": []}
        owner.draft.setdefault("reviews", {})[key] = result
        return result

    monkeypatch.setattr("app.services.lesson_scene_structure_workflow.review_scene", passed)
    return value


def flow(count=4):
    texts = ["奏章递上", "皇帝亲看决断", "制诏盖玺", "百官执行"]
    objects = [
        {"kind": "text", "object_id": f"n{i}", "text": texts[i % 4], "cue_id": "s1_b1_q1", "hand": False}
        for i in range(count)
    ]
    return StructuredScene(
        objects=objects,
        groups=[{"group_id": "root", "layout": "flow", "children": [o["object_id"] for o in objects]}],
        root_group_id="root",
    )


async def prepare(director):
    await director.plan_current_section(
        PlanScenes(scenes=[{"end_beat_id": "s1_b2", "visual_goal": "解释奏章到百官执行的流程"}])
    )
    director._active_scene_id = "s1_scene1"


def observed(director):
    scene = director.draft["scenes"][director._active_scene_id]
    director._observed_previews.add((scene["scene_id"], scene["revision"]))


@pytest.mark.parametrize("change", ["duplicate", "cycle", "missing", "title", "label", "connector"])
def test_group_tree_rejects_ambiguous_ownership(change):
    data = flow(2).model_dump()
    if change == "duplicate":
        data["groups"][0]["children"].append("n0")
    elif change == "cycle":
        data["groups"][0]["children"].append("root")
    elif change == "missing":
        data["groups"][0]["children"].pop()
    elif change == "title":
        data["groups"][0]["title_id"] = "n0"
    elif change == "label":
        data["objects"][1]["label_for"] = "n0"
    else:
        data["objects"].append(
            {
                "kind": "connector",
                "object_id": "edge",
                "cue_id": "s1_b1_q1",
                "source_id": "n0",
                "target_id": "n1",
                "meaning": "先后顺序",
            }
        )
        data["groups"][0]["children"].append("edge")
    with pytest.raises(ValueError):
        StructuredScene.model_validate(data)


def test_schema_keeps_model_away_from_coordinates():
    props = StructuredScene.model_json_schema()["$defs"]["StructureText"]["properties"]
    assert not {"box", "font_size", "position", "relative_to", "route"} & set(props)


def test_linear_flow_rejects_conflicting_order_without_inventing_branch_or_feedback_order():
    data = flow(4).model_dump()
    data["objects"].extend(
        [
            {
                "kind": "connector",
                "object_id": f"e{i}",
                "cue_id": "s1_b1_q1",
                "source_id": f"n{i}",
                "target_id": f"n{i + 1}",
                "meaning": "明确的先后步骤",
            }
            for i in range(3)
        ]
    )
    StructuredScene.model_validate(data)
    data["groups"][0]["children"] = ["n0", "n2", "n3", "n1"]
    with pytest.raises(ValueError, match="线性连接矛盾"):
        StructuredScene.model_validate(data)
    data["objects"][-1]["source_id"], data["objects"][-1]["target_id"] = "n1", "n3"
    StructuredScene.model_validate(data)  # 分支不是单一线性链。
    data["objects"][-1]["source_id"], data["objects"][-1]["target_id"] = "n2", "n0"
    StructuredScene.model_validate(data)  # 显式反馈不被补齐成线性链。


@pytest.mark.asyncio
async def test_flow_is_repeatable_and_short_words_stay_whole(director, tmp_path):
    await prepare(director)
    plan = resolve_structure(flow(), director.current_brief(), {})
    assert plan.model_dump() == resolve_structure(flow(), director.current_brief(), {}).model_dump()
    assert plan.layout_metadata["candidate_count"] == 24
    nodes = [obj for obj in plan.objects if obj.kind == "text"]
    assert len({o.box.y - handwriting(o.font_size).getbbox(o.text, anchor="ls")[1] for o in nodes}) == 1
    centers = [obj.box.x + obj.box.width / 2 for obj in nodes]
    assert len({round(b - a) for a, b in pairwise(centers)}) == 1
    for obj in nodes:
        assert len(measure_text(obj.text, handwriting(obj.font_size), obj.box.width, obj.protected_terms).lines) == 1
    assert not compile_objects(tmp_path / "compiled", plan, director.current_section, {})["diagnostics"]


@pytest.mark.asyncio
async def test_peer_text_baselines_align_without_changing_importance_sizes(director):
    await prepare(director)
    data = flow().model_dump()
    data["objects"][1]["importance"] = "key"
    plan = resolve_structure(StructuredScene.model_validate(data), director.current_brief(), {})
    texts = [obj for obj in plan.objects if obj.kind == "text"]
    assert {obj.font_size for obj in texts} == {36, 44}
    baselines = [obj.box.y - handwriting(obj.font_size).getbbox(obj.text, anchor="ls")[1] for obj in texts]
    assert max(baselines) - min(baselines) < 0.002


@pytest.mark.asyncio
async def test_nested_title_and_labels_stay_with_their_subject(director, tmp_path):
    await prepare(director)
    picture = tmp_path / "actor.png"
    Image.new("RGBA", (120, 200), "black").save(picture)
    design = StructuredScene(
        objects=[
            {"kind": "text", "object_id": "title", "text": "陛下的来历", "cue_id": "s1_b1_q1"},
            {"kind": "illustration", "object_id": "stairs", "asset_id": "actor", "cue_id": "s1_b1_q1"},
            {"kind": "text", "object_id": "caption", "text": "陛就是台阶", "cue_id": "s1_b1_q1", "label_for": "stairs"},
            {"kind": "text", "object_id": "other", "text": "公文用语", "cue_id": "s1_b1_q1"},
        ],
        groups=[
            {"group_id": "root", "layout": "row", "children": ["other", "bixia"]},
            {"group_id": "bixia", "layout": "column", "title_id": "title", "children": ["stairs"]},
        ],
        root_group_id="root",
    )
    plan = resolve_structure(design, director.current_brief(), {"actor": picture})
    by_id = {o.object_id: o for o in plan.objects}
    assert by_id["title"].box.x > by_id["other"].box.x
    assert by_id["title"].box.y < by_id["stairs"].box.y < by_id["caption"].box.y
    assert by_id["caption"].label_for == "stairs"


def test_protected_chinese_terms_do_not_split():
    assert measure_text("立法·行政·军事·人事·司法", handwriting(36), 190, ["人事"]).lines
    with pytest.raises(ValueError, match="完整术语"):
        measure_text("军队人事制度", handwriting(36), 50, ["人事"])


@pytest.mark.asyncio
async def test_dense_structure_fails_instead_of_flattening(director):
    await prepare(director)
    data = flow(20).model_dump()
    data["groups"][0]["layout"] = "column"
    for obj in data["objects"]:
        obj["text"] = "这是一段需要完整保留并且不能缩小字号的说明" * 3
    with pytest.raises(SceneCompileError) as error:
        resolve_structure(StructuredScene.model_validate(data), director.current_brief(), {})
    assert error.value.detail["code"] == "STRUCTURE_CAPACITY"
    assert len(error.value.detail["issues"]) == 24


def test_connector_routes_around_third_party_content():
    source, target, obstacle = (40, 200, 200, 280), (900, 200, 1080, 280), (400, 100, 700, 400)
    path = route_connector(source, target, [obstacle])
    assert path == route_connector(source, target, [obstacle])
    assert len(path) > 2
    assert all(not crosses(a, b, obstacle) for a, b in pairwise(path))


def test_unreachable_connection_does_not_draw_through_obstacles():
    with pytest.raises(ValueError, match="阻挡"):
        route_connector((40, 200, 200, 280), (900, 200, 1080, 280), [(300, 0, 500, 720)])


@pytest.mark.asyncio
async def test_accept_requires_matching_independent_review(director):
    await prepare(director)
    await director.compose_current(flow(2))
    observed(director)
    director.draft["reviews"].clear()
    with pytest.raises(ValueError, match="独立视觉复核"):
        await director.accept_current(NoSceneParams())
    scene = director.draft["scenes"][director._active_scene_id]
    director.draft["reviews"][review_key(scene, "frozen")] = {"revision": "old", "passed": True}
    with pytest.raises(ValueError, match="独立视觉复核"):
        await director.accept_current(NoSceneParams())
    await director.ensure_structure_review(scene)
    assert not director.workflow_available("patch_scene")
    await director.accept_current(NoSceneParams())
    assert director.workflow_task_done()


@pytest.mark.asyncio
async def test_goal_only_repair_changes_review_revision_and_respects_noop_budget(director, monkeypatch):
    async def blocked(owner, scene, _design, **_options):
        result = {"revision": scene["revision"], "passed": False, "needs_split": False, "issues": []}
        owner.draft.setdefault("reviews", {})[review_key(scene, owner.script["revision"])] = result
        return result

    monkeypatch.setattr("app.services.lesson_scene_structure_workflow.review_scene", blocked)
    await prepare(director)
    await director.compose_current(flow(2))
    before = director.draft["scenes"]["s1_scene1"]["revision"]
    patch = PatchStructuredScene(visual_goal="澄清奏章呈递与最终执行的先后关系")
    await director.patch_current(patch)
    assert director.current_brief()["visual_goal"] == patch.visual_goal
    assert director.draft["scenes"]["s1_scene1"]["revision"] != before
    assert director.draft["designs"]["s1_scene1"]["content_attempts"] == 2
    assert len(director.draft["reviews"]) == 2
    assert json.loads(await director.patch_current(patch))["status"] == "unchanged"
    assert director.draft["designs"]["s1_scene1"]["content_attempts"] == 2
    assert len(director.draft["reviews"]) == 2


@pytest.mark.asyncio
async def test_patch_preserves_groups_noop_and_review_version(director):
    await prepare(director)
    design = flow(2)
    await director.compose_current(design)
    observed(director)
    old = director.draft["scenes"][director._active_scene_id]["revision"]
    director.draft["reviews"].clear()
    result = await director.patch_current(PatchStructuredScene(replace_objects=design.objects))
    assert json.loads(result)["status"] == "unchanged"
    assert director.draft["designs"][director._active_scene_id]["content_attempts"] == 1
    changed = design.objects[0].model_copy(update={"text": "递上奏章"})
    await director.patch_current(PatchStructuredScene(replace_objects=[changed]))
    assert director.draft["scenes"][director._active_scene_id]["revision"] != old
    assert director.draft["image_calls"] == 0
    with pytest.raises(ValueError, match="实际预览"):
        await director.accept_current(NoSceneParams())


@pytest.mark.asyncio
async def test_two_content_repairs_then_split_preserves_assets(director, monkeypatch):
    await prepare(director)

    async def blocked(owner, scene, _design, **_options):
        return {"passed": False, "needs_split": False, "issues": [{"cue_id": "s1_b2_q1", "category": "missing_step"}]}

    monkeypatch.setattr("app.services.lesson_scene_structure_workflow.review_scene", blocked)
    for i in range(3):
        data = flow(2).model_dump()
        data["objects"][0]["text"] = f"第{i}版奏章"
        await director.save_design(StructuredScene.model_validate(data))
    assert director._task_split
    assert len(director.draft["storyboards"]["s1"]) == 2
    assert director.draft["superseded_scenes"]["s1_scene1"]["design"]["content_attempts"] == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("needs_split", [False, True])
async def test_layout_fallback_publishes_after_two_repairs(director, monkeypatch, needs_split):
    await prepare(director)
    director.max_scenes = 1
    director.repair_scene_reserve = 0
    review_options = []

    async def review(owner, scene, _design, *, allow_layout_fallback):
        review_options.append(allow_layout_fallback)
        result = {
            "revision": scene["revision"],
            "passed": False,
            "needs_split": needs_split,
            "layout_fallback": allow_layout_fallback,
            "issues": [{"category": "grouping", "severity": "blocking", "cue_id": "s1_b1_q1"}],
        }
        owner.draft.setdefault("reviews", {})[review_key(scene, owner.script["revision"])] = result
        return result

    monkeypatch.setattr("app.services.lesson_scene_structure_workflow.review_scene", review)
    upload = AsyncMock()
    monkeypatch.setattr(
        "app.services.lesson_scene_director.get_storage_backend", lambda: SimpleNamespace(upload=upload)
    )
    for attempt in range(3):
        data = flow(2).model_dump()
        data["objects"][0]["text"] = f"第{attempt}版奏章"
        observation = await director.save_design(StructuredScene.model_validate(data))
        assert director.workflow_task_done() is (attempt == 2)

    assert review_options == [False, False, True]
    assert json.loads(observation)["status"] == "accepted"
    scene = director.draft["scenes"]["s1_scene1"]
    assert director.draft["accepted"]["s1_scene1"] == scene["revision"]
    assert director.draft["designs"]["s1_scene1"]["review"]["passed"] is False
    assert not await director.deficiencies()
    manifest = await director.run_workflow()
    assert [item["scene_id"] for item in manifest["scenes"]] == ["s1_scene1"]
    assert upload.await_count > 0


@pytest.mark.asyncio
async def test_single_beat_or_scene_limit_fails_after_two_repairs(director, monkeypatch):
    await prepare(director)
    director.max_scenes = 1
    director.repair_scene_reserve = 0
    monkeypatch.setattr(
        "app.services.lesson_scene_structure_workflow.review_scene",
        AsyncMock(return_value={"passed": False, "needs_split": False, "issues": []}),
    )
    for i in range(2):
        data = flow(2).model_dump()
        data["objects"][0]["text"] = f"奏章第{i}版"
        await director.save_design(StructuredScene.model_validate(data))
    data["objects"][0]["text"] = "修复两轮后"
    with pytest.raises(AgentError, match="两轮"):
        await director.save_design(StructuredScene.model_validate(data))
    assert director.draft["designs"]["s1_scene1"]["content_attempts"] == 3


@pytest.mark.asyncio
async def test_manual_split_validates_contiguous_scope(director):
    await prepare(director)
    with pytest.raises(ValueError, match="严格递增"):
        await director.split_current(
            SplitCurrentScene(
                scenes=[
                    {"end_beat_id": "s1_b2", "visual_goal": "解释呈递奏章步骤"},
                    {"end_beat_id": "s1_b1", "visual_goal": "解释百官执行步骤"},
                ]
            )
        )
    await director.split_current(
        SplitCurrentScene(
            scenes=[
                {"end_beat_id": "s1_b1", "visual_goal": "解释呈递奏章步骤"},
                {"end_beat_id": "s1_b2", "visual_goal": "解释百官执行步骤"},
            ]
        )
    )
    assert [b["visual_goal"] for b in director.draft["storyboards"]["s1"]] == ["解释呈递奏章步骤", "解释百官执行步骤"]


@pytest.mark.asyncio
async def test_density_splits_before_budget_exhaustion(director):
    await prepare(director)
    data = flow(20).model_dump()
    data["groups"][0]["layout"] = "column"
    for obj in data["objects"]:
        obj["text"] = "这是一段需要完整保留并且不能缩小字号的说明" * 3
    assert json.loads(await director.compose_current(StructuredScene.model_validate(data)))["status"] == "split"
    assert not any(m["stage"] == "director_resume" for m in director.draft["metrics"])


@pytest.mark.asyncio
async def test_splitting_preserves_capacity_for_unplanned_sections(director):
    import copy

    future = copy.deepcopy(director.current_section)
    future["section_id"] = "s2"
    director.sections.append(future)
    director.max_scenes = 4
    await prepare(director)  # 当前1幕，120秒的后节预留3幕。
    assert director.reserved_scene_slots() == 3
    assert json.loads(director.workflow_context())["scene_budget"]["available_for_current"] == 0
    assert not director.workflow_available("split_scene")
    assert not await director.split_overloaded_scene()
    director.draft["storyboards"]["s2"] = [
        {
            "scene_id": "s2_scene1",
            "section_id": "s2",
            "start_beat_id": "s1_b1",
            "end_beat_id": "s1_b2",
            "visual_goal": "后节已规划为一个完整问题",
        }
    ]
    assert director.reserved_scene_slots() == 0
    assert director.workflow_available("split_scene")
    assert await director.split_overloaded_scene()


@pytest.mark.asyncio
async def test_auto_split_uses_failed_nested_group_anchor_before_time_midpoint(director):
    section = director.current_section
    for number in [3, 4]:
        section["beats"].append(
            {
                "beat_id": f"s1_b{number}",
                "text": "后面的解释。",
                "start": (number - 1) * 60,
                "end": number * 60,
                "sentences": [{"text": "后面的解释。", "start": (number - 1) * 60, "end": number * 60}],
            }
        )
    await director.plan_current_section(
        PlanScenes(scenes=[{"end_beat_id": "s1_b4", "visual_goal": "完整解释四个段落"}])
    )
    director._active_scene_id = "s1_scene1"
    director.draft["designs"]["s1_scene1"] = {
        "status": "repair",
        "design": {
            "objects": [{"object_id": "last", "cue_id": "s1_b4_q1"}],
            "groups": [
                {"group_id": "root", "children": ["late_group"]},
                {"group_id": "late_group", "children": ["last"]},
            ],
            "root_group_id": "root",
        },
        "issues": [{"code": "STRUCTURE_CAPACITY", "object_id": "late_group"}],
    }
    assert await director.split_overloaded_scene(reason="失败分组容量不足")
    assert director.draft["storyboards"]["s1"][0]["end_beat_id"] == "s1_b3"


@pytest.mark.asyncio
async def test_review_frames_are_readable_and_tied_to_audio(director):
    import base64
    import io

    await prepare(director)
    design = flow(2)
    await director.compose_current(design)
    scene = director.draft["scenes"][director._active_scene_id]
    frames = review_frames(director.folder(scene), scene, director.current_section, design)
    assert frames[-1]["time"] == scene["end"]
    assert all(Image.open(io.BytesIO(base64.b64decode(f["url"].split(",")[1]))).width >= 768 for f in frames)


@pytest.mark.asyncio
async def test_final_review_frame_does_not_include_next_scene_narration(director, monkeypatch):
    from PIL import ImageDraw

    await prepare(director)
    director.draft["storyboards"]["s1"][0]["end_beat_id"] = "s1_b1"
    design = flow(2)
    await director.compose_current(design)
    scene = director.draft["scenes"]["s1_scene1"]
    captions = []
    original = ImageDraw.ImageDraw.text

    def capture(draw, position, text, *args, **kwargs):
        captions.append(text)
        return original(draw, position, text, *args, **kwargs)

    monkeypatch.setattr(ImageDraw.ImageDraw, "text", capture)
    review_frames(director.folder(scene), scene, director.current_section, design)
    assert director.current_section["beats"][1]["text"] not in captions
    assert any("本幕结束" in text for text in captions)


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid", [False, True, "missing_once"])
async def test_real_review_batches_cache_and_invalid_references(director, monkeypatch, invalid):
    from app.services import lesson_scene_review as module

    await prepare(director)
    design = flow(2)
    await director.compose_current(design)
    scene = director.draft["scenes"][director._active_scene_id]
    director.draft["reviews"].clear()
    issues = (
        [
            {
                "category": "relation",
                "severity": "blocking",
                "object_ids": ["unknown"],
                "cue_id": "s1_b1_q1",
                "evidence": "存在不准确的关系",
                "recommendation": "修改这条关系",
            }
        ]
        if invalid is True
        else []
    )
    parse = AsyncMock(
        return_value=SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(
                        refusal=None,
                        tool_calls=[
                            SimpleNamespace(
                                function=SimpleNamespace(
                                    name="submit_review",
                                    arguments=ReviewResult(issues=issues, needs_split=False).model_dump_json(),
                                )
                            )
                        ],
                    )
                )
            ],
            usage=SimpleNamespace(total_tokens=50),
        )
    )
    if invalid == "missing_once":
        import copy

        malformed = copy.deepcopy(parse.return_value)
        malformed.choices[0].message.tool_calls[0].function.arguments = json.dumps(
            {
                "issues": [
                    {
                        "category": "timing",
                        "cue_id": "s1_b1_q1",
                        "evidence": "缺少严重程度和对象引用",
                        "recommendation": "返回完整字段",
                    }
                ],
                "needs_split": False,
            }
        )
        parse.side_effect = [malformed, parse.return_value]
    client = MagicMock()
    client.with_options.return_value.chat.completions.create = parse

    @asynccontextmanager
    async def session():
        yield None

    monkeypatch.setattr(module, "async_session_factory", session)
    monkeypatch.setattr(
        module,
        "resolve_ai_call",
        AsyncMock(return_value=SimpleNamespace(client=client, model="test", enable_thinking=False, extra_body={})),
    )
    if invalid is True:
        with pytest.raises(AIResponseError, match="当前幕之外"):
            await review_scene(director, scene, design)
        assert not director.draft["reviews"]
        return
    assert (await review_scene(director, scene, design))["passed"]
    if invalid == "missing_once":
        assert parse.await_count == 2
        feedback = parse.call_args.kwargs["messages"][-1]["content"]
        assert "severity" in feedback and "object_ids" in feedback and "Field required" in feedback
    calls = parse.await_count
    await review_scene(director, scene, design)
    assert parse.await_count == calls
    for call in parse.call_args_list:
        images = [p for p in call.kwargs["messages"][1]["content"] if p["type"] == "image_url"]
        assert 1 <= len(images) <= 4
    assert client.with_options.call_args.kwargs == {"timeout": 90, "max_retries": 0}


def test_protocol_is_pinned_for_existing_drafts(director, monkeypatch):
    snapshot = json.loads(json.dumps(director.draft))
    snapshot["director_protocol"] = 2
    monkeypatch.setattr(get_settings(), "lesson_visual_director_protocol", 3)
    restored = VisualDirector(
        SimpleNamespace(
            id=director.lesson_id,
            user_id=director.user_id,
            script_json=director.script,
            timeline_json={"beats": director.sections[0]["beats"]},
            visual_draft=snapshot,
        )
    )
    assert not restored.structured and restored.compiler_version == 6


def test_relation_audit_requires_complete_quotes_and_blocks_unsupported_edges():
    from app.services.lesson_scene_review import RelationCheck, validate_relation_checks

    edges = [{"object_id": "forward"}, {"object_id": "return"}]
    cues = [{"cue_id": "q1", "text": "先呈递，再决断。"}]
    supported = RelationCheck(
        object_id="forward", supported=True, cue_id="q1", evidence_quote="先呈递，再决断", reason="原文明确先后关系"
    )
    unsupported = RelationCheck(
        object_id="return", supported=False, cue_id="q1", reason="原文没有决断后返回呈递的闭环依据"
    )
    issues = validate_relation_checks([supported, unsupported], edges, cues)
    assert len(issues) == 1 and issues[0].severity == "blocking" and issues[0].object_ids == ["return"]
    with pytest.raises(AIResponseError, match="完整且唯一"):
        validate_relation_checks([supported], edges, cues)
    with pytest.raises(AIResponseError, match="完整且唯一"):
        validate_relation_checks([supported, supported], edges, cues)
    with pytest.raises(AIResponseError, match="逐字"):
        validate_relation_checks(
            [supported.model_copy(update={"evidence_quote": "没有出现过的证据"}), unsupported], edges, cues
        )


def test_cycle_audit_identifies_closing_edges_without_inventing_cycles():
    from app.services.lesson_scene_review import cycle_edge_ids

    edges = [
        {"object_id": "a_b", "source_id": "a", "target_id": "b"},
        {"object_id": "b_c", "source_id": "b", "target_id": "c"},
        {"object_id": "c_a", "source_id": "c", "target_id": "a"},
        {"object_id": "c_d", "source_id": "c", "target_id": "d"},
    ]
    assert cycle_edge_ids(edges) == ["a_b", "b_c", "c_a"]
    assert cycle_edge_ids([*edges[:2], edges[-1]]) == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("audit", "allow_layout_fallback"),
    [("supported", False), ("omitted", False), ("supported", True), ("unsupported", True)],
)
async def test_layout_fallback_cannot_skip_per_relation_audit(director, monkeypatch, audit, allow_layout_fallback):
    from app.services import lesson_scene_review as module

    await prepare(director)
    data = flow(2).model_dump()
    data["objects"].append(
        {
            "object_id": "edge",
            "kind": "connector",
            "cue_id": "s1_b1_q1",
            "source_id": "n0",
            "target_id": "n1",
            "meaning": "先呈递再决断",
        }
    )
    design = StructuredScene.model_validate(data)
    await director.compose_current(design)
    scene = director.draft["scenes"]["s1_scene1"]
    director.draft["reviews"].clear()
    modes = []

    async def respond(**kwargs):
        payload = json.loads(kwargs["messages"][1]["content"][0]["text"])
        modes.append(payload["mode"])
        checks = []
        issues = []
        if payload["mode"] == "visual" and allow_layout_fallback:
            issues = [
                {
                    "category": "grouping",
                    "severity": "blocking",
                    "object_ids": ["n0", "n1"],
                    "cue_id": "s1_b1_q1",
                    "evidence": "两项内容按竖排展示",
                    "recommendation": "改用横向分组",
                }
            ]
        if payload["mode"] == "relations" and audit != "omitted":
            checks = [
                {
                    "object_id": "edge",
                    "supported": audit == "supported",
                    "cue_id": "s1_b1_q1",
                    "evidence_quote": "先呈递，再决断。" if audit == "supported" else "",
                    "reason": "原文明确流程先后",
                }
            ]
        arguments = json.dumps({"issues": issues, "needs_split": False, "relation_checks": checks})
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(
                        refusal=None,
                        tool_calls=[
                            SimpleNamespace(function=SimpleNamespace(name="submit_review", arguments=arguments))
                        ],
                    )
                )
            ],
            usage=SimpleNamespace(total_tokens=50),
        )

    client = MagicMock()
    client.with_options.return_value.chat.completions.create = AsyncMock(side_effect=respond)

    @asynccontextmanager
    async def session():
        yield None

    monkeypatch.setattr(module, "async_session_factory", session)
    monkeypatch.setattr(
        module,
        "resolve_ai_call",
        AsyncMock(return_value=SimpleNamespace(client=client, model="test", enable_thinking=False, extra_body={})),
    )
    if audit == "omitted":
        with pytest.raises(AIResponseError, match="逐边"):
            await review_scene(director, scene, design)
        assert not director.draft["reviews"] and modes == ["visual", "relations", "relations"]
    else:
        if allow_layout_fallback:
            early = await review_scene(director, scene, design)
            assert not early["passed"] and not early["layout_fallback"]
            assert modes == ["visual"]
            modes.clear()
        result = await review_scene(director, scene, design, allow_layout_fallback=allow_layout_fallback)
        assert result["passed"] is (not allow_layout_fallback)
        assert result["layout_fallback"] is (allow_layout_fallback and audit == "supported")
        assert len(result["relation_checks"]) == 1
        assert modes == ["visual", "relations"]
        await review_scene(director, scene, design, allow_layout_fallback=allow_layout_fallback)
        assert modes == ["visual", "relations"]


@pytest.mark.asyncio
async def test_publish_cannot_bypass_acceptance_or_review(director):
    await prepare(director)
    await director.compose_current(flow(2))
    with pytest.raises(ValueError, match="不能发布"):
        await director.publish()
    observed(director)
    await director.accept_current(NoSceneParams())
    saved_version = director.draft["designs"]["s1_scene1"]["layout_version"]
    director.draft["designs"]["s1_scene1"]["layout_version"] = saved_version - 1
    with pytest.raises(ValueError, match="不能发布"):
        await director.publish()
    director.draft["designs"]["s1_scene1"]["layout_version"] = saved_version
    director.draft["reviews"].clear()
    with pytest.raises(ValueError, match="不能发布"):
        await director.publish()


@pytest.mark.asyncio
async def test_restore_reuses_valid_review_without_repairing_accepted_scene(director, monkeypatch):
    await prepare(director)
    await director.compose_current(flow(2))
    observed(director)
    await director.accept_current(NoSceneParams())
    monkeypatch.setattr(director, "workflow_runner", AsyncMock(side_effect=AssertionError("No model call on restore")))
    await director.run_section(director.current_section)
    assert not director.scene_needs_work(director.draft["storyboards"]["s1"][0])


@pytest.mark.asyncio
async def test_v3_agent_uses_structure_schema_and_independent_review(director, monkeypatch):
    from app.services import lesson_scene_workflow as module
    from app.services.agent_runner import AgentRunner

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
        names = {tool["function"]["name"] for tool in kwargs["tools"]}
        if "plan_scenes" in names:
            name, args = (
                "plan_scenes",
                {"scenes": [{"end_beat_id": "s1_b2", "visual_goal": "解释奏章到执行的具体流程"}]},
            )
        elif "compose_scene" in names:
            assert "split_scene" in names
            schema = next(
                tool["function"]["parameters"]
                for tool in kwargs["tools"]
                if tool["function"]["name"] == "compose_scene"
            )
            assert "groups" in schema["properties"]
            name, args = "compose_scene", flow(2).model_dump(exclude_defaults=True)
        else:
            assert director.review_allows_publication(director.draft["scenes"][director._active_scene_id])
            name, args = "accept_scene", {}
        calls.append(name)
        return {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"id": str(len(calls)), "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}
            ],
        }, 100

    monkeypatch.setattr(AgentRunner, "_run_stream_turn", respond)
    monkeypatch.setattr(director, "publish", AsyncMock(return_value={"version": 2, "director_protocol": 3}))
    assert (await director.run())["director_protocol"] == 3
    assert calls == ["plan_scenes", "compose_scene", "accept_scene"]


@pytest.mark.asyncio
async def test_review_timeout_retries_once_and_never_caches_pass(director, monkeypatch):
    from app.services import lesson_scene_review as module

    await prepare(director)
    design = flow(2)
    await director.compose_current(design)
    scene = director.draft["scenes"][director._active_scene_id]
    director.draft["reviews"].clear()
    parse = AsyncMock(side_effect=TimeoutError("transport"))
    client = MagicMock()
    client.with_options.return_value.chat.completions.create = parse

    @asynccontextmanager
    async def session():
        yield None

    monkeypatch.setattr(module, "async_session_factory", session)
    monkeypatch.setattr(
        module,
        "resolve_ai_call",
        AsyncMock(return_value=SimpleNamespace(client=client, model="test", enable_thinking=False, extra_body={})),
    )
    with pytest.raises(TimeoutError):
        await review_scene(director, scene, design)
    assert parse.await_count == 2 and not director.draft["reviews"]


@pytest.mark.asyncio
async def test_parallel_v3_workers_share_reviews_and_accept_only_their_own_scene(director, monkeypatch, tmp_path):
    import asyncio
    import copy

    from app.services.storage import LocalStorageBackend

    first = director.sections[0]
    second = copy.deepcopy(first)
    second["section_id"] = "s2"
    for beat in second["beats"]:
        beat["beat_id"] = beat["beat_id"].replace("s1", "s2")
        beat["start"] += 120
        beat["end"] += 120
        for sentence in beat["sentences"]:
            sentence["start"] += 120
            sentence["end"] += 120
    second["start"], second["end"] = 120, 240
    director.sections = [first, second]

    async def make(section):
        worker = director.section_worker(section)
        sid = section["section_id"]
        await worker.plan_current_section(
            PlanScenes(scenes=[{"end_beat_id": f"{sid}_b2", "visual_goal": "解释当前小节的呈递到执行"}])
        )
        worker._active_scene_id = f"{sid}_scene1"
        data = flow(2).model_dump()
        for obj in data["objects"]:
            obj["cue_id"] = obj["cue_id"].replace("s1", sid)
        await worker.compose_current(StructuredScene.model_validate(data))
        observed(worker)
        await worker.accept_current(NoSceneParams())

    await asyncio.gather(*(make(section) for section in director.sections))
    assert len(director.draft["reviews"]) == len(director.draft["accepted"]) == 2
    monkeypatch.setattr(
        "app.services.lesson_scene_director.get_storage_backend", lambda: LocalStorageBackend(str(tmp_path / "uploads"))
    )
    manifest = await director.publish()
    assert manifest["version"] == 2 and manifest["director_protocol"] == 3
    assert all((tmp_path / "uploads" / scene["image_key"]).is_file() for scene in manifest["scenes"])


@pytest.mark.asyncio
async def test_same_level_portrait_and_wide_cutouts_have_aligned_captions(director, tmp_path):
    await prepare(director)
    paths = {}
    for asset, dimensions in [("portrait", (120, 300)), ("wide", (360, 100))]:
        paths[asset] = tmp_path / f"{asset}.png"
        Image.new("RGBA", dimensions, "black").save(paths[asset])
    design = StructuredScene(
        objects=[
            {"object_id": "a", "kind": "illustration", "asset_id": "portrait", "cue_id": "s1_b1_q1"},
            {"object_id": "b", "kind": "illustration", "asset_id": "wide", "cue_id": "s1_b1_q1"},
            {"object_id": "la", "kind": "text", "text": "造神", "label_for": "a", "cue_id": "s1_b1_q1"},
            {"object_id": "lb", "kind": "text", "text": "传家", "label_for": "b", "cue_id": "s1_b1_q1"},
        ],
        groups=[{"group_id": "root", "layout": "row", "children": ["a", "b"]}],
        root_group_id="root",
    )
    plan = resolve_structure(design, director.current_brief(), paths)
    objects = {obj.object_id: obj for obj in plan.objects}
    assert objects["la"].box.y == objects["lb"].box.y
    assert abs(objects["a"].box.width / objects["a"].box.height - 120 / 300) < 0.001
    assert abs(objects["b"].box.width / objects["b"].box.height - 360 / 100) < 0.001


@pytest.mark.asyncio
async def test_hub_with_portrait_center_does_not_allocate_three_portrait_height_rows(director, tmp_path):
    await prepare(director)
    image = tmp_path / "emperor.png"
    Image.new("RGBA", (120, 280), "black").save(image)
    objects = [
        {"object_id": "emperor", "kind": "illustration", "asset_id": "portrait", "cue_id": "s1_b1_q1"},
        {"object_id": "caption", "kind": "text", "text": "皇帝", "label_for": "emperor", "cue_id": "s1_b1_q1"},
    ]
    for number, text in enumerate(["立法", "行政", "军事", "人事", "司法"]):
        objects.extend(
            [
                {"object_id": f"p{number}", "kind": "text", "text": text, "cue_id": "s1_b1_q1", "hand": False},
                {
                    "object_id": f"e{number}",
                    "kind": "connector",
                    "source_id": f"p{number}",
                    "target_id": "emperor",
                    "meaning": "权力汇聚",
                    "cue_id": "s1_b1_q1",
                    "hand": False,
                },
            ]
        )
    plan = resolve_structure(
        StructuredScene(
            objects=objects,
            groups=[{"group_id": "root", "layout": "hub", "children": ["emperor", *[f"p{i}" for i in range(5)]]}],
            root_group_id="root",
        ),
        director.current_brief(),
        {"portrait": image},
    )
    assert next(obj for obj in plan.objects if obj.object_id == "emperor").box.height >= 160
    assert max(obj.box.y + obj.box.height for obj in plan.objects if hasattr(obj, "box")) <= 684
    assert not compile_objects(tmp_path / "hub", plan, director.current_section, {"portrait": image})["diagnostics"]


@pytest.mark.asyncio
async def test_flow_nodes_use_equal_boxes_for_different_length_labels(director, tmp_path):
    await prepare(director)
    design = StructuredScene(
        objects=[{"object_id": f"n{i}", "kind": "shape", "shape": "rect", "cue_id": "s1_b1_q1"} for i in range(3)]
        + [
            {
                "object_id": f"l{i}",
                "kind": "text",
                "text": text,
                "label_for": f"n{i}",
                "placement": "inside",
                "cue_id": "s1_b1_q1",
            }
            for i, text in enumerate(["发起", "廷议讨论", "皇帝最终决断"])
        ],
        groups=[{"group_id": "root", "layout": "flow", "children": ["n0", "n1", "n2"]}],
        root_group_id="root",
    )
    plan = resolve_structure(design, director.current_brief(), {})
    nodes = [obj for obj in plan.objects if obj.kind == "shape"]
    assert len({(node.box.width, node.box.height) for node in nodes}) == 1
    for node in nodes:
        label = next(obj for obj in plan.objects if getattr(obj, "label_for", None) == node.object_id)
        assert abs(label.box.x + label.box.width / 2 - node.box.x - node.box.width / 2) < 0.002
    assert not compile_objects(tmp_path / "equal_nodes", plan, director.current_section, {})["diagnostics"]


@pytest.mark.asyncio
async def test_flow_and_other_layouts_never_invent_relations(director):
    await prepare(director)
    data = flow(3).model_dump()
    plan = resolve_structure(StructuredScene.model_validate(data), director.current_brief(), {})
    edges = [obj for obj in plan.objects if obj.kind == "connector"]
    assert not edges
    data["groups"][0]["layout"] = "row"
    plan = resolve_structure(StructuredScene.model_validate(data), director.current_brief(), {})
    assert not any(obj.kind == "connector" for obj in plan.objects)
    data["groups"][0]["layout"] = "cycle"
    plan = resolve_structure(StructuredScene.model_validate(data), director.current_brief(), {})
    assert not any(obj.kind == "connector" for obj in plan.objects)


def test_patch_tool_uses_object_and_group_arrays_and_accepts_explicit_replace_names():
    assert {"objects", "groups"} <= PatchStructuredScene.model_json_schema()["properties"].keys()
    source = flow(2)
    assert PatchStructuredScene(objects=source.objects).replace_objects == source.objects
    assert PatchStructuredScene(replace_objects=source.objects).replace_objects == source.objects


@pytest.mark.asyncio
async def test_grid_keeps_three_comparable_actions_on_one_row_when_they_fit(director):
    await prepare(director)
    data = flow(3).model_dump()
    data["groups"][0]["layout"] = "grid"
    plan = resolve_structure(StructuredScene.model_validate(data), director.current_brief(), {})
    assert len({obj.box.y - handwriting(obj.font_size).getbbox(obj.text, anchor="ls")[1] for obj in plan.objects}) == 1


@pytest.mark.asyncio
async def test_natural_drawing_is_advisory_but_wrong_semantic_anchor_remains_blocking(director):
    from app.services.lesson_scene_review import ReviewIssue, natural_drawing_window

    await prepare(director)
    await director.compose_current(flow(2))
    scene = director.draft["scenes"][director._active_scene_id]
    issue = ReviewIssue(
        category="drawing_progress",
        severity="blocking",
        object_ids=["n0"],
        cue_id="s1_b1_q1",
        evidence="句首时文字还没有全部画完",
        recommendation="希望绘制时更早显示全部文字",
    )
    assert natural_drawing_window(issue, scene, director.current_cues())
    early = issue.model_copy(update={"cue_id": "s1_b2_q1"})
    assert not natural_drawing_window(early, scene, director.current_cues())
    content = issue.model_copy(update={"category": "content"})
    assert not natural_drawing_window(content, scene, director.current_cues())


@pytest.mark.parametrize("protocol", [2, 3])
def test_new_tasks_follow_configuration_while_legacy_drafts_remain_v2(director, monkeypatch, protocol):
    import copy

    monkeypatch.setattr(get_settings(), "lesson_visual_director_protocol", protocol)
    args = dict(
        id=director.lesson_id,
        user_id=director.user_id,
        script_json=director.script,
        timeline_json={"beats": director.sections[0]["beats"]},
    )
    fresh = VisualDirector(SimpleNamespace(**args, visual_draft={"director_protocol": protocol}))
    assert fresh.draft["director_protocol"] == protocol
    context = json.loads(fresh.workflow_context())
    if protocol == 3:
        assert context["scene_budget"]["remaining"] == fresh.max_scenes
        assert context["recommended_scenes"] == 3  # 120秒按45秒推荐；素材预算仍沿用旧公式。
    else:
        assert context["recommended_scenes"] == fresh.sections[0]["recommended_scenes"]
    legacy = copy.deepcopy(director.draft)
    legacy.pop("director_protocol")
    restored = VisualDirector(SimpleNamespace(**args, visual_draft=legacy))
    assert restored.draft["director_protocol"] == 2 and restored.compiler_version == 6
    pending_legacy = VisualDirector(SimpleNamespace(**args, visual_draft={"preferences": {"requirements": "保留图解"}}))
    assert pending_legacy.draft["director_protocol"] == 2
    for unmarked in [None, {}]:
        assert VisualDirector(SimpleNamespace(**args, visual_draft=unmarked)).draft["director_protocol"] == 2


@pytest.mark.asyncio
async def test_reviewer_group_references_expand_only_inside_the_current_scene(director):
    from app.services.lesson_scene_review import ReviewIssue, validate_review_result

    await prepare(director)
    design = flow(2)
    await director.compose_current(design)
    scene = director.draft["scenes"][director._active_scene_id]
    issue = ReviewIssue(
        category="grouping",
        severity="suggestion",
        object_ids=["root"],
        cue_id="s1_b1_q1",
        evidence="整组的阅读顺序还可以改善",
        recommendation="保留当前分组并调整阅读方向",
    )
    result = validate_review_result(
        ReviewResult(issues=[issue], needs_split=False), scene, design, director.current_cues()
    )
    assert result.issues[0].object_ids == ["n0", "n1"]


def test_transport_array_decoding_preserves_content_and_still_validates_references():
    source = flow(2).model_dump()
    source["objects"][0]["text"] = '[{"原样文字": 1}]'
    encoded = {
        **source,
        "objects": json.dumps([json.dumps(obj) for obj in source["objects"]]),
        "groups": json.dumps([{**group, "children": json.dumps(group["children"])} for group in source["groups"]]),
    }
    parsed = StructuredScene.model_validate(encoded)
    assert parsed.objects[0].text == '[{"原样文字": 1}]'
    assert parsed.model_dump() == source
    encoded["groups"] = json.dumps([{"group_id": "root", "layout": "row", "children": ["unknown"]}])
    with pytest.raises(ValueError, match="未知"):
        StructuredScene.model_validate(encoded)
    result = ReviewResult.model_validate(
        {
            "issues": json.dumps(
                [
                    {
                        "category": "grouping",
                        "severity": "suggestion",
                        "object_ids": '["n0"]',
                        "cue_id": "s1_b1_q1",
                        "evidence": "标题与主体的关系可以更明确",
                        "recommendation": "保留分组并强调当前主体",
                    }
                ]
            ),
            "needs_split": False,
        }
    )
    assert result.issues[0].object_ids == ["n0"]


def test_singleton_object_array_transport_does_not_accept_executable_or_malformed_text():
    source = flow(1).model_dump()
    source["objects"], source["groups"] = source["objects"][0], source["groups"][0]
    assert len(StructuredScene.model_validate(source).objects) == 1
    source["objects"] = "[__import__('os').system('false')]"
    with pytest.raises(ValueError):
        StructuredScene.model_validate(source)


@pytest.mark.asyncio
async def test_director_only_sees_split_tool_for_available_beat_boundaries(director):
    await prepare(director)
    assert director.workflow_available("split_scene")
    assert json.loads(director.workflow_context())["split_boundaries"] == ["s1_b1"]
    director.max_scenes = 1
    assert not director.workflow_available("split_scene")
    director.max_scenes = 6
    assert await director.split_overloaded_scene()
    director._active_scene_id = "s1_scene1_a"
    director._task_split = False
    assert not director.workflow_available("split_scene")
    assert json.loads(director.workflow_context())["split_boundaries"] == []


def test_route_ports_keep_arrow_ink_away_from_endpoint_text():
    source, target = (40, 200, 200, 280), (600, 200, 780, 280)
    path = route_connector(source, target, [])

    def distance_to_rect(point, rect):
        x, y = point
        left, top, right, bottom = rect
        return max(left - x, 0, x - right) + max(top - y, 0, y - bottom)

    assert distance_to_rect(path[0], source) == 8
    assert distance_to_rect(path[-1], target) == 8


def test_fanout_has_distinct_ports_and_arrows_enter_nodes_normally():
    from app.services.lesson_scene_routing import connector_ports

    rects = {"parent": (400, 60, 600, 110), "left": (200, 280, 350, 330), "right": (650, 280, 800, 330)}
    edges = [
        {"object_id": "left_edge", "source_id": "parent", "target_id": "left"},
        {"object_id": "right_edge", "source_id": "parent", "target_id": "right"},
    ]
    ports = connector_ports(rects, edges)
    assert not set(ports["left_edge"][0]) & set(ports["right_edge"][0])
    for edge in edges:
        source, target = rects[edge["source_id"]], rects[edge["target_id"]]
        path = route_connector(
            source,
            target,
            [r for key, r in rects.items() if key not in {edge["source_id"], edge["target_id"]}],
            source_ports=ports[edge["object_id"]][0],
            target_ports=ports[edge["object_id"]][1],
        )
        end, previous = path[-1], path[-2]
        if end[0] in {target[0] - 8, target[2] + 8}:
            assert previous[1] == end[1] and abs(previous[0] - sum(target[::2]) / 2) > abs(
                end[0] - sum(target[::2]) / 2
            )
        else:
            assert previous[0] == end[0] and abs(previous[1] - sum(target[1::2]) / 2) > abs(
                end[1] - sum(target[1::2]) / 2
            )
        assert all(not crosses(a, b, target) and not crosses(a, b, source) for a, b in pairwise(path))


@pytest.mark.asyncio
async def test_same_cue_drawing_uses_teaching_order_instead_of_alphabetical_ids(director, tmp_path):
    await prepare(director)
    design = StructuredScene(
        objects=[
            {"object_id": "lock_path", "kind": "text", "text": "后讲等待", "cue_id": "s1_b1_q1"},
            {"object_id": "sync_path", "kind": "text", "text": "先讲阻塞", "cue_id": "s1_b1_q1"},
        ],
        groups=[{"group_id": "root", "layout": "row", "children": ["sync_path", "lock_path"]}],
        root_group_id="root",
    )
    plan = resolve_structure(design, director.current_brief(), {})
    compiled = compile_objects(tmp_path / "rank", plan, director.current_section, {})
    parts = {part["group_id"]: part for part in compiled["parts"]}
    assert parts["sync_path"]["end"] <= parts["lock_path"]["start"]


@pytest.mark.asyncio
async def test_semantic_order_errors_are_not_downgraded_by_a_valid_drawing_window(director):
    from app.services.lesson_scene_review import ReviewIssue, natural_drawing_window

    await prepare(director)
    await director.compose_current(flow(2))
    scene = director.draft["scenes"][director._active_scene_id]
    issue = ReviewIssue(
        category="timing",
        severity="blocking",
        object_ids=["n0"],
        cue_id="s1_b1_q1",
        evidence="先后顺序与原文表达的含义不一致",
        recommendation="修正分组的教学顺序以对应原文",
    )
    assert not natural_drawing_window(issue, scene, director.current_cues())


def test_chinese_enumeration_terms_stay_whole_without_model_annotations():
    from app.schemas.lesson_scene_structure import StructureText
    from app.services.lesson_scene_structure_layout import protected_words

    obj = StructureText(kind="text", object_id="powers", text="立法·行政·军事·人事·司法", cue_id="s1_b1_q1")
    assert protected_words(obj) == ["立法", "行政", "军事", "人事", "司法"]
    lines = measure_text(obj.text, handwriting(36), 180, protected_words(obj)).lines
    assert all(any(term in line for line in lines) for term in protected_words(obj))


@pytest.mark.asyncio
async def test_protocol_is_checkpointed_before_the_first_model_turn(director, monkeypatch):
    async def workflow():
        assert director.checkpoint.await_count >= 1
        assert director._active_scene_id is None
        assert director.draft["director_protocol"] == 3
        monkeypatch.setattr(get_settings(), "lesson_visual_director_protocol", 2)
        assert director.structured
        return {"version": 2}

    monkeypatch.setattr(director, "run_workflow", workflow)
    assert await director.run() == {"version": 2}


@pytest.mark.asyncio
async def test_bidirectional_arrows_follow_declared_order_not_target_position(director, tmp_path):
    await prepare(director)
    design = StructuredScene(
        objects=[
            {"object_id": "emperor", "kind": "text", "text": "皇帝", "cue_id": "s1_b1_q1", "hand": False},
            {"object_id": "subject", "kind": "text", "text": "臣下", "cue_id": "s1_b1_q1", "hand": False},
            {
                "object_id": "conn_down",
                "kind": "connector",
                "source_id": "emperor",
                "target_id": "subject",
                "meaning": "命令下行",
                "cue_id": "s1_b1_q1",
            },
            {
                "object_id": "conn_up",
                "kind": "connector",
                "source_id": "subject",
                "target_id": "emperor",
                "meaning": "报告上行",
                "cue_id": "s1_b1_q1",
            },
        ],
        groups=[{"group_id": "root", "layout": "column", "children": ["emperor", "subject"]}],
        root_group_id="root",
    )
    plan = resolve_structure(design, director.current_brief(), {})
    compiled = compile_objects(tmp_path / "bidirectional", plan, director.current_section, {})
    parts = {part["group_id"]: part for part in compiled["parts"]}
    assert parts["conn_down"]["end"] <= parts["conn_up"]["start"]


@pytest.mark.asyncio
async def test_relation_follows_its_endpoints_before_unrelated_same_cue_content(director, tmp_path):
    await prepare(director)
    design = StructuredScene(
        objects=[
            {"object_id": key, "kind": "text", "text": text, "cue_id": "s1_b1_q1"}
            for key, text in [("cause", "高并发"), ("result", "锁竞争"), ("aside", "后续诊断提示")]
        ]
        + [
            {
                "object_id": "edge",
                "kind": "connector",
                "source_id": "cause",
                "target_id": "result",
                "meaning": "高并发导致锁竞争",
                "cue_id": "s1_b1_q1",
            }
        ],
        groups=[{"group_id": "root", "layout": "flow", "children": ["cause", "result", "aside"]}],
        root_group_id="root",
    )
    plan = resolve_structure(design, director.current_brief(), {})
    parts = {
        p["group_id"]: p for p in compile_objects(tmp_path / "edge_order", plan, director.current_section, {})["parts"]
    }
    assert parts["result"]["end"] <= parts["edge"]["start"] < parts["edge"]["end"] <= parts["aside"]["start"]


@pytest.mark.asyncio
async def test_pixel_collision_tries_next_candidate_without_content_repair(director, monkeypatch):
    await prepare(director)
    compose = director.compose
    calls = []

    async def collide_once(plan):
        calls.append(plan.layout_metadata["selected_candidate"])
        observation = await compose(plan)
        if len(calls) == 1:
            director.draft["scenes"][plan.scene_id]["diagnostics"] = [
                {"code": "CONNECTOR_OBSTRUCTION", "object_id": "n0", "message": "实际墨迹相交"}
            ]
        return observation

    monkeypatch.setattr(director, "compose", collide_once)
    await director.compose_current(flow(2))
    assert len(calls) == 2 and len(set(calls)) == 2
    assert director.draft["designs"]["s1_scene1"]["content_attempts"] == 1
    assert director.review_allows_publication(director.draft["scenes"]["s1_scene1"])
    metric = next(m for m in director.draft["metrics"] if m["stage"] == "structure_layout")
    assert len(metric["raster_rejections"]) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("semantic_chain", [False, True])
async def test_visual_hand_pressure_can_relax_but_teaching_dependencies_cannot(director, tmp_path, semantic_chain):
    await prepare(director)
    director.current_section["beats"][0]["sentences"][0]["end"] = 2
    data = flow(6).model_dump()
    data["groups"][0]["layout"] = "grid"
    for index, obj in enumerate(data["objects"]):
        obj["hand"] = True
        if semantic_chain and index:
            obj["depends_on"] = [f"n{index - 1}"]
    plan = resolve_structure(StructuredScene.model_validate(data), director.current_brief(), {})
    if semantic_chain:
        with pytest.raises(ValueError, match="最短"):
            compile_objects(tmp_path / "chain", plan, director.current_section, {})
    else:
        compiled = compile_objects(tmp_path / "parallel", plan, director.current_section, {})
        assert len(compiled["suppressed_hands"]) == 6
        assert all(not part["has_hand"] and 0 <= part["start"] < part["end"] <= 6 for part in compiled["parts"])


def test_mixed_english_and_chinese_label_keeps_connection_pool_term_whole():
    from app.schemas.lesson_scene_structure import StructureText
    from app.services.lesson_scene_structure_layout import protected_words

    obj = StructureText(kind="text", object_id="state", text="RUNNABLE: IO/连接池/JNI都可", cue_id="s1_b1_q1")
    terms = protected_words(obj)
    assert "连接池" in terms
    lines = measure_text(obj.text, handwriting(36), 280, terms).lines
    assert any("连接池" in line for line in lines)


@pytest.mark.asyncio
async def test_partial_patch_can_change_same_cue_connection_order(director):
    await prepare(director)
    data = flow(2).model_dump()
    data["groups"][0]["layout"] = "row"
    data["objects"].extend(
        [
            {
                "object_id": "up",
                "kind": "connector",
                "source_id": "n1",
                "target_id": "n0",
                "meaning": "后讲的上行",
                "cue_id": "s1_b1_q1",
            },
            {
                "object_id": "down",
                "kind": "connector",
                "source_id": "n0",
                "target_id": "n1",
                "meaning": "先讲的下行",
                "cue_id": "s1_b1_q1",
            },
        ]
    )
    design = StructuredScene.model_validate(data)
    await director.compose_current(design)
    director.draft["reviews"].clear()
    await director.patch_current(PatchStructuredScene(objects=[design.objects[-1], design.objects[-2]]))
    scene = director.draft["scenes"][director._active_scene_id]
    parts = {part["group_id"]: part for part in scene["parts"]}
    assert parts["down"]["end"] <= parts["up"]["start"]
    assert director.draft["designs"][director._active_scene_id]["content_attempts"] == 2


@pytest.mark.asyncio
async def test_column_capacity_fallback_moves_whole_groups_with_their_titles(director, tmp_path):
    await prepare(director)
    image = tmp_path / "actor.png"
    Image.new("RGBA", (120, 300), "black").save(image)
    objects, groups = [], []
    for suffix in ["a", "b"]:
        objects.extend(
            [
                {"object_id": f"title_{suffix}", "kind": "text", "text": "分组标题", "cue_id": "s1_b1_q1"},
                {"object_id": f"actor_{suffix}", "kind": "illustration", "asset_id": "actor", "cue_id": "s1_b1_q1"},
                {
                    "object_id": f"label1_{suffix}",
                    "kind": "text",
                    "text": "第一条完整说明",
                    "label_for": f"actor_{suffix}",
                    "cue_id": "s1_b1_q1",
                },
                {
                    "object_id": f"label2_{suffix}",
                    "kind": "text",
                    "text": "第二条完整说明",
                    "label_for": f"actor_{suffix}",
                    "cue_id": "s1_b1_q1",
                },
            ]
        )
        groups.append(
            {
                "group_id": f"group_{suffix}",
                "layout": "column",
                "title_id": f"title_{suffix}",
                "children": [f"actor_{suffix}"],
            }
        )
    groups.append({"group_id": "root", "layout": "column", "children": ["group_a", "group_b"]})
    plan = resolve_structure(
        StructuredScene(objects=objects, groups=groups, root_group_id="root"),
        director.current_brief(),
        {"actor": image},
    )
    by_id = {obj.object_id: obj for obj in plan.objects}
    assert by_id["title_a"].box.x < by_id["title_b"].box.x
    assert by_id["title_a"].box.y == by_id["title_b"].box.y
    for suffix in ["a", "b"]:
        assert by_id[f"title_{suffix}"].box.y < by_id[f"actor_{suffix}"].box.y < by_id[f"label1_{suffix}"].box.y


@pytest.mark.asyncio
async def test_exhausted_scene_can_use_bounded_repair_reserve(director):
    await prepare(director)
    director.max_scenes = 1
    director.repair_scene_reserve = 1
    assert not director.workflow_available("split_scene")
    assert json.loads(await director.structure_exhausted("画面修复耗尽"))["status"] == "split"
    assert len(director.draft["storyboards"]["s1"]) == 2
    director._task_split = False
    director._active_scene_id = "s1_scene1_a"
    with pytest.raises(AgentError, match="草稿已保留"):
        await director.structure_exhausted("单段不能再拆")
    director.max_scenes = 32
    assert director.scene_capacity(repair=True) == 32


def test_chain_routes_keep_previous_arrow_and_line_corridors_clear():
    from app.services.lesson_scene_routing import LINE_CLEARANCE, connector_ports

    rects = {
        "departments": (450, 250, 750, 320),
        "down": (200, 380, 450, 430),
        "up": (800, 380, 1050, 430),
    }
    edges = [
        {"object_id": "down_edge", "source_id": "departments", "target_id": "down"},
        {"object_id": "up_edge", "source_id": "down", "target_id": "up"},
    ]
    ports = connector_ports(rects, edges)
    paths = []
    for edge in edges:
        path = route_connector(
            rects[edge["source_id"]],
            rects[edge["target_id"]],
            [rect for key, rect in rects.items() if key not in {edge["source_id"], edge["target_id"]}],
            source_ports=ports[edge["object_id"]][0],
            target_ports=ports[edge["object_id"]][1],
            existing_routes=paths,
        )
        for previous in paths:
            for a, b in pairwise(previous):
                corridor = (
                    min(a[0], b[0]) - LINE_CLEARANCE,
                    min(a[1], b[1]) - LINE_CLEARANCE,
                    max(a[0], b[0]) + LINE_CLEARANCE,
                    max(a[1], b[1]) + LINE_CLEARANCE,
                )
                assert all(not crosses(c, d, corridor) for c, d in pairwise(path))
        paths.append(path)
    assert paths[1][-1][0] < rects["up"][0]  # 箭头仍在报回节点，不反转语义方向。


@pytest.mark.asyncio
async def test_scene_failure_preserves_draft_and_continues_later_scenes(director, monkeypatch):
    await director.plan_current_section(
        PlanScenes(
            scenes=[
                {"end_beat_id": "s1_b1", "visual_goal": "解释呈递奏章"},
                {"end_beat_id": "s1_b2", "visual_goal": "解释百官执行"},
            ]
        )
    )
    called = []
    done = set()

    async def run_scene(brief):
        sid = brief["scene_id"]
        called.append(sid)
        if sid == "s1_scene1":
            raise AgentError("画面仍未通过复核")
        done.add(sid)

    monkeypatch.setattr(director, "run_scene", run_scene)
    monkeypatch.setattr(director, "scene_needs_work", lambda brief: brief["scene_id"] not in done)
    with pytest.raises(AgentError, match="s1_scene1"):
        await director.run_section(director.sections[0])
    assert called == ["s1_scene1", "s1_scene2"]
    assert director.draft["scene_failures"]["s1_scene1"]["run"] == 1
    assert done == {"s1_scene2"}


@pytest.mark.asyncio
async def test_new_visual_attempt_gets_finite_repairs_without_regenerating_assets(director, monkeypatch):
    await prepare(director)
    await director.compose_current(flow(2))
    entry = director.draft["designs"]["s1_scene1"]
    entry["content_attempts"] = 3
    director.visual_attempt = 2
    monkeypatch.setattr(director, "workflow_runner", AsyncMock())
    monkeypatch.setattr(director, "run_workflow_task", AsyncMock())
    await director.run_scene(director.current_brief())
    assert entry["content_attempts"] == 0
    assert entry["repair_history"] == [{"run": 1, "content_attempts": 3}]
    changed = flow(2).model_dump()
    for number in range(3):
        changed["objects"][0]["text"] = f"呈递奏章第{number}版"
        await director.save_structure(StructuredScene.model_validate(changed))
    assert director.draft["designs"]["s1_scene1"]["content_attempts"] == 3
    assert director.draft["designs"]["s1_scene1"]["repair_history"] == entry["repair_history"]
    assert director.draft["image_calls"] == 0
    await director.run_scene(director.current_brief())
    assert director.draft["designs"]["s1_scene1"]["content_attempts"] == 3
    director.repair_scene_reserve = 0
    director.max_scenes = 1
    changed["objects"][0]["text"] = "不能无限修改"
    with pytest.raises(AgentError, match="两轮"):
        await director.save_structure(StructuredScene.model_validate(changed))


@pytest.mark.asyncio
async def test_routing_upgrade_recompiles_only_unaccepted_scene_without_spending_repairs(director, monkeypatch):
    from app.services.lesson_scene_routing import ROUTING_VERSION

    await prepare(director)
    await director.compose_current(flow(2))
    old = director.draft["designs"]["s1_scene1"]
    old.update(content_attempts=2, routing_version=ROUTING_VERSION - 1)
    monkeypatch.setattr(director, "workflow_runner", AsyncMock())
    monkeypatch.setattr(director, "run_workflow_task", AsyncMock())
    await director.run_scene(director.current_brief())
    current = director.draft["designs"]["s1_scene1"]
    assert current["routing_version"] == ROUTING_VERSION
    assert current["content_attempts"] == 2
    assert current["design"] == old["design"]
    observed(director)
    await director.accept_current(NoSceneParams())
    current["routing_version"] = ROUTING_VERSION - 1
    assert not director.scene_needs_work(director.current_brief())
