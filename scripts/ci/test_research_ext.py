"""`mediar ext install research`（拆参考视频扩展，studio/extensions.py）的离线测试：本机起一个假的 PyPI 文件站 + Hugging Face，
锁文件换成测试自己写的（开发版认 MEDIAR_RESEARCH_LOCK），wheel 是现场拼的几个假包。不联网，不装真的 faster-whisper。

1. 不是终端、没加 --accept-license：先打出要下什么（PyPI、Hugging Face、不装 PyAV），不装，退出码 4，没下任何东西。
2. --accept-license + 两个镜像：装好；wheel 的 .data/purelib 并进 site、.data/scripts 不解；模型在 models/whisper-small；
   自检里 av、huggingface_hub 是占位模块；mediar-ext.json 记着 flag 和那段话的 sha256；.downloads 里不留 wheel、模型挪走了；
   `ext list`、`doctor --json` 报已装、能用。
3. MCP 的 _research_python：用跑 mediar 的 Python + 扩展的 site，MEDIAR_WHISPER_MODEL 指到扩展的模型。
4. 镜像上的文件和锁文件对不上：退出码 1、报校验不过和镜像提示；原来装好的不动，没有 .staging-* 留下。
5. 自检不过：退出码 1；挪走的模型文件放回 .downloads；修好再装不重下模型。
6. --from <目录>：不联网装好（wheel 按文件名、模型在 whisper-small/ 下）。
7. wheel 里有 ../：拒绝，包外没多文件。Python 版本不对：不下就报。没有本平台：退出码 3。
8. MCP 的 mediar_runtime(install, component="research")：后台装、wait 等到、记成 agent；Remotion 不许 agent 装；
   没装时 dissect 报 [research_deps_missing]，下一步是 mediar_runtime 装 research。
   8b. Windows 缺 / 旧的 VC++ 运行库（探测换成假的）：下载前报 vc_runtime、带微软的地址；mediar_runtime 当场报
   [vc_runtime_missing]、不起后台安装；装好的报用不了。真的探测在 Windows 上要找到四个 DLL、msvcp140 ≥ 14.40。
   8c. 锁文件给本平台带了 VC++ 运行库（Windows 的 msvc-runtime）：系统没有也照装，只取那两个 DLL 进 vcrt/、记版本和 sha256，
   能用；vcrt 少了文件算没装好；wheel 里的 DLL 对不上锁文件不装。
9. 发行版不认 MEDIAR_RESEARCH_LOCK；uninstall 删掉，再删报没装。

用法：python3 -X utf8 -I scripts/ci/test_research_ext.py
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
sys.path.insert(0, str(ROOT / "scripts"))
TMP = Path(tempfile.mkdtemp(prefix="mediar-research-ext-test-")).resolve()   # Windows 的临时目录是短文件名（RUNNER~1），MEDIAR_HOME 会被展开
os.environ["MEDIAR_HOME"] = str(TMP / "home")   # 不碰跑测试的人自己的 ~/.mediar
from studio import _build, components as C, extensions as E  # noqa: E402

MEDIAR = [sys.executable, "-X", "utf8", "-I", str(ROOT / "scripts" / "mediar.py")]
PLAT = C.platform_key()
PY = f"{sys.version_info[0]}.{sys.version_info[1]}"
results = []


def check(name, ok, detail=""):
    results.append(bool(ok))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + ("" if ok else f"：{str(detail)[:800]}"))


def sha(b):
    return hashlib.sha256(b).hexdigest()


FW_OK = ('import av, huggingface_hub\n__version__ = "9.9.fake"\n'
         'class WhisperModel:\n    def __init__(self, path, **kw):\n        import os\n'
         '        if not os.path.isfile(os.path.join(path, "model.bin")): raise RuntimeError("no model.bin")\n')
VAD_OK = "def get_vad_model():\n    return object()\n"


def wheel(name, files):
    raw = io.BytesIO()
    with zipfile.ZipFile(raw, "w") as z:
        for fn, data in sorted(files.items()):
            zi = zipfile.ZipInfo(fn, (2020, 1, 1, 0, 0, 0))
            z.writestr(zi, data)
        z.writestr(zipfile.ZipInfo(f"{name}-1.0.dist-info/METADATA", (2020, 1, 1, 0, 0, 0)), f"Name: {name}\nVersion: 1.0\n")
    return raw.getvalue()


def good_wheels(vad=VAD_OK):
    core = wheel("fakecore", {
        "numpy/__init__.py": '__version__ = "0.np"\n', "PIL/__init__.py": '__version__ = "0.pil"\n',
        "ctranslate2/__init__.py": '__version__ = "0.ct2"\n', "onnxruntime/__init__.py": '__version__ = "0.ort"\n',
        "fakecore-1.0.data/purelib/purelib_mod.py": "X = 1\n", "fakecore-1.0.data/scripts/evil.sh": "#!/bin/sh\necho evil\n"})
    fw = wheel("faster_whisper", {"faster_whisper/__init__.py": FW_OK, "faster_whisper/vad.py": vad})
    return {"fakecore-1.0-py3-none-any.whl": core, "faster_whisper-1.0-py3-none-any.whl": fw}


MODEL = {"config.json": b'{"fake": true}\n', "model.bin": os.urandom(300_000)}


class Site:
    """假的 files.pythonhosted.org + huggingface.co：/pypi/packages/aa/bb/<wheel>、/hf/fake/whisper/resolve/r1/<文件>。"""

    def __init__(self):
        self.files, self.hits = {}, []
        srv = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                path = self.path.split("?")[0]
                srv.hits.append(path)
                body = srv.files.get(path)
                if body is None:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def serve(self, wheels, model):
        for fn, b in wheels.items():
            self.files[f"/pypi/packages/aa/bb/{fn}"] = b
        for fn, b in model.items():
            self.files[f"/hf/fake/whisper/resolve/r1/{fn}"] = b

    def base(self):
        return f"http://127.0.0.1:{self.port}"


VC_FILES = {"msvcp140.dll": b"MZ fake msvcp140\n" + os.urandom(2000), "msvcp140_1.dll": b"MZ fake msvcp140_1\n"}
VC_WHL = "msvc_runtime-14.44.1-cp312-cp312-win_amd64.whl"


def vc_wheel(files=VC_FILES):
    """假的 msvc-runtime：.data/data/ 和 .data/data/Scripts/ 各一份 DLL，加它自己的 .pyd 和用不到的运行库。"""
    entries = {f"msvc_runtime-14.44.1.data/data/{n}": b for n, b in files.items()}
    entries.update({f"msvc_runtime-14.44.1.data/data/Scripts/{n}": b for n, b in files.items()})
    entries.update({"msvc_runtime.cp312-win_amd64.pyd": b"pyd", "msvc_runtime-14.44.1.data/data/concrt140.dll": b"concrt"})
    return wheel("msvc_runtime", entries)


def vc_entry(whl, files=VC_FILES):
    return {"name": "msvc-runtime", "version": "14.44.1", "file": VC_WHL, "url": f"https://files.pythonhosted.org/packages/aa/bb/{VC_WHL}",
            "sha256": sha(whl), "size": len(whl), "license": "微软 Visual C++ 可再发行文件",
            "files": [{"name": n, "member": f"msvc_runtime-14.44.1.data/data/{n}", "sha256": sha(b), "size": len(b),
                       "version": "14.44.35211.0"} for n, b in files.items()]}


def write_lock(path, wheels, model, python=PY, plat=PLAT, vc=None):
    ws = [{"name": fn.split("-")[0].replace("_", "-"), "version": "1.0", "file": fn,
           "url": f"https://files.pythonhosted.org/packages/aa/bb/{fn}", "sha256": sha(b), "size": len(b), "license": "MIT"}
          for fn, b in wheels.items()]
    doc = {"schema": "mediar.research-ext/1", "python": python,
           "sources": {"pypi": "https://files.pythonhosted.org", "hf": "https://huggingface.co"},
           "platforms": {plat: {"wheels": ws, "size": sum(w["size"] for w in ws) + (vc["size"] if vc else 0),
                                **({"vc_runtime": vc} if vc else {})}},
           "model": {"name": "whisper-small", "repo": "fake/whisper", "revision": "r1", "license": "MIT",
                     "files": [{"path": fn, "url": f"https://huggingface.co/fake/whisper/resolve/r1/{fn}", "sha256": sha(b),
                                "size": len(b)} for fn, b in model.items()],
                     "size": sum(len(b) for b in model.values())}}
    Path(path).write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    return path


def env(home, lock, **extra):
    e = {k: v for k, v in os.environ.items() if k not in ("MEDIAR_PYPI_MIRROR", "MEDIAR_HF_MIRROR", "MEDIAR_RESEARCH_PYTHON",
                                                            "MEDIAR_WHISPER_MODEL")}
    e.update({"MEDIAR_HOME": str(home), "MEDIAR_RESEARCH_LOCK": str(lock), **extra})
    no = "127.0.0.1,localhost"
    e["NO_PROXY"] = e["no_proxy"] = no + ("," + e["NO_PROXY"] if e.get("NO_PROXY") else "")
    return e


def run(home, lock, *args, **extra):
    return subprocess.run([*MEDIAR, *args], env=env(home, lock, **extra), capture_output=True, text=True, encoding="utf-8",
                          stdin=subprocess.DEVNULL, timeout=600)


def staging_left(home):
    d = Path(home) / "extensions"
    return sorted(p.name for p in d.glob(".staging-*")) if d.is_dir() else []


def use(home, lock):
    """进程里的 studio 模块按这两个环境变量找 MEDIAR_HOME 和锁文件。"""
    os.environ["MEDIAR_HOME"] = str(home)
    os.environ["MEDIAR_RESEARCH_LOCK"] = str(lock)


def main():
    site = Site()
    mirrors = ["--pypi-mirror", site.base() + "/pypi", "--hf-mirror", site.base() + "/hf"]
    wheels = good_wheels()
    site.serve(wheels, MODEL)
    lock1 = write_lock(TMP / "lock1.json", wheels, MODEL)
    home = TMP / "h1"

    # 1. 不是终端、没同意
    r = run(home, lock1, "ext", "install", "research", *mirrors)
    check("不是终端、没加 --accept-license：退出码 4，先打出要下什么", r.returncode == 4 and "PyPI" in r.stderr
          and "huggingface.co" in r.stderr and "不装 PyAV" in r.stderr and "--accept-license" in r.stderr, (r.returncode, r.stderr))
    check("……没下任何东西、没建扩展目录", not site.hits and not (home / "extensions" / "research").exists(), site.hits)

    # 2. 装好
    r = run(home, lock1, "ext", "install", "research", "--accept-license", *mirrors)
    ext = home / "extensions" / "research"
    meta = json.loads((ext / "mediar-ext.json").read_text(encoding="utf-8")) if (ext / "mediar-ext.json").is_file() else {}
    check("--accept-license + 镜像：装好", r.returncode == 0 and "装好了 research" in r.stdout, r.stdout + r.stderr)
    check("wheel 解进 site：包、.data/purelib 并进来，.data/scripts 不解",
          (ext / "site" / "numpy" / "__init__.py").is_file() and (ext / "site" / "purelib_mod.py").is_file()
          and not list(ext.rglob("evil.sh")) and (ext / "site" / "faster_whisper" / "vad.py").is_file())
    check("模型在 models/whisper-small，和锁文件一样", (ext / "models" / "whisper-small" / "model.bin").read_bytes() == MODEL["model.bin"])
    use(home, lock1)
    check("mediar-ext.json：flag、那段话的 sha256、Python 版本、平台、版本",
          meta.get("license", {}).get("via") == "flag" and meta["license"]["notice_sha256"] == E.notice_sha256("research")
          and meta.get("python", {}).get("version") == PY and meta.get("platform") == PLAT
          and meta.get("wheels", {}).get("faster-whisper") == "1.0", meta)
    check("自检：av、huggingface_hub 是占位模块，包从扩展里 import", meta.get("check", {}).get("placeholders") == ["av", "huggingface_hub"]
          and meta["check"].get("faster_whisper") == "9.9.fake" and meta["check"].get("numpy") == "0.np", meta.get("check"))
    check("从两个镜像下（路径照抄原地址）", "/pypi/packages/aa/bb/fakecore-1.0-py3-none-any.whl" in site.hits
          and "/hf/fake/whisper/resolve/r1/model.bin" in site.hits, site.hits)
    dl = home / "runtime" / ".downloads"
    left = sorted(p.name for p in dl.iterdir()) if dl.is_dir() else []
    check(".downloads 里不留 wheel，模型挪走了", not [n for n in left if not n.endswith(".lock")], left)
    check("没有 .staging-* 留下", not staging_left(home), staging_left(home))
    r = run(home, lock1, "ext", "list")
    check("ext list 报已装", "research" in r.stdout and "已装 faster-whisper 1.0" in r.stdout and "加 --accept-license" in r.stdout, r.stdout)
    r = run(home, lock1, "doctor", "--json")
    try:
        rs = json.loads(r.stdout)["runtime"]["extensions"]["research"]
    except (ValueError, KeyError, TypeError) as e:
        rs = {"error": f"{e}: {r.stdout[-300:]}"}
    check("doctor --json：extensions.research 已装、能用", rs.get("installed") is True and rs.get("usable") is True, rs)

    # 3. MCP 起拆参考视频用哪个 Python
    import mediar_mcp
    use(home, lock1)
    py, sd, ev, src = mediar_mcp.Skills(launch="auto")._research_python()
    check("MCP：用跑 mediar 的 Python + 扩展的 site，模型目录指到扩展，来源记 extension", py == sys.executable and sd == str(ext / "site")
          and ev.get("MEDIAR_WHISPER_MODEL") == str(ext / "models" / "whisper-small") and src == "extension",
          (py, sd, ev.get("MEDIAR_WHISPER_MODEL"), src))
    p = subprocess.run([sys.executable, "-I", "-X", "utf8", str(ROOT / "studio" / "research" / "launch.py"), sd, "--check", "-"],
                       capture_output=True, text=True, encoding="utf-8")
    check("launch.py 在扩展的 site 上跑得起来", p.returncode == 0 and '"placeholders": ["av", "huggingface_hub"]' in p.stdout,
          p.stdout + p.stderr)

    # 4. 镜像上的文件和锁文件对不上
    before = meta.get("installed_at")
    w2 = dict(wheels)
    w2["faster_whisper-1.0-py3-none-any.whl"] = wheel("faster_whisper", {"faster_whisper/__init__.py": FW_OK + "# v2\n",
                                                                         "faster_whisper/vad.py": VAD_OK})
    lock_bad = write_lock(TMP / "lock_bad.json", w2, MODEL)   # 锁文件要 v2，镜像上还是 v1
    r = run(home, lock_bad, "ext", "install", "research", "--accept-license", *mirrors)
    meta_now = json.loads((ext / "mediar-ext.json").read_text(encoding="utf-8"))
    check("对不上：退出码 1、报校验不过（这里大小也不同）、给镜像提示", r.returncode == 1
          and ("校验不过" in r.stderr or "大小不对" in r.stderr) and "hf-mirror" in r.stderr, r.stderr)
    check("……原来装好的不动，没有 .staging-*", meta_now.get("installed_at") == before and not staging_left(home), staging_left(home))

    # 5. 自检不过：模型放回 .downloads，修好再装不重下模型
    model2 = {"config.json": MODEL["config.json"], "model.bin": os.urandom(250_000)}
    w3 = good_wheels(vad="raise ImportError('vad 坏了')\n")
    site.serve(w3, model2)
    lock3 = write_lock(TMP / "lock3.json", w3, model2)
    r = run(home, lock3, "ext", "install", "research", "--accept-license", *mirrors)
    meta_now = json.loads((ext / "mediar-ext.json").read_text(encoding="utf-8"))
    check("自检不过：退出码 1、报起不来", r.returncode == 1 and "自检" in r.stderr and "vad 坏了" in r.stderr, r.stderr)
    check("……原来装好的不动，没有 .staging-*", meta_now.get("installed_at") == before and not staging_left(home)
          and (ext / "models" / "whisper-small" / "model.bin").read_bytes() == MODEL["model.bin"])
    check("……挪走的模型放回 .downloads", (dl / sha(model2["model.bin"])).is_file(), left)
    w4 = good_wheels()
    w4 = {"fakecore-1.0-py3-none-any.whl": w4["fakecore-1.0-py3-none-any.whl"],
          "faster_whisper-1.0-py3-none-any.whl": wheel("faster_whisper", {"faster_whisper/__init__.py": FW_OK + "# v4\n",
                                                                          "faster_whisper/vad.py": VAD_OK})}
    site.serve(w4, model2)
    lock4 = write_lock(TMP / "lock4.json", w4, model2)
    n_model_hits = site.hits.count("/hf/fake/whisper/resolve/r1/model.bin")
    r = run(home, lock4, "ext", "install", "research", "--accept-license", *mirrors)
    check("修好再装：装好、换成新的模型", r.returncode == 0 and (ext / "models" / "whisper-small" / "model.bin").read_bytes()
          == model2["model.bin"], r.stderr)
    check("……没有重下模型", site.hits.count("/hf/fake/whisper/resolve/r1/model.bin") == n_model_hits, site.hits[-6:])

    # 6. --from
    src = TMP / "from"
    (src / "whisper-small").mkdir(parents=True)
    for fn, b in wheels.items():
        (src / fn).write_bytes(b)
    for fn, b in MODEL.items():
        (src / "whisper-small" / fn).write_bytes(b)
    n = len(site.hits)
    r = run(TMP / "h2", lock1, "ext", "install", "research", "--accept-license", "--from", str(src))
    check("--from <目录>：不联网装好", r.returncode == 0 and len(site.hits) == n
          and (TMP / "h2" / "extensions" / "research" / "models" / "whisper-small" / "model.bin").is_file(), r.stderr)

    # 7. 不安全的 wheel、Python 版本不对、没有本平台
    bad = {"evil-1.0-py3-none-any.whl": wheel("evil", {"../escape.py": "x = 1\n"})}
    site.serve(bad, MODEL)
    r = run(TMP / "h3", write_lock(TMP / "lock_evil.json", bad, MODEL), "ext", "install", "research", "--accept-license", *mirrors)
    check("wheel 里有 ../：拒绝，包外没多文件", r.returncode == 1 and "跳出目录" in r.stderr
          and not list((TMP / "h3").rglob("escape.py")), r.stderr)
    n = len(site.hits)
    r = run(TMP / "h4", write_lock(TMP / "lock_py.json", wheels, MODEL, python="2.7"), "ext", "install", "research",
            "--accept-license", *mirrors)
    check("Python 版本不对：不下就报", r.returncode == 1 and "Python 2.7" in r.stderr and len(site.hits) == n, r.stderr)
    r = run(TMP / "h5", write_lock(TMP / "lock_plat.json", wheels, MODEL, plat="nowhere-x64"), "ext", "install", "research",
            "--accept-license")
    check("没有本平台：退出码 3", r.returncode == 3 and "没有这个平台" in r.stderr, (r.returncode, r.stderr))

    # 8. MCP 装、不许 agent 装 Remotion、没装时的报错
    site.serve(wheels, MODEL)
    use(TMP / "h6", lock1)
    sk = mediar_mcp.Skills(launch="auto")
    os.environ["MEDIAR_PYPI_MIRROR"], os.environ["MEDIAR_HF_MIRROR"] = site.base() + "/pypi", site.base() + "/hf"
    try:
        was = _build.RELEASE
        _build.RELEASE = True   # 开发机上可能有自己装了 faster-whisper 的 Python，发行版不找它们
        try:
            os.environ.pop("MEDIAR_RESEARCH_LOCK")   # 发行版本来就不认，这里只看报错的话
            sk._research_python()
            msg = ""
        except mediar_mcp.SkillError as e:
            msg = str(e)
        finally:
            _build.RELEASE = was
            os.environ["MEDIAR_RESEARCH_LOCK"] = str(lock1)
        check("没装：[research_deps_missing]，下一步是 mediar_runtime 装 research", msg.startswith("[research_deps_missing]")
              and 'component=\\"research\\"' in json.dumps(msg) and "MB" in msg, msg)
        started = sk.mediar_runtime("install", "research")
        done = sk.mediar_runtime("wait", timeout_s=60)
        m6 = json.loads((TMP / "h6" / "extensions" / "research" / "mediar-ext.json").read_text(encoding="utf-8"))
        check("mediar_runtime 后台装 research、wait 等到、记成 agent", started.get("started") is True and done["research"]["installed"]
              and m6["license"]["via"] == "agent" and "拆参考视频" in done.get("next", ""), (started, done))
        again = sk.mediar_runtime("install", "research")
        check("……再装说已经装好了", again.get("already") is True, again)
        try:
            sk.mediar_runtime("install", "remotion")
            ok = False
        except mediar_mcp.SkillError as e:
            ok = "终端" in str(e)
        check("Remotion 不许 agent 装", ok)

        # 8b. Windows 缺 / 旧的 VC++ 运行库：下载前就报，装好的也报用不了，agent 不替人装
        real = E.vc_runtime_probe()
        vc_ok = real["ok"] and (sys.platform != "win32" or (
            all(real["dlls"].get(n) for n in E.VC_DLLS)
            and tuple(map(int, real["dlls"]["msvcp140.dll"]["version"].split(".")[:2])) >= E.VC_MIN))
        check("真的 VC++ 运行库探测：Windows 上四个 DLL 都找到、msvcp140 ≥ 14.40（别的系统不查）", vc_ok, real)
        fake = {"ok": False, "dlls": {}, "problem": "这台 Windows 缺微软 VC++ 运行库（msvcp140_1.dll）"}
        orig = E.vc_runtime_probe
        E.vc_runtime_probe = lambda bundled=None: fake
        try:
            use(TMP / "h7", lock1)
            n = len(site.hits)
            try:
                E.install("research", "flag")
                code, msg = None, ""
            except E.ExtensionError as e:
                code, msg = e.code, str(e)
            check("缺 VC++ 运行库：下载前就报 vc_runtime，带微软的下载地址，什么都没下", code == "vc_runtime" and "msvcp140_1.dll" in msg
                  and E.VC_REDIST_URL in msg and len(site.hits) == n and not (TMP / "h7" / "extensions" / "research").exists(), (code, msg))
            sk7 = mediar_mcp.Skills(launch="auto")
            try:
                sk7.mediar_runtime("install", "research")
                msg = ""
            except mediar_mcp.SkillError as e:
                msg = str(e)
            check("……MCP 的 mediar_runtime 当场报 [vc_runtime_missing]，不起后台安装、不许 agent 替人装",
                  msg.startswith("[vc_runtime_missing]") and "不要替他下载安装" in msg and getattr(sk7, "_install_job", None) is None
                  and len(site.hits) == n, msg)
            use(TMP / "h6", lock1)
            rr = E.research_runtime()
            was = _build.RELEASE
            _build.RELEASE = True
            try:
                sk._research_python()
                msg = ""
            except mediar_mcp.SkillError as e:
                msg = str(e)
            finally:
                _build.RELEASE = was
            check("……已经装好的：research_runtime 报 vc_runtime，拆解报 [research_deps_missing] 让创作者自己装运行库",
                  rr.get("code") == "vc_runtime" and msg.startswith("[research_deps_missing]") and "VC++" in msg
                  and "不要替他下载安装" in msg, (rr, msg))

            # 8c. 锁文件给这个平台带了 VC++ 运行库：系统没有也照装，只取那两个 DLL 放进 vcrt/，记进 mediar-ext.json
            def probe(bundled=None):
                return ({"ok": True, "dlls": {}, "problem": None} if {"msvcp140.dll", "msvcp140_1.dll"} <= set(bundled or {})
                        else fake)
            E.vc_runtime_probe = probe
            vw = vc_wheel()
            site.serve({**wheels, VC_WHL: vw}, MODEL)
            lock_vc = write_lock(TMP / "lock_vc.json", wheels, MODEL, vc=vc_entry(vw))
            use(TMP / "h8", lock_vc)
            try:
                E.install("research", "flag")
                err = ""
            except E.ExtensionError as e:
                err = str(e)
            e8 = TMP / "h8" / "extensions" / "research"
            m8 = json.loads((e8 / "mediar-ext.json").read_text(encoding="utf-8")) if (e8 / "mediar-ext.json").is_file() else {}
            check("锁文件带 VC++ 运行库：系统没有也照装，只取那两个 DLL 放进 vcrt/、内容对", not err
                  and sorted(p.name for p in (e8 / "vcrt").iterdir()) == ["msvcp140.dll", "msvcp140_1.dll"]
                  and all((e8 / "vcrt" / n).read_bytes() == b for n, b in VC_FILES.items())
                  and not list((e8 / "site").rglob("msvc_runtime*")) and not list(e8.rglob("concrt140.dll")), err)
            check("……mediar-ext.json 记着运行库的版本和每个文件的 sha256，依赖表里有 msvc-runtime；下的 wheel 删掉",
                  (m8.get("vc_runtime") or {}).get("version") == "14.44.1"
                  and [f["sha256"] for f in m8["vc_runtime"]["files"]] == [sha(b) for b in VC_FILES.values()]
                  and m8.get("wheels", {}).get("msvc-runtime") == "14.44.1"
                  and not (C.runtime_home() / ".downloads" / sha(vw)).exists(), m8.get("vc_runtime"))
            rr = E.research_runtime()
            st = E.research_status()
            check("……装好后能用（自带的 DLL 算数），没有过期的依赖", rr.get("ok") is True and st["installed"] and st["stale"] == [],
                  (rr, st.get("stale")))
            (e8 / "vcrt" / "msvcp140_1.dll").unlink()
            check("……vcrt 里少了文件就算没装好", E.research_status()["installed"] is False)
            bad = vc_entry(vw, {**VC_FILES, "msvcp140.dll": b"MZ other\n"})
            bad["files"][0]["member"] = "msvc_runtime-14.44.1.data/data/msvcp140.dll"
            use(TMP / "h9", write_lock(TMP / "lock_vc_bad.json", wheels, MODEL, vc={**bad, "sha256": sha(vw), "size": len(vw)}))
            try:
                E.install("research", "flag")
                code = None
            except E.ExtensionError as e:
                code = e.code
            check("……wheel 里的 DLL 和锁文件记的 sha256 对不上：不装", code == "checksum"
                  and not (TMP / "h9" / "extensions" / "research").exists() and not staging_left(TMP / "h9"), code)
        finally:
            E.vc_runtime_probe = orig
    finally:
        os.environ.pop("MEDIAR_PYPI_MIRROR", None)
        os.environ.pop("MEDIAR_HF_MIRROR", None)

    # 9. 发行版不认 MEDIAR_RESEARCH_LOCK；uninstall
    was = _build.RELEASE
    _build.RELEASE = True
    try:
        real = E.research_lock()
    finally:
        _build.RELEASE = was
    check("发行版不认 MEDIAR_RESEARCH_LOCK：用包里的锁文件", real["model"]["repo"] == "Systran/faster-whisper-small"
          and all(w["sha256"] and w["url"].startswith("https://files.pythonhosted.org/") for p in real["platforms"].values()
                  for w in p["wheels"]))
    r = run(home, lock4, "ext", "uninstall", "research")
    r2 = run(home, lock4, "ext", "uninstall", "research")
    check("uninstall：目录没了；再删报没装", r.returncode == 0 and not ext.exists() and r2.returncode == 1 and "没装" in r2.stderr,
          r.stderr + r2.stderr)

    # 10. 宿主 Python 与扩展要求版本不一致时：ui_rows 计入托管 Python 大小且不阻塞；安装时自动先装隔离 Python 再自检、运行
    if os.name != "nt":
        _test_auto_managed_python(check, site, wheels, mirrors)

    site.httpd.shutdown()
    print(f"\n{sum(results)}/{len(results)} 通过")
    return 0 if all(results) else 1


def _make_fake_python_targz(version_minor: str) -> bytes:
    buf = io.BytesIO()
    script = (
        "#!/bin/sh\n"
        f"case \"$*\" in *version_info*) printf '{version_minor}\\n'; exit 0 ;; esac\n"
        f"exec {json.dumps(sys.executable)} \"$@\"\n"
    ).encode("utf-8")
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        ti = tarfile.TarInfo("python/bin/python3")
        ti.size = len(script)
        ti.mode = 0o755
        tf.addfile(ti, io.BytesIO(script))
    return buf.getvalue()


def _test_auto_managed_python(check, site: Site, wheels: dict, mirrors: list) -> None:
    import mediar_mcp
    fake_ver = "3.99"
    fake_full = "3.99.1"
    py_tar = _make_fake_python_targz(fake_ver)
    py_sha = sha(py_tar)
    site.files["/runtime/python/3.99.1/python-fake.tar.gz"] = py_tar
    manifest_path = TMP / "components_auto_py.json"
    manifest_doc = {
        "schema": C.SCHEMA,
        "components": [{
            "name": "python",
            "version": fake_full,
            "license": "PSF",
            "required": "core",
            "platforms": {
                PLAT: {
                    "version": fake_full,
                    "url": f"{site.base()}/runtime/python/3.99.1/python-fake.tar.gz",
                    "sha256": py_sha,
                    "size": len(py_tar),
                    "unpack": "tar.gz",
                    "root": "python",
                    "entries": {"python": "bin/python3"},
                },
            },
        }],
    }
    manifest_path.write_text(json.dumps(manifest_doc, ensure_ascii=False, indent=2), encoding="utf-8")
    lock_auto = write_lock(TMP / "lock_auto_py.json", wheels, MODEL, python=fake_ver)
    home_auto = TMP / "h_auto"

    old_manifest = os.environ.get("MEDIAR_COMPONENTS_MANIFEST")
    use(home_auto, lock_auto)
    os.environ["MEDIAR_COMPONENTS_MANIFEST"] = str(manifest_path)
    try:
        rows_before = E.ui_rows()
        r_row = next(x for x in rows_before if x["id"] == "research")
        want_size = len(py_tar) + sum(len(b) for b in wheels.values()) + sum(len(b) for b in MODEL.values())
        check(
            "跨版本 Python：ui_rows 自动计入托管 Python 下载大小且不再报 blocked",
            r_row["blocked"] is None and r_row["size"] == want_size,
            r_row,
        )

        r = run(home_auto, lock_auto, "ext", "install", "research", "--accept-license", *mirrors,
                MEDIAR_COMPONENTS_MANIFEST=str(manifest_path))
        managed_py = home_auto / "runtime" / "python" / fake_full / "python" / "bin" / "python3"
        ext_dir = home_auto / "extensions" / "research"
        meta = json.loads((ext_dir / "mediar-ext.json").read_text(encoding="utf-8")) if (ext_dir / "mediar-ext.json").is_file() else {}
        check(
            "跨版本 Python：无需退出重跑，自动先装托管 Python 并完成扩展自检",
            r.returncode == 0
            and managed_py.is_file()
            and (meta.get("python") or {}).get("version") == fake_ver
            and Path((meta.get("python") or {}).get("executable") or "") == managed_py.resolve(),
            (r.returncode, r.stdout[-300:], r.stderr[-300:], meta),
        )

        rr = E.research_runtime()
        py_bin, sd, _ev, src = mediar_mcp.Skills(launch="auto")._research_python()
        doc_out = json.loads(run(home_auto, lock_auto, "doctor", "--json",
                                 MEDIAR_COMPONENTS_MANIFEST=str(manifest_path)).stdout)["runtime"]["extensions"]["research"]
        check(
            "跨版本 Python：research_runtime / MCP / doctor 全部切换到独立托管 Python 运行（不依赖宿主版本）",
            rr.get("ok") is True
            and Path(rr.get("python") or "") == managed_py.resolve()
            and Path(py_bin) == managed_py.resolve()
            and sd == str(ext_dir / "site")
            and src == "extension"
            and doc_out.get("installed") is True and doc_out.get("usable") is True,
            (rr, py_bin, src, doc_out),
        )
    finally:
        if old_manifest is None:
            os.environ.pop("MEDIAR_COMPONENTS_MANIFEST", None)
        else:
            os.environ["MEDIAR_COMPONENTS_MANIFEST"] = old_manifest


if __name__ == "__main__":
    sys.exit(main())
