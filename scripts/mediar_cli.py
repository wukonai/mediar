"""mediar 技能层的命令行客户端：连上 `mediar_mcp.py --tcp <端口>` 起的会话，调一个技能，打印结果（JSON）。

  python3 -I scripts/mediar_cli.py tools                          列出技能和参数
  python3 -I scripts/mediar_cli.py <技能> '<参数 JSON>'            调一个技能，例：find_elements '{"text":"9500亿"}'
环境变量 MEDIAR_PORT 指端口（默认 8765）。会话在服务器那边一直开着，撤销历史也在那边。
"""
import json
import os
import socket
import sys


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    s = socket.create_connection(("127.0.0.1", int(os.environ.get("MEDIAR_PORT", "8765"))), timeout=600)
    f = s.makefile("rw", encoding="utf-8", newline="\n")

    def req(method, params, rid):
        f.write(json.dumps({"jsonrpc": "2.0", "id": rid, "method": method, "params": params}, ensure_ascii=False) + "\n")
        f.flush()
        return json.loads(f.readline())

    if sys.argv[1] == "tools":
        r = req("tools/list", {}, 1)["result"]["tools"]
        for t in r:
            print(f"{t['name']}: {t['description']}\n  参数：{json.dumps(t['inputSchema'].get('properties', {}), ensure_ascii=False)}"
                  f"  必填：{t['inputSchema'].get('required', [])}")
        return
    args = json.loads(sys.argv[2]) if len(sys.argv) > 2 else {}
    r = req("tools/call", {"name": sys.argv[1], "arguments": args}, 1)["result"]
    text = r["content"][0]["text"]
    try:
        print(json.dumps(json.loads(text), ensure_ascii=False, indent=1))
    except json.JSONDecodeError:
        print(text)
    if r.get("isError"):
        sys.exit(1)


if __name__ == "__main__":
    main()
