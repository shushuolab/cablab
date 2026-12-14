"""节间并发、共享图片预算与草稿落盘；真实编译和发布，不调用线上模型。"""

import asyncio
import copy
import io
import json
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from app.ai_protocol.context import TraceContext
from app.schemas.lesson_scene import AssetRequest
from app.schemas.lesson_scene_design import DesignScene, PlanScenes
from app.services.agent_runner import AgentBudgetExceededError, AgentRunner
from app.services.ai_tracing import current_trace, trace_scope
from app.services.lesson_scene_director import VisualDirector
from app.services.storage import LocalStorageBackend
from PIL import Image, ImageDraw


@pytest.fixture
def director(tmp_path, monkeypatch):
    sections, beats = [], []
    for index in range(1, 4):
        section_beats = []
        for part in range(1, 3):
            text = f"第{index}节第{part}段，观察线程状态。"
            start = (index - 1) * 60 + (part - 1) * 30
            beat = {
                "beat_id": f"s{index}_b{part}",
                "text": text,
                "start": start,
                "end": start + 30,
                "sentences": [{"text": text, "start": start, "end": start + 30}],
            }
            section_beats.append({"beat_id": beat["beat_id"], "text": text})
            beats.append(beat)
        sections.append(
            {"section_id": f"s{index}", "text": "".join(b["text"] for b in section_beats), "beats": section_beats}
        )
    value = VisualDirector(
        SimpleNamespace(
            id=uuid4(),
            user_id=uuid4(),
            script_json={"revision": "r1", "sections": sections},
            timeline_json={"beats": beats},
            visual_draft={"director_protocol": 2},
        )
    )
    value.root = tmp_path / "cache"
    monkeypatch.setattr(value, "checkpoint", AsyncMock())
    from app.services import lesson_scene_director as module

    monkeypatch.setattr(module, "get_storage_backend", lambda: LocalStorageBackend(str(tmp_path / "uploads")))
    return value


@pytest.mark.asyncio
async def test_parallel_sections_use_independent_agents_and_resume_without_regeneration(director, monkeypatch):
    from app.services import lesson_scene_workflow as module

    @asynccontextmanager
    async def session():
        yield None

    monkeypatch.setattr(module, "async_session_factory", session)
    monkeypatch.setattr(
        module,
        "resolve_ai_call",
        AsyncMock(return_value=SimpleNamespace(client=MagicMock(), model="test", enable_thinking=False, extra_body={})),
    )
    gate = asyncio.Event()
    active, peak, planning = set(), 0, set()
    calls = []
    original = VisualDirector.run_section

    async def run_section(worker, section):
        nonlocal peak
        sid = section["section_id"]
        active.add(sid)
        peak = max(peak, len(active))
        try:
            await original(worker, section)
        finally:
            active.remove(sid)

    monkeypatch.setattr(VisualDirector, "run_section", run_section)

    async def respond(runner, kwargs, iteration):
        assert current_trace.get() == identity
        worker = runner._handlers["read_lesson"].__self__
        sid = worker.current_section["section_id"]
        context = json.loads(kwargs["messages"][1]["content"].split("\n", 1)[1])
        assert context["current_section"] == sid
        names = {tool["function"]["name"] for tool in kwargs["tools"]}
        if "plan_scenes" in names:
            planning.add(sid)
            if {"s1", "s2"} <= planning:
                gate.set()
            await gate.wait()
            name = "plan_scenes"
            args = {
                "scenes": [
                    {"end_beat_id": b["beat_id"], "visual_goal": "解释当前原文的观察步骤"}
                    for b in worker.current_section["beats"]
                ]
            }
        elif "compose_scene" in names:
            name = "compose_scene"
            args = {
                "objects": [
                    {
                        "kind": "text",
                        "object_id": "title",
                        "text": "观察状态",
                        "cue_id": worker.current_cues()[0]["cue_id"],
                    }
                ]
            }
        else:
            name, args = "accept_scene", {}
            assert "accept_scene" in names
        # 让不同节的规划、编译与预览交错执行。
        await asyncio.sleep(0)
        assert worker.current_section["section_id"] == sid
        if worker._active_scene_id:
            assert worker._active_scene_id.startswith(sid + "_")
        calls.append((sid, name))
        return {
            "role": "assistant",
            "tool_calls": [
                {"id": str(len(calls)), "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}
            ],
        }, 10

    monkeypatch.setattr(AgentRunner, "_run_stream_turn", respond)
    with trace_scope(TraceContext(f"test.lesson.{director.lesson_id}", str(director.user_id))) as identity:
        async with asyncio.timeout(30):
            manifest = await director.run()
    assert peak == 3 and not active
    assert len(manifest["scenes"]) == len(director.draft["accepted"]) == 6
    assert [scene["section_id"] for scene in manifest["scenes"]] == ["s1", "s1", "s2", "s2", "s3", "s3"]
    for scene in manifest["scenes"]:
        assert director.folder(scene).joinpath("image.png").is_file()
    assert len([metric for metric in director.draft["metrics"] if metric["stage"] == "section_total"]) == 3
    # 恢复同一份草稿：已通过确认的版本全部保留，不再调用模型。
    accepted = copy.deepcopy(director.draft["accepted"])
    count = len(calls)
    assert await director.run() == manifest
    assert director.draft["accepted"] == accepted and len(calls) == count
    # 编译中断留下editing语义草稿时，直接重编并复核，其他已确认幕仍复用。
    director.draft["designs"]["s1_scene1"]["status"] = "editing"
    director.draft["scenes"].pop("s1_scene1")
    director.draft["accepted"].pop("s1_scene1")
    with trace_scope(TraceContext(f"test.lesson.{director.lesson_id}", str(director.user_id))) as identity:
        assert await director.run() == manifest
    assert calls[count:] == [("s1", "accept_scene")]
    assert director.draft["accepted"] == accepted


def image_bytes():
    image = Image.new("RGB", (64, 64), "white")
    ImageDraw.Draw(image).rectangle((12, 12, 52, 52), fill="#7899aa", outline="black", width=3)
    output = io.BytesIO()
    image.save(output, "PNG")
    return output.getvalue()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["distinct", "same_subject", "same_id"])
async def test_images_run_concurrently_and_share_asset_locks_across_sections(director, monkeypatch, mode):
    from app.services import lesson_scene_director as module

    @asynccontextmanager
    async def session():
        yield None

    monkeypatch.setattr(module, "async_session_factory", session)
    active = peak = calls = 0
    gate = asyncio.Event()
    if mode != "distinct":
        gate.set()

    async def generate(*args, **kwargs):
        nonlocal active, peak, calls
        active += 1
        calls += 1
        peak = max(peak, active)
        if active == 4:
            gate.set()
        try:
            await gate.wait()
            await asyncio.sleep(0)
            return {"url": "https://test.invalid/image", "model": "test"}
        finally:
            active -= 1

    monkeypatch.setattr(module, "resolve_and_call_ai_image", generate)
    monkeypatch.setattr(module, "download_generated_image", AsyncMock(return_value=(image_bytes(), None, None)))
    workers = [director.section_worker(section) for section in director.sections[:2]]
    requests = [AssetRequest(asset_id=f"asset{i}", subject=f"教材中的人物站立并举起手臂，动作{i}") for i in range(4)]
    if mode == "same_subject":
        for request in requests:
            request.subject = "相同人物站立，双手展示相同动作"
    if mode == "same_id":
        for request in requests:
            request.asset_id = "shared_actor"
    async with asyncio.timeout(10):
        results = await asyncio.gather(
            *(workers[i % 2]._generate_one(request) for i, request in enumerate(requests)), return_exceptions=True
        )
    assert active == 0
    expected = 4 if mode == "distinct" else 1
    assert calls == director.draft["image_calls"] == expected
    if mode == "distinct":
        assert peak == 4 and all(isinstance(result, dict) for result in results)
    if mode == "same_subject":
        assert len(director.draft["assets"]) == 4
        assert sum(result["reused"] for result in results) == 3
    if mode == "same_id":
        assert sum(isinstance(result, ValueError) for result in results) == 3


@pytest.mark.asyncio
async def test_checkpoints_serialize_fresh_immutable_snapshots(director, monkeypatch):
    from app.services import lesson_scene_director as module

    entered, release = asyncio.Event(), asyncio.Event()
    stored = []
    active = peak = 0

    class Session:
        async def execute(self, statement):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            self.snapshot = statement.compile().params["visual_draft"]
            if not stored:
                entered.set()
                await release.wait()
            return SimpleNamespace(rowcount=1)

        async def commit(self):
            nonlocal active
            stored.append(copy.deepcopy(self.snapshot))
            active -= 1

    @asynccontextmanager
    async def session():
        yield Session()

    monkeypatch.setattr(module, "async_session_factory", session)
    workers = [director.section_worker(section) for section in director.sections[:2]]
    director.draft["accepted"] = {"s1_scene1": "r1"}
    first = asyncio.create_task(VisualDirector.checkpoint(workers[0], "保存第一节"))
    await entered.wait()
    director.draft["accepted"]["s2_scene1"] = "r2"
    second = asyncio.create_task(VisualDirector.checkpoint(workers[1], "保存第二节"))
    await asyncio.sleep(0)
    release.set()
    await asyncio.gather(first, second)
    assert peak == 1
    assert stored[0]["accepted"] == {"s1_scene1": "r1"}
    assert stored[1]["accepted"] == {"s1_scene1": "r1", "s2_scene1": "r2"}


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel", [False, True])
async def test_failure_or_cancel_joins_other_workers_and_preserves_draft(director, monkeypatch, cancel):
    sibling_started = asyncio.Event()
    running, joined, snapshots, completed = set(), [], [], set()

    async def checkpoint(message):
        snapshots.append(copy.deepcopy(director.draft))

    monkeypatch.setattr(director, "checkpoint", checkpoint)
    publish = AsyncMock()
    monkeypatch.setattr(director, "publish", publish)

    async def run_section(worker, section):
        sid = section["section_id"]
        running.add(sid)
        worker.draft["designs"][sid] = {"status": "repair"}
        try:
            if sid == "s1":
                await sibling_started.wait()
                if not cancel:
                    raise ValueError("section failed")
            else:
                sibling_started.set()
            if cancel:
                await asyncio.Event().wait()
            await asyncio.sleep(0.01)
            completed.add(sid)
        finally:
            await asyncio.sleep(0)
            running.remove(sid)
            joined.append(sid)

    monkeypatch.setattr(VisualDirector, "run_section", run_section)
    task = asyncio.create_task(director.run())
    async with asyncio.timeout(5):
        await sibling_started.wait()
        if cancel:
            task.cancel()
        with pytest.raises(asyncio.CancelledError if cancel else ValueError):
            await task
    assert not running and {"s1", "s2"} <= set(joined)
    assert {"s1", "s2"} <= set(snapshots[-1]["designs"])
    if not cancel:
        assert completed == {"s2", "s3"}
    publish.assert_not_awaited()


@pytest.mark.asyncio
async def test_other_section_progress_does_not_grant_task_budget_resume(director):
    director.workflow_state()
    worker = director.section_worker(director.sections[0])
    calls = 0

    async def run(**kwargs):
        nonlocal calls
        calls += 1
        director.draft["storyboards"]["s2"] = [{"scene_id": "s2_scene1"}]
        director.draft["assets"]["other_actor"] = {"subject": "另一节的素材"}
        raise AgentBudgetExceededError("budget")

    with pytest.raises(AgentBudgetExceededError):
        await worker.run_workflow_task(SimpleNamespace(run=run))
    assert calls == 1


@pytest.mark.asyncio
async def test_missing_material_cache_is_downloaded_once_across_sections(director, monkeypatch):
    from app.services import lesson_scene_director as module

    calls = []

    async def download(key, destination):
        calls.append(key)
        await asyncio.sleep(0)
        Path(destination).write_bytes(b"saved-image")

    monkeypatch.setattr(module, "get_storage_backend", lambda: SimpleNamespace(download=download))
    workers = [director.section_worker(section) for section in director.sections[:2]]
    asset = {"fingerprint": "same-image", "key": "same-key"}
    paths = await asyncio.gather(*(worker._material(asset) for worker in workers))
    assert paths[0] == paths[1] and paths[0].read_bytes() == b"saved-image"
    assert calls == ["same-key"]


@pytest.mark.asyncio
async def test_cancellation_waits_for_thread_backed_scene_writes(director, monkeypatch):
    from app.services import lesson_scene_director as module

    worker = director.section_worker(director.sections[0])
    worker.workflow_state()
    await worker.plan_current_section(PlanScenes(scenes=[{"end_beat_id": "s1_b2", "visual_goal": "解释本节观察流程"}]))
    worker._active_scene_id = "s1_scene1"
    began = asyncio.Event()
    release, finished = threading.Event(), threading.Event()
    loop = asyncio.get_running_loop()

    def compile_scene(folder, *args):
        loop.call_soon_threadsafe(began.set)
        assert release.wait(5)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "write-complete").write_bytes(b"complete")
        finished.set()
        return {}

    monkeypatch.setattr(module, "compile_objects", compile_scene)
    task = asyncio.create_task(
        worker.compose_current(
            DesignScene(objects=[{"kind": "text", "object_id": "label", "text": "观察状态", "cue_id": "s1_b1_q1"}])
        )
    )
    try:
        async with asyncio.timeout(5):
            await began.wait()
            task.cancel()
            await asyncio.sleep(0)
            assert not task.done()
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await task
        assert finished.is_set()
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_parent_cancel_does_not_cancel_sibling_cleanup_twice(director, monkeypatch):
    ready, cleaning, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
    started, joined, workers = set(), [], {}

    async def run_section(worker, section):
        sid = section["section_id"]
        started.add(sid)
        workers[sid] = asyncio.current_task()
        if len(started) == 2:
            ready.set()
        try:
            await asyncio.Event().wait()
        finally:
            if sid == "s2":
                cleaning.set()
                await release.wait()
            joined.append(sid)

    monkeypatch.setattr(VisualDirector, "run_section", run_section)
    task = asyncio.create_task(director.run())
    try:
        async with asyncio.timeout(5):
            await ready.wait()
            task.cancel()
            await cleaning.wait()
            for _ in range(4):
                await asyncio.sleep(0)
            assert workers["s2"].cancelling() == 1
            assert not task.done()
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await task
        assert {"s1", "s2"} <= set(joined)
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
