"""工具收费表（开发文档 4.5 节、A-7，决-6 三档）的测试。

1. `mediar_mcp.py` 的 `TOOLS` 里每个工具在 `studio/auth/tiers.py` 里恰好一档，表里没有多出来的；
2. `GATED_PRODUCTION_TOOLS` 就是订阅档 + 按用量付费档；
3. 没登录起 `mediar mcp`（强制校验）：每个免费工具都不被授权拦（参数不全之类的别的错可以有），
   每个订阅、付费工具都报 `[login_required]`，话里有下一步。

用法：python3 -X utf8 -I scripts/ci/test_tiers.py
"""
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]
from studio.auth import GATED_PRODUCTION_TOOLS  # noqa: E402
from studio.auth import tiers  # noqa: E402

GATE = re.compile(r"\[(login_required|no_active_entitlement|lease_expired|hub_unreachable)\]")


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    checks = []

    def check(label, ok, detail=""):
        checks.append(bool(ok))
        print(f"[{'PASS' if ok else 'FAIL'}] {label}" + (f"：{detail}" if detail and not ok else ""), flush=True)

    import mediar_mcp as M
    names = [t[0] for t in M.TOOLS]
    dup = sorted({n for n in names if names.count(n) > 1})
    missing = sorted(set(names) - set(tiers.TOOL_TIERS))
    extra = sorted(set(tiers.TOOL_TIERS) - set(names))
    check(f"1. {len(names)} 个工具每个恰好一档，表里没有多余的", not dup and not missing and not extra
          and all(v in tiers.TIERS for v in tiers.TOOL_TIERS.values()), (dup, missing, extra))
    check("2. 要验租约的 = 订阅 + 按用量付费；三档都有工具；本地剪辑免费、云端大脑订阅", GATED_PRODUCTION_TOOLS == tiers.gated_tools()
          and {tiers.tier_of(n) for n in names} == set(tiers.TIERS)
          and tiers.tier_of("synthesize_voice") == tiers.PAID and tiers.tier_of("create_video") == tiers.SUBSCRIPTION
          and tiers.tier_of("plan_video") == tiers.SUBSCRIPTION and tiers.tier_of("set_number") == tiers.FREE
          and tiers.tier_of("timeline_overview") == tiers.FREE and tiers.tier_of("没见过的工具") == tiers.SUBSCRIPTION)

    with tempfile.TemporaryDirectory(prefix="mediar_tiers_") as td:
        env = {k: v for k, v in os.environ.items() if not k.startswith(("MEDIAR_", "JARVIS_"))}
        env.update(MEDIAR_HOME=str(Path(td) / "home"), MEDIAR_WORKSPACE=str(Path(td) / "ws"), MEDIAR_NO_BROWSER="1", PYTHONIOENCODING="utf-8")
        msgs = [{"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}}]
        msgs += [{"jsonrpc": "2.0", "id": i + 1, "method": "tools/call", "params": {"name": n, "arguments": {}}} for i, n in enumerate(names)]
        p = subprocess.run([sys.executable, "-X", "utf8", "-I", str(ROOT / "scripts" / "mediar.py"), "mcp"], env=env, cwd=td,
                           input="".join(json.dumps(m) + "\n" for m in msgs), capture_output=True, text=True, encoding="utf-8", timeout=300)
        got = {}
        for line in p.stdout.splitlines():
            if line.strip():
                m = json.loads(line)
                if m.get("id"):
                    res = m.get("result") or {}
                    text = ((res.get("content") or [{}])[0].get("text") or "") if res else json.dumps(m.get("error"), ensure_ascii=False)
                    got[names[m["id"] - 1]] = (bool(res.get("isError")) or "error" in m, text)
        check("3. 每个工具都有回答", set(got) == set(names), (sorted(set(names) - set(got)), p.stderr[-600:]))
        free_blocked = {n: t[:160] for n, (_, t) in got.items() if tiers.tier_of(n) == tiers.FREE and GATE.search(t)}
        check("4. 没登录时免费工具一个都不被授权拦", not free_blocked, free_blocked)
        not_blocked = {n: t[:160] for n, (err, t) in got.items() if tiers.tier_of(n) != tiers.FREE and not (err and "[login_required]" in t and "下一步" in t)}
        check("5. 没登录时订阅、付费工具都报 [login_required] 带下一步", not not_blocked, not_blocked)

    print("全部通过" if all(checks) else f"有 {checks.count(False)} 项没过")
    return 0 if all(checks) else 1


if __name__ == "__main__":
    sys.exit(main())
