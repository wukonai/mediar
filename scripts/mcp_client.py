"""最小的 stdio MCP 客户端：启动 filmcraft-cli mcp，按顺序调工具，把每次调用记进命令记录。

用法：py -3.12 -I scripts/mcp_client.py <记录目录> <calls.json> [mcp 参数...]
  calls.json：[{"tool": "render_frame", "args": {...}, "save_image": "work/cp0/x.png"}, ...]
  mcp 参数：原样传给 `filmcraft-cli mcp`，如 --project work/cp0/cp0_run.fcproj

每次 tools/call 在 <记录目录>/mcp_calls.jsonl 追加一行：工具、参数、耗时、是否出错、文本结果（过长截断）。
图片结果（base64 PNG）按 save_image 存盘。
"""
import base64
import datetime
import json
import os
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CLI = os.path.join(ROOT, "tools", "filmcraft-0.20.1", "filmcraft-0.20.1-windows-x64-portable", "filmcraft-cli.exe")
LIMIT = 6000


class Client:
    def __init__(self, args):
        self.p = subprocess.Popen([CLI, "mcp", *args], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, cwd=ROOT)
        self.next_id = 1

    def send(self, msg):
        self.p.stdin.write((json.dumps(msg, ensure_ascii=False) + "\n").encode("utf-8"))
        self.p.stdin.flush()

    def request(self, method, params=None):
        rid = self.next_id
        self.next_id += 1
        self.send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}})
        while True:
            line = self.p.stdout.readline()
            if not line:
                raise RuntimeError("MCP 服务器提前退出：" + self.p.stderr.read().decode("utf-8", "replace"))
            msg = json.loads(line)
            if msg.get("id") == rid:
                return msg
            # 通知（进度等）忽略

    def close(self):
        self.p.stdin.close()
        try:
            self.p.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.p.kill()
        return self.p.stderr.read().decode("utf-8", "replace")


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    log_dir, calls_path, mcp_args = sys.argv[1], sys.argv[2], sys.argv[3:]
    with open(calls_path, encoding="utf-8") as f:
        calls = json.load(f)
    os.makedirs(log_dir, exist_ok=True)
    log = open(os.path.join(log_dir, "mcp_calls.jsonl"), "a", encoding="utf-8", newline="\n")

    t0 = time.perf_counter()
    c = Client(mcp_args)
    init = c.request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                    "clientInfo": {"name": "mediar-validation", "version": "0"}})
    c.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
    info = init.get("result", {})
    print(f"initialize {time.perf_counter() - t0:.2f}s server={info.get('serverInfo')} protocol={info.get('protocolVersion')}")

    for call in calls:
        tool, args = call["tool"], call.get("args", {})
        started = datetime.datetime.now().astimezone()
        t = time.perf_counter()
        if tool == "__list_tools__":
            resp = c.request("tools/list")
        else:
            resp = c.request("tools/call", {"name": tool, "arguments": args})
        secs = time.perf_counter() - t
        texts, images = [], 0
        if "result" in resp:
            res = resp["result"]
            if tool == "__list_tools__":
                texts.append(json.dumps([{"name": x["name"], "title": x.get("title")} for x in res.get("tools", [])], ensure_ascii=False))
            for part in res.get("content", []):
                if part.get("type") == "text":
                    texts.append(part["text"])
                elif part.get("type") == "image":
                    images += 1
                    if call.get("save_image"):
                        dst = os.path.join(ROOT, call["save_image"])
                        os.makedirs(os.path.dirname(dst), exist_ok=True)
                        with open(dst, "wb") as f:
                            f.write(base64.b64decode(part["data"]))
            is_error = bool(res.get("isError"))
        else:
            texts.append(json.dumps(resp.get("error"), ensure_ascii=False))
            is_error = True
        text = "\n".join(texts)
        log.write(json.dumps({
            "at": started.isoformat(timespec="seconds"), "tool": tool, "args": args,
            "seconds": round(secs, 3), "isError": is_error, "images": images,
            "text": text if len(text) <= LIMIT else text[:LIMIT] + f"…（共 {len(text)} 字符，已截断）",
        }, ensure_ascii=False) + "\n")
        if call.get("save_text"):
            with open(os.path.join(ROOT, call["save_text"]), "w", encoding="utf-8", newline="\n") as f:
                f.write(text)
        print(f"{tool} {secs:.2f}s error={is_error} images={images} text={text[:300]!r}")

    err = c.close()
    log.close()
    if err.strip():
        print("stderr:", err[-2000:])


if __name__ == "__main__":
    main()
