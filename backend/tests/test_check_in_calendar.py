"""打卡日历的日期边界、账号隔离与连续天数。"""

from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

import pytest
import pytest_asyncio
from app.api.deps import get_current_user
from app.core.config import get_settings
from app.core.database import async_session_factory, engine, get_db
from app.main import app
from app.models.session import Session
from app.models.user import User
from app.services import stats
from httpx import ASGITransport, AsyncClient


@pytest_asyncio.fixture
async def calendar_client(monkeypatch):
    monkeypatch.setattr(get_settings(), "default_timezone", "Asia/Shanghai")
    monkeypatch.setattr(stats, "today", lambda: date(2027, 1, 7))
    async with async_session_factory() as db:
        user = User(
            password_hash="disabled-test-account", id=uuid4(), username=f"calendar-{uuid4()}", nickname="打卡测试"
        )
        other = User(
            password_hash="disabled-test-account", id=uuid4(), username=f"calendar-{uuid4()}", nickname="其他账号"
        )
        db.add_all([user, other])
        await db.flush()

        async def current_user():
            return user

        async def current_db():
            yield db

        monkeypatch.setitem(app.dependency_overrides, get_current_user, current_user)
        monkeypatch.setitem(app.dependency_overrides, get_db, current_db)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            yield client, db, user, other
        await db.rollback()
    await engine.dispose()


def completed(user, at, status="completed"):
    return Session(
        user_id=user.id,
        status=status,
        started_at=at - timedelta(minutes=5),
        ended_at=at,
        completed_count=1,
    )


@pytest.mark.asyncio
async def test_check_ins_boundaries_and_isolation(calendar_client):
    client, db, user, other = calendar_client
    db.add_all(
        [
            # 上海时间 11 月 1 日零点，跨年后的三个月范围下界。
            completed(user, datetime(2026, 10, 31, 16, tzinfo=UTC)),
            completed(user, datetime(2026, 10, 31, 15, 59, tzinfo=UTC)),
            completed(user, datetime(2026, 12, 31, 4, tzinfo=UTC)),
            completed(user, datetime(2027, 1, 6, 3, tzinfo=UTC)),
            completed(user, datetime(2027, 1, 6, 8, tzinfo=UTC)),
            completed(user, datetime(2027, 1, 6, 16, tzinfo=UTC)),
            completed(user, datetime(2027, 1, 7, 16, tzinfo=UTC)),  # 本地明天
            completed(user, datetime(2027, 1, 5, 4, tzinfo=UTC), "in_progress"),
            completed(user, datetime(2027, 1, 4, 4, tzinfo=UTC), "expired"),
            Session(user_id=user.id, status="completed", ended_at=None),
            completed(other, datetime(2027, 1, 3, 4, tzinfo=UTC)),
        ]
    )
    await db.flush()
    response = await client.get("/api/v1/stats/check-ins")
    assert response.status_code == 200, response.text
    assert response.json() == {
        "today": "2027-01-07",
        "timezone": "Asia/Shanghai",
        "checked_dates": ["2026-11-01", "2026-12-31", "2027-01-06", "2027-01-07"],
        "current_streak": 2,
    }


@pytest.mark.asyncio
async def test_empty_calendar_and_yesterday_streak(calendar_client):
    client, db, user, _ = calendar_client
    data = (await client.get("/api/v1/stats/check-ins")).json()
    assert data["checked_dates"] == []
    assert data["current_streak"] == 0
    db.add_all(
        [
            completed(user, datetime(2027, 1, 5, 4, tzinfo=UTC)),
            completed(user, datetime(2027, 1, 6, 4, tzinfo=UTC)),
        ]
    )
    await db.flush()
    data = (await client.get("/api/v1/stats/check-ins")).json()
    assert data["checked_dates"] == ["2027-01-05", "2027-01-06"]
    assert data["current_streak"] == 2


@pytest.mark.asyncio
async def test_check_ins_requires_login():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/api/v1/stats/check-ins")
    assert response.status_code == 401
    await engine.dispose()


@pytest.mark.asyncio
async def test_year_long_streak_uses_one_dates_query(calendar_client):
    from sqlalchemy import event

    client, db, user, _ = calendar_client
    last = datetime(2027, 1, 7, tzinfo=UTC)
    db.add_all(completed(user, last - timedelta(days=i)) for i in range(365))
    await db.flush()
    queries = []

    def record(conn, cursor, statement, parameters, context, executemany):
        queries.append(statement)

    connection = (await db.connection()).sync_connection
    event.listen(connection, "before_cursor_execute", record)
    try:
        response = await client.get("/api/v1/stats/check-ins")
    finally:
        event.remove(connection, "before_cursor_execute", record)
    assert response.json()["current_streak"] == 365
    assert len(queries) == 1
