"""知识卡片路由 — 全部端点以 kp_id 寻址 (卡片与对话都是 KP 维度)。

GET bundle (含读时恢复) / generate (懒生成/重试) / chat (KP 持久家教对话) /
chat/clear (墓碑清空) / agent-activity (web 工具活动轮询)。
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.core.database import get_db
from app.models.knowledge_card import KpKnowledgeCard
from app.models.knowledge_point import KnowledgePoint
from app.models.outline import Outline
from app.models.user import User
from app.schemas.agent_activity import AgentActivityResponse
from app.schemas.knowledge_card import (
    CardChatClearResponse,
    CardChatRequest,
    CardChatTurnResponse,
    CardContentResponse,
    KnowledgeCardBundleResponse,
)
from app.services import card_chat, knowledge_card
from app.services.agent_activity import get_activity, make_activity_key

router = APIRouter(prefix="/knowledge-cards", tags=["knowledge-cards"])


async def _get_owned_kp(db: AsyncSession, kp_id: UUID, user: User) -> KnowledgePoint:
    """KP 归属校验: 缺失 404, 跨用户 403 (经 Outline 单属主链路)。"""
    kp = await db.get(KnowledgePoint, kp_id)
    if kp is None:
        raise HTTPException(status_code=404, detail="知识点不存在。")
    outline = await db.get(Outline, kp.outline_id)
    if outline is None or outline.user_id != user.id:
        raise HTTPException(status_code=403, detail="无权访问该知识点。")
    return kp


def _bundle_response(kp_id: UUID, row: KpKnowledgeCard | None) -> KnowledgeCardBundleResponse:
    card = None
    if row is not None and row.status == "ready" and row.card_json:
        card = CardContentResponse(**row.card_json)
    return KnowledgeCardBundleResponse(
        kp_id=kp_id,
        status=row.status if row else "not_generated",
        card=card,
        revision=row.revision if row else 0,
        error_message=row.error_message if row else None,
        generated_at=row.generated_at if row else None,
        sources=_evidence_sources(row.evidence_snapshot) if row and row.status == "ready" else [],
        generation_activity=get_activity(make_activity_key("card_generation", kp_id))
        if row and row.status in {"pending", "generating"}
        else None,
        conversation=None,  # Phase 2: 卡片对话
    )


def _evidence_sources(snapshot: dict | None) -> list[dict]:
    """Expose only the immutable excerpts actually cited by this card."""
    snapshot = snapshot or {}
    evidence = snapshot.get("evidence") or {}
    return [
        {
            "reference": reference,
            "material_id": reference.split(":", 1)[0],
            "title": evidence[reference].get("material_title", "学习资料"),
            "origin": evidence[reference].get("origin", ""),
            "text": evidence[reference].get("text", ""),
            "cells": evidence[reference].get("cells", []),
        }
        for reference in dict.fromkeys(snapshot.get("references") or [])
        if reference in evidence
    ]


@router.get("/{kp_id}", response_model=KnowledgeCardBundleResponse)
async def get_knowledge_card(
    kp_id: UUID,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """只读 bundle + 读时恢复 (无在途任务的处理中行重置 pending, commit 后重派发)。"""
    kp = await _get_owned_kp(db, kp_id, user)
    redispatch = await knowledge_card.recover_stale_cards(db, kp.id)
    if redispatch:
        await db.commit()  # 先于 dispatch: 防 worker 独立会话读到旧状态空转
        row = await knowledge_card.get_card_row(db, kp.id)
        knowledge_card.dispatch_card_generation(row.id, kp.id, user.id)
    row = await knowledge_card.get_card_row(db, kp.id)
    bundle = _bundle_response(kp.id, row)
    bundle.conversation = await card_chat.conversation_payload(db, kp.id)
    return bundle


@router.post("/{kp_id}/generate", response_model=KnowledgeCardBundleResponse)
async def generate_knowledge_card(
    kp_id: UUID,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """首次触发/重试合一 (ready 时 409); 路由 commit 后无在途任务才派发后台生成。"""
    kp = await _get_owned_kp(db, kp_id, user)
    try:
        row = await knowledge_card.start_or_retry_generation(db, kp.id, user.id)
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    row_id = row.id
    await db.commit()
    if not knowledge_card.has_live_card_task(kp.id):
        knowledge_card.dispatch_card_generation(row_id, kp.id, user.id)
    return _bundle_response(kp.id, row)


@router.post("/{kp_id}/chat", response_model=CardChatTurnResponse)
async def chat_knowledge_card(
    kp_id: UUID,
    body: CardChatRequest,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """KP 持久家教对话回合；校验归属并防止重复提交。"""
    kp = await _get_owned_kp(db, kp_id, user)
    try:
        messages, cleared_upto_seq = await card_chat.chat_card(
            db, kp.id, user.id, body.message, request_id=body.request_id
        )
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    row = await knowledge_card.get_card_row(db, kp.id)
    return CardChatTurnResponse(
        messages=messages,
        cleared_upto_seq=cleared_upto_seq,
        card=CardContentResponse(**row.card_json) if row and row.card_json else None,
        revision=row.revision if row else 0,
        sources=_evidence_sources(row.evidence_snapshot) if row else [],
    )


@router.post("/{kp_id}/chat/clear", response_model=CardChatClearResponse)
async def clear_card_chat(
    kp_id: UUID,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """墓碑清空: 记录不再显示; 摘要消化后调度器物理删除, 学习积累不受影响。"""
    kp = await _get_owned_kp(db, kp_id, user)
    cleared_upto_seq = await card_chat.clear_card_chat(db, kp.id, user.id)
    return CardChatClearResponse(cleared_upto_seq=cleared_upto_seq)


@router.get("/{kp_id}/agent-activity", response_model=AgentActivityResponse)
async def card_chat_agent_activity(
    kp_id: UUID,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """回合进行中的 web 工具活动 (前端 1.2s 轮询, 进程内存态只读)。"""
    await _get_owned_kp(db, kp_id, user)
    return AgentActivityResponse(activity=get_activity(make_activity_key("card_chat", kp_id)))
