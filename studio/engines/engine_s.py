#!/usr/bin/env python3
"""engine_s.py — Mediar Engine S v1.4 local renderer (footage-first stage engine + .fcproj multi-track export).

Pipeline:
  1. Load aligned narration (supports both `audio/clean/SEG_xx.json` and Mediar `*.wav.words.json`).
  2. Resolve recalls (including locked `???` slots unveiled in later recall stages), normalize `bg` requests,
     and fetch local real footage / news reels / web screenshots / stock via `studio.assets_s`.
  3. Match backdrops to narration (`about` keywords), compose per-stage background videos with sub-pixel
     3:2 constant-speed push/pull (`perspective`), 16:9 full-frame dimming carry (`carry_dim`), and cutaway relays.
  4. Render each stage through `EphemeralRenderServer` + `chrome_html_renderer.mjs` (zero template files on disk)
     with exact frame-count verification and per-frame DOM layout QA (`qa/*.json`).
  5. Mix constant -20.5 dB BGM bed + narration to -12 LUFS (-1 dBTP limiter) with optional outro music swell,
     export 16:9 / 9:16 MP4s + editable multi-track `.fcproj` (persisting clips in `project_media/`) + review grid.
"""
from __future__ import annotations

import argparse
import copy
import json
import math
import re
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from studio import CHROME_HTML_RENDERER, assets_s, brain_client, ffmpeg_compat
from studio.local_render_server import EphemeralRenderServer
from studio.qa.aesthetic_review import build_contact_sheet, compact_contact_sheet_jpg

FPS = 30
TICKS_PER_SEC = 254_016_000_000
TPF = TICKS_PER_SEC // FPS
SIZES = {"9x16": (1080, 1920), "16x9": (1920, 1080)}
SUB_MAX_CHARS = {"9x16": 16, "16x9": 24}
PUNCT = set("，。！？、；：,.!?;:…—“”\"'「」『』（）()《》 \n\t")
QUOTES = set("“”\"'「」『』《》")
STAGE_LEAD_S = 0.20

HALO_DEFAULT = {"K01_phrase", "S06_brand"}
HALO_GAP_S = 60.0
CUT_PUSH_PCT = 1.9
CUT_PUSH_ORDER = (1, 1, -1, 1, -1)
PROMISE_RE = re.compile(r"[一二两三四五六七八九十0-9]+件事")
PAUSE_MIN_S = 0.16

BASE_DEFAULT = "footage"
BG_BLUR_PX = 15.0
BG_SLOW_MAX = 1.5
BG_MIN_SHOT_S = 1.5
NO_PANEL = {"K01_phrase", "C01_chapter", "S06_brand"}
DARK_DEFAULT = {"S06_brand"}
FOOT_DIM = "eq=saturation=0.55:brightness=-0.10:contrast=1.05"
GRADES = {"amber": (1.0, 0.70, 0.02), "blue": (0.11, 0.30, 1.0), "mono": (1.0, 1.0, 1.0)}
BG_REQ_KEYS = ("stock", "ai", "shot", "news")
BG_SHOT_MAX_S = 5.5
CUT_FADE_S = 0.18

BGM_REL_DB = -20.5
OUTRO_LIFT_DB = 14.0
LUFS_TARGET = -12.0
LIMIT_DB = -3.0
VOICE_COMP = "acompressor=threshold=0.063:ratio=3:attack=5:release=120:knee=4"

NUM_RUN = re.compile(r"[0-9A-Za-z.%$]")
AUTO_HI = re.compile(r"\$?\d+(?:\.\d+)?(?:万亿|亿|万|千|百)?(?:美元|美金|元|%|倍|张|次|年|岁|人|分钟|天|家)?")
IMG_FILE = re.compile(r"\.(png|jpe?g|webp|gif|svg|avif|bmp)$", re.I)

RECALL_STEP_S, RECALL_SPAN_S, RECALL_START_S = 0.2, 0.9, 0.25
_TIME_KEY = re.compile(r"(^cue$|_cue$|^at_s$|_at_s$|^delay$)")


def _sh(cmd: list[str]) -> Any:
    r = ffmpeg_compat.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        raise RuntimeError(f"command failed ({cmd[0]}): {(r.stderr or r.stdout)[-2000:]}")
    return r


def probe_duration(p: Path) -> float:
    r = _sh(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(p)])
    return float(r.stdout.strip())


def probe_size(p: Path) -> tuple[int, int]:
    r = _sh(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height", "-of", "csv=p=0", str(p)])
    try:
        w, h = (int(x) for x in r.stdout.strip().split(",")[:2])
        return w, h
    except ValueError:
        return 0, 0


def count_frames(p: Path) -> int:
    r = _sh(["ffprobe", "-v", "error", "-select_streams", "v:0", "-count_packets", "-show_entries", "stream=nb_read_packets", "-of", "csv=p=0", str(p)])
    return int(r.stdout.strip())


def ebur128(p: Path) -> dict:
    r = ffmpeg_compat.run(
        ["ffmpeg", "-hide_banner", "-nostats", "-i", str(p), "-vn", "-af", "ebur128=peak=true", "-f", "null", "-"],
        capture_output=True, text=True, errors="ignore",
    )
    tail = r.stderr[r.stderr.rfind("Summary:"):]
    g = lambda k: float(re.search(k + r":\s+(-?inf|-?[\d.]+)", tail).group(1))
    return {"lufs": g("I"), "lra": g("LRA"), "true_peak_db": g("Peak")}


def _bed_under_voice(vid: Path, first_s: float, last_s: float) -> dict:
    import array, statistics
    p = ffmpeg_compat.run(
        ["ffmpeg", "-loglevel", "error", "-i", str(vid), "-vn", "-ac", "1", "-ar", "16000", "-f", "f32le", "-"],
        capture_output=True,
    )
    a = array.array("f")
    a.frombytes(p.stdout)
    hop = 320
    nfr = len(a) // hop
    if nfr < 10:
        return {}
    lv = []
    for k in range(nfr):
        seg = a[k * hop : (k + 1) * hop]
        rms = math.sqrt(sum(x * x for x in seg) / hop)
        lv.append(20.0 * math.log10(max(rms, 1e-6)))
    i0, i1 = int(first_s * 50) + 5, min(nfr, int(last_s * 50))
    span = lv[i0:i1]
    if len(span) < 50:
        return {}
    s_sorted = sorted(span)
    p90 = s_sorted[min(len(s_sorted) - 1, int(0.9 * (len(s_sorted) - 1)))]
    loud = [x for x in span if x > p90 - 20.0]
    sp = float(statistics.median(loud)) if loud else float(statistics.median(span))
    quiet = [x < sp - 15.0 for x in span]
    lev, i = [], 0
    while i < len(span):
        if quiet[i]:
            j = i
            while j < len(span) and quiet[j]:
                j += 1
            if j - i >= 5:
                sub = sorted(span[i:j])
                lev.append(float(sub[min(len(sub) - 1, int(0.2 * (len(sub) - 1)))]))
            i = j
        else:
            i += 1
    bed = [x for x in lev if x >= -55.0]
    return {
        "speech_level_db": round(sp, 1),
        "quiet_runs": len(lev),
        "bed_runs": len(bed),
        "bed_rel_db": round(float(statistics.median(bed)) - sp, 1) if bed else None,
    }


def _raw_frames_s(path: Path, w: int, fps: float, gray: bool) -> Tuple[List[bytes], int, int]:
    r = ffmpeg_compat.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height", "-of", "csv=p=0", str(path)],
        capture_output=True, text=True,
    )
    W, H = map(int, r.stdout.strip().split(","))
    h = int(round(H * w / W / 2) * 2)
    ch = 1 if gray else 3
    p = ffmpeg_compat.run(
        ["ffmpeg", "-loglevel", "error", "-i", str(path), "-vf", f"fps={fps},scale={w}:{h}", "-f", "rawvideo", "-pix_fmt", "gray" if gray else "rgb24", "-"],
        capture_output=True,
    )
    raw = p.stdout or b""
    fsize = w * h * ch
    n = len(raw) // fsize if fsize else 0
    return [raw[i * fsize : (i + 1) * fsize] for i in range(n)], w, h


def _hue_share_bytes(rgb_frames: List[bytes]) -> Tuple[float, int]:
    hist = [0] * 12
    total = 0
    for fr in rgb_frames:
        mv = memoryview(fr)
        for i in range(0, len(mv) - 2, 12):
            r, g, b = mv[i] / 255.0, mv[i + 1] / 255.0, mv[i + 2] / 255.0
            mx = max(r, g, b)
            mn = min(r, g, b)
            if mx <= 0.25 or (mx - mn) / mx <= 0.35:
                continue
            d = mx - mn + 1e-6
            if mx == r:
                hh = (((g - b) / d) % 6.0) * 60.0
            elif mx == g:
                hh = (((b - r) / d) + 2.0) * 60.0
            else:
                hh = (((r - g) / d) + 4.0) * 60.0
            hist[min(11, int(hh // 30))] += 1
            total += 1
    if total < 120:
        return 1.0, -1
    pairs = [hist[k] + hist[(k + 1) % 12] for k in range(12)]
    best_k = max(range(12), key=lambda k: pairs[k])
    return float(pairs[best_k] / total), best_k * 30


def _probe_ratio_video_stats_s(vid: Path) -> Dict[str, Any]:
    if not vid.exists():
        return {"exists": False, "filename": vid.name}
    g_list, gw, gh = _raw_frames_s(vid, 80, 10, True)
    n_g = len(g_list)
    dur = n_g / 10.0
    npx = max(1, gw * gh)
    luma = [sum(fr) / npx for fr in g_list]
    black = [round(i / 10.0, 1) for i, v in enumerate(luma) if v < 6.0]
    diff = [sum(abs(a - b) for a, b in zip(g_list[i], g_list[i + 1])) / npx for i in range(max(0, n_g - 1))]
    flash = [
        round(i / 10.0, 1)
        for i in range(1, n_g - 1)
        if abs(luma[i] - luma[i - 1]) > 35 and abs(luma[i] - luma[i + 1]) > 35 and abs(luma[i - 1] - luma[i + 1]) < 10
    ]
    lag = [sum(abs(a - b) for a, b in zip(g_list[i], g_list[i + 10])) / npx for i in range(max(0, n_g - 10))] if n_g > 12 else [0.0]
    lag_sorted = sorted(lag)
    p75 = lag_sorted[min(len(lag_sorted) - 1, int(0.75 * (len(lag_sorted) - 1)))]
    thr = max(14.0, float(p75))
    pk, last_t = [], -99.0
    for i in range(1, len(lag) - 1):
        if lag[i] >= thr and lag[i] >= lag[i - 1] and lag[i] >= lag[i + 1]:
            t_ = (i + 10) / 10.0
            if t_ - last_t >= 1.2:
                pk.append(t_)
                last_t = t_
    vcpm = len(pk) / max(dur / 60.0, 1e-6)
    first30 = sum(1 for t_ in pk if t_ <= 30.0)
    cuts = sum(1 for d_v in diff if d_v > 28.0)
    cpm = cuts / max(dur / 60.0, 1e-6)
    moving = [d_v > 0.6 for d_v in diff]
    run = best = 0
    for m in moving:
        run = 0 if m else run + 1
        best = max(best, run)
    share = (sum(1 for m in moving if m) / len(moving)) if moving else 0.0
    rgb_list, _, _ = _raw_frames_s(vid, 96, 1, False)
    hs, h0 = _hue_share_bytes(rgb_list)
    return {
        "exists": True,
        "filename": vid.name,
        "duration_s": round(dur, 1),
        "black_frame_times_s": black,
        "flash_frame_times_s": flash,
        "hard_cuts": cuts,
        "cuts_per_min": round(cpm, 1),
        "visual_changes_per_min": round(vcpm, 1),
        "first30s_changes": first30,
        "longest_static_s": round(best / 10, 1),
        "motion_share": round(share, 2),
        "hue_family_share": round(hs, 2),
        "hue_family_start_deg": h0,
    }


def _collect_qa_s_payload(out_dir: str | Path, name: str = "engine_s") -> Dict[str, Any]:
    """Client-side local probe collector for Engine S remote/local cloud QA (zero cloud imports)."""
    out = Path(out_dir)
    comp = json.loads((out / "compiled.json").read_text("utf-8"))
    hits: List[Dict[str, Any]] = []
    if (out / "qa").is_dir():
        for q in sorted((out / "qa").glob("*.json")):
            if q.name.startswith("._"):
                continue
            d = json.loads(q.read_text("utf-8"))
            for h in d.get("hits", []):
                hits.append({"stage": d.get("id") or q.stem, **h})

    sp_ = comp.get("speech") or {}
    total_s = sum(st["frames"] for st in comp["stages"]) / 30
    au = comp.get("audio") or {}
    vids = [out / f"{name}_{r}.mp4" for r in comp["ratios"]]
    vid0 = next((v for v in vids if v.exists()), None)
    snd = None
    if vid0 is not None and au:
        firsts_ = [v["first_s"] for v in sp_.values() if v.get("first_s") is not None]
        snd = {**ebur128(vid0), **_bed_under_voice(vid0, min(firsts_ or [0.0]), au.get("last_word_s") or total_s)}

    ratio_video_stats = {
        ratio: _probe_ratio_video_stats_s(out / f"{name}_{ratio}.mp4")
        for ratio in comp["ratios"]
    }
    return {
        "name": name,
        "compiled": comp,
        "qa_hits": hits,
        "sound": snd,
        "ratio_video_stats": ratio_video_stats,
    }


class Narration:
    """Aligned character-level narration loader supporting both clean SEG_xx.json and Mediar *.wav.words.json."""

    def __init__(self, case: Path, seg: str, seg_spec: Optional[dict] = None):
        seg_spec = seg_spec or {}
        wav_override = seg_spec.get("audio_path")
        words_override = seg_spec.get("words_path")
        if wav_override:
            self.wav = (case / wav_override).resolve() if not Path(wav_override).is_absolute() else Path(wav_override)
        else:
            self.wav = case / "audio" / "clean" / f"{seg}.wav"
        if words_override:
            jpath = (case / words_override).resolve() if not Path(words_override).is_absolute() else Path(words_override)
        elif (case / "audio" / "clean" / f"{seg}.json").is_file():
            jpath = case / "audio" / "clean" / f"{seg}.json"
        elif Path(str(self.wav) + ".words.json").is_file():
            jpath = Path(str(self.wav) + ".words.json")
        else:
            raise FileNotFoundError(f"[{seg}] missing alignment json for {self.wav}")

        d = json.loads(jpath.read_text("utf-8"))
        if isinstance(d.get("alignment"), dict):
            al = d["alignment"]
            self.chars = list(al["characters"])
            self.st = [float(x) for x in al["character_start_times_seconds"]]
            self.en = [float(x) for x in al["character_end_times_seconds"]]
        else:
            words = d.get("words") if isinstance(d, dict) else d
            if not isinstance(words, list) or not words:
                raise ValueError(f"[{seg}] empty words list in {jpath}")
            # Restore punctuation from segments when character alignment stripped punctuation
            seg_texts = [str(s.get("text") or "") for s in (d.get("segments") or []) if isinstance(s, dict) and s.get("text")] if isinstance(d, dict) else []
            raw_chars: List[str] = []
            raw_st: List[float] = []
            raw_en: List[float] = []
            for w in words:
                tok = str(w.get("text") or "")
                s0, s1 = float(w.get("start", 0.0)), float(w.get("end", w.get("start", 0.0)))
                if not tok:
                    continue
                step = (s1 - s0) / max(1, len(tok))
                for k_i, ch in enumerate(tok):
                    raw_chars.append(ch)
                    raw_st.append(s0 + k_i * step)
                    raw_en.append(s0 + (k_i + 1) * step)
            if seg_texts and not any(ch in "，。！？、；：" for ch in raw_chars):
                ref = "".join(seg_texts)
                ec, est, een = [], [], []
                r_pos = 0
                for ch, s0, s1 in zip(raw_chars, raw_st, raw_en):
                    ec.append(ch); est.append(s0); een.append(s1)
                    hit = ref.find(ch, r_pos)
                    if hit >= 0 and hit - r_pos <= 6:
                        r_pos = hit + 1
                        while r_pos < len(ref) and ref[r_pos] in "，。！？、；：":
                            ec.append(ref[r_pos]); est.append(s1); een.append(s1)
                            r_pos += 1
                raw_chars, raw_st, raw_en = ec, est, een
            self.chars, self.st, self.en = raw_chars, raw_st, raw_en

        self.text = "".join(self.chars)
        self.duration = probe_duration(self.wav) if self.wav.exists() else float(self.en[-1])
        self.seg = seg

    def find(self, needle: str, start: int = 0) -> int:
        i = self.text.find(needle, start)
        if i < 0:
            i = self.text.find(needle)
        if i < 0:
            # Fallback: punctuation-insensitive search
            # 标点和 % · $ ℃ 这类不念的符号都不算：只按念出来的字（汉字、字母、数字）找
            clean_n = "".join(ch for ch in needle if ch not in PUNCT and ch.isalnum())
            if clean_n:
                chars_clean, idx_map = [], []
                for k, ch in enumerate(self.chars):
                    if ch not in PUNCT and ch.isalnum():
                        chars_clean.append(ch)
                        idx_map.append(k)
                flat = "".join(chars_clean)
                start_clean = sum(1 for k in idx_map if k < start)
                pos = flat.find(clean_n, start_clean)
                if pos < 0:
                    pos = flat.find(clean_n)
                if pos >= 0:
                    return idx_map[pos]
            raise ValueError(f"[{self.seg}] cue not found in narration: {needle!r}")
        return i

    def t_at(self, idx: int) -> float:
        while idx < len(self.chars) - 1 and self.chars[idx] in PUNCT:
            idx += 1
        return float(self.st[idx])


def build_cues(nar: Narration, max_chars: int, hi_words: list[str]) -> list[dict]:
    clauses: list[list[int]] = []
    cur: list[int] = []
    n_ch = len(nar.chars)
    for i, ch in enumerate(nar.chars):
        is_decimal_dot = ch == "." and 0 < i < n_ch - 1 and nar.chars[i - 1].isdigit() and nar.chars[i + 1].isdigit()
        if ch in PUNCT and not is_decimal_dot:
            if cur:
                clauses.append(cur)
                cur = []
        else:
            cur.append(i)
    if cur:
        clauses.append(cur)

    pieces: list[list[int]] = []
    for c in clauses:
        if len(c) <= max_chars:
            pieces.append(c)
            continue
        n = math.ceil(len(c) / max_chars)
        size = math.ceil(len(c) / n)
        k = 0
        while k < len(c):
            cut = min(len(c), k + size)
            while 0 < cut < len(c) and NUM_RUN.match(nar.chars[c[cut]]) and NUM_RUN.match(nar.chars[c[cut - 1]]):
                cut += 1
            pieces.append(c[k:cut])
            k = cut

    cues = []
    for p in pieces:
        txt = "".join(nar.chars[i] for i in p if nar.chars[i] not in QUOTES)
        if not txt:
            continue
        hi = next((w for w in hi_words if w and w in txt), None)
        if hi is None:
            m = AUTO_HI.search(txt)
            hi = m.group(0) if m and len(m.group(0)) >= 2 else None
        cues.append({"t0": float(nar.st[p[0]]), "t1": float(nar.en[p[-1]]), "text": txt, "hi": hi})
    for a, b in zip(cues, cues[1:]):
        a["t1"] = b["t0"] if b["t0"] - a["t1"] < 0.35 else a["t1"] + 0.15
    if cues:
        cues[-1]["t1"] = min(nar.duration, cues[-1]["t1"] + 0.3)
    return cues


def compile_props(obj, nar: Narration, base_idx: int, t0: float, case: Path):
    if isinstance(obj, str) and IMG_FILE.search(obj) and not re.match(r"^(file|https?|data):", obj):
        p = (case / obj).resolve()
        if not p.exists():
            raise FileNotFoundError(f"image not found: {p}")
        return p.as_uri()
    if isinstance(obj, list):
        return [compile_props(x, nar, base_idx, t0, case) for x in obj]
    if not isinstance(obj, dict):
        return obj
    out = {}
    # 舞台比念到的词晚开场时（前一个舞台占着），舞台内时刻记 0：一开场就在，不记负数
    delay = float(obj.get("delay", 0) or 0)
    for k, v in obj.items():
        if k == "delay":
            continue
        if k == "cue":
            if v is None:
                out["at_s"] = None
            elif isinstance(v, str):
                out["at_s"] = round(max(0.0, nar.t_at(nar.find(v, base_idx)) - t0 + delay), 3)
        elif k.endswith("_chars_cue") and isinstance(v, str):
            i = nar.find(v, base_idx)
            out[k[: -len("_chars_cue")] + "_chars_at"] = [round(max(0.0, float(nar.st[min(len(nar.st) - 1, i + j)]) - t0), 3) for j in range(len(v))]
        elif k.endswith("_cue") and isinstance(v, str):
            out[k[:-4] + "_at_s"] = round(max(0.0, nar.t_at(nar.find(v, base_idx)) - t0), 3)
        else:
            out[k] = compile_props(v, nar, base_idx, t0, case)
    return out


def _retime(o, t: float):
    if isinstance(o, list):
        return [_retime(x, t) for x in o]
    if not isinstance(o, dict):
        return o
    if o.get("locked"):
        return dict(o)
    out = {}
    for k, v in o.items():
        if k.endswith("_chars_cue") or k.endswith("_chars_at") or k == "delay":
            continue
        if k in ("cue", "at_s"):
            out["at_s"] = None if v is None else round(t, 3)
        elif k.endswith("_cue"):
            out[k[:-4] + "_at_s"] = round(t, 3)
        elif k.endswith("_at_s"):
            out[k] = round(t, 3)
        else:
            out[k] = _retime(v, t)
    return out


def recall_props(prev: dict, cur: dict, replay: bool) -> tuple[dict, int]:
    out = {}
    for k, v in prev.items():
        if isinstance(v, list) and v and all(isinstance(x, dict) for x in v):
            step = min(RECALL_STEP_S, RECALL_SPAN_S / len(v))
            out[k] = [_retime(x, RECALL_START_S + j * step if replay else 0.0) for j, x in enumerate(v)]
        elif _TIME_KEY.search(k):
            out.update(_retime({k: v}, 0.0))
        else:
            out[k] = _retime(v, 0.0)
    new = 0
    for k, v in cur.items():
        if isinstance(v, list) and isinstance(out.get(k), list):
            for x in v:
                if isinstance(x, dict) and "edit" in x:
                    j = int(x["edit"])
                    if not 0 <= j < len(out[k]):
                        raise ValueError(f"recall edit {j} out of range for {k}")
                    merged = {**out[k][j], **{kk: vv for kk, vv in x.items() if kk != "edit"}}
                    if "cue" in x or "at_s" in x:
                        merged.pop("locked", None)
                    out[k][j] = merged
                else:
                    out[k].append(x)
                new += 1
        else:
            out[k] = v
    return out, new


def resolve_recalls(spec: dict) -> None:
    seen = {}
    for seg, seg_spec in spec["segments"].items():
        for i, st in enumerate(seg_spec["stages"]):
            rc = st.get("recall")
            if rc:
                rid = rc if isinstance(rc, str) else rc["id"]
                if rid not in seen:
                    raise ValueError(f"recall '{rid}' in {seg} stage {i}: no earlier stage has that id")
                pc, pp = seen[rid]
                if st.get("component", pc) != pc:
                    raise ValueError(f"recall '{rid}' component mismatch")
                props, new = recall_props(pp, st.get("props", {}), rc.get("replay", True) if isinstance(rc, dict) else True)
                st["component"], st["props"], st["_recall"] = pc, props, {"id": rid, "new": new}
            if st.get("id"):
                seen[st["id"]] = (st["component"], copy.deepcopy(st.get("props", {})))


def fill_starts(starts: list, end: float) -> list:
    k = 0
    while k < len(starts):
        if starts[k] is None:
            j = k
            while j < len(starts) and starts[j] is None:
                j += 1
            a_, b_ = starts[k - 1], (starts[j] if j < len(starts) else end)
            for m in range(k, j):
                starts[m] = a_ + (b_ - a_) * (m - k + 1) / (j - k + 1)
            k = j
        k += 1
    return starts


def normalize_bg(spec: dict, clips: dict) -> None:
    ids = {c.get("id") for c in clips.get("clips", [])}
    for seg, seg_spec in spec["segments"].items():
        for i, st in enumerate(seg_spec["stages"]):
            st["_source0"] = st.get("source", "")
            b = st.get("bg")
            if b is None:
                continue
            if b == "dark" or (isinstance(b, dict) and b.get("dark")):
                st["bg"] = "dark"
                continue
            out = []
            for k, s in enumerate(b if isinstance(b, list) else [b]):
                if not isinstance(s, dict):
                    raise ValueError(f"stage bg in {seg} stage {i} must be an object")
                if any(key in s for key in BG_REQ_KEYS) and not s.get("clip"):
                    cid = f"BG_{seg}_{i:02d}_{k}"
                    if cid not in ids:
                        clips.setdefault("clips", []).append({"id": cid, **{kk: s[kk] for kk in (*BG_REQ_KEYS, "aspect", "from", "to", "shots", "about") if kk in s}})
                        ids.add(cid)
                    s = {**{kk: vv for kk, vv in s.items() if kk not in BG_REQ_KEYS and kk not in ("aspect", "from", "to", "shots", "about")}, "clip": cid}
                elif not s.get("clip") and not s.get("image"):
                    raise ValueError(f"stage bg in {seg} stage {i} needs clip, image or request")
                out.append(s)
            st["bg"] = out


def plan_segment(spec: dict, seg_spec: dict, nar: Narration, case: Path) -> list[dict]:
    stages = seg_spec["stages"]
    marks = []
    search = 0
    for i, st in enumerate(stages):
        if i == 0:
            marks.append((0, 0.0))
            continue
        idx = nar.find(st["from_cue"], search)
        search = idx
        marks.append((idx, max(marks[-1][1] + 1.0, nar.t_at(idx) - STAGE_LEAD_S)))
    frames = [round(t * FPS) for _, t in marks] + [round(nar.duration * FPS)]
    plan = []
    for i, st in enumerate(stages):
        f0, f1 = frames[i], frames[i + 1]
        t0 = f0 / FPS
        dur = (f1 - f0) / FPS
        props = compile_props(st.get("props", {}), nar, marks[i][0], t0, case)
        cuts = []
        for c in st.get("cutaways", []):
            ci = nar.find(c["from_cue"], marks[i][0])
            ct0 = max(0.0, nar.t_at(ci) - t0 - 0.05)
            ct1 = (nar.t_at(nar.find(c["to_cue"], ci)) - t0) if "to_cue" in c else (ct0 + float(c.get("dur_s", 2.8)))
            ct1 = min(ct1, dur - 0.1)
            cc = {"t0": round(ct0, 3), "t1": round(ct1, 3), "clip": c.get("clip")}
            shots = c.get("shots") or [{"clip": c.get("clip"), "push": c.get("push")}]
            starts = [ct0] + [(nar.t_at(nar.find(s["from_cue"], ci)) - t0 - 0.05) if s.get("from_cue") else None for s in shots[1:]]
            starts = fill_starts(starts, ct1)
            ends = starts[1:] + [ct1]
            for s, a_, b_ in zip(shots, starts, ends):
                if b_ - a_ < 0.8:
                    raise ValueError(f"cutaway shot {s.get('clip')} is {b_ - a_:.2f}s (< 0.8 s) in {nar.seg} stage {i}")
            cc["shots"] = [{"t0": round(a_, 3), "t1": round(b_, 3), "clip": s.get("clip"), "push": s.get("push")} for s, a_, b_ in zip(shots, starts, ends)]
            lowers, cur = [], c.get("lower")
            for s, a_, b_ in zip(shots, starts, ends):
                if s.get("lower") is not None:
                    cur = s["lower"]
                if not cur:
                    continue
                if lowers and lowers[-1]["lower"] is cur and abs(lowers[-1]["t1"] - a_) < 1e-3:
                    lowers[-1]["t1"] = round(b_, 3)
                else:
                    lowers.append({"t0": round(a_, 3), "t1": round(b_, 3), "lower": cur})
            if lowers:
                cc["lowers"] = lowers
            if c.get("phrase"):
                cc["phrase"] = compile_props(c["phrase"], nar, ci, t0, case)
            if c.get("number"):
                cc["number"] = compile_props(c["number"], nar, ci, t0, case)
            if c.get("lower"):
                cc["lower"] = c["lower"]
            if c.get("eyebrow"):
                cc["eyebrow"] = c["eyebrow"]
            cuts.append(cc)
        crumb = st["crumb"] if "crumb" in st else seg_spec.get("crumb")
        bg = st.get("bg")
        if isinstance(bg, list):
            starts = fill_starts([0.0] + [(nar.t_at(nar.find(s["from_cue"], marks[i][0])) - t0 - 0.05) if s.get("from_cue") else None for s in bg[1:]], dur)
            ends = starts[1:] + [dur]
            bg = [{"t0": round(a_, 3), "t1": round(b_, 3), **{k: s[k] for k in ("clip", "image", "push") if k in s}} for s, a_, b_ in zip(bg, starts, ends)]
            for s in bg:
                if s["t1"] - s["t0"] < 0.8:
                    raise ValueError(f"backdrop shot {s.get('clip') or s.get('image')} is {s['t1'] - s['t0']:.2f}s (< 0.8s)")
        point = compile_props(st["point"], nar, marks[i][0], t0, case) if isinstance(st.get("point"), dict) and st["point"].get("text") else None
        say_end = marks[i + 1][0] if i + 1 < len(stages) else len(nar.text)
        plan.append({
            "sid": st.get("id"),
            "point": point,
            "say": nar.text[marks[i][0]:say_end],
            "seg": nar.seg, "index": i, "component": st["component"], "t0": t0, "t1": f1 / FPS,
            "frames": f1 - f0, "crumb": crumb, "badge": st.get("badge", ""), "source": st.get("source", ""),
            "show_brand": bool(st.get("show_brand")), "cutaways": cuts, "props": props,
            "halo": st.get("halo"), "recall": st.get("_recall"), "assets": st.get("_assets", []),
            "source0": st.get("_source0", st.get("source", "")),
            "bg_req": bg, "blur": st.get("blur"), "grade": st.get("grade"), "panel": st.get("panel"),
        })
    return plan


def assign_backdrops(plan: list[dict], clips: dict, clip_rec: dict, case: Path, base: str) -> dict:
    path = {c["id"]: c["path"] for c in clips.get("clips", []) if c.get("path") and (case / c["path"]).exists()}
    used = {s.get("clip") for st in plan for cw in st["cutaways"] for s in cw["shots"]}
    used |= {s.get("clip") for st in plan if isinstance(st["bg_req"], list) for s in st["bg_req"]}
    used_files = {path[c] for c in used if c in path}
    pool = [c["id"] for c in clips.get("clips", []) if c.get("id") in path and c["id"] not in used and not c.get("alias")
            and path[c["id"]] not in used_files]
    about = {c["id"]: [w.lower() for w in assets_s.about_words(c)] for c in clips.get("clips", []) if c.get("id") in path}
    n_pool, starved, gaps, dur_of = len(pool), 0, 0, {}

    def D(cid: str) -> float:
        if cid not in dur_of:
            dur_of[cid] = probe_duration(case / path[cid])
        return dur_of[cid]

    def pick(say: str) -> tuple[str, bool | None]:
        s = say.lower()
        best, score = None, 0
        for cid in pool:
            n = sum(1 for w in about.get(cid) or [] if w and w in s)
            if n > score:
                best, score = cid, n
        if best:
            return best, True
        gen = next((cid for cid in pool if not about.get(cid)), None)
        return (gen, None) if gen else (pool[0], False)

    for st in plan:
        dur = st["frames"] / FPS
        req = st["bg_req"]
        panel = st["panel"] if st["panel"] is not None else st["component"] not in NO_PANEL
        if req == "dark" or (req is None and (base == "workbench" or st["component"] in DARK_DEFAULT)):
            st["bg"] = {"mode": "dark", "panel": bool(st["panel"]), "shots": []}
            continue
        gap = 0.0
        if isinstance(req, list):
            shots = [{**s, "t1": min(s["t1"], dur)} for s in req if s["t0"] < dur - 0.05]
            if shots:
                shots[-1]["t1"] = round(dur, 3)
        else:
            shots, t = [], 0.0
            while t < dur - 0.05 and pool:
                cid, match = pick(st.get("say", ""))
                pool.remove(cid)
                end = min(dur, t + min(BG_SHOT_MAX_S, D(cid) * BG_SLOW_MAX))
                if 0 < dur - end < BG_MIN_SHOT_S:
                    if dur - t <= D(cid) * 1.8:
                        end = dur
                    elif dur - BG_MIN_SHOT_S - t >= 0.8:
                        end = dur - BG_MIN_SHOT_S
                shots.append({"clip": cid, "t0": round(t, 3), "t1": round(end, 3), **({"match": match} if match is not None else {})})
                t = end
            if shots and t < dur - 0.05:
                c_ = shots[-1]
                c_["t1"] = round(min(dur, c_["t0"] + D(c_["clip"]) * 1.8 - 0.1), 3)
                gap = dur - c_["t1"]
                if gap < 0.05:
                    c_["t1"], gap = round(dur, 3), 0.0
                else:
                    gaps += 1
        if not shots:
            starved += 1
            st["bg"] = {"mode": "dark", "panel": bool(st["panel"]), "shots": [], "starved": True}
            continue
        for s in shots:
            L = s["t1"] - s["t0"] + 0.1
            if s.get("image"):
                s["src_wh"], s["still"] = list(probe_size(case / s["image"])), True
                continue
            if s["clip"] not in path:
                raise FileNotFoundError(f"backdrop clip missing: {s['clip']}")
            s["src_s"] = round(D(s["clip"]), 3)
            s["looped"] = D(s["clip"]) * 1.8 < L
            s["src_wh"] = list(probe_size(case / path[s["clip"]]))
            r = clip_rec.get(s["clip"]) or {"file": path[s["clip"]], "origin": "user"}
            st["assets"].append({
                "key": "backdrop", "clip": s["clip"],
                **{k: r[k] for k in ("file", "origin", "placeholder", "page", "author", "license", "prompt", "still", "source", "title", "date") if k in r},
                **({"credit": assets_s.credit_of(r)} if assets_s.credit_of(r) else {}),
            })
        blur = st["blur"] if st["blur"] is not None else (BG_BLUR_PX if panel else 0.0)
        st["bg"] = {"mode": "footage", "panel": panel, "blur": float(blur), "grade": st["grade"], "auto": req is None, "shots": shots,
                    **({"gap_s": round(gap, 3)} if gap else {})}
        st["source"] = assets_s.credit_line(st["assets"], st["source0"]) or st["source0"]
    return {"pool": n_pool, "used_auto": n_pool - len(pool), "starved": starved, "gaps": gaps}


def push_filter(push, L: float, out_wh: Optional[Tuple[int, int]] = None) -> str:
    r = float(push or 0) / 100.0
    if abs(r) < 1e-6:
        return ""
    if out_wh is not None and not ffmpeg_compat.has_filter("perspective"):
        # LGPL 版 ffmpeg 没有 perspective（GPL 滤镜）：换成 zoompan，不然有推拉的镜头直接出不来
        w, h = out_wh
        nf = max(1, int(round(L * FPS)))
        a, b = ("1", f"{1 + abs(r) * L:.5f}") if r > 0 else (f"{1 + abs(r) * L:.5f}", "1")
        return ffmpeg_compat.push_zoom_filter(width=w, height=h, fps=FPS, frames=nf, start_zoom=a, end_zoom=b) + ","
    sec = f"(in/{FPS})" if r > 0 else f"({L:.3f}-in/{FPS})"
    z = f"(1+{abs(r):.5f}*{sec})"
    x0, x1, y0, y1 = f"W/2-W/(2*{z})", f"W/2+W/(2*{z})", f"H/2-H/(2*{z})", f"H/2+H/(2*{z})"
    return f"perspective=x0='{x0}':y0='{y0}':x1='{x1}':y1='{y0}':x2='{x0}':y2='{y1}':x3='{x1}':y3='{y1}':interpolation=cubic:eval=frame,"


def prep_bg(case: Path, clips_index: dict, st: dict, dur: float, ratio: str, out: Path, carry: Path | None = None,
            carry_dim: bool = False) -> Path:
    W, H = SIZES[ratio]
    bg = st["bg"]
    fb = bg["mode"] == "footage"
    inputs = ["-f", "lavfi", "-i", f"color=c=0x0b0a09:s={W}x{H}:r={FPS}:d={dur + 0.15:.3f}"]
    chains, last, n = [], "0:v", 0
    if carry is not None and carry.exists():
        still = out.with_name(out.stem + "_carry.png")
        _sh(["ffmpeg", "-y", "-loglevel", "error", "-sseof", "-0.5", "-i", str(carry), "-update", "1", str(still)])
        n += 1
        inputs += ["-loop", "1", "-framerate", str(FPS), "-t", "0.5", "-i", str(still)]
        dim = "drawbox=x=0:y=0:w=iw:h=ih:color=0x100c0a@0.70:t=fill," if carry_dim else ""
        chains += [
            f"[{n}:v]scale={W}:{H},{dim}setpts=PTS-STARTPTS,format=yuv420p[c{n}]",
            f"[{last}][c{n}]overlay=enable='lt(t,{CUT_FADE_S + 0.1:.3f})':eof_action=pass[o{n}]",
        ]
        last = f"o{n}"

    def layer(src: Path, t0: float, t1: float, look: str, push, fade_in: bool, fade_out: bool, still: bool = False):
        nonlocal last, n
        L = t1 - t0 + 0.12
        n += 1
        if still:
            inputs.extend(["-loop", "1", "-framerate", str(FPS), "-t", f"{L + 0.2:.3f}", "-i", str(src)])
            f = 1.0
        else:
            D = probe_duration(src)
            f = 1.0 if D >= L else min(1.8, L / D)
            inputs.extend([*(["-stream_loop", "-1"] if D * f < L else []), "-i", str(src)])
        fades = ""
        if fade_in:
            fades += f"fade=t=in:st={t0:.3f}:d={CUT_FADE_S}:alpha=1,"
        if fade_out:
            fades += f"fade=t=out:st={max(t0, t1 - CUT_FADE_S):.3f}:d={CUT_FADE_S}:alpha=1,"
        pre = "format=yuva420p," if fades else ""
        chains.append(
            f"[{n}:v]setpts={f:.4f}*(PTS-STARTPTS),fps={FPS},scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},"
            f"{look}{push_filter(push, L, (W, H))}trim=duration={L:.3f},setpts=PTS-STARTPTS+{t0:.3f}/TB,{pre}{fades}"
            f"format={'yuva420p' if fades else 'yuv420p'}[c{n}]"
        )
        chains.append(f"[{last}][c{n}]overlay=enable='between(t,{t0:.3f},{t1 + 0.12:.3f})':eof_action=pass[o{n}]")
        last = f"o{n}"

    if fb:
        look = ""
        g = GRADES.get(bg.get("grade") or "")
        if g:
            look += f"hue=s=0,format=rgb24,colorchannelmixer=rr={g[0]}:gg={g[1]}:bb={g[2]},"
        if not bg["panel"]:
            look += FOOT_DIM + ","
        elif bg["blur"] > 0:
            look += f"gblur=sigma={bg['blur'] * min(W, H) / 1080:.2f},"
        for k, s in enumerate(bg["shots"]):
            if s.get("image"):
                layer(case / s["image"], s["t0"], s["t1"], look, s.get("push"), k == 0 and carry is not None, False, still=True)
                continue
            cl = clips_index.get(s.get("clip") or "")
            if not cl:
                raise FileNotFoundError(f"backdrop clip not in clips.json: {s.get('clip')}")
            layer(case / cl["path"], s["t0"], s["t1"], look, s.get("push"), k == 0 and carry is not None, False)

    for cw in st["cutaways"]:
        shots = cw["shots"]
        for k, c in enumerate(shots):
            cl = clips_index.get(c.get("clip") or "")
            if not cl:
                raise FileNotFoundError(f"cutaway clip not in clips.json: {c.get('clip')}")
            look = FOOT_DIM + "," if cw.get("shade", True) else ""
            layer(case / cl["path"], c["t0"], c["t1"], look, c.get("push"), fb and k == 0, fb and k == len(shots) - 1)

    args = ["ffmpeg", "-y", "-loglevel", "error", *inputs]
    if chains:
        args += ["-filter_complex", ";".join(chains), "-map", f"[{last}]"]
    args += ["-t", f"{dur + 0.10:.3f}", "-r", str(FPS), "-c:v", "libx264", "-crf", "18", "-preset", "veryfast", "-pix_fmt", "yuv420p", str(out)]
    _sh(args)
    return out


def build_audio(case: Path, wavs: list[Path], total: float, first_word_s: float, last_word_s: float,
                bgm: dict | None, work: Path, stem_dir: Optional[Path] = None) -> tuple[Path, dict]:
    lst = work / "audio_concat.txt"
    lst.write_text("".join(f"file '{w.as_posix()}'\n" for w in wavs), "utf-8")
    voice = work / "voice.wav"
    _sh(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(lst), "-af", VOICE_COMP,
         "-ar", "48000", "-ac", "1", "-c:a", "pcm_f32le", str(voice)])
    v_lufs = ebur128(voice)["lufs"]
    facts: Dict[str, Any] = {"bgm": None, "voice_lufs": v_lufs, "last_word_s": round(last_word_s, 3), "lufs_target": LUFS_TARGET}
    mix, lim = work / "mix.wav", work / "mix_limited.wav"
    vchain = f"[0:a]pan=stereo|c0=c0|c1=c0,apad=whole_dur={total:.3f}[v]"

    def master(g: Optional[float]) -> float:
        g_cur = LUFS_TARGET - ebur128(mix)["lufs"] if g is None else g
        for _ in range(4):
            _sh(["ffmpeg", "-y", "-loglevel", "error", "-i", str(mix), "-af",
                 f"volume={g_cur:.2f}dB,alimiter=limit={10 ** (LIMIT_DB / 20):.4f}:level=false:latency=1:attack=5:release=60",
                 "-c:a", "pcm_f32le", str(lim)])
            miss = LUFS_TARGET - ebur128(lim)["lufs"]
            if abs(miss) < 0.3:
                break
            g_cur += miss
        return g_cur

    g: Optional[float] = None
    bed_out_path: Optional[Path] = None
    if bgm:
        raw_p = bgm["path"]
        src = (case / raw_p).resolve() if not Path(raw_p).is_absolute() else Path(raw_p)
        if not src.exists():
            raise FileNotFoundError(f"bgm not found: {src}")
        start = float(bgm.get("start_s", 0))
        src_s = probe_duration(src)
        looped = src_s - start < total
        bed = work / "bed.wav"
        _sh(["ffmpeg", "-y", "-loglevel", "error"] + (["-stream_loop", "-1"] if looped else []) +
            ["-ss", f"{start:.3f}", "-i", str(src), "-t", f"{total:.3f}", "-ar", "48000", "-ac", "2", str(bed)])
        rel = float(bgm.get("rel_db", BGM_REL_DB))
        gain = v_lufs + rel - ebur128(bed)["lufs"]
        outro = max(0.0, total - last_word_s) if float(bgm.get("outro_s", 0)) > 0 else 0.0
        env = ""
        if outro > 0.5:
            T, L = last_word_s, total
            e = (f"if(lt(t,{T:.3f}),0,if(lt(t,{T + 0.3:.3f}),{OUTRO_LIFT_DB}*(t-{T:.3f})/0.3,"
                 f"{OUTRO_LIFT_DB}-40*(t-{T + 0.3:.3f})/{max(0.1, L - T - 0.3):.3f}))")
            env = f",volume='pow(10,({e})/20)':eval=frame"
        got = None
        for _ in range(4):
            bchain = f"[1:a]volume={gain:.2f}dB{env},afade=t=in:d=0.05,afade=t=out:st={max(0.0, total - 0.3):.3f}:d=0.3[b]"
            _sh(["ffmpeg", "-y", "-loglevel", "error", "-i", str(voice), "-i", str(bed), "-filter_complex",
                 f"{vchain};{bchain};[v][b]amix=inputs=2:normalize=0:duration=first[m]", "-map", "[m]",
                 "-t", f"{total:.3f}", "-c:a", "pcm_f32le", str(mix)])
            g = master(g)
            got = _bed_under_voice(lim, first_word_s, last_word_s).get("bed_rel_db")
            if got is None:
                gain -= 6
                continue
            if abs(got - rel) < 0.5:
                break
            gain += rel - got
        if stem_dir:
            bed_out_path = stem_dir / "bgm_stem.m4a"
            _sh(["ffmpeg", "-y", "-loglevel", "error", "-i", str(bed), "-af",
                 f"volume={gain + (g or 0):.2f}dB{env},afade=t=in:d=0.05,afade=t=out:st={max(0.0, total - 0.3):.3f}:d=0.3",
                 "-t", f"{total:.3f}", "-ar", "48000", "-c:a", "aac", "-b:a", "192k", str(bed_out_path)])
        facts["bgm"] = {"path": bgm["path"], "start_s": start, "rel_db": rel, "measured_rel_db": got,
                        "outro_s": round(outro, 2), "src_s": round(src_s, 3), "looped": looped}
    else:
        _sh(["ffmpeg", "-y", "-loglevel", "error", "-i", str(voice), "-filter_complex", vchain, "-map", "[v]",
             "-t", f"{total:.3f}", "-c:a", "pcm_f32le", str(mix)])
        g = master(g)
    if stem_dir:
        v_stem = stem_dir / "voice_master_stem.m4a"
        _sh(["ffmpeg", "-y", "-loglevel", "error", "-i", str(voice), "-af",
             f"pan=stereo|c0=c0|c1=c0,apad=whole_dur={total:.3f},volume={(g or 0):.2f}dB",
             "-t", f"{total:.3f}", "-ar", "48000", "-c:a", "aac", "-b:a", "192k", str(v_stem)])
    out = work / "audio.m4a"
    _sh(["ffmpeg", "-y", "-loglevel", "error", "-i", str(lim), "-ar", "48000", "-c:a", "aac", "-b:a", "192k", str(out)])
    facts["gain_db"] = round(g or 0.0, 2)
    return out, facts


def top_changes(a: dict, b: dict) -> list[str]:
    base = lambda c: {k: v for k, v in (c or {}).items() if k not in ("sub", "sub_no")}
    out = []
    if base(a["crumb"]) != base(b["crumb"]):
        out.append("crumb")
    elif (a["crumb"] or {}).get("sub") != (b["crumb"] or {}).get("sub"):
        out.append("crumbsub")
    if a["badge"] != b["badge"]:
        out.append("badge")
    return out


def base_of(st: dict, prv: dict | None, nxt: dict | None) -> dict:
    b = st["bg"]
    return {
        "mode": b["mode"],
        "panel": bool(b["panel"]),
        "panelIn": bool(b["panel"]) and not (prv and prv["bg"]["panel"]),
        "panelOut": bool(b["panel"]) and not (nxt and nxt["bg"]["panel"]),
        "from": prv["bg"]["mode"] if prv else None,
    }


def _export_fcproj(
    fcproj_path: Path,
    title: str,
    ratio: str,
    stage_files: List[Tuple[dict, Path]],
    voice_stem: Optional[Path],
    bgm_stem: Optional[Path],
    log_dir: Path,
) -> Optional[str]:
    """Build an editable multi-track MediarCut `.fcproj` referencing persistent `project_media/` clips."""
    from studio.runtime import resolve_filmcraft_cli
    if not resolve_filmcraft_cli():
        return None
    repo_root = Path(__file__).resolve().parents[2]
    scripts_dir = str(repo_root / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    import fcmcp  # noqa: E402
    W, H = SIZES[ratio]
    try:
        with fcmcp.FilmCraft(str(log_dir), log_name=f"fc_build_{ratio}.jsonl") as fc:
            fc.run("file.newSequence", name=title, width=W, height=H, fps=FPS, sampleRate=48000, video=6, audio=2)
            valid_stages = [(st, p.resolve()) for st, p in stage_files if p.is_file()]
            v1_items = fc.run("file.import", paths=[str(p) for _, p in valid_stages])["items"] if valid_stages else []
            cur_f = 0
            for (st, _), mid in zip(valid_stages, v1_items):
                if isinstance(mid, dict):
                    mid = mid.get("id")
                if mid is not None:
                    fc.run("timeline.place", item=mid, track="V1", time=cur_f * TPF, sourceIn=0, duration={"frame": int(st["frames"])}, audio=False)
                cur_f += int(st["frames"])
            if voice_stem and voice_stem.is_file():
                vid_m = fc.run("file.import", paths=[str(voice_stem.resolve())])["items"][0]
                if isinstance(vid_m, dict):
                    vid_m = vid_m.get("id")
                if vid_m is not None:
                    fc.run("timeline.place", item=vid_m, track="A1", time=0, sourceIn=0, duration={"frame": cur_f})
            if bgm_stem and bgm_stem.is_file():
                bid_m = fc.run("file.import", paths=[str(bgm_stem.resolve())])["items"][0]
                if isinstance(bid_m, dict):
                    bid_m = bid_m.get("id")
                if bid_m is not None:
                    fc.run("timeline.place", item=bid_m, track="A2", time=0, sourceIn=0, duration={"frame": cur_f})
            fc.run("file.save", path=str(fcproj_path.resolve()))
        return str(fcproj_path.resolve()) if fcproj_path.is_file() else None
    except Exception as exc:
        print(f"[engine_s] .fcproj export skipped ({ratio}): {exc}", flush=True)
        return None


def render_engine_s(
    case_dir: str | Path,
    *,
    spec_file: str | Path = "engine_s_spec.json",
    ratios: Tuple[str, ...] | List[str] = ("16x9", "9x16"),
    segments: Optional[List[str]] = None,
    max_seconds: float = 0.0,
    out_dir: Optional[str | Path] = None,
    name: str = "engine_s",
    concurrency: int = 4,
    offline_assets: bool = False,
    run_qa: bool = True,
    clean_work: bool = True,
    reuse_stages: bool = False,
    brand: Optional[Dict[str, Any]] = None,
    require_brand_confirm: bool = True,
) -> Dict[str, Any]:
    from studio.brand import resolve_brand

    case = Path(case_dir).resolve()
    sp_path = Path(spec_file) if Path(spec_file).is_absolute() else (case / spec_file)
    spec = json.loads(sp_path.read_text("utf-8"))

    # Resolve creator's own brand profile (channel_name / slogan / identity_line / theme or custom accent_hex).
    # Never silently force one fixed color or someone else's spoken intro.
    spec_brand: Dict[str, Any] = {}
    if isinstance(spec.get("brand"), dict):
        spec_brand.update(spec["brand"])
    if spec.get("theme") and "theme" not in spec_brand and "accent_hex" not in spec_brand:
        # Legacy spec-level `theme` counts as theme override only when paired with brand or saved profile
        spec_brand["theme"] = spec["theme"]
    merged_override = {**spec_brand, **(brand or {})} if (spec_brand or brand) else None
    eff_brand = resolve_brand(merged_override, require_confirmed=require_brand_confirm)
    eff_theme = eff_brand.get("theme") or "obsidian_gold"
    identity_phrase = eff_brand.get("identity_line") if eff_brand.get("use_identity_line") else ""

    # Apply creator's own slogan / CTA defaults to closing S06_brand when not explicitly overridden in spec
    for seg_spec in (spec.get("segments") or {}).values():
        for st in seg_spec.get("stages") or []:
            if st.get("component") == "S06_brand":
                pr = st.setdefault("props", {})
                if not pr.get("slogan") and eff_brand.get("slogan"):
                    pr["slogan"] = eff_brand["slogan"]
                if not pr.get("name") and eff_brand.get("channel_name") and not pr.get("slogan"):
                    pr["name"] = eff_brand["channel_name"]
                if not pr.get("cta") and eff_brand.get("cta_buttons"):
                    pr["cta"] = [{"text": b} for b in eff_brand["cta_buttons"]]

    out = Path(out_dir).resolve() if out_dir else (case / "out_engine_s")
    work = out / "_work"
    proj_media = out / "project_media"
    (work / "bg").mkdir(parents=True, exist_ok=True)
    (work / "stages").mkdir(parents=True, exist_ok=True)
    (out / "qa").mkdir(parents=True, exist_ok=True)
    proj_media.mkdir(parents=True, exist_ok=True)

    clips = json.loads((case / "clips.json").read_text("utf-8")) if (case / "clips.json").exists() else {"clips": []}
    segs = [s for s in (segments if segments else list(spec["segments"].keys())) if s]

    base = spec.get("base", BASE_DEFAULT)
    if base not in ("footage", "workbench"):
        raise ValueError(f"spec base '{base}' must be 'footage' or 'workbench'")
    resolve_recalls(spec)
    normalize_bg(spec, clips)
    assets = assets_s.resolve(spec, clips, case, offline=offline_assets, fetch_all=(base == "footage"))
    clips_index = {c["id"]: c for c in clips.get("clips", [])}
    if assets["credits"]:
        print(f"[engine_s] assets: {assets['origins']} ({assets['fetched']} fetched)", flush=True)

    plan, nars, offset = [], {}, 0.0
    for seg in segs:
        nar = Narration(case, seg, spec["segments"][seg])
        nars[seg] = nar
        for st in plan_segment(spec, spec["segments"][seg], nar, case):
            st["g0"] = offset + st["t0"]
            plan.append(st)
        offset += round(nar.duration * FPS) / FPS

    if max_seconds > 0:
        plan = [s for s in plan if s["g0"] < max_seconds]
        last = plan[-1]
        keep = round((max_seconds - last["g0"]) * FPS)
        last["frames"] = min(last["frames"], max(FPS, keep))
        last["t1"] = last["t0"] + last["frames"] / FPS

    bgm = spec.get("bgm") or None
    if isinstance(bgm, str):
        bgm = {"path": bgm}
    if bgm and float(bgm.get("outro_s", 0)) > 0 and not max_seconds:
        n = round(float(bgm["outro_s"]) * FPS)
        plan[-1]["frames"] += n
        plan[-1]["t1"] += n / FPS

    last_halo = -1e9
    for st in plan:
        if st["halo"] is None:
            if st["component"] == "S06_brand":
                st["halo"] = True
            elif st["component"] in HALO_DEFAULT:
                st["halo"] = st["g0"] - last_halo >= HALO_GAP_S
            else:
                st["halo"] = False
        if st["halo"]:
            last_halo = st["g0"]

    cur_sub, cur_seg = None, None
    for st in plan:
        if st["seg"] != cur_seg or st["component"] == "C01_chapter":
            cur_sub, cur_seg = None, st["seg"]
        if st.get("point"):
            cur_sub = (str(st["point"].get("no") or ""), st["point"]["text"])
        if st["crumb"] and cur_sub:
            st["crumb"] = {**st["crumb"], "sub_no": cur_sub[0], "sub": cur_sub[1]}

    bginfo = assign_backdrops(plan, clips, assets["clips"], case, base)
    if base == "footage":
        print(f"[engine_s] backdrops: {bginfo['used_auto']}/{bginfo['pool']} pool clips used (starved={bginfo['starved']}, gaps={bginfo['gaps']})", flush=True)

    k_bg = 0
    for st in plan:
        for s_ in st["bg"]["shots"]:
            if s_.get("push") is None:
                s_["push"] = CUT_PUSH_PCT * CUT_PUSH_ORDER[k_bg % len(CUT_PUSH_ORDER)]
            k_bg += 1
        for cw in st["cutaways"]:
            cw["shade"] = st["bg"]["mode"] == "dark" or bool(cw.get("phrase") or cw.get("number"))
    k_cut = 0
    for st in plan:
        for cw in st["cutaways"]:
            for sh_ in cw["shots"]:
                if sh_.get("push") is None:
                    sh_["push"] = CUT_PUSH_PCT * CUT_PUSH_ORDER[k_cut % len(CUT_PUSH_ORDER)]
                k_cut += 1

    for st in plan:
        for cw in st["cutaways"]:
            for sh_ in cw["shots"]:
                cl = clips_index.get(sh_.get("clip") or "")
                if cl:
                    D = probe_duration(case / cl["path"])
                    L = sh_["t1"] - sh_["t0"] + 0.1
                    sh_["src_s"] = round(D, 3)
                    sh_["looped"] = D * 1.8 < L
                    sh_["src_wh"] = list(probe_size(case / cl["path"]))

    speech, off = {}, 0.0
    for seg in segs:
        nar = nars[seg]
        idx = [k for k, ch in enumerate(nar.chars) if ch not in PUNCT]
        gaps = [float(nar.st[b]) - float(nar.en[a]) for a, b in zip(idx, idx[1:])]
        pauses = [round(g, 3) for g in gaps if g >= PAUSE_MIN_S]
        span = (float(nar.en[idx[-1]]) - float(nar.st[idx[0]])) if idx else 0.0
        speech[seg] = {
            "offset_s": round(off, 3),
            "first_s": round(off + float(nar.st[idx[0]]), 3) if idx else None,
            "last_s": round(off + float(nar.en[idx[-1]]), 3) if idx else None,
            "chars": len(re.findall(r"[\u4e00-\u9fff]|[A-Za-z]+|\d+", nar.text)),
            "span_s": round(span, 3),
            "pauses_s": pauses,
            "identity_s": [round(off + nar.t_at(m.start()), 3) for m in re.finditer(re.escape(identity_phrase), nar.text)] if identity_phrase else [],
            "promise_s": [round(off + nar.t_at(m.start()), 3) for m in PROMISE_RE.finditer(nar.text)],
            "shuobaile_s": [round(off + nar.t_at(m.start()), 3) for m in re.finditer("说白了", nar.text)],
            "ending_tic_s": [(round(off + nar.t_at(m.start()), 3), m.group(0)) for m in re.finditer("点个赞|收个藏", nar.text)],
        }
        off += round(nar.duration * FPS) / FPS

    credits = list(assets["credits"])
    seen_f = {c["file"] for c in credits}
    for st in plan:
        for a_ in st["assets"]:
            if a_.get("key") == "backdrop" and a_.get("origin") in ("ai", "stock", "shot", "news") and a_["file"] not in seen_f:
                seen_f.add(a_["file"])
                credits.append({k: a_[k] for k in assets_s.CREDIT_KEYS if k in a_})
    compiled: Dict[str, Any] = {
        "case": case.name, "theme": eff_theme, "brand": eff_brand, "base": base, "backdrops": bginfo,
        "ratios": {}, "stages": [], "speech": speech, "credits": credits,
    }
    for st in plan:
        compiled["stages"].append({k: st[k] for k in (
            "seg", "index", "component", "g0", "t0", "t1", "frames", "crumb", "badge", "source",
            "show_brand", "cutaways", "props", "halo", "recall", "assets", "bg", "point", "say", "sid",
        )})
    if credits:
        (out / "credits.txt").write_text(assets_s.credits_text(credits), "utf-8")

    total = sum(s["frames"] for s in plan) / FPS
    last_word = max([v["last_s"] for v in speech.values() if v["last_s"] is not None] or [0.0])
    first_word = min([v["first_s"] for v in speech.values() if v["first_s"] is not None] or [0.0])
    audio, compiled["audio"] = build_audio(case, [nars[s].wav for s in segs], total, first_word, min(last_word, total), bgm, work, stem_dir=proj_media)

    bundle = brain_client.fetch_render_bundle("engine_s")
    outputs: Dict[str, Any] = {}
    fcprojs: Dict[str, str] = {}
    grids: Dict[str, str] = {}
    node_bin = ffmpeg_compat.resolve("node") or "node"

    with EphemeralRenderServer({"engine_s": bundle}) as srv:
        shell_url = srv.shell_url("engine_s")
        for ratio in ratios:
            W, H = SIZES[ratio]
            jobs, stage_files, prev_bg = [], [], None
            cues_by_seg = {seg: build_cues(nars[seg], SUB_MAX_CHARS[ratio], spec["segments"][seg].get("subtitle_hi", [])) for seg in segs}
            compiled["ratios"][ratio] = {"cues": cues_by_seg}
            for k, st in enumerate(plan):
                dur = st["frames"] / FPS
                tag = f"{st['seg']}_{st['index']:02d}_{ratio}"
                prv, nxt = (plan[k - 1] if k else None), (plan[k + 1] if k + 1 < len(plan) else None)
                enter = ["top"] if prv is None else top_changes(prv, st)
                leave = top_changes(st, nxt) if nxt is not None else []
                out_mp4 = proj_media / f"{tag}.mp4"
                stage_files.append((st, out_mp4))
                if reuse_stages and out_mp4.is_file() and (out / "qa" / f"{tag}.json").is_file():
                    try:
                        if count_frames(out_mp4) == int(st["frames"]):
                            prev_bg = work / "bg" / f"{tag}.mp4"
                            continue
                    except Exception:
                        pass
                carry = prev_bg if prv is not None and prv["bg"]["mode"] == "footage" else None
                carry_dim = bool(carry and prv["bg"].get("panel") and ratio == "16x9")
                bg_mp4 = prep_bg(case, clips_index, st, dur, ratio, work / "bg" / f"{tag}.mp4", carry, carry_dim)
                prev_bg = bg_mp4
                subs = []
                for c in cues_by_seg[st["seg"]]:
                    a0, a1 = max(c["t0"], st["t0"]), min(c["t1"], st["t0"] + dur)
                    if a1 - a0 > 0.05:
                        subs.append({"t0": round(a0 - st["t0"], 3), "t1": round(a1 - st["t0"], 3), "text": c["text"], "hi": c["hi"]})
                props_http = srv.rewrite_spec_media(copy.deepcopy(st["props"]))
                jobs.append({
                    "id": tag, "mode": "clip", "stageShell": shell_url,
                    "fps": FPS, "frames": int(st["frames"]), "durationS": dur, "width": W, "height": H,
                    "omitBackground": True, "bgVideo": str(bg_mp4), "outVideo": str(out_mp4),
                    "qaPath": str(out / "qa" / f"{tag}.json"), "qaEvery": 3,
                    "templateSpec": {
                        "ratio": ratio, "theme": compiled["theme"], "brand": eff_brand, "component": st["component"], "props": props_http,
                        "duration_s": dur, "subtitles": subs, "source": st["source"], "cutaways": st["cutaways"],
                        "halo": st["halo"], "base": base_of(st, prv, nxt), "point": st["point"],
                        "chrome": {"crumb": st["crumb"], "badge": st["badge"], "enter": enter, "leave": leave},
                    },
                })
            if jobs:
                jobs_path = work / f"jobs_{ratio}.json"
                jobs_path.write_text(json.dumps(jobs, ensure_ascii=False, indent=1), "utf-8")
                print(f"[engine_s] {ratio}: rendering {len(jobs)} stages …", flush=True)
                r = ffmpeg_compat.run([node_bin, str(CHROME_HTML_RENDERER), "--jobs", str(jobs_path), "--concurrency", str(concurrency)])
                if r.returncode != 0:
                    raise RuntimeError(f"engine_s chrome render failed ({ratio})")
            else:
                print(f"[engine_s] {ratio}: reused all {len(stage_files)} rendered stages", flush=True)
            for st, p in stage_files:
                got_f = count_frames(p)
                if got_f != int(st["frames"]):
                    raise RuntimeError(f"{p.name}: got {got_f} frames, planned {st['frames']} (sync drift guard)")
            concat_txt = work / f"concat_{ratio}.txt"
            concat_txt.write_text("".join(f"file '{p.as_posix()}'\n" for _, p in stage_files), "utf-8")
            vid_only = work / f"video_{ratio}.mp4"
            _sh(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(concat_txt), "-c", "copy", str(vid_only)])
            final_mp4 = out / f"{name}_{ratio}.mp4"
            _sh(["ffmpeg", "-y", "-loglevel", "error", "-i", str(vid_only), "-i", str(audio),
                 "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-c:a", "copy", "-shortest", "-movflags", "+faststart", str(final_mp4)])
            outputs[ratio] = str(final_mp4)
            # Build high-res multi-stage review grid spanning the full film
            all_ts = [round(min(total - 0.25, st["g0"] + (st["frames"] / FPS) * 0.62), 2) for st in plan]
            if len(all_ts) > 9:
                pick_idx = [int(round(i * (len(all_ts) - 1) / 8)) for i in range(9)]
                sample_ts = [all_ts[i] for i in pick_idx]
            else:
                sample_ts = all_ts
            grid_png = out / f"{name}_{ratio}_review_grid.png"
            build_contact_sheet(final_mp4, grid_png, sample_ts, thumb_w=960 if ratio == "16x9" else 540)
            grid_jpg = compact_contact_sheet_jpg(grid_png)
            grids[ratio] = str(grid_jpg)
            # Export editable multi-track .fcproj
            fcp = _export_fcproj(
                out / f"{name}_{ratio}.fcproj",
                spec.get("title") or f"{case.name}_{ratio}",
                ratio,
                stage_files,
                proj_media / "voice_master_stem.m4a",
                proj_media / "bgm_stem.m4a" if bgm else None,
                work,
            )
            if fcp:
                fcprojs[ratio] = fcp

    (out / "compiled.json").write_text(json.dumps(compiled, ensure_ascii=False, indent=1), "utf-8")
    qa_report = None
    if run_qa:
        try:
            qa_payload = _collect_qa_s_payload(out, name=name)
            qa_report = brain_client.qa_review_engine_s(qa_payload)
            (out / "qa_report.json").write_text(json.dumps(qa_report, ensure_ascii=False, indent=1), "utf-8")
        except Exception as exc:
            print(f"[engine_s] qa_s skipped: {exc}", flush=True)
    if clean_work:
        shutil.rmtree(work, ignore_errors=True)
    return {
        "ok": True if qa_report is None else bool(qa_report.get("ok")),
        "outputs": outputs,
        "fcprojs": fcprojs,
        "review_grids": grids,
        "compiled": str(out / "compiled.json"),
        "qa": qa_report,
        "duration_s": round(total, 3),
        "stages": len(plan),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--case", required=True)
    ap.add_argument("--spec", default="engine_s_spec.json")
    ap.add_argument("--ratios", default="16x9,9x16")
    ap.add_argument("--segments", default="")
    ap.add_argument("--max-seconds", type=float, default=0.0)
    ap.add_argument("--out-dir", default="")
    ap.add_argument("--name", default="engine_s")
    ap.add_argument("--concurrency", type=int, default=4)
    ap.add_argument("--offline-assets", action="store_true")
    ap.add_argument("--skip-qa", action="store_true")
    ap.add_argument("--reuse-stages", action="store_true")
    ap.add_argument("--theme", default="", help="UI palette preset (obsidian_gold/cobalt_tech/crimson_press/emerald_quant/violet_studio/signal_orange)")
    ap.add_argument("--accent-hex", default="", help="Custom brand primary HEX color (e.g. #0EA5E9)")
    ap.add_argument("--slogan", default="", help="Creator closing slogan")
    ap.add_argument("--channel-name", default="", help="Creator channel / IP name")
    ap.add_argument("--identity-line", default="", help="Optional spoken intro line at 30-65s")
    ap.add_argument("--no-identity-line", action="store_true", help="Pure content mode: no spoken identity intro")
    a = ap.parse_args()
    brand_ov: Dict[str, Any] = {}
    if a.theme:
        brand_ov["theme"] = a.theme
    if a.accent_hex:
        brand_ov["accent_hex"] = a.accent_hex
    if a.slogan:
        brand_ov["slogan"] = a.slogan
    if a.channel_name:
        brand_ov["channel_name"] = a.channel_name
    if a.identity_line:
        brand_ov["identity_line"] = a.identity_line
        brand_ov["use_identity_line"] = True
    elif a.no_identity_line:
        brand_ov["use_identity_line"] = False
    res = render_engine_s(
        a.case,
        spec_file=a.spec,
        ratios=[r.strip() for r in a.ratios.split(",") if r.strip()],
        segments=[s.strip() for s in a.segments.split(",") if s.strip()] or None,
        max_seconds=a.max_seconds,
        out_dir=a.out_dir or None,
        name=a.name,
        concurrency=a.concurrency,
        offline_assets=a.offline_assets,
        run_qa=not a.skip_qa,
        reuse_stages=a.reuse_stages,
        brand=brand_ov or None,
    )
    print(json.dumps({k: v for k, v in res.items() if k != "qa"}, ensure_ascii=False, indent=2))
    if res.get("qa"):
        qa = res["qa"]
        print(f"QA ok={qa['ok']} fails={len(qa['fail'])} warns={len(qa['warn'])}")
        for x in qa["fail"]:
            print("  FAIL:", x)
        for x in qa["warn"]:
            print("  WARN:", x)
        return 0 if qa["ok"] else 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
