"""轻松一课 Jingle (开场/节间/结尾音乐).

五段程序化合成的纯音乐 jingle (48kHz 单声道 CBR 160kbps MP3, 与课堂 TTS
正文音频帧参数一致, 可直接字节级顺序拼接)。资产位于 app/assets/jingles/。

⚠️ 帧参数红线: TTS 侧编码参数由 settings.lesson_tts_sample_rate /
lesson_tts_bit_rate 控制, 两侧必须一致 (否则浏览器端时长估算/seek 漂移);
调整任一侧后用 scripts/make_jingles.py 重生成资产。时长为加载时
帧扫描的采样级精确值 (utils/mp3_frames), 供播放时间轴 (同步文稿高亮)
与 duration_seconds 估算共用。

插入规则:
- 开场 jingle 写在 position 0, 先于第 1 节正文音频;
- 第 2 节起每节正文之前插入一段节间 jingle;
- 最后一节正文之后、.done 标记之前插入结尾 jingle;
- 每个槽位随机选曲, 且不与紧邻的上一个 jingle 重复。

所有插入均为 best-effort: jingle 写入失败只记 warning, 课堂照常生成。
"""

import logging
import random
from dataclasses import dataclass
from pathlib import Path

from app.utils.mp3_frames import scan_mp3

logger = logging.getLogger(__name__)

_JINGLE_DIR = Path(__file__).resolve().parent.parent / "assets" / "jingles"


@dataclass(frozen=True, slots=True)
class Jingle:
    """一段 jingle 资产: 名称 + MP3 字节 + 采样级精确时长 (加载时帧扫描)。"""

    name: str
    data: bytes
    duration_seconds: float


_jingles: list[Jingle] | None = None


def get_jingles() -> list[Jingle]:
    """惰性加载并缓存全部 jingle 资产 (进程生命周期内只读一次磁盘)。"""
    global _jingles
    if _jingles is None:
        loaded = []
        for p in sorted(_JINGLE_DIR.glob("jingle_*.mp3")):
            data = p.read_bytes()
            loaded.append(Jingle(name=p.stem, data=data, duration_seconds=scan_mp3(data).duration_seconds))
        if not loaded:
            logger.warning("jingle 资产目录为空: %s (课堂将不带 jingle 生成)", _JINGLE_DIR)
        _jingles = loaded
    return _jingles


def pick_jingle(exclude: str | None = None) -> Jingle | None:
    """随机选一段 jingle; exclude 为上一段已播的名称时尽量避开 (仅 1 首时不保证)。

    无资产可用时返回 None。
    """
    pool = get_jingles()
    if not pool:
        return None
    candidates = [j for j in pool if j.name != exclude] or pool
    return random.choice(candidates)


async def append_jingle(storage, audio_filename: str, position: int, jingle: Jingle | None) -> int:
    """把 jingle 字节追加到课堂音频, 返回新的写入位置。

    Best-effort: jingle 为 None 或写入失败时原样返回 position, 不抛出异常。
    """
    if jingle is None:
        return position
    try:
        await storage.append(audio_filename, jingle.data, position)
    except Exception:
        logger.warning("jingle 写入失败, 已跳过: jingle=%s, position=%d", jingle.name, position, exc_info=True)
        return position
    logger.info(
        "jingle 已插入: %s (%.1fs, %d bytes at position %d)",
        jingle.name,
        jingle.duration_seconds,
        len(jingle.data),
        position,
    )
    return position + len(jingle.data)


async def insert_random_jingle(
    storage,
    audio_filename: str,
    position: int,
    exclude: str | None = None,
) -> tuple[int, float, str | None]:
    """随机选曲并插入一段 jingle (流水线便捷入口)。

    Returns:
        (新的写入位置, 本次增加的时长秒数, 本次曲目名)。
        失败或未插入时返回 (原 position, 0.0, 原 exclude) — 调用方可直接把
        第三个返回值续传为下一次的 exclude, 无需分支处理。
    """
    jingle = pick_jingle(exclude=exclude)
    new_position = await append_jingle(storage, audio_filename, position, jingle)
    if jingle is not None and new_position > position:
        return new_position, jingle.duration_seconds, jingle.name
    return position, 0.0, exclude
