"""本机素材描述。

云端编导只需要知道每条素材「是什么」（比例、时长、文件名）和口播的逐字时间，不需要文件本身，也读不到
创作者的磁盘。所以 ``plan_video`` 之前先在本机把这些量好、读好写进 ``media_inputs``；连远端大脑时再把
本机路径换成只带文件名的句柄，拿到规格以后换回来。创作者的文件和目录结构都不出本机。
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from studio import ffmpeg_compat

VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".webm", ".m4v"}
AUDIO_EXTS = {".wav", ".mp3", ".m4a", ".aac", ".flac", ".ogg"}
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
HANDLE_PREFIX = "media://"

_VIDEO_ROLES = ("talking_head", "presenter_media", "a_roll", "screen_recording", "pip_media",
                "speaker_a_media", "speaker_b_media", "compare_media_a", "compare_media_b")
_VIDEO_LISTS = ("archival_clips", "movie_clips", "game_clips", "broll_clips", "footage_pool")
_IMAGE_LISTS = ("evidence_images", "screenshots", "charts")
_PATH_KEYS = ("path", "img", "media", "file", "src", "image")


def _is_url(s: str) -> bool:
    return s.strip().lower().startswith(("http://", "https://"))


def _local(p: Any) -> Optional[Path]:
    s = str(p or "").strip()
    if not s or _is_url(s) or s.startswith(HANDLE_PREFIX):
        return None
    return Path(s).expanduser()


def _rotation(vstream: Dict[str, Any]) -> int:
    """手机拍的竖屏视频常是横着存、带一个旋转标记：宽高要按转过以后的算。"""
    tags = vstream.get("tags") or {}
    cands = [tags.get("rotate")] + [sd.get("rotation") for sd in (vstream.get("side_data_list") or []) if isinstance(sd, dict)]
    for raw in cands:
        try:
            if raw is not None:
                return int(float(raw)) % 360
        except (TypeError, ValueError):
            continue
    return 0


def probe_media(path: Any) -> Dict[str, Any]:
    """量一条本机素材：视频给宽高、横竖、时长、有没有声音；音频给时长；图片给宽高。量不出来的字段不写。"""
    p = _local(path)
    if p is None or not p.is_file():
        return {}
    ext = p.suffix.lower()
    if ext not in VIDEO_EXTS | AUDIO_EXTS | IMAGE_EXTS:
        return {}
    try:
        r = ffmpeg_compat.run(
            ["ffprobe", "-v", "error", "-show_streams", "-show_entries", "format=duration", "-of", "json", str(p)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20.0,
        )
        data = json.loads(r.stdout or "{}") if r.returncode == 0 else {}
    except Exception:
        return {}
    out: Dict[str, Any] = {}
    streams = data.get("streams") or []
    v = next((s for s in streams if s.get("codec_type") == "video"), None)
    if v and int(v.get("width") or 0) > 0 and int(v.get("height") or 0) > 0:
        w, h = int(v["width"]), int(v["height"])
        if _rotation(v) in (90, 270):
            w, h = h, w
        out["width"], out["height"] = w, h
        if ext in VIDEO_EXTS:
            out["ratio"] = "16x9" if w > h * 1.1 else "9x16"
    if ext in VIDEO_EXTS | AUDIO_EXTS:
        try:
            d = float((data.get("format") or {}).get("duration") or 0.0)
            if d > 0:
                out["duration_s"] = round(d, 3)
        except (TypeError, ValueError):
            pass
        out["has_audio"] = any(s.get("codec_type") == "audio" for s in streams)
    return out


RECORDING_KEYS = ("talking_head", "voiceover")


def recording_seconds(media_inputs: Any) -> Optional[float]:
    """录好的口播（主讲视频 / 配音）有多长：先量文件，量不出来用逐词时间里最后一个字的结束。

    没给录音、或者都量不出来返回 None。访谈用它把「时长」定成录音的长度（成片跟着录音走，不用再问）。
    """
    if not isinstance(media_inputs, dict):
        return None
    recs = [media_inputs.get(k) for k in RECORDING_KEYS if media_inputs.get(k) not in (None, "", [], {})]
    if not recs:
        return None
    for src in recs:
        d = probe_media(src).get("duration_s")
        if d:
            return float(d)
    words = load_words(media_inputs.get("words")) if media_inputs.get("words") else None
    ends = []
    for w in words or []:
        try:
            ends.append(float(w.get("end", w.get("t1", w.get("start", w.get("t0")))) or 0.0))
        except (TypeError, ValueError):
            continue
    return round(max(ends), 3) if ends and max(ends) > 0 else None


# ---------------------------------------------------------------------------
# 口播的时间：逐词 JSON、字幕文件
# ---------------------------------------------------------------------------
_CAPTION_TIME = None  # 惰性编译


def _read_text(p: Path) -> str:
    raw = p.read_bytes()
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def load_words(path: Any) -> Optional[List[Dict[str, Any]]]:
    """读一份逐词 / 逐字时间。认两种写法：直接是列表，或 ``{"words": […]}``（本机配音工具写的就是这种）。"""
    p = _local(path)
    if p is None or not p.is_file():
        return None
    try:
        doc = json.loads(_read_text(p))
    except (ValueError, OSError):
        return None
    words = doc.get("words") if isinstance(doc, dict) else doc
    if not isinstance(words, list):
        return None
    out = [w for w in words if isinstance(w, dict) and (w.get("text") or w.get("word")) is not None
           and (w.get("start", w.get("t0")) is not None)]
    return out or None


def load_captions(path: Any) -> Optional[List[Dict[str, Any]]]:
    """读 .srt / .vtt，返回 ``[{start, end, text}]``。"""
    global _CAPTION_TIME
    p = _local(path)
    if p is None or not p.is_file():
        return None
    import re

    if _CAPTION_TIME is None:
        stamp = r"(?:(\d{1,2}):)?(\d{1,2}):(\d{1,2})[.,](\d{1,3})"
        _CAPTION_TIME = re.compile(stamp + r"\s*-->\s*" + stamp)

    def sec(h: Optional[str], m: str, s_: str, ms: str) -> float:
        return round((int(h) if h else 0) * 3600 + int(m) * 60 + int(s_) + int(ms.ljust(3, "0")[:3]) / 1000.0, 3)

    lines = _read_text(p).replace("\r\n", "\n").replace("\r", "\n").split("\n")
    segs: List[Dict[str, Any]] = []
    i = 0
    while i < len(lines):
        m = _CAPTION_TIME.search(lines[i])
        i += 1
        if not m:
            continue
        buf: List[str] = []
        while i < len(lines) and lines[i].strip():
            buf.append(lines[i].strip())
            i += 1
        text = re.sub(r"<[^>]+>|\{[^}]+\}", "", "".join(buf) if all(_has_cjk(b) for b in buf) else " ".join(buf)).strip()
        start, end = sec(*m.groups()[:4]), sec(*m.groups()[4:])
        if text and end > start:
            segs.append({"start": start, "end": end, "text": text})
    return segs or None


def _has_cjk(s: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in s)


def _sidecars(media_path: Any) -> Dict[str, Path]:
    """素材旁边同名的时间文件：``x.wav.words.json`` / ``x.words.json`` / ``x.srt`` / ``x.vtt``。"""
    p = _local(media_path)
    found: Dict[str, Path] = {}
    if p is None:
        return found
    for cand in (Path(str(p) + ".words.json"), p.with_suffix(".words.json")):
        if cand.is_file():
            found["words"] = cand
            break
    for ext in (".srt", ".vtt"):
        if p.with_suffix(ext).is_file():
            found["captions"] = p.with_suffix(ext)
            break
    return found


def _path_of(item: Any) -> Any:
    if isinstance(item, dict):
        return next((item[k] for k in _PATH_KEYS if item.get(k)), None)
    return item


def _as_list(v: Any) -> List[Any]:
    """列表键只给了一条（一个路径、一个 {img, …}）时当成一条的列表，不按字符拆开。"""
    if isinstance(v, (str, os.PathLike, dict)):
        return [v]
    return list(v)


def _segments_have_time(segs: Any) -> bool:
    try:
        return sum(max(0.0, float(x.get("end") or 0) - float(x.get("start") or 0)) for x in segs if isinstance(x, dict)) > 0.05
    except (TypeError, ValueError, AttributeError):
        return False


def _attach_timing(out: Dict[str, Any], *, script_given: bool = False) -> None:
    """把口播的时间读进 ``words`` / ``srt_segments``：创作者给了文件路径就读那个，没给就看声音素材旁边有没有同名的；
    都没有时用本机语音识别转写（``studio/transcribe.py``，拆参考视频扩展）。

    转写出的字只当时间用：给了口播稿（``script_given``）时上屏的字还是稿子里的，没给稿子才用转写的句子当稿子。
    ``media_inputs.transcribe=false`` 不转写。转不了时在 ``timing_asr`` 里记原因（``code`` / ``reason``），云端据此提醒 agent。
    """
    notes: List[str] = []
    if isinstance(out.get("words"), (str, os.PathLike)):
        src = out.pop("words")
        got = load_words(src)
        if got:
            out["words"] = got
        else:
            notes.append(f"逐词时间文件读不出来：{Path(str(src)).name}")
    for key in ("srt", "srt_path", "captions", "subtitles"):
        if isinstance(out.get(key), (str, os.PathLike)):
            src = out.pop(key)
            got = load_captions(src)
            if got and not out.get("srt_segments"):
                out["srt_segments"] = got
            elif not got:
                notes.append(f"字幕文件读不出来：{Path(str(src)).name}")
    if not out.get("words") and not out.get("srt_segments"):
        # 声音是谁的就看谁旁边：单独的配音优先，没有才是口播视频自己的声音
        voice = _path_of(out.get("voiceover")) or next((_path_of(out[k]) for k in ("talking_head", "presenter_media", "a_roll") if out.get(k)), None)
        side = _sidecars(voice)
        if side.get("words"):
            got = load_words(side["words"])
            if got:
                out["words"] = got
                notes.append(f"用了声音旁边的逐词时间 {side['words'].name}")
        if not out.get("words") and side.get("captions"):
            got = load_captions(side["captions"])
            if got:
                out["srt_segments"] = got
                notes.append(f"用了声音旁边的字幕 {side['captions'].name}")
        voice_info = out.get("voiceover") if _path_of(out.get("voiceover")) else next(
            (out[k] for k in ("talking_head", "presenter_media", "a_roll") if out.get(k)), None)
        has_audio = not (isinstance(voice_info, dict) and voice_info.get("has_audio") is False)
        want = out.get("transcribe", True) is not False
        if voice and has_audio and want and not out.get("words") and not out.get("srt_segments"):
            from studio import transcribe as studio_transcribe
            r = studio_transcribe.transcribe(voice)
            if r.get("ok"):
                out["words"] = r["words"]
                if not script_given and r.get("segments"):
                    out["srt_segments"] = r["segments"]
                out["timing_asr"] = {"ok": True, "cached": bool(r.get("cached"))}
                notes.append(
                    f"口播没有逐词时间，用本机语音识别转写了 {Path(str(voice)).name}"
                    + ("（用的是上次转写的结果）" if r.get("cached") else "")
                    + ("：时间按转写的，上屏的字还是口播稿里的" if script_given else "：没有口播稿，上屏的字是转写出来的，要核对错字")
                )
            else:
                out["timing_asr"] = {"ok": False, "code": r.get("code"), "reason": r.get("reason")}
                notes.append(f"口播没有逐词时间，本机也转写不了：{r.get('reason')}")
    if notes:
        out["timing_notes"] = notes


def _describe(item: Any, *, path_key: str = "path") -> Any:
    """一条素材 → 带本机量出来的信息的描述。字符串变成字典；字典里创作者 / agent 写的字段原样留着。"""
    if isinstance(item, dict):
        d = dict(item)
        raw = next((d[k] for k in _PATH_KEYS if d.get(k)), None)
    else:
        d = {}
        raw = item
    p = _local(raw)
    if p is None:
        return item
    info = probe_media(p)
    if not d:
        d[path_key] = str(p)
    for k, v in info.items():
        if k == "has_audio":
            d.setdefault(k, v)
        elif k in ("width", "height"):
            d.setdefault("w" if k == "width" else "h", v)
        else:
            d.setdefault(k, v)
    return d


def describe_media_inputs(media_inputs: Any, *, script_given: bool = False) -> Any:
    """给 ``media_inputs`` 里的每条本机素材补上比例、时长、尺寸、口播的时间，并算出成片该跟哪条素材的比例。

    ``script_given``：这次规划有没有口播稿（见 :func:`_attach_timing`）。
    """
    if isinstance(media_inputs, (list, tuple)):
        # 只给了一串路径：每条量一下，是什么素材由云端按文件名和类型分；mediar 生成的示意图标上 kind，不当证据
        out_list = []
        for x in media_inputs:
            d = _describe(x, path_key="img" if str(_path_of(x) or "").lower().endswith(tuple(IMAGE_EXTS)) else "path")
            reg = _generated(d)
            out_list.append(_as_illustration(d, reg) if reg else d)
        return out_list
    if not isinstance(media_inputs, dict):
        return media_inputs
    out: Dict[str, Any] = dict(media_inputs)
    for key in _VIDEO_ROLES:
        if out.get(key):
            out[key] = _describe(out[key])
    if out.get("voiceover"):
        out["voiceover"] = _describe(out["voiceover"])
    for key in _VIDEO_LISTS:
        if out.get(key):
            out[key] = [_describe(x) for x in _as_list(out[key])]
    for key in _IMAGE_LISTS:
        if out.get(key):
            out[key] = [_describe(x, path_key="img") for x in _as_list(out[key])]
    if out.get("illustrations"):
        out["illustrations"] = [_describe(x, path_key="img") for x in _as_list(out["illustrations"])]
    if out.get("srt_segments") and not _segments_have_time(out["srt_segments"]):
        # 时间全是 0（老版本整理素材给的）：当成没有时间，让下面去读字幕文件或转写；文字还给云端当分句参考
        out["srt_segments_untimed"] = out.pop("srt_segments")
    _mark_illustrations(out)
    _attach_timing(out, script_given=script_given)
    if not out.get("primary_ratio"):
        for key in _VIDEO_ROLES:
            v = out.get(key)
            if isinstance(v, dict) and v.get("ratio"):
                out["primary_ratio"] = v["ratio"]
                break
        else:
            for key in _VIDEO_LISTS:
                first = (out.get(key) or [None])[0]
                if isinstance(first, dict) and first.get("ratio"):
                    out["primary_ratio"] = first["ratio"]
                    break
    return out


# ---------------------------------------------------------------------------
# 示意图（studio/illustrations.py 生成、登记的图）
# ---------------------------------------------------------------------------
def _generated(item: Any) -> Optional[Dict[str, Any]]:
    """这条素材是不是 mediar 生成的示意图（按文件的 sha256 查本机登记）。"""
    p = _local(_path_of(item))
    if p is None or p.suffix.lower() not in IMAGE_EXTS or not p.is_file():
        return None
    from studio import illustrations
    return illustrations.lookup(p)


def _as_illustration(item: Any, reg: Dict[str, Any], *, moved: bool = False) -> Dict[str, Any]:
    d = dict(item) if isinstance(item, dict) else {"img": str(item)}
    raw = next((d.pop(k) for k in _PATH_KEYS if d.get(k)), None)
    d["img"] = str(raw or reg.get("file") or "")
    for k in ("subject", "at", "nth", "layout"):
        if reg.get(k) and not d.get(k):
            d[k] = reg[k]
    d.update(kind="illustration", generated=True)
    if moved:
        d["moved_from_evidence"] = True
    return d


def _mark_illustrations(out: Dict[str, Any]) -> None:
    """示意图标上是不是 mediar 生成的（以本机登记为准，不信传进来的 generated）；被当成证据传进来的生成图挪回示意图。"""
    from studio import illustrations
    if not illustrations.registry():
        if out.get("illustrations"):
            out["illustrations"] = [dict(x, generated=False) if isinstance(x, dict) else x for x in out["illustrations"]]
        return
    ills: List[Any] = []
    for x in list(out.get("illustrations") or []):
        reg = _generated(x)
        if reg:
            ills.append(_as_illustration(x, reg))
        else:
            ills.append(dict(x, generated=False) if isinstance(x, dict) else x)
    for key in _IMAGE_LISTS:
        keep = []
        for x in list(out.get(key) or []):
            reg = _generated(x)
            if reg:
                ills.append(_as_illustration(x, reg, moved=True))
            else:
                keep.append(x)
        if key in out:
            out[key] = keep
    if ills or "illustrations" in out:
        out["illustrations"] = ills


# ---------------------------------------------------------------------------
# 远端模式：本机路径 ⇄ 句柄
# ---------------------------------------------------------------------------
def to_handles(media_inputs: Any) -> Tuple[Any, Dict[str, str]]:
    """把 ``media_inputs`` 里的本机路径换成 ``media://<序号>/<文件名>``，返回（换好的, 句柄 → 本机路径）。

    文件名留着是因为云端要拿它和口播对词（「doubao_pricing.png」对「豆包」）；目录不留。
    """
    mapping: Dict[str, str] = {}
    seen: Dict[str, str] = {}

    def handle(raw: Any) -> Any:
        p = _local(raw)
        if p is None:
            return raw
        key = str(p)
        if key not in seen:
            h = f"{HANDLE_PREFIX}{len(seen) + 1}/{p.name}"
            seen[key] = h
            mapping[h] = key
        return seen[key]

    def walk(node: Any, parent_key: str = "") -> Any:
        if isinstance(node, dict):
            return {k: (handle(v) if (k in _PATH_KEYS and isinstance(v, (str, os.PathLike))) else walk(v, k)) for k, v in node.items()}
        if isinstance(node, (list, tuple)):
            return [walk(x, parent_key) for x in node]
        if isinstance(node, (str, os.PathLike)) and parent_key in _VIDEO_ROLES + _VIDEO_LISTS + _IMAGE_LISTS + ("voiceover", "illustrations"):
            return handle(node)
        return node

    return walk(media_inputs), mapping


def restore_handles(node: Any, mapping: Dict[str, str]) -> Any:
    """把云端回来的规格 / 节拍表里的句柄换回本机路径。"""
    if not mapping:
        return node
    if isinstance(node, dict):
        # 键也可能是句柄（clip_about 这种按文件记的表）
        return {(mapping.get(k, k) if isinstance(k, str) and k.startswith(HANDLE_PREFIX) else k): restore_handles(v, mapping) for k, v in node.items()}
    if isinstance(node, list):
        return [restore_handles(x, mapping) for x in node]
    if isinstance(node, str) and node.startswith(HANDLE_PREFIX):
        return mapping.get(node, node)
    return node


def paths_to_handles(node: Any) -> Tuple[Any, Dict[str, str]]:
    """规格里凡是本机已有文件的绝对路径（值或键）都换成句柄：出片前发给云端整理规格时，目录结构不出本机。"""
    mapping: Dict[str, str] = {}
    seen: Dict[str, str] = {}

    def conv(v: str) -> str:
        if not v or len(v) > 4096 or v.startswith(HANDLE_PREFIX) or "://" in v:
            return v
        try:
            p = Path(v).expanduser()
            if not p.is_absolute() or not p.is_file():
                return v
        except (OSError, ValueError):
            return v
        key = str(p)
        if key not in seen:
            h = f"{HANDLE_PREFIX}{len(seen) + 1}/{p.name}"
            seen[key] = h
            mapping[h] = v
        return seen[key]

    def walk(n: Any) -> Any:
        if isinstance(n, dict):
            return {(conv(k) if isinstance(k, str) else k): walk(v) for k, v in n.items()}
        if isinstance(n, (list, tuple)):
            return [walk(x) for x in n]
        if isinstance(n, str):
            return conv(n)
        return n

    return walk(node), mapping


def asset_names(media_inputs: Any) -> List[str]:
    """``media_inputs`` 里证据图和示意图的文件名（给 agent 写 cues 时按名字引用）。"""
    names: List[str] = []
    if isinstance(media_inputs, dict):
        for key in _IMAGE_LISTS + ("illustrations",):
            for item in media_inputs.get(key) or []:
                raw = next((item[k] for k in _PATH_KEYS if isinstance(item, dict) and item.get(k)), item if not isinstance(item, dict) else None)
                if raw:
                    names.append(Path(str(raw)).name)
    return names
