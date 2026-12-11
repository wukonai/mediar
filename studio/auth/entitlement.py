"""Three-Mode Auth & Offline Signed Lease Entitlement Layer for mediar (One Core, Three Billing Modes).

Mediar Three-Mode Entitlement Contract:
- Reuses Jarvis unified account & gateway backend across three product modes:
  1. `standalone` (Mediar App): Cursor-style subscription + included Token allowance (e.g. ¥20/mo + ¥20 Token)
  2. `mcp` (Mediar MCP Edition): Software-only subscription for external harnesses (e.g. ¥10/mo, no Token)
  3. `jarvis` (Mediar for Jarvis): Subscription & Token controlled by Jarvis host via injected session token / lease

Design invariants:
- Never synchronously block light read/plan tools on remote HTTP calls.
- Supports Ed25519 and HMAC-SHA256 offline leases stored at `~/.mediar/auth/lease.json`
  with a 72-hour offline grace period so editing never breaks on momentary network loss.
  Ed25519 verification is pure Python (`studio/auth/ed25519.py`): Windows has no `openssl` and macOS ships LibreSSL.
  Signing (Hub only) still shells out to `openssl`.
- Local development stays frictionless unless `MEDIAR_ENFORCE_AUTH=1` or `--enforce-auth` is enabled.
- Release builds (`studio/_build.py` RELEASE=True) always enforce, ignore `MEDIAR_DEV_MODE`,
  accept only Ed25519 and only the public key baked into the build.
- All three forms (standalone / mcp / jarvis) verify the same signed lease. Inside Jarvis the mediar account is
  connected in the conversation (`mediar_account` tool, browser confirmation); no host token grants access.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, FrozenSet, Optional, Tuple

from studio import _build
from studio.auth import ed25519, tiers
from studio.runtime import get_mediar_home

VALID_MODES = ("standalone", "mcp", "jarvis")

# 租约绑设备（开发文档 A-2）：Hub 从这个时刻起签的租约都带 `device`（本机续租时发的指纹，studio/auth/device.py）。
# 发行版不收这之后签的、不带 `device` 的租约（拷来的、改过的 Hub 发的）；之前签的照旧认到过期。开发版都认。
UNBOUND_LEASE_IAT_BEFORE = 1796227200   # 2026-12-03 00:00 北京时间

# 要验租约的工具：订阅档和按用量付费档（收费表在 studio/auth/tiers.py，决-6）
GATED_PRODUCTION_TOOLS: FrozenSet[str] = tiers.gated_tools()

# 每种形态认哪些档；mediar_trial 是新账号的 7 天试用（决-4），三种形态都能用
MODE_ALLOWED_PLANS: Dict[str, FrozenSet[str]] = {
    "standalone": frozenset({"mediar_standalone", "mediar_pro", "jarvis_all", "enterprise", "mediar_trial"}),
    "mcp": frozenset({"mediar_mcp", "mediar_standalone", "mediar_pro", "jarvis_all", "enterprise", "mediar_trial"}),
    "jarvis": frozenset({"jarvis_managed", "jarvis_all", "mediar_standalone", "mediar_pro", "mediar_mcp", "enterprise", "mediar_trial"}),
}


_LEGACY_AUTH_FILES = ("session.json", "lease.json", "lease_public_key.pem")


def auth_dir() -> Path:
    """带凭据的文件都在 MEDIAR_HOME/auth/ 下（会话、租约、验签公钥），对外提供文件的服务一律排除这个目录。

    早先这三个文件直接放在 MEDIAR_HOME 根目录：第一次用到时搬过来，已经登录的不用重新登录。
    """
    home = get_mediar_home()
    d = home / "auth"
    for name in _LEGACY_AUTH_FILES:
        old = home / name
        if old.is_file() and not (d / name).exists():
            d.mkdir(parents=True, exist_ok=True)
            try:
                os.replace(old, d / name)
            except OSError:
                pass
    return d


def saved_public_key_path() -> Path:
    """第一次登录时从 Hub 取来存下的验签公钥。"""
    return auth_dir() / "lease_public_key.pem"


def default_lease_path() -> Path:
    env = os.environ.get("MEDIAR_LEASE_PATH")
    return Path(env).expanduser().resolve() if env else (auth_dir() / "lease.json")


# ---- 防时钟回拨（开发文档 A-5）----
# 本机记一个「见过的最晚时间」（auth/clock.json）。验租约时：现在比它早 ROLLBACK_TOLERANCE_S 以上，就按它算，
# 把时钟拨回去不能让过期的租约复活；租约的 iat（Hub 签发时的时间）也是一个下限。往后跳的时钟会把这个记录推到将来，
# 所以从 Hub 续到新租约时（验过签名）按 Hub 的 iat 重置它。删掉这个文件只剩 iat 那道下限，和改本机的源码是同一级（不防）。
ROLLBACK_TOLERANCE_S = 600
_CLOCK_WRITE_STEP_S = 60
_wall_clock = time.time   # 测试换成假的


def clock_path() -> Path:
    return auth_dir() / "clock.json"


def _read_clock() -> float:
    try:
        return float(json.loads(clock_path().read_text(encoding="utf-8")).get("max_seen") or 0.0)
    except (OSError, ValueError, TypeError, AttributeError):
        return 0.0


def _write_clock(ts: float) -> None:
    p = clock_path()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(f"clock.{os.getpid()}.tmp")
        tmp.write_text(json.dumps({"max_seen": round(float(ts), 3)}), encoding="utf-8")
        os.replace(tmp, p)
    except OSError:   # 记不下来就只少一道防线，验租约照常
        pass


def effective_now(iat: Any = None) -> float:
    """验租约用的「现在」：本机时钟，除非它比见过的最晚时间（或租约的 iat）早 ROLLBACK_TOLERANCE_S 以上。"""
    real = float(_wall_clock())
    seen = _read_clock()
    try:
        floor = max(seen, float(iat or 0.0))
    except (TypeError, ValueError):
        floor = seen
    if real > seen + _CLOCK_WRITE_STEP_S:
        _write_clock(real)
    return real if real >= floor - ROLLBACK_TOLERANCE_S else floor


def reset_clock_from_lease(doc: Dict[str, Any], mode: str = "mcp") -> bool:
    """从 Hub 拿到新租约后：签名验得过，就把「见过的最晚时间」设成 Hub 签发时的时间（纠正往后跳过的本机时钟）。"""
    try:
        iat = float((doc.get("payload") or {}).get("iat") or 0.0)
    except (AttributeError, TypeError, ValueError):
        return False
    if iat <= 0:
        return False
    r = verify_lease_document(doc, mode=mode if mode in VALID_MODES else "mcp", now_ts=iat)
    if not (r.get("valid") or str(r.get("reason") or "").startswith("plan_not_allowed")):
        return False
    _write_clock(iat)
    return True


def _b64u_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64u_decode(s: str) -> bytes:
    pad = "=" * (-len(s) % 4)
    return base64.urlsafe_b64decode(s + pad)


def _canonical_payload(payload: Dict[str, Any]) -> bytes:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def sign_lease_hmac(payload: Dict[str, Any], secret: str) -> Dict[str, Any]:
    """Sign an entitlement lease using HMAC-SHA256 (for tests / self-hosted gateway)."""
    msg = _canonical_payload(payload)
    sig = hmac.new(secret.encode("utf-8"), msg, hashlib.sha256).digest()
    return {
        "schema": "mediar.lease/1",
        "alg": "HS256",
        "payload": payload,
        "signature": _b64u_encode(sig),
    }


def sign_ed25519(msg: bytes, private_key_pem: str) -> bytes:
    """用 OpenSSL 命令行签（只有 Hub 和测试签名；客户端验签是纯 Python，见 studio/auth/ed25519.py）。"""
    with tempfile.TemporaryDirectory(prefix="mediar_ed25519_sign_") as td:
        tdir = Path(td)
        key_p = tdir / "priv.pem"
        msg_p = tdir / "msg.bin"
        sig_p = tdir / "sig.bin"
        fd = os.open(key_p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(private_key_pem)
        msg_p.write_bytes(msg)
        subprocess.run(
            ["openssl", "pkeyutl", "-sign", "-inkey", str(key_p), "-rawin", "-in", str(msg_p), "-out", str(sig_p)],
            check=True, capture_output=True,
        )
        return sig_p.read_bytes()


def sign_lease_ed25519(payload: Dict[str, Any], private_key_pem: str, kid: Optional[str] = None) -> Dict[str, Any]:
    """签一张租约。kid 是签名钥的编号（开发文档 B-5），放在签名之外：只用来挑公钥，改了它只会验不过。"""
    doc = {
        "schema": "mediar.lease/1",
        "alg": "Ed25519",
        "payload": payload,
        "signature": _b64u_encode(sign_ed25519(_canonical_payload(payload), private_key_pem)),
    }
    if kid:
        doc["kid"] = kid
    return doc


_VERIFY_CACHE: Dict[Tuple[str, bytes, bytes], bool] = {}


def _ed25519_verify_cached(pub_pem: str, msg: bytes, sig: bytes) -> bool:
    """纯 Python 验一次几十毫秒；同一份租约每次调工具都会验，结果按（公钥、内容、签名）记住。"""
    key = (pub_pem, msg, sig)
    hit = _VERIFY_CACHE.get(key)
    if hit is None:
        if len(_VERIFY_CACHE) > 64:
            _VERIFY_CACHE.clear()
        hit = _VERIFY_CACHE[key] = ed25519.verify_pem(pub_pem, msg, sig)
    return hit


def verify_lease_document(
    lease_doc: Dict[str, Any],
    *,
    mode: str = "mcp",
    now_ts: Optional[float] = None,
    hmac_secret: Optional[str] = None,
    ed25519_public_pem: Optional[str] = None,
    device_fingerprint: Optional[str] = None,
) -> Dict[str, Any]:
    """验租约：结构 → 签名（按 kid 找公钥）→ 设备 → 时间 → 套餐和形态。每一步失败给一个固定的 reason。
    device_fingerprint 不给就用这台电脑的（studio/auth/device.py）；租约里的 `device` 对不上是 device_mismatch，
    发行版里 UNBOUND_LEASE_IAT_BEFORE 之后签的、没有 `device` 的是 device_missing。"""
    if mode not in VALID_MODES:
        raise ValueError(f"Unsupported mode '{mode}', expected one of {VALID_MODES}")

    if not isinstance(lease_doc, dict) or not isinstance(lease_doc.get("payload"), dict):
        return {"valid": False, "reason": "malformed_lease", "mode": mode}

    alg = str(lease_doc.get("alg") or "").upper()
    payload = lease_doc["payload"]
    sig_str = str(lease_doc.get("signature") or "")
    if not sig_str:
        return {"valid": False, "reason": "missing_signature", "mode": mode}

    msg = _canonical_payload(payload)
    try:
        sig_bytes = _b64u_decode(sig_str)
    except Exception:
        return {"valid": False, "reason": "invalid_signature_encoding", "mode": mode}

    sig_ok = False
    release = bool(_build.RELEASE)
    if alg == "HS256":
        if release:   # 对称密钥放在用户机器上等于谁都能自己签
            return {"valid": False, "reason": "unsupported_alg:HS256", "mode": mode}
        sec = hmac_secret or os.environ.get("MEDIAR_LEASE_HMAC_SECRET", "")
        if not sec:
            return {"valid": False, "reason": "missing_hmac_secret", "mode": mode}
        expected = hmac.new(sec.encode("utf-8"), msg, hashlib.sha256).digest()
        sig_ok = hmac.compare_digest(sig_bytes, expected)
    elif alg == "ED25519":
        if ed25519_public_pem and not release:
            pubs = [ed25519_public_pem]
        else:   # 写死的那把 + 本机按 kid 认的（studio/auth/keys.py，开发文档 B-5）
            from studio.auth import keys as K
            pubs = K.candidates(lease_doc)
            if not pubs:
                reason = "unknown_kid" if lease_doc.get("kid") and K.trusted_keys() else "missing_ed25519_public_key"
                return {"valid": False, "reason": reason, "mode": mode, "kid": lease_doc.get("kid")}
        if any(ed25519.public_key_from_pem(p) is None for p in pubs):
            return {"valid": False, "reason": "invalid_ed25519_public_key", "mode": mode}
        sig_ok = any(_ed25519_verify_cached(p, msg, sig_bytes) for p in pubs)
    else:
        return {"valid": False, "reason": f"unsupported_alg:{alg}", "mode": mode}

    if not sig_ok:
        return {"valid": False, "reason": "invalid_signature", "mode": mode}

    bound = payload.get("device")
    if bound:
        from studio.auth import device as D
        if str(bound) != (device_fingerprint or D.fingerprint()):
            return {"valid": False, "reason": "device_mismatch", "mode": mode}
    elif release and float(payload.get("iat") or 0) >= UNBOUND_LEASE_IAT_BEFORE:
        return {"valid": False, "reason": "device_missing", "mode": mode}

    now = float(now_ts) if now_ts is not None else effective_now(payload.get("iat"))
    exp = float(payload.get("exp") or 0.0)
    grace_until = float(payload.get("offline_grace_until") or (exp + 72 * 3600))
    if now > grace_until:
        return {
            "valid": False,
            "reason": "lease_expired",
            "mode": mode,
            "exp": exp,
            "offline_grace_until": grace_until,
        }

    plan = str(payload.get("plan") or "").strip().lower()
    # Hub 按套餐算好、签进租约的 modes（开发文档 A-2）；没有的老租约按本机的档位表
    signed_modes = payload.get("modes")
    if isinstance(signed_modes, list):
        allowed = frozenset({plan}) if mode in [str(x).lower() for x in signed_modes] else frozenset()
    else:
        allowed = MODE_ALLOWED_PLANS[mode]
    if plan not in allowed:
        return {
            "valid": False,
            "reason": f"plan_not_allowed_for_{mode}:{plan}",
            "mode": mode,
            "plan": plan,
            "allowed_plans": sorted(allowed),
        }

    in_grace = now > exp
    return {
        "valid": True,
        "mode": mode,
        "plan": plan,
        "account_id": payload.get("sub") or payload.get("account_id"),
        "token_wallet_enabled": bool(payload.get("token_wallet_enabled", mode in ("standalone", "jarvis"))),
        "monthly_token_grant_cny": payload.get("monthly_token_grant_cny", 20 if mode == "standalone" else 0),
        "in_offline_grace": in_grace,
        "needs_refresh": in_grace or (exp - now < 12 * 3600),
        "exp": exp,
        "offline_grace_until": grace_until,
        "subscription_expires_at": payload.get("subscription_expires_at"),
        "alg": alg,
    }


def _device_fingerprint() -> str:
    from studio.auth import device as D
    return D.fingerprint()


def _device_label() -> Dict[str, str]:
    """账号中心设备列表里显示的名字和系统（开发文档 B-6）：主机名截到 64 字、platform.system()。只是给人认的，不参与校验。"""
    import platform
    import socket
    try:
        name = socket.gethostname()
    except OSError:
        name = ""
    return {"device_name": (name or "")[:64], "platform": platform.system()[:32]}


def refresh_lease_from_gateway(
    *,
    api_base: str,
    access_token: str,
    mode: str = "mcp",
    lease_path: Optional[Path] = None,
    timeout_s: float = 15.0,
) -> Dict[str, Any]:
    """Fetch/refresh a signed offline lease from the Jarvis unified account gateway."""
    url = f"{api_base.rstrip('/')}/v1/entitlements/mediar/lease"
    req = urllib.request.Request(
        url,
        data=json.dumps({"mode": mode, "product": f"mediar_{mode}", "device": _device_fingerprint(),
                         **_device_label()}).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json",
            "User-Agent": "mediar-studio/1.0",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            doc = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")[:300]
        raise RuntimeError(f"授权续签失败 HTTP {exc.code}: {body}") from exc

    if isinstance(doc, dict) and str(doc.get("alg") or "").upper() == "ED25519":
        from studio.auth import keys as K
        kid = str(doc.get("kid") or "")
        if kid and kid not in K.trusted_keys():   # Hub 换了钥：重新拉一次公钥列表（开发文档 B-5）
            try:
                K.refresh_from_hub(api_base)
            except K.KeyTrustError as e:
                raise RuntimeError(f"Hub 用了本机不认的签名钥 {kid}，重新取公钥列表没成：{e}（本机的租约没换）") from e
        chk = verify_lease_document(doc, mode=mode if mode in VALID_MODES else "mcp",
                                    now_ts=float((doc.get("payload") or {}).get("iat") or 0))
        if chk.get("reason") in ("invalid_signature", "unknown_kid", "invalid_signature_encoding", "missing_signature", "malformed_lease"):
            raise RuntimeError(f"Hub 发来的租约验不过签名（{chk['reason']}）：本机的租约没换")
        if chk.get("reason") in ("device_mismatch", "device_missing"):
            raise RuntimeError(f"Hub 发来的租约没绑这台电脑（{chk['reason']}）：本机的租约没换")

    target = lease_path or default_lease_path()
    from studio.auth.private_file import write_private
    write_private(target, json.dumps(doc, ensure_ascii=False, indent=2))
    if isinstance(doc, dict):
        reset_clock_from_lease(doc, mode)   # Hub 的时间为准（A-5）
    return doc


def resolve_entitlement(
    *,
    mode: Optional[str] = None,
    lease_path: Optional[Path] = None,
    enforce: Optional[bool] = None,
    now_ts: Optional[float] = None,
    hmac_secret: Optional[str] = None,
    ed25519_public_pem: Optional[str] = None,
) -> Dict[str, Any]:
    """Evaluate active entitlement status for standalone / mcp / jarvis mode."""
    eff_mode = str(mode or os.environ.get("MEDIAR_LAUNCH_MODE") or "mcp").strip().lower()
    if eff_mode not in VALID_MODES:
        eff_mode = "mcp"

    release = bool(_build.RELEASE)
    if release:
        enforce, dev_mode = True, False
    else:
        if enforce is None:
            enforce = os.environ.get("MEDIAR_ENFORCE_AUTH", "0").strip() == "1"
        dev_mode = os.environ.get("MEDIAR_DEV_MODE", "0").strip() == "1"

    lp = lease_path or default_lease_path()
    lease_check: Dict[str, Any] = {"valid": False, "reason": "no_lease_file", "mode": eff_mode}
    if lp.is_file():
        try:
            doc = json.loads(lp.read_text(encoding="utf-8"))
            lease_check = verify_lease_document(
                doc,
                mode=eff_mode,
                now_ts=now_ts,
                hmac_secret=hmac_secret,
                ed25519_public_pem=ed25519_public_pem,
            )
        except Exception as exc:
            lease_check = {"valid": False, "reason": f"lease_read_error:{exc}", "mode": eff_mode}

    if lease_check.get("valid"):
        return {
            "ok": True,
            "enforced": bool(enforce),
            "source": "signed_offline_lease",
            "lease_path": str(lp),
            "billing_owner": "mediar_hub",
            **lease_check,
        }

    if not enforce or dev_mode:
        return {
            "ok": True,
            "enforced": False,
            "dev_bypass": True,
            "mode": eff_mode,
            "source": "dev_unrestricted",
            "lease_path": str(lp),
            "lease_status": lease_check,
            "billing_owner": "mediar_hub",
        }

    reason_code = str(lease_check.get("reason", "unauthorized"))
    next_actions = (
        [{"tool": "mediar_account", "action": "connect"}, {"tool": "mediar_account", "action": "wait"}]
        if reason_code == "no_lease_file"
        else [{"tool": "mediar_account", "action": "account_center"}]
    )
    hint_msg = (
        "本机尚未同步 mediar 授权租约（如已在网页激活，请调 mediar_account 的 connect + wait 同步本机授权）。"
        if reason_code == "no_lease_file"
        else "当前 mediar 授权已到期或尚未开通订阅，请调 mediar_account(action=\"account_center\") 续期或开通。"
    )
    return {
        "ok": False,
        "enforced": True,
        "mode": eff_mode,
        "source": "unauthorized",
        "lease_path": str(lp),
        "reason": reason_code,
        "plan": lease_check.get("plan"),
        "next_actions": next_actions,
        "hint": hint_msg,
    }


def check_tool_entitlement(
    tool_name: str,
    *,
    mode: Optional[str] = None,
    lease_path: Optional[Path] = None,
    enforce: Optional[bool] = None,
    now_ts: Optional[float] = None,
    hmac_secret: Optional[str] = None,
    ed25519_public_pem: Optional[str] = None,
) -> Tuple[bool, Dict[str, Any]]:
    """Gate heavy production tools when enforcement is active; never block read/plan/status tools."""
    if tool_name not in GATED_PRODUCTION_TOOLS:
        return True, {"ok": True, "gated": False, "tool": tool_name}
    status = resolve_entitlement(
        mode=mode,
        lease_path=lease_path,
        enforce=enforce,
        now_ts=now_ts,
        hmac_secret=hmac_secret,
        ed25519_public_pem=ed25519_public_pem,
    )
    return bool(status.get("ok")), {**status, "gated": True, "tool": tool_name}
