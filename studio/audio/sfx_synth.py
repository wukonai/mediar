"""Restrained studio-grade procedural SFX synthesizer (48 kHz stereo 16-bit WAV, zero external deps).

Produces subtle, modern motion-design micro-SFX (Apple / Bloomberg / editorial aesthetic):
  - whoosh_soft : silky low-passed air sweep for scene transitions
  - wipe_silk   : crisp directional mid-air swoosh for ribbons & fast transitions
  - pop_subtle  : warm damped pitch-drop UI pop for cards / pills appearing
  - tick_mech   : ultra-short tactile damped click for counters & chart bars
  - hit_warm    : deep smooth sub-bass thump for hero reveals & big numbers
  - chime_glass : delicate glassy fifth harmonic shimmer for takeaways / endings
  - paper_flip  : warm mid-band editorial brush sweep for dossier / FT cards
  - riser_soft  : gentle filtered swell leading into a hero moment
"""
from __future__ import annotations

import math
import random
import struct
import wave
from pathlib import Path
from typing import Dict, List, Tuple

SR = 48000

SFX_CATALOG = (
    "whoosh_soft",
    "wipe_silk",
    "pop_subtle",
    "tick_mech",
    "hit_warm",
    "chime_glass",
    "paper_flip",
    "riser_soft",
    "stinger_reveal",
    "chalk_tick",
    "bamboo_chime",
    "punch_snap",
    "countdown_beep",
    "camera_shutter",
    "stamp_approve",
    "keycap_click",
    "whistle_short",
    "rewind_zip",
)


def _write_stereo_wav(path: Path, left: List[float], right: List[float]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    peak = max((max(abs(a), abs(b)) for a, b in zip(left, right)), default=1e-6)
    scale = min(1.0, 0.88 / max(peak, 1e-6))
    buf = bytearray()
    for a, b in zip(left, right):
        ia = max(-32767, min(32767, int(round(a * scale * 32767))))
        ib = max(-32767, min(32767, int(round(b * scale * 32767))))
        buf += struct.pack("<hh", ia, ib)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(SR)
        wf.writeframes(bytes(buf))
    return path


def _pink_noise(n: int, seed: int) -> List[float]:
    rng = random.Random(seed)
    b0 = b1 = b2 = b3 = b4 = b5 = b6 = 0.0
    out = [0.0] * n
    for i in range(n):
        w = rng.uniform(-1.0, 1.0)
        b0 = 0.99886 * b0 + w * 0.0555179
        b1 = 0.99332 * b1 + w * 0.0750759
        b2 = 0.96900 * b2 + w * 0.1538520
        b3 = 0.86650 * b3 + w * 0.3104856
        b4 = 0.55000 * b4 + w * 0.5329522
        b5 = -0.7616 * b5 - w * 0.0168980
        out[i] = (b0 + b1 + b2 + b3 + b4 + b5 + b6 + w * 0.5362) * 0.11
        b6 = w * 0.115926
    return out


def _lowpass_sweep(samples: List[float], fc_start: float, fc_peak: float, fc_end: float, peak_pos: float) -> List[float]:
    n = len(samples)
    y1 = y2 = 0.0
    out = [0.0] * n
    for i, x in enumerate(samples):
        u = i / max(1, n - 1)
        if u <= peak_pos:
            v = u / max(1e-6, peak_pos)
            fc = fc_start + (fc_peak - fc_start) * (v * v * (3 - 2 * v))
        else:
            v = (u - peak_pos) / max(1e-6, 1.0 - peak_pos)
            fc = fc_peak + (fc_end - fc_peak) * (v * v * (3 - 2 * v))
        alpha = 1.0 - math.exp(-2.0 * math.pi * fc / SR)
        y1 += alpha * (x - y1)
        y2 += alpha * (y1 - y2)
        out[i] = y2
    return out


def _synth_whoosh(dur: float, fc_lo: float, fc_hi: float, peak_pos: float, seed: int, pan_sweep: float = 0.22) -> Tuple[List[float], List[float]]:
    n = int(SR * dur)
    nL = _lowpass_sweep(_pink_noise(n, seed), fc_lo, fc_hi, fc_lo * 0.8, peak_pos)
    nR = _lowpass_sweep(_pink_noise(n, seed + 17), fc_lo, fc_hi, fc_lo * 0.8, peak_pos)
    L, R = [0.0] * n, [0.0] * n
    for i in range(n):
        u = i / max(1, n - 1)
        if u < peak_pos:
            env = math.sin(0.5 * math.pi * (u / max(1e-6, peak_pos))) ** 1.8
        else:
            env = math.cos(0.5 * math.pi * ((u - peak_pos) / max(1e-6, 1.0 - peak_pos))) ** 2.2
        pan = (u - 0.5) * pan_sweep
        L[i] = nL[i] * env * (1.0 - pan)
        R[i] = nR[i] * env * (1.0 + pan)
    return L, R


def _synth_pop() -> Tuple[List[float], List[float]]:
    dur = 0.14
    n = int(SR * dur)
    L, R = [0.0] * n, [0.0] * n
    ph1 = ph2 = 0.0
    for i in range(n):
        t = i / SR
        f1 = 180.0 + 340.0 * math.exp(-t * 36.0)
        f2 = f1 * 1.5
        ph1 += 2.0 * math.pi * f1 / SR
        ph2 += 2.0 * math.pi * f2 / SR
        atk = min(1.0, t / 0.004)
        env = atk * math.exp(-t * 28.0)
        s = (0.78 * math.sin(ph1) + 0.22 * math.sin(ph2)) * env
        L[i] = s * 0.98
        R[i] = s * 1.02
    return L, R


def _synth_tick() -> Tuple[List[float], List[float]]:
    dur = 0.065
    n = int(SR * dur)
    L, R = [0.0] * n, [0.0] * n
    rng = random.Random(42)
    lp = 0.0
    for i in range(n):
        t = i / SR
        atk = min(1.0, t / 0.0012)
        env = atk * math.exp(-t * 75.0)
        body = math.sin(2.0 * math.pi * (1150.0 - 450.0 * t / dur) * t) * 0.65
        click_noise = rng.uniform(-1.0, 1.0)
        lp += 0.28 * (click_noise - lp)
        s = (body + 0.35 * lp) * env
        L[i] = s
        R[i] = s * 0.96
    return L, R


def _synth_hit_warm() -> Tuple[List[float], List[float]]:
    dur = 0.48
    n = int(SR * dur)
    air = _lowpass_sweep(_pink_noise(n, 101), 90.0, 420.0, 80.0, 0.06)
    L, R = [0.0] * n, [0.0] * n
    ph = 0.0
    for i in range(n):
        t = i / SR
        freq = 48.0 + 96.0 * math.exp(-t * 22.0)
        ph += 2.0 * math.pi * freq / SR
        atk = min(1.0, t / 0.006)
        sub = math.sin(ph) * atk * math.exp(-t * 6.8)
        punch = math.sin(2.0 * math.pi * 160.0 * t) * atk * math.exp(-t * 32.0) * 0.25
        tail = air[i] * atk * math.exp(-t * 14.0) * 0.35
        L[i] = sub + punch + tail
        R[i] = sub + punch + tail * 0.92
    return L, R


def _synth_chime_glass() -> Tuple[List[float], List[float]]:
    dur = 0.65
    n = int(SR * dur)
    L, R = [0.0] * n, [0.0] * n
    # Warm Cmaj9 glassy shimmer: C5, G5, D6
    freqs = [(523.25, 0.52, 5.2), (783.99, 0.32, 6.4), (1174.66, 0.16, 8.2)]
    for i in range(n):
        t = i / SR
        atk = min(1.0, t / 0.012)
        sL = sR = 0.0
        for f, amp, dec in freqs:
            env = atk * math.exp(-t * dec)
            sL += amp * env * math.sin(2.0 * math.pi * (f * 0.9992) * t)
            sR += amp * env * math.sin(2.0 * math.pi * (f * 1.0008) * t)
        L[i] = sL
        R[i] = sR
    return L, R


def _synth_paper_flip() -> Tuple[List[float], List[float]]:
    L, R = _synth_whoosh(0.24, 320.0, 2100.0, 0.32, seed=77, pan_sweep=0.35)
    # Remove ultra-low rumble via simple highpass
    hpL = hpR = prevL = prevR = 0.0
    outL, outR = [], []
    a = 0.94
    for xL, xR in zip(L, R):
        hpL = a * (hpL + xL - prevL)
        hpR = a * (hpR + xR - prevR)
        prevL, prevR = xL, xR
        outL.append(hpL)
        outR.append(hpR)
    return outL, outR


def _synth_stinger_reveal() -> Tuple[List[float], List[float]]:
    dur = 0.72
    n = int(SR * dur)
    air = _lowpass_sweep(_pink_noise(n, 211), 120.0, 920.0, 140.0, 0.10)
    L, R = [0.0] * n, [0.0] * n
    ph = 0.0
    for i in range(n):
        t = i / SR
        f = 55.0 + 110.0 * math.exp(-t * 16.0)
        ph += 2.0 * math.pi * f / SR
        atk = min(1.0, t / 0.008)
        sub = math.sin(ph) * atk * math.exp(-t * 4.5) * 0.65
        chord = (
            0.22 * math.sin(2.0 * math.pi * 220.0 * t)
            + 0.16 * math.sin(2.0 * math.pi * 329.63 * t)
            + 0.12 * math.sin(2.0 * math.pi * 493.88 * t)
        ) * atk * math.exp(-t * 5.2)
        L[i] = sub + chord * 0.96 + air[i] * 0.30 * math.exp(-t * 7.5)
        R[i] = sub + chord * 1.04 + air[i] * 0.28 * math.exp(-t * 7.5)
    return L, R


def _synth_chalk_tick() -> Tuple[List[float], List[float]]:
    dur = 0.085
    n = int(SR * dur)
    rng = random.Random(303)
    L, R = [0.0] * n, [0.0] * n
    lp = 0.0
    for i in range(n):
        t = i / SR
        atk = min(1.0, t / 0.002)
        env = atk * math.exp(-t * 52.0)
        w = rng.uniform(-1.0, 1.0)
        lp += 0.36 * (w - lp)
        wood = math.sin(2.0 * math.pi * (820.0 - 260.0 * t / dur) * t) * 0.55
        s = (wood + 0.45 * lp) * env
        L[i] = s
        R[i] = s * 0.94
    return L, R


def _synth_bamboo_chime() -> Tuple[List[float], List[float]]:
    dur = 0.78
    n = int(SR * dur)
    L, R = [0.0] * n, [0.0] * n
    # Warm pentatonic wood-bell resonance (D5, A5, E6)
    partials = [(587.33, 0.55, 4.4), (880.00, 0.28, 5.8), (1318.51, 0.14, 7.6)]
    for i in range(n):
        t = i / SR
        atk = min(1.0, t / 0.009)
        sL = sR = 0.0
        for f, amp, dec in partials:
            e = atk * math.exp(-t * dec)
            sL += amp * e * math.sin(2.0 * math.pi * (f * 0.999) * t)
            sR += amp * e * math.sin(2.0 * math.pi * (f * 1.001) * t)
        L[i] = sL
        R[i] = sR
    return L, R


def _synth_punch_snap() -> Tuple[List[float], List[float]]:
    dur = 0.16
    n = int(SR * dur)
    L, R = [0.0] * n, [0.0] * n
    ph = 0.0
    rng = random.Random(909)
    for i in range(n):
        t = i / SR
        f = 120.0 + 460.0 * math.exp(-t * 42.0)
        ph += 2.0 * math.pi * f / SR
        atk = min(1.0, t / 0.0025)
        body = math.sin(ph) * atk * math.exp(-t * 24.0) * 0.78
        snap = rng.uniform(-1.0, 1.0) * atk * math.exp(-t * 90.0) * 0.28
        L[i] = body + snap
        R[i] = body + snap * 0.92
    return L, R


def _synth_countdown_beep() -> Tuple[List[float], List[float]]:
    dur = 0.22
    n = int(SR * dur)
    L, R = [0.0] * n, [0.0] * n
    for i in range(n):
        t = i / SR
        atk = min(1.0, t / 0.004)
        env = atk * math.exp(-t * 16.0)
        s = (0.72 * math.sin(2.0 * math.pi * 880.0 * t) + 0.24 * math.sin(2.0 * math.pi * 1760.0 * t)) * env
        L[i] = s * 0.99
        R[i] = s * 1.01
    return L, R


def _synth_camera_shutter() -> Tuple[List[float], List[float]]:
    dur = 0.14
    n = int(SR * dur)
    noise = _lowpass_sweep(_pink_noise(n, 515), 900.0, 3200.0, 650.0, 0.25)
    L, R = [0.0] * n, [0.0] * n
    for i in range(n):
        t = i / SR
        # Mechanical double click at 0ms and 42ms
        e1 = min(1.0, t / 0.001) * math.exp(-t * 95.0)
        t2 = max(0.0, t - 0.042)
        e2 = (min(1.0, t2 / 0.001) * math.exp(-t2 * 80.0)) if t >= 0.042 else 0.0
        click = (e1 * 0.85 + e2 * 0.65) * (0.55 * math.sin(2.0 * math.pi * 1450.0 * t) + 0.65 * noise[i])
        L[i] = click
        R[i] = click * 0.94
    return L, R


def _synth_stamp_approve() -> Tuple[List[float], List[float]]:
    dur = 0.28
    n = int(SR * dur)
    L, R = [0.0] * n, [0.0] * n
    ph = 0.0
    for i in range(n):
        t = i / SR
        f = 72.0 + 140.0 * math.exp(-t * 32.0)
        ph += 2.0 * math.pi * f / SR
        atk = min(1.0, t / 0.003)
        thud = math.sin(ph) * atk * math.exp(-t * 14.0) * 0.72
        ring = math.sin(2.0 * math.pi * 660.0 * t) * atk * math.exp(-t * 18.0) * 0.26
        L[i] = thud + ring
        R[i] = thud + ring * 0.95
    return L, R


def _synth_keycap_click() -> Tuple[List[float], List[float]]:
    dur = 0.055
    n = int(SR * dur)
    rng = random.Random(707)
    L, R = [0.0] * n, [0.0] * n
    lp = 0.0
    for i in range(n):
        t = i / SR
        atk = min(1.0, t / 0.0008)
        env = atk * math.exp(-t * 110.0)
        w = rng.uniform(-1.0, 1.0)
        lp += 0.34 * (w - lp)
        thock = math.sin(2.0 * math.pi * (960.0 - 420.0 * t / dur) * t) * 0.58
        s = (thock + 0.42 * lp) * env
        L[i] = s
        R[i] = s * 0.97
    return L, R


def _synth_whistle_short() -> Tuple[List[float], List[float]]:
    dur = 0.30
    n = int(SR * dur)
    L, R = [0.0] * n, [0.0] * n
    ph1 = ph2 = 0.0
    for i in range(n):
        t = i / SR
        atk = min(1.0, t / 0.015)
        rel = min(1.0, max(0.0, (dur - t) / 0.045))
        pea = 1.0 + 0.06 * math.sin(2.0 * math.pi * 38.0 * t)
        f1 = 2780.0 * pea
        f2 = 2940.0 * pea
        ph1 += 2.0 * math.pi * f1 / SR
        ph2 += 2.0 * math.pi * f2 / SR
        s = (0.52 * math.sin(ph1) + 0.48 * math.sin(ph2)) * atk * rel * 0.72
        L[i] = s * 0.98
        R[i] = s * 1.02
    return L, R


def _synth_rewind_zip() -> Tuple[List[float], List[float]]:
    dur = 0.26
    n = int(SR * dur)
    L, R = [0.0] * n, [0.0] * n
    ph = 0.0
    rng = random.Random(818)
    for i in range(n):
        t = i / SR
        u = t / dur
        f = 420.0 + 1880.0 * (u ** 1.4)
        ph += 2.0 * math.pi * f / SR
        env = min(1.0, t / 0.012) * min(1.0, max(0.0, (dur - t) / 0.03))
        chirp = math.sin(ph) * 0.68
        zip_tex = rng.uniform(-1.0, 1.0) * 0.14 * (0.5 + 0.5 * math.sin(2.0 * math.pi * 65.0 * t))
        L[i] = (chirp + zip_tex) * env
        R[i] = (chirp * 0.95 + zip_tex * 1.05) * env
    return L, R


def synthesize_sfx(name: str, out_path: Path) -> Path:
    if name == "whoosh_soft":
        L, R = _synth_whoosh(0.32, 160.0, 950.0, 0.42, seed=11, pan_sweep=0.25)
    elif name == "wipe_silk":
        L, R = _synth_whoosh(0.24, 240.0, 1550.0, 0.36, seed=29, pan_sweep=0.32)
    elif name == "riser_soft":
        L, R = _synth_whoosh(0.65, 140.0, 1300.0, 0.86, seed=53, pan_sweep=0.12)
    elif name == "pop_subtle":
        L, R = _synth_pop()
    elif name == "tick_mech":
        L, R = _synth_tick()
    elif name == "hit_warm":
        L, R = _synth_hit_warm()
    elif name == "chime_glass":
        L, R = _synth_chime_glass()
    elif name == "paper_flip":
        L, R = _synth_paper_flip()
    elif name == "stinger_reveal":
        L, R = _synth_stinger_reveal()
    elif name == "chalk_tick":
        L, R = _synth_chalk_tick()
    elif name == "bamboo_chime":
        L, R = _synth_bamboo_chime()
    elif name == "punch_snap":
        L, R = _synth_punch_snap()
    elif name == "countdown_beep":
        L, R = _synth_countdown_beep()
    elif name == "camera_shutter":
        L, R = _synth_camera_shutter()
    elif name == "stamp_approve":
        L, R = _synth_stamp_approve()
    elif name == "keycap_click":
        L, R = _synth_keycap_click()
    elif name == "whistle_short":
        L, R = _synth_whistle_short()
    elif name == "rewind_zip":
        L, R = _synth_rewind_zip()
    else:
        raise ValueError(f"Unknown SFX '{name}'; available: {', '.join(SFX_CATALOG)}")
    return _write_stereo_wav(out_path, L, R)


def ensure_sfx_pack(cache_dir: Path) -> Dict[str, Path]:
    cache_dir.mkdir(parents=True, exist_ok=True)
    out: Dict[str, Path] = {}
    for name in SFX_CATALOG:
        p = cache_dir / f"{name}.wav"
        if not p.is_file():
            synthesize_sfx(name, p)
        out[name] = p
    return out
