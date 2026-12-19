"""逐词锚点：把「口播稿里第几个字」换成「第几秒」。

编导下发的规格里，跟着口播走的时间点（卡片入场、证据窗出现、镜头切点、字幕行）
可以带一个 ``anchor``：写的是口播稿里第几个字、取这个字的开头还是结尾、再偏多少秒。
本机配音或转写拿到逐字时间以后，用这里的字符时间表把锚点换回秒数，
画面跟的就是「念到这个词」，而不是把预估时间按比例拉伸。

锚点写法（都放在带时间字段的那个字典里）::

    {"t0": 6.2, "t1": 12.8,
     "anchor": {"t0": {"c": 31, "edge": "s", "dt": -0.3},
                "t1": {"c": 66, "edge": "e", "dt": 0.1},
                "min_len": 1.2, "max_len": 8.0}}

``c`` 是口播稿（场景的 ``narration``）里的字符下标，``edge`` 取 ``s``（这个字开始）
或 ``e``（这个字结束）；不跟字走的写 ``{"scene": "start" | "end", "dt": …}``。
``anchor`` 里除了 ``min_len`` / ``max_len`` / ``yield``（收场让给下一张，不按最短停留拉长）以外的键都是「要改写的时间字段名」。
"""
from __future__ import annotations

import difflib
import re
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

CharTimes = List[Tuple[float, float]]

SENT_END_CHARS = "。！？!?；;\n"
CLAUSE_END_CHARS = "，、：,:"
_PUNCT_CHARS = SENT_END_CHARS + CLAUSE_END_CHARS + "“”‘’\"'（）()《》〈〉【】[]—–-…·~～"
_LATIN_RE = re.compile(r"[A-Za-z][A-Za-z0-9'\-\.]*")
_ANCHOR_META_KEYS = ("min_len", "max_len", "yield")


def is_punct(ch: str) -> bool:
    return ch in _PUNCT_CHARS


def char_weights(text: str) -> List[float]:
    """每个字符大约占多少「念的时间」：汉字 1，句末停顿大，逗号停顿小，英文词按长度折算。"""
    n = len(text)
    w = [0.0] * n
    i = 0
    while i < n:
        ch = text[i]
        if ch.isspace():
            i += 1
            continue
        m = _LATIN_RE.match(text, i)
        if m:
            tok = m.group(0)
            tw = max(1.1, min(3.2, len(tok) * 0.45))
            for k in range(len(tok)):
                w[i + k] = tw / len(tok)
            i += len(tok)
            continue
        if ch in SENT_END_CHARS:
            w[i] = 1.8
        elif ch in CLAUSE_END_CHARS:
            w[i] = 0.9
        elif is_punct(ch):
            w[i] = 0.0
        elif ch.isdigit():
            w[i] = 0.8
        else:
            w[i] = 1.0
        i += 1
    return w


def _spread(weights: Sequence[float], t0: float, t1: float) -> CharTimes:
    total = float(sum(weights))
    span = max(0.0, float(t1) - float(t0))
    out: CharTimes = []
    acc = 0.0
    for wv in weights:
        if total <= 0.0:
            out.append((float(t0), float(t0)))
            continue
        s = float(t0) + span * acc / total
        acc += wv
        e = float(t0) + span * acc / total
        out.append((s, e))
    return out


def estimate_char_table(text: str, t0: float, t1: float) -> CharTimes:
    """没有逐字时间时，把一段文字按字符权重摊到 [t0, t1] 上。"""
    return _spread(char_weights(text), t0, t1)


def _word_fields(w: Dict[str, Any]) -> Optional[Tuple[str, float, float]]:
    txt = w.get("text")
    if txt is None:
        txt = w.get("word")
    if txt is None or str(txt) == "":
        return None
    s = w.get("start", w.get("t0"))
    e = w.get("end", w.get("t1"))
    try:
        s_f = float(s)
        e_f = float(e if e is not None else s)
    except (TypeError, ValueError):
        return None
    if e_f < s_f:
        e_f = s_f
    return str(txt), s_f, e_f


def flatten_words(words: Iterable[Dict[str, Any]]) -> Tuple[str, CharTimes]:
    """逐词（或逐字）时间摊成逐字符：一个词里的字符平分这个词的时间。"""
    chars: List[str] = []
    times: CharTimes = []
    for w in words or []:
        if not isinstance(w, dict):
            continue
        got = _word_fields(w)
        if got is None:
            continue
        txt, s, e = got
        txt = txt.strip()
        if not txt:
            continue
        n = len(txt)
        step = (e - s) / n
        for k, ch in enumerate(txt):
            chars.append(ch)
            times.append((s + step * k, s + step * (k + 1)))
    return "".join(chars), times


def align_to_words(text: str, words: Iterable[Dict[str, Any]], *, min_coverage: float = 0.6) -> Optional[Dict[str, Any]]:
    """把口播稿对到逐词时间上。对不上的字（标点、转写把「五百」写成 500 之类）在前后对上的字之间插值。

    对上的正文字符不到 ``min_coverage`` 时返回 None：这份逐词时间不是这段稿子的。
    """
    w_text, w_times = flatten_words(words)
    if not text or not w_text:
        return None
    a = text.lower()
    b = w_text.lower()
    sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
    times: List[Optional[Tuple[float, float]]] = [None] * len(text)
    matched = 0
    for blk in sm.get_matching_blocks():
        for k in range(blk.size):
            times[blk.a + k] = w_times[blk.b + k]
            if not text[blk.a + k].isspace() and not is_punct(text[blk.a + k]):
                matched += 1
    content = sum(1 for ch in text if not ch.isspace() and not is_punct(ch))
    coverage = (matched / content) if content else 0.0
    if coverage < min_coverage:
        return None

    weights = char_weights(text)
    n = len(text)
    i = 0
    prev_end: Optional[float] = None
    while i < n:
        if times[i] is not None:
            prev_end = times[i][1]  # type: ignore[index]
            i += 1
            continue
        j = i
        while j < n and times[j] is None:
            j += 1
        run_w = weights[i:j]
        run_len = float(sum(run_w)) / 5.0
        nxt_start = times[j][0] if j < n else None  # type: ignore[index]
        if prev_end is None and nxt_start is None:
            lo, hi = 0.0, run_len
        elif prev_end is None:
            hi = float(nxt_start)  # type: ignore[arg-type]
            lo = max(0.0, hi - run_len)
        elif nxt_start is None:
            lo = float(prev_end)
            hi = lo + run_len
        else:
            lo = float(prev_end)
            hi = max(lo, float(nxt_start))
        for k, pair in enumerate(_spread(run_w, lo, hi)):
            times[i + k] = pair
        prev_end = hi
        i = j

    final: CharTimes = [(float(p[0]), float(p[1])) for p in times]  # type: ignore[index]
    last_content = 0.0
    for idx in range(n - 1, -1, -1):
        if not text[idx].isspace() and not is_punct(text[idx]):
            last_content = final[idx][1]
            break
    if last_content <= 0.0:
        for idx in range(n - 1, -1, -1):
            if not text[idx].isspace():
                last_content = final[idx][1]
                break
    return {"times": final, "coverage": round(coverage, 4), "speech_end_s": last_content}


def build_char_table(
    text: str,
    *,
    words: Optional[Iterable[Dict[str, Any]]] = None,
    spans: Optional[Sequence[Tuple[int, int, float, float]]] = None,
    t0: float = 0.0,
    t1: Optional[float] = None,
) -> Dict[str, Any]:
    """口播稿的逐字符时间表。

    来源按可靠程度依次是：逐词时间（``words``）→ 分段时间（``spans``：字符区间 + 起止秒）→
    整段按字符权重估（``t0``–``t1``；不给 ``t1`` 就按每秒约 5 个字估总长）。
    返回 ``{"times": [(开始, 结束), …], "source": "words" | "segments" | "estimated",
    "speech_end_s": 最后一个字念完的时间}``。
    """
    if words:
        got = align_to_words(text, words)
        if got is not None:
            got["source"] = "words"
            return got
    if spans:
        weights = char_weights(text)
        times: CharTimes = [(0.0, 0.0)] * len(text)
        cursor_t = float(t0)
        last_c = 0
        ordered = sorted(spans, key=lambda s: s[0])
        for c0, c1, s0, s1 in ordered:
            c0 = max(0, min(len(text), int(c0)))
            c1 = max(c0, min(len(text), int(c1)))
            for k in range(last_c, c0):
                times[k] = (cursor_t, cursor_t)
            for k, pair in enumerate(_spread(weights[c0:c1], float(s0), float(s1))):
                times[c0 + k] = pair
            cursor_t = float(s1)
            last_c = c1
        for k in range(last_c, len(text)):
            times[k] = (cursor_t, cursor_t)
        return {"times": times, "source": "segments", "coverage": 1.0, "speech_end_s": cursor_t}
    weights = char_weights(text)
    end = float(t1) if t1 is not None else float(t0) + float(sum(weights)) / 5.0
    return {
        "times": _spread(weights, float(t0), end),
        "source": "estimated",
        "coverage": 0.0,
        "speech_end_s": end,
    }


def anchor_time(anchor: Dict[str, Any], times: CharTimes, *, duration_s: float) -> Optional[float]:
    """一个锚点落在第几秒；锚点写得不对时返回 None（保留原来的时间）。"""
    if not isinstance(anchor, dict):
        return None
    try:
        dt = float(anchor.get("dt") or 0.0)
    except (TypeError, ValueError):
        dt = 0.0
    if "scene" in anchor:
        base = 0.0 if str(anchor.get("scene")) == "start" else float(duration_s)
    elif "c" in anchor and times:
        try:
            c = int(anchor["c"])
        except (TypeError, ValueError):
            return None
        c = max(0, min(len(times) - 1, c))
        base = times[c][1] if str(anchor.get("edge") or "s") == "e" else times[c][0]
    else:
        return None
    return round(max(0.0, min(float(duration_s), base + dt)), 3)


def resolve_anchors(node: Any, times: CharTimes, *, duration_s: float) -> int:
    """把规格里所有带 ``anchor`` 的时间字段按字符时间表改写，返回改了多少个字段。"""
    changed = 0
    if isinstance(node, list):
        for item in node:
            changed += resolve_anchors(item, times, duration_s=duration_s)
        return changed
    if not isinstance(node, dict):
        return 0
    anc = node.get("anchor")
    if isinstance(anc, dict):
        for field, spec in anc.items():
            if field in _ANCHOR_META_KEYS:
                continue
            val = anchor_time(spec, times, duration_s=duration_s)
            if val is not None:
                node[field] = val
                changed += 1
        if "t0" in node and "t1" in node:
            try:
                a0, a1 = float(node["t0"]), float(node["t1"])
                lo = float(anc["min_len"]) if anc.get("min_len") is not None else None
                hi = float(anc["max_len"]) if anc.get("max_len") is not None else None
                if anc.get("yield"):
                    lo = None    # 收场是让给下一张的那一刻：不按最短停留往后拉
                if lo is not None and hi is not None and hi < lo:
                    hi = lo
                if lo is not None and a1 - a0 < lo:
                    a1 = min(float(duration_s), a0 + lo)
                    a0 = max(0.0, min(a0, a1 - lo))
                if hi is not None and a1 - a0 > hi:
                    a1 = min(float(duration_s), a0 + hi)
                node["t0"], node["t1"] = round(a0, 3), round(max(a0, a1), 3)
            except (TypeError, ValueError):
                pass
    for key, val in node.items():
        if key == "anchor":
            continue
        if isinstance(val, (dict, list)):
            changed += resolve_anchors(val, times, duration_s=duration_s)
    return changed


def has_anchors(node: Any) -> bool:
    if isinstance(node, list):
        return any(has_anchors(x) for x in node)
    if isinstance(node, dict):
        if isinstance(node.get("anchor"), dict):
            return True
        return any(has_anchors(v) for k, v in node.items() if k != "anchor")
    return False
