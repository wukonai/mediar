"""技能层自己把 FilmCraft 桌面版带起来（mediar_mcp.py --launch auto）：第一步里接进贾维斯时用的就是这种方式。

只核对三件事：MCP 握手时不弹编辑器（第一次真要用时才起）；第一次调用时起桌面版、经 bridge 读到时间线；
editor_context 能读播放头，截帧能把图片返回给模型。桌面版留着不关（和真实使用一样，人的编辑器不随 harness 关掉）。
用法：python -X utf8 -I scripts/ci/launch_check.py --project <工程> --out <目录>
"""
import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from agent_demo import Client  # noqa: E402
import agent_demo  # noqa: E402

SCRIPTS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    out = os.path.abspath(a.out)
    os.makedirs(out, exist_ok=True)
    agent_demo.OUT = out   # Client 把技能层的 stderr 写到这里
    res, ok = {}, True
    t = time.perf_counter()
    c = Client([sys.executable, "-X", "utf8", "-I", os.path.join(SCRIPTS, "mediar_mcp.py"), "--launch", "auto",
                "--project", os.path.abspath(a.project), "--log-dir", out])
    res["握手（秒）"] = round(time.perf_counter() - t, 2)
    res["握手后有没有桌面版日志"] = os.path.exists(os.path.join(out, "filmcraft_app.log"))   # 应该没有：还没调用就不起
    ok &= not res["握手后有没有桌面版日志"]
    t = time.perf_counter()
    ov = c.call("timeline_overview")
    res["第一次调用（含起桌面版，秒）"] = round(time.perf_counter() - t, 2)
    res["timeline_overview"] = ov["result"]["counts"] if not ov["isError"] else ov["result"]
    ok &= not ov["isError"] and ov["result"]["counts"].get("字幕") == 34
    ctx = c.call("editor_context")
    res["editor_context"] = ctx["result"]
    ok &= not ctx["isError"] and ctx["result"].get("playhead_s") is not None
    t = time.perf_counter()
    r = c.req("tools/call", {"name": "preview_frame", "arguments": {"seconds": 16.8, "return_image": True}})["result"]
    res["preview_frame（秒）"] = round(time.perf_counter() - t, 2)
    kinds = [p["type"] for p in r.get("content", [])]
    res["preview_frame 返回"] = kinds
    ok &= kinds == ["text", "image"]
    # 画面从 file.saveCopy 副本另起无头命令行渲（决策记录 #67），不是桌面版的 Program 监视器截图
    calls = os.path.join(out, "mediar_frame_calls.jsonl")
    rows = [json.loads(x) for x in open(calls, encoding="utf-8")] if os.path.exists(calls) else []
    res["副本渲的画面"] = [{"秒": x["seconds"], "出错": x["isError"]} for x in rows if x["tool"] == "render_frame"]
    ok &= any(not x["出错"] for x in res["副本渲的画面"])
    c.close()
    res["通过"] = bool(ok)
    with open(os.path.join(out, "launch_check.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump(res, f, ensure_ascii=False, indent=1)
    print(json.dumps(res, ensure_ascii=False, indent=1)[:3000])
    if not ok:
        sys.exit("--launch auto 没通过")


if __name__ == "__main__":
    main()
