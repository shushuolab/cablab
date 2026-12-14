"""知识图谱模块 API 路由。

根据大纲生成知识点掌握度可视化数据。
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.core.database import get_db
from app.models.user import User
from app.schemas.knowledge_graph import KnowledgeGraphResponse
from app.services import knowledge_graph

router = APIRouter(prefix="/outlines", tags=["knowledge-graph"])


@router.get("/{outline_id}/graph", response_model=KnowledgeGraphResponse)
async def get_knowledge_graph(
    outline_id: UUID,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> KnowledgeGraphResponse:
    """获取指定大纲的知识图谱数据。

    返回各知识点的掌握状态、关联关系及统计信息。
    """
    data = await knowledge_graph.build_knowledge_graph(db, outline_id, user.id)
    if data is None:
        raise HTTPException(status_code=404, detail="目标不存在。")
    return KnowledgeGraphResponse(**data)
