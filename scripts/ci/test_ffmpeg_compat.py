"""studio/ffmpeg_compat.py：LGPL 版 ffmpeg 也能出片，带 GPL 的 ffmpeg 上命令原样不动（开发文档 R-2、R-4 的准备，决策记录 #109）。

1. 带 libx264、eq 的 ffmpeg（开发机、CI 装的）：Studio 里各种写法的命令改写后只有第一项换成找到的 ffmpeg 路径，参数一个不差；
   起 node 时不给 MEDIAR_H264_ARGS。
2. eq 换成 format + lut：Studio 源码里用到的全部 eq × 7 种输入像素格式，输出和 eq 逐字节一样（要这个 ffmpeg 有 eq）。
3. 假装是 LGPL 版（往缓存里放探测结果）：libx264 换成能用的编码器、去掉 -crf / -preset，ProRes 那一路的 -profile:v 不动；
   -vf、-filter_complex 里的 eq 换掉，写成位置参数的、带表达式的不动；不是 ffmpeg 的命令不动；没有 H.264 编码器时报清楚的错。
4. 端到端（不在 Windows 上跑）：一个假的 LGPL ffmpeg（包一层真的：编码器表里没有 libx264、有 libopenh264，滤镜表里没有 eq；
   收到带 libx264 或 eq= 的命令就失败）由 MEDIAR_FFMPEG_BIN 指过去，跑 Studio 的调色铺底、逐词导演的口播原语 FE_12（eq + libx264）、
   有 Chrome 时连 HUD（node → chrome_html_renderer.mjs → ffmpeg）一起；出来的是 H.264，调色和真 ffmpeg 的结果对得上。
   假 ffmpeg 真编码时把 libopenh264 换回 libx264（容器里没有 OpenH264），这一步只在测试里。

    python3 -X utf8 -I scripts/ci/test_ffmpeg_compat.py
要 ffmpeg / ffprobe 在 PATH 上；没有就打印 SKIP、退出码 0。
"""
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

os.environ["MEDIAR_HOME"] = tempfile.mkdtemp(prefix="mediar_home_ffcompat_")
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from studio import ffmpeg_compat as fc  # noqa: E402

FAILS = []


def check(name, ok, detail=""):
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + ("" if ok else f"\n       {str(detail)[:1200]}"))
    if not ok:
        FAILS.append(name)


def studio_eq_graphs():
    """Studio 源码里写死的 eq（调色预设、引擎 1、以及外置旧版引擎 S 参考脚本的压暗）。"""
    found = set()
    for f in ("studio/color/presets.py", "studio/engines/footage_edit.py", "research_lab/legacy_engine_s/render_s.py"):
        p = ROOT / f
        if p.is_file():
            found |= set(re.findall(r"eq=[a-z]+=[-0-9.]+(?::[a-z]+=[-0-9.]+)*", p.read_text(encoding="utf-8")))
    return sorted(found) + ["eq=gamma=1.3:contrast=0.9", "eq=gamma=0.7:brightness=0.05:saturation=1.3",
                            "eq=contrast=-1.5:brightness=0.2", "eq=contrast=7.95:brightness=-0.3", "eq=saturation=3",
                            "eq=contrast=1.0"]


def raw_frames(vf, src_fmt):
    r = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=s=162x92:d=0.2:r=10",
                        "-vf", f"format={src_fmt},{vf}", "-f", "rawvideo", "-"], capture_output=True)
    return r.returncode, r.stdout, r.stderr[-300:]


def fake_lgpl_ffmpeg(d: Path, real: str, log: Path) -> Path:
    """一个假装是 LGPL 版的 ffmpeg（Python 脚本，包一层真的）。"""
    p = d / "ffmpeg"
    p.write_text(f"""#!{sys.executable} -I
import json, os, re, subprocess, sys
REAL, LOG = {real!r}, {str(log)!r}
a = sys.argv[1:]
if "-filters" in a or "-encoders" in a:
    r = subprocess.run([REAL, *a], capture_output=True, text=True)
    lines = r.stdout.splitlines()
    if "-filters" in a:
        lines = [l for l in lines if not (len(l.split()) > 1 and l.split()[1] in ("eq", "perspective"))]
    else:
        lines = [l for l in lines if "libx264" not in l] + [" V....D libopenh264          OpenH264 H.264 / AVC / MPEG-4 AVC / MPEG-4 part 10 (codec h264)"]
    sys.stdout.write("\\n".join(lines) + "\\n")
    sys.exit(r.returncode)
with open(LOG, "a", encoding="utf-8") as f:
    f.write(json.dumps(a, ensure_ascii=False) + "\\n")
bad = [x for x in a if x == "libx264" or re.search(r"(^|[,;\\]\\s])eq=", x)]
if bad:
    sys.stderr.write("假 LGPL ffmpeg：没有 libx264 / eq：" + repr(bad)[:200] + "\\n")
    sys.exit(9)
a = ["libx264" if x == "libopenh264" else x for x in a]
os.execv(REAL, [REAL, *a])
""", encoding="utf-8")
    p.chmod(0o755)
    return p


def probe(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=codec_name,width,height,nb_frames",
                        "-of", "json", str(path)], capture_output=True, text=True)
    try:
        return json.loads(r.stdout)["streams"][0]
    except (ValueError, KeyError, IndexError):
        return {}


def psnr(a, b):
    r = subprocess.run(["ffmpeg", "-hide_banner", "-i", str(a), "-i", str(b), "-lavfi", "psnr", "-f", "null", "-"],
                       capture_output=True, text=True)
    m = re.search(r"average:([0-9.]+|inf)", r.stderr)
    return float(m.group(1)) if m else 0.0


def find_chrome():
    if os.environ.get("MEDIAR_CHROME_BIN") or os.environ.get("CHROME_BIN"):
        return os.environ.get("MEDIAR_CHROME_BIN") or os.environ.get("CHROME_BIN")
    for c in sorted(Path("/opt/pw-browsers").glob("chromium-*/chrome-linux*/chrome")) if Path("/opt/pw-browsers").is_dir() else []:
        return str(c)
    return shutil.which("google-chrome") or shutil.which("chromium") or shutil.which("chromium-browser")


def main() -> int:
    raw = raw_ffmpeg_calls()
    check("0. studio/ 业务代码调 ffmpeg / ffprobe 都经 ffmpeg_compat", not raw, raw)
    if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
        print("SKIP：PATH 上没有 ffmpeg / ffprobe" + ("" if not FAILS else f"；{len(FAILS)} 项没过：{FAILS}"))
        return 1 if FAILS else 0
    real = shutil.which("ffmpeg")
    inf = fc.info(real)
    gpl = inf["x264_ok"] and inf["eq_ok"]
    print(f"这个 ffmpeg：{real}，H.264 用 {inf['h264_encoder']}，有 eq：{inf['eq_ok']}")

    # 1. 带 GPL 的 ffmpeg 上原样不动
    shapes = [
        ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-loop", "1", "-framerate", "30", "-i", "a.png", "-t", "3.000",
         "-vf", "scale=1080:1920,eq=contrast=1.06:brightness=0.02:saturation=0.88,vignette=angle=PI/3.4", "-an",
         "-c:v", "libx264", "-crf", "17", "-preset", "veryfast", "-pix_fmt", "yuv420p", "-colorspace", "bt709", "o.mp4"],
        ["ffmpeg", "-y", "-i", "a.mp4", "-i", "b.mp4", "-filter_complex", "[0:v]eq=saturation=0.55[a];[a][1:v]overlay[v]",
         "-map", "[v]", "-c:v", "libx264", "-crf", "17", "-preset", "veryfast", "o.mp4",
         "-map", "[v]", "-c:v", "prores_ks", "-profile:v", "4444", "-pix_fmt", "yuva444p10le", "o.mov"],
        ["ffmpeg", "-f", "concat", "-safe", "0", "-i", "l.txt", "-c", "copy", "o.mp4"],
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "a.mp4"],
    ]
    if gpl:
        same = all(fc.fix(c)[1:] == c[1:] and os.path.basename(fc.fix(c)[0]) == c[0] for c in shapes)
        check("1. 带 libx264、eq 的 ffmpeg：命令只换第一项（找到的路径），参数一个不差", same, [fc.fix(c) for c in shapes])
        env = fc.child_env({"PATH": os.environ.get("PATH", "")})
        check("1. 起 node 时给 MEDIAR_FFMPEG_BIN，不给 MEDIAR_H264_ARGS", env.get("MEDIAR_FFMPEG_BIN") == real and "MEDIAR_H264_ARGS" not in env,
              {k: v for k, v in env.items() if k.startswith("MEDIAR_")})
    else:
        print("（这个 ffmpeg 不是带 GPL 的，第 1、2 项跳过）")
    check("1. 不是 ffmpeg 的命令不动", fc.fix(["git", "status", "eq=contrast=2", "libx264"]) == ["git", "status", "eq=contrast=2", "libx264"])

    # 2. eq → format + lut 逐字节一样
    if inf["eq_ok"] and gpl:
        graphs, fmts, diff, errs = studio_eq_graphs(), ("yuv420p", "yuvj420p", "yuv420p10le", "rgb24", "yuva444p", "gray", "yuv422p"), [], []
        for g in graphs:
            rep = fc.rewrite_eq(g)
            if "eq=" in rep:
                errs.append(("没换掉", g, rep))
                continue
            for f in fmts:
                ra, a, ea = raw_frames(g, f)
                rb, b, eb = raw_frames(rep, f)
                if ra or rb:
                    errs.append((g, f, ea, eb))
                elif a != b:
                    diff.append((g, f))
        check(f"2. Studio 里用到的 {len(graphs)} 个 eq × {len(fmts)} 种像素格式：format + lut 和 eq 逐字节一样", not diff and not errs,
              {"不一样": diff[:10], "出错": errs[:5]})

    # 3. 假装是 LGPL 版
    fake = "/nonexistent/lgpl/ffmpeg"
    fc._info_cache[fake] = {"ffmpeg": fake, "filters": {"lut", "format"}, "h264_encoder": "libopenh264",
                            "h264_args": ["-c:v", "libopenh264", "-b:v", "8M"], "x264_ok": False, "eq_ok": False}
    out = fc.fix([fake] + shapes[0][1:])
    check("3. libx264 换成能用的编码器，-crf / -preset 去掉，-pix_fmt / -colorspace 留着",
          "libx264" not in out and "-crf" not in out and "-preset" not in out and out[out.index("-c:v") + 1] == "libopenh264"
          and "-b:v" in out and "-pix_fmt" in out and "-colorspace" in out, out)
    vf = out[out.index("-vf") + 1]
    check("3. -vf 里的 eq 换成 format + lut，前后的滤镜不动", "eq=" not in vf and vf.startswith("scale=1080:1920,format=pix_fmts=")
          and ",lut=c0=" in vf and vf.endswith(",vignette=angle=PI/3.4"), vf)
    out2 = fc.fix([fake] + shapes[1][1:])
    fcx = out2[out2.index("-filter_complex") + 1]
    check("3. -filter_complex 里的 eq 换掉；ProRes 那一路的 -profile:v 4444 不动",
          "eq=" not in fcx and fcx.startswith("[0:v]format=pix_fmts=") and fcx.endswith("[a];[a][1:v]overlay[v]")
          and out2[out2.index("-profile:v") + 1] == "4444" and "prores_ks" in out2, out2)
    keep = [fake, "-i", "a.mp4", "-vf", "eq=1.2:0.1,eq=contrast='1+t'", "-metadata", "title=eq=contrast=2", "o.mkv"]
    check("3. 位置参数、带表达式的 eq、不是滤镜选项后面的字不动", fc.fix(keep) == keep, fc.fix(keep))
    fc._info_cache[fake] = {**fc._info_cache[fake], "h264_encoder": None, "h264_args": []}
    try:
        fc.fix([fake] + shapes[0][1:])
        check("3. 没有可用的 H.264 编码器时报清楚的错", False, "没报错")
    except fc.FfmpegCompatError as e:
        check("3. 没有可用的 H.264 编码器时报清楚的错", "出不了 H.264" in str(e) and "MEDIAR_FFMPEG_BIN" in str(e), e)
    check("3. 没有可用的 H.264 编码器、命令里也没有 libx264 时照常（拼接、截图、ProRes）",
          fc.fix([fake, "-f", "concat", "-i", "l.txt", "-c", "copy", "o.mp4"])[1:] == ["-f", "concat", "-i", "l.txt", "-c", "copy", "o.mp4"])
    del fc._info_cache[fake]

    # 4. 端到端：假的 LGPL ffmpeg
    if platform.system() == "Windows":
        print("（Windows 上不跑端到端：假 ffmpeg 是 Python 脚本）")
    elif not gpl:
        print("（这个 ffmpeg 不是带 GPL 的，端到端跳过）")
    else:
        work = Path(tempfile.mkdtemp(prefix="mediar_ffcompat_"))
        try:
            run_e2e(work, real)
        finally:
            shutil.rmtree(work, ignore_errors=True)

    print("全部通过" if not FAILS else f"{len(FAILS)} 项没过：{FAILS}")
    return 1 if FAILS else 0


def run_e2e(work: Path, real: str):
    from studio.color.presets import prepare_graded_footage
    from studio.engines import footage_edit

    src = work / "src.mp4"
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=640x360:d=4:r=30",
                    "-f", "lavfi", "-i", "sine=f=440:d=4", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(src)],
                   check=True)
    # 真 ffmpeg 的结果（对照）
    ref = prepare_graded_footage(src, work / "ref.mp4", width=540, height=960, duration_s=2.0, grade_id="documentary_dark")

    # 逐词导演的口播原语 FE_12（主讲 A-roll 按镜头表切段、调色、拼接）：先用真 ffmpeg 规划好
    from studio.nl_compiler import plan_video_from_prompt
    plan = plan_video_from_prompt("讲一下这家公司今年的营收", platform="bilibili", script="今年营收九千六百亿。毛利率回到七成。",
                                  media_inputs={"talking_head": str(src), "transcribe": False})
    from studio.brain_client import normalize_spec
    norm = normalize_spec(plan["draft_spec"])
    sc = dict(norm["scenes"][0])
    sc["props"] = {**(sc.get("props") or {}), "grade": "documentary_dark"}

    bindir, log = work / "fakebin", work / "fake_calls.jsonl"
    bindir.mkdir()
    fake = fake_lgpl_ffmpeg(bindir, real, log)
    old = os.environ.get("MEDIAR_FFMPEG_BIN")
    os.environ["MEDIAR_FFMPEG_BIN"] = str(fake)
    try:
        lg = prepare_graded_footage(src, work / "lgpl.mp4", width=540, height=960, duration_s=2.0, grade_id="documentary_dark")
        st = probe(lg)
        check("4. 假 LGPL ffmpeg：调色铺底（eq + libx264 的写法）出得来，是 H.264", st.get("codec_name") == "h264" and st.get("width") == 540, st)
        p = psnr(ref, lg)
        check("4. 调色和真 ffmpeg 的 eq 对得上（编码参数不同，PSNR ≥ 40 dB）", p >= 40, p)

        base, _ = footage_edit._render_fe_12_evidence_over_presenter(sc, work, width=960, height=540, fps=30, grade_id="none")
        st = probe(base)
        check(f"4. 假 LGPL ffmpeg：{sc.get('template_id')}（主讲按镜头表切段、eq 调色 + 多段 libx264 + 拼接）出得来",
              st.get("codec_name") == "h264" and str(sc.get("template_id")).startswith("FE_12"), st)

        chrome = find_chrome()
        node = shutil.which("node")
        if chrome and node:
            os.environ.setdefault("MEDIAR_CHROME_BIN", chrome)
            clips = footage_edit.render_footage_edit_batch([{**sc, "id": "s2"}], {"color_grade": "documentary_dark"},
                                                           work / "batch", fps=30, concurrency=1)
            st = probe(clips[0])
            check("4. 假 LGPL ffmpeg：带 HUD 的整段（node → chrome_html_renderer.mjs → ffmpeg）出得来", st.get("codec_name") == "h264", st)
        else:
            print("（没有 Chrome 或 node，HUD 那一段跳过）")

        calls = [json.loads(ln) for ln in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []
        leaked = [c for c in calls if "libx264" in c or any(re.search(r"(^|[,;\]\s])eq=", x) for x in c)]
        check(f"4. 到假 ffmpeg 的 {len(calls)} 条命令里没有一条带 libx264 或 eq", calls and not leaked, leaked[:3])
        check("4. 每条编码命令用的是本平台 LGPL H.264 编码器（libopenh264 / h264_videotoolbox / h264_mf）",
              all(any(enc in c for enc in ("libopenh264", "h264_videotoolbox", "h264_mf"))
                  for c in calls if "-c:v" in c and "copy" not in c and "prores_ks" not in c and "png" not in c),
              [c for c in calls if "-c:v" in c][:3])
    finally:
        if old is None:
            os.environ.pop("MEDIAR_FFMPEG_BIN", None)
        else:
            os.environ["MEDIAR_FFMPEG_BIN"] = old


def raw_ffmpeg_calls():
    """找直接用 subprocess 起 ffmpeg / ffprobe 的地方（调用后 4 行内写着这两个名字）。"""
    out = []
    for f in sorted((ROOT / "studio").rglob("*.py")):
        rel = f.relative_to(ROOT).as_posix()
        if rel.startswith("studio/core/") or rel == "studio/ffmpeg_compat.py":
            continue
        lines = f.read_text(encoding="utf-8").splitlines()
        for i, ln in enumerate(lines):
            if re.search(r"subprocess\.(run|check_output|check_call|call|Popen)\(", ln) and \
                    re.search(r"[\"'](ffmpeg|ffprobe)[\"']", "\n".join(lines[i:i + 5])):
                out.append(f"{rel}:{i + 1}")
    return out


if __name__ == "__main__":
    sys.exit(main())
