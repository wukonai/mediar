"""Forensic Video Dissection Engine (`studio/research/dissect.py`).

Extracts true frame-level, word-level, audio-level, and color-level empirical measurements
from ANY real video (Douyin 9:16 or Bilibili 16:9) without guessing:
  1. Shot cut cadence (ASL median/mean/p10/p90, cuts/min, 0-3s & 0-15s cuts)
  2. Frame-by-frame pixel dynamism (content static %, local motion %, full motion %, pause p90, max freeze)
  3. Color & composition telemetry (luminance, contrast, saturation, warm/cool bias, 2.35:1 letterbox detection)
  4. Word-level Chinese ASR via local `faster_whisper` (gross/net CPM, pause ms distribution,
     0-3s & 3-15s verbatim hooks, first number/question/you timestamps, clause lengths, ending CTA)
  5. Audio & sound design (LUFS, True Peak, LRA, real BGM-under-voice dB delta, audio drops, transient density)
  6. High-res visual inspection sheets (`sheet_0_15s.jpg` + `sheet_highlights.jpg`) for direct visual audit
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import sys
from datetime import datetime, timezone

# 这个文件由 mediar_mcp.py 当独立脚本起（python dissect.py …），sys.path 里只有 studio/research：补上仓库根目录
_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from studio import ffmpeg_compat  # noqa: E402
from studio.research.rehook import rehook_times  # noqa: E402
import tempfile
import time
import wave
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
from PIL import Image, ImageDraw, ImageFont

_WHISPER_CACHE: Dict[str, Any] = {}
ANALYZER_VERSION = "2026.12.12.1"


def _sha256_file(path: Path, chunk_size: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            chunk = f.read(chunk_size)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def default_whisper_model() -> Path:
    """faster-whisper 模型目录：MEDIAR_WHISPER_MODEL → 拆参考视频扩展装的 MEDIAR_HOME/extensions/research/models/whisper-small
    （mediar ext install research）→ MEDIAR_HOME/models/whisper-small（MEDIAR_HOME 默认 ~/.mediar）。"""
    env = os.environ.get("MEDIAR_WHISPER_MODEL", "").strip()
    if env:
        return Path(env).expanduser()
    home = os.environ.get("MEDIAR_HOME", "").strip()
    base = Path(home).expanduser() if home else Path.home() / ".mediar"
    ext = base / "extensions" / "research" / "models" / "whisper-small"
    return ext if (ext / "model.bin").is_file() else base / "models" / "whisper-small"


def _get_whisper(model_dir: Optional[Path] = None):
    mdir = Path(model_dir) if model_dir else default_whisper_model()
    if not mdir.is_dir():
        raise RuntimeError(f"找不到语音识别模型目录 {mdir}：mediar ext install research 装上，或者把 faster-whisper 的 whisper-small 模型放到这里，"
                           "或设 MEDIAR_WHISPER_MODEL 指过去，或调用时传 model_dir")
    mpath = str(mdir.resolve())
    if mpath not in _WHISPER_CACHE:
        from faster_whisper import WhisperModel  # type: ignore

        _WHISPER_CACHE[mpath] = WhisperModel(mpath, device="cpu", compute_type="int8", cpu_threads=4)
    return _WHISPER_CACHE[mpath]


def probe_video(video_path: Path) -> Dict[str, Any]:
    r = ffmpeg_compat.run(
        ["ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", str(video_path)],
        capture_output=True,
        text=True,
        check=True,
    )
    info = json.loads(r.stdout)
    vs = next((s for s in info.get("streams", []) if s.get("codec_type") == "video"), None)
    as_ = next((s for s in info.get("streams", []) if s.get("codec_type") == "audio"), None)
    if not vs:
        raise RuntimeError(f"No video stream in {video_path}")
    w = int(vs.get("width", 0))
    h = int(vs.get("height", 0))
    fr = str(vs.get("r_frame_rate", "30/1"))
    try:
        num, den = fr.split("/")
        fps = round(float(num) / max(1.0, float(den)), 2)
    except Exception:
        fps = 30.0
    dur = float(info.get("format", {}).get("duration") or vs.get("duration") or 0.0)
    orientation = "vertical_9x16" if h > w * 1.1 else ("horizontal_16x9" if w > h * 1.1 else "square")
    return {
        "width": w,
        "height": h,
        "aspect_ratio": round(w / max(1, h), 3),
        "orientation": orientation,
        "fps": fps,
        "duration_s": round(dur, 2),
        "has_audio": as_ is not None,
        "bitrate_kbps": round(float(info.get("format", {}).get("bit_rate") or 0) / 1000.0, 1),
        "size_mb": round(video_path.stat().st_size / (1024 * 1024), 2),
    }


def analyze_cuts(video_path: Path, analyze_s: float, threshold: float = 12.0) -> Dict[str, Any]:
    """Detect real shot transitions using ffmpeg scdet and compute ASL statistics."""
    cmd = [
        "ffmpeg", "-hide_banner", "-nostats",
        "-t", f"{analyze_s:.2f}",
        "-i", str(video_path),
        "-vf", f"scale=320:-2,scdet=threshold={threshold}:sc_pass=0",
        "-an", "-f", "null", "-",
    ]
    r = ffmpeg_compat.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    txt = r.stderr or ""
    raw_ts = [float(x) for x in re.findall(r"lavfi\.scd\.time:\s*(\d+(?:\.\d+)?)", txt)]
    # Deduplicate cuts closer than 0.35s (flash transitions / fades)
    cuts: List[float] = []
    for t in sorted(raw_ts):
        if t < 0.25 or t > analyze_s - 0.15:
            continue
        if not cuts or (t - cuts[-1]) >= 0.35:
            cuts.append(round(t, 3))

    boundaries = [0.0] + cuts + [analyze_s]
    shots = [round(boundaries[i + 1] - boundaries[i], 3) for i in range(len(boundaries) - 1) if boundaries[i + 1] - boundaries[i] > 0.05]
    arr = np.array(shots, dtype=float) if shots else np.array([analyze_s], dtype=float)

    # Pacing curve: hook (0-15s) vs body (15s+)
    hook_end = min(15.0, analyze_s)
    hook_cuts = [t for t in cuts if t <= hook_end]
    hook_bounds = [0.0] + hook_cuts + [hook_end]
    hook_shots = [hook_bounds[i + 1] - hook_bounds[i] for i in range(len(hook_bounds) - 1) if hook_bounds[i + 1] - hook_bounds[i] > 0.05]
    hook_asl = round(float(np.median(hook_shots)), 2) if hook_shots else round(hook_end, 2)
    hook_cpm = round(len(hook_cuts) / max(0.05, hook_end / 60.0), 2)

    body_asl = None
    body_cpm = None
    hook_to_body_ratio = None
    if analyze_s > 22.0:
        body_cuts = [t for t in cuts if t > 15.0]
        body_bounds = [15.0] + body_cuts + [analyze_s]
        body_shots = [body_bounds[i + 1] - body_bounds[i] for i in range(len(body_bounds) - 1) if body_bounds[i + 1] - body_bounds[i] > 0.05]
        body_asl = round(float(np.median(body_shots)), 2) if body_shots else round(analyze_s - 15.0, 2)
        body_cpm = round(len(body_cuts) / max(0.05, (analyze_s - 15.0) / 60.0), 2)
        hook_to_body_ratio = round(hook_asl / max(0.1, body_asl), 2)

    return {
        "analyzed_s": round(analyze_s, 2),
        "cut_count": len(cuts),
        "cuts_per_min": round(len(cuts) / max(0.05, analyze_s / 60.0), 2),
        "first_cut_s": cuts[0] if cuts else None,
        "first_3s_cuts": sum(1 for t in cuts if t <= 3.0),
        "first_15s_cuts": sum(1 for t in cuts if t <= 15.0),
        "asl_median_s": round(float(np.median(arr)), 2),
        "asl_mean_s": round(float(np.mean(arr)), 2),
        "asl_p10_s": round(float(np.percentile(arr, 10)), 2),
        "asl_p25_s": round(float(np.percentile(arr, 25)), 2),
        "asl_p75_s": round(float(np.percentile(arr, 75)), 2),
        "asl_p90_s": round(float(np.percentile(arr, 90)), 2),
        "pacing_curve": {
            "hook_0_15s_asl_s": hook_asl,
            "hook_0_15s_cuts_per_min": hook_cpm,
            "body_asl_s": body_asl,
            "body_cuts_per_min": body_cpm,
            "hook_to_body_asl_ratio": hook_to_body_ratio,
        },
        "cut_timestamps": cuts[:120],
    }


def analyze_visuals(video_path: Path, meta: Dict[str, Any], analyze_s: float, sample_fps: int = 5) -> Tuple[Dict[str, Any], List[float]]:
    """Decode frames at 5 fps via ffmpeg raw RGB24 pipe into numpy for exact motion + color forensics."""
    orig_w, orig_h = meta["width"], meta["height"]
    tw = 240 if orig_w >= orig_h else 180
    th = int(round(orig_h * tw / max(1, orig_w) / 2.0)) * 2
    th = max(64, th)

    cmd = [
        "ffmpeg", "-hide_banner", "-loglevel", "error",
        "-t", f"{analyze_s:.2f}",
        "-i", str(video_path),
        "-vf", f"fps={sample_fps},scale={tw}:{th}:flags=fast_bilinear",
        "-pix_fmt", "rgb24",
        "-f", "rawvideo", "-",
    ]
    r = ffmpeg_compat.run(cmd, capture_output=True, check=True)
    frame_bytes = tw * th * 3
    n_frames = len(r.stdout) // frame_bytes
    if n_frames < 3:
        return {"error": "too_few_frames"}, [0.5]

    rgb = np.frombuffer(r.stdout[: n_frames * frame_bytes], dtype=np.uint8).reshape((n_frames, th, tw, 3))
    gray = (0.299 * rgb[:, :, :, 0] + 0.587 * rgb[:, :, :, 1] + 0.114 * rgb[:, :, :, 2]).astype(np.float32)

    # Content region (exclude top 8% & bottom 16% subtitle band)
    y0, y1 = int(th * 0.08), int(th * 0.84)
    x0, x1 = int(tw * 0.04), int(tw * 0.96)
    content = gray[:, y0:y1, x0:x1]
    diffs = np.abs(content[1:] - content[:-1])
    changed_frac = np.mean(diffs > 6.0, axis=(1, 2))  # fraction of content pixels moving per 0.2s step

    static_mask = changed_frac < 0.005
    local_mask = (changed_frac >= 0.005) & (changed_frac < 0.25)
    full_mask = changed_frac >= 0.25

    # Continuous static pause runs
    pauses: List[float] = []
    run = 0
    for is_st in static_mask:
        if is_st:
            run += 1
        elif run > 0:
            pauses.append(run / sample_fps)
            run = 0
    if run > 0:
        pauses.append(run / sample_fps)

    # Color & luminance forensics on 1 fps subset
    sub = rgb[::sample_fps].astype(np.float32)
    r_ch, g_ch, b_ch = sub[:, :, :, 0], sub[:, :, :, 1], sub[:, :, :, 2]
    luma = 0.299 * r_ch + 0.587 * g_ch + 0.114 * b_ch
    frame_luma = np.mean(luma, axis=(1, 2))
    frame_contrast = np.std(luma, axis=(1, 2))
    cmax = np.maximum(np.maximum(r_ch, g_ch), b_ch)
    cmin = np.minimum(np.minimum(r_ch, g_ch), b_ch)
    sat = np.where(cmax > 1.0, (cmax - cmin) / np.maximum(cmax, 1.0), 0.0)
    frame_sat = np.mean(sat, axis=(1, 2))
    warmth = np.mean(r_ch - b_ch, axis=(1, 2))

    # 2.35:1 letterbox detection (top 10% and bottom 10% nearly black while center lit)
    bar_h = max(4, int(th * 0.10))
    top_bar = float(np.median(luma[:, :bar_h, :]))
    bot_bar = float(np.median(luma[:, -bar_h:, :]))
    center_luma = float(np.median(luma[:, bar_h:-bar_h, :]))
    letterbox = bool(top_bar < 14.0 and bot_bar < 14.0 and center_luma > 32.0 and orig_w > orig_h)

    # Pick 9 high-information timestamps across 15%..92% of analyzed window for highlight sheet
    highlight_ts: List[float] = []
    win_start = max(16.0, analyze_s * 0.12) if analyze_s > 25.0 else analyze_s * 0.15
    win_end = max(win_start + 1.0, analyze_s * 0.94)
    edges = np.linspace(win_start, win_end, 10)
    for i in range(9):
        i0 = min(len(changed_frac) - 1, max(0, int(edges[i] * sample_fps)))
        i1 = min(len(changed_frac), max(i0 + 1, int(edges[i + 1] * sample_fps)))
        seg = changed_frac[i0:i1]
        # Pick 0.6s after local peak change so transition finishes and card/scene is settled!
        peak_idx = i0 + int(np.argmax(seg))
        t_pick = min(analyze_s - 0.3, (peak_idx / sample_fps) + 0.6)
        highlight_ts.append(round(max(0.3, t_pick), 2))

    # Text-band spatial activity estimation across 10 vertical 10%-height strips (1 fps luma edges + temporal flicker)
    band_energies: List[float] = []
    if len(luma) >= 2:
        gx = np.abs(luma[:, :, 1:] - luma[:, :, :-1])
        gy = np.abs(luma[:, 1:, :] - luma[:, :-1, :])
        # Pad back to (T, th, tw)
        edge_mag = np.zeros_like(luma)
        edge_mag[:, :, 1:] += gx
        edge_mag[:, 1:, :] += gy
        # Emphasize sharp high-contrast edges typical of subtitles / HUD banners
        sharp_mask = (edge_mag > 32.0).astype(np.float32)
        for bi in range(10):
            by0 = int(th * (bi / 10.0))
            by1 = max(by0 + 1, int(th * ((bi + 1) / 10.0)))
            band_energies.append(round(100.0 * float(np.mean(sharp_mask[:, by0:by1, :])), 2))
    else:
        band_energies = [0.0] * 10
    # Ignore top/bottom extreme 10% when finding primary subtitle band if letterbox is present
    search_bands = band_energies[1:9] if letterbox else band_energies[5:]
    if letterbox:
        peak_idx = 1 + int(np.argmax(search_bands))
    else:
        peak_idx = 5 + int(np.argmax(search_bands))
    text_band_y_pct = {
        "strip_edge_pct_0_100": band_energies,
        "top_band_energy": round(float(np.mean(band_energies[0:2])), 2),
        "mid_lower_band_energy": round(float(np.mean(band_energies[5:8])), 2),
        "bottom_band_energy": round(float(np.mean(band_energies[8:10])), 2),
        "peak_band_y_pct": peak_idx * 10 + 5,
    }

    stats = {
        "sample_fps": sample_fps,
        "frames_analyzed": int(n_frames),
        "content_static_pct": round(100.0 * float(np.mean(static_mask)), 1),
        "local_motion_pct": round(100.0 * float(np.mean(local_mask)), 1),
        "full_motion_pct": round(100.0 * float(np.mean(full_mask)), 1),
        "pause_median_s": round(float(np.median(pauses)), 2) if pauses else 0.0,
        "pause_p90_s": round(float(np.percentile(pauses, 90)), 2) if pauses else 0.0,
        "max_freeze_s": round(max(pauses), 2) if pauses else 0.0,
        "text_band_y_pct": text_band_y_pct,
        "color": {
            "luma_median": round(float(np.median(frame_luma)), 1),
            "contrast_std": round(float(np.median(frame_contrast)), 1),
            "saturation_median": round(float(np.median(frame_sat)), 3),
            "warmth_rb_diff": round(float(np.median(warmth)), 1),
            "dark_frame_pct": round(100.0 * float(np.mean(frame_luma < 65.0)), 1),
            "bright_frame_pct": round(100.0 * float(np.mean(frame_luma > 165.0)), 1),
            "letterbox_235": letterbox,
        },
    }
    return stats, highlight_ts


def _extract_wav_16k(video_path: Path, out_wav: Path, start_s: float = 0.0, dur_s: Optional[float] = None) -> Path:
    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error"]
    if start_s > 0.0:
        cmd += ["-ss", f"{start_s:.2f}"]
    cmd += ["-i", str(video_path)]
    if dur_s is not None:
        cmd += ["-t", f"{dur_s:.2f}"]
    cmd += ["-vn", "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le", str(out_wav)]
    ffmpeg_compat.run(cmd, check=True)
    return out_wav


def _read_wav_f32(wav_path: Path) -> np.ndarray:
    with wave.open(str(wav_path), "rb") as wf:
        return np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0


def analyze_transcript(
    video_path: Path,
    meta: Dict[str, Any],
    analyze_s: float,
    work_dir: Path,
    model_dir: Optional[Path] = None,
) -> Tuple[Dict[str, Any], List[Dict[str, Any]], Path]:
    """Run local faster_whisper with word-level timestamps and perform deep copywriting/pacing forensics."""
    wav_main = _extract_wav_16k(video_path, work_dir / "audio_main_16k.wav", 0.0, analyze_s)
    audio_main = _read_wav_f32(wav_main)
    model = _get_whisper(model_dir)

    segments_gen, info = model.transcribe(
        audio_main,
        language="zh",
        word_timestamps=True,
        vad_filter=True,
        beam_size=3,
        initial_prompt="以下是中文简体自媒体视频口播字幕，请准确输出标点与数字。",
    )
    _hall_phrases = ("请准确输出标点与数字", "以下是中文简体自媒体", "以下是中文简体视频结尾")
    words: List[Dict[str, Any]] = []
    segs: List[Dict[str, Any]] = []
    for seg in segments_gen:
        stxt = (seg.text or "").strip()
        if not stxt or any(hp in stxt for hp in _hall_phrases):
            continue
        segs.append({"start": round(seg.start, 3), "end": round(seg.end, 3), "text": stxt})
        if seg.words:
            for w in seg.words:
                wt = (w.word or "").strip()
                if wt:
                    row = {"text": wt, "start": round(w.start, 3), "end": round(w.end, 3)}
                    probability = getattr(w, "probability", None)
                    if probability is not None:
                        try:
                            row["probability"] = round(float(probability), 4)
                        except (TypeError, ValueError):
                            pass
                    words.append(row)

    # Optional ending 25s CTA transcription for long videos
    ending_cta_text = ""
    total_dur = float(meta["duration_s"])
    if total_dur > analyze_s + 22.0:
        end_start = max(analyze_s, total_dur - 25.0)
        wav_end = _extract_wav_16k(video_path, work_dir / "audio_end_16k.wav", end_start, 25.0)
        end_segs, _ = model.transcribe(
            _read_wav_f32(wav_end),
            language="zh",
            word_timestamps=False,
            vad_filter=True,
            beam_size=2,
            initial_prompt="以下是中文简体视频结尾口播字幕。",
        )
        ending_cta_text = " ".join((s.text or "").strip() for s in end_segs if (s.text or "").strip())
    else:
        ending_cta_text = "".join(s["text"] for s in segs if s["start"] >= max(0.0, analyze_s - 20.0))

    full_text = "".join(s["text"] for s in segs)
    seg_joined = "\n".join(s["text"] for s in segs if s["text"])
    clean_chars = re.sub(r"[\s，。！？、；：“”‘’（）《》,.!?;:\-\"'\(\)]+", "", full_text)
    total_chars = len(clean_chars)

    # Speaking duration from active segments
    active_speech_s = sum(max(0.0, s["end"] - s["start"]) for s in segs)
    gross_cpm = round(total_chars / max(0.05, analyze_s / 60.0), 1)
    net_cpm = round(total_chars / max(0.05, active_speech_s / 60.0), 1) if active_speech_s > 1.0 else 0.0

    # Pause / breath gaps between consecutive words (>= 40ms)
    gaps_ms: List[float] = []
    for i in range(1, len(words)):
        g = (words[i]["start"] - words[i - 1]["end"]) * 1000.0
        if 40.0 <= g <= 4000.0:
            gaps_ms.append(g)
    seg_gaps_ms = [
        (segs[i]["start"] - segs[i - 1]["end"]) * 1000.0
        for i in range(1, len(segs))
        if 0.0 <= (segs[i]["start"] - segs[i - 1]["end"]) <= 5.0
    ]
    g_arr = np.array(gaps_ms, dtype=float) if gaps_ms else np.array([0.0])
    tight_cut_pct = round(100.0 * float(np.mean(np.array(seg_gaps_ms) < 200.0)), 1) if seg_gaps_ms else 0.0

    # Golden 0-3s & 3-15s verbatim anatomy
    v_0_3 = "".join(w["text"] for w in words if w["start"] < 3.0)
    v_3_15 = "".join(w["text"] for w in words if 3.0 <= w["start"] < 15.0)
    first_word_s = words[0]["start"] if words else None
    has_greeting = bool(re.search(r"大家好|欢迎来到|欢迎收看|哈喽|hello|各位好|同学们好", v_0_3 + v_3_15[:18], re.I))

    def _first_match_s(pattern: str) -> Optional[float]:
        for w in words:
            if re.search(pattern, w["text"]):
                return w["start"]
        for s in segs:
            if re.search(pattern, s["text"]):
                return s["start"]
        return None

    first_num_s = _first_match_s(r"\d|[一二三四五六七八九十百千万亿两几%]")
    first_q_s = _first_match_s(r"[？?]|为什么|怎么|到底|凭什么|难道|吗")
    first_you_s = _first_match_s(r"你|咱们|大家")

    # Clause length distribution (split on punctuation AND ASR segment boundaries)
    clauses = [c.strip() for c in re.split(r"[，。！？；,!?;\n]+", seg_joined) if c.strip()]
    cl_lens = [len(re.sub(r"\s+", "", c)) for c in clauses]
    cl_arr = np.array(cl_lens, dtype=float) if cl_lens else np.array([0.0])

    # High-retention Chinese discourse markers
    markers = {
        "contrast_but": len(re.findall(r"但是|但|可是|然而|却|其实", full_text)),
        "question_why": len(re.findall(r"为什么|怎么|到底|凭什么|？|\?", full_text)),
        "concrete_numbers": len(re.findall(r"\d+(?:\.\d+)?(?:万|亿|%|倍|年|天|元|块|秒)?", full_text)),
        "audience_you": len(re.findall(r"你|咱们", full_text)),
        "plain_translate": len(re.findall(r"说白了|简单说|换句话说|相当于|打个比方|比如", full_text)),
        "strong_warning": len(re.findall(r"千万别|一定不要|别再|必须|绝对|真相|坑", full_text)),
    }

    # Macro structure: Re-Hook retention turns & 30s pacing wave (for mid/long-form analysis)
    rehook_ts: List[float] = rehook_times((float(s["start"]), s["text"]) for s in segs)
    if analyze_s >= 55.0 and len(rehook_ts) >= 2:
        rh_gaps = [rehook_ts[i] - rehook_ts[i - 1] for i in range(1, len(rehook_ts))]
        rehook_interval_s = round(float(np.median(rh_gaps)), 1)
    else:
        rehook_interval_s = None

    win_cpms: List[float] = []
    n_wins = max(1, int(analyze_s // 30.0))
    if analyze_s >= 60.0:
        for wi in range(n_wins):
            w0, w1 = wi * 30.0, min(analyze_s, (wi + 1) * 30.0)
            if w1 - w0 < 15.0:
                continue
            wchars = sum(
                len(re.sub(r"[\s，。！？、；：“”‘’（）《》,.!?;:\-\"'\(\)]+", "", w["text"]))
                for w in words
                if w0 <= w["start"] < w1
            )
            win_cpms.append(round(wchars / ((w1 - w0) / 60.0), 1))
    cpm_wave_std = round(float(np.std(win_cpms)), 1) if len(win_cpms) >= 2 else None

    language_probability = getattr(info, "language_probability", None)
    try:
        language_probability = round(float(language_probability), 4) if language_probability is not None else None
    except (TypeError, ValueError):
        language_probability = None
    word_probabilities = [float(w["probability"]) for w in words if w.get("probability") is not None]
    low_confidence_words = sum(1 for p in word_probabilities if p < 0.55)
    asr_warnings: List[str] = []
    if language_probability is not None and language_probability < 0.8:
        asr_warnings.append(f"ASR 语言概率偏低（{language_probability:.2f}）")
    if word_probabilities and low_confidence_words / len(word_probabilities) >= 0.2:
        asr_warnings.append(f"{low_confidence_words}/{len(word_probabilities)} 个词的识别概率低于 0.55")
    if not words:
        asr_warnings.append("没有得到逐词时间，节奏和音频分析无法按词校准")

    summary = {
        "detected_language": getattr(info, "language", "zh"),
        "language_probability": language_probability,
        "asr_model": str(model_dir or default_whisper_model()),
        "word_probability": {
            "available": bool(word_probabilities),
            "median": round(float(np.median(word_probabilities)), 4) if word_probabilities else None,
            "low_confidence_count": low_confidence_words,
            "low_confidence_ratio": round(low_confidence_words / len(word_probabilities), 4) if word_probabilities else None,
        },
        "warnings": asr_warnings,
        "analyzed_s": round(analyze_s, 2),
        "total_chars": total_chars,
        "active_speech_s": round(active_speech_s, 2),
        "speech_occupancy_pct": round(100.0 * active_speech_s / max(0.1, analyze_s), 1),
        "gross_cpm": gross_cpm,
        "net_speaking_cpm": net_cpm,
        "macro_structure": {
            "rehook_count": len(rehook_ts),
            "rehook_interval_s": rehook_interval_s,
            "rehook_timestamps": rehook_ts[:24],
            "window_30s_cpm": win_cpms,
            "cpm_wave_std": cpm_wave_std,
        },
        "pauses": {
            "count": len(gaps_ms),
            "median_ms": round(float(np.median(g_arr)), 1),
            "p75_ms": round(float(np.percentile(g_arr, 75)), 1),
            "p90_ms": round(float(np.percentile(g_arr, 90)), 1),
            "max_ms": round(float(np.max(g_arr)), 1),
            "tight_cut_lt200ms_pct": tight_cut_pct,
        },
        "hook_anatomy": {
            "first_word_s": first_word_s,
            "has_greeting_cliche": has_greeting,
            "first_number_s": first_num_s,
            "first_question_s": first_q_s,
            "first_you_s": first_you_s,
            "verbatim_0_3s": v_0_3[:120],
            "verbatim_3_15s": v_3_15[:260],
            "verbatim_ending_cta": ending_cta_text[:280],
        },
        "clauses": {
            "count": len(clauses),
            "median_chars": round(float(np.median(cl_arr)), 1),
            "short_le10_pct": round(100.0 * float(np.mean(cl_arr <= 10)), 1) if cl_lens else 0.0,
            "long_gt20_pct": round(100.0 * float(np.mean(cl_arr > 20)), 1) if cl_lens else 0.0,
        },
        "discourse_markers": markers,
        "segments_preview": segs[:18],
    }
    return summary, words, wav_main


def analyze_audio(
    video_path: Path,
    wav_16k: Path,
    analyze_s: float,
    words: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """Measure LUFS, True Peak, LRA, real BGM-under-voice dB delta, audio drops, and SFX transient density."""
    r = ffmpeg_compat.run(
        ["ffmpeg", "-hide_banner", "-nostats", "-t", f"{analyze_s:.2f}", "-i", str(video_path), "-af", "ebur128=peak=true", "-f", "null", "-"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    txt = r.stderr or ""
    lufs_m = re.findall(r"\bI:\s*(-?\d+(?:\.\d+)?)\s*LUFS", txt)
    peak_m = re.findall(r"\bPeak:\s*(-?\d+(?:\.\d+)?)\s*dBFS", txt)
    lra_m = re.findall(r"\bLRA:\s*(-?\d+(?:\.\d+)?)\s*LU", txt)

    with wave.open(str(wav_16k), "rb") as wf:
        sr = wf.getframerate()
        pcm = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0

    hop = int(sr * 0.02)  # 20ms frames
    n_hops = len(pcm) // hop
    if n_hops < 10:
        return {"error": "audio_too_short"}

    frames = pcm[: n_hops * hop].reshape((n_hops, hop))
    rms = np.sqrt(np.mean(frames * frames, axis=1) + 1e-12)
    rms_db = 20.0 * np.log10(rms)

    # Mask active speech frames vs exposed BGM/ambience pauses (0.25s..2.0s gaps)
    speech_mask = np.zeros(n_hops, dtype=bool)
    for w in words:
        i0 = max(0, int(w["start"] / 0.02))
        i1 = min(n_hops, int(math.ceil(w["end"] / 0.02)))
        speech_mask[i0:i1] = True

    gap_mask = np.zeros(n_hops, dtype=bool)
    for i in range(1, len(words)):
        g0 = words[i - 1]["end"] + 0.06
        g1 = words[i]["start"] - 0.06
        if 0.20 <= (g1 - g0) <= 2.5:
            gap_mask[max(0, int(g0 / 0.02)) : min(n_hops, int(g1 / 0.02))] = True

    has_speech = bool(np.any(speech_mask))
    speech_vals = rms_db[speech_mask] if has_speech else rms_db
    gap_vals = rms_db[gap_mask] if np.any(gap_mask) else (rms_db[~speech_mask] if has_speech else np.array([]))
    speech_db = float(np.median(speech_vals)) if len(speech_vals) else -20.0
    gap_db = float(np.median(gap_vals)) if len(gap_vals) else -55.0
    bgm_rel_db = round(gap_db - speech_db, 1) if has_speech else None

    # Detect deliberate audio drops (silent dips < -46 dBFS lasting >= 0.18s while average bed > -38 dBFS)
    drop_count = 0
    silent_run = 0
    for val in rms_db:
        if val < -46.0:
            silent_run += 1
        else:
            if silent_run >= 9:  # >= 180ms
                drop_count += 1
            silent_run = 0

    # Detect sharp transient SFX/impact bursts (> +10 dB jump over local 0.5s baseline)
    kernel = np.ones(25, dtype=np.float32) / 25.0
    local_base = np.convolve(rms_db, kernel, mode="same")
    spike = (rms_db - local_base) > 10.0
    transients = 0
    last_sp = -20
    for idx, is_sp in enumerate(spike):
        if is_sp and (idx - last_sp) >= 15:  # at least 0.3s apart
            transients += 1
            last_sp = idx

    trans_per_min = round(transients / max(0.05, analyze_s / 60.0), 1)
    lra_val = float(lra_m[-1]) if lra_m else 6.0
    speech_ratio = float(len(words)) / max(1.0, analyze_s)
    eff_bgm = bgm_rel_db if bgm_rel_db is not None else 0.0
    if gap_db <= -44.0 or (bgm_rel_db is not None and bgm_rel_db <= -21.0):
        bed_profile = "pure_speech"
    elif speech_ratio < 0.8 and lra_val >= 8.5:
        bed_profile = "asmr_ambient"
    elif trans_per_min >= 25.0 or (bgm_rel_db is not None and eff_bgm >= -10.5 and lra_val <= 6.5):
        bed_profile = "beat_driven"
    else:
        bed_profile = "balanced_narration"

    return {
        "lufs": float(lufs_m[-1]) if lufs_m else None,
        "true_peak_db": float(peak_m[-1]) if peak_m else None,
        "lra_lu": float(lra_m[-1]) if lra_m else None,
        "speech_rms_db": round(speech_db, 1),
        "bgm_gap_rms_db": round(gap_db, 1),
        "bgm_under_voice_db": bgm_rel_db,
        "has_noticeable_bgm": bool(gap_db > -44.0),
        "audio_drops_count": drop_count,
        "transient_bursts_per_min": trans_per_min,
        "bed_profile": bed_profile,
    }


def _extract_sheet(
    video_path: Path,
    out_jpg: Path,
    timestamps: List[float],
    cols: int,
    thumb_w: int,
    title_prefix: str = "",
) -> Path:
    out_jpg.parent.mkdir(parents=True, exist_ok=True)
    imgs: List[Image.Image] = []
    with tempfile.TemporaryDirectory(prefix="mediar_sheet_") as td:
        tdir = Path(td)
        for idx, ts in enumerate(timestamps):
            fp = tdir / f"f_{idx:02d}.jpg"
            ffmpeg_compat.run(
                [
                    "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                    "-ss", f"{max(0.0, ts):.2f}",
                    "-i", str(video_path),
                    "-frames:v", "1",
                    "-vf", f"scale={thumb_w}:-2:flags=lanczos",
                    "-q:v", "3",
                    str(fp),
                ],
                check=True,
            )
            im = Image.open(fp).convert("RGB")
            draw = ImageDraw.Draw(im)
            lbl = f"{title_prefix}#{idx + 1} {ts:.1f}s"
            draw.rectangle((0, 0, min(im.width, 210), 28), fill=(10, 12, 16))
            draw.text((8, 6), lbl, fill=(255, 235, 130))
            imgs.append(im)

    if not imgs:
        return out_jpg
    tw, th = imgs[0].size
    rows = math.ceil(len(imgs) / cols)
    canvas = Image.new("RGB", (cols * tw, rows * th), (16, 18, 22))
    for idx, im in enumerate(imgs):
        r_i, c_i = divmod(idx, cols)
        if im.size != (tw, th):
            im = im.resize((tw, th))
        canvas.paste(im, (c_i * tw, r_i * th))
    canvas.save(out_jpg, quality=88)
    return out_jpg


def dissect_video(
    video_path: Path,
    out_dir: Path,
    *,
    creator: str = "",
    vertical: str = "",
    platform: str = "",
    title: str = "",
    url: str = "",
    max_analyze_s: float = 180.0,
    model_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Run full forensic dissection (cuts + motion + color + word-level ASR + audio + visual sheets)."""
    vp = Path(video_path).resolve()
    out_dir = Path(out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    t0 = time.perf_counter()
    started_at = datetime.now(timezone.utc).isoformat()
    meta = probe_video(vp)
    analyze_s = min(float(meta["duration_s"]), float(max_analyze_s))
    if analyze_s < 2.0:
        raise RuntimeError(f"Video too short ({analyze_s}s): {vp}")

    cuts = analyze_cuts(vp, analyze_s)
    visuals, highlight_ts = analyze_visuals(vp, meta, analyze_s)

    with tempfile.TemporaryDirectory(prefix="mediar_asr_") as td:
        tdir = Path(td)
        if meta["has_audio"]:
            transcript_summary, words, wav_16k = analyze_transcript(vp, meta, analyze_s, tdir, model_dir=model_dir)
            audio_stats = analyze_audio(vp, wav_16k, analyze_s, words)
        else:
            transcript_summary, words = {"error": "no_audio"}, []
            audio_stats = {"error": "no_audio"}

    # Visual inspection sheets
    if analyze_s >= 15.5:
        ts_0_15 = [0.3, 1.0, 2.0, 3.0, 4.5, 6.0, 7.5, 9.0, 10.5, 12.0, 13.5, 15.0]
    else:
        ts_0_15 = [round(x, 2) for x in np.linspace(0.2, max(0.5, analyze_s - 0.2), 9)]

    is_v = meta["orientation"] == "vertical_9x16"
    sheet_open = _extract_sheet(
        vp, out_dir / "sheet_0_15s.jpg", ts_0_15, cols=4 if not is_v else 4, thumb_w=420 if not is_v else 270
    )
    sheet_hl = _extract_sheet(
        vp, out_dir / "sheet_highlights.jpg", highlight_ts, cols=3, thumb_w=480 if not is_v else 300
    )

    warnings: List[str] = []
    if analyze_s < float(meta["duration_s"]):
        warnings.append(f"只分析了前 {analyze_s:.1f}s，原视频时长为 {float(meta['duration_s']):.1f}s")
    if not meta["has_audio"]:
        warnings.append("输入视频没有音轨，无法进行 ASR、人声和配乐关系分析")
    if transcript_summary.get("warnings"):
        warnings.extend(str(x) for x in transcript_summary["warnings"])
    if cuts.get("cut_count", 0) == 0 and analyze_s >= 15.0:
        warnings.append("未检测到镜头切换，切镜节奏指标可能不适用于淡入淡出或长连续镜头")
    completed_at = datetime.now(timezone.utc).isoformat()
    forensics = {
        "schema": "mediar.forensic-dissection/3",
        "analysis": {
            "analyzer": "mediar.research.dissect",
            "analyzer_version": ANALYZER_VERSION,
            "started_at": started_at,
            "completed_at": completed_at,
            "source_sha256": _sha256_file(vp),
            "source_size_bytes": vp.stat().st_size,
            "requested_max_s": float(max_analyze_s),
            "analyzed_s": round(analyze_s, 2),
            "coverage_ratio": round(analyze_s / max(0.01, float(meta["duration_s"])), 4),
            "warnings": warnings,
            "confidence": "low" if warnings else "medium",
        },
        "creator": creator,
        "vertical": vertical,
        "platform": platform or ("douyin" if is_v else "bilibili"),
        "title": title or vp.stem,
        "url": url,
        "video_file": str(vp),
        "elapsed_s": round(time.perf_counter() - t0, 1),
        "meta": meta,
        "cuts": cuts,
        "visuals": visuals,
        "audio": audio_stats,
        "transcript": transcript_summary,
        "sheets": {
            "opening_0_15s": str(sheet_open),
            "highlights": str(sheet_hl),
        },
    }

    (out_dir / "forensics.json").write_text(json.dumps(forensics, ensure_ascii=False, indent=2), encoding="utf-8")
    (out_dir / "transcript_words.json").write_text(json.dumps(words, ensure_ascii=False, indent=2), encoding="utf-8")
    return forensics


def main() -> int:
    ap = argparse.ArgumentParser(description="Forensic video dissection (cuts + motion + color + word-level ASR + audio + sheets)")
    ap.add_argument("video", help="Input mp4/mov/mkv path")
    ap.add_argument("--out", required=True, help="Output directory for forensics.json, transcript_words.json, and sheets")
    ap.add_argument("--creator", default="")
    ap.add_argument("--vertical", default="")
    ap.add_argument("--platform", default="")
    ap.add_argument("--title", default="")
    ap.add_argument("--url", default="")
    ap.add_argument("--max-s", type=float, default=180.0, help="Analyze first N seconds (default 180s)")
    a = ap.parse_args()
    res = dissect_video(
        Path(a.video),
        Path(a.out),
        creator=a.creator,
        vertical=a.vertical,
        platform=a.platform,
        title=a.title,
        url=a.url,
        max_analyze_s=a.max_s,
    )
    print(json.dumps({
        "title": res["title"],
        "orientation": res["meta"]["orientation"],
        "duration_s": res["meta"]["duration_s"],
        "asl_median_s": res["cuts"]["asl_median_s"],
        "static_pct": res["visuals"].get("content_static_pct"),
        "gross_cpm": res["transcript"].get("gross_cpm"),
        "bgm_under_voice_db": res["audio"].get("bgm_under_voice_db"),
        "elapsed_s": res["elapsed_s"],
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
