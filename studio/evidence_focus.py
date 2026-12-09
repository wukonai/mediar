"""证据图取景：把一张证据图裁成「要给人看的那一块」。

长网页截图原样塞进证据窗，字小到看不清，两边的导航栏还占掉一半宽度。规格里每张证据图可以带
``focus``::

    {"img": "…/pricing.png",
     "focus": {"aspect": 1.037,              # 证据窗内容区的宽高比（编导按版式给）
               "crop": [22, 4, 58, 40],      # 可选：创作者 / agent 看图后指定的区域，原图的百分比 [x, y, w, h]
               "auto": {"always_below": …, "sidebar_below": …}},   # 可选：没写 crop 时什么样的图自动取景（见 auto_crop）
     "highlights": [{"x": 40, "y": 22, "w": 28, "h": 7, …}]}   # 高亮框，也是原图的百分比

这里做三件事，全在本机，只用 ffmpeg 和标准库：

1. 指定了 ``crop`` 就照裁；没指定、规格又给了 ``auto`` 时，图比证据窗高出一截（网页长截图）才自动取景：
   去掉四周空白、去掉左右两边的导航栏 / 目录栏，从正文顶上往下取一屏。高出多少才裁由规格定，这里不带默认值：
   规格没给 ``auto`` 就不自动裁，整张放进去。
2. 裁好的图写进缓存目录（原图不动），事件的 ``img`` 换成它，并记下 ``img_aspect``（模板按它排版）。
3. 高亮框从「原图的百分比」换成「裁好这张图的百分比」，框住的还是原来那个位置。
"""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from studio import ffmpeg_compat

EVENT_LISTS = ("events", "boards", "zoom_events")
_ANALYZE_W = 240        # 分析用的缩小宽度（像素），够分出栏和空白
_EDGE_DELTA = 22        # 相邻像素亮度差超过它算「有内容」
_GUTTER_ROWS = 0.018    # 一列里有内容的行不到这个比例，算栏间空白
_SIDEBAR_MAX = 0.27     # 边栏最宽占内容宽度的比例
_MAIN_MIN = 0.42        # 去掉边栏后正文至少还剩这么宽，否则不去


def probe_size(path: Path) -> Optional[Tuple[int, int]]:
    try:
        res = ffmpeg_compat.run(
            ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height", "-of", "json", str(path)],
            capture_output=True, text=True, check=True,
        )
        st = (json.loads(res.stdout or "{}").get("streams") or [{}])[0]
        w, h = int(st.get("width") or 0), int(st.get("height") or 0)
        return (w, h) if w > 0 and h > 0 else None
    except Exception:
        return None


def _gray_map(path: Path, size: Tuple[int, int]) -> Optional[Tuple[int, int, bytes]]:
    w, h = size
    aw = min(_ANALYZE_W, w)
    ah = max(8, min(1600, int(round(h * aw / w))))
    try:
        res = ffmpeg_compat.run(
            [
                "ffmpeg", "-v", "error", "-i", str(path), "-frames:v", "1",
                "-vf", f"scale={aw}:{ah}:flags=area,format=gray",
                "-f", "rawvideo", "-pix_fmt", "gray", "-",
            ],
            capture_output=True, check=True,
        )
    except Exception:
        return None
    buf = res.stdout or b""
    if len(buf) < aw * ah:
        return None
    return aw, ah, buf[: aw * ah]


def _ink(aw: int, ah: int, buf: bytes) -> List[bytearray]:
    """每个像素有没有内容（和右边 / 下边的像素亮度差得多）。"""
    rows: List[bytearray] = []
    for y in range(ah):
        row = bytearray(aw)
        base = y * aw
        nxt = base + aw if y + 1 < ah else base
        for x in range(aw - 1):
            p = buf[base + x]
            if abs(p - buf[base + x + 1]) > _EDGE_DELTA or abs(p - buf[nxt + x]) > _EDGE_DELTA:
                row[x] = 1
        rows.append(row)
    return rows


def _content_box(ink: List[bytearray], aw: int, ah: int) -> Tuple[int, int, int, int]:
    """去掉四周空白以后内容占的范围（缩小图上的像素，右下不含）。"""
    row_has = [sum(r) >= 2 for r in ink]
    col_cnt = [0] * aw
    for r in ink:
        for x in range(aw):
            col_cnt[x] += r[x]
    col_has = [c >= 2 for c in col_cnt]
    if not any(row_has) or not any(col_has):
        return 0, 0, aw, ah
    y0 = row_has.index(True)
    y1 = ah - row_has[::-1].index(True)
    x0 = col_has.index(True)
    x1 = aw - col_has[::-1].index(True)
    return x0, y0, x1, y1


def _main_column(ink: List[bytearray], box: Tuple[int, int, int, int]) -> Tuple[int, int]:
    """长网页的正文那一栏：两边各去掉最多一条边栏（和正文之间隔着从上到下的空白）。"""
    x0, y0, x1, y1 = box
    width = x1 - x0
    if width < 40:
        return x0, x1
    # 顶上通栏的导航条会把栏间空白「连」起来：跳过最上面一段再数
    ys = y0 + int((y1 - y0) * 0.12)
    rows = ink[ys:y1]
    if len(rows) < 20:
        return x0, x1
    frac = [sum(r[x] for r in rows) / len(rows) for x in range(x0, x1)]
    gutter = [f < _GUTTER_ROWS for f in frac]
    # 分段：连续的非空白列是一段；段之间至少隔 2 列空白
    segs: List[List[int]] = []
    k = 0
    while k < width:
        if gutter[k]:
            k += 1
            continue
        j = k
        while j < width and not gutter[j]:
            j += 1
        if segs and k - segs[-1][1] < 2:
            segs[-1][1] = j
        else:
            segs.append([k, j])
        k = j
    if len(segs) < 2:
        return x0, x1
    lo, hi = 0, len(segs) - 1
    # 左边栏：贴着左边、够窄
    if segs[lo][1] <= width * _SIDEBAR_MAX and hi > lo:
        lo += 1
    # 右边栏
    if width - segs[hi][0] <= width * _SIDEBAR_MAX and hi > lo:
        hi -= 1
    mx0, mx1 = segs[lo][0], segs[hi][1]
    if mx1 - mx0 < width * _MAIN_MIN:
        return x0, x1
    return x0 + mx0, x0 + mx1


def _ratio_of(policy: Dict[str, Any], key: str) -> float:
    try:
        v = float(policy.get(key) or 0.0)
    except (TypeError, ValueError):
        return 0.0
    return v if 0.0 < v <= 1.0 else 0.0


def auto_crop(path: Path, size: Tuple[int, int], aspect: float, policy: Dict[str, Any]) -> Optional[Tuple[int, int, int, int]]:
    """长图自动取景，返回原图上的 (x, y, w, h)；不用裁时返回 None。

    ``policy`` 是规格里的 ``focus.auto``，两个门槛都是「图的宽高比 ÷ 证据窗的宽高比」（证据窗里看得到的那部分占整张的多少）：

    - ``always_below``：不到它就裁（长截图）。
    - ``sidebar_below``：不到它、两边又带导航栏 / 目录栏的才裁（网页）；不给就只看上一条。

    一整张的图表 / 表格哪怕比证据窗高一点也不裁，整张放进去：编导对这类图不给 ``sidebar_below``。
    """
    w, h = size
    always = _ratio_of(policy, "always_below")
    limit = max(always, _ratio_of(policy, "sidebar_below"))
    if aspect <= 0 or limit <= 0:
        return None
    ratio = (w / h) / aspect
    if ratio >= limit:
        return None
    got = _gray_map(path, size)
    if got is None:
        return None
    aw, ah, buf = got
    ink = _ink(aw, ah, buf)
    box = _content_box(ink, aw, ah)
    mx0, mx1 = _main_column(ink, box)
    has_sidebar = (mx1 - mx0) < (box[2] - box[0]) * 0.88
    if ratio >= always and not has_sidebar:
        return None
    sx, sy = w / aw, h / ah
    pad = max(1, int(round((mx1 - mx0) * 0.02)))
    cx0 = max(0, int(math.floor((mx0 - pad) * sx)))
    cx1 = min(w, int(math.ceil((mx1 + pad) * sx)))
    cw = cx1 - cx0
    ch = int(round(cw / aspect))
    cy0 = max(0, int(math.floor(box[1] * sy)) - int(round(ch * 0.015)))
    if ch >= h:
        return None
    if cy0 + ch > h:
        cy0 = h - ch
    return cx0, cy0, cw, ch


def _pct_crop(crop: Sequence[Any], size: Tuple[int, int]) -> Optional[Tuple[int, int, int, int]]:
    try:
        x, y, cw, ch = (float(v) for v in crop)
    except (TypeError, ValueError):
        return None
    w, h = size
    x = max(0.0, min(99.0, x))
    y = max(0.0, min(99.0, y))
    cw = max(1.0, min(100.0 - x, cw))
    ch = max(1.0, min(100.0 - y, ch))
    px = (int(round(w * x / 100.0)), int(round(h * y / 100.0)), int(round(w * cw / 100.0)), int(round(h * ch / 100.0)))
    if px[2] < 16 or px[3] < 16:
        return None
    return px


def _remap_highlights(hls: Any, rect: Tuple[int, int, int, int], size: Tuple[int, int]) -> List[Dict[str, Any]]:
    """高亮框：原图百分比 → 裁好这张图的百分比。完全落在裁剪范围外的框丢掉。"""
    w, h = size
    rx, ry, rw, rh = rect
    out: List[Dict[str, Any]] = []
    for hl in hls or []:
        if not isinstance(hl, dict):
            continue
        try:
            x = float(hl.get("x", 0.0)) * w / 100.0
            y = float(hl.get("y", 0.0)) * h / 100.0
            bw = float(hl.get("w", 0.0)) * w / 100.0
            bh = float(hl.get("h", 0.0)) * h / 100.0
        except (TypeError, ValueError):
            continue
        nx0 = max(0.0, x - rx)
        ny0 = max(0.0, y - ry)
        nx1 = min(float(rw), x + bw - rx)
        ny1 = min(float(rh), y + bh - ry)
        if nx1 - nx0 < 2 or ny1 - ny0 < 2:
            continue
        row = dict(hl)
        row.update(
            x=round(nx0 * 100.0 / rw, 2), y=round(ny0 * 100.0 / rh, 2),
            w=round((nx1 - nx0) * 100.0 / rw, 2), h=round((ny1 - ny0) * 100.0 / rh, 2),
        )
        out.append(row)
    return out


def focus_image(img: Path, focus: Dict[str, Any], out_dir: Path) -> Dict[str, Any]:
    """按 ``focus`` 处理一张证据图。返回 ``{"img": 用哪张, "aspect": 宽高比, "rect": 原图上的裁剪框或 None, "mode": …}``。"""
    size = probe_size(img)
    if size is None:
        return {"img": str(img), "aspect": None, "rect": None, "mode": "unreadable"}
    w, h = size
    try:
        aspect = float(focus.get("aspect") or 0.0)
    except (TypeError, ValueError):
        aspect = 0.0
    rect: Optional[Tuple[int, int, int, int]] = None
    mode = "as_is"
    if focus.get("crop"):
        rect = _pct_crop(focus["crop"], size)
        mode = "crop" if rect else "as_is"
    elif isinstance(focus.get("auto"), dict):
        rect = auto_crop(img, size, aspect, focus["auto"])
        mode = "auto" if rect else "as_is"
    if rect is None or rect == (0, 0, w, h):
        return {"img": str(img), "aspect": round(w / h, 4), "rect": None, "mode": "as_is", "size": [w, h]}

    out_dir.mkdir(parents=True, exist_ok=True)
    st = img.stat()
    key = hashlib.sha256(f"{img.resolve()}|{st.st_size}|{int(st.st_mtime)}|{rect}".encode("utf-8")).hexdigest()[:16]
    out = out_dir / f"{img.stem[:40]}_{key}.png"
    if not out.is_file():
        x, y, cw, ch = rect
        ffmpeg_compat.run(
            ["ffmpeg", "-v", "error", "-y", "-i", str(img), "-frames:v", "1", "-vf", f"crop={cw}:{ch}:{x}:{y}", str(out)],
            check=True,
        )
    return {"img": str(out.resolve()), "aspect": round(rect[2] / rect[3], 4), "rect": list(rect), "mode": mode, "size": [w, h]}


def apply_to_spec(spec: Dict[str, Any], out_dir: Path) -> List[Dict[str, Any]]:
    """就地处理规格里所有带 ``focus`` 的证据图，返回每张图做了什么（给出片结果里的说明用）。"""
    notes: List[Dict[str, Any]] = []
    for sc in spec.get("scenes") or []:
        if not isinstance(sc, dict) or not isinstance(sc.get("props"), dict):
            continue
        for list_k in EVENT_LISTS:
            arr = sc["props"].get(list_k)
            if not isinstance(arr, list):
                continue
            for ev in arr:
                if not isinstance(ev, dict) or not isinstance(ev.get("focus"), dict) or not ev.get("img"):
                    continue
                if ev["focus"].get("applied"):
                    continue
                src = Path(str(ev["img"])).expanduser()
                if not src.is_file():
                    continue
                try:
                    got = focus_image(src, ev["focus"], out_dir)
                except Exception as exc:
                    notes.append({"img": src.name, "mode": "error", "error": str(exc)[:200]})
                    continue
                if got.get("aspect"):
                    ev["img_aspect"] = got["aspect"]
                lost = 0
                if got.get("rect"):
                    ev["img"] = got["img"]
                    if ev.get("highlights"):
                        kept = _remap_highlights(ev["highlights"], tuple(got["rect"]), tuple(got["size"]))
                        lost = len([h for h in ev["highlights"] if isinstance(h, dict)]) - len(kept)
                        ev["highlights"] = kept
                ev["focus"] = dict(ev["focus"], applied=True)
                note = {"img": src.name, "mode": got["mode"], "rect": got.get("rect"), "scene": sc.get("id"), "cue": ev.get("cue")}
                if lost > 0:
                    # 高亮框落在裁掉的部分里：画不出来，说一声（自动取景只取最上面一屏时常见，给这张图写 crop 就好）
                    note["highlights_dropped"] = lost
                notes.append(note)
    return notes
