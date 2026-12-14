"""Unified metadata feed; page reads never submit collection work."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.core.database import get_db
from app.models.resource import ResourceItem
from app.models.user import User
from app.schemas.resource import ResourceFeedResponse
from app.services import resources
from app.services.storage import get_storage_backend

router = APIRouter(prefix="/resources", tags=["resources"])
DB = Annotated[AsyncSession, Depends(get_db)]
CurrentUser = Annotated[User, Depends(get_current_user)]


@router.get("", response_model=ResourceFeedResponse)
async def list_resources(
    db: DB,
    user: CurrentUser,
    cursor: Annotated[str | None, Query(max_length=256)] = None,
    limit: Annotated[int, Query(ge=1, le=40)] = 20,
):
    return await resources.get_feed(db, user.id, cursor, limit)


@router.get("/{item_id}/cover", response_model=None)
async def get_resource_cover(item_id: UUID, db: DB, user: CurrentUser):
    item = await db.scalar(select(ResourceItem).where(ResourceItem.id == item_id, ResourceItem.user_id == user.id))
    if item is None or not item.cover_key:
        raise HTTPException(404, "封面不存在")
    storage = get_storage_backend()
    headers = {"Cache-Control": "private, max-age=3600", "Vary": "Authorization"}
    if url := await storage.get_download_url(item.cover_key):
        return RedirectResponse(url, headers=headers)
    path = storage.get_local_path(item.cover_key)
    if path is None:
        raise HTTPException(404, "封面不存在")
    return FileResponse(path, media_type="image/jpeg", headers=headers)
