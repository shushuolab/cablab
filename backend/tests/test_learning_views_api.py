"""真实学习图谱、成长查询和每日课堂状态 HTTP 回归。"""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

import httpx
import pytest
import pytest_asyncio
from app.core.clock import now, today
from app.core.database import async_session_factory
from app.core.security import create_access_token
from app.main import app
from app.models.easy_lesson import EasyLesson
from app.models.knowledge_point import KnowledgePoint
from app.models.lesson_reservation import LessonReservation
from app.models.lesson_schedule import LessonScheduleRun
from app.models.outline import Outline
from app.models.question import Question
from app.models.response import Response
from app.models.session import Session
from app.models.user import User
from app.services.account_service import delete_account
from app.services.lesson_schedule import SKIPPED_UNPLAYED_PREVIOUS

from tests.clock_fixture import set_test_time

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def learning_users():
    owner_id, outsider_id, target_id = (uuid4() for _ in range(3))
    async with async_session_factory() as db:
        db.add_all(
            [
                User(
                    password_hash="disabled-test-account",
                    id=user_id,
                    username=f"views-{user_id.hex[:20]}",
                    nickname="学习查询",
                )
                for user_id in (owner_id, outsider_id)
            ]
        )
        await db.flush()
        db.add(Outline(id=target_id, user_id=owner_id, domain="数据结构", chapters_json=[{"title": "线性结构"}]))
        await db.commit()

    def auth(user_id):
        return {"Authorization": f"Bearer {create_access_token({'sub': str(user_id)})}"}

    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test", headers=auth(owner_id)
        ) as client:
            yield SimpleNamespace(
                client=client, owner=owner_id, outsider=outsider_id, target=target_id, other_auth=auth(outsider_id)
            )
    finally:
        async with async_session_factory() as db:
            for user_id in (owner_id, outsider_id):
                await delete_account(db, await db.get(User, user_id))
            await db.commit()


async def test_knowledge_graph_exposes_ordered_current_points_and_their_answer_statistics(learning_users):
    env = learning_users
    url = f"/api/v1/outlines/{env.target}/graph"
    empty = (await env.client.get(url)).json()
    assert empty["kp_stats"]["total"] == 0
    assert empty["chapters"][0]["children"] == []

    async with async_session_factory() as db:
        answered = KnowledgePoint(
            outline_id=env.target, title="栈", chapter_index=0, order_index=1, mastery_tag="mastered"
        )
        untested = KnowledgePoint(outline_id=env.target, title="数组", chapter_index=0, order_index=0)
        legacy = KnowledgePoint(
            outline_id=env.target, title="树", chapter_index=2, order_index=0, mastery_tag="partial"
        )
        removed = KnowledgePoint(
            outline_id=env.target, title="已移除", chapter_index=0, order_index=2, removed_at=now()
        )
        session = Session(user_id=env.owner, kp_queue=[])
        db.add_all([answered, untested, legacy, removed, session])
        await db.flush()
        for index, verdict in enumerate(("ai_incorrect", "ai_correct")):
            question = Question(
                outline_id=env.target, kp_id=answered.id, content_json={"stem": f"栈题{index}"}, standard_answer="A"
            )
            db.add(question)
            await db.flush()
            db.add(Response(question_id=question.id, session_id=session.id, user_answer="A", final_verdict=verdict))
        await db.commit()

    response = await env.client.get(url)
    assert response.status_code == 200, response.text
    graph = response.json()
    assert graph["outline_id"] == str(env.target)
    assert {k: graph["kp_stats"][k] for k in ("total", "mastered", "partial", "unknown")} == {
        "total": 3,
        "mastered": 1,
        "partial": 1,
        "unknown": 1,
    }
    assert [chapter["title"] for chapter in graph["chapters"]] == ["线性结构", "第 3 章"]
    assert [[node["title"] for node in chapter["children"]] for chapter in graph["chapters"]] == [
        ["数组", "栈"],
        ["树"],
    ]
    untouched, measured = graph["chapters"][0]["children"]
    assert untouched["stats"] is None
    assert measured["stats"]["total_answered"] == 2
    assert measured["stats"]["correct_rate"] == 0.5 and measured["stats"]["last_answered"]
    assert (await env.client.get(url, headers=env.other_auth)).status_code == 404
    assert (await env.client.get(f"/api/v1/outlines/{uuid4()}/graph")).status_code == 404


async def test_answer_follow_up_greeting_is_idempotent_and_dialogue_stays_private(learning_users):
    env = learning_users
    async with async_session_factory() as db:
        kp = KnowledgePoint(outline_id=env.target, title="栈", chapter_index=0, order_index=0)
        session = Session(user_id=env.owner, kp_queue=[])
        db.add_all([kp, session])
        await db.flush()
        question = Question(outline_id=env.target, kp_id=kp.id, content_json={"stem": "栈的操作"}, standard_answer="A")
        db.add(question)
        await db.flush()
        answer = Response(question_id=question.id, session_id=session.id, user_answer="B", final_verdict="ai_incorrect")
        db.add(answer)
        await db.commit()

    collection = "/api/v1/disputes"
    by_answer = f"{collection}/by-response/{answer.id}"
    start = f"{collection}/from-response/{answer.id}"
    assert (await env.client.get(by_answer)).status_code == 404
    assert (await env.client.post(start, headers=env.other_auth)).status_code == 404
    created = await env.client.post(start)
    assert created.status_code == 201, created.text
    assert created.json()["response_id"] == str(answer.id) and created.json()["dialogue"] == []

    greeting = f"{collection}/{created.json()['id']}/greeting"
    assert (await env.client.post(greeting, headers=env.other_auth)).status_code == 403
    assert (await env.client.get(by_answer, headers=env.other_auth)).status_code == 404
    reply = await env.client.post(greeting)
    assert reply.status_code == 200, reply.text
    assert len(reply.json()["dialogue"]) == 1
    assert reply.json()["dialogue"][0]["role"] == "ai"
    assert (await env.client.post(greeting)).json() == reply.json()
    assert (await env.client.get(by_answer)).json() == reply.json()


async def test_daily_lesson_rules_are_private_and_deleting_twice_is_safe(learning_users):
    env = learning_users
    collection = "/api/v1/lesson-schedules"
    path = f"{collection}/{env.target}"
    params = {"local_time": "22:00", "timezone": "Asia/Shanghai", "duration_minutes": 10}
    assert (await env.client.get(collection)).json() == {"schedules": []}
    assert (await env.client.put(path, json={**params, "local_time": "24:00"})).status_code == 422
    assert (await env.client.put(path, json={**params, "timezone": "bad/zone"})).status_code == 422
    assert (await env.client.put(path, json=params, headers=env.other_auth)).status_code == 404
    created = await env.client.put(path, json=params)
    assert created.status_code == 200, created.text
    assert created.json()["outline_id"] == str(env.target)
    assert [
        (row["local_time"], row["duration_minutes"]) for row in (await env.client.get(collection)).json()["schedules"]
    ] == [("22:00", 10)]
    assert (await env.client.get(collection, headers=env.other_auth)).json() == {"schedules": []}
    assert (await env.client.get(f"{path}/today")).json()["status"] == "pending"
    assert (await env.client.delete(path, headers=env.other_auth)).status_code == 404
    for _ in range(2):
        assert (await env.client.delete(path)).json() == {"ok": True}
    assert (await env.client.get(f"{path}/today")).json()["status"] == "unavailable"


async def test_daily_lesson_status_follows_reservation_and_illustration_delivery(learning_users):
    env = learning_users
    set_test_time(datetime(2026, 4, 3, 4, tzinfo=UTC))
    path = f"/api/v1/lesson-schedules/{env.target}"
    rule = await env.client.put(path, json={"local_time": "20:00", "timezone": "Asia/Shanghai"})
    assert rule.status_code == 200, rule.text
    async with async_session_factory() as db:
        run = LessonScheduleRun(
            schedule_id=UUID(rule.json()["id"]), local_date=today(), result=SKIPPED_UNPLAYED_PREVIOUS
        )
        db.add(run)
        kp = KnowledgePoint(outline_id=env.target, title="栈", chapter_index=0, order_index=0)
        db.add(kp)
        await db.commit()
    assert (await env.client.get(f"{path}/today")).json() == {"status": "skipped", "lesson_id": None, "message": None}

    async with async_session_factory() as db:
        row = await db.get(LessonScheduleRun, run.id)
        reservation = LessonReservation(
            user_id=env.owner,
            outline_id=env.target,
            kp_id=kp.id,
            scheduled_at=now() + timedelta(hours=3),
            start_generation_at=now(),
            status="failed",
            fail_reason="准备失败",
        )
        db.add(reservation)
        await db.flush()
        row.reservation_id = reservation.id
        await db.commit()
    assert (await env.client.get(f"{path}/today")).json() == {
        "status": "failed",
        "lesson_id": None,
        "message": "准备失败",
    }

    async with async_session_factory() as db:
        lesson = EasyLesson(
            user_id=env.owner,
            outline_id=env.target,
            kp_id=kp.id,
            lesson_date=today(),
            status="ready",
            presentation_mode="illustrated",
            visual_status="generating",
        )
        db.add(lesson)
        await db.flush()
        row = await db.get(LessonReservation, reservation.id)
        row.lesson_id = lesson.id
        row.status = "ready"
        row.fail_reason = None
        await db.commit()
    assert (await env.client.get(f"{path}/today")).json()["status"] == "preparing"
    for visual_state, expected in (("failed", "failed"), ("ready", "ready")):
        async with async_session_factory() as db:
            row = await db.get(EasyLesson, lesson.id)
            row.visual_status = visual_state
            await db.commit()
        delivered = (await env.client.get(f"{path}/today")).json()
        assert delivered["status"] == expected and delivered["lesson_id"] == str(lesson.id)
