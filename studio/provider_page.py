"""配音、数字人的服务配置：本机一次性网页（开发文档 S-9，决策记录 #98）。

key 不经过对话、模型，也不经过贾维斯的设置（那些会存进 profile 的 cordis.patch.yml）：形态 1 设置里「配音和数字人」点「修改」，
Host 一半起 `mediar setup providers`，这里在 127.0.0.1 的随机端口上开一个只认一次性网址的小网页，创作者在浏览器里填、保存，
key 只写进 MEDIAR_HOME/providers.json（studio/providers/config.py 的 save_user_provider_config，只有本人能读）。
保存一次、或 10 分钟没人保存，网页就关掉。网址（带一次性的码）写在进度文件 setup-providers.json 里，设置页读它画「在浏览器里打开」。

- 只听 127.0.0.1；Host 头不是 127.0.0.1:端口 / localhost:端口 的一律 400（挡 DNS 重绑定）；路径里的码不对一律 404。
- 保存是表单 POST，要带页面里的码（和网址上的不是同一个），Origin 有的话必须是这个网页自己。
- 页面不引用任何外部资源（CSP default-src 'none'），不让别的网页嵌（frame-ancestors 'none'），不带 Referer（网址里有码）。
- 页面上 key 只写「已填 / 没填」；进度文件、setup.json 里也只有这两个字。
"""
from __future__ import annotations

import hmac
import html
import json
import re
import secrets
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any, Callable, Dict, Optional, Tuple

from studio.providers import config as P

_LOCAL_APP_ORIGIN_RE = re.compile(r"^(?:dsh-app://app|https?://(?:127\.0\.0\.1|localhost)(?::\d{1,5})?)$")

TTL_S = 600
MAX_BODY = 32 * 1024
MAX_FIELD = 512
MAX_KEY = 4096

# 网页上给填的字段：(字段, 说明, 只给哪一种)；更细的（headers、extra_payload、自定义 HTTP 的模板）照旧在对话里让 agent 调 configure_providers
FIELDS: Tuple[Tuple[str, str, Optional[str]], ...] = (
    ("voice_id", "音色 ID", "tts"),
    ("avatar_id", "数字人形象 ID", "avatar"),
    ("model", "模型", None),
    ("api_base", "接口地址（api_base）", None),
    ("endpoint", "完整接口网址（endpoint，选填）", None),
    ("group_id", "Group ID（MiniMax 要）", "tts"),
)
PRICE = {"tts": ("price_cny_per_1k_chars", "单价：每千字多少元（估花费用，选填）"),
         "avatar": ("price_cny_per_minute", "单价：每分钟多少元（估花费用，选填）")}
SUPPORTED = {"tts": P.SUPPORTED_TTS_PROVIDERS, "avatar": P.SUPPORTED_AVATAR_PROVIDERS}
TITLE = {"tts": "配音", "avatar": "数字人"}
SOURCE = {"user_byok": "你自己的配置（providers.json 或 MEDIAR_* 环境变量）", "jarvis_managed": "贾维斯托管",
          "local_fallback": "本机兜底", "call_override": "单次参数", "unconfigured": "没配置"}


class PageError(ValueError):
    pass


# ---------------------------------------------------------------------------------------------------- 现在的配置

def _own_section(kind: str) -> Dict[str, Any]:
    doc, _ = P.load_user_provider_file()
    sec = doc.get(kind) if isinstance(doc, dict) else None
    return dict(sec) if isinstance(sec, dict) else {}


def summary() -> Dict[str, Any]:
    """设置页显示的：每一种现在生效的服务、从哪来、几个不是机密的字段，key 只说有没有。不联网。"""
    out: Dict[str, Any] = {}
    for kind in ("tts", "avatar"):
        cfg = P.resolve_provider_config(kind)
        src = cfg.get("config_source") or "unconfigured"
        row: Dict[str, Any] = {"provider": cfg.get("provider") or "unconfigured", "source": src, "source_label": SOURCE.get(src, src),
                               "ready": cfg.get("provider") != "unconfigured", "has_key": bool(str(cfg.get("api_key") or "").strip())}
        for name, _label, only in FIELDS:
            if only in (None, kind) and cfg.get(name):
                row[name] = str(cfg[name])[:MAX_FIELD]
        field = PRICE[kind][0]
        if cfg.get(field) not in (None, ""):
            row[field] = cfg.get(field)
        out[kind] = row
    return out


# ---------------------------------------------------------------------------------------------------- 表单

def _clean(value: Any, label: str, limit: int = MAX_FIELD) -> str:
    s = str(value or "").strip()
    if len(s) > limit:
        raise PageError(f"{label}太长了（最多 {limit} 个字）")
    if any(ord(c) < 32 for c in s):
        raise PageError(f"{label}里不能有换行和控制字符")
    return s


KEEP, CLEAR = "", "__clear__"   # 服务那一栏的两个特殊值：这一种不改；删掉自己的这一节（回到贾维斯托管或本机兜底）


def parse_form(kind: str, form: Dict[str, str], own: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    """表单 → 要合并进 providers.json 的那一节（save_user_provider_config 的格式：给 None 的字段删掉）；这一种不改返回 None。
    own 是 providers.json 里现在的这一节（删掉时要知道有哪些字段）。"""
    provider = _clean(form.get("provider"), "服务")
    if provider == KEEP:
        return None
    if provider == CLEAR:
        return {k: None for k in (own or {})} or None
    if provider not in SUPPORTED[kind]:
        raise PageError(f"不认识的{TITLE[kind]}服务：{provider}")
    sec: Dict[str, Any] = {"provider": provider}
    for name, label, only in FIELDS:
        if only not in (None, kind):
            continue
        v = _clean(form.get(name), label)
        if v and name in ("api_base", "endpoint"):
            u = urllib.parse.urlsplit(v)
            if u.scheme not in ("http", "https") or not u.netloc:
                raise PageError(f"{label}要是 http:// 或 https:// 开头的网址")
        sec[name] = v or None
    field, label = PRICE[kind]
    price = _clean(form.get(field), label)
    if price:
        try:
            n = float(price)
        except ValueError as e:
            raise PageError(f"{label}要是数") from e
        if not (0 <= n < 1e6):
            raise PageError(f"{label}要在 0 到 100 万之间")
        sec[field] = n
    else:
        sec[field] = None
    key = str(form.get("api_key") or "").strip()
    if key:
        sec["api_key"] = _clean(key, "key", MAX_KEY)
    elif form.get("clear_key") == "1":
        sec["api_key"] = None
    return sec


def _page(kind_values: Dict[str, Dict[str, Any]], form_token: str, error: str = "", done: str = "") -> str:
    e = html.escape
    css = ("body{font:15px/1.6 system-ui,-apple-system,'PingFang SC','Microsoft YaHei',sans-serif;max-width:640px;margin:32px auto;padding:0 16px;"
           "color:#1d1511;background:#fff}h1{font-size:20px}h2{font-size:16px;margin:24px 0 8px}label{display:block;margin:10px 0 2px;color:#555;font-size:13px}"
           "input,select{box-sizing:border-box;width:100%;padding:7px 9px;font:inherit;border:1px solid #ccc;border-radius:6px}"
           ".row{display:flex;gap:8px;align-items:center}.row input{width:auto}.hint{color:#888;font-size:12px}"
           ".err{background:#fdecea;color:#a3281d;padding:8px 10px;border-radius:6px}.ok{background:#e8f5ec;color:#1c6b37;padding:8px 10px;border-radius:6px}"
           "button{margin-top:20px;padding:8px 18px;font:inherit;font-weight:600;color:#fff;background:#ff6a00;border:0;border-radius:6px;cursor:pointer}"
           "@media (prefers-color-scheme:dark){body{color:#eee;background:#1d1511}input,select{background:#2a201b;color:#eee;border-color:#555}label{color:#bbb}}")
    head = (f"<!doctype html><html lang=zh-CN><head><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
            f"<title>mediar 配音和数字人</title><style>{css}</style></head><body><h1>mediar · 配音和数字人</h1>")
    if done:
        return head + f"<p class=ok>{e(done)}</p><p>这一页可以关掉了。回到 mediar 的设置里就能看到新的配置。</p></body></html>"
    parts = [head, "<p class=hint>这里填的只存在这台电脑上（mediar 的 providers.json，只有你能读），不会发给对话里的模型。"
                   "这一页 10 分钟内保存一次有效。</p>"]
    if error:
        parts.append(f"<p class=err>{e(error)}</p>")
    parts.append(f"<form method=post><input type=hidden name=form_token value='{e(form_token)}'>")
    for kind in ("tts", "avatar"):
        cur = kind_values.get(kind) or {}
        provider = cur.get("provider") or KEEP
        special = [(KEEP, f"（不在这里配，用现在的：{cur.get('now') or '没配置'}）")] if not cur.get("own") else [(CLEAR, "删掉这里的配置（用贾维斯托管或本机兜底）")]
        opts = "".join(f"<option value='{e(v)}'{' selected' if v == provider else ''}>{e(t)}</option>" for v, t in special) + "".join(
            f"<option value='{e(p)}'{' selected' if p == provider else ''}>{e(p)}</option>" for p in SUPPORTED[kind])
        parts.append(f"<h2>{TITLE[kind]}</h2><label for={kind}-provider>服务</label><select id={kind}-provider name={kind}.provider>{opts}</select>")
        for name, label, only in FIELDS:
            if only in (None, kind):
                parts.append(f"<label for={kind}-{name}>{e(label)}</label><input id={kind}-{name} name={kind}.{name} value='{e(str(cur.get(name) or ''))}' autocomplete=off>")
        field, label = PRICE[kind]
        price = cur.get(field)
        parts.append(f"<label for={kind}-price>{e(label)}</label><input id={kind}-price name={kind}.{field} inputmode=decimal "
                     f"value='{e('' if price in (None, '') else str(price))}' autocomplete=off>")
        has = bool(cur.get("has_key"))
        parts.append(f"<label for={kind}-key>key（{'已填，留空不改' if has else '没填'}）</label>"
                     f"<input id={kind}-key name={kind}.api_key type=password autocomplete=new-password spellcheck=false>")
        if has:
            parts.append(f"<div class=row><input id={kind}-clear type=checkbox name={kind}.clear_key value=1><label for={kind}-clear style='margin:0'>删掉已填的 key</label></div>")
    parts.append("<button type=submit>保存</button></form></body></html>")
    return "".join(parts)


def _own_values() -> Dict[str, Dict[str, Any]]:
    """网页上预先填好的值：只取 providers.json 里自己的那一节（贾维斯托管、环境变量里的值不写进表单，免得存回去）。
    自己没配的那一种，服务一栏默认「不在这里配」，保存时不动它。"""
    out: Dict[str, Dict[str, Any]] = {}
    current = summary()
    for kind in ("tts", "avatar"):
        own = _own_section(kind)
        vals: Dict[str, Any] = {k: v for k, v in own.items() if k != "api_key" and not isinstance(v, (dict, list))}
        vals["own"] = bool(own)
        vals["provider"] = own.get("provider") if own.get("provider") in SUPPORTED[kind] else KEEP
        vals["has_key"] = bool(str(own.get("api_key") or "").strip())
        cur = current[kind]
        vals["now"] = f"{cur['provider']}，{cur['source_label']}" if cur["ready"] else "没配置"
        out[kind] = vals
    return out


# ---------------------------------------------------------------------------------------------------- 网页

class ProviderPage:
    """一次性的本机网页。start() 以后 url 能用；wait() 等到保存或过期，返回 ("saved", 新的配置摘要) / ("expired", None)。"""

    def __init__(self, ttl_s: float = TTL_S, host: str = "127.0.0.1"):
        self.token = secrets.token_urlsafe(24)
        self.form_token = secrets.token_urlsafe(24)
        self.ttl_s = ttl_s
        self.expires_at = time.time() + ttl_s
        self.result: Optional[Dict[str, Any]] = None
        self._cancelled = False
        self._done = threading.Event()
        self._lock = threading.Lock()
        page = self

        class Handler(BaseHTTPRequestHandler):
            server_version = "mediar"
            sys_version = ""
            timeout = 15   # 一个连接 15 秒不说话就断（网页一次只服务一个请求，别让挂着的连接占住）

            def log_message(self, *_a: Any) -> None:   # 不往终端打访问记录（网址里有码）
                pass

            def _cors_origin(self) -> Optional[str]:
                origin = (self.headers.get("Origin") or "").strip()
                if origin and _LOCAL_APP_ORIGIN_RE.match(origin):
                    return origin
                return None

            def _send(self, code: int, body: str) -> None:
                data = body.encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                # same-origin，不用 no-referrer：no-referrer 时浏览器提交表单的 Origin 是 "null"，分不出是不是这一页自己提交的
                self.send_header("Referrer-Policy", "same-origin")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("X-Frame-Options", "DENY")
                self.send_header("Content-Security-Policy",
                                 "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'")
                self.end_headers()
                self.wfile.write(data)

            def _send_json(self, code: int, doc: Dict[str, Any]) -> None:
                data = json.dumps(doc, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                cors = self._cors_origin()
                if cors:
                    self.send_header("Access-Control-Allow-Origin", cors)
                    self.send_header("Vary", "Origin")
                self.end_headers()
                self.wfile.write(data)

            def _wants_json(self) -> bool:
                accept = (self.headers.get("Accept") or "").lower()
                ctype = (self.headers.get("Content-Type") or "").lower()
                qs = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                return "application/json" in accept or "application/json" in ctype or qs.get("format") == ["json"]

            def _check(self) -> bool:
                port = self.server.server_address[1]
                if self.headers.get("Host", "") not in (f"127.0.0.1:{port}", f"localhost:{port}"):
                    if self._wants_json():
                        self._send_json(400, {"ok": False, "error": "只能从这台电脑上访问。"})
                    else:
                        self._send(400, "<p>只能从这台电脑上打开。</p>")
                    return False
                path = urllib.parse.urlsplit(self.path).path
                if not hmac.compare_digest(path.encode(), f"/p/{page.token}".encode()):
                    if self._wants_json():
                        self._send_json(404, {"ok": False, "error": "本地保存通道已失效，请重新点击「修改」。"})
                    else:
                        self._send(404, "<p>网址不对，或者已经用过了。回 mediar 的设置里再点一次「修改」。</p>")
                    return False
                if page._done.is_set() or time.time() > page.expires_at:
                    if self._wants_json():
                        self._send_json(410, {"ok": False, "error": "本次配置已关闭，请重新点击「修改」。"})
                    else:
                        self._send(410, "<p>这一页已经关了（保存过了，或者过了 10 分钟）。回 mediar 的设置里再点一次「修改」。</p>")
                    return False
                return True

            def do_OPTIONS(self) -> None:  # noqa: N802
                if not self._check():
                    return
                cors = self._cors_origin()
                if not cors:
                    self._send_json(403, {"ok": False, "error": "拒绝非本机应用来源请求。"})
                    return
                self.send_response(204)
                self.send_header("Access-Control-Allow-Origin", cors)
                self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Content-Type, Accept")
                self.send_header("Access-Control-Max-Age", "600")
                self.send_header("Vary", "Origin")
                self.end_headers()

            def do_GET(self) -> None:  # noqa: N802
                if not self._check():
                    return
                if self._wants_json():
                    origin = (self.headers.get("Origin") or "").strip()
                    if origin and not self._cors_origin():
                        self._send_json(403, {"ok": False, "error": "拒绝非本机应用来源请求。"})
                        return
                    self._send_json(200, {
                        "ok": True,
                        "form_token": page.form_token,
                        "supported": {k: list(v) for k, v in SUPPORTED.items()},
                        "values": _own_values(),
                        "summary": summary(),
                    })
                    return
                self._send(200, _page(_own_values(), page.form_token))

            def do_POST(self) -> None:  # noqa: N802
                if not self._check():
                    return
                port = self.server.server_address[1]
                is_json = self._wants_json()
                origin = (self.headers.get("Origin") or "").strip()
                if is_json:
                    if origin and not self._cors_origin():
                        self._send_json(403, {"ok": False, "error": "只认本机 mediar 客户端发出的保存请求。"})
                        return
                elif origin and origin not in (f"http://127.0.0.1:{port}", f"http://localhost:{port}"):
                    self._send(403, "<p>只认这一页自己提交的表单。</p>")
                    return
                try:
                    n = int(self.headers.get("Content-Length") or 0)
                except ValueError:
                    n = -1
                if n < 0 or n > MAX_BODY:
                    if is_json:
                        self._send_json(413, {"ok": False, "error": "提交的内容太长了。"})
                    else:
                        self._send(413, "<p>提交的内容太长了。</p>")
                    return
                raw = self.rfile.read(n).decode("utf-8", "replace")
                if is_json:
                    try:
                        body = json.loads(raw)
                        if not isinstance(body, dict):
                            raise ValueError("invalid json")
                    except Exception:
                        self._send_json(400, {"ok": False, "error": "请求格式不正确。"})
                        return
                    if not hmac.compare_digest(str(body.get("form_token", "")).encode(), page.form_token.encode()):
                        self._send_json(403, {"ok": False, "error": "本次配置已过期，请关闭卡片后重新点「修改」。"})
                        return
                    if body.get("action") == "cancel":
                        with page._lock:
                            page._cancelled = True
                            page._done.set()
                        self._send_json(200, {"ok": True, "cancelled": True})
                        return
                    form: Dict[str, str] = {}
                    for kind in ("tts", "avatar"):
                        sec = body.get(kind)
                        if isinstance(sec, dict):
                            for k, v in sec.items():
                                if isinstance(v, bool):
                                    form[f"{kind}.{k}"] = "1" if v else ""
                                elif v is not None:
                                    form[f"{kind}.{k}"] = str(v)
                else:
                    form = {k: v[-1] for k, v in urllib.parse.parse_qs(raw, keep_blank_values=True).items()}
                    if not hmac.compare_digest(str(form.get("form_token", "")).encode(), page.form_token.encode()):
                        self._send(403, "<p>表单过期了，刷新这一页再填。</p>")
                        return
                with page._lock:
                    if page._done.is_set():
                        if is_json:
                            self._send_json(410, {"ok": False, "error": "已经保存过了。"})
                        else:
                            self._send(410, "<p>已经保存过了。</p>")
                        return
                    try:
                        sections = {kind: parse_form(kind, {k.split(".", 1)[1]: v for k, v in form.items() if k.startswith(kind + ".")},
                                                     _own_section(kind)) for kind in ("tts", "avatar")}
                        if sections["tts"] is None and sections["avatar"] is None:
                            raise PageError("请至少为「配音」或「数字人」选择一项服务（或选择清空已有配置）")
                        P.save_user_provider_config(tts=sections["tts"], avatar=sections["avatar"])
                    except (PageError, ValueError, OSError) as e:
                        if is_json:
                            self._send_json(400, {"ok": False, "error": str(e)})
                        else:
                            self._send(400, _page(_own_values(), page.form_token, error=str(e)))
                        return
                    page.result = summary()
                    page._done.set()
                if is_json:
                    self._send_json(200, {"ok": True, "providers": page.result, "say": "配音和数字人配置已仅保存在您的本地电脑"})
                else:
                    self._send(200, _page({}, "", done="保存好了。"))

        self._server = HTTPServer((host, 0), Handler)
        self._server.timeout = 0.5
        self.port = self._server.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}/p/{self.token}"
        self._thread: Optional[threading.Thread] = None

    def start(self) -> "ProviderPage":
        self._thread = threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True)
        self._thread.start()
        return self

    def wait(self) -> Tuple[str, Optional[Dict[str, Any]]]:
        try:
            saved = self._done.wait(max(0.0, self.expires_at - time.time()))
            with self._lock:   # 正在保存的那一次做完再关
                self._done.set()
            return ("saved", self.result) if saved and self.result is not None else ("cancelled" if self._cancelled else "expired", None)
        finally:
            self.close()

    def close(self) -> None:
        self._done.set()
        if self._thread is not None:   # 没 start 过的不能 shutdown（会一直等）
            self._server.shutdown()
            self._thread.join(5)
            self._thread = None
        self._server.server_close()


def run(update: Callable[..., Any], open_browser: Optional[Callable[[str], Any]] = None, ttl_s: Optional[float] = None) -> Dict[str, Any]:
    """`mediar setup providers` 做的事：开网页，把网址写进进度（update 是 setup.Job.update），等保存或过期。"""
    page = ProviderPage(ttl_s=TTL_S if ttl_s is None else ttl_s).start()
    update(state="pending", url=page.url, expires_at=int(page.expires_at))
    if open_browser:
        try:
            open_browser(page.url)
        except Exception:   # noqa: BLE001  打不开浏览器：设置页上有「在浏览器里打开」
            pass
    state, current = page.wait()
    if state == "saved":
        return update(state="done", url=None, providers=current, say="配音和数字人配置已仅保存在您的本地电脑")
    if state == "cancelled":
        return update(state="done", url=None, cancelled=True, providers=summary(), say="已取消修改")
    raise PageError("10 分钟内没有保存，本地配置窗口已关闭。要改的话再点一次「修改」")
