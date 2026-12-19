#!/usr/bin/env python3
"""本机这一半的离线测试：逐词锚点、素材描述、证据取景、配音后重排时间。

不连网：测试用的视频、图片、字幕都现场用 ffmpeg 合成；只有「真口播分段的帧数」一项用仓库里评测包的口播视频（不在就 SKIP）。
没有 ffmpeg 时要用它的几项打印 SKIP。

    python3 -X utf8 -I scripts/ci/test_anchors_media.py
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
_HOME = tempfile.mkdtemp(prefix="mediar_home_")
os.environ["MEDIAR_HOME"] = _HOME

from studio import anchors, evidence_focus, ffmpeg_compat, media_profile  # noqa: E402

HAVE_FFMPEG = bool(shutil.which("ffmpeg")) and bool(shutil.which("ffprobe"))
RESULTS = []


def check(name, cond, detail=""):
    RESULTS.append((name, bool(cond), detail))
    print(("PASS " if cond else "FAIL ") + name + (f"  {detail}" if detail and not cond else ""))


def skip(name, why):
    RESULTS.append((name, True, "skip"))
    print(f"SKIP {name}（{why}）")


TEXT = "豆包直接推出了五百元的旗舰档位，千问也上线了十九元套餐。"


def _words(text, t0=1.0, per=0.2, gap=0.5):
    """一字一词的逐字时间；逗号、句号不出词，逗号后面停 gap 秒。"""
    out, t = [], t0
    for ch in text:
        if ch in "，。":
            t += gap
            continue
        out.append({"text": ch, "start": round(t, 3), "end": round(t + per, 3)})
        t += per
    return out


def test_char_table():
    words = _words(TEXT)
    tab = anchors.build_char_table(TEXT, words=words)
    check("逐词时间对上稿子", tab["source"] == "words" and tab["coverage"] > 0.99, str(tab.get("coverage")))
    c = TEXT.index("千问")
    check("「千问」落在逗号后的停顿之后", abs(tab["times"][c][0] - words[TEXT.replace("，", "").replace("。", "").index("千问")]["start"]) < 1e-6)
    comma = TEXT.index("，")
    a, b = tab["times"][comma]
    check("标点的时间夹在前后两个字之间", tab["times"][comma - 1][1] <= a <= b <= tab["times"][comma + 1][0] + 1e-9)

    # 转写把「五百」写成 500、还漏了几个字：别的字照样对得上
    asr = [w for w in _words(TEXT) if w["text"] not in "五百"]
    k = TEXT.index("五百")
    asr.insert(k, {"text": "500", "start": 1.0 + 0.2 * k, "end": 1.0 + 0.2 * (k + 2)})
    tab2 = anchors.build_char_table(TEXT, words=asr)
    check("转写写法不同也能对上", tab2["source"] == "words" and abs(tab2["times"][c][0] - tab["times"][c][0]) < 1e-6)
    lo, hi = tab2["times"][k][0], tab2["times"][k + 1][1]
    check("没对上的字插在前后之间", tab["times"][k - 1][1] - 1e-6 <= lo <= hi <= tab["times"][k + 2][0] + 1e-6, f"{lo}-{hi}")

    other = anchors.build_char_table(TEXT, words=_words("今天天气不错我们出去走走看看风景吧"))
    check("不是这段稿子的逐词时间不采用", other["source"] == "estimated")
    est = anchors.build_char_table(TEXT, t0=0.0, t1=10.0)
    check("没有逐词时间按字数摊", est["source"] == "estimated" and abs(est["times"][-1][1] - 10.0) < 1e-6)
    spans = [(0, comma + 1, 0.0, 4.0), (comma + 1, len(TEXT), 5.0, 9.0)]
    seg = anchors.build_char_table(TEXT, spans=spans)
    check("分段时间：第二段的字落在第二段里", seg["source"] == "segments" and 5.0 <= seg["times"][c][0] < 6.0, str(seg["times"][c]))


def test_resolve_anchors():
    tab = anchors.build_char_table(TEXT, words=_words(TEXT))
    c = TEXT.index("千问")
    scene = {
        "events": [
            {"t0": 9.0, "t1": 9.5, "anchor": {"t0": {"c": c, "edge": "s", "dt": -0.16}, "t1": {"c": len(TEXT) - 2, "edge": "e", "dt": 0.14}, "min_len": 1.2, "max_len": 8.0},
             "cards": [{"t0": 0.0, "anchor": {"t0": {"c": c, "edge": "s", "dt": 0.0}}}]},
            {"t0": 3.0, "t1": 4.0},
        ],
        "shots": [{"t0": 0.5, "anchor": {"t0": {"scene": "start", "dt": 0.0}}}, {"t0": 7.0, "anchor": {"t0": {"scene": "end", "dt": -1.0}}}],
    }
    n = anchors.resolve_anchors(scene, tab["times"], duration_s=12.0)
    ev = scene["events"][0]
    check("锚点换成念到那个字的时刻", n == 5 and abs(ev["t0"] - (tab["times"][c][0] - 0.16)) < 2e-3, f"n={n} t0={ev['t0']}")
    check("嵌套的卡片也跟着换", abs(ev["cards"][0]["t0"] - tab["times"][c][0]) < 2e-3)
    check("没带锚点的不动", scene["events"][1] == {"t0": 3.0, "t1": 4.0})
    check("跟场景首尾走的锚点", scene["shots"][0]["t0"] == 0.0 and scene["shots"][1]["t0"] == 11.0)
    short = {"t0": 0.0, "t1": 0.0, "anchor": {"t0": {"c": c, "edge": "s"}, "t1": {"c": c, "edge": "e"}, "min_len": 1.5}}
    anchors.resolve_anchors(short, tab["times"], duration_s=12.0)
    check("太短的拉到最短时长", abs((short["t1"] - short["t0"]) - 1.5) < 2e-3)
    check("has_anchors", anchors.has_anchors(scene) and not anchors.has_anchors({"events": [{"t0": 1}]}))


def _make_video(path: Path, w: int, h: int, dur: float = 1.2, rotate: int = 0) -> None:
    cmd = [
        "ffmpeg", "-v", "error", "-y",
        "-f", "lavfi", "-i", f"testsrc=size={w}x{h}:rate=25:duration={dur}",
        "-f", "lavfi", "-i", f"sine=frequency=440:duration={dur}",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
    ]
    if rotate:
        cmd += ["-metadata:s:v:0", f"rotate={rotate}"]
    ffmpeg_compat.run(ffmpeg_compat.fix(cmd + [str(path)]), check=True)


def test_media_profile(tmp: Path):
    if not HAVE_FFMPEG:
        return skip("素材描述", "没有 ffmpeg")
    wide, tall = tmp / "talk_wide.mp4", tmp / "talk_tall.mp4"
    _make_video(wide, 640, 360)
    _make_video(tall, 360, 640)
    pw, pt = media_profile.probe_media(wide), media_profile.probe_media(tall)
    check("横竖比例本机量", pw["ratio"] == "16x9" and pt["ratio"] == "9x16", f"{pw} {pt}")
    check("时长和有没有声音", 1.0 < pw["duration_s"] < 1.5 and pw["has_audio"] is True)

    words = _words(TEXT)
    (tmp / "talk_wide.words.json").write_text(json.dumps({"words": words}, ensure_ascii=False), encoding="utf-8")
    (tmp / "talk_tall.srt").write_text(
        "1\n00:00:01,000 --> 00:00:03,000\n豆包直接推出了\n五百元的旗舰档位\n\n2\n00:00:03,500 --> 00:00:05,000\n千问也上线了十九元套餐\n", encoding="utf-8")
    img = tmp / "page_shot.png"
    ffmpeg_compat.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=white:s=400x300", "-frames:v", "1", str(img)], check=True)

    d1 = media_profile.describe_media_inputs({"talking_head": str(wide), "evidence_images": [str(img)]})
    check("口播视频旁边的逐词文件自动用上", len(d1.get("words") or []) == len(words) and d1["talking_head"]["ratio"] == "16x9", str(d1.get("timing_notes")))
    check("证据图量了尺寸", d1["evidence_images"][0].get("w") == 400 and d1["evidence_images"][0].get("h") == 300, str(d1["evidence_images"]))
    d2 = media_profile.describe_media_inputs({"talking_head": str(tall)})
    segs = d2.get("srt_segments") or []
    check("字幕文件读成分段时间", len(segs) == 2 and segs[0]["text"] == "豆包直接推出了五百元的旗舰档位" and abs(segs[1]["start"] - 3.5) < 1e-6, str(segs))
    d3 = media_profile.describe_media_inputs({"talking_head": str(wide), "words": str(tmp / "talk_wide.words.json")})
    check("逐词时间可以给文件路径", len(d3.get("words") or []) == len(words))

    payload, handles = media_profile.to_handles(d1)
    blob = json.dumps(payload, ensure_ascii=False)
    check("发给云端的只有句柄，没有本机路径", str(tmp) not in blob and "media://" in blob and len(handles) == 2, blob[:200])
    check("句柄里留着文件名（对口播用）", "page_shot.png" in blob)
    plan = {"draft_spec": {"scenes": [{"props": {"src_media": payload["talking_head"]["path"], "events": [{"img": payload["evidence_images"][0]["img"]}]}}]}}
    back = media_profile.restore_handles(plan, handles)
    props = back["draft_spec"]["scenes"][0]["props"]
    check("规划结果里的句柄换回本机路径", props["src_media"] == str(wide) and props["events"][0]["img"] == str(img))


_FAKE_WHISPER = '''
import json, os
class _W:
    def __init__(self, text, start, end):
        self.word, self.start, self.end = text, start, end
class _S:
    def __init__(self, text, start, end, words):
        self.text, self.start, self.end, self.words = text, start, end, words
class WhisperModel:
    def __init__(self, path, **kw):
        pass
    def transcribe(self, audio, **kw):
        with open(os.environ["FAKE_ASR_LOG"], "a", encoding="utf-8") as f:
            f.write(json.dumps({"n": len(audio), "word_timestamps": kw.get("word_timestamps"), "language": kw.get("language")}) + "\\n")
        segs = []
        for row in json.loads(os.environ["FAKE_ASR_SEGMENTS"]):
            segs.append(_S(row["text"], row["start"], row["end"], [_W(*w) for w in row["words"]]))
        return iter(segs), None
'''


def test_transcribe(tmp: Path):
    """口播没有逐词时间也没有字幕：用本机语音识别（拆参考视频扩展）转写；假的识别器换掉 faster-whisper。"""
    if not HAVE_FFMPEG:
        return skip("本机转写口播", "没有 ffmpeg")
    if os.name == "nt":
        return skip("本机转写口播", "假的 Python 是 sh 脚本")
    from studio import transcribe as T

    clip = tmp / "talk_no_timing.mp4"
    _make_video(clip, 640, 360)
    keep = {k: os.environ.get(k) for k in ("MEDIAR_RESEARCH_PYTHON", "MEDIAR_WHISPER_MODEL", "MEDIAR_WORKSPACE",
                                           "FAKE_ASR_LOG", "FAKE_ASR_SEGMENTS")}
    try:
        os.environ["MEDIAR_WORKSPACE"] = str(tmp / "ws")
        os.environ.pop("MEDIAR_RESEARCH_PYTHON", None)
        d0 = media_profile.describe_media_inputs({"talking_head": str(clip)})
        asr0 = d0.get("timing_asr") or {}
        if asr0.get("code") == "missing":
            check("扩展没装时记下转不了、不抛错", not d0.get("words") and "转写不了" in "".join(d0.get("timing_notes") or []), str(d0.get("timing_notes")))
        else:   # 这台机器上本来就有能转写的 Python（开发机）：这一项不适用
            skip("扩展没装时记下转不了", f"本机有能转写的 Python：{asr0}")

        fake = tmp / "fake_site"
        (fake / "faster_whisper").mkdir(parents=True)
        (fake / "faster_whisper" / "__init__.py").write_text(_FAKE_WHISPER, encoding="utf-8")
        (fake / "PIL").mkdir(parents=True)
        (fake / "PIL" / "__init__.py").write_text("__version__ = '0.fake'\ndef __getattr__(_): return object()\n", encoding="utf-8")
        (fake / "numpy.py").write_text(
            "import array\n__version__ = '0.fake'\nint16 = 'h'\nfloat32 = 'f'\n"
            "class _Arr(list):\n"
            "    def astype(self, _): return self\n"
            "    def __truediv__(self, d): return _Arr(x / d for x in self)\n"
            "def frombuffer(raw, dtype=None):\n"
            "    a = array.array('h'); a.frombytes(raw); return _Arr(a)\n",
            encoding="utf-8",
        )
        py = tmp / "fake_python"
        py.write_text(f'#!/bin/sh\nPYTHONPATH="{fake}" exec "{sys.executable}" "$@"\n', encoding="utf-8")
        py.chmod(0o755)
        (tmp / "model").mkdir()
        log = tmp / "asr_log.jsonl"
        segs = [
            {"text": "豆包直接推出了五百元的旗舰档位", "start": 0.1, "end": 0.6,
             "words": [["豆包", 0.1, 0.2], ["直接", 0.2, 0.3], ["推出了", 0.3, 0.4], ["五百元的", 0.4, 0.5], ["旗舰档位", 0.5, 0.6]]},
            {"text": "千问也上线了十九元套餐", "start": 0.7, "end": 1.1,
             "words": [["千问", 0.7, 0.8], ["也上线了", 0.8, 0.9], ["十九元", 0.9, 1.0], ["套餐", 1.0, 1.1]]},
        ]
        os.environ.update({"MEDIAR_RESEARCH_PYTHON": str(py), "MEDIAR_WHISPER_MODEL": str(tmp / "model"),
                           "FAKE_ASR_LOG": str(log), "FAKE_ASR_SEGMENTS": json.dumps(segs, ensure_ascii=False)})
        d1 = media_profile.describe_media_inputs({"talking_head": str(clip)})
        calls = [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()] if log.is_file() else []
        check("没有时间文件时本机转写出逐词时间", len(d1.get("words") or []) == 9 and (d1.get("timing_asr") or {}).get("ok") is True,
              str(d1.get("timing_notes")))
        check("要的是逐词时间、按中文认", calls and calls[0]["word_timestamps"] is True and calls[0]["language"] == "zh", str(calls))
        check("转的是 16 kHz 的声音（1.2 秒约 19200 个采样）", calls and 18000 < calls[0]["n"] < 20500, str(calls))
        check("没给口播稿时转写的句子当稿子", [s["text"] for s in d1.get("srt_segments") or []] == [s["text"] for s in segs])
        cache = list((tmp / "ws" / "transcripts").glob("*.words.json"))
        check("转写结果缓存在工作区的 transcripts/，不写到素材旁边", len(cache) == 1 and not list(tmp.glob("talk_no_timing*.json")),
              str(cache))
        d2 = media_profile.describe_media_inputs({"talking_head": str(clip)}, script_given=True)
        calls2 = log.read_text(encoding="utf-8").splitlines()
        check("同一个文件第二次不重转", len(calls2) == 1 and (d2.get("timing_asr") or {}).get("cached") is True)
        check("给了口播稿时转写只当时间用，不当稿子", len(d2.get("words") or []) == 9 and not d2.get("srt_segments"))
        d3 = media_profile.describe_media_inputs({"talking_head": str(clip), "transcribe": False})
        check("transcribe=false 不转写", not d3.get("words") and not d3.get("timing_asr"))
        (tmp / "talk_no_timing.srt").write_text("1\n00:00:00,100 --> 00:00:01,000\n豆包直接推出了\n", encoding="utf-8")
        d4 = media_profile.describe_media_inputs({"talking_head": str(clip)})
        check("有字幕文件就不转写", d4.get("srt_segments") and not d4.get("timing_asr"))
        r = T.transcribe(tmp / "nope.wav", cache_dir=tmp / "c")
        check("文件不存在时报 no_audio", r == {"ok": False, "code": "no_audio", "reason": "文件不存在：nope.wav"}, str(r))
    finally:
        for k, v in keep.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def _make_page(path: Path) -> None:
    """一张「长网页」：左边导航栏、中间正文、右边目录栏，中间隔着空白。900x1500。"""
    boxes = []
    for k in range(40):   # 左边栏 20–150
        boxes.append(f"drawbox=x=20:y={60 + k * 34}:w=130:h=12:color=0x444444:t=fill")
    for k in range(60):   # 正文 220–660
        boxes.append(f"drawbox=x=220:y={50 + k * 23}:w={440 if k % 3 else 300}:h=10:color=0x222222:t=fill")
    for k in range(12):   # 右边栏 740–880
        boxes.append(f"drawbox=x=740:y={80 + k * 40}:w=140:h=10:color=0x666666:t=fill")
    ffmpeg_compat.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=white:s=900x1500", "-vf", ",".join(boxes), "-frames:v", "1", str(path)],
        check=True,
    )


def test_evidence_focus(tmp: Path):
    if not HAVE_FFMPEG:
        return skip("证据取景", "没有 ffmpeg")
    page = tmp / "long_page.png"
    _make_page(page)
    out = tmp / "focus"
    # 自动取景的门槛由规格给（focus.auto）；这里用的是测试自己的数，不是出片用的
    web = {"always_below": 0.5, "sidebar_below": 0.9}
    got = evidence_focus.focus_image(page, {"aspect": 1.0, "auto": web}, out)
    x, y, w, h = got["rect"]
    check("长网页自动去掉两边的栏", got["mode"] == "auto" and 150 < x <= 220 and 660 <= x + w < 740, str(got["rect"]))
    check("裁成证据窗的比例、从顶上取", abs(w / h - 1.0) < 0.01 and y < 60, str(got["rect"]))
    check("裁好的图另存、原图不动", Path(got["img"]).is_file() and Path(got["img"]) != page and evidence_focus.probe_size(page) == (900, 1500))
    check("裁出来的尺寸对", evidence_focus.probe_size(Path(got["img"])) == (w, h))

    chart = tmp / "wide_chart.png"
    ffmpeg_compat.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=white:s=800x500", "-vf", "drawbox=x=100:y=100:w=600:h=300:color=0x2255aa:t=fill", "-frames:v", "1", str(chart)], check=True)
    g2 = evidence_focus.focus_image(chart, {"aspect": 1.0, "auto": web}, out)
    check("横向的图表不裁，整张放", g2["mode"] == "as_is" and g2["rect"] is None and abs(g2["aspect"] - 1.6) < 0.01, str(g2))
    g3 = evidence_focus.focus_image(chart, {"aspect": 2.2, "auto": web}, out)
    check("比证据窗高一点的整图也不裁", g3["mode"] == "as_is", str(g3))
    g5 = evidence_focus.focus_image(page, {"aspect": 1.0}, out)
    check("规格没给自动取景的门槛就不自动裁", g5["mode"] == "as_is" and g5["rect"] is None and abs(g5["aspect"] - 0.6) < 0.01, str(g5))
    g6 = evidence_focus.focus_image(page, {"aspect": 1.0, "auto": {"always_below": 0.5}}, out)
    check("只给了「长到多少一定裁」：带边栏但没那么长的不裁", g6["mode"] == "as_is", str(g6))
    g7 = evidence_focus.focus_image(page, {"aspect": 1.0, "auto": {"always_below": 0.7}}, out)
    check("长过「一定裁」的门槛就裁", g7["mode"] == "auto" and g7["rect"] == got["rect"], str(g7))
    g8 = evidence_focus.focus_image(page, {"aspect": 1.0, "auto": {"always_below": "x", "sidebar_below": 7}}, out)
    check("门槛写得不对（不是 0–1 的数）当没给", g8["mode"] == "as_is", str(g8))

    g4 = evidence_focus.focus_image(page, {"aspect": 1.0, "crop": [20, 10, 50, 20]}, out)
    check("指定了区域就照裁", g4["mode"] == "crop" and g4["rect"] == [180, 150, 450, 300], str(g4))

    spec = {"scenes": [{"id": "s01", "props": {"events": [
        {"img": str(page), "focus": {"aspect": 1.0, "crop": [20, 10, 50, 20]},
         "highlights": [{"x": 30, "y": 15, "w": 20, "h": 5, "label": "这里"}, {"x": 90, "y": 90, "w": 5, "h": 5}]},
        {"img": str(chart), "focus": {"aspect": 1.0, "auto": web}},
        {"img": str(tmp / "missing.png"), "focus": {"aspect": 1.0, "auto": web}},
    ]}}]}
    notes = evidence_focus.apply_to_spec(spec, out)
    ev0, ev1, ev2 = spec["scenes"][0]["props"]["events"]
    hl = ev0["highlights"]
    check("高亮框换成裁好这张图上的位置", len(hl) == 1 and (hl[0]["x"], hl[0]["y"], hl[0]["w"], hl[0]["h"]) == (20.0, 25.0, 40.0, 25.0) and hl[0]["label"] == "这里", str(hl))
    check("规格里换成裁好的图并记下宽高比", ev0["img"] != str(page) and abs(ev0["img_aspect"] - 1.5) < 0.01 and ev0["focus"]["applied"] is True)
    check("不裁的图只记宽高比", ev1["img"] == str(chart) and abs(ev1["img_aspect"] - 1.6) < 0.01)
    check("找不到的图不动", "img_aspect" not in ev2 and len(notes) == 2, str(notes))
    check("高亮框落在裁掉的部分里：取景记录里说丢了几个", notes[0].get("highlights_dropped") == 1 and "highlights_dropped" not in notes[1], str(notes))
    again = evidence_focus.apply_to_spec(spec, out)
    check("处理过的不重复处理", again == [])


def test_director_glue(tmp: Path):
    from studio import director

    c = TEXT.index("千问")
    scene = {
        "id": "s01", "template_id": "FE_12_evidence_over_presenter", "duration_s": 8.0, "anchor_text": TEXT,
        "props": {"events": [{"t0": 4.0, "t1": 7.0, "anchor": {"t0": {"c": c, "edge": "s", "dt": -0.16}, "t1": {"c": len(TEXT) - 2, "edge": "e", "dt": 0.14}}}],
                  "shots": [{"t0": 0.0, "anchor": {"t0": {"scene": "start", "dt": 0.0}}}, {"t0": 4.0, "anchor": {"t0": {"c": c, "edge": "s", "dt": -0.16}}}]},
        "captions": [{"t0": 4.0, "t1": 7.0, "text": "千问也上线了十九元套餐", "anchor": {"t0": {"c": c, "edge": "s", "dt": -0.04}, "t1": {"c": len(TEXT) - 2, "edge": "e", "dt": 0.1}}}],
    }
    # 配音比预估慢：每个字 0.3 秒，整条配音从第 10 秒开始（场景在配音里的起点）
    words = [dict(w, start=w["start"] + 10.0, end=w["end"] + 10.0) for w in _words(TEXT, t0=0.5, per=0.3, gap=0.6)]
    tab = anchors.build_char_table(TEXT, words=_words(TEXT, t0=0.5, per=0.3, gap=0.6))
    got = director._retime_scene_to_words(scene, words, offset_s=10.0, duration_s=12.0)
    ev = scene["props"]["events"][0]
    check("配音后画面跟到念「千问」的时刻", got is not None and abs(ev["t0"] - (tab["times"][c][0] - 0.16)) < 2e-3, f"{got} {ev}")
    check("镜头切点和字幕一起跟", abs(scene["props"]["shots"][1]["t0"] - ev["t0"]) < 2e-3 and abs(scene["captions"][0]["t0"] - (tab["times"][c][0] - 0.04)) < 2e-3)
    plain = {"id": "s02", "template_id": "FE_12_evidence_over_presenter", "anchor_text": TEXT, "props": {"events": [{"t0": 1.0, "t1": 2.0}]}}
    check("没有锚点的场景交回按比例拉伸", director._retime_scene_to_words(plain, words, offset_s=10.0, duration_s=12.0) is None)
    wrong = json.loads(json.dumps(scene))
    check("逐词时间对不上稿子就不采用", director._retime_scene_to_words(wrong, _words("今天天气不错我们出去走走看看风景吧"), offset_s=0.0, duration_s=12.0) is None)

    # 跟练清单的子条目也有锚点：配音后跟到念到的时刻；没有逐词时间时按比例拉伸也要带着子条目
    cq = TEXT.index("千问")
    fit = {"id": "s03", "template_id": "FE_21_cinematic_vlog_coach", "duration_s": 8.0, "anchor_text": TEXT,
           "props": {"workout_steps": [{"t0": 0.0, "t1": 8.0, "anchor": {"t0": {"scene": "start", "dt": 0.0}, "t1": {"scene": "end", "dt": 0.0}},
                                        "title": "第一步", "tips": [{"text": "千问", "t0": 4.0, "anchor": {"t0": {"c": cq, "edge": "s", "dt": -0.16}}}]}]}}
    fit_got = director._retime_scene_to_words(fit, words, offset_s=10.0, duration_s=12.0)
    tip = fit["props"]["workout_steps"][0]["tips"][0]
    check("配音后清单子条目跟到念到那个词的时刻", fit_got is not None and abs(tip["t0"] - (tab["times"][cq][0] - 0.16)) < 2e-3, f"{fit_got} {tip}")
    fit2 = {"id": "s04", "template_id": "FE_21_cinematic_vlog_coach", "duration_s": 8.0,
            "props": {"workout_steps": [{"t0": 0.0, "t1": 8.0, "title": "第一步", "tips": [{"text": "千问", "t0": 4.0}, "背挺直"]}]}}
    director._rescale_hypit_scene_timings(fit2, 8.0, 12.0)
    check("没有逐词时间按比例拉伸：子条目的时间跟着拉，字符串子条目不动",
          abs(fit2["props"]["workout_steps"][0]["tips"][0]["t0"] - 6.0) < 1e-6 and fit2["props"]["workout_steps"][0]["tips"][1] == "背挺直",
          json.dumps(fit2, ensure_ascii=False))

    # 网页证据：点名了网址的事件只贴那个网址的截图
    import studio.research.web_evidence as we

    shots = {}

    def fake_capture(url, out_png, selector=None, highlight_text=None):
        Path(out_png).write_bytes(b"png")
        shots[url] = str(Path(out_png).resolve())
        return {"ok": True, "domain": url.split("/")[2]}

    real = we.capture_web_evidence
    we.capture_web_evidence = fake_capture
    try:
        spec = {"evidence_urls": ["https://a.example/pricing", "https://b.example/docs", "https://c.example/x"], "scenes": [{
            "template_id": "FE_12_evidence_over_presenter",
            "props": {"events": [
                {"type": "web_evidence_window", "img": "", "url": "https://b.example/docs"},
                {"type": "web_evidence_window", "img": ""},
                {"type": "web_evidence_window", "img": "", "url": "https://a.example/pricing"},
                {"type": "web_evidence_window", "img": "", "url": "https://nowhere.example/"},
                {"type": "keyword_pop", "text": "不是证据"},
            ]}}]}
        out_spec, meta = director._materialize_web_evidence(spec, tmp / "we")
    finally:
        we.capture_web_evidence = real
    evs = out_spec["scenes"][0]["props"]["events"]
    check("点名网址的事件贴自己的截图", evs[0]["img"] == shots["https://b.example/docs"] and evs[2]["img"] == shots["https://a.example/pricing"])
    check("没点名的空位用剩下的截图", evs[1]["img"] == shots["https://c.example/x"] and evs[1]["domain"] == "c.example")
    check("截不到的网址空着，不拿别的页面顶", evs[3]["img"] == "" and "img" not in evs[4])
    check("原规格不动", spec["scenes"][0]["props"]["events"][0]["img"] == "" and all(m.get("used") for m in meta))

    if not HAVE_FFMPEG:
        return skip("从口播视频取人声", "没有 ffmpeg")
    vid = tmp / "voice_src.mp4"
    _make_video(vid, 320, 180, dur=1.0)
    wav = director._voice_from_media(str(vid), tmp / "voice" / "v.wav")
    info = media_profile.probe_media(wav) if wav else {}
    check("口播视频里的人声取成 wav", wav is not None and 0.8 < float(info.get("duration_s") or 0) < 1.3, str(info))
    silent = tmp / "no_audio.mp4"
    ffmpeg_compat.run(ffmpeg_compat.fix(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=320x180:rate=25:duration=1", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(silent)]), check=True)
    check("没有声音的视频返回 None", director._voice_from_media(str(silent), tmp / "voice" / "n.wav") is None)
    check("文件不在返回 None", director._voice_from_media(str(tmp / "nope.mp4"), tmp / "voice" / "x.wav") is None)


def _mean_luma(video: Path, frame_n: int, rect: tuple) -> float:
    """成片第 frame_n 帧里一块区域的平均亮度（0–255）。"""
    x, y, w, h = rect
    res = ffmpeg_compat.run(
        ["ffmpeg", "-v", "error", "-i", str(video), "-vf", f"select='eq(n\\,{frame_n})',crop={w}:{h}:{x}:{y},scale=1:1:flags=area,format=gray",
         "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "gray", "-"],
        capture_output=True, check=True,
    )
    return float(res.stdout[0]) if res.stdout else -1.0


def test_vertical_shell_modes(tmp: Path):
    from studio.engines import footage_edit

    rows = footage_edit._fe13_mode_rows(
        [{"t0": 0.0, "t1": 0.749, "mode": "aroll_dock"}, {"t0": 0.749, "t1": 1.62, "mode": "viewport_pip"}, {"t0": 1.62, "t1": 2.4, "mode": "aroll_dock"}], 2.4, 30)
    check("竖屏外壳两种形态的分界落在帧上、首尾相接、帧数加起来是整段",
          [r["mode"] for r in rows] == ["aroll_dock", "viewport_pip", "aroll_dock"] and rows[0]["t0"] == 0.0
          and all(abs(a["t1"] - b["t0"]) < 1e-9 for a, b in zip(rows, rows[1:])) and sum(r["frames"] for r in rows) == 72
          and all(abs(r["t0"] * 30 - round(r["t0"] * 30)) < 1e-4 for r in rows), str(rows))
    one = footage_edit._fe13_mode_rows(None, 2.0, 30)
    gap = footage_edit._fe13_mode_rows([{"t0": 0.02, "t1": 1.0, "mode": "viewport_pip"}, {"t0": 1.03, "t1": 1.98, "mode": "viewport_pip"}], 2.0, 30)
    check("没给形态就是整段主讲全幅；不到两帧的缝并掉", [(r["mode"], r["frames"]) for r in one] == [("aroll_dock", 60)] and [(r["mode"], r["frames"]) for r in gap] == [("viewport_pip", 60)], f"{one} {gap}")

    if not HAVE_FFMPEG:
        return skip("竖屏外壳换形态的第一帧", "没有 ffmpeg")
    # 源片 25 帧 / 秒、成片 30 帧 / 秒：分段的起点落在源片两帧之间，叠上去的那路第一帧会晚到
    src = tmp / "presenter_25.mp4"
    ffmpeg_compat.run(ffmpeg_compat.fix(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=white:size=270x480:rate=25:duration=3",
                                         "-c:v", "libx264", "-pix_fmt", "yuv420p", str(src)]), check=True)
    work = tmp / "fe13_work"
    work.mkdir()
    sc = {"id": "s01", "duration_s": 2.4, "props": {"src_media": str(src), "mode_segments": [
        {"t0": 0.0, "t1": 0.749, "mode": "aroll_dock"}, {"t0": 0.749, "t1": 1.62, "mode": "viewport_pip"}, {"t0": 1.62, "t1": 2.4, "mode": "aroll_dock"}]}}
    out, props = footage_edit._render_fe_13_vertical_shell_presenter(sc, work, width=540, height=960, fps=30, grade_id="none")
    g = props["_shell_geom"]
    segs = props["_mode_segments"]
    n1, n2 = int(round(segs[1]["t0"] * 30)), int(round(segs[2]["t0"] * 30))
    d = g["pip_w"]
    inner = int(d * 0.3)
    pip = (g["pip_x"] + d // 2 - inner, g["pip_y"] + d // 2 - inner, 2 * inner, 2 * inner)       # 圆心附近
    corner = (g["pip_x"] + 1, g["pip_y"] + 1, max(2, d // 8), max(2, d // 8))                   # 外接方框的左上角，在圆外
    top = (8, 8, 524, 200)
    lum = {"前一帧上半": _mean_luma(out, n1 - 1, top), "小窗第一帧": _mean_luma(out, n1, pip), "小窗第一帧时上半": _mean_luma(out, n1, top),
           "小窗最后一帧": _mean_luma(out, n2 - 1, pip), "回到全幅第一帧上半": _mean_luma(out, n2, top), "小窗外接方框的角": _mean_luma(out, n1, corner)}
    check("换成证据视窗的第一帧小窗里就有主讲（不空一帧）", lum["小窗第一帧"] > 180 and lum["小窗第一帧时上半"] < 60 and lum["前一帧上半"] > 180, str(lum))
    check("换回主讲全幅的第一帧上面就有画面（不黑一帧）", lum["回到全幅第一帧上半"] > 180 and lum["小窗最后一帧"] > 180, str(lum))
    check("放证据时主讲是贴边的小圆窗（圆外是底色、不居中、不超过画面宽的两成）",
          g.get("pip_shape") == "circle" and lum["小窗外接方框的角"] < 60 and g["pip_x"] + d / 2 < 540 * 0.3 and d <= 540 * 0.2, f"{g} {lum}")
    work2 = tmp / "fe13_work_pip"
    work2.mkdir()
    sc2 = {"id": "s02", "duration_s": 1.0, "props": {"src_media": str(src), "shell_pip": {"x": 30, "y": 600, "d": 101},
                                                     "mode_segments": [{"t0": 0.0, "t1": 1.0, "mode": "viewport_pip"}]}}
    _, props2 = footage_edit._render_fe_13_vertical_shell_presenter(sc2, work2, width=540, height=960, fps=30, grade_id="none")
    g2 = props2["_shell_geom"]
    check("小圆窗的位置和直径照规格的 shell_pip（直径取偶数）", (g2["pip_x"], g2["pip_y"], g2["pip_w"], g2["pip_h"]) == (30, 600, 100, 100), str(g2))
    info = media_profile.probe_media(out)
    check("整段的帧数不多不少", abs(float(info.get("duration_s") or 0) - 2.4) < 0.02, str(info))


def _frame_count(video: Path) -> int:
    res = ffmpeg_compat.run(["ffprobe", "-v", "error", "-count_frames", "-select_streams", "v:0", "-show_entries", "stream=nb_read_frames",
                             "-of", "csv=p=0", str(video)], capture_output=True, text=True, check=True)
    return int((res.stdout.strip().split(",") or ["0"])[0] or 0)


def test_segments_cut_by_frames(tmp: Path):
    """一段段拼起来的画面，切点要落在计划的那一帧上。

    只按秒截（入点、时长都写到毫秒）时，入点和时长都不是整毫秒的段会多出一帧（从第 20 帧起、长 20 帧：
    0.6667 秒写成 0.667），拼起来以后后面每一段都晚一帧，口播的口型跟着漂。
    """
    from studio.engines import footage_edit

    shots = [
        {"t0": 0.0, "scale": 1.0},
        {"t0": 20 / 30, "scale": 1.2},
        {"t0": 40 / 30, "scale": 1.0, "layout": "pip", "pip": {"x": 20, "y": 150, "d": 100}, "backdrop": {"blur": 0, "dim": 0.3, "sat": 1.0}},
    ]
    dur = 64 / 30
    segs = footage_edit._fe12_segments({"shots": shots}, dur, 30)
    check("横屏口播的镜头表：每段记着自己的帧数，加起来是整段", [g["frames"] for g in segs] == [20, 20, 24] and bool(segs[2].get("pip")), str(segs))

    if not HAVE_FFMPEG:
        return skip("分段出片的切点落在计划的帧上", "没有 ffmpeg")
    white = tmp / "white_30.mp4"
    ffmpeg_compat.run(ffmpeg_compat.fix(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=white:size=480x270:rate=30:duration=3",
                                         "-c:v", "libx264", "-pix_fmt", "yuv420p", str(white)]), check=True)

    work = tmp / "fe12_work"
    work.mkdir()
    sc = {"id": "s01", "duration_s": dur, "props": {"src_media": str(white), "shots": shots}}
    out, props = footage_edit._render_fe_12_evidence_over_presenter(sc, work, width=480, height=270, fps=30, grade_id="none")
    mark = (props.get("_pip_segments") or [{}])[0]
    outside, inside = (240, 20, 200, 100), (mark.get("x", 0) + 30, mark.get("y", 0) + 30, 40, 40)
    lum = {"圆窗前一帧": _mean_luma(out, 39, outside), "圆窗第一帧": _mean_luma(out, 40, outside), "圆窗里": _mean_luma(out, 40, inside)}
    seg_counts = [_frame_count(f) for f in sorted((work / "s01_fe12").glob("seg_*.mp4"))]
    check("主讲缩成圆窗正好在计划的那一帧（前面的段不多出帧）",
          abs(float(mark.get("t0", -1)) - 40 / 30) < 1e-3 and lum["圆窗前一帧"] > 180 and lum["圆窗第一帧"] < 120 and lum["圆窗里"] > 180 and seg_counts == [20, 20, 24],
          f"{lum} 各段帧数 {seg_counts} {mark}")
    check("横屏口播整段的帧数不多不少", _frame_count(out) == 64, str(_frame_count(out)))

    # 合成的源片按秒截也不多帧；评测包里的真口播（带 B 帧）从第 182 帧起截 104 帧，按秒截会出 105 帧
    real = REPO / "work/research_10m_media/claude_eval_pack/3_talking_head_samples/talking_head_16x9_30s.mp4"
    if not real.is_file():
        return skip("真口播分段的帧数", f"没有 {real.name}")
    work_r = tmp / "fe12_real"
    work_r.mkdir()
    shots_r = [{"t0": 0.0, "scale": 1.0}, {"t0": 182 / 30, "scale": 1.15},
               {"t0": 286 / 30, "scale": 1.0, "layout": "pip", "pip": {"x": 20, "y": 150, "d": 100}, "backdrop": {"blur": 6, "dim": 0.5, "sat": 0.6}}]
    sc_r = {"id": "s03", "duration_s": 300 / 30, "props": {"src_media": str(real), "shots": shots_r}}
    footage_edit._render_fe_12_evidence_over_presenter(sc_r, work_r, width=320, height=180, fps=30, grade_id="none")
    counts_r = [_frame_count(f) for f in sorted((work_r / "s03_fe12").glob("seg_*.mp4"))]
    check("真口播分段：每段正好是计划的帧数（182 / 104 / 14）", counts_r == [182, 104, 14], str(counts_r))


def test_screen_zoom(tmp: Path):
    """录屏教程的放大：落点来自录屏里真在变的那一块，整页在变或没变就不放大，多个事件各放各的。"""
    from studio.engines import footage_edit, screen_focus

    if not HAVE_FFMPEG:
        return skip("录屏放大找落点", "没有 ffmpeg")
    w, h, cx, cy = 640, 360, 0.75, 0.30
    box = 96
    bx, by = int(w * cx - box / 2), int(h * cy - box / 2)
    # 深灰底，1–3.5 秒右上角一块在闪（像输入框里的光标和字），其余时间纹丝不动
    page = tmp / "screen_page.mp4"
    ffmpeg_compat.run(ffmpeg_compat.fix([
        "ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"color=c=0x202020:size={w}x{h}:rate=30:duration=5",
        "-vf", f"drawbox=x={bx}:y={by}:w={box}:h={box}:color=white:t=fill:enable='between(t,1,3.5)*lt(mod(t,0.3),0.15)'",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", str(page)]), check=True)
    hit = screen_focus.activity_focus(page, 0.8, 3.0, width=w, height=h)
    check("录屏里一小块在变：落点在那一块的中心", bool(hit) and abs(hit["x"] - cx) < 0.06 and abs(hit["y"] - cy) < 0.08, str(hit))
    check("录屏纹丝不动的一段：不给落点（不放大）", screen_focus.activity_focus(page, 3.8, 4.9, width=w, height=h) is None)

    flip = tmp / "screen_flip.mp4"
    ffmpeg_compat.run(ffmpeg_compat.fix([
        "ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"color=c=0x202020:size={w}x{h}:rate=30:duration=5",
        "-vf", "drawbox=x=0:y=0:w=640:h=360:color=white:t=fill:enable='gte(t,2)'",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", str(flip)]), check=True)
    check("整页换了：不给落点", screen_focus.activity_focus(flip, 1.0, 3.0, width=w, height=h) is None)

    events = [
        {"t0": 1.0, "t1": 2.4, "label": "输入关键词"},
        {"t0": 2.6, "t1": 3.4, "label": "点这里", "x": 0.2, "y": 0.6, "scale": 1.4},
        {"t0": 3.8, "t1": 4.8, "label": "没动的一句"},
    ]
    plan = footage_edit._plan_screen_zooms(page, events, 5.0, width=w, height=h)
    check("放大计划：没动的那句不放，放的各自带落点和倍率", len(plan) == 2 and events[2].get("zoomed") is None and events[0].get("zoomed") is True,
          json.dumps(plan, ensure_ascii=False))
    check("放大计划：自己带了位置的按它放，没带的按录屏找的落点放，两个之间留出缩回去的时间",
          abs(plan[1]["x"] - 0.2) < 1e-6 and plan[1]["scale"] == 1.4 and plan[0]["x"] > 0.6 and plan[0]["t1"] <= plan[1]["t0"] - 0.1 + 1e-9,
          json.dumps(plan, ensure_ascii=False))
    crowded = [{"t0": 1.0, "t1": 3.0, "x": 0.3, "y": 0.4}, {"t0": 1.5, "t1": 2.5, "x": 0.7, "y": 0.4}]
    plan2 = footage_edit._plan_screen_zooms(page, crowded, 5.0, width=w, height=h)
    check("放大计划：时间叠在一起的事件不叠加（前一个来不及放就让给后一个）",
          len(plan2) == 1 and abs(plan2[0]["x"] - 0.7) < 1e-6, json.dumps(plan2, ensure_ascii=False))

    sc = {"id": "z01", "duration_s": 5.0, "props": {"src_media": str(page), "zoom_events": [{"t0": 1.0, "t1": 3.0, "label": "输入关键词"}]}}
    work = tmp / "fe17_zoom"
    work.mkdir()
    out, props = footage_edit._render_fe_17_screen_demo_zoom(sc, work, width=w, height=h, fps=30, grade_id="none")
    ev0 = (props.get("zoom_events") or [{}])[0]
    base, zoomed_mean = _mean_luma(page, 46, (0, 0, w, h)), _mean_luma(out, 46, (0, 0, w, h))
    still = _mean_luma(out, 5, (0, 0, w, h)), _mean_luma(page, 5, (0, 0, w, h))
    # 闪的那块占画面 4%，放大 1.6 倍后占 10%：整幅的平均亮度从 41 升到 55 上下；放大前（第 5 帧）和原片一样
    check("录屏放大后：事件里写回倍率和落点，闪的那块变大，放大前后的画面不变",
          bool(ev0.get("zoomed")) and ev0.get("scale") == 1.6 and zoomed_mean - base > 8 and abs(still[0] - still[1]) < 1.5 and _frame_count(out) == 150,
          f"事件 {ev0} 放大 {zoomed_mean} 原片 {base} 放大前 {still} 帧数 {_frame_count(out)}")


def test_clip_black_guard(tmp: Path):
    """电影片段里片中的黑场：落进要用的那一段就把起点挪到黑场之后；挪不开（片子不够长）就不动。"""
    from studio.engines import clip_guard, footage_edit

    if not HAVE_FFMPEG:
        return skip("电影片段黑场", "没有 ffmpeg")
    w, h = 320, 180
    clip = tmp / "film_with_fade.mp4"
    # 3 秒黄 → 2 秒全黑（片中的淡出黑场）→ 6 秒绿，共 11 秒
    ffmpeg_compat.run(ffmpeg_compat.fix([
        "ffmpeg", "-v", "error", "-y",
        "-f", "lavfi", "-i", f"color=c=yellow:size={w}x{h}:rate=30:duration=3",
        "-f", "lavfi", "-i", f"color=c=black:size={w}x{h}:rate=30:duration=2",
        "-f", "lavfi", "-i", f"color=c=green:size={w}x{h}:rate=30:duration=6",
        "-filter_complex", "[0:v][1:v][2:v]concat=n=3:v=1:a=0[v]", "-map", "[v]",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", str(clip)]), check=True)
    runs = clip_guard.dark_runs(clip, 0.0, 11.0)
    check("找到片中的黑场（约 3–5 秒）", len(runs) == 1 and abs(runs[0][0] - 3.0) < 0.2 and abs(runs[0][1] - 5.0) < 0.2, str(runs))
    check("黑场之前的一段没有黑场", clip_guard.dark_runs(clip, 0.0, 2.8) == [])
    st, skipped = clip_guard.clean_window_start(clip, 0.0, 4.0)
    check("要用 0–4 秒碰到黑场：起点挪到黑场之后，新的这一段里没有黑场",
          st >= 5.0 and bool(skipped) and clip_guard.dark_runs(clip, st, st + 4.0) == [], f"{st} {skipped}")
    st2, sk2 = clip_guard.clean_window_start(clip, 0.0, 2.5)
    check("要用的一段不碰黑场：起点不动", st2 == 0.0 and sk2 == [], f"{st2} {sk2}")
    st3, sk3 = clip_guard.clean_window_start(clip, 0.0, 7.0)
    check("挪过黑场后片子不够长：起点不动（交给逐帧检查如实报）", st3 == 0.0 and sk3 == [], f"{st3} {sk3}")

    sc = {"id": "m01", "duration_s": 4.0, "props": {"clips": [str(clip)]}}
    work = tmp / "fe16_black"
    work.mkdir()
    out, props = footage_edit._render_fe_16_cinema_letterbox_commentary(sc, work, width=w, height=h, fps=30, grade_id="none")
    bar = int(round(h * 0.122 / 2) * 2)
    rect = (0, bar, w, h - 2 * bar)
    means = [_mean_luma(out, n, rect) for n in (3, 30, 60, 90, 117)]
    check("拉片画面：整段里没有黑帧，记下了挪过的黑场",
          min(means) > 30 and props.get("_clip_black_skipped") and _frame_count(out) == 120,
          f"亮度 {means} 帧数 {_frame_count(out)} {props.get('_clip_black_skipped')}")


def test_fe21_shot_plan(tmp: Path):
    """生活流实拍：按规格里的镜头表换镜头（换镜头的帧号 = 时间取整到帧，各段用哪条素材照表来），总帧数不变；没有镜头表仍等距轮着用。"""
    from studio.engines import footage_edit

    if not HAVE_FFMPEG:
        return skip("生活流镜头表", "没有 ffmpeg")
    w, h = 320, 180
    clips = []
    for name, color in (("a", "0xDCDCDC"), ("b", "0x707070"), ("c", "0x282828")):
        cp = tmp / f"life_{name}.mp4"
        ffmpeg_compat.run(ffmpeg_compat.fix([
            "ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"color=c={color}:size={w}x{h}:rate=30:duration=12",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", str(cp)]), check=True)
        clips.append(cp)
    rect = (0, 0, w, h)
    plan = [{"t0": 0.0, "clip": str(clips[1])}, {"t0": 2.4, "clip": str(clips[0])}, {"t0": 6.1, "clip": str(clips[2])}]
    sc = {"id": "l01", "duration_s": 9.0, "props": {"clips": [str(c) for c in clips], "shot_plan": plan}}
    work = tmp / "fe21_plan"
    work.mkdir()
    out, _props = footage_edit._render_fe_21_cinematic_vlog_coach(sc, work, width=w, height=h, fps=30, grade_id="none")
    lum = {n: _mean_luma(out, n, rect) for n in (10, 71, 72, 100, 182, 183, 260)}
    # 2.4 秒 = 第 72 帧，6.1 秒 = 第 183 帧：前一帧还是上一个镜头
    mid, bright, dark = (lambda v: 80 < v < 150), (lambda v: v > 200), (lambda v: v < 60)
    ok = (mid(lum[10]) and mid(lum[71]) and bright(lum[72]) and bright(lum[100]) and bright(lum[182]) and dark(lum[183]) and dark(lum[260]))
    check("镜头表：在 2.4 秒、6.1 秒的那一帧换镜头，各段用表里写的素材，总帧数 270",
          ok and _frame_count(out) == 270, f"亮度 {lum} 帧数 {_frame_count(out)}")
    sc2 = {"id": "l02", "duration_s": 9.0, "props": {"clips": [str(c) for c in clips]}}
    work2 = tmp / "fe21_even"
    work2.mkdir()
    out2, _p2 = footage_edit._render_fe_21_cinematic_vlog_coach(sc2, work2, width=w, height=h, fps=30, grade_id="none")
    check("没有镜头表（老规格）：照旧等距轮着用，总帧数不变", _frame_count(out2) == 270, f"帧数 {_frame_count(out2)}")
    rows = footage_edit._fe21_plan_rows({"shot_plan": [{"t0": 0.0, "clip": "/x/a.mp4"}, {"t0": 0.05, "clip": "/x/b.mp4"}, {"t0": 3.0, "clip": "/nowhere.mp4"}]},
                                        [(Path("/x/a.mp4"), 0.0), (Path("/x/b.mp4"), 0.0)], 6.0, 30)
    check("镜头表里挨得太近的一刀（不到 3 帧）不要；认不出的素材接着上一条往下轮", rows == [(0, 90), (1, 90)], str(rows))


def _box_clip(path: Path, w: int, h: int, x_expr: str, y_expr: str, box=(60, 100), dur: float = 4.0) -> None:
    """深灰底、一块白方块按表达式在动（overlay 逐帧求值；drawbox 的位置只算一次，不会动）。"""
    ffmpeg_compat.run(ffmpeg_compat.fix([
        "ffmpeg", "-v", "error", "-y", "-filter_complex",
        f"color=c=0x202020:s={w}x{h}:r=30:d={dur}[bg];color=c=white:s={box[0]}x{box[1]}:r=30:d={dur}[fg];"
        f"[bg][fg]overlay=x='{x_expr}':y='{y_expr}':eval=frame,format=yuv420p",
        "-t", str(dur), "-c:v", "libx264", "-pix_fmt", "yuv420p", str(path)]), check=True)


def test_subject_framing(tmp: Path):
    from studio import clip_focus
    from studio.engines import footage_edit
    d = tmp / "subject"
    d.mkdir()
    right, left, mid = d / "right.mp4", d / "left.mp4", d / "mid.mp4"
    _box_clip(right, 640, 360, "480+40*sin(t*3)", "120+30*cos(t*3)")
    _box_clip(left, 640, 360, "80+40*sin(t*3)", "120+30*cos(t*3)")
    _box_clip(mid, 640, 360, "290+40*sin(t*3)", "120+30*cos(t*3)")
    low = d / "low.mp4"
    _box_clip(low, 360, 640, "130+40*sin(t*3)", "420+30*cos(t*3)")
    pan = d / "pan.mp4"
    ffmpeg_compat.run(ffmpeg_compat.fix(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=1280x360:r=30:d=6",
                                         "-vf", "crop=640:360:'t*60':0,format=yuv420p", "-t", "4", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(pan)]), check=True)
    still = d / "still.png"
    ffmpeg_compat.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=640x360", "-frames:v", "1", str(still)], check=True)

    r = clip_focus.find_subject(right, start_s=0.0, dur_s=3.0, out_aspect=9 / 16)
    check("按主体取景：横屏素材放进竖屏，白块在右边动：找到右边（x 在 0.72–0.88）", bool(r and r["clear"] and r["axis"] == "x" and 0.72 <= r["x"] <= 0.88), str(r))
    r = clip_focus.find_subject(left, start_s=0.0, dur_s=3.0, out_aspect=9 / 16)
    check("按主体取景：白块在左边动：找到左边（x 在 0.1–0.25）", bool(r and r["clear"] and 0.1 <= r["x"] <= 0.25), str(r))
    r = clip_focus.find_subject(mid, start_s=0.0, dur_s=3.0, out_aspect=9 / 16)
    check("按主体取景：白块在正中动：取正中（没有为动而动）", bool(r and 0.45 <= r["x"] <= 0.55), str(r))
    r = clip_focus.find_subject(pan, start_s=0.0, dur_s=3.0, out_aspect=9 / 16)
    check("按主体取景：整幅画面都在平移（镜头在摇）：没把握，取正中", bool(r and not r["clear"] and r["x"] == 0.5), str(r))
    r = clip_focus.find_subject(low, start_s=0.0, dur_s=3.0, out_aspect=16 / 9)
    check("按主体取景：竖屏素材放进横屏，白块在下面动：沿竖向找到下面（y 在 0.6–0.85）", bool(r and r["clear"] and r["axis"] == "y" and 0.6 <= r["y"] <= 0.85), str(r))
    check("按主体取景：比例本来就一样不分析（None）", clip_focus.find_subject(right, start_s=0.0, dur_s=3.0, out_aspect=16 / 9) is None)
    check("按主体取景：静止的图片不猜主体（None）", clip_focus.find_subject(still, start_s=0.0, dur_s=3.0, out_aspect=9 / 16) is None)
    check("按主体取景：入点在素材中段时按那一段分析（超出素材尾部取不到画面时 None，不抛错）",
          clip_focus.find_subject(right, start_s=30.0, dur_s=3.0, out_aspect=9 / 16) is None)

    def luma(video: Path, n: int) -> float:
        return _mean_luma(video, n, (0, 0, 360, 640))

    for tag, src in (("left", left), ("right", right)):
        off, on = d / f"{tag}_off.mp4", d / f"{tag}_on.mp4"
        for out, sf in ((off, False), (on, True)):
            footage_edit._prepare_clean_clip(src, out, width=360, height=640, duration_s=3.0, start_s=0.0, fps=30, grade_id="none",
                                             push_pct_per_s=0.6, vignette=False, exact_frames=90, subject_framing=sf)
        lo = [luma(off, n) for n in (10, 45, 85)]
        ln = [luma(on, n) for n in (10, 45, 85)]
        check(f"按主体取景出片：白块在{'左' if tag == 'left' else '右'}边：开着时整段都看得到白块（含推到最后一帧），关着时被正中裁掉了",
              all(v >= 38.0 for v in ln) and all(v <= 34.0 for v in lo), f"开={ln} 关={lo}")
    keep = d / "mid_on.mp4"
    base = d / "mid_off.mp4"
    for out, sf in ((keep, True), (base, False)):
        footage_edit._prepare_clean_clip(mid, out, width=360, height=640, duration_s=3.0, start_s=0.0, fps=30, grade_id="none",
                                         push_pct_per_s=0.6, vignette=False, exact_frames=90, subject_framing=sf)
    check("按主体取景出片：主体本来就在正中时出片和关着时一样（没有把握的不动）",
          abs(luma(keep, 45) - luma(base, 45)) < 0.6 and _frame_count(keep) == _frame_count(base) == 90, f"{luma(keep, 45)} {luma(base, 45)}")


def test_loop_crossfade(tmp: Path):
    """素材比要用的这段短：从头再放时接缝叠化，不是硬跳；总帧数不变；够长的素材不动。"""
    from studio.engines import footage_edit

    if not HAVE_FFMPEG:
        return skip("素材循环接缝", "没有 ffmpeg")
    ramp = tmp / "ramp.mp4"  # 2 秒，亮度从 32 匀速升到 224：从头再放时硬接会在接缝那一帧跳 190 左右
    ffmpeg_compat.run(ffmpeg_compat.fix([
        "ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=black:s=160x90:r=30:d=2",
        "-vf", "geq=lum='32+192*T/2':cb=128:cr=128", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(ramp)]), check=True)

    def lumas(path: Path) -> List[int]:
        raw = subprocess.check_output(ffmpeg_compat.fix(["ffmpeg", "-v", "error", "-i", str(path), "-vf", "scale=1:1,format=gray", "-f", "rawvideo", "-"]))
        return list(raw)

    out = tmp / "loop_out.mp4"
    footage_edit._prepare_clean_clip(ramp, out, width=160, height=90, duration_s=5.0, fps=30, grade_id="none", push_pct_per_s=0.0, vignette=False)
    v = lumas(out)
    jump = max(abs(a - b) for a, b in zip(v, v[1:]))
    check("素材只有 2 秒、要放 5 秒：接缝处相邻两帧的亮度差 < 40（硬接是 190 左右），总帧数 150",
          len(v) == 150 and jump < 40, f"帧数 {len(v)} 最大相邻帧亮度差 {jump}")
    out2 = tmp / "loop_out2.mp4"
    footage_edit._prepare_clean_clip(ramp, out2, width=160, height=90, duration_s=1.5, fps=30, grade_id="none", push_pct_per_s=0.0, vignette=False)
    check("素材够长时不加工（不生成加长版）", len(lumas(out2)) == 45 and not (tmp / "loop_out2_looped.mp4").exists(), "")


def test_pip_head_framing(tmp: Path):
    """竖屏口播缩成小圆窗时圆窗里要是头：头在画面中段（近景自拍，头顶上面一大截墙）时，原来贴上面一段取，圆里只剩头顶。"""
    if not HAVE_FFMPEG:
        return skip("小圆窗按头顶取景", "没有 ffmpeg")
    from studio import clip_focus
    from studio.engines import footage_edit
    d = tmp / "pip_head"
    d.mkdir()
    low = d / "head_low.mp4"           # 「头」是一块白方块，在画面 44%–70% 高度上微微动，上面是不动的深灰墙
    _box_clip(low, 360, 640, "120+20*sin(t*3)", "290+12*cos(t*3)", box=(120, 160))
    pan = d / "pan_v.mp4"              # 整幅画面都在动（镜头在摇）：说明不了头在哪儿
    ffmpeg_compat.run(ffmpeg_compat.fix(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=360x1280:r=30:d=6",
                                         "-vf", "crop=360:640:0:'t*120',format=yuv420p", "-t", "4", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(pan)]), check=True)
    still = d / "still.png"
    ffmpeg_compat.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=gray:s=360x640", "-frames:v", "1", str(still)], check=True)

    w = 0.42
    r = clip_focus.head_window(low, win_frac=w)
    check("圆窗取景：头顶找在白块上沿附近（0.40–0.48），窗口中心让头顶贴着窗口上沿往下一点",
          bool(r and 0.40 <= r["head_top"] <= 0.48 and abs(r["y"] - (r["head_top"] - 0.06 * w + w / 2)) < 0.01), str(r))
    check("圆窗取景：整幅画面都在动时不猜（None）", clip_focus.head_window(pan, win_frac=w) is None)
    check("圆窗取景：静止的图片不猜（None）", clip_focus.head_window(still, win_frac=w) is None)

    def render(tag: str, shell_pip: dict):
        work = d / tag
        work.mkdir()
        sc = {"id": tag, "duration_s": 1.0, "props": {"src_media": str(low), "shell_pip": shell_pip,
                                                     "mode_segments": [{"t0": 0.0, "t1": 1.0, "mode": "viewport_pip"}]}}
        out, props = footage_edit._render_fe_13_vertical_shell_presenter(sc, work, width=540, height=960, fps=30, grade_id="none")
        g = props["_shell_geom"]
        c = (g["pip_x"] + g["pip_w"] // 2 - 8, g["pip_y"] + g["pip_h"] // 2 - 8, 16, 16)
        return g, _mean_luma(out, 15, c)

    g_auto, lum_auto = render("auto", {})
    check("圆窗取景出片：没给 focus_y 时按头顶取，圆心落在白块上", g_auto["pip_focus"]["from"] == "head" and lum_auto > 180, f"{g_auto} {lum_auto}")
    g_top, lum_top = render("spec_top", {"focus_y": 0.2})
    check("圆窗取景出片：规格给了 focus_y 照规格（取上面一段时圆心是墙）", g_top["pip_focus"] == {"y": 0.2, "from": "spec", "zoom": 1.35} and lum_top < 60,
          f"{g_top} {lum_top}")
    g_z, _ = render("zoom", {"zoom": 1.0})
    check("圆窗取景出片：规格的 zoom 照用（近景写 1.0，整个宽度进圆窗）", g_z["pip_focus"]["zoom"] == 1.0 and g_z["pip_focus"]["from"] == "head", str(g_z))


def test_vertical_shell_full_layout(tmp: Path):
    """竖屏口播主讲那一段默认铺满整个画面（底下不再空着一条深色区）；规格写 shell_layout="dock" 才是原来的上下分区。"""
    if not HAVE_FFMPEG:
        return skip("竖屏口播主讲铺满", "没有 ffmpeg")
    from studio.engines import footage_edit
    d = tmp / "fe13_layout"
    d.mkdir()
    src = d / "presenter_gray.mp4"     # 主讲画面是一整块中灰（亮度约 128），和底色 #111318 分得开
    ffmpeg_compat.run(ffmpeg_compat.fix(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=gray:size=270x480:rate=30:duration=2",
                                         "-c:v", "libx264", "-pix_fmt", "yuv420p", str(src)]), check=True)
    bottom = (8, 760, 524, 190)        # 540x960 成片里 79%–99% 高那一条（原来的卡片区）

    def render(tag: str, extra: dict):
        work = d / tag
        work.mkdir()
        sc = {"id": tag, "duration_s": 1.0, "props": {"src_media": str(src), **extra}}
        out, props = footage_edit._render_fe_13_vertical_shell_presenter(sc, work, width=540, height=960, fps=30, grade_id="none")
        return props["_shell_geom"], _mean_luma(out, 10, bottom)

    g_full, lum_full = render("full", {})
    check("竖屏口播默认主讲铺满：画面底下那一条也是主讲画面，卡片那一条的上沿记在 band_top（74%）",
          g_full["layout"] == "full" and g_full["aroll_h"] == 960 and g_full["band_top"] == 710 and 100 < lum_full < 160, f"{g_full} {lum_full}")
    g_dock, lum_dock = render("dock", {"shell_layout": "dock"})
    check("规格写 shell_layout=dock：照原来的上下分区，下面一条是深色底",
          g_dock["layout"] == "dock" and g_dock["aroll_h"] == 710 and g_dock["band_top"] == 710 and lum_dock < 40, f"{g_dock} {lum_dock}")


def test_audit_regressions(tmp: Path) -> None:
    """12-16 核心逻辑审核修过的几处：每一处一条，防止改回去。"""
    print("\n== 审核后的回归（本机这一半）==")
    from studio import director as D
    caps = [{"t0": 0.0, "t1": 2.4, "text": "一"}, {"t0": 2.0, "t1": 3.0, "text": "二"}, {"t0": 3.0, "t1": 4.0, "text": "三"}]
    D._unoverlap_captions(caps)
    check("字幕一次只亮一行：前一行的尾巴收到后一行出来为止", [c["t1"] for c in caps] == [2.0, 3.0, 4.0], str(caps))

    sc = {"props": {"boards": [{"t0": 2.0, "t1": 4.0, "lines": [{"t0": 2.5, "anchor": {"c": 3, "t0": 9.0}}]}],
                    "cutaways": [{"at_s": 1.0, "cut_times_s": [1.0, 2.0]}]},
          "captions": [{"t0": 0.0, "t1": 1.0}], "sfx_events": [{"at_s": 2.0}]}
    D._rescale_hypit_scene_timings(sc, 10.0, 20.0)
    ln = sc["props"]["boards"][0]["lines"][0]
    check("配音变长时按比例拉：嵌套的 t0 / t1 / at_s / *_times_s 都跟着拉，锚点不动",
          sc["props"]["boards"][0]["t1"] == 8.0 and ln["t0"] == 5.0 and ln["anchor"]["t0"] == 9.0
          and sc["props"]["cutaways"][0]["cut_times_s"] == [2.0, 4.0] and sc["captions"][0]["t1"] == 2.0 and sc["sfx_events"][0]["at_s"] == 4.0, str(sc))

    from studio.providers import tts as TTS
    words = [{"text": ch, "start": 0.2 * k, "end": 0.2 * k + 0.18} for k, ch in enumerate("第一段话第二段长一点的话")]
    ws, segs = TTS._split_words_to_segments(words, [{"id": "a", "text": "第一段话。"}, {"id": "b", "text": "第二段长一点的话！"}], 3.0)
    check("一条录音按各段稿子的字数分给各段（标点不算字）", [w["scene_id"] for w in ws] == ["a"] * 4 + ["b"] * 8
          and [s["id"] for s in segs] == ["a", "b"], str([(w["text"], w["scene_id"]) for w in ws]))

    f1 = tmp / "audit_handle.txt"
    f1.write_text("x", encoding="utf-8")
    conv, mp = media_profile.paths_to_handles({"a": str(f1), "b": [str(f1)], "c": "相对/路径.png", "d": "https://x.com/a.png"})
    check("发给云端前，本机文件的绝对路径换成句柄（同一个文件同一个句柄），相对路径和网址不动",
          str(f1) not in json.dumps(conv, ensure_ascii=False) and conv["a"] == conv["b"][0] and conv["c"] == "相对/路径.png"
          and conv["d"] == "https://x.com/a.png" and mp.get(conv["a"]) == str(f1), str(conv))

    from studio.engines import footage_edit as FE
    s38 = float(FE._seek(38 / 30, 30))
    check("入点 -ss 往前让四分之一帧（38/30 不能写成落在第 38 帧之后的 1.267）", 37.5 / 30 < s38 < 38 / 30, s38)
    real_has = ffmpeg_compat.has_filter
    try:
        ffmpeg_compat.has_filter = lambda name: False
        zp = ffmpeg_compat.push_zoom_filter(width=320, height=180, fps=30, frames=60, start_zoom="1.0", end_zoom="1.1")
    finally:
        ffmpeg_compat.has_filter = real_has
    check("推拉：没有 perspective（LGPL 版 ffmpeg）时用 zoompan，不用 GPL 滤镜", "zoompan" in zp and "perspective" not in zp, zp)

    from studio.research.rehook import offline_rehook_fallback
    subs = [{"start_s": float(i * 5), "text": "平铺直叙的一句"} for i in range(40)]
    rh = offline_rehook_fallback(subs, 200.0, start_s=100.0, end_s=130.0)
    check("中段钩子（本机免费档）：只看一段时，跨过这段的长空档也报，建议点落在这段里", bool(rh) and all(100.0 <= x["at_s"] <= 130.0 for x in rh), str([x.get("at_s") for x in rh]))

    from studio.engines.engine_a import _find_cue
    txt = "今天聊聊财报。毛利率75%，创了历史新高。"
    check("引擎 A：口播稿里带 % 的词，按念出来的字也找得到", _find_cue("今天聊聊财报毛利率75创了历史新高", "毛利率75%", 0) == 6
          and _find_cue(txt, "毛利率75%", 0) == txt.index("毛利率"))

    if not HAVE_FFMPEG:
        skip("推拉 / 定住最后一帧 / 竖拍旋转 / 片尾定格 / 亮度跳变序号", "没有 ffmpeg")
        return
    clip = tmp / "audit_src.mp4"
    ffmpeg_compat.run(ffmpeg_compat.fix(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=30:duration=2",
                                         "-c:v", "libx264", "-pix_fmt", "yuv420p", str(clip)]), check=True)
    src, st = FE._looped_source(clip, 0.0, 2.15, tmp, "audit_loop", 30)
    check("素材只比要用的短几帧：不做首尾叠化加长版，原样用、由调用方定住最后一帧", src == clip and st == 0.0, str(src))

    still = tmp / "audit_still.mp4"
    ffmpeg_compat.run(ffmpeg_compat.fix(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=0x406080:size=320x180:rate=30:duration=2",
                                         "-vf", "drawgrid=w=20:h=20:t=1:c=white", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(still)]), check=True)
    zf = ffmpeg_compat.push_zoom_filter(width=320, height=180, fps=30, frames=60, start_zoom="1.0", end_zoom="1.15")
    pushed = tmp / "audit_push.mp4"
    ffmpeg_compat.run(ffmpeg_compat.fix(["ffmpeg", "-v", "error", "-y", "-i", str(still), "-vf", zf, "-frames:v", "60",
                                         "-c:v", "libx264", "-pix_fmt", "yuv420p", str(pushed)]), check=True)

    def frame_bytes(path, t):
        return ffmpeg_compat.run(["ffmpeg", "-v", "error", "-ss", f"{t:.3f}", "-i", str(path), "-frames:v", "1", "-vf", "format=gray",
                                  "-f", "rawvideo", "-"], capture_output=True).stdout
    a0, a1 = frame_bytes(pushed, 0.0), frame_bytes(pushed, 1.8)
    diff = sum(abs(x - y) for x, y in zip(a0, a1)) / max(1, len(a0))
    check("推拉：静止的画面推出来以后首尾两帧不一样（真的在动）", len(a0) == 320 * 180 and diff > 2.0, f"{len(a0)} {diff:.2f}")

    rot = tmp / "audit_rot.mp4"
    flat = tmp / "audit_flat.mp4"
    ffmpeg_compat.run(ffmpeg_compat.fix(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=30:duration=1",
                                         "-c:v", "libx264", "-pix_fmt", "yuv420p", str(flat)]), check=True)
    ffmpeg_compat.run(["ffmpeg", "-v", "error", "-y", "-display_rotation", "-90", "-i", str(flat), "-c", "copy", str(rot)], check=True)
    from studio import clip_focus
    check("手机竖拍（存的是横的 + 旋转 90°）：量出来的宽高按竖的算", tuple(clip_focus.probe_size(rot) or ()) == (180, 320)
          and tuple(clip_focus.probe_size(flat) or ()) == (320, 180), f"{clip_focus.probe_size(rot)} {clip_focus.probe_size(flat)}")

    from studio.qa import aesthetic_review as AR
    tail = tmp / "audit_tail.mp4"
    ffmpeg_compat.run(ffmpeg_compat.fix(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=30:duration=1",
                                         "-vf", "tpad=stop_mode=clone:stop_duration=3", "-t", "4", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(tail)]), check=True)
    sr = AR._measure_static_ratio(tail)
    check("质检：一直定到片尾的那段定格也量进去（freezedetect 不报它的时长）", float(sr.get("max_freeze_s") or 0) >= 2.0, str(sr))

    lum = tmp / "audit_luma.mp4"
    ffmpeg_compat.run(ffmpeg_compat.fix(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=white:size=320x180:rate=30:duration=1",
                                         "-f", "lavfi", "-i", "color=c=black:size=320x180:rate=30:duration=1",
                                         "-filter_complex", "[0:v][1:v]concat=n=2:v=1:a=0[v]", "-map", "[v]",
                                         "-c:v", "libx264", "-pix_fmt", "yuv420p", str(lum)]), check=True)
    lm = AR._measure_scene_lumas(lum, [0.5, 30.0, 1.5])
    check("质检：中间有个取样点取不到时，亮度跳变报的还是原来的场景序号（S1→S3）", lm.get("jump_pairs") and lm["jump_pairs"][0][:2] == [1, 3], str(lm))
    renderer = REPO / "studio" / "core" / "scripts" / "chrome_html_renderer.mjs"
    src_js = renderer.read_text(encoding="utf-8")
    close_body = src_js[src_js.index("async close() {"):][:600]
    check("渲染器：关掉重开页面时把记下的视口和透明底也清掉（重试的那一页要重新设，不然底是白的）",
          all(k in close_body for k in ("this.curW = 0", "this.curH = 0", "this.curOmit = null")))
    node = shutil.which("node")
    if not node:
        skip("渲染器：RGB 截图转成 RGBA", "没有 node")
        return
    rgb_png = tmp / "audit_rgb.png"
    ffmpeg_compat.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=64x36", "-frames:v", "1", "-pix_fmt", "rgb24", str(rgb_png)], check=True)
    a = src_js.index("const CRC_TABLE")
    b = src_js.index("\n}\n", src_js.index("function pngToRgba(")) + 3
    harness = tmp / "audit_png.mjs"
    out_png = tmp / "audit_rgba.png"
    harness.write_text('import zlib from "node:zlib";\nimport fs from "node:fs";\n' + src_js[a:b]
                       + f'\nfs.writeFileSync({json.dumps(str(out_png))}, pngToRgba(fs.readFileSync({json.dumps(str(rgb_png))})));\n', encoding="utf-8")
    r = subprocess.run([node, str(harness)], capture_output=True, text=True)
    raw = out_png.read_bytes() if out_png.is_file() else b""

    def pixels(path, fmt):
        return ffmpeg_compat.run(["ffmpeg", "-v", "error", "-i", str(path), "-f", "rawvideo", "-pix_fmt", fmt, "-"], capture_output=True).stdout
    same = raw and pixels(out_png, "rgb24") == pixels(rgb_png, "rgb24")
    alpha = pixels(out_png, "rgba")[3::4] if raw else b""
    check("渲染器：Chrome 交的 RGB 截图转成 RGBA（颜色一样、全不透明），同一条管道里格式不变",
          r.returncode == 0 and len(raw) > 33 and raw[25] == 6 and same and alpha and set(alpha) == {255}, r.stderr[-300:])


def test_audit_regressions_batch2(tmp: Path) -> None:
    """12-16 核心逻辑审核（第二轮）：帧数取整、循环素材不再被冻住、字幕最短停留、锚点夹取、混音坏事件。"""
    print("\n== 审核后的回归（本机这一半，第二批）==")
    from studio import director as D
    from studio.audio import audio_mix
    from studio.engines import footage_edit as FE

    check("_n_frames 四舍五入 half-up（2.15*30=64.5→65，Python round 会给 64）", FE._n_frames(2.15, 30) == 65 and FE._n_frames(0.001, 30) == 1, f"{FE._n_frames(2.15, 30)} {FE._n_frames(0.001, 30)}")

    caps = [{"t0": 0.0, "t1": 1.0, "text": "一"}, {"t0": 1.0, "t1": 1.0, "text": "二"}, {"t0": 1.0, "t1": 1.5, "text": "三"}]
    D._unoverlap_captions(caps)
    check("字幕同一刻起来 / 零时长：每行至少停 0.08 秒，前一行收在后一行出来为止，时间不回退",
          all(c["t1"] - c["t0"] >= 0.08 - 1e-9 for c in caps) and all(c["t1"] <= n["t0"] + 1e-9 for c, n in zip(caps, caps[1:]))
          and all(c["t0"] <= c["t1"] for c in caps), str(caps))

    # 锚点夹取：max_len < min_len 时按 min_len 兜底；a0+max_len 超过片长时夹到 duration_s
    times = [(0.5 + 0.1 * k, 0.6 + 0.1 * k) for k in range(60)]
    n_wrap = {"t0": 0.0, "t1": 0.0, "anchor": {"t0": {"c": 5, "edge": "s"}, "t1": {"c": 6, "edge": "e"}, "min_len": 2.0, "max_len": 1.0}}
    anchors.resolve_anchors(n_wrap, times, duration_s=12.0)
    check("锚点：max_len 比 min_len 还小，按 min_len 算（不是先拉长再砍回 max_len）", abs((n_wrap["t1"] - n_wrap["t0"]) - 2.0) < 1e-3, str(n_wrap))
    n_tail = {"t0": 0.0, "t1": 0.0, "anchor": {"t0": {"c": 5, "edge": "s"}, "t1": {"c": 56, "edge": "e"}, "max_len": 3.0}}
    anchors.resolve_anchors(n_tail, times, duration_s=3.5)
    check("锚点：按 max_len 截断后不超过片长（1.0+3.0=4.0 夹到 3.5）", n_tail["t1"] <= 3.5 + 1e-6 and abs(n_tail["t1"] - 3.5) < 1e-6, str(n_tail))

    # 混音：坏事件（at_s 是 None / 字符串、事件本身是 None）不该让整条混音崩
    if not HAVE_FFMPEG:
        return skip("混音坏事件 / 精确帧数 / 循环素材不冻结", "没有 ffmpeg")
    mix_out = tmp / "audit_mix.wav"
    try:
        res = audio_mix.mix_studio_audio(
            mix_out, 1.0, bgm_mood="none", sfx_events=[{"at_s": None}, {"at_s": "abc"}, None, {"at_s": 0.4, "sfx": "pop_subtle"}],
            drop_events=[{"at_s": None}, {"at_s": 0.2, "dur_s": 0.2}], work_dir=tmp / "audit_mix_work",
        )
        ok_mix = mix_out.is_file() and mix_out.stat().st_size > 1000
    except Exception as e:  # noqa: BLE001
        ok_mix, res = False, repr(e)
    check("混音：at_s 是 None / 非数字 / 事件是 None 时跳过那条，其余照混", ok_mix, str(res)[:200])

    def n_frames(path: Path) -> int:
        out = subprocess.check_output(["ffprobe", "-v", "error", "-count_frames", "-select_streams", "v:0", "-show_entries",
                                       "stream=nb_read_frames", "-of", "csv=p=0", str(path)], text=True)
        return int(out.strip())

    src = tmp / "audit_b2_src.mp4"   # 2 秒，testsrc2，30 fps
    ffmpeg_compat.run(ffmpeg_compat.fix(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=30:duration=2",
                                         "-c:v", "libx264", "-pix_fmt", "yuv420p", str(src)]), check=True)
    clip437 = tmp / "audit_b2_437.mp4"
    FE._prepare_clean_clip(src, clip437, width=160, height=90, duration_s=4.37, fps=30, grade_id="none", push_pct_per_s=0.0, vignette=False)
    check("按秒截改成 -frames:v：4.37 秒 @30fps 正好 131 帧（-t 写 4.370 会给 132 帧）", n_frames(clip437) == 131, str(n_frames(clip437)))

    # 短素材（< 1.5 秒）以前放行回 -stream_loop 硬跳，现在也走叠化；段数不封顶，按需补齐
    short = tmp / "audit_b2_short.mp4"
    ffmpeg_compat.run(ffmpeg_compat.fix(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=30:duration=0.6",
                                         "-c:v", "libx264", "-pix_fmt", "yuv420p", str(short)]), check=True)
    lsrc, lstart = FE._looped_source(short, 0.0, 5.0, tmp, "audit_b2_shortloop", 30)
    looped_s = 0.0
    if lsrc != short:
        pr = subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(lsrc)], text=True)
        looped_s = float(pr.strip() or 0)
    check("0.6 秒的短素材要放 5 秒：做成叠化循环（不是放行给 -stream_loop），加长版够 5 秒", lsrc != short and looped_s >= 5.0, f"{lsrc} {looped_s:.2f}s")

    long_out = tmp / "audit_b2_long.mp4"
    feat = FE._prepare_clean_clip(short, long_out, width=160, height=90, duration_s=20.0, fps=30, grade_id="none", push_pct_per_s=0.0, vignette=False)
    # 段数上限 240 时 0.6 秒素材最多约 144 秒，20 秒要 200 段内；再要 200 秒（超过上限）时靠 -stream_loop 接上，后半不冻结
    nf_long = n_frames(long_out)
    check("循环加长后按帧数截：20 秒 @30fps 正好 600 帧（不冻结、不截短）", nf_long == 600, str(nf_long))

    # 已循环素材（_looped_source 产出的加长版）不再 hold_tail：_prepare_clean_clip 的 hold_tail 只看原素材差值
    longm = tmp / "audit_b2_short.mp4"
    big_out = tmp / "audit_b2_big.mp4"
    # 用一个小上限直接测 hold_tail 条件不成立的方法：_looped_source 返回新文件时 was_looped 为真
    tmp_src = tmp / "audit_b2_065.mp4"
    ffmpeg_compat.run(ffmpeg_compat.fix(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=30:duration=0.65",
                                         "-c:v", "libx264", "-pix_fmt", "yuv420p", str(tmp_src)]), check=True)
    # 0.65 秒差 0.25 秒以内 → 原素材直接定住最后一帧（hold_tail）；差得更远 → 走循环，不定住
    near_out = tmp / "audit_b2_near.mp4"
    FE._prepare_clean_clip(tmp_src, near_out, width=160, height=90, duration_s=0.8, fps=30, grade_id="none", push_pct_per_s=0.0, vignette=False)
    check("素材只差几帧（0.65→0.8 秒）：定住最后一帧补齐，正好 24 帧", n_frames(near_out) == 24, str(n_frames(near_out)))

    # P2 中文 OCR：runner 用 accurate + zh-Hans，纯中文台标/水印行不再被「至少三个拉丁字母」的过滤规则丢掉
    from studio.qa import visual_audit as VA
    check("OCR 可读性过滤：纯中文台标「央视财经 特别报道」、中文水印「光厂 VJSHI」、中文股票代码行都保留，乱码丢掉",
          VA._is_readable_ocr("央视财经 特别报道") and VA._is_readable_ocr("光厂 VJSHI 素材")
          and VA._is_readable_ocr("股票代码：603613") and VA._is_readable_ocr("CCTV-2 财经")
          and not VA._is_readable_ocr("Ã©Â\u00bf\ufffd") and not VA._is_readable_ocr("¥¥¥"), "")
    check("OCR Swift 源码：accurate 级别 + zh-Hans,en-US 语言列表（中文台标 / 水印才认得出来）",
          ".accurate" in VA._OCR_SWIFT_SRC and '"zh-Hans"' in VA._OCR_SWIFT_SRC and '"en-US"' in VA._OCR_SWIFT_SRC and "usesCPUOnly = true" in VA._OCR_SWIFT_SRC, "")

    # P4 指标快照：锚点字段数/覆盖率、字幕最短与重叠、镜头事件数、响度/削波、质检与版面告警
    snap = D._metrics_snapshot(
        {"tts_meta": {"retimed": {"s01": {"fields": 12, "coverage": 1.0}}},
         "scenes": [{"id": "s01", "captions": [{"t0": 0.0, "t1": 2.0}, {"t0": 2.1, "t1": 3.0}],
                     "props": {"events": [{"t0": 0.2}, {"t0": 3.0}]}}]},
        {"ok": True, "quality_score": {"score": 95, "grade": "S"}, "loudness": {"lufs": -15.3, "true_peak_db": -4.0, "lra": 1.1}, "fails": [], "warns": ["w"]},
        {"s01": [{"kind": "viewport_overflow"}]}, {"clipping": False}, 12.3,
    )
    check("metrics 快照：锚点 / 字幕 / 镜头 / 响度削波 / 质检等级 / 版面告警齐全且数值对",
          snap["anchors"]["fields"] == 12 and snap["captions"]["count"] == 2 and snap["captions"]["overlaps"] == 0
          and snap["captions"]["under_min_s"] == 0 and snap["shot_events"] == 2 and snap["loudness"]["clipping"] is False
          and snap["quality"]["grade"] == "S" and snap["layout"]["issues"] == 1 and snap["layout"]["kinds"] == {"viewport_overflow": 1},
          str(snap))


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="mediar_anchor_test_"))
    try:
        test_char_table()
        test_resolve_anchors()
        test_media_profile(tmp)
        test_transcribe(tmp)
        test_evidence_focus(tmp)
        test_director_glue(tmp)
        test_vertical_shell_modes(tmp)
        test_segments_cut_by_frames(tmp)
        test_screen_zoom(tmp)
        test_clip_black_guard(tmp)
        test_fe21_shot_plan(tmp)
        test_subject_framing(tmp)
        test_pip_head_framing(tmp)
        test_vertical_shell_full_layout(tmp)
        test_loop_crossfade(tmp)
        test_audit_regressions(tmp)
        test_audit_regressions_batch2(tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        shutil.rmtree(_HOME, ignore_errors=True)
    failed = [r for r in RESULTS if not r[1]]
    print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} 通过")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
