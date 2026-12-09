"""测试里扮演「创作者在浏览器里确认连接」的那一侧（开发文档 T-3）。两种：

- `approve()`：直接调 Hub 的接口，和确认页做的事一样（登录、看是谁在请求、点确认 / 不是我、退出）。快，不要浏览器。
- `approve_in_page()`：用真浏览器打开 Hub 的确认页 `/device`，填账号密码、点按钮（`page_steps.cjs`，要 Node 和 Playwright）。

`http()` 是测试共用的 JSON 请求。
"""
from __future__ import annotations

import json
import os
import subprocess
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional

CI = os.path.dirname(os.path.abspath(__file__))


def http(method, url, body=None, token=None):
    req = urllib.request.Request(url, data=json.dumps(body).encode() if body is not None else None, method=method,
                                 headers={"Content-Type": "application/json", **({"Authorization": f"Bearer {token}"} if token else {})})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def approve(hub, user, password, user_code, approve=True):
    """登录，看是谁在请求（验证码要是待确认的），点确认 / 不是我，退出。返回 Hub 给确认页的请求信息。"""
    st, doc = http("POST", f"{hub}/v1/auth/login", {"identifier": user, "password": password})
    assert st == 200, doc
    tok = doc["token"]
    st, info = http("GET", f"{hub}/v1/auth/device/info?user_code={user_code}", token=tok)
    assert st == 200 and info["status"] == "pending", info
    st, res = http("POST", f"{hub}/v1/auth/device/approve", {"user_code": user_code, "approve": approve}, token=tok)
    assert st == 200, res
    http("POST", f"{hub}/v1/auth/logout", {}, token=tok)
    return info


def has_playwright(node="node") -> bool:
    try:
        return subprocess.run([node, "-e", "require('playwright')"], capture_output=True, timeout=60).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def run_page(steps: List[list], node="node", shots: Optional[str] = None, viewport=(480, 900)) -> Dict[str, Any]:
    """按步骤操作网页（动作见 page_steps.cjs），返回 {ok, values, shots, error, at}。"""
    spec = {"viewport": list(viewport), "shots": shots or "", "steps": steps}
    r = subprocess.run([node, os.path.join(CI, "page_steps.cjs")], input=json.dumps(spec, ensure_ascii=False),
                       capture_output=True, text=True, encoding="utf-8", timeout=180)
    lines = [ln for ln in r.stdout.splitlines() if ln.startswith("{")]
    if not lines:
        return {"ok": False, "values": {}, "shots": [], "error": (r.stderr or r.stdout)[-600:], "at": None}
    return json.loads(lines[-1])



def section(sid: str) -> str:
    """等确认页切到某一节（s-code / s-login / s-confirm / s-done）的表达式。"""
    return f"!document.getElementById('{sid}').hidden"


def approve_in_page(hub, user, password, user_code, approve=True, node="node", shots=None, with_code_in_link=True) -> Dict[str, Any]:
    """真浏览器：打开客户端给的确认网址（with_code_in_link=False 时打开不带码的 /device 再手输），登录，读确认页上的客户端、电脑、
    验证码，点确认 / 不是我，等到「已连接 / 已拒绝」。values 里有 client、device、code_show、me、done、storage_left（页面退出后
    sessionStorage 里还留没留令牌）。"""
    steps: List[list] = []
    if with_code_in_link:
        steps.append(["goto", f"{hub}/device?code={user_code}"])
    else:
        steps += [["goto", f"{hub}/device"], ["visible", "#code"], ["shot", "0_输验证码.png"],
                  ["fill", "#code", user_code], ["click", "#code-next"]]
    steps += [["visible", "#user"], ["shot", "1_登录.png"], ["fill", "#user", user], ["fill", "#pass", password], ["click", "#login-go"],
              ["visible", "#approve"], ["text", "client", "#client"], ["text", "device", "#device"], ["text", "code_show", "#code-show"],
              ["text", "me", "#me"], ["shot", "2_确认.png"], ["click", "#approve" if approve else "#deny"],
              ["until", "ok", section("s-done")], ["text", "done", "#done-text"], ["shot", "3_完成.png"],
              ["until", "storage_left", "sessionStorage.getItem('mediar_hub_token') === null ? 'no' : false"]]
    return run_page(steps, node=node, shots=shots)
