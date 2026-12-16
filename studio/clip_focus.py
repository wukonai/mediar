"""按主体取景：横屏素材放进竖屏（或竖屏素材放进横屏）时，多出来的那一边留哪一段。

原来一律取正中（``_prepare_clean_clip`` 的 ``focus_xy`` 默认），主体不在正中的镜头会被切掉：
例如一条人在画面最左边跑步的横屏素材，转竖屏后正中是一片天空。这里从这一段素材自己的画面里找主体在哪儿：

- 在这一段的时间范围里均匀抽几帧，缩成一张很小的灰度图；
- 相邻两帧逐像素相减，在动的地方亮（减掉这一对帧的中位数：整幅画面一起轻微变化时不算）；
- 沿多出来的那一边，用裁剪窗口那么宽的窗口滑动，挑动得最多的位置，再把动的质心放到窗口中间。

**只在有把握时才离开正中**，三条都要满足，否则返回「不明确」、调用方照原来的取景走：

1. 镜头基本是稳的：相邻两帧里变化超过阈值的像素不到 ``_MAX_COVERAGE``（航拍、前进、摇镜头时整幅画面都在变，
   变化的位置说明不了主体在哪儿；原先试过把边缘细节也算进去，云、水面、树叶会把窗口拉到画面边上，更糟）；
2. 变化集中在一处：最好的窗口盖住至少 ``_MIN_MASS`` 的变化；
3. 比取正中明显更好：最好的窗口比正中的窗口多盖 ``_MIN_GAIN`` 倍。

只用标准库和 ffmpeg，不要 numpy。分析的是这一段本身（入点、时长都由调用方给），同一条素材被切成几段时每段各自找；
静止的图片、没有明显动体的镜头永远取正中（这里不去猜没动的东西哪个是主体）。比例本来就一样的素材不分析（返回 ``None``）。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from studio import ffmpeg_compat

_ANALYZE_W = 64           # 分析用的缩小宽度（像素）：只为找主体在哪一带，不用大
_MIN_FRAMES = 4
_MAX_FRAMES = 12
_FRAMES_PER_S = 3.0
_DIFF_THRESHOLD = 10      # 两帧同一个像素亮度差超过它算「变了」（0–255）
_MAX_COVERAGE = 0.10      # 变了的像素占比超过它，当镜头在动（不找主体）
_MIN_MASS = 0.75          # 最好的窗口至少盖住这么多的变化
_MIN_GAIN = 1.5           # 最好的窗口比正中的窗口至少多盖这么多倍
_NEAR_BEST = 0.96         # 总量不到最好窗口的这个比例才不算够好
_CENTER_PULL = 0.05       # 够好的窗口里，偏离正中一点就在挑中心时加这么多罚
_ASPECT_TOL = 0.04        # 源片和目标画幅比例差在这以内当同一个比例
_IMG_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"}


def probe_size(path: Path) -> Optional[Tuple[int, int]]:
    """源片显示出来的像素宽高（带旋转标记的按转正以后算，和 ffmpeg 解出来的一致）；读不出来返回 ``None``。"""
    try:
        res = ffmpeg_compat.run(
            ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_streams", "-of", "json", str(path)],
            capture_output=True, text=True, check=True,
        )
        st = (json.loads(res.stdout or "{}").get("streams") or [{}])[0]
        w, h = int(st.get("width") or 0), int(st.get("height") or 0)
        from .media_profile import _rotation
        if _rotation(st) in (90, 270):
            w, h = h, w
        return (w, h) if w > 0 and h > 0 else None
    except Exception:
        return None


def _sample_frames(path: Path, start_s: float, dur_s: float, aw: int, ah: int, n: int) -> List[bytes]:
    """这一段里均匀取 n 帧、缩成 aw×ah 的灰度图（每帧 aw*ah 字节）。取不到返回空列表。"""
    scale = f"scale={aw}:{ah}:flags=area,format=gray"
    if Path(path).suffix.lower() in _IMG_EXTS:
        cmd = ["ffmpeg", "-v", "error", "-i", str(path), "-vf", scale, "-frames:v", "1"]
    else:
        d = max(0.2, dur_s)
        cmd = ["ffmpeg", "-v", "error", "-ss", f"{max(0.0, start_s):.3f}", "-t", f"{d:.3f}", "-i", str(path),
               "-vf", f"fps={n / d:.4f},{scale}", "-frames:v", str(n)]
    cmd += ["-f", "rawvideo", "-pix_fmt", "gray", "-"]
    try:
        res = ffmpeg_compat.run(cmd, capture_output=True, check=True)
    except Exception:
        return []
    buf = res.stdout or b""
    size = aw * ah
    return [buf[i * size:(i + 1) * size] for i in range(len(buf) // size)]


def _motion(frames: Sequence[bytes], aw: int, ah: int) -> Tuple[List[float], float]:
    """每个像素在这一段里动了多少（aw*ah 个，按行排），和镜头的平均「变了的像素占比」。"""
    acc = [0.0] * (aw * ah)
    covs: List[float] = []
    for a, b in zip(frames, frames[1:]):
        diffs = [abs(a[i] - b[i]) for i in range(aw * ah)]
        covs.append(sum(1 for d in diffs if d > _DIFF_THRESHOLD) / len(diffs))
        med = sorted(diffs)[len(diffs) // 2]
        for i, d in enumerate(diffs):
            if d > med:
                acc[i] += d - med
    return acc, (sum(covs) / len(covs) if covs else 0.0)


def _best_window(profile: Sequence[float], win: int) -> Tuple[float, float, float]:
    """一维的「动得多不多」分布里，宽 ``win`` 格的窗口挑哪儿：返回 (窗口中心占全长的比例, 窗口盖住的变化占比, 比正中的窗口多盖几倍)。

    先找盖住总量最多的窗口；总量差不到 ``_NEAR_BEST`` 的窗口都算够好，其中挑中心离窗口内变化质心最近的
    （主体放在窗口中间，不是贴着窗口边缘被切掉半个），质心相同时靠近正中的赢。
    """
    n = len(profile)
    win = max(1, min(n, win))
    if win >= n:
        return 0.5, 1.0, 1.0
    pre = [0.0]
    for v in profile:
        pre.append(pre[-1] + v)
    scores = [pre[s + win] - pre[s] for s in range(0, n - win + 1)]
    top = max(scores)
    total = pre[-1]
    if total <= 1e-9:
        return 0.5, 0.0, 1.0
    best = scores.index(top)
    span = profile[best:best + win]
    centroid = (best + sum(i * v for i, v in enumerate(span)) / sum(span) + 0.5) / n
    good = [i for i, v in enumerate(scores) if v >= top * _NEAR_BEST]
    pick = min(good, key=lambda i: (abs((i + win / 2.0) / n - centroid) + _CENTER_PULL * abs((i + win / 2.0) / n - 0.5)))
    centre_score = scores[(len(scores) - 1) // 2]
    return (pick + win / 2.0) / n, top / total, top / max(centre_score, 1e-9)


def find_subject(
    path: Path,
    *,
    start_s: float,
    dur_s: float,
    out_aspect: float,
    src_size: Optional[Tuple[int, int]] = None,
) -> Optional[Dict[str, Any]]:
    """这一段素材放进宽高比 ``out_aspect`` 的画幅，主体在哪儿。

    返回 ``{"x": 0–1, "y": 0–1, "axis": "x" | "y", "clear": 有没有把握, "coverage", "mass", "gain", "src_size"}``
    （主体中心占源画面宽、高的比例；多出来的那一边以外的方向保持 0.5）。``clear`` 为假时 x / y 是 0.5（没把握就取正中，不猜）；
    源片和目标画幅比例一样、读不出尺寸、取不到画面时返回 ``None``，调用方照原来的取景走。
    """
    size = src_size or probe_size(Path(path))
    if not size or out_aspect <= 0:
        return None
    sw, sh = size
    src_aspect = sw / sh
    if abs(src_aspect / out_aspect - 1.0) <= _ASPECT_TOL:
        return None
    aw = _ANALYZE_W
    ah = max(12, min(120, int(round(aw * sh / sw))))
    n = max(_MIN_FRAMES, min(_MAX_FRAMES, int(round(dur_s * _FRAMES_PER_S))))
    frames = [f for f in _sample_frames(Path(path), start_s, dur_s, aw, ah, n) if len(f) == aw * ah]
    if len(frames) < 2:
        return None
    motion, coverage = _motion(frames, aw, ah)
    if src_aspect > out_aspect:
        # 源片更宽：左右多出来，沿横向找
        axis, win = "x", int(round(aw * out_aspect / src_aspect))
        profile = [sum(motion[y * aw + x] for y in range(ah)) for x in range(aw)]
    else:
        axis, win = "y", int(round(ah * src_aspect / out_aspect))
        profile = [sum(motion[y * aw:(y + 1) * aw]) for y in range(ah)]
    pos, mass, gain = _best_window(profile, win)
    clear = coverage <= _MAX_COVERAGE and mass >= _MIN_MASS and gain >= _MIN_GAIN
    at = round(pos, 4) if clear else 0.5
    return {"x": at if axis == "x" else 0.5, "y": at if axis == "y" else 0.5, "axis": axis, "clear": clear,
            "coverage": round(coverage, 3), "mass": round(mass, 3), "gain": round(min(gain, 999.0), 2), "src_size": [sw, sh]}


_HEAD_STILL_MAX = 0.02    # 头顶以上那一段的变化占全段不到这么多，才算头顶上面是不动的背景
_HEAD_MIN_TOP = 0.06      # 头顶至少离画面上沿这么远（最上面一行就在动：多半是镜头在动或人顶到了边，说明不了头在哪儿）
_HEADROOM = 0.06          # 窗口里头顶上面留的空，占窗口高的比例


def _probe_duration(path: Path) -> Optional[float]:
    try:
        res = ffmpeg_compat.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                                capture_output=True, text=True, check=True)
        d = float((res.stdout or "").strip() or 0)
        return d if d > 0 else None
    except Exception:
        return None


def head_window(
    path: Path,
    *,
    win_frac: float,
    start_s: float = 0.0,
    dur_s: Optional[float] = None,
    src_size: Optional[Tuple[int, int]] = None,
) -> Optional[Dict[str, Any]]:
    """主讲缩成小圆窗时，竖着取哪一段把头放进去（窗口高占源画面高的 ``win_frac``）。

    口播多半是人对着镜头、背景不动：从上往下数，开始有变化的那一行就是头顶。两条都满足才算数：头顶以上那一段
    基本不动（整幅画面都在变是镜头在动，说明不了头在哪儿）；头顶离画面上沿有点距离。算数时把头顶放在窗口上沿往下
    ``_HEADROOM`` 个窗口高的地方，返回 ``{"y": 窗口中心占源画面高的比例, "head_top", "still_above", "src_size"}``；
    不算数、取不到画面、静止的图片返回 ``None``，调用方照原来的取景走。``dur_s`` 不给时看整条（帧均匀取在全片）。
    """
    path = Path(path)
    if path.suffix.lower() in _IMG_EXTS or not (0.0 < float(win_frac) < 1.0):
        return None
    size = src_size or probe_size(path)
    dur = dur_s if dur_s and dur_s > 0 else _probe_duration(path)
    if not size or not dur:
        return None
    sw, sh = size
    aw = _ANALYZE_W
    ah = max(12, min(160, int(round(aw * sh / sw))))
    n = max(_MIN_FRAMES, min(_MAX_FRAMES, int(round(dur * _FRAMES_PER_S))))
    frames = [f for f in _sample_frames(path, start_s, dur, aw, ah, n) if len(f) == aw * ah]
    if len(frames) < 2:
        return None
    motion, _ = _motion(frames, aw, ah)
    rows = [sum(motion[y * aw:(y + 1) * aw]) for y in range(ah)]
    total = sum(rows)
    if total <= 1e-9:
        return None
    acc, top = 0.0, 0
    for y, v in enumerate(rows):
        if acc + v > total * _HEAD_STILL_MAX:
            top = y
            break
        acc += v
    head_top = top / ah
    if head_top < _HEAD_MIN_TOP:
        return None
    w = float(win_frac)
    centre = head_top - _HEADROOM * w + w / 2.0
    centre = max(w / 2.0, min(1.0 - w / 2.0, centre))
    return {"y": round(centre, 4), "head_top": round(head_top, 4), "still_above": round(acc / total, 4), "src_size": [sw, sh]}
