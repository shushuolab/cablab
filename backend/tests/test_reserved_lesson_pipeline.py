"""轻松一课预定流水线 (prepare_reserved_lesson_task) 集成测试。

monkeypatch 文稿生成 / TTS / 存储, 验证非渐进式流水线:
全文生成 (审核要求已融入写作循环) -> 逐节合成 -> .done -> status=ready。
"""

from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import pytest
import pytest_asyncio
from app.core.clock import local_date_of, now
from app.core.config import get_settings
from app.core.database import async_session_factory, engine
from app.models.easy_lesson import EasyLesson
from app.models.knowledge_point import KnowledgePoint
from app.models.lesson_reservation import LessonReservation
from app.models.outline import Outline
from app.models.user import User
from app.services import easy_lesson_service
from app.services.lesson_operations import reserve_lesson
from app.services.script_generator import LessonSection, ScriptBeat
from app.services.storage import LocalStorageBackend
from sqlalchemy import delete, select

_TEST_USERNAME = "reserved_pipeline_user"

_SECTIONS = ["原始第一节", "原始第二节"]


def _mp3_test_audio() -> bytes:
    return (bytes.fromhex("fffba4c0") + bytes(476)) * 50


def _as_lesson_sections(texts: list[str]) -> list[LessonSection]:
    return [LessonSection(text=t) for t in texts]


async def _purge_test_data() -> None:
    async with async_session_factory() as db:
        user_result = await db.execute(select(User).where(User.username == _TEST_USERNAME))
        user = user_result.scalar_one_or_none()
        if user is not None:
            await db.execute(delete(LessonReservation).where(LessonReservation.user_id == user.id))
            await db.execute(delete(EasyLesson).where(EasyLesson.user_id == user.id))
            outline_ids = select(Outline.id).where(Outline.user_id == user.id)
            await db.execute(delete(KnowledgePoint).where(KnowledgePoint.outline_id.in_(outline_ids)))
            await db.execute(delete(Outline).where(Outline.user_id == user.id))
            await db.execute(delete(User).where(User.id == user.id))
        await db.commit()


@pytest_asyncio.fixture(autouse=True)
async def _clean():
    await _purge_test_data()
    yield
    await _purge_test_data()
    await engine.dispose()


@pytest_asyncio.fixture
async def seeded() -> dict:
    """创建用户 + 大纲 + 知识点 + 预定 + 待生成课堂。"""
    async with async_session_factory() as db:
        user = User(password_hash="disabled-test-account", id=uuid4(), username=_TEST_USERNAME, nickname="流水线测试")
        db.add(user)
        await db.flush()
        outline = Outline(id=uuid4(), user_id=user.id, domain="流水线领域")
        db.add(outline)
        await db.flush()
        kp = KnowledgePoint(
            id=uuid4(), outline_id=outline.id, title="流水线知识点", description="描述", chapter_index=1, order_index=1
        )
        db.add(kp)
        await db.flush()

        reservation = LessonReservation(
            id=uuid4(),
            user_id=user.id,
            outline_id=outline.id,
            kp_id=kp.id,
            scheduled_at=now() + timedelta(hours=1),
            start_generation_at=now(),
            duration_minutes=10,
            requirements="多举例子",
            status="generating",
        )
        db.add(reservation)
        await db.flush()

        lesson = EasyLesson(
            ai_trace_key=reservation.ai_trace_key,
            id=uuid4(),
            user_id=user.id,
            outline_id=outline.id,
            kp_id=kp.id,
            status="preparing",
            lesson_date=local_date_of(reservation.scheduled_at),
        )
        db.add(lesson)
        await db.flush()
        reservation.lesson_id = lesson.id
        await reserve_lesson(
            db,
            user.id,
            reservation.ai_trace_key,
            reservation.duration_minutes,
            reservation.presentation_mode,
            outline_id=outline.id,
        )
        await db.commit()
        return {"user": user, "outline": outline, "kp": kp, "reservation": reservation, "lesson": lesson}


@pytest.mark.asyncio
async def test_visual_protocol_is_pinned_when_task_is_queued(seeded, monkeypatch):
    monkeypatch.setattr(get_settings(), "lesson_visual_director_protocol", 3)
    async with async_session_factory() as db:
        await db.delete(await db.get(EasyLesson, seeded["lesson"].id))
        reservation = await db.get(LessonReservation, seeded["reservation"].id)
        reservation.lesson_id = None
        reservation.presentation_mode = "illustrated"
        await reserve_lesson(
            db,
            reservation.user_id,
            reservation.ai_trace_key,
            reservation.duration_minutes,
            "illustrated",
            outline_id=reservation.outline_id,
        )
        await db.flush()
        lesson, needs_generation = await easy_lesson_service.create_reserved_lesson(db, reservation)
        assert needs_generation
        assert lesson.visual_status == "queued" and lesson.visual_draft["director_protocol"] == 3
        reservation.lesson_id = lesson.id
        await db.commit()
        monkeypatch.setattr(get_settings(), "lesson_visual_director_protocol", 2)
        resumed, needs_generation = await easy_lesson_service.create_reserved_lesson(db, reservation)
        assert resumed.id == lesson.id and not needs_generation
        assert resumed.visual_draft["director_protocol"] == 3


@pytest.mark.asyncio
async def test_reserved_pipeline_success(seeded, tmp_path: Path, monkeypatch):
    """全流程: 生成 -> TTS -> ready, 音频与 .done 落盘, 字数时长正确。"""
    gen_calls: dict = {}
    async with async_session_factory() as db:
        outline = await db.get(Outline, seeded["outline"].id)
        outline.learning_preferences = {"style_note": "多用示意图"}
        kp = await db.get(KnowledgePoint, seeded["kp"].id)
        kp.user_note = "少文字，保留必要术语"
        await db.commit()

    async def fake_generate(**kwargs):
        gen_calls.update(kwargs)
        # 首次AI请求前已提交快照；生成过程中用户编辑目标，不应改变本课要求。
        async with async_session_factory() as db:
            current = await db.get(EasyLesson, seeded["lesson"].id)
            assert current.visual_draft["preferences"] == kwargs["preference_snapshot"]
            outline = await db.get(Outline, seeded["outline"].id)
            outline.learning_preferences = {"style_note": "改为纯文字"}
            await db.commit()
        return _as_lesson_sections(list(_SECTIONS))

    async def fake_tts(text, voice, **kwargs):
        yield b"AUDIO[" + text.encode() + b"]"

    monkeypatch.setattr(easy_lesson_service, "generate_reserved_lesson_script", fake_generate)
    monkeypatch.setattr(easy_lesson_service, "stream_speech", fake_tts)
    monkeypatch.setattr(easy_lesson_service, "get_storage_backend", lambda: LocalStorageBackend(str(tmp_path)))

    lesson = seeded["lesson"]
    reservation = seeded["reservation"]
    await easy_lesson_service.prepare_reserved_lesson_task(lesson.id, reservation.id)

    # 文稿生成参数随时长换算 (10 分钟 -> 3500 字 / 3 节)
    target, max_words, sections = easy_lesson_service.lesson_params_from_duration(10)
    assert gen_calls["target_word_count"] == target
    assert gen_calls["max_word_count"] == max_words
    assert gen_calls["num_sections"] == sections
    assert gen_calls["requirements"] == "多举例子"
    assert gen_calls["preference_snapshot"]["requirements"] == "多举例子"
    assert "多用示意图" in gen_calls["preference_snapshot"]["learning_preferences"]
    assert "「流水线知识点」: 少文字，保留必要术语" in gen_calls["preference_snapshot"]["learning_preferences"]
    # 学员数据工具需要知识点 ID 透传 (多知识点课堂以 LessonKp 列表传递)
    assert [k.id for k in gen_calls["kps"]] == [seeded["kp"].id]

    # 课堂就绪
    async with async_session_factory() as db:
        final = await db.get(EasyLesson, lesson.id)
        assert final.status == "ready"
        assert final.script_text == "\n\n".join(_SECTIONS)
        assert final.word_count == len("\n\n".join(_SECTIONS))
        # duration_seconds 含 jingle 音乐时间 (开场/节间/结尾 3 段, 每段约 3s,
        # 随机选曲): 只断言在 正文换算时长 ~ +15s 的区间内
        base_seconds = int(final.word_count / easy_lesson_service.CHARS_PER_MINUTE * 60)
        assert base_seconds <= final.duration_seconds <= base_seconds + 15
        assert final.sections_finalized == len(_SECTIONS)
        assert final.total_sections == 2
        assert final.audio_filename == f"{lesson.id}.mp3"
        assert final.visual_draft["preferences"] == gen_calls["preference_snapshot"]
        assert "纯文字" not in final.visual_draft["preferences"]["learning_preferences"]

        # 预定同事务收敛为就绪, 无需等待调度器传播
        final_res = await db.get(LessonReservation, reservation.id)
        assert final_res.status == "ready"
        assert final_res.fail_reason is None

    # 音频与 .done 标记落盘
    audio_path = tmp_path / f"{lesson.id}.mp3"
    done_path = tmp_path / f"{lesson.id}.mp3.done"
    assert audio_path.exists()
    assert done_path.exists()
    content = audio_path.read_bytes()
    for section in _SECTIONS:
        assert section.encode() in content


@pytest.mark.asyncio
async def test_reserved_pipeline_failure_marks_failed(seeded, tmp_path: Path, monkeypatch):
    """文稿生成抛异常时课堂置 failed。"""

    async def broken_generate(**kwargs):
        raise RuntimeError("生成失败")

    monkeypatch.setattr(easy_lesson_service, "generate_reserved_lesson_script", broken_generate)
    monkeypatch.setattr(easy_lesson_service, "get_storage_backend", lambda: LocalStorageBackend(str(tmp_path)))

    lesson = seeded["lesson"]
    await easy_lesson_service.prepare_reserved_lesson_task(lesson.id, seeded["reservation"].id)

    async with async_session_factory() as db:
        final = await db.get(EasyLesson, lesson.id)
        assert final.status == "failed"
        assert final.progress_stage is None


@pytest.mark.asyncio
async def test_reserved_resume_keeps_cloud_choice_and_replaces_partial_audio(seeded, tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "voice_default", "configured-shared-voice")
    from app.services.lesson_visual_timing import freeze_script

    async with async_session_factory() as db:
        lesson = await db.get(EasyLesson, seeded["lesson"].id)
        lesson.script_json = freeze_script(_as_lesson_sections(_SECTIONS))
        lesson.tts_metadata = {
            "provider": "bailian",
            "script_revision": lesson.script_json["revision"],
            "status": "selected",
        }
        lesson.script_text = "旧的部分文稿"
        await db.commit()
    (tmp_path / f"{seeded['lesson'].id}.mp3").write_bytes(b"OLD_PARTIAL_TAIL" * 1000)

    async def no_writer(**_kwargs):
        raise AssertionError("Frozen script must survive API restart")

    voices = []

    async def cloud(text, voice, **kwargs):
        voices.append(voice)
        if kwargs.get("subtitles_out") is not None:
            kwargs["subtitles_out"].append({"text": text, "start": 0, "end": 1})
        yield _mp3_test_audio()

    monkeypatch.setattr(easy_lesson_service, "generate_reserved_lesson_script", no_writer)
    monkeypatch.setattr(easy_lesson_service, "stream_speech", cloud)
    monkeypatch.setattr(easy_lesson_service, "get_storage_backend", lambda: LocalStorageBackend(str(tmp_path)))
    await easy_lesson_service.prepare_reserved_lesson_task(seeded["lesson"].id, seeded["reservation"].id)
    async with async_session_factory() as db:
        final = await db.get(EasyLesson, seeded["lesson"].id)
        assert final.status == "ready" and final.script_text == "\n\n".join(_SECTIONS)
        assert final.tts_metadata["provider"] == "bailian"
        assert voices == ["configured-shared-voice"] * 2
        assert b"OLD_PARTIAL_TAIL" not in (tmp_path / f"{final.id}.mp3").read_bytes()


@pytest.mark.asyncio
async def test_scheduler_reattaches_frozen_speech_without_duplicate_owner(seeded, monkeypatch):
    from app.services import lesson_scheduler, lesson_tasks
    from app.services.lesson_visual_timing import freeze_script

    async with async_session_factory() as db:
        lesson = await db.get(EasyLesson, seeded["lesson"].id)
        lesson.script_json = freeze_script(_as_lesson_sections(_SECTIONS))
        lesson.tts_metadata = {"script_revision": lesson.script_json["revision"], "status": "dispatching"}
        reservation = await db.get(LessonReservation, seeded["reservation"].id)
        reservation.lesson_id = lesson.id
        await db.commit()
    launched = []
    monkeypatch.setattr(lesson_scheduler, "_launch_generation", lambda *ids: launched.append(ids))
    monkeypatch.setattr(lesson_tasks, "running", lambda _identity: False)
    async with async_session_factory() as db:
        await lesson_scheduler._resume_speech(db)
    assert launched == [(seeded["lesson"].id, seeded["reservation"].id)]
    monkeypatch.setattr(lesson_tasks, "running", lambda _identity: True)
    async with async_session_factory() as db:
        await lesson_scheduler._resume_speech(db)
    assert len(launched) == 1


@pytest.mark.asyncio
async def test_reserved_pipeline_beats_drive_fine_grained_tts(seeded, tmp_path: Path, monkeypatch):
    """beats 契约驱动逐段合成: 演绎指令/节内会话/段尾停顿/高保真编码参数。

    三种节形态同场验证:
      - writer 产出 beats 的节: 每段一次调用, context_text=演绎指令,
        节内共享 section_id (跨节不延续), 每段尾静音;
      - 无 beats 的多段节: 按空行段落拆分兜底 (无演绎指令, 仍有会话与停顿);
      - 单段节: 整节单次调用, 无会话无停顿。
    演绎指令只进 TTS 调用, 绝不落库 (script_text 纯正文)。
    """
    beat_section = LessonSection(
        text="第一段内容\n\n第二段内容",
        beats=[
            ScriptBeat(text="第一段内容", direction="用轻松的语气开场"),
            ScriptBeat(text="第二段内容", direction="放慢语速,郑重收束"),
        ],
    )
    fallback_section = LessonSection(text="甲段\n\n乙段")  # 无 beats -> 段落拆分兜底
    plain_section = LessonSection(text="只有一段")

    async def fake_generate(**kwargs):
        return [beat_section, fallback_section, plain_section]

    tts_calls: list[tuple[str, dict]] = []
    # 真实 MP3 字节 (jingle 资产): 时间轴帧扫描得到真时长, 偏移可精确断言
    from app.services.jingles import get_jingles

    seg_audio = get_jingles()[0].data
    seg_seconds = get_jingles()[0].duration_seconds

    async def fake_tts(text, voice, **kwargs):
        tts_calls.append((text, kwargs))
        subs = kwargs.get("subtitles_out")
        if subs is not None:
            subs.append({"text": text, "start": 0.1, "end": 1.0})
        yield seg_audio

    monkeypatch.setattr(easy_lesson_service, "generate_reserved_lesson_script", fake_generate)
    monkeypatch.setattr(easy_lesson_service, "stream_speech", fake_tts)
    monkeypatch.setattr(easy_lesson_service, "get_storage_backend", lambda: LocalStorageBackend(str(tmp_path)))

    lesson = seeded["lesson"]
    await easy_lesson_service.prepare_reserved_lesson_task(lesson.id, seeded["reservation"].id)

    settings = easy_lesson_service.settings
    # 5 次调用: beats 2 段 + 兜底 2 段 + 单段 1 次
    assert [t for t, _ in tts_calls] == ["第一段内容", "第二段内容", "甲段", "乙段", "只有一段"]
    # 演绎指令: writer beats 下发, 兜底段与单段节为 None
    assert tts_calls[0][1]["context_text"] == "用轻松的语气开场"
    assert tts_calls[1][1]["context_text"] == "放慢语速,郑重收束"
    assert tts_calls[2][1]["context_text"] is None
    assert tts_calls[4][1]["context_text"] is None
    # section_id 按节作用域: 节内共享, 跨节不同, 单段节无会话
    s1, s2 = tts_calls[0][1]["section_id"], tts_calls[1][1]["section_id"]
    s3, s4 = tts_calls[2][1]["section_id"], tts_calls[3][1]["section_id"]
    assert s1 is not None and s1 == s2
    assert s3 is not None and s3 == s4 and s3 != s1
    assert tts_calls[4][1]["section_id"] is None
    # 段尾静音只在拆分节启用
    assert tts_calls[0][1]["tail_silence_ms"] == settings.lesson_beat_pause_ms
    assert tts_calls[3][1]["tail_silence_ms"] == settings.lesson_beat_pause_ms
    assert tts_calls[4][1]["tail_silence_ms"] is None
    # 全部调用统一高保真编码参数 + markdown 过滤 (拼接红线)
    for _, kw in tts_calls:
        assert kw["sample_rate"] == settings.lesson_tts_sample_rate
        assert kw["bit_rate"] == settings.lesson_tts_bit_rate
        assert kw["filter_markdown"] is True

    async with async_session_factory() as db:
        final = await db.get(EasyLesson, lesson.id)
        assert final.status == "ready"
        # 文稿为纯正文拼接, 演绎指令不落库
        assert final.script_text == "第一段内容\n\n第二段内容\n\n甲段\n\n乙段\n\n只有一段"
        # 时长估算含 4 段 × 段尾停顿 + 4 段 jingle (开场/2 节间/结尾)
        base_seconds = int(final.word_count / easy_lesson_service.CHARS_PER_MINUTE * 60)
        pause_seconds = 4 * settings.lesson_beat_pause_ms / 1000
        assert base_seconds + pause_seconds - 1 <= final.duration_seconds <= base_seconds + pause_seconds + 17

        # --- 播放时间轴: 与音频字节流同构 ---
        tl = final.timeline_json
        assert tl is not None and tl["version"] == 1
        beats = tl["beats"]
        assert [b["text"] for b in beats] == ["第一段内容", "第二段内容", "甲段", "乙段", "只有一段"]
        starts = [b["start"] for b in beats]
        assert starts == sorted(starts)
        # 首 beat 起点 = 开场 jingle 时长 (随机选曲, 最短 3.2s)
        assert beats[0]["start"] > 3.0
        # 节内相邻 beat 首尾相接, 时长 = 帧扫描精确值 (每段音频为同一 MP3 资产)
        assert beats[1]["start"] == pytest.approx(beats[0]["end"], abs=0.01)
        assert beats[1]["end"] - beats[1]["start"] == pytest.approx(seg_seconds, abs=0.01)
        assert beats[3]["start"] == pytest.approx(beats[2]["end"], abs=0.01)
        # 节间被节间 jingle 隔开 (间隙 >= 最短曲目)
        assert beats[2]["start"] - beats[1]["end"] > 3.0
        # 句级时间戳已换算为全局偏移且落在所属 beat 内
        for b in beats:
            assert len(b["sentences"]) == 1
            s = b["sentences"][0]
            assert s["text"] == b["text"]
            assert s["start"] == pytest.approx(b["start"] + 0.1, abs=0.01)
            assert s["end"] == pytest.approx(b["start"] + 1.0, abs=0.01)


@pytest.mark.asyncio
async def test_illustrated_audio_is_preserved_when_visual_fails_and_retries(seeded, tmp_path, monkeypatch):
    from app.services import lesson_visual

    launched = []

    async def generate(**kwargs):
        return _as_lesson_sections(list(_SECTIONS))

    async def tts(*args, **kwargs):
        yield b"TEST-MP3"

    monkeypatch.setattr(easy_lesson_service, "generate_reserved_lesson_script", generate)
    monkeypatch.setattr(easy_lesson_service, "stream_speech", tts)
    monkeypatch.setattr(easy_lesson_service, "get_storage_backend", lambda: LocalStorageBackend(str(tmp_path)))
    monkeypatch.setattr(lesson_visual, "launch_visual_job", launched.append)
    lid, rid = seeded["lesson"].id, seeded["reservation"].id
    async with async_session_factory() as db:
        lesson = await db.get(EasyLesson, lid)
        reservation = await db.get(LessonReservation, rid)
        lesson.presentation_mode = reservation.presentation_mode = "illustrated"
        await reserve_lesson(
            db,
            reservation.user_id,
            reservation.ai_trace_key,
            reservation.duration_minutes,
            "illustrated",
            outline_id=reservation.outline_id,
        )
        reservation.lesson_id = lid
        lesson.visual_status = "queued"
        await db.commit()
    await easy_lesson_service.prepare_reserved_lesson_task(lid, rid)
    async with async_session_factory() as db:
        lesson = await db.get(EasyLesson, lid)
        reservation = await db.get(LessonReservation, rid)
        assert lesson.status == "ready"
        assert lesson.visual_status == "queued"
        assert reservation.status == "generating"
        assert lesson.script_json["sections"][0]["beats"][0]["beat_id"] == "s1_b1"
        assert lesson.timeline_json["beats"][0]["beat_id"] == "s1_b1"
        audio_size, filename = lesson.audio_size_bytes, lesson.audio_filename
    assert launched == [lid]

    class FailDirector:
        def __init__(self, lesson):
            pass

        async def run(self):
            raise ValueError("视觉识别失败")

    monkeypatch.setattr(lesson_visual, "VisualDirector", FailDirector)
    await lesson_visual._run_visual_job(lid)
    async with async_session_factory() as db:
        lesson = await db.get(EasyLesson, lid)
        reservation = await db.get(LessonReservation, rid)
        assert lesson.status == "ready"
        assert lesson.visual_status == "failed"
        assert reservation.status == "failed"
        assert lesson.audio_size_bytes == audio_size and lesson.audio_filename == filename
    await lesson_visual.retry_visual(seeded["user"].id, lid)
    async with async_session_factory() as db:
        lesson = await db.get(EasyLesson, lid)
        assert lesson.visual_status == "queued"
        assert lesson.audio_size_bytes == audio_size
        assert (await db.get(LessonReservation, rid)).status == "generating"


@pytest.mark.asyncio
async def test_visual_publication_is_owner_scoped_and_settles_reservation(seeded, monkeypatch):
    from app.api import deps
    from app.main import app
    from app.services import lesson_visual
    from httpx import ASGITransport, AsyncClient

    lid, rid = seeded["lesson"].id, seeded["reservation"].id
    async with async_session_factory() as db:
        lesson = await db.get(EasyLesson, lid)
        lesson.presentation_mode = "illustrated"
        lesson.status, lesson.visual_status = "ready", "queued"
        reservation = await db.get(LessonReservation, rid)
        reservation.presentation_mode = "illustrated"
        await reserve_lesson(
            db,
            reservation.user_id,
            reservation.ai_trace_key,
            reservation.duration_minutes,
            "illustrated",
            outline_id=reservation.outline_id,
        )
        lesson.script_json = {"revision": "test-revision"}
        (await db.get(LessonReservation, rid)).lesson_id = lid
        await db.commit()

    class Director:
        def __init__(self, lesson):
            pass

        async def run(self):
            return {
                "version": 1,
                "script_revision": "test-revision",
                "scenes": [
                    {
                        "scene_id": "a",
                        "image_key": "private-image.png",
                        "parts": [{"mask_key": "private-mask.png", "image_key": "private-layer.png"}],
                    }
                ],
            }

    monkeypatch.setattr(lesson_visual, "VisualDirector", Director)
    await lesson_visual._run_visual_job(lid)
    async with async_session_factory() as db:
        assert (await db.get(EasyLesson, lid)).visual_status == "ready"
        assert (await db.get(LessonReservation, rid)).status == "ready"
    app.dependency_overrides[deps.get_current_user] = lambda: seeded["user"]
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get(f"/api/v1/easy-lessons/{lid}/visual")
            assert response.status_code == 200
            scene = response.json()["manifest"]["scenes"][0]
            assert "image_key" not in scene
            assert "/visual/assets/" in scene["image_url"]
            assert "image_key" not in scene["parts"][0]
            assert "/visual/assets/" in scene["parts"][0]["image_url"]
            app.dependency_overrides[deps.get_current_user] = lambda: User(
                password_hash="disabled-test-account", id=uuid4()
            )
            assert (await client.get(f"/api/v1/easy-lessons/{lid}/visual")).status_code == 404
            asset = scene["image_url"]
            assert (await client.get("/api/v1/" + asset)).status_code == 404
            assert (await client.get("/api/v1/" + scene["parts"][0]["image_url"])).status_code == 404
    finally:
        app.dependency_overrides.pop(deps.get_current_user, None)


@pytest.mark.asyncio
async def test_visual_content_revision_matches_detail_and_changes_without_touching_audio(seeded):
    import copy

    from app.api.v1.easy_lessons import get_lesson_detail, get_visual

    async with async_session_factory() as db:
        lesson = await db.get(EasyLesson, seeded["lesson"].id)
        lesson.status = "ready"
        lesson.visual_status = "ready"
        lesson.audio_filename = "preserved-audio.mp3"
        lesson.script_text = "保留的讲稿"
        lesson.visual_manifest = {
            "version": 2,
            "scenes": [
                {
                    "scene_id": "s1",
                    "image_key": "private/scene.png",
                    "parts": [{"image_key": "private/layer.png", "mask_key": "private/mask.png", "start": 1}],
                }
            ],
        }
        await db.commit()
        detail = await get_lesson_detail(lesson.id, db, seeded["user"])
        payload = await get_visual(lesson.id, db, seeded["user"])
        assert detail.visual_revision == payload["manifest"]["revision"]
        assert "image_key" not in payload["manifest"]["scenes"][0]["parts"][0]
        old_revision = detail.visual_revision
        updated = copy.deepcopy(lesson.visual_manifest)
        updated["scenes"][0]["parts"][0]["start"] = 2
        lesson.visual_manifest = updated
        await db.commit()
        changed = await get_lesson_detail(lesson.id, db, seeded["user"])
        assert changed.visual_revision != old_revision
        assert lesson.audio_filename == "preserved-audio.mp3" and lesson.script_text == "保留的讲稿"
