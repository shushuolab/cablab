"""One-off asset generator: 轻松一课 jingles (music-only, no voice).

Regenerates the five jingle assets in backend/app/assets/jingles/ (48kHz mono
CBR 160kbps MP3, frame-compatible with the lesson narration audio so they can
be spliced by raw byte append — see app/services/jingles.py; keep SR/bit_rate
here in sync with settings.lesson_tts_sample_rate / lesson_tts_bit_rate).

Deps (NOT backend runtime deps, only needed here): numpy + lameenc in the
cablab conda env. Run:
    conda run -n cablab python scripts/make_jingles.py
"""

from pathlib import Path

import lameenc
import numpy as np

SR = 48000
OUT = Path(__file__).resolve().parent.parent / "backend" / "app" / "assets" / "jingles"
OUT.mkdir(parents=True, exist_ok=True)


# --- timbres ---


def bell(freq: float, start: float, dur: float, amp: float, tau: float, bright: float = 1.0):
    """Bell/chime: harmonic stack, exponential decay, 4ms attack."""
    t = np.arange(int(dur * SR)) / SR
    y = np.zeros_like(t)
    for h, a, dec in ((1.0, 1.0, tau), (2.0, 0.35 * bright, tau * 0.6), (3.01, 0.12 * bright, tau * 0.45), (4.2, 0.05 * bright, tau * 0.3)):
        y += a * np.sin(2 * np.pi * freq * h * t + h * 1.3) * np.exp(-t / dec)
    return start, amp * y * np.minimum(t / 0.004, 1.0)


def music_box(freq: float, start: float, dur: float, amp: float):
    """Music box: near-pure sine + weak 2nd/3rd, slower decay, 8ms attack."""
    t = np.arange(int(dur * SR)) / SR
    y = (
        np.sin(2 * np.pi * freq * t + 0.7) * np.exp(-t / 0.55)
        + 0.18 * np.sin(2 * np.pi * 2 * freq * t) * np.exp(-t / 0.25)
        + 0.06 * np.sin(2 * np.pi * 3 * freq * t) * np.exp(-t / 0.12)
    )
    return start, amp * y * np.minimum(t / 0.008, 1.0)


def marimba(freq: float, start: float, dur: float, amp: float, tau: float = 0.18):
    """Marimba: fundamental + 4:1 partial with very fast decay, 3ms attack."""
    t = np.arange(int(dur * SR)) / SR
    y = np.sin(2 * np.pi * freq * t + 0.4) * np.exp(-t / tau) + 0.45 * np.sin(2 * np.pi * 4 * freq * t) * np.exp(-t / 0.05)
    return start, amp * y * np.minimum(t / 0.003, 1.0)


def pad(freqs: list[float], start: float, dur: float, amp: float, attack: float = 0.08):
    t = np.arange(int(dur * SR)) / SR
    y = sum(np.sin(2 * np.pi * f * t + i) for i, f in enumerate(freqs)) / len(freqs)
    env = np.minimum(t / attack, 1.0) * np.minimum((dur - t) / 0.35, 1.0).clip(0, 1)
    return start, amp * y * env


def render(events, total: float) -> np.ndarray:
    buf = np.zeros(int(total * SR) + SR)
    for start, y in events:
        i = int(start * SR)
        buf[i : i + len(y)] += y
    return buf[: int(total * SR)]


def master(mix: np.ndarray, fade_out: float = 0.12) -> np.ndarray:
    peak = np.max(np.abs(mix))
    if peak > 0:
        mix = mix * (0.75 / peak)
    n_out = int(fade_out * SR)
    mix[-n_out:] *= np.linspace(1.0, 0.0, n_out)
    n_in = int(0.008 * SR)
    mix[:n_in] *= np.linspace(0.0, 1.0, n_in)
    return mix


def to_mp3(y: np.ndarray, path: Path) -> None:
    pcm = (np.clip(y, -1.0, 1.0) * 32767).astype("<i2").tobytes()
    enc = lameenc.Encoder()
    enc.set_bit_rate(160)
    enc.set_in_sample_rate(SR)
    enc.set_channels(1)
    enc.set_quality(2)
    data = enc.encode(pcm) + enc.flush()
    path.write_bytes(data)
    print(f"{path.name}: {len(y)/SR:.2f}s, {len(data)} bytes")


# --- beds (all C-major family, bright/warm) ---


def bed_arpeggio() -> np.ndarray:
    """清脆上行琶音: do-mi-sol-do' + 下行回响 + 和声涌起 + 高位微光."""
    ev = [
        bell(523.25, 0.00, 1.2, 0.50, 0.32),
        bell(659.25, 0.13, 1.2, 0.50, 0.32),
        bell(783.99, 0.26, 1.2, 0.50, 0.32),
        bell(1046.50, 0.42, 1.6, 0.45, 0.50, bright=1.3),
        bell(987.77, 0.85, 1.2, 0.28, 0.40),
        bell(783.99, 1.02, 1.4, 0.24, 0.45),
        pad([261.63, 329.63, 392.0, 523.25], 0.42, 2.6, 0.06),
        bell(1567.98, 1.40, 1.4, 0.07, 0.55, bright=1.5),
    ]
    return render(ev, 3.4)


def bed_warm() -> np.ndarray:
    """温柔双音: mi->la 圆润钟音 + 暖垫渐涌 + 高音轻落 + 低音回应."""
    ev = [
        bell(659.25, 0.00, 1.6, 0.42, 0.60, bright=0.5),
        bell(880.00, 0.38, 1.8, 0.42, 0.65, bright=0.5),
        pad([130.81, 196.0, 261.63, 329.63], 0.0, 3.2, 0.10, attack=0.15),
        bell(1046.50, 0.95, 1.8, 0.28, 0.70, bright=0.4),
        bell(659.25, 1.65, 1.6, 0.20, 0.60, bright=0.4),
        bell(523.25, 2.20, 1.4, 0.14, 0.70, bright=0.3),
    ]
    return render(ev, 3.8)


def bed_bouncy() -> np.ndarray:
    """俏皮跳音: 两组三连跳音 + 闪点收尾."""
    ev = [
        bell(523.25, 0.00, 0.5, 0.48, 0.13, 1.2),
        bell(587.33, 0.12, 0.5, 0.48, 0.13, 1.2),
        bell(659.25, 0.24, 0.7, 0.50, 0.20, 1.2),
        bell(1567.98, 0.36, 0.9, 0.10, 0.35, 1.6),
        bell(783.99, 0.72, 0.5, 0.46, 0.13, 1.2),
        bell(880.00, 0.84, 0.5, 0.46, 0.13, 1.2),
        bell(1046.50, 0.96, 0.9, 0.50, 0.24, 1.2),
        pad([261.63, 392.0], 0.96, 1.6, 0.05),
        bell(2093.00, 1.15, 1.0, 0.07, 0.45, 1.6),
        bell(523.25, 1.55, 1.2, 0.30, 0.50, 0.8),
    ]
    return render(ev, 3.2)


def bed_musicbox() -> np.ndarray:
    """八音盒: 温柔摇摆短句 mi-sol-la-sol-mi-re-do + 弱垫 + 尾音微光."""
    melody = [(659.25, 0.00), (783.99, 0.24), (880.00, 0.48), (783.99, 0.72), (659.25, 1.05), (587.33, 1.29), (523.25, 1.55)]
    ev = [music_box(f, t, 1.6, 0.42) for f, t in melody]
    ev += [
        pad([261.63, 329.63], 0.0, 3.0, 0.05, attack=0.2),
        music_box(1046.50, 2.10, 1.4, 0.14),
        music_box(783.99, 2.45, 1.2, 0.09),
    ]
    return render(ev, 3.8)


def bed_marimba() -> np.ndarray:
    """马林巴弹跳: 明快双句 do-mi-sol-mi | la-do'-sol-mi + 低音收尾."""
    p1 = [(523.25, 0.00), (659.25, 0.15), (783.99, 0.30), (659.25, 0.45)]
    p2 = [(880.00, 0.78), (1046.50, 0.93), (783.99, 1.08), (659.25, 1.23)]
    ev = [marimba(f, t, 0.6, 0.50) for f, t in p1]
    ev += [marimba(f, t, 0.6, 0.50) for f, t in p2]
    ev += [
        marimba(523.25, 1.56, 1.4, 0.44, tau=0.50),
        marimba(1046.50, 1.56, 1.0, 0.14, tau=0.35),
        pad([130.81, 196.0], 0.0, 2.6, 0.05),
    ]
    return render(ev, 3.4)


BEDS = {
    "arpeggio": bed_arpeggio,
    "warm": bed_warm,
    "bouncy": bed_bouncy,
    "musicbox": bed_musicbox,
    "marimba": bed_marimba,
}

for name, fn in BEDS.items():
    to_mp3(master(fn()), OUT / f"jingle_{name}.mp3")

print("\nDone. Assets in", OUT)
