"""R-4 的验收：逐词导演出两条样片，按需装的 Chrome（chrome-headless-shell）和系统 Chrome 渲的逐帧比。

同一台机器、同一份 ffmpeg，只换 Chrome，各渲一遍（规格走 plan_video，和 agent 实际走的一样）：
  presenter：横屏口播 + 证据图（FE_12，口播视频和证据图现场合成，证据窗、关键词、字幕都经 Chrome）
  roast：纯配音、没有素材，走对比屏的演播室大字板（FE_18，整屏都是 Chrome 画的）
按需装的那一份渲两遍、系统的渲一遍，用 ffmpeg 的 psnr 滤镜逐帧比：
  ① 按需装的渲两遍每帧 ≥ 50 dB（应当完全一样：它是我们发给创作者的那一份，必须稳定）；
  ② 和系统 Chrome 比，逐帧 PSNR 中位数 ≥ 36 dB，低于 35 dB 的帧不超过 2 帧且不超过 1%。
     12-03 容器里实测（两边都是 Chrome 158，当时还是四个老引擎）：完整版 Chrome（--headless=new）偶尔截到没合成完的画面
     （左上一块瓦片铺满全屏），同一份渲两遍时有时有有时没有，chrome-headless-shell 渲两遍都一样；两种 Chrome 光栅化略有不同，肉眼看不出。
最差那一帧左右拼一张图（左按需装的、右系统的）放进 --out，两条成片也拷过去。

CI（mediar-ffmpeg.yml，Windows、macOS）：
    python -X utf8 -I scripts/ci/engine_chrome_compare.py --pkg <mediar-ffmpeg 包> --manifest <清单> --out <目录>
  装上这个 LGPL ffmpeg，从清单里的官方地址装 node、chromium（负责人批过的，#114），系统 Chrome 按常见位置找（或 --system-chrome）。
容器里（两种 Chrome 都给路径，ffmpeg 用 PATH 上的）：
    python3 -X utf8 -I scripts/ci/engine_chrome_compare.py --managed-chrome <chrome> --system-chrome <chrome> --out <目录>
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

SYSTEM_CHROME = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/usr/bin/google-chrome", "/usr/bin/google-chrome-stable", "/usr/bin/chromium", "/usr/bin/chromium-browser",
]


SAMPLES = {
    "presenter": dict(prompt="讲一下这家公司今年的营收", platform="bilibili", title="营收翻倍",
                      script="今年营收九千六百亿，比去年多了六成。毛利率也回到了七成以上。"),
    "roast": dict(prompt="吐槽一下云盘涨价，毒舌一点", platform="bilibili",
                  script="云盘又涨价了。一年两百多，存的全是你舍不得删的截图。"),
}


def specs(media: Path):
    """两条样片的规格：走 plan_video（本机素材描述 + 大脑），和 agent 实际拿到的 draft_spec 一样。"""
    from studio.nl_compiler import plan_video_from_prompt
    out = {}
    for key, s in SAMPLES.items():
        mi = {"transcribe": False}
        if key == "presenter":
            mi.update(talking_head=str(media / "presenter.mp4"),
                      evidence_images=[{"img": str(media / "chart.png"), "about": "营收", "title": "营收对比"}])
        plan = plan_video_from_prompt(s["prompt"], platform=s["platform"], script=s["script"], title=s.get("title"), media_inputs=mi)
        out[key] = plan["draft_spec"]
    return out


CHILD = r"""
import json, sys
sys.path.insert(0, sys.argv[1])
from studio import runtime
from studio.director import create_video
d = runtime.runtime_doctor()
spec = json.loads(open(sys.argv[2], encoding="utf-8").read())
r = create_video(spec, sys.argv[3], concurrency=2)
print("RESULT " + json.dumps({"mp4": r.get("mp4"), "chrome": d["binaries"].get("chrome"), "sources": d["sources"],
                              "encoder": d.get("video_encoder", {}).get("encoder")}, ensure_ascii=False))
"""


def run(cmd, env=None, timeout=600):
    return subprocess.run([str(c) for c in cmd], env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)


def psnr_frames(ff, a: Path, b: Path, stats: Path):
    """逐帧 PSNR（两条都缩到同一尺寸、yuv420p）：返回 [(帧号, psnr_avg)]，inf 记 99。"""
    # stats_file 写相对文件名、cwd 设到它的目录：滤镜参数里的 Windows 盘符冒号要转义，相对名省掉这件事
    r = subprocess.run(
        [ff, "-hide_banner", "-v", "error", "-i", str(a), "-i", str(b), "-lavfi",
         f"[0:v]format=yuv420p,setpts=PTS-STARTPTS[x];[1:v]format=yuv420p,setpts=PTS-STARTPTS[y];[x][y]psnr=stats_file={stats.name}",
         "-f", "null", "-"], cwd=stats.parent, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600)
    out = []
    if r.returncode != 0 or not stats.is_file():
        return out, r.stderr[-800:]
    for line in stats.read_text(encoding="utf-8", errors="replace").splitlines():
        m, n = re.search(r"psnr_avg:(\S+)", line), re.search(r"n:(\d+)", line)
        if m and n:
            v = m.group(1)
            out.append((int(n.group(1)), 99.0 if v == "inf" else float(v)))
    return out, ""


def frame_count(fp, p: Path):
    r = run([fp, "-v", "error", "-count_frames", "-select_streams", "v:0", "-show_entries", "stream=nb_read_frames,width,height",
             "-of", "json", p], timeout=300)
    try:
        s = json.loads(r.stdout)["streams"][0]
        return int(s["nb_read_frames"]), (int(s["width"]), int(s["height"]))
    except (ValueError, KeyError, IndexError):
        return 0, (0, 0)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pkg", type=Path, help="mediar-ffmpeg 包（build.py ffmpeg 出的）；不给就用 PATH 上的 ffmpeg")
    ap.add_argument("--manifest", type=Path, help="带这个 ffmpeg 的组件清单（--manifest-out 出的）；装 node、chromium 也按它")
    ap.add_argument("--managed-chrome", type=Path, help="不装 chromium，直接用这个当「按需装的」那一份（容器里试）")
    ap.add_argument("--system-chrome", type=Path)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--min-psnr", type=float, default=35.0, help="和系统 Chrome 比，低于它的帧算「差得明显」（默认 35 dB）")
    ap.add_argument("--min-median", type=float, default=36.0, help="和系统 Chrome 比，逐帧 PSNR 的中位数不低于它（默认 36 dB）")
    ap.add_argument("--only", help="只跑这一个样片（presenter / roast）")
    a = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    out = a.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    checks = []

    def check(label, ok, detail=""):
        checks.append((label, bool(ok)))
        print(f"[{'PASS' if ok else 'FAIL'}] {label}" + (f"：{str(detail)[:1500]}" if detail and not ok else ""), flush=True)

    home = Path(tempfile.mkdtemp(prefix="mediar_r4_home_")).resolve()
    work = Path(tempfile.mkdtemp(prefix="mediar_r4_work_")).resolve()
    base_env = {k: v for k, v in os.environ.items() if not k.startswith(("MEDIAR_", "FFMPEG", "FFPROBE", "CHROME"))}
    base_env.update(MEDIAR_HOME=str(home), PYTHONIOENCODING="utf-8")
    if a.manifest:
        base_env["MEDIAR_COMPONENTS_MANIFEST"] = str(a.manifest.resolve())

    def mediar(*args, env=None, timeout=1800):
        p = run([sys.executable, "-X", "utf8", "-I", ROOT / "scripts" / "mediar.py", *args], env=env or base_env, timeout=timeout)
        return p.returncode, p.stdout + p.stderr

    try:
        if a.pkg:
            code, o = mediar("runtime", "install", "ffmpeg", "--from", a.pkg.resolve())
            check("装上 LGPL ffmpeg（--from）", code == 0, o)
        if not a.managed_chrome:
            for comp in ("node", "chromium"):
                t = time.time()
                code, o = mediar("runtime", "install", comp)
                check(f"从官方地址装 {comp}（{time.time() - t:.0f} 秒）", code == 0, o)
        code, o = mediar("doctor", "--json")
        d = json.loads(o[o.index("{"):])["runtime"]
        ff, fp = d["binaries"]["ffmpeg"], d["binaries"]["ffprobe"]
        managed = a.managed_chrome.resolve() if a.managed_chrome else Path((d["binaries"].get("chrome") or {}).get("path") or "")
        system = a.system_chrome or next((Path(p) for p in SYSTEM_CHROME if Path(p).is_file()), None)
        print(f"ffmpeg：{ff}（{d['sources']['ffmpeg']}，H.264 {d['video_encoder'].get('encoder')}）\n按需装的 Chrome：{managed}\n系统 Chrome：{system}")
        if not a.managed_chrome:
            check("doctor：chrome 来源是按需目录", d["sources"].get("chrome") == "managed" and managed.is_file(), d["sources"])
        if a.pkg:
            check("doctor：ffmpeg 是装上的 LGPL 版", d["sources"]["ffmpeg"] == "managed" and d["video_encoder"].get("gpl_free"), d["video_encoder"])
        if not (system and system.is_file() and managed.is_file() and ff):
            check("两种 Chrome 和 ffmpeg 都在", False, (managed, system, ff))
            return

        # 现场合成口播视频（带声音）和证据图，同一份给两边
        media = work / "media"
        media.mkdir()
        sys.path.insert(0, str(ROOT))
        os.environ.update(MEDIAR_HOME=str(home))
        if a.manifest:
            os.environ["MEDIAR_COMPONENTS_MANIFEST"] = str(a.manifest.resolve())
        from studio import ffmpeg_compat as fc
        for name, cmd in (
            ("presenter.mp4", ["-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30:duration=7", "-f", "lavfi", "-i", "sine=frequency=330:duration=7",
                               "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest"]),
            ("chart.png", ["-f", "lavfi", "-i", "color=c=white:s=1600x900", "-vf",
                           "drawbox=x=200:y=500:w=300:h=300:color=0x2255aa:t=fill,drawbox=x=700:y=200:w=300:h=600:color=0xdd5522:t=fill",
                           "-frames:v", "1"]),
        ):
            r = subprocess.run(fc.fix([ff, "-y", "-v", "error", *cmd, str(media / name)]),
                               capture_output=True, text=True, encoding="utf-8", errors="replace")
            if r.returncode != 0:
                check(f"合成素材 {name}", False, r.stderr[-400:])
                return
        child = work / "child.py"
        child.write_text(CHILD, encoding="utf-8")
        summary = {}
        for key, spec in specs(media).items():
            if a.only and key != a.only:
                continue
            sp = work / f"{key}.json"
            sp.write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
            res = {}
            # 按需装的渲两遍（看它自己稳不稳），系统的渲一遍（对照）
            for which, chrome in (("managed", managed), ("managed2", managed), ("system", system)):
                env = dict(base_env, MEDIAR_CHROME_BIN=str(chrome), MEDIAR_FFMPEG_BIN=ff, MEDIAR_FFPROBE_BIN=fp)
                t = time.time()
                p = run([sys.executable, "-X", "utf8", "-I", "-c", CHILD, ROOT, sp, work / f"{key}_{which}"], env=env, timeout=1800)
                line = next((l for l in p.stdout.splitlines() if l.startswith("RESULT ")), "")
                info = json.loads(line[7:]) if line else {}
                res[which] = dict(info, seconds=round(time.time() - t, 1))
                ok = p.returncode == 0 and info.get("mp4") and Path(info["mp4"]).is_file()
                used = (info.get("chrome") or {}).get("path") if isinstance(info.get("chrome"), dict) else info.get("chrome")
                label = {"managed": "按需装的", "managed2": "按需装的（第二遍）", "system": "系统"}[which]
                check(f"{key}：用{label} Chrome 渲出来（{res[which]['seconds']} 秒）",
                      ok and used and Path(used).resolve() == Path(chrome).resolve(), (p.returncode, used, (p.stdout + p.stderr)[-1500:]))
                if not ok:
                    break
            if len(res) < 3 or not all(Path(r.get("mp4") or "").is_file() for r in res.values()):
                continue
            ma, ma2, mb = (Path(res[w]["mp4"]) for w in ("managed", "managed2", "system"))
            (na, sa), (nb, sb) = frame_count(fp, ma), frame_count(fp, mb)
            check(f"{key}：两条帧数、尺寸一样（{na} 帧 {sa[0]}×{sa[1]}）", na == nb and sa == sb and na >= 150, (na, nb, sa, sb))

            same, err = psnr_frames(ff, ma, ma2, work / f"{key}_same.log")
            low_same = [n for n, v in same if v < 50]
            check(f"{key}：按需装的 Chrome 渲两遍，{sum(1 for _, v in same if v >= 99)}/{len(same)} 帧完全一样、每帧 ≥ 50 dB",
                  same and not low_same, err or low_same[:20])

            frames, err = psnr_frames(ff, ma, mb, work / f"{key}_psnr.log")
            if not frames:
                check(f"{key}：和系统 Chrome 逐帧比", False, err)
                continue
            vals = sorted(v for _, v in frames)
            median = vals[len(vals) // 2]
            bad = [(n, round(v, 1)) for n, v in frames if v < a.min_psnr]
            worst_n, worst = min(frames, key=lambda x: x[1])
            allow = max(2, len(frames) // 100)
            summary[key] = {"frames": len(frames), "median_psnr": round(median, 2), "min_psnr": round(worst, 2), "worst_frame": worst_n,
                            "frames_below_threshold": bad, "identical_frames": sum(1 for _, v in frames if v >= 99),
                            "managed_twice_identical": sum(1 for _, v in same if v >= 99),
                            "render_s": {k: v["seconds"] for k, v in res.items()}}
            check(f"{key}：和系统 Chrome 比，中位 {median:.1f} dB，低于 {a.min_psnr:.0f} dB 的 {len(bad)} 帧（最多 {allow}）"
                  f"{'：' + '、'.join(f'第 {n} 帧 {v} dB' for n, v in bad[:5]) if bad else ''}",
                  median >= a.min_median and len(bad) <= allow, summary[key])
            sbs = out / f"{key}_worst.png"
            t_s = max(0, worst_n - 1) / 30
            subprocess.run([ff, "-y", "-v", "error", "-ss", f"{t_s:.3f}", "-i", str(ma), "-ss", f"{t_s:.3f}", "-i", str(mb), "-filter_complex",
                            "[0:v]scale=960:-2[l];[1:v]scale=960:-2[r];[l][r]hstack", "-frames:v", "1", str(sbs)], capture_output=True)
            for which in ("managed", "system"):
                shutil.copyfile(res[which]["mp4"], out / f"{key}_{which}.mp4")
        (out / "engine_chrome_compare.json").write_text(json.dumps({"min_psnr_threshold": a.min_psnr, "min_median": a.min_median, "managed_chrome": str(managed),
                                                                    "system_chrome": str(system), "ffmpeg": ff, "results": summary},
                                                                   ensure_ascii=False, indent=2), encoding="utf-8")
    finally:
        shutil.rmtree(home, ignore_errors=True)
        shutil.rmtree(work, ignore_errors=True)

    failed = [l for l, ok in checks if not ok]
    print("全部通过" if not failed else f"有 {len(failed)} 项没过")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
