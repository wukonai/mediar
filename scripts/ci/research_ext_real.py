"""拆参考视频扩展从 PyPI、Hugging Face 真装一次，用 mediar 自带的 Python 真转写一段语音（开发文档 C-5 的 research；只在 CI 里跑）。

1. `mediar runtime install python`：从官方地址装 mediar 自带的 Python（Windows 的 embeddable 3.12、macOS 的独立构建）；
   Linux 没有这个组件，用跑这个脚本的 Python（CI 里是 setup-python 的 3.12）。
2. 用这个 Python 跑 `mediar ext install research --accept-license`：照 studio/research/ext_lock.json 下 wheel 和 whisper-small
   模型、核对 sha256、解进扩展目录、自检。
3. 用这个 Python 经 studio/research/launch.py 按 dissect 的参数（VAD、逐词时间）转写 whisper.cpp 仓库的 jfk.wav（钉了 sha256），
   要认出 “ask not what your country can do”。
   Windows 上再看进程里加载的 msvcp140*.dll 是扩展 vcrt/ 里带的（不是 System32 的），vcrt/ 里的 DLL 用 Windows 自带的
   Get-AuthenticodeSignature 验微软的签名。
4. `mediar doctor --json`：extensions.research 已装、能用。
5. 有 ffmpeg、ffprobe 时（MEDIAR_FFMPEG_BIN / MEDIAR_FFPROBE_BIN、mediar 按需装的、开发目录、PATH，同 studio/runtime.py），MCP 的 dissect_reference_video 拆一条用这段语音合成的 9:16 视频，结果里有逐字稿和蓝图。

用法：python -X utf8 -I scripts/ci/research_ext_real.py [--out <目录>] [--platform mac-x64]（MEDIAR_PYPI_MIRROR、MEDIAR_HF_MIRROR 照样认）
（--platform 经开发版的 MEDIAR_PLATFORM 装别的平台的 Python 和 wheel，Apple 芯片的 Mac 上靠 Rosetta 跑 Intel 的；没有 Rosetta 就跳过）
"""
import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from studio import components as C  # noqa: E402

JFK = ("https://raw.githubusercontent.com/ggml-org/whisper.cpp/master/samples/jfk.wav",
       "59dfb9a4acb36fe2a2affc14bacbee2920ff435cb13cc314a08c13f66ba7860e")

TRANSCRIBE = r"""
import json, sys, wave
site, model, wav, root = sys.argv[1:5]
sys.path.insert(0, root + "/studio/research")
import launch
launch.prepare(site)
import numpy as np
from faster_whisper import WhisperModel
w = wave.open(wav)
a = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
m = WhisperModel(model, device="cpu", compute_type="int8", cpu_threads=4)
segs, info = m.transcribe(a, language="en", word_timestamps=True, vad_filter=True, beam_size=3)
segs = list(segs)
loaded = {}
if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32")
    k32.GetModuleHandleW.restype = wintypes.HMODULE
    k32.GetModuleFileNameW.argtypes = [wintypes.HMODULE, wintypes.LPWSTR, wintypes.DWORD]
    for n in ("msvcp140.dll", "msvcp140_1.dll"):
        h = k32.GetModuleHandleW(n)
        buf = ctypes.create_unicode_buffer(32768)
        loaded[n] = k32.GetModuleFileNameW(h, buf, 32768) and buf.value if h else None
print(json.dumps({"text": " ".join(s.text.strip() for s in segs), "words": sum(len(s.words or []) for s in segs),
                  "numpy": np.__file__, "loaded": loaded}))
"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path)
    ap.add_argument("--platform", choices=sorted(C.PLATFORMS), help="装哪个平台的包（默认本机）")
    a = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    checks, report = [], {}

    def check(label, ok, detail=""):
        checks.append(bool(ok))
        print(f"[{'PASS' if ok else 'FAIL'}] {label}" + (f"：{str(detail)[-800:]}" if detail and not ok else ""), flush=True)

    home = Path(tempfile.mkdtemp(prefix="mediar_research_real_")).resolve()
    work = Path(tempfile.mkdtemp(prefix="mediar_research_real_work_")).resolve()
    env = {k: v for k, v in os.environ.items() if not k.startswith(("MEDIAR_", "FILMCRAFT_", "PYTHON"))}
    env.update(MEDIAR_HOME=str(home), PYTHONIOENCODING="utf-8")
    for k in ("MEDIAR_PYPI_MIRROR", "MEDIAR_HF_MIRROR"):   # 连不上 PyPI / Hugging Face 时设了镜像的照样用
        if os.environ.get(k):
            env[k] = os.environ[k]
    if a.platform:
        if a.platform == "mac-x64" and sys.platform == "darwin" and C.platform_key() == "mac-arm64":
            r = subprocess.run(["/usr/bin/arch", "-x86_64", "/usr/bin/true"], capture_output=True, text=True)
            if r.returncode != 0:
                print(f"这台 Mac 没有 Rosetta，跑不了 mac-x64 的包，跳过（{r.stderr.strip()}）")
                return 0
        env["MEDIAR_PLATFORM"] = os.environ["MEDIAR_PLATFORM"] = a.platform

    def run(py, *args, timeout=1800):
        p = subprocess.run([str(py), "-X", "utf8", "-I", *map(str, args)], env=env, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=timeout)
        return p.returncode, p.stdout, p.stderr

    try:
        # 1. mediar 自带的 Python
        spec = C.platform_spec("python")
        if spec and spec.get("url"):
            code, out, err = run(sys.executable, ROOT / "scripts" / "mediar.py", "runtime", "install", "python")
            want = C.version_for("python")
            py = home / "runtime" / "python" / want / (spec.get("root") or "") / spec["entries"]["python"]
            check(f"从官方地址装 mediar 自带的 Python {want}", code == 0 and py.is_file(), out + err)
        else:
            py = Path(sys.executable)
            print(f"这个平台（{C.platform_key()}）清单里没有 Python，用跑脚本的 {py}（{sys.version.split()[0]}）")
        report["python"] = str(py)

        # 2. 装扩展
        t0 = time.time()
        code, out, err = run(py, ROOT / "scripts" / "mediar.py", "ext", "install", "research", "--accept-license")
        print(err.strip()[-3000:])
        ext = home / "extensions" / "research"
        meta = json.loads((ext / "mediar-ext.json").read_text(encoding="utf-8")) if (ext / "mediar-ext.json").is_file() else {}
        report.update(install_s=round(time.time() - t0, 1), meta=meta)
        check(f"从 PyPI、Hugging Face 真装拆参考视频扩展（{time.time() - t0:.0f} 秒）", code == 0 and "装好了 research" in out, out + err)
        check("自检：包能 import，PyAV、huggingface_hub 是占位模块", (meta.get("check") or {}).get("placeholders") == ["av", "huggingface_hub"]
              and (meta.get("check") or {}).get("faster_whisper") == "1.2.1", meta.get("check"))
        check("装的是给这个平台、这个 Python 的", meta.get("platform") == C.platform_key()
              and (meta.get("python") or {}).get("executable") == str(py), (meta.get("platform"), meta.get("python")))

        # 3. 真转写
        wav = work / "jfk.wav"
        req = urllib.request.Request(JFK[0], headers={"User-Agent": "mediar-ci/1"})
        with urllib.request.urlopen(req, timeout=60) as r:
            wav.write_bytes(r.read())
        check("jfk.wav 的 sha256 对", hashlib.sha256(wav.read_bytes()).hexdigest() == JFK[1])
        t0 = time.time()
        p = subprocess.run([str(py), "-I", "-X", "utf8", "-c", TRANSCRIBE, str(ext / "site"), str(ext / "models" / "whisper-small"),
                            str(wav), str(ROOT)], env=env, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=900)
        try:
            tr = json.loads(p.stdout.strip().splitlines()[-1])
        except (ValueError, IndexError):
            tr = {"error": (p.stdout + p.stderr)[-1500:]}
        report["transcribe"] = {**tr, "seconds": round(time.time() - t0, 1)}
        print(json.dumps(report["transcribe"], ensure_ascii=False))
        text = (tr.get("text") or "").lower()
        check(f"自带的 Python + 扩展转写 jfk.wav（VAD、逐词时间，{time.time() - t0:.0f} 秒）：认出 “ask not what your country can do”",
              p.returncode == 0 and "ask not what your country can do" in text and tr.get("words", 0) >= 15, tr)
        check("numpy 是从扩展目录 import 的", str(ext / "site") in (tr.get("numpy") or ""), tr.get("numpy"))
        if sys.platform == "win32":
            loaded = tr.get("loaded") or {}
            vcrt = str(ext / "vcrt").lower()
            check("Windows：转写时加载的 msvcp140.dll、msvcp140_1.dll 是扩展自带的（vcrt/，不是 System32 的）",
                  loaded and all(v and v.lower().startswith(vcrt) for v in loaded.values()), loaded)
            ps = ("Get-ChildItem -LiteralPath $env:VCRT -Filter *.dll | ForEach-Object { $s = Get-AuthenticodeSignature -LiteralPath $_.FullName; "
                  "[pscustomobject]@{name=$_.Name; status=[string]$s.Status; subject=$s.SignerCertificate.Subject; "
                  "version=$_.VersionInfo.FileVersion} } | ConvertTo-Json -Compress")
            # CI 的这一步在 PowerShell 7 里跑，PSModulePath 指着 7 的模块，Windows PowerShell 5.1 会加载错 Microsoft.PowerShell.Security
            ps_env = {k: v for k, v in env.items() if k.upper() != "PSMODULEPATH"}
            p = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps], env={**ps_env, "VCRT": str(ext / "vcrt")},
                               capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
            try:
                sig = json.loads(p.stdout)
                sig = [sig] if isinstance(sig, dict) else sig
            except ValueError:
                sig = [{"error": (p.stdout + p.stderr)[-800:]}]
            if p.stderr.strip():
                print("powershell 的 stderr：" + p.stderr.strip()[-800:])
            report["vc_runtime_signatures"] = sig
            print(json.dumps(sig, ensure_ascii=False))
            check("Windows：vcrt/ 里的两个 DLL 都是微软签的、签名有效（Get-AuthenticodeSignature）",
                  sorted(x.get("name", "") for x in sig) == ["msvcp140.dll", "msvcp140_1.dll"]
                  and all(x.get("status") == "Valid" and "Microsoft Corporation" in (x.get("subject") or "") for x in sig), sig)

        # 4. doctor
        code, out, err = run(py, ROOT / "scripts" / "mediar.py", "doctor", "--json")
        try:
            rs = json.loads(out[out.index("{"):])["runtime"]["extensions"]["research"]
        except (ValueError, KeyError) as e:
            rs = {"error": f"{e}: {(out + err)[-400:]}"}
        check("doctor：拆参考视频扩展已装、能用", rs.get("installed") is True and rs.get("usable") is True, rs)

        # 5. 有 ffmpeg 时整条拆一遍
        from studio import runtime as RT
        ff, fp = RT.resolve_ffmpeg(), RT.resolve_ffprobe()
        if ff and fp:
            env.update(MEDIAR_FFMPEG_BIN=str(ff), MEDIAR_FFPROBE_BIN=str(fp))   # 子进程的 MEDIAR_HOME 是临时的，找到的直接告诉它
            report["ffmpeg"] = {"ffmpeg": str(ff), "ffprobe": str(fp)}
            mp4 = work / "jfk_9x16.mp4"
            sys.path.insert(0, str(ROOT))
            from studio import ffmpeg_compat
            ffmpeg_compat.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=720x1280:r=30:d=11", "-i", str(wav),
                               "-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(mp4)], check=True)
            code, out, err = run(py, "-c", (
                "import json, sys; sys.path[:0] = [sys.argv[1], sys.argv[1] + '/scripts']; import mediar_mcp; "
                "r = mediar_mcp.Skills(launch='auto').dissect_reference_video(sys.argv[2], out_dir=sys.argv[3], return_image=False); "
                "print(json.dumps({'ratio': r['recommended_mediar_mapping']['ratio'], 'chars': r['transcript'].get('total_chars'), "
                "'blueprint': (r.get('blueprint') or {}).get('schema'), 'source': (r.get('research_python') or {}).get('source')}))"),
                ROOT, mp4, work / "dissect", timeout=900)
            try:
                dres = json.loads(out.strip().splitlines()[-1])
            except (ValueError, IndexError):
                dres = {"error": (out + err)[-1500:]}
            report["dissect"] = dres
            check("MCP 的 dissect_reference_video 用扩展拆一条 9:16 视频：有逐字稿、有蓝图，用的是扩展（不是本机装的包）",
                  dres.get("ratio") == "9x16" and (dres.get("chars") or 0) > 5 and dres.get("blueprint") == "mediar.blueprint/1"
                  and dres.get("source") == "extension", dres)
        else:
            print("没有 ffmpeg / ffprobe：跳过整条拆解（第 3 步已经用自带的 Python 跑过语音识别）")
    finally:
        if a.out:
            a.out.mkdir(parents=True, exist_ok=True)
            (a.out / "research_ext_real.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
        shutil.rmtree(home, ignore_errors=True)
        shutil.rmtree(work, ignore_errors=True)
    print(f"\n{sum(checks)}/{len(checks)} 通过")
    return 0 if checks and all(checks) else 1


if __name__ == "__main__":
    sys.exit(main())
