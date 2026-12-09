"""Multi-ratio Cover Studio & Anti-Crop/CTR QA Engine for mediar Studio.

Multi-ratio cover rendering & anti-crop QA pipeline:
- Zero Pillow dependency: renders crisp PingFang SC Semibold / SF Pro Display 0-degree typography via Headless Chrome.
- Supports 16:9 (Bilibili/YouTube), 4:3 (auto top-band anti-crop feed card), 3:4 (Xiaohongshu/Douyin), 9:16, 1:1, YouTube 1280x720.
- Writes `<cover>.typography.json` sidecar with exact DOM pixel bounding boxes, face-box occlusion check, overflow check, and bottom-right duration badge check.
- Builds an audit sheet combining rendered ratios + 160px mobile feed legibility preview.
- Integrates 6-platform compliance scanning (no hardcoded personal brand/IP).
"""
from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from studio import CHROME_HTML_RENDERER, TEMPLATES_CLOUD_ROOT, brain_client, ffmpeg_compat
from studio.local_render_server import EphemeralRenderServer

COVER_STAGE_HTML = TEMPLATES_CLOUD_ROOT / "cover" / "cover_stage.html"

COVER_DIMS: Dict[str, Tuple[int, int]] = {
    "16x9": (1920, 1080),
    "4x3": (1440, 1080),
    "3x4": (1080, 1440),
    "9x16": (1080, 1920),
    "1x1": (1080, 1080),
    "youtube": (1280, 720),
}

COVER_MIN_SIZE: Dict[str, Tuple[int, int]] = {
    "16x9": (1280, 720),
    "4x3": (1440, 1080),
    "3x4": (1080, 1440),
    "9x16": (1080, 1920),
    "1x1": (1080, 1080),
    "youtube": (1280, 720),
}

COVER_THEMES = (
    "viral_yellow",
    "finance_dark",
    "studio_light",
    "editorial_paper",
    "cinema_humanities",
)

_TAG_STRIP_RE = re.compile(r"\[(?:y|w|yb|wb|u):([^\]]+)\]")
_COURSE_TONE = (
    "一期看懂", "一次讲透", "带你了解", "一文读懂", "全解析",
    "入门", "零基础", "手把手", "小白必看", "干货",
)
_GUESS_HOOK = ("猜字",)
_CONFLICT_TOKENS = (
    "剩", "失去", "淘汰", "被", "多久", "为什么", "吗", "？", "?",
    "不招", "甩", "还有", "没", "不在", "凭什么", "代价", "颠覆",
    "崩", "亏", "赢", "变", "破局", "洗牌", "改写", "暴跌", "暴涨",
)
_AUDIENCE_TOKENS = ("你", "普通人", "我们", "咱", "每个人", "打工人", "创业者", "开发者")
_SERIES_TAG_RE = re.compile(
    r"第\s*(?:\d+|[一二三四五六七八九十百零两]+)\s*[期集季篇]|EP\s*\.?\s*\d+|Vol\s*\.?\s*\d+|合集|系列",
    re.I,
)
_DESCRIPTIVE_PATS = (
    r"大赛", r"开箱", r"测评", r"评测", r"第\s*\d+\s*期", r"\d+\s*月",
    r"距上次", r"更新", r"VLOG", r"合集", r"上手", r"体验",
)
_VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi"}


def _strip_tags(text: str) -> str:
    return _TAG_STRIP_RE.sub(r"\1", str(text or "")).strip()


def _clen(text: str) -> int:
    return len(re.findall(r"[\u4e00-\u9fffA-Za-z0-9]", _strip_tags(text)))


def _slug(text: str) -> str:
    s = re.sub(r"[^\w\u4e00-\u9fff-]+", "_", _strip_tags(text)).strip("_")
    return s[:40] or "mediar_cover"


def _probe_image_dims(img_path: Path) -> Optional[Tuple[int, int]]:
    try:
        r = ffmpeg_compat.run(
            [
                "ffprobe", "-v", "error", "-select_streams", "v:0",
                "-show_entries", "stream=width,height", "-of", "json", str(img_path),
            ],
            capture_output=True, text=True, check=True,
        )
        streams = json.loads(r.stdout).get("streams") or []
        if streams:
            return int(streams[0]["width"]), int(streams[0]["height"])
    except Exception:
        pass
    return None


def _prepare_bg_image(bg_media: Optional[str], work_dir: Path, frame_s: Optional[float] = None) -> Optional[Path]:
    if not bg_media:
        return None
    p = Path(bg_media).expanduser().resolve()
    if not p.is_file():
        raise FileNotFoundError(f"封面底图/视频不存在：{p}")
    if p.suffix.lower() not in _VIDEO_EXTS:
        return p

    # Extract crisp frame from video
    seek = frame_s
    if seek is None:
        try:
            dur = float(
                ffmpeg_compat.check_output(
                    ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", str(p)]
                ).decode().strip()
            )
            seek = max(0.2, min(dur - 0.2, dur * 0.35))
        except Exception:
            seek = 1.0
    out_png = work_dir / f"bg_frame_{p.stem}.png"
    out_png.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg_compat.run(
        [
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
            "-ss", f"{float(seek):.2f}", "-i", str(p), "-frames:v", "1", str(out_png),
        ],
        check=True,
    )
    return out_png


def _build_cover_audit_sheet(cover_files: Sequence[Path], out_audit: Path) -> Optional[Path]:
    """Compose a visual audit grid: each rendered cover scaled to h=420 + its 160px mobile thumbnail beneath."""
    valid = [Path(p) for p in cover_files if Path(p).is_file()]
    if not valid:
        return None
    out_audit.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="mediar_cover_audit_") as td:
        tdir = Path(td)
        cols: List[Path] = []
        for idx, cp in enumerate(valid):
            dims = _probe_image_dims(cp)
            if not dims:
                continue
            iw, ih = dims
            top_h = 420
            top_w = max(160, int(round(iw * top_h / max(1, ih))))
            top_w += top_w % 2
            col_w = max(240, top_w + 28)
            col_w += col_w % 2
            thumb_w = 160
            thumb_h = max(80, int(round(ih * thumb_w / max(1, iw))))
            thumb_h = min(216, thumb_h)
            thumb_h += thumb_h % 2
            col_png = tdir / f"col_{idx:02d}.png"
            fc = (
                f"[0:v]scale={top_w}:{top_h},pad={col_w}:448:({col_w}-{top_w})/2:14:color=#111827[top];"
                f"[0:v]scale={thumb_w}:{thumb_h},pad={col_w}:236:({col_w}-{thumb_w})/2:(236-{thumb_h})/2:color=#0B1020[thumb];"
                "[top][thumb]vstack=inputs=2"
            )
            r = ffmpeg_compat.run(
                [
                    "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                    "-i", str(cp), "-filter_complex", fc, "-frames:v", "1", str(col_png),
                ],
                capture_output=True, text=True,
            )
            if r.returncode == 0 and col_png.is_file():
                cols.append(col_png)
        if not cols:
            return None
        if len(cols) == 1:
            ffmpeg_compat.run(["cp", str(cols[0]), str(out_audit)], check=True)
            return out_audit
        cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y"]
        for c in cols:
            cmd += ["-i", str(c)]
        cmd += ["-filter_complex", f"hstack=inputs={len(cols)}", "-frames:v", "1", str(out_audit)]
        ffmpeg_compat.run(cmd, check=True)
        return out_audit


def check_cover(
    *,
    theme: str = "",
    hook: str = "",
    extra: Optional[Sequence[str]] = None,
    title: str = "",
    mode: str = "long",
    images: Optional[Sequence[str]] = None,
    series: Optional[str] = None,
    ab_minimal: bool = False,
    banned_terms: Optional[Sequence[str]] = None,
    platforms: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Audit cover copy via Cloud Brain + local rendered cover dimensions & typography sidecars."""
    if not (str(theme).strip() or str(hook).strip() or extra or str(title).strip() or images):
        raise ValueError("缺少参数：请至少提供封面主标题 theme、副标题 hook、视频标题 title 或封面图片 images 之一")
    copy_res = brain_client.check_cover_copy(
        theme=theme,
        hook=hook,
        extra=extra,
        title=title,
        mode=mode,
        series=series,
        ab_minimal=ab_minimal,
        banned_terms=banned_terms,
        platforms=platforms,
    )
    errs: List[str] = list(copy_res.get("fails") or [])
    warns: List[str] = list(copy_res.get("warns") or [])
    blocks = list(copy_res.get("blocks") or [])
    counts = dict(copy_res.get("char_counts") or {})
    total_chars = int(copy_res.get("total_chars") or 0)
    series_tags = list(copy_res.get("series_tags") or [])
    compliance = dict(copy_res.get("compliance") or {"ok": True, "findings": []})

    # Local image file + sidecar `.typography.json` technical QA (ffprobe-based, zero Pillow dependency)
    image_reports: List[Dict[str, Any]] = []
    ratios_found: set[str] = set()
    if images:
        for raw_p in images:
            ip = Path(raw_p).expanduser().resolve()
            if not ip.is_file():
                errs.append(f"封面文件不存在：{ip}")
                continue
            m = re.search(r"_(16x9|4x3|3x4|9x16|1x1|youtube)\.", ip.name, re.I)
            key = m.group(1).lower() if m else ""
            if key:
                ratios_found.add(key)
            else:
                warns.append(f"{ip.name}：文件名未标比例后缀（如 _16x9 / _4x3 / _3x4）")

            dims = _probe_image_dims(ip)
            rep: Dict[str, Any] = {"file": str(ip), "ratio_tag": key or None, "size": list(dims) if dims else None}
            if dims and key in COVER_DIMS:
                w, h = dims
                exp_w, exp_h = COVER_DIMS[key]
                if abs((w / max(1, h)) - (exp_w / exp_h)) > 0.015:
                    errs.append(f"{ip.name}：实际比例 {w}x{h} 与标注 {key} 不符")
                min_w, min_h = COVER_MIN_SIZE[key]
                if w < min_w or h < min_h:
                    warns.append(f"{ip.name}：分辨率 {w}x{h} 低于建议 {min_w}x{min_h}")
                if key == "youtube" and ip.stat().st_size > 2 * 1024 * 1024:
                    errs.append(f"{ip.name}：YouTube 缩略图超过 2MB 限制（当前 {ip.stat().st_size / 1024 / 1024:.2f}MB）")

            sidecar = Path(str(ip) + ".typography.json")
            if sidecar.is_file():
                try:
                    meta = json.loads(sidecar.read_text(encoding="utf-8"))
                    rep["typography"] = meta
                    if abs(float(meta.get("rotation_deg", 0) or 0)) > 0.01 or abs(float(meta.get("skew_deg", 0) or 0)) > 0.01:
                        errs.append(f"{ip.name}：封面文字存在旋转或斜切，规范要求 0° 端正水平排印")
                    if meta.get("face_overlap"):
                        errs.append(f"{ip.name}：文字框与主体/人脸区域 face_box 重叠，请调整行拆或改用 top_band")
                    if meta.get("overflow"):
                        errs.append(f"{ip.name}：文字溢出安全画幅边界，存在切字风险")
                    if meta.get("duration_badge_collision"):
                        warns.append(f"{ip.name}：文字进入右下角平台时长角标区，可能被遮挡")
                    if key == "4x3" and meta.get("layout") not in ("4x3_top_band", "top_band"):
                        warns.append(f"{ip.name}：4:3 未使用顶部深色条版式（4x3_top_band），请人工复核防切字")
                except Exception as exc:
                    warns.append(f"{ip.name}：排版旁路记录读取失败（{exc}）")
            else:
                warns.append(f"{ip.name}：缺少 {sidecar.name} 旁路排版记录，请人工核对字体、0°水平与防压脸")
            image_reports.append(rep)

        need = {"16x9", "4x3", "3x4"} if mode == "long" else {"3x4"}
        missing_ratios = sorted(need - ratios_found)
        if missing_ratios:
            warns.append(f"多平台封面尚缺比例：{missing_ratios}（长视频建议同时出 16x9 / 4x3 / 3x4 各自独立排字）")

    return {
        "ok": len(errs) == 0,
        "mode": mode,
        "blocks": blocks,
        "char_counts": counts,
        "total_chars": total_chars,
        "series_tags": series_tags,
        "fails": errs,
        "warns": warns,
        "images": image_reports,
        "compliance": compliance,
        "ab_reminder": "建议额外准备一张少字/纯高能画面 A/B 对比封面，并在 160px 缩略图下人工目视验收。",
    }


def render_cover_pack(
    *,
    out_dir: Path,
    theme_lines: Sequence[str],
    hook_lines: Sequence[str] = (),
    bg_media: Optional[str] = None,
    bg_media_vertical: Optional[str] = None,
    bg_frame_s: Optional[float] = None,
    ratios: Optional[Sequence[str]] = None,
    mode: str = "long",
    cover_theme: str = "viral_yellow",
    kicker: str = "",
    title: str = "",
    series: Optional[str] = None,
    face_box: Optional[Dict[str, Sequence[float]] | Sequence[float]] = None,
    anchor_x: float = 0.5,
    anchor_y: float = 0.5,
    ab_minimal: bool = False,
    banned_terms: Optional[Sequence[str]] = None,
    platforms: Optional[List[str]] = None,
    strict_face: bool = True,
    file_prefix: Optional[str] = None,
) -> Dict[str, Any]:
    """Render one or multiple ratio-calibrated covers in one Chromium pass + run check_cover + build 160px audit sheet."""
    out_path = Path(out_dir).resolve()
    out_path.mkdir(parents=True, exist_ok=True)
    work_dir = out_path / "_cover_work"
    work_dir.mkdir(parents=True, exist_ok=True)

    # 工具说明里写的是 16:9 这种写法，agent 照着传：冒号、乘号都认成 x
    ratio_list = [str(r).lower().strip().replace(":", "x").replace("×", "x").replace("：", "x")
                  for r in (ratios or (["16x9", "4x3", "3x4"] if mode == "long" else ["3x4"]))]
    for r in ratio_list:
        if r not in COVER_DIMS:
            raise ValueError(f"不支持的封面比例 '{r}'，可选：{sorted(COVER_DIMS)}")
    if cover_theme not in COVER_THEMES:
        cover_theme = "viral_yellow"

    t_lines = [str(x).strip() for x in theme_lines if str(x).strip()]
    h_lines = [str(x).strip() for x in hook_lines if str(x).strip()]
    all_lines = t_lines + h_lines
    stem = _slug(file_prefix or title or (t_lines[0] if t_lines else "cover"))

    bg_main = _prepare_bg_image(bg_media, work_dir, frame_s=bg_frame_s)
    bg_vert = _prepare_bg_image(bg_media_vertical, work_dir, frame_s=bg_frame_s) if bg_media_vertical else bg_main

    jobs: List[Dict[str, Any]] = []
    rendered_paths: List[Path] = []
    meta_paths: List[Path] = []

    cover_bundle = brain_client.fetch_render_bundle("cover")
    with EphemeralRenderServer({"cover": cover_bundle}) as srv:
        shell_url = srv.shell_url("cover")
        for r in ratio_list:
            w, h = COVER_DIMS[r]
            is_vertical = h >= w
            bg_use = bg_vert if (is_vertical and bg_vert is not None) else bg_main
            bg_url = srv.register_media(bg_use) if bg_use else ""

            if r in ("16x9", "youtube"):
                layout = "left"
                spec_lines = {"left_lines": all_lines, "top_lines": [], "bottom_lines": []}
            elif r == "4x3":
                layout = "4x3_top_band"
                # Compact into at most 2 crisp lines in top dark band
                band_lines = [" ".join(t_lines)] if t_lines else []
                if h_lines:
                    band_lines.append(" ".join(h_lines))
                spec_lines = {"left_lines": [], "top_lines": band_lines[:2], "bottom_lines": []}
            else:
                layout = "top_bottom"
                spec_lines = {
                    "left_lines": [],
                    "top_lines": t_lines or all_lines[:1],
                    "bottom_lines": h_lines or all_lines[1:],
                }

            fb_for_ratio = None
            if isinstance(face_box, dict):
                fb_for_ratio = face_box.get(r) or face_box.get("default")
            elif isinstance(face_box, (list, tuple)) and len(face_box) == 4:
                fb_for_ratio = list(face_box)

            img_out = out_path / f"{stem}_{r}.jpg"
            meta_out = Path(str(img_out) + ".typography.json")
            rendered_paths.append(img_out)
            meta_paths.append(meta_out)

            jobs.append({
                "mode": "still",
                "stageShell": shell_url,
                "width": w,
                "height": h,
                "format": "jpeg",
                "quality": 92 if r != "youtube" else 88,
                "outPath": str(img_out),
                "metaOutPath": str(meta_out),
                "templateSpec": {
                    "ratio": r,
                    "width": w,
                    "height": h,
                    "layout": layout,
                    "theme": cover_theme,
                    "bg_url": bg_url,
                    "kicker": kicker,
                    "anchor_x": anchor_x,
                    "anchor_y": anchor_y,
                    "face_box": fb_for_ratio,
                    **spec_lines,
                },
            })

        jobs_file = work_dir / "cover_jobs.json"
        jobs_file.write_text(json.dumps(jobs, ensure_ascii=False, indent=2), encoding="utf-8")
        node_bin = ffmpeg_compat.resolve("node") or "node"
        proc = ffmpeg_compat.run(
            [node_bin, str(CHROME_HTML_RENDERER), "--jobs", str(jobs_file), "--concurrency", "1"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
        if proc.returncode != 0:
            raise RuntimeError(f"封面渲染失败：\n{proc.stderr or proc.stdout}")

    audit_sheet = _build_cover_audit_sheet(rendered_paths, out_path / f"{stem}_cover_audit.png")

    qa = check_cover(
        theme="".join(t_lines),
        hook="".join(h_lines),
        extra=[kicker] if kicker else None,
        title=title,
        mode=mode,
        images=[str(p) for p in rendered_paths],
        series=series,
        ab_minimal=ab_minimal,
        banned_terms=banned_terms,
        platforms=platforms,
    )

    if strict_face and any(
        (rep.get("typography") or {}).get("face_overlap") for rep in qa.get("images") or []
    ):
        qa["ok"] = False

    return {
        "ok": qa["ok"],
        "mode": mode,
        "cover_theme": cover_theme,
        "covers": {r: str(p) for r, p in zip(ratio_list, rendered_paths)},
        "sidecars": {r: str(m) for r, m in zip(ratio_list, meta_paths) if m.is_file()},
        "audit_sheet": str(audit_sheet) if audit_sheet else None,
        "qa": qa,
    }


def render_cover(
    *,
    out_dir: Path,
    ratio: str = "16x9",
    theme_lines: Sequence[str],
    hook_lines: Sequence[str] = (),
    **kwargs: Any,
) -> Dict[str, Any]:
    """Convenience single-ratio wrapper around render_cover_pack."""
    return render_cover_pack(
        out_dir=out_dir,
        theme_lines=theme_lines,
        hook_lines=hook_lines,
        ratios=[ratio],
        **kwargs,
    )
