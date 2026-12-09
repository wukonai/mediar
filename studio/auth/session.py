"""mediar 账号在这台机器上的会话：登录、验签公钥、租约、续租、退出（开发文档 A-8、B-4、J-1）。

命令行（scripts/mediar.py）、MCP 服务（scripts/mediar_mcp.py 的 mediar_account 工具）都经这里，
所以一台机器登录一次，三种形态（独立版 / MCP / 贾维斯里）用的是同一份会话、同一张租约。

文件都在 MEDIAR_HOME/auth/：
- session.json：Hub 地址、会话令牌、账号名（不存密码）；
- lease.json：Hub 签的租约；
- lease_keys.json：认哪些验签公钥（按 kid，开发文档 B-5）。第一次登录时从 Hub 取；Hub 换钥时旧钥给新钥背书，自己跟上；
  对不上就拒绝，除非明确接受新的。发行版只认被包里的根钥或租约公钥签过的（规则在 studio/auth/keys.py）。
这几个文件只有本人能读写（POSIX 0600，Windows 上 icacls 只给当前用户；studio/auth/private_file.py）。
"""
from __future__ import annotations

import json
import os
import socket
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from studio import _build
from studio.auth.entitlement import (
    VALID_MODES,
    auth_dir,
    default_lease_path,
    refresh_lease_from_gateway,
    resolve_entitlement,
)
from studio.auth import keys as K
from studio.auth.private_file import check_private, write_private

REFRESH_BEFORE_S = 24 * 3600   # 租约 24 小时内到期就续
CLIENT_NAMES = {"jarvis": "贾维斯里的 mediar", "standalone": "Mediar App", "mcp": "mediar 命令行 / MCP"}


class AuthError(Exception):
    """code：network 连不上 Hub；login_required 没登录或登录失效；no_active_entitlement 没订阅；
    key_mismatch 公钥对不上；login_failed 账号密码不对；hub_missing 不知道 Hub 地址；
    expired / denied 浏览器确认过期、被拒绝；error 其他。"""

    def __init__(self, message: str, code: str = "error"):
        super().__init__(message)
        self.code = code


def session_path() -> Path:
    return auth_dir() / "session.json"


def pending_path() -> Path:
    """正在等浏览器确认的登录（网址、验证码、几时过期，不含设备码）。谁起的登录谁写、谁结束谁删；
    设置页「mediar 账号」由 mediar-mcp 读它显示（形态 1 的壳在对话前起登录，不经 mediar-mcp）。"""
    return auth_dir() / "pending.json"


def load_pending() -> Optional[Dict[str, Any]]:
    p = pending_path()
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(doc, dict) or not doc.get("user_code") or float(doc.get("expires_at") or 0) <= time.time():
        return None
    return doc


def load_session() -> Optional[Dict[str, Any]]:
    p = session_path()
    if not p.is_file():
        return None
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) and doc.get("hub") and doc.get("token") else None


def http(method: str, url: str, body: Any = None, token: Optional[str] = None, timeout: float = 15.0) -> Tuple[int, Dict[str, Any]]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json", "User-Agent": "mediar/1.0"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as e:
        try:
            doc = json.loads(e.read().decode("utf-8") or "{}")
        except ValueError:
            doc = {}
        return e.code, doc if isinstance(doc, dict) else {}
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise AuthError(f"连不上 Hub {url}：{e}", "network") from e


def default_hub() -> str:
    """Hub 地址：已登录的那个 → 环境变量 MEDIAR_HUB → 发行版内置的。"""
    return str((load_session() or {}).get("hub") or os.environ.get("MEDIAR_HUB") or _build.DEFAULT_HUB or "").rstrip("/")


def fetch_and_check_key(hub: str, trust_new: bool = False) -> List[str]:
    """登录前先核对 Hub 的验签公钥列表：防连到一个假 Hub 上（它签的租约、它要的密码都不能信）。规则见 studio/auth/keys.py。"""
    try:
        return K.refresh_from_hub(hub, trust_new=trust_new)
    except K.KeyTrustError as e:
        raise AuthError(str(e), "network" if e.code == "network" else "key_mismatch") from e


DEVICE_CODES = {
    "device_limit": "这台设备在 mediar 账号里被下线了（同一账号同时能用的设备有上限，或者在账号中心移除了它），要重新连接。",
    "device_mismatch": "本机的登录是在另一台电脑上建的，要在这台电脑上重新连接 mediar 账号。",
}


def refresh_lease(sess: Optional[Dict[str, Any]] = None, mode: str = "mcp") -> Dict[str, Any]:
    """用会话去 Hub 换一张新租约，写到本机。"""
    sess = sess or load_session()
    if not sess:
        raise AuthError("还没连接 mediar 账号。", "login_required")
    try:
        return refresh_lease_from_gateway(api_base=sess["hub"], access_token=sess["token"],
                                          mode=mode if mode in VALID_MODES else "mcp", lease_path=default_lease_path())
    except RuntimeError as e:
        msg = str(e)
        if "no_active_entitlement" in msg:
            raise AuthError("这个账号没有 mediar 的有效订阅。", "no_active_entitlement") from e
        if "HTTP 401" in msg:
            session_rejected()
            raise AuthError("登录已失效，要重新连接 mediar 账号。", "login_required") from e
        for code in DEVICE_CODES:   # 开发文档 B-6：这台被挤下线 / 在账号中心被移除，或者会话令牌被拷到了别的电脑
            if "HTTP 403" in msg and f'"{code}"' in msg:
                session_rejected()
                raise AuthError(DEVICE_CODES[code], code) from e
        raise AuthError(msg, "error") from e
    except (urllib.error.URLError, OSError) as e:
        raise AuthError(f"连不上 Hub {sess['hub']}：{e}", "network") from e


RENEW_HINT_DAYS = 3   # 和 Hub 的 HubService.RENEW_HINT_DAYS 一样（开发文档 B-8）


def renew_days(subscription_expires_at: Any, now: Optional[float] = None) -> Optional[int]:
    """订阅还剩几天（向上取整）；不在 RENEW_HINT_DAYS 天以内、已经过了、租约里没写，都是 None。"""
    try:
        left = int(subscription_expires_at) - int(now if now is not None else time.time())
    except (TypeError, ValueError):
        return None
    return -(-left // 86400) if 0 < left <= RENEW_HINT_DAYS * 86400 else None


def status(mode: str = "mcp") -> Dict[str, Any]:
    """本机的登录和租约状态，不联网。"""
    sess = load_session()
    ent = resolve_entitlement(mode=mode, enforce=True)
    lease = ent if ent.get("ok") else ent.get("lease_status") or {"reason": ent.get("reason")}
    return {
        "logged_in": bool(sess),
        "hub": (sess or {}).get("hub"),
        "user": (sess or {}).get("user"),
        "entitled": bool(ent.get("ok")),
        "plan": ent.get("plan"),
        "lease_exp": ent.get("exp"),
        "offline_grace_until": ent.get("offline_grace_until"),
        "in_offline_grace": ent.get("in_offline_grace"),
        "subscription_expires_at": ent.get("subscription_expires_at") if ent.get("ok") else None,
        "renew_days": renew_days(ent.get("subscription_expires_at")) if ent.get("ok") else None,
        "reason": None if ent.get("ok") else ent.get("reason") or lease.get("reason"),
        "lease_path": str(default_lease_path()),
    }


def credential_files() -> List[Path]:
    """带凭据的文件（在不在都列）：会话、登录中的验证码、租约、验签公钥记录、模型的 key。"""
    from studio.providers.config import user_config_path
    return [session_path(), pending_path(), default_lease_path(), K.keyring_path(), user_config_path()]


def credential_permissions() -> Dict[str, Any]:
    """这些文件谁能读（开发文档 A-8；不联网）。loose：别人也能读的；unknown：查不了的（原因在 files 里每个的 why）。"""
    files = check_private(credential_files())
    return {"files": files,
            "loose": [f for f, r in files.items() if r["private"] is False],
            "unknown": [f for f, r in files.items() if r["private"] is None]}


def secure_credential_files() -> Dict[str, bool]:
    """把已有的凭据文件收紧成只有本人能读写（mediar auth secure）。新写的本来就是这样，这个管旧的、被人改过权限的。
    原样重写一遍，不在原文件上改权限：Windows 上别人显式拿到的权限 icacls /grant:r 去不掉，新建的文件没有这种权限。"""
    done = {}
    for p in credential_files():
        if p.is_file():
            try:
                done[str(p)] = write_private(p, p.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError):
                done[str(p)] = False
    return done


def save_login(hub: str, token: str, user: str, mode: str = "mcp") -> Dict[str, Any]:
    sess = {"hub": hub.rstrip("/"), "token": token, "user": user, "mode": mode, "logged_in_at": int(time.time())}
    write_private(session_path(), json.dumps(sess, ensure_ascii=False, indent=2))
    global _last_refresh_try, _last_refresh_error
    _last_refresh_try, _last_refresh_error = 0.0, None   # 换了会话：上一个会话的续租结果不算数
    return sess


def login_password(hub: str, user: str, password: str, mode: str = "mcp", trust_new_key: bool = False) -> Dict[str, Any]:
    """账号密码登录，存会话；不换租约（调用方接着调 refresh_lease，没订阅也算登录成功）。"""
    hub = hub.rstrip("/")
    fetch_and_check_key(hub, trust_new_key)
    st, doc = http("POST", f"{hub}/v1/auth/login", {"identifier": user, "password": password, "client_product": "mediar"})
    if st == 429:
        raise AuthError(str(doc.get("error") or "登录失败次数太多，稍后再试"), "login_failed")
    if st != 200 or not doc.get("token"):
        raise AuthError(f"登录失败：{doc.get('error') or f'HTTP {st}'}", "login_failed" if st in (400, 401, 403) else "error")
    return save_login(hub, doc["token"], user, mode)


def logout() -> bool:
    """退出：Hub 上的会话作废（连不上就算了），删本机会话和租约。返回 Hub 有没有连上。"""
    sess = load_session()
    reached = True
    if sess:
        try:
            http("POST", f"{sess['hub']}/v1/auth/logout", {}, token=sess["token"], timeout=5)
        except AuthError:
            reached = False
    for p in (session_path(), default_lease_path()):
        if p.is_file():
            p.unlink()
    return reached


def account_center_link() -> Dict[str, Any]:
    """用本机的会话向 Hub 换一个一次性的账号中心链接（2 分钟、用一次），浏览器打开时已经登录（开发文档 S-4）。"""
    sess = load_session()
    if not sess:
        raise AuthError("还没连接 mediar 账号", "login_required")
    st, doc = http("POST", f"{sess['hub']}/v1/auth/web-link", {}, token=sess["token"], timeout=10)
    if st == 401:
        session_rejected()
        raise AuthError("登录已失效，要重新连接", "login_required")
    if st == 403 and doc.get("code") in DEVICE_CODES:
        session_rejected()
        raise AuthError(DEVICE_CODES[doc["code"]], doc["code"])
    url = str(doc.get("url") or "")
    if st != 200 or not url.startswith(("http://", "https://")):
        raise AuthError(str(doc.get("error") or f"Hub 返回 HTTP {st}"), "error")
    allow_refresh_now()   # 用户多半马上去付钱：付完回来的第一次调用就去续，不等最小间隔
    return {"url": url, "expires_in": int(doc.get("expires_in") or 0)}


def wallet_balance(timeout: float = 5.0) -> Optional[Dict[str, Any]]:
    """用本机的会话查 Hub 钱包的余额（开发文档 S-8）：{hub, user, total_cny, available_cny, held_cny}。
    没登录、连不上或 Hub 报错返回 None；会话失效（401）同 session_rejected。只读，不改任何东西。"""
    sess = load_session()
    if not sess:
        return None
    try:
        st, doc = http("GET", f"{sess['hub']}/v1/wallet/balance", token=sess["token"], timeout=timeout)
    except AuthError:
        return None
    if st == 401:
        session_rejected()
        return None
    w = doc.get("wallet") if st == 200 else None
    if not isinstance(w, dict):
        return None
    out = {"hub": sess["hub"], "user": sess.get("user")}
    for k in ("total_cny", "available_cny", "held_cny"):
        try:
            out[k] = round(float(w.get(k) if w.get(k) is not None else (w.get("total_cny") if k == "available_cny" else 0.0)), 4)
        except (TypeError, ValueError):
            out[k] = 0.0
    return out


def session_rejected() -> None:
    """Hub 明确说本机的会话失效了（HTTP 401：在账号中心退出了这一处、过期或被管理员作废）：
    本机租约跟着作废，下一次收费调用就被拒，不等租约自然到期。会话文件留着，报错里还能说是哪个账号。"""
    lp = default_lease_path()
    if lp.is_file():
        lp.unlink()
    allow_refresh_now()


def allow_refresh_now() -> None:
    """下一次 ensure_fresh 不受最小间隔限制。"""
    global _last_refresh_try
    _last_refresh_try = 0.0


_refresh_lock = threading.Lock()
_last_refresh_try = 0.0
_last_refresh_error: Optional[AuthError] = None   # 最近一次续租的结果（ensure_fresh 在间隔内不再去 Hub 时用它）


def ensure_fresh(mode: str = "mcp", *, wait: bool = False, min_interval_s: float = 10.0, background: bool = False) -> Optional[AuthError]:
    """登录着、而租约没有 / 无效 / 24 小时内到期时，去 Hub 续一张。

    wait=False（默认）：租约还能用就放后台线程续，不让调用方等网络；租约已经不能用才当场续。
    返回续租失败的 AuthError（str() 是给人看的话，.code 是原因），成功或不用续返回 None。
    wait=True 而离上次续租不到 min_interval_s 时不再去 Hub，返回上次续租的结果。失败不抛异常：本机现有的租约照用。
    background=True：后台定时查（mediar-mcp 的账号监视线程，自己控制频率）用，不看也不占上面的最小间隔，
    免得它在用户付款前续了一次没续上，付完回来的那次收费调用反倒被间隔挡住、不去 Hub。
    """
    global _last_refresh_try, _last_refresh_error
    sess = load_session()
    if not sess:
        return None
    ent = resolve_entitlement(mode=mode, enforce=True)
    usable = bool(ent.get("ok"))
    if usable and not ent.get("needs_refresh") and float(ent.get("exp") or 0) - time.time() >= REFRESH_BEFORE_S:
        return None
    if not background:
        if time.time() - _last_refresh_try < min_interval_s:
            return _last_refresh_error if wait and not usable else None
        _last_refresh_try = time.time()

    def run() -> Optional[AuthError]:
        global _last_refresh_error
        with _refresh_lock:
            try:
                refresh_lease(sess, mode)
                _last_refresh_error = None
            except AuthError as e:
                _last_refresh_error = e
            return _last_refresh_error

    if usable and not wait:
        threading.Thread(target=run, daemon=True, name="mediar-lease-refresh").start()
        return None
    return run()


class DeviceLogin:
    """浏览器确认登录（B-4）：start() 拿到网址和验证码，后台线程轮询到用户确认，存会话、换租约。

    state：pending 等用户确认；connected 连上了；expired 超时没确认；denied 用户点了拒绝；error 出错（看 error）。
    """

    def __init__(self, hub: str, mode: str = "mcp", client_name: Optional[str] = None):
        self.hub = hub.rstrip("/")
        self.mode = mode if mode in VALID_MODES else "mcp"
        self.client_name = client_name or CLIENT_NAMES[self.mode]
        self.state = "pending"
        self.error = ""
        self.lease_error = ""          # 连上了但没换到租约的原因（比如没订阅）
        self.user = ""
        self.user_code = ""
        self.verification_url = ""
        self.expires_at = 0.0
        self._device_code = ""
        self._interval = 2.0
        self._thread: Optional[threading.Thread] = None

    def start(self, trust_new_key: bool = False) -> "DeviceLogin":
        if not self.hub:
            raise AuthError("不知道 Hub 地址：设环境变量 MEDIAR_HUB，或者用 mediar auth login --hub <地址>。", "hub_missing")
        fetch_and_check_key(self.hub, trust_new_key)
        st, doc = http("POST", f"{self.hub}/v1/auth/device/start",
                       {"client_name": self.client_name, "device_name": socket.gethostname()[:60], "client_product": "mediar"})
        if st != 200 or not doc.get("device_code"):
            raise AuthError(f"Hub 没给连接用的验证码：{doc.get('error') or f'HTTP {st}'}", "error")
        self._device_code = doc["device_code"]
        self.user_code = str(doc.get("user_code") or "")
        self.verification_url = str(doc.get("verification_url_complete") or doc.get("verification_url") or "")
        self._interval = max(1.0, float(doc.get("interval") or 2))
        self.expires_at = time.time() + float(doc.get("expires_in") or 600)
        try:
            write_private(pending_path(), json.dumps({
                "hub": self.hub, "verification_url": self.verification_url, "user_code": self.user_code,
                "expires_at": int(self.expires_at), "client_name": self.client_name, "pid": os.getpid(),
            }, ensure_ascii=False))
        except OSError:
            pass   # 只是给设置页看的
        self._thread = threading.Thread(target=self._poll_loop, daemon=True, name="mediar-device-login")
        self._thread.start()
        return self

    def poll_once(self) -> str:
        """问一次 Hub，返回新的 state。"""
        if self.state != "pending":
            return self.state
        if time.time() >= self.expires_at:
            return self._leave("expired")
        try:
            st, doc = http("POST", f"{self.hub}/v1/auth/device/poll", {"device_code": self._device_code}, timeout=10)
        except AuthError:
            return self.state   # 断网：过一会儿再问
        code = doc.get("code")
        if st == 200 and doc.get("token"):
            acc = doc.get("account") or {}
            self.user = str(acc.get("username") or acc.get("display_name") or "")
            sess = save_login(self.hub, doc["token"], self.user, self.mode)
            try:
                refresh_lease(sess, self.mode)
            except AuthError as e:
                self.lease_error = e.code
            return self._leave("connected")
        if code == "access_denied":
            return self._leave("denied")
        if code == "expired_token":
            return self._leave("expired")
        if code == "slow_down":
            self._interval = min(10.0, self._interval + 1.0)
        elif code != "authorization_pending":
            self.error = str(doc.get("error") or f"HTTP {st}")
            return self._leave("error")
        return self.state

    def _leave(self, state: str) -> str:
        """结束等待：先删共用的「等确认」文件，再改 state（等 state 的人看到变化时文件已经删了）。"""
        self.clear_pending()
        self.state = state
        return state

    def _poll_loop(self) -> None:
        while self.state == "pending":
            time.sleep(self._interval)
            self.poll_once()

    def clear_pending(self) -> None:
        """删掉共用的「等确认」文件，只删自己写的那份（别处又起了一次登录就留着）。"""
        doc = load_pending() or {}
        if doc.get("user_code") == self.user_code:
            try:
                pending_path().unlink()
            except OSError:
                pass

    def wait(self, timeout_s: float) -> str:
        """最多等 timeout_s 秒，返回 state。"""
        end = time.time() + timeout_s
        while self.state == "pending" and time.time() < end:
            time.sleep(0.2)
        return self.state

    def describe(self) -> Dict[str, Any]:
        return {"state": self.state, "verification_url": self.verification_url, "user_code": self.user_code,
                "expires_in": max(0, int(self.expires_at - time.time())), "user": self.user or None,
                "error": self.error or None, "lease_error": self.lease_error or None}
