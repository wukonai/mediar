"""`mediar runtime`（开发文档 C-3）的离线测试：本机起一个支持 Range 的下载服务器当镜像（MEDIAR_MIRROR），
换一份测试清单（MEDIAR_COMPONENTS_MANIFEST，发行版不认），用命令行真装。不联网，不用 dsh。

1. list：每个组件一行，能装的、还不能装的（写原因）；--json。
2. 装：tar.gz、zip（保留可执行位）、单个文件；编辑器命令行装好以后 `mediar doctor` 的来源是按需目录。
3. 断网：连不上时报「连不上…」并给出路（MEDIAR_MIRROR、--from），什么都不落地。
4. 下到一半进程被杀、下到一半断网：重跑带 Range 接着下；服务器不认 Range 时从头下，也能装好。
5. 校验不过：删掉下载的文件、不解压，原来的版本还是当前版本；大小不对同样。
6. 压缩包里有 `../`、指到包外的链接：拒绝，包外没有多出文件，也没有装了一半的目录。
7. --from 用本地文件装（一样核对）；已经装好的不重装，--force 重装；同一个组件同时只有一个进程在装。
8. use 切回旧版本，prune 删不是当前的版本和下载缓存（--dry-run 只列）。
9. 镜像只收 https（回环地址可以 http）；还不能装的组件退出码 3；--all 跳过还不能装的。

用法：python3 -X utf8 -I scripts/ci/test_runtime_install.py
"""
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from studio import components as C  # noqa: E402

PLAT = C.platform_key()
WIN = os.name == "nt"


class Server:
    """镜像：/m/<组件>/<版本>/<文件名> → files[文件名]。可以限速、断线、不认 Range、改坏内容。"""

    def __init__(self):
        self.files = {}
        self.log = []          # (路径, Range 头, 发出去的字节数)
        self.throttle = 0      # 每秒字节数，0 不限
        self.drop_after = 0    # 发这么多字节就断，0 不断
        self.ignore_range = False
        self.corrupt = set()
        srv = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                name = self.path.rsplit("/", 1)[-1]
                data = srv.files.get(name)
                rng = self.headers.get("Range")
                if data is None:
                    self.send_response(404)
                    self.end_headers()
                    srv.log.append((self.path, rng, 0))
                    return
                if name in srv.corrupt:
                    data = bytes([data[0] ^ 0xFF]) + data[1:]
                start = 0
                if rng and not srv.ignore_range:
                    start = int(rng.split("=")[1].split("-")[0])
                    if start >= len(data):
                        self.send_response(416)
                        self.send_header("Content-Range", f"bytes */{len(data)}")
                        self.end_headers()
                        srv.log.append((self.path, rng, 0))
                        return
                    self.send_response(206)
                    self.send_header("Content-Range", f"bytes {start}-{len(data) - 1}/{len(data)}")
                else:
                    self.send_response(200)
                body = data[start:]
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                sent = 0
                try:
                    step = 16384
                    while sent < len(body):
                        n = min(step, len(body) - sent)
                        if srv.drop_after and sent + n > srv.drop_after:
                            n = max(0, srv.drop_after - sent)
                            self.wfile.write(body[sent:sent + n])
                            sent += n
                            break
                        self.wfile.write(body[sent:sent + n])
                        sent += n
                        if srv.throttle:
                            time.sleep(n / srv.throttle)
                except (BrokenPipeError, ConnectionResetError):
                    pass
                srv.log.append((self.path, rng, sent))
                if srv.drop_after:
                    self.close_connection = True

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    @property
    def mirror(self):
        return f"http://127.0.0.1:{self.port}/m"


def tar_bytes(members):
    """members: [(名字, 内容 bytes 或 ("link", 目标), 模式)]"""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, content, mode in members:
            ti = tarfile.TarInfo(name)
            ti.mode = mode
            if isinstance(content, tuple):
                ti.type, ti.linkname = tarfile.SYMTYPE, content[1]
                tf.addfile(ti)
            else:
                ti.size = len(content)
                tf.addfile(ti, io.BytesIO(content))
    return buf.getvalue()


def zip_bytes(members):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, content, mode in members:
            zi = zipfile.ZipInfo(name)
            zi.external_attr = (0o100000 | mode) << 16
            zi.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(zi, content)
    return buf.getvalue()


def sha(b):
    return hashlib.sha256(b).hexdigest()


def comp(name, version, fname, data, unpack, entries, root="", size=None, sha256=None):
    return {"name": name, "version": version, "license": "测试", "required": "on_demand", "about": "测试组件",
            "platforms": {PLAT: {"url": f"https://example.invalid/dl/{fname}", "sha256": sha256 or sha(data),
                                 "size": size, "unpack": unpack, "root": root, "entries": entries}}}


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    checks = []

    def check(label, ok, detail=""):
        checks.append((label, bool(ok)))
        print(f"[{'PASS' if ok else 'FAIL'}] {label}" + (f"：{detail}" if detail and not ok else ""))

    tmp = Path(tempfile.mkdtemp(prefix="mediar_rt_")).resolve()   # Windows 的临时目录是 8.3 短名，和找到的路径对不上
    srv = Server()
    home = tmp / "home"
    rt = home / "runtime"
    exe = ".exe" if WIN else ""

    # ---- 测试用的包 ----
    real_cli = C.platform_spec("editor-cli", PLAT) or {}
    cli_root = real_cli.get("root") or "filmcraft-test"
    cli_rel = (real_cli.get("entries") or {}).get("filmcraft_cli") or f"bin/filmcraft-cli{exe}"
    script = b"@echo off\r\necho filmcraft-cli 0.20.1\r\n" if WIN else b"#!/bin/sh\necho filmcraft-cli 0.20.1\n"
    editor = (zip_bytes if WIN else tar_bytes)([(f"{cli_root}/{cli_rel}", script, 0o755), (f"{cli_root}/README.md", b"x", 0o644)])
    editor_name = "editor.zip" if WIN else "editor.tar.gz"
    demo10 = tar_bytes([("demo-1.0/bin/demo", b"#!/bin/sh\necho 1.0\n", 0o755)])
    demo11 = tar_bytes([("demo-1.1/bin/demo", b"#!/bin/sh\necho 1.1\n", 0o755)])
    zipped = zip_bytes([("pkg/bin/tool", b"#!/bin/sh\necho tool\n", 0o755), ("pkg/lib/data.txt", b"data", 0o644)])
    raw = b"#!/bin/sh\necho raw\n"
    sized = tar_bytes([("demo-1.0/bin/demo", b"#!/bin/sh\necho sized\n", 0o755)])
    big = tar_bytes([("big/bin/big", b"#!/bin/sh\necho big\n", 0o755), ("big/blob.bin", os.urandom(3 * 1024 * 1024), 0o644)])
    evil_tar = tar_bytes([("ok/bin/x", b"x", 0o755), ("../escape.txt", b"escaped", 0o644)])
    evil_link = tar_bytes([("ok/bin/x", b"x", 0o755), ("ok/etc", ("link", "/etc"), 0o777)])
    evil_zip = zip_bytes([("ok/bin/x", b"x", 0o755), ("../escape.txt", b"escaped", 0o644)])
    files = {editor_name: editor, "demo-1.0.tar.gz": demo10, "demo-1.1.tar.gz": demo11, "tool.zip": zipped, "raw.bin": raw,
             "big.tar.gz": big, "evil.tar.gz": evil_tar, "evil-link.tar.gz": evil_link, "evil.zip": evil_zip, "bad.tar.gz": demo10, "sized.tar.gz": sized}
    srv.files.update(files)

    def manifest(path, comps):
        doc = {"schema": C.SCHEMA, "platforms": list(C.PLATFORMS), "components": comps}
        problems = C.validate(doc)
        assert not problems, problems
        path.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
        return path

    base_comps = [
        comp("editor-cli", "0.20.1", editor_name, editor, "zip" if WIN else "tar.gz", {"filmcraft_cli": cli_rel}, root=cli_root),
        comp("demo", "1.0", "demo-1.0.tar.gz", demo10, "tar.gz", {"demo": "bin/demo"}, root="demo-1.0", size=len(demo10)),
        comp("demo-zip", "2.0", "tool.zip", zipped, "zip", {"tool": "bin/tool"}, root="pkg"),
        comp("demo-raw", "3.0", "raw.bin", raw, "none", {"raw": f"bin/raw{exe}"}),
        comp("demo-big", "1.0", "big.tar.gz", big, "tar.gz", {"big": "bin/big"}, root="big", size=len(big)),
        comp("evil-tar", "1.0", "evil.tar.gz", evil_tar, "tar.gz", {"x": "bin/x"}, root="ok"),
        comp("evil-link", "1.0", "evil-link.tar.gz", evil_link, "tar.gz", {"x": "bin/x"}, root="ok"),
        comp("evil-zip", "1.0", "evil.zip", evil_zip, "zip", {"x": "bin/x"}, root="ok"),
        comp("demo-bad", "1.0", "bad.tar.gz", demo10, "tar.gz", {"demo": "bin/demo"}, root="demo-1.0", sha256="0" * 64),
        comp("demo-size", "1.0", "sized.tar.gz", sized, "tar.gz", {"demo": "bin/demo"}, root="demo-1.0", size=len(sized) + 5),
        {"name": "demo-pending", "version": "1.0", "license": "测试", "required": "on_demand", "pending": "测试：还没核对",
         "platforms": {PLAT: {"url": None, "sha256": None, "size": None, "unpack": "zip", "root": "", "entries": {"x": "x"}}}},
    ]
    m1 = manifest(tmp / "m1.json", base_comps)
    m2 = manifest(tmp / "m2.json", [comp("demo", "1.1", "demo-1.1.tar.gz", demo11, "tar.gz", {"demo": "bin/demo"}, root="demo-1.1")]
                  + [c for c in base_comps if c["name"] != "demo"])
    m_all = manifest(tmp / "m_all.json", [c for c in base_comps if c["name"] in ("demo-raw", "demo-pending")])

    env0 = {k: v for k, v in os.environ.items() if not k.startswith(("MEDIAR_", "FILMCRAFT_"))}

    def run(*args, manifest_path=m1, mirror=None, wait=True, timeout=120):
        env = {**env0, "MEDIAR_HOME": str(home), "MEDIAR_COMPONENTS_MANIFEST": str(manifest_path), "PYTHONIOENCODING": "utf-8"}
        if mirror is None:
            mirror = srv.mirror
        if mirror:
            env["MEDIAR_MIRROR"] = mirror
        cmd = [sys.executable, "-X", "utf8", "-I", str(ROOT / "scripts" / "mediar.py"), "runtime", *args]
        if not wait:
            return subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8")
        p = subprocess.run(cmd, env=env, capture_output=True, text=True, encoding="utf-8", timeout=timeout)
        return p.returncode, p.stdout + p.stderr

    def doctor():
        env = {**env0, "MEDIAR_HOME": str(home), "MEDIAR_COMPONENTS_MANIFEST": str(m1)}
        p = subprocess.run([sys.executable, "-X", "utf8", "-I", str(ROOT / "scripts" / "mediar.py"), "doctor", "--json"],
                           env=env, capture_output=True, text=True, encoding="utf-8", timeout=120)
        return json.loads(p.stdout)

    def leftovers(name):
        d = rt / name
        return sorted(p.name for p in d.iterdir() if p.name.startswith((".staging-", ".old-"))) if d.is_dir() else []

    def part(data):
        return rt / ".downloads" / f"{sha(data)}.part"

    try:
        # 1. list
        code, out = run("list")
        check("list：每个组件一行，能装的给命令，还不能装的写原因",
              code == 0 and "mediar runtime install demo" in out and "还不能装：测试：还没核对" in out and out.count("\n") >= len(base_comps), out)
        code, out = run("list", "--json")
        j = json.loads(out)
        check("list --json：平台、装在哪、每个组件能不能装", j["platform"] == PLAT and len(j["components"]) == len(base_comps)
              and {r["name"]: r["installable"] for r in j["components"]}["demo-pending"] is False)

        # 3. 断网
        code, out = run("install", "demo", mirror="http://127.0.0.1:9")
        check("断网：退出码 1，说连不上、下了一半会接着下，给出 MEDIAR_MIRROR 和 --from 两条路",
              code == 1 and "连不上 127.0.0.1" in out and "MEDIAR_MIRROR" in out and "--from" in out, out)
        check("断网：什么都没落地（没有版本目录、没有 current.json）", not (rt / "demo" / "1.0").exists() and not (rt / "demo" / "current.json").exists())

        # 2. 装
        code, out = run("install", "demo", "demo-zip", "demo-raw")
        check("装 tar.gz、zip、单个文件：都装好，各自切成当前版本", code == 0 and out.count("装好了") == 3
              and all(json.loads((rt / n / "current.json").read_text(encoding="utf-8"))["version"] == v for n, v in (("demo", "1.0"), ("demo-zip", "2.0"), ("demo-raw", "3.0"))), out)
        tool = rt / "demo-zip" / "2.0" / "pkg" / "bin" / "tool"
        check("zip 里的可执行位保留，没压缩的单个文件放到清单写的位置", tool.is_file() and (WIN or os.access(tool, os.X_OK))
              and (rt / "demo-raw" / "3.0" / "bin" / f"raw{exe}").read_bytes() == raw)
        rec = json.loads((rt / "demo" / "1.0" / ".mediar-install.json").read_text(encoding="utf-8"))
        check("装好的目录里记了来源和校验值；下载缓存装完就删了", rec["sha256"] == sha(demo10) and rec["source"].startswith(srv.mirror)
              and not (rt / ".downloads" / sha(demo10)).exists() and not part(demo10).exists())
        code, out = run("install", "editor-cli")
        d = doctor()
        cli = d["runtime"]["binaries"]["filmcraft_cli"]
        check("编辑器命令行装好以后，doctor 里它的来源是按需目录（MEDIAR_HOME/runtime/editor-cli/0.20.1/…）",
              code == 0 and d["runtime"]["sources"]["filmcraft_cli"] == "managed" and cli and Path(cli).is_relative_to(rt / "editor-cli" / "0.20.1"),
              (code, out, d["runtime"]["sources"], cli))

        # 7. already / --force
        n0 = len(srv.log)
        code, out = run("install", "demo")
        check("已经装好的不重装、不下载", code == 0 and "已经装好了" in out and len(srv.log) == n0, out)
        code, out = run("install", "demo", "--force")
        check("--force 重装（重新下载、核对、切换），没留下装了一半的目录", code == 0 and "装好了 demo 1.0" in out
              and len(srv.log) == n0 + 1 and not leftovers("demo"), (out, leftovers("demo")))

        # 4a. 下到一半进程被杀
        srv.throttle = 256 * 1024
        p = run("install", "demo-big", wait=False)
        t0 = time.time()
        while time.time() - t0 < 30 and not (part(big).exists() and part(big).stat().st_size >= 512 * 1024):
            time.sleep(0.1)
        p.kill()
        p.wait(timeout=30)
        killed_at = part(big).stat().st_size if part(big).exists() else 0
        check("下到一半杀掉：留下下了一半的文件，没有版本目录、没有 current.json",
              0 < killed_at < len(big) and not (rt / "demo-big" / "1.0").exists() and not (rt / "demo-big" / "current.json").exists(), killed_at)
        srv.throttle = 0
        n0 = len(srv.log)
        code, out = run("install", "demo-big")
        resumed = [x for x in srv.log[n0:] if x[1]]
        start = int(resumed[0][1].split("=")[1].split("-")[0]) if resumed else -1
        check("重跑接着下：带 Range 从断的地方要，只补剩下的字节，装好", code == 0 and start >= killed_at > 0
              and resumed[0][2] == len(big) - start and (rt / "demo-big" / "1.0" / "big" / "bin" / "big").is_file(),
              (code, out, srv.log[n0:], killed_at))

        # 4b. 下到一半断网，服务器再不认 Range
        run("prune")
        shutil.rmtree(rt / "demo-big")
        srv.drop_after = 1024 * 1024
        code, out = run("install", "demo-big")
        got = part(big).stat().st_size if part(big).exists() else 0
        check("下到一半断网：报断了、没装，下了的留着", code == 1 and ("断了" in out or "只下到" in out) and 0 < got < len(big)
              and not (rt / "demo-big" / "1.0").exists(), (code, out, got))
        srv.drop_after, srv.ignore_range = 0, True
        n0 = len(srv.log)
        code, out = run("install", "demo-big")
        check("服务器不认 Range（回 200）：从头下，照样装好", code == 0 and srv.log[n0][2] == len(big)
              and (rt / "demo-big" / "1.0" / "big" / "bin" / "big").is_file(), (code, out, srv.log[n0:]))
        srv.ignore_range = False

        # 7b. 同一个组件同时只有一个进程在装
        shutil.rmtree(rt / "demo-big")
        srv.throttle = 256 * 1024
        p = run("install", "demo-big", wait=False)
        t0 = time.time()
        while time.time() - t0 < 30 and not part(big).exists():
            time.sleep(0.1)
        code, out = run("install", "demo-big")
        p.kill()
        p.wait(timeout=30)
        srv.throttle = 0
        check("另一个进程正在装同一个组件时：退出码 1，说等它装完", code == 1 and "正在装" in out, out)

        # 5. 校验不过 / 大小不对
        code, out = run("install", "demo-bad")
        check("校验不过：退出码 1，下载的文件删掉，不解压、没有版本目录",
              code == 1 and "校验不过" in out and not (rt / "demo-bad").joinpath("1.0").exists()
              and not (rt / ".downloads" / ("0" * 64)).exists() and not (rt / ".downloads" / ("0" * 64 + ".part")).exists(), out)
        srv.corrupt.add("demo-1.1.tar.gz")
        code, out = run("install", "demo", manifest_path=m2)
        cur = json.loads((rt / "demo" / "current.json").read_text(encoding="utf-8"))
        check("新版本校验不过：原来的 1.0 还是当前版本，1.1 没落地",
              code == 1 and "校验不过" in out and cur["version"] == "1.0" and not (rt / "demo" / "1.1").exists() and not part(demo11).exists(), (out, cur))
        srv.corrupt.clear()
        code, out = run("install", "demo-size")
        check("大小和清单写的不一样：退出码 1，没装", code == 1 and "大小不对" in out and not (rt / "demo-size" / "1.0").exists(), out)

        # 6. 不安全的压缩包
        for name in ("evil-tar", "evil-link", "evil-zip"):
            code, out = run("install", name)
            check(f"{name}：拒绝解压，包外没多出文件，没有版本目录和装了一半的目录",
                  code == 1 and ("跳出目录" in out or "包外" in out or "不安全" in out) and not (rt / "escape.txt").exists()
                  and not (rt / name / "escape.txt").exists() and not (rt / name / "1.0").exists() and not leftovers(name), (out, leftovers(name)))

        # 7c. --from
        wrong = tmp / "wrong.bin"
        wrong.write_bytes(b"not it")
        shutil.rmtree(rt / "demo-raw")
        n0 = len(srv.log)
        code, out = run("install", "demo-raw", "--from", str(wrong), mirror="")
        check("--from 给错文件：校验不过、没装", code == 1 and "不是清单里的" in out and not (rt / "demo-raw" / "3.0").exists(), out)
        good = tmp / "raw.bin"
        good.write_bytes(raw)
        code, out = run("install", "demo-raw", "--from", str(good), mirror="")
        check("--from 给对的文件：不联网就装好，原文件留着", code == 0 and len(srv.log) == n0 and good.exists()
              and (rt / "demo-raw" / "3.0" / "bin" / f"raw{exe}").read_bytes() == raw, out)

        # 7d. 平台那一段单独写版本（macOS 的 Python 3.12.16、Windows 的 3.12.10 是同一个组件）
        pv = json.loads(json.dumps([c for c in base_comps if c["name"] == "demo-raw"]))
        pv[0]["platforms"][PLAT]["version"] = "3.0-plat"
        m_pv = manifest(tmp / "m_pv.json", pv)
        code, out = run("install", "demo-raw", manifest_path=m_pv)
        cur = json.loads((rt / "demo-raw" / "current.json").read_text(encoding="utf-8"))
        check("平台单独写的版本：装进那个版本的目录、current.json 记它", code == 0 and cur["version"] == "3.0-plat"
              and (rt / "demo-raw" / "3.0-plat" / "bin" / f"raw{exe}").read_bytes() == raw, out)
        code, out = run("list", manifest_path=m_pv)
        check("list 报平台的版本", code == 0 and "3.0-plat" in out, out)
        bad = json.loads(json.dumps(pv))
        bad[0]["platforms"][PLAT]["version"] = "../x"
        check("平台的版本号不能当目录名：清单检查报出来", any("version" in p for p in C.validate({"schema": C.SCHEMA, "components": bad})))
        code, out = run("use", "demo-raw", "3.0")
        check("切回组件的版本 3.0", code == 0, out)

        # 8. use / prune
        code, out = run("install", "demo", manifest_path=m2)
        check("装新版本 1.1：切过去，1.0 还在", code == 0 and json.loads((rt / "demo" / "current.json").read_text(encoding="utf-8"))["version"] == "1.1"
              and (rt / "demo" / "1.0").is_dir(), out)
        code, out = run("use", "demo", "1.0")
        cur = json.loads((rt / "demo" / "current.json").read_text(encoding="utf-8"))
        check("use 切回 1.0（校验值从装的记录里取）", code == 0 and cur["version"] == "1.0" and cur["sha256"] == sha(demo10), out)
        code, out = run("use", "demo", "9.9")
        check("use 没装的版本：退出码 1，列出本机有的", code == 1 and "1.0、1.1" in out, out)
        code, out = run("list", manifest_path=m2)
        check("list 看得到另有 1.1、提示 prune", "另有 1.1" in out and "prune" in out, out)
        (rt / ".downloads").mkdir(exist_ok=True)
        (rt / ".downloads" / ("ab" * 32 + ".part")).write_bytes(b"x" * 1000)
        (rt / "demo" / ".staging-1.2-99999").mkdir()
        code, out = run("prune", "--dry-run")
        check("prune --dry-run：列出会删的旧版本、装了一半的、下载缓存，什么都不删",
              code == 0 and "会删" in out and "demo 1.1" in out and (rt / "demo" / "1.1").is_dir() and (rt / "demo" / ".staging-1.2-99999").is_dir(), out)
        code, out = run("prune")
        check("prune：删掉 1.1、装了一半的目录、下载缓存；当前的 1.0 和别的组件不动",
              code == 0 and not (rt / "demo" / "1.1").exists() and not (rt / "demo" / ".staging-1.2-99999").exists()
              and not any(p.suffix == ".part" for p in (rt / ".downloads").iterdir()) and (rt / "demo" / "1.0" / "demo-1.0" / "bin" / "demo").is_file()
              and (rt / "demo-zip" / "2.0").is_dir(), out)
        code, out = run("prune")
        check("再 prune：没有要删的", code == 0 and "没有要删的" in out, out)

        # 9. 镜像、还不能装、--all
        code, out = run("install", "demo-zip", "--force", mirror="http://example.com/m")
        check("镜像不是 https（也不是本机回环地址）：拒绝", code == 1 and "只收 https" in out, out)
        code, out = run("install", "demo-pending")
        check("还不能装的组件：退出码 3，写原因", code == 3 and "现在还不能装：测试：还没核对" in out, out)
        shutil.rmtree(rt / "demo-raw")
        code, out = run("install", "--all", manifest_path=m_all)
        check("--all：装能装的，列出还不能装的，退出码 0", code == 0 and "装好了 demo-raw" in out and "demo-pending" in out, out)
        code, out = run("install", "nope")
        check("不认识的组件：退出码 1，列出有哪些", code == 1 and "清单里没有组件 nope" in out and "demo-zip" in out, out)

        from studio import _build
        saved = _build.RELEASE
        os.environ["MEDIAR_COMPONENTS_MANIFEST"] = str(m1)
        try:
            _build.RELEASE = True
            rel = C.manifest_path()
            _build.RELEASE = False
            dev = C.manifest_path()
        finally:
            _build.RELEASE = saved
            os.environ.pop("MEDIAR_COMPONENTS_MANIFEST", None)
        check("发行版不认 MEDIAR_COMPONENTS_MANIFEST，只用包里的清单", rel == C.MANIFEST and dev == m1)
    finally:
        srv.httpd.shutdown()
        shutil.rmtree(tmp, ignore_errors=True)

    failed = [l for l, ok in checks if not ok]
    print("全部通过" if not failed else f"有 {len(failed)} 项没过")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
