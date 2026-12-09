"""Mediar 本机安全授权激活门户页（`studio/auth/license_portal.py`）。

在 `127.0.0.1` 随机端口启动一次性安全网页（防 DNS 重绑定 + 随机路径令牌 + 表单 CSRF 令牌 + 严格 CSP）：
- 创作者无需把授权码或 `.lic` 凭据粘贴进聊天窗口或经过大模型；
- 支持三种激活方式：
  1. 跳转悟空 AI 商城注册/登录（新用户自动发放 14 天不限模板免费试用）→ 回本页点「一键同步激活」；
  2. 输入 `WUKON-...` 49 位正版授权码在线激活；
  3. 粘贴或导入 `.lic` 离线 / 批量体验授权凭据。
"""
from __future__ import annotations

import hmac
import html
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
import re
import secrets
import threading
import time
import urllib.parse
import webbrowser
from typing import Any, Callable, Dict, Optional, Tuple

from studio.auth import wukon_license
from studio.edition import active_edition

TTL_S = 900
MAX_BODY = 64 * 1024

_LOCAL_APP_ORIGIN_RE = re.compile(
    r"^(?:dsh-app://app|http://(?:127\.0\.0\.1|localhost)(?::\d+)?)$",
    re.IGNORECASE,
)


def _is_local_app_origin(origin: str) -> bool:
    return bool(origin and _LOCAL_APP_ORIGIN_RE.match(origin.strip()))


def _cors_headers(origin: str) -> Dict[str, str]:
    if _is_local_app_origin(origin):
        return {
            "Access-Control-Allow-Origin": origin.strip(),
            "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
            "Access-Control-Allow-Headers": "Content-Type",
            "Vary": "Origin",
        }
    return {}


_BG_LOCK = threading.Lock()
_BG_PORTAL: Optional["LicensePortalPage"] = None


def _render_html(
    st: Dict[str, Any],
    form_token: str,
    *,
    error: str = "",
    notice: str = "",
) -> str:
    e = html.escape
    comm = st.get("commercial") or {}
    entitled = bool(st.get("entitled"))
    plan_name = str(st.get("plan_name") or ("已激活" if entitled else "未激活"))
    days_left = comm.get("days_left")
    fp_short = str(comm.get("fingerprint_short") or "")
    full_fp = wukon_license.compute_device_fingerprint()
    market_url = str(comm.get("market_url") or "")
    trial_days = active_edition().trial_days
    trial_badge = f"领 {trial_days} 天免费试用" if trial_days > 0 else "开通订阅"

    css = (
        "*{box-sizing:border-box}"
        "body{font:14px/1.6 system-ui,-apple-system,'PingFang SC','Microsoft YaHei',sans-serif;"
        "max-width:680px;margin:28px auto;padding:0 18px;color:#111214;background:#f7f8fa}"
        "a{color:#ea580c;text-decoration:none}a:hover{text-decoration:underline}"
        ".head{display:flex;align-items:center;justify-content:space-between;gap:12px;margin-bottom:18px}"
        ".brand{display:flex;align-items:center;gap:10px;font-size:20px;font-weight:700;color:#111214}"
        ".logo{display:inline-flex;align-items:center;justify-content:center;width:32px;height:32px;"
        "border-radius:8px;background:#111214;color:#fff;font-weight:800}"
        ".card{background:#fff;border:1px solid rgba(17,18,20,.08);border-radius:14px;padding:16px 18px;margin-bottom:14px;"
        "box-shadow:0 1px 2px rgba(17,18,20,.04)}"
        ".card h2{margin:0 0 6px;font-size:15px;font-weight:600;color:#111214}"
        ".sub{color:#6b7280;font-size:13px;margin:0 0 12px}"
        ".badge{display:inline-block;padding:3px 10px;border-radius:999px;font-size:12px;font-weight:600}"
        ".b-ok{background:#eef9f3;color:#057a55;border:1px solid rgba(5,122,85,.18)}"
        ".b-warn{background:#fff4ec;color:#ea580c;border:1px solid rgba(234,88,12,.24)}"
        ".alert{padding:10px 13px;border-radius:10px;margin-bottom:14px;font-size:13px}"
        ".err{background:#fef2f2;color:#b91c1c;border:1px solid #fecaca}"
        ".ok{background:#eef9f3;color:#057a55;border:1px solid rgba(5,122,85,.22)}"
        ".btns{display:flex;flex-wrap:wrap;gap:9px;align-items:center}"
        ".btn{display:inline-flex;align-items:center;justify-content:center;height:36px;padding:0 15px;"
        "border-radius:8px;font:inherit;font-size:13px;font-weight:600;cursor:pointer;border:1px solid rgba(17,18,20,.14);"
        "background:#fff;color:#111214;text-decoration:none}"
        ".btn:hover{background:#f2f3f6;text-decoration:none}"
        ".btn-p{background:#ea580c;border-color:#ea580c;color:#fff}"
        ".btn-p:hover{background:#dc4f08;color:#fff}"
        "input,textarea{width:100%;padding:8px 11px;border-radius:8px;border:1px solid rgba(17,18,20,.16);"
        "background:#fff;color:#111214;font:13px/1.5 ui-monospace,Menlo,Consolas,monospace;margin-bottom:10px}"
        "input:focus,textarea:focus{outline:none;border-color:#ea580c}"
        ".meta{font-size:12px;color:#6b7280;display:flex;justify-content:space-between;flex-wrap:wrap;gap:8px;margin-top:8px}"
    )

    status_badge = (
        f"<span class='badge b-ok'>● 已激活 · {e(plan_name)}"
        + (f"（剩余 {int(days_left)} 天）" if isinstance(days_left, int) else "")
        + "</span>"
        if entitled
        else "<span class='badge b-warn'>● 未激活 Mediar 云服务</span>"
    )

    parts = [
        "<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'>",
        "<meta name='viewport' content='width=device-width,initial-scale=1'>",
        f"<title>Mediar 云服务 · 注册试用与授权激活</title><style>{css}</style></head><body>",
        "<div class='head'>",
        "<div class='brand'><span class='logo'>m</span><span>Mediar 云服务授权中心</span></div>",
        status_badge,
        "</div>",
    ]
    if error:
        parts.append(f"<div class='alert err'>{e(error)}</div>")
    if notice:
        parts.append(f"<div class='alert ok'>{e(notice)}</div>")

    parts.append(
        "<div class='card'>"
        "<h2>Mediar 核心 AI 视频创作云服务</h2>"
        "<p class='sub'>本地 MediarCut 时间线精剪与自带 API Key 对话免登录即可免费使用；"
        f"激活云服务后，立即解锁 96 位大 V 风格基因、25 套垂类 Playbook、128+ 高定动态模板与多比例封面渲染（新用户{trial_badge}，试用期不限模板）。</p>"
        "<div class='btns'>"
        f"<a class='btn btn-p' href='{e(market_url)}' target='_blank' rel='noopener noreferrer'>前往悟空 AI 商城注册 / 登录{e(trial_badge)} ↗</a>"
        f"<a class='btn' href='{e(market_url)}' target='_blank' rel='noopener noreferrer'>查看 Mediar 商城详情与订阅方案 ↗</a>"
        "</div>"
        "</div>"
    )

    parts.append(
        "<div class='card'>"
        "<h2>方式一：网页完成注册 / 登录后一键免输码激活（推荐）</h2>"
        "<p class='sub'>点击上方按钮在浏览器完成注册或登录后，系统已自动为当前电脑绑定免费试用或已购套餐；回到本页点下方按钮即可秒级同步生效。</p>"
        f"<form method='post'><input type='hidden' name='form_token' value='{e(form_token)}'>"
        "<input type='hidden' name='op' value='sync'>"
        "<button type='submit' class='btn btn-p'>我已完成注册 / 登录，一键同步激活</button>"
        "</form></div>"
    )

    parts.append(
        "<div class='card'>"
        "<h2>方式二：输入授权码激活</h2>"
        "<p class='sub'>如果您已在悟空 AI 软件商城购买订阅或收到 49 位正版授权码（以 WUKON- 开头），在此粘贴即可绑定本机。</p>"
        f"<form method='post'><input type='hidden' name='form_token' value='{e(form_token)}'>"
        "<input type='hidden' name='op' value='code'>"
        "<input type='text' name='code' placeholder='WUKON-xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx' autocomplete='off' spellcheck='false'>"
        "<button type='submit' class='btn'>立即激活授权码</button>"
        "</form></div>"
    )

    parts.append(
        "<div class='card'>"
        "<h2>方式三：导入离线或活动体验凭据（.lic）</h2>"
        "<p class='sub'>支持粘贴企业内网离线授权凭据或官方发放的免绑机限时体验凭据内容。</p>"
        f"<form method='post'><input type='hidden' name='form_token' value='{e(form_token)}'>"
        "<input type='hidden' name='op' value='offline'>"
        "<textarea name='lic' rows='3' placeholder='粘贴三段式 .lic 授权凭据文本…' spellcheck='false'></textarea>"
        "<button type='submit' class='btn'>验证并导入凭据</button>"
        "</form></div>"
    )

    if st.get("connected"):
        parts.append(
            "<div class='card'>"
            "<h2>本机授权维护</h2>"
            f"<p class='sub'>当前状态：{e(str(comm.get('mode_label') or ''))} · 套餐：{e(plan_name)}</p>"
            f"<form method='post'><input type='hidden' name='form_token' value='{e(form_token)}'>"
            "<input type='hidden' name='op' value='deactivate'>"
            "<button type='submit' class='btn'>清除本机缓存 / 切换账号</button>"
            "</form></div>"
        )

    parts.append(
        f"<div class='meta'><span>本机设备指纹：{e(full_fp)}（简写 {e(fp_short)}）</span>"
        "<span>本页仅在本机 127.0.0.1 运行，授权凭据私密保存在本地，不经过对话模型</span></div>"
        "</body></html>"
    )
    return "".join(parts)


class LicensePortalPage:
    """本机 `127.0.0.1` 安全授权激活页（支持多次尝试直至激活成功或超时）。"""

    def __init__(
        self,
        ttl_s: float = TTL_S,
        host: str = "127.0.0.1",
        on_change: Optional[Callable[[Dict[str, Any]], Any]] = None,
    ):
        self.token = secrets.token_urlsafe(24)
        self.form_token = secrets.token_urlsafe(24)
        self.ttl_s = ttl_s
        self.expires_at = time.time() + ttl_s
        self.on_change = on_change
        self.result: Optional[Dict[str, Any]] = None
        self.cancelled = False
        self._activated = threading.Event()
        self._closed = False
        self._lock = threading.Lock()
        portal = self

        class Handler(BaseHTTPRequestHandler):
            server_version = "mediar-lic"
            sys_version = ""
            timeout = 15

            def log_message(self, *_a: Any) -> None:
                pass

            def _send(self, code: int, body: str) -> None:
                data = body.encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Referrer-Policy", "no-referrer")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("X-Frame-Options", "DENY")
                self.send_header(
                    "Content-Security-Policy",
                    "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'",
                )
                self.end_headers()
                self.wfile.write(data)

            def _send_json(self, code: int, doc: Dict[str, Any], origin: str = "") -> None:
                data = json.dumps(doc, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Referrer-Policy", "no-referrer")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("X-Frame-Options", "DENY")
                for k, v in _cors_headers(origin).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(data)

            def _check(self) -> bool:
                port = self.server.server_address[1]
                if self.headers.get("Host", "") not in (f"127.0.0.1:{port}", f"localhost:{port}"):
                    self._send(400, "<p>仅允许从本机访问。</p>")
                    return False
                path = urllib.parse.urlsplit(self.path).path
                if not hmac.compare_digest(path.encode("utf-8"), f"/lic/{portal.token}".encode("utf-8")):
                    self._send(404, "<p>激活链接无效或已过期，请回到 Mediar 客户端重新点击打开。</p>")
                    return False
                if portal._closed or time.time() > portal.expires_at:
                    self._send(410, "<p>该本机激活窗口已超时关闭，请回到 Mediar 客户端重新点击打开。</p>")
                    return False
                return True

            def do_OPTIONS(self) -> None:  # noqa: N802
                if not self._check():
                    return
                origin = str(self.headers.get("Origin") or "").strip()
                if origin and not _is_local_app_origin(origin):
                    self._send_json(403, {"ok": False, "error": "拒绝跨站请求。"}, "")
                    return
                self.send_response(204)
                for k, v in _cors_headers(origin).items():
                    self.send_header(k, v)
                self.end_headers()

            def do_GET(self) -> None:  # noqa: N802
                if not self._check():
                    return
                origin = str(self.headers.get("Origin") or "").strip()
                if origin and not _is_local_app_origin(origin):
                    self._send_json(403, {"ok": False, "error": "拒绝跨站请求。"}, "")
                    return
                qs = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                accept = str(self.headers.get("Accept") or "")
                want_json = _is_local_app_origin(origin) or ("application/json" in accept) or (qs.get("format") == ["json"])
                if want_json:
                    self._send_json(
                        200,
                        {
                            "ok": True,
                            "form_token": portal.form_token,
                            "status": wukon_license.status(),
                            "urls": wukon_license.portal_urls(),
                        },
                        origin,
                    )
                    return
                self._send(200, _render_html(wukon_license.status(), portal.form_token))

            def do_POST(self) -> None:  # noqa: N802
                if not self._check():
                    return
                port = self.server.server_address[1]
                origin = str(self.headers.get("Origin") or "").strip()
                ctype = str(self.headers.get("Content-Type") or "").lower()
                is_json = ctype.startswith("application/json")
                if origin and origin not in (f"http://127.0.0.1:{port}", f"http://localhost:{port}", "null") and not _is_local_app_origin(origin):
                    if is_json:
                        self._send_json(403, {"ok": False, "error": "拒绝跨站请求。"}, "")
                    else:
                        self._send(403, "<p>拒绝跨站请求。</p>")
                    return
                try:
                    n = int(self.headers.get("Content-Length") or "0")
                except ValueError:
                    n = -1
                if not (0 < n <= MAX_BODY):
                    if is_json:
                        self._send_json(400, {"ok": False, "error": "提交内容大小异常。"}, origin)
                    else:
                        self._send(400, "<p>提交内容大小异常。</p>")
                    return
                raw = self.rfile.read(n).decode("utf-8", errors="replace")
                if is_json:
                    try:
                        parsed = json.loads(raw)
                        form = parsed if isinstance(parsed, dict) else {}
                    except ValueError:
                        self._send_json(400, {"ok": False, "error": "JSON 格式无效。"}, origin)
                        return
                else:
                    form = {k: v[0] for k, v in urllib.parse.parse_qs(raw, keep_blank_values=True).items()}

                if not hmac.compare_digest(str(form.get("form_token") or "").encode("utf-8"), portal.form_token.encode("utf-8")):
                    if is_json:
                        self._send_json(403, {"ok": False, "error": "表单校验失效，请重试。"}, origin)
                    else:
                        self._send(403, "<p>表单校验失效，请刷新本页重试。</p>")
                    return

                op = str(form.get("op") or "").strip()
                if op in ("cancel", "close"):
                    with portal._lock:
                        portal.cancelled = True
                        portal._activated.set()
                    if is_json:
                        self._send_json(200, {"ok": True, "done": True, "cancelled": True}, origin)
                    else:
                        self._send(200, _render_html(wukon_license.status(), portal.form_token, notice="已取消当前配置。"))
                    return
                try:
                    if op == "sync":
                        new_st = wukon_license.sync_registered_device()
                        msg = f"同步激活成功！当前套餐：{new_st.get('plan_name') or '有效'}。现在可以直接开始做视频！"
                    elif op == "code":
                        new_st = wukon_license.activate_code(str(form.get("code") or ""))
                        msg = f"授权码激活成功！当前套餐：{new_st.get('plan_name') or '有效'}。现在可以直接开始做视频！"
                    elif op == "offline":
                        new_st = wukon_license.import_offline_grant(str(form.get("lic") or ""))
                        msg = f"凭据导入成功！当前套餐：{new_st.get('plan_name') or '有效'}。现在可以直接开始做视频！"
                    elif op == "deactivate":
                        new_st = wukon_license.deactivate_local()
                        msg = "已清除本机缓存的授权状态。"
                    else:
                        if is_json:
                            self._send_json(400, {"ok": False, "error": "未知操作请求。"}, origin)
                            return
                        raise wukon_license.CommercialLicenseError("未知操作请求。")
                except wukon_license.CommercialLicenseError as exc:
                    if is_json:
                        self._send_json(400, {"ok": False, "error": str(exc), "status": wukon_license.status()}, origin)
                    else:
                        self._send(200, _render_html(wukon_license.status(), portal.form_token, error=str(exc)))
                    return

                with portal._lock:
                    portal.result = new_st
                    if new_st.get("entitled"):
                        portal._activated.set()
                if portal.on_change:
                    try:
                        portal.on_change(new_st)
                    except Exception:
                        pass
                if is_json:
                    self._send_json(
                        200,
                        {"ok": True, "status": new_st, "message": msg, "done": bool(new_st.get("entitled"))},
                        origin,
                    )
                else:
                    self._send(200, _render_html(new_st, portal.form_token, notice=msg))

        self._httpd = HTTPServer((host, 0), Handler)
        self.port = self._httpd.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}/lic/{self.token}"
        self._thread: Optional[threading.Thread] = None

    def start(self) -> "LicensePortalPage":
        self._thread = threading.Thread(target=self._httpd.serve_forever, kwargs={"poll_interval": 0.25}, daemon=True)
        self._thread.start()
        return self

    def is_alive(self) -> bool:
        return not self._closed and time.time() < self.expires_at

    def wait(self, timeout_s: Optional[float] = None) -> Tuple[str, Dict[str, Any]]:
        limit = self.expires_at - time.time() if timeout_s is None else min(timeout_s, self.expires_at - time.time())
        ok = self._activated.wait(max(0.1, limit))
        return ("activated" if ok else "pending", self.result or wukon_license.status())

    def close(self) -> None:
        self._closed = True
        self._httpd.shutdown()
        self._httpd.server_close()
        if self._thread:
            self._thread.join(timeout=2)


def ensure_background_portal(
    *,
    on_change: Optional[Callable[[Dict[str, Any]], Any]] = None,
    open_browser: bool = True,
) -> LicensePortalPage:
    """在长驻进程（如 `mediar-mcp`）中复用或新建本机激活门户，并按需弹出系统浏览器。"""
    global _BG_PORTAL
    with _BG_LOCK:
        if _BG_PORTAL is None or not _BG_PORTAL.is_alive():
            _BG_PORTAL = LicensePortalPage(ttl_s=TTL_S, on_change=on_change).start()
        elif on_change is not None:
            _BG_PORTAL.on_change = on_change
        portal = _BG_PORTAL
    if open_browser and os.environ.get("MEDIAR_NO_BROWSER", "0") != "1":
        try:
            webbrowser.open(portal.url)
        except Exception:
            pass
    return portal


def run_setup_portal(
    job: Any,
    *,
    on_change: Optional[Callable[[Dict[str, Any]], Any]] = None,
    open_browser: Optional[Callable[[str], Any]] = None,
    ttl_s: float = TTL_S,
    inline: bool = False,
) -> Dict[str, Any]:
    """供 `mediar setup license` / `mediar setup login` 调用：打开本机激活通道并等待激活或取消。"""
    p = LicensePortalPage(ttl_s=ttl_s, on_change=on_change).start()
    urls = wukon_license.portal_urls()
    try:
        job.update(
            state="pending",
            url=p.url,
            verification_url=p.url,
            form_token=p.form_token,
            inline_only=bool(inline),
            market_url=urls["market_url"],
            login_url=urls["login_url"],
            register_url=urls["register_url"],
            expires_at=int(p.expires_at),
        )
        if not inline:
            opener = open_browser or webbrowser.open
            if os.environ.get("MEDIAR_NO_BROWSER", "0") != "1":
                try:
                    opener(p.url)
                except Exception:
                    pass
        state, st = p.wait()
        if p.cancelled:
            return job.update(
                state="done",
                cancelled=True,
                say="已取消授权配置",
                url=None,
                verification_url=None,
            )
        if state == "activated" or st.get("entitled"):
            time.sleep(0.4)
            return job.update(
                state="done",
                entitled=True,
                user=st.get("user"),
                plan_name=st.get("plan_name"),
                say=f"已激活 Mediar 云服务（{st.get('plan_name') or '有效'}）",
                url=None,
                verification_url=None,
            )
        raise RuntimeError("激活窗口已超时关闭；如需继续激活，请再次点击「免费注册领 14 天试用 / 激活授权」。")
    finally:
        p.close()
