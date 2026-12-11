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
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        shutil.rmtree(_HOME, ignore_errors=True)
    failed = [r for r in RESULTS if not r[1]]
    print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} 通过")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
