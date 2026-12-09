"""调 filmcraft-cli 并把每次调用记进命令记录。

用法：py -3.12 -I scripts/fc.py <记录目录> [filmcraft-cli 参数...]
例：  py -3.12 -I scripts/fc.py work/cp0 --project work/cp0/p.fcproj inspect sequence

每次调用在 <记录目录>/commands.jsonl 追加一行：开始时间、参数、耗时、退出码、stdout/stderr（过长截断）。
stdout/stderr 原样转给调用方，退出码也原样返回。
"""
import datetime
import json
import os
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CLI = os.path.join(ROOT, "tools", "filmcraft-0.20.1", "filmcraft-0.20.1-windows-x64-portable", "filmcraft-cli.exe")
LIMIT = 4000


def clip(text):
    return text if len(text) <= LIMIT else text[:LIMIT] + f"…（共 {len(text)} 字符，已截断）"


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    log_dir, args = sys.argv[1], sys.argv[2:]
    os.makedirs(log_dir, exist_ok=True)
    started = datetime.datetime.now().astimezone()
    t = time.perf_counter()
    p = subprocess.run([CLI, *args], capture_output=True, cwd=ROOT)
    secs = time.perf_counter() - t
    out = p.stdout.decode("utf-8", "replace")
    err = p.stderr.decode("utf-8", "replace")
    with open(os.path.join(log_dir, "commands.jsonl"), "a", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps({
            "at": started.isoformat(timespec="seconds"),
            "args": args,
            "seconds": round(secs, 3),
            "exit": p.returncode,
            "stdout": clip(out),
            "stderr": clip(err),
        }, ensure_ascii=False) + "\n")
    sys.stdout.write(out)
    sys.stderr.write(err)
    sys.stderr.write(f"[fc] exit={p.returncode} {secs:.2f}s\n")
    sys.exit(p.returncode)


if __name__ == "__main__":
    main()
