"""客户端本地音画指标采集与审片拼图执行器（评分准则、去 AI 味与六平台合规大脑位于云端 `cloud/brain/qa/`）。"""
from __future__ import annotations

import json
import math
import re
import shutil
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional

from studio import brain_client, ffmpeg_compat
from studio.audio.audio_mix import measure_loudness
from studio.qa.visual_audit import (
    audit_manifest_media,
    compact_contact_sheet_jpg,
    sample_video_ocr_lines,
)


def check_platform_compliance(
    *,
    script_text: Optional[str] = None,
    project_dir: Optional[Path] = None,
    video_path: Optional[Path] = None,
    platforms: Optional[List[str]] = None,
    ocr_frames: bool = False,
    sample_interval_s: float = 4.0,
) -> Dict[str, Any]:
    text = script_text
    if text is None and project_dir:
        sp = Path(project_dir) / "script.md"
        if sp.is_file():
            text = sp.read_text(encoding="utf-8")
    ocr_lines: List[str] = []
    if ocr_frames and video_path and Path(video_path).is_file():
        # 画面 OCR 只在客户端本机做（Apple Vision），上传到云端的只有识别出来的文字，不是 MP4 文件
        ocr_lines = sample_video_ocr_lines(Path(video_path), sample_interval_s=sample_interval_s)
    res = brain_client.check_compliance(script_text=text or "", platforms=platforms, ocr_lines=ocr_lines or None)
    if ocr_frames:
        res["ocr_scan"] = {
            "ran": bool(ocr_lines),
            "frames_or_lines": len(ocr_lines),
            "skipped": not ocr_lines,
            "reason": "" if ocr_lines else "本机没有可用的画面文字识别（或成片没有可抽帧的画面）",
        }
    return res


def check_script_text(
    script_text: str,
    *,
    minutes: Optional[float] = None,
    pace: str = "A",
    check_compliance: bool = True,
    platforms: Optional[List[str]] = None,
    titles: Optional[List[str]] = None,
    cover_lines: Optional[List[str]] = None,
    names: Optional[List[Any]] = None,
) -> Dict[str, Any]:
    return brain_client.check_script(
        script_text,
        minutes=minutes,
        pace=pace,
        check_compliance=check_compliance,
        platforms=platforms,
        titles=titles,
        cover_lines=cover_lines,
        names=names,
    )


def _ffprobe_json(video_path: Path) -> Dict[str, Any]:
    r = ffmpeg_compat.run(
        ["ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", str(video_path)],
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(r.stdout)


def _measure_scene_lumas(video_path: Path, timestamps: List[float], *, border_only: bool = False) -> Dict[str, Any]:
    """Sample per-scene mean grayscale luma (0..255) locally to detect bright↔dark world flash cuts (G3).

    When ``border_only=True`` (used for multi-act FE studio stages that display dark UI screenshots inside a light studio frame),
    measures the outer 15% stage border ring so a dark product screenshot card inside a white cyclorama isn't misread as a dark-world cut.
    """
    if not timestamps:
        return {}
    lumas: List[float] = []
    idx_of: List[int] = []  # 每个量到的亮度是第几个取样点（取不到的点跳过，序号不挪）
    W_S, H_S = 64, 36
    for k_t, t in enumerate(timestamps):
        try:
            r = ffmpeg_compat.run(
                [
                    "ffmpeg", "-hide_banner", "-loglevel", "error",
                    "-ss", f"{max(0.0, float(t)):.3f}", "-i", str(video_path),
                    "-frames:v", "1", "-vf", f"scale={W_S}:{H_S},format=gray",
                    "-f", "rawvideo", "-",
                ],
                capture_output=True,
                timeout=15,
            )
            raw = r.stdout or b""
            if r.returncode == 0 and len(raw) == W_S * H_S:
                if border_only:
                    mx, my = int(W_S * 0.16), int(H_S * 0.16)
                    ring = [
                        raw[yy * W_S + xx]
                        for yy in range(H_S)
                        for xx in range(W_S)
                        if xx < mx or xx >= W_S - mx or yy < my or yy >= H_S - my
                    ]
                    lumas.append(round(sum(ring) / max(1, len(ring)), 1))
                else:
                    lumas.append(round(sum(raw) / len(raw), 1))
                idx_of.append(k_t)
            elif r.returncode == 0 and raw:
                lumas.append(round(sum(raw) / len(raw), 1))
                idx_of.append(k_t)
        except Exception:
            continue
    if not lumas:
        return {}
    sorted_l = sorted(lumas)
    mid = len(sorted_l) // 2
    luma_med = round((sorted_l[mid - 1] + sorted_l[mid]) / 2.0, 1) if len(sorted_l) % 2 == 0 else sorted_l[mid]
    diffs = [round(abs(lumas[i + 1] - lumas[i]), 1) for i in range(len(lumas) - 1)]
    jump_pairs = [
        [idx_of[i] + 1, idx_of[i + 1] + 1, d]
        for i, d in enumerate(diffs)
        if d >= 95.0
    ]
    return {
        "scene_lumas": lumas,
        "luma_median": luma_med,
        "luma_range": round(max(lumas) - min(lumas), 1),
        "max_adjacent_luma_jump": max(diffs, default=0.0),
        "jump_pairs": jump_pairs,
    }


def _measure_static_ratio(video_path: Path, sample_fps: float = 2.0) -> Dict[str, Any]:
    """使用本地 ffmpeg freezedetect 统计静止片段（视频不出本机）。"""
    r = ffmpeg_compat.run(
        [
            "ffmpeg", "-hide_banner", "-nostats",
            "-i", str(video_path),
            "-vf", f"fps={sample_fps},freezedetect=n=-50dB:d=0.6",
            "-an", "-f", "null", "-",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    txt = r.stderr or ""
    durs = [float(x) for x in re.findall(r"freeze_duration:\s*(\d+(?:\.\d+)?)", txt)]
    # 一直停到片尾的那段 freezedetect 只报 freeze_start、不报时长：按片长补上
    starts = [float(x) for x in re.findall(r"freeze_start:\s*(\d+(?:\.\d+)?)", txt)]
    ends = re.findall(r"freeze_end:\s*\d", txt)
    if len(starts) > len(ends):
        m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", txt)
        if m:
            total = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
            durs.append(max(0.0, total - starts[-1]))
    total_freeze_s = sum(durs)
    max_freeze_s = max(durs, default=0.0)
    return {
        "freeze_segments": len(durs),
        "total_freeze_s": round(total_freeze_s, 2),
        "max_freeze_s": round(max_freeze_s, 2),
    }


def build_contact_sheet(
    video_path: Path,
    out_png: Path,
    timestamps: List[float],
    labels: Optional[List[str]] = None,
    thumb_w: int = 960,
) -> Path:
    """在本地用 ffmpeg 抽帧拼出带时间码与事件标签的高清审片九宫格（视频不出本机，强制刷新不复用旧缓存）。"""
    video_path = Path(video_path).resolve()
    out_png = Path(out_png).resolve()
    out_png.parent.mkdir(parents=True, exist_ok=True)
    out_png.unlink(missing_ok=True)
    out_png.with_suffix(".jpg").unlink(missing_ok=True)

    ts = timestamps[:9] if timestamps else [0.5]
    n = len(ts)
    cols = 3 if n >= 5 else (2 if n >= 2 else 1)
    rows = math.ceil(n / cols)

    with tempfile.TemporaryDirectory(prefix="mediar_grid_") as td:
        tdir = Path(td)
        thumbs: List[Path] = []
        for idx, t in enumerate(ts):
            tp = tdir / f"f_{idx:02d}.png"
            lbl = (labels[idx] if labels and idx < len(labels) else f"{t:.1f}s")
            safe_lbl = re.sub(r"[':\\]", " ", f"#{idx + 1} {t:.1f}s {lbl}")[:40]
            vf = (
                f"scale={thumb_w}:-2:flags=lanczos,"
                f"drawbox=x=0:y=0:w=iw:h=34:color=black@0.68:t=fill"
            )
            cmd_dt = [
                "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                "-ss", f"{max(0.0, t):.3f}", "-i", str(video_path),
                "-frames:v", "1",
                "-vf", vf + f",drawtext=text='{safe_lbl}':x=12:y=9:fontsize=18:fontcolor=white",
                str(tp),
            ]
            r = ffmpeg_compat.run(cmd_dt, capture_output=True)
            if r.returncode != 0 or not tp.is_file():
                ffmpeg_compat.run(
                    [
                        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                        "-ss", f"{max(0.0, t):.3f}", "-i", str(video_path),
                        "-frames:v", "1",
                        "-vf", f"scale={thumb_w}:-2:flags=lanczos",
                        str(tp),
                    ],
                    check=True,
                )
            thumbs.append(tp)

        pad_n = cols * rows - len(thumbs)
        if pad_n > 0 and thumbs:
            blank = tdir / "blank.png"
            ffmpeg_compat.run(
                [
                    "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                    "-i", str(thumbs[-1]),
                    "-vf", "geq=r=20:g=20:b=22",
                    "-frames:v", "1",
                    str(blank),
                ],
                capture_output=True,
            )
            pad_src = blank if blank.is_file() else thumbs[-1]
            for _ in range(pad_n):
                thumbs.append(pad_src)

        if len(thumbs) == 1:
            shutil.copyfile(thumbs[0], out_png)
            return out_png
        inputs: List[str] = []
        for tp in thumbs:
            inputs += ["-i", str(tp)]
        stack_in = "".join(f"[{i}:v]" for i in range(len(thumbs)))
        layout_parts: List[str] = []
        for idx in range(len(thumbs)):
            r_i, c_i = divmod(idx, cols)
            x_expr = "0" if c_i == 0 else "+".join(f"w{c}" for c in range(c_i))
            y_expr = "0" if r_i == 0 else "+".join(f"h{r * cols}" for r in range(r_i))
            layout_parts.append(f"{x_expr}_{y_expr}")
        fc = f"{stack_in}xstack=inputs={len(thumbs)}:layout={'|'.join(layout_parts)}:fill=0x111111[grid]"
        ffmpeg_compat.run(
            ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", *inputs, "-filter_complex", fc, "-map", "[grid]", str(out_png)],
            check=True,
        )
    return out_png


def review_video(
    video_path: Path,
    *,
    manifest_path: Optional[Path] = None,
    out_grid: Optional[Path] = None,
    ocr_frames: bool = False,
) -> Dict[str, Any]:
    """本地提取技术指标与审片拼图，交由云端大脑执行完播与审美综合评分。"""
    vp = Path(video_path).resolve()
    if not vp.is_file():
        raise FileNotFoundError(f"视频文件不存在：{vp}")

    probe = _ffprobe_json(vp)
    v_streams = [s for s in probe.get("streams", []) if s.get("codec_type") == "video"]
    a_streams = [s for s in probe.get("streams", []) if s.get("codec_type") == "audio"]
    if not v_streams:
        raise RuntimeError(f"文件没有视频轨：{vp}")

    vs = v_streams[0]
    width = int(vs.get("width", 0))
    height = int(vs.get("height", 0))
    dur = float(probe.get("format", {}).get("duration") or vs.get("duration") or 0.0)
    has_audio = len(a_streams) > 0

    manifest: Optional[Dict[str, Any]] = None
    mp = Path(manifest_path) if manifest_path else (vp.parent / "studio_manifest.json")
    if mp.is_file():
        try:
            manifest = json.loads(mp.read_text(encoding="utf-8"))
        except Exception:
            manifest = None

    loudness = measure_loudness(vp) if has_audio else None
    motion = _measure_static_ratio(vp)

    timestamps: List[float] = []
    labels: List[str] = []
    if manifest and isinstance(manifest.get("scenes"), list) and manifest["scenes"]:
        scenes = manifest["scenes"]
        # When scene count is small (1-3 scenes in word_director), expand internal events/boards so contact sheet shows 6-9 rich key moments!
        internal_pts: List[tuple[float, str]] = []
        if len(scenes) < 5 and dur >= 5.0:
            for s in scenes:
                st0 = float(s.get("timeline_start_s", 0.0))
                sd = float(s.get("duration_s", dur))
                sid = str(s.get("id") or "s01")
                tid_short = str(s.get("template_id") or "")[:5]
                p_s = s.get("props") or {}
                items = (
                    list(p_s.get("events") or [])
                    + list(p_s.get("boards") or [])
                    + list(p_s.get("zoom_events") or [])
                    + list(p_s.get("workout_steps") or [])
                )
                items = [it for it in items if isinstance(it, dict) and it.get("t0") is not None]
                items.sort(key=lambda x: float(x.get("t0", 0.0)))
                for it in items:
                    it0 = float(it.get("t0", 0.0))
                    it1 = float(it.get("t1", min(sd, it0 + 2.5)))
                    mid = st0 + min(sd - 0.12, max(0.15, it0 + min(0.85, max(0.25, (it1 - it0) * 0.45))))
                    kind_lbl = str(it.get("type") or it.get("layout") or it.get("step_label") or tid_short)[:16]
                    internal_pts.append((round(min(max(0.1, dur - 0.15), mid), 2), f"{sid} {kind_lbl}"))
        if len(internal_pts) >= 4:
            picks = internal_pts
            if len(picks) > 9:
                idxs = sorted({round(i * (len(picks) - 1) / 8) for i in range(9)})
                picks = [picks[i] for i in idxs]
            timestamps = [t for t, _ in picks]
            labels = [lbl for _, lbl in picks]
        elif len(scenes) == 1 and dur >= 6.0:
            tid_short = str(scenes[0].get("template_id") or "s01")[:16]
            n_grid = 9 if dur >= 36.0 else 6
            for i in range(n_grid):
                t = (i + 0.5) * dur / n_grid
                timestamps.append(round(min(max(0.1, t), max(0.1, dur - 0.15)), 2))
                labels.append(f"#{i + 1} {tid_short}")
        else:
            sampled = scenes
            if len(scenes) > 9:
                idxs = sorted({round(i * (len(scenes) - 1) / 8) for i in range(9)})
                sampled = [scenes[i] for i in idxs]
            for s in sampled:
                t0 = float(s.get("timeline_start_s", 0.0))
                sd = float(s.get("duration_s", 3.0))
                sample_t = min(max(0.1, dur - 0.15), t0 + sd * 0.68)
                timestamps.append(round(sample_t, 2))
                labels.append(str(s.get("template_id") or s.get("id") or "")[:18])
    else:
        count = min(9, max(4, int(round(dur / 4.5)))) if dur >= 8.0 else 3
        for i in range(count):
            t = (i + 0.5) * dur / count
            timestamps.append(round(min(max(0.1, t), max(0.1, dur - 0.1)), 2))
            labels.append(f"S{i + 1}")

    grid_path = Path(out_grid) if out_grid else (vp.parent / f"{vp.stem}_review_grid.png")
    build_contact_sheet(vp, grid_path, timestamps, labels)
    grid_jpg = compact_contact_sheet_jpg(grid_path)
    media_audit = audit_manifest_media(manifest)
    all_fe_scenes = bool(
        manifest and isinstance(manifest.get("scenes"), list) and manifest["scenes"]
        and all(str(s.get("template_id") or "").startswith("FE_") for s in manifest["scenes"])
    )
    luma_ts = (
        [round(min(max(0.1, dur - 0.15), float(s.get("timeline_start_s", 0.0)) + float(s.get("duration_s", 2.0)) * 0.5), 2)
         for s in (manifest["scenes"] if (manifest and isinstance(manifest.get("scenes"), list) and len(manifest["scenes"]) >= 2) else [])]
        or timestamps
    )
    visual_continuity = _measure_scene_lumas(vp, luma_ts, border_only=all_fe_scenes)

    size_mb = round(vp.stat().st_size / (1024 * 1024), 2) if vp.is_file() else 0.0
    probe_info = {
        "video": str(vp),
        "width": width,
        "height": height,
        "duration_s": round(dur, 2),
        "has_audio": has_audio,
        "size_mb": size_mb,
        "loudness": loudness,
        "motion": motion,
        "media_audit": media_audit,
        "visual_continuity": visual_continuity,
        "contact_sheet": str(grid_path),
        "contact_sheet_jpg": str(grid_jpg),
    }
    res = brain_client.score_video_review(probe_info, manifest=manifest)
    if ocr_frames:
        # 画面 OCR 合规：本机抽帧识别，只把识别出的文字送云端按六平台规则查（台标 / 股票代码 / 图库水印）
        platform = str((manifest or {}).get("platform") or ("douyin" if height > width else "bilibili"))
        comp = check_platform_compliance(video_path=vp, ocr_frames=True, platforms=[platform] if platform else None)
        res["ocr_compliance"] = comp
        fails_ocr = [f for f in (comp.get("findings") or []) if f.get("level") == "FAIL"]
        if fails_ocr:
            res["ok"] = False
            res.setdefault("fails", []).extend(
                f"[{f.get('code')}] {f.get('summary')}" for f in fails_ocr
            )
            grade = res.get("quality_score", {}).get("grade")
            if grade in ("S", "A", "B"):
                res["quality_score"]["grade"] = "C"
    if grid_jpg.is_file():
        res.setdefault("contact_sheet_jpg", str(grid_jpg))
    return res
