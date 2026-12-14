"""轻松一课播放时间轴 (同步文稿高亮) 构建器。

生成管线按音频落盘顺序喂入两类事件:
  - add_gap(seconds): jingle 等无文稿音频 (推进时钟, 不产生 beat);
  - add_beat(text, audio, sentences): 一次 TTS 调用的产物 (段落文本 +
    MP3 字节 + 调用内相对秒的句级字幕)。

时钟是采样级的: TTS 段时长来自 MP3 帧扫描 (每帧样本数恒定, 无需解码),
jingle 时长来自资产加载时的同款帧扫描 — 因此 beat 的全局 start/end 与
拼接后音频的真实时间轴逐帧对齐, 无累积漂移。

构建器纯内存无 IO、非线程安全 (生成管线内单 worker 串行使用); 管线随节
提交 to_json() 到 easy_lessons.timeline_json, 前端播放时按 currentTime
二分查找当前句做高亮与自动滚动。
"""

import logging
from dataclasses import dataclass, field

from app.utils.mp3_frames import scan_mp3

logger = logging.getLogger(__name__)

TIMELINE_VERSION = 1


@dataclass
class SentenceTiming:
    """一次 TTS 调用内相对秒的句子时间戳 (tts_client 归一化产物)。"""

    text: str
    start: float
    end: float


@dataclass
class LessonTimelineBuilder:
    """按音频追加顺序构建全局时间轴。"""

    sample_rate: int
    beats: list[dict] = field(default_factory=list)
    _samples: int = field(default=0, init=False)

    @property
    def position_seconds(self) -> float:
        """当前时钟 (已落盘音频的精确累计时长, 秒)。"""
        return self._samples / self.sample_rate

    def add_gap(self, seconds: float) -> None:
        """推进时钟 (jingle 等无文稿段); seconds <= 0 时 no-op。"""
        if seconds > 0:
            self._samples += round(seconds * self.sample_rate)

    def add_beat(self, text: str, audio: bytes, sentences: list[SentenceTiming | dict] | None = None) -> dict:
        """登记一个已落盘的合成段: 返回全局偏移后的 beat dict 并推进时钟。

        必须在对应字节成功 append 到存储之后调用 (失败段不入时间轴,
        与音频字节流保持一致)。sentences 为调用内相对秒, 在此换算为
        全局秒并按时序排序; 无字幕时 beat 仍可用 (段落级高亮兜底)。
        """
        start = self.position_seconds
        scan = scan_mp3(audio)
        if scan.sample_rate and scan.sample_rate != self.sample_rate:
            # 帧参数红线被破坏 (混入了异采样率音频): 时长仍按真实帧计算
            logger.warning(
                "时间轴段采样率不一致: 段=%dHz, 时钟=%dHz (检查 lesson_tts_sample_rate 与 jingle 资产)",
                scan.sample_rate,
                self.sample_rate,
            )
        duration = scan.samples / scan.sample_rate if scan.sample_rate else 0.0
        self._samples += scan.samples

        norm: list[dict] = []
        for s in sentences or []:
            st = s if isinstance(s, dict) else {"text": s.text, "start": s.start, "end": s.end}
            norm.append(
                {
                    "text": st["text"],
                    "start": round(start + float(st["start"]), 3),
                    "end": round(start + float(st["end"]), 3),
                }
            )
        norm.sort(key=lambda x: x["start"])

        beat = {
            "text": text,
            "start": round(start, 3),
            "end": round(start + duration, 3),
            "sentences": norm,
        }
        self.beats.append(beat)
        return beat

    def to_json(self) -> dict:
        """序列化为落库结构 (每次生成新 dict, SQLAlchemy 变更检测友好)。"""
        return {"version": TIMELINE_VERSION, "beats": list(self.beats)}
