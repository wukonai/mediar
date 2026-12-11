"""`packaging/build.py runtime`：形态 2 的离线安装包（开发文档 R-8）。不联网，约半分钟。

Linux 上没有批过的 Python 组件，测试用一个假的（tar.gz 里一个 `python/bin/python3`，转给跑测试的 Python），
清单是仓库清单加上这个假组件的 linux-x64 / mac-arm64 / win-x64 三个平台。

1. 出两遍逐字节一样；包里有 bundle.json、bootstrap.py、两个 sh 脚本、components/ 下的原包，没有 ps1；
   Windows 的包里是 ps1（带 BOM、CRLF），没有 sh，bundle.json 的 boot_python 是 python.exe。
2. `sh install.sh --home <目录>`：python、core 装进 runtime/，`bin/mediar` 能跑 `doctor --json`、`runtime list`，
   找的是装好的 Python 和 core；写 install.json；~/.profile 加一段 PATH，再装一遍不重复、组件报「已经装过」。
3. 出包时拒绝：缺 python、清单里没校验值、包和校验值对不上、清单里没这个组件；退出码 2，不出包。
4. 平台不对（mac-arm64 的包在 Linux 上装）：引导脚本停下，说是哪个平台的包，什么都没装。
5. `bin/mediar-uninstall.sh`：删 runtime/、extensions/、bin/、install.json，留登录（auth/），去掉 ~/.profile 那段；
   重装后 `--purge` 整个 MEDIAR_HOME 删掉。
6. 带拆参考视频扩展（假的 wheel 和模型，MEDIAR_RESEARCH_LOCK 换锁文件）：`research-files` 经本机镜像下好、重跑不重下；
   `runtime --research` 包里有 extensions/research/ 和 bundle.json 的 extensions；缺文件、文件对不上都拒绝；
   install.sh 装上扩展（自检过、许可记成随安装包装的，`mediar ext list` 看得到），重装报已经装过；卸载连扩展一起删。

用法：python3 -X utf8 -I scripts/ci/test_build_runtime.py
"""
import hashlib
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
PY = [sys.executable, "-X", "utf8", "-I"]
BUILD = [*PY, str(ROOT / "packaging" / "build.py")]


def sha(p):
    import hashlib
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def fake_python(td: Path):
    """假的 Python 组件：mac / Linux 是 tar.gz（python/bin/python3），Windows 是 zip（python.exe），都只是转给本机的 Python。"""
    script = f"#!/bin/sh\nexec {sys.executable} \"$@\"\n".encode()
    tgz = td / "fake-python-linux.tar.gz"
    with tarfile.open(tgz, "w:gz") as t:
        ti = tarfile.TarInfo("python/bin/python3")
        ti.size, ti.mode = len(script), 0o755
        t.addfile(ti, io.BytesIO(script))
    z = td / "fake-python-win.zip"
    with zipfile.ZipFile(z, "w") as f:
        f.writestr("python.exe", b"MZ fake")
    return tgz, z


def fake_wheel(name, files):
    raw = io.BytesIO()
    with zipfile.ZipFile(raw, "w") as z:
        for fn, data in sorted({**files, f"{name}-1.0.dist-info/METADATA": f"Name: {name}\nVersion: 1.0\n"}.items()):
            z.writestr(zipfile.ZipInfo(fn, (2020, 1, 1, 0, 0, 0)), data)
    return raw.getvalue()


def fake_research(td: Path, plat: str = "linux-x64"):
    """假的拆参考视频扩展：两个 wheel（过得了 launch.py --check）、两个模型文件，锁文件写跑测试的 Python 的版本与指定平台。
    返回 (锁文件, {相对路径: 内容})，相对路径同 research-files 的摆法。"""
    fw = ('import av, huggingface_hub\n__version__ = "9.9.fake"\n'
          'class WhisperModel:\n    def __init__(self, path, **kw):\n        import os\n'
          '        if not os.path.isfile(os.path.join(path, "model.bin")): raise RuntimeError("no model.bin")\n')
    wheels = {
        "fakecore-1.0-py3-none-any.whl": fake_wheel("fakecore", {
            **{f"{m}/__init__.py": '__version__ = "0.fake"\n' for m in ("numpy", "PIL", "ctranslate2", "onnxruntime")}}),
        "faster_whisper-1.0-py3-none-any.whl": fake_wheel("faster_whisper", {
            "faster_whisper/__init__.py": fw, "faster_whisper/vad.py": "def get_vad_model():\n    return object()\n"}),
    }
    model = {"config.json": b'{"fake": true}\n', "model.bin": os.urandom(200_000)}
    h = lambda b: hashlib.sha256(b).hexdigest()   # noqa: E731
    ws = [{"name": fn.split("-")[0].replace("_", "-"), "version": "1.0", "file": fn, "url": f"https://files.pythonhosted.org/packages/aa/{fn}",
           "sha256": h(b), "size": len(b), "license": "MIT"} for fn, b in wheels.items()]
    lock = {"schema": "mediar.research-ext/1", "python": f"{sys.version_info[0]}.{sys.version_info[1]}",
            "sources": {"pypi": "https://files.pythonhosted.org", "hf": "https://huggingface.co"},
            "platforms": {plat: {"wheels": ws, "size": sum(w["size"] for w in ws)}},
            "model": {"name": "whisper-small", "repo": "fake/whisper", "revision": "r1", "license": "MIT", "size": sum(map(len, model.values())),
                      "files": [{"path": fn, "url": f"https://huggingface.co/fake/whisper/resolve/r1/{fn}", "sha256": h(b), "size": len(b)}
                                for fn, b in model.items()]}}
    lp = td / "research-lock.json"
    lp.write_text(json.dumps(lock), encoding="utf-8")
    return lp, {**wheels, **{f"whisper-small/{fn}": b for fn, b in model.items()}}


def serve(files):
    """本机的假镜像：/pypi/packages/aa/<wheel>、/hf/fake/whisper/resolve/r1/<模型文件>。返回 (地址, 访问记录)。"""
    hits = []

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            hits.append(self.path)
            body = files.get(self.path)
            self.send_response(200 if body is not None else 404)
            self.send_header("Content-Length", str(len(body or b"")))
            self.end_headers()
            self.wfile.write(body or b"")

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{srv.server_address[1]}", hits


def run(cmd, env=None, cwd=None):
    p = subprocess.run(cmd, env=env, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)
    return p.returncode, p.stdout + p.stderr


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    checks = []

    def check(label, ok, detail=""):
        checks.append(bool(ok))
        print(f"[{'PASS' if ok else 'FAIL'}] {label}" + (f"：{str(detail)[-1500:]}" if detail and not ok else ""), flush=True)

    with tempfile.TemporaryDirectory(prefix="mediar_rt_bundle_") as td:
        td = Path(td)
        core_dir = td / "core"
        code, out = run([*BUILD, "core", "--platform", "linux-x64", "--platform", "win-x64", "--platform", "mac-arm64",
                         "--out", str(core_dir), "--manifest-out", str(td / "core-manifest.json"), "--no-check"])
        assert code == 0, out
        tgz, z = fake_python(td)
        man = json.loads((ROOT / "packaging" / "components.json").read_text(encoding="utf-8"))
        py = next(c for c in man["components"] if c["name"] == "python")
        py["platforms"] = {
            "linux-x64": {"unpack": "tar.gz", "root": "python", "entries": {"python": "bin/python3"}, "sha256": sha(tgz), "version": "3.12-test"},
            "mac-arm64": {"unpack": "tar.gz", "root": "python", "entries": {"python": "bin/python3"}, "sha256": sha(tgz), "version": "3.12-test"},
            "win-x64": {"unpack": "zip", "root": "", "entries": {"python": "python.exe"}, "sha256": sha(z), "version": "3.12-test"},
        }
        (td / "py-manifest.json").write_text(json.dumps(man, ensure_ascii=False), encoding="utf-8")
        mans = ["--manifest", str(td / "core-manifest.json"), "--manifest", str(td / "py-manifest.json")]
        core_pkg = {p: next(f for f in core_dir.glob(f"mediar-core-*-{p}.*") if not f.name.endswith(".json"))
                    for p in ("linux-x64", "win-x64", "mac-arm64")}

        def bundle(plat, out_dir, python=None, extra=()):
            return run([*BUILD, "runtime", "--platform", plat, "--core", str(core_pkg[plat]),
                        "--python", str(python or (z if plat == "win-x64" else tgz)), "--out", str(out_dir), *mans, *extra])

        # 1
        c1, o1 = bundle("linux-x64", td / "b1")
        c2, o2 = bundle("linux-x64", td / "b2")
        lin = next((td / "b1").glob("*.tar.gz"))
        same = c1 == c2 == 0 and lin.read_bytes() == next((td / "b2").glob("*.tar.gz")).read_bytes()
        with tarfile.open(lin) as t:
            names = sorted(n.split("/", 1)[1] for n in t.getnames())
            sh_exec = all(t.getmember(n).mode & 0o111 for n in t.getnames() if n.endswith(".sh"))
        cw, ow = bundle("win-x64", td / "bw")
        win = next((td / "bw").glob("*.zip"), None)
        wnames, ps_ok, wboot = [], False, None
        if win:
            with zipfile.ZipFile(win) as f:
                wnames = sorted(n.split("/", 1)[1] for n in f.namelist())
                ps = [f.read(n) for n in f.namelist() if n.endswith(".ps1")]
                ps_ok = len(ps) == 2 and all(b.startswith(b"\xef\xbb\xbf") and b"\r\n" in b and b"\n" not in b.replace(b"\r\n", b"") for b in ps)
                wboot = json.loads(f.read(next(n for n in f.namelist() if n.endswith("bundle.json"))))["boot_python"]
        check("1. 出两遍一样；Linux 包有 bundle.json、引导、sh 脚本、原包，没有 ps1；Windows 包是 ps1（BOM、CRLF），boot_python 是 python.exe",
              same and sh_exec and {"bundle.json", "bundle.env", "bootstrap.py", "install.sh", "uninstall.sh"} <= set(names)
              and sum(n.startswith("components/") for n in names) == 2 and not any(n.endswith(".ps1") for n in names)
              and cw == 0 and {"install.ps1", "uninstall.ps1", "bundle.json"} <= set(wnames)
              and not any(n.endswith(".sh") for n in wnames) and ps_ok and wboot == "python.exe",
              (o1, o2, names, ow, wnames, ps_ok, wboot))

        # 2（在本机 POSIX 平台装本机平台的包；第 4 项测另一个平台的包在本机被拒）
        from studio import components as C
        here = C.platform_key() or "linux-x64"
        host_plat = here if here in ("linux-x64", "mac-arm64") else "linux-x64"
        other_plat = "linux-x64" if host_plat == "mac-arm64" else "mac-arm64"
        if host_plat == "linux-x64":
            host_tgz = lin
        else:
            ch_host, _ = bundle(host_plat, td / "b_host")
            assert ch_host == 0
            host_tgz = next((td / "b_host").glob("*.tar.gz"))
        ex = td / "ex"
        ex.mkdir()
        with tarfile.open(host_tgz) as t:
            t.extractall(ex, filter="data")
        bdir = next(ex.iterdir())
        fake_home = td / "user"
        fake_home.mkdir()
        mh = td / "mh"
        env = {"PATH": f"{Path(sys.executable).parent}:/usr/bin:/bin", "HOME": str(fake_home), "LANG": "en_US.UTF-8", "PYTHONIOENCODING": "utf-8"}
        ci, oi = run(["sh", str(bdir / "install.sh"), "--home", str(mh)], env=env)
        dc, do = run([str(mh / "bin" / "mediar"), "doctor", "--json"], env=env)
        try:
            doc = json.loads(do)
        except ValueError:
            doc = {}
        lc, lo = run([str(mh / "bin" / "mediar"), "runtime", "list"], env=env)
        rec = json.loads((mh / "install.json").read_text(encoding="utf-8")) if (mh / "install.json").is_file() else {}
        ci2, oi2 = run(["sh", str(bdir / "install.sh"), "--home", str(mh)], env=env)
        rc_file = fake_home / (".zprofile" if sys.platform == "darwin" else ".profile")
        prof = rc_file.read_text(encoding="utf-8") if rc_file.is_file() else ""
        core_dir_inst = mh / "runtime" / "core"
        check("2. install.sh 装好 python、core，bin/mediar 跑得了 doctor 和 runtime list；PATH 只加一次，重装报已经装过",
              ci == 0 and doc.get("python", {}).get("source") is not None and lc == 0 and "core" in lo and "python" in lo
              and (core_dir_inst / "current.txt").is_file() and (core_dir_inst / "mediar.py").is_file()
              and (mh / "runtime" / "python" / "current.txt").read_text().strip() == "3.12-test"
              and [r["name"] for r in rec.get("components", [])] == ["python", "core"]
              and ci2 == 0 and oi2.count("已经装过") == 2 and prof.count("# >>> mediar >>>") == 1 and (str((mh / "bin").resolve()) in prof or f"{mh}/bin" in prof),
              (oi, do[-600:], lo, rec, oi2, prof))

        # 3
        bad_dir = td / "bad"
        r_nopy, o_nopy = run([*BUILD, "runtime", "--platform", "linux-x64", "--core", str(core_pkg["linux-x64"]), "--out", str(bad_dir), *mans])
        r_nosha, o_nosha = bundle("linux-x64", bad_dir, extra=["--component", f"node={tgz}"])   # 清单里 Linux 的 node 没批、没校验值
        r_mis, o_mis = bundle("linux-x64", bad_dir, python=z)
        r_unk, o_unk = bundle("linux-x64", bad_dir, extra=["--component", f"nosuch={tgz}"])
        check("3. 出包拒绝：缺 python、清单没校验值、包和校验值对不上、没这个组件（退出码 2，不出包）",
              r_nopy == 2 and r_nosha == 2 and "校验值" in o_nosha and r_mis == 2 and "对不上" in o_mis
              and r_unk == 2 and "nosuch" in o_unk and not list(bad_dir.glob("*.tar.gz")),
              (r_nopy, o_nopy[-200:], r_nosha, o_nosha, r_mis, o_mis, r_unk, o_unk))

        # 4
        cm, om = bundle(other_plat, td / "bm")
        exm = td / "exm"
        exm.mkdir()
        with tarfile.open(next((td / "bm").glob("*.tar.gz"))) as t:
            t.extractall(exm, filter="data")
        mh2 = td / "mh2"
        r4, o4 = run([*PY, str(next(exm.iterdir()) / "bootstrap.py"), "--bundle", str(next(exm.iterdir())), "--home", str(mh2)], env=env)
        check("4. 异机平台的包在本机上装：停下说是哪个平台的包，什么都没装",
              cm == 0 and r4 == 2 and other_plat in o4 and not (mh2 / "runtime").exists(), (om, r4, o4))

        # 5
        (mh / "auth").mkdir(exist_ok=True)
        (mh / "auth" / "session.json").write_text("{}", encoding="utf-8")
        r5, o5 = run(["sh", str(mh / "bin" / "mediar-uninstall.sh")], env=env)
        prof2 = rc_file.read_text(encoding="utf-8") if rc_file.is_file() else ""
        kept = (mh / "auth" / "session.json").is_file() and not (mh / "runtime").exists() and not (mh / "bin").exists() \
            and not (mh / "install.json").exists() and "mediar" not in prof2
        ci3, _ = run(["sh", str(bdir / "install.sh"), "--home", str(mh), "--no-path"], env=env)
        r6, o6 = run(["sh", str(mh / "bin" / "mediar-uninstall.sh"), "--purge"], env=env)
        check("5. 卸载删程序留登录、去掉 PATH 那段；重装（--no-path 不碰 profile）后 --purge 整个删掉",
              r5 == 0 and kept and ci3 == 0 and "mediar" not in (rc_file.read_text(encoding="utf-8") if rc_file.is_file() else "")
              and r6 == 0 and not mh.exists(), (o5, prof2, o6))

        # 6
        lock, rfiles = fake_research(td, plat=host_plat)
        base, hits = serve({**{f"/pypi/packages/aa/{k}": v for k, v in rfiles.items() if k.endswith(".whl")},
                            **{f"/hf/fake/whisper/resolve/r1/{k.split('/', 1)[1]}": v for k, v in rfiles.items() if not k.endswith(".whl")}})
        renv = {**os.environ, "MEDIAR_RESEARCH_LOCK": str(lock), "NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"}
        rdir = td / "research-files"
        mirrors = ["--pypi-mirror", f"{base}/pypi", "--hf-mirror", f"{base}/hf"]
        f1, fo1 = run([*BUILD, "research-files", "--platform", host_plat, "--out", str(rdir), *mirrors], env=renv)
        n_hits = len(hits)
        f2, fo2 = run([*BUILD, "research-files", "--platform", host_plat, "--out", str(rdir), *mirrors], env=renv)
        got_all = all((rdir / k).is_file() and (rdir / k).read_bytes() == v for k, v in rfiles.items())

        def rbundle(out_dir, research):
            return run([*BUILD, "runtime", "--platform", host_plat, "--core", str(core_pkg[host_plat]), "--python", str(tgz),
                        "--out", str(out_dir), "--research", str(research), *mans], env=renv)

        cr, orr = rbundle(td / "br", rdir)
        rb = next((td / "br").glob("*.tar.gz"), None)
        rnames, rinfo = [], {}
        if rb:
            with tarfile.open(rb) as t:
                rnames = sorted(n.split("/", 1)[1] for n in t.getnames())
                rinfo = json.load(t.extractfile(next(n for n in t.getnames() if n.endswith("/bundle.json"))))
        miss, corrupt = td / "r-miss", td / "r-bad"
        for d in (miss, corrupt):
            d.mkdir()
            for k, v in rfiles.items():
                (d / k).parent.mkdir(parents=True, exist_ok=True)
                (d / k).write_bytes(v)
        (miss / "whisper-small" / "model.bin").unlink()
        (corrupt / "whisper-small" / "model.bin").write_bytes(b"x" + rfiles["whisper-small/model.bin"][1:])
        cmiss, omiss = rbundle(td / "br-miss", miss)
        cbad, obad = rbundle(td / "br-bad", corrupt)
        check("6a. research-files 经镜像下好、重跑不重下；runtime --research 带上 extensions/research/；缺文件、对不上都拒绝",
              f1 == 0 and f2 == 0 and got_all and n_hits == len(rfiles) and len(hits) == n_hits
              and cr == 0 and {f"extensions/research/{k}" for k in rfiles} <= set(rnames) and "扩展：research" in orr
              and rinfo.get("extensions", {}).get("research", {}).get("files") == len(rfiles)
              and cmiss == 2 and "model.bin" in omiss and cbad == 2 and "对不上" in obad and not list((td / "br-bad").glob("*.tar.gz")),
              (fo1, fo2, n_hits, len(hits), orr, rnames, cmiss, omiss, cbad, obad))

        exr = td / "exr"
        exr.mkdir()
        with tarfile.open(rb) as t:
            t.extractall(exr, filter="data")
        rbdir = next(exr.iterdir())
        mh3 = td / "mh3"
        ienv = {**env, "MEDIAR_RESEARCH_LOCK": str(lock)}
        ri, roi = run(["sh", str(rbdir / "install.sh"), "--home", str(mh3), "--no-path"], env=ienv)
        meta_p = mh3 / "extensions" / "research" / "mediar-ext.json"
        meta = json.loads(meta_p.read_text(encoding="utf-8")) if meta_p.is_file() else {}
        el, elo = run([str(mh3 / "bin" / "mediar"), "ext", "list"], env=ienv)
        rec3 = json.loads((mh3 / "install.json").read_text(encoding="utf-8")) if (mh3 / "install.json").is_file() else {}
        has_model = (mh3 / "extensions" / "research" / "models" / "whisper-small" / "model.bin").is_file()
        ri2, roi2 = run(["sh", str(rbdir / "install.sh"), "--home", str(mh3), "--no-path"], env=ienv)
        ru, rou = run(["sh", str(mh3 / "bin" / "mediar-uninstall.sh")], env=ienv)
        check("6b. install.sh 一起装上扩展（自检过、许可记成随安装包装的、ext list 看得到），重装报已经装过；卸载连扩展一起删",
              ri == 0 and meta.get("license", {}).get("via") == "installer" and meta.get("check", {}).get("placeholders") == ["av", "huggingface_hub"]
              and has_model
              and el == 0 and "装离线安装包时同意了许可" in elo
              and [r["name"] for r in rec3.get("components", [])] == ["python", "core", "research"]
              and ri2 == 0 and roi2.count("已经装过") == 3 and ru == 0 and not (mh3 / "extensions").exists(),
              (roi, meta, elo, rec3, roi2, rou))

    print("全部通过" if all(checks) else f"有 {checks.count(False)} 项没过")
    return 0 if all(checks) else 1


if __name__ == "__main__":
    sys.exit(main())
