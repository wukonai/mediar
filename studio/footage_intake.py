"""User footage / voiceover / script intake & auto-orchestration analyzer (`studio/footage_intake.py`).

Pure-harness single-call entry point (`prepare_user_footage`) for when a creator drags any mix of
self-shot videos, recorded voiceovers, written scripts, SRT captions, images, or entire asset
folders directly into the chat composer.

Read-only & non-blocking:
  1. Expands files & directories (depth <= 2) and classifies videos, audios, captions, scripts, images.
  2. Probes media streams via `ffprobe` (respecting iPhone/mobile rotation metadata).
  3. Determines `intake_mode`, `primary_video`, `primary_audio` (user voiceover takes precedence over
     camera audio), `broll_videos`, and `recommended_ratio` (`9x16` / `16x9`).
  4. Detects speech silences (`silencedetect`) on `primary_audio` to estimate tight-cut duration and
     kept speech intervals.
  5. Extracts timed clauses non-blockingly: `.srt`/`.vtt` -> local `faster_whisper` (if installed) ->
     proportional script alignment across speech segments.
  6. Scans spoken content for motion overlay cues (`number_card`, `strike_card`, `list_card`,
     `add_quote_bar`) and returns explicit orchestration guardrails (`preserve_user_voice`,
     `use_transparent_overlays`).
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import wave
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple
from urllib.parse import unquote, urlparse

from studio import ffmpeg_compat
from studio.engines.footage_edit import _build_kept_speech_segments, _detect_silences

VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi", ".ts", ".mts", ".m2ts"}
AUDIO_EXTS = {".wav", ".mp3", ".m4a", ".aac", ".flac", ".ogg", ".opus", ".wma"}
CAPTION_EXTS = {".srt", ".vtt"}
SCRIPT_EXTS = {".txt", ".md", ".markdown"}
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".heic"}
_SKIP_DIR_NAMES = {".git", ".svn", ".hg", "__pycache__", "node_modules", "_studio_cache", ".DS_Store"}

# Motion overlay cue detectors (aligned with mediar_mcp.py suggest_edits)
_NUM_UNIT_RE = re.compile(
    r"(\d+(?:[.,]\d+)?)\s*(万亿|亿|万|千|百|%|％|倍|美元|元|块|人|个|张|颗|年|岁|天|小时|分钟|秒|万粉)"
)
_CN_PERCENT_RE = re.compile(r"百分之([零一二两三四五六七八九十百千点]+)")
_STRIKE_RE = re.compile(
    r"不是(?P<a>[^，。！？、,.!?；;：:]{1,12}?)[，,。；;\s]*(?:而|就|只|其实|反而)?是(?P<b>[^，。！？、,.!?；;：:]{1,12})"
)
_AGENDA_RE = re.compile(
    r"(?:讲清楚|说清楚|讲明白|说明白|讲透|聊聊|说说|讲讲|讲|聊|拆解|回答|搞懂|看懂|总结|分享)(?:这|一下|下)?"
    r"(?P<n>[两二三四五六七八九十]|[2-9]|10)(?P<u>件事|个问题|个方面|个原因|个阶段|个变化|个关键|个层面|个技巧|个步骤|点|步|招)"
)
_LIST_INTRO_RE = re.compile(r"分别是|一共有|主要有|有这么几[个家方位种]|第一[个点步招条]")
_HOOK_QUOTE_RE = re.compile(r"记住|关键|真相|核心|本质|千万|别再|一定要|底层逻辑|最怕|决定")
_SRT_TIME_RE = re.compile(
    r"(?:(\d{1,2}):)?(\d{1,2}):(\d{2})[,.](\d{1,3})\s*-->\s*(?:(\d{1,2}):)?(\d{1,2}):(\d{2})[,.](\d{1,3})"
)
_TAG_RE = re.compile(r"<[^>]+>|\{[^}]+\}")


def _normalize_input_path(raw: str | Path) -> Path:
    s = str(raw).strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in ("'", '"'):
        s = s[1:-1].strip()
    if s.startswith("file://"):
        parsed = urlparse(s)
        s = unquote(parsed.path or "")
    if s.startswith("@") and len(s) > 1:
        cand = Path(s[1:]).expanduser()
        if cand.exists() or s[1:].startswith(("/", "~", "./", "../")):
            s = s[1:]
    return Path(s).expanduser()


def _expand_inputs(inputs: Sequence[str | Path], max_depth: int = 2) -> Tuple[List[Path], List[str]]:
    found: List[Path] = []
    missing: List[str] = []
    seen: set[str] = set()

    def _add_file(fp: Path) -> None:
        key = str(fp.resolve())
        if key not in seen:
            seen.add(key)
            found.append(fp.resolve())

    def _walk_dir(d: Path, depth: int) -> None:
        try:
            entries = sorted(d.iterdir(), key=lambda x: x.name.lower())
        except OSError:
            return
        for child in entries:
            name = child.name
            if name.startswith(".") or name in _SKIP_DIR_NAMES:
                continue
            if child.is_file():
                _add_file(child)
            elif child.is_dir() and depth < max_depth:
                _walk_dir(child, depth + 1)

    for raw in inputs:
        if raw is None or not str(raw).strip():
            continue
        p = _normalize_input_path(raw)
        if not p.exists():
            missing.append(str(raw))
            continue
        if p.is_file():
            _add_file(p)
        elif p.is_dir():
            _walk_dir(p, 0)
        else:
            missing.append(str(raw))
    return found, missing


def _extract_rotation(vstream: Dict[str, Any]) -> int:
    tags = vstream.get("tags") or {}
    if "rotate" in tags:
        try:
            return int(float(tags["rotate"])) % 360
        except Exception:
            pass
    for sd in vstream.get("side_data_list") or []:
        if isinstance(sd, dict) and "rotation" in sd:
            try:
                return int(float(sd["rotation"])) % 360
            except Exception:
                pass
    return 0


def _probe_media(path: Path) -> Dict[str, Any]:
    size_mb = round(path.stat().st_size / (1024 * 1024), 2) if path.is_file() else 0.0
    try:
        r = ffmpeg_compat.run(
            ["ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", str(path)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=True,
        )
        data = json.loads(r.stdout or "{}")
    except Exception as exc:
        return {
            "path": str(path),
            "name": path.name,
            "size_mb": size_mb,
            "duration_s": 0.0,
            "probe_error": f"{type(exc).__name__}: {exc}",
        }

    streams = data.get("streams") or []
    fmt = data.get("format") or {}
    vs = next((s for s in streams if s.get("codec_type") == "video"), None)
    as_ = next((s for s in streams if s.get("codec_type") == "audio"), None)
    dur_raw = fmt.get("duration") or (vs.get("duration") if vs else None) or (as_.get("duration") if as_ else None) or 0.0
    try:
        dur = round(float(dur_raw), 3)
    except Exception:
        dur = 0.0

    out: Dict[str, Any] = {
        "path": str(path),
        "name": path.name,
        "size_mb": size_mb,
        "duration_s": dur,
        "has_video": vs is not None,
        "has_audio": as_ is not None,
    }
    if vs is not None:
        raw_w = int(vs.get("width") or 0)
        raw_h = int(vs.get("height") or 0)
        rot = _extract_rotation(vs)
        w, h = (raw_h, raw_w) if rot in (90, 270) else (raw_w, raw_h)
        fr = str(vs.get("r_frame_rate") or "30/1")
        try:
            num, den = fr.split("/")
            fps = round(float(num) / max(1.0, float(den)), 2)
        except Exception:
            fps = 30.0
        if h > w * 1.1:
            orient, ratio = "vertical_9x16", "9x16"
        elif w > h * 1.1:
            orient, ratio = "horizontal_16x9", "16x9"
        else:
            orient, ratio = "square", "9x16"
        out.update({
            "width": w,
            "height": h,
            "fps": fps,
            "rotation": rot,
            "orientation": orient,
            "recommended_ratio": ratio,
        })
    if as_ is not None:
        try:
            out["sample_rate"] = int(as_.get("sample_rate") or 0)
        except Exception:
            out["sample_rate"] = 0
        try:
            out["channels"] = int(as_.get("channels") or 0)
        except Exception:
            out["channels"] = 0
    return out


def _read_text_file(path: Path) -> str:
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _hms_to_sec(h: Optional[str], m: str, s: str, ms: str) -> float:
    hh = int(h) if h else 0
    mm = int(m)
    ss = int(s)
    frac = int(ms.ljust(3, "0")[:3]) / 1000.0
    return round(hh * 3600 + mm * 60 + ss + frac, 3)


def _parse_captions(text: str) -> List[Dict[str, Any]]:
    cues: List[Dict[str, Any]] = []
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    i = 0
    n = len(lines)
    while i < n:
        m = _SRT_TIME_RE.search(lines[i])
        if not m:
            i += 1
            continue
        start = _hms_to_sec(m.group(1), m.group(2), m.group(3), m.group(4))
        end = _hms_to_sec(m.group(5), m.group(6), m.group(7), m.group(8))
        i += 1
        buf: List[str] = []
        while i < n and lines[i].strip() != "":
            buf.append(lines[i].strip())
            i += 1
        clean = _TAG_RE.sub("", " ".join(buf)).strip()
        if clean and end > start:
            cues.append({"start": start, "end": end, "text": clean})
    return cues


def _split_script_clauses(script: str) -> List[str]:
    text = re.sub(r"\r\n?", "\n", script or "").strip()
    if not text:
        return []
    raw_parts = re.split(r"(?<=[。！？!?；;])|\n+", text)
    clauses: List[str] = []
    for part in raw_parts:
        p = part.strip()
        if not p:
            continue
        # Strip markdown headings / bullet markers while preserving wording
        p = re.sub(r"^\s*(?:#{1,6}\s+|[-*•]\s+|\d+[.、)]\s*)", "", p).strip()
        if not p:
            continue
        if len(p) > 28:
            sub = [x.strip() for x in re.split(r"(?<=[，,])", p) if x.strip()]
            buf = ""
            for s in sub:
                if buf and len(buf) + len(s) > 26:
                    clauses.append(buf.strip("，, "))
                    buf = s
                else:
                    buf += s
            if buf.strip("，, "):
                clauses.append(buf.strip("，, "))
        else:
            clauses.append(p)
    return clauses


def _align_clauses_to_segments(
    clauses: List[str],
    kept_segments: List[Tuple[float, float]],
    fallback_duration_s: float = 0.0,
) -> List[Dict[str, Any]]:
    if not clauses:
        return []
    segs = kept_segments if kept_segments else ([(0.0, fallback_duration_s)] if fallback_duration_s > 0 else [])
    if not segs:
        # Pure script without audio: estimate at ~4.2 CJK chars/sec (~250 CPM)
        cur = 0.0
        out: List[Dict[str, Any]] = []
        for cl in clauses:
            dur = max(1.0, round(len(re.sub(r"\s+", "", cl)) / 4.2, 2))
            out.append({"start": round(cur, 3), "end": round(cur + dur, 3), "text": cl})
            cur += dur
        return out

    total_speech = sum(max(0.05, b - a) for a, b in segs)
    weights = [max(2, len(re.sub(r"\s+", "", c))) for c in clauses]
    total_w = float(sum(weights))

    def _speech_offset_to_time(offset: float) -> float:
        rem = max(0.0, min(total_speech, offset))
        for a, b in segs:
            span = max(0.05, b - a)
            if rem <= span + 1e-6:
                return round(a + rem, 3)
            rem -= span
        return round(segs[-1][1], 3)

    cues: List[Dict[str, Any]] = []
    acc = 0.0
    for cl, w in zip(clauses, weights):
        st_off = acc
        en_off = acc + (w / total_w) * total_speech
        acc = en_off
        st_t = _speech_offset_to_time(st_off)
        en_t = _speech_offset_to_time(en_off)
        if en_t <= st_t:
            en_t = round(st_t + 0.3, 3)
        cues.append({"start": st_t, "end": en_t, "text": cl})
    return cues


def _find_whisper_model_dir() -> Optional[Path]:
    env = os.environ.get("MEDIAR_WHISPER_MODEL", "").strip()
    if env:
        p = Path(env).expanduser()
        if (p / "model.bin").is_file():
            return p
    home = os.environ.get("MEDIAR_HOME", "").strip()
    base = Path(home).expanduser() if home else Path.home() / ".mediar"
    for cand in (
        base / "extensions" / "research" / "models" / "whisper-small",
        base / "models" / "whisper-small",
    ):
        if (cand / "model.bin").is_file():
            return cand
    return None


def _prepare_asr_wav(audio_path: Path, max_s: float, tmp_dir: Path) -> Path:
    """Trim & resample `audio_path` to 16kHz mono s16le WAV capped at `max_s` seconds.

    Pre-trimming guarantees bounded ASR decode time and removes reliance on PyAV
    for `.mp3`/`.m4a`/`.mov` containers inside the `research` extension runtime.
    """
    tmp_wav = tmp_dir / "asr_16k.wav"
    try:
        ffmpeg_compat.run(
            [
                "ffmpeg", "-y", "-v", "error",
                "-t", f"{max(1.0, float(max_s)):.2f}",
                "-i", str(audio_path),
                "-vn", "-ac", "1", "-ar", "16000", "-f", "wav",
                str(tmp_wav),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=True,
        )
        if tmp_wav.is_file() and tmp_wav.stat().st_size > 44:
            return tmp_wav
    except Exception:
        pass
    return audio_path


def _load_wav_pcm_16k(wav_path: Path) -> Any:
    """Load a 16kHz mono 16-bit WAV as float32 numpy PCM if numpy is available."""
    if wav_path.suffix.lower() != ".wav":
        return str(wav_path)
    try:
        import numpy as np  # type: ignore

        with wave.open(str(wav_path), "rb") as wf:
            if wf.getnchannels() == 1 and wf.getsampwidth() == 2 and wf.getframerate() == 16000:
                raw = wf.readframes(wf.getnframes())
                if raw:
                    return np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    except Exception:
        pass
    return str(wav_path)


def _try_local_asr(audio_path: Path, max_s: float = 240.0) -> Tuple[Optional[List[Dict[str, Any]]], bool, Optional[str]]:
    """Attempt non-blocking local Chinese/multilingual ASR via faster_whisper.

    Returns `(cues_or_none, asr_available, hint_or_error)`. Never raises.
    """
    model_dir = _find_whisper_model_dir()
    if model_dir is None:
        return (
            None,
            False,
            "本地未检测到语音识别模型（research 扩展未安装），已跳过自动转写；可直接把文案或 .srt 字幕拖进对话框，或调用 mediar_runtime(action='install', component='research') 安装离线转写。",
        )

    with tempfile.TemporaryDirectory(prefix="mediar_asr_") as td:
        asr_input = _prepare_asr_wav(audio_path, max_s=max_s, tmp_dir=Path(td))

        # Path A: faster_whisper available in current Python environment
        try:
            from faster_whisper import WhisperModel  # type: ignore

            model = WhisperModel(str(model_dir.resolve()), device="cpu", compute_type="int8", cpu_threads=4)
            pcm_or_path = _load_wav_pcm_16k(asr_input)
            segs_iter, _info = model.transcribe(
                pcm_or_path,
                vad_filter=True,
                word_timestamps=False,
            )
            cues: List[Dict[str, Any]] = []
            for s in segs_iter:
                if float(s.start) > max_s:
                    break
                txt = (s.text or "").strip()
                if txt:
                    cues.append({"start": round(float(s.start), 3), "end": round(float(s.end), 3), "text": txt})
            return cues, True, None
        except ImportError:
            pass
        except Exception as exc:
            return None, False, f"本地 ASR 执行失败（已自动降级，不影响剪辑）：{type(exc).__name__}: {exc}"

        # Path B: try research extension python if installed
        try:
            from studio import extensions as studio_ext

            rr = studio_ext.research_runtime()
            if not rr.get("ok"):
                return (
                    None,
                    False,
                    "本地 Python 未装 faster-whisper 且 research 扩展未就绪，已跳过自动转写；可直接粘贴文案或拖入 .srt 字幕。",
                )
            repo_root = str(Path(__file__).resolve().parent.parent)
            helper = (
                "import json, sys, wave\n"
                "site_d, mdir, ap, max_s, root = sys.argv[1], sys.argv[2], sys.argv[3], float(sys.argv[4]), sys.argv[5]\n"
                "root and root not in sys.path and sys.path.insert(0, root)\n"
                "from studio.research import launch\n"
                "launch.prepare(site_d)\n"
                "from faster_whisper import WhisperModel\n"
                "src = ap\n"
                "try:\n"
                "    import numpy as np\n"
                "    if ap.lower().endswith('.wav'):\n"
                "        with wave.open(ap, 'rb') as wf:\n"
                "            if wf.getnchannels() == 1 and wf.getsampwidth() == 2 and wf.getframerate() == 16000:\n"
                "                raw = wf.readframes(wf.getnframes())\n"
                "                if raw:\n"
                "                    src = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0\n"
                "except Exception:\n"
                "    pass\n"
                "m = WhisperModel(mdir, device='cpu', compute_type='int8', cpu_threads=4)\n"
                "it, _ = m.transcribe(src, vad_filter=True, word_timestamps=False)\n"
                "out = [{'start': round(float(s.start), 3), 'end': round(float(s.end), 3), 'text': (s.text or '').strip()} "
                "for s in it if float(s.start) <= max_s and (s.text or '').strip()]\n"
                "print(json.dumps(out, ensure_ascii=False))\n"
            )
            cmd = [
                rr["python"],
                *(["-I"] if rr.get("site") != "-" else []),
                "-X", "utf8",
                "-c", helper,
                str(rr.get("site") or "-"),
                str(rr.get("model") or model_dir),
                str(asr_input),
                str(max_s),
                repo_root,
            ]
            timeout_s = max(120, int(min(float(max_s), 600.0) * 1.5))
            p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout_s)
            if p.returncode == 0 and p.stdout.strip():
                cues = json.loads(p.stdout.strip().splitlines()[-1])
                if isinstance(cues, list):
                    return cues, True, None
            err_tail = (p.stderr or "").strip().splitlines()[-1] if (p.stderr or "").strip() else ""
            detail = f"（{err_tail[:160]}）" if err_tail else ""
            return None, False, f"离线转写子进程未返回有效结果{detail}，已自动降级为文案估算或无字幕模式。"
        except Exception as exc:
            return None, False, f"离线转写暂不可用（已自动降级）：{type(exc).__name__}: {exc}"


def _propose_motion_overlays(cues: List[Dict[str, Any]], limit: int = 12) -> List[Dict[str, Any]]:
    suggestions: List[Dict[str, Any]] = []
    last_t = -999.0

    for cue in cues:
        text = str(cue.get("text") or "").strip()
        if not text:
            continue
        t0 = round(float(cue.get("start") or 0.0), 2)
        t1 = round(float(cue.get("end") or (t0 + 2.5)), 2)
        if t0 - last_t < 2.2:
            continue

        m_strike = _STRIKE_RE.search(text)
        if m_strike:
            suggestions.append({
                "t_start": t0,
                "t_end": t1,
                "kind": "strike_card",
                "tool": "strike_card",
                "cue_type": "keyword",
                "old_text": m_strike.group("a").strip(),
                "new_text": m_strike.group("b").strip(),
                "text": text,
                "reason": "检测到「不是 A，而是 B」对比/纠偏句，适合叠透明划掉对比动效卡",
            })
            last_t = t0
            continue

        m_agenda = _AGENDA_RE.search(text)
        if m_agenda or _LIST_INTRO_RE.search(text):
            suggestions.append({
                "t_start": t0,
                "t_end": t1,
                "kind": "list_card",
                "tool": "list_card",
                "cue_type": "chapter",
                "text": text,
                "reason": "检测到结构预告/分点列举句，适合叠透明要点清单/目录动效卡",
            })
            last_t = t0
            continue

        m_num = _NUM_UNIT_RE.search(text)
        m_pct = _CN_PERCENT_RE.search(text)
        if m_num or m_pct:
            val = (m_num.group(1) + m_num.group(2)) if m_num else m_pct.group(0)
            suggestions.append({
                "t_start": t0,
                "t_end": t1,
                "kind": "number_card",
                "tool": "number_card",
                "cue_type": "metric",
                "number": val,
                "text": text,
                "reason": f"检测到关键数字「{val}」，适合叠透明滚动数字弹卡强调",
            })
            last_t = t0
            continue

        if 8 <= len(text) <= 28 and (t0 - last_t >= 7.5) and _HOOK_QUOTE_RE.search(text):
            suggestions.append({
                "t_start": t0,
                "t_end": t1,
                "kind": "quote_bar",
                "tool": "add_quote_bar",
                "cue_type": "keyword",
                "text": text,
                "reason": "检测到高信息密度金句/结论句，适合叠金句高亮条或定格弹字",
            })
            last_t = t0

        if len(suggestions) >= limit:
            break

    return suggestions


def _build_orchestration_hint(
    intake_mode: str,
    primary_video: Optional[Dict[str, Any]],
    primary_audio: Optional[Dict[str, Any]],
    broll_videos: List[Dict[str, Any]],
    images: List[Dict[str, Any]],
    recommended_ratio: str,
    silence_info: Dict[str, Any],
    motion_suggestions: List[Dict[str, Any]],
    timing_source: str,
) -> Dict[str, Any]:
    preserve_user_voice = primary_audio is not None
    use_transparent_overlays = primary_video is not None
    needs_broll_index = len(broll_videos) >= 1
    needs_footage_fetch = intake_mode in ("voiceover_only", "script_only")
    needs_tts = intake_mode in ("silent_footage_plus_script", "script_only")

    # 出片都走 plan_video（逐词导演）：素材原样放进 recommended_media_inputs，口播稿放 script
    next_tools: List[str] = []
    if intake_mode in ("silent_footage_plus_script", "script_only"):
        next_tools.extend(["check_script", "synthesize_voice"])
    elif intake_mode != "empty":
        next_tools.append("check_script")
    if intake_mode != "empty":
        next_tools.extend(["plan_video", "create_video", "review_video"])
    parts: List[str] = []
    if primary_video:
        parts.append(
            f"主视频 {primary_video['name']}（{primary_video.get('width', 0)}x{primary_video.get('height', 0)}，"
            f"{primary_video.get('duration_s', 0):.1f}s，推荐 {recommended_ratio}）"
        )
    if broll_videos:
        parts.append(f"附带 {len(broll_videos)} 条辅助实拍/B-roll")
    if primary_audio and (not primary_video or primary_audio["path"] != primary_video["path"]):
        parts.append(f"独立人声录音 {primary_audio['name']}（{primary_audio.get('duration_s', 0):.1f}s，优先保留原声）")
    if images:
        parts.append(f"{len(images)} 张图片素材")
    if silence_info.get("trimmed_s", 0.0) >= 0.5:
        parts.append(
            f"检测到 {silence_info['silence_count']} 处气口停顿，紧剪后可压缩 {silence_info['trimmed_s']:.1f}s"
            f"（{silence_info['orig_duration_s']:.1f}s → {silence_info['tight_duration_s']:.1f}s）"
        )
    if motion_suggestions:
        parts.append(f"已标出 {len(motion_suggestions)} 处重点动效卡（数字/对比/清单/金句）")
    if timing_source == "none" and not primary_audio:
        parts.append("当前素材无配音与文案，可做无旁白踩点混剪或请用户补充一句话文案")

    return {
        "intake_mode": intake_mode,
        "preserve_user_voice": preserve_user_voice,
        "use_transparent_overlays": use_transparent_overlays,
        "recommended_ratio": recommended_ratio,
        "needs_broll_index": needs_broll_index,
        "needs_footage_fetch": needs_footage_fetch,
        "needs_tts": needs_tts,
        "suggested_next_tools": next_tools,
        "plan_video_hint": ("把 recommended_media_inputs 原样当 plan_video 的 media_inputs、口播稿当 script；"
                            "缺和口播对得上的证据（官网截图、数据图、实物照片）时看规划结果的 asset_requests 再找创作者要") if intake_mode != "empty" else "",
        "summary": "；".join(parts) if parts else "未识别到可用本地音视频或文案素材，请拖入视频、录音或直接粘贴文案。",
    }


def prepare_user_footage(
    inputs: Sequence[str | Path],
    *,
    script_text: Optional[str] = None,
    trim_silences: bool = True,
    noise_db: float = -32.0,
    min_silence_s: float = 0.25,
    run_asr: bool = True,
    max_asr_s: float = 240.0,
) -> Dict[str, Any]:
    """Scan dragged user assets (videos/audios/scripts/captions/images/folders) and produce an
    agent-ready editing & motion-overlay plan without modifying any source file."""
    input_list = [inputs] if isinstance(inputs, (str, Path)) else list(inputs or [])
    files, missing_paths = _expand_inputs(input_list)

    videos: List[Dict[str, Any]] = []
    audios: List[Dict[str, Any]] = []
    captions: List[Dict[str, Any]] = []
    scripts: List[Dict[str, Any]] = []
    images: List[Dict[str, Any]] = []
    unsupported: List[str] = []

    for fp in files:
        ext = fp.suffix.lower()
        if ext in VIDEO_EXTS:
            videos.append(_probe_media(fp))
        elif ext in AUDIO_EXTS:
            audios.append(_probe_media(fp))
        elif ext in CAPTION_EXTS:
            raw_txt = _read_text_file(fp)
            parsed = _parse_captions(raw_txt)
            captions.append({
                "path": str(fp),
                "name": fp.name,
                "cue_count": len(parsed),
                "cues": parsed,
            })
        elif ext in SCRIPT_EXTS:
            raw_txt = _read_text_file(fp).strip()
            scripts.append({
                "path": str(fp),
                "name": fp.name,
                "char_count": len(raw_txt),
                "text": raw_txt,
            })
        elif ext in IMAGE_EXTS:
            images.append({
                "path": str(fp),
                "name": fp.name,
                "size_mb": round(fp.stat().st_size / (1024 * 1024), 2),
            })
        else:
            unsupported.append(str(fp))

    # Choose primary_audio (dedicated user audio always wins over camera audio)
    primary_audio: Optional[Dict[str, Any]] = None
    audio_source = "none"
    if audios:
        primary_audio = max(audios, key=lambda x: float(x.get("duration_s") or 0.0))
        audio_source = "user_audio"
    else:
        v_with_audio = [v for v in videos if v.get("has_audio")]
        if v_with_audio:
            primary_audio = max(v_with_audio, key=lambda x: float(x.get("duration_s") or 0.0))
            audio_source = "video_audio"

    # Choose primary_video & broll_videos
    primary_video: Optional[Dict[str, Any]] = None
    broll_videos: List[Dict[str, Any]] = []
    if videos:
        if audio_source == "video_audio" and primary_audio is not None:
            primary_video = primary_audio
        else:
            primary_video = max(videos, key=lambda x: float(x.get("duration_s") or 0.0))
        broll_videos = [v for v in videos if v["path"] != primary_video["path"]]

    recommended_ratio = (
        str(primary_video.get("recommended_ratio") or "9x16")
        if primary_video is not None
        else "9x16"
    )

    # Combine script text
    script_parts: List[str] = []
    if script_text and str(script_text).strip():
        script_parts.append(str(script_text).strip())
    for sc in scripts:
        if sc["text"]:
            script_parts.append(sc["text"])
    script_combined = "\n".join(script_parts).strip()
    has_text_input = bool(script_combined or any(c["cue_count"] > 0 for c in captions))

    # Classify intake_mode
    if audios and videos:
        intake_mode = "voiceover_plus_footage"
    elif videos and audio_source == "video_audio":
        intake_mode = "talking_head_video"
    elif audios and not videos:
        intake_mode = "voiceover_only"
    elif videos and has_text_input:
        intake_mode = "silent_footage_plus_script"
    elif videos:
        intake_mode = "footage_only_silent"
    elif has_text_input:
        intake_mode = "script_only"
    else:
        intake_mode = "empty"

    # Silence analysis on primary_audio
    silence_info: Dict[str, Any] = {
        "analyzed": False,
        "orig_duration_s": round(float((primary_audio or {}).get("duration_s") or 0.0), 3),
        "tight_duration_s": round(float((primary_audio or {}).get("duration_s") or 0.0), 3),
        "trimmed_s": 0.0,
        "silence_count": 0,
        "kept_segments": [],
        "kept_segments_total": 0,
    }
    kept_tuples: List[Tuple[float, float]] = []
    if trim_silences and primary_audio and float(primary_audio.get("duration_s") or 0.0) >= 0.4:
        orig_dur = float(primary_audio["duration_s"])
        try:
            silences = _detect_silences(
                Path(primary_audio["path"]),
                noise_db=float(noise_db),
                min_dur_s=float(min_silence_s),
            )
            kept_tuples = _build_kept_speech_segments(orig_dur, silences)
            tight_dur = round(sum(max(0.0, b - a) for a, b in kept_tuples), 3)
            trimmed = round(max(0.0, orig_dur - tight_dur), 3)
            silence_info = {
                "analyzed": True,
                "audio_path": primary_audio["path"],
                "noise_db": float(noise_db),
                "min_silence_s": float(min_silence_s),
                "orig_duration_s": round(orig_dur, 3),
                "tight_duration_s": tight_dur,
                "trimmed_s": trimmed,
                "silence_count": len(silences),
                "kept_segments": [[a, b] for a, b in kept_tuples[:80]],
                "kept_segments_total": len(kept_tuples),
            }
        except Exception as exc:
            silence_info["error"] = f"{type(exc).__name__}: {exc}"

    # Transcript & timed cues (non-blocking 3-tier resolution)
    cues: List[Dict[str, Any]] = []
    timing_source = "none"
    asr_available: Optional[bool] = None
    asr_hint: Optional[str] = None

    srt_cues = next((c["cues"] for c in captions if c["cue_count"] > 0), None)
    if srt_cues:
        cues = srt_cues
        timing_source = "srt"
    else:
        if run_asr and primary_audio is not None:
            asr_cues, asr_ok, hint = _try_local_asr(Path(primary_audio["path"]), max_s=float(max_asr_s))
            asr_available = asr_ok
            asr_hint = hint
            if asr_cues:
                cues = asr_cues
                timing_source = "asr"
        if not cues and script_combined:
            clauses = _split_script_clauses(script_combined)
            fallback_dur = float((primary_audio or primary_video or {}).get("duration_s") or 0.0)
            cues = _align_clauses_to_segments(clauses, kept_tuples, fallback_duration_s=fallback_dur)
            timing_source = "script_estimated" if primary_audio is not None else "script_pace_estimated"

    transcript_text = " ".join(str(c["text"]) for c in cues).strip() if cues else script_combined
    motion_suggestions = _propose_motion_overlays(cues, limit=12)

    orchestration_hint = _build_orchestration_hint(
        intake_mode=intake_mode,
        primary_video=primary_video,
        primary_audio=primary_audio,
        broll_videos=broll_videos,
        images=images,
        recommended_ratio=recommended_ratio,
        silence_info=silence_info,
        motion_suggestions=motion_suggestions,
        timing_source=timing_source,
    )

    recommended_media_inputs: Dict[str, Any] = {}
    if primary_video:
        pv_name = str(primary_video.get("name") or "").lower()
        pv_ratio = str(primary_video.get("ratio") or recommended_ratio or "16x9")
        if any(k in pv_name for k in ("screen", "record", "demo", "录屏", "操作")):
            recommended_media_inputs["screen_recording"] = {"path": primary_video["path"], "ratio": pv_ratio}
        elif intake_mode == "talking_head_video" or primary_video.get("has_audio"):
            recommended_media_inputs["talking_head"] = {"path": primary_video["path"], "ratio": pv_ratio}
        else:
            recommended_media_inputs["broll_clips"] = [primary_video["path"]]
    if primary_audio:
        recommended_media_inputs["voiceover"] = primary_audio["path"]
    if broll_videos:
        existing_b = list(recommended_media_inputs.get("broll_clips") or [])
        recommended_media_inputs["broll_clips"] = existing_b + [b["path"] for b in broll_videos]
    if images:
        recommended_media_inputs["evidence_images"] = [{"img": im["path"], "title": im["name"]} for im in images]
    # 只有真时间（字幕文件、语音识别）才交给规划；按稿子估的时间不算，交出去会被当成真的，
    # 也挡住了 plan_video 在本机转写（没有时间时它会自己转写）
    if cues and timing_source in ("srt", "asr"):
        recommended_media_inputs["srt_segments"] = [
            {
                "start": float(c.get("start", c.get("start_s", 0.0)) or 0.0),
                "end": float(c.get("end", c.get("end_s", 0.0)) or 0.0),
                "text": str(c.get("text") or ""),
            }
            for c in cues
            if str(c.get("text") or "").strip()
        ]

    return {
        "ok": True,
        "intake_mode": intake_mode,
        "recommended_ratio": recommended_ratio,
        "audio_source": audio_source,
        "primary_video": primary_video,
        "primary_audio": primary_audio,
        "broll_videos": broll_videos,
        "assets": {
            "videos": videos,
            "audios": audios,
            "captions": [{"path": c["path"], "name": c["name"], "cue_count": c["cue_count"]} for c in captions],
            "scripts": [{"path": s["path"], "name": s["name"], "char_count": s["char_count"]} for s in scripts],
            "images": images,
            "unsupported": unsupported,
            "missing_paths": missing_paths,
        },
        "silence_analysis": silence_info,
        "transcript": {
            "timing_source": timing_source,
            "asr_available": asr_available,
            "asr_hint": asr_hint,
            "cue_count": len(cues),
            "cues": cues[:120],
            "text": transcript_text[:6000],
            "script_provided": bool(script_combined),
        },
        "motion_suggestions": motion_suggestions,
        "recommended_media_inputs": recommended_media_inputs,
        "orchestration_hint": orchestration_hint,
    }
