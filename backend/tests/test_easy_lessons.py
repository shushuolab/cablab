"""轻松一课 API 单元测试。"""

from pathlib import Path
from uuid import UUID, uuid4

import pytest
from app.api import deps
from app.api.v1 import easy_lessons
from app.main import app
from app.models.easy_lesson import EasyLesson
from app.services import easy_lesson_service
from app.services.storage import LocalStorageBackend
from httpx import ASGITransport, AsyncClient


class _FakeUser:
    def __init__(self, user_id: UUID | None = None) -> None:
        self.id = user_id or uuid4()


@pytest.fixture
def auth_override():
    """临时替换认证依赖, 测试结束后恢复。"""
    original_overrides = dict(app.dependency_overrides)
    yield
    app.dependency_overrides.clear()
    app.dependency_overrides.update(original_overrides)


@pytest.mark.asyncio
async def test_get_lesson_audio_local_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, auth_override) -> None:
    """本地存储模式下 /audio 返回 FileResponse。"""
    lesson_id = uuid4()
    user_id = uuid4()
    fake_user = _FakeUser(user_id)

    fake_lesson = EasyLesson(
        id=lesson_id,
        user_id=user_id,
        outline_id=uuid4(),
        kp_id=uuid4(),
        status="ready",
        audio_filename=f"{lesson_id}.mp3",
    )

    async def fake_get_lesson_detail(_db, _uid, _lid):
        return fake_lesson

    monkeypatch.setattr(easy_lesson_service, "get_lesson_detail", fake_get_lesson_detail)
    monkeypatch.setattr(
        easy_lessons,
        "get_storage_backend",
        lambda: LocalStorageBackend(str(tmp_path)),
    )
    app.dependency_overrides[deps.get_current_user] = lambda: fake_user

    (tmp_path / f"{lesson_id}.mp3").write_bytes(b"fake mp3 data")

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get(f"/api/v1/easy-lessons/{lesson_id}/audio")

    assert resp.status_code == 200
    assert resp.headers["content-type"] == "audio/mpeg"
    assert resp.content == b"fake mp3 data"


@pytest.mark.asyncio
async def test_get_lesson_audio_oss_redirect(monkeypatch: pytest.MonkeyPatch, auth_override) -> None:
    """OSS 存储模式下 /audio 返回 302 跳转到签名 URL。"""
    lesson_id = uuid4()
    user_id = uuid4()
    fake_user = _FakeUser(user_id)

    fake_lesson = EasyLesson(
        id=lesson_id,
        user_id=user_id,
        outline_id=uuid4(),
        kp_id=uuid4(),
        status="ready",
        audio_filename=f"{lesson_id}.mp3",
    )

    class _FakeOSSBackend:
        async def get_download_url(self, _key: str) -> str:
            return "https://oss.example.com/bucket/signed-url"

        def get_local_path(self, _key: str) -> None:
            return None

    async def fake_get_lesson_detail(_db, _uid, _lid):
        return fake_lesson

    monkeypatch.setattr(easy_lesson_service, "get_lesson_detail", fake_get_lesson_detail)
    monkeypatch.setattr(easy_lessons, "get_storage_backend", _FakeOSSBackend)
    app.dependency_overrides[deps.get_current_user] = lambda: fake_user

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
        follow_redirects=False,
    ) as client:
        resp = await client.get(f"/api/v1/easy-lessons/{lesson_id}/audio")

    assert resp.status_code in (302, 307)
    assert resp.headers["location"] == "https://oss.example.com/bucket/signed-url"


_TIMELINE_FIXTURE = {
    "version": 1,
    "beats": [
        {"text": "段一", "start": 3.4, "end": 8.0, "sentences": [{"text": "句一", "start": 3.4, "end": 5.0}]},
        {"text": "段二", "start": 8.0, "end": 12.0, "sentences": []},
    ],
}


def _fake_timeline_lesson(lesson_id, user_id, timeline_json):
    return EasyLesson(
        id=lesson_id,
        user_id=user_id,
        outline_id=uuid4(),
        kp_id=uuid4(),
        status="ready",
        audio_filename=f"{lesson_id}.mp3",
        sections_finalized=1,
        total_sections=1,
        audio_size_bytes=100,
        timeline_json=timeline_json,
    )


@pytest.mark.asyncio
async def test_get_lesson_timeline_full_and_incremental(monkeypatch: pytest.MonkeyPatch, auth_override) -> None:
    """/timeline 全量拉取 + after_beat 增量切片; audio-check 携带 timeline_beats。"""
    lesson_id = uuid4()
    fake_user = _FakeUser(uuid4())
    fake_lesson = _fake_timeline_lesson(lesson_id, fake_user.id, _TIMELINE_FIXTURE)

    async def fake_get_lesson_detail(_db, _uid, _lid):
        return fake_lesson

    monkeypatch.setattr(easy_lesson_service, "get_lesson_detail", fake_get_lesson_detail)
    app.dependency_overrides[deps.get_current_user] = lambda: fake_user

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get(f"/api/v1/easy-lessons/{lesson_id}/timeline")
        assert resp.status_code == 200
        body = resp.json()
        assert body["version"] == 1
        assert body["total_beats"] == 2
        assert body["is_complete"] is True
        assert [b["text"] for b in body["beats"]] == ["段一", "段二"]
        assert body["beats"][0]["sentences"] == [{"text": "句一", "start": 3.4, "end": 5.0}]

        # 增量: after_beat=1 只返回新 beat, total_beats 仍是全量计数
        resp2 = await client.get(f"/api/v1/easy-lessons/{lesson_id}/timeline", params={"after_beat": 1})
        body2 = resp2.json()
        assert [b["text"] for b in body2["beats"]] == ["段二"]
        assert body2["total_beats"] == 2

        # after_beat 超出全量: 空切片 (幂等轮询安全)
        resp3 = await client.get(f"/api/v1/easy-lessons/{lesson_id}/timeline", params={"after_beat": 9})
        assert resp3.json()["beats"] == []

        # audio-check 携带时间轴 beat 计数 (流式轮询的增量信号)
        check = await client.get(f"/api/v1/easy-lessons/{lesson_id}/audio-check")
        assert check.json()["timeline_beats"] == 2


@pytest.mark.asyncio
async def test_get_lesson_timeline_legacy_lesson_returns_empty(monkeypatch: pytest.MonkeyPatch, auth_override) -> None:
    """旧课堂 (timeline_json NULL): beats 为空, 前端回落静态文稿。"""
    lesson_id = uuid4()
    fake_user = _FakeUser(uuid4())
    fake_lesson = _fake_timeline_lesson(lesson_id, fake_user.id, None)

    async def fake_get_lesson_detail(_db, _uid, _lid):
        return fake_lesson

    monkeypatch.setattr(easy_lesson_service, "get_lesson_detail", fake_get_lesson_detail)
    app.dependency_overrides[deps.get_current_user] = lambda: fake_user

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get(f"/api/v1/easy-lessons/{lesson_id}/timeline")
        body = resp.json()
        assert resp.status_code == 200
        assert body["beats"] == []
        assert body["total_beats"] == 0
        check = await client.get(f"/api/v1/easy-lessons/{lesson_id}/audio-check")
        assert check.json()["timeline_beats"] == 0
