"""Promote validated task artifacts before acknowledging delivery; serve an owner-scoped feed."""

import base64
import hashlib
import json
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import BigInteger, and_, case, cast, exists, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.core.database import async_session_factory
from app.models.background_job import BackgroundJob
from app.models.outline import Outline
from app.models.resource import ResourceCollection, ResourceItem, ResourceSearch
from app.schemas.resource import ResourceFeedResponse, ResourceItemResponse
from app.services.resource_discovery import PENDING, active_outline, finalize_collection


def canonical_url(value: str) -> str:
    url = urlsplit(value)
    query = [(key, value) for key, value in parse_qsl(url.query) if not key.lower().startswith("utm_")]
    return urlunsplit((url.scheme.lower(), url.netloc.lower(), url.path, urlencode(sorted(query)), ""))


def content_time(metadata: dict | None) -> datetime | None:
    """Official API content timestamps are Unix seconds, independently of ingestion times."""
    for field in ("create_time", "edit_time"):
        value = (metadata or {}).get(field)
        if type(value) is not int or value <= 0:
            continue
        try:
            return datetime.fromtimestamp(value, UTC)
        except (ValueError, OverflowError, OSError):
            continue
    return None


async def prepare_official_result(business_key: str, task_type: str, result: dict) -> dict | None:
    from app.schemas.official_search import OfficialSearchResult
    from app.services.background_jobs import INTERNAL_SEARCH_TASKS
    from app.services.resource_icons import site_icon

    identity = UUID(business_key.removeprefix("resources:"))
    output = OfficialSearchResult.model_validate(result)
    async with async_session_factory() as db:
        search = await db.get(ResourceSearch, identity)
        if search is None:
            return None
        if search.source != INTERNAL_SEARCH_TASKS[task_type] or search.query != output.query:
            raise HTTPException(422, "资料查询结果与计划不一致")
    items = []
    for rank, item in enumerate(output.items):
        icon = {"key": None, "hash": None}
        if item.source != "zhihu":
            with suppress(Exception):
                icon = await site_icon(item.url)
        metadata = dict(item.metadata)
        metadata["icon"] = {key: value for key, value in icon.items() if key not in ("key", "hash")}
        metadata["display_icon"] = bool(icon["key"])
        metadata["search"] = {
            "original_query": output.query,
            "query": output.rounds[item.search_round - 1].query,
            "round": item.search_round,
            "rank": item.search_rank,
            "channel": output.source,
        }
        items.append(
            dict(
                identity=hashlib.sha256(f"{item.source}:{canonical_url(item.url)}".encode()).hexdigest(),
                source=item.source,
                title=item.title,
                publisher=item.publisher,
                url=item.url,
                source_metadata=metadata,
                cover_key=icon["key"],
                cover_hash=icon["hash"],
                position=rank,
                collected_at=datetime.now().astimezone(),
            )
        )
    return {"search_id": identity, "items": items, "complete": output.complete, "append_batch": True}


async def accept_result(db: AsyncSession, task: BackgroundJob, prepared: dict | None) -> None:
    if prepared is None:
        return
    search = await db.get(ResourceSearch, prepared["search_id"])
    if search is None:
        return
    run = await db.get(ResourceCollection, search.collection_id, with_for_update=True)
    await db.refresh(search, with_for_update=True)
    if search.status in ("succeeded", "partial"):
        return
    search.task_id = task.id
    if not run or run.status != "collecting" or not await active_outline(db, run, lock=True):
        search.status = "cancelled"
        if run and run.status == "collecting":
            run.status = "cancelled"
        return
    base_position = 0
    if prepared.get("append_batch"):
        # The collection lock serializes deliveries. Append each batch in API order,
        # without reserving alternating positions for particular search channels.
        last_position = await db.scalar(
            select(func.max(ResourceItem.position)).where(ResourceItem.collection_id == run.id)
        )
        base_position = 0 if last_position is None else last_position + 1
    for index, item in enumerate(prepared["items"]):
        if prepared.get("append_batch"):
            item = {**item, "position": base_position + index}
        statement = insert(ResourceItem).values(
            id=uuid4(), user_id=run.user_id, collection_id=run.id, published_at=run.created_at, **item
        )
        await db.execute(
            statement.on_conflict_do_update(
                constraint="uq_resource_item_user_identity",
                set_={
                    "title": statement.excluded.title,
                    "publisher": statement.excluded.publisher,
                    "source_metadata": func.coalesce(statement.excluded.source_metadata, ResourceItem.source_metadata),
                    "cover_key": func.coalesce(statement.excluded.cover_key, ResourceItem.cover_key),
                    "cover_hash": func.coalesce(statement.excluded.cover_hash, ResourceItem.cover_hash),
                },
            )
        )
    search.status = "succeeded" if prepared["complete"] else "partial"
    await finalize_collection(db, run)


@dataclass(frozen=True)
class FeedCursor:
    content_seconds: int | None
    published_at: datetime
    position: int
    identity: UUID
    legacy: bool = False


def content_seconds_expression() -> ColumnElement[int | None]:
    """Validate legacy JSON before casting; match content_time's integer/UTC range rules."""
    values = []
    for field in ("create_time", "edit_time"):
        value = ResourceItem.source_metadata[field]
        text = value.as_string()
        number = case(
            (
                and_(func.json_typeof(value) == "number", text.op("~")("^[0-9]{1,12}$")),
                cast(text, BigInteger),
            )
        )
        values.append(case((and_(number > 0, number <= 253402300799), number)))
    return func.coalesce(*values)


def encode_cursor(item: ResourceItem) -> str:
    content_at = content_time(item.source_metadata)
    seconds = int(content_at.timestamp()) if content_at else None
    value = [2, seconds, item.published_at.isoformat(), item.position, str(item.id)]
    return base64.urlsafe_b64encode(json.dumps(value).encode()).decode().rstrip("=")


def decode_cursor(value: str) -> FeedCursor:
    try:
        if len(value) > 256:
            raise ValueError
        payload = json.loads(base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True))
        seconds = None
        legacy = isinstance(payload, list) and len(payload) == 3
        if legacy:
            timestamp, position, identity = payload
        elif isinstance(payload, list) and len(payload) == 5 and type(payload[0]) is int and payload[0] == 2:
            _, seconds, timestamp, position, identity = payload
            if seconds is not None and (type(seconds) is not int or not 0 < seconds <= 253402300799):
                raise ValueError
        else:
            raise ValueError
        if not isinstance(timestamp, str) or not isinstance(identity, str):
            raise ValueError
        timestamp = datetime.fromisoformat(timestamp)
        if timestamp.tzinfo is None or type(position) is not int or position < 0 or position > 39:
            raise ValueError
        return FeedCursor(seconds, timestamp, position, UUID(identity), legacy)
    except (ValueError, TypeError, UnicodeError) as exc:
        raise HTTPException(422, "分页参数无效") from exc


async def get_feed(db: AsyncSession, user_id: UUID, cursor: str | None, limit: int) -> ResourceFeedResponse:
    conditions = [ResourceItem.user_id == user_id]
    content_seconds = content_seconds_expression()
    if cursor:
        boundary = decode_cursor(cursor)
        if boundary.legacy:
            # Older clients may still hold the preceding feed's three-part cursor.
            item = await db.get(ResourceItem, boundary.identity)
            if item is None or item.user_id != user_id:
                raise HTTPException(422, "分页参数无效")
            content_at = content_time(item.source_metadata)
            boundary = FeedCursor(
                int(content_at.timestamp()) if content_at else None, item.published_at, item.position, item.id
            )
        tie_breaker = or_(
            ResourceItem.published_at < boundary.published_at,
            and_(ResourceItem.published_at == boundary.published_at, ResourceItem.position > boundary.position),
            and_(
                ResourceItem.published_at == boundary.published_at,
                ResourceItem.position == boundary.position,
                ResourceItem.id < boundary.identity,
            ),
        )
        if boundary.content_seconds is None:
            conditions.append(and_(content_seconds.is_(None), tie_breaker))
        else:
            conditions.append(
                or_(
                    content_seconds < boundary.content_seconds,
                    content_seconds.is_(None),
                    and_(content_seconds == boundary.content_seconds, tie_breaker),
                )
            )
    rows = (
        await db.scalars(
            select(ResourceItem)
            .where(*conditions)
            .order_by(
                content_seconds.desc().nulls_last(),
                ResourceItem.published_at.desc(),
                ResourceItem.position,
                ResourceItem.id.desc(),
            )
            .limit(limit + 1)
        )
    ).all()
    visible = rows[:limit]
    return ResourceFeedResponse(
        items=[
            ResourceItemResponse(
                id=item.id,
                source=item.source,
                title=item.title,
                publisher=item.publisher,
                url=item.url,
                cover_available=bool(item.cover_key),
                cover_version=item.cover_hash,
                icon_available=bool(item.cover_key and (item.source_metadata or {}).get("display_icon")),
                site_host=(item.source_metadata or {}).get("site_host") or urlsplit(item.url).hostname or "",
                content_at=content_time(item.source_metadata),
                site_name=(item.source_metadata or {}).get("site_name")
                or (
                    "知乎"
                    if item.source == "zhihu"
                    else "微信公众号"
                    if item.source == "wechat"
                    else "哔哩哔哩"
                    if item.source == "bilibili"
                    else urlsplit(item.url).hostname or "网站"
                ),
            )
            for item in visible
        ],
        next_cursor=encode_cursor(visible[-1]) if len(rows) > limit else None,
        has_goals=bool(await db.scalar(select(exists().where(Outline.user_id == user_id, Outline.status == "active")))),
        collecting=bool(
            await db.scalar(
                select(exists().where(ResourceCollection.user_id == user_id, ResourceCollection.status.in_(PENDING)))
            )
        ),
    )
