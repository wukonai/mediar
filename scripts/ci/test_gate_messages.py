"""收费工具被拒时的话术快照（开发文档 A-9，studio/auth/gate.py）。

每种被拒的情况一条：把 gate.denial() 拼出来的报错文字和 scripts/ci/expected/gate_messages.txt 逐字比，
话术改了要有意更新快照：python3 -X utf8 -I scripts/ci/test_gate_messages.py --update
另外核对：对创作者说的话里没有工具名、英文原因码；能从报错文字里取回；贾维斯卡片上显示的是这句话（有 node 时）。
"""
import atexit
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

# 不碰跑测试的人自己的 ~/.mediar：会话、租约、公钥和时钟记录、工具调用记录都在那里
os.environ["MEDIAR_HOME"] = tempfile.mkdtemp(prefix="mediar_home_test_")
atexit.register(shutil.rmtree, os.environ["MEDIAR_HOME"], True)

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
from studio.auth import gate  # noqa: E402

SNAPSHOT = os.path.join(ROOT, "scripts", "ci", "expected", "gate_messages.txt")
HUB = "https://hub.example.com"

CASES = [
    ("没连接账号（编辑器里的 MCP）", dict(mode="mcp", connected=False, hub=HUB)),
    ("没连接账号（贾维斯里）", dict(mode="jarvis", connected=False, hub=HUB)),
    ("登录失效（在账号中心退出了这一处）", dict(mode="jarvis", connected=True, user="carol", hub=HUB, lease_reason="no_lease_file",
                                  refresh_code="login_required", refresh_text="登录已失效，要重新连接 mediar 账号。")),
    ("服务器身份对不上", dict(mode="mcp", connected=True, user="carol", hub=HUB, lease_reason="no_lease_file",
                        refresh_code="key_mismatch", refresh_text="Hub 的验签公钥和上次登录时存下的不一样")),
    ("套餐不含这种用法（独立版 App 用 MCP 订阅）", dict(mode="standalone", connected=True, user="carol", hub=HUB,
                                          lease_reason="plan_not_allowed_for_standalone:mediar_mcp", plan="mediar_mcp")),
    ("没有订阅（续租被拒）", dict(mode="jarvis", connected=True, user="carol", hub=HUB, lease_reason="no_lease_file",
                          refresh_code="no_active_entitlement", refresh_text="这个账号没有 mediar 的有效订阅。")),
    ("离线太久（租约过了宽限期，连不上 Hub）", dict(mode="mcp", connected=True, user="bob", hub=HUB, lease_reason="lease_expired",
                                         refresh_code="network", refresh_text="连不上 Hub")),
    ("连不上 Hub（本机还没有租约）", dict(mode="jarvis", connected=True, user="bob", hub=HUB, lease_reason="no_lease_file",
                                  refresh_code="network", refresh_text="连不上 Hub")),
    ("Hub 报别的错（比如限流）", dict(mode="jarvis", connected=True, user="bob", hub=HUB, lease_reason="no_lease_file",
                                refresh_code="error", refresh_text="请求太频繁，稍后再试")),
    ("这台设备被挤下线（同一账号设备满了）", dict(mode="jarvis", connected=True, user="carol", hub=HUB, lease_reason="no_lease_file",
                                       refresh_code="device_limit", refresh_text="这台设备在 mediar 账号里被下线了")),
    ("会话是从别的电脑拷来的", dict(mode="mcp", connected=True, user="carol", hub=HUB, lease_reason="no_lease_file",
                             refresh_code="device_mismatch", refresh_text="本机的登录是在另一台电脑上建的")),
    ("刚续过、还是没有能用的订阅", dict(mode="jarvis", connected=True, user="carol", hub=HUB, lease_reason="no_lease_file")),
    ("本机授权文件对不上（签名不对）", dict(mode="jarvis", connected=True, user="bob", hub=HUB, lease_reason="invalid_signature")),
]


def render():
    out = []
    for name, kw in CASES:
        out.append(f"## {name}\n{gate.error_text(gate.denial(**kw))}\n")
    return "\n".join(out)


def main():
    text = render()
    if "--update" in sys.argv:
        os.makedirs(os.path.dirname(SNAPSHOT), exist_ok=True)
        with open(SNAPSHOT, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        print(f"已更新快照 {SNAPSHOT}（{len(CASES)} 条）")
        return 0
    with open(SNAPSHOT, encoding="utf-8") as f:
        want = f.read()
    if text != want:
        import difflib
        sys.stdout.writelines(difflib.unified_diff(want.splitlines(True), text.splitlines(True), "快照", "现在"))
        print("\n话术和快照不一样：确认是有意改的，就加 --update 更新快照。")
        return 1
    print(f"[PASS] 1. {len(CASES)} 种被拒的情况，报错文字和快照一致")

    codes = set()
    for name, kw in CASES:
        d = gate.denial(**kw)
        codes.add(d["code"])
        assert d["code"] in gate.CODES, (name, d)
        say = d["say"]
        # 对人说的话：不出现工具名、调用写法、英文原因码（mediar、MCP、App 和终端命令 mediar auth login 除外）
        rest = re.sub(r"mediar auth login|mediar|MCP|App", "", say.replace(f"「{kw.get('user', '')}」", ""))
        assert not re.search(r"[A-Za-z_]{3,}|\(|=", rest), (name, say)
        assert d["next"], (name, d)
        assert gate.parse(gate.error_text(d)) == d, (name, d)
    assert codes == set(gate.CODES), codes   # 每个码都至少有一种情况用到
    assert gate.parse("别的报错") is None
    print("[PASS] 2. 对创作者说的话里没有工具名和原因码；报错文字能拆回码、话、下一步；四个码都用到")

    node = shutil.which("node")
    if not node:
        print("[SKIP] 3. 没有 node，跳过贾维斯卡片")
    else:
        cases = [{"tool": "create_cover", "text": gate.error_text(gate.denial(**kw)), "isError": True} for _, kw in CASES]
        cp = subprocess.run([node, os.path.join(ROOT, "scripts", "ci", "client_card_check.cjs")], input=json.dumps(cases, ensure_ascii=False),
                            capture_output=True, text=True, encoding="utf-8", timeout=60)
        assert cp.returncode == 0, cp.stderr[-800:]
        cards = json.loads(cp.stdout)
        for (name, kw), card in zip(CASES, cards):
            d = gate.denial(**kw)
            t = card.get("text", "")
            assert d["say"][:60] in t, (name, t)
            assert "下一步" not in t and "mediar_account" not in t, (name, t)
            if d["code"] == "no_active_entitlement":
                assert any(l.get("href") == f"{HUB}/account" for l in card.get("links", [])), (name, card)
        print("[PASS] 3. 贾维斯卡片上显示的是对创作者说的话，不带给 agent 的下一步；没订阅的卡片有账号中心按钮")
    print("话术快照测试全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
