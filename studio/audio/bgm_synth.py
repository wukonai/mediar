"""Musical, copyright-free ambient BGM bed generator (48 kHz stereo WAV, stdlib + optional ffmpeg polish).

Designed specifically to sit seamlessly behind narration (-20.5 dB) or drive clean product/tech videos (-15 LUFS):
  - apple_clean      : airy minimalist major-9th felt/pad pulse (104 BPM)
  - wallstreet_pulse : authoritative deep minor-9th editorial pulse (96 BPM)
  - editorial_warm   : intimate warm acoustic-like Rhodes/pad bed (88 BPM)
  - dark_cinema      : tension-rich low atmospheric drone + subtle pulse (92 BPM)
  - tech_pulse       : sleek modern crystalline ambient progression (110 BPM)
"""
from __future__ import annotations

import math
import struct

from studio import ffmpeg_compat
import wave
from pathlib import Path
from typing import Dict, List, Tuple

SR = 48000


def _midi_hz(m: float) -> float:
    return 440.0 * (2.0 ** ((m - 69.0) / 12.0))


MOODS: Dict[str, Dict] = {
    "apple_clean": {
        "bpm": 104.0,
        "chords": [
            [48, 55, 62, 64, 67],  # Cadd9
            [45, 52, 59, 60, 64],  # Am9
            [41, 48, 55, 57, 60],  # Fmaj9
            [43, 50, 57, 59, 62],  # G6/9
        ],
        "pulse_amp": 0.18,
        "arp_amp": 0.14,
        "cutoff_hz": 1650.0,
    },
    "wallstreet_pulse": {
        "bpm": 96.0,
        "chords": [
            [45, 52, 57, 60, 64],  # Am7
            [41, 48, 53, 57, 60],  # Fmaj7
            [48, 55, 60, 64, 67],  # Cmaj7
            [43, 50, 55, 59, 62],  # G6
        ],
        "pulse_amp": 0.24,
        "arp_amp": 0.11,
        "cutoff_hz": 1250.0,
    },
    "editorial_warm": {
        "bpm": 88.0,
        "chords": [
            [50, 57, 62, 66, 69],  # Dmaj7
            [47, 54, 59, 62, 66],  # Bm7
            [43, 50, 55, 59, 62],  # Gmaj7
            [45, 52, 57, 61, 64],  # Aadd9
        ],
        "pulse_amp": 0.10,
        "arp_amp": 0.12,
        "cutoff_hz": 1350.0,
    },
    "dark_cinema": {
        "bpm": 92.0,
        "chords": [
            [38, 45, 50, 53, 57],  # Dm
            [34, 41, 46, 50, 53],  # Bbmaj7
            [36, 43, 48, 52, 55],  # C
            [33, 40, 45, 48, 52],  # Am
        ],
        "pulse_amp": 0.26,
        "arp_amp": 0.08,
        "cutoff_hz": 980.0,
    },
    "tech_pulse": {
        "bpm": 110.0,
        "chords": [
            [40, 47, 52, 55, 59],  # Em7
            [48, 55, 60, 64, 67],  # Cmaj7
            [43, 50, 55, 59, 62],  # Gmaj7
            [45, 52, 57, 60, 64],  # Am7
        ],
        "pulse_amp": 0.22,
        "arp_amp": 0.15,
        "cutoff_hz": 1750.0,
    },
    "cinematic_ambient": {
        "bpm": 90.0,
        "chords": [
            [43, 50, 55, 62, 67],  # G5/9 wide cinematic
            [40, 47, 52, 59, 64],  # Em9
            [48, 55, 60, 64, 67],  # Cmaj7
            [45, 52, 57, 62, 64],  # Asus4
        ],
        "pulse_amp": 0.20,
        "arp_amp": 0.10,
        "cutoff_hz": 1450.0,
    },
    "science_curious": {
        "bpm": 108.0,
        "chords": [
            [53, 60, 64, 67, 71],  # Fmaj7#11 (Lydian curiosity)
            [55, 62, 66, 69, 71],  # Gmaj9
            [52, 59, 62, 67, 71],  # Em9
            [50, 57, 60, 64, 69],  # Dm9
        ],
        "pulse_amp": 0.16,
        "arp_amp": 0.19,
        "cutoff_hz": 1850.0,
    },
    "epic_pentatonic": {
        "bpm": 78.0,
        "chords": [
            [50, 57, 62, 64, 69],  # D pentatonic open
            [47, 54, 59, 62, 66],  # Bm7
            [43, 50, 55, 59, 62],  # Gmaj7
            [45, 52, 57, 62, 64],  # A6sus4
        ],
        "pulse_amp": 0.12,
        "arp_amp": 0.14,
        "cutoff_hz": 1300.0,
    },
    "suspense_cinema": {
        "bpm": 86.0,
        "chords": [
            [36, 43, 48, 51, 55],  # Cm
            [34, 41, 46, 50, 53],  # Bb
            [32, 39, 44, 48, 51],  # Abmaj7
            [31, 38, 43, 47, 50],  # G7
        ],
        "pulse_amp": 0.28,
        "arp_amp": 0.07,
        "cutoff_hz": 920.0,
    },
    "douyin_energetic": {
        "bpm": 122.0,
        "chords": [
            [45, 52, 57, 60, 64],  # Am7
            [48, 55, 60, 64, 67],  # Cmaj7
            [41, 48, 53, 57, 60],  # Fmaj7
            [43, 50, 55, 59, 62],  # G6
        ],
        "pulse_amp": 0.30,
        "arp_amp": 0.20,
        "cutoff_hz": 2100.0,
    },
    "fitness_drive": {
        "bpm": 126.0,
        "chords": [
            [40, 47, 52, 55, 59],  # Em7
            [43, 50, 55, 59, 62],  # G6
            [45, 52, 57, 60, 64],  # Am7
            [47, 54, 59, 62, 66],  # Bm7
        ],
        "pulse_amp": 0.34,
        "arp_amp": 0.22,
        "cutoff_hz": 2250.0,
    },
    "clinical_calm": {
        "bpm": 84.0,
        "chords": [
            [48, 55, 60, 62, 67],  # Csus2
            [45, 52, 57, 60, 64],  # Am7
            [41, 48, 53, 57, 62],  # Fmaj13
            [43, 50, 55, 59, 62],  # G6
        ],
        "pulse_amp": 0.08,
        "arp_amp": 0.11,
        "cutoff_hz": 1280.0,
    },
    "doc_humanist": {
        "bpm": 76.0,
        "chords": [
            [45, 52, 57, 60, 64],  # Am9
            [41, 48, 53, 57, 60],  # Fmaj7
            [38, 45, 50, 53, 57],  # Dm7
            [40, 47, 52, 56, 59],  # E7
        ],
        "pulse_amp": 0.10,
        "arp_amp": 0.10,
        "cutoff_hz": 1150.0,
    },
    "diy_workshop": {
        "bpm": 112.0,
        "chords": [
            [50, 57, 62, 66, 69],  # Dmaj7
            [45, 52, 57, 61, 64],  # Aadd9
            [47, 54, 59, 62, 66],  # Bm7
            [43, 50, 55, 59, 62],  # Gmaj7
        ],
        "pulse_amp": 0.20,
        "arp_amp": 0.17,
        "cutoff_hz": 1720.0,
    },
    "ecommerce_upbeat": {
        "bpm": 124.0,
        "chords": [
            [48, 55, 60, 64, 67],  # Cmaj7
            [45, 52, 57, 60, 64],  # Am7
            [41, 48, 53, 57, 60],  # Fmaj7
            [43, 50, 55, 59, 62],  # G6
        ],
        "pulse_amp": 0.25,
        "arp_amp": 0.21,
        "cutoff_hz": 2050.0,
    },
    "sports_anthem": {
        "bpm": 128.0,
        "chords": [
            [40, 47, 52, 55, 59],  # Em7
            [48, 55, 60, 64, 67],  # Cmaj7
            [43, 50, 55, 59, 62],  # G
            [47, 54, 59, 62, 66],  # Bm7
        ],
        "pulse_amp": 0.36,
        "arp_amp": 0.20,
        "cutoff_hz": 2200.0,
    },
}


def synthesize_bgm(mood: str, duration_s: float, out_path: Path) -> Path:
    cfg = MOODS.get(mood) or MOODS["apple_clean"]
    dur = max(3.0, float(duration_s))
    n = int(SR * dur)
    bpm = cfg["bpm"]
    beat_s = 60.0 / bpm
    bar_s = beat_s * 4.0
    chords = cfg["chords"]
    pulse_amp = cfg["pulse_amp"]
    arp_amp = cfg["arp_amp"]

    # Precompute chord frequencies (L/R slightly detuned for lush stereo width)
    chord_freqs: List[List[Tuple[float, float]]] = [
        [(_midi_hz(m) * 0.9985, _midi_hz(m) * 1.0015) for m in ch]
        for ch in chords
    ]
    arp_order = [1, 2, 3, 4, 3, 2, 4, 1]

    left = [0.0] * n
    right = [0.0] * n

    # One-pole gentle lowpass state
    alpha = 1.0 - math.exp(-2.0 * math.pi * cfg["cutoff_hz"] / SR)
    lpL = lpR = 0.0

    for i in range(n):
        t = i / SR
        bar_idx = int(t / bar_s)
        bar_t = t - bar_idx * bar_s
        bar_u = bar_t / bar_s
        ch = chord_freqs[bar_idx % len(chord_freqs)]

        # Smooth chord crossfade envelope within each bar (fades to zero at both ends so chord changes do not click)
        ch_env = min(1.0, bar_t / 0.22) * min(1.0, (bar_s - bar_t) / 0.22)
        ch_env = max(0.0, min(1.0, ch_env))

        # Warm electric-pad chord
        padL = padR = 0.0
        for idx, (fL, fR) in enumerate(ch):
            w = 0.26 if idx == 0 else (0.16 if idx < 3 else 0.11)
            # Subtle 2nd harmonic warmth
            padL += w * (math.sin(2.0 * math.pi * fL * t) + 0.18 * math.sin(4.0 * math.pi * fL * t))
            padR += w * (math.sin(2.0 * math.pi * fR * t) + 0.18 * math.sin(4.0 * math.pi * fR * t))

        # Gentle sub-bass rhythmic pulse on 8th-note / quarter-note grid
        beat_pos = (t / beat_s) % 1.0
        duck = 1.0 - 0.16 * math.exp(-beat_pos * 7.5)
        f_bass = ch[0][0] * 0.5
        bass_env = math.exp(-beat_pos * 4.2) * (1.0 - math.exp(-beat_pos * 45.0))
        bass = pulse_amp * bass_env * math.sin(2.0 * math.pi * f_bass * t)

        # Soft crystalline plucked motif on 8th notes
        step_s = beat_s * 0.5
        step_idx = int(t / step_s)
        step_t = t - step_idx * step_s
        note_idx = arp_order[step_idx % len(arp_order)] % len(ch)
        f_arp = ch[note_idx][0] * 2.0
        arp_env = math.exp(-step_t * 7.8) * min(1.0, step_t / 0.008)
        pan = 0.22 if (step_idx % 2 == 0) else -0.22
        arp = arp_amp * arp_env * math.sin(2.0 * math.pi * f_arp * t)

        # Master fade in/out
        fade = min(1.0, t / 0.45) * min(1.0, (dur - t) / 0.90)
        fade = max(0.0, fade)

        rawL = (padL * ch_env * duck + bass + arp * (1.0 - pan)) * fade
        rawR = (padR * ch_env * duck + bass + arp * (1.0 + pan)) * fade

        lpL += alpha * (rawL - lpL)
        lpR += alpha * (rawR - lpR)
        left[i] = lpL
        right[i] = lpR

    out_path.parent.mkdir(parents=True, exist_ok=True)
    raw_wav = out_path.with_suffix(".raw.wav")
    peak = max((max(abs(a), abs(b)) for a, b in zip(left, right)), default=1e-6)
    scale = 0.78 / max(peak, 1e-6)
    buf = bytearray()
    for a, b in zip(left, right):
        ia = max(-32767, min(32767, int(round(a * scale * 32767))))
        ib = max(-32767, min(32767, int(round(b * scale * 32767))))
        buf += struct.pack("<hh", ia, ib)
    with wave.open(str(raw_wav), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(SR)
        wf.writeframes(bytes(buf))

    # Optional subtle stereo ambience polish via ffmpeg aecho (falls back cleanly if unavailable)
    try:
        ffmpeg_compat.run(
            [
                "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                "-i", str(raw_wav),
                "-af", "aecho=0.8:0.88:42|71:0.22|0.14,highpass=f=32",
                "-ar", str(SR), "-ac", "2",
                str(out_path),
            ],
            check=True,
        )
        raw_wav.unlink(missing_ok=True)
    except Exception:
        raw_wav.replace(out_path)
    return out_path
