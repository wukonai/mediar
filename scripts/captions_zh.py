"""中文字幕切条：从逐字时间（任何来源：TTS、语音识别、强制对齐）切成字幕条。

切条规则：
按标点切分句；超长的按 ceil(字数 / 上限) 均分，数字和英文串不拆；引号去掉；两条之间空隙 <0.35 秒就接上，
否则前一条延长 0.15 秒；最后一条再延 0.3 秒。上限 16:9 是 24 字、9:16 是 16 字。
FilmCraft 自带的「按转写生成字幕」是按英文写的（字和字之间加空格、不看中文标点），中文用这个。
"""
import math
import re

PUNCT = set("，。！？、；：,.!?;:…—“”\"'「」『』（）()《》 \n\t")
QUOTES = set("“”\"'「」『』《》")
NUM_RUN = re.compile(r"[0-9A-Za-z.%$]")
MAX_CHARS = {"16x9": 24, "9x16": 16}


def build_cues(chars, starts, ends, max_chars=24, duration=None):
    """chars / starts / ends：逐字（含标点）的字和起止秒数。返回 [{t0, t1, text}]"""
    clauses, cur = [], []
    for i, ch in enumerate(chars):
        if ch in PUNCT:
            if cur:
                clauses.append(cur)
                cur = []
        else:
            cur.append(i)
    if cur:
        clauses.append(cur)
    pieces = []
    for c in clauses:
        if len(c) <= max_chars:
            pieces.append(c)
            continue
        n = math.ceil(len(c) / max_chars)
        size = math.ceil(len(c) / n)
        k = 0
        while k < len(c):
            cut = min(len(c), k + size)
            while 0 < cut < len(c) and NUM_RUN.match(chars[c[cut]]) and NUM_RUN.match(chars[c[cut - 1]]):
                cut += 1
            pieces.append(c[k:cut])
            k = cut
    cues = []
    for p in pieces:
        txt = "".join(chars[i] for i in p if chars[i] not in QUOTES)
        if txt:
            cues.append({"t0": float(starts[p[0]]), "t1": float(ends[p[-1]]), "text": txt})
    for a, b in zip(cues, cues[1:]):
        a["t1"] = b["t0"] if b["t0"] - a["t1"] < 0.35 else a["t1"] + 0.15
    if cues:
        end = duration if duration is not None else cues[-1]["t1"] + 0.3
        cues[-1]["t1"] = min(end, cues[-1]["t1"] + 0.3)
    return cues
