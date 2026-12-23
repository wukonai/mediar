"""需求访谈（`studio/interview.py`）：做片子的每个阶段先问清创作者要什么、喜欢什么，再动手。

- 一次只问一道题：三个具体选项（其中一个标「推荐」）+ 「其他：自己说」，创作者点选项或直接写原话都行。
- 题不是固定问卷：内置题只是起点（创作者已经说清的不问，上次选过的偏好不再单独问），
  agent 看创作者的话、稿子、素材和规划结果，随时可以用 `ask` 自己出题，同样是三个选项 + 自己说。
- 分阶段：开工前（brief）、稿子（script）、规划后（plan）、出片后（review）、发布（publish）；
  每个阶段最后有一道确认题，选「就这样」这个阶段才算定下来。
- 把关（MCP 服务调 `gate_ok`）：开工前没确认不能规划（plan_video），规划后没确认不能出片（create_video / render_engine_a / render_engine_s）。
- 记性：每次访谈存在 `MEDIAR_HOME/interviews/<编号>.json`（宿主重启也接得上）；创作者选过的偏好和说过的原话
  存在 `MEDIAR_HOME/preferences.json`，下次沿用、只在确认题里列出来，问得越来越少。
- 全在本机，不联网、不调云端。开发时 `MEDIAR_INTERVIEW=off` 关掉把关（发行版不认）。
"""
from __future__ import annotations

import json
import os
import re
import secrets
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from studio import _build
from studio.runtime import get_mediar_home

KEYS = ("A", "B", "C")
CUSTOM_KEY = "D"
CUSTOM_LABEL = "其他：自己说"
MAX_REMARKS = 40

STAGES: Dict[str, Dict[str, str]] = {
    "brief": {"name": "开工前", "title": "要做成什么样"},
    "script": {"name": "稿子", "title": "讲法和开头"},
    "plan": {"name": "规划后", "title": "画面、素材和品牌"},
    "review": {"name": "出片后", "title": "哪里要改"},
    "publish": {"name": "发布", "title": "标题和封面方向"},
}
STAGE_ORDER = tuple(STAGES)


class InterviewError(ValueError):
    """访谈的用法错了（agent 可以照报错改了再调）。"""


def gates_enabled() -> bool:
    if _build.RELEASE:
        return True
    return os.environ.get("MEDIAR_INTERVIEW", "").strip().lower() not in ("off", "0", "false", "no")


# ------------------------------------------------------------------ 存取

def _home() -> Path:
    return get_mediar_home()


def _iv_dir() -> Path:
    return _home() / "interviews"


def _write_json(path: Path, doc: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _read_json(path: Path) -> Optional[Dict[str, Any]]:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) else None


_ID_RE = re.compile(r"^iv-\d{8}-\d{6}-[0-9a-f]{6}$")


def load(interview_id: str) -> Dict[str, Any]:
    iid = str(interview_id or "").strip()
    if not _ID_RE.match(iid):
        raise InterviewError(f"访谈编号不对：{interview_id!r}（应该像 iv-20261211-153012-ab12cd）")
    doc = _read_json(_iv_dir() / f"{iid}.json")
    if not doc:
        raise InterviewError(f"找不到访谈 {iid}：可能是在别的电脑上开的。调 interview(action=\"start\") 重新开一个")
    return doc


def save(iv: Dict[str, Any]) -> None:
    iv["updated_at"] = int(time.time())
    _write_json(_iv_dir() / f"{iv['id']}.json", iv)


def find_by_case_dir(case_dir: Any) -> Optional[Dict[str, Any]]:
    """出片时按案例目录找当初规划它的那次访谈（plan_video 带 out_dir 时记下的），找最近改过的一份。"""
    want = _norm_dir(case_dir)
    if not want or not _iv_dir().is_dir():
        return None
    best = None
    for p in _iv_dir().glob("iv-*.json"):
        doc = _read_json(p)
        if doc and want in (doc.get("case_dirs") or []):
            if best is None or int(doc.get("updated_at") or 0) > int(best.get("updated_at") or 0):
                best = doc
    return best


def _norm_dir(d: Any) -> str:
    if not d:
        return ""
    try:
        return str(Path(str(d)).expanduser().resolve())
    except OSError:
        return str(d)


def bind_case_dir(iv: Dict[str, Any], case_dir: Any) -> None:
    d = _norm_dir(case_dir)
    if d and d not in iv.setdefault("case_dirs", []):
        iv["case_dirs"].append(d)


def load_preferences() -> Dict[str, Any]:
    doc = _read_json(_home() / "preferences.json") or {}
    doc.setdefault("slots", {})
    doc.setdefault("remarks", [])
    return doc


def _save_preferences(doc: Dict[str, Any]) -> None:
    doc["updated_at"] = int(time.time())
    _write_json(_home() / "preferences.json", doc)


# ------------------------------------------------------------------ 从创作者的话里看出来的

_CN_NUM = {"半": 0.5, "一": 1, "两": 2, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}


def _num(tok: str) -> Optional[float]:
    tok = tok.strip()
    try:
        return float(tok)
    except ValueError:
        pass
    if tok in _CN_NUM:
        return float(_CN_NUM[tok])
    # 一百二十、四十五、两百、十五：百、十前面的数乘上去，剩下的个位加上
    m = re.fullmatch(r"(?:([一二两三四五六七八九])百)?(?:([一二两三四五六七八九])?十)?([一二两三四五六七八九])?", tok.replace("零", ""))
    if not m or not tok:
        return None
    hundreds, tens, ones = m.groups()
    total = 0
    if hundreds:
        total += _CN_NUM[hundreds] * 100
    if "十" in tok:
        total += (_CN_NUM[tens] if tens else 1) * 10
    if ones:
        total += _CN_NUM[ones]
    return float(total) if total else None


_KW = {
    "platform": [
        ("both", r"(横竖|竖横)(屏)?(都|各|两)|两个(平台|版本)都"),
        ("vertical", r"抖音|视频号|小红书|快手|竖屏|竖版|9\s*[:：x×]\s*16"),
        ("horizontal", r"[Bb]站|哔哩|bilibili|[Yy]ou[Tt]ube|油管|西瓜|横屏|横版|16\s*[:：x×]\s*9"),
    ],
    "kind": [
        ("review", r"测评|评测|开箱|种草|推荐|值不值|好物|横评"),
        ("opinion", r"观点|评论|快评|怎么看|吐槽|锐评|热点|争议"),
        ("explain", r"科普|讲清楚|讲明白|解读|拆解|原理|是什么|为什么|入门|教程"),
    ],
    "tone": [
        ("sharp", r"犀利|毒舌|敢说|尖锐|狠"),
        ("light", r"轻松|搞笑|有梗|好玩|幽默|活泼"),
        ("calm", r"专业|严谨|冷静|克制|理性|沉稳"),
    ],
    "audience": [
        ("layman", r"小白|新手|外行|零基础|普通人|老人|普通投资者|散户|大众|普通观众"),
        ("pro", r"从业者|同行|业内|专业人士|开发者|工程师"),
    ],
    "visual": [
        ("presenter", r"出镜|露脸|我拍的口播|口播视频"),
        # 只认点名画面风格的说法：「世界舞台」「极简主义」「画面干净一点」这类题目里的词、泛泛的要求不算，
        # 不然默认的逐词导演片型会被带到黑底舞台卡片那条通道，还记成偏好。「黑底大字」（原来的配音锐评片型，12-22 已删）是那一种片子自己的名字
        ("stage", r"黑底(?!大字)|舞台卡片|卡片风|舞台风"),
        ("evidence", r"截图|数据图|图表|证据|实拍"),
    ],
    "source": [
        ("write", r"帮我写|帮忙写|写个稿|写稿|写一篇|没有稿"),
    ],
}


_NEGATION_RE = re.compile(r"(?:不要|不想|不用|不需要|不必|不能|别|不)\s*(?:再|太|搞|做|用|弄|成)?\s*$")


def _said(pat: str, t: str) -> bool:
    """这句话里正面说了 pat（「不要出镜」「别太犀利」这种前面带否定的不算）。"""
    for m in re.finditer(pat, t):
        if not _NEGATION_RE.search(t[max(0, m.start() - 4):m.start()]):
            return True
    return False


def detect(text: str) -> Dict[str, Any]:
    """从一句话里看出已经说清的项：{项: 值}，时长另给 duration_s（秒）。只认明确的说法，拿不准的不填。"""
    t = str(text or "")
    out: Dict[str, Any] = {}
    for slot, rules in _KW.items():
        for value, pat in rules:
            if _said(pat, t):
                out[slot] = value
                break
    if out.get("platform") != "both":
        has_v = _said(_KW["platform"][1][1], t)
        has_h = _said(_KW["platform"][2][1], t)
        if has_v and has_h:
            out["platform"] = "both"
    cn = "[零一二两三四五六七八九十百]{1,5}"
    m = re.search(rf"([0-9]+(?:\.[0-9]+)?|半|{cn})\s*(?:个)?\s*(分钟|min|分(?=[0-9一二两三四五六七八九十半]))", t)
    s = re.search(rf"([0-9]+|{cn})\s*秒", t)
    secs = None
    if m and _num(m.group(1)) is not None:
        secs = _num(m.group(1)) * 60
        if re.match(r"\s*半", t[m.end():]):
            secs += 30
        elif s and _num(s.group(1)) is not None and s.start() > m.start():
            secs += _num(s.group(1))
    elif s and _num(s.group(1)) is not None:
        secs = _num(s.group(1))
    if secs:
        out["duration_s"] = round(float(secs), 1)
        out["duration"] = _duration_bucket(secs)
    return out


def _duration_bucket(secs: float) -> str:
    return "short" if secs <= 90 else ("mid" if secs <= 360 else "long")


def _mmss(secs: float) -> str:
    s = int(round(float(secs)))
    return f"{s} 秒" if s < 60 else (f"{s // 60} 分钟" if s % 60 == 0 else f"{s // 60} 分 {s % 60} 秒")


# 素材里有录好的口播（主讲视频 / 配音）时：稿子只是它的文字稿，声音和长度都由录音定，这两项不问、也不套上次的偏好
RECORDING_KINDS = ("talking_head", "voiceover")
RECORDING_FIXED = ("voice", "duration")


def _media_kinds(media_inputs: Any) -> List[str]:
    if not isinstance(media_inputs, dict):
        return []
    return sorted(k for k, v in media_inputs.items() if v not in (None, "", [], {}))


# ------------------------------------------------------------------ 内置题（只是起点）

Opt = Tuple[str, str]   # (值, 给创作者看的说法)


def _slot_value(iv: Dict[str, Any], slot: str) -> Optional[str]:
    s = (iv.get("slots") or {}).get(slot)
    return s.get("value") if isinstance(s, dict) else None


def _brand_profile() -> Dict[str, Any]:
    from studio import brand as studio_brand
    return studio_brand.load_brand_profile() or {}


def _brand_needed(iv: Dict[str, Any]) -> bool:
    p = _brand_profile()
    return not (p.get("confirmed") and (p.get("theme") or p.get("accent_hex")))


def _theme_options(iv: Dict[str, Any]) -> List[Opt]:
    from studio import brand as studio_brand
    themes = studio_brand.ENGINE_S_THEMES
    text = " ".join([iv.get("request") or "", iv.get("script_head") or ""])
    tone = _slot_value(iv, "tone")
    kind = _slot_value(iv, "kind")
    picks: List[str] = []
    for tid, pat in (
        ("obsidian_gold", r"财经|商业|公司|股|钱|经济|投资|融资|生意"),
        ("cobalt_tech", r"AI|芯片|算力|模型|技术|开发|编程|科技"),
        ("violet_studio", r"设计|产品|App|应用|工具|审美"),
        ("emerald_quant", r"数据|科普|健康|医疗|效率|方法"),
    ):
        if re.search(pat, text, re.I):
            picks.append(tid)
    if tone == "sharp" or kind == "opinion":
        picks.append("signal_orange" if tone == "sharp" else "crimson_press")
    for tid in ("cobalt_tech", "obsidian_gold", "signal_orange", "emerald_quant"):
        picks.append(tid)
    seen: List[str] = []
    for tid in picks:
        if tid not in seen:
            seen.append(tid)
    return [(tid, f"{themes[tid]['name']}（{themes[tid]['accent']}，{themes[tid]['best_for']}）") for tid in seen[:3]]


def _identity_options(iv: Dict[str, Any]) -> List[Opt]:
    line = str(_brand_profile().get("identity_line") or "").strip()
    third = ("keep", f"沿用上次那句：「{line[:24]}」") if line else ("own", "报一句，原话我写在下面")
    return [("none", "不报身份，直接讲内容"), ("draft", "报一句身份，你帮我起三版挑"), third]


def _ending_options(iv: Dict[str, Any]) -> List[Opt]:
    p = _brand_profile()
    sl = " · ".join(x for x in (str(p.get("channel_name") or "").strip(), str(p.get("slogan") or "").strip()) if x)
    third = ("keep", f"沿用上次的：「{sl[:24]}」") if sl else ("own", "加频道名和 Slogan，原话我写在下面")
    return [("buttons", "片尾只留点赞、关注、收藏、转发"), ("draft", "再加频道名和一句 Slogan，你帮我起三版挑"), third]


def _rec_tone(iv: Dict[str, Any]) -> str:
    return {"opinion": "sharp", "review": "light"}.get(_slot_value(iv, "kind") or "", "calm")


SLOTS: Dict[str, Dict[str, Any]] = {
    # ---- 开工前
    "topic": {
        "stage": "brief", "label": "主题",
        "question": lambda iv: f"「{iv['topic_hint']}」具体想讲哪个点？" if iv.get("topic_hint") else "这条片子想讲什么？",
        "why": "主题定了，后面的结构、素材和画面才有方向",
        "options": [("hot", "最近的一个热点（你给我挑三个候选）"), ("knowhow", "一个讲透就有用的知识点（你给我挑三个候选）"),
                    ("fanq", "大家最常问的一个问题（你给我挑三个候选）")],
        "recommend": "knowhow",
        "custom": "直接写主题，比如「为什么大模型越来越便宜」",
        "followup": {"hot": "topic_pick", "knowhow": "topic_pick", "fanq": "topic_pick"},
        "applies": lambda iv: iv.get("vague") and not iv.get("has_script"),
    },
    "source": {
        "stage": "brief", "label": "口播从哪来",
        "question": "口播稿 / 口播从哪来？",
        "why": "有现成的口播就照它排画面；要我写稿就先把稿子对好再规划",
        "options": [("script", "我有写好的稿子，马上发你"), ("recorded", "我有录好的口播视频或录音"),
                    ("write", "还没有稿子，你帮我写（写完给我改）")],
        "recommend": lambda iv: "write" if iv.get("vague") else "script",
        "custom": "比如「稿子写了一半」「有一段直播回放」",
    },
    "kind": {
        "stage": "brief", "label": "片子类型",
        "question": "这条更像哪一类？",
        "why": "类型决定开头怎么抓人、中段怎么推进",
        "options": [("explain", "知识讲解 / 科普：把一件事讲明白"), ("opinion", "观点 / 热点快评：给出我的判断"),
                    ("review", "测评 / 种草：实测给结论")],
        "recommend": "explain",
        "custom": "比如「访谈剪辑」「公司故事」",
    },
    "platform": {
        "stage": "brief", "label": "发布平台", "pref": True,
        "question": "主要发在哪？（决定横屏还是竖屏）",
        "why": "平台决定画幅、字幕位置和节奏",
        "options": [("vertical", "抖音 / 视频号 / 小红书（竖屏 9:16）"), ("horizontal", "B站 / YouTube（横屏 16:9）"),
                    ("both", "两边都发（横竖各出一版）")],
        "recommend": "vertical",
        "custom": "比如「只发视频号」「公众号文章里嵌」",
    },
    "duration": {
        "stage": "brief", "label": "时长", "pref": True,
        "question": "成片大概多长？",
        "why": "时长决定讲几个点、稿子写多少字",
        "options": [("short", "1 分钟以内"), ("mid", "3–5 分钟"), ("long", "8–15 分钟")],
        "recommend": lambda iv: "short" if _slot_value(iv, "platform") == "vertical" else "mid",
        "custom": "直接写，比如「两分半」",
        "applies": lambda iv: _slot_value(iv, "source") != "recorded",   # 录好了就是录音那么长
    },
    "audience": {
        "stage": "brief", "label": "给谁看", "pref": True,
        "question": "主要给谁看？",
        "why": "决定讲多细、术语用多少、要不要先铺垫",
        "options": [("layman", "完全外行：从零讲起"), ("fan", "有点了解的爱好者"), ("pro", "行业里的人：少铺垫多干货")],
        "recommend": "layman",
        "custom": "比如「准备考研的学生」",
    },
    "tone": {
        "stage": "brief", "label": "调性", "pref": True,
        "question": "想要什么感觉？",
        "why": "调性决定措辞、配乐和画面节奏",
        "options": [("calm", "冷静专业，像在做简报"), ("sharp", "犀利有观点，敢下判断"), ("light", "轻松有梗，像跟朋友聊")],
        "recommend": _rec_tone,
        "custom": "比如「像纪录片旁白」",
    },
    "visual": {
        "stage": "brief", "label": "画面", "pref": True,
        "question": "画面偏哪种？",
        "why": "决定用哪种片子（证据层、出镜外壳还是黑底舞台）、要准备哪些素材",
        "options": [("evidence", "证据和数据图多：官网截图、图表、实拍混排"), ("stage", "黑底舞台卡片：干净克制、一屏一个重点"),
                    ("presenter", "我出镜为主：画面少打扰，关键处加字卡")],
        "recommend": lambda iv: "presenter" if _slot_value(iv, "source") == "recorded" else "evidence",
        "custom": "比如「参考某条片子的样子」（可以把参考视频发我）",
    },
    "voice": {
        "stage": "brief", "label": "声音", "pref": True,
        "question": "口播用谁的声音？",
        "why": "配音和数字人要另外配服务、按用量花钱，先说清楚",
        "options": [("self", "我自己录"), ("tts", "用配音（系统音色或我的声音克隆）"), ("avatar", "数字人出镜")],
        "recommend": "self",
        "custom": "比如「先用配音出个样，满意了我再录」",
        "applies": lambda iv: _slot_value(iv, "source") in ("script", "write"),
    },
    # ---- 稿子
    "hook": {
        "stage": "script", "label": "开头",
        "question": "开头 3 秒想怎么抓人？",
        "why": "前 3 秒决定观众划不划走",
        "options": [("number", "先甩一个最惊人的数字或结果"), ("question", "先抛一个观众关心的问题"), ("conflict", "先摆一个反常识的冲突")],
        "recommend": lambda iv: {"opinion": "conflict", "review": "number"}.get(_slot_value(iv, "kind") or "", "question"),
        "custom": "直接写你想要的第一句",
    },
    # ---- 规划后
    "assets": {
        "stage": "plan", "label": "缺的素材",
        "question": lambda iv: "规划里有 {n} 处要证据素材（{what}），怎么补？".format(
            n=len(_ctx(iv, "plan").get("asset_requests") or []),
            what="；".join(_short(x, 18) for x in (_ctx(iv, "plan").get("asset_requests") or [])[:2])),
        "why": "画面要和口播对得上的证据，缺了就会空着或拿文字顶",
        "options": [("mine", "我手上有，马上发你"), ("fetch", "你去官网截图、找公开数据"), ("text", "先不补，这几处用文字卡顶上")],
        "recommend": "fetch",
        "custom": "比如「第 2 处我有，别的你去找」",
        "applies": lambda iv: bool(_ctx(iv, "plan").get("asset_requests")),
    },
    "brand_theme": {
        "stage": "plan", "label": "主色", "brand": True,
        "question": "视频的主色用哪套？（定一次，以后都用它）",
        "why": "主色贯穿字幕重点、卡片和进度条",
        "options": _theme_options,
        "recommend": lambda iv: _theme_options(iv)[0][0],
        "custom": "说别的主题名，或者给品牌色 HEX（如 #0EA5E9）",
        "applies": _brand_needed,
    },
    "brand_identity": {
        "stage": "plan", "label": "开场身份句", "brand": True,
        "question": "开场要不要一句自报身份？",
        "why": "报身份有利于记住你，但会占开头的几秒",
        "options": _identity_options,
        "recommend": "none",
        "custom": "直接写原话，比如「我是 XX，带你看懂科技变局」",
        "followup": {"draft": "brand_identity_text"},
        "needs_text": ("own",),
        "applies": _brand_needed,
    },
    "brand_ending": {
        "stage": "plan", "label": "片尾", "brand": True,
        "question": "片尾放什么？",
        "why": "片尾决定观众最后记住什么、点不点关注",
        "options": _ending_options,
        "recommend": "buttons",
        "custom": "直接写「频道名｜Slogan」",
        "followup": {"draft": "brand_ending_text"},
        "needs_text": ("own",),
        "applies": _brand_needed,
    },
    # ---- 发布
    "title_angle": {
        "stage": "publish", "label": "标题方向", "pref": True,
        "question": "标题走哪个方向？",
        "why": "标题和封面决定点不点进来",
        "options": [("number", "用数字说话"), ("question", "抛一个问题"), ("verdict", "直接说结论")],
        "recommend": lambda iv: {"sharp": "verdict", "light": "question"}.get(_slot_value(iv, "tone") or "", "number"),
        "custom": "直接写你想要的标题",
    },
}

# 跟着选项追问：agent 要自己出三版候选（用 ask，slot 填这里的名字）
FOLLOWUP_HINT = {
    "topic_pick": "按创作者的领域和最近的话题，给三个具体的选题当选项",
    "brand_identity_text": "按频道定位起三版开场身份句（每版 20 字以内）当选项",
    "brand_ending_text": "起三版「频道名｜Slogan」当选项（频道名不知道就在题里一起问）",
    "hook_pick": "按稿子起三版开头第一句当选项",
}

# 每个阶段最后的确认题
CONFIRM: Dict[str, Dict[str, Any]] = {
    "brief": {
        "question": "按上面这些开工？",
        "options": [("go", "就按这个做"), ("change", "改其中一项"), ("more", "再问细一点")],
        "recommend": "go", "custom": "比如「平台改成B站，别的不变」",
    },
    "script": {
        "question": "稿子这版行吗？",
        "options": [("go", "行，就用这版"), ("hook", "开头换一个，你给三版挑"), ("rewrite", "整体换个讲法")],
        "recommend": "go", "custom": "直接说要改哪句",
        "followup": {"hook": "hook_pick"},
    },
    "plan": {
        "question": "按这份规划出片？",
        "options": [("go", "就按这个出片"), ("tweak", "我要改几处（说改哪几句）"), ("restyle", "换个画面风格重新规划")],
        "recommend": "go", "custom": "比如「第 3 句换成产品截图」",
    },
    "review": {
        "question": "这一版看下来怎么样？",
        "options": [("go", "可以了，接着做封面和发布包"), ("fix", "有几处要改（说哪几秒、哪句）"), ("redo", "整体不对，回到规划重来")],
        "recommend": "go", "custom": "直接说哪里不满意",
    },
    "publish": {
        "question": "发布包按这个方向排？",
        "options": [("go", "就按这个排"), ("change", "改其中一项"), ("more", "再问细一点")],
        "recommend": "go", "custom": "比如「标题别用问号」",
    },
}

AFTER_CONFIRM = {
    ("brief", "go"): "开工前定了：调 plan_video（带上 interview_id），访谈里定的平台、画面、调性会自动带进去。",
    ("script", "go"): "稿子定了：接着调 plan_video 规划（或者先 check_script 体检）。",
    ("script", "rewrite"): "创作者要整体换个讲法：先问清想怎么讲（可以用 ask 出三种讲法），改完稿子再调 interview(action=\"stage\", stage=\"script\") 确认。",
    ("plan", "go"): "规划定了：可以出片了（带上 interview_id）：规划结果的 engine 是 footage_edit 就调 create_video，engine_a / engine_s 调 render_engine_a / render_engine_s。",
    ("plan", "tweak"): "创作者要改几处：照他说的改 cues 或素材，再调一次 plan_video；新的规划会再问一次确认。",
    ("plan", "restyle"): "创作者要换画面风格：问清要哪种（可以用 ask 出三种），换 engine 或风格后再调 plan_video。",
    ("review", "go"): "这一版定了：接着做封面（create_cover）和发布包（create_publish_pack）。",
    ("review", "fix"): "创作者要改几处：照他说的改（改工程用剪辑工具，或调规格后重渲），出完片会再问一次。",
    ("review", "redo"): "创作者要回到规划重来：问清哪里不对，再调 plan_video；新的规划会再问一次确认。",
    ("publish", "go"): "发布方向定了：调 create_publish_pack。",
}


def _ctx(iv: Dict[str, Any], stage: str) -> Dict[str, Any]:
    st = (iv.get("stages") or {}).get(stage) or {}
    c = st.get("context")
    return c if isinstance(c, dict) else {}


def _short(x: Any, n: int) -> str:
    if isinstance(x, dict):
        x = x.get("why") or x.get("about") or x.get("need") or x.get("text") or x.get("kind") or json.dumps(x, ensure_ascii=False)
    s = re.sub(r"\s+", " ", str(x or "")).strip()
    return s if len(s) <= n else s[: n - 1] + "…"


def _val(v: Any, iv: Dict[str, Any]) -> Any:
    return v(iv) if callable(v) else v


# ------------------------------------------------------------------ 访谈

def start(request: str = "", *, script: Optional[str] = None, media_inputs: Any = None,
          platform: Optional[str] = None, duration_s: Optional[float] = None, stage: str = "brief",
          context: Optional[Dict[str, Any]] = None, topic: Optional[str] = None,
          media_duration_s: Optional[float] = None) -> Dict[str, Any]:
    """开一次新访谈：先从创作者的话、稿子、素材里把说清了的项填上，再用偏好补上次选过的。

    素材里有录好的口播（主讲视频 / 配音）时，口播来源定成「录好的」，不问声音；时长按 media_duration_s（录音量出来的长度）
    定，量不出来也不问（成片就是录音那么长）；这两项都不套上次的偏好。创作者自己说了时长（duration_s 或话里）以他说的为准。

    context 带进这一阶段的确认题（比如 summary 里的「上期复盘要改的一件事」），创作者确认时看得到。
    topic 是选题库里定了要做的那一句：创作者这次没说讲什么时用它当主题，不再问一遍；他说了就以他说的为准。
    """
    now = time.time()
    iid = time.strftime("iv-%Y%m%d-%H%M%S-", time.localtime(now)) + secrets.token_hex(3)
    req = str(request or "").strip()
    sc = str(script or "").strip()
    kinds = _media_kinds(media_inputs)
    iv: Dict[str, Any] = {
        "id": iid, "created_at": int(now), "updated_at": int(now), "status": "open",
        "request": req[:2000], "script_head": sc[:300], "has_script": bool(sc), "media": kinds,
        "vague": _is_vague(req) and not sc, "topic_hint": _core_words(req)[:12],
        "slots": {}, "stages": {}, "questions": [], "case_dirs": [], "current_stage": stage,
    }
    found = detect(req)
    if platform:
        p = str(platform).lower()
        found.setdefault("platform", "vertical" if p in ("douyin", "xiaohongshu", "kuaishou", "shipinhao") else
                         ("horizontal" if p in ("bilibili", "youtube") else None))
    if duration_s:
        found["duration_s"] = float(duration_s)
        found.setdefault("duration", _duration_bucket(duration_s))
    recorded = any(k in kinds for k in RECORDING_KINDS)
    if recorded:
        found.pop("source", None)   # 口播已经录好了：「没有稿」「帮我写」说的是文字稿，声音和长度还是按录音
    elif sc:
        found["source"] = "script"
    for slot, value in found.items():
        if slot == "duration_s":
            iv["duration_s"] = value
        elif value and slot in SLOTS:
            _fill(iv, slot, value, src="said")
    if recorded and "source" not in iv["slots"]:
        # 录好的口播：给了稿子也只是它的文字稿；声音就是录音里的，长度就是录音的长度
        _fill(iv, "source", "recorded", src="media")
        if "duration" not in iv["slots"] and media_duration_s and float(media_duration_s) > 0:
            secs = round(float(media_duration_s), 1)
            iv["duration_s"] = secs
            _fill(iv, "duration", _duration_bucket(secs), src="media", label=f"按录好的长度（{_mmss(secs)}）")
    fixed = RECORDING_FIXED if _slot_value(iv, "source") == "recorded" else ()
    prefs = load_preferences().get("slots") or {}
    for slot, spec in SLOTS.items():
        if slot in fixed:
            continue
        if spec.get("pref") and slot not in iv["slots"] and isinstance(prefs.get(slot), dict) and prefs[slot].get("value"):
            pv = prefs[slot]
            _fill(iv, slot, pv["value"], src="preference", text=pv.get("text"))
    if topic and iv["vague"] and "topic" not in iv["slots"]:
        _fill(iv, "topic", "custom", src="topic_card", text=str(topic).strip()[:200])
    open_stage(iv, stage, context if isinstance(context, dict) and context else None)
    return iv


_FILLER = r"帮我|给我|麻烦|请|做|一条|一个|个|视频|片子|短视频|新的|来|吧|呢|啊|一下|想|要|我|的|再|讲讲|讲|说说|聊聊|关于|有关"


def _core_words(req: str) -> str:
    """去掉客套话、平台、时长、类型这些说法，剩下的就是主题本身。"""
    core = re.sub(r"([0-9]+|[一二两三四五六七八九十半]{1,2})\s*(分钟|分|秒|min)", "", req)
    for pats in _KW.values():
        for _v, pat in pats:
            core = re.sub(pat, "", core)
    core = re.sub(_FILLER, "", core)
    return re.sub(r"[\s，。！？、,.!?:：；;]", "", core)


def _is_vague(req: str) -> bool:
    return len(_core_words(req)) < 4


def _label_of(slot: str, value: str, iv: Dict[str, Any]) -> str:
    spec = SLOTS.get(slot) or {}
    for v, lab in _val(spec.get("options"), iv) or []:
        if v == value:
            return lab
    return value


def _fill(iv: Dict[str, Any], slot: str, value: str, *, src: str, text: Optional[str] = None,
          label: Optional[str] = None, fields: Optional[Dict[str, Any]] = None) -> None:
    rec: Dict[str, Any] = {"value": value, "from": src, "label": label or _label_of(slot, value, iv)}
    if text:
        rec["text"] = str(text)
    if fields:
        rec["fields"] = fields
    iv.setdefault("slots", {})[slot] = rec


def open_stage(iv: Dict[str, Any], stage: str, context: Optional[Dict[str, Any]] = None, *, reset: bool = False) -> None:
    """打开（或重新打开）一个阶段。reset=True 时这一阶段要重新确认（比如重新规划了），没答的旧题作废。"""
    if stage not in STAGES:
        raise InterviewError(f"没有这个阶段：{stage!r}，可选 {', '.join(STAGES)}")
    st = iv.setdefault("stages", {}).get(stage)
    if st is None or reset:
        st = {"status": "open", "opened_at": int(time.time()), "context": {}, "agent_turns": 0}
        iv["stages"][stage] = st
        iv["questions"] = [q for q in iv.get("questions") or [] if q.get("stage") != stage or q.get("answer")]
        if reset:
            for slot, spec in SLOTS.items():
                if spec["stage"] == stage and (iv.get("slots") or {}).get(slot, {}).get("from") in ("answer", "recommended"):
                    if spec.get("pref") or spec.get("brand"):
                        continue
                    iv["slots"].pop(slot, None)
    if context:
        st["context"] = {**(st.get("context") or {}), **context}
    iv["current_stage"] = stage


def stage_confirmed(iv: Optional[Dict[str, Any]], stage: str) -> bool:
    return bool(iv and ((iv.get("stages") or {}).get(stage) or {}).get("status") == "confirmed")


def _pending(iv: Dict[str, Any], stage: Optional[str] = None) -> Optional[Dict[str, Any]]:
    for q in iv.get("questions") or []:
        if not q.get("answer") and (stage is None or q.get("stage") == stage):
            return q
    return None


def _new_question(iv: Dict[str, Any], stage: str, *, slot: Optional[str], text: str, why: str,
                  options: List[Opt], recommend: Optional[str], custom: str, by: str,
                  kind: str = "slot", extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    if len(options) != 3:
        raise InterviewError("每道题要正好三个选项")
    iv["seq"] = int(iv.get("seq") or len(iv.get("questions") or [])) + 1
    q = {
        "id": f"q{iv['seq']}", "stage": stage, "slot": slot, "kind": kind, "by": by,
        "text": text, "why": why, "custom": custom or "直接说你的想法",
        "options": [{"key": KEYS[i], "value": v, "label": lab, "recommended": v == recommend} for i, (v, lab) in enumerate(options)],
        "asked_at": int(time.time()), "answer": None,
    }
    if extra:
        q.update(extra)
    iv.setdefault("questions", []).append(q)
    return q


def _followup_waiting(iv: Dict[str, Any], stage: str) -> Optional[str]:
    """选了「你帮我起三版」这种选项、agent 还没出候选题：返回要出的 slot 名。"""
    for slot, rec in (iv.get("slots") or {}).items():
        want = rec.get("followup") if isinstance(rec, dict) else None
        if want and rec.get("stage", SLOTS.get(slot, {}).get("stage")) == stage and want not in iv["slots"]:
            if not any(q.get("slot") == want and not q.get("answer") for q in iv.get("questions") or []):
                return want
    return None


def next_question(iv: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """当前阶段下一道题：没答的先答；再问没定的内置项；再等 agent 出的追问；最后是确认题。阶段定了返回 None。"""
    stage = iv.get("current_stage") or "brief"
    st = (iv.get("stages") or {}).get(stage) or {}
    if st.get("status") == "confirmed":
        return None
    q = _pending(iv, stage)
    if q:
        return q
    if _followup_waiting(iv, stage):
        return None
    for slot, spec in SLOTS.items():
        if spec["stage"] != stage or slot in (iv.get("slots") or {}):
            continue
        if not _val(spec.get("applies", True), iv):
            continue
        return _new_question(
            iv, stage, slot=slot, text=_val(spec["question"], iv), why=spec.get("why", ""),
            options=list(_val(spec["options"], iv)), recommend=_val(spec.get("recommend"), iv),
            custom=spec.get("custom", ""), by="mediar")
    if st.get("want_more"):
        return None
    conf = CONFIRM[stage]
    return _new_question(iv, stage, slot=None, kind="confirm", text=conf["question"], why="确认了这一阶段才往下走",
                         options=list(conf["options"]), recommend=conf.get("recommend"), custom=conf.get("custom", ""), by="mediar")


# ------------------------------------------------------------------ 回答

# 「A」「选b」「C：再短点」「D. 我自己说」算选了；「A 股」「a lot」这种是话里的字母，不算
_LEAD_RE = re.compile(r"^\s*(?:选\s*([ABCDabcd])(?![A-Za-z])|([ABCD])(?:\s*[\.、．:：)）,，]|\s*$)|([abcd])\s*$)")


def _parse_choice(q: Dict[str, Any], choice: Any, text: Optional[str]) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """返回 (选中的选项或 None 表示自己说, 原话)。"""
    t = str(text or "").strip() or None
    c = str(choice or "").strip()
    if not c and t:
        m = _LEAD_RE.match(t)
        if m:
            c = next(g for g in m.groups() if g)
            rest = t[m.end():].strip()
            t = rest or None
    if not c:
        if not t:
            raise InterviewError("回答要带 choice（A / B / C，或 D = 自己说）或 text（创作者的原话）")
        for o in q["options"]:
            if t == o["label"] or t == o["value"]:
                return o, None
        return None, t
    cu = c.upper()
    if cu in ("D", "CUSTOM", "其他", "OTHER"):
        if not t:
            raise InterviewError("选 D（自己说）要带上创作者的原话 text")
        return None, t
    for o in q["options"]:
        if cu == o["key"] or c == o["value"] or c == o["label"]:
            if t and t == o["label"]:
                t = None
            return o, t
    raise InterviewError(f"没有这个选项：{choice!r}，这道题是 A / B / C，或 D = 自己说（带 text）")


def _parse_theme(text: str) -> Dict[str, str]:
    from studio import brand as studio_brand
    t = text.strip()
    m = re.search(r"#?[0-9a-fA-F]{6}\b", t)
    if m:
        return {"accent_hex": studio_brand.normalize_hex(m.group(0))}
    for tid, th in studio_brand.ENGINE_S_THEMES.items():
        if th["name"] in t or tid in t.lower():
            return {"theme": tid}
    for alias, tid in studio_brand.THEME_ALIASES.items():
        if re.search(rf"\b{re.escape(alias)}\b", t.lower()):
            return {"theme": tid}
    for word, tid in (("金", "obsidian_gold"), ("蓝", "cobalt_tech"), ("红", "crimson_press"), ("绿", "emerald_quant"),
                      ("紫", "violet_studio"), ("橙", "signal_orange")):
        if word in t:
            return {"theme": tid}
    raise InterviewError(f"没认出颜色：「{t}」。请创作者说一个主题名（{'、'.join(th['name'] for th in studio_brand.ENGINE_S_THEMES.values())}）"
                         "或者给 6 位 HEX（如 #0EA5E9），再调一次 answer")


def _remember_remark(iv: Dict[str, Any], q: Dict[str, Any], text: str) -> None:
    prefs = load_preferences()
    prefs["remarks"].append({"at": int(time.time()), "interview_id": iv["id"], "stage": q.get("stage"),
                             "question": _short(q.get("text"), 40), "text": _short(text, 200)})
    prefs["remarks"] = prefs["remarks"][-MAX_REMARKS:]
    _save_preferences(prefs)


def answer(iv: Dict[str, Any], *, question_id: Optional[str] = None, choice: Any = None, text: Optional[str] = None,
           fields: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """记下创作者的回答，按回答推进（追问、改项、确认这一阶段），返回给 agent 的下一步。"""
    if question_id:
        q = next((x for x in iv.get("questions") or [] if x.get("id") == question_id), None)
        if not q:
            raise InterviewError(f"这次访谈里没有题 {question_id}")
    else:
        q = _pending(iv, iv.get("current_stage")) or _pending(iv)
        if not q:
            raise InterviewError("现在没有等回答的题：调 interview(action=\"status\") 看看进行到哪了")
    opt, said = _parse_choice(q, choice, text)
    fields = fields if isinstance(fields, dict) else None
    if q.get("kind") not in ("confirm", "pick"):
        fields = _check_slot_answer(q, opt, said, fields)
    q["answer"] = {"at": int(time.time()), "key": opt["key"] if opt else CUSTOM_KEY,
                   "value": opt["value"] if opt else "custom", "label": opt["label"] if opt else said, "text": said}
    if fields:
        q["answer"]["fields"] = fields
    if said:
        _remember_remark(iv, q, said)
    stage = q["stage"]
    note = ""
    if q.get("kind") == "confirm":
        note = _on_confirm(iv, q, opt, said)
    elif q.get("kind") == "pick":
        if opt:
            iv["slots"].pop(opt["value"], None)
        else:
            hit = _match_slot(said or "", stage)
            if hit:
                iv["slots"].pop(hit, None)
            else:
                note = f"创作者想改的是：「{said}」。按他的话直接调整（需要时用 ask 出题），改好后会再问一次确认。"
                (iv["stages"][stage]).update(want_more=True)
    else:
        note = _on_slot_answer(iv, q, opt, said, fields)
    save(iv)
    return present(iv, note=note)


def _check_slot_answer(q: Dict[str, Any], opt: Optional[Dict[str, Any]], said: Optional[str],
                       fields: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """记下回答之前先核对：要原话的选项带了原话、自己说的颜色认得出来。返回补全后的 fields。"""
    spec = SLOTS.get(q.get("slot") or "") or {}
    if opt and opt["value"] in (spec.get("needs_text") or ()) and not (said or fields):
        raise InterviewError(f"「{opt['label']}」要带上创作者写的原话（text），没有原话就请他在输入框里写")
    if q.get("slot") == "brand_theme" and not opt:
        fields = {**(fields or {}), **_parse_theme(said or "")}
    return fields


def _on_slot_answer(iv: Dict[str, Any], q: Dict[str, Any], opt: Optional[Dict[str, Any]], said: Optional[str],
                    fields: Optional[Dict[str, Any]]) -> str:
    slot = q.get("slot")
    if not slot:
        return ""
    spec = SLOTS.get(slot) or {}
    if slot in SLOTS and slot != "brand_theme" and not opt and said:
        guess = detect(said).get(slot)
        if guess:
            _fill(iv, slot, guess, src="answer", text=said, fields=fields)
            if slot == "duration" and detect(said).get("duration_s"):
                iv["duration_s"] = detect(said)["duration_s"]
            return ""
    value = opt["value"] if opt else "custom"
    label = opt["label"] if opt else said
    _fill(iv, slot, value, src="answer", text=said, label=label, fields=fields)
    if slot == "duration" and said and detect(said).get("duration_s"):
        iv["duration_s"] = detect(said)["duration_s"]
    want = (spec.get("followup") or {}).get(value) if opt else None
    if want:
        iv["slots"][slot]["followup"] = want
        iv["slots"][slot]["stage"] = q["stage"]
        iv["slots"].pop(want, None)
        return _followup_note(want)
    if not opt:
        return f"创作者自己说的：「{said}」。按原话理解，后面的题和规划照这个来。"
    return ""


def _followup_note(want: str) -> str:
    return (f"创作者想让你给候选：调 interview(action=\"ask\", slot=\"{want}\", question=…, options=[三个候选])，"
            f"{FOLLOWUP_HINT.get(want, '给三个具体的候选当选项')}。")


_SLOT_WORDS = {
    "platform": ("平台", "画幅", "横屏", "竖屏"), "duration": ("时长", "多长", "几分钟"), "audience": ("观众", "给谁看", "受众"),
    "tone": ("调性", "感觉", "语气"), "visual": ("画面", "引擎", "素材风格"), "voice": ("声音", "配音", "数字人"),
    "kind": ("类型",), "topic": ("主题", "选题"), "source": ("稿子", "口播稿"), "hook": ("开头",), "title_angle": ("标题",),
    "brand_theme": ("主色", "颜色", "配色"), "brand_identity": ("身份",), "brand_ending": ("片尾", "Slogan", "slogan"),
}


def _match_slot(text: str, stage: str) -> Optional[str]:
    """创作者说要改哪一项（「平台」「把时长改改」）：按项名和常见说法认。"""
    for slot, spec in SLOTS.items():
        if spec["stage"] != stage:
            continue
        words = (spec["label"], slot) + _SLOT_WORDS.get(slot, ())
        if any(w in text for w in words) or (len(text) >= 2 and text in spec["label"]):
            return slot
    found = detect(text)
    for slot in found:
        if SLOTS.get(slot, {}).get("stage") == stage:
            return slot
    return None


def _on_confirm(iv: Dict[str, Any], q: Dict[str, Any], opt: Optional[Dict[str, Any]], said: Optional[str]) -> str:
    stage = q["stage"]
    st = iv["stages"][stage]
    value = opt["value"] if opt else "custom"
    if value == "go":
        if stage == "plan":
            _save_brand(iv)
        st.update(status="confirmed", confirmed_at=int(time.time()), want_more=False)
        if stage == "brief":
            _save_slot_prefs(iv, "brief")
            st["brief"] = brief_summary(iv)
        if stage == "publish":
            _save_slot_prefs(iv, "publish")
        if stage == "review":
            iv["status"] = "done"
        return AFTER_CONFIRM.get((stage, "go"), "这一阶段定了。")
    if value == "change":
        cand = [s for s, spec in SLOTS.items() if spec["stage"] == stage and s in iv["slots"]]
        cand.sort(key=lambda s: 0 if iv["slots"][s].get("from") in ("preference", "recommended", "said") else 1)
        if len(cand) >= 3:
            _new_question(iv, stage, slot=None, kind="pick", text="改哪一项？", why="只改这一项，别的不动",
                          options=[(s, f"{SLOTS[s]['label']}（现在：{iv['slots'][s].get('label')}）") for s in cand[:3]],
                          recommend=None, custom="说别的项，比如「调性」", by="mediar")
        else:
            st["want_more"] = True
            return "创作者要改一项：问清改哪项、改成什么（用 ask 出题），改好后会再问一次确认。"
        return ""
    if value == "more":
        st["want_more"] = True
        return ("创作者想多聊几句：看他的话、稿子和素材，用 interview(action=\"ask\") 出 1–3 道你自己的题"
                "（比如立场、举什么例子、要不要露脸、哪些话不能说），每道三个具体选项，问完会再确认。")
    want = (CONFIRM[stage].get("followup") or {}).get(value) if opt else None
    if want:
        iv["slots"]["_" + stage + "_confirm"] = {"value": value, "from": "answer", "label": opt["label"], "followup": want, "stage": stage}
        iv["slots"].pop(want, None)
        return _followup_note(want)
    if not opt:
        hit = _match_slot(said or "", stage)
        if hit and stage in ("brief", "publish"):
            g = detect(said or "").get(hit)
            if g:
                _fill(iv, hit, g, src="answer", text=said)
            else:
                iv["slots"].pop(hit, None)
            return f"按创作者的话改了「{SLOTS[hit]['label']}」。"
        st["want_more"] = True
        return f"创作者说：「{said}」。按他的话调整（需要时用 ask 出题），调整完会再问一次确认。"
    return AFTER_CONFIRM.get((stage, value), "照创作者选的做，做完会再问一次。")


def ask(iv: Dict[str, Any], *, question: str, options: Any, recommended: Any = None, why: str = "",
        slot: Optional[str] = None, stage: Optional[str] = None, custom: str = "") -> Dict[str, Any]:
    """agent 自己出的题：照样一次一道、正好三个选项 + 自己说。"""
    text = str(question or "").strip()
    if not text:
        raise InterviewError("ask 要带 question：题目")
    if len(text) > 200:
        raise InterviewError("题目太长了（200 字以内），把背景放进 why")
    if not isinstance(options, list) or len(options) != 3:
        raise InterviewError("ask 的 options 要正好三个（第四个「其他：自己说」mediar 自动加），现在是 "
                             + (str(len(options)) if isinstance(options, list) else "不是列表"))
    opts: List[Opt] = []
    for i, o in enumerate(options):
        lab = (o.get("label") or o.get("text")) if isinstance(o, dict) else o
        lab = str(lab or "").strip()
        if not lab:
            raise InterviewError(f"第 {i + 1} 个选项是空的")
        if re.fullmatch(r"(其他|其它|自己说|都行|随便|你定|看情况)[:：]?.*", lab):
            raise InterviewError(f"选项「{lab}」不具体：三个选项都要是具体的做法，「自己说」mediar 会自动加在第四个")
        val = str(o.get("value") or "").strip() if isinstance(o, dict) else ""
        opts.append((val or lab, lab))   # 没给 value 记选项原话，不记成字母（字母换一道题就不知道是什么了）
    if len({lab for _v, lab in opts}) != 3:
        raise InterviewError("三个选项不能重复")
    rec = None
    if recommended not in (None, ""):
        r = str(recommended).strip().upper()
        if r in KEYS:
            rec = opts[KEYS.index(r)][0]
        elif r.isdigit() and 1 <= int(r) <= 3:
            rec = opts[int(r) - 1][0]
        else:
            rec = next((v for v, lab in opts if str(recommended) in (v, lab)), None)
    st_name = stage or iv.get("current_stage") or "brief"
    if st_name not in STAGES:
        raise InterviewError(f"没有这个阶段：{st_name!r}，可选 {', '.join(STAGES)}")
    if st_name != iv.get("current_stage"):
        open_stage(iv, st_name)
    if iv["stages"][st_name].get("status") == "confirmed":
        # 定下来以后又要问：这一阶段重新打开，答过的都留着，问完再确认一次
        iv["stages"][st_name]["status"] = "open"
        if st_name == "review":
            iv["status"] = "open"
    sl = str(slot).strip() if slot else None
    if sl and sl in SLOTS and SLOTS[sl]["stage"] != st_name:
        raise InterviewError(f"{sl} 是「{STAGES[SLOTS[sl]['stage']]['name']}」阶段的项")
    # 还没回答的确认题挪到这道题后面
    for q in iv.get("questions") or []:
        if q.get("stage") == st_name and q.get("kind") == "confirm" and not q.get("answer"):
            iv["questions"].remove(q)
            break
    _new_question(iv, st_name, slot=sl, text=text, why=str(why or ""), options=opts, recommend=rec,
                  custom=str(custom or ""), by="agent")
    iv["stages"][st_name]["want_more"] = False
    iv["stages"][st_name]["agent_turns"] = int(iv["stages"][st_name].get("agent_turns") or 0) + 1
    save(iv)
    return present(iv)


def use_recommended(iv: Dict[str, Any]) -> Dict[str, Any]:
    """创作者说「剩下的你按推荐来」：当前阶段没答的题按推荐项答上，直接到确认题（确认题还是要创作者自己点）。"""
    stage = iv.get("current_stage") or "brief"
    filled = []
    for _ in range(40):
        q = next_question(iv)
        if not q or q.get("kind") == "confirm":
            break
        rec = next((o for o in q["options"] if o.get("recommended")), None)
        if not rec:
            break
        q["answer"] = {"at": int(time.time()), "key": rec["key"], "value": rec["value"], "label": rec["label"], "text": None, "auto": True}
        _on_slot_answer(iv, q, rec, None, None)
        if q.get("slot") in (iv.get("slots") or {}):
            iv["slots"][q["slot"]]["from"] = "recommended"
        filled.append(rec["label"])
    save(iv)
    note = ("按推荐填了：" + "；".join(filled) + "。确认题还是要创作者自己选。") if filled else "没有可以按推荐填的题了。"
    return present(iv, note=note)


# ------------------------------------------------------------------ 定下来以后

# 证据 / 出镜两种交给 plan_video 按素材路由到逐词导演原语里合适的一种（不指定引擎）；只有「黑底舞台卡片」点名走引擎 S
ENGINE_OF_VISUAL = {"stage": "engine_s"}
PLATFORM_ARG = {"vertical": "douyin", "horizontal": "bilibili"}
RATIOS = {"vertical": ["9x16"], "horizontal": ["16x9"], "both": ["16x9", "9x16"]}


def brief_summary(iv: Dict[str, Any]) -> Dict[str, Any]:
    """开工前定下来的东西：给 plan_video 带的参数 + 写进 prompt 的一句话（只用来选风格，不上屏）。"""
    slots = iv.get("slots") or {}
    v = {k: (s.get("value") if isinstance(s, dict) else None) for k, s in slots.items()}
    out: Dict[str, Any] = {}
    if v.get("platform") in PLATFORM_ARG:
        out["platform"] = PLATFORM_ARG[v["platform"]]
    if v.get("platform") in RATIOS:
        out["ratios"] = RATIOS[v["platform"]]
    if v.get("visual") in ENGINE_OF_VISUAL:
        out["engine"] = ENGINE_OF_VISUAL[v["visual"]]
    if iv.get("duration_s"):
        out["duration_s"] = iv["duration_s"]
    parts = []
    for slot in ("topic_pick", "topic", "kind", "audience", "tone", "visual", "duration", "voice"):
        s = slots.get(slot)
        if isinstance(s, dict):
            lab = _shown(s)
            if lab and s.get("value") not in ("hot", "knowhow", "fanq"):
                parts.append(f"{SLOTS.get(slot, {}).get('label', '主题')}：{_short(lab, 40)}")
    skip = _followup_targets(iv)
    extra = [f"{_short(q['text'], 30)} → {_short(q['answer'].get('text') or q['answer'].get('label'), 40)}"
             for q in iv.get("questions") or []
             if q.get("by") == "agent" and q.get("stage") == "brief" and q.get("answer") and q.get("slot") not in skip]
    out["prompt_note"] = "；".join(parts + extra)
    return out


def _save_slot_prefs(iv: Dict[str, Any], stage: str) -> None:
    prefs = load_preferences()
    changed = False
    for slot, rec in (iv.get("slots") or {}).items():
        spec = SLOTS.get(slot) or {}
        if not (spec.get("pref") and spec["stage"] == stage and isinstance(rec, dict)):
            continue
        if rec.get("from") not in ("answer", "said", "recommended") or rec.get("value") == "custom" and not rec.get("text"):
            continue
        old = prefs["slots"].get(slot) or {}
        prefs["slots"][slot] = {"value": rec["value"], "label": rec.get("label"), "text": rec.get("text"),
                                "count": int(old.get("count") or 0) + 1 if old.get("value") == rec["value"] else 1,
                                "updated_at": int(time.time())}
        changed = True
    if changed:
        _save_preferences(prefs)


def _text_of(iv: Dict[str, Any], slot: str) -> Tuple[Optional[str], Dict[str, Any]]:
    rec = (iv.get("slots") or {}).get(slot) or {}
    fields = rec.get("fields") if isinstance(rec.get("fields"), dict) else {}
    return rec.get("text") or rec.get("label"), fields


def _save_brand(iv: Dict[str, Any]) -> None:
    """规划后这一段问到了品牌（主色、身份句、片尾），确认时存进品牌档案（和 configure_brand 存的是同一份）。"""
    slots = iv.get("slots") or {}
    if not any(k in slots for k in ("brand_theme", "brand_identity", "brand_ending")):
        return
    from studio import brand as studio_brand
    kw: Dict[str, Any] = {}
    th = slots.get("brand_theme")
    if th:
        f = th.get("fields") or {}
        if f.get("accent_hex"):
            kw["accent_hex"] = f["accent_hex"]
        else:
            kw["theme"] = f.get("theme") or th.get("value")
    ide = slots.get("brand_identity")
    if ide:
        val = ide.get("value")
        if val == "none":
            kw["use_identity_line"] = False
        elif val in ("own", "custom"):
            kw["identity_line"] = (ide.get("fields") or {}).get("identity_line") or ide.get("text")
        elif val == "draft":
            t, f = _text_of(iv, "brand_identity_text")
            kw["identity_line"] = f.get("identity_line") or t
    end = slots.get("brand_ending")
    if end:
        val = end.get("value")
        if val == "buttons":
            kw["channel_name"], kw["slogan"] = "", ""
        elif val in ("own", "custom", "draft"):
            if val == "draft":
                t, f = _text_of(iv, "brand_ending_text")
            else:
                t, f = end.get("text"), end.get("fields") or {}
            name, slogan = f.get("channel_name"), f.get("slogan")
            if not (name or slogan) and t:
                parts = [p.strip() for p in re.split(r"[｜|/·]", t, maxsplit=1)]
                name, slogan = (parts[0], parts[1]) if len(parts) == 2 else ("", parts[0])
            kw["channel_name"], kw["slogan"] = name or "", slogan or ""
    if "theme" not in kw and "accent_hex" not in kw:
        cur = studio_brand.load_brand_profile() or {}
        if not (cur.get("theme") or cur.get("accent_hex")):
            return
    studio_brand.save_brand_profile(**kw)


# ------------------------------------------------------------------ 给 agent 和界面看的

def _say(iv: Dict[str, Any], q: Dict[str, Any], n: int) -> str:
    st = STAGES[q["stage"]]
    lines = [f"【需求访谈 · {st['name']} · 第 {n} 问】{q['text']}"]
    if q.get("kind") == "confirm":
        summary = _ctx(iv, q["stage"]).get("summary")
        lines += [f"  · {s}" for s in (summary if isinstance(summary, list) else [summary] if summary else [])]
        lines += [f"  · {k['label']}：{k['value']}" + (f"（{k['from']}）" if k.get("from") else "") for k in known(iv, q["stage"])]
    for o in q["options"]:
        lines.append(f"{o['key']}. {o['label']}" + ("（推荐）" if o.get("recommended") else ""))
    lines.append(f"{CUSTOM_KEY}. {CUSTOM_LABEL}（{q.get('custom') or '直接说你的想法'}）")
    return "\n".join(lines)


_FROM = {"said": "你说的", "answer": "你选的", "preference": "上次的偏好", "recommended": "按推荐", "topic_card": "选题库里定的",
         "media": "看你给的素材"}


def _shown(rec: Dict[str, Any]) -> str:
    """一项定下来的东西给人看的说法：自己说的给原话，选的给选项。"""
    return _short(rec.get("text") if rec.get("value") == "custom" else (rec.get("label") or rec.get("text")), 40)


def _followup_targets(iv: Dict[str, Any]) -> set:
    return {r.get("followup") for r in (iv.get("slots") or {}).values() if isinstance(r, dict) and r.get("followup")}


def known(iv: Dict[str, Any], stage: str) -> List[Dict[str, str]]:
    out = []
    slots = iv.get("slots") or {}
    if stage == "brief" and "topic" not in slots and not iv.get("vague") and iv.get("request"):
        out.append({"slot": "topic", "label": "主题", "value": _short(iv["request"], 40), "from": "你说的"})
    for slot, spec in SLOTS.items():
        rec = slots.get(slot)
        if spec["stage"] == stage and isinstance(rec, dict):
            src = _FROM["topic_card"] if rec.get("from") == "topic_card" else (
                "你说的" if rec.get("value") == "custom" else _FROM.get(rec.get("from"), ""))
            value = _shown(rec)
            fu = slots.get(rec.get("followup") or "")
            if isinstance(fu, dict):
                value, src = _shown(fu), ("你说的" if fu.get("value") == "custom" else "你选的")
            out.append({"slot": slot, "label": spec["label"], "value": value, "from": src})
    skip = _followup_targets(iv)
    for q in iv.get("questions") or []:
        if q.get("slot") in skip:
            continue
        if q.get("stage") == stage and q.get("by") == "agent" and q.get("answer"):
            out.append({"slot": q.get("slot") or q["id"], "label": _short(q["text"], 16),
                        "value": _short(q["answer"].get("text") or q["answer"].get("label"), 40), "from": "你选的"})
    return out


NEXT_ASK = ("把这道题原样给创作者，一次只问这一道：宿主有提问工具（比如带选项的提问框）就用它，三个选项照抄、推荐项放第一个，"
            "第四个让创作者自己写；没有就把 say 原样发出去。不要替创作者选。"
            "拿到回答调 interview(action=\"answer\", interview_id=…, choice=\"A\"|\"B\"|\"C\")，自己说的用 choice=\"D\" + text=原话。"
            "内置题只是起点：看创作者的话、稿子、素材，觉得还有没问清又影响成片的（立场、举什么例子、哪些话不能说、要不要露脸），"
            "随时用 interview(action=\"ask\") 自己出题，同样三个具体选项。创作者说「剩下的你按推荐来」时调 action=\"use_recommended\"。")


def present(iv: Dict[str, Any], *, note: str = "") -> Dict[str, Any]:
    """当前该问什么：一道题（带 say 文字版）、或者等 agent 出题、或者这一阶段定了。"""
    stage = iv.get("current_stage") or "brief"
    st_meta = STAGES[stage]
    base: Dict[str, Any] = {
        "ok": True, "interview_id": iv["id"], "stage": stage, "stage_name": f"{st_meta['name']} · {st_meta['title']}",
        "stages": {s: ((iv.get("stages") or {}).get(s) or {}).get("status", "not_started") for s in STAGE_ORDER},
    }
    if note:
        base["note"] = note
    q = next_question(iv)
    save(iv)
    if q:
        n = sum(1 for x in iv.get("questions") or [] if x.get("stage") == stage and (x.get("answer") or x is q))
        left = sum(1 for slot, spec in SLOTS.items() if spec["stage"] == stage and slot not in iv["slots"]
                   and slot != q.get("slot") and _val(spec.get("applies", True), iv))
        base.update(
            question={"id": q["id"], "text": q["text"], "why": q.get("why", ""), "slot": q.get("slot"), "kind": q.get("kind"),
                      "by": q.get("by"), "options": [{k: o[k] for k in ("key", "label", "recommended")} for o in q["options"]],
                      "custom": {"key": CUSTOM_KEY, "label": CUSTOM_LABEL, "placeholder": q.get("custom") or "直接说你的想法"}},
            progress={"this_stage_asked": n, "left_at_least": left + (0 if q.get("kind") == "confirm" else 1)},
            known=known(iv, stage), say=_say(iv, q, n), next=NEXT_ASK,
        )
        return base
    want = _followup_waiting(iv, stage)
    st = (iv.get("stages") or {}).get(stage) or {}
    if want:
        base.update(awaiting_agent=True, followup_slot=want, next=_followup_note(want))
        return base
    if st.get("status") == "confirmed":
        base.update(stage_done=True, known=known(iv, stage),
                    next=note or AFTER_CONFIRM.get((stage, "go"), "这一阶段定了。"))
        if stage == "brief":
            base["brief"] = st.get("brief") or brief_summary(iv)
        return base
    base.update(awaiting_agent=True,
                next=note or "等你用 interview(action=\"ask\") 出题（三个具体选项），问完会再确认这一阶段。")
    return base


def gate_ok(iv: Optional[Dict[str, Any]], stage: str) -> bool:
    return not gates_enabled() or stage_confirmed(iv, stage)


def required_payload(iv: Dict[str, Any], stage: str, tool: str) -> Dict[str, Any]:
    """plan_video / 出片被拦下时的返回：码 + 给创作者的话 + 当前该问的那道题。"""
    st = STAGES[stage]
    what = "规划" if stage == "brief" else "出片"
    p = present(iv)
    msg = (f"[interview_required] {what}前先和你确认几件事（{st['name']} · {st['title']}），每次一道题，三个选项也可以自己说。"
           f" 下一步：把 interview.say 这道题问创作者，回答后调 interview(action=\"answer\", interview_id=\"{iv['id']}\", …)，"
           f"这一阶段确认了再调 {tool}（带上 interview_id）。")
    return {"ok": False, "code": "interview_required", "message": msg, "interview_id": iv["id"], "interview": p}
