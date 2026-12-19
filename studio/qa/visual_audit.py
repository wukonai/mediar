"""Lightweight local visual/OCR telemetry & compact JPEG contact-sheet helper (`studio/qa/visual_audit.py`).

Designed especially so text-only LLM models (without multimodal `image` input) can still
"see" downloaded media, detect unwanted foreign slide banners / YouTube talking-head text /
watermarks / unreadable clutter, and keep MCP review thumbnails compact (< 450 KB JPEG).
All operations stay 100% local and fail-soft on non-macOS hosts.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from studio import ffmpeg_compat

_NOISE_OCR_RE = re.compile(
    r"(?:\b(?:workshop|conference|webinar|lecture|seminar|symposium|wikidata|wikimedia|"
    r"wikipedia|professors?|faculty|youtube|subscribe|episode|podcast|vlog|university|"
    r"shutterstock|getty|alamy|istock|watermark|tutorial|presentation)\b|"
    r"autoritär|autoritaer|第\d+讲|公开课|研讨会|讲座)",
    re.I,
)
_DARK_CANVAS_IDS = frozenset({
    "CV_01_navy_twill_fabric",
    "CV_02_velvet_drape_spotlight",
    "CV_03_slate_ticker_stardust",
    "CV_05_obsidian_geometric_gold",
    "CV_09_matte_graphite_dark",
})
_IMG_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"}


def _is_macos() -> bool:
    return sys.platform == "darwin" and (shutil.which("swiftc") is not None or shutil.which("swift") is not None)


_OCR_SWIFT_SRC = (
    "import Foundation\n"
    "import ImageIO\n"
    "import Vision\n"
    "for path in CommandLine.arguments.dropFirst() {\n"
    "    let url = URL(fileURLWithPath: path)\n"
    "    guard let src = CGImageSourceCreateWithURL(url as CFURL, nil),\n"
    "          let cg = CGImageSourceCreateImageAtIndex(src, 0, nil) else { continue }\n"
    "    let req = VNRecognizeTextRequest()\n"
    "    req.usesCPUOnly = true\n"
    "    req.recognitionLevel = .accurate\n"
    "    req.usesLanguageCorrection = false\n"
    "    req.recognitionLanguages = [\"zh-Hans\", \"en-US\"]\n"
    "    let handler = VNImageRequestHandler(cgImage: cg, options: [:])\n"
    "    do { try handler.perform([req]) } catch { continue }\n"
    "    for obs in (req.results ?? []) {\n"
    "        if let cand = obs.topCandidates(1).first, cand.confidence >= 0.25 {\n"
    "            print(cand.string)\n"
    "        }\n"
    "    }\n"
    "}\n"
)


def _ensure_ocr_runner() -> Optional[List[str]]:
    """Compile and cache native macOS Vision OCR helper binary (accurate, zh-Hans + en-US, usesCPUOnly)."""
    bin_path = Path(tempfile.gettempdir()) / "mediar_vision_ocr_v3"
    if bin_path.is_file() and os.access(bin_path, os.X_OK):
        return [str(bin_path)]
    swiftc = shutil.which("swiftc")
    if swiftc:
        src_path = Path(tempfile.gettempdir()) / "mediar_vision_ocr_v3.swift"
        tmp_bin = Path(tempfile.gettempdir()) / f"mediar_vision_ocr_v3.{os.getpid()}"
        try:
            src_path.write_text(_OCR_SWIFT_SRC, encoding="utf-8")
            cr = subprocess.run([swiftc, "-O", str(src_path), "-o", str(tmp_bin)], capture_output=True, text=True, timeout=60)
            if cr.returncode == 0 and tmp_bin.is_file():
                os.replace(tmp_bin, bin_path)
                return [str(bin_path)]
        except Exception:
            try:
                tmp_bin.unlink(missing_ok=True)
            except Exception:
                pass
    swift = shutil.which("swift")
    if swift:
        return [swift, "-e", _OCR_SWIFT_SRC]
    return None


def _is_readable_ocr(line: str) -> bool:
    if not line or len(line) < 2:
        return False
    if "\ufffd" in line:
        return False
    has_cjk = bool(re.search(r"[\u4e00-\u9fff]", line))
    if not has_cjk and not re.search(r"[A-Za-z0-9]{2,}", line):
        return False
    clean_chars = sum(1 for ch in line if ch.isalnum() or ch in " .,-:/@&()'：，。、“”《》")
    return clean_chars / max(1, len(line)) >= 0.78


def extract_ocr_text(image_paths: Path | Sequence[Path], *, max_lines: int = 12, timeout_s: float = 8.0) -> List[str]:
    """Extract readable banner & watermark text (Chinese + Latin) using compiled macOS Vision OCR.

    ``accurate`` + ``zh-Hans`` for each image in its own process (one process handling several images with
    `.accurate` intermittently fails with e5rtError); avoids AppKit / ANE headless deadlocks and returns
    `[]` cleanly on non-macOS hosts or any error.
    """
    if isinstance(image_paths, (str, Path)):
        paths = [Path(image_paths)]
    else:
        paths = [Path(p) for p in image_paths]
    valid = [str(p) for p in paths if p.is_file()]
    if not valid or not _is_macos():
        return []
    runner = _ensure_ocr_runner()
    if not runner:
        return []
    lines: List[str] = []
    seen: set[str] = set()
    for p in valid:
        if len(lines) >= max_lines:
            break
        try:
            r = subprocess.run(
                [*runner, p],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=max(8.0, float(timeout_s)),
            )
        except Exception:
            continue
        if r.returncode != 0 or not r.stdout:
            continue
        for ln in r.stdout.splitlines():
            clean = re.sub(r"\s+", " ", ln).strip()
            if clean in seen or not _is_readable_ocr(clean):
                continue
            seen.add(clean)
            lines.append(clean[:80])
            if len(lines) >= max_lines:
                break
    return lines


def sample_video_ocr_lines(video_path: Path, *, sample_interval_s: float = 4.0, max_frames: int = 12) -> List[str]:
    """每隔 sample_interval_s 从成片抽一帧做本机 Apple Vision OCR，返回按「时间+文字」的行（没有可用识别就 []）。"""
    vp = Path(video_path)
    if not vp.is_file():
        return []
    info = _probe_basic(vp)
    dur = float(info.get("duration_s") or 0.0)
    step = max(0.5, float(sample_interval_s))
    times = []
    t = min(1.0, max(0.2, dur / 2)) if dur else 0.5
    while (not dur) or t < dur - 0.15:
        times.append(round(t, 2))
        if len(times) >= max_frames:
            break
        t += step
    if not times:
        times = [0.5]
    out: List[str] = []
    with tempfile.TemporaryDirectory(prefix="mediar_frame_ocr_") as td:
        for idx, at_s in enumerate(times):
            fp = Path(td) / f"f{idx:02d}.jpg"
            if not _sample_video_frame(vp, fp, at_s):
                continue
            lines = extract_ocr_text(fp, max_lines=10, timeout_s=12.0)
            for ln in lines:
                out.append(f"@{at_s:.1f}s {ln}")
    return out


def _probe_basic(media_path: Path) -> Dict[str, Any]:
    try:
        r = ffmpeg_compat.run(
            ["ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", str(media_path)],
            capture_output=True,
            text=True,
            check=True,
        )
        data = json.loads(r.stdout or "{}")
    except Exception:
        return {"width": 0, "height": 0, "duration_s": 0.0, "has_video": False, "has_audio": False}
    streams = data.get("streams") or []
    vs = next((s for s in streams if s.get("codec_type") == "video"), None)
    as_ = next((s for s in streams if s.get("codec_type") == "audio"), None)
    fmt = data.get("format") or {}
    dur = float(fmt.get("duration") or (vs.get("duration") if vs else 0.0) or 0.0)
    w = int((vs or {}).get("width") or 0)
    h = int((vs or {}).get("height") or 0)
    return {
        "width": w,
        "height": h,
        "duration_s": round(dur, 2),
        "has_video": vs is not None,
        "has_audio": as_ is not None,
    }


def _sample_video_frame(video_path: Path, out_jpg: Path, at_s: float) -> bool:
    try:
        r = ffmpeg_compat.run(
            [
                "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                "-ss", f"{max(0.0, float(at_s)):.2f}",
                "-i", str(video_path),
                "-frames:v", "1", "-q:v", "3",
                str(out_jpg),
            ],
            capture_output=True,
            text=True,
        )
        return r.returncode == 0 and out_jpg.is_file() and out_jpg.stat().st_size > 200
    except Exception:
        return False


_TEX_SHORT = 360  # 量清晰度的小图短边像素
_TEX_BLOCK = 12  # 块边长
# 一个块里「有中等以上梯度」的像素占这么多算清晰纹理（实拍、照片的纹理是密的；虚化背景、渐变不是）
_TEX_DENSE = 0.40
# 大块平的抠像绿 / 蓝占画面这么多，就当是没抠的绿幕 / 蓝幕（成片里不该出现）
_KEY_SCREEN_MAX = 0.04


def _aspect_value(aspect: Optional[str]) -> Optional[float]:
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*[x:/]\s*(\d+(?:\.\d+)?)\s*", str(aspect or ""))
    if not m or float(m.group(2)) <= 0:
        return None
    return float(m.group(1)) / float(m.group(2))


def _grab_rgb(path: Path, at_s: Optional[float], w: int, h: int, crop_aspect: Optional[str] = None) -> Optional[tuple]:
    """抽一帧缩成短边 `_TEX_SHORT` 的 rgb24；给了 `crop_aspect`（如 "9x16"）就先按成片的画幅裁中间那块，和成片里看得到的一样。"""
    if not w or not h:
        return None
    vf = []
    ar = _aspect_value(crop_aspect)
    if ar and abs(w / h - ar) > 0.02:
        if w / h > ar:
            w2, h2 = int(h * ar) // 2 * 2, h
        else:
            w2, h2 = w, int(w / ar) // 2 * 2
        vf.append(f"crop={w2}:{h2}")
        w, h = w2, h2
    if w >= h:
        th, tw = _TEX_SHORT, int(round(_TEX_SHORT * w / h / 2)) * 2
    else:
        tw, th = _TEX_SHORT, int(round(_TEX_SHORT * h / w / 2)) * 2
    vf.append(f"scale={tw}:{th}:flags=area")
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error"]
    if at_s is not None:
        cmd += ["-ss", f"{max(0.0, float(at_s)):.2f}"]
    cmd += ["-i", str(path), "-frames:v", "1", "-vf", ",".join(vf),
            "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
    try:
        r = ffmpeg_compat.run(cmd, capture_output=True)
    except Exception:
        return None
    data = r.stdout if isinstance(r.stdout, (bytes, bytearray)) else b""
    if r.returncode != 0 or len(data) != tw * th * 3:
        return None
    return bytes(data), tw, th


def frame_texture(rgb: bytes, w: int, h: int) -> Dict[str, float]:
    """一帧小图（rgb24）里清晰纹理块占的比例 `sharp_share`，和平的抠像绿 / 蓝占的比例 `key_screen_share`。

    清晰纹理：12×12 的块里四成以上像素的亮度梯度（左右差 + 上下差）≥ 6。虚化的背景、渐变、纯色都不算。
    """
    R, G, B = rgb[0::3], rgb[1::3], rgb[2::3]
    y = [(77 * r + 150 * g + 29 * b) >> 8 for r, g, b in zip(R, G, B)]
    blk = _TEX_BLOCK
    nbw, nbh = w // blk, h // blk
    if nbw == 0 or nbh == 0:
        return {"sharp_share": 0.0, "key_screen_share": 0.0}
    counts = [0] * (nbw * nbh)
    key = 0
    xmax = min(w - 1, nbw * blk)
    for row in range(1, min(h - 1, nbh * blk)):
        base = row * w
        up = base - w
        dn = base + w
        boff = (row // blk) * nbw
        for x in range(1, xmax):
            i = base + x
            g = abs(y[i + 1] - y[i - 1]) + abs(y[dn + x] - y[up + x])
            if g >= 6:
                counts[boff + x // blk] += 1
            elif g < 3:
                r, gg, b = R[i], G[i], B[i]
                if (gg >= 100 and gg - max(r, b) >= 60) or (b >= 120 and b - max(r, gg) >= 70):
                    key += 1
    need = _TEX_DENSE * blk * blk
    sharp = sum(1 for c in counts if c >= need) / float(len(counts))
    return {"sharp_share": round(sharp, 3), "key_screen_share": round(key / float(w * h), 3)}


def media_texture(media_path: Path, *, width: int, height: int, times: Sequence[Optional[float]],
                  crop_aspect: Optional[str] = None) -> Dict[str, float]:
    """在几个时刻各抽一帧算 `frame_texture`：清晰度取平均，绿幕 / 蓝幕取最大。抽不出帧时返回空字典。"""
    sharp: List[float] = []
    key: List[float] = []
    for t in times:
        got = _grab_rgb(Path(media_path), t, width, height, crop_aspect)
        if not got:
            continue
        st = frame_texture(*got)
        sharp.append(st["sharp_share"])
        key.append(st["key_screen_share"])
    if not sharp:
        return {}
    return {"sharp_share": round(sum(sharp) / len(sharp), 3), "key_screen_share": max(key)}


def inspect_media_file(
    media_path: Path,
    *,
    query: str = "",
    origin: str = "",
    allow_text_in_shot: bool = False,
    crop_aspect: Optional[str] = None,
) -> Dict[str, Any]:
    """Return local metadata + CPU OCR telemetry for a fetched image/video so text-only LLMs can verify relevance."""
    p = Path(media_path)
    if not p.is_file():
        return {"ok": False, "warnings": ["文件不存在"]}
    info = _probe_basic(p)
    w, h, dur = info["width"], info["height"], info["duration_s"]
    aspect = "portrait" if h > w * 1.1 else ("square" if w and h and 0.9 <= w / h <= 1.1 else "landscape")

    ocr_lines: List[str] = []
    texture: Dict[str, float] = {}
    if p.suffix.lower() in _IMG_EXTS:
        ocr_lines = extract_ocr_text(p)
        texture = media_texture(p, width=w, height=h, times=[None], crop_aspect=crop_aspect)
    elif info["has_video"]:
        with tempfile.TemporaryDirectory(prefix="mediar_vis_") as td:
            sample_times = [min(2.0, max(0.3, dur * 0.08))]
            if dur >= 4.0:
                sample_times.append(min(dur * 0.45, max(0.8, dur - 0.4)))
            texture = media_texture(p, width=w, height=h, times=sample_times, crop_aspect=crop_aspect)
            frames: List[Path] = []
            for idx, st in enumerate(sample_times):
                frame_p = Path(td) / f"f{idx}.jpg"
                if _sample_video_frame(p, frame_p, st):
                    frames.append(frame_p)
            if frames:
                ocr_lines = extract_ocr_text(frames)

    ocr_joined = " | ".join(ocr_lines[:10])
    warnings: List[str] = []
    if w and h and min(w, h) < 720:
        warnings.append(f"分辨率偏低（{w}x{h}，短边 < 720px）")
    if origin != "shot" and not allow_text_in_shot:
        if _NOISE_OCR_RE.search(ocr_joined):
            warnings.append(f"画面疑似包含讲座/课程/水印/新闻台等干扰文字（OCR: {ocr_joined[:90]}），建议改用干净无字空镜或网页实拍截图")
        elif len(re.sub(r"\s+", "", ocr_joined)) >= 28 and "chart" not in query.lower() and "screenshot" not in query.lower():
            warnings.append(f"画面内嵌大量外文/横幅文字（OCR: {ocr_joined[:90]}），叠加中文标题易产生视觉冲突")
    if dur > 240.0:
        warnings.append(f"原始素材过长（{dur:.0f}s > 240s），请指定 bg_start_s 或改用短空镜，避免前段片头/主持Intro直接进成片")
    if float(texture.get("key_screen_share") or 0.0) >= _KEY_SCREEN_MAX:
        warnings.append(f"画面里有大块没抠的绿幕 / 蓝幕（约占 {texture['key_screen_share'] * 100:.0f}%），是给人抠像用的半成品")

    out = {
        "width": w,
        "height": h,
        "dims": f"{w}x{h}" if w and h else "unknown",
        "aspect": aspect,
        "duration_s": dur,
        "ocr_text": ocr_lines[:8],
        "warnings": warnings,
        "looks_clean": len(warnings) == 0,
    }
    out.update(texture)
    return out


def compact_contact_sheet_jpg(png_path: Path, *, max_bytes: int = 520_000) -> Path:
    """Create a crisp JPEG version of a large PNG contact sheet (< 520 KB) for safe MCP image transport."""
    png_p = Path(png_path)
    if not png_p.is_file():
        return png_p
    jpg_p = png_p.with_suffix(".jpg")
    jpg_p.unlink(missing_ok=True)
    for q, max_w in ((3, 1920), (5, 1680), (7, 1440), (10, 1280), (15, 960)):
        r = ffmpeg_compat.run(
            [
                "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                "-i", str(png_p),
                "-vf", f"scale='min({max_w},iw)':-2",
                "-q:v", str(q),
                str(jpg_p),
            ],
            capture_output=True,
            text=True,
        )
        if r.returncode == 0 and jpg_p.is_file() and jpg_p.stat().st_size <= max_bytes:
            return jpg_p
    return jpg_p if jpg_p.is_file() else png_p


def scene_media_refs(sc: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Every media path a scene actually renders: bg_media plus FE props (src_media / compare / speakers / clips)."""
    props = sc.get("props") if isinstance(sc.get("props"), dict) else {}
    refs: List[Dict[str, Any]] = []
    if sc.get("bg_media"):
        refs.append({"key": "bg", "raw": sc.get("bg_media"), "start_s": round(float(sc.get("bg_start_s") or 0.0), 1)})
    for k in ("src_media", "aroll_media", "left_media", "compare_media_a", "compare_media_b",
              "speaker_a_media", "speaker_b_media", "pip_media"):
        v = props.get(k)
        if v:
            refs.append({"key": k, "raw": v, "start_s": round(float(props.get("start_s") or 0.0), 1)})
    clips = props.get("clips")
    if isinstance(clips, list):
        for item in clips:
            if isinstance(item, dict):
                v = item.get("media") or item.get("path")
                st = round(float(item.get("start_s", 0.0) or 0.0), 1)
            else:
                v, st = item, 0.0
            if v:
                refs.append({"key": "clips", "raw": v, "start_s": st})
    return refs


def _is_real_video_val(bg: Any) -> bool:
    if not bg:
        return False
    if isinstance(bg, dict):
        if "news" in bg:
            return True
        p = bg.get("path") or bg.get("file")
        return _is_real_video_val(p) if p else False
    s = str(bg).strip().lower().split("?", 1)[0].split("#", 1)[0]
    if not s or s.endswith("_still.mp4"):
        return False
    return Path(s).suffix.lower() in {".mp4", ".mov", ".mkv", ".webm", ".m4v"}


def audit_manifest_media(manifest: Optional[Dict[str, Any]], *, max_ocr_clips: int = 4) -> Dict[str, Any]:
    """Audit manifest scenes for background clip reuse, silent same-slice loops, and noisy embedded OCR text."""
    if not manifest or not isinstance(manifest.get("scenes"), list):
        return {
            "bg_scene_count": 0,
            "unique_bg_count": 0,
            "real_video_scenes": 0,
            "real_video_share": 0.0,
            "duplicate_bg_files": [],
            "duplicate_bg_ratio": 0.0,
            "noisy_bg_clips": [],
            "low_alpha_bg_scenes": [],
        }

    scenes = manifest["scenes"]
    ratio = str(manifest.get("ratio") or "9x16")
    usage: Counter[str] = Counter()
    slice_usage: Counter[tuple[str, float]] = Counter()
    bg_paths: Dict[str, Path] = {}
    low_alpha_scenes: List[str] = []
    long_caption_scenes: List[str] = []
    consecutive_dup_scenes: List[str] = []
    real_video_scenes = 0
    prev_bg_key = ""

    for sc in scenes:
        sid = str(sc.get("id") or "")
        refs = scene_media_refs(sc)
        if sc.get("avatar_media") or any(_is_real_video_val(r["raw"]) for r in refs):
            real_video_scenes += 1
        caps = sc.get("captions")
        if isinstance(caps, list) and caps:
            for c in caps:
                ctext = str((c or {}).get("text") or "").strip()
                if ratio == "9x16" and len(re.sub(r"\s+", "", ctext)) > 18:
                    long_caption_scenes.append(sid)
                    break
        else:
            ctext = str(sc.get("caption") or "").strip()
            if ratio == "9x16" and len(re.sub(r"\s+", "", ctext)) > 18:
                long_caption_scenes.append(sid)

        alpha = sc.get("canvas_alpha")
        min_alpha = 0.50 if str(sc.get("canvas_id") or "") in _DARK_CANVAS_IDS else 0.72
        if alpha is not None and 0.05 < float(alpha) < min_alpha and not sc.get("omit_background"):
            low_alpha_scenes.append(sid)
        if not refs:
            prev_bg_key = ""
            continue
        for r in refs:
            raw = r["raw"]
            if isinstance(raw, dict):
                key = json.dumps(raw, sort_keys=True, ensure_ascii=False)
                p_cand = None
            else:
                p_cand = Path(str(raw)).expanduser()
                key = p_cand.name if p_cand.name else str(raw)
                if p_cand.is_file():
                    bg_paths[key] = p_cand
            if key and key == prev_bg_key:
                consecutive_dup_scenes.append(sid)
            prev_bg_key = key
            usage[key] += 1
            slice_usage[(key, float(r["start_s"]))] += 1

    bg_scenes = sum(usage.values())
    unique_bg = len(usage)
    dups = [k for k, cnt in usage.items() if cnt >= 2]
    exact_slice_dups = [f"{k}@{st}s (x{cnt})" for (k, st), cnt in slice_usage.items() if cnt >= 2]
    dup_ratio = round((bg_scenes - unique_bg) / max(1, bg_scenes), 3) if bg_scenes else 0.0

    noisy_clips: List[Dict[str, Any]] = []
    if _is_macos() and bg_paths:
        for idx, (key, path) in enumerate(bg_paths.items()):
            if idx >= max_ocr_clips:
                break
            insp = inspect_media_file(path)
            if insp.get("warnings"):
                noisy_clips.append({
                    "clip": key,
                    "ocr_text": insp.get("ocr_text", []),
                    "warnings": insp["warnings"],
                })

    real_video_share = round(real_video_scenes / max(1, len(scenes)), 3) if scenes else 0.0
    is_silent_draft = bool(manifest.get("silent"))
    fix_hints: List[str] = []
    if len(scenes) >= 4 and not is_silent_draft and real_video_scenes == 0:
        fix_hints.append("全片 0% 真实动态视频，观感偏纯 PPT；请给口播视频或和口播对得上的实拍片段（plan_video 的 media_inputs）")
    if long_caption_scenes:
        fix_hints.append(f"场景 {long_caption_scenes} 9:16 字幕单条超过 18 字，建议拆分成 6–12 字短句")
    if consecutive_dup_scenes:
        fix_hints.append(f"场景 {consecutive_dup_scenes} 与上一镜连续使用同一背景素材，建议更换底片或留白排版画布")
    if exact_slice_dups:
        fix_hints.append(f"发现完全重复底片切片 {exact_slice_dups}，建议调用 rerender_scene 替换")
    if noisy_clips:
        fix_hints.append(f"发现含干扰文字的背景素材 {[c['clip'] for c in noisy_clips]}，建议改用干净画布或网页实拍")

    return {
        "bg_scene_count": bg_scenes,
        "unique_bg_count": unique_bg,
        "real_video_scenes": real_video_scenes,
        "real_video_share": real_video_share,
        "duplicate_bg_files": dups,
        "exact_slice_duplicates": exact_slice_dups,
        "consecutive_dup_scenes": consecutive_dup_scenes,
        "long_caption_scenes": long_caption_scenes,
        "duplicate_bg_ratio": dup_ratio,
        "noisy_bg_clips": noisy_clips,
        "low_alpha_bg_scenes": low_alpha_scenes,
        "fix_hints": fix_hints,
    }
