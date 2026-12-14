"""把已保存的创建记录和知识点调整统一为创建页的对话契约。"""

from uuid import UUID, uuid5

from app.models.guided_outline import GuidedDraftFile
from app.models.knowledge_point import KnowledgePoint
from app.models.outline import Outline
from app.models.outline_edit import OutlineEdit
from app.models.plan import Plan
from app.schemas.guided_outline import (
    GuidedBundleResponse,
    GuidedDraftChapterResponse,
    GuidedDraftFileResponse,
    GuidedDraftKpResponse,
    GuidedDraftResponse,
    GuidedMessageResponse,
    LearningPreferencesResponse,
)


def chapter_snapshot(chapters: list[dict], kps: list[KnowledgePoint]) -> list[GuidedDraftChapterResponse]:
    notes = {str(k.id): k.user_note for k in kps}
    return [
        GuidedDraftChapterResponse(
            index=ci,
            title=ch["title"],
            description=ch.get("description", ""),
            kp_status="completed",
            knowledge_points=[
                GuidedDraftKpResponse(
                    id=kp["id"],
                    title=kp["title"],
                    description=kp.get("description", ""),
                    order_index=ki,
                    user_note=kp.get("user_note", notes.get(str(kp["id"]))),
                )
                for ki, kp in enumerate(ch.get("knowledge_points", []))
            ],
        )
        for ci, ch in enumerate(chapters)
    ]


def conversation_bundle(
    outline: Outline,
    edit: OutlineEdit,
    kps: list[KnowledgePoint],
    plan: Plan | None,
    files: list[GuidedDraftFile],
    *,
    has_changes: bool = False,
) -> GuidedBundleResponse:
    draft = GuidedDraftResponse(
        id=edit.id,
        status="active",
        stage="confirm",
        domain=outline.domain,
        depth_type=outline.depth_type,
        depth_options=outline.depth_options_json,
        depth_options_status="ready" if outline.depth_options_json else "none",
        chapters=chapter_snapshot(edit.chapters, kps),
        generation_status="completed",
        revision=edit.revision,
        daily_minutes=plan.daily_minutes if plan else None,
        preferences=LearningPreferencesResponse.model_validate(outline.learning_preferences or {}),
        preferences_acknowledged=True,
        learning_mode=outline.learning_mode,
        files=[GuidedDraftFileResponse.model_validate(f, from_attributes=True) for f in files],
        committed_outline_id=outline.id,
        created_at=outline.created_at,
        updated_at=edit.updated_at,
    )
    messages = []
    for readonly, source in ((True, edit.history), (False, edit.messages)):
        for raw in source:
            raw_id = str(raw.get("id", f"legacy:{readonly}:{len(messages) + 1}"))
            try:
                message_id = UUID(raw_id)
            except ValueError:
                message_id = uuid5(edit.id, raw_id)
            card = raw.get("card")
            # 兼容已经保存过的旧版调整记录；不再用独立界面解释这些卡片。
            if not card and raw.get("chapters") is not None:
                card = "outline"
            meta = {
                "readonly": readonly,
                "purpose": raw.get("purpose", "edit" if not raw.get("snapshot") else "create"),
            }
            if raw.get("attachment_ids"):
                meta["attachment_ids"] = raw["attachment_ids"]
            if card:
                meta["card"] = card
            if readonly and card:
                snapshot = draft.model_dump(mode="json")
                snapshot.update(raw.get("snapshot") or {})
                if raw.get("chapters") is not None:
                    snapshot["chapters"] = [c.model_dump(mode="json") for c in chapter_snapshot(raw["chapters"], kps)]
                if card == "files" and not snapshot.get("files"):
                    snapshot["files"] = [f.model_dump(mode="json") for f in draft.files]
                meta["draft_snapshot"] = GuidedDraftResponse.model_validate(snapshot).model_dump(mode="json")
            messages.append(
                GuidedMessageResponse(
                    id=message_id,
                    seq=len(messages) + 1,
                    role=raw["role"],
                    content=raw["content"],
                    meta=meta,
                    created_at=raw.get("created_at") or outline.created_at,
                )
            )
    # 确认入口由实际待保存状态保证，不依赖模型是否调用揭示工具。
    # 仅投影到响应，兼容已经卡住的旧对话；不伪造持久化历史或改变编辑版本。
    if has_changes and not any(m.meta.get("card") == "confirm" and not m.meta.get("readonly") for m in messages):
        messages.append(
            GuidedMessageResponse(
                id=uuid5(edit.id, f"pending-confirm:{edit.revision}"),
                seq=len(messages) + 1,
                role="ai",
                content="调整方案已更新，确认后保存修改。",
                meta={"card": "confirm", "purpose": "edit", "readonly": False},
                created_at=edit.updated_at,
            )
        )
    return GuidedBundleResponse(draft=draft, messages=messages)
