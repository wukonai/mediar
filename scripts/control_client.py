"""FilmCraft 桌面版控制通道客户端：按顺序发请求，把每次调用记进命令记录。

用法：py -3.12 -I scripts/control_client.py <记录目录> <calls.json> [端口，默认 9876]
  环境变量 FILMCRAFT_CONTROL_TOKEN：启动桌面版时用的同一个令牌
  calls.json：[{"method": "ui.inspect", "params": {}}, ...]；
    可选 "save_text": 把结果存成文件；"sleep": 发之前等几秒（给界面时间画出来）

每次调用在 <记录目录>/control_calls.jsonl 追加一行：方法、参数、耗时、ok、结果（过长截断）。
"""
import datetime
import json
import os
import socket
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LIMIT = 6000


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    log_dir, calls_path = sys.argv[1], sys.argv[2]
    port = int(sys.argv[3]) if len(sys.argv) > 3 else 9876
    token = os.environ["FILMCRAFT_CONTROL_TOKEN"]
    with open(calls_path, encoding="utf-8") as f:
        calls = json.load(f)
    os.makedirs(log_dir, exist_ok=True)
    log = open(os.path.join(log_dir, "control_calls.jsonl"), "a", encoding="utf-8", newline="\n")
    s = socket.create_connection(("127.0.0.1", port), timeout=600)
    f = s.makefile("rw", encoding="utf-8", newline="\n")
    for i, call in enumerate(calls, 1):
        if call.get("sleep"):
            time.sleep(call["sleep"])
        method, params = call["method"], call.get("params", {})
        started = datetime.datetime.now().astimezone()
        t = time.perf_counter()
        f.write(json.dumps({"id": i, "token": token, "method": method, "params": params}, ensure_ascii=False) + "\n")
        f.flush()
        reply = json.loads(f.readline())
        secs = time.perf_counter() - t
        body = reply.get("result") if reply.get("ok") else reply.get("error")
        text = json.dumps(body, ensure_ascii=False)
        log.write(json.dumps({
            "at": started.isoformat(timespec="seconds"), "method": method, "params": params,
            "seconds": round(secs, 3), "ok": reply.get("ok"),
            "result": text if len(text) <= LIMIT else text[:LIMIT] + f"…（共 {len(text)} 字符，已截断）",
        }, ensure_ascii=False) + "\n")
        if call.get("save_text"):
            with open(os.path.join(ROOT, call["save_text"]), "w", encoding="utf-8", newline="\n") as out:
                json.dump(body, out, ensure_ascii=False, indent=1)
        print(f"{method} {secs:.2f}s ok={reply.get('ok')} {text[:300]}")
    s.close()
    log.close()


if __name__ == "__main__":
    main()
