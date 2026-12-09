"""脚本化的模拟模型：兼容 Anthropic Messages（/v1/messages，流式 SSE 和非流式都行），按剧本发工具调用。

给「不用真 key 的端到端测试」用（scripts/ci/urjarvis_e2e.py）：harness 以为在和模型说话，模型这边按剧本一步步调 mediar 的工具，
每一步看上一步工具的返回再决定下一步，最后用一句话收尾。每个请求原样记进 requests.jsonl（工具列表、系统提示、消息），
测试拿它核对 harness 有没有把 mediar 的工具、说明和技能交给模型。
剧本是一个函数：play(请求, 第几轮工具调用, 上一轮工具结果) → ("tool", 工具名后缀, 参数) 或 ("text", 文字)。
"""
import hashlib
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def tool_results(messages):
    """最后一条 user 消息里的工具结果文字"""
    for m in reversed(messages):
        if m.get("role") != "user" or not isinstance(m.get("content"), list):
            continue
        out = []
        for b in m["content"]:
            if b.get("type") == "tool_result":
                c = b.get("content")
                if isinstance(c, list):
                    c = "".join(x.get("text", "") for x in c if isinstance(x, dict))
                out.append({"tool_use_id": b.get("tool_use_id"), "text": c or "", "is_error": bool(b.get("is_error"))})
        return out
    return []


def tool_rounds(messages):
    return sum(1 for m in messages if m.get("role") == "assistant" and isinstance(m.get("content"), list)
               and any(b.get("type") == "tool_use" for b in m["content"]))


class MockLLM:
    def __init__(self, play, log_path, port=0, watch=()):
        self.play, self.log_path, self.n, self.watch = play, log_path, 0, list(watch)
        self.lock = threading.Lock()
        mock = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                self.send_response(404)
                self.end_headers()

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
                if not self.path.split("?")[0].rstrip("/").endswith("/messages"):   # SDK 可能带 ?beta=true
                    with open(mock.log_path, "a", encoding="utf-8", newline="\n") as f:
                        f.write(json.dumps({"unknown_path": self.path}, ensure_ascii=False) + "\n")
                    self.send_response(404)
                    self.end_headers()
                    return
                blocks, stop = mock.respond(body, dict(self.headers))
                msg = {"id": f"msg_{mock.n}", "type": "message", "role": "assistant", "model": body.get("model", "mock"),
                       "content": blocks, "stop_reason": stop, "stop_sequence": None, "usage": {"input_tokens": 100, "output_tokens": 20}}
                if body.get("stream"):
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Cache-Control", "no-cache")
                    self.end_headers()

                    def ev(name, data):
                        self.wfile.write(f"event: {name}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n".encode("utf-8"))
                        self.wfile.flush()
                    ev("message_start", {"type": "message_start", "message": msg | {"content": [], "stop_reason": None}})
                    for i, b in enumerate(blocks):
                        if b["type"] == "text":
                            ev("content_block_start", {"type": "content_block_start", "index": i, "content_block": {"type": "text", "text": ""}})
                            ev("content_block_delta", {"type": "content_block_delta", "index": i, "delta": {"type": "text_delta", "text": b["text"]}})
                        else:
                            ev("content_block_start", {"type": "content_block_start", "index": i,
                                                       "content_block": {"type": "tool_use", "id": b["id"], "name": b["name"], "input": {}}})
                            ev("content_block_delta", {"type": "content_block_delta", "index": i,
                                                       "delta": {"type": "input_json_delta", "partial_json": json.dumps(b["input"], ensure_ascii=False)}})
                        ev("content_block_stop", {"type": "content_block_stop", "index": i})
                    ev("message_delta", {"type": "message_delta", "delta": {"stop_reason": stop, "stop_sequence": None}, "usage": {"output_tokens": 20}})
                    ev("message_stop", {"type": "message_stop"})
                else:
                    data = json.dumps(msg, ensure_ascii=False).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", port), H)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def respond(self, body, headers):
        with self.lock:
            self.n += 1
            msgs = body.get("messages") or []
            tools = [t.get("name") for t in body.get("tools") or []]
            rounds, results = tool_rounds(msgs), tool_results(msgs)
            system = body.get("system")
            system_text = system if isinstance(system, str) else "".join(b.get("text", "") for b in system or [] if isinstance(b, dict))
            blob = json.dumps(body, ensure_ascii=False)   # 说明和技能目录可能在系统提示里，也可能在工具描述或消息里
            try:
                kind, *rest = self.play(body, rounds, results)
            except Exception as e:  # noqa: BLE001  剧本出错也要给 harness 一个回答，错误写进记录
                kind, rest = "text", [f"模拟模型剧本出错：{type(e).__name__}: {e}"]
            if kind == "tool":
                suffix, args = rest
                name = next((t for t in tools if t == suffix or t.endswith("__" + suffix)), None)
                if name is None:
                    kind, rest = "text", [f"工具列表里没有 {suffix}（有 {len(tools)} 个工具）"]
            if kind == "tool":
                blocks, stop = [{"type": "tool_use", "id": f"toolu_{self.n}", "name": name, "input": args}], "tool_use"
            else:
                blocks, stop = [{"type": "text", "text": rest[0]}], "end_turn"
            with open(self.log_path, "a", encoding="utf-8", newline="\n") as f:
                f.write(json.dumps({"n": self.n, "model": body.get("model"), "stream": bool(body.get("stream")), "tools": tools,
                                    "system": system_text, "rounds": rounds, "tool_results": results, "reply": blocks,
                                    "seen": [w for w in self.watch if w in blob],
                                    "messages": len(msgs), "headers": {k: v for k, v in headers.items() if k.lower().startswith("anthropic")},
                                    # 凭据只记哈希：测试核对上游收到的是哪一把（比如 Hub 转发时换成了服务端的 key）
                                    "auth_sha": hashlib.sha256(str(next((v for k, v in headers.items() if k.lower() in (
                                        "authorization", "x-api-key")), "")).encode()).hexdigest()[:16]},
                                   ensure_ascii=False) + "\n")
            return blocks, stop

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
