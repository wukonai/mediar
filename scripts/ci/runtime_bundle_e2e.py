"""T-5 干净机器安装测试（开发文档 T-5，形态 2 的离线安装包 R-8）。在 GitHub 的 Windows / macOS 虚拟机上跑：

1. 出包：本机平台的 core（packaging/build.py core）+ 从官方地址下 Python、Node、Chrome（组件清单里的地址和校验值，
   决策记录 #114 批过的那几个）→ packaging/build.py runtime 出离线安装包；
2. 在「干净」的环境里装：PATH 只留系统目录（虚拟机自带的 Python、Node 都拿掉），HOME 换成空目录（macOS），
   Windows 跑 `powershell -File install.ps1 -InstallHome <目录>`，macOS 跑 `sh install.sh --home <目录>`；
3. 装好的 `mediar doctor --json`：Python、node、chrome 都是按需目录里的（managed），不是系统的；
4. 装好的 `mediar mcp` 的 tools/list 有 56 个工具；装好的 node + chrome 用装好的 core 里的渲染脚本渲出一张 PNG；
5. PATH：Windows 当前用户的 PATH 里有 <目录>\\bin、装在别处时记了 MEDIAR_HOME；macOS 的 ~/.zprofile 有那一段；
6. 卸载（--purge）：目录没了，PATH 那一项、MEDIAR_HOME 都去掉了。

加 `--research`：出包前用 `packaging/build.py research-files` 从 PyPI、Hugging Face 下好本平台的拆参考视频扩展（约 0.55 GB），
`runtime --research` 一起放进包；第 3 步再看装好的扩展能用、许可记成随安装包装的（Windows 上 vcrt/ 里有两个 DLL）。

ffmpeg 还没有下载站（R-2 的包只在 CI 构件里），这里不出视频样片；拿到下载站后在第 4 步加 10 秒样片。

    python -X utf8 -I scripts/ci/runtime_bundle_e2e.py --out <目录> [--research]
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DL_HOME = Path(tempfile.mkdtemp(prefix="mediar_t5_dl_")).resolve()
os.environ["MEDIAR_HOME"] = str(DL_HOME)   # 下载缓存放这里，不碰跑测试的人的 ~/.mediar
sys.path.insert(0, str(ROOT))
from studio import components as C  # noqa: E402
from studio import installer as I  # noqa: E402

PY = [sys.executable, "-X", "utf8", "-I"]
WIN = os.name == "nt"
BG = (18, 52, 86)


def png_pixel(path: Path, x: int, y: int):
    """读 PNG 某个像素（只认 8 位 RGB / RGBA、不隔行，Chrome 截图就是这种），不依赖 Pillow。"""
    import struct
    import zlib
    data = path.read_bytes()
    pos, idat, w = 8, b"", 0
    ctype = 2
    while pos < len(data):
        ln, typ = struct.unpack(">I4s", data[pos:pos + 8])
        body = data[pos + 8:pos + 8 + ln]
        if typ == b"IHDR":
            w, _h, _bd, ctype = struct.unpack(">IIBB", body[:10])
        elif typ == b"IDAT":
            idat += body
        pos += 12 + ln
    bpp = 4 if ctype == 6 else 3
    raw = zlib.decompress(idat)
    stride = w * bpp
    prev = bytearray(stride)
    for row in range(y + 1):
        f = raw[row * (stride + 1)]
        line = bytearray(raw[row * (stride + 1) + 1:(row + 1) * (stride + 1)])
        for i in range(stride):
            a = line[i - bpp] if i >= bpp else 0
            b = prev[i]
            c = prev[i - bpp] if i >= bpp else 0
            if f == 1:
                line[i] = (line[i] + a) & 255
            elif f == 2:
                line[i] = (line[i] + b) & 255
            elif f == 3:
                line[i] = (line[i] + (a + b) // 2) & 255
            elif f == 4:
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                line[i] = (line[i] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 255
        prev = line
    return tuple(prev[x * bpp:x * bpp + 3])


def clean_env(fake_home: Path):
    """干净的环境：PATH 只留系统目录，不带 MEDIAR_*、PYTHON*、虚拟机装的工具链。
    Windows 不带 PSModulePath：CI 的步骤在 pwsh 7 里跑，带过去会让 Windows PowerShell 加载 7 的模块。"""
    if WIN:
        sysroot = os.environ.get("SystemRoot", r"C:\Windows")
        keep = {k: os.environ[k] for k in ("SystemRoot", "SystemDrive", "COMSPEC", "PATHEXT", "TEMP", "TMP", "USERPROFILE", "APPDATA",
                                           "LOCALAPPDATA", "HOMEDRIVE", "HOMEPATH", "USERNAME", "PROCESSOR_ARCHITECTURE", "windir",
                                           "ProgramData", "ProgramFiles", "ALLUSERSPROFILE", "PUBLIC", "NUMBER_OF_PROCESSORS", "OS")
                if k in os.environ}
        keep["PATH"] = ";".join([rf"{sysroot}\System32", sysroot, rf"{sysroot}\System32\Wbem", rf"{sysroot}\System32\WindowsPowerShell\v1.0"])
        return keep
    return {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": str(fake_home), "TMPDIR": tempfile.gettempdir(), "LANG": "en_US.UTF-8"}


def run(cmd, env, timeout=1800, inp=None):
    p = subprocess.run(cmd, env=env, input=inp, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
    return p.returncode, p.stdout, p.stderr


def mediar_cmd(home: Path, env, *args, inp=None):
    if WIN:
        # 用户在 cmd 里打的就是这样：路径带空格、中文，/s 只去掉最外面一层引号
        line = f'"{home / "bin" / "mediar.cmd"}" ' + " ".join(args)
        return run(f'"{env.get("COMSPEC", "cmd.exe")}" /d /s /c "{line}"', env, inp=inp)
    return run([str(home / "bin" / "mediar"), *args], env, inp=inp)


def user_env_value(name):
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
        try:
            return winreg.QueryValueEx(k, name)[0]
        except FileNotFoundError:
            return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--research", action="store_true", help="一起带上拆参考视频扩展（要联网下约 0.55 GB）")
    a = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    a.out.mkdir(parents=True, exist_ok=True)
    checks = []

    def check(label, ok, detail=""):
        checks.append((label, bool(ok)))
        print(f"[{'PASS' if ok else 'FAIL'}] {label}" + (f"：{str(detail)[-1500:]}" if detail and not ok else ""), flush=True)

    plat = C.platform_key()
    work = Path(tempfile.mkdtemp(prefix="mediar_t5_")).resolve()
    # 1. 出包
    t0 = time.time()
    r = subprocess.run([*PY, str(ROOT / "packaging" / "build.py"), "core", "--platform", plat, "--out", str(work / "core"),
                        "--manifest-out", str(work / "core-manifest.json")], capture_output=True, text=True, encoding="utf-8", errors="replace")
    print(r.stdout + r.stderr)
    core_pkg = next(f for f in (work / "core").glob("mediar-core-*") if not f.name.endswith(".json"))
    files = {}
    for name in ("python", "node", "chromium"):
        spec = C.platform_spec(name)
        if not (spec and spec.get("url") and spec.get("sha256")):
            print(f"{name}：{plat} 的清单里没有地址，不带")
            continue
        got = I.fetch(spec["url"], spec["sha256"], spec.get("size"), name)
        dst = work / "dl" / Path(spec["url"].split("?")[0]).name
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(got, dst)
        files[name] = dst
    bdir_out = work / "bundle" if a.research else a.out / "bundle"   # 带扩展的包 0.7 GB，不放进构件
    cmd = [*PY, str(ROOT / "packaging" / "build.py"), "runtime", "--platform", plat, "--core", str(core_pkg), "--python", str(files["python"]),
           "--manifest", str(work / "core-manifest.json"), "--out", str(bdir_out)]
    for n in ("node", "chromium"):
        if n in files:
            cmd += ["--component", f"{n}={files[n]}"]
    if a.research:
        t1 = time.time()
        r = subprocess.run([*PY, str(ROOT / "packaging" / "build.py"), "research-files", "--platform", plat, "--out", str(work / "research")],
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
        print(r.stdout + r.stderr + f"（下扩展 {time.time() - t1:.0f} 秒）")
        cmd += ["--research", str(work / "research")]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    print(r.stdout + r.stderr)
    bundle = next((f for f in bdir_out.glob("mediar-runtime-*") if not f.name.endswith(".json")), None)
    check(f"1. 出离线安装包（{time.time() - t0:.0f} 秒）：{bundle.name if bundle else '没出来'}"
          + (f"，{bundle.stat().st_size / 1e6:.1f} MB" if bundle else ""), r.returncode == 0 and bundle, r.stderr)
    if not bundle:
        return 1

    # 2. 干净环境里装
    ex = work / "ex"
    ex.mkdir()
    if bundle.name.endswith(".zip"):
        with zipfile.ZipFile(bundle) as z:
            z.extractall(ex)
    else:
        with tarfile.open(bundle) as t:
            t.extractall(ex, filter="data")
    bdir = next(ex.iterdir())
    fake_home = work / "user"
    fake_home.mkdir()
    env = clean_env(fake_home)
    home = work / "装在这里 mediar"   # 带空格和中文，测路径转义
    t0 = time.time()
    if WIN:
        code, out, err = run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(bdir / "install.ps1"),
                              "-InstallHome", str(home)], env)
    else:
        code, out, err = run(["sh", str(bdir / "install.sh"), "--home", str(home)], env)
    print(out + err)
    check(f"2. 干净环境里装好（{time.time() - t0:.0f} 秒）", code == 0 and (home / "install.json").is_file(), out + err)

    # 3. doctor
    code, out, err = mediar_cmd(home, env, "doctor", "--json")
    try:
        doc = json.loads(out[out.index("{"):])
    except ValueError:
        doc = {}
    (a.out / "doctor.json").write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    srcs = (doc.get("runtime") or {}).get("sources") or {}
    want = {"node": "managed", "chrome": "managed"} if "node" in files else {}
    check("3. 装好的 mediar doctor：Python、node、chrome 都是按需目录里的",
          (doc.get("python") or {}).get("source") == "managed" and all(srcs.get(k) == v for k, v in want.items()),
          (doc.get("python"), srcs, err[-500:]))
    if a.research:
        res = (doc.get("runtime") or {}).get("extensions", {}).get("research") or {}
        vcrt = sorted(f.name for f in (home / "extensions" / "research" / "vcrt").glob("*.dll")) if WIN else []
        code, out, err = mediar_cmd(home, env, "ext", "list")
        check("3b. 安装包带的拆参考视频扩展装好了、能用，许可记成随安装包装的" + ("，vcrt/ 里有 msvcp140、msvcp140_1" if WIN else ""),
              res.get("installed") and res.get("usable") and (res.get("license") or {}).get("via") == "installer"
              and "装离线安装包时同意了许可" in out and (vcrt == ["msvcp140.dll", "msvcp140_1.dll"] if WIN else True),
              (res, vcrt, out[-500:], err[-500:]))

    # 4. mcp tools/list + 渲一张图
    reqs = "\n".join(json.dumps(x) for x in (
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "t5", "version": "0"}}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})) + "\n"
    code, out, err = mediar_cmd(home, env, "mcp", inp=reqs)
    tools = 0
    for line in out.splitlines():
        try:
            m = json.loads(line)
        except ValueError:
            continue
        if m.get("id") == 2:
            tools = len((m.get("result") or {}).get("tools") or [])
    rendered = None
    bins = (doc.get("runtime") or {}).get("binaries") or {}
    node, chrome = bins.get("node"), (bins.get("chrome") or {}).get("path") if isinstance(bins.get("chrome"), dict) else bins.get("chrome")
    if node and chrome:
        ver = (home / "runtime" / "core" / "current.txt").read_text(encoding="utf-8").strip()
        script = home / "runtime" / "core" / ver / "studio" / "core" / "scripts" / "chrome_html_renderer.mjs"
        png, jobs = work / "render.png", work / "jobs.json"
        jobs.write_text(json.dumps({"jobs": [{"html": f"<html><body style='margin:0;background:rgb{BG}'><h1 style='color:#fff;margin:40px'>mediar 9600亿</h1></body></html>",
                                              "outPath": str(png), "width": 640, "height": 360}]}, ensure_ascii=False), encoding="utf-8")
        rc, ro, re_ = run([node, str(script), "--jobs", str(jobs), "--concurrency", "1"], {**env, "MEDIAR_CHROME_BIN": chrome}, timeout=300)
        px = png_pixel(png, 5, 5) if rc == 0 and png.is_file() else None
        rendered = bool(px and all(abs(p - q) <= 2 for p, q in zip(px, BG)))
        if png.is_file():
            shutil.copy(png, a.out / "render.png")
        if not rendered:
            print(ro + re_)
    check(f"4. 装好的 mediar mcp 有 {tools} 个工具；装好的 node + chrome 渲出 PNG", tools >= 50 and (rendered if "node" in files else rendered is not False), (tools, err[-500:], rendered, node, chrome))

    # 5. PATH
    if WIN:
        upath = user_env_value("Path") or ""
        bin_in = str(home / "bin") in upath.split(";")
        mh = user_env_value("MEDIAR_HOME")
        check("5. 当前用户的 PATH 里有 <目录>\\bin，装在别处记了 MEDIAR_HOME", bin_in and mh == str(home), (upath, mh))
    else:
        prof = (fake_home / ".zprofile").read_text(encoding="utf-8") if (fake_home / ".zprofile").is_file() else ""
        check("5. ~/.zprofile 有把 <目录>/bin 放进 PATH 的那一段", f"{home}/bin" in prof, prof)

    # 6. 卸载
    if WIN:
        code, out, err = run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(home / "bin" / "mediar-uninstall.ps1"), "-Purge"], env)
        gone = not home.exists() and str(home / "bin") not in (user_env_value("Path") or "").split(";") and user_env_value("MEDIAR_HOME") is None
    else:
        code, out, err = run(["sh", str(home / "bin" / "mediar-uninstall.sh"), "--purge"], env)
        gone = not home.exists() and "mediar" not in ((fake_home / ".zprofile").read_text(encoding="utf-8") if (fake_home / ".zprofile").is_file() else "")
    print(out + err)
    check("6. 卸载（--purge）：目录没了，PATH 和 MEDIAR_HOME 都去掉了", code == 0 and gone, out + err)

    (a.out / "t5.json").write_text(json.dumps({"platform": plat, "bundle": bundle.name, "size": bundle.stat().st_size,
                                               "checks": [{"label": l, "ok": o} for l, o in checks]}, ensure_ascii=False, indent=2), encoding="utf-8")
    shutil.rmtree(DL_HOME, ignore_errors=True)
    ok = all(o for _, o in checks)
    print("全部通过" if ok else f"{sum(not o for _, o in checks)} 项没过")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
