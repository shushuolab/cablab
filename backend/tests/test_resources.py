"""Database-backed discovery, ownership, delivery fencing and permanent media regressions."""

import asyncio
import base64
import json
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import httpx
import pytest
import pytest_asyncio
from app.api.deps import get_current_user
from app.api.v1.resources import router
from app.core import clock
from app.core.config import get_settings
from app.core.database import async_session_factory, engine
from app.models.background_job import BackgroundJob
from app.models.knowledge_point import KnowledgePoint
from app.models.kp_snapshot import KpLearningSnapshot
from app.models.outline import Outline
from app.models.resource import ResourceCollection, ResourceItem, ResourceSearch
from app.models.user import User
from app.schemas.resource import ResourcePlanDecision
from app.services import background_jobs, resources
from app.services import resource_discovery as discovery
from fastapi import FastAPI, HTTPException
from sqlalchemy import delete, func, select


@pytest_asyncio.fixture
async def data(monkeypatch, tmp_path):
    monkeypatch.setattr(get_settings(), "resource_discovery_enabled", True)
    tasks = []
    enqueue = background_jobs.enqueue

    async def track(db, kind, payload, key, deadline):
        identity = await enqueue(db, kind, payload, key, deadline)
        tasks.append(identity)
        return identity

    monkeypatch.setattr(background_jobs, "enqueue", track)
    async with async_session_factory() as db:
        user = User(password_hash="disabled-test-account", username=f"resource-{uuid4()}", nickname="资料测试")
        other = User(password_hash="disabled-test-account", username=f"resource-{uuid4()}", nickname="其他用户")
        db.add_all([user, other])
        await db.flush()
        outline = Outline(user_id=user.id, domain="Java 泛型", depth_type="hands_on", chapters_json={})
        db.add(outline)
        await db.flush()
        kp = KnowledgePoint(outline_id=outline.id, chapter_index=0, title="泛型上下界", description="extends 与 super")
        db.add(kp)
        await db.commit()
        await discovery.enqueue_initial(db, outline)
        await db.commit()
        run = await db.scalar(select(ResourceCollection).where(ResourceCollection.outline_id == outline.id))
    ai = AsyncMock(
        return_value=ResourcePlanDecision.model_validate(
            {
                "plan": {
                    "outline_id": str(outline.id),
                    "topic": "泛型上下界",
                    "zhihu_query": "Java 泛型 上下界",
                    "web_query": "Java 泛型 上下界 演示",
                }
            }
        )
    )
    monkeypatch.setattr(discovery, "resolve_and_call_ai_json", ai)
    fixture = SimpleNamespace(
        user=user,
        other=other,
        outline=outline,
        kp=kp,
        run=run,
        ai=ai,
        tasks=tasks,
    )
    yield fixture
    async with async_session_factory() as db:
        await db.execute(delete(KpLearningSnapshot).where(KpLearningSnapshot.user_id.in_([user.id, other.id])))
        await db.execute(delete(KnowledgePoint).where(KnowledgePoint.outline_id == outline.id))
        await db.execute(delete(Outline).where(Outline.id == outline.id))
        await db.execute(delete(User).where(User.id.in_([user.id, other.id])))
        await db.execute(delete(BackgroundJob).where(BackgroundJob.id.in_(tasks)))
        await db.commit()
    await engine.dispose()


async def planned(data):
    await discovery.plan_one(data.run.id)
    await discovery.dispatch_pending(data.run.id)
    async with async_session_factory() as db:
        return (await db.scalars(select(ResourceSearch).where(ResourceSearch.collection_id == data.run.id))).all()


@pytest.mark.asyncio
async def test_initial_enqueue_is_atomic_and_idempotent(data):
    async with async_session_factory() as db:
        await discovery.enqueue_initial(db, data.outline)
        await db.commit()
        assert (
            await db.scalar(
                select(func.count()).select_from(ResourceCollection).where(ResourceCollection.user_id == data.user.id)
            )
            == 1
        )
        row = ResourceCollection(
            user_id=data.other.id,
            business_key=f"rollback:{uuid4()}",
            trigger="daily",
            next_attempt_at=discovery.real_now(),
        )
        db.add(row)
        await db.flush()
        identity = row.id
        await db.rollback()
        assert await db.get(ResourceCollection, identity) is None


@pytest.mark.asyncio
async def test_concurrent_planners_and_dispatchers_emit_only_two_tasks(data):
    await asyncio.gather(discovery.plan_one(data.run.id), discovery.plan_one(data.run.id))
    await asyncio.gather(discovery.dispatch_pending(data.run.id), discovery.dispatch_pending(data.run.id))
    assert data.ai.await_count == 1
    async with async_session_factory() as db:
        searches = (await db.scalars(select(ResourceSearch).where(ResourceSearch.collection_id == data.run.id))).all()
        assert {s.source for s in searches} == {"zhihu", "web"}
        tasks = (
            await db.scalars(select(BackgroundJob).where(BackgroundJob.id.in_([s.task_id for s in searches])))
        ).all()
        assert len(tasks) == 2
        assert all(t.payload["limit"] == 4 and t.payload["candidate_limit"] == 20 for t in tasks)


@pytest.mark.asyncio
async def test_deleted_goal_cancels_initial_without_ai(data):
    async with async_session_factory() as db:
        await db.execute(delete(KnowledgePoint).where(KnowledgePoint.id == data.kp.id))
        await db.execute(delete(Outline).where(Outline.id == data.outline.id))
        await db.commit()
    await discovery.plan_one(data.run.id)
    data.ai.assert_not_awaited()
    async with async_session_factory() as db:
        assert (await db.get(ResourceCollection, data.run.id)).status == "cancelled"


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["pause", "revision"])
async def test_goal_changed_while_planning_is_not_dispatched(data, change):
    decision = data.ai.return_value

    async def edit_goal(**kwargs):
        async with async_session_factory() as db:
            outline = await db.get(Outline, data.outline.id)
            if change == "pause":
                outline.status = "paused"
            else:
                outline.revision += 1
            await db.commit()
        return decision

    data.ai.side_effect = edit_goal
    await discovery.plan_one(data.run.id)
    await discovery.dispatch_pending(data.run.id)
    assert not data.tasks
    async with async_session_factory() as db:
        assert (await db.get(ResourceCollection, data.run.id)).status == "cancelled"


@pytest.mark.asyncio
async def test_out_of_scope_ai_target_is_rejected_and_retried(data):
    data.ai.return_value.plan.outline_id = uuid4()
    await discovery.plan_one(data.run.id)
    async with async_session_factory() as db:
        row = await db.get(ResourceCollection, data.run.id)
        assert row.status == "pending" and row.attempts == 1
        assert not (await db.scalars(select(ResourceSearch).where(ResourceSearch.collection_id == row.id))).all()


@pytest.mark.asyncio
async def test_daily_window_deduplication_and_unchanged_snapshot_skip(data, monkeypatch):
    monkeypatch.setattr(clock, "local_now", lambda: discovery.real_now().replace(hour=5))
    monkeypatch.setattr(clock, "today", lambda: discovery.real_now().date())
    async with async_session_factory() as db:
        db.add(
            KpLearningSnapshot(user_id=data.user.id, kp_id=data.kp.id, summary="混淆泛型上下界", summary_status="ready")
        )
        await db.commit()
        await discovery.enqueue_daily(db, data.user.id)
        assert not await db.scalar(
            select(ResourceCollection.id).where(
                ResourceCollection.user_id == data.user.id, ResourceCollection.trigger == "daily"
            )
        )
    monkeypatch.setattr(clock, "local_now", lambda: discovery.real_now().replace(hour=6))
    async with async_session_factory() as db:
        await discovery.enqueue_daily(db, data.user.id)
        await discovery.enqueue_daily(db, data.user.id)
        rows = (
            await db.scalars(
                select(ResourceCollection).where(
                    ResourceCollection.user_id == data.user.id, ResourceCollection.trigger == "daily"
                )
            )
        ).all()
        assert len(rows) == 1
        identity = rows[0].id
    await discovery.plan_one(identity)
    async with async_session_factory() as db:
        run = await db.get(ResourceCollection, identity)
        run.status = "complete"
        second = ResourceCollection(
            user_id=data.user.id,
            business_key=f"daily:test:{uuid4()}",
            trigger="daily",
            next_attempt_at=discovery.real_now(),
        )
        db.add(second)
        await db.commit()
        second_id = second.id
    await discovery.plan_one(second_id)
    assert data.ai.await_count == 1
    async with async_session_factory() as db:
        assert (await db.get(ResourceCollection, second_id)).status == "skipped"


@pytest.mark.asyncio
async def test_expired_claim_recovers_and_old_planner_is_fenced(data):
    started, resume = asyncio.Event(), asyncio.Event()
    decision = data.ai.return_value

    async def delayed(**kwargs):
        started.set()
        await resume.wait()
        return decision

    data.ai.side_effect = delayed
    first = asyncio.create_task(discovery.plan_one(data.run.id))
    await started.wait()
    async with async_session_factory() as db:
        run = await db.get(ResourceCollection, data.run.id)
        run.lease_until = discovery.real_now() - timedelta(seconds=1)
        await db.commit()
    data.ai.side_effect = None
    await discovery.plan_one(data.run.id)
    resume.set()
    await first
    async with async_session_factory() as db:
        assert (
            await db.scalar(
                select(func.count()).select_from(ResourceSearch).where(ResourceSearch.collection_id == data.run.id)
            )
            == 2
        )


@pytest.mark.asyncio
async def test_api_read_never_dispatches_and_requires_auth(data):
    app = FastAPI()
    app.include_router(router)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get("/resources")).status_code == 401
        app.dependency_overrides[get_current_user] = lambda: data.user
        assert (await client.get("/resources")).json()["items"] == []
        assert (await client.get("/resources?cursor=invalid")).status_code == 422
        data.ai.assert_not_awaited()
        assert not data.tasks


@pytest.mark.asyncio
async def test_feed_exposes_content_time_in_descending_order(data):
    async with async_session_factory() as db:
        for index, metadata in enumerate(
            [
                {"create_time": 1735689600, "edit_time": 1767225600},
                {"edit_time": 1767225600},
                None,
            ]
        ):
            db.add(
                ResourceItem(
                    user_id=data.user.id,
                    identity=f"content-time-{index}",
                    source="zhihu" if index == 0 else "web",
                    title=f"内容时间{index}",
                    publisher="作者",
                    url=f"https://example.com/article/{index}",
                    source_metadata=metadata,
                    published_at=data.run.created_at,
                    collected_at=clock.now(),
                    position=index,
                )
            )
        await db.commit()
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_current_user] = lambda: data.user
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/resources")
    assert response.status_code == 200
    items = response.json()["items"]
    assert [item["title"] for item in items] == ["内容时间1", "内容时间0", "内容时间2"]
    assert [item["content_at"] for item in items] == ["2026-01-01T00:00:00Z", "2025-01-01T00:00:00Z", None]


@pytest.mark.asyncio
@pytest.mark.parametrize("limit", [1, 2, 4])
async def test_content_time_pagination_handles_ties_invalid_values_and_legacy_cursor(data, limit):
    # Deliberately mix insertion order, collection times, positions and content times.
    cases = [
        (1, "同时间同位置A", {"create_time": 1735689600}, 0, 0),
        (2, "同时间同位置B", {"create_time": 1735689600}, 0, 0),
        (3, "较晚位置", {"create_time": 1735689600}, 0, 1),
        (4, "较新内容", {"create_time": 1767225600}, 0, 3),
        (5, "同时间新批次", {"create_time": 1767225600}, 1, 9),
        (6, "更新时间回退", {"create_time": 0, "edit_time": 1704067200}, 0, 0),
        (7, "越界回退", {"create_time": 10**40, "edit_time": 1672531200}, 0, 0),
        (8, "无时间新批次", None, 3, 0),
        (9, "布尔和负值", {"create_time": True, "edit_time": -1}, 0, 0),
        (10, "字符串和小数", {"create_time": "1767225600", "edit_time": 1767225600.5}, 0, 1),
        (11, "零和越界", {"create_time": 0, "edit_time": 253402300800}, 0, 2),
    ]
    expected = [
        "同时间新批次",
        "较新内容",
        "同时间同位置B",
        "同时间同位置A",
        "较晚位置",
        "更新时间回退",
        "越界回退",
        "无时间新批次",
        "布尔和负值",
        "字符串和小数",
        "零和越界",
    ]
    async with async_session_factory() as db:
        for identity, title, metadata, day_offset, position in cases:
            db.add(
                ResourceItem(
                    id=UUID(int=identity),
                    user_id=data.user.id,
                    identity=f"time-order-{identity}",
                    source="zhihu",
                    title=title,
                    publisher="作者",
                    url=f"https://example.com/{identity}",
                    source_metadata=metadata,
                    published_at=data.run.created_at + timedelta(days=day_offset),
                    collected_at=clock.now(),
                    position=position,
                )
            )
        db.add(
            ResourceItem(
                user_id=data.other.id,
                identity="other-time-order",
                source="web",
                title="其他用户",
                publisher="",
                url="https://example.com/other",
                source_metadata={"create_time": 1893456000},
                published_at=data.run.created_at,
                collected_at=clock.now(),
                position=0,
            )
        )
        await db.commit()
        seen, cursor = [], None
        for _ in range(20):
            page = await resources.get_feed(db, data.user.id, cursor, limit)
            seen.extend(item.title for item in page.items)
            cursor = page.next_cursor
            if cursor is None:
                break
        assert cursor is None
        assert seen == expected
        assert len(seen) == len(set(seen))

        # Old clients can finish paging from an existing, owner-scoped boundary.
        boundary = await db.get(ResourceItem, UUID(int=1))
        legacy = (
            base64.urlsafe_b64encode(
                json.dumps([boundary.published_at.isoformat(), boundary.position, str(boundary.id)]).encode()
            )
            .decode()
            .rstrip("=")
        )
        remainder = await resources.get_feed(db, data.user.id, legacy, 40)
        assert [item.title for item in remainder.items] == expected[4:]
        with pytest.raises(HTTPException) as invalid:
            await resources.get_feed(db, data.other.id, legacy, 40)
        assert invalid.value.status_code == 422


@pytest.mark.asyncio
async def test_keyset_pagination_and_duplicate_link_identity(data):
    async with async_session_factory() as db:
        for index in range(8):
            db.add(
                ResourceItem(
                    user_id=data.user.id,
                    identity=f"test-{index}",
                    source="wechat",
                    title=str(index),
                    publisher="作者",
                    url=f"https://mp.weixin.qq.com/s/{'a' * 16}{index}",
                    published_at=data.run.created_at,
                    collected_at=clock.now(),
                    position=index,
                )
            )
        await db.commit()
        seen, cursor = [], None
        for _ in range(3):
            page = await resources.get_feed(db, data.user.id, cursor, 3)
            seen.extend(i.title for i in page.items)
            cursor = page.next_cursor
        assert seen == [str(i) for i in range(8)] and cursor is None
    assert resources.canonical_url("https://mp.weixin.qq.com/s?sn=a&mid=1&idx=1&__biz=x") == resources.canonical_url(
        "https://mp.weixin.qq.com/s?__biz=x&idx=1&mid=1&sn=a"
    )


@pytest.mark.parametrize("cursor", ["-", "W10", "eyJhIjoxfQ", "x" * 300])
def test_malformed_cursors(cursor):
    with pytest.raises(HTTPException):
        resources.decode_cursor(cursor)


@pytest.mark.asyncio
async def test_official_executor_two_rounds_without_external_workers(data, monkeypatch):
    from app.schemas.official_search import OfficialFilterDecision
    from app.schemas.zhihu import ZhihuSearchResult
    from app.services import official_search

    searches = sorted(await planned(data), key=lambda search: search.source)
    first, second = searches
    first_channel, second_channel = first.source, second.source
    calls = []

    class API:
        async def global_search(self, query, count):
            return await self.zhihu_search(query, count)

        async def zhihu_search(self, query, count):
            calls.append(query)
            number = len(calls)
            return ZhihuSearchResult.model_validate(
                {
                    "HasMore": False,
                    "Items": [
                        {
                            "Title": f"<em>Java</em> 泛型讲解{number}-{rank}",
                            "ContentType": "Article",
                            "ContentID": f"{number}-{rank}",
                            "ContentText": "上下界示例与原理",
                            "CreateTime": 1735689600,
                            "EditTime": 1767225600,
                            "Url": f"https://zhuanlan.zhihu.com/p/{number}{rank}?utm_source=test",
                        }
                        for rank in (1, 2)
                    ],
                }
            )

    async def select_items(**kwargs):
        content = json.loads(kwargs["messages"][1]["content"])
        last = content["round"] == 2
        return OfficialFilterDecision(
            # A model may return preferred candidates in reverse order; preserve API order instead.
            selected_ids=[row["candidate_id"] for row in reversed(content["candidates"])],
            next_action="stop" if last else "rewrite",
            next_query=None if last else "Java 泛型上下界 示例",
        )

    monkeypatch.setattr(official_search, "ZhihuSearchClient", API)
    monkeypatch.setattr(official_search, "resolve_and_call_ai_json_schema", select_items)
    assert await background_jobs.execute(first.task_id)
    async with async_session_factory() as db:
        task = await db.get(BackgroundJob, first.task_id)
        assert task.status == "succeeded"
        assert task.checkpoint["finished"] and len(task.checkpoint["rounds"]) == 2
        assert all("reason" not in entry["decision"] for entry in task.checkpoint["rounds"])
        items = (await db.scalars(select(ResourceItem).where(ResourceItem.user_id == data.user.id))).all()
        assert len(items) == 4 and all(item.source == "zhihu" for item in items)
        ordered = sorted(items, key=lambda item: item.position)
        assert [item.position for item in ordered] == [0, 1, 2, 3]
        assert [item.source_metadata["search"]["rank"] for item in ordered] == [1, 2, 1, 2]
        assert [item.source_metadata["search"]["round"] for item in ordered] == [1, 1, 2, 2]
        assert all("utm_source=test" in item.url for item in items)
        assert any(item.source_metadata["search"]["round"] == 2 for item in items)
        assert all("rewrite_reason" not in item.source_metadata["search"] for item in items)
        assert all("<em>" not in item.title for item in items)
    assert len(calls) == 2
    assert second_channel != first_channel
    assert await background_jobs.execute(second.task_id)
    assert len(calls) == 4
    async with async_session_factory() as db:
        feed = await resources.get_feed(db, data.user.id, None, 20)
        assert all(item.content_at.isoformat() == "2025-01-01T00:00:00+00:00" for item in feed.items)
        ordered = [await db.get(ResourceItem, item.id) for item in feed.items]
        assert [item.position for item in ordered] == list(range(8))
        assert [item.source_metadata["search"]["channel"] for item in ordered] == [first_channel] * 4 + [
            second_channel
        ] * 4
        assert [item.source_metadata["search"]["rank"] for item in ordered] == [1, 2, 1, 2] * 2
        cursor, paged = None, []
        while True:
            page = await resources.get_feed(db, data.user.id, cursor, 3)
            paged.extend(item.id for item in page.items)
            cursor = page.next_cursor
            if cursor is None:
                break
        assert paged == [item.id for item in ordered]
    assert not await background_jobs.execute(first.task_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["api", "ai"])
async def test_official_unknown_response_is_not_replayed(data, monkeypatch, phase):
    from app.schemas.official_search import OfficialRound
    from app.services import official_search

    search = (await planned(data))[0]
    async with async_session_factory.begin() as db:
        job = await db.get(BackgroundJob, search.task_id)
        job.status = "running"
    round_state = OfficialRound(
        query=job.payload["query"],
        requested=10,
        api_started=True,
        rows=[] if phase == "ai" else None,
        ai_started=phase == "ai",
    )
    async with async_session_factory() as db:
        attempt = await db.get(BackgroundJob, job.id)
        attempt.checkpoint = {"rounds": [round_state.model_dump(mode="json")], "warnings": [], "finished": False}
        await db.commit()

    class ForbiddenAPI:
        async def zhihu_search(self, *args, **kwargs):
            pytest.fail("Unknown paid search must not be repeated")

    async def forbidden_ai(**kwargs):
        pytest.fail("Unknown AI response must not be repeated")

    monkeypatch.setattr(official_search, "resolve_and_call_ai_json_schema", forbidden_ai)
    result = await official_search.filter_search(job, client=ForbiddenAPI())
    assert not result["items"] and not result["complete"]
    assert any("未重复" in warning for warning in result["warnings"])
    await background_jobs.cancel(job.id)
    with pytest.raises(ValueError):
        await official_search.save_checkpoint(job, {})
