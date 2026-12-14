"""Real job leases, draft CAS, publication and source-isolated runtime reads."""

import copy
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import UUID, uuid4

import pytest
from app.core.config import get_settings
from app.core.database import async_session_factory
from app.models.knowledge_card import KpKnowledgeCard
from app.models.learning_material import LearningMaterial, MaterialVersion
from app.schemas.learning_material import NormalizeMaterialChunk
from app.services import background_jobs, material_edit
from app.services import material_grounding as grounding
from app.services import material_pipeline as pipeline
from fastapi import HTTPException
from sqlalchemy import select

from tests.test_chat_attachments import setup as setup
from tests.test_chat_attachments import upload_and_wait

pytestmark = pytest.mark.asyncio


async def test_revision_request_is_recoverable_and_not_generated_twice(setup, monkeypatch):
    client, ids = setup
    path, material = await adopt(client, ids, monkeypatch)
    body = {
        "revision": material["revision"],
        "request_id": str(uuid4()),
        "message": "嗯",
        "block_ids": [material["blocks"][0]["id"]],
    }
    monkeypatch.setattr(
        material_edit,
        "resolve_ai_call",
        AsyncMock(
            return_value=SimpleNamespace(client=object(), model="fixture", enable_thinking=False, temperature=0.2)
        ),
    )

    async def generate(**kwargs):
        # A second delivery while the model is running returns the same pending
        # turn, instead of consuming another model call or rejecting its revision.
        duplicate = await client.post(path + "/" + material["id"] + "/chat", json=body)
        assert duplicate.status_code == 200, duplicate.text
        assert duplicate.json()["id"] == body["request_id"]
        assert duplicate.json()["status"] == "generating"
        assert "嗯" in kwargs["messages"][-1]["content"]
        return SimpleNamespace(final_text="已核对，请检查修订建议。")

    runner = Mock()
    runner.run = AsyncMock(side_effect=generate)
    factory = Mock(return_value=runner)
    monkeypatch.setattr(material_edit, "AgentRunner", factory)
    target = path + "/" + material["id"]
    first = await client.post(target + "/chat", json=body)
    assert first.status_code == 200, first.text
    assert first.json()["status"] == "ready"
    recovered = await client.get(target + "/suggestions/" + body["request_id"])
    assert recovered.json() == first.json()
    duplicate = await client.post(target + "/chat", json=body)
    assert duplicate.json() == first.json()
    assert runner.run.await_count == 1
    assert factory.call_count == 1
    conflict = await client.post(target + "/chat", json={**body, "message": "另一种要求"})
    assert conflict.status_code == 409
    current = (await client.get(target)).json()
    assert current["blocks"] == material["blocks"]
    assert current["published_revision"] is None


async def test_interrupted_material_revision_can_be_retried(setup, monkeypatch):
    from datetime import timedelta

    from app.models.learning_material import MaterialEditTurn
    from app.services.background_jobs import utcnow

    client, ids = setup
    path, material = await adopt(client, ids, monkeypatch)
    identity = uuid4()
    async with async_session_factory() as db:
        db.add(
            MaterialEditTurn(
                id=identity,
                material_id=UUID(material["id"]),
                base_revision=material["revision"],
                user_message="嗯",
                status="generating",
                created_at=utcnow() - timedelta(minutes=16),
            )
        )
        await db.commit()
    recovered = await client.get(path + "/" + material["id"] + "/suggestions/" + str(identity))
    assert recovered.status_code == 200
    assert recovered.json()["status"] == "failed"
    assert "可以重试" in recovered.json()["response"]


async def process_material(material_id, monkeypatch, kp_id):
    monkeypatch.setattr(get_settings(), "resource_discovery_enabled", False)
    monkeypatch.setattr(get_settings(), "material_processing_enabled", True)

    async def annotate(db, user_id, source, known_points, **kwargs):
        return NormalizeMaterialChunk.model_validate(
            {"blocks": [{"source_id": s["id"], "title": "私有公式", "kp_ids": [str(kp_id)]} for s in source]}
        )

    monkeypatch.setattr(pipeline, "annotate_chunk", annotate)
    async with async_session_factory() as db:
        row = await db.get(LearningMaterial, material_id)
        task_id = row.task_id
    assert await background_jobs.execute(task_id)


async def adopt(client, ids, monkeypatch):
    from app.models.knowledge_point import KnowledgePoint
    from app.models.outline import Outline

    async with async_session_factory() as db:
        outline = await db.get(Outline, ids["edit"])
        outline.chapters_json = [{"title": "私有规则", "description": "规则与范围"}]
        kp = await db.get(KnowledgePoint, ids["card"])
        kp.question_context = {
            "core_concepts": ["凭证有效期"],
            "key_terms": ["凭证"],
            "common_misconceptions": ["混用凭证"],
        }
        await db.commit()
    base = f"/api/v1/chat-attachments/edit/{ids['edit']}"
    file = await upload_and_wait(client, base)
    path = base + "/materials"
    initial = (await client.get(path)).json()
    response = await client.post(
        path + "/adopt",
        json={
            "revision": initial["revision"],
            "mode": "materials",
            "sources": [{"attachment_id": file["id"], "role": "primary"}],
        },
    )
    assert response.status_code == 202, response.text
    material = response.json()["materials"][0]
    await process_material(UUID(material["id"]), monkeypatch, ids["card"])
    detail = (await client.get(path + "/" + material["id"])).json()
    assert detail["status"] == "review"
    assert "a²+b²=c²" in detail["blocks"][0]["text"]
    async with async_session_factory() as db:
        assert await grounding.load_context(db, ids["user"], ids["card"]) is None
    return path, detail


async def test_edit_publish_and_frozen_receipt(setup, monkeypatch):
    client, ids = setup
    path, material = await adopt(client, ids, monkeypatch)
    blocks = copy.deepcopy(material["blocks"])
    blocks[0]["text"] = "仅限 CabLab 私有规则：青色凭证有效期为 37 天，延期凭证为 53 天。"
    response = await client.patch(
        path + "/" + material["id"], json={"revision": material["revision"], "blocks": blocks}
    )
    assert response.status_code == 200, response.text
    revised = response.json()
    assert revised["blocks"][0]["provenance"] == "user"
    assert "a²+b²=c²" in revised["sources"][0]["text"]
    stale = await client.patch(path + "/" + material["id"], json={"revision": material["revision"], "blocks": blocks})
    assert stale.status_code == 409
    workspace = (await client.get(path)).json()
    saved = await client.post(path + "/review", json={"revision": workspace["revision"]})
    assert saved.status_code == 200, saved.text
    assert not saved.json()["published"]
    async with async_session_factory() as db:
        assert await grounding.load_context(db, ids["user"], ids["card"]) is None
    edit_path = f"/api/v1/outlines/{ids['edit']}/knowledge-points/edit"
    edit = (await client.get(edit_path)).json()
    committed = await client.post(
        edit_path + "/commit", json={"revision": edit["revision"], "base_revision": edit["base_revision"]}
    )
    assert committed.status_code == 200, committed.text
    async with async_session_factory() as db:
        context = await grounding.load_context(db, ids["user"], ids["card"])
        assert context.restricted and "37 天" in context.prompt()
        frozen = context.snapshot()
        card = await db.scalar(select(KpKnowledgeCard).where(KpKnowledgeCard.kp_id == ids["card"]))
        assert card.status == "pending" and card.card_json is None
    blocks[0]["text"] = "青色凭证有效期为 41 天。"
    changed = await client.patch(path + "/" + material["id"], json={"revision": revised["revision"], "blocks": blocks})
    assert changed.status_code == 200, changed.text
    async with async_session_factory() as db:
        current = await grounding.load_context(db, ids["user"], ids["card"])
        assert "37 天" in current.prompt() and "41 天" not in current.prompt()
    workspace = (await client.get(path)).json()
    saved_again = await client.post(path + "/review", json={"revision": workspace["revision"]})
    assert saved_again.status_code == 200, saved_again.text
    async with async_session_factory() as db:
        unchanged = await grounding.load_context(db, ids["user"], ids["card"])
        assert "37 天" in unchanged.prompt() and "41 天" not in unchanged.prompt()
    edit = (await client.get(edit_path)).json()
    committed = await client.post(
        edit_path + "/commit", json={"revision": edit["revision"], "base_revision": edit["base_revision"]}
    )
    assert committed.status_code == 200, committed.text
    async with async_session_factory() as db:
        current = await grounding.load_context(db, ids["user"], ids["card"])
        historical = await grounding.load_context(db, ids["user"], ids["card"], snapshot=frozen)
        assert "41 天" in current.prompt() and "37 天" in historical.prompt()
        assert current.token != historical.token
        versions = list(
            (await db.scalars(select(MaterialVersion).where(MaterialVersion.material_id == UUID(material["id"])))).all()
        )
        assert len(versions) == 2
        assert await grounding.load_context(db, uuid4(), ids["card"]) is None
    old = await client.get(path + "/" + material["id"], params={"version": revised["revision"]})
    assert old.status_code == 200 and "37 天" in old.json()["blocks"][0]["text"]
    assert (await client.get(path + "/" + material["id"], params={"version": 999999})).status_code == 404


async def test_unreviewed_source_cannot_publish_and_foreign_material_404(setup, monkeypatch):
    client, ids = setup
    path, material = await adopt(client, ids, monkeypatch)
    async with async_session_factory() as db:
        from app.services.learning_materials import publish_outline

        with pytest.raises(HTTPException) as exc:
            await publish_outline(db, ids["edit"])
        assert exc.value.status_code == 409
    other = f"/api/v1/chat-attachments/guided/{ids['guided']}/materials/{material['id']}"
    assert (await client.get(other)).status_code == 404
    blocks = copy.deepcopy(material["blocks"])
    blocks[0].update(status="needs_input", issue="定义缺少必要条件")
    updated = await client.patch(path + "/" + material["id"], json={"revision": material["revision"], "blocks": blocks})
    assert updated.status_code == 200
    workspace = (await client.get(path)).json()
    assert (await client.post(path + "/review", json={"revision": workspace["revision"]})).status_code == 409


async def test_reader_section_is_owner_scoped_and_deleted_file_is_unreadable(setup):
    client, ids = setup
    base = f"/api/v1/chat-attachments/edit/{ids['edit']}"
    file = await upload_and_wait(client, base)
    section = await client.get(f"{base}/files/{file['id']}/sections/0")
    assert section.status_code == 200
    assert "a²+b²=c²" in section.json()["text"]
    assert (await client.get(f"{base}/files/{file['id']}/sections/99999")).status_code == 404
    other = f"/api/v1/chat-attachments/guided/{ids['guided']}/files/{file['id']}/sections/0"
    assert (await client.get(other)).status_code == 404
    assert (await client.delete(f"{base}/files/{file['id']}")).status_code == 200
    assert (await client.get(f"{base}/files/{file['id']}/sections/0")).status_code == 409


async def test_target_availability_is_local(setup):
    _, ids = setup
    context = grounding.MaterialContext(
        ids["user"],
        {str(ids["card"]): "materials"},
        {
            "good": {"kp_ids": [str(ids["card"])], "target_names": ["可用考点"], "role": "primary", "status": "ready"},
            "bad": {
                "kp_ids": [str(ids["card"])],
                "target_names": ["待确认考点"],
                "role": "primary",
                "status": "needs_input",
            },
        },
        [],
    )
    assert context.supports(str(ids["card"]), "可用考点")
    assert not context.supports(str(ids["card"]), "待确认考点")
    assert not context.supports(str(ids["card"]), "未知考点")
    assert context.supports(str(uuid4()), "其他目标")


async def test_web_read_is_temporary(setup, monkeypatch):
    from app.services import material_web

    client, ids = setup
    base = f"/api/v1/chat-attachments/edit/{ids['edit']}"

    async def validate(url):
        return url

    async def fetch(url, **kwargs):
        return "# 私有规则\n\n" + "用户提供的规则只在选定之后用于后续学习。" * 12

    monkeypatch.setattr(material_web, "validate_public_url", validate)
    monkeypatch.setattr(material_web, "web_fetch", fetch)
    response = await client.post(base + "/links", json={"url": "https://example.com/rules"})
    assert response.status_code == 201, response.text
    assert response.json()["file_type"] == "web"
    workspace = (await client.get(base + "/materials")).json()
    assert workspace["materials"] == []
    async with async_session_factory() as db:
        assert await grounding.load_context(db, ids["user"], ids["card"]) is None


async def test_source_defect_pauses_only_affected_target(setup, monkeypatch):
    _, ids = setup
    from app.models.knowledge_point import KnowledgePoint
    from app.models.learning_material import MaterialWorkspace
    from app.models.response import Response
    from sqlalchemy import func

    kid = str(ids["card"])
    async with async_session_factory() as db:
        ws = MaterialWorkspace(
            user_id=ids["user"], outline_id=ids["edit"], mode="materials", published_mode="materials"
        )
        db.add(ws)
        await db.flush()
        row = LearningMaterial(
            workspace_id=ws.id,
            title="规则",
            file_type="txt",
            selected=True,
            role="primary",
            status="review",
            revision=1,
            published_revision=1,
            blocks_json=[],
        )
        db.add(row)
        await db.flush()
        blocks = [
            {
                "id": "s1",
                "text": "青色37天。延期凭证未说明。",
                "title": "规则",
                "origin": "第1段",
                "kind": "text",
                "cells": [],
                "formulas": {},
                "source_ids": ["s1"],
                "kp_ids": [kid],
                "target_names": [],
                "status": "ready",
                "role": "primary",
                "provenance": "source",
            }
        ]
        row.blocks_json = blocks
        db.add(
            MaterialVersion(
                material_id=row.id, revision=1, title=row.title, role=row.role, selected=True, blocks_json=blocks
            )
        )
        point = await db.get(KnowledgePoint, ids["card"])
        point.question_context = {"core_concepts": ["青色凭证", "延期凭证"]}
        await db.commit()
        evidence = await grounding.load_context(db, ids["user"], ids["card"])
        evidence.prompt()
        evidence.target_scope = {kid: "延期凭证"}
        before = await db.scalar(select(func.count()).select_from(Response))
    monkeypatch.setattr(
        grounding,
        "resolve_and_call_ai_json_schema",
        AsyncMock(
            return_value=grounding.EvidenceReview(
                supported=False,
                source_issue=True,
                references=list(evidence.observed),
                issues=["延期凭证缺少有效期说明"],
            )
        ),
    )
    assert await grounding.review_output(evidence, "延期凭证53天")
    async with async_session_factory() as db:
        current = await grounding.load_context(db, ids["user"], ids["card"])
        assert current.supports(kid, "青色凭证")
        assert not current.supports(kid, "延期凭证")
        assert await grounding.available_queue(db, ids["user"], [kid]) == [kid]
        assert await db.scalar(select(func.count()).select_from(Response)) == before


async def test_hybrid_retrieval_caches_only_scoped_formatted_content(setup, monkeypatch):
    from types import SimpleNamespace

    from app.services import material_retrieval

    _, ids = setup
    batches = []

    def vector(first):
        return [float(first), float(not first)] + [0.0] * 2046

    async def embed(**kwargs):
        inputs = kwargs["input"]
        batches.append(inputs)
        if isinstance(inputs, str):
            return SimpleNamespace(data=[SimpleNamespace(index=0, embedding=vector(True))])
        return SimpleNamespace(
            data=[SimpleNamespace(index=i, embedding=vector("语义目标" in text)) for i, text in enumerate(inputs)]
        )

    client = SimpleNamespace(base_url="https://embedding.invalid/v1", embeddings=SimpleNamespace(create=embed))
    client.with_options = lambda **kwargs: client

    async def resolve(*args, **kwargs):
        return SimpleNamespace(client=client, model="test-embedding")

    monkeypatch.setattr(material_retrieval, "resolve_ai_call", resolve)
    blocks = {
        f"ref{i}": {
            "reference": f"ref{i}",
            "title": "语义目标" if i == 6 else f"其他段落{i}",
            "text": f"不含查询原词的规则内容{i}",
            "cells": [],
            "status": "ready",
        }
        for i in range(7)
    }
    context = grounding.MaterialContext(ids["user"], {}, blocks, [])
    result = await material_retrieval.search(context, "相近含义")
    assert any(b["reference"] == "ref6" for b in result)
    assert all(b["reference"] in blocks for b in result)
    await material_retrieval.search(context, "相近含义")
    assert len([batch for batch in batches if isinstance(batch, list)]) == 1


async def test_proposal_acceptance_stays_draft_until_goal_commit(setup, monkeypatch):
    from app.core.clock import today
    from app.models.guided_outline import GuidedOutlineDraft
    from app.models.knowledge_point import KnowledgePoint
    from app.models.learning_material import MaterialWorkspace
    from app.schemas.ai_response import PlanGenerationResponse

    client, ids = setup
    proposal_id = str(uuid4())
    async with async_session_factory() as db:
        draft = await db.get(GuidedOutlineDraft, ids["guided"])
        draft.domain, draft.depth_type, draft.daily_minutes = "私有规则", "basic", 15
        draft.initial_question_count = 1
        ws = MaterialWorkspace(user_id=ids["user"], draft_id=draft.id, mode="materials")
        db.add(ws)
        await db.flush()
        material = LearningMaterial(
            workspace_id=ws.id,
            title="私有规则.txt",
            file_type="txt",
            role="primary",
            status="review",
            source_json=[{"id": "s1", "origin": "第1行", "text": "青色凭证37天", "cells": []}],
            blocks_json=[
                {
                    "id": "s1",
                    "kind": "text",
                    "title": "规则",
                    "text": "青色凭证37天",
                    "cells": [],
                    "formulas": {},
                    "source_ids": ["s1"],
                    "origin": "第1行",
                    "kp_ids": [],
                    "target_names": [],
                    "status": "ready",
                    "issue": None,
                    "provenance": "source",
                }
            ],
            proposals_json=[
                {
                    "id": proposal_id,
                    "title": "青色凭证",
                    "description": "掌握青色凭证有效期",
                    "core_concepts": ["青色凭证有效期"],
                    "key_terms": ["37天"],
                    "common_misconceptions": ["混用期限"],
                    "block_ids": ["s1"],
                    "chapter_number": 1,
                    "accepted": False,
                }
            ],
        )
        db.add(material)
        await db.commit()
        material_id, revision = material.id, material.revision
    path = f"/api/v1/chat-attachments/guided/{ids['guided']}/materials"
    response = await client.post(
        f"{path}/{material_id}/proposals/accept", json={"revision": revision, "proposal_ids": [proposal_id]}
    )
    assert response.status_code == 200, response.text
    points = response.json()["knowledge_points"]
    assert len(points) == 1
    async with async_session_factory() as db:
        assert await db.get(KnowledgePoint, UUID(points[0]["id"])) is None
    reviewed = await client.post(path + "/review", json={"revision": response.json()["revision"]})
    assert reviewed.status_code == 200, reviewed.text
    assert not reviewed.json()["published"]
    monkeypatch.setattr(
        "app.services.plan_service._call_ai_generate_plan",
        AsyncMock(
            return_value=PlanGenerationResponse(total_daily_questions=4, estimated_completion_date=today().isoformat())
        ),
    )
    monkeypatch.setattr("app.services.guided_outline_agent.run_memo_round", AsyncMock())
    committed = await client.post(f"/api/v1/outlines/guided/{ids['guided']}/commit")
    assert committed.status_code == 200, committed.text
    async with async_session_factory() as db:
        assert await db.get(KnowledgePoint, UUID(points[0]["id"])) is not None
        evidence = await grounding.load_context(db, ids["user"], UUID(points[0]["id"]))
        assert evidence.restricted and "青色凭证37天" in evidence.prompt()


async def test_excluded_segments_cannot_satisfy_source_or_primary_scope(setup):
    from app.models.learning_material import MaterialWorkspace
    from app.models.outline import Outline

    client, ids = setup
    blocks = [
        {
            "id": "s1",
            "title": "规则",
            "kind": "text",
            "text": "有效期为37天。",
            "cells": [],
            "formulas": {},
            "origin": "第1段",
            "source_ids": ["s1"],
            "kp_ids": [str(ids["card"])],
            "target_names": [],
            "status": "excluded",
            "issue": "用户暂不采用",
            "provenance": "source",
        }
    ]
    async with async_session_factory() as db:
        outline = await db.get(Outline, ids["edit"])
        outline.chapters_json = [{"title": "私有规则", "description": "规则与范围"}]
        ws = MaterialWorkspace(user_id=ids["user"], outline_id=ids["edit"], mode="materials", dirty=True, revision=1)
        db.add(ws)
        await db.flush()
        row = LearningMaterial(
            workspace_id=ws.id,
            title="规则",
            file_type="txt",
            selected=True,
            role="primary",
            status="review",
            revision=1,
            blocks_json=blocks,
            source_json=[{"id": "s1", "origin": "第1段", "text": "有效期为37天。", "cells": [], "formulas": {}}],
        )
        db.add(row)
        await db.commit()
        material_id = str(row.id)
    path = f"/api/v1/chat-attachments/edit/{ids['edit']}/materials"
    workspace = (await client.get(path)).json()
    reviewed = await client.post(path + "/review", json={"revision": workspace["revision"]})
    assert reviewed.status_code == 409
    assert "暂无可用于学习的内容" in reviewed.json()["detail"]
    blocks[0].update(status="ready", issue=None, kp_ids=[])
    response = await client.patch(path + "/" + material_id, json={"revision": 1, "blocks": blocks})
    assert response.status_code == 200, response.text
    workspace = (await client.get(path)).json()
    reviewed = await client.post(path + "/review", json={"revision": workspace["revision"]})
    assert reviewed.status_code == 409
    assert "可用内容设置适用知识点" in reviewed.json()["detail"]
    blocks[0]["kp_ids"] = [str(ids["card"])]
    response = await client.patch(
        path + "/" + material_id, json={"revision": response.json()["revision"], "blocks": blocks}
    )
    assert response.status_code == 200, response.text
    workspace = (await client.get(path)).json()
    reviewed = await client.post(path + "/review", json={"revision": workspace["revision"]})
    assert reviewed.status_code == 200, reviewed.text
