"""MP3 帧扫描工具 (纯函数, 无解码依赖)。

课堂音频由多段 MP3 (逐段 TTS 调用 + jingle) raw byte append 拼接而成,
没有总头信息; 播放时间轴 (同步文稿高亮) 需要每一段的采样级精确时长。
MPEG Layer3 每帧样本数恒定 (MPEG1=1152, MPEG2/2.5=576), 因此逐帧走一遍
帧头即可得到精确总样本数, 时长 = 样本数 / 采样率, 无需解码音频数据。

扫描是尽力而为的: 跳过 ID3v2 头与无法解析的字节 (伪同步), 遇到截断的
尾部即停止 — 对合法 CBR 拼接流结果精确, 对垃圾字节返回 0。
"""

from dataclasses import dataclass

# Layer3 比特率表 (kbps), 按帧头 bitrate_index 索引; MPEG1 与 MPEG2/2.5 不同
_BITRATES_MPEG1_L3 = (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320)
_BITRATES_MPEG2_L3 = (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160)
# 采样率表 (Hz), 按帧头 sampling_frequency 索引; 键为 version_bits (3=MPEG1, 2=MPEG2, 0=MPEG2.5)
_SAMPLE_RATES = {
    3: (44100, 48000, 32000),
    2: (22050, 24000, 16000),
    0: (11025, 12000, 8000),
}
_SAMPLES_PER_FRAME = {3: 1152, 2: 576, 0: 576}  # Layer3


@dataclass(frozen=True, slots=True)
class Mp3Scan:
    """一次帧扫描的结果。"""

    frames: int
    samples: int
    # 首个有效帧的采样率 (Hz); 无有效帧时为 None
    sample_rate: int | None
    bit_rates: tuple[int, ...] = ()
    channels: tuple[int, ...] = ()
    sample_rates: tuple[int, ...] = ()

    @property
    def duration_seconds(self) -> float:
        """采样级精确时长; 无有效帧时为 0。"""
        if not self.sample_rate:
            return 0.0
        return self.samples / self.sample_rate


def scan_mp3(data: bytes) -> Mp3Scan:
    """逐帧扫描 MP3 字节流, 返回帧数/总样本数/采样率。"""
    pos = 0
    n = len(data)
    if data[:3] == b"ID3":  # 跳过 ID3v2 头
        if n < 10:
            return Mp3Scan(0, 0, None)
        size = (data[6] << 21) | (data[7] << 14) | (data[8] << 7) | data[9]
        pos = 10 + size

    frames = 0
    samples = 0
    sample_rate: int | None = None
    bit_rates, channels, sample_rates = set(), set(), set()
    while pos + 4 <= n:
        if data[pos] != 0xFF or (data[pos + 1] & 0xE0) != 0xE0:
            pos += 1
            continue
        b1, b2 = data[pos + 1], data[pos + 2]
        version_bits = (b1 >> 3) & 0x03
        layer_bits = (b1 >> 1) & 0x03
        # 只认 Layer3 且 version 合法 (01=reserved)
        if layer_bits != 0x01 or version_bits == 0x01:
            pos += 1
            continue
        br_idx = (b2 >> 4) & 0x0F
        sr_idx = (b2 >> 2) & 0x03
        padding = (b2 >> 1) & 0x01
        if br_idx in (0, 15) or sr_idx == 3:
            pos += 1
            continue
        table = _BITRATES_MPEG1_L3 if version_bits == 3 else _BITRATES_MPEG2_L3
        bitrate = table[br_idx]
        rate = _SAMPLE_RATES[version_bits][sr_idx]
        spl = _SAMPLES_PER_FRAME[version_bits]
        frame_len = spl // 8 * bitrate * 1000 // rate + padding
        if frame_len <= 0:
            pos += 1
            continue
        if pos + frame_len > n:
            break
        bit_rates.add(bitrate * 1000)
        sample_rates.add(rate)
        channels.add(1 if data[pos + 3] >> 6 == 3 else 2)
        frames += 1
        samples += spl
        if sample_rate is None:
            sample_rate = rate
        pos += frame_len
    return Mp3Scan(
        frames=frames,
        samples=samples,
        sample_rate=sample_rate,
        bit_rates=tuple(sorted(bit_rates)),
        channels=tuple(sorted(channels)),
        sample_rates=tuple(sorted(sample_rates)),
    )


def mp3_duration_seconds(data: bytes) -> float:
    """MP3 字节流的采样级精确时长 (秒)。"""
    return scan_mp3(data).duration_seconds


def strip_id3_tags(data: bytes) -> bytes:
    """Remove ID3v2 headers at MP3 frame boundaries, including provider tail-silence fragments.

    Repeated embedded tags cause browsers to discard valid frames at raw-byte joins.
    Never search/replace arbitrary bytes inside compressed audio frames.
    """
    chunks, position, previous = [], 0, 0
    while position + 10 <= len(data):
        if data[position : position + 3] == b"ID3" and data[position + 3] in (2, 3, 4):
            size_bytes = data[position + 6 : position + 10]
            if all(value < 128 for value in size_bytes):
                size = (size_bytes[0] << 21) | (size_bytes[1] << 14) | (size_bytes[2] << 7) | size_bytes[3]
                end = position + 10 + size + (10 if data[position + 5] & 0x10 else 0)
                if end <= len(data):
                    chunks.append(data[previous:position])
                    previous = position = end
                    continue
        if data[position] == 255 and data[position + 1] & 0xE0 == 0xE0:
            b1, b2 = data[position + 1], data[position + 2]
            version, layer, br, sr = (b1 >> 3) & 3, (b1 >> 1) & 3, b2 >> 4, (b2 >> 2) & 3
            if version in _SAMPLE_RATES and layer == 1 and 0 < br < 15 and sr < 3:
                table = _BITRATES_MPEG1_L3 if version == 3 else _BITRATES_MPEG2_L3
                position += _SAMPLES_PER_FRAME[version] // 8 * table[br] * 1000 // _SAMPLE_RATES[version][sr] + (
                    (b2 >> 1) & 1
                )
                continue
        position += 1
    chunks.append(data[previous:])
    return b"".join(chunks)
