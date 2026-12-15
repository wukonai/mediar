"""录屏里「哪里在动」：给录屏教程的放大找落点。

口播念到某个词时，录屏里发生变化的那一小块才是观众该看的地方（输入框里敲字、菜单弹出、列表高亮）。
这里只读录屏本身：把那一段按低分辨率逐帧相减，变化集中在一小块时给出这一块的中心；
整页都在变（翻页、换页面）或几乎没变时不给落点，调用方就不放大。不猜位置。
"""
from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional

from studio import ffmpeg_compat

GRID_W = 96
SAMPLE_FPS = 6
# 单个格子里一次变化的灰度差超过这个值才算「动了」（压缩噪点在 4 以内）
CELL_DIFF = 18
# 动着的格子占全图的比例：低于下限是几乎没变，高于上限是整页在变，都不放大
MIN_ACTIVE_SHARE = 0.002
MAX_ACTIVE_SHARE = 0.38


def _frames(video: Path, t0: float, t1: float, gw: int, gh: int) -> List[bytes]:
    proc = ffmpeg_compat.run(
        [
            "ffmpeg", "-hide_banner", "-loglevel", "error",
            "-ss", f"{max(0.0, t0):.3f}", "-t", f"{max(0.2, t1 - t0):.3f}", "-i", str(video),
            "-vf", f"fps={SAMPLE_FPS},scale={gw}:{gh}:flags=area,format=gray",
            "-f", "rawvideo", "-pix_fmt", "gray", "-",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=True,
    )
    raw = proc.stdout
    size = gw * gh
    return [raw[i:i + size] for i in range(0, len(raw) - size + 1, size)]


def activity_focus(video: Path, t0: float, t1: float, *, width: int, height: int) -> Optional[Dict[str, Any]]:
    """返回 ``{"x", "y", "share"}``（0–1 的画面坐标和动着的面积占比）；没有集中的变化返回 None。"""
    gw = GRID_W
    gh = max(8, int(round(GRID_W * height / max(1, width))))
    frames = _frames(Path(video), t0, t1, gw, gh)
    if len(frames) < 2:
        return None
    heat = [0] * (gw * gh)
    for a, b in zip(frames, frames[1:]):
        for i in range(gw * gh):
            d = a[i] - b[i]
            if d < 0:
                d = -d
            if d >= CELL_DIFF:
                heat[i] += d
    active = [i for i, v in enumerate(heat) if v > 0]
    share = len(active) / float(gw * gh)
    if share < MIN_ACTIVE_SHARE or share > MAX_ACTIVE_SHARE:
        return None
    total = float(sum(heat[i] for i in active))
    cx = sum((i % gw + 0.5) * heat[i] for i in active) / total / gw
    cy = sum((i // gw + 0.5) * heat[i] for i in active) / total / gh
    return {"x": round(cx, 4), "y": round(cy, 4), "share": round(share, 4)}
