#!/usr/bin/env python3
"""封成片（studio/director.py 的 _mux_final）：画面是拷贝流、带 B 帧，音频比画面短 16 ms 时，
画面一帧不能少（原来的 -shortest 会在音频结束处截，白板那条成片少了 4 帧）。"""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
os.environ["MEDIAR_HOME"] = tempfile.mkdtemp(prefix="mediar_home_")

from studio import ffmpeg_compat  # noqa: E402
from studio.director import _mux_final  # noqa: E402

fails = []


def check(name, ok, info=""):
    print(("PASS " if ok else "FAIL ") + name, "" if ok else info)
    if not ok:
        fails.append(name)


def probe(p):
    j = json.loads(subprocess.run(["ffprobe", "-v", "error", "-count_frames", "-show_entries", "stream=codec_type,nb_read_frames,duration",
                                   "-of", "json", str(p)], capture_output=True, text=True).stdout)
    v = [s for s in j["streams"] if s["codec_type"] == "video"][0]
    a = [s for s in j["streams"] if s["codec_type"] == "audio"][0]
    return int(v["nb_read_frames"]), float(v["duration"]), float(a["duration"])


tmp = Path(tempfile.mkdtemp())
FRAMES, FPS = 1003, 30
voice_s = 33.417  # 比 1003 帧（33.433 s）短 16 ms，和真实出片的情形一样
ffmpeg_compat.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=s=320x180:r={FPS}", "-frames:v", str(FRAMES),
                   "-c:v", "libx264", "-bf", "3", "-pix_fmt", "yuv420p", str(tmp / "v.mp4")], check=True)
ffmpeg_compat.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"sine=f=440:r=48000:d={voice_s}", "-ac", "1", str(tmp / "a.wav")], check=True)

_mux_final(tmp / "v.mp4", tmp / "a.wav", tmp / "out.mp4", FRAMES / FPS, FPS)
nf, vd, ad = probe(tmp / "out.mp4")
check("1 画面一帧不少", nf == FRAMES, (nf, FRAMES))
check("2 音画时长差不超过一帧加一个 AAC 包", abs(ad - vd) <= 1 / FPS + 1024 / 48000 + 1e-3, (vd, ad))

# 音频比画面长一大截时，只放到画面末尾
ffmpeg_compat.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=f=440:r=48000:d=40", "-ac", "1", str(tmp / "long.wav")], check=True)
_mux_final(tmp / "v.mp4", tmp / "long.wav", tmp / "out2.mp4", FRAMES / FPS, FPS)
nf2, vd2, ad2 = probe(tmp / "out2.mp4")
check("3 音频太长：画面不少、音频被拦在画面末尾后一帧内", nf2 == FRAMES and ad2 <= vd2 + 1 / FPS + 1024 / 48000 + 1e-3, (nf2, vd2, ad2))

print("\n失败 %d 项" % len(fails))
sys.exit(1 if fails else 0)
