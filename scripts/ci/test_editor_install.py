"""编辑器没装时（开发文档 S-7）：改片工具报 [editor_missing]，卡片上给「装 mediar 编辑器」，agent 调 mediar_runtime 装好再改。

真起一个 mediar MCP 服务（从 MEDIAR_HOME 里摆好的 core 副本里起，没有仓库的 tools/，和别人机器上一样找不到编辑器），
本机镜像（test_runtime_install.py 的下载服务器）上放一个「编辑器命令行」的包：里面的 filmcraft-cli 记一下自己被调过，
再转给官方 Linux 版命令行（容器、CI 的 Linux 作业里有，tools/filmcraft-0.20.1-linux/；没有就跳过）。核对：

1. 改片工具（timeline_overview）报 [editor_missing]，写多大、从哪下、下一步调 mediar_runtime；卡片上有按钮，按了替创作者发
   「装 mediar 编辑器」；没有输入框时不画按钮。桌面版要命令行和桌面版两个组件，同一个包只算一次大小。
2. mediar_runtime：status 说没装；install 在后台装（返回 started）；装的时候再调改片工具，报「正在装（已下 X / Y MB）」；
   wait 等到装好；镜像上的包被改坏时 wait 报「没装上：…校验不过」，重来一次装好。
3. 装好以后同一个 MCP 服务里接着改：timeline_overview 读出时间线，用的是 MEDIAR_HOME 里新装的命令行；再 install 说已经装好了。

用法：python3 -X utf8 -I scripts/ci/test_editor_install.py
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CI = ROOT / "scripts" / "ci"
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(CI))
sys.path.insert(0, str(ROOT / "scripts"))
from studio import components as C  # noqa: E402
import fake_runtime  # noqa: E402
from test_runtime_install import Server, sha, tar_bytes  # noqa: E402

REAL_CLI = ROOT / "tools" / "filmcraft-0.20.1-linux" / "filmcraft-0.20.1-linux-x86_64" / "bin" / "filmcraft-cli"


class Mcp:
    def __init__(self, cmd, env):
        self.p = subprocess.Popen(cmd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                  text=True, encoding="utf-8")
        self.n = 0

    def req(self, method, params=None):
        self.n += 1
        self.p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": self.n, "method": method, "params": params or {}}, ensure_ascii=False) + "\n")
        self.p.stdin.flush()
        while True:
            line = self.p.stdout.readline()
            if not line:
                raise RuntimeError("MCP 服务退出了")
            msg = json.loads(line)
            if msg.get("id") == self.n:
                return msg

    def call(self, name, args=None):
        r = self.req("tools/call", {"name": name, "arguments": args or {}})["result"]
        text = "".join(c.get("text", "") for c in r.get("content", []) if c.get("type") == "text")
        return bool(r.get("isError")), text

    def close(self):
        self.p.stdin.close()
        self.p.terminate()
        self.p.wait(timeout=20)


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    if C.platform_key() != "linux-x64" or not REAL_CLI.is_file():
        print(f"SKIP：要 Linux 和官方 Linux 版命令行（{REAL_CLI}）")
        return
    checks = []

    def check(label, ok, detail=""):
        checks.append((label, bool(ok)))
        print(f"[{'PASS' if ok else 'FAIL'}] {label}" + (f"：{detail}" if detail and not ok else ""))

    import mediar_mcp

    tmp = Path(tempfile.mkdtemp(prefix="mediar_ed_")).resolve()
    srv = Server()
    home = tmp / "home"
    try:
        core = Path(fake_runtime.install(home, editor_cli=False)["core"])
        marker = home / "wrapper-called"
        wrapper = f'#!/bin/sh\necho called >> "{marker}"\nexec "{REAL_CLI}" "$@"\n'.encode()
        pad = os.urandom(2 * 1024 * 1024)   # 让包大一点，限速时看得到「正在装」
        pkg = tar_bytes([("fc/bin/filmcraft-cli", wrapper, 0o755), ("fc/bin/filmcraft", b"#!/bin/sh\nexit 1\n", 0o755), ("fc/pad.bin", pad, 0o644)])
        srv.files["editor.tar.gz"] = pkg
        doc = json.loads((ROOT / "packaging" / "components.json").read_text(encoding="utf-8"))
        for c in doc["components"]:
            if c["name"] in ("editor-cli", "editor-desktop"):
                c["platforms"]["linux-x64"] = {"url": "https://example.invalid/dl/editor.tar.gz", "sha256": sha(pkg), "size": len(pkg),
                                               "unpack": "tar.gz", "root": "fc",
                                               "entries": {"filmcraft_cli" if c["name"] == "editor-cli" else "mediar_editor":
                                                           "bin/filmcraft-cli" if c["name"] == "editor-cli" else "bin/filmcraft"}}
        assert not C.validate(doc)
        ed_ver = next(c["version"] for c in doc["components"] if c["name"] == "editor-cli")   # 版本跟着清单走，不写死
        man = tmp / "manifest.json"
        man.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        # 仓库的清单没有 Linux 一项（Linux 的包没批），所以这一条也要按测试自己写的清单读，不然在 Linux 上读不到大小
        old_man = os.environ.get("MEDIAR_COMPONENTS_MANIFEST")
        os.environ["MEDIAR_COMPONENTS_MANIFEST"] = str(man)
        try:
            t = mediar_mcp.editor_missing(["editor-cli", "editor-desktop"])
            real_mb = round(C.platform_spec("editor-cli")["size"] / 1e6)
        finally:
            if old_man is None:
                os.environ.pop("MEDIAR_COMPONENTS_MANIFEST", None)
            else:
                os.environ["MEDIAR_COMPONENTS_MANIFEST"] = old_man
        check("桌面版要命令行和桌面版两个组件：官方包是同一个，大小只算一次", f"约 {real_mb} MB" in t and t.startswith("[editor_missing]"), t)
        proj = tmp / "work" / "view_a.fcproj"
        proj.parent.mkdir()
        shutil.copy(ROOT / "work" / "cp1" / "view_a.fcproj", proj)
        env = {k: v for k, v in os.environ.items() if not k.startswith(("MEDIAR_", "FILMCRAFT_"))}
        env.update(MEDIAR_HOME=str(home), MEDIAR_COMPONENTS_MANIFEST=str(man), MEDIAR_MIRROR=srv.mirror, PYTHONIOENCODING="utf-8")
        mcp = Mcp([sys.executable, "-X", "utf8", "-I", str(core / "scripts" / "mediar_mcp.py"), "--project", str(proj),
                   "--log-dir", str(tmp / "logs")], env)
        try:
            mcp.req("initialize", {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "test", "version": "0"}})
            tools = [x["name"] for x in mcp.req("tools/list")["result"]["tools"]]
            check("工具列表里有 mediar_runtime", "mediar_runtime" in tools)

            err, text = mcp.call("timeline_overview")
            mb = round(len(pkg) / 1e6)
            check("没有编辑器时改片工具报 [editor_missing]：多大、从哪下、下一步调 mediar_runtime",
                  err and "[editor_missing]" in text and f"约 {mb} MB" in text and "官方组件源" in text
                  and 'mediar_runtime(action="install")' in text, text)
            cards = json.loads(subprocess.run(["node", str(CI / "client_card_check.cjs")], capture_output=True, text=True, encoding="utf-8",
                                              input=json.dumps([{"tool": "timeline_overview", "text": text, "isError": True},
                                                                {"tool": "timeline_overview", "text": text, "isError": True, "noInput": True}]),
                                              timeout=60).stdout)
            check("卡片：写「要装编辑器」和大小，按钮按了替创作者发「装 mediar 编辑器」", "要装编辑器" in cards[0]["text"]
                  and f"装 mediar 编辑器（约 {mb} MB）" in cards[0]["text"] and cards[0]["sent"] == ["装 mediar 编辑器"], cards[0])
            check("卡片：没有输入框时不画按钮", not cards[1]["installButtons"] and "装 mediar 编辑器（" not in cards[1]["text"], cards[1])

            err, text = mcp.call("mediar_runtime", {"action": "status"})
            st = json.loads(text)
            row = {r["name"]: r for r in st["components"]}
            check("status：编辑器命令行没装、能装、写了大小", not err and row["editor-cli"]["installed"] is None
                  and row["editor-cli"]["installable"] and row["editor-cli"]["size"] == len(pkg), text)

            srv.corrupt.add("editor.tar.gz")
            err, text = mcp.call("mediar_runtime", {"action": "install"})
            check("install：在后台装（started）", not err and json.loads(text).get("started") is True, text)
            err, text = mcp.call("mediar_runtime", {"action": "wait", "timeout_s": 60})
            check("镜像上的包被改坏：wait 报没装上、校验不过", err and "没装上" in text and "校验不过" in text, text)
            srv.corrupt.clear()

            srv.throttle = 512 * 1024
            err, text = mcp.call("mediar_runtime", {"action": "install"})
            check("重来：install 又开始装", not err and json.loads(text).get("started") is True, text)
            time.sleep(1.0)
            err, busy = mcp.call("timeline_overview")
            err2, again = mcp.call("mediar_runtime", {"action": "install"})
            srv.throttle = 0
            check("装的时候再调改片工具：报正在装、给进度，下一步 wait", err and "[editor_missing]" in busy and "正在装" in busy and "已下" in busy
                  and 'mediar_runtime(action="wait")' in busy, busy)
            check("装的时候再 install：不另起一个，叫你 wait", not err2 and json.loads(again).get("started") is False and "wait" in again, again)
            err, text = mcp.call("mediar_runtime", {"action": "wait", "timeout_s": 60})
            j = json.loads(text) if not err else {}
            check("wait：装好了（无头只要编辑器命令行）", not err and (j.get("job") or {}).get("state") == "done"
                  and f"editor-cli {ed_ver}" in (j.get("job") or {}).get("done", []), text)

            err, text = mcp.call("timeline_overview")
            ov = json.loads(text) if not err else {}
            check("装好以后同一个服务里接着改：timeline_overview 读出时间线", not err and len(ov.get("elements") or []) > 10, text[:300])
            check("用的是 MEDIAR_HOME 里新装的命令行", marker.is_file() and (home / "runtime" / "editor-cli" / ed_ver / "fc" / "bin" / "filmcraft-cli").is_file())
            err, text = mcp.call("mediar_runtime", {"action": "install"})
            check("再 install：说已经装好了", not err and json.loads(text).get("already") is True, text)
        finally:
            mcp.close()
    finally:
        srv.httpd.shutdown()
        shutil.rmtree(tmp, ignore_errors=True)

    failed = [l for l, ok in checks if not ok]
    print("全部通过" if not failed else f"有 {len(failed)} 项没过")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
