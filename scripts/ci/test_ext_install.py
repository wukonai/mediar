"""`mediar ext`（开发文档 C-5，Remotion 扩展）的离线测试：本机起一个假的 npm 源（每个包一个只有 package.json 的 tgz），
用命令行和 node 自带的真 npm 装。不联网，不装真的 Remotion。

1. 不是终端、没加 --accept-license：先打出许可（4 人及以上的公司要买授权），不装，退出码 4，扩展目录里什么都没留。
2. 终端里（pty，Windows 上跳过）：输入别的字不装（退出码 4）；输入「同意」装好，mediar-ext.json 记着 typed 和许可那段话的 sha256。
3. --accept-license + --registry：装好，每个依赖是 studio/core/package.json 写死的版本，npm 是 node 旁边那份，
   用的是给的源（假源收到了请求）；`mediar ext list`、`mediar doctor --json` 报已装、版本、许可记录。
4. 装失败（源里没有要的版本）：退出码 1、报 npm 的话和换镜像的提示；原来装好的还在、版本没变，没有 .staging-* 留下。
5. 依赖写的不是死版本（^ ~）：不装。发行版不认 MEDIAR_NPM_CLI。
6. uninstall：目录没了；再删一次报没装。

用法：python3 -X utf8 -I scripts/ci/test_ext_install.py
"""
import base64
import gzip
import hashlib
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
TMP = tempfile.mkdtemp(prefix="mediar-ext-test-")
os.environ["MEDIAR_HOME"] = os.path.join(TMP, "home")   # 不碰跑测试的人自己的 ~/.mediar
from studio import _build, extensions as E  # noqa: E402

MEDIAR = [sys.executable, "-X", "utf8", "-I", str(ROOT / "scripts" / "mediar.py")]
DEPS = E.pinned_dependencies("remotion")
WIN = os.name == "nt"
results = []


def check(name, ok, detail=""):
    results.append(bool(ok))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + ("" if ok else f"：{str(detail)[:600]}"))


_TGZ = {}


def tgz(name, version):
    """同一个包每次给一样的字节（gzip 头里的时间写 0），元数据里的 integrity 才对得上。"""
    if (name, version) not in _TGZ:
        raw = io.BytesIO()
        body = json.dumps({"name": name, "version": version, "main": "index.js"}).encode()
        with tarfile.open(fileobj=raw, mode="w") as tf:
            for fn, data in (("package/package.json", body), ("package/index.js", b"module.exports = {}\n")):
                ti = tarfile.TarInfo(fn)
                ti.size, ti.mode = len(data), 0o644
                tf.addfile(ti, io.BytesIO(data))
        _TGZ[(name, version)] = gzip.compress(raw.getvalue(), mtime=0)
    return _TGZ[(name, version)]


class Registry:
    """假 npm 源：GET /<包名>（带 scope 的 / 写成 %2f）给元数据，GET /-/<文件> 给 tgz。versions 可以改（模拟源里没有那个版本）。"""

    def __init__(self, versions):
        self.versions = dict(versions)
        self.hits = []
        srv = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                path = urllib.parse.unquote(self.path.split("?")[0])
                srv.hits.append(path)
                if path.startswith("/-/"):
                    name, ver = json.loads(base64.urlsafe_b64decode(path[3:-4].encode()).decode())
                    return self.send(200, tgz(name, ver), "application/octet-stream")
                name = path.lstrip("/")
                if name not in srv.versions:
                    return self.send(404, b'{"error":"not found"}')
                ver = srv.versions[name]
                data = tgz(name, ver)
                key = base64.urlsafe_b64encode(json.dumps([name, ver]).encode()).decode()
                doc = {"name": name, "dist-tags": {"latest": ver}, "versions": {ver: {
                    "name": name, "version": ver, "dist": {
                        "tarball": f"http://127.0.0.1:{srv.port}/-/{key}.tgz",
                        "shasum": hashlib.sha1(data).hexdigest(),
                        "integrity": "sha512-" + base64.b64encode(hashlib.sha512(data).digest()).decode()}}}}
                self.send(200, json.dumps(doc).encode())

            def send(self, code, body, ctype="application/json"):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    @property
    def url(self):
        return f"http://127.0.0.1:{self.port}/"


def env():
    e = dict(os.environ)
    for k in ("npm_config_registry", "NPM_CONFIG_REGISTRY", "MEDIAR_NPM_REGISTRY", "MEDIAR_NPM_CLI", "MEDIAR_REMOTION_DIR"):
        e.pop(k, None)
    no = "127.0.0.1,localhost"
    e["NO_PROXY"] = e["no_proxy"] = no + ("," + e["NO_PROXY"] if e.get("NO_PROXY") else "")
    e["npm_config_userconfig"] = os.path.join(TMP, "npmrc")   # 不读跑测试的人自己的 ~/.npmrc
    return e


def run(*args, stdin=subprocess.DEVNULL):
    return subprocess.run([*MEDIAR, *args], env=env(), capture_output=True, text=True, encoding="utf-8", stdin=stdin, timeout=600)


def run_tty(args, typed):
    """在 pty 里跑（stdin 是终端），看到提示后输入 typed。"""
    import pty
    import select
    pid, fd = pty.fork()
    if pid == 0:
        os.execve(MEDIAR[0], [*MEDIAR, *args], env())
    out, sent = b"", False
    while True:
        r, _, _ = select.select([fd], [], [], 600)
        if not r:
            break
        try:
            chunk = os.read(fd, 4096)
        except OSError:
            break
        if not chunk:
            break
        out += chunk
        if not sent and "别的都不装".encode() in out:
            os.write(fd, (typed + "\n").encode())
            sent = True
    _, status = os.waitpid(pid, 0)
    return os.waitstatus_to_exitcode(status), out.decode("utf-8", "replace")


def leftovers():
    h = E.extensions_home()
    return sorted(p.name for p in h.iterdir() if p.name.startswith((".staging-", ".old-"))) if h.is_dir() else []


def meta():
    try:
        return json.loads((E.extensions_home() / "remotion" / E.META).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def main():
    open(os.path.join(TMP, "npmrc"), "w").close()
    reg = Registry(DEPS)
    dest = E.extensions_home() / "remotion"

    # 1
    r = run("ext", "install", "remotion", "--registry", reg.url)
    check("不是终端、没加 --accept-license：打出许可（4 人及以上的公司要买授权），不装，退出码 4",
          r.returncode == 4 and "Company License" in r.stderr and "4 人及以上" in r.stderr and "--accept-license" in r.stderr
          and not dest.exists() and not reg.hits, (r.returncode, r.stderr[-400:]))

    # 2
    if WIN:
        print("[SKIP] 终端里输入同意：Windows 上没有 pty")
    else:
        code, out = run_tty(["ext", "install", "remotion", "--registry", reg.url], "好的")
        check("终端里输入别的字：不装，退出码 4", code == 4 and "没同意" in out and not dest.exists(), (code, out[-300:]))
        code, out = run_tty(["ext", "install", "remotion", "--registry", reg.url], "同意")
        m = meta()
        check("终端里输入「同意」：装好，mediar-ext.json 记着输入同意、许可那段话的 sha256",
              code == 0 and "装好了 remotion 4.0.540" in out and (m.get("license") or {}).get("via") == "typed"
              and m["license"].get("notice_sha256") == E.notice_sha256("remotion"), (code, out[-500:], m))

    # 3
    reg.hits.clear()
    r = run("ext", "install", "remotion", "--accept-license", "--registry", reg.url)
    m = meta()
    got = {k: json.loads((dest / "node_modules" / k / "package.json").read_text(encoding="utf-8"))["version"]
           for k in DEPS if (dest / "node_modules" / k / "package.json").is_file()}
    check("--accept-license + --registry：装好，每个依赖是 studio/core/package.json 写死的版本，用的是给的源",
          r.returncode == 0 and got == DEPS and m.get("registry") == reg.url and m.get("npm") == "node"
          and (m.get("license") or {}).get("via") == "flag" and any(h.startswith("/-/") for h in reg.hits)
          and not leftovers(), (r.returncode, r.stderr[-500:], got, m.get("npm"), leftovers()))
    pj = json.loads((dest / "package.json").read_text(encoding="utf-8"))
    check("扩展目录的 package.json 只有写死版本的运行依赖（没有 devDependencies）",
          pj.get("dependencies") == DEPS and "devDependencies" not in pj, pj)
    r = run("ext", "list")
    rj = json.loads(run("ext", "list", "--json").stdout)["extensions"][0]
    check("mediar ext list：已装、版本、加 --accept-license 同意了许可",
          "已装 4.0.540" in r.stdout and "--accept-license同意了许可" in r.stdout and rj["installed"] and rj["stale"] == [],
          (r.stdout, rj))
    d = json.loads(run("doctor", "--json").stdout or "{}")
    rem = ((d.get("runtime") or {}).get("extensions") or {}).get("remotion") or {}
    hd = run("doctor").stdout
    check("mediar doctor：Remotion 扩展已装、来源是 MEDIAR_HOME、带许可记录（--json 和给人看的都有）",
          rem.get("installed") and rem.get("source") == "managed" and rem.get("version") == "4.0.540"
          and (rem.get("license") or {}).get("via") == "flag" and "Remotion 扩展：已装 Remotion 4.0.540" in hd,
          (rem, [x for x in hd.splitlines() if "Remotion" in x]))

    # 4
    before = meta().get("installed_at")
    reg.versions["remotion"] = "4.0.539"
    r = run("ext", "install", "remotion", "--accept-license", "--registry", reg.url)
    still = json.loads((dest / "node_modules" / "remotion" / "package.json").read_text(encoding="utf-8")).get("version")
    check("装失败（源里没有 4.0.540）：退出码 1，报 npm 的话和换镜像的提示；原来装好的还在，没有 .staging-* / .old-* 留下",
          r.returncode == 1 and "npm install 失败" in r.stderr and "registry.npmmirror.com" in r.stderr
          and still == "4.0.540" and meta().get("installed_at") == before and not leftovers(),
          (r.returncode, r.stderr[-500:], still, leftovers()))
    reg.versions["remotion"] = DEPS["remotion"]

    # 5
    bad = Path(TMP) / "package.json"
    bad.write_text(json.dumps({"dependencies": {"remotion": "^4.0.540"}}), encoding="utf-8")
    orig = E.EXTENSIONS["remotion"]["package_json"]
    E.EXTENSIONS["remotion"]["package_json"] = bad
    try:
        E.pinned_dependencies("remotion")
        refused = False
    except E.ExtensionError as e:
        refused = "写死版本" in str(e)
    E.EXTENSIONS["remotion"]["package_json"] = orig
    check("依赖写的不是死版本（^4.0.540）：不装", refused)
    os.environ["MEDIAR_NPM_CLI"] = os.path.join(TMP, "fake-npm-cli.js")
    dev = E.locate_npm()["source"]
    _build.RELEASE = True
    try:
        rel = E.locate_npm()["source"]
    finally:
        _build.RELEASE = False
        os.environ.pop("MEDIAR_NPM_CLI")
    check("开发版认 MEDIAR_NPM_CLI，发行版不认", dev == "env:MEDIAR_NPM_CLI" and rel in ("node", "system"), (dev, rel))

    # 6
    r = run("ext", "uninstall", "remotion")
    r2 = run("ext", "uninstall", "remotion")
    check("uninstall：目录没了；再删一次报没装", r.returncode == 0 and not dest.exists() and not leftovers()
          and r2.returncode == 1 and "没装" in r2.stderr, (r.stdout, r2.stderr))

    reg.httpd.shutdown()
    print("全部通过" if all(results) else f"{results.count(False)} 项没过")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
