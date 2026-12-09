"""Python、Node、Chrome 三个组件从官方地址真装一次，装好的真跑一遍（开发文档 R-3、R-4；只在 CI 里跑）。

负责人 12-03 批了这几个下载（决策记录 #114、#117）：python.org 的 Windows embeddable 3.12.10、python-build-standalone 的
macOS 3.12.16、nodejs.org 的 Node 24.23.0、Chrome for Testing 的 chrome-headless-shell 158。地址和校验值在 packaging/components.json；这个平台清单里没有地址的组件跳过。

1. `mediar runtime install <组件>` 从官方地址装好；
2. `mediar doctor`：node、chrome 的来源是按需目录；
3. 装好的 node 版本对；装好的 node + chrome 跑 studio 的 chrome_html_renderer.mjs，渲出一张 PNG，像素是页面的底色；
4. 装好的 Python 跑 mediar 的 core 包自检（packaging/build.py 的 self_check：doctor、mcp 的 tools/list、逐个 import
   studio 的模块），报出缺哪些第三方包（R-3 要带哪些 wheel 就看这个）。
5. 装好的 Python：清单写的许可文本在包里、列出包里的许可文件；不带 certifi 能验 HTTPS 证书。

用法：python -X utf8 -I scripts/ci/runtime_real_deps.py [--out <目录>] [--platform mac-x64 --only python]
（--out 给了就把渲出的图和自检结果留在那里；--platform 装别的平台的包，经开发版的 MEDIAR_PLATFORM，
Apple 芯片的 Mac 上靠 Rosetta 跑 Intel 的包，没有 Rosetta 就说一声跳过、不装它）
"""
import argparse
import json
import os
import platform
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from studio import components as C  # noqa: E402

COMPONENTS = ("python", "node", "chromium")
BG = (0x12, 0x34, 0x56)


def png_pixel(path: Path, x: int, y: int):
    """读 8 位 RGB / RGBA、不隔行的 PNG 里一个像素（Chrome 截图就是这种），不用 Pillow。"""
    data = path.read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n", "不是 PNG"
    pos, idat, w = 8, b"", 0
    while pos < len(data):
        n, typ = struct.unpack(">I4s", data[pos:pos + 8])
        body = data[pos + 8:pos + 8 + n]
        if typ == b"IHDR":
            w, h, depth, ctype, _, _, interlace = struct.unpack(">IIBBBBB", body)
            assert depth == 8 and ctype in (2, 6) and not interlace, (depth, ctype, interlace)
            bpp = 3 if ctype == 2 else 4
        elif typ == b"IDAT":
            idat += body
        pos += 12 + n
    raw, stride, prev = zlib.decompress(idat), w * bpp, bytearray(w * bpp)
    for row in range(y + 1):
        f, line = raw[row * (stride + 1)], bytearray(raw[row * (stride + 1) + 1:(row + 1) * (stride + 1)])
        for i in range(stride):
            a = line[i - bpp] if i >= bpp else 0
            b, c = prev[i], (prev[i - bpp] if i >= bpp else 0)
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


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path)
    ap.add_argument("--platform", choices=sorted(C.PLATFORMS), help="装哪个平台的包（默认本机）")
    ap.add_argument("--only", nargs="+", choices=COMPONENTS, help="只装这几个组件")
    a = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    checks = []

    def check(label, ok, detail=""):
        checks.append((label, bool(ok)))
        print(f"[{'PASS' if ok else 'FAIL'}] {label}" + (f"：{detail}" if detail and not ok else ""), flush=True)

    home = Path(tempfile.mkdtemp(prefix="mediar_rt_deps_")).resolve()
    work = Path(tempfile.mkdtemp(prefix="mediar_rt_deps_work_")).resolve()
    env = {k: v for k, v in os.environ.items() if not k.startswith(("MEDIAR_", "FILMCRAFT_", "PYTHON")) and k not in ("CHROME_BIN",)}
    env.update(MEDIAR_HOME=str(home), PYTHONIOENCODING="utf-8")
    if a.platform:
        if a.platform == "mac-x64" and sys.platform == "darwin" and C.platform_key() == "mac-arm64":
            r = subprocess.run(["/usr/bin/arch", "-x86_64", "/usr/bin/true"], capture_output=True, text=True)
            if r.returncode != 0:
                print(f"这台 Mac 没有 Rosetta，跑不了 mac-x64 的包，跳过（{r.stderr.strip()}）")
                sys.exit(0)
        env["MEDIAR_PLATFORM"] = os.environ["MEDIAR_PLATFORM"] = a.platform
        print(f"按 {a.platform} 的包装（本机 {platform.machine()}）")

    def mediar(*args):
        p = subprocess.run([sys.executable, "-X", "utf8", "-I", str(ROOT / "scripts" / "mediar.py"), *args], env=env,
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=1800)
        return p.returncode, p.stdout + p.stderr

    try:
        installed = {}
        for name in a.only or COMPONENTS:
            spec = C.platform_spec(name)
            if not (spec and spec.get("url")):
                print(f"{name}：这个平台（{C.platform_key()}）清单里没有地址，跳过（{(spec or {}).get('pending') or '没有这个平台'}）")
                continue
            t0 = time.time()
            code, out = mediar("runtime", "install", name)
            print(out.strip())
            check(f"从官方地址装 {name}（{spec['size'] / 1e6:.1f} MB，{time.time() - t0:.0f} 秒）",
                  code == 0 and f"装好了 {name}" in out, out[-600:])
            if code == 0:
                installed[name] = home / "runtime" / name

        code, out = mediar("doctor", "--json")
        d = json.loads(out[out.index("{"):])["runtime"]
        node = chrome = None
        if "node" in installed:
            node = d["binaries"]["node"]
            check("doctor：node 来源是按需目录", d["sources"]["node"] == "managed" and node and Path(node).is_relative_to(installed["node"]),
                  (d["sources"]["node"], node))
            want = "v" + C.platform_spec("node")["url"].split("/v", 1)[1].split("/", 1)[0]
            v = subprocess.run([node, "--version"], capture_output=True, text=True, timeout=60)
            check(f"装好的 node 跑得起来：{want}", v.stdout.strip() == want, (v.stdout, v.stderr))
        if "chromium" in installed:
            ch = d["binaries"]["chrome"]
            chrome = ch.get("path") if isinstance(ch, dict) else ch
            check("doctor：chrome 来源是按需目录", d["sources"]["chrome"] == "managed" and chrome and Path(chrome).is_relative_to(installed["chromium"]),
                  (d["sources"]["chrome"], chrome))
        node = node or shutil.which("node")
        if chrome and node:
            html = (f"<html><body style='margin:0;background:rgb{BG}'>"
                    "<h1 style='color:#fff;font:bold 48px sans-serif;margin:40px'>mediar 渲染 9600亿</h1></body></html>")
            png = work / "render.png"
            jobs = work / "jobs.json"
            jobs.write_text(json.dumps({"jobs": [{"html": html, "outPath": str(png), "width": 640, "height": 360}]}, ensure_ascii=False),
                            encoding="utf-8")
            renv = {**env, "MEDIAR_CHROME_BIN": chrome}
            t0 = time.time()
            r = subprocess.run([node, str(ROOT / "studio" / "core" / "scripts" / "chrome_html_renderer.mjs"), "--jobs", str(jobs), "--concurrency", "1"],
                               env=renv, cwd=work, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)
            print((r.stdout + r.stderr).strip()[-800:])
            ok = r.returncode == 0 and png.is_file()
            px = png_pixel(png, 5, 5) if ok else None
            check(f"装好的 node + chrome 跑 chrome_html_renderer.mjs 渲出 PNG（{time.time() - t0:.1f} 秒），角上是页面底色",
                  ok and px and all(abs(p - q) <= 2 for p, q in zip(px, BG)), (r.returncode, px, r.stderr[-400:]))
            if a.out and png.is_file():
                a.out.mkdir(parents=True, exist_ok=True)
                shutil.copy(png, a.out / "render.png")

        if "python" in installed:
            spec, want = C.platform_spec("python"), C.version_for("python")
            py = installed["python"] / want / (spec.get("root") or "") / spec["entries"]["python"]
            check("装好的 Python 在按需目录里", py.is_file(), py)
            if py.is_file():
                v = subprocess.run([str(py), "-I", "-c", "import sys, sqlite3, ssl, ctypes, zlib, lzma; print(sys.version.split()[0])"],
                                   capture_output=True, text=True, timeout=60)
                check(f"装好的 Python 跑得起来，有 sqlite3 / ssl / ctypes：{want}", v.returncode == 0 and v.stdout.strip() == want, (v.stdout, v.stderr))
                if a.platform:
                    m = subprocess.run([str(py), "-I", "-c", "import platform; print(platform.machine())"], capture_output=True, text=True, timeout=60)
                    want_m = {"x64": "x86_64", "arm64": "arm64"}.get(a.platform.split("-")[1])
                    check(f"装好的 Python 是 {a.platform} 的（platform.machine() = {want_m}）", m.stdout.strip() in (want_m, "AMD64"), (m.stdout, m.stderr))
                sys.path.insert(0, str(ROOT / "packaging"))
                import build as B   # noqa: E402
                kind = B.unpack_kind(C.platform_key())
                core = B.build_core([C.platform_key()], work / "core", version="0.0.0-ci", check=False)[C.platform_key()]
                res = B.self_check(work / "core" / core["file"], kind, python=str(py))
                print(json.dumps({k: res.get(k) for k in ("ok", "problems", "tools", "modules", "import_missing")}, ensure_ascii=False, indent=1))
                check(f"装好的 Python 跑 core 自检：doctor、mcp tools/list（{res.get('tools')} 个工具）、import studio 的模块",
                      res.get("ok") and res.get("tools"), res.get("problems"))
                # 许可文件在包里哪儿（组件清单 notice.texts 要写对；独立构建还带着 OpenSSL 等库）
                proot = installed["python"] / want / (spec.get("root") or "")
                lic = sorted(str(p.relative_to(proot)) for p in proot.rglob("*")
                             if p.is_file() and re.search(r"(?i)licen[cs]e|copying|notice", p.name) and "site-packages" not in p.parts)
                print(f"Python 包里的许可文件（{len(lic)} 个）：", json.dumps(lic[:80], ensure_ascii=False, indent=1))
                texts = spec.get("notice_texts") or (C.get("python").get("notice") or {}).get("texts") or []
                check(f"清单写的许可文本在包里：{texts}", all((proot / t).is_file() for t in texts), lic[:20])
                # 静态链进 Python 的库和版本（许可声明要逐个列）
                libs = subprocess.run([str(py), "-I", "-c", (
                    "import ssl, sqlite3, zlib, lzma, ctypes, _decimal, bz2, sys\n"
                    "print('OpenSSL', ssl.OPENSSL_VERSION); print('SQLite', sqlite3.sqlite_version); print('zlib', zlib.ZLIB_RUNTIME_VERSION)\n"
                    "print('libmpdec', _decimal.__libmpdec_version__)\n"
                    "try:\n import _ctypes; print('libffi', getattr(_ctypes, '__version__', '?'))\nexcept Exception as e: print('libffi', e)\n"
                    "try:\n import readline; print('readline', readline._READLINE_LIBRARY_VERSION, getattr(readline, 'backend', ''))\nexcept Exception as e: print('readline', e)\n"
                    "try:\n import tkinter; print('Tcl/Tk', tkinter.TclVersion, tkinter.TkVersion)\nexcept Exception as e: print('Tcl/Tk', e)\n"
                    "import sysconfig; print('CONFIG_ARGS', sysconfig.get_config_var('CONFIG_ARGS'))")],
                    capture_output=True, text=True, timeout=60)
                print("Python 里带的库：\n" + libs.stdout.strip()[-3000:], libs.stderr.strip()[-500:])
                # 证书：Hub、更新、生图都走 HTTPS。独立构建的 Python 自带 OpenSSL，找不到系统证书就得带 certifi（开发文档 R-3）
                tls = subprocess.run([str(py), "-I", "-c",
                                      "import ssl, urllib.request; print(ssl.get_default_verify_paths()); "
                                      "r = urllib.request.urlopen('https://nodejs.org/dist/index.json', timeout=30); print(r.status)"],
                                     capture_output=True, text=True, timeout=90)
                print(tls.stdout.strip(), tls.stderr.strip()[-600:])
                check("装好的 Python 不带 certifi 也能验 HTTPS 证书（默认设置连 nodejs.org）",
                      tls.returncode == 0 and tls.stdout.strip().endswith("200"), tls.stderr.strip()[-300:])
                if a.out:
                    a.out.mkdir(parents=True, exist_ok=True)
                    (a.out / "python_core_check.json").write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")

        code, out = mediar("runtime", "list")
        print(out.strip())
    finally:
        shutil.rmtree(home, ignore_errors=True)
        shutil.rmtree(work, ignore_errors=True)

    failed = [l for l, ok in checks if not ok]
    print("全部通过" if not failed else f"有 {len(failed)} 项没过")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
