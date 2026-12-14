"""知识点续聊 HTTP/数据库回归, 保留真实 AgentRunner 和 SDK, 只替换模型传输。"""

import asyncio
import copy
import json
from itertools import pairwise
from types import SimpleNamespace
from uuid import UUID, uuid4

import httpx
import pytest
import pytest_asyncio
from app.core.clock import now
from app.core.database import async_session_factory, engine
from app.core.generation_context import REQUIRES_OPERATION_HEADER
from app.core.security import create_access_token
from app.main import app
from app.models.knowledge_point import KnowledgePoint
from app.models.outline import Outline
from app.models.outline_edit import OutlineEdit
from app.models.user import User
from app.services import outline_edit
from app.services.agent_activity import get_activity, make_activity_key, mark_tool_start
from app.services.model_transport import GenerationTransport
from openai import AsyncOpenAI
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

pytestmark = pytest.mark.asyncio


def stream_response(*deltas: dict) -> httpx.Response:
    chunks = [
        {
            "id": "test-stream",
            "object": "chat.completion.chunk",
            "created": 0,
            "model": "test-model",
            "choices": [{"index": 0, "delta": delta, "finish_reason": None}],
        }
        for delta in deltas
    ]
    body = "".join(f"data: {json.dumps(c, ensure_ascii=False)}\n\n" for c in chunks)
    return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body + "data: [DONE]\n\n")


def tool_response(name: str, params: dict) -> httpx.Response:
    return stream_response(
        {
            "tool_calls": [
                {
                    "index": 0,
                    "id": "save-call",
                    "type": "function",
                    "function": {
                        "name": name,
                        "arguments": json.dumps(params, ensure_ascii=False),
                    },
                }
            ]
        }
    )


@pytest_asyncio.fixture
async def upstream(monkeypatch):
    stub = SimpleNamespace(requests=[], handler=lambda _: stream_response({"content": "可以，继续说说你的想法。"}))

    async def handle(request):
        stub.requests.append(json.loads(request.content))
        result = stub.handler(request)
        return await result if asyncio.iscoroutine(result) else result

    async with AsyncOpenAI(
        api_key="test-key",
        base_url="https://model.test/v1",
        http_client=httpx.AsyncClient(transport=GenerationTransport(inner=httpx.MockTransport(handle))),
    ) as sdk:

        async def resolve(**kwargs):
            return SimpleNamespace(
                client=sdk.with_options(default_headers={REQUIRES_OPERATION_HEADER: str(kwargs["user_id"])}),
                model="test-model",
                enable_thinking=False,
                temperature=0.5,
            )

        monkeypatch.setattr(outline_edit, "resolve_ai_call", resolve)
        yield stub


@pytest_asyncio.fixture
async def env(upstream):
    uid, outsider_id, oid = uuid4(), uuid4(), uuid4()
    async with async_session_factory() as db:
        db.add_all(
            [
                User(
                    password_hash="disabled-test-account", id=k, username=f"edit_chat_{k.hex[:12]}", nickname="续聊测试"
                )
                for k in (uid, outsider_id)
            ]
        )
        await db.flush()
        outline = Outline(
            id=oid,
            user_id=uid,
            domain="Linux 性能优化",
            depth_type="basic",
            chapters_json=[{"title": "性能", "description": "", "children": []}],
        )
        db.add(outline)
        await db.flush()
        kps = [
            KnowledgePoint(
                id=uuid4(),
                outline_id=oid,
                chapter_index=0,
                order_index=i,
                title=title,
                description=title,
                question_context={},
                removed_at=now() if i == 2 else None,
            )
            for i, title in enumerate(["进程调度", "PMU", "NUMA"])
        ]
        db.add_all(kps)
        await db.commit()
        removed_id = str(kps[2].id)
    path = f"/api/v1/outlines/{oid}/knowledge-points/edit"
    headers = {"Authorization": f"Bearer {create_access_token({'sub': str(uid)})}"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test", headers=headers) as c:
        initial = await c.get(path)
        assert initial.status_code == 200, initial.text
        edit_id = UUID(initial.json()["conversation"]["draft"]["id"])
        try:
            yield SimpleNamespace(
                client=c,
                path=path,
                outline_id=oid,
                user_id=uid,
                outsider_id=outsider_id,
                edit_id=edit_id,
                removed_id=removed_id,
                initial=initial.json(),
            )
        finally:
            assert edit_id not in outline_edit._active_chat_turns
            async with async_session_factory() as db:
                await db.execute(delete(OutlineEdit).where(OutlineEdit.outline_id == oid))
                await db.execute(delete(KnowledgePoint).where(KnowledgePoint.outline_id == oid))
                await db.execute(delete(Outline).where(Outline.id == oid))
                await db.execute(delete(User).where(User.id.in_([uid, outsider_id])))
                await db.commit()
            await engine.dispose()


async def send(env, revision=0):
    return await env.client.post(
        f"{env.path}/chat", json={"request_id": str(uuid4()), "revision": revision, "message": "去掉 PMU 相关知识点"}
    )


async def test_streamed_tool_arguments_stage_changes_and_persist_complete_reply(env, upstream):
    chapters = copy.deepcopy(env.initial["chapters"])
    chapters[0]["knowledge_points"].pop()
    arguments = json.dumps({"knowledge_point_ids": [env.initial["chapters"][0]["knowledge_points"][-1]["id"]]})

    def respond(_request):
        if len(upstream.requests) > 1:
            return stream_response({"content": "已移除 PMU，"}, {"content": "保存后生效。"})
        return stream_response(
            {
                "tool_calls": [
                    {
                        "index": 0,
                        "id": "call-edit",
                        "type": "function",
                        "function": {
                            "name": "delete_knowledge_points",
                            "arguments": arguments[:30],
                        },
                    }
                ]
            },
            {"tool_calls": [{"index": 0, "function": {"arguments": arguments[30:]}}]},
        )

    upstream.handler = respond
    response = await send(env)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["revision"] == 2 and result["chat_pending"] is False
    assert result["chapters"] == chapters
    assert result["changes"]["removed"] == ["PMU"]
    assert [m["role"] for m in result["messages"]] == ["user", "ai"]
    assert "已从方案移除：「PMU」" in result["messages"][-1]["content"]
    assert "当前共1个知识点" in result["messages"][-1]["content"]
    assert "尚未保存" in result["messages"][-1]["content"]
    assert result["messages"][-1]["card"] == "outline"
    assert len(upstream.requests) == 2
    assert all(r["stream"] is True and "enable_thinking" not in r for r in upstream.requests)
    assert upstream.requests[1]["messages"][-1]["role"] == "tool"
    # 独立请求读到同一结果; 正式知识点未被模型工具直接修改。
    assert (await env.client.get(env.path)).json() == result
    async with async_session_factory() as db:
        active = (
            (
                await db.execute(
                    select(KnowledgePoint).where(
                        KnowledgePoint.outline_id == env.outline_id, KnowledgePoint.removed_at.is_(None)
                    )
                )
            )
            .scalars()
            .all()
        )
        assert {k.title for k in active} == {"进程调度", "PMU"}


@pytest.mark.parametrize("creation_history", [False, True])
async def test_missing_confirm_tool_is_recovered_on_chat_and_reopen_without_saving(env, upstream, creation_history):
    # 复现线上：替换完成后只输出普通回复，最后让用户点击保存却漏调确认工具。
    if creation_history:
        async with async_session_factory() as db:
            edit = await db.get(OutlineEdit, env.edit_id)
            edit.history = [{"role": "ai", "content": "目标已创建", "card": "confirm"}]
            await db.commit()
    old = env.initial["chapters"][0]["knowledge_points"][0]
    args = {
        "id": old["id"],
        "replace_content": True,
        "title": "G1 碎片化诊断",
        "description": "分析 G1 Region 碎片和大对象分配问题。",
        "core_concepts": ["Region 碎片化"],
        "key_terms": ["Humongous"],
        "common_misconceptions": ["空闲内存充足就不会分配失败"],
    }
    upstream.handler = lambda _: (
        tool_response("save_knowledge_point", args)
        if len(upstream.requests) == 1
        else stream_response({"content": "已替换知识点，请点击保存修改。"})
    )
    response = await send(env)
    assert response.status_code == 200, response.text
    result = response.json()
    card = result["conversation"]["messages"][-1]
    assert card["meta"] == {"card": "confirm", "purpose": "edit", "readonly": False}
    assert result["changes"]["removed"] == [old["title"]]
    assert result["changes"]["added"] == [args["title"]]
    assert (await env.client.get(env.path)).json() == result
    assert result["messages"][-1]["card"] == "outline"

    upstream.handler = lambda _: stream_response({"content": "现在可以点击保存修改。"})
    followup = await env.client.post(
        f"{env.path}/chat", json={"request_id": str(uuid4()), "revision": result["revision"], "message": "没有了"}
    )
    assert followup.status_code == 200, followup.text
    ready = followup.json()
    assert ready["conversation"]["messages"][-1]["meta"]["card"] == "confirm"
    async with async_session_factory() as db:
        assert (await db.get(Outline, env.outline_id)).revision == 0
        assert (await db.get(KnowledgePoint, UUID(old["id"]))).removed_at is None
    saved = await env.client.post(
        f"{env.path}/commit", json={"revision": ready["revision"], "base_revision": ready["base_revision"]}
    )
    assert saved.status_code == 200, saved.text
    assert not any(
        m["meta"].get("card") == "confirm" and not m["meta"].get("readonly")
        for m in saved.json()["conversation"]["messages"]
    )
    async with async_session_factory() as db:
        assert (await db.get(KnowledgePoint, UUID(old["id"]))).removed_at is not None
        point = next(k for k in saved.json()["chapters"][0]["knowledge_points"] if k["title"] == args["title"])
        stored = await db.get(KnowledgePoint, UUID(point["id"]))
        assert stored.question_context["key_terms"] == args["key_terms"]
        assert stored.question_context["common_misconceptions"] == args["common_misconceptions"]


async def test_no_pending_changes_do_not_offer_save(env, upstream):
    response = await send(env)
    assert response.status_code == 200, response.text
    assert not any(m["meta"].get("card") == "confirm" for m in response.json()["conversation"]["messages"])


async def test_save_add_update_and_commit_with_only_local_content_tools(env, upstream):
    args = {
        "chapter_number": 1,
        "title": "内存管理",
        "description": "理解虚拟内存与物理内存的映射。",
        "core_concepts": ["虚拟内存", "地址映射"],
        "key_terms": ["虚拟地址", "页表"],
        "common_misconceptions": ["虚拟地址就是物理地址"],
    }

    def add(_request):
        request = upstream.requests[-1]
        tools = {tool["function"]["name"]: tool["function"] for tool in request["tools"]}
        assert set(tools) == {
            "get_learning_preferences",
            "save_learning_preferences",
            "set_daily_minutes",
            "save_knowledge_point",
            "delete_knowledge_points",
            "read_learning_material",
            "get_file_digest",
            "read_file_section",
            "offer_final_confirm",
            "web_search",
            "web_fetch",
        }
        assert "chapters" not in tools["save_knowledge_point"]["parameters"]["properties"]
        if request["messages"][-1]["role"] == "tool":
            return stream_response({"content": "已加入调整方案，保存后生效。"})
        return tool_response("save_knowledge_point", args)

    upstream.handler = add
    response = await send(env)
    assert response.status_code == 200, response.text
    draft = response.json()
    new_id = draft["chapters"][0]["knowledge_points"][-1]["id"]
    assert draft["changes"]["added"] == ["内存管理"]
    async with async_session_factory() as db:
        assert await db.get(KnowledgePoint, UUID(new_id)) is None

    def update(_request):
        if upstream.requests[-1]["messages"][-1]["role"] == "tool":
            return stream_response({"content": "已润色标题。"})
        return tool_response("save_knowledge_point", {"id": new_id, "title": "虚拟内存映射"})

    upstream.handler = update
    response = await send(env, revision=2)
    assert response.status_code == 200, response.text
    changed = response.json()
    kp = changed["chapters"][0]["knowledge_points"][-1]
    assert kp["id"] == new_id and kp["title"] == "虚拟内存映射"
    assert kp["description"] == args["description"]
    assert kp["question_context"]["core_concepts"] == args["core_concepts"]
    assert changed["chapters"][0]["knowledge_points"][:-1] == env.initial["chapters"][0]["knowledge_points"]
    saved = await env.client.post(f"{env.path}/commit", json={"revision": changed["revision"], "base_revision": 0})
    assert saved.status_code == 200, saved.text
    assert saved.json()["messages"] == []
    async with async_session_factory() as db:
        actual = await db.get(KnowledgePoint, UUID(new_id))
        assert actual.title == "虚拟内存映射" and actual.has_answer_records is False
        assert actual.question_context["core_concepts"] == args["core_concepts"]


async def test_ai_sees_and_moves_to_displayed_chapter_three_and_first_position(env, upstream):
    async with async_session_factory() as db:
        edit = await db.get(OutlineEdit, env.edit_id)
        edit.chapters = [
            *edit.chapters,
            {"title": "第二章", "description": "", "knowledge_points": []},
            {"title": "GC 调优", "description": "", "knowledge_points": []},
        ]
        await db.commit()
    kid = env.initial["chapters"][0]["knowledge_points"][0]["id"]

    def respond(_request):
        request = upstream.requests[-1]
        if request["messages"][-1]["role"] == "tool":
            result = json.loads(request["messages"][-1]["content"])
            assert result["chapter_number"] == 3 and result["position"] == 1
            assert "chapter_index" not in result and "order_index" not in result
            return stream_response({"content": "已移到第 3 章的第 1 个位置。"})
        system = request["messages"][0]["content"]
        context = json.loads(system.split("\n", 1)[1])
        assert [c["chapter_number"] for c in context["chapters"]] == [1, 2, 3]
        assert context["chapters"][2]["title"] == "GC 调优"
        assert context["chapters"][0]["knowledge_points"][0]["position"] == 1
        assert "chapter_index" not in system and "order_index" not in system
        tool = next(t["function"] for t in request["tools"] if t["function"]["name"] == "save_knowledge_point")
        props = tool["parameters"]["properties"]
        assert "chapter_index" not in props and "order_index" not in props
        assert props["chapter_number"]["minimum"] == props["position"]["minimum"] == 1
        return tool_response("save_knowledge_point", {"id": kid, "chapter_number": 3, "position": 1})

    upstream.handler = respond
    response = await send(env)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["chapters"][2]["knowledge_points"][0]["id"] == kid
    saved = await env.client.post(f"{env.path}/commit", json={"revision": result["revision"], "base_revision": 0})
    assert saved.status_code == 200, saved.text
    async with async_session_factory() as db:
        stored = await db.get(KnowledgePoint, UUID(kid))
        assert stored.chapter_index == 2 and stored.order_index == 0


@pytest.mark.parametrize("substantive", [False, True], ids=["wording", "new_learning_content"])
async def test_save_existing_preserves_learning_or_replaces_identity_on_commit(env, upstream, substantive):
    from app.models.learning import KpMemoryState
    from app.services.learning import ensure_spec

    kid = UUID(env.initial["chapters"][0]["knowledge_points"][0]["id"])
    async with async_session_factory() as db:
        original = await db.get(KnowledgePoint, kid)
        spec = await ensure_spec(db, original, "basic")
        memory = KpMemoryState(
            user_id=env.user_id,
            kp_id=kid,
            spec_version=spec.version,
            algorithm_version="saved-history",
            card={"retained": 20},
            evidence={},
            stage="stable",
        )
        db.add(memory)
        await db.commit()
        memory_id, old_version = memory.id, spec.version
    args = {"id": str(kid), "title": "进程调度的原理"}
    if substantive:
        args.update(
            description="学习新的内存管理范围。",
            core_concepts=["页面回收"],
            key_terms=["回收页"],
            common_misconceptions=["页面回收总会释放物理内存"],
            replace_content=True,
        )

    def respond(_request):
        if upstream.requests[-1]["messages"][-1]["role"] == "tool":
            return stream_response({"content": "请查看调整后的知识点。"})
        return tool_response("save_knowledge_point", args)

    upstream.handler = respond
    response = await send(env)
    assert response.status_code == 200, response.text
    draft = response.json()
    result_id = UUID(draft["chapters"][0]["knowledge_points"][0]["id"])
    tool_result = json.loads(upstream.requests[-1]["messages"][-1]["content"])
    assert (result_id != kid) is substantive
    if substantive:
        assert tool_result["replaced_id"] == str(kid) and tool_result["requires_learning"] is True
        assert draft["changes"]["added"] == [args["title"]]
        assert draft["changes"]["removed"] == ["进程调度"]
    saved = await env.client.post(f"{env.path}/commit", json={"revision": 2, "base_revision": 0})
    assert saved.status_code == 200, saved.text
    async with async_session_factory() as db:
        original = await db.get(KnowledgePoint, kid)
        assert (original.removed_at is not None) is substantive
        retained = await db.get(KpMemoryState, memory_id)
        assert retained.card == {"retained": 20} and retained.stage == "stable"
        assert retained.spec_version == old_version
        if substantive:
            assert not (await db.execute(select(KpMemoryState).where(KpMemoryState.kp_id == result_id))).scalars().all()
        else:
            assert (await ensure_spec(db, original, "basic")).version == old_version


@pytest.mark.parametrize(
    "failure",
    [
        "schema",
        "foreign_id",
        "incomplete_replacement",
        "missing_terms_add",
        "missing_terms_replace",
        "missing_terms_inferred",
    ],
)
async def test_delete_then_failed_save_rolls_back_entire_proposal(env, upstream, failure):
    kid = env.initial["chapters"][0]["knowledge_points"][1]["id"]
    bad_save = {
        "schema": {"chapter_number": 1, "title": "缺少内容"},
        "foreign_id": {"id": str(uuid4()), "title": "外部点"},
        "incomplete_replacement": {
            "id": env.initial["chapters"][0]["knowledge_points"][0]["id"],
            "title": "新范围",
            "replace_content": True,
        },
        **{
            key: {
                "chapter_number": 1,
                "title": "新范围",
                "description": "新的学习内容",
                "core_concepts": ["新的概念"],
                **(
                    {"id": env.initial["chapters"][0]["knowledge_points"][0]["id"]}
                    if key != "missing_terms_add"
                    else {}
                ),
                "replace_content": key == "missing_terms_replace",
            }
            for key in ("missing_terms_add", "missing_terms_replace", "missing_terms_inferred")
        },
    }[failure]

    def respond(_request):
        if len(upstream.requests) == 1:
            return tool_response("delete_knowledge_points", {"knowledge_point_ids": [kid]})
        return tool_response("save_knowledge_point", bad_save)

    upstream.handler = respond
    response = await send(env)
    assert response.status_code == 502, response.text
    saved = (await env.client.get(env.path)).json()
    assert saved["chapters"] == env.initial["chapters"]
    assert saved["revision"] == 1 and saved["chat_pending"] is False
    assert [m["role"] for m in saved["messages"]] == ["user"]
    assert len(upstream.requests) == 4


async def test_tool_feedback_guides_complete_replacement_after_error_without_losing_staged_delete(env, upstream):
    original, removed = env.initial["chapters"][0]["knowledge_points"]
    replacement = {
        "id": original["id"],
        "replace_content": True,
        "title": "内存回收",
        "description": "理解页面回收机制",
        "core_concepts": ["页面回收"],
        "key_terms": ["LRU"],
        "common_misconceptions": ["回收总能立即释放物理内存"],
    }

    def respond(_request):
        step = len(upstream.requests)
        if step == 1:
            return tool_response("delete_knowledge_points", {"knowledge_point_ids": [removed["id"]]})
        result = json.loads(upstream.requests[-1]["messages"][-1]["content"])
        assert result["persisted"] is False
        if step == 2:
            assert result["status"] == "staged" and result["operation"] == "removed"
            assert result["requires_user_save"] is True and "offer_final_confirm" in result["next_action"]
            return tool_response("save_knowledge_point", {k: v for k, v in replacement.items() if k != "key_terms"})
        if step == 3:
            assert result["status"] == "rejected" and result["applied"] is False
            assert "key_terms" in result["error"]
            assert "replace_content=true" in result["call_patterns"]["replace"]
            assert "重试同一工具" in result["next_action"]
            return tool_response("save_knowledge_point", replacement)
        if step == 4:
            assert result["operation"] == "replaced" and result["replaced_id"] == original["id"]
            assert result["requires_learning"] is True
            return tool_response("offer_final_confirm", {})
        assert result["status"] == "confirmation_ready"
        return stream_response({"content": "调整方案已准备好，请点击保存修改。"})

    upstream.handler = respond
    response = await send(env)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["changes"]["added"] == [replacement["title"]]
    assert set(result["changes"]["removed"]) == {original["title"], removed["title"]}
    assert result["messages"][-1]["card"] == "confirm"
    assert len(upstream.requests) == 5
    async with async_session_factory() as db:
        assert (await db.get(Outline, env.outline_id)).revision == 0
        assert (await db.get(KnowledgePoint, UUID(original["id"]))).removed_at is None


async def test_uncorrected_tool_error_cannot_be_hidden_by_final_reply(env, upstream):
    removed = env.initial["chapters"][0]["knowledge_points"][1]

    def respond(_request):
        if len(upstream.requests) == 1:
            return tool_response("delete_knowledge_points", {"knowledge_point_ids": [removed["id"]]})
        if len(upstream.requests) == 2:
            return tool_response("save_knowledge_point", {"chapter_number": 1, "title": "缺少内容"})
        return stream_response({"content": "已经修改好了。"})

    upstream.handler = respond
    response = await send(env)
    assert response.status_code == 502, response.text
    saved = (await env.client.get(env.path)).json()
    assert saved["chapters"] == env.initial["chapters"]
    assert [m["role"] for m in saved["messages"]] == ["user"]


async def test_save_can_restore_owned_removed_point_without_allocating_another_id(env, upstream):
    def respond(_request):
        if upstream.requests[-1]["messages"][-1]["role"] == "tool":
            return stream_response({"content": "已加入恢复方案。"})
        return tool_response("save_knowledge_point", {"id": env.removed_id})

    upstream.handler = respond
    response = await send(env)
    assert response.status_code == 200, response.text
    assert response.json()["changes"]["restored"] == ["NUMA"]
    assert response.json()["chapters"][0]["knowledge_points"][-1]["id"] == env.removed_id


async def test_delete_first_point_summary_does_not_mark_shifted_point_as_modified(env, upstream):
    first, remaining = env.initial["chapters"][0]["knowledge_points"]

    def respond(_request):
        if upstream.requests[-1]["messages"][-1]["role"] == "tool":
            return stream_response({"content": "已移除第一个知识点，其他内容保留。"})
        return tool_response("delete_knowledge_points", {"knowledge_point_ids": [first["id"]]})

    upstream.handler = respond
    response = await send(env)
    assert response.status_code == 200, response.text
    expected = {"added": [], "removed": [first["title"]], "restored": [], "modified": []}
    assert response.json()["changes"] == expected
    assert response.json()["chapters"][0]["knowledge_points"] == [remaining]
    refreshed = (await env.client.get(env.path)).json()
    assert refreshed["changes"] == expected
    assert refreshed["chapters"][0]["knowledge_points"] == [remaining]


async def test_remove_by_id_preserves_remaining_content_without_rewriting_full_chapters(env, upstream):
    removed_id = env.initial["chapters"][0]["knowledge_points"][1]["id"]

    def respond(_request):
        if len(upstream.requests) > 1:
            return stream_response({"content": "已移除 PMU，保存后生效。"})
        return stream_response(
            {
                "tool_calls": [
                    {
                        "index": 0,
                        "id": "remove-call",
                        "type": "function",
                        "function": {
                            "name": "delete_knowledge_points",
                            "arguments": json.dumps({"knowledge_point_ids": [removed_id, removed_id]}),
                        },
                    }
                ]
            }
        )

    upstream.handler = respond
    response = await send(env)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["chapters"][0]["knowledge_points"] == env.initial["chapters"][0]["knowledge_points"][:1]
    assert result["changes"]["removed"] == ["PMU"]
    assert result["messages"][-1]["card"] == "outline"
    tool_result = json.loads(upstream.requests[1]["messages"][-1]["content"])
    assert tool_result["removed"] == ["PMU"] and tool_result["remaining_count"] == 1
    assert tool_result["status"] == "staged" and tool_result["persisted"] is False
    assert tool_result["requires_user_save"] is True and tool_result["learning_history_preserved"] is True
    async with async_session_factory() as db:
        kp = await db.get(KnowledgePoint, UUID(removed_id))
        assert kp.removed_at is None


@pytest.mark.parametrize("selection", ["unknown", "already_removed", "all", "empty"])
async def test_remove_tool_rejects_invalid_selection_and_never_modifies_proposal(env, upstream, selection):
    choices = {
        "unknown": [str(uuid4())],
        "already_removed": [env.removed_id],
        "all": [k["id"] for k in env.initial["chapters"][0]["knowledge_points"]],
        "empty": [],
    }

    def respond(_request):
        if len(upstream.requests) > 1:
            return stream_response({"content": "请核对要移除的知识点。"})
        return stream_response(
            {
                "tool_calls": [
                    {
                        "index": 0,
                        "id": "invalid-remove",
                        "type": "function",
                        "function": {
                            "name": "delete_knowledge_points",
                            "arguments": json.dumps({"knowledge_point_ids": choices[selection]}),
                        },
                    }
                ]
            }
        )

    upstream.handler = respond
    response = await send(env)
    assert response.status_code == 502, response.text
    result = (await env.client.get(env.path)).json()
    assert result["chapters"] == env.initial["chapters"]
    assert all(not items for items in result["changes"].values())
    assert [m["role"] for m in result["messages"]] == ["user"]
    assert len(upstream.requests) == 2
    feedback = json.loads(upstream.requests[1]["messages"][-1]["content"])
    assert feedback["status"] == "rejected" and feedback["applied"] is False
    assert "knowledge_point_ids" in feedback["call_patterns"]["remove"]


async def test_failed_reply_after_remove_tool_does_not_save_partial_proposal(env, upstream):
    removed_id = env.initial["chapters"][0]["knowledge_points"][1]["id"]

    def respond(_request):
        if len(upstream.requests) > 1:
            return stream_response()
        return stream_response(
            {
                "tool_calls": [
                    {
                        "index": 0,
                        "id": "remove-before-failure",
                        "type": "function",
                        "function": {
                            "name": "delete_knowledge_points",
                            "arguments": json.dumps({"knowledge_point_ids": [removed_id]}),
                        },
                    }
                ]
            }
        )

    upstream.handler = respond
    response = await send(env)
    assert response.status_code == 502, response.text
    saved = (await env.client.get(env.path)).json()
    assert saved["chapters"] == env.initial["chapters"]
    assert saved["chat_pending"] is False and saved["revision"] == 1
    assert [m["role"] for m in saved["messages"]] == ["user"]


@pytest.mark.parametrize("failed_turns", [1, 2])
async def test_new_message_after_failed_turns_has_explicit_model_context_boundary(env, upstream, failed_turns):
    upstream.handler = lambda _: stream_response()
    for revision in range(failed_turns):
        assert (await send(env, revision=revision)).status_code == 502

    def greet(_request):
        messages = upstream.requests[-1]["messages"]
        assert messages[-1] == {"role": "user", "content": "hi"}
        assert messages[-2]["role"] == "assistant"
        assert "上一轮处理未完成" in messages[-2]["content"]
        assert not any(a["role"] == b["role"] == "user" for a, b in pairwise(messages))
        return stream_response({"content": "你好，请告诉我你的想法。"})

    upstream.handler = greet
    response = await env.client.post(
        f"{env.path}/chat", json={"request_id": str(uuid4()), "revision": failed_turns, "message": "hi"}
    )
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["chapters"] == env.initial["chapters"]
    assert [m["role"] for m in result["messages"]] == ["user"] * (failed_turns + 1) + ["ai"]
    assert result["messages"][-1]["content"] == "你好，请告诉我你的想法。"
    # 上下文补充只说明回合失败, 不向用户展示一条伪造的历史回复。
    assert all("上一轮处理未完成" not in m["content"] for m in result["conversation"]["messages"])


@pytest.mark.parametrize("failure", ["read_timeout", "server_error", "empty"])
async def test_model_failures_keep_message_release_pending_and_allow_next_turn(env, upstream, failure):
    def fail(request):
        if failure == "read_timeout":
            raise httpx.ReadTimeout("stalled", request=request)
        if failure == "server_error":
            return httpx.Response(500, json={"error": {"message": "unavailable"}})
        return stream_response()

    upstream.handler = fail
    response = await send(env)
    assert response.status_code == 502, response.text
    assert "消息已保留" in response.json()["detail"]
    # AgentRunner 最多重试一次, 不叠加 SDK 默认的两次重试。
    assert len(upstream.requests) == (1 if failure == "empty" else 2)
    saved = (await env.client.get(env.path)).json()
    assert saved["chat_pending"] is False and saved["revision"] == 1
    assert len(saved["messages"]) == 1 and saved["messages"][0]["role"] == "user"
    assert saved["chapters"] == env.initial["chapters"]
    upstream.handler = lambda _: stream_response({"content": "已收到。"})
    recovered = await send(env, revision=1)
    assert recovered.status_code == 200, recovered.text
    assert recovered.json()["revision"] == 3
    assert [m["role"] for m in recovered.json()["messages"]] == ["user", "user", "ai"]


async def test_transient_model_failure_retries_without_duplicate_user_message(env, upstream):
    def respond(request):
        if len(upstream.requests) == 1:
            raise httpx.ReadTimeout("transient", request=request)
        return stream_response({"content": "已恢复回复。"})

    upstream.handler = respond
    response = await send(env)
    assert response.status_code == 200, response.text
    assert len(upstream.requests) == 2
    result = response.json()
    assert result["revision"] == 2 and result["chat_pending"] is False
    assert [m["role"] for m in result["messages"]] == ["user", "ai"]


async def test_midstream_failure_discards_partial_reply_and_unfinished_tool_turn(env, upstream):
    chapters = copy.deepcopy(env.initial["chapters"])
    chapters[0]["knowledge_points"].pop()
    partial = stream_response(
        {"content": "不应出现在最终回复的半截内容"},
        {
            "tool_calls": [
                {
                    "index": 0,
                    "id": "unfinished-call",
                    "type": "function",
                    "function": {
                        "name": "delete_knowledge_points",
                        "arguments": json.dumps(
                            {"knowledge_point_ids": [env.initial["chapters"][0]["knowledge_points"][-1]["id"]]}
                        ),
                    },
                }
            ]
        },
    ).content.replace(b"data: [DONE]\n\n", b"")

    class BrokenStream(httpx.AsyncByteStream):
        closed = False

        async def __aiter__(self):
            yield partial
            raise httpx.ReadError("connection lost after partial tool response")

        async def aclose(self):
            self.closed = True

    broken = BrokenStream()

    def respond(_request):
        if len(upstream.requests) == 1:
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=broken)
        return stream_response({"content": "重新生成的完整回复。"})

    upstream.handler = respond
    response = await send(env)
    assert response.status_code == 200, response.text
    assert broken.closed and len(upstream.requests) == 2
    result = response.json()
    assert result["chapters"] == env.initial["chapters"]
    assert result["messages"][-1]["content"] == "重新生成的完整回复。"
    assert "card" not in result["messages"][-1]
    assert all(not items for items in result["changes"].values())


@pytest.mark.parametrize("fail_revision", [1, 2], ids=["user_commit", "reply_commit"])
async def test_database_commit_failure_releases_guard_even_when_orm_attributes_expire(
    env, upstream, monkeypatch, fail_revision
):
    commit = AsyncSession.commit
    injected = False

    async def fail_commit(db):
        nonlocal injected
        if not injected and any(
            isinstance(row, OutlineEdit) and row.id == env.edit_id and row.revision == fail_revision
            for row in db.identity_map.values()
        ):
            injected = True
            # 真实唯一约束冲突: flush 失败会令 ORM 属性失效, 不是简单抛异常的替身。
            db.add(
                User(
                    password_hash="disabled-test-account",
                    username=f"edit_chat_{env.user_id.hex[:12]}",
                    nickname="重复用户名",
                )
            )
        await commit(db)

    monkeypatch.setattr(AsyncSession, "commit", fail_commit)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
        base_url="http://test",
        headers=env.client.headers,
    ) as c:
        response = await c.post(
            f"{env.path}/chat", json={"request_id": str(uuid4()), "revision": 0, "message": "数据库提交故障测试"}
        )
    assert response.status_code == 500, response.text
    assert injected and env.edit_id not in outline_edit._active_chat_turns
    saved = (await env.client.get(env.path)).json()
    revision = fail_revision - 1
    assert saved["chat_pending"] is False and saved["revision"] == revision
    assert len(saved["messages"]) == revision
    assert saved["chapters"] == env.initial["chapters"]
    assert len(upstream.requests) == revision
    # 故障事务回滚后, 新请求不被遗留的进程内护栏挡住。
    assert (await send(env, revision=revision)).status_code == 200


@pytest.mark.parametrize("cancel", [False, True], ids=["wall_timeout", "request_cancelled"])
async def test_entire_turn_timeout_or_cancellation_keeps_message_and_clears_activity(
    env, upstream, monkeypatch, cancel
):
    entered = asyncio.Event()
    key = make_activity_key("outline_edit", env.edit_id)

    async def hang(_request):
        mark_tool_start(key, "web_search")
        entered.set()
        await asyncio.Event().wait()

    upstream.handler = hang
    if not cancel:
        deadline = asyncio.timeout(None)

        async def wait_for_turn(awaitable, _seconds):
            async with deadline:
                return await awaitable

        monkeypatch.setattr(outline_edit, "asyncio", SimpleNamespace(wait_for=wait_for_turn))
    task = asyncio.create_task(send(env))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        if cancel:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            # Arm the real timeout after the model request starts, independent of SDK and database setup time.
            deadline.reschedule(asyncio.get_running_loop().time())
            response = await asyncio.wait_for(task, 5)
            assert response.status_code == 504, response.text
            assert "消息已保留" in response.json()["detail"]
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    saved = (await env.client.get(env.path)).json()
    assert saved["chat_pending"] is False and saved["revision"] == 1
    assert len(saved["messages"]) == 1
    assert get_activity(key) is None


async def test_pending_turn_is_readable_and_blocks_conflicting_mutations_without_duplicate_message(env, upstream):
    entered, release = asyncio.Event(), asyncio.Event()

    async def hang(_request):
        entered.set()
        await release.wait()
        return stream_response({"content": "调整建议已收到。"})

    upstream.handler = hang
    task = asyncio.create_task(send(env))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        current_response = await asyncio.wait_for(env.client.get(env.path), 2)
        assert current_response.status_code == 200
        current = current_response.json()
        assert current["chat_pending"] is True and current["revision"] == 1
        assert len(current["messages"]) == 1
        operations = [
            ("chat", {"revision": 0, "message": "旧请求重试"}),
            ("chat", {"revision": 1, "message": "另一轮对话"}),
            ("restore", {"revision": 1, "kp_id": env.removed_id}),
            ("discard", {"revision": 1, "base_revision": 0}),
            ("commit", {"revision": 1, "base_revision": 0}),
        ]
        for operation, body in operations:
            rejected = await asyncio.wait_for(env.client.post(f"{env.path}/{operation}", json=body), 2)
            assert rejected.status_code == 409, (operation, rejected.text)
        assert len(upstream.requests) == 1
    finally:
        release.set()
        response = await asyncio.wait_for(task, 2)
    assert response.status_code == 200, response.text
    saved = (await env.client.get(env.path)).json()
    assert saved["chat_pending"] is False and saved["revision"] == 2
    assert [m["role"] for m in saved["messages"]] == ["user", "ai"]


async def test_stale_chat_cannot_append_or_invoke_model_after_completed_turn(env, upstream):
    assert (await send(env)).status_code == 200
    before = (await env.client.get(env.path)).json()
    response = await send(env, revision=0)
    assert response.status_code == 409
    assert len(upstream.requests) == 1
    assert (await env.client.get(env.path)).json() == before


@pytest.mark.parametrize("authenticated", [False, True], ids=["anonymous", "other_owner"])
async def test_chat_and_poll_require_ownership(env, upstream, authenticated):
    headers = {}
    if authenticated:
        headers["Authorization"] = f"Bearer {create_access_token({'sub': str(env.outsider_id)})}"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test", headers=headers) as c:
        for suffix in ["", "/agent-activity", "/chat"]:
            if suffix == "/chat":
                response = await c.post(
                    env.path + suffix, json={"request_id": str(uuid4()), "revision": 0, "message": "修改"}
                )
            else:
                response = await c.get(env.path + suffix)
            assert response.status_code == (404 if authenticated else 401), response.text
    assert not upstream.requests
    assert (await env.client.get(env.path)).json() == env.initial


@pytest_asyncio.fixture
async def goal_plan(env):
    from app.core.clock import today
    from app.models.plan import Plan
    from app.models.session import Session

    kp_id = env.initial["chapters"][0]["knowledge_points"][0]["id"]
    async with async_session_factory() as db:
        plan = Plan(
            id=uuid4(),
            user_id=env.user_id,
            outline_id=env.outline_id,
            daily_minutes=15,
            total_questions=1,
            status="active",
            daily_schedule={
                "date": today().isoformat(),
                "queue": [kp_id],
                "answered_before": 0,
                "new_kp_ids": [kp_id],
                "pace_seconds": 60,
                "flexible_from": 1,
            },
        )
        db.add(plan)
        await db.commit()
        plan_id = plan.id
    try:
        yield plan_id
    finally:
        async with async_session_factory() as db:
            await db.execute(delete(Session).where(Session.plan_id == plan_id))
            await db.execute(delete(Plan).where(Plan.id == plan_id))
            await db.commit()


@pytest.mark.parametrize("clear", [False, True])
async def test_goal_preferences_save_during_learning_preserves_queue_and_source_notes(env, upstream, goal_plan, clear):
    from app.models.plan import Plan
    from app.models.session import Session
    from app.services.learning_preferences import build_preference_block

    kp_id = env.initial["chapters"][0]["knowledge_points"][0]["id"]
    async with async_session_factory() as db:
        outline = await db.get(Outline, env.outline_id)
        outline.learning_preferences = {
            "ai_notes": ["以官方文档为准"],
            "file_notes": ["用户上传的讲义"],
            "style_tags": ["简洁"],
            "style_note": None,
            "general_notes": ["多用实际案例"],
        }
        db.add(Session(user_id=env.user_id, plan_id=goal_plan, status="in_progress", kp_queue=[kp_id]))
        before_queue = copy.deepcopy((await db.get(Plan, goal_plan)).daily_schedule)
        await db.commit()
    prefs = {"style_tags": [], "style_note": None, "general_notes": [] if clear else ["多用财务案例"]}

    def respond(_request):
        if len(upstream.requests) == 1:
            return tool_response("get_learning_preferences", {})
        if len(upstream.requests) == 2:
            assert "多用实际案例" in upstream.requests[-1]["messages"][-1]["content"]
            return tool_response("save_learning_preferences", prefs)
        return stream_response({"content": "好的。"})

    upstream.handler = respond
    response = await env.client.post(
        f"{env.path}/chat",
        json={"request_id": str(uuid4()), "revision": 0, "message": "清空本目标偏好" if clear else "以后多用财务案例"},
    )
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["conversation"]["draft"]["preferences"] == prefs
    assert result["chapters"] == env.initial["chapters"]
    assert all(not changes for changes in result["changes"].values())
    assert ("已清空学习偏好" if clear else "已保存学习偏好") in result["messages"][-1]["content"]
    async with async_session_factory() as db:
        outline = await db.get(Outline, env.outline_id)
        assert outline.learning_preferences == {
            "ai_notes": ["以官方文档为准"],
            "file_notes": ["用户上传的讲义"],
            **prefs,
        }
        assert (await db.get(Plan, goal_plan)).daily_schedule == before_queue
        block = await build_preference_block(db, env.user_id, UUID(kp_id))
        assert "以官方文档为准" in block
        assert ("多用财务案例" in block) is not clear


async def test_failed_chat_does_not_save_staged_preferences(env, upstream):
    prefs = {"style_tags": [], "style_note": None, "general_notes": ["多举例"]}
    upstream.handler = lambda _: (
        tool_response("save_learning_preferences", prefs) if len(upstream.requests) == 1 else stream_response()
    )
    response = await send(env)
    assert response.status_code == 502, response.text
    async with async_session_factory() as db:
        assert (await db.get(Outline, env.outline_id)).learning_preferences is None
    saved = (await env.client.get(env.path)).json()
    assert saved["chat_pending"] is False
    assert [m["role"] for m in saved["messages"]] == ["user"]


@pytest.mark.parametrize("minutes", [5, 20, 180])
async def test_daily_minutes_save_during_learning_preserves_today_and_changes_future_target(
    env, upstream, goal_plan, minutes, monkeypatch
):
    from datetime import timedelta

    from app.core.clock import today
    from app.models.plan import Plan
    from app.models.session import Session
    from app.services import kp_scheduler

    kp_id = env.initial["chapters"][0]["knowledge_points"][0]["id"]
    async with async_session_factory() as db:
        plan = await db.get(Plan, goal_plan)
        plan.daily_target_date = today()
        plan.daily_target_questions = 7
        plan.pace_seconds_ewma = 120
        db.add(Session(user_id=env.user_id, plan_id=goal_plan, status="in_progress", kp_queue=[kp_id]))
        before_queue = copy.deepcopy(plan.daily_schedule)
        await db.commit()

    upstream.handler = lambda _: (
        tool_response("set_daily_minutes", {"daily_minutes": minutes})
        if len(upstream.requests) == 1
        else stream_response({"content": "好的。"})
    )
    response = await env.client.post(
        f"{env.path}/chat", json={"request_id": str(uuid4()), "revision": 0, "message": f"每天改为 {minutes} 分钟"}
    )
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["conversation"]["draft"]["daily_minutes"] == minutes
    assert all(not changes for changes in result["changes"].values())
    assert result["chapters"] == env.initial["chapters"]
    assert "已生成的今日安排保持不变" in result["messages"][-1]["content"]
    assert not any(m["meta"].get("card") == "confirm" for m in result["conversation"]["messages"])
    reopened = (await env.client.get(env.path)).json()
    assert reopened["conversation"]["draft"]["daily_minutes"] == minutes
    assert '"daily_minutes": 15' in upstream.requests[0]["messages"][0]["content"]
    async with async_session_factory() as db:
        plan = await db.get(Plan, goal_plan)
        assert plan.daily_minutes == minutes and plan.daily_schedule == before_queue
        assert await kp_scheduler.ensure_daily_target(db, plan) == 7
        monkeypatch.setattr(kp_scheduler, "clock_today", lambda: today() + timedelta(days=1))
        assert await kp_scheduler.ensure_daily_target(db, plan) == kp_scheduler.compute_daily_target(plan)
        session = (await db.execute(select(Session).where(Session.plan_id == goal_plan))).scalar_one()
        assert session.kp_queue == [kp_id] and session.status == "in_progress"


async def test_failed_reply_does_not_save_staged_daily_minutes(env, upstream, goal_plan):
    from app.models.plan import Plan

    upstream.handler = lambda _: (
        tool_response("set_daily_minutes", {"daily_minutes": 20}) if len(upstream.requests) == 1 else stream_response()
    )
    response = await send(env)
    assert response.status_code == 502, response.text
    async with async_session_factory() as db:
        assert (await db.get(Plan, goal_plan)).daily_minutes == 15
    result = (await env.client.get(env.path)).json()
    assert result["chat_pending"] is False and [m["role"] for m in result["messages"]] == ["user"]


async def test_daily_minutes_without_plan_is_not_applied(env, upstream):
    def respond(_request):
        if len(upstream.requests) == 1:
            return tool_response("set_daily_minutes", {"daily_minutes": 20})
        assert "NO_PLAN" in upstream.requests[-1]["messages"][-1]["content"]
        return stream_response({"content": "当前目标尚无学习计划，暂时无法调整每日时长。"})

    upstream.handler = respond
    response = await send(env)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["conversation"]["draft"]["daily_minutes"] is None
    assert "每日学习时长已设为" not in result["messages"][-1]["content"]


@pytest.mark.parametrize("minutes", [0, 4, 181, 20.5])
async def test_invalid_daily_minutes_reject_entire_turn(env, upstream, goal_plan, minutes):
    from app.models.plan import Plan

    upstream.handler = lambda _: tool_response("set_daily_minutes", {"daily_minutes": minutes})
    response = await send(env)
    assert response.status_code == 502, response.text
    async with async_session_factory() as db:
        assert (await db.get(Plan, goal_plan)).daily_minutes == 15


async def test_duration_update_before_first_schedule_discards_stale_initial_count(env, goal_plan):
    from app.models.plan import Plan
    from app.services.kp_scheduler import compute_daily_target, ensure_daily_target

    async with async_session_factory() as db:
        plan = await db.get(Plan, goal_plan)
        plan.daily_schedule = None
        plan.initial_question_count = 2
        await db.commit()
    response = await env.client.put(f"/api/v1/plans/{goal_plan}", json={"daily_minutes": 20})
    assert response.status_code == 200, response.text
    assert response.json()["daily_minutes"] == 20
    async with async_session_factory() as db:
        plan = await db.get(Plan, goal_plan)
        assert plan.initial_question_count is None
        assert await ensure_daily_target(db, plan) == compute_daily_target(plan)


async def test_daily_queue_blocks_only_knowledge_point_commit_and_keeps_proposal(env, upstream, goal_plan):
    from app.models.plan import Plan

    removed_id = env.initial["chapters"][0]["knowledge_points"][1]["id"]
    upstream.handler = lambda _: (
        tool_response("delete_knowledge_points", {"knowledge_point_ids": [removed_id]})
        if len(upstream.requests) == 1
        else stream_response({"content": "方案已准备好。"})
    )
    staged = (await send(env)).json()
    assert staged["changes"]["removed"] == ["PMU"]
    rejected = await env.client.post(
        f"{env.path}/commit", json={"revision": staged["revision"], "base_revision": staged["base_revision"]}
    )
    assert rejected.status_code == 409
    assert "今日学习" in rejected.json()["detail"]
    assert (await env.client.get(env.path)).json()["chapters"] == staged["chapters"]
    async with async_session_factory() as db:
        plan = await db.get(Plan, goal_plan)
        plan.daily_schedule = {**plan.daily_schedule, "queue": []}
        await db.commit()
    accepted = await env.client.post(
        f"{env.path}/commit", json={"revision": staged["revision"], "base_revision": staged["base_revision"]}
    )
    assert accepted.status_code == 200, accepted.text
    assert all(not changes for changes in accepted.json()["changes"].values())


async def test_false_success_is_not_published_and_retry_reuses_user_message(env, upstream):
    upstream.handler = lambda _: stream_response({"content": "已移除 PMU，请保存修改。"})
    failed = await send(env)
    assert failed.status_code == 502
    saved = (await env.client.get(env.path)).json()
    assert saved["turn"]["status"] == "failed"
    assert saved["chapters"] == env.initial["chapters"]
    assert len(saved["messages"]) == 1
    upstream.requests.clear()
    upstream.handler = lambda _: (
        tool_response(
            "delete_knowledge_points",
            {"knowledge_point_ids": [env.initial["chapters"][0]["knowledge_points"][-1]["id"]]},
        )
        if len(upstream.requests) == 1
        else stream_response({"content": "已移除 PMU，保存后生效。"})
    )
    recovered = await env.client.post(f"{env.path}/retry-chat", json={"message_id": saved["turn"]["message_id"]})
    assert recovered.status_code == 200, recovered.text
    result = recovered.json()
    assert result["turn"]["status"] == "succeeded"
    assert [m["role"] for m in result["messages"]] == ["user", "ai"]
    assert result["changes"]["removed"] == ["PMU"]
    repeated = await env.client.post(f"{env.path}/retry-chat", json={"message_id": result["turn"]["message_id"]})
    assert repeated.json() == result


async def test_request_id_prevents_duplicate_chat(env, upstream):
    request_id = str(uuid4())
    body = {"revision": 0, "message": "你好", "request_id": request_id}
    first = await env.client.post(f"{env.path}/chat", json=body)
    assert first.status_code == 200
    second = await env.client.post(f"{env.path}/chat", json=body)
    assert second.json() == first.json()
    assert len(upstream.requests) == 1


async def test_direct_preferences_preserve_hidden_notes_and_do_not_call_model(env, upstream):
    async with async_session_factory() as db:
        outline = await db.get(Outline, env.outline_id)
        outline.learning_preferences = {"style_tags": ["旧标签"], "ai_notes": ["保留来源备注"]}
        await db.commit()
    prefs = {"style_tags": ["简洁"], "style_note": "多举例", "general_notes": ["术语先解释"]}
    saved = await env.client.patch(f"{env.path}/settings", json={"revision": 0, "preferences": prefs})
    assert saved.status_code == 200, saved.text
    data = saved.json()
    assert data["conversation"]["draft"]["preferences"]["style_tags"] == ["简洁"]
    assert data["changes"] == {"added": [], "removed": [], "restored": [], "modified": []}
    assert not upstream.requests
    assert data["messages"] == []
    async with async_session_factory() as db:
        assert (await db.get(Outline, env.outline_id)).learning_preferences["ai_notes"] == ["保留来源备注"]
    stale = await env.client.patch(f"{env.path}/settings", json={"revision": 0, "preferences": prefs})
    assert stale.status_code == 409
    assert (
        await env.client.patch(f"{env.path}/settings", json={"revision": data["revision"], "daily_minutes": 4})
    ).status_code == 422


async def test_direct_time_and_preferences_during_learning_keep_queue(env, upstream, goal_plan):
    from app.models.plan import Plan

    async with async_session_factory() as db:
        before = copy.deepcopy((await db.get(Plan, goal_plan)).daily_schedule)
    prefs = {"style_tags": [], "style_note": None, "general_notes": ["用生活例子解释"]}
    saved = await env.client.patch(
        f"{env.path}/settings", json={"revision": 0, "daily_minutes": 25, "preferences": prefs}
    )
    assert saved.status_code == 200, saved.text
    assert not upstream.requests
    async with async_session_factory() as db:
        plan = await db.get(Plan, goal_plan)
        assert plan.daily_minutes == 25 and plan.daily_schedule == before
    assert (await env.client.get(env.path)).json() == saved.json()
