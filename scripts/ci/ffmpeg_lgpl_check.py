"""CI 里编的 LGPL FFmpeg 装上以后真出片（开发文档 R-2；在 Windows、macOS 的 CI 里跑，容器里没有 H.264 编码器）。

先用 `packaging/build.py ffmpeg --manifest-out <清单>` 出包，再：

    python -X utf8 -I scripts/ci/ffmpeg_lgpl_check.py --pkg <mediar-ffmpeg-*.zip|tar.gz> --manifest <清单> [--studio]

1. `mediar runtime install ffmpeg --from <包>` 装上；`mediar doctor`：ffmpeg、ffprobe 来源是按需目录，视频编码器 gpl_free、是本平台的
   （Windows h264_mf，macOS h264_videotoolbox）；
2. Studio 的写法（`-c:v libx264 -crf -preset`）经 studio/ffmpeg_compat.py 换成本平台编码器，出的是 H.264、时长对；
3. eq 换成 format + lut 出得来；ProRes 4444 带透明（多轨工程的 V2 层，prores_ks）出得来；loudnorm 两遍里第一遍能出测量值；
4. `--studio`：装好的 ffmpeg 放在 PATH 最前面、MEDIAR_FFMPEG_BIN 指过去，跑一遍 test_mediar_studio.py。
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "packaging"))
import build as B  # noqa: E402
from studio import components as C  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pkg", required=True, type=Path)
    ap.add_argument("--manifest", required=True, type=Path)
    ap.add_argument("--studio", action="store_true")
    a = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    checks = []

    def check(label, ok, detail=""):
        checks.append((label, bool(ok)))
        print(f"[{'PASS' if ok else 'FAIL'}] {label}" + (f"：{str(detail)[:1500]}" if detail and not ok else ""), flush=True)

    plat = C.platform_key()
    want = B.FFMPEG_H264.get(plat)
    home = Path(tempfile.mkdtemp(prefix="mediar_ff_home_")).resolve()
    work = Path(tempfile.mkdtemp(prefix="mediar_ff_work_")).resolve()
    env = {k: v for k, v in os.environ.items() if not k.startswith(("MEDIAR_", "FFMPEG", "FFPROBE"))}
    env.update(MEDIAR_HOME=str(home), MEDIAR_COMPONENTS_MANIFEST=str(a.manifest.resolve()), PYTHONIOENCODING="utf-8")

    def mediar(*args):
        p = subprocess.run([sys.executable, "-X", "utf8", "-I", str(ROOT / "scripts" / "mediar.py"), *args], env=env,
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600)
        return p.returncode, p.stdout + p.stderr

    def probe(path):
        r = subprocess.run([fp, "-v", "error", "-print_format", "json", "-show_streams", "-show_format", str(path)],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
        return json.loads(r.stdout or "{}")

    try:
        code, out = mediar("runtime", "install", "ffmpeg", "--from", str(a.pkg.resolve()))
        print(out.strip())
        check("mediar runtime install ffmpeg --from <包>", code == 0 and "装好了 ffmpeg" in out, out)
        code, out = mediar("doctor", "--json")
        d = json.loads(out[out.index("{"):])["runtime"]
        ff, fp = d["binaries"]["ffmpeg"], d["binaries"]["ffprobe"]
        base = home / "runtime" / "ffmpeg"
        check("doctor：ffmpeg、ffprobe 来源是按需目录", d["sources"]["ffmpeg"] == "managed" and d["sources"]["ffprobe"] == "managed"
              and ff and Path(ff).is_relative_to(base) and fp and Path(fp).is_relative_to(base), (d["sources"], ff, fp))
        enc = d["video_encoder"]
        check(f"doctor：视频编码器 gpl_free，是本平台的 {want}", enc.get("gpl_free") and enc.get("encoder") == want, enc)
        if not (ff and fp):
            return

        # Studio 进程里的环境：ffmpeg_compat 按 studio.runtime 找到的这一份改写命令
        os.environ.update(MEDIAR_HOME=str(home), MEDIAR_COMPONENTS_MANIFEST=str(a.manifest.resolve()))
        for k in ("MEDIAR_FFMPEG_BIN", "FFMPEG_BIN", "MEDIAR_FFPROBE_BIN", "FFPROBE_BIN"):
            os.environ.pop(k, None)
        from studio import ffmpeg_compat as fc
        mp4 = work / "x264.mp4"
        studio_cmd = ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30:duration=2",
                      "-f", "lavfi", "-i", "sine=frequency=440:duration=2", "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
                      "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(mp4)]
        try:
            cmd = fc.fix(studio_cmd)
            r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)
        except fc.FfmpegCompatError as e:
            cmd, r = studio_cmd, subprocess.CompletedProcess(studio_cmd, 1, "", str(e))
        info = probe(mp4) if mp4.is_file() else {}
        v = next((s for s in info.get("streams", []) if s.get("codec_type") == "video"), {})
        dur = float(info.get("format", {}).get("duration") or 0)
        check(f"Studio 的 libx264 命令换成 {want} 出片：H.264、约 2 秒（{' '.join(map(str, cmd[1:]))[:160]}…）",
              r.returncode == 0 and v.get("codec_name") == "h264" and 1.8 <= dur <= 2.2 and cmd[0] == ff, (r.returncode, r.stderr[-600:], v, dur))

        png = work / "eq.png"
        cmd = fc.fix(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=1:duration=1",
                        "-vf", "eq=contrast=1.1:brightness=0.02:saturation=0.9", "-frames:v", "1", str(png)])
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
        check("eq（GPL）换成 format + lut 出得来", r.returncode == 0 and png.is_file() and "eq=" not in " ".join(map(str, cmd)), (r.stderr[-400:], cmd))

        mov = work / "v2.mov"
        r = subprocess.run([ff, "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=30:duration=1,format=yuva444p10le",
                            "-c:v", "prores_ks", "-profile:v", "4", "-pix_fmt", "yuva444p10le", str(mov)],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
        v = next((s for s in probe(mov).get("streams", []) if s.get("codec_type") == "video"), {}) if mov.is_file() else {}
        check("ProRes 4444 带透明（prores_ks）出得来", r.returncode == 0 and v.get("codec_name") == "prores" and "a" in (v.get("pix_fmt") or "")[:4],
              (r.stderr[-400:], v))

        r = subprocess.run([ff, "-hide_banner", "-f", "lavfi", "-i", "sine=frequency=440:duration=3", "-af",
                            "loudnorm=I=-14:TP=-1:LRA=7:print_format=json", "-f", "null", "-"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
        check("loudnorm 第一遍出测量值", r.returncode == 0 and "input_i" in r.stderr, r.stderr[-400:])

        if a.studio:
            senv = dict(os.environ)
            senv.pop("MEDIAR_HOME", None)
            senv.pop("MEDIAR_COMPONENTS_MANIFEST", None)
            senv.update(MEDIAR_FFMPEG_BIN=ff, MEDIAR_FFPROBE_BIN=fp, PATH=str(Path(ff).parent) + os.pathsep + senv.get("PATH", ""))
            r = subprocess.run([sys.executable, "-X", "utf8", "-I", str(ROOT / "scripts" / "ci" / "test_mediar_studio.py")], env=senv,
                               capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=1800)
            tail = (r.stdout + r.stderr).strip().splitlines()[-25:]
            print("\n".join(tail))
            check("装好的 LGPL ffmpeg 跑 test_mediar_studio.py", r.returncode == 0, "\n".join(tail[-8:]))
    finally:
        shutil.rmtree(home, ignore_errors=True)
        shutil.rmtree(work, ignore_errors=True)

    failed = [l for l, ok in checks if not ok]
    print("全部通过" if not failed else f"有 {len(failed)} 项没过")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
