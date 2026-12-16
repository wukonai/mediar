"""engine_a_subtitles.py — Pure-stdlib speech alignment, protected whole-word subtitles & PCM audio for Engine A v6.16."""
from __future__ import annotations

import array
import copy
import json
import math
import os
import re
import shutil
import subprocess
import wave
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from studio import ffmpeg_compat

FPS, SR = 30, 48000
SPF = SR // FPS
PUNCT = set("，。！？；：、…—“”\"'‘’「」『』（）()《》〈〉【】[]·,.!?;: \n\r\t")
CLAUSE_END = set("，。！？；：、,.!?;:")
PUNCT_STRIP_RE = re.compile(r"(?:[，。！？、：；!?;:「」『』“”\"'（）()【】\[\]—…·]|(?<!\d)[.,]|[.,](?!\d))+")

CJK_PROTECTED_COMPOUNDS = (
    "收藏转发|深度学习|人工智能|工业视觉|数据中心|资本开支|字节跳动|商业模式|平行宇宙|财务自由|财富自由"
    "|英伟达|黄仁勋|台积电|孙正义|梁文锋|张忠谋|苏姿丰|奥特曼|马斯克|亚马逊|特斯拉|华尔街|光刻机|半导体"
    "|大模型|毛利率|市盈率|现金流|护城河|定价权|服务器|评论区|创业者|开发者|里程碑|生死劫|印钞机|水电煤"
    "|后量子|密码学|量子计算|公钥加密|零日漏洞|靶场实测|联合声明|安全边界"
    "|微软|谷歌|苹果|腾讯|阿里|华为|世嘉|算力|芯片|显卡|生态|创业|破产|研发|垄断|颠覆|复利|流片|架构|集群"
)

_CN_D = "零〇一二两三四五六七八九"
_CN_LEAD = rf"(?:[{_CN_D}]|十(?=[{_CN_D}百千万亿点]|$))"
_CN_TAIL = rf"(?:[{_CN_D}十百万亿点]|千(?![瓦]))+"
_CN_RUN = rf"{_CN_LEAD}{_CN_TAIL}"
_UNIT_SUFFIX = r"(?:千瓦时|千瓦|太瓦时|瓦时|万千瓦|美元|美金|人民币|亿元|万元|块钱|元|个|年|倍|次|颗|张|台|座|度|小时|分钟|秒|家|天)"
CN_NUM_UNIT = rf"百分之(?:[{_CN_D}十百点])+|{_CN_RUN}{_UNIT_SUFFIX}?|十{_UNIT_SUFFIX}"
CN_NUM_RE = re.compile(rf"^(?:{CN_NUM_UNIT})$")
MIXED_NUM_UNIT = rf"[$¥€£+\-]?\d+(?:,\d{{3}})*(?:\.\d+)?%?(?:万亿|亿|万)?{_UNIT_SUFFIX}?"
DISPLAY_KEEP = ("七十二变", "一五一十", "三三两两", "四面八方", "十万八千里", "一一", "第一性原理")
_DIG = {c: i for i, c in enumerate("零一二三四五六七八九")}
_DIG.update({"〇": 0, "两": 2})

_SUB_LIST_KEYS = ("items", "rows", "blocks", "cards", "clippings", "series", "nodes", "laws", "milestones")
BREAK_AFTER = set("的了着过地得里中和与及或而但并就都也还又再更将把被让给对从向在到为是有这那么呢吗吧啊上")
BREAK_BEFORE = set("和与及或而但并就都也还又再更将把被让给对从向在到为是这那同按面差跨比")

_NL_SWIFT = r"""
import Foundation
import NaturalLanguage
let data = FileHandle.standardInput.readDataToEndOfFile()
let text = String(data: data, encoding: .utf8) ?? ""
let tok = NLTokenizer(unit: .word)
tok.string = text
tok.setLanguage(.simplifiedChinese)
var out: [String] = []
tok.enumerateTokens(in: text.startIndex..<text.endIndex) { r, _ in
  let a = text.utf16.distance(from: text.utf16.startIndex, to: r.lowerBound.samePosition(in: text.utf16)!)
  let b = text.utf16.distance(from: text.utf16.startIndex, to: r.upperBound.samePosition(in: text.utf16)!)
  out.append("\(a),\(b)")
  return true
}
print(out.joined(separator: " "))
"""
_WORD_INTERNAL: Dict[str, Optional[set]] = {}


def clean_display_cue_text(raw: str) -> str:
    txt = PUNCT_STRIP_RE.sub(" ", str(raw or ""))
    return re.sub(r"\s+", " ", txt).strip()


def _cn_int(sx: str) -> Optional[int]:
    if not sx:
        return None
    if all(ch in _DIG for ch in sx) and len(sx) > 1:
        return int("".join(str(_DIG[ch]) for ch in sx))
    total, sect, num = 0, 0, 0
    has_value = False
    for ch in sx:
        if ch in _DIG:
            num = _DIG[ch]
            has_value = True
        elif ch in "十百千":
            mul = {"十": 10, "百": 100, "千": 1000}[ch]
            if ch == "十" and num == 0 and sect == 0:
                sect += 10
                has_value = True
            elif not has_value and num == 0:
                return None
            else:
                sect += (num or 1) * mul
            num = 0
        elif ch in "万亿":
            if not has_value and sect == 0 and num == 0:
                return None
            mul = 10000 if ch == "万" else 100000000
            total += (sect + num) * mul
            sect, num = 0, 0
        else:
            return None
    return (total + sect + num) if has_value else None


def cn_numeral_display(tok: str) -> str:
    if not CN_NUM_RE.match(tok) or tok in DISPLAY_KEEP:
        return tok
    if tok.startswith("百分之"):
        v = cn_numeral_display(tok[3:])
        return (v + "%") if v != tok[3:] or re.fullmatch(r"[\d.]+", v) else tok
    m = re.match(rf"^((?:[{_CN_D}十百万亿点]|千(?!瓦))+)(.*)$", tok)
    if not m:
        return tok
    num, unit = m.group(1), m.group(2)
    if all(ch in _DIG for ch in num) and len(num) < 3 and unit != "年":
        return tok
    suffix = ""
    mm = re.match(r"^(.*?)(万亿|亿|万)$", num)
    if mm and mm.group(1) and "万" not in mm.group(1) and "亿" not in mm.group(1):
        num, suffix = mm.group(1), mm.group(2)
    if "点" in num:
        ip, dp = num.split("点", 1)
        iv = _cn_int(ip) if ip else 0
        if iv is None or not dp or any(ch not in _DIG for ch in dp):
            return tok
        out = f"{iv}." + "".join(str(_DIG[ch]) for ch in dp)
    else:
        iv = _cn_int(num)
        if iv is None:
            return tok
        if not suffix and iv >= 100_000_000 and iv % 1_000_000 == 0:
            yi = iv / 100_000_000
            out = (f"{int(yi)}亿" if yi == int(yi) else f"{yi:g}亿")
        elif not suffix and iv >= 100_000 and iv % 10_000 == 0:
            out = f"{iv // 10_000}万"
        else:
            out = str(iv)
    return out + suffix + unit


def build_unit_regex(extra_terms: List[str], display_keys: set) -> re.Pattern:
    terms = sorted({t for t in extra_terms if t and len(t) >= 2}, key=len, reverse=True)
    num_re = re.compile(r"[零〇一二两三四五六七八九十百千万亿]{2,}")
    terms = [t for t in terms if not num_re.search(t)] + [
        t for t in terms if num_re.search(t) and (t in display_keys or t in DISPLAY_KEEP)
    ]
    extra = "|".join(re.escape(t) for t in terms)
    alt = f"(?:{extra})|" if extra else ""
    return re.compile(
        rf"(?:{MIXED_NUM_UNIT})|[$¥€£+\-]?[A-Za-z0-9]+(?:[.,/:\-][A-Za-z0-9]+)*%?|{alt}(?:{CJK_PROTECTED_COMPOUNDS})|(?:{CN_NUM_UNIT})|.",
        re.DOTALL,
    )


def _measure_units(us: List[Dict]) -> float:
    return sum((0.55 if ord(ch) < 128 else 1.0) for u in us for ch in clean_display_cue_text(str(u["display"])))


def split_cue_units_to_single_line(units: List[Dict], max_display_units: float = 11.5) -> List[List[Dict]]:
    filtered = [u for u in units if clean_display_cue_text(str(u["display"]))]
    if not filtered:
        return []
    total_u = _measure_units(filtered)
    if total_u <= max_display_units:
        return [filtered]
    n_parts = max(2, int((total_u + max_display_units - 0.01) // max_display_units))
    target_per_part = total_u / float(n_parts)
    chunks: List[List[Dict]] = []
    cur: List[Dict] = []
    parts_left = n_parts
    for idx_u, u in enumerate(filtered):
        cand = cur + [u]
        rem_units = _measure_units(filtered[idx_u + 1 :])
        if cur and parts_left > 1 and (
            _measure_units(cand) > max_display_units
            or (_measure_units(cur) >= target_per_part - 0.45 and rem_units >= 3.5)
        ):
            chunks.append(cur)
            cur = [u]
            parts_left -= 1
        else:
            cur = cand
    if cur:
        if chunks and _measure_units(cur) < 3.0 and _measure_units(chunks[-1] + cur) <= max_display_units + 1.2:
            chunks[-1].extend(cur)
        else:
            chunks.append(cur)
    return chunks


def _strict_split(chunk: List[Dict], max_units: float) -> List[List[Dict]]:
    if _measure_units(chunk) <= max_units:
        return [chunk]
    out, cur = [], []
    for u in chunk:
        if cur and _measure_units(cur + [u]) > max_units:
            out.append(cur)
            cur = [u]
        else:
            cur.append(u)
    if cur:
        out.append(cur)
    return out


def word_internal_boundaries(text: str) -> Optional[set]:
    if text in _WORD_INTERNAL:
        return _WORD_INTERNAL[text]
    spans: List[Tuple[int, int]] = []
    if shutil.which("swift") and all(ord(ch) < 0x10000 for ch in text):
        try:
            sw = Path(os.environ.get("TMPDIR", "/tmp")) / "mediar_nl_seg_a.swift"
            if not sw.exists():
                sw.write_text(_NL_SWIFT, encoding="utf-8")
            r = subprocess.run(["swift", str(sw)], input=text, capture_output=True, text=True, timeout=30)
            for tok in r.stdout.split():
                a, b = tok.split(",")
                spans.append((int(a), int(b)))
        except Exception:
            spans = []
    res = {i for a, b in spans if b - a > 1 for i in range(a + 1, b)} if spans else None
    _WORD_INTERNAL[text] = res
    return res


def _boundary_penalty(a: Dict, b: Dict, internal: Optional[set]) -> float:
    da, db = clean_display_cue_text(str(a["display"])), clean_display_cue_text(str(b["display"]))
    if not da or not db:
        return 0.0
    if db[0] in "的了着过地得":
        return 28.0
    if internal is not None and "a" in b:
        if int(b["a"]) in internal:
            return 40.0
        return 0.0 if (da[-1] in BREAK_AFTER or db[0] in BREAK_BEFORE) else 1.5
    if da[-1] in BREAK_AFTER or db[0] in BREAK_BEFORE:
        return 0.0
    if ord(da[-1]) < 128 or ord(db[0]) < 128:
        return 2.0
    if len(da) > 1 or len(db) > 1:
        return 6.0
    return 30.0


def _split_cost(chunks: List[List[Dict]], max_units: float, target: float, internal: Optional[set]) -> float:
    cost = 0.0
    for k, c in enumerate(chunks):
        L = _measure_units(c)
        cost += (L - target) ** 2 * 0.5 + (60.0 if L < 3.0 else 0.0) + (400.0 if L > max_units else 0.0)
        if k:
            cost += _boundary_penalty(chunks[k - 1][-1], c[0], internal)
    return cost


def _balanced_split(units: List[Dict], max_units: float, internal: Optional[set]) -> List[List[Dict]]:
    n = len(units)
    pre = [0.0]
    for u in units:
        pre.append(pre[-1] + _measure_units([u]))
    total = pre[-1]
    if total <= max_units:
        return [units]
    target = total / max(2, math.ceil(total / max_units))
    INF = float("inf")
    best = [INF] * (n + 1)
    back = [-1] * (n + 1)
    best[0] = 0.0
    for j in range(1, n + 1):
        for i in range(j - 1, -1, -1):
            L = pre[j] - pre[i]
            if L > max_units and j - i > 1:
                break
            cost = (L - target) ** 2 * 0.5 + (60.0 if L < 3.0 else 0.0) + (400.0 if L > max_units else 0.0)
            if i > 0:
                cost += _boundary_penalty(units[i - 1], units[i], internal)
            if best[i] + cost < best[j]:
                best[j] = best[i] + cost
                back[j] = i
    out: List[List[Dict]] = []
    j = n
    while j > 0:
        i = back[j]
        out.append(units[i:j])
        j = i
    return out[::-1]


def build_caption_cues(
    aln: Dict,
    seg_dur: float,
    unit_re: re.Pattern,
    max_units: float,
    highlight_terms: List[str],
    display_map: Optional[Dict[str, str]] = None,
) -> List[Dict]:
    chars, starts, ends = aln["chars"], aln["starts"], aln["ends"]
    text = "".join(chars)
    internal = word_internal_boundaries(text)
    clauses: List[List[Dict]] = []
    cur: List[Dict] = []
    for m in unit_re.finditer(text):
        tok = m.group(0)
        a, b = m.start(), m.end()
        if tok.isspace():
            continue
        if len(tok) == 1 and tok in PUNCT:
            if tok in CLAUSE_END and cur:
                clauses.append(cur)
                cur = []
            continue
        disp = (display_map or {}).get(tok) or cn_numeral_display(tok)
        cur.append({"display": disp, "spoken": tok, "t0": starts[a], "t1": ends[min(b, len(ends)) - 1], "a": a})
    if cur:
        clauses.append(cur)

    cues: List[Dict] = []
    for cl in clauses:
        total_u = _measure_units(cl)
        target = total_u / max(1, math.ceil(total_u / max_units))
        cand_a = split_cue_units_to_single_line(cl, max_display_units=max_units)
        cand_b = _balanced_split(cl, max_units, internal)
        chunks = cand_a if _split_cost(cand_a, max_units, target, internal) <= _split_cost(cand_b, max_units, target, internal) else cand_b
        for chunk in chunks:
            for sub in _strict_split(chunk, max_units):
                parts: List[str] = []
                for u in sub:
                    d = clean_display_cue_text(str(u["display"]))
                    if not d:
                        continue
                    # 英文词之间要空格；数字和数字之间不要（「75%」去掉不念的 % 以后是 7、5 两个字，不能显示成「7 5」）
                    if parts and ord(parts[-1][-1]) < 128 and ord(d[0]) < 128 and not (parts[-1][-1].isdigit() and d[0].isdigit()):
                        parts.append(" ")
                    parts.append(d)
                txt = "".join(parts).strip()
                txt = re.sub(r"([一二两三四五六七八九])(?=(?:到|至|~)\d)", lambda mm: str(_DIG[mm.group(1)]), txt)
                if not txt:
                    continue
                hi = ""
                for term in highlight_terms:
                    if term and term in txt:
                        hi = term
                        break
                cues.append({
                    "t0": round(max(0.0, float(sub[0]["t0"]) - 0.03), 3),
                    "t1": round(min(seg_dur, float(sub[-1]["t1"]) + 0.10), 3),
                    "text": txt,
                    "highlight": hi,
                    "units": [clean_display_cue_text(str(u["display"])) for u in sub],
                })
    for i in range(len(cues) - 1):
        if cues[i + 1]["t0"] - cues[i]["t1"] < 0.25:
            cues[i]["t1"] = round(max(cues[i]["t0"] + 0.2, cues[i + 1]["t0"] - 0.01), 3)
    if cues:
        cues[-1]["t1"] = round(min(seg_dur, cues[-1]["t1"] + 0.4), 3)
    return cues


def fmt_ass_ts(t: float) -> str:
    cs = int(round(max(0.0, t) * 100))
    return f"{cs // 360000}:{(cs % 360000) // 6000:02d}:{(cs % 6000) // 100:02d}.{cs % 100:02d}"


def write_ass(cues: List[Dict], ratio: str, cfg: Dict, out_ass: Path, width: int, height: int) -> None:
    margin_v = height - int(cfg["y_center"]) - int(cfg["px"] * 0.5)
    lines = [
        "[Script Info]",
        "ScriptType: v4.00+",
        f"PlayResX: {width}",
        f"PlayResY: {height}",
        "WrapStyle: 2",
        "ScaledBorderAndShadow: yes",
        f"; mediar engine A v6.16 {ratio} — single-line whole-word cues",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: Default,PingFang SC,{cfg['px']},&H00FFFFFF,&H0000E6FF,&H00140C08,&H96000000,-1,0,0,0,100,100,0,0,1,{cfg['stroke']},2,2,60,60,{margin_v},1",
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    for c in cues:
        txt = c["text"]
        if cfg["highlight"] and c.get("highlight") and c["highlight"] in txt:
            txt = txt.replace(c["highlight"], "{\\c&H00E6FF&}" + c["highlight"] + "{\\c&HFFFFFF&}", 1)
        lines.append(f"Dialogue: 0,{fmt_ass_ts(c['t0'])},{fmt_ass_ts(c['t1'])},Default,,0,0,0,,{{\\blur0.6}}{txt}")
    out_ass.write_text("\n".join(lines) + "\n", encoding="utf-8")


def resolve_sub_cues_in_props(props: Dict, aln: Dict, win_t0: float, win_t1: float) -> Tuple[Dict, List[float]]:
    """Compile `<prefix>_cue` and list-item `cue` into relative `<prefix>_at_s` / `at_s` within `[win_t0, win_t1]`."""
    out = copy.deepcopy(props)
    chars = aln.get("chars") or []
    starts = aln.get("starts") or []
    if not chars or not starts:
        return out, [round(win_t0, 3)]

    lo_t = max(0.0, win_t0 - 0.28)
    hi_t = win_t1 + 0.36
    idxs = [i for i, st in enumerate(starts) if lo_t <= st <= hi_t]
    if not idxs:
        return out, [round(win_t0, 3)]
    i0, i1 = idxs[0], idxs[-1] + 1
    win_text = "".join(chars[i0:i1])
    raw_beats: List[float] = [float(win_t0)]

    def _find_ts(q: str, cur_off: int = 0) -> Tuple[Optional[float], int]:
        qs = str(q or "").strip()
        if not qs:
            return None, cur_off
        p = win_text.find(qs, cur_off)
        if p < 0 and cur_off > 0:
            p = win_text.find(qs)
        if p < 0:
            return None, cur_off
        return float(starts[i0 + p]), p + max(1, len(qs))

    for k in list(out.keys()):
        if k.endswith("_cue") and len(k) > 4:
            prefix = k[:-4]
            ts, _ = _find_ts(str(out.pop(k) or ""), 0)
            if ts is not None:
                out[f"{prefix}_at_s"] = round(max(0.0, ts - win_t0), 3)
                raw_beats.append(ts)

    for lk in _SUB_LIST_KEYS:
        arr = out.get(lk)
        if not isinstance(arr, list) or not arr:
            continue
        cur_off = 0
        for el in arr:
            if not isinstance(el, dict):
                continue
            explicit_cue = str(el.pop("cue", "") or "").strip()
            ts: Optional[float] = None
            if explicit_cue:
                ts, cur_off = _find_ts(explicit_cue, cur_off)
            elif "at_s" not in el:
                for fk in ("label", "title", "name", "tag", "head"):
                    cand = str(el.get(fk) or "").strip()
                    if 1 <= len(cand) <= 8:
                        ts, cur_off = _find_ts(cand, cur_off)
                        if ts is not None:
                            break
            if ts is not None:
                el["at_s"] = round(max(0.0, ts - win_t0), 3)
                raw_beats.append(ts)

    raw_beats.sort()
    distinct: List[float] = []
    for bt in raw_beats:
        if not distinct or bt - distinct[-1] >= 0.22:
            distinct.append(round(bt, 3))
    return out, distinct or [round(win_t0, 3)]


# ---------------------------------------------------------------------------
# Pure-stdlib 48kHz mono s16le PCM audio & alignment loader (zero numpy)
# ---------------------------------------------------------------------------

def ensure_pcm48k_mono(src: Path, work: Path, tag: str) -> Path:
    if src.suffix.lower() == ".wav":
        try:
            with wave.open(str(src), "rb") as wf:
                if wf.getnchannels() == 1 and wf.getsampwidth() == 2 and wf.getframerate() == SR:
                    return src
        except Exception:
            pass
    dst = work / f"_pcm48k_{tag}.wav"
    r = ffmpeg_compat.run(
        ["ffmpeg", "-y", "-nostdin", "-v", "error", "-i", str(src), "-vn", "-ac", "1", "-ar", str(SR), "-sample_fmt", "s16", str(dst)],
        capture_output=True,
        text=True,
    )
    if r.returncode != 0:
        raise RuntimeError(f"audio conversion failed ({src}): {r.stderr}")
    return dst


def read_wav_s16(path: Path) -> array.array:
    with wave.open(str(path), "rb") as wf:
        raw = wf.readframes(wf.getnframes())
    arr = array.array("h")
    arr.frombytes(raw)
    if os.sys.byteorder != "little":
        arr.byteswap()
    return arr


def write_wav_s16(path: Path, samples: array.array) -> None:
    out = array.array("h", samples)
    if os.sys.byteorder != "little":
        out.byteswap()
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SR)
        wf.writeframes(out.tobytes())


def pcm_rms(samples: array.array) -> float:
    n = len(samples)
    if n == 0:
        return 1e-6
    step = max(1, n // 24000)
    acc = 0.0
    cnt = 0
    for i in range(0, n, step):
        v = float(samples[i])
        acc += v * v
        cnt += 1
    return math.sqrt(acc / max(1, cnt)) + 1e-6


def snap_to_frame(samples: array.array) -> Tuple[array.array, int]:
    n_frames = max(1, int(round(len(samples) / SPF)))
    target = n_frames * SPF
    if len(samples) < target:
        out = array.array("h", samples)
        out.extend([0] * (target - len(samples)))
        return out, n_frames
    return array.array("h", samples[:target]), n_frames


def add_soft_accent_s16(samples: array.array, t_sec: float, gain: float = 0.22) -> None:
    n_total = len(samples)
    s0 = int(round(t_sec * SR))
    if not (0 <= s0 < n_total - 400):
        return
    n = min(int(0.22 * SR), n_total - s0)
    two_pi = 2.0 * math.pi
    scale = 1500.0 * gain
    for i in range(n):
        tt = i / SR
        env = (1.0 - math.exp(-tt * 900.0)) * math.exp(-tt * 16.0)
        tone = math.sin(two_pi * 660.0 * tt) * 0.60 + math.sin(two_pi * 990.0 * tt) * 0.25 + math.sin(two_pi * 1320.0 * tt) * 0.08
        v = int(samples[s0 + i] + round(tone * env * scale))
        samples[s0 + i] = -32768 if v < -32768 else (32767 if v > 32767 else v)


def load_alignment_dict(jpath: Path, raw_text_hint: str = "") -> Dict[str, List]:
    doc = json.loads(jpath.read_text(encoding="utf-8"))
    if isinstance(doc, dict) and isinstance(doc.get("alignment"), dict):
        al = doc["alignment"]
        return {
            "chars": [str(x) for x in al["characters"]],
            "starts": [float(x) for x in al["character_start_times_seconds"]],
            "ends": [float(x) for x in al["character_end_times_seconds"]],
        }
    words = doc.get("words") if isinstance(doc, dict) else doc
    if not isinstance(words, list) or not words:
        raise ValueError(f"empty alignment in {jpath}")
    chars: List[str] = []
    starts: List[float] = []
    ends: List[float] = []
    hint = str(raw_text_hint or (doc.get("text") if isinstance(doc, dict) else "") or "")
    h_idx = 0
    for w in words:
        tok = str(w.get("word") or w.get("text") or "")
        if not tok:
            continue
        w0 = float(w.get("start", w.get("start_s", 0.0)))
        w1 = float(w.get("end", w.get("end_s", w0 + 0.06)))
        if hint and h_idx < len(hint):
            while h_idx < len(hint) and hint[h_idx] in PUNCT and hint[h_idx] != tok[0]:
                t_p = ends[-1] if ends else w0
                chars.append(hint[h_idx])
                starts.append(t_p)
                ends.append(t_p)
                h_idx += 1
        m = max(1, len(tok))
        dt = max(0.01, w1 - w0) / m
        for k, ch in enumerate(tok):
            chars.append(ch)
            starts.append(round(w0 + k * dt, 4))
            ends.append(round(w0 + (k + 1) * dt, 4))
            if hint and h_idx < len(hint) and hint[h_idx] == ch:
                h_idx += 1
    while hint and h_idx < len(hint) and hint[h_idx] in PUNCT:
        t_p = ends[-1] if ends else 0.0
        chars.append(hint[h_idx])
        starts.append(t_p)
        ends.append(t_p)
        h_idx += 1
    return {"chars": chars, "starts": starts, "ends": ends}


def build_segment_audio(
    seg_id: str,
    aln: Dict[str, List],
    seg_wav: Path,
    av_job: Optional[Dict],
    work: Path,
    max_seconds: float = 0.0,
) -> Dict[str, Any]:
    wav_48k = ensure_pcm48k_mono(seg_wav, work, seg_id)
    clean = read_wav_s16(wav_48k)
    chars = list(aln["chars"])
    starts = [float(x) for x in aln["starts"]]
    ends = [float(x) for x in aln["ends"]]
    clean_dur = len(clean) / SR

    if not av_job:
        arr, nf = snap_to_frame(clean)
        sa = {"narr": arr, "frames": nf, "aln": {"chars": chars, "starts": starts, "ends": ends}, "av_span": None}
    else:
        av_mp4 = Path(av_job["_resolved_path"])
        c0, c1 = int(av_job["start_char_idx"]), int(av_job["end_char_idx"])
        t0, t1 = float(av_job["split_t0"]), float(av_job["split_t1"])
        av_wav = ensure_pcm48k_mono(av_mp4, work, f"{seg_id}_av")
        av_raw = read_wav_s16(av_wav)
        gain = min(2.2, max(0.5, pcm_rms(clean) / pcm_rms(av_raw)))
        av = array.array("h", (max(-32767, min(32767, int(round(s * gain)))) for s in av_raw))
        fade = int(0.010 * SR)
        if len(av) > fade * 2:
            for i in range(fade):
                av[i] = int(round(av[i] * (i / fade)))
                av[-fade + i] = int(round(av[-fade + i] * (1.0 - i / fade)))
        av, av_frames = snap_to_frame(av)
        av_dur = av_frames / FPS
        ns, ne = list(starts), list(ends)
        if t0 <= 0.05:
            cut = max(0, min(len(clean), int(round(t1 * SR))))
            tail = array.array("h", clean[cut:])
            if len(tail) > fade:
                for i in range(fade):
                    tail[i] = int(round(tail[i] * (i / fade)))
            tail, tf = snap_to_frame(tail) if len(tail) > 200 else (array.array("h"), 0)
            merged = array.array("h", av)
            merged.extend(tail)
            total = av_frames + tf
            scale, shift = av_dur / max(0.05, t1), av_dur - t1
            for i in range(len(chars)):
                if i < c1:
                    ns[i], ne[i] = min(av_dur, starts[i] * scale), min(av_dur, ends[i] * scale)
                else:
                    ns[i], ne[i] = max(av_dur, starts[i] + shift), max(av_dur, ends[i] + shift)
            span = (0.0, av_dur)
        else:
            cut = max(0, min(len(clean), int(round(t0 * SR))))
            head = array.array("h", clean[:cut])
            if len(head) > fade:
                for i in range(fade):
                    head[-fade + i] = int(round(head[-fade + i] * (1.0 - i / fade)))
            head, hf = snap_to_frame(head) if len(head) > 200 else (array.array("h"), 0)
            merged = array.array("h", head)
            merged.extend(av)
            total = hf + av_frames
            hd = hf / FPS
            scale = av_dur / max(0.05, clean_dur - t0)
            for i in range(c0, len(chars)):
                ns[i] = hd + max(0.0, (starts[i] - t0) * scale)
                ne[i] = hd + max(0.0, (ends[i] - t0) * scale)
            span = (hd, hd + av_dur)
        sa = {"narr": merged, "frames": total, "aln": {"chars": chars, "starts": ns, "ends": ne}, "av_span": span}

    if max_seconds > 0 and sa["frames"] / FPS > max_seconds:
        c_list, s_list, e_list = sa["aln"]["chars"], sa["aln"]["starts"], sa["aln"]["ends"]
        cut_i = None
        for i, ch in enumerate(c_list):
            if ch in CLAUSE_END and e_list[i] <= max_seconds:
                cut_i = i
        if cut_i is not None:
            t_end = min(max_seconds, e_list[cut_i] + 0.35)
            nf = max(1, int(round(t_end * FPS)))
            arr = array.array("h", sa["narr"][: nf * SPF])
            if len(arr) < nf * SPF:
                arr.extend([0] * (nf * SPF - len(arr)))
            fl = min(len(arr), int(0.08 * SR))
            for i in range(fl):
                arr[-fl + i] = int(round(arr[-fl + i] * (1.0 - i / max(1, fl))))
            sp = sa["av_span"]
            if sp and sp[0] >= t_end:
                sp = None
            elif sp:
                sp = (sp[0], min(sp[1], t_end))
            sa = {
                "narr": arr,
                "frames": nf,
                "aln": {"chars": c_list[: cut_i + 1], "starts": s_list[: cut_i + 1], "ends": e_list[: cut_i + 1]},
                "av_span": sp,
            }
    return sa
