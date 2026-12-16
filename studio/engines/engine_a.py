#!/usr/bin/env python3
"""engine_a.py — Mediar Engine A v6.16 local 4-modality renderer (zero numpy / zero PIL + .fcproj export)."""
from __future__ import annotations

import argparse
import array
import copy
import hashlib
import json
import math
import os
import re
import shutil
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from studio import CHROME_HTML_RENDERER, brain_client, ffmpeg_compat
import studio.brand as studio_brand
from studio.engines import engine_a_subtitles as sub_a
from studio.local_render_server import EphemeralRenderServer
from studio.qa.aesthetic_review import build_contact_sheet, compact_contact_sheet_jpg

VERSION = "v6.16"
FPS, SR = sub_a.FPS, sub_a.SR
SPF = sub_a.SPF
TICKS_PER_SEC = 254_016_000_000
TPF = TICKS_PER_SEC // FPS

RATIO_DIMS = {"9x16": (1080, 1920), "16x9": (1920, 1080)}
RATIO_LABEL = {"9x16": "9:16", "16x9": "16:9"}
SAFE = {"9x16": (68, 1012, 210, 1296), "16x9": (88, 1832, 76, 868)}
SUB_CFG = {
    "9x16": {"px": 90, "y_center": 1388, "max_units": 10.0, "stroke": 4.5, "highlight": False},
    "16x9": {"px": 104, "y_center": 960, "max_units": 15.0, "stroke": 5.0, "highlight": True},
}
LIGHT_CANVASES = {"CV_04_warm_cotton_studio", "CV_06_ft_salmon_editorial", "CV_07_apple_silver_studio"}
DEFAULT_MASTER_CANVAS = "CV_01_navy_twill_fabric"
MASTER_PALETTE_NAMES = {
    "P1_cupertino_blue": "银钛科技蓝 (Cupertino Pro)",
    "P2_titanium_gold": "银灰沙漠钛金 (Titanium Gold)",
    "P3_swiss_editorial": "冷瓷瑞士绯红 (Swiss Editorial)",
    "P_brand": "创作者专属品牌主色",
}
PALETTE_ALIASES = {
    "a": "P1_cupertino_blue", "p1": "P1_cupertino_blue", "blue": "P1_cupertino_blue", "p1_cupertino_blue": "P1_cupertino_blue",
    "b": "P2_titanium_gold", "p2": "P2_titanium_gold", "gold": "P2_titanium_gold", "p2_titanium_gold": "P2_titanium_gold",
    "c": "P3_swiss_editorial", "p3": "P3_swiss_editorial", "red": "P3_swiss_editorial", "p3_swiss_editorial": "P3_swiss_editorial",
    "p_brand": "P_brand", "brand": "P_brand",
}
KNOWN_TEMPLATES = (
    "CV_01_navy_twill_fabric", "CV_02_velvet_pleated_blue", "CV_03_slate_ticker_stardust", "CV_04_warm_cotton_studio",
    "CV_05_cosmos_obsidian_gold", "CV_06_ft_salmon_editorial", "CV_07_apple_silver_studio",
    "KT_01_hero_z_serif", "KT_02_halftone_number_slam", "KT_03_directional_wipe_ribbon", "KT_04_staggered_glass_pills",
    "KT_05_hanazi_spring_stamp", "KT_06_bezier_marker_callout", "KT_07_host_chest_hud", "KT_08_chronicle_year_quote",
    "CH_01_horizontal_bar_race", "CH_02_treemap_mystery_flip", "CH_03_dot_matrix_dissolve", "CH_04_annotated_trend_curve",
    "CH_05_equation_cost_ledger", "CH_06_quadrant_tier_matrix", "CH_07_magnitude_versus_discs",
    "DS_01_document_optical_loupe", "DS_02_narrow_web_scroll_spotlight", "DS_03_newspaper_clipping_cascade",
    "DS_04_css3d_perspective_cards", "DS_05_terminal_code_benchmark",
    "MC_01_chip_parallel_architecture", "MC_02_split_versus_duel", "MC_03_causal_beam_network",
    "MC_04_timeline_milestone_track", "MC_05_three_laws_dock_and_vote",
    "IM_01_grounded_cutout_poster", "IM_02_polaroid_collage_drop", "IM_03_meme_gif_reaction_stage",
    "OV_01_circle_callout", "OV_02_underline_stroke", "OV_03_arrow_connector", "OV_04_outline_box",
    "OV_05_transparent_bar_compare", "OV_06_transparent_line_compare", "OV_07_number_roll",
    "OV_08_check_cross", "OV_09_keyword_pop", "OV_10_magnifier_loupe",
)
KNOWN_PREFIX = {t[:5]: t for t in KNOWN_TEMPLATES}

HOLD_MIN, HOLD_MAX, MULTI_BEAT_HOLD_MAX = 1.05, 2.5, 4.8
STAGE_HOLD_MIN, STAGE_HOLD_MAX = 1.8, 6.2
MEME_HOLD_MIN, MEME_HOLD_MAX = 1.2, 3.2
CUT_LEAD_S = 0.16
SHOT_MIN_F, SHOT_MAX_F, BREATH_SHOT_MIN_F = 36, 78, 24
INTER_OVERLAY_GAP_S = 0.10
ACCENT_MIN_SPACING_S = 24.0
BROLL_PUSH_PCT = 1.9
BROLL_PUSH_ORDER = (1, 1, -1, 1, -1)

STAGE_BASE_DEFAULT = "footage"
BACKDROP_SKIP = {"MC_02_split_versus_duel", "IM_03_meme_gif_reaction_stage"}
BACKDROP_TINT = {"light": 0.80, "dark": 0.60}
BACKDROP_LOOK = {"light": "eq=saturation=0.40", "dark": "eq=saturation=0.85"}
BACKDROP_BLUR_PX, BACKDROP_SHOT_MAX_S, BACKDROP_SLOW_MAX, BACKDROP_MIN_SHOT_S = 4.0, 5.5, 1.5, 1.5

VERIFIED_CLIP_KINDS = {"screen_recording", "document", "close_up_object", "verified_target", "ui_demo"}
SUBJECT_ANCHORED = {"OV_01_circle_callout", "OV_03_arrow_connector", "OV_04_outline_box", "OV_10_magnifier_loupe", "KT_06_bezier_marker_callout"}
DEFAULT_HOLD = {
    "OV_01_circle_callout": 1.6, "OV_02_underline_stroke": 1.6, "OV_03_arrow_connector": 1.6,
    "OV_04_outline_box": 1.7, "OV_05_transparent_bar_compare": 2.3, "OV_06_transparent_line_compare": 2.3,
    "OV_07_number_roll": 1.8, "OV_08_check_cross": 1.45, "OV_09_keyword_pop": 1.5, "OV_10_magnifier_loupe": 1.9,
    "KT_01_hero_z_serif": 2.2, "KT_02_halftone_number_slam": 3.0, "KT_03_directional_wipe_ribbon": 2.1,
    "KT_04_staggered_glass_pills": 2.6, "KT_05_hanazi_spring_stamp": 1.8, "KT_06_bezier_marker_callout": 1.9,
    "KT_07_host_chest_hud": 3.0, "KT_08_chronicle_year_quote": 2.6,
}

_HAS_PERSPECTIVE: Optional[bool] = None
_PROBE_WH: Dict[str, Tuple[int, int]] = {}
_PROBE_DUR: Dict[str, float] = {}


def _sh(cmd: List[str]) -> Any:
    r = ffmpeg_compat.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        raise RuntimeError(f"command failed ({cmd[0]}): {(r.stderr or r.stdout)[-2000:]}")
    return r


def _has_perspective() -> bool:
    global _HAS_PERSPECTIVE
    if _HAS_PERSPECTIVE is None:
        r = ffmpeg_compat.run(["ffmpeg", "-filters"], capture_output=True, text=True, errors="ignore")
        _HAS_PERSPECTIVE = any(" perspective " in ln for ln in (r.stdout or "").splitlines())
    return _HAS_PERSPECTIVE


def probe_wh(p: Path) -> Tuple[int, int]:
    k = str(p.resolve())
    if k not in _PROBE_WH:
        r = _sh(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height", "-of", "csv=p=0", str(p)])
        w, h = r.stdout.strip().split(",")[:2]
        _PROBE_WH[k] = (int(w), int(h))
    return _PROBE_WH[k]


def probe_dur(p: Path) -> float:
    k = str(p.resolve())
    if k not in _PROBE_DUR:
        r = _sh(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(p)])
        _PROBE_DUR[k] = float(r.stdout.strip() or 0.0)
    return _PROBE_DUR[k]


def count_frames(p: Path) -> int:
    r = _sh(["ffprobe", "-v", "error", "-count_packets", "-select_streams", "v:0", "-show_entries", "stream=nb_read_packets", "-of", "csv=p=0", str(p)])
    return int((r.stdout.strip().split(",") or ["0"])[0] or 0)


def resolve_template_id(raw: str) -> str:
    s = str(raw or "").strip()
    if s in KNOWN_TEMPLATES:
        return s
    if s[:5].upper() in KNOWN_PREFIX:
        return KNOWN_PREFIX[s[:5].upper()]
    raise KeyError(f"unknown Engine A template: {raw}")


def resolve_palette_id(raw: str, has_brand: bool) -> str:
    if raw:
        low = raw.strip().lower()
        if low in PALETTE_ALIASES:
            return PALETTE_ALIASES[low]
        for k in MASTER_PALETTE_NAMES:
            if k.lower() == low:
                return k
    return "P_brand" if has_brand else "P1_cupertino_blue"


def brand_accent_hex(eff_brand: Dict[str, Any]) -> str:
    if eff_brand.get("accent_hex"):
        return str(eff_brand["accent_hex"]).upper()
    t = studio_brand.ENGINE_S_THEMES.get(str(eff_brand.get("theme") or ""))
    return str(t["accent"]).upper() if t else "#3B82F6"


def push_filter(push: Optional[float], L: float, out_wh: Optional[Tuple[int, int]] = None) -> str:
    r = float(push or 0) / 100.0
    if abs(r) < 1e-6:
        return ""
    if _has_perspective():
        sec = f"(in/{FPS})" if r > 0 else f"({L:.3f}-in/{FPS})"
        z = f"(1+{abs(r):.5f}*{sec})"
        x0, x1, y0, y1 = f"W/2-W/(2*{z})", f"W/2+W/(2*{z})", f"H/2-H/(2*{z})", f"H/2+H/(2*{z})"
        return f"perspective=x0='{x0}':y0='{y0}':x1='{x1}':y1='{y0}':x2='{x0}':y2='{y1}':x3='{x1}':y3='{y1}':interpolation=cubic:eval=frame,"
    w, h = out_wh or (1920, 1080)
    nf = max(1, int(round(L * FPS)))
    z_expr = f"1+{abs(r):.5f}*(on/{FPS})" if r > 0 else f"1+{abs(r):.5f}*({L:.3f}-on/{FPS})"
    return f"scale={w*2}:{h*2},zoompan=z='{z_expr}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d=1:s={w}x{h}:fps={FPS},"


def cover_upscale(src_wh: Tuple[int, int], ratio: str) -> float:
    W, H = RATIO_DIMS[ratio]
    return max(W / max(1, src_wh[0]), H / max(1, src_wh[1]))


def is_clip_verified_target(clip: Dict) -> bool:
    return bool(clip.get("verified_visual_target")) or str(clip.get("clip_kind") or "").lower() in VERIFIED_CLIP_KINDS


def framing(src_wh: Tuple[int, int], ratio: str, mode: str, focus_x: float, max_up: float) -> Dict:
    W, H = RATIO_DIMS[ratio]
    sw, sh = src_wh
    if mode == "stage_native":
        return {"mode": "stage_native", "s": 1.0, "fw": W, "fh": H, "crop_x": 0, "crop_y": 0, "place_y": 0, "out_w": W, "out_h": H}
    s = max(W / max(1, sw), H / max(1, sh))
    fw, fh = sw * s, sh * s
    cx = min(max(focus_x * fw - W / 2, 0), max(0.0, fw - W))
    cy = max(0.0, (fh - H) / 2)
    return {"mode": "cover", "s": s, "fw": int(round(fw)), "fh": int(round(fh)), "crop_x": int(round(cx)), "crop_y": int(round(cy)), "place_y": 0, "out_w": W, "out_h": H}


def map_focus(fxy: List[float], g: Dict) -> List[float]:
    W, H = g["out_w"], g["out_h"]
    x = (fxy[0] * g["fw"] - g["crop_x"] + g.get("place_x", 0)) / W
    y = (fxy[1] * g["fh"] - g["crop_y"] + g.get("place_y", 0)) / H
    return [round(min(0.92, max(0.08, x)), 4), round(min(0.90, max(0.10, y)), 4)]


def encode_piece(src: Path, frames: int, g: Dict, out: Path, ss: float = 0.0, pre: str = "") -> None:
    W, H = g["out_w"], g["out_h"]
    if g["mode"] == "stage_native":
        vf = f"{pre}scale={W}:{H}:flags=lanczos,fps={FPS},format=yuv420p"
    else:
        vf = f"{pre}scale={g['fw']}:{g['fh']}:flags=lanczos,crop={W}:{H}:{g['crop_x']}:{g['crop_y']},fps={FPS},eq=contrast=1.03:saturation=1.05,format=yuv420p"
    vf += ",tpad=stop_mode=clone:stop_duration=0.2,setsar=1"
    cmd = ["ffmpeg", "-y", "-nostdin", "-v", "error"]
    if ss > 0:
        cmd += ["-ss", f"{ss:.3f}"]
    cmd += ["-i", str(src), "-vf", vf, "-frames:v", str(frames), "-r", str(FPS), "-video_track_timescale", "30000", "-an",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "15", "-colorspace", "bt709", str(out)]
    _sh(cmd)


class ClipsShort(RuntimeError):
    """实拍素材不够：clips.json 里能用的（文件在、够长、互不重复）都用完了。是素材的问题，不是程序出错。"""

    def __init__(self, ratio: str, used: int, total: int, need_s: float):
        self.ratio, self.used, self.total, self.need_s = ratio, used, total, round(need_s, 2)
        super().__init__(
            f"[{ratio}] 实拍素材不够：clips.json 里能用的 {used}/{total} 条都用过了，"
            f"下一个实拍镜头还要一条至少 {self.need_s} 秒、没用过的素材"
        )


class ClipPicker:
    def __init__(self, case_dir: Path, clips: List[Dict], ratio: str, max_upscale: float):
        self.case_dir, self.clips, self.ratio, self.max_up = case_dir, clips, ratio, max_upscale
        self.used: set = set()
        self.skipped: List[Dict] = []
        self._noncompliant: set = set()
        self.degraded: List[Dict] = []

    def _path(self, c: Dict) -> Path:
        p = Path(c.get("path") or c.get("file"))
        return p if p.is_absolute() else (self.case_dir / p)

    def pick(self, min_frames: int) -> Dict:
        for c in self.clips:
            if c["id"] in self.used or c["id"] in self._noncompliant or not self._path(c).is_file():
                continue
            dur = float(c.get("duration_s") or probe_dur(self._path(c)))
            if dur * FPS + 1 < min_frames:
                continue
            up = cover_upscale(probe_wh(self._path(c)), self.ratio)
            if up > self.max_up + 1e-6:
                self._noncompliant.add(c["id"])
                self.skipped.append({"clip_id": c["id"], "upscale": round(up, 3)})
                continue
            self.used.add(c["id"])
            return {**c, "_mode": "cover", "_upscale": round(up, 3)}
        for c in self.clips:
            if c["id"] in self.used or not self._path(c).is_file():
                continue
            dur = float(c.get("duration_s") or probe_dur(self._path(c)))
            if dur * FPS + 1 < min_frames:
                continue
            self.used.add(c["id"])
            up = cover_upscale(probe_wh(self._path(c)), self.ratio)
            self.degraded.append({"clip_id": c["id"], "upscale": round(up, 3)})
            return {**c, "_mode": "cover", "_upscale": round(up, 3)}
        raise ClipsShort(self.ratio, len(self.used), len(self.clips), min_frames / FPS)


def _find_cue(text: str, cue: str, start_from: int, occurrence: int = 1) -> int:
    pos, frm = -1, start_from
    for _ in range(max(1, occurrence)):
        pos = text.find(cue, frm)
        if pos < 0:
            break
        frm = pos + 1
    if pos < 0 and start_from > 0:
        pos = text.find(cue)
    if pos < 0:
        # 稿子里的 % · $ ℃ 这类符号对齐时不念、不进逐字时间：只按念出来的字（汉字、字母、数字）再找一次
        keep = [k for k, ch in enumerate(text) if ch.isalnum()]
        flat = "".join(text[k] for k in keep)
        needle = "".join(ch for ch in cue if ch.isalnum())
        if needle:
            start_clean = sum(1 for k in keep if k < start_from)
            p = flat.find(needle, start_clean)
            if p < 0:
                p = flat.find(needle)
            if p >= 0:
                pos = keep[p]
    return pos


def _infer_sub_beats(tid: str, props: Dict) -> int:
    for key in ("items", "rows", "blocks", "bars", "laws", "nodes", "cards", "clips", "clippings", "lines", "milestones", "series"):
        val = props.get(key)
        if isinstance(val, list) and len(val) >= 2:
            return min(5, len(val))
    return 2 if tid.startswith(("CH_", "DS_", "MC_")) else 1


def _event_kind(tid: str, props: Dict) -> str:
    if tid.startswith("KT_") and tid != "KT_06_bezier_marker_callout":
        return "text"
    if tid in ("OV_09_keyword_pop", "OV_07_number_roll", "OV_05_transparent_bar_compare", "OV_06_transparent_line_compare"):
        return "text"
    if tid == "OV_02_underline_stroke" and (props.get("text") or props.get("label")):
        return "text"
    return "text" if props.get("label") else "graphic"


def plan_segment_stages(seg_id: str, aln: Dict, seg_dur: float, spec: Dict, av_span: Optional[Tuple[float, float]], master_canvas_id: str) -> Tuple[List[Dict], List[Dict]]:
    raw_stages = (spec.get("stages") or {}).get(seg_id) or []
    if not raw_stages:
        return [], []
    text = "".join(aln["chars"])
    starts, ends = aln["starts"], aln["ends"]
    cursor, cands, dropped = 0, [], []
    for idx, st in enumerate(raw_stages):
        cue = str(st.get("cue") or "")
        pos = _find_cue(text, cue, cursor, int(st.get("occurrence", 1))) if cue else -1
        if pos < 0:
            dropped.append({"seg_id": seg_id, "cue": cue, "template_id": st.get("template_id"), "spoken_t": None, "reason": "stage_cue_not_in_alignment"})
            continue
        cursor = pos + 1
        spoken_t = float(starts[pos])
        gif_path = str(st.get("gif_path") or st.get("meme_path") or "").strip()
        raw_tid = str(st.get("template_id") or ("IM_03_meme_gif_reaction_stage" if gif_path else ""))
        try:
            tid = resolve_template_id(raw_tid) if raw_tid else "IM_03_meme_gif_reaction_stage"
        except KeyError:
            dropped.append({"seg_id": seg_id, "cue": cue, "template_id": raw_tid, "spoken_t": round(spoken_t, 3), "reason": "unknown_stage_template"})
            continue
        if tid.startswith("OV_"):
            dropped.append({"seg_id": seg_id, "cue": cue, "template_id": tid, "spoken_t": round(spoken_t, 3), "reason": "ov_belongs_in_overlays"})
            continue
        modality = str(st.get("modality") or ("meme_gif" if (gif_path or tid == "IM_03_meme_gif_reaction_stage") else "template_stage"))
        if modality not in ("template_stage", "meme_gif"):
            modality = "template_stage"
        props = copy.deepcopy(dict(st.get("props") or {}))
        if modality == "meme_gif" and tid == "IM_03_meme_gif_reaction_stage":
            pl = str(props.get("punchline") or "").strip()
            if not pl or (len(pl) >= 4 and pl in text[max(0, pos - 6) : min(len(text), pos + 24)]):
                props["punchline"] = ""
        end_cue = str(st.get("end_cue") or "").strip()
        if end_cue:
            epos = _find_cue(text, end_cue, pos)
            raw_end = (float(ends[min(len(ends) - 1, epos + len(end_cue) - 1)]) + 0.08) if epos >= 0 else (spoken_t + float(st.get("hold_s") or 3.0))
            hold = raw_end - spoken_t
        else:
            hold = float(st.get("hold_s") or (2.0 if modality == "meme_gif" else 3.2))
        hold = max(MEME_HOLD_MIN, min(MEME_HOLD_MAX, hold)) if modality == "meme_gif" else max(STAGE_HOLD_MIN, min(STAGE_HOLD_MAX, hold))
        t0, t1 = max(0.0, spoken_t - 0.08), min(seg_dur, max(0.0, spoken_t - 0.08) + hold)
        if av_span:
            av0, av1 = av_span
            if av0 < t1 and av1 > t0:
                min_m = MEME_HOLD_MIN if modality == "meme_gif" else STAGE_HOLD_MIN
                if t0 < av0 and av0 - t0 >= min_m:
                    t1 = av0
                elif t1 > av1 and seg_dur - av1 >= min_m:
                    t0, t1 = av1, min(seg_dur, av1 + hold)
                else:
                    dropped.append({"seg_id": seg_id, "cue": cue, "template_id": tid, "spoken_t": round(spoken_t, 3), "reason": "stage_overlaps_avatar"})
                    continue
        f0, f1 = max(0, int(round(t0 * FPS))), min(int(round(seg_dur * FPS)), int(round(t1 * FPS)))
        if f1 - f0 < int(round((MEME_HOLD_MIN if modality == "meme_gif" else 1.5) * FPS)):
            dropped.append({"seg_id": seg_id, "cue": cue, "template_id": tid, "spoken_t": round(spoken_t, 3), "reason": "stage_too_short"})
            continue
        cands.append({
            "seg_id": seg_id, "order": idx, "cue_text": cue, "spoken_t": round(spoken_t, 4),
            "f0": f0, "f1": f1, "t0": round(f0 / FPS, 3), "t1": round(f1 / FPS, 3),
            "modality": modality, "template_id": tid, "canvas_id": str(st.get("canvas_id") or master_canvas_id or DEFAULT_MASTER_CANVAS),
            "props": props, "gif_path": gif_path, "meme_mode": str(st.get("meme_mode") or "framed_4x3_dimmed"),
            "sub_beats": max(1, int(st.get("sub_beats") or (1 if modality == "meme_gif" else _infer_sub_beats(tid, props)))),
            "accent": bool(st.get("accent", modality == "meme_gif" or tid.startswith("CH_"))),
            "base": st.get("base"), "bg": st.get("bg"), "tint": st.get("tint"), "blur": st.get("blur"),
        })
    cands.sort(key=lambda x: x["f0"])
    planned: List[Dict] = []
    for c in cands:
        if planned and c["f0"] < planned[-1]["f1"]:
            prev_min = int(round((MEME_HOLD_MIN if planned[-1]["modality"] == "meme_gif" else 1.5) * FPS))
            if c["f0"] - planned[-1]["f0"] >= prev_min:
                planned[-1]["f1"] = c["f0"]
                planned[-1]["t1"] = round(c["f0"] / FPS, 3)
            else:
                dropped.append({"seg_id": seg_id, "cue": c["cue_text"], "template_id": c["template_id"], "spoken_t": c["spoken_t"], "reason": "stage_overlap"})
                continue
        planned.append(c)
    return planned, dropped


def plan_segment_overlays(seg_id: str, aln: Dict, seg_dur: float, spec: Dict, av_span: Optional[Tuple[float, float]], stages: List[Dict]) -> Tuple[List[Dict], List[Dict]]:
    explicit = (spec.get("overlays") or {}).get(seg_id) or []
    if not explicit:
        return [], []
    text = "".join(aln["chars"])
    starts, ends = aln["starts"], aln["ends"]
    pool, dropped, cursor = [], [], 0
    for i, ev in enumerate(explicit):
        cue = str(ev.get("cue") or "")
        raw_tid = str(ev.get("template_id") or "")
        pos = _find_cue(text, cue, cursor, int(ev.get("occurrence", 1))) if cue else -1
        if pos < 0:
            dropped.append({"seg_id": seg_id, "cue": cue, "template_id": raw_tid, "spoken_t": None, "reason": "cue_not_in_alignment"})
            continue
        try:
            tid = resolve_template_id(raw_tid)
        except KeyError:
            dropped.append({"seg_id": seg_id, "cue": cue, "template_id": raw_tid, "spoken_t": round(float(starts[pos]), 3), "reason": "unknown_template"})
            continue
        cursor = pos + 1
        pool.append({
            "spoken_t": float(starts[pos]), "pos": pos, "cue": cue, "end_cue": str(ev.get("end_cue") or "").strip(),
            "template_id": tid, "props": copy.deepcopy(dict(ev.get("props") or {})),
            "focus_xy_norm": ev.get("focus_xy_norm"), "hold_s": ev.get("hold_s"), "order": i,
            "verified_visual_target": bool(ev.get("verified_visual_target", False)),
            "accent": bool(ev.get("accent", tid in ("OV_07_number_roll", "OV_08_check_cross", "KT_02_halftone_number_slam", "KT_05_hanazi_spring_stamp"))),
        })
    pool.sort(key=lambda x: x["spoken_t"])
    events: List[Dict] = []
    for i, c in enumerate(pool):
        tid = c["template_id"]
        in_av = bool(av_span and av_span[0] - 0.05 <= c["spoken_t"] <= av_span[1])
        if in_av and tid in SUBJECT_ANCHORED:
            kw = str(c["props"].get("label") or c["props"].get("text") or c["cue"]).strip()[:8]
            if not kw:
                dropped.append({"seg_id": seg_id, "cue": c["cue"], "template_id": tid, "spoken_t": round(c["spoken_t"], 3), "reason": "subject_anchor_on_avatar"})
                continue
            tid, c["props"], c["focus_xy_norm"] = "OV_09_keyword_pop", {"text": kw}, None
        raw_spoken_t = round(float(c["spoken_t"]), 4)
        t0 = round(int(round(c["spoken_t"] * FPS)) / FPS, 3)
        cov = next((st for st in stages if st["t0"] - 0.12 <= t0 < st["t1"] - 0.08), None)
        if cov:
            dropped.append({"seg_id": seg_id, "cue": c["cue"], "template_id": tid, "spoken_t": t0, "reason": f"covered_by_stage:{cov['template_id']}"})
            continue
        end_cue = c["end_cue"]
        is_multi = bool(end_cue) or tid.startswith("KT_") or any(k.endswith("_cue") for k in c["props"]) or any(isinstance(c["props"].get(lk), list) and len(c["props"][lk]) >= 2 for lk in sub_a._SUB_LIST_KEYS)
        h_max = MULTI_BEAT_HOLD_MAX if is_multi else HOLD_MAX
        if end_cue:
            epos = _find_cue(text, end_cue, int(c["pos"]))
            raw_end = (float(ends[min(len(ends) - 1, epos + len(end_cue) - 1)]) + 0.24) if epos >= 0 else (t0 + float(c["hold_s"] or DEFAULT_HOLD.get(tid, 2.2)))
            hold = raw_end - t0
        else:
            hold = float(c["hold_s"] or DEFAULT_HOLD.get(tid, 1.6))
        hold = max(HOLD_MIN, min(h_max, hold))
        nxt_ov = pool[i + 1]["spoken_t"] if i + 1 < len(pool) else seg_dur + 99
        nxt_st = min([st["t0"] for st in stages if st["t0"] > t0] or [seg_dur + 99])
        t1 = min(t0 + hold, nxt_ov - INTER_OVERLAY_GAP_S, nxt_st - 0.06, seg_dur - 0.04)
        if in_av and av_span:
            t1 = min(t1, av_span[1] - 0.04)
        if events and t0 < events[-1]["t1"] + INTER_OVERLAY_GAP_S:
            new_prev = round(t0 - INTER_OVERLAY_GAP_S, 3)
            if new_prev - events[-1]["t0"] >= HOLD_MIN:
                events[-1]["t1"] = new_prev
            else:
                dropped.append({"seg_id": seg_id, "cue": c["cue"], "template_id": tid, "spoken_t": t0, "reason": "concurrency"})
                continue
        if t1 - t0 < HOLD_MIN:
            dropped.append({"seg_id": seg_id, "cue": c["cue"], "template_id": tid, "spoken_t": t0, "reason": "hold_below_min"})
            continue
        props, beat_ts = sub_a.resolve_sub_cues_in_props(dict(c["props"]), aln, t0, t1)
        if tid == "KT_02_halftone_number_slam" and "scrim_opacity" not in props:
            props["scrim_opacity"] = 0.44
        focus_src = c["focus_xy_norm"] or props.get("focus_xy_norm")
        if tid == "OV_02_underline_stroke" and not str(props.get("text") or props.get("label") or "").strip():
            fb = re.sub(r"\s+", "", str(c["cue"] or "")).strip()
            if 1 <= len(fb) <= 8:
                props["text"] = fb
            else:
                dropped.append({"seg_id": seg_id, "cue": c["cue"], "template_id": tid, "spoken_t": t0, "reason": "empty_underline_text"})
                continue
        needs_focus = False
        if tid in SUBJECT_ANCHORED:
            lbl = str(props.get("label") or props.get("text") or "").strip()
            if not lbl or len(lbl) > 6:
                kw = str(props.get("text") or lbl or c["cue"] or "").strip()[:8]
                if not kw:
                    dropped.append({"seg_id": seg_id, "cue": c["cue"], "template_id": tid, "spoken_t": t0, "reason": "anchored_without_label"})
                    continue
                tid, props, focus_src = "OV_09_keyword_pop", {"text": kw}, None
            elif not focus_src:
                needs_focus = True
        events.append({
            "seg_id": seg_id, "t0": t0, "t1": round(t1, 3), "spoken_t": raw_spoken_t, "cue_text": c["cue"],
            "template_id": tid, "props": props, "focus_src": focus_src, "in_avatar": in_av,
            "sub_beats": max(1, len(beat_ts)), "sub_beat_times_s": beat_ts,
            "verified_visual_target": bool(c.get("verified_visual_target", False)),
            "needs_clip_focus": needs_focus, "kind": _event_kind(tid, props), "accent": c["accent"],
        })
    return events, dropped


def carve_broll_and_stage_ranges(base_ranges: List[Tuple[int, int]], stages: List[Dict]) -> Tuple[List[Tuple[int, int]], List[Dict]]:
    if not stages:
        return base_ranges, []
    stages_cp = [dict(s) for s in stages]
    broll_out, final_stages = [], []
    for rf0, rf1 in base_ranges:
        local = sorted([s for s in stages_cp if s["f0"] >= rf0 and s["f1"] <= rf1], key=lambda x: x["f0"])
        if not local:
            if rf1 > rf0:
                broll_out.append((rf0, rf1))
            continue
        if 0 < local[0]["f0"] - rf0 < BREATH_SHOT_MIN_F:
            local[0]["f0"], local[0]["t0"] = rf0, round(rf0 / FPS, 3)
        for i in range(len(local) - 1):
            if 0 < local[i + 1]["f0"] - local[i]["f1"] < BREATH_SHOT_MIN_F:
                local[i]["f1"], local[i]["t1"] = local[i + 1]["f0"], round(local[i + 1]["f0"] / FPS, 3)
        if 0 < rf1 - local[-1]["f1"] < BREATH_SHOT_MIN_F:
            local[-1]["f1"], local[-1]["t1"] = rf1, round(rf1 / FPS, 3)
        cur = rf0
        for s in local:
            if s["f0"] > cur:
                broll_out.append((cur, s["f0"]))
            final_stages.append(s)
            cur = s["f1"]
        if cur < rf1:
            broll_out.append((cur, rf1))
    return broll_out, final_stages


def allocate_shots(f0: int, f1: int, events: List[Dict]) -> List[Tuple[int, int]]:
    if f1 - f0 <= 0:
        return []
    if f1 - f0 <= SHOT_MAX_F:
        return [(f0, f1)]
    needs = []
    for e in events:
        cf = int(round((e["t0"] - CUT_LEAD_S) * FPS))
        ef = int(round(e["t1"] * FPS)) + 3
        if f0 <= cf < f1 or (cf < f0 <= int(e["t0"] * FPS) < f1):
            needs.append((max(f0, cf), min(f1, ef)))
    cuts = []
    for cf, ef in sorted(needs):
        if cf - f0 >= SHOT_MIN_F and f1 - cf >= SHOT_MIN_F and (not cuts or cf - cuts[-1][0] >= SHOT_MIN_F):
            cuts.append((cf, ef))
    protect = {f0: max([ef for cf, ef in needs if cf - f0 < SHOT_MIN_F] or [f0])}
    for cf, ef in cuts:
        protect[cf] = ef
    bounds = [f0] + [c for c, _ in cuts] + [f1]
    shots: List[Tuple[int, int]] = []
    for a, b in zip(bounds[:-1], bounds[1:]):
        L = b - a
        if L <= SHOT_MAX_F:
            shots.append((a, b))
            continue
        need = protect.get(a, a) - a
        n_tot = max(2, math.ceil(L / float(SHOT_MAX_F)))
        first = min(SHOT_MAX_F, max(need, int(round(L / n_tot))))
        if first and L - first < BREATH_SHOT_MIN_F:
            first = L - BREATH_SHOT_MIN_F
        cur = a
        if first >= SHOT_MIN_F:
            shots.append((a, a + first))
            cur = a + first
        rem = b - cur
        if rem > 0:
            n = max(1, math.ceil(rem / float(SHOT_MAX_F)))
            step = rem / n
            for k in range(n):
                s0, s1 = cur + int(round(k * step)), cur + int(round((k + 1) * step))
                if s1 > s0:
                    shots.append((s0, s1))
    return shots


def _about_words(c: Dict) -> List[str]:
    a = c.get("about")
    a = re.split(r"[\s,，、/|]+", a) if isinstance(a, str) else (a or [])
    return [str(w).strip().lower() for w in a if w and str(w).strip()]


def plan_backdrops(
    segs: List[Dict],
    ratios: List[str],
    pickers: Dict[str, ClipPicker],
    clip_by_id: Dict[str, Dict],
    case_dir: Path,
    spec: Dict,
    chrome_jobs: List[Dict],
    work: Path,
    palette_id: str,
    eff_brand: Dict[str, Any],
    shell_url: str,
) -> Dict[str, Dict]:
    default = str(spec.get("stage_base") or STAGE_BASE_DEFAULT)
    if default not in ("footage", "canvas"):
        raise ValueError(f"spec stage_base '{default}' must be 'footage' or 'canvas'")
    info: Dict[str, Dict] = {}
    canvas_png: Dict[Tuple[str, str], Path] = {}
    for ratio in ratios:
        pk = pickers[ratio]
        W, H = RATIO_DIMS[ratio]
        todo: List[Dict] = []
        n_canvas = 0
        for seg in segs:
            aln = seg["audio"]["aln"]
            for sh in seg["ratio_plans"][ratio]["shots"]:
                if sh["shot_type"] != "template_stage":
                    continue
                st = sh["_stage_ref"]
                base = str(st.get("base") or ("canvas" if sh["template_id"] in BACKDROP_SKIP else default))
                sh["base"] = "canvas"
                if base == "canvas":
                    n_canvas += 1
                    continue
                t0, t1 = sh["f0"] / FPS, (sh["f0"] + sh["frames"]) / FPS
                say = "".join(ch for ch, s0 in zip(aln["chars"], aln["starts"]) if t0 - 0.3 <= s0 < t1).lower()
                req = st.get("bg")
                req = [req] if isinstance(req, str) else [str(x) for x in (req or [])]
                todo.append({"sh": sh, "st": st, "seg": seg["id"], "dur": sh["frames"] / FPS, "say": say, "req": req, "shots": []})

        def path_of(c: Dict) -> Path:
            p = Path(c.get("path") or c.get("file"))
            return p if p.is_absolute() else (case_dir / p)

        def D(c: Dict) -> float:
            return float(c.get("duration_s") or probe_dur(path_of(c)))

        for s in todo:
            for cid in s["req"]:
                c = clip_by_id.get(cid)
                if c and path_of(c).is_file() and cid not in pk.used:
                    pk.used.add(cid)
                    s.setdefault("explicit", []).append(c)
        pool = [c for c in pk.clips if c["id"] not in pk.used and not is_clip_verified_target(c) and not c.get("no_backdrop") and path_of(c).is_file()]
        n_pool = len(pool)

        def take(say: str) -> Optional[Dict]:
            if not pool:
                return None
            best, score = None, 0
            for c in pool:
                n = sum(1 for w in _about_words(c) if w in say)
                if n > score:
                    best, score = c, n
            c = best or next((c for c in pool if not _about_words(c)), None) or pool[0]
            pool.remove(c)
            pk.used.add(c["id"])
            return c

        def add(s: Dict, c: Dict, t0: float, limit: float) -> None:
            end = min(limit, s["dur"], t0 + D(c) * BACKDROP_SLOW_MAX)
            if 0 < s["dur"] - end < BACKDROP_MIN_SHOT_S:
                if s["dur"] - t0 <= D(c) * 1.8:
                    end = s["dur"]
                elif s["dur"] - BACKDROP_MIN_SHOT_S - t0 >= 0.8:
                    end = s["dur"] - BACKDROP_MIN_SHOT_S
            s["shots"].append({"clip": c, "t0": round(t0, 3), "t1": round(end, 3)})

        for s in todo:
            t = 0.0
            for c in s.get("explicit", []):
                if t >= s["dur"] - 0.05:
                    break
                add(s, c, t, t + BACKDROP_SHOT_MAX_S)
                t = s["shots"][-1]["t1"]
        for s in todo:
            if not s["shots"]:
                c = take(s["say"])
                if c is None:
                    break
                add(s, c, 0.0, s["dur"])
        changed = True
        while pool and changed:
            changed = False
            for s in todo:
                if not pool or not s["shots"]:
                    continue
                last = s["shots"][-1]
                if last["t1"] < s["dur"] - 0.05:
                    c = take(s["say"])
                    add(s, c, last["t1"], last["t1"] + BACKDROP_SHOT_MAX_S)
                    changed = True
                    continue
                k = max(range(len(s["shots"])), key=lambda i: s["shots"][i]["t1"] - s["shots"][i]["t0"])
                a, b = s["shots"][k]["t0"], s["shots"][k]["t1"]
                if b - a > BACKDROP_SHOT_MAX_S + 0.05:
                    c = take(s["say"])
                    cut = max(a + BACKDROP_MIN_SHOT_S, b - min((b - a) / 2, D(c) * BACKDROP_SLOW_MAX))
                    s["shots"][k]["t1"] = round(cut, 3)
                    s["shots"].insert(k + 1, {"clip": c, "t0": round(cut, 3), "t1": round(b, 3)})
                    changed = True
        starved = gaps = k_push = 0
        stage_footage_s = 0.0
        for s in todo:
            for x in s["shots"]:
                x["push"] = x["clip"]["push"] if x["clip"].get("push") is not None else BROLL_PUSH_PCT * BROLL_PUSH_ORDER[k_push % len(BROLL_PUSH_ORDER)]
                k_push += 1
        for s in todo:
            sh = s["sh"]
            if not s["shots"]:
                starved += 1
                sh["backdrop_starved"] = True
                continue
            gap = 0.0
            last = s["shots"][-1]
            if last["t1"] < s["dur"] - 1e-3:
                gap = max(0.0, s["dur"] - (last["t0"] + D(last["clip"]) * 1.8))
                gaps += 1 if gap > 0.05 else 0
                last["t1"] = round(s["dur"], 3)
            tone = "dark" if str(sh["canvas_id"]) not in LIGHT_CANVASES else "light"
            tint_raw = s["st"].get("tint")
            tint = float(tint_raw if tint_raw is not None else (spec.get("stage_tint") if spec.get("stage_tint") is not None else BACKDROP_TINT[tone]))
            blur = float(s["st"].get("blur") if s["st"].get("blur") is not None else BACKDROP_BLUR_PX)
            look = BACKDROP_LOOK[tone] + "," + (f"gblur=sigma={blur * min(W, H) / 1080:.2f}," if blur > 0 else "")
            key = (ratio, sh["canvas_id"])
            if key not in canvas_png:
                canvas_png[key] = work / "stages" / f"canvas_{ratio}_{sh['canvas_id']}.png"
                chrome_jobs.append({
                    "id": f"canvas_{ratio}_{sh['canvas_id']}", "mode": "still", "stageShell": shell_url, "seekSec": 0.0,
                    "width": W, "height": H, "outPath": str(canvas_png[key]),
                    "templateSpec": {
                        "template_id": sh["canvas_id"], "ratio": ratio, "duration_s": 3.0, "canvas_id": sh["canvas_id"],
                        "palette_id": palette_id, "brand": eff_brand, "omit_background": False, "props": {},
                    },
                })
            job = sh["_job"]
            mov = Path(job["outPath"]).with_suffix(".mov")
            job.update({"omitBackground": True, "outPath": str(mov), "outVideo": str(mov)})
            job["templateSpec"]["canvas_alpha"] = 0
            sh["_src"] = str(mov)
            sh.update({
                "base": "footage", "tint": round(tint, 3), "_look": look, "_canvas_png": str(canvas_png[key]),
                "backdrop": [{
                    "clip_id": x["clip"]["id"], "_src": str(path_of(x["clip"])), "t0": x["t0"], "t1": x["t1"],
                    "src_s": round(D(x["clip"]), 3), "push": x["push"],
                    "slow": round(max(1.0, min(1.8, (x["t1"] - x["t0"]) / max(0.05, D(x["clip"])))), 4),
                } for x in s["shots"]],
                **({"backdrop_gap_s": round(gap, 3)} if gap > 0.05 else {}),
            })
            stage_footage_s += s["dur"] - gap
        info[ratio] = {
            "default": default, "footage_stages": len(todo) - starved, "canvas_stages": n_canvas + starved,
            "starved": starved, "gaps": gaps, "pool": n_pool, "used": n_pool - len(pool), "stage_footage_s": round(stage_footage_s, 3),
        }
    return info


def composite_stage_backdrop(sh: Dict, ratio: str, out: Path) -> None:
    W, H = RATIO_DIMS[ratio]
    frames = sh["frames"]
    dur = frames / FPS
    inputs = ["-f", "lavfi", "-i", f"color=c=black:s={W}x{H}:r={FPS}:d={dur + 0.3:.3f}"]
    chains: List[str] = []
    last, n = "0:v", 0
    for s in sh["backdrop"]:
        n += 1
        need = s["t1"] - s["t0"] + 0.1
        inputs += ["-i", s["_src"]]
        chains.append(
            f"[{n}:v]setpts={s['slow']:.4f}*(PTS-STARTPTS),fps={FPS},scale={W}:{H}:force_original_aspect_ratio=increase:flags=bicubic,"
            f"crop={W}:{H},setsar=1,{sh['_look']}{push_filter(s.get('push'), need, (W, H))}tpad=stop_mode=clone:stop_duration={need:.3f},"
            f"trim=duration={need:.3f},setpts=PTS-STARTPTS+{s['t0']:.3f}/TB,format=yuv420p[b{n}]"
        )
        chains.append(f"[{last}][b{n}]overlay=enable='between(t,{s['t0']:.3f},{s['t1'] + 0.1:.3f})':eof_action=pass[o{n}]")
        last = f"o{n}"
    n += 1
    inputs += ["-loop", "1", "-framerate", str(FPS), "-t", f"{dur + 0.3:.3f}", "-i", sh["_canvas_png"]]
    chains.append(f"[{n}:v]scale={W}:{H},format=rgba,colorchannelmixer=aa={sh['tint']:.3f}[cv]")
    chains.append(f"[{last}][cv]overlay=0:0:format=auto[tn]")
    n += 1
    inputs += ["-i", sh["_src"]]
    chains.append(f"[{n}:v]settb=1/{FPS},setpts=N,format=rgba[st]")
    chains.append(f"[tn][st]overlay=0:0:format=auto:eof_action=repeat,tpad=stop_mode=clone:stop_duration=0.2,setsar=1,format=yuv420p[v]")
    _sh(["ffmpeg", "-y", "-nostdin", "-v", "error", *inputs, "-filter_complex", ";".join(chains), "-map", "[v]",
         "-frames:v", str(frames), "-r", str(FPS), "-video_track_timescale", "30000", "-an",
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "15", "-colorspace", "bt709", str(out)])


def composite_animated_meme_window(stage_bg_mp4: Path, gif_src: Path, ratio: str, frames: int, meme_mode: str, mask_png: Path, ring_png: Path, out_mp4: Path) -> None:
    W, H = RATIO_DIMS[ratio]
    dur = frames / FPS
    is_gif = gif_src.suffix.lower() in (".gif", ".webp", ".apng")
    if meme_mode == "full_bleed_cut":
        g = framing(probe_wh(gif_src), ratio, "cover", 0.5, 9.9)
        cmd = ["ffmpeg", "-y", "-nostdin", "-v", "error", *(["-ignore_loop", "0"] if is_gif else ["-stream_loop", "-1"]),
               "-i", str(gif_src), "-vf", f"scale={g['fw']}:{g['fh']}:flags=lanczos,crop={W}:{H}:{g['crop_x']}:{g['crop_y']},fps={FPS},setsar=1,format=yuv420p",
               "-frames:v", str(frames), "-r", str(FPS), "-video_track_timescale", "30000", "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "15", str(out_mp4)]
        _sh(cmd)
        return
    win_w, win_h = (760, 570) if ratio == "9x16" else (820, 540)
    win_x, win_y = (W - win_w) // 2, (470 if ratio == "9x16" else 185)
    inner_w, inner_h = win_w - 8, win_h - 8
    cmd = ["ffmpeg", "-y", "-nostdin", "-v", "error", "-i", str(stage_bg_mp4)]
    cmd += (["-ignore_loop", "0", "-i", str(gif_src)] if is_gif else ["-stream_loop", "-1", "-i", str(gif_src)])
    cmd += ["-loop", "1", "-framerate", str(FPS), "-t", f"{dur:.3f}", "-i", str(mask_png),
            "-loop", "1", "-framerate", str(FPS), "-t", f"{dur:.3f}", "-i", str(ring_png)]
    fc = (
        f"[0:v]fps={FPS},settb=1/{FPS},setpts=N[bg];"
        f"[1:v]fps={FPS},scale={inner_w}:{inner_h}:force_original_aspect_ratio=increase:flags=lanczos,crop={inner_w}:{inner_h},format=rgba,settb=1/{FPS},setpts=N[gf];"
        f"[2:v]format=gray,settb=1/{FPS},setpts=N[mk];"
        f"[gf][mk]alphamerge,fade=t=in:st=0:d=0.16:alpha=1,fade=t=out:st={max(0.0, dur - 0.20):.3f}:d=0.20:alpha=1[gfa];"
        f"[3:v]format=rgba,settb=1/{FPS},setpts=N,fade=t=in:st=0:d=0.16:alpha=1,fade=t=out:st={max(0.0, dur - 0.20):.3f}:d=0.20:alpha=1[rg];"
        f"[bg][gfa]overlay={win_x + 4}:{win_y + 4}:eof_action=pass[v1];"
        f"[v1][rg]overlay={win_x}:{win_y}:eof_action=pass,setsar=1,format=yuv420p[v]"
    )
    _sh([*cmd, "-filter_complex", fc, "-map", "[v]", "-frames:v", str(frames), "-r", str(FPS),
         "-video_track_timescale", "30000", "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "15", "-colorspace", "bt709", str(out_mp4)])


def loupe_geometry(ratio: str, props: Dict) -> Tuple[int, int, int]:
    W, H = RATIO_DIMS[ratio]
    x0, x1, y0, y1 = SAFE[ratio]
    r = int(round(min(0.30, max(0.06, float(props.get("radius_norm", 0.14)))) * min(W, H)))
    f = props.get("focus_xy_norm") or [0.5, 0.45]
    cs = lambda v, lo, hi: (lo + hi) / 2 if lo > hi else min(max(v, lo), hi)
    return int(round(cs(min(1, max(0, f[0])) * W, x0 + r + 10, x1 - r - 10))), int(round(cs(min(1, max(0, f[1])) * H, y0 + r + 10, y1 - r - 10))), r


def compute_visual_beat_telemetry(total_dur: float, tl_stages: List[Dict], tl_events: List[Dict]) -> Tuple[int, float, float]:
    covered: List[Tuple[float, float]] = [(float(s["t0"]), float(s["t1"])) for s in tl_stages] + [(float(e["t0"]), float(e["t1"])) for e in tl_events]
    beats = sum(max(1, int(s.get("sub_beats", 1))) for s in tl_stages) + sum(max(1, int(e.get("sub_beats", 1))) for e in tl_events)
    beats_pm = round(beats / max(1e-6, total_dur / 60.0), 2)
    covered.sort()
    merged: List[List[float]] = []
    for a, b in covered:
        if not merged or a > merged[-1][1]:
            merged.append([a, b])
        else:
            merged[-1][1] = max(merged[-1][1], b)
    max_gap, cur = 0.0, 0.0
    for a, b in merged:
        max_gap = max(max_gap, a - cur)
        cur = max(cur, b)
    max_gap = max(max_gap, total_dur - cur)
    return beats, beats_pm, round(max_gap, 3)


def _export_fcproj_a(fcproj_path: Path, title: str, ratio: str, seg_videos: List[Tuple[int, Path]], voice_stem: Optional[Path], bgm_stem: Optional[Path], log_dir: Path) -> Optional[str]:
    from studio.runtime import resolve_filmcraft_cli
    if not resolve_filmcraft_cli():
        return None
    scripts_dir = str(Path(__file__).resolve().parents[2] / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    import fcmcp  # noqa: E402
    W, H = RATIO_DIMS[ratio]
    try:
        with fcmcp.FilmCraft(str(log_dir), log_name=f"fc_build_a_{ratio}.jsonl") as fc:
            fc.run("file.newSequence", name=title, width=W, height=H, fps=FPS, sampleRate=SR, video=6, audio=2)
            valid = [(nf, p.resolve()) for nf, p in seg_videos if p.is_file()]
            v_items = fc.run("file.import", paths=[str(p) for _, p in valid])["items"] if valid else []
            cur_f = 0
            for (nf, _), mid in zip(valid, v_items):
                if isinstance(mid, dict):
                    mid = mid.get("id")
                if mid is not None:
                    fc.run("timeline.place", item=mid, track="V1", time=cur_f * TPF, sourceIn=0, duration={"frame": int(nf)}, audio=False)
                cur_f += int(nf)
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
        print(f"[engine_a] .fcproj export skipped ({ratio}): {exc}", flush=True)
        return None


def _discover_segments(case_dir: Path, spec: Dict, want_segs: Optional[List[str]]) -> List[Dict[str, Any]]:
    want = {s.strip() for s in (want_segs or []) if s.strip()}
    out: List[Dict[str, Any]] = []
    raw_segs = spec.get("segments")
    if isinstance(raw_segs, dict) and raw_segs:
        for idx, (sid, info) in enumerate(raw_segs.items()):
            if want and sid not in want:
                continue
            info_d = info if isinstance(info, dict) else {}
            ap = info_d.get("audio_path")
            wp = info_d.get("words_path")
            wav = (Path(ap) if Path(ap).is_absolute() else (case_dir / ap)) if ap else (case_dir / "audio" / "clean" / f"{sid}.wav")
            jpath = (Path(wp) if Path(wp).is_absolute() else (case_dir / wp)) if wp else (
                (case_dir / "audio" / "clean" / f"{sid}.json") if (case_dir / "audio" / "clean" / f"{sid}.json").is_file() else Path(str(wav) + ".words.json")
            )
            out.append({"id": sid, "chapter": info_d.get("chapter", idx + 1), "wav": wav, "json": jpath, "text_hint": str(info_d.get("text") or "")})
        return out
    if isinstance(raw_segs, list) and raw_segs:
        for idx, item in enumerate(raw_segs):
            if not isinstance(item, dict) or not item.get("id"):
                continue
            sid = str(item["id"])
            if want and sid not in want:
                continue
            ap = item.get("audio_path")
            wp = item.get("words_path")
            wav = (Path(ap) if Path(ap).is_absolute() else (case_dir / ap)) if ap else (case_dir / "audio" / "clean" / f"{sid}.wav")
            jpath = (Path(wp) if Path(wp).is_absolute() else (case_dir / wp)) if wp else (
                (case_dir / "audio" / "clean" / f"{sid}.json") if (case_dir / "audio" / "clean" / f"{sid}.json").is_file() else Path(str(wav) + ".words.json")
            )
            out.append({"id": sid, "chapter": item.get("chapter", idx + 1), "wav": wav, "json": jpath, "text_hint": str(item.get("text") or "")})
        return out
    clean_dir = case_dir / "audio" / "clean"
    for idx, sf in enumerate(sorted(clean_dir.glob("SEG_*.json"))):
        sid = sf.stem
        if want and sid not in want:
            continue
        smeta = json.loads(sf.read_text(encoding="utf-8"))
        out.append({"id": sid, "chapter": smeta.get("chapter", idx + 1), "wav": clean_dir / f"{sid}.wav", "json": sf, "text_hint": ""})
    return out


def _sanitize_props_for_timeline(obj: Any, case_dir: Path) -> Any:
    if isinstance(obj, str):
        if obj.startswith(("file://", "http://127.0.0.1:")) or obj.startswith("/"):
            p = Path(obj.replace("file://", ""))
            try:
                rel = os.path.relpath(p, case_dir)
                return p.name if rel.startswith("..") else rel
            except Exception:
                return p.name
        return obj
    if isinstance(obj, dict):
        return {k: _sanitize_props_for_timeline(v, case_dir) for k, v in obj.items() if k != "__has_external_gif"}
    if isinstance(obj, list):
        return [_sanitize_props_for_timeline(x, case_dir) for x in obj]
    return obj


def _compose_segment_video(seg: Dict, ratio: str, work: Path, out_mp4: Path, masks_cache: Dict[str, Path]) -> None:
    W, H = RATIO_DIMS[ratio]
    sid = seg["id"]
    rp = seg["ratio_plans"][ratio]
    parts: List[Path] = []
    k_push = 0
    for i, sh in enumerate(rp["shots"]):
        p = work / f"_{sid}_{ratio}_p{i:03d}.mp4"
        if sh["shot_type"] == "meme_gif" and sh.get("_gif_src"):
            is_lgt = str(sh.get("canvas_id") or "") in LIGHT_CANVASES
            rtag = "light" if is_lgt else "dark"
            composite_animated_meme_window(
                Path(sh["_src"]), Path(sh["_gif_src"]), ratio, sh["frames"],
                sh.get("meme_mode", "framed_4x3_dimmed"),
                masks_cache[f"meme_mask_{ratio}"], masks_cache[f"meme_ring_{ratio}_{rtag}"], p,
            )
        elif sh["shot_type"] == "template_stage" and sh.get("base") == "footage":
            composite_stage_backdrop(sh, ratio, p)
        else:
            pre = "crop=iw-32:ih-18:16:9," if sh["shot_type"] == "fullscreen_avatar" else ""
            if sh["shot_type"] == "fullscreen_broll" and not sh.get("verified_visual_target"):
                rate = sh.get("push")
                if rate is None:
                    rate = BROLL_PUSH_PCT * BROLL_PUSH_ORDER[k_push % len(BROLL_PUSH_ORDER)]
                    k_push += 1
                pre += push_filter(rate, sh["frames"] / FPS, (W, H))
            encode_piece(Path(sh["_src"]), sh["frames"], sh["_geom"], p, ss=sh.get("_ss", 0.0), pre=pre)
        parts.append(p)
    lst = work / f"_{sid}_{ratio}_bg.txt"
    lst.write_text("\n".join(f"file '{p.resolve()}'" for p in parts), encoding="utf-8")
    bg = work / f"_{sid}_{ratio}_bg.mp4"
    _sh(["ffmpeg", "-y", "-nostdin", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(bg)])

    clist = rp["sub_concat_list"]
    total_f = seg["frames"]
    inputs = ["-reinit_filter", "0", "-i", str(bg), "-reinit_filter", "0", "-f", "concat", "-safe", "0", "-i", str(clist)]
    fc = [f"[0:v]settb=1/{FPS},setpts=N[v0]", f"[1:v]fps={FPS},format=rgba,settb=1/{FPS},setpts=N[subs]"]
    vcur, idx, n = "v0", 2, 0
    for ev in rp["events"]:
        dur = ev["t1"] - ev["t0"]
        if ev["template_id"] == "OV_10_magnifier_loupe":
            cx, cy, r = loupe_geometry(ratio, ev["props_r"])
            src = ev["props_r"].get("source_xy_norm") or [cx / W, cy / H]
            zoom = max(1.3, min(3.0, float(ev["props_r"].get("zoom", 2.0))))
            D = 2 * (r - 3)
            cw = max(4, int(round(D / zoom)) // 2 * 2)
            sx = int(min(max(src[0] * W - cw / 2, 0), W - cw))
            sy = int(min(max(src[1] * H - cw / 2, 0), H - cw))
            mask = masks_cache[f"loupe_{D}"]
            inputs += ["-loop", "1", "-framerate", str(FPS), "-t", f"{dur:.3f}", "-i", str(mask)]
            n += 1
            fc.append(f"[{vcur}]split[m{n}a][m{n}b]")
            fc.append(f"[m{n}b]trim=start={ev['t0']:.3f}:end={ev['t1']:.3f},settb=1/{FPS},setpts=N,crop={cw}:{cw}:{sx}:{sy},scale={D}:{D}:flags=lanczos,format=rgba[mz{n}]")
            fc.append(f"[{idx}:v]format=gray,settb=1/{FPS},setpts=N[mk{n}]")
            fc.append(f"[mz{n}][mk{n}]alphamerge,fade=t=in:st=0:d=0.22:alpha=1,fade=t=out:st={max(0.0, dur - 0.25):.3f}:d=0.25:alpha=1,tpad=start_duration={ev['t0']:.3f}:start_mode=add:color=0x00000000[mg{n}]")
            fc.append(f"[m{n}a][mg{n}]overlay={cx - D // 2}:{cy - D // 2}:eof_action=pass:enable='between(t,{ev['t0']:.3f},{ev['t1']:.3f})'[vm{n}]")
            vcur = f"vm{n}"
            idx += 1
        inputs += ["-i", str(ev["_mov"])]
        n += 1
        fc.append(f"[{idx}:v]format=rgba,settb=1/{FPS},setpts=N,tpad=start_duration={ev['t0']:.3f}:start_mode=add:color=0x00000000[o{n}]")
        fc.append(f"[{vcur}][o{n}]overlay=0:0:eof_action=pass:format=auto:enable='between(t,{ev['t0']:.3f},{ev['t1'] + 0.02:.3f})'[vo{n}]")
        vcur = f"vo{n}"
        idx += 1
    fc.append(f"[{vcur}][subs]overlay=0:0:eof_action=repeat:format=auto,format=yuv420p[vout]")
    inputs += ["-i", str(seg["mix_wav"])]
    _sh(["ffmpeg", "-y", "-nostdin", "-v", "error", *inputs, "-filter_complex", ";".join(fc),
         "-map", "[vout]", "-map", f"{idx}:a", "-frames:v", str(total_f), "-r", str(FPS), "-video_track_timescale", "30000",
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "16", "-pix_fmt", "yuv420p", "-colorspace", "bt709",
         "-c:a", "aac", "-b:a", "192k", "-ar", str(SR), str(out_mp4)])
    for p in parts:
        p.unlink(missing_ok=True)
    bg.unlink(missing_ok=True)


def _probe_ebur128(mp4: Path) -> Dict[str, float]:
    r = ffmpeg_compat.run(
        ["ffmpeg", "-hide_banner", "-nostats", "-i", str(mp4), "-vn", "-af", "ebur128=peak=true", "-f", "null", "-"],
        capture_output=True,
        text=True,
        errors="ignore",
    )
    idx = (r.stderr or "").rfind("Summary:")
    if idx < 0:
        return {}
    tail = r.stderr[idx:]

    def _g(k: str) -> Optional[float]:
        m = re.search(k + r":\s+(-?inf|-?[\d.]+)", tail)
        return float(m.group(1)) if m and m.group(1) != "-inf" else None

    out: Dict[str, float] = {}
    for key, label in (("lufs", "I"), ("lra", "LRA"), ("true_peak_db", "Peak")):
        v = _g(label)
        if v is not None:
            out[key] = v
    return out


def _collect_qa_a_payload(out_dir: str | Path) -> Dict[str, Any]:
    """Client-side local probe collector for Engine A remote/local cloud QA (zero cloud imports)."""
    od = Path(out_dir).resolve()
    tl_path = od / "timeline.json"
    if not tl_path.is_file():
        return {
            "timeline": None,
            "timeline_path": str(tl_path),
            "mp4_names": [],
            "ass_texts": {},
            "dom_hits": 0,
            "audio_ebur128": {},
        }
    tl = json.loads(tl_path.read_text(encoding="utf-8"))
    mp4_names = [p.name for p in sorted(od.glob("*.mp4"))]
    ass_texts: Dict[str, str] = {}
    subs_meta = tl.get("subtitles") or {}
    if isinstance(subs_meta, dict):
        for sm in subs_meta.values():
            if not isinstance(sm, dict) or not sm.get("path"):
                continue
            rel = str(sm["path"])
            ass_p = od / rel
            if ass_p.is_file():
                ass_texts[rel] = ass_p.read_text(encoding="utf-8", errors="ignore")
    ass_169 = od / "subtitles_16x9.ass"
    if ass_169.is_file() and "subtitles_16x9.ass" not in ass_texts:
        ass_texts["subtitles_16x9.ass"] = ass_169.read_text(encoding="utf-8", errors="ignore")

    dom_hits = 0
    qa_dir = od / "qa"
    if qa_dir.is_dir():
        for qf in sorted(qa_dir.glob("*.json")):
            if qf.name.startswith("._"):
                continue
            try:
                qdoc = json.loads(qf.read_text(encoding="utf-8"))
                dom_hits += len(qdoc.get("hits") or qdoc.get("issues") or [])
            except Exception:
                pass

    audio_reports: Dict[str, Any] = {}
    for m in list(tl.get("masters") or []):
        if not isinstance(m, dict) or not m.get("path"):
            continue
        mp4 = od / str(m["path"])
        if not mp4.is_file():
            mp4 = Path(str(m["path"]))
        if mp4.is_file():
            audio_reports[str(m.get("ratio"))] = _probe_ebur128(mp4)

    return {
        "timeline": tl,
        "timeline_path": str(tl_path),
        "mp4_names": mp4_names,
        "ass_texts": ass_texts,
        "dom_hits": dom_hits,
        "audio_ebur128": audio_reports,
    }


def render_engine_a(
    case_dir: str | Path,
    *,
    spec_file: str | Path = "engine_a_spec.json",
    ratios: Tuple[str, ...] | List[str] = ("16x9", "9x16"),
    segments: Optional[List[str]] = None,
    max_seconds: float = 0.0,
    max_upscale: float = 1.5,
    out_dir: Optional[str | Path] = None,
    name: str = "final",
    concurrency: int = 3,
    workers: int = 2,
    brand: Optional[Dict[str, Any]] = None,
    require_brand_confirm: bool = True,
    run_qa: bool = True,
    keep_work: bool = False,
) -> Dict[str, Any]:
    case = Path(case_dir).resolve()
    eff_brand = studio_brand.resolve_brand(brand, require_confirmed=require_brand_confirm)
    acc_hex = brand_accent_hex(eff_brand)

    spec_p = Path(spec_file)
    if not spec_p.is_absolute():
        spec_p = case / spec_p
    if not spec_p.is_file():
        raise FileNotFoundError(f"缺少 Engine A 规格文件: {spec_p}")
    spec = json.loads(spec_p.read_text(encoding="utf-8"))
    spec["_source"] = spec_p.name

    norm_ratios = [str(r).strip().replace(":", "x") for r in ratios if str(r).strip()]
    for r in norm_ratios:
        if r not in RATIO_DIMS:
            raise ValueError(f"不支持的画幅 {r}（仅支持 16x9 与 9x16）")

    out = Path(out_dir).resolve() if out_dir else (case / "out_engine_a")
    work = out / "_work"
    proj_media = out / "project_media"
    qa_dir = out / "qa"
    for d in (out, work, work / "stages", work / "ov", work / "subs", work / "masks", proj_media, qa_dir):
        d.mkdir(parents=True, exist_ok=True)

    master_canvas_id = str(spec.get("master_canvas_id") or DEFAULT_MASTER_CANVAS)
    raw_pal = str(spec.get("palette_id") or spec.get("master_palette_id") or "")
    master_palette_id = resolve_palette_id(raw_pal, has_brand=True)

    clips_file = case / "clips.json"
    clips = json.loads(clips_file.read_text(encoding="utf-8")).get("clips", []) if clips_file.is_file() else []
    clip_by_id = {c["id"]: c for c in clips if isinstance(c, dict) and c.get("id")}
    prefer = spec.get("clip_order") or []
    if prefer:
        clips = [clip_by_id[c] for c in prefer if c in clip_by_id] + [c for c in clips if c["id"] not in set(prefer)]
    pickers = {r: ClipPicker(case, clips, r, float(max_upscale)) for r in norm_ratios}

    av_jobs: Dict[str, Dict] = {}
    for hj in (case / "out" / "heygen_jobs.json", case / "heygen_jobs.json"):
        if hj.is_file():
            for j in json.loads(hj.read_text(encoding="utf-8")).get("jobs", []):
                if j.get("status") == "completed":
                    for cand in (case / "avatars" / f"{j.get('slug', '')}.mp4", Path(str(j.get("output_path") or ""))):
                        if cand.is_file():
                            av_jobs[str(j["seg_id"])] = {**j, "_resolved_path": str(cand.resolve())}
                            break

    display_map: Dict[str, str] = {}
    for f in sorted(case.glob("script*.md")):
        for disp, spoken in re.findall(r"<([^<>|]+)\|([^<>|]+)>", f.read_text(encoding="utf-8", errors="ignore")):
            display_map[spoken.strip()] = disp.strip()
    display_map.update({str(k): str(v) for k, v in (spec.get("display_map") or {}).items()})

    highlight_terms = list(spec.get("highlight_terms") or [])
    extra_terms = list(spec.get("protected_terms") or []) + highlight_terms + list(display_map.keys()) + list(sub_a.DISPLAY_KEEP)
    for seg_ovs in (spec.get("overlays") or {}).values():
        extra_terms += [str(o.get("cue", "")) for o in seg_ovs if len(str(o.get("cue", ""))) <= 6]
    for seg_sts in (spec.get("stages") or {}).values():
        extra_terms += [str(s.get("cue", "")) for s in seg_sts if len(str(s.get("cue", ""))) <= 6]
    unit_re = sub_a.build_unit_regex(extra_terms, set(display_map.keys()))

    seg_entries = _discover_segments(case, spec, segments)
    if not seg_entries:
        raise RuntimeError(f"未在 {case} 找到任何对齐口播段（请提供 audio/clean/SEG_*.json 或在 spec.segments 中配置）")

    segs: List[Dict] = []
    all_dropped: List[Dict] = []
    for se in seg_entries:
        sid = se["id"]
        aln = sub_a.load_alignment_dict(se["json"], raw_text_hint=se["text_hint"])
        sa = sub_a.build_segment_audio(sid, aln, se["wav"], av_jobs.get(sid), work, max_seconds=float(max_seconds or 0.0))
        seg_dur = sa["frames"] / FPS
        raw_stages, st_drop = plan_segment_stages(sid, sa["aln"], seg_dur, spec, sa["av_span"], master_canvas_id)
        evs, ov_drop = plan_segment_overlays(sid, sa["aln"], seg_dur, spec, sa["av_span"], raw_stages)
        all_dropped += st_drop + ov_drop
        segs.append({
            "id": sid, "chapter": se["chapter"], "audio": sa, "frames": sa["frames"], "dur": seg_dur,
            "raw_stages": raw_stages, "events": evs, "av_job": av_jobs.get(sid), "palette_id": master_palette_id,
        })

    # Attach creator brand_footer to final MC_05 closing stage if creator configured channel_name or slogan
    if eff_brand.get("channel_name") or eff_brand.get("slogan"):
        for seg in reversed(segs):
            hit_mc05 = False
            for st in reversed(seg["raw_stages"]):
                if st["template_id"] == "MC_05_three_laws_dock_and_vote" and st["props"].get("brand_footer") is not False:
                    st["props"].setdefault("brand_footer", {
                        "channel_name": eff_brand.get("channel_name", ""),
                        "slogan": eff_brand.get("slogan", ""),
                        "cta_buttons": eff_brand.get("cta_buttons", []),
                    })
                    hit_mc05 = True
                    break
            if hit_mc05:
                break

    # Global soft harmonic accent SFX + concatenated narration WAV stem
    g_t, last_accent = 0.0, -1e9
    full_narr = array.array("h")
    for seg in segs:
        mix_arr = array.array("h", seg["audio"]["narr"])
        cands = sorted([(st["t0"], st) for st in seg["raw_stages"]] + [(ev["t0"], ev) for ev in seg["events"]], key=lambda x: x[0])
        for t_ev, item in cands:
            item["sfx_accent"] = False
            if item.get("accent") and (g_t + t_ev) - last_accent >= ACCENT_MIN_SPACING_S:
                sub_a.add_soft_accent_s16(mix_arr, t_ev + 0.05, gain=0.22)
                item["sfx_accent"] = True
                last_accent = g_t + t_ev
        seg["mix_wav"] = work / f"{seg['id']}_mix.wav"
        sub_a.write_wav_s16(seg["mix_wav"], mix_arr)
        full_narr.extend(mix_arr)
        g_t += seg["dur"]

    voice_stem = proj_media / "voice_narr_stem.wav"
    sub_a.write_wav_s16(voice_stem, full_narr)
    total_dur = round(sum(s["dur"] for s in segs), 3)

    # Optional constant non-ducking BGM bed
    bgm_cfg = spec.get("bgm") if isinstance(spec.get("bgm"), dict) else None
    bgm_stem: Optional[Path] = None
    if bgm_cfg and bgm_cfg.get("path"):
        bp = Path(bgm_cfg["path"]) if Path(bgm_cfg["path"]).is_absolute() else (case / bgm_cfg["path"])
        if bp.is_file():
            rel_db = float(bgm_cfg.get("rel_db", -21.5))
            start_s = float(bgm_cfg.get("start_s", 0.0))
            bgm_stem = proj_media / "bgm_bed_stem.m4a"
            _sh([
                "ffmpeg", "-y", "-nostdin", "-v", "error", "-stream_loop", "-1", "-ss", f"{start_s:.3f}", "-i", str(bp),
                "-af", f"volume={rel_db:.2f}dB,afade=t=in:d=0.4,afade=t=out:st={max(0.0, total_dur - 1.2):.3f}:d=1.2",
                "-t", f"{total_dur:.3f}", "-ar", str(SR), "-ac", "2", "-c:a", "aac", "-b:a", "192k", str(bgm_stem),
            ])

    bundle = brain_client.fetch_render_bundle("engine_a")
    chrome_jobs: List[Dict] = []
    degraded_targets: List[Dict] = []
    masks_cache: Dict[str, Path] = {}
    cap_png_cache: Dict[str, Path] = {}

    with EphemeralRenderServer({"engine_a": bundle}) as srv:
        shell_url = srv.shell_url("engine_a")

        for seg in segs:
            sid = seg["id"]
            seg["ratio_plans"] = {}
            seg["cues"] = {}
            av = seg["audio"]["av_span"]
            total_f = seg["frames"]
            if av:
                av_f0, av_f1 = int(round(av[0] * FPS)), int(round(av[1] * FPS))
                base_ranges = [(0, av_f0), (av_f1, total_f)] if av_f0 > 0 else [(av_f1, total_f)]
            else:
                av_f0 = av_f1 = None
                base_ranges = [(0, total_f)]

            br_ranges, snapped_stages = carve_broll_and_stage_ranges(base_ranges, seg["raw_stages"])
            for st in snapped_stages:
                st["props"], st_beats = sub_a.resolve_sub_cues_in_props(st["props"], seg["audio"]["aln"], st["t0"], st["t1"])
                st["sub_beats"] = max(int(st.get("sub_beats", 1)), len(st_beats))
                st["sub_beat_times_s"] = st_beats
            seg["stages"] = snapped_stages

            for ratio in norm_ratios:
                W, H = RATIO_DIMS[ratio]
                seg["cues"][ratio] = sub_a.build_caption_cues(
                    seg["audio"]["aln"], seg["dur"], unit_re, SUB_CFG[ratio]["max_units"],
                    highlight_terms if SUB_CFG[ratio]["highlight"] else [], display_map,
                )
                for c in seg["cues"][ratio]:
                    busy_text = any(e["kind"] == "text" and e["t0"] < c["t1"] and e["t1"] > c["t0"] for e in seg["events"])
                    busy_stage = any(st["t0"] < c["t1"] and st["t1"] > c["t0"] for st in snapped_stages)
                    if c["highlight"] and (busy_text or busy_stage):
                        c["highlight"] = ""

                shots: List[Dict] = []
                if av and seg.get("av_job"):
                    avp = Path(seg["av_job"]["_resolved_path"])
                    wh = probe_wh(avp)
                    wh_c = (max(16, wh[0] - 32), max(16, wh[1] - 18))
                    up = cover_upscale(wh_c, ratio)
                    g = framing(wh_c, ratio, "cover", float(spec.get("avatar_focus_x", 0.5)), float(max_upscale))
                    shots.append({
                        "id": f"{sid}_AV", "shot_type": "fullscreen_avatar", "f0": av_f0, "frames": av_f1 - av_f0,
                        "_src": str(avp), "_geom": g, "clip_id": None, "upscale": round(up, 3), "fit_mode": "cover",
                        "avatar_file": os.path.relpath(avp, case) if str(avp).startswith(str(case)) else avp.name,
                    })

                for st_idx, st in enumerate(snapped_stages):
                    st_frames = st["f1"] - st["f0"]
                    st_dur = round(st_frames / FPS, 4)
                    st_mp4 = work / "stages" / f"{sid}_{ratio}_st{st_idx:02d}_{st['template_id'][:8]}.mp4"
                    props_http = srv.rewrite_spec_media(copy.deepcopy(st["props"]), base_dir=case)
                    gif_resolved: Optional[Path] = None
                    if st.get("gif_path"):
                        gp = Path(st["gif_path"]) if Path(st["gif_path"]).is_absolute() else (case / st["gif_path"])
                        if gp.is_file():
                            gif_resolved = gp.resolve()
                            if st["template_id"] == "IM_03_meme_gif_reaction_stage":
                                props_http = {**props_http, "__has_external_gif": True}
                    st_job = {
                        "id": f"stage_{sid}_{ratio}_{st_idx}",
                        "mode": "clip",
                        "stageShell": shell_url,
                        "fps": FPS,
                        "frames": st_frames,
                        "durationS": st_dur,
                        "width": W,
                        "height": H,
                        "qaEvery": 15,
                        "qaPath": str(qa_dir / f"stage_{sid}_{ratio}_{st_idx}.json"),
                        "templateSpec": {
                            "template_id": st["template_id"], "ratio": ratio, "duration_s": st_dur,
                            "canvas_id": st["canvas_id"], "palette_id": master_palette_id, "brand": eff_brand,
                            "omit_background": False, "props": props_http,
                        },
                        "outPath": str(st_mp4),
                        "outVideo": str(st_mp4),
                    }
                    chrome_jobs.append(st_job)
                    if gif_resolved and st.get("meme_mode", "framed_4x3_dimmed") != "full_bleed_cut":
                        win_w, win_h = (760, 570) if ratio == "9x16" else (820, 540)
                        inner_w, inner_h = win_w - 8, win_h - 8
                        mk_key = f"meme_mask_{ratio}"
                        if mk_key not in masks_cache:
                            mp = work / "masks" / f"{mk_key}.png"
                            masks_cache[mk_key] = mp
                            chrome_jobs.append({
                                "id": mk_key, "mode": "still", "stageShell": shell_url, "seekSec": 0.0,
                                "width": inner_w, "height": inner_h, "omitBackground": False, "outPath": str(mp),
                                "templateSpec": {"template_id": "__MSK_01_meme_squircle", "ratio": ratio, "custom_w": inner_w, "custom_h": inner_h, "props": {"mode": "mask", "radius": 24}},
                            })
                        is_lgt = str(st["canvas_id"]) in LIGHT_CANVASES
                        rtag = "light" if is_lgt else "dark"
                        rg_key = f"meme_ring_{ratio}_{rtag}"
                        if rg_key not in masks_cache:
                            rp_png = work / "masks" / f"{rg_key}.png"
                            masks_cache[rg_key] = rp_png
                            chrome_jobs.append({
                                "id": rg_key, "mode": "still", "stageShell": shell_url, "seekSec": 0.0,
                                "width": win_w, "height": win_h, "omitBackground": True, "outPath": str(rp_png),
                                "templateSpec": {"template_id": "__MSK_01_meme_squircle", "ratio": ratio, "custom_w": win_w, "custom_h": win_h, "omit_background": True, "props": {"mode": "ring", "radius": 28, "stroke_color": "#1D1D1F" if is_lgt else acc_hex, "stroke_width": 4}},
                            })
                    shots.append({
                        "id": f"{sid}_ST{st_idx:02d}_{st['template_id'][:5]}",
                        "shot_type": "meme_gif" if st["modality"] == "meme_gif" else "template_stage",
                        "f0": st["f0"], "frames": st_frames, "_src": str(st_mp4),
                        "_gif_src": str(gif_resolved) if gif_resolved else None,
                        "meme_mode": st.get("meme_mode", "framed_4x3_dimmed"),
                        "_geom": framing(RATIO_DIMS[ratio], ratio, "stage_native", 0.5, 1.0),
                        "clip_id": None, "template_id": st["template_id"], "canvas_id": st["canvas_id"],
                        "sub_beats": st["sub_beats"], "upscale": 1.0, "fit_mode": "stage_native",
                        "_stage_ref": st, "_job": st_job,
                    })

                for rf0, rf1 in br_ranges:
                    local_evs = [e for e in seg["events"] if rf0 <= e["t0"] * FPS < rf1 + 1]
                    for s0, s1 in allocate_shots(rf0, rf1, local_evs):
                        clip = pickers[ratio].pick(s1 - s0)
                        cpath = Path(clip.get("path") or clip.get("file"))
                        src = cpath if cpath.is_absolute() else (case / cpath)
                        fx = float(clip.get("focus_x", 0.5))
                        for e in local_evs:
                            if e["template_id"] in SUBJECT_ANCHORED and s0 <= e["t0"] * FPS < s1 and e.get("focus_src"):
                                fx = float(e["focus_src"][0])
                        g = framing(probe_wh(src), ratio, clip["_mode"], fx, float(max_upscale))
                        shots.append({
                            "id": f"{sid}_{clip['id']}", "shot_type": "fullscreen_broll", "f0": s0, "frames": s1 - s0,
                            "_src": str(src), "_geom": g, "clip_id": clip["id"],
                            "verified_visual_target": is_clip_verified_target(clip),
                            "clip_focus": [float(clip.get("focus_x", 0.5)), float(clip.get("focus_y", 0.45))],
                            "upscale": clip["_upscale"], "fit_mode": clip["_mode"], "push": clip.get("push"),
                        })

                shots.sort(key=lambda s: s["f0"])

                # Map OV_* / KT_* overlays + G18 Verified Visual Target Guard
                r_events = []
                for k, ev_orig in enumerate(seg["events"]):
                    ev = copy.deepcopy(ev_orig)
                    ef0 = int(round(ev["t0"] * FPS))
                    host = next((s for s in shots if s["f0"] <= ef0 < s["f0"] + s["frames"]), shots[-1])
                    if host["shot_type"] in ("template_stage", "meme_gif"):
                        host_end_f = host["f0"] + host["frames"]
                        nxt_host = next((s for s in shots if s["f0"] >= host_end_f and s["shot_type"] not in ("template_stage", "meme_gif")), None)
                        if nxt_host and (host_end_f / FPS - ev["t0"]) <= 0.30 and ev["t1"] - (nxt_host["f0"] / FPS) >= HOLD_MIN:
                            nudge_dt = round(nxt_host["f0"] / FPS - ev["t0"], 3)
                            ev["t0"] = round(nxt_host["f0"] / FPS, 3)
                            for pk in list(ev["props"].keys()):
                                if pk.endswith("_at_s") and isinstance(ev["props"][pk], (int, float)):
                                    ev["props"][pk] = round(max(0.0, float(ev["props"][pk]) - nudge_dt), 3)
                            for lk in sub_a._SUB_LIST_KEYS:
                                for el in (ev["props"].get(lk) or []):
                                    if isinstance(el, dict) and isinstance(el.get("at_s"), (int, float)):
                                        el["at_s"] = round(max(0.0, float(el["at_s"]) - nudge_dt), 3)
                            host = nxt_host
                        else:
                            continue
                    t1 = ev["t1"]
                    hc = clip_by_id.get(host.get("clip_id") or "", {})
                    host_verified = bool(ev.get("verified_visual_target")) or is_clip_verified_target(hc)
                    if ev["template_id"] in SUBJECT_ANCHORED and not host_verified:
                        kw_txt = str(ev["props"].get("label") or ev["props"].get("text") or ev["cue_text"])[:8]
                        if ratio == norm_ratios[0]:
                            degraded_targets.append({
                                "seg_id": sid, "t0": ev["t0"], "from_template": ev["template_id"],
                                "to_template": "OV_09_keyword_pop", "clip_id": host.get("clip_id"), "text": kw_txt,
                            })
                        ev["template_id"], ev["props"], ev["kind"], ev["focus_src"] = "OV_09_keyword_pop", {"text": kw_txt}, "text", None
                    if ev["template_id"] in SUBJECT_ANCHORED and ev.get("needs_clip_focus") and not ev.get("focus_src"):
                        if "focus_x" in hc and "focus_y" in hc:
                            ev["focus_src"] = [float(hc["focus_x"]), float(hc["focus_y"])]
                        else:
                            ev["template_id"], ev["props"], ev["kind"] = "OV_09_keyword_pop", {"text": str(ev["props"].get("label", ""))[:8]}, "text"

                    shot_end = (host["f0"] + host["frames"]) / FPS
                    if ev["template_id"] in SUBJECT_ANCHORED:
                        if shot_end - ev["t0"] < HOLD_MIN:
                            all_dropped.append({"seg_id": sid, "ratio": RATIO_LABEL[ratio], "cue": ev["cue_text"], "template_id": ev["template_id"], "spoken_t": ev["t0"], "reason": "subject_anchor_cross_cut"})
                            continue
                        t1 = min(t1, shot_end - 1 / FPS)
                        fxy = map_focus(ev.get("focus_src") or host.get("clip_focus") or [0.5, 0.45], host["_geom"])
                    else:
                        is_multi_ev = int(ev.get("sub_beats", 1)) >= 2 or ev["template_id"].startswith("KT_")
                        if host["shot_type"] == "fullscreen_broll" and not is_multi_ev and shot_end - ev["t0"] >= HOLD_MIN:
                            t1 = min(t1, shot_end - 1 / FPS)
                        fxy = ev.get("focus_src") or ([0.5, 0.40] if ratio == "9x16" else [0.5, 0.36])
                        if ev["in_avatar"]:
                            fxy = [0.5, 0.58] if ratio == "9x16" else [0.24, 0.42]

                    props_r = srv.rewrite_spec_media({**ev["props"], "focus_xy_norm": fxy}, base_dir=case)
                    if ev["template_id"] == "OV_10_magnifier_loupe":
                        if ev["props"].get("source_xy_norm"):
                            props_r["source_xy_norm"] = map_focus(ev["props"]["source_xy_norm"], host["_geom"])
                        _, _, r_l = loupe_geometry(ratio, props_r)
                        D = 2 * (r_l - 3)
                        lk = f"loupe_{D}"
                        if lk not in masks_cache:
                            lp = work / "masks" / f"{lk}.png"
                            masks_cache[lk] = lp
                            chrome_jobs.append({
                                "id": lk, "mode": "still", "stageShell": shell_url, "seekSec": 0.0,
                                "width": D, "height": D, "omitBackground": False, "outPath": str(lp),
                                "templateSpec": {"template_id": "__MSK_02_loupe_circle", "ratio": ratio, "custom_w": D, "custom_h": D, "props": {}},
                            })
                    mov = work / "ov" / f"{sid}_{ratio}_{k:02d}_{ev['template_id'][:5]}.mov"
                    dur = round(t1 - ev["t0"], 3)
                    ov_frames = max(1, int(round(dur * FPS)))
                    chrome_jobs.append({
                        "id": f"ov_{sid}_{ratio}_{k}", "mode": "clip", "stageShell": shell_url,
                        "fps": FPS, "frames": ov_frames, "durationS": dur, "width": W, "height": H, "omitBackground": True,
                        "templateSpec": {
                            "template_id": ev["template_id"], "ratio": ratio, "duration_s": dur,
                            "palette_id": master_palette_id, "brand": eff_brand, "omit_background": True, "props": props_r,
                        },
                        "outPath": str(mov), "outVideo": str(mov),
                    })
                    r_events.append({
                        **ev, "t1": round(t1, 3), "props_r": props_r, "focus_xy_norm": fxy,
                        "_mov": mov, "shot_id": host["id"], "verified_visual_target": host_verified,
                    })

                # Adaptive caption PNG jobs (deduplicated across segment/episode)
                light_map = [False] * max(1, total_f)
                for sh in shots:
                    if sh["shot_type"] in ("template_stage", "meme_gif") and str(sh.get("canvas_id") or "") in LIGHT_CANVASES:
                        for fi in range(max(0, int(sh["f0"])), min(total_f, int(sh["f0"] + sh["frames"]))):
                            light_map[fi] = True

                def _split_light_runs(fa: int, fb: int) -> List[Tuple[int, int, bool]]:
                    if fb <= fa:
                        return []
                    runs, r0, cur_l = [], fa, light_map[min(fa, len(light_map) - 1)]
                    for fi in range(fa + 1, fb):
                        lv = light_map[min(fi, len(light_map) - 1)]
                        if lv != cur_l:
                            runs.append((r0, fi, cur_l))
                            r0, cur_l = fi, lv
                    runs.append((r0, fb, cur_l))
                    return runs

                def _cap_png(txt: str, hi: str, is_lgt: bool) -> Path:
                    ckey = hashlib.sha1(f"{ratio}|{int(is_lgt)}|{txt}|{hi}".encode("utf-8")).hexdigest()[:16]
                    if ckey not in cap_png_cache:
                        cp = work / "subs" / f"cap_{ratio}_{ckey}.png"
                        cap_png_cache[ckey] = cp
                        chrome_jobs.append({
                            "id": f"cap_{ratio}_{ckey}", "mode": "still", "stageShell": shell_url, "seekSec": 0.0,
                            "width": W, "height": H, "omitBackground": True, "outPath": str(cp),
                            "templateSpec": {
                                "template_id": "__CAP_01_adaptive_subtitle", "ratio": ratio, "omit_background": True,
                                "palette_id": master_palette_id, "brand": eff_brand,
                                "props": {
                                    "text": txt, "highlight": hi if SUB_CFG[ratio]["highlight"] else "",
                                    "is_light_bg": is_lgt, "px": SUB_CFG[ratio]["px"], "y_center": SUB_CFG[ratio]["y_center"],
                                },
                            },
                        })
                    return cap_png_cache[ckey]

                blank_png = _cap_png("", "", False)
                entries: List[Tuple[Path, int]] = []
                cur = 0
                for c in seg["cues"][ratio]:
                    a = max(cur, int(round(c["t0"] * FPS)))
                    b = min(total_f, int(round(c["t1"] * FPS)))
                    if b <= a:
                        continue
                    if a > cur:
                        entries.append((blank_png, a - cur))
                    for r0, r1, is_lgt in _split_light_runs(a, b):
                        entries.append((_cap_png(c["text"], c.get("highlight", ""), is_lgt), r1 - r0))
                    cur = b
                if cur < total_f or not entries:
                    entries.append((blank_png, max(1, total_f - cur)))
                clist = work / "subs" / f"list_{sid}_{ratio}.txt"
                body: List[str] = []
                for pth, nf in entries:
                    body += [f"file '{pth.resolve()}'", f"duration {nf / FPS:.5f}"]
                body.append(f"file '{entries[-1][0].resolve()}'")
                clist.write_text("\n".join(body) + "\n", encoding="utf-8")

                seg["ratio_plans"][ratio] = {"shots": shots, "events": r_events, "sub_concat_list": clist}

        backdrop_info = plan_backdrops(segs, norm_ratios, pickers, clip_by_id, case, spec, chrome_jobs, work, master_palette_id, eff_brand, shell_url)

        if chrome_jobs:
            pending_jobs: List[Dict] = []
            for j in chrome_jobs:
                op = Path(str(j.get("outVideo") or j.get("outPath") or ""))
                if j.get("mode") == "still" and op.is_file() and op.stat().st_size > 100:
                    continue
                if j.get("mode") == "clip" and op.is_file() and op.stat().st_size > 500:
                    try:
                        exp_f = int(j.get("frames") or round(float(j.get("durationS") or 0) * FPS))
                        if exp_f > 0 and count_frames(op) == exp_f:
                            continue
                    except Exception:
                        pass
                pending_jobs.append(j)
            if pending_jobs:
                jf = work / "chrome_jobs.json"
                jf.write_text(json.dumps(pending_jobs, ensure_ascii=False), encoding="utf-8")
                r = ffmpeg_compat.run(
                    ["node", str(CHROME_HTML_RENDERER), "--jobs", str(jf), "--concurrency", str(max(1, min(4, int(concurrency))))],
                    capture_output=True, text=True,
                )
                if r.returncode != 0:
                    raise RuntimeError(f"chrome_html_renderer failed: {(r.stderr or r.stdout)[-2000:]}")
            for seg in segs:
                for ratio in norm_ratios:
                    for sh in seg["ratio_plans"][ratio]["shots"]:
                        if sh.get("base") == "footage":
                            got = count_frames(Path(sh["_src"]))
                            if got != sh["frames"]:
                                raise RuntimeError(f"[{ratio}] {sh['id']}: stage clip has {got} frames, expected {sh['frames']}")

    masters: List[Dict[str, str]] = []
    outputs: Dict[str, str] = {}
    fcprojs: Dict[str, str] = {}
    grids: Dict[str, str] = {}

    for ratio in norm_ratios:
        seg_videos: List[Tuple[int, Path]] = []
        with ThreadPoolExecutor(max_workers=max(1, int(workers))) as pool:
            futs = []
            for seg in segs:
                seg_mp4 = proj_media / f"seg_{seg['id']}_{ratio}.mp4"
                seg_videos.append((int(seg["frames"]), seg_mp4))
                futs.append(pool.submit(_compose_segment_video, seg, ratio, work, seg_mp4, masks_cache))
            for f in futs:
                f.result()
        lst = work / f"concat_{ratio}.txt"
        lst.write_text("\n".join(f"file '{p.resolve()}'" for _, p in seg_videos), encoding="utf-8")
        raw = work / f"raw_{ratio}.mp4"
        _sh(["ffmpeg", "-y", "-nostdin", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(raw)])
        final = out / f"{name}_{ratio}.mp4"
        if bgm_stem and bgm_stem.is_file():
            _sh([
                "ffmpeg", "-y", "-nostdin", "-v", "error", "-i", str(raw), "-i", str(bgm_stem),
                "-filter_complex", "[0:a][1:a]amix=inputs=2:duration=first:dropout_transition=0:normalize=0,loudnorm=I=-15:TP=-1.5:LRA=11[aout]",
                "-map", "0:v", "-map", "[aout]", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-ar", str(SR), "-movflags", "+faststart", str(final),
            ])
        else:
            _sh([
                "ffmpeg", "-y", "-nostdin", "-v", "error", "-i", str(raw), "-c:v", "copy",
                "-af", "loudnorm=I=-15:TP=-1.5:LRA=11", "-c:a", "aac", "-b:a", "192k", "-ar", str(SR), "-movflags", "+faststart", str(final),
            ])
        masters.append({"ratio": RATIO_LABEL[ratio], "path": final.name})
        outputs[ratio] = str(final)

        grid_png = out / f"review_grid_{ratio}.png"
        n_cells = 12
        sample_ts = [round(max(0.05, min(total_dur - 0.08, total_dur * (i + 0.5) / n_cells)), 2) for i in range(n_cells)]
        build_contact_sheet(final, grid_png, sample_ts, thumb_w=960 if ratio == "16x9" else 540)
        grid_jpg = compact_contact_sheet_jpg(grid_png) if grid_png.is_file() else None
        if grid_jpg and grid_jpg.is_file():
            grids[ratio] = str(grid_jpg)
        elif grid_png.is_file():
            grids[ratio] = str(grid_png)

        fcp = _export_fcproj_a(out / f"{name}_{ratio}.fcproj", f"{case.name}_{ratio}", ratio, seg_videos, voice_stem, bgm_stem, work)
        if fcp:
            fcprojs[ratio] = fcp

    for ratio in norm_ratios:
        allc, gt = [], 0.0
        for seg in segs:
            allc += [{**c, "t0": c["t0"] + gt, "t1": c["t1"] + gt} for c in seg["cues"][ratio]]
            gt += seg["dur"]
        W, H = RATIO_DIMS[ratio]
        sub_a.write_ass(allc, RATIO_LABEL[ratio], SUB_CFG[ratio], out / f"subtitles_{ratio}.ass", W, H)

    primary = "16x9" if "16x9" in norm_ratios else norm_ratios[0]
    tl_events: List[Dict] = []
    tl_stages: List[Dict] = []
    shots_by_ratio: Dict[str, List[Dict]] = {}
    clean_share: Dict[str, float] = {}

    for ratio in norm_ratios:
        gt = 0.0
        shots_out = []
        for seg in segs:
            rp = seg["ratio_plans"][ratio]
            ev_spans = [(e["t0"], e["t1"]) for e in rp["events"]]
            for sh in rp["shots"]:
                a, b = sh["f0"] / FPS, (sh["f0"] + sh["frames"]) / FPS
                busy = (sh["shot_type"] in ("template_stage", "meme_gif")) or any(e0 < b and e1 > a for e0, e1 in ev_spans)
                entry: Dict[str, Any] = {
                    "id": sh["id"], "shot_type": sh["shot_type"], "clip_id": sh["clip_id"],
                    "startSec": round(gt + a, 3), "endSec": round(gt + b, 3), "duration_s": round(b - a, 3),
                    "clean": (not busy), "upscale_factor": sh["upscale"], "fit_mode": sh["fit_mode"],
                    "loop": bool(sh["shot_type"] == "meme_gif" and sh.get("_gif_src")),
                    "chapter_label": False, "bottom_scrim": False,
                }
                if sh["shot_type"] == "fullscreen_broll":
                    entry["verified_visual_target"] = bool(sh.get("verified_visual_target", False))
                if sh["shot_type"] in ("template_stage", "meme_gif"):
                    entry["template_id"] = sh["template_id"]
                    entry["canvas_id"] = sh["canvas_id"]
                    entry["sub_beats"] = sh["sub_beats"]
                    if sh["shot_type"] == "meme_gif":
                        entry["meme_mode"] = sh.get("meme_mode", "framed_4x3_dimmed")
                    else:
                        entry["base"] = sh.get("base", "canvas")
                        if sh.get("base") == "footage":
                            entry["tint"] = sh["tint"]
                            entry["backdrop"] = [{"clip_id": x["clip_id"], "startSec": round(gt + a + x["t0"], 3), "endSec": round(gt + a + x["t1"], 3), "slow": x["slow"]} for x in sh["backdrop"]]
                if sh["shot_type"] == "fullscreen_avatar":
                    entry.update({"avatar_audio_source": "avatar_mp4_native", "avatar_speed_sync": True, "avatar_file": sh.get("avatar_file"), "avatar_speed": 1.0})
                shots_out.append(entry)
                if ratio == primary and sh["shot_type"] in ("template_stage", "meme_gif"):
                    st_ref = sh["_stage_ref"]
                    tl_stages.append({
                        "t0": round(gt + a, 3), "t1": round(gt + b, 3), "spoken_t": round(gt + st_ref["spoken_t"], 4),
                        "modality": st_ref["modality"], "template_id": st_ref["template_id"], "canvas_id": st_ref["canvas_id"],
                        "sub_beats": st_ref["sub_beats"], "cue_text": st_ref["cue_text"], "seg_id": seg["id"],
                        "shot_id": sh["id"], "sfx_accent": bool(st_ref.get("sfx_accent", False)),
                        "gif_path": _sanitize_props_for_timeline(st_ref.get("gif_path") or "", case),
                        "props": _sanitize_props_for_timeline(st_ref["props"], case),
                    })
            if ratio == primary:
                for e in rp["events"]:
                    other = {
                        RATIO_LABEL[r2]: m["focus_xy_norm"]
                        for r2 in norm_ratios
                        for m in [next((x for x in seg["ratio_plans"][r2]["events"] if x["t0"] == e["t0"] and x["template_id"] == e["template_id"]), None)]
                        if m is not None
                    }
                    tl_events.append({
                        "t0": round(gt + e["t0"], 3), "t1": round(gt + e["t1"], 3), "spoken_t": round(gt + e["spoken_t"], 4),
                        "kind": e["kind"], "template_id": e["template_id"], "sub_beats": int(e.get("sub_beats", 1)),
                        "sub_beat_times_s": [round(gt + bt, 3) for bt in (e.get("sub_beat_times_s") or [e["t0"]])],
                        "text": str(e["props"].get("text") or e["props"].get("title") or e["props"].get("value") or e["props"].get("label") or ""),
                        "focus_xy_norm": e["focus_xy_norm"], "focus_xy_norm_by_ratio": other, "shot_id": e["shot_id"],
                        "verified_visual_target": bool(e.get("verified_visual_target", False)), "seg_id": seg["id"],
                        "cue_text": e["cue_text"], "sfx_accent": bool(e.get("sfx_accent", False)),
                        "props": _sanitize_props_for_timeline({k: v for k, v in e["props"].items() if k != "focus_xy_norm"}, case),
                    })
            gt += seg["dur"]
        shots_by_ratio[RATIO_LABEL[ratio]] = shots_out
        br = [s for s in shots_out if s["shot_type"] == "fullscreen_broll"]
        clean_share[RATIO_LABEL[ratio]] = round(sum(1 for s in br if s["clean"]) / max(1, len(br)), 3) if br else 0.0

    primary_shots = shots_by_ratio[RATIO_LABEL[primary]]
    dur_by_mod = {
        "real_video": round(sum(s["duration_s"] for s in primary_shots if s["shot_type"] == "fullscreen_broll"), 3),
        "template_stage": round(sum(s["duration_s"] for s in primary_shots if s["shot_type"] == "template_stage"), 3),
        "meme_gif": round(sum(s["duration_s"] for s in primary_shots if s["shot_type"] == "meme_gif"), 3),
        "fullscreen_avatar": round(sum(s["duration_s"] for s in primary_shots if s["shot_type"] == "fullscreen_avatar"), 3),
    }
    modality_shares = {k: round(v / max(1e-6, total_dur), 3) for k, v in dur_by_mod.items()}
    visual_beats, visual_beats_pm, max_visual_gap_s = compute_visual_beat_telemetry(total_dur, tl_stages, tl_events)
    text_s = sum(e["t1"] - e["t0"] for e in tl_events if e["kind"] == "text")
    ov_s = sum(e["t1"] - e["t0"] for e in tl_events)

    text_pal = ["#FFFFFF", "#409CFF", "#0066CC", "#E5C17B", "#A67832", "#FF4D58", "#D9232E", "#FFE600"]
    if master_palette_id == "P_brand" and acc_hex not in text_pal:
        text_pal.insert(1, acc_hex)
    stroke_pal = [*text_pal, "rgba(255,255,255,0.55)", "#FF453A"]

    timeline = {
        "schema_version": VERSION,
        "engine": "A",
        "case": case.name,
        "renderer": "studio/engines/engine_a.py",
        "spec_source": spec.get("_source"),
        "master_canvas_id": master_canvas_id,
        "master_palette_id": master_palette_id,
        "master_palette_name": MASTER_PALETTE_NAMES.get(master_palette_id, master_palette_id),
        "brand": {**eff_brand, "effective_accent_hex": acc_hex},
        "pure_live_test": bool(spec.get("pure_live_test", False)),
        "fps": FPS,
        "duration_s": total_dur,
        "aspect_ratio_plan": {"video_masters": [f"{RATIO_LABEL[r]} ({RATIO_DIMS[r][0]}x{RATIO_DIMS[r][1]})" for r in norm_ratios], "max_upscale": max_upscale},
        "masters": masters,
        "text_palette": text_pal,
        "stroke_palette": stroke_pal,
        "font_zh": "PingFang SC Semibold",
        "font_en": "SF Pro Display",
        "subtitles": {
            RATIO_LABEL[r]: {
                "path": f"subtitles_{r}.ass", "font_px": SUB_CFG[r]["px"], "max_chars": SUB_CFG[r]["max_units"],
                "y_center": SUB_CFG[r]["y_center"], "pure_white": not SUB_CFG[r]["highlight"],
            } for r in norm_ratios
        },
        "chapter_label_persistent": False,
        "bottom_scrim": False,
        "no_dark_board_bg": True,
        "text_bg_box": False,
        "aigc_explicit_label": False,
        "aigc_platform_declaration": True,
        "modality_durations_s": dur_by_mod,
        "modality_shares": modality_shares,
        "stage_base": {RATIO_LABEL[r]: backdrop_info.get(r, {}) for r in norm_ratios},
        "footage_visible_share": round((dur_by_mod["real_video"] + backdrop_info.get(primary, {}).get("stage_footage_s", 0.0)) / max(1e-6, total_dur), 3),
        "stage_events": tl_stages,
        "overlay_events": tl_events,
        "degraded_unverified_targets": degraded_targets,
        "dropped_overlay_events": all_dropped,
        "visual_beats_count": visual_beats,
        "visual_beats_per_min": visual_beats_pm,
        "max_visual_gap_s": max_visual_gap_s,
        "overlay_events_per_min": round(len(tl_events) / max(1e-6, total_dur / 60.0), 2),
        "text_overlay_time_share": round(text_s / max(1e-6, total_dur), 3),
        "overlay_time_share": round(ov_s / max(1e-6, total_dur), 3),
        "clean_broll_shot_share": clean_share.get(RATIO_LABEL[primary], 0.0),
        "clean_broll_shot_share_by_ratio": clean_share,
        "max_concurrent_overlays": 1 if (tl_events or tl_stages) else 0,
        "sfx_accents": sum(1 for e in tl_events if e.get("sfx_accent")) + sum(1 for s in tl_stages if s.get("sfx_accent")),
        "sfx_whoosh_per_cut": False,
        "skipped_clips_upscale": {RATIO_LABEL[r]: pickers[r].skipped for r in norm_ratios},
        "clips_over_max_upscale": {RATIO_LABEL[r]: pickers[r].degraded for r in norm_ratios},
        "shots": primary_shots,
        "shots_by_ratio": shots_by_ratio,
    }
    tl_path = out / "timeline.json"
    tl_path.write_text(json.dumps(timeline, ensure_ascii=False, indent=2), encoding="utf-8")

    qa_report: Optional[Dict[str, Any]] = None
    if run_qa:
        try:
            qa_payload = _collect_qa_a_payload(out)
            qa_report = brain_client.qa_review_engine_a(qa_payload)
            (out / "qa_report.json").write_text(json.dumps(qa_report, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception as exc:
            qa_report = {"ok": None, "note": f"QA skipped: {exc}"}

    if not keep_work:
        shutil.rmtree(work, ignore_errors=True)

    return {
        "ok": True if (qa_report is None or qa_report.get("ok") is not False) else False,
        "engine": "engine_a",
        "version": VERSION,
        "case": case.name,
        "out_dir": str(out),
        "duration_s": total_dur,
        "brand": timeline["brand"],
        "outputs": outputs,
        "fcproj": fcprojs,
        "review_grids": grids,
        "timeline_path": str(tl_path),
        "modality_shares": modality_shares,
        "footage_visible_share": timeline["footage_visible_share"],
        "visual_beats_per_min": visual_beats_pm,
        "max_visual_gap_s": max_visual_gap_s,
        "degraded_unverified_targets": len(degraded_targets),
        "qa": qa_report,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Mediar Engine A v6.16 全模态主渲染器（零 PIL/numpy + 双母版 + .fcproj）")
    ap.add_argument("--case", required=True)
    ap.add_argument("--spec", default="engine_a_spec.json")
    ap.add_argument("--ratios", default="16x9,9x16")
    ap.add_argument("--segments", default="")
    ap.add_argument("--max-seconds", type=float, default=0.0)
    ap.add_argument("--max-upscale", type=float, default=1.5)
    ap.add_argument("--out-dir", default="")
    ap.add_argument("--name", default="final")
    ap.add_argument("--concurrency", type=int, default=3)
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--theme", default="")
    ap.add_argument("--accent-hex", default="")
    ap.add_argument("--channel-name", default="")
    ap.add_argument("--slogan", default="")
    ap.add_argument("--keep-work", action="store_true")
    args = ap.parse_args()
    brand_ov: Optional[Dict[str, Any]] = None
    if any([args.theme, args.accent_hex, args.channel_name, args.slogan]):
        brand_ov = {
            "theme": args.theme or None,
            "accent_hex": args.accent_hex or None,
            "channel_name": args.channel_name,
            "slogan": args.slogan,
            "use_identity_line": False,
        }
    res = render_engine_a(
        args.case,
        spec_file=args.spec,
        ratios=[x.strip() for x in args.ratios.split(",") if x.strip()],
        segments=[x.strip() for x in args.segments.split(",") if x.strip()] or None,
        max_seconds=args.max_seconds,
        max_upscale=args.max_upscale,
        out_dir=args.out_dir or None,
        name=args.name,
        concurrency=args.concurrency,
        workers=args.workers,
        brand=brand_ov,
        require_brand_confirm=bool(brand_ov),
        keep_work=args.keep_work,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
