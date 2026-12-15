"""电影片段里的黑场：拉片类画面直接用整段原片时，别让黑场（片中的淡出淡入、转场黑屏）落进要用的那一段。

创作者给的片段不是为本片剪好的：一部老片里常有一两秒的淡出到黑再淡入。口播还在讲，画面却是一片黑，
看起来就像出了故障。这里只读片子本身：在要用的这一段里找连续的黑场，有就把起点挪到黑场之后；
挪完这一段还放不下（片子剩下的不够长）就不动，由逐帧检查如实报出来。不改片子，不剪掉黑场。
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import List, Optional, Tuple

from studio import ffmpeg_compat

# 连续黑多久才算黑场（片中正常的暗镜头不会整幅都黑）、判黑的亮度和黑像素占比
MIN_DARK_S = 0.3
PIX_TH = 0.12
RATIO_TH = 0.98
# 挪过黑场后多留一点，别正好停在淡入的第一帧
SETTLE_S = 0.1
MAX_HOPS = 4

_RUN = re.compile(r"black_start:(?P<a>[0-9.]+)\s+black_end:(?P<b>[0-9.]+)")


def dark_runs(video: Path, t0: float, t1: float, *, min_s: float = MIN_DARK_S) -> List[Tuple[float, float]]:
    """``[t0, t1)`` 里连续黑屏 ≥ ``min_s`` 秒的区间（源片时间，秒）。"""
    proc = ffmpeg_compat.run(
        [
            "ffmpeg", "-hide_banner", "-nostats", "-loglevel", "info",
            "-ss", f"{max(0.0, t0):.3f}", "-t", f"{max(0.1, t1 - t0):.3f}", "-i", str(video),
            "-vf", f"blackdetect=d={min_s}:pix_th={PIX_TH}:picture_black_ratio_th={RATIO_TH}",
            "-an", "-f", "null", "-",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        errors="replace",
    )
    out: List[Tuple[float, float]] = []
    for m in _RUN.finditer(proc.stderr or ""):
        a, b = float(m.group("a")), float(m.group("b"))
        out.append((round(t0 + a, 3), round(t0 + b, 3)))
    return out


def source_duration(video: Path) -> Optional[float]:
    proc = ffmpeg_compat.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(video)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        return float((proc.stdout or "").strip())
    except ValueError:
        return None


def clean_window_start(video: Path, start_s: float, dur_s: float) -> Tuple[float, List[Tuple[float, float]]]:
    """要用 ``video`` 从 ``start_s`` 起的 ``dur_s`` 秒：返回（起点, 挪过的黑场区间）。

    窗口里没有黑场、或挪过去以后片子不够长，起点原样返回（后者黑场区间也不报，调用方当没有处理）。
    """
    total = source_duration(video)
    start = float(start_s)
    skipped: List[Tuple[float, float]] = []
    for _ in range(MAX_HOPS):
        runs = dark_runs(video, start, start + dur_s)
        if not runs:
            return start, skipped
        nxt = runs[0][1] + SETTLE_S
        if total is not None and nxt + dur_s > total + 1e-6:
            return float(start_s), []
        skipped.append(runs[0])
        start = round(nxt, 3)
    return float(start_s), []
