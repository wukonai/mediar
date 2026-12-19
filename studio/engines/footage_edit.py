"""逐词导演原语的本机渲染（`studio/engines/footage_edit.py`）。

plan_video 排好的一条规格只有一个场景，template_id 是 FE_12–FE_21 之一：口播 / 配音 / 录屏 / 双机位这些
真素材由 ffmpeg 剪成底片，字、证据窗、数据卡、字幕由无头 Chrome 画成透明层（`footage_hud.html`，按单次任务从云端取），
两层合成一条 1080p 片段。另留口播紧剪要用的静音检测（`prepare_user_footage` 用）。
"""
from __future__ import annotations

import json
import os
import re
import shutil
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from studio import CHROME_HTML_RENDERER, TEMPLATES_CLOUD_ROOT, brain_client, clip_focus, ffmpeg_compat
from studio.engines import clip_guard
from studio.color.presets import COLOR_GRADES
from studio.local_render_server import EphemeralRenderServer
from studio.runtime import require_fe_primitives_enabled

FOOTAGE_HUD_HTML = TEMPLATES_CLOUD_ROOT / "engine_fe" / "footage_hud.html"
_IMG_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}


def _detect_silences(video_path: Path, noise_db: float = -32.0, min_dur_s: float = 0.22) -> List[Tuple[float, float]]:
    r = ffmpeg_compat.run(
        [
            "ffmpeg", "-hide_banner", "-nostats",
            "-i", str(video_path),
            "-af", f"silencedetect=noise={noise_db}dB:d={min_dur_s:.3f}",
            "-vn", "-f", "null", "-",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    txt = r.stderr or ""
    starts = [float(x) for x in re.findall(r"silence_start:\s*(\d+(?:\.\d+)?)", txt)]
    ends = [float(x) for x in re.findall(r"silence_end:\s*(\d+(?:\.\d+)?)", txt)]
    out: List[Tuple[float, float]] = []
    for i, st in enumerate(starts):
        en = ends[i] if i < len(ends) else st + min_dur_s
        if en > st:
            out.append((st, en))
    return out


def _build_kept_speech_segments(
    total_dur: float,
    silences: List[Tuple[float, float]],
    *,
    keep_pad_s: float = 0.055,
    min_seg_s: float = 0.45,
) -> List[Tuple[float, float]]:
    """Turn detected long pauses into tight-cut kept intervals (~110ms residual breathing gap)."""
    if not silences:
        return [(0.0, total_dur)]
    segs: List[Tuple[float, float]] = []
    cur = 0.0
    for st, en in silences:
        seg_end = min(total_dur, st + keep_pad_s)
        if seg_end - cur >= min_seg_s:
            segs.append((round(cur, 3), round(seg_end, 3)))
        cur = max(seg_end, en - keep_pad_s)
    if total_dur - cur >= min_seg_s:
        segs.append((round(cur, 3), round(total_dur, 3)))
    return segs or [(0.0, total_dur)]


def _n_frames(dur: float, fps: int) -> int:
    """按帧率取整到帧：四舍五入（half-up），与 chrome_html_renderer.mjs 的 Math.round 一致；Python 的 round 是银行家舍入。"""
    return max(1, int(float(dur) * fps + 0.5))


LOOP_XFADE_S = 0.5  # 素材比要用的这段短、得从头再放时，接缝处叠化多久
LOOP_HOLD_S = 0.25  # 素材只比要用的短这么多以内：定住最后一帧补齐，不从头再放（不然最后半秒叠化回开头）


def _seek(t: float, fps: int) -> str:
    """入点 ``-ss``：往前让四分之一帧。写成毫秒时 38/30 = 1.2666… 会写成 1.267，正好落在第 38 帧之后，
    出来的第一帧成了第 39 帧（切点那一帧和前一段重复 / 口型晚一帧）。"""
    return f"{max(0.0, float(t) - 0.25 / max(1, fps)):.6f}"


def _looped_source(src: Path, start_s: float, need_s: float, work: Path, name: str, fps: int) -> Tuple[Path, float]:
    """素材（从 ``start_s`` 起）放不满 ``need_s`` 秒时，做一条首尾叠化接起来的加长版，返回 ``(新素材, 新入点)``。

    ``-stream_loop`` 直接从头再放，接缝那一帧画面硬跳（走过去的人瞬移回原地、日落亮回白天）。
    做成叠化后接缝是一次柔和的交叉淡化；够长的素材、短到没法做接缝的素材（< 1.5 秒）都不动。
    """
    total = clip_guard.source_duration(src)
    if not total:
        return src, start_s
    avail = total - max(0.0, start_s)
    if avail <= 0.05:
        return src, start_s
    if avail >= need_s - LOOP_HOLD_S:
        # 只差几帧（录好的口播和场景一样长时最常见）：不从头再放，由调用方定住最后一帧
        return src, start_s
    # 短素材（< 1.5 秒）也走叠化：以前放行回 -stream_loop，接缝处画面硬跳
    x = min(LOOP_XFADE_S, avail / 4.0)
    # 每接一段净增 avail - x 秒；按需算段数，不封顶（封顶 8 段时短素材被静默截短）
    n = max(2, int(-(-(need_s - x) // max(0.05, avail - x))) + 1)
    n = min(n, 240)
    labels = "".join(f"[s{i}]" for i in range(n))
    fc = [f"[0:v]trim=start={max(0.0, start_s):.3f}:end={total:.3f},setpts=PTS-STARTPTS,fps={fps},format=yuv420p,split={n}{labels}"]
    length, prev = avail, "s0"
    for i in range(1, n):
        cur = f"x{i}"
        fc.append(f"[{prev}][s{i}]xfade=transition=fade:duration={x:.3f}:offset={length - x:.3f}[{cur}]")
        length += avail - x
        prev = cur
    out = work / f"{name}_looped.mp4"
    ffmpeg_compat.run(
        ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(src), "-filter_complex", ";".join(fc), "-map", f"[{prev}]",
         "-an", "-c:v", "libx264", "-crf", "14", "-preset", "veryfast", "-pix_fmt", "yuv420p", str(out)],
        check=True,
    )
    return out, 0.0


def _prepare_clean_clip(
    src_path: Path,
    out_path: Path,
    *,
    width: int,
    height: int,
    duration_s: float,
    start_s: float = 0.0,
    fps: int = 30,
    grade_id: str = "documentary_dark",
    push_pct_per_s: float = 1.6,
    scale_factor: float = 1.0,
    focus_xy: Tuple[float, float] = (0.5, 0.45),
    vignette: bool = True,
    exact_frames: Optional[int] = None,
    subject_framing: bool = False,
) -> Path:
    """Normalize any real HD video or photo into exact WxH @ fps with optional punch-in crop & smooth push.

    ``subject_framing``：源片和目标画幅比例不同时，多出来的那一边不取正中，按这一段素材自己的画面找主体
    （``studio.clip_focus``，只在镜头稳、动的东西集中在一处、比正中明显更好时才离开正中；没把握照 ``focus_xy`` 走）。

    ``exact_frames``：这一段要正好这么多帧（要一段段拼起来、切点得落在计划的那一帧上的调用方给它）。
    只按秒截（``-t`` 写到毫秒）时，帧数除以帧率不是整毫秒的段会多出一帧（20 帧 = 0.6667 秒写成 0.667），
    拼起来以后后面每一段都晚一帧，段越多晚得越多。
    """
    src = Path(src_path).resolve()
    out = Path(out_path).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    is_img = src.suffix.lower() in _IMG_EXTS
    g = None if grade_id == "none" else (COLOR_GRADES.get(grade_id) or COLOR_GRADES["documentary_dark"])
    frames = max(1, int(exact_frames)) if exact_frames is not None else _n_frames(duration_s, fps)
    hold_tail = False
    if not is_img:
        src_orig = src
        src, start_s = _looped_source(src, start_s, frames / fps, out.parent, out.stem, fps)
        was_looped = src != src_orig
        total_src = clip_guard.source_duration(src)
        # 素材只差最后几帧：定住最后一帧，不让 -stream_loop 从头再放（接缝那一帧跳回开头）。
        # 已经做过叠化循环的素材不再定住：循环段数到顶仍不够长时继续 -stream_loop 接上，不把后半冻住
        hold_tail = (not was_looped) and bool(total_src) and (total_src - max(0.0, start_s)) < frames / fps + 0.05
        hold_need = max(0.05, frames / fps - (total_src - max(0.0, start_s)) + 0.1) if hold_tail else 0.0
    fx, fy = max(0.15, min(0.85, focus_xy[0])), max(0.15, min(0.85, focus_xy[1]))
    subject: Optional[Dict[str, Any]] = None
    if subject_framing and not is_img:
        found = clip_focus.find_subject(src, start_s=start_s, dur_s=frames / fps, out_aspect=width / height)
        if found and found.get("clear"):
            subject = found

    # Base scale incorporates punch-in scale_factor + smooth push headroom
    extra_push = min(0.14, abs(push_pct_per_s) / 100.0 * duration_s)
    total_zoom = max(1.0, scale_factor) * (1.0 + extra_push)
    sw = int(round(width * total_zoom / 2)) * 2
    sh = int(round(height * total_zoom / 2)) * 2
    base_w = int(round(width * max(1.0, scale_factor) / 2)) * 2
    base_h = int(round(height * max(1.0, scale_factor) / 2)) * 2

    parts = [
        # 按帧数截的段从第 0 帧起就要有画面：入点落在源片两帧之间时，补上开头那一帧
        f"fps={fps}:start_time=0" if exact_frames is not None else f"fps={fps}",
        *([f"tpad=stop_mode=clone:stop_duration={hold_need:.2f}"] if hold_tail else []),
        f"scale={sw}:{sh}:force_original_aspect_ratio=increase",
        # 源片和目标画幅比例不同时，多出来的那一边按 focus_xy 取（不再一律取正中：竖屏口播塞进横窗时正中是下巴）
        f"crop={sw}:{sh}:x='(iw-{sw})*{fx:.3f}':y='(ih-{sh})*{fy:.3f}'",
    ]
    if subject is not None:
        # 主体在源画面里的位置换算成放大后的像素，把主体放到裁出来的窗口中间（贴着边时夹在画面里）；
        # 后面的推拉 / 最后一刀裁剪要围着主体在窗口里的位置，不再是 focus_xy
        iw0, ih0 = subject["src_size"]
        zoom = max(sw / iw0, sh / ih0)
        full_w, full_h = iw0 * zoom, ih0 * zoom
        if subject["axis"] == "x":
            sx = subject["x"]
            x0 = max(0.0, min(full_w - sw, sx * full_w - sw / 2))
            parts[-1] = f"crop={sw}:{sh}:x='max(0,min(iw-{sw},iw*{sx:.4f}-{sw}/2))':y='(ih-{sh})*{fy:.3f}'"
            fx = max(0.0, min(1.0, (sx * full_w - x0) / sw))
        else:
            sy = subject["y"]
            y0 = max(0.0, min(full_h - sh, sy * full_h - sh / 2))
            parts[-1] = f"crop={sw}:{sh}:x='(iw-{sw})*{fx:.3f}':y='max(0,min(ih-{sh},ih*{sy:.4f}-{sh}/2))'"
            fy = max(0.0, min(1.0, (sy * full_h - y0) / sh))
    if extra_push > 0.005:
        # 推拉要逐帧变取景：crop 的宽高只在开头算一次（写成随帧数变的式子也不动），按帧缩放窗口见 ffmpeg_compat
        full, tight = "1", f"{sw / width:.6f}"
        parts.append(ffmpeg_compat.push_zoom_filter(
            width=width, height=height, fps=fps, frames=frames,
            start_zoom=full if push_pct_per_s >= 0 else tight, end_zoom=tight if push_pct_per_s >= 0 else full, fx=fx, fy=fy,
        ))
    else:
        cx = f"round(max(0,min(iw-{width},iw*{fx:.3f}-{width}/2)))"
        cy = f"round(max(0,min(ih-{height},ih*{fy:.3f}-{height}/2)))"
        parts.append(f"crop=w={width}:h={height}:x='{cx}':y='{cy}'")

    parts.append(f"scale={width}:{height}:flags=lanczos")
    parts.append("setsar=1")
    if g is not None:
        parts.append(g["grade"])
        if vignette:
            parts.append(g["vignette"])
    parts.append("format=yuv420p")

    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error"]
    if is_img:
        cmd += ["-loop", "1", "-framerate", str(fps), "-i", str(src)]
    else:
        cmd += [*([] if hold_tail else ["-stream_loop", "-1"]), "-ss", _seek(start_s, fps), "-i", str(src)]
    cmd += [
        # 一律按帧数截：-t 写毫秒会在 30 fps 下把很多时长四舍五入多出 1 帧
        "-frames:v", str(frames),
        "-vf", ",".join(parts),
        "-an",
        "-c:v", "libx264", "-crf", "17", "-preset", "veryfast",
        "-pix_fmt", "yuv420p", "-colorspace", "bt709",
        str(out),
    ]
    ffmpeg_compat.run(cmd, check=True)
    return out


def _fe12_segments(p: Dict[str, Any], dur: float, fps: int) -> List[Dict[str, Any]]:
    """FE_12 的镜头表 → 一段一段的出片指令（起止都落在帧上，口型才不会一段段漂）。

    新规格给 ``shots``（每个镜头自己的景别 ``scale``、取景中心 ``focus_xy``、推拉 ``push``）和可选的
    ``cutaways``（这一段整屏换成别的片段，声音不断）；旧规格只有 ``cut_times_s``，隔一个镜头推一档。
    """
    def snap(t: float) -> float:
        return int(max(0.0, min(dur, float(t))) * fps + 0.5) / fps

    presenter_x = float(p.get("presenter_x") or 0.5)
    rows: List[Dict[str, Any]] = []
    shots = sorted((s for s in (p.get("shots") or []) if isinstance(s, dict)), key=lambda s: float(s.get("t0", 0.0)))
    if shots:
        for k, sh in enumerate(shots):
            t0 = 0.0 if k == 0 else snap(sh.get("t0", 0.0))
            if rows and t0 - rows[-1]["t0"] < 0.3:
                # 两刀挨得太近：后一刀不要。后一刀是换版式（主讲缩成圆窗）的例外：留它，前一刀让掉
                if sh.get("layout") != "pip" or rows[-1].get("pip"):
                    continue
                t0 = rows.pop()["t0"] if len(rows) == 1 else t0
                if rows and t0 - rows[-1]["t0"] < 0.3:
                    rows.pop()
            fxy = sh.get("focus_xy") or (0.5, 0.42)
            row = {
                "t0": t0,
                "scale": max(1.0, float(sh.get("scale") or 1.0)),
                "focus": (float(fxy[0]) + (presenter_x - 0.5), float(fxy[1])),
                "push": float(sh.get("push") or 0.0),
            }
            pip = sh.get("pip") if sh.get("layout") == "pip" else None
            if isinstance(pip, dict) and all(isinstance(pip.get(k), (int, float)) for k in ("x", "y", "d")):
                row["pip"] = {k: float(pip[k]) for k in ("x", "y", "d")}
                row["backdrop"] = dict(sh.get("backdrop") or {})
                row["push"] = 0.0
            rows.append(row)
    else:
        punch = float(p.get("punch_scale") or 1.08)
        cuts = sorted({snap(t) for t in (p.get("cut_times_s") or []) if 0.0 < float(t) < dur - 0.5})
        for k, t0 in enumerate([0.0, *cuts]):
            rows.append({"t0": t0, "scale": punch if k % 2 == 1 else 1.0, "focus": (0.5, 0.42), "push": 0.45 if k % 2 == 0 else 0.0})
    if rows and dur - rows[-1]["t0"] < 0.3 and len(rows) > 1:
        rows.pop()

    cutaways = []
    for c in sorted((c for c in (p.get("cutaways") or []) if isinstance(c, dict) and c.get("src")), key=lambda c: float(c.get("t0", 0.0))):
        c0, c1 = snap(c.get("t0", 0.0)), snap(c.get("t1", dur))
        if cutaways:
            c0 = max(c0, cutaways[-1]["t1"])
        if c1 - c0 >= 0.3 and Path(str(c["src"])).expanduser().is_file():
            cutaways.append({"t0": c0, "t1": c1, "src": str(c["src"]), "start_s": float(c.get("start_s") or 0.0)})

    edges = sorted({0.0, snap(dur), *(r["t0"] for r in rows), *(c["t0"] for c in cutaways), *(c["t1"] for c in cutaways)})
    segs: List[Dict[str, Any]] = []
    for a, b in zip(edges[:-1], edges[1:]):
        n_frames = max(1, int((b - a) * fps + 0.5))      # 起止都在帧上，这就是这一段的帧数；出片按它截，不按秒
        if n_frames < 1:
            continue
        cut = next((c for c in cutaways if c["t0"] <= a < c["t1"]), None)
        if cut is not None:
            segs.append({"t0": a, "t1": b, "frames": n_frames, "cutaway": cut["src"], "start_s": cut["start_s"] + (a - cut["t0"]),
                         "scale": 1.0, "focus": (0.5, 0.45), "push": 0.0})
            continue
        shot = next((r for r in reversed(rows) if r["t0"] <= a + 1e-6), rows[0])
        seg = {"t0": a, "t1": b, "frames": n_frames, "start_s": a, "scale": shot["scale"], "focus": shot["focus"], "push": shot["push"]}
        if shot.get("pip"):
            seg["pip"], seg["backdrop"] = shot["pip"], shot.get("backdrop") or {}
        segs.append(seg)
    return segs


def _circle_mask(path: Path, d: int) -> Path:
    """直径 d 的圆形灰度蒙版（一帧 PNG，边缘 1 像素过渡）。"""
    if not path.is_file():
        rad = d / 2.0 - 1.0
        geq_expr = f"clip(255*({rad:.2f}-hypot(X-{d / 2.0 - 0.5:.2f},Y-{d / 2.0 - 0.5:.2f})),0,255)"
        ffmpeg_compat.run(
            [
                "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                "-f", "lavfi", "-i", f"color=c=black:s={d}x{d}:d=0.04,format=gray,geq=lum='{geq_expr}'",
                "-frames:v", "1", str(path),
            ],
            check=True,
        )
    return path


def _prepare_presenter_pip_clip(
    src_path: Path,
    out_path: Path,
    *,
    width: int,
    height: int,
    frames: int,
    start_s: float,
    fps: int,
    grade_id: str,
    pip: Dict[str, float],
    zoom: float,
    focus_xy: Tuple[float, float],
    backdrop: Dict[str, Any],
    mask_dir: Path,
) -> Tuple[Path, Dict[str, int]]:
    """主讲缩成圆窗的一段：底下是同一段主讲画面虚化压暗（还在动），圆窗里是主讲本人（口型照旧对得上）。

    圆窗的位置、直径（``pip``，成片像素）、取景（``zoom``、``focus_xy``）和底层的虚化 / 压暗 / 去色程度
    （``backdrop`` 的 ``blur``、``dim``、``sat``）都由规格给；返回实际落在偶数像素上的圆窗矩形，画圈的那层照它画。
    这一段正好 ``frames`` 帧（按帧数截，理由见 ``_prepare_clean_clip`` 的 ``exact_frames``）。
    """
    src = Path(src_path).resolve()
    out = Path(out_path).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    d = max(64, int(round(float(pip["d"]) / 2)) * 2)
    x = max(0, min(width - d, int(round(float(pip["x"])))))
    y = max(0, min(height - d, int(round(float(pip["y"])))))
    side = max(d, min(width, height, int(round(min(width, height) / max(1.0, float(zoom)) / 2)) * 2))
    fx, fy = max(0.0, min(1.0, float(focus_xy[0]))), max(0.0, min(1.0, float(focus_xy[1])))

    def num(key: str, default: float, lo: float, hi: float) -> float:
        try:
            return max(lo, min(hi, float(backdrop.get(key, default))))
        except (TypeError, ValueError):
            return default
    blur, dim, sat = num("blur", 20.0, 0.0, 80.0), num("dim", 0.5, 0.05, 1.0), num("sat", 0.6, 0.0, 1.0)

    g = None if grade_id == "none" else (COLOR_GRADES.get(grade_id) or COLOR_GRADES["documentary_dark"])
    grade = f",{g['grade']}" if g is not None else ""
    bw, bh = max(2, int(round(width / 8)) * 2), max(2, int(round(height / 8)) * 2)     # 先缩到 1/4 再虚化：快，结果一样糊
    soft = f"gblur=sigma={blur / 4.0:.2f}," if blur > 0.5 else ""
    mask = _circle_mask(mask_dir / f"pip_mask_{d}.png", d)
    fc = (
        f"[0:v]fps={fps}:start_time=0,scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height},setsar=1{grade},split[a][b];"
        f"[a]scale={bw}:{bh},{soft}scale={width}:{height}:flags=bilinear,format=yuv420p,hue=s={sat:.3f},lut=y='16+(val-16)*{dim:.3f}'[bg];"
        f"[b]crop={side}:{side}:x='round(max(0,min(iw-{side},iw*{fx:.3f}-{side}/2)))':y='round(max(0,min(ih-{side},ih*{fy:.3f}-{side}/2)))',"
        f"scale={d}:{d}:flags=lanczos,format=rgba[pa];"
        f"[1:v]format=gray[pm];[pa][pm]alphamerge[pip];"
        f"[bg][pip]overlay=x={x}:y={y},format=yuv420p[v]"
    )
    ffmpeg_compat.run(
        [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-stream_loop", "-1", "-ss", _seek(start_s, fps), "-i", str(src),
            "-loop", "1", "-framerate", str(fps), "-i", str(mask),
            "-filter_complex", fc, "-map", "[v]",
            "-frames:v", str(max(1, int(frames))), "-an",
            "-c:v", "libx264", "-crf", "17", "-preset", "veryfast",
            "-pix_fmt", "yuv420p", "-colorspace", "bt709",
            str(out),
        ],
        check=True,
    )
    return out, {"x": x, "y": y, "d": d}


def _render_fe_12_evidence_over_presenter(
    sc: Dict[str, Any],
    work_dir: Path,
    *,
    width: int,
    height: int,
    fps: int,
    grade_id: str,
) -> Tuple[Path, Dict[str, Any]]:
    """FE_12_evidence_over_presenter: lip-synced continuous presenter A-roll, cut into shots by the plan's shot list."""
    p = dict(sc.get("props") or {})
    src = Path(p.get("src_media") or sc.get("bg_media") or "").expanduser().resolve()
    if not src.is_file():
        raise FileNotFoundError(f"FE_12_evidence_over_presenter 缺少有效口播视频：{src}")

    dur = float(sc["duration_s"])
    shot_grade = str(p.get("grade") or "none")
    segs = _fe12_segments(p, dur, fps)

    seg_dir = work_dir / f"{sc['id']}_fe12"
    seg_dir.mkdir(parents=True, exist_ok=True)
    seg_paths: List[Path] = []
    pip_marks: List[Dict[str, Any]] = []
    for idx, seg in enumerate(segs):
        sp = seg_dir / f"seg_{idx:02d}.mp4"
        if seg.get("pip") and not seg.get("cutaway"):
            _, rect = _prepare_presenter_pip_clip(
                src, sp,
                width=width, height=height, frames=seg["frames"], start_s=float(seg["start_s"]),
                fps=fps, grade_id=shot_grade, pip=seg["pip"], zoom=seg["scale"], focus_xy=seg["focus"],
                backdrop=seg.get("backdrop") or {}, mask_dir=seg_dir,
            )
            seg_paths.append(sp)
            if pip_marks and abs(pip_marks[-1]["t1"] - seg["t0"]) < 1e-6 and all(pip_marks[-1][k] == rect[k] for k in rect):
                pip_marks[-1]["t1"] = round(seg["t1"], 4)
            else:
                pip_marks.append({"t0": round(seg["t0"], 4), "t1": round(seg["t1"], 4), **rect})
            continue
        _prepare_clean_clip(
            Path(seg["cutaway"]).expanduser().resolve() if seg.get("cutaway") else src,
            sp,
            width=width,
            height=height,
            duration_s=seg["t1"] - seg["t0"],
            start_s=float(seg["start_s"]),
            fps=fps,
            grade_id=shot_grade,
            push_pct_per_s=seg["push"],
            scale_factor=seg["scale"],
            focus_xy=seg["focus"],
            vignette=False,
            exact_frames=seg["frames"],
        )
        seg_paths.append(sp)
    p["_shot_times"] = [round(seg["t0"], 3) for seg in segs]
    if pip_marks:
        p["_pip_segments"] = pip_marks      # 画圈的那层照这个画（起止落在帧上，和画面换版式是同一帧）

    out_raw = work_dir / f"{sc['id']}_fe_base.mp4"
    if len(seg_paths) == 1:
        shutil.copy2(seg_paths[0], out_raw)
    else:
        lst = seg_dir / "concat.txt"
        lst.write_text("".join(f"file '{sp.resolve()}'\n" for sp in seg_paths), encoding="utf-8")
        ffmpeg_compat.run(
            [
                "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                "-f", "concat", "-safe", "0", "-i", str(lst),
                "-frames:v", str(_n_frames(dur, fps)),
                "-c:v", "libx264", "-crf", "17", "-preset", "veryfast",
                "-pix_fmt", "yuv420p", "-colorspace", "bt709",
                str(out_raw),
            ],
            check=True,
        )
    return out_raw, p


def _fe13_mode_rows(modes: Any, dur: float, fps: int) -> List[Dict[str, Any]]:
    """FE_13 两种形态的时间线：首尾相接盖满整段，起止都落在帧上，每段记着自己有几帧。

    画面层按 ``frames`` 一段段出，画外壳的那层按 ``t0`` / ``t1`` 换形态，两边在同一帧换。不到两帧的缝并给前一段，
    相邻两段形态一样的合成一段。
    """
    total_n = _n_frames(dur, fps)

    def snap_n(t: Any) -> int:
        return max(0, min(total_n, int(float(t) * fps + 0.5)))

    rows: List[Tuple[int, int, str]] = []
    cur_n = 0
    for seg in sorted((m for m in (modes or []) if isinstance(m, dict)), key=lambda x: float(x.get("t0", 0.0))):
        a_n = max(cur_n, snap_n(seg.get("t0", 0.0)))
        b_n = snap_n(seg.get("t1", dur))
        if b_n - a_n < 2:
            continue
        if a_n - cur_n >= 2:
            rows.append((cur_n, a_n, "aroll_dock"))
        elif rows:
            rows[-1] = (rows[-1][0], a_n, rows[-1][2])
        else:
            a_n = 0
        rows.append((a_n, b_n, str(seg.get("mode") or "aroll_dock")))
        cur_n = b_n
    if total_n - cur_n >= 2 or not rows:
        rows.append((cur_n, total_n, "aroll_dock"))
    else:
        rows[-1] = (rows[-1][0], total_n, rows[-1][2])
    merged: List[Tuple[int, int, str]] = []
    for a_n, b_n, mode in rows:
        if merged and merged[-1][2] == mode:
            merged[-1] = (merged[-1][0], b_n, mode)
        else:
            merged.append((a_n, b_n, mode))
    return [{"t0": round(a_n / fps, 6), "t1": round(b_n / fps, 6), "mode": mode, "frames": b_n - a_n} for a_n, b_n, mode in merged]


def _render_fe_13_vertical_shell_presenter(
    sc: Dict[str, Any],
    work_dir: Path,
    *,
    width: int,
    height: int,
    fps: int,
    grade_id: str,
) -> Tuple[Path, Dict[str, Any]]:
    """FE_13_vertical_shell_presenter：竖屏口播，主讲 ⇄ 证据视窗 + 主讲小圆窗两种形态。

    主讲那一段默认铺满整个画面，大字卡直接压在画面下部；规格写 ``shell_layout: "dock"`` 时照原来的上下分区
    （上 74% 主讲、下面一条深色点阵区放卡片）。
    """
    p = dict(sc.get("props") or {})
    src = Path(p.get("src_media") or sc.get("bg_media") or "").expanduser().resolve()
    if not src.is_file():
        raise FileNotFoundError(f"FE_13_vertical_shell_presenter 缺少有效竖屏口播视频：{src}")

    dur = float(sc["duration_s"])
    norm_modes = _fe13_mode_rows(p.get("mode_segments"), dur, fps)

    # 主讲画面的高度：铺满时是整个画面高；上下分区时和模板里的版式一致（1080x1920 时 1420）。
    # 卡片那一条的上沿两种版式都在 74% 处，模板按 band_top 摆
    layout = "dock" if str(p.get("shell_layout") or "").strip().lower() == "dock" else "full"
    band_top = int(round(height * 0.74 / 2) * 2)
    aroll_h = band_top if layout == "dock" else height
    # 放证据时主讲缩成贴边的小圆窗（位置、直径由规格的 shell_pip 给，成片像素；不给就放左下角）
    sp_raw = p.get("shell_pip") if isinstance(p.get("shell_pip"), dict) else {}
    try:
        pip_size = max(64, int(round(float(sp_raw.get("d", width * 0.17)) / 2)) * 2)
        pip_x = max(0, min(width - pip_size, int(round(float(sp_raw.get("x", width * 0.044))))))
        pip_y = max(0, min(height - pip_size, int(round(float(sp_raw.get("y", height * 0.625))))))
    except (TypeError, ValueError):
        pip_size = max(64, int(round(width * 0.17 / 2)) * 2)
        pip_x, pip_y = int(round(width * 0.044)), int(round(height * 0.625))
    # 圆窗里取主讲的哪一块：先把主讲缩到短边 = 圆窗直径 × zoom（默认 1.35：比圆窗宽一些再裁，取头肩；
    # 近景自拍头已经很大时规格写 1.0，整个宽度都进圆窗），左右取正中；上下由 focus_y（圆窗中心占源画面高的比例）定：
    # 规格给了照规格，没给从主讲画面自己找头顶（studio/clip_focus.head_window），找不到照原来的取法（贴上面一段）
    try:
        pip_zoom = max(1.0, min(2.5, float(sp_raw.get("zoom", 1.35))))
    except (TypeError, ValueError):
        pip_zoom = 1.35
    face_w = max(pip_size, int(round(pip_size * pip_zoom / 2)) * 2)
    focus_y, focus_src = None, "default"
    if sp_raw.get("focus_y") is not None:
        try:
            focus_y, focus_src = max(0.0, min(1.0, float(sp_raw["focus_y"]))), "spec"
        except (TypeError, ValueError):
            focus_y = None
    if focus_y is None and any(str(s.get("mode")) == "viewport_pip" for s in norm_modes):
        size = clip_focus.probe_size(src)
        if size:
            win_frac = pip_size / (face_w * max(1.0, size[1] / size[0]))
            found = clip_focus.head_window(src, win_frac=win_frac, src_size=size)
            if found:
                focus_y, focus_src = float(found["y"]), "head"
    p["_shell_geom"] = {
        "layout": layout,
        "aroll_h": aroll_h,
        "band_top": band_top,
        "pip_x": pip_x,
        "pip_y": pip_y,
        "pip_w": pip_size,
        "pip_h": pip_size,
        "pip_shape": "circle",
        "pip_focus": {"y": None if focus_y is None else round(focus_y, 4), "from": focus_src, "zoom": round(pip_zoom, 3)},
    }
    p["_mode_segments"] = norm_modes
    pip_crop_y = (f"max(0,(ih-{pip_size})*0.14)" if focus_y is None
                  else f"round(max(0,min(ih-{pip_size},ih*{focus_y:.4f}-{pip_size}/2)))")

    seg_dir = work_dir / f"{sc['id']}_fe13"
    seg_dir.mkdir(parents=True, exist_ok=True)
    pip_mask = _circle_mask(seg_dir / f"pip_mask_{pip_size}.png", pip_size)
    seg_paths: List[Path] = []
    for idx, seg in enumerate(norm_modes):
        a, mode, n_frames = float(seg["t0"]), str(seg["mode"]), int(seg["frames"])
        seg_d = (n_frames + 2) / fps        # 纯色底多给两帧，出多少帧由 -frames:v 定
        sp = seg_dir / f"seg_{idx:02d}_{mode}.mp4"
        # 主讲那一路从第 0 帧起（start_time=0）：-ss 落在源片两帧之间时它的第一帧会晚到，不补的话这一段的第一帧只有底色
        if mode == "viewport_pip":
            fc = (
                f"color=c=#111318:s={width}x{height}:r={fps}:d={seg_d:.3f}[bg];"
                f"[0:v]fps={fps}:start_time=0,scale={face_w}:{face_w}:force_original_aspect_ratio=increase,"
                f"crop={pip_size}:{pip_size}:'(iw-{pip_size})/2':'{pip_crop_y}',setsar=1,format=rgba[pa];"
                f"[1:v]format=gray[pm];[pa][pm]alphamerge[pip];"
                f"[bg][pip]overlay={pip_x}:{pip_y}:shortest=1,format=yuv420p[v]"
            )
        else:
            fc = (
                f"color=c=#111318:s={width}x{height}:r={fps}:d={seg_d:.3f}[bg];"
                f"[0:v]fps={fps}:start_time=0,scale={width}:{aroll_h}:force_original_aspect_ratio=increase,"
                f"crop={width}:{aroll_h}:'(iw-{width})/2':'max(0,(ih-{aroll_h})*0.18)',setsar=1[top];"
                f"[bg][top]overlay=0:0:shortest=1,format=yuv420p[v]"
            )
        ffmpeg_compat.run(
            [
                "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                "-stream_loop", "-1", "-ss", _seek(a, fps), "-i", str(src),
                *(["-loop", "1", "-framerate", str(fps), "-i", str(pip_mask)] if mode == "viewport_pip" else []),
                "-frames:v", str(n_frames),
                "-filter_complex", fc,
                "-map", "[v]", "-an",
                "-c:v", "libx264", "-crf", "17", "-preset", "veryfast",
                "-pix_fmt", "yuv420p", "-colorspace", "bt709",
                str(sp),
            ],
            check=True,
        )
        seg_paths.append(sp)

    out_raw = work_dir / f"{sc['id']}_fe_base.mp4"
    if len(seg_paths) == 1:
        shutil.copy2(seg_paths[0], out_raw)
    else:
        lst = seg_dir / "concat.txt"
        lst.write_text("".join(f"file '{sp.resolve()}'\n" for sp in seg_paths), encoding="utf-8")
        ffmpeg_compat.run(
            [
                "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                "-f", "concat", "-safe", "0", "-i", str(lst),
                "-frames:v", str(_n_frames(dur, fps)),
                "-c:v", "libx264", "-crf", "17", "-preset", "veryfast",
                "-pix_fmt", "yuv420p", "-colorspace", "bt709",
                str(out_raw),
            ],
            check=True,
        )
    return out_raw, p


def _render_fe_14_whiteboard_progressive(
    sc: Dict[str, Any],
    work_dir: Path,
    *,
    width: int,
    height: int,
    fps: int,
    grade_id: str,
) -> Tuple[Path, Dict[str, Any]]:
    """FE_14_whiteboard_progressive: Tier-1 zero-camera progressive whiteboard / chalkboard canvas."""
    p = dict(sc.get("props") or {})
    dur = float(sc["duration_s"])
    theme = str(p.get("theme") or "paper_cream").lower()
    bg_hex = "#1B2026" if "chalk" in theme or "dark" in theme else "#FDFDFB"
    out_raw = work_dir / f"{sc['id']}_fe_base.mp4"
    ffmpeg_compat.run(
        [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", f"color=c={bg_hex}:s={width}x{height}:r={fps}:d={dur:.3f}",
            "-an",
            "-c:v", "libx264", "-crf", "17", "-preset", "veryfast",
            "-pix_fmt", "yuv420p", "-colorspace", "bt709",
            str(out_raw),
        ],
        check=True,
    )
    return out_raw, p


def _render_fe_15_meme_essay_stream(
    sc: Dict[str, Any],
    work_dir: Path,
    *,
    width: int,
    height: int,
    fps: int,
    grade_id: str,
) -> Tuple[Path, Dict[str, Any]]:
    """FE_15_meme_essay_stream: obsidian #000000 stage for Tier-1 hard-cut roast/meme essay."""
    p = dict(sc.get("props") or {})
    dur = float(sc["duration_s"])
    out_raw = work_dir / f"{sc['id']}_fe_base.mp4"
    ffmpeg_compat.run(
        [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", f"color=c=#000000:s={width}x{height}:r={fps}:d={dur:.3f}",
            "-an",
            "-c:v", "libx264", "-crf", "17", "-preset", "veryfast",
            "-pix_fmt", "yuv420p", "-colorspace", "bt709",
            str(out_raw),
        ],
        check=True,
    )
    return out_raw, p


def _render_fe_16_cinema_letterbox_commentary(
    sc: Dict[str, Any],
    work_dir: Path,
    *,
    width: int,
    height: int,
    fps: int,
    grade_id: str,
) -> Tuple[Path, Dict[str, Any]]:
    """FE_16_cinema_letterbox_commentary: 2.35:1 CinemaScope letterbox container over optional real clip(s)."""
    p = dict(sc.get("props") or {})
    dur = float(sc["duration_s"])
    out_raw = work_dir / f"{sc['id']}_fe_base.mp4"
    seg_dir = work_dir / f"{sc['id']}_fe16"
    seg_dir.mkdir(parents=True, exist_ok=True)

    pool: List[Tuple[Path, float]] = []
    for item in list(p.get("clips") or []):
        if isinstance(item, (str, Path)):
            mp, st = Path(item).expanduser().resolve(), 0.0
        elif isinstance(item, dict):
            mp = Path(item.get("media") or item.get("path") or "").expanduser().resolve()
            st = float(item.get("start_s", 0.0) or 0.0)
        else:
            continue
        if mp.is_file():
            pool.append((mp, st))
    if not pool:
        src_raw = p.get("src_media") or sc.get("bg_media")
        src = Path(str(src_raw)).expanduser().resolve() if src_raw else None
        if src and src.is_file():
            pool.append((src, float(p.get("start_s", 0.0) or 0.0)))

    if pool:
        bar_h = int(round(height * 0.122 / 2) * 2)  # 132px top & bottom on 1080p -> exact 2.35:1 aperture (1920x816)
        ap_h = height - 2 * bar_h
        black_skipped: List[Dict[str, Any]] = []

        def _clear_of_black(mp: Path, st: float, want_s: float) -> float:
            # 原片里片中的淡出黑场不能落进要用的这一段：口播还在讲，画面一片黑，像出了故障
            new_st, skipped = clip_guard.clean_window_start(mp, st, want_s)
            for a, b in skipped:
                black_skipped.append({"clip": mp.name, "black_s": [a, b], "start_s": new_st})
            return new_st

        if len(pool) >= 2:
            n_segs = min(len(pool), max(2, int(round(dur / 4.2))))
            seg_d = dur / n_segs
            seg_paths: List[Path] = []
            for idx in range(n_segs):
                mp, st = pool[idx % len(pool)]
                st = _clear_of_black(mp, st, seg_d)
                sp = seg_dir / f"clip_{idx:02d}.mp4"
                _prepare_clean_clip(
                    mp, sp, width=width, height=ap_h, duration_s=seg_d, start_s=st, fps=fps,
                    grade_id="none", push_pct_per_s=0.45 if idx % 2 == 0 else -0.4, vignette=False,
                )
                seg_paths.append(sp)
            lst = seg_dir / "concat.txt"
            lst.write_text("".join(f"file '{sp.resolve()}'\n" for sp in seg_paths), encoding="utf-8")
            mid_mp4 = seg_dir / "mid_concat.mp4"
            ffmpeg_compat.run(
                [
                    "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                    "-f", "concat", "-safe", "0", "-i", str(lst),
                    "-frames:v", str(_n_frames(dur, fps)),
                    "-c:v", "libx264", "-crf", "17", "-preset", "veryfast",
                    "-pix_fmt", "yuv420p", "-colorspace", "bt709",
                    str(mid_mp4),
                ],
                check=True,
            )
            fc = (
                f"color=c=#000000:s={width}x{height}:r={fps}:d={dur:.3f}[bg];"
                f"[bg][0:v]overlay=0:{bar_h}:shortest=1,format=yuv420p[v]"
            )
            ffmpeg_compat.run(
                [
                    "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                    "-i", str(mid_mp4),
                    "-frames:v", str(_n_frames(dur, fps)),
                    "-filter_complex", fc,
                    "-map", "[v]", "-an",
                    "-c:v", "libx264", "-crf", "17", "-preset", "veryfast",
                    "-pix_fmt", "yuv420p", "-colorspace", "bt709",
                    str(out_raw),
                ],
                check=True,
            )
        else:
            src_one, st_one = pool[0]
            st_one = _clear_of_black(src_one, st_one, dur)
            mid_one = seg_dir / "mid_single.mp4"
            _prepare_clean_clip(
                src_one, mid_one, width=width, height=ap_h, duration_s=dur, start_s=st_one, fps=fps,
                grade_id="none", push_pct_per_s=0.45, vignette=False,
            )
            fc = (
                f"color=c=#000000:s={width}x{height}:r={fps}:d={dur:.3f}[bg];"
                f"[bg][0:v]overlay=0:{bar_h}:shortest=1,format=yuv420p[v]"
            )
            ffmpeg_compat.run(
                [
                    "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                    "-i", str(mid_one),
                    "-frames:v", str(_n_frames(dur, fps)),
                    "-filter_complex", fc,
                    "-map", "[v]", "-an",
                    "-c:v", "libx264", "-crf", "17", "-preset", "veryfast",
                    "-pix_fmt", "yuv420p", "-colorspace", "bt709",
                    str(out_raw),
                ],
                check=True,
            )
        p["_has_live_video"] = True
        if black_skipped:
            p["_clip_black_skipped"] = black_skipped
    else:
        _make_solid_canvas(out_raw, width=width, height=height, fps=fps, dur=dur, hex_color="#050608")
        p["_has_live_video"] = False
    return out_raw, p


def _make_solid_canvas(
    out_raw: Path,
    *,
    width: int,
    height: int,
    fps: int,
    dur: float,
    hex_color: str = "#0B0D12",
) -> Path:
    ffmpeg_compat.run(
        [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", f"color=c={hex_color}:s={width}x{height}:r={fps}",
            "-frames:v", str(_n_frames(dur, fps)),
            "-an",
            "-c:v", "libx264", "-crf", "17", "-preset", "veryfast",
            "-pix_fmt", "yuv420p", "-colorspace", "bt709",
            str(out_raw),
        ],
        check=True,
    )
    return out_raw


SCREEN_ZOOM_DEFAULT = 1.6
SCREEN_ZOOM_MIN_HOLD_S = 1.2
SCREEN_ZOOM_MAX_LOOKBACK_S = 3.0


def _plan_screen_zooms(
    video: Path,
    events: List[Dict[str, Any]],
    dur: float,
    *,
    width: int,
    height: int,
) -> List[Dict[str, Any]]:
    """把录屏教程的放大事件落成「放大哪里、放大多少、从几秒到几秒」，并把结果写回事件（``zoomed`` / ``scale`` / ``focus``）。

    事件自己带了 ``x`` / ``y`` 就按它放；没带的看录屏：那一小段里发生变化的那一块是落点，
    整页在变或几乎没变就不放大（落点不能随手摆）。倍率没写默认 1.6。事件之间留出缩回去的时间，不叠加。
    """
    from studio.engines import screen_focus

    plan: List[Dict[str, Any]] = []
    ordered = sorted((e for e in events), key=lambda e: float(e.get("t0", 0.0)))
    for i, e in enumerate(ordered):
        try:
            t0 = float(e.get("t0", 0.0))
            t1 = float(e.get("t1", t0 + SCREEN_ZOOM_MIN_HOLD_S))
        except (TypeError, ValueError):
            continue
        scale = float(e.get("scale") or SCREEN_ZOOM_DEFAULT)
        if scale <= 1.05 or e.get("img") or e.get("code_lines"):
            continue
        t1 = max(t1, t0 + SCREEN_ZOOM_MIN_HOLD_S)
        nxt = float(ordered[i + 1].get("t0", dur)) if i + 1 < len(ordered) else dur
        t1 = min(t1, nxt - 0.1, dur - 0.1)
        if t1 - t0 < 0.6 or t0 >= dur - 0.7:
            continue
        if e.get("x") is not None and e.get("y") is not None:
            fx, fy = float(e["x"]), float(e["y"])
        else:
            look0 = max(0.0, t0 - 0.3)
            look1 = min(t1, look0 + SCREEN_ZOOM_MAX_LOOKBACK_S)
            hit = screen_focus.activity_focus(video, look0, look1, width=width, height=height)
            if hit is None:
                continue
            fx, fy = hit["x"], hit["y"]
        plan.append({
            "t0": max(0.1, t0), "t1": t1,
            "x": max(0.15, min(0.85, fx)), "y": max(0.15, min(0.85, fy)),
            "scale": max(1.18, min(2.4, scale)),
        })
        e["zoomed"] = True
        e["scale"] = round(plan[-1]["scale"], 3)
        e["focus"] = [round(plan[-1]["x"], 4), round(plan[-1]["y"], 4)]
    return plan


def _screen_zoom_filter(plan: List[Dict[str, Any]], *, dur: float, width: int, height: int, fps: int) -> str:
    """多个放大事件连成一条 zoompan：每个事件一条余弦缓入缓出的包络，倍率和落点都按包络加权。"""
    z_terms: List[str] = []
    x_terms: List[str] = []
    y_terms: List[str] = []
    for ev in plan:
        f0 = max(1, int(float(ev["t0"]) * fps + 0.5))
        f1 = max(f0 + 6, int(float(ev["t1"]) * fps + 0.5))
        fr = max(2, int(max(0.18, min((ev["t1"] - ev["t0"]) * 0.35, 0.40)) * fps + 0.5))
        env = (
            f"if(lt(on,{f0}),0,"
            f"if(lt(on,{f0 + fr}),0.5-0.5*cos(PI*(on-{f0})/{fr}),"
            f"if(lte(on,{f1 - fr}),1,"
            f"if(lt(on,{f1}),0.5-0.5*cos(PI*({f1}-on)/{fr}),0))))"
        )
        z_terms.append(f"{ev['scale'] - 1.0:.4f}*{env}")
        x_terms.append(f"{ev['x'] - 0.5:.4f}*{env}")
        y_terms.append(f"{ev['y'] - 0.5:.4f}*{env}")
    z_expr = "max(1.0,1+" + "+".join(z_terms) + ")"
    cx = "(0.5+" + "+".join(x_terms) + ")"
    cy = "(0.5+" + "+".join(y_terms) + ")"
    x_expr = f"max(0,min(iw-iw/zoom,iw*{cx}-iw/zoom/2))"
    y_expr = f"max(0,min(ih-ih/zoom,ih*{cy}-ih/zoom/2))"
    return f"zoompan=z='{z_expr}':x='{x_expr}':y='{y_expr}':d=1:s={width}x{height}:fps={fps},setsar=1,format=yuv420p"


def _render_fe_17_screen_demo_zoom(
    sc: Dict[str, Any],
    work_dir: Path,
    *,
    width: int,
    height: int,
    fps: int,
    grade_id: str,
) -> Tuple[Path, Dict[str, Any]]:
    """FE_17_screen_demo_zoom: desktop/mobile screen recording with smooth focal zoom-ins & optional presenter PiP."""
    p = dict(sc.get("props") or {})
    dur = float(sc["duration_s"])
    out_raw = work_dir / f"{sc['id']}_fe_base.mp4"
    src_raw = p.get("src_media") or sc.get("bg_media")
    src = Path(str(src_raw)).expanduser().resolve() if src_raw else None
    pip_raw = p.get("pip_media")
    pip_src = Path(str(pip_raw)).expanduser().resolve() if pip_raw else None

    seg_dir = work_dir / f"{sc['id']}_fe17"
    seg_dir.mkdir(parents=True, exist_ok=True)

    frames_dur = _n_frames(dur, fps)
    if src and src.is_file():
        norm = _prepare_clean_clip(
            src,
            seg_dir / "screen_norm.mp4",
            width=width,
            height=height,
            duration_s=dur,
            start_s=float(p.get("start_s", 0.0)),
            fps=fps,
            grade_id="none",
            push_pct_per_s=0.0,
            vignette=False,
            exact_frames=frames_dur,
        )
        zoom_events = [dict(e) for e in (p.get("zoom_events") or []) if isinstance(e, dict)]
        plan = _plan_screen_zooms(norm, zoom_events, dur, width=width, height=height)
        p["zoom_events"] = zoom_events
        base_main = seg_dir / "screen_zoomed.mp4"
        if plan:
            vf = _screen_zoom_filter(plan, dur=dur, width=width, height=height, fps=fps)
            ffmpeg_compat.run(
                [
                    "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                    "-i", str(norm), "-vf", vf, "-frames:v", str(frames_dur),
                    "-c:v", "libx264", "-crf", "17", "-preset", "veryfast",
                    "-pix_fmt", "yuv420p", "-colorspace", "bt709",
                    str(base_main),
                ],
                check=True,
            )
        else:
            shutil.copy2(norm, base_main)
        p["_has_live_screen"] = True
    else:
        base_main = _make_solid_canvas(seg_dir / "screen_slate.mp4", width=width, height=height, fps=fps, dur=dur, hex_color="#0D1117")
        p["_has_live_screen"] = False

    if pip_src and pip_src.is_file():
        is_v = width < height
        pw = int(round((width * 0.28 if is_v else width * 0.19) / 2)) * 2
        ph = pw
        ox = width - pw - (48 if is_v else 52)
        oy = height - ph - (420 if is_v else 148)
        pip_clip = _prepare_clean_clip(
            pip_src,
            seg_dir / "pip_cam.mp4",
            width=pw,
            height=ph,
            duration_s=dur + 0.1,
            start_s=float(p.get("pip_start_s", 0.0)),
            fps=fps,
            grade_id="none",
            push_pct_per_s=0.0,
            vignette=False,
        )
        mask_png = seg_dir / "pip_mask.png"
        rad = pw / 2.0 - 1.5
        geq_expr = f"clip(255*({rad:.2f}-hypot(X-{pw/2.0:.2f},Y-{ph/2.0:.2f})),0,255)"
        ffmpeg_compat.run(
            [
                "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                "-f", "lavfi", "-i", f"color=c=black:s={pw}x{ph}:d=0.04,format=gray,geq=lum='{geq_expr}'",
                "-frames:v", "1", str(mask_png),
            ],
            check=True,
        )
        fc = (
            f"[1:v]format=rgba[pa];[2:v]format=gray[pm];"
            f"[pa][pm]alphamerge[pip_a];"
            f"[0:v][pip_a]overlay=x={ox}:y={oy}:shortest=1,format=yuv420p[v]"
        )
        ffmpeg_compat.run(
            [
                "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                "-i", str(base_main), "-i", str(pip_clip),
                "-loop", "1", "-framerate", str(fps), "-i", str(mask_png),
                "-filter_complex", fc, "-map", "[v]", "-frames:v", str(frames_dur),
                "-c:v", "libx264", "-crf", "17", "-preset", "veryfast",
                "-pix_fmt", "yuv420p", "-colorspace", "bt709",
                str(out_raw),
            ],
            check=True,
        )
        p["_pip_rect"] = {"x": ox, "y": oy, "w": pw, "h": ph, "shape": "circle"}
    else:
        shutil.copy2(base_main, out_raw)

    return out_raw, p


def _render_fe_18_product_spec_compare(
    sc: Dict[str, Any],
    work_dir: Path,
    *,
    width: int,
    height: int,
    fps: int,
    grade_id: str,
) -> Tuple[Path, Dict[str, Any]]:
    """FE_18_product_spec_compare: hardware/product/lab audit footage or dual-clip split compare + telemetry HUD."""
    p = dict(sc.get("props") or {})
    dur = float(sc["duration_s"])
    out_raw = work_dir / f"{sc['id']}_fe_base.mp4"
    seg_dir = work_dir / f"{sc['id']}_fe18"
    seg_dir.mkdir(parents=True, exist_ok=True)

    cmp_a_raw = p.get("compare_media_a")
    cmp_b_raw = p.get("compare_media_b")
    cmp_a = Path(str(cmp_a_raw)).expanduser().resolve() if cmp_a_raw else None
    cmp_b = Path(str(cmp_b_raw)).expanduser().resolve() if cmp_b_raw else None
    src_raw = p.get("src_media") or sc.get("bg_media")
    src = Path(str(src_raw)).expanduser().resolve() if src_raw else None

    if cmp_a and cmp_a.is_file() and cmp_b and cmp_b.is_file():
        is_v = width < height
        half_w = (width // 2 // 2) * 2
        half_h = (height // 2 // 2) * 2
        if is_v:
            ca = _prepare_clean_clip(cmp_a, seg_dir / "cmp_a.mp4", width=width, height=half_h, duration_s=dur + 0.1, fps=fps, grade_id="none", push_pct_per_s=0.6, vignette=False)
            cb = _prepare_clean_clip(cmp_b, seg_dir / "cmp_b.mp4", width=width, height=half_h, duration_s=dur + 0.1, fps=fps, grade_id="none", push_pct_per_s=0.6, vignette=False)
            fc = "[0:v][1:v]vstack=inputs=2,format=yuv420p[v]"
        else:
            ca = _prepare_clean_clip(cmp_a, seg_dir / "cmp_a.mp4", width=half_w, height=height, duration_s=dur + 0.1, fps=fps, grade_id="none", push_pct_per_s=0.6, vignette=False)
            cb = _prepare_clean_clip(cmp_b, seg_dir / "cmp_b.mp4", width=half_w, height=height, duration_s=dur + 0.1, fps=fps, grade_id="none", push_pct_per_s=0.6, vignette=False)
            fc = "[0:v][1:v]hstack=inputs=2,format=yuv420p[v]"
        ffmpeg_compat.run(
            [
                "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                "-i", str(ca), "-i", str(cb),
                "-filter_complex", fc, "-map", "[v]", "-frames:v", str(_n_frames(dur, fps)),
                "-c:v", "libx264", "-crf", "17", "-preset", "veryfast",
                "-pix_fmt", "yuv420p", "-colorspace", "bt709",
                str(out_raw),
            ],
            check=True,
        )
        p["_dual_live_compare"] = True
    elif src and src.is_file():
        _prepare_clean_clip(
            src,
            out_raw,
            width=width,
            height=height,
            duration_s=dur,
            start_s=float(p.get("start_s", 0.0)),
            fps=fps,
            grade_id="none",
            push_pct_per_s=0.5,
            vignette=False,
        )
        p["_has_live_video"] = True
    else:
        bg_hex = "#F3F5F8" if str(p.get("theme") or "").lower() == "light_review" else "#0B0D12"
        _make_solid_canvas(out_raw, width=width, height=height, fps=fps, dur=dur, hex_color=bg_hex)
        p["_has_live_video"] = False

    return out_raw, p


def _render_fe_19_tactics_telestrator(
    sc: Dict[str, Any],
    work_dir: Path,
    *,
    width: int,
    height: int,
    fps: int,
    grade_id: str,
) -> Tuple[Path, Dict[str, Any]]:
    """FE_19_tactics_telestrator: live match freeze-frame telestrator OR procedural 2D tactical pitch/court/rift board."""
    p = dict(sc.get("props") or {})
    dur = float(sc["duration_s"])
    out_raw = work_dir / f"{sc['id']}_fe_base.mp4"
    src_raw = p.get("src_media") or sc.get("bg_media")
    src = Path(str(src_raw)).expanduser().resolve() if src_raw else None

    if src and src.is_file():
        seg_dir = work_dir / f"{sc['id']}_fe19"
        seg_dir.mkdir(parents=True, exist_ok=True)
        norm = _prepare_clean_clip(
            src,
            seg_dir / "match_norm.mp4",
            width=width,
            height=height,
            duration_s=dur + 0.1,
            start_s=float(p.get("start_s", 0.0)),
            fps=fps,
            grade_id="none",
            push_pct_per_s=0.0,
            vignette=False,
        )
        ffmpeg_compat.run(
            [
                "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                "-i", str(norm),
                "-vf", "eq=brightness=-0.06:contrast=1.06:saturation=0.88,format=yuv420p",
                "-frames:v", str(_n_frames(dur, fps)),
                "-c:v", "libx264", "-crf", "17", "-preset", "veryfast",
                "-pix_fmt", "yuv420p", "-colorspace", "bt709",
                str(out_raw),
            ],
            check=True,
        )
        p["_has_match_video"] = True
    else:
        _make_solid_canvas(out_raw, width=width, height=height, fps=fps, dur=dur, hex_color="#0A1018")
        p["_has_match_video"] = False

    return out_raw, p


def _render_fe_20_dual_speaker_podcast(
    sc: Dict[str, Any],
    work_dir: Path,
    *,
    width: int,
    height: int,
    fps: int,
    grade_id: str,
) -> Tuple[Path, Dict[str, Any]]:
    """FE_20_dual_speaker_podcast: dual-camera split podcast, single-camera interview, or studio dual-speaker audio stage."""
    p = dict(sc.get("props") or {})
    dur = float(sc["duration_s"])
    out_raw = work_dir / f"{sc['id']}_fe_base.mp4"
    seg_dir = work_dir / f"{sc['id']}_fe20"
    seg_dir.mkdir(parents=True, exist_ok=True)

    sa_raw = p.get("speaker_a_media")
    sb_raw = p.get("speaker_b_media")
    sa = Path(str(sa_raw)).expanduser().resolve() if sa_raw else None
    sb = Path(str(sb_raw)).expanduser().resolve() if sb_raw else None
    src_raw = p.get("src_media") or sc.get("bg_media")
    src = Path(str(src_raw)).expanduser().resolve() if src_raw else None
    is_v = width < height

    if sa and sa.is_file() and sb and sb.is_file():
        if is_v:
            pane_w, pane_h = 980, 620
            x_a, y_a = (width - pane_w) // 2, 220
            x_b, y_b = (width - pane_w) // 2, 220 + pane_h + 28
        else:
            pane_w, pane_h = 884, 720
            x_a, y_a = 64, 152
            x_b, y_b = 64 + pane_w + 24, 152
        # 口播机位里人的头在上三分之一：源片比窗口更竖时取偏上的一条，别取到下巴
        ca = _prepare_clean_clip(sa, seg_dir / "spk_a.mp4", width=pane_w, height=pane_h, duration_s=dur + 0.1, fps=fps, grade_id="none", push_pct_per_s=0.0, vignette=False, focus_xy=(0.5, 0.15))
        cb = _prepare_clean_clip(sb, seg_dir / "spk_b.mp4", width=pane_w, height=pane_h, duration_s=dur + 0.1, fps=fps, grade_id="none", push_pct_per_s=0.0, vignette=False, focus_xy=(0.5, 0.15))
        fc = (
            f"color=c=#111012:s={width}x{height}:r={fps}:d={dur:.3f}[bg];"
            f"[bg][0:v]overlay={x_a}:{y_a}:shortest=1[tmp];"
            f"[tmp][1:v]overlay={x_b}:{y_b}:shortest=1,format=yuv420p[v]"
        )
        ffmpeg_compat.run(
            [
                "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                "-i", str(ca), "-i", str(cb),
                "-filter_complex", fc, "-map", "[v]", "-frames:v", str(_n_frames(dur, fps)),
                "-c:v", "libx264", "-crf", "17", "-preset", "veryfast",
                "-pix_fmt", "yuv420p", "-colorspace", "bt709",
                str(out_raw),
            ],
            check=True,
        )
        p["_dual_cam_layout"] = {
            "a": {"x": x_a, "y": y_a, "w": pane_w, "h": pane_h},
            "b": {"x": x_b, "y": y_b, "w": pane_w, "h": pane_h},
        }
    elif src and src.is_file():
        _prepare_clean_clip(
            src,
            out_raw,
            width=width,
            height=height,
            duration_s=dur,
            start_s=float(p.get("start_s", 0.0)),
            fps=fps,
            grade_id="none",
            push_pct_per_s=0.4,
            vignette=False,
        )
        p["_single_cam_interview"] = True
    else:
        _make_solid_canvas(out_raw, width=width, height=height, fps=fps, dur=dur, hex_color="#111012")
        p["_audio_podcast_stage"] = True

    return out_raw, p


def _fe21_plan_rows(p: Dict[str, Any], pool: List[Tuple[Path, float]], dur: float, fps: int) -> List[Tuple[int, int]]:
    """FE_21 的镜头表（``shot_plan``：每项 ``t0`` + 用哪条素材 ``clip``）→ ``[(素材序号, 帧数)]``。

    换镜头的帧号 = 镜头表里的时间取整到帧，各段帧数加起来正好是总帧数；没有镜头表、或一项也对不上素材时返回空，
    调用方退回等距轮着用。
    """
    raw = [r for r in (p.get("shot_plan") or []) if isinstance(r, dict)]
    if not raw:
        return []
    by_path = {str(mp): k for k, (mp, _st) in enumerate(pool)}
    total = _n_frames(dur, fps)
    rows = sorted(raw, key=lambda r: float(r.get("t0", 0.0) or 0.0))
    starts: List[Tuple[int, int]] = []
    for n, r in enumerate(rows):
        f0 = 0 if n == 0 else max(0, min(total - 1, int(float(r.get("t0", 0.0) or 0.0) * fps + 0.5)))
        if starts and f0 - starts[-1][0] < 3:
            continue
        clip = Path(str(r.get("clip") or "")).expanduser()
        try:
            clip = clip.resolve()
        except OSError:
            pass
        k = by_path.get(str(clip))
        if k is None:
            k = (starts[-1][1] + 1) % len(pool) if starts else 0
        starts.append((f0, k))
    if not starts:
        return []
    out: List[Tuple[int, int]] = []
    for n, (f0, k) in enumerate(starts):
        f1 = starts[n + 1][0] if n + 1 < len(starts) else total
        out.append((k, max(1, f1 - f0)))
    return out


def _render_fe_21_cinematic_vlog_coach(
    sc: Dict[str, Any],
    work_dir: Path,
    *,
    width: int,
    height: int,
    fps: int,
    grade_id: str,
) -> Tuple[Path, Dict[str, Any]]:
    """FE_21_cinematic_vlog_coach: creator camera polish for fitness coach / poetic craft / travel doc / comedy beat-sync."""
    p = dict(sc.get("props") or {})
    dur = float(sc["duration_s"])
    # 素材和画幅比例不同时按这一段画面找主体（只在有把握时才离开正中，见 studio/clip_focus.py）；规格写 false 就一律取正中
    subject_framing = bool(p.get("subject_framing", True))
    out_raw = work_dir / f"{sc['id']}_fe_base.mp4"
    seg_dir = work_dir / f"{sc['id']}_fe21"
    seg_dir.mkdir(parents=True, exist_ok=True)

    pool: List[Tuple[Path, float]] = []
    for item in list(p.get("clips") or []):
        if isinstance(item, (str, Path)):
            mp, st = Path(item).expanduser().resolve(), 0.0
        elif isinstance(item, dict):
            mp = Path(item.get("media") or item.get("path") or "").expanduser().resolve()
            st = float(item.get("start_s", 0.0) or 0.0)
        else:
            continue
        if mp.is_file():
            pool.append((mp, st))
    if not pool:
        src_raw = p.get("src_media") or sc.get("bg_media")
        src = Path(str(src_raw)).expanduser().resolve() if src_raw else None
        if src and src.is_file():
            pool.append((src, float(p.get("start_s", 0.0))))

    if len(pool) >= 2:
        # 镜头表（规格里的 shot_plan）按口播的句子换镜头、每个镜头用哪条素材也写好了；
        # 老规格没有镜头表：每段约 3.5 秒、按顺序轮着用。轮到同一条时入点往后挪一段，不重复同一画面。
        # 总帧数按整数分到每段（按帧数截），拼起来正好是计划帧数，不会因取整少帧。
        plan_rows = _fe21_plan_rows(p, pool, dur, fps)
        if plan_rows:
            seg_specs = plan_rows
        else:
            n_segs = max(2, int(round(dur / 3.5)))
            total_frames = _n_frames(dur, fps)
            base_f, extra_f = divmod(total_frames, n_segs)
            seg_specs = [(idx % len(pool), base_f + (1 if idx < extra_f else 0)) for idx in range(n_segs)]
        seg_paths: List[Path] = []
        cursor: Dict[int, float] = {}
        for idx, (k, nf) in enumerate(seg_specs):
            mp, st = pool[k]
            seg_len = nf / fps
            total_mp = clip_guard.source_duration(mp) or 0.0
            avail = total_mp - st if total_mp else 0.0
            if total_mp and avail <= 0.05:
                st, avail = 0.0, total_mp
            off = cursor.get(k, 0.0)
            if avail > 0.05 and off + seg_len > avail:
                # 同一条素材已经用到末尾：回到开头，不再把入点推过素材末尾（-ss 越界会出 0 帧）
                off = 0.0
            start = st + off
            cursor[k] = off + seg_len
            sp = seg_dir / f"clip_{idx:02d}.mp4"
            _prepare_clean_clip(mp, sp, width=width, height=height, duration_s=seg_len, start_s=start, fps=fps, grade_id="none", push_pct_per_s=0.6 if idx % 2 == 0 else -0.5, vignette=False, exact_frames=nf, subject_framing=subject_framing)
            seg_paths.append(sp)
        lst = seg_dir / "concat.txt"
        lst.write_text("".join(f"file '{sp.resolve()}'\n" for sp in seg_paths), encoding="utf-8")
        ffmpeg_compat.run(
            [
                "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                "-f", "concat", "-safe", "0", "-i", str(lst),
                "-frames:v", str(_n_frames(dur, fps)),
                "-c:v", "libx264", "-crf", "17", "-preset", "veryfast",
                "-pix_fmt", "yuv420p", "-colorspace", "bt709",
                str(out_raw),
            ],
            check=True,
        )
        p["_has_live_footage"] = True
    elif len(pool) == 1:
        mp, st = pool[0]
        _prepare_clean_clip(mp, out_raw, width=width, height=height, duration_s=dur, start_s=st, fps=fps, grade_id="none", push_pct_per_s=0.5, vignette=False, subject_framing=subject_framing)
        p["_has_live_footage"] = True
    else:
        sub_mode = str(p.get("sub_mode") or "fitness_coach").lower()
        bg_hex = "#F4F0E6" if sub_mode == "poetic_craft" else ("#12161F" if sub_mode == "fitness_coach" else "#0E1015")
        _make_solid_canvas(out_raw, width=width, height=height, fps=fps, dur=dur, hex_color=bg_hex)
        p["_has_live_footage"] = False

    return out_raw, p


def render_footage_edit_batch(
    scenes: List[Dict[str, Any]],
    style: Dict[str, Any],
    work_dir: Path,
    *,
    fps: int = 30,
    concurrency: int = 3,
    plan_token: Optional[str] = None,
) -> List[Path]:
    """Render a batch of Engine 1 (`footage_edit`) scenes: ffmpeg video edit + Chrome transparent HUD overlay."""
    require_fe_primitives_enabled()
    scenes_dir = work_dir / "scenes"
    overlays_dir = work_dir / "overlays"
    fe_work = work_dir / "fe_work"
    qa_dir = work_dir / "scene_qa"
    scenes_dir.mkdir(parents=True, exist_ok=True)
    overlays_dir.mkdir(parents=True, exist_ok=True)
    fe_work.mkdir(parents=True, exist_ok=True)
    qa_dir.mkdir(parents=True, exist_ok=True)

    grade_id = str(style.get("color_grade") or "documentary_dark")
    is_light_style = str(style.get("tone") or "").lower() == "light"
    hud_jobs: List[Dict[str, Any]] = []
    out_clips: List[Path] = []

    for sc in scenes:
        w, h = (1920, 1080) if sc["ratio"] == "16x9" else (1080, 1920)
        tid = sc["template_id"]
        clip_path = scenes_dir / f"{sc['id']}.mp4"
        out_clips.append(clip_path)

        if tid == "FE_12_evidence_over_presenter":
            base_vid, hud_props = _render_fe_12_evidence_over_presenter(sc, fe_work, width=w, height=h, fps=fps, grade_id=grade_id)
            has_live_bg, canvas_bg = True, None
        elif tid == "FE_13_vertical_shell_presenter":
            base_vid, hud_props = _render_fe_13_vertical_shell_presenter(sc, fe_work, width=w, height=h, fps=fps, grade_id=grade_id)
            has_live_bg, canvas_bg = True, None
        elif tid == "FE_14_whiteboard_progressive":
            base_vid, hud_props = _render_fe_14_whiteboard_progressive(sc, fe_work, width=w, height=h, fps=fps, grade_id=grade_id)
            wb_theme = str(hud_props.get("theme") or "paper_cream").lower()
            if "parchment" in wb_theme:
                canvas_bg = "#F6F1E7"
            elif "clinical" in wb_theme:
                canvas_bg = "#F8FAFC"
            elif "dark_editorial" in wb_theme:
                canvas_bg = "#0F141D"
            elif "chalk" in wb_theme or "dark" in wb_theme:
                canvas_bg = "#1B2026"
            else:
                canvas_bg = "#FDFDFB"
            has_live_bg = False
        elif tid == "FE_15_meme_essay_stream":
            base_vid, hud_props = _render_fe_15_meme_essay_stream(sc, fe_work, width=w, height=h, fps=fps, grade_id=grade_id)
            has_live_bg, canvas_bg = False, "#000000"
        elif tid == "FE_16_cinema_letterbox_commentary":
            base_vid, hud_props = _render_fe_16_cinema_letterbox_commentary(sc, fe_work, width=w, height=h, fps=fps, grade_id=grade_id)
            has_live_bg = bool(hud_props.get("_has_live_video"))
            canvas_bg = None if has_live_bg else "#050608"
        elif tid == "FE_17_screen_demo_zoom":
            base_vid, hud_props = _render_fe_17_screen_demo_zoom(sc, fe_work, width=w, height=h, fps=fps, grade_id=grade_id)
            has_live_bg = bool(hud_props.get("_has_live_screen") or hud_props.get("_pip_rect"))
            canvas_bg = None if has_live_bg else "#0D1117"
        elif tid == "FE_18_product_spec_compare":
            base_vid, hud_props = _render_fe_18_product_spec_compare(sc, fe_work, width=w, height=h, fps=fps, grade_id=grade_id)
            has_live_bg = bool(hud_props.get("_has_live_video") or hud_props.get("_dual_live_compare"))
            canvas_bg = None if has_live_bg else ("#F3F5F8" if str(hud_props.get("theme") or "").lower() == "light_review" else "#0B0D12")
        elif tid == "FE_19_tactics_telestrator":
            base_vid, hud_props = _render_fe_19_tactics_telestrator(sc, fe_work, width=w, height=h, fps=fps, grade_id=grade_id)
            has_live_bg = bool(hud_props.get("_has_match_video"))
            canvas_bg = None if has_live_bg else "#0A1018"
        elif tid == "FE_20_dual_speaker_podcast":
            base_vid, hud_props = _render_fe_20_dual_speaker_podcast(sc, fe_work, width=w, height=h, fps=fps, grade_id=grade_id)
            has_live_bg = bool(hud_props.get("_dual_cam_layout") or hud_props.get("_single_cam_interview"))
            canvas_bg = None if has_live_bg else "#111012"
        elif tid == "FE_21_cinematic_vlog_coach":
            base_vid, hud_props = _render_fe_21_cinematic_vlog_coach(sc, fe_work, width=w, height=h, fps=fps, grade_id=grade_id)
            has_live_bg = bool(hud_props.get("_has_live_footage"))
            sm21 = str(hud_props.get("sub_mode") or "fitness_coach").lower()
            canvas_bg = None if has_live_bg else ("#F4F0E6" if sm21 == "poetic_craft" else ("#12161F" if sm21 == "fitness_coach" else "#0E1015"))
        else:
            raise ValueError(f"出片只认逐词导演的原语 FE_12–FE_21，收到 '{tid}'：请先调 plan_video，把它返回的 draft_spec 原样交给 create_video")

        # Normalize captions for footage_hud.html
        caps = sc.get("captions")
        if not caps and sc.get("caption"):
            caps = [{
                "t0": 0.08,
                "t1": max(0.25, float(sc["duration_s"]) - 0.10),
                "text": str(sc["caption"]),
                "sub": str(sc.get("caption_sub") or ""),
                "highlight": str(sc.get("caption_highlight") or ""),
            }]

        emit_alpha = has_live_bg or (os.environ.get("MEDIAR_EMIT_ALPHA_OVERLAY") == "1")
        hud_spec = {
            "template_id": tid,
            "ratio": sc["ratio"],
            "duration_s": float(sc["duration_s"]),
            "accent": sc.get("caption_accent") or style.get("accent") or "#FF6A00",
            "props": hud_props,
            "captions": caps or [],
            **({"canvas_bg": canvas_bg} if (not emit_alpha and canvas_bg) else {}),
        }
        if emit_alpha:
            ov_mov = overlays_dir / f"{sc['id']}_overlay.mov"
            sc["tracks"] = {"v1": str(base_vid.resolve()), "v2": str(ov_mov.resolve())}
            hud_jobs.append({
                "id": sc["id"],
                "mode": "clip",
                "stageShell": str(FOOTAGE_HUD_HTML),
                "width": w,
                "height": h,
                "fps": fps,
                "durationS": float(sc["duration_s"]),
                "frames": _n_frames(float(sc["duration_s"]), fps),
                "omitBackground": True,
                "bgVideo": str(base_vid),
                "outOverlayMov": str(ov_mov),
                "templateSpec": hud_spec,
                "outVideo": str(clip_path),
                "outPath": str(clip_path),
                "qaPath": str(qa_dir / f"{sc['id']}_layout.json"),
            })
        else:
            # Pure HTML-canvas scene (no live video behind HUD): direct opaque MJPEG pipe + parallel frame chunking (5-10x faster, zero 600MB ProRes temp bloat)
            sc["tracks"] = {"v1": str(clip_path.resolve())}
            hud_jobs.append({
                "id": sc["id"],
                "mode": "clip",
                "stageShell": str(FOOTAGE_HUD_HTML),
                "width": w,
                "height": h,
                "fps": fps,
                "durationS": float(sc["duration_s"]),
                "frames": _n_frames(float(sc["duration_s"]), fps),
                "omitBackground": False,
                "templateSpec": hud_spec,
                "outVideo": str(clip_path),
                "outPath": str(clip_path),
                "qaPath": str(qa_dir / f"{sc['id']}_layout.json"),
            })

    if hud_jobs:
        tids = sorted({str(j["templateSpec"]["template_id"]) for j in hud_jobs if j["templateSpec"].get("template_id")})
        bundle = brain_client.fetch_render_bundle("footage_edit", tids, plan_token=plan_token)
        with EphemeralRenderServer({"footage_edit": bundle}) as srv:
            shell_url = srv.shell_url("footage_edit")
            for j in hud_jobs:
                j["stageShell"] = shell_url
                j["templateSpec"] = srv.rewrite_spec_media(j["templateSpec"], base_dir=work_dir)
            jobs_file = fe_work / "render_jobs_fe.json"
            jobs_file.write_text(json.dumps(hud_jobs, ensure_ascii=False, indent=2), encoding="utf-8")
            node_bin = ffmpeg_compat.resolve("node") or "node"
            eff_conc = max(4, int(concurrency or 3)) if len(hud_jobs) <= 2 else max(1, min(concurrency, len(hud_jobs)))
            r = ffmpeg_compat.run(
                [node_bin, str(CHROME_HTML_RENDERER), "--jobs", str(jobs_file), "--concurrency", str(eff_conc)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            if r.returncode != 0:
                raise RuntimeError(f"引擎 1 HUD Chrome 合成失败（exit {r.returncode}）：\n{r.stderr[-1500:]}\n{r.stdout[-800:]}")
    return out_clips
