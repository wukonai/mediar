"""本地参考片拆解（`dissect.py`）与离线时间线基础转折词扫描（纯标准库，不含云端语料数据）。"""
from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Optional, Tuple

REHOOK_RE = re.compile(
    r"为什么|怎么|到底|真相|但是|不过|等等|别急|更离谱|关键来了|重点来了|接下来|反转|没想到|其实|第二个|第三|注意看|"
    r"不仅如此|问题来了|更重要的是|反过来|换句话说|说白了|居然|竟然"
)
MIN_START_S = 15.0
MIN_SPACING_S = 8.0
DEFAULT_INTERVAL_S = 30.0


def rehook_times(segments: Iterable[Tuple[float, str]]) -> List[float]:
    """按时间排好的 (开始秒, 文字) → 算作中段钩子的开始时刻。"""
    out: List[float] = []
    for start, text in segments:
        if start >= MIN_START_S and REHOOK_RE.search(text or ""):
            if not out or (start - out[-1]) >= MIN_SPACING_S:
                out.append(round(float(start), 2))
    return out


def target_interval_s(orientation: Optional[str] = None) -> float:
    return DEFAULT_INTERVAL_S


def offline_rehook_fallback(
    subs: List[Dict[str, Any]],
    total_s: float,
    *,
    start_s: float = 0.0,
    end_s: Optional[float] = None,
) -> List[Dict[str, Any]]:
    """开源客户端未登录态下的免费档基础空档提示（固定通用间隔，不含云端垂类语料与标杆数据）。"""
    if total_s < 60.0 or not subs:
        return []
    win_end = total_s if end_s is None else min(total_s, float(end_s))
    interval = DEFAULT_INTERVAL_S
    at = rehook_times((float(x["start_s"]), str(x.get("text") or "")) for x in subs)
    end = max(MIN_START_S, total_s - 12.0)
    pts = [MIN_START_S] + [t for t in at if t <= end] + [end]
    out: List[Dict[str, Any]] = []
    for a_s, b_s in zip(pts, pts[1:]):
        # 只看一段时：这段空档和窗口有重叠就报，建议的位置落在窗口里
        if b_s - a_s <= 1.5 * interval or not (a_s < win_end and b_s > float(start_s)):
            continue
        lo, hi = max(a_s, float(start_s)), min(b_s, win_end)
        want = min(max(a_s + interval, lo), hi)
        inside = [x for x in subs if lo <= float(x["start_s"]) <= hi] or subs
        near = min(inside, key=lambda x: abs(float(x["start_s"]) - want))
        out.append({
            "kind": "rehook",
            "at_s": round(float(near["start_s"]), 3),
            "window_s": [round(a_s, 3), round(b_s, 3)],
            "sort_s": round(a_s, 3),
            "why": f"口播 {a_s:.0f}–{b_s:.0f} 秒（{b_s - a_s:.0f} 秒）没有转折设问或新话题；长片建议定期插入转折防掉流",
            "source": "mediar-10m-playbooks「中段 Re-Hook」",
            "near": f"{near.get('id', '')}「{near.get('text', '')}」",
            "apply": None,
            "note": "要改的是口播（比如在这句前后加「问题来了」「但真相是」「更离谱的是」），mediar 不能替创作者重录：说给他听。"
                    "只想先在画面上拉一下注意力，可以在这附近加数字卡或金句条（kinds 给 number_card / quote_bar 会给具体的）",
        })
    return out
