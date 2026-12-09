"""FilmCraft MCP（stdio）的 Python 驱动库：一步一调，读返回值，逐条记录。

    from fcmcp import FilmCraft
    with FilmCraft("work/cp1", ["--project", "p.fcproj"]) as fc:
        seq = fc.run("file.newSequence", name="S", fps=30)["sequence"]
        fc.inspect()                       # sequence_inspect 的 JSON
        fc.frame(3.0, "work/cp1/f.png")    # render_frame 存 PNG

每次 tools/call 追加到 <记录目录>/mcp_calls.jsonl（工具、参数、耗时、出错与否、结果摘要）。
command_run 出错时抛 FilmCraftError（带引擎的报错原文）。
"""
import base64
import datetime
import json
import os
import subprocess
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEV_CLI = (os.path.join(ROOT, "tools", "filmcraft-0.20.1", "filmcraft-0.20.1-windows-x64-portable", "filmcraft-cli.exe") if os.name == "nt" else
           os.path.join(ROOT, "tools", "filmcraft-0.20.1-linux", "filmcraft-0.20.1-linux-x86_64", "bin", "filmcraft-cli"))   # 云端 Linux 容器（决策记录 #37）


def _default_cli():
    """编辑器命令行：FILMCRAFT_CLI → studio/runtime.py 的找法（随包、按需目录 MEDIAR_HOME/runtime/editor-cli、仓库 tools/、PATH）
    → 仓库 tools/ 里的官方版（找不到时报错里写的也是这个路径）。运行时里的 core 没有 tools/，靠按需目录找到（开发文档 J-2）。"""
    env = os.environ.get("FILMCRAFT_CLI")
    if env:
        return env
    try:
        import sys
        if ROOT not in sys.path:
            sys.path.append(ROOT)
        from studio.runtime import resolve_filmcraft_cli
        return resolve_filmcraft_cli() or DEV_CLI
    except ImportError:
        return DEV_CLI


CLI = _default_cli()
LIMIT = 2000
TICKS = 254_016_000_000


def ticks(seconds):
    return round(seconds * TICKS)


class FilmCraftError(RuntimeError):
    pass


class FilmCraft:
    def __init__(self, log_dir, mcp_args=(), log_name="mcp_calls.jsonl"):
        os.makedirs(log_dir, exist_ok=True)
        self.log = open(os.path.join(log_dir, log_name), "a", encoding="utf-8", newline="\n")
        self.p = subprocess.Popen([CLI, "mcp", *mcp_args], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, cwd=ROOT)
        self.next_id = 1
        self.calls = 0
        self.seconds = 0.0
        self._request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                     "clientInfo": {"name": "mediar-validation", "version": "0"}})
        self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    # ---- 传输
    def _send(self, msg):
        self.p.stdin.write((json.dumps(msg, ensure_ascii=False) + "\n").encode("utf-8"))
        self.p.stdin.flush()

    def _request(self, method, params):
        rid = self.next_id
        self.next_id += 1
        self._send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        while True:
            line = self.p.stdout.readline()
            if not line:
                raise FilmCraftError("MCP 服务器提前退出：" + self.p.stderr.read().decode("utf-8", "replace")[-2000:])
            msg = json.loads(line)
            if msg.get("id") == rid:
                return msg

    def call(self, tool, args=None, save_image=None):
        args = args or {}
        started = datetime.datetime.now().astimezone()
        t = time.perf_counter()
        deadline = t + 15.0
        while True:
            resp = self._request("tools/call", {"name": tool, "arguments": args})
            secs = time.perf_counter() - t
            texts, images, is_error = [], 0, True
            if "result" in resp:
                res = resp["result"]
                is_error = bool(res.get("isError"))
                for part in res.get("content", []):
                    if part.get("type") == "text":
                        texts.append(part["text"])
                    elif part.get("type") == "image":
                        images += 1
                        if save_image and not is_error:
                            os.makedirs(os.path.dirname(os.path.abspath(save_image)), exist_ok=True)
                            with open(save_image, "wb") as f:
                                f.write(base64.b64decode(part["data"]))
            else:
                texts.append(json.dumps(resp.get("error"), ensure_ascii=False))
            text = "\n".join(texts)
            if is_error and "FilmCraft is still starting" in text and time.perf_counter() < deadline:
                time.sleep(0.5)
                continue
            break
        self.calls += 1
        self.seconds += secs
        self.log.write(json.dumps({
            "at": started.isoformat(timespec="seconds"), "tool": tool, "args": args, "seconds": round(secs, 3),
            "isError": is_error, "images": images,
            "text": text if len(text) <= LIMIT else text[:LIMIT] + f"…（共 {len(text)} 字符）",
        }, ensure_ascii=False) + "\n")
        self.log.flush()
        if is_error:
            raise FilmCraftError(f"{tool} {json.dumps(args, ensure_ascii=False)[:300]} → {text[:600]}")
        try:
            return json.loads(text) if text else None
        except json.JSONDecodeError:
            return text

    # ---- 常用
    def run(self, command_id, **params):
        return self.call("command_run", {"id": command_id, "params": params})

    def batch(self, steps, stop_on_error=True):
        return self.call("command_batch", {"steps": steps, "stop_on_error": stop_on_error})

    def inspect(self):
        return self.call("sequence_inspect")

    def project(self):
        return self.call("project_inspect")

    def frame(self, seconds, path):
        return self.call("render_frame", {"seconds": seconds}, save_image=path)

    def close(self):
        try:
            self.p.stdin.close()
            self.p.wait(timeout=30)
        except Exception:
            self.p.kill()
        self.log.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
