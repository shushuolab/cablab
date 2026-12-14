"""针锋相对：短请求认领阶段，后台执行，轮询恢复。"""

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.core.clock import now
from app.core.database import get_db
from app.models.debate import DebateSession
from app.models.user import User
from app.schemas.debate import DebateAssist, DebateCreate, DebateSend, DebateSetup, DebateStart
from app.services import debate
from app.services.debate_rules import BUSY_PHASES, opposite

router = APIRouter(prefix="/debates", tags=["debates"])
DB = Annotated[AsyncSession, Depends(get_db)]
CurrentUser = Annotated[User, Depends(get_current_user)]


async def respond(db: AsyncSession, row: DebateSession, *, dispatch: bool = False):
    await db.commit()
    if dispatch:
        debate.dispatch(row)
    return await debate.payload(db, row)


@router.get("")
async def list_debates(
    db: DB,
    user: CurrentUser,
    category: Literal["ongoing", "finished"] | None = None,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=50)] = 30,
):
    return await debate.list_sessions(db, user.id, category, offset, limit)


@router.delete("/{session_id}", status_code=204)
async def delete_debate(session_id: UUID, db: DB, user: CurrentUser):
    await debate.delete_ongoing(db, session_id, user.id)
    return Response(status_code=204)


@router.post("", status_code=201)
async def create_debate(body: DebateCreate, db: DB, user: CurrentUser):
    row = await debate.create(db, user.id, body)
    return await respond(db, row, dispatch=True)


@router.get("/{session_id}")
async def get_debate(session_id: UUID, db: DB, user: CurrentUser):
    row = await debate.owned(db, session_id, user.id)
    await debate.recover(db, row)
    return await debate.payload(db, row)


@router.get("/{session_id}/messages")
async def get_messages(session_id: UUID, db: DB, user: CurrentUser, before: Annotated[int | None, Query(ge=1)] = None):
    await debate.owned(db, session_id, user.id)
    rows = await debate.messages(db, session_id, before=before, limit=51)
    has_more = len(rows) > 50
    return {"messages": [debate.message_payload(row) for row in rows[-50:]], "has_more": has_more}


@router.post("/{session_id}/start")
async def start_debate(session_id: UUID, body: DebateStart, db: DB, user: CurrentUser):
    row = await debate.owned(db, session_id, user.id, lock=True)
    await debate.start(db, row, body.side, body.opponent_level)
    return await respond(db, row, dispatch=True)


@router.put("/{session_id}/setup")
async def confirm_setup(session_id: UUID, body: DebateSetup, db: DB, user: CurrentUser):
    row = await debate.owned(db, session_id, user.id, lock=True)
    await debate.confirm_setup(row, body)
    return await respond(db, row)


@router.post("/{session_id}/messages")
async def send_message(session_id: UUID, body: DebateSend, db: DB, user: CurrentUser):
    row = await debate.owned(db, session_id, user.id, lock=True)
    await debate.send(db, row, body)
    return await respond(db, row, dispatch=True)


@router.post("/{session_id}/assist")
async def assist(session_id: UUID, body: DebateAssist, db: DB, user: CurrentUser):
    row = await debate.owned(db, session_id, user.id, lock=True)
    await debate.send(db, row, body, assist=True)
    return await respond(db, row, dispatch=True)


@router.post("/{session_id}/retry")
async def retry(session_id: UUID, db: DB, user: CurrentUser):
    await debate.lock_creation(db, user.id)
    row = await debate.owned(db, session_id, user.id, lock=True)
    if debate.has_live_task(row.id):
        return await respond(db, row)
    if not row.error or row.phase not in BUSY_PHASES:
        raise HTTPException(409, "当前无需重试")
    row.error = None
    row.revision += 1
    if row.status == "preparing":
        row.phase = "designing"
    return await respond(db, row, dispatch=True)


@router.post("/{session_id}/concede")
async def concede(session_id: UUID, db: DB, user: CurrentUser):
    row = await debate.owned(db, session_id, user.id, lock=True)
    if row.status == "finished":
        return await respond(db, row)
    if row.status != "active":
        raise HTTPException(409, "本场尚未开始")
    row.status, row.phase = "finished", "recap"
    row.winner, row.finish_reason = opposite(row.user_side), "conceded"
    row.match_point, row.error = None, None
    row.ended_at = now()
    row.revision += 1
    debate.cancel_task(row.id)
    return await respond(db, row, dispatch=True)
