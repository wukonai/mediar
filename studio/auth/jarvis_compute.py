"""Mediar ↔ 贾维斯官方算力网关协议连接器（`studio/auth/jarvis_compute.py`）。

商业与隐私分工：
- Mediar 仅独立销售软件/插件功能订阅，Token 算力统一由贾维斯官方网关（国内版封印 `https://wukonai.cn`）控制，
  创作者也可完全自带模型 API Key 零门槛使用；
- 允许创作者显式登录任意手机号的贾维斯算力账号，加载其订阅模型目录并消费余额；未显式登录前绝不消费其额度；
- 本机凭据以私密文件权限（POSIX `0600` / Windows ACL）保存于 `MEDIAR_HOME/auth/urjarvis_account.json`，
  绝不保存密码，且绝不把 `session_token` 写入 `account.json` 或日志。
"""
from __future__ import annotations

from datetime import datetime, timezone
import hmac
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple
import urllib.error
import urllib.parse
import urllib.request

from studio import _build
from studio.auth import private_file
from studio.edition import CN_EDITION, active_edition
from studio.runtime import get_mediar_home

DEFAULT_GATEWAY_ORIGIN = CN_EDITION.compute_gateway_origin
PROVIDER_ID = "urjarvis-bridge"
BRAND_NAME = "贾维斯算力"
TTL_S = 600
MAX_BODY = 16 * 1024

_PHONE_RE = re.compile(r"^1\d{10}$")
_LOCAL_APP_ORIGIN_RE = re.compile(
    r"^(?:dsh-app://app|http://(?:127\.0\.0\.1|localhost)(?::\d+)?)$",
    re.IGNORECASE,
)
_LOCK = threading.Lock()


def resolve_origin(origin: Optional[str] = None) -> str:
    if getattr(_build, "RELEASE", False) and origin is None:
        return active_edition().compute_gateway_origin
    raw = (origin if origin is not None else os.environ.get("URJARVIS_GATEWAY_ORIGIN", "")).strip()
    if not raw:
        return active_edition().compute_gateway_origin
    parsed = urllib.parse.urlparse(raw)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"无效的网关地址：{raw}")
    return f"{parsed.scheme}://{parsed.netloc}".rstrip("/")


def state_path(mediar_home: Optional[Path] = None) -> Path:
    home = Path(mediar_home) if mediar_home is not None else get_mediar_home()
    return home / "auth" / "urjarvis_account.json"


def valid_phone(phone: str) -> bool:
    return bool(_PHONE_RE.match(str(phone or "").strip()))


def valid_password(password: str) -> bool:
    n = len(str(password or ""))
    return 8 <= n <= 32


def mask_phone(phone: str) -> str:
    s = str(phone or "").strip()
    if len(s) == 11 and s.isdigit():
        return f"{s[:3]}****{s[-4:]}"
    if len(s) > 4:
        return f"{s[:2]}***{s[-2:]}"
    return s


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _load_raw(mediar_home: Optional[Path] = None) -> Dict[str, Any]:
    path = state_path(mediar_home)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_raw(doc: Dict[str, Any], mediar_home: Optional[Path] = None) -> None:
    path = state_path(mediar_home)
    private_file.write_private(path, json.dumps(doc, ensure_ascii=False, indent=2) + "\n")


def _clear_session_keep_phone(mediar_home: Optional[Path] = None) -> None:
    path = state_path(mediar_home)
    cur = _load_raw(mediar_home)
    if not cur:
        return
    cur.pop("session_token", None)
    cur.pop("session_expires_at", None)
    cur["signed_in"] = False
    cur["updated_at"] = _utc_now_iso()
    private_file.write_private(path, json.dumps(cur, ensure_ascii=False, indent=2) + "\n")


def _http_json(
    method: str,
    url: str,
    *,
    body: Optional[Dict[str, Any]] = None,
    token: str = "",
    timeout: float = 15.0,
) -> Tuple[int, Dict[str, Any]]:
    headers = {"Accept": "application/json", "User-Agent": "mediar-jarvis-compute/1.0"}
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
            try:
                parsed = json.loads(raw) if raw.strip() else {}
            except ValueError:
                parsed = {}
            return resp.status, parsed if isinstance(parsed, dict) else {}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        try:
            parsed = json.loads(raw) if raw.strip() else {}
        except ValueError:
            parsed = {}
        return exc.code, parsed if isinstance(parsed, dict) else {}
    except urllib.error.URLError as exc:
        raise RuntimeError(f"连接算力网关失败：{exc.reason}") from exc


def _extract_error(status_code: int, payload: Dict[str, Any], default: str) -> str:
    err = payload.get("error")
    if isinstance(err, dict) and err.get("message"):
        return str(err["message"])
    if isinstance(err, str) and err:
        return err
    if payload.get("message"):
        return str(payload["message"])
    return f"{default}（HTTP {status_code}）"


def _normalize_models(raw_catalog: Dict[str, Any]) -> Tuple[str, List[Dict[str, Any]]]:
    data = raw_catalog.get("data") if isinstance(raw_catalog.get("data"), dict) else raw_catalog
    default_id = str(data.get("default_model_id") or data.get("defaultModelId") or "").strip()
    items = data.get("models") if isinstance(data.get("models"), list) else []
    models: List[Dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        mid = str(item.get("id") or "").strip()
        if not mid or item.get("enabled") is False:
            continue
        models.append(
            {
                "id": mid,
                "label": str(item.get("label") or item.get("name") or mid),
                "name": str(item.get("name") or item.get("label") or mid),
                "description": str(item.get("description") or ""),
                "price_label": str(item.get("price_label") or item.get("priceLabel") or ""),
                "capabilities": item.get("capabilities") if isinstance(item.get("capabilities"), list) else [],
                "context_window": item.get("context_window") or item.get("contextWindow"),
                "max_output_tokens": item.get("max_output_tokens") or item.get("maxOutputTokens"),
                "sort_order": int(item.get("sort_order") or item.get("sortOrder") or 0),
            }
        )
    models.sort(key=lambda m: m.get("sort_order", 0))
    if not default_id and models:
        default_id = models[0]["id"]
    return default_id, models


def _fetch_catalog_best_effort(origin: str, token: str, timeout: float = 10.0) -> Optional[Tuple[str, List[Dict[str, Any]]]]:
    if not token:
        return None
    try:
        code, payload = _http_json("GET", f"{origin}/api/urjarvis/model-catalog", token=token, timeout=timeout)
    except RuntimeError:
        return None
    if code != 200:
        return None
    return _normalize_models(payload)


def _session_doc(
    data: Dict[str, Any],
    origin: str,
    *,
    prior: Optional[Dict[str, Any]] = None,
    catalog: Optional[Tuple[str, List[Dict[str, Any]]]] = None,
) -> Dict[str, Any]:
    prior = prior or {}
    phone = str(data.get("phone") or prior.get("phone") or "").strip()
    default_id, models = catalog if catalog is not None else (
        str(prior.get("default_model_id") or ""),
        prior.get("models") if isinstance(prior.get("models"), list) else [],
    )
    return {
        "schema_version": 1,
        "provider": PROVIDER_ID,
        "origin": origin,
        "signed_in": True,
        "user_id": str(data.get("user_id") or prior.get("user_id") or ""),
        "phone": phone,
        "phone_masked": mask_phone(phone) or str(prior.get("phone_masked") or ""),
        "session_token": str(data.get("session_token") or ""),
        "session_expires_at": str(data.get("session_expires_at") or ""),
        "effective_at": str(data.get("effective_at") or _utc_now_iso()),
        "plan": str(data.get("plan") or ""),
        "quota_remaining": data.get("quota_remaining"),
        "account_kind": str(data.get("account_kind") or "personal"),
        "enterprise_context": data.get("enterprise_context"),
        "default_model_id": default_id,
        "models": models,
        "updated_at": _utc_now_iso(),
    }


def login(
    phone: str,
    password: str,
    *,
    origin: Optional[str] = None,
    timeout: float = 15.0,
    mediar_home: Optional[Path] = None,
) -> Dict[str, Any]:
    """显式登录贾维斯算力账号（支持与 Mediar 相同或不同手机号），写入 0600 私密会话（不存密码）。"""
    phone_s = str(phone or "").strip()
    pwd_s = str(password or "")
    if not valid_phone(phone_s):
        raise ValueError("请输入 11 位中国大陆手机号（1 开头）")
    if not valid_password(pwd_s):
        raise ValueError("密码长度需为 8 至 32 位")
    gw = resolve_origin(origin)
    with _LOCK:
        code, payload = _http_json(
            "POST",
            f"{gw}/api/urjarvis/login",
            body={"phone": phone_s, "password": pwd_s},
            timeout=timeout,
        )
        if code != 200 or payload.get("success") is False:
            raise RuntimeError(_extract_error(code, payload, "账号或密码错误，登录失败"))
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        token = str(data.get("session_token") or "").strip()
        if not token:
            raise RuntimeError("网关未返回有效会话令牌")
        if not data.get("phone"):
            data["phone"] = phone_s
        catalog = _fetch_catalog_best_effort(gw, token, timeout=timeout)
        doc = _session_doc(data, gw, catalog=catalog)
        _save_raw(doc, mediar_home)
    return status(mediar_home)


def refresh(
    *,
    origin: Optional[str] = None,
    timeout: float = 15.0,
    mediar_home: Optional[Path] = None,
) -> Dict[str, Any]:
    """续期贾维斯算力会话并拉取最新额度与订阅模型目录。"""
    with _LOCK:
        cur = _load_raw(mediar_home)
        token = str(cur.get("session_token") or "").strip()
        if not token:
            st = status(mediar_home)
            st["error"] = "尚未登录，请先输入手机号与密码登录"
            return st
        gw = resolve_origin(origin or cur.get("origin"))
        code, payload = _http_json("POST", f"{gw}/api/urjarvis/status", body={}, token=token, timeout=timeout)
        if code == 401:
            _clear_session_keep_phone(mediar_home)
            st = status(mediar_home)
            st["error"] = "登录会话已失效，请重新输入手机号与密码登录"
            return st
        if code != 200 or payload.get("success") is False:
            raise RuntimeError(_extract_error(code, payload, "刷新额度和会话失败"))
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        fresh_token = str(data.get("session_token") or token).strip()
        catalog = _fetch_catalog_best_effort(gw, fresh_token, timeout=timeout)
        doc = _session_doc({**data, "session_token": fresh_token}, gw, prior=cur, catalog=catalog)
        _save_raw(doc, mediar_home)
    return status(mediar_home)


def logout(mediar_home: Optional[Path] = None) -> Dict[str, Any]:
    """退出当前贾维斯算力账号并清除本地会话令牌。"""
    with _LOCK:
        path = state_path(mediar_home)
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
    return status(mediar_home)


def status(mediar_home: Optional[Path] = None) -> Dict[str, Any]:
    """返回脱敏后的 `partner_llm` 状态字典（绝不含密码或 session_token）。"""
    cur = _load_raw(mediar_home)
    token = str(cur.get("session_token") or "").strip()
    signed_in = bool(cur.get("signed_in") and token)
    models = cur.get("models") if (signed_in and isinstance(cur.get("models"), list)) else []
    safe_models = [
        {
            "id": str(m.get("id") or ""),
            "label": str(m.get("label") or m.get("name") or m.get("id") or ""),
            "name": str(m.get("name") or m.get("label") or m.get("id") or ""),
            "price_label": str(m.get("price_label") or ""),
            "description": str(m.get("description") or ""),
        }
        for m in models
        if isinstance(m, dict) and m.get("id")
    ]
    raw_quota = cur.get("quota_remaining") if signed_in else None
    approx_videos_left: Optional[int] = None
    low_balance = False
    if signed_in and raw_quota is not None:
        try:
            quota_num = int(float(raw_quota))
            approx_videos_left = max(0, quota_num // 150000)
            low_balance = quota_num < 150000
        except (TypeError, ValueError):
            approx_videos_left = None
            low_balance = False
    gw_origin = resolve_origin(str(cur.get("origin") or "") or None).rstrip("/")
    return {
        "provider": PROVIDER_ID,
        "brand_name": BRAND_NAME,
        "signed_in": signed_in,
        "phone_masked": str(cur.get("phone_masked") or ""),
        "plan": str(cur.get("plan") or "") if signed_in else "",
        "quota_remaining": raw_quota,
        "approx_videos_left": approx_videos_left,
        "low_balance": low_balance,
        "topup_url": f"{gw_origin}/" if gw_origin else "",
        "account_kind": str(cur.get("account_kind") or "personal") if signed_in else "",
        "default_model_id": str(cur.get("default_model_id") or "") if signed_in else "",
        "models": safe_models,
        "model_ids": [m["id"] for m in safe_models],
        "session_expires_at": str(cur.get("session_expires_at") or "") if signed_in else "",
        "updated_at": str(cur.get("updated_at") or ""),
        "different_phone_supported": True,
        "login_required_note": "Token 算力统一由贾维斯官方网关管理，显式登录账号后即可消费其余额与订阅模型。",
    }


def is_local_app_origin(origin: str) -> bool:
    return bool(origin and _LOCAL_APP_ORIGIN_RE.match(origin.strip()))


def _is_loopback_host(host: str, port: int) -> bool:
    return host.lower() in (f"127.0.0.1:{port}", f"localhost:{port}", "127.0.0.1", "localhost")


class UrjarvisAuthChannel:
    """只监听 127.0.0.1 的桌面端内鉴权通道（零外部浏览器跳转）。"""

    def __init__(
        self,
        *,
        on_change: Optional[Callable[[], None]] = None,
        ttl: int = TTL_S,
        mediar_home: Optional[Path] = None,
    ):
        self.path_token = secrets.token_urlsafe(24)
        self.form_token = secrets.token_urlsafe(24)
        self.on_change = on_change
        self.ttl = ttl
        self.mediar_home = mediar_home
        self.done = threading.Event()
        self.outcome = "closed"
        self._lock = threading.Lock()
        self.srv: Optional[HTTPServer] = None
        self.port = 0
        self.url = ""

    def _cors_headers(self, origin: str) -> Dict[str, str]:
        if is_local_app_origin(origin):
            return {
                "Access-Control-Allow-Origin": origin.strip(),
                "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
                "Access-Control-Allow-Headers": "Content-Type",
                "Vary": "Origin",
            }
        return {}

    def _notify(self) -> None:
        if self.on_change:
            try:
                self.on_change()
            except Exception:
                pass

    def start(self) -> Tuple[str, int]:
        ch = self
        path_prefix = f"/uj/{self.path_token}"

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def _guard_host_origin(self) -> Optional[str]:
                host = str(self.headers.get("Host") or "").strip()
                if not _is_loopback_host(host, ch.port):
                    self.send_error(403, "Forbidden Host")
                    return None
                origin = str(self.headers.get("Origin") or "").strip()
                if origin and not is_local_app_origin(origin):
                    self.send_error(403, "Forbidden Origin")
                    return None
                return origin

            def _send_json(self, code: int, doc: Dict[str, Any], origin: str) -> None:
                body = json.dumps(doc, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Frame-Options", "DENY")
                for k, v in ch._cors_headers(origin).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(body)

            def do_OPTIONS(self):
                if self.path != path_prefix:
                    return self.send_error(404)
                origin = self._guard_host_origin()
                if origin is None:
                    return
                self.send_response(204)
                for k, v in ch._cors_headers(origin).items():
                    self.send_header(k, v)
                self.end_headers()

            def do_GET(self):
                if self.path != path_prefix:
                    return self.send_error(404)
                origin = self._guard_host_origin()
                if origin is None:
                    return
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "form_token": ch.form_token,
                        "status": status(ch.mediar_home),
                    },
                    origin,
                )

            def do_POST(self):
                if self.path != path_prefix:
                    return self.send_error(404)
                origin = self._guard_host_origin()
                if origin is None:
                    return
                try:
                    n = int(self.headers.get("Content-Length") or "0")
                except ValueError:
                    return self._send_json(400, {"ok": False, "error": "请求长度无效"}, origin)
                if n <= 0 or n > MAX_BODY:
                    return self._send_json(400, {"ok": False, "error": "请求体大小超出限制"}, origin)
                raw = self.rfile.read(n).decode("utf-8", "replace")
                try:
                    payload = json.loads(raw)
                    if not isinstance(payload, dict):
                        payload = {}
                except ValueError:
                    return self._send_json(400, {"ok": False, "error": "JSON 格式错误"}, origin)

                ft = str(payload.get("form_token") or "")
                if not hmac.compare_digest(ft, ch.form_token):
                    return self._send_json(403, {"ok": False, "error": "CSRF 令牌无效"}, origin)

                op = str(payload.get("op") or "").strip().lower()
                with ch._lock:
                    if op in ("close", "cancel"):
                        ch.outcome = op
                        self._send_json(200, {"ok": True, "done": True, "status": status(ch.mediar_home)}, origin)
                        ch.done.set()
                        return
                    if op == "login":
                        try:
                            st = login(
                                str(payload.get("phone") or ""),
                                str(payload.get("password") or ""),
                                mediar_home=ch.mediar_home,
                            )
                            ch._notify()
                            return self._send_json(200, {"ok": True, "status": st}, origin)
                        except (ValueError, RuntimeError) as exc:
                            return self._send_json(400, {"ok": False, "error": str(exc), "status": status(ch.mediar_home)}, origin)
                    if op == "refresh":
                        try:
                            st = refresh(mediar_home=ch.mediar_home)
                            ch._notify()
                            ok = bool(st.get("signed_in")) and not st.get("error")
                            return self._send_json(200 if ok else 401, {"ok": ok, "error": st.get("error", ""), "status": st}, origin)
                        except RuntimeError as exc:
                            return self._send_json(502, {"ok": False, "error": str(exc), "status": status(ch.mediar_home)}, origin)
                    if op == "logout":
                        st = logout(ch.mediar_home)
                        ch._notify()
                        return self._send_json(200, {"ok": True, "status": st}, origin)
                    return self._send_json(400, {"ok": False, "error": f"不支持的操作：{op}"}, origin)

        class _Server(HTTPServer):
            allow_reuse_address = False

        self.srv = _Server(("127.0.0.1", 0), Handler)
        self.srv.timeout = 0.5
        self.port = int(self.srv.server_address[1])
        self.url = f"http://127.0.0.1:{self.port}{path_prefix}"
        return self.url, self.port

    def serve(self) -> str:
        assert self.srv is not None
        deadline = time.monotonic() + self.ttl
        try:
            while not self.done.is_set() and time.monotonic() < deadline:
                self.srv.handle_request()
        finally:
            try:
                self.srv.server_close()
            except OSError:
                pass
        return self.outcome


def run_setup_channel(
    job,
    *,
    on_change: Optional[Callable[[], None]] = None,
    ttl: int = TTL_S,
) -> Dict[str, Any]:
    """运行桌面 setup 任务通道，绝不打开外部浏览器。"""
    ch = UrjarvisAuthChannel(on_change=on_change, ttl=ttl)
    url, port = ch.start()
    emit = job.update if hasattr(job, "update") else job
    emit(
        state="waiting",
        url=url,
        port=port,
        inline_only=True,
        form_token=ch.form_token,
        message="请在「设置 → 模型 → 贾维斯算力」卡片内输入手机号和密码登录账号",
    )
    ch.serve()
    if on_change:
        on_change()
    st = status()
    return emit(
        state="done",
        detail=st,
        say="已更新算力账号状态" if st.get("signed_in") else "已退出或关闭账号配置",
    )
