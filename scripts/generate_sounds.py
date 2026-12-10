"""Generate clean, pleasant built-in WAV UI sound effects in screen_translate/assets/sounds/."""

from __future__ import annotations

import math
import random
import struct
import wave
from pathlib import Path

SAMPLE_RATE = 44100


def _write_wav(path: Path, samples: list[float], *, peak: float = 0.55) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    max_amp = max((abs(s) for s in samples), default=1.0) or 1.0
    scale = (peak * 32767.0) / max_amp
    pcm = bytearray()
    for s in samples:
        val = max(-32768, min(32767, round(s * scale)))
        pcm.extend(struct.pack("<h", val))
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(bytes(pcm))


def _tone(
    duration_s: float,
    freq_hz: float,
    *,
    attack_s: float = 0.008,
    decay_rate: float = 10.0,
    harmonics: tuple[tuple[float, float], ...] = ((1.0, 1.0), (2.0, 0.22), (3.0, 0.06)),
) -> list[float]:
    n = int(SAMPLE_RATE * duration_s)
    attack_n = max(1, int(SAMPLE_RATE * attack_s))
    fade_out_n = max(1, int(SAMPLE_RATE * 0.025))
    out = [0.0] * n
    for i in range(n):
        t = i / SAMPLE_RATE
        env = math.exp(-decay_rate * t)
        if i < attack_n:
            env *= 0.5 * (1.0 - math.cos(math.pi * (i / attack_n)))
        if i >= n - fade_out_n:
            rem = max(0, n - 1 - i)
            env *= rem / fade_out_n
        sig = sum(amp * math.sin(2.0 * math.pi * (freq_hz * mult) * t) for mult, amp in harmonics)
        out[i] = sig * env
    return out


def _mix(duration_s: float, parts: list[tuple[float, list[float], float]]) -> list[float]:
    n = int(SAMPLE_RATE * duration_s)
    out = [0.0] * n
    for offset_s, buf, gain in parts:
        start = int(offset_s * SAMPLE_RATE)
        for idx, s in enumerate(buf):
            pos = start + idx
            if 0 <= pos < n:
                out[pos] += s * gain
    return out


def _gen_soft_chime() -> list[float]:
    n1 = _tone(0.24, 523.25, attack_s=0.006, decay_rate=11.0)
    n2 = _tone(0.30, 659.25, attack_s=0.008, decay_rate=8.5)
    return _mix(0.38, [(0.0, n1, 0.85), (0.065, n2, 1.0)])


def _gen_success_chord() -> list[float]:
    c5 = _tone(0.34, 523.25, attack_s=0.007, decay_rate=7.5)
    g5 = _tone(0.34, 783.99, attack_s=0.007, decay_rate=7.5)
    b5 = _tone(0.36, 987.77, attack_s=0.008, decay_rate=7.0)
    d6 = _tone(0.38, 1174.66, attack_s=0.008, decay_rate=6.8)
    return _mix(0.48, [(0.0, c5, 0.85), (0.055, g5, 0.8), (0.11, b5, 0.72), (0.165, d6, 0.85)])


def _gen_shutter_soft() -> list[float]:
    n = int(SAMPLE_RATE * 0.11)
    rng = random.Random(42)
    out = [0.0] * n
    lp = 0.0
    for i in range(n):
        t = i / SAMPLE_RATE
        # Soft low body thump + brief filtered snap
        freq = 240.0 * math.exp(-32.0 * t) + 95.0
        body = math.sin(2.0 * math.pi * freq * t) * math.exp(-42.0 * t)
        raw_noise = rng.uniform(-1.0, 1.0)
        lp = 0.65 * lp + 0.35 * raw_noise
        snap = lp * math.exp(-150.0 * t)
        fade = 1.0 if i < n - 300 else max(0.0, (n - 1 - i) / 300.0)
        out[i] = (0.75 * body + 0.55 * snap) * fade
    return out


def _gen_crisp_pop() -> list[float]:
    n = int(SAMPLE_RATE * 0.14)
    out = [0.0] * n
    phase = 0.0
    for i in range(n):
        t = i / SAMPLE_RATE
        freq = 440.0 + 300.0 * (1.0 - math.exp(-45.0 * t))
        phase += 2.0 * math.pi * freq / SAMPLE_RATE
        env = math.exp(-26.0 * t)
        if i < 120:
            env *= i / 120.0
        out[i] = math.sin(phase) * env
    return out


def _gen_subtle_tick() -> list[float]:
    t1 = _tone(
        0.09,
        880.0,
        attack_s=0.002,
        decay_rate=42.0,
        harmonics=((1.0, 1.0), (1.5, 0.35), (2.75, 0.12)),
    )
    return _mix(0.10, [(0.0, t1, 1.0)])


def _gen_crystal_ping() -> list[float]:
    p1 = _tone(
        0.30,
        880.0,
        attack_s=0.005,
        decay_rate=9.5,
        harmonics=((1.0, 1.0), (1.5, 0.3), (2.0, 0.25), (3.0, 0.08)),
    )
    p2 = _tone(0.28, 1318.51, attack_s=0.006, decay_rate=10.0)
    return _mix(0.32, [(0.0, p1, 0.85), (0.045, p2, 0.65)])


def _gen_gentle_error() -> list[float]:
    e4 = _tone(
        0.20,
        329.63,
        attack_s=0.008,
        decay_rate=12.0,
        harmonics=((1.0, 1.0), (2.0, 0.18)),
    )
    c4 = _tone(
        0.26,
        261.63,
        attack_s=0.008,
        decay_rate=9.0,
        harmonics=((1.0, 1.0), (2.0, 0.16)),
    )
    return _mix(0.38, [(0.0, e4, 0.9), (0.11, c4, 1.0)])


def generate_all(output_dir: Path) -> list[Path]:
    """Generate all built-in sound files into *output_dir*."""
    generators = {
        "soft_chime.wav": (_gen_soft_chime(), 0.55),
        "success_chord.wav": (_gen_success_chord(), 0.55),
        "shutter_soft.wav": (_gen_shutter_soft(), 0.50),
        "crisp_pop.wav": (_gen_crisp_pop(), 0.50),
        "subtle_tick.wav": (_gen_subtle_tick(), 0.45),
        "crystal_ping.wav": (_gen_crystal_ping(), 0.52),
        "gentle_error.wav": (_gen_gentle_error(), 0.52),
    }
    written: list[Path] = []
    for filename, (samples, peak) in generators.items():
        target = output_dir / filename
        _write_wav(target, samples, peak=peak)
        written.append(target)
    return written


def main() -> int:
    sounds_dir = Path(__file__).resolve().parents[1] / "screen_translate" / "assets" / "sounds"
    written = generate_all(sounds_dir)
    for path in written:
        print(f"Generated {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
