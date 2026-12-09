"""Mediar 云服务授权协议客户端（`studio/auth/wukon_license.py`）。

纯公开协议连接器（纳入 `open_core` 开源客户端，0 闭源算法、0 服务端密钥）：
- 采用纯 Python 标准库实现 RS256（`WUKON-LIC`）在线/离线双公钥验签，零第三方加密库依赖；
- 生产环境按编译期封印的 `studio.edition.active_edition()` 锁定授权中心与商城域名（国内版 `cn` 锁定 `license.wukonai.cn` / `market.wukonai.cn`）；
- 本机凭据私密存储于 `MEDIAR_HOME/auth/commercial_license.json`（POSIX `0600` + Windows DPAPI），
  绝不把 `device_token`、激活码或原始凭据写入日志、排查包或前端可读的 `account.json`；
- 提供 `active_grant_token()` 供 `studio/brain_client.py` 携带已签发 `WUKON-LIC` 调用 `mediar.wukonai.cn/api/v1/brain/*`。
"""
from __future__ import annotations

import base64
from datetime import datetime, timezone
import hashlib
import hmac
import json
import os
from pathlib import Path
import platform
import re
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Any, Dict, List, Optional, Tuple

from studio import _build
from studio.auth import private_file
from studio.edition import CN_EDITION, active_edition
from studio.runtime import get_mediar_home

PRODUCT_KEY = os.environ.get("MEDIAR_PRODUCT_KEY", "mediar").strip() or "mediar"
DEFAULT_SERVER_URL = CN_EDITION.license_server_url
DEFAULT_MARKET_URL = CN_EDITION.market_url
REGISTRY_SUBKEY = rf"Software\WUKON\License\{PRODUCT_KEY}"
CODE_PATTERN = re.compile(r"^WUKON-[A-Za-z0-9_-]{43}$")
HEX64_PATTERN = re.compile(r"^[a-f0-9]{64}$")

# Production RS256 public trust roots from https://license.wukonai.cn/api/v1/client/keys
# Online keyId:  23a2f2aa535b40190b742144
# Offline keyId: 4f9b761f9111e8b98d81ceb1
PROD_ONLINE_PUBLIC_KEY_PEM = (
    "-----BEGIN PUBLIC KEY-----\n"
    "MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEAyla47gmxMDgkiQeIW8x1\n"
    "JDbiioYf06Lh3e3LWCKhNRIalJrMoySgayid9K1VLwjEAKz/phszo0eS1z4tMtT0\n"
    "45S0WPTtbsU4D180uGe84Yks7V0LgH4Oamj5vPkr563nBSbIzBdoU6BwzHfXZdni\n"
    "k9P4v/He8jSENa4JAvEmeF6oemNfktDH8WvkbQTKpLiZuMFqikT8Ld9LJvSlNu0y\n"
    "lpTr8xGtvMZJWxRipBBkxqQ+vDrub8FIwCWjVQ8/PO3UFahDIA4S2vJz7BIdZdqD\n"
    "JXlOTSiKT+5mFsunlbEN+ZA5CKHO8vEmazz6JOtJxyAppiX8N1dAdezh+i4sX5oW\n"
    "EQIDAQAB\n"
    "-----END PUBLIC KEY-----\n"
)

PROD_OFFLINE_PUBLIC_KEY_PEM = (
    "-----BEGIN PUBLIC KEY-----\n"
    "MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEAp0lQt1d1I4YWZipItd1h\n"
    "aopKCQxeC78cTDXmqX3vVVB6aU23uDZ4lGewS6VZ48yLZ1v8rSW4PUq8BlWZ2zY8\n"
    "+t2+FTsWgPNClt93U5b8bpco3mFHtHlojsVJ08uAdBCKbSNnSemmE4IclGV5CCp2\n"
    "bw+t8xpT9fTordQzpV2ItKDJbsp1/k2hgDoJFewAdINNXEzuOzyaBZdFpvBLxyUe\n"
    "xlfnDhXbXIkxLqAlmSd3aYK7TugK9Yutp3BVjoyt+6PLYV1PkSBlpCtf1BzjSbJu\n"
    "C0djIy84u2WIuWw+QTa4UadE/WXXuxUXVjJiwMYwnaN+nuevISGj6VQliAV1qhbW\n"
    "QwIDAQAB\n"
    "-----END PUBLIC KEY-----\n"
)

_SHA256_DIGEST_INFO_PREFIX = bytes.fromhex("3031300d060960864801650304020105000420")
_DPAPI_ENTROPY = b"wukon-mediar-dpapi-state-v1"
_PROCESS_INSTANCE_ID = str(uuid.uuid4())
_TRIAL_SESSION_ID = str(uuid.uuid4())
_TRIAL_START_EVENT_ID = str(uuid.uuid4())
_TRIAL_SESSION_CONFIRMED = False
_TRIAL_TELEMETRY_UNSUPPORTED = False
_REFRESH_IN_FLIGHT = False
_LOCK = threading.Lock()

TERM_LABELS = {
    "trial": "14 天免费试用版",
    "monthly": "专业月度订阅",
    "annual": "专业年度订阅",
    "permanent": "永久买断授权",
    "fixed": "定制周期授权",
}


class CommercialLicenseError(RuntimeError):
    def __init__(self, message: str, code: str = "no_active_entitlement"):
        super().__init__(message)
        self.code = code


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _b64url_decode(segment: str) -> bytes:
    if not segment or (len(segment) % 4) == 1:
        raise ValueError("invalid base64url encoding")
    if not re.fullmatch(r"[A-Za-z0-9_-]+", segment):
        raise ValueError("invalid base64url character")
    padded = segment + "=" * ((4 - len(segment) % 4) % 4)
    return base64.urlsafe_b64decode(padded.encode("ascii"))


def _read_der_tlv(data: bytes, offset: int) -> Tuple[int, bytes, int]:
    if offset >= len(data):
        raise ValueError("truncated DER")
    tag = data[offset]
    offset += 1
    if offset >= len(data):
        raise ValueError("truncated DER length")
    first = data[offset]
    offset += 1
    if first < 0x80:
        length = first
    else:
        num_bytes = first & 0x7F
        if num_bytes == 0 or offset + num_bytes > len(data):
            raise ValueError("invalid DER length")
        length = int.from_bytes(data[offset : offset + num_bytes], "big")
        offset += num_bytes
    if offset + length > len(data):
        raise ValueError("DER value out of bounds")
    return tag, data[offset : offset + length], offset + length


def _parse_spki_rsa_pem(pem: str) -> Tuple[int, int]:
    lines = [
        line.strip()
        for line in pem.strip().splitlines()
        if line.strip() and not line.strip().startswith("-----")
    ]
    der = base64.b64decode("".join(lines).encode("ascii"))
    tag, spki_seq, end = _read_der_tlv(der, 0)
    if tag != 0x30 or end != len(der):
        raise ValueError("invalid SPKI sequence")
    alg_tag, _alg_bytes, pos = _read_der_tlv(spki_seq, 0)
    if alg_tag != 0x30:
        raise ValueError("invalid SPKI algorithm identifier")
    bs_tag, bit_string, pos = _read_der_tlv(spki_seq, pos)
    if bs_tag != 0x03 or not bit_string or bit_string[0] != 0:
        raise ValueError("invalid SPKI public key bitstring")
    pub_der = bit_string[1:]
    rsa_tag, rsa_seq, rsa_end = _read_der_tlv(pub_der, 0)
    if rsa_tag != 0x30 or rsa_end != len(pub_der):
        raise ValueError("invalid RSAPublicKey sequence")
    n_tag, n_bytes, pos = _read_der_tlv(rsa_seq, 0)
    e_tag, e_bytes, pos = _read_der_tlv(rsa_seq, pos)
    if n_tag != 0x02 or e_tag != 0x02 or pos != len(rsa_seq):
        raise ValueError("invalid RSA modulus/exponent")
    n = int.from_bytes(n_bytes, "big")
    e = int.from_bytes(e_bytes, "big")
    if n.bit_length() < 2048 or e < 3 or (e % 2) == 0:
        raise ValueError("RSA key strength below 2048 bits")
    return n, e


def verify_rs256_pem(pem: str, signing_input: bytes, signature: bytes) -> bool:
    """Verify an RSASSA-PKCS1-v1_5 SHA-256 signature using pure Python stdlib."""
    try:
        n, e = _parse_spki_rsa_pem(pem)
        k = (n.bit_length() + 7) // 8
        if len(signature) != k:
            return False
        s_int = int.from_bytes(signature, "big")
        if s_int >= n:
            return False
        em = pow(s_int, e, n).to_bytes(k, "big")
        digest = hashlib.sha256(signing_input).digest()
        t = _SHA256_DIGEST_INFO_PREFIX + digest
        ps_len = k - len(t) - 3
        if ps_len < 8:
            return False
        expected = b"\x00\x01" + (b"\xff" * ps_len) + b"\x00" + t
        return hmac.compare_digest(em, expected)
    except Exception:
        return False


def _version_at_most(version: str, ceiling: str) -> bool:
    def _parts(v: str) -> Tuple[int, ...]:
        segs = v.strip().split(".")
        if not segs or len(segs) > 5:
            raise ValueError("invalid version")
        nums = [int(re.sub(r"[^0-9].*$", "", s) or "0") for s in segs]
        if any(n < 0 for n in nums):
            raise ValueError("invalid version")
        while len(nums) < 5:
            nums.append(0)
        return tuple(nums)

    return _parts(version) <= _parts(ceiling)


def _app_version() -> str:
    try:
        from studio import __version__  # type: ignore[attr-defined]
        return str(__version__)
    except Exception:
        return "0.5.0"


def _is_loopback_host(host: str) -> bool:
    return (host or "").strip().lower() in ("127.0.0.1", "localhost", "::1", "[::1]")


def _is_allowed_endpoint_url(url: str) -> bool:
    try:
        parsed = urllib.parse.urlsplit((url or "").strip())
    except Exception:
        return False
    scheme = (parsed.scheme or "").lower()
    host = parsed.hostname or ""
    if scheme == "https":
        return bool(host)
    if scheme == "http":
        return _is_loopback_host(host)
    return False


def resolve_server_url() -> str:
    if not getattr(_build, "RELEASE", False):
        value = os.environ.get("WUKON_LICENSE_SERVER_URL", "").strip().rstrip("/")
        if value:
            return value
    if os.name == "nt" and not getattr(_build, "RELEASE", False):
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REGISTRY_SUBKEY, 0, winreg.KEY_READ) as key:
                reg_url, _ = winreg.QueryValueEx(key, "ServerUrl")
                cleaned = str(reg_url).strip().rstrip("/")
                if cleaned:
                    return cleaned
        except Exception:
            pass
    return active_edition().license_server_url


def resolve_market_url() -> str:
    if not getattr(_build, "RELEASE", False):
        value = os.environ.get("WUKON_MARKET_URL", "").strip().rstrip("/")
        if value:
            return value
    if os.name == "nt" and not getattr(_build, "RELEASE", False):
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REGISTRY_SUBKEY, 0, winreg.KEY_READ) as key:
                reg_url, _ = winreg.QueryValueEx(key, "MarketUrl")
                cleaned = str(reg_url).strip().rstrip("/")
                if cleaned:
                    return cleaned
        except Exception:
            pass
    return active_edition().market_url


def resolve_online_public_key_pem() -> str:
    if not getattr(_build, "RELEASE", False):
        override = os.environ.get("WUKON_LICENSE_ONLINE_PUBKEY_FILE", "").strip()
        if override and Path(override).is_file():
            return Path(override).read_text("utf-8")
    return PROD_ONLINE_PUBLIC_KEY_PEM


def resolve_offline_public_key_pem() -> str:
    if not getattr(_build, "RELEASE", False):
        override = os.environ.get("WUKON_LICENSE_OFFLINE_PUBKEY_FILE", "").strip()
        if override and Path(override).is_file():
            return Path(override).read_text("utf-8")
    return PROD_OFFLINE_PUBLIC_KEY_PEM


def collect_local_mac_hashes() -> List[str]:
    if not getattr(_build, "RELEASE", False):
        override = os.environ.get("WUKON_LOCAL_MAC_HASHES", "").strip().lower()
        if override:
            return [h.strip() for h in override.split(",") if HEX64_PATTERN.match(h.strip())]
    hashes: List[str] = []
    if os.name == "nt":
        try:
            out = subprocess.check_output(["getmac", "/FO", "CSV", "/NH"], text=True, timeout=3, stderr=subprocess.DEVNULL)
            for match in re.findall(r"([0-9A-Fa-f]{2}(?:-[0-9A-Fa-f]{2}){5})", out):
                mac12 = match.replace("-", "").lower()
                if mac12 != "000000000000":
                    digest = _sha256_hex("wukon-mac-v1:" + mac12)
                    if digest not in hashes:
                        hashes.append(digest)
        except Exception:
            pass
    elif platform.system().lower() == "darwin":
        try:
            out = subprocess.check_output(["/sbin/ifconfig"], text=True, timeout=3, stderr=subprocess.DEVNULL)
            for match in re.findall(r"\bether\s+([0-9a-fA-F]{2}(?::[0-9a-fA-F]{2}){5})\b", out):
                mac12 = match.replace(":", "").lower()
                if mac12 != "000000000000":
                    digest = _sha256_hex("wukon-mac-v1:" + mac12)
                    if digest not in hashes:
                        hashes.append(digest)
        except Exception:
            pass
    if not hashes:
        node = uuid.getnode()
        mac12 = f"{node:012x}".lower()
        if mac12 != "000000000000":
            hashes.append(_sha256_hex("wukon-mac-v1:" + mac12))
    return hashes


def compute_device_fingerprint() -> str:
    """Compute stable SHA-256 device fingerprint across Windows / macOS / Linux."""
    if not getattr(_build, "RELEASE", False):
        override = os.environ.get("WUKON_DEVICE_FINGERPRINT", "").strip().lower()
        if HEX64_PATTERN.match(override):
            return override
    if os.name == "nt":
        try:
            import ctypes
            import winreg
            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"SOFTWARE\Microsoft\Cryptography",
                0,
                winreg.KEY_READ | winreg.KEY_WOW64_64KEY,
            ) as key:
                machine_guid, _ = winreg.QueryValueEx(key, "MachineGuid")
            normalized = str(machine_guid).strip().lower()
            k32 = ctypes.windll.kernel32
            win_dir = ctypes.create_unicode_buffer(260)
            vol_root = ctypes.create_unicode_buffer(260)
            serial = ctypes.c_uint32(0)
            if (
                k32.GetWindowsDirectoryW(win_dir, 260)
                and k32.GetVolumePathNameW(win_dir, vol_root, 260)
                and k32.GetVolumeInformationW(vol_root, None, 0, ctypes.byref(serial), None, None, None, 0)
            ):
                return _sha256_hex(f"wukon-machine-v1:{normalized}:{serial.value}")
        except Exception:
            pass
    elif platform.system() == "Darwin":
        try:
            out = subprocess.check_output(
                ["/usr/sbin/ioreg", "-rd1", "-c", "IOPlatformExpertDevice"],
                text=True,
                timeout=3,
                stderr=subprocess.DEVNULL,
            )
            m = re.search(r'"IOPlatformUUID"\s*=\s*"([^"]+)"', out)
            if m and m.group(1).strip():
                return _sha256_hex("wukon-machine-v1:darwin:" + m.group(1).strip().lower())
        except Exception:
            pass
    else:
        for candidate in ("/etc/machine-id", "/var/lib/dbus/machine-id"):
            try:
                mid = Path(candidate).read_text("utf-8").strip().lower()
                if mid:
                    return _sha256_hex("wukon-machine-v1:linux:" + mid)
            except Exception:
                pass
    fallback = f"{platform.system()}:{socket.gethostname()}:{uuid.getnode()}"
    return _sha256_hex("wukon-machine-v1:" + fallback.lower())


def portal_urls(fingerprint: Optional[str] = None) -> Dict[str, str]:
    fp = fingerprint or compute_device_fingerprint()
    market = resolve_market_url()
    server = resolve_server_url()
    q_market = urllib.parse.urlencode({"product": PRODUCT_KEY, "fingerprint": fp})
    market_url = f"{market}/?{q_market}"
    ed = active_edition()
    trial_note = f"领 {ed.trial_days} 天免费试用 / " if ed.trial_days > 0 else ""
    return {
        "market_url": market_url,
        "login_url": market_url,
        "register_url": market_url,
        "license_center_url": f"{server}/",
        "sponsor_inquiry_url": f"{market}/?product={urllib.parse.quote(PRODUCT_KEY)}#sponsor",
        "register_label": f"前往悟空 AI 商城注册{trial_note}购买订阅 ↗",
        "market_label": "前往悟空 AI 商城了解详情与订阅 ↗",
        "manage_label": "悟空 AI 商城与订阅管理 ↗",
    }


def verify_grant_token(
    pem: str,
    raw_token: str,
    *,
    expected_product: str = PRODUCT_KEY,
    expected_fingerprint: Optional[str] = None,
    required_module: str = "core",
    app_version: str = "",
    local_mac_hashes: Optional[List[str]] = None,
    expected_mode: str = "online",
    enforce_device_binding: bool = True,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    token = (raw_token or "").strip()
    parts = token.split(".")
    if len(parts) != 3:
        raise ValueError("授权凭据格式无效")
    header = json.loads(_b64url_decode(parts[0]).decode("utf-8"))
    if (
        header.get("alg") != "RS256"
        or header.get("typ") != "WUKON-LIC"
        or header.get("kid") != _sha256_hex(pem)[:24]
    ):
        raise ValueError("授权凭据签名头或公钥标识不受信任")
    sig = _b64url_decode(parts[2])
    signing_input = f"{parts[0]}.{parts[1]}".encode("ascii")
    if not verify_rs256_pem(pem, signing_input, sig):
        raise ValueError("授权凭据 RS256 验签未通过")

    claims = json.loads(_b64url_decode(parts[1]).decode("utf-8"))
    now_dt = now or _utc_now()
    if now_dt.tzinfo is None:
        now_dt = now_dt.replace(tzinfo=timezone.utc)
    now_ts = int(now_dt.timestamp())

    kind = claims.get("kind")
    iat = int(claims.get("iat", 0))
    exp = claims.get("exp")
    contract_until = claims.get("contract_until")
    claim_fp = claims.get("fingerprint")
    if enforce_device_binding:
        fp = expected_fingerprint or compute_device_fingerprint()
        fp_ok = (claim_fp == fp) or (kind == "offline" and claim_fp == "*")
    else:
        fp_ok = bool(claim_fp)
    if (
        claims.get("v") != 1
        or claims.get("product") != expected_product
        or not fp_ok
        or iat > now_ts + 120
    ):
        raise ValueError("授权凭据与当前产品、设备或系统时钟不匹配")

    if expected_mode == "online":
        if kind != "online":
            raise ValueError("在线授权凭据类型不匹配")
    elif expected_mode == "offline":
        if kind not in ("offline", "offline-permanent"):
            raise ValueError("离线授权凭据类型不匹配")
    elif expected_mode == "any":
        if kind not in ("online", "offline", "offline-permanent"):
            raise ValueError("授权凭据类型未知")

    is_perm = kind == "offline-permanent"
    if is_perm != (exp is None):
        raise ValueError("授权到期字段语义无效")
    if is_perm and contract_until is not None:
        raise ValueError("永久离线授权不允许包含合同到期字段")
    if contract_until is not None and int(contract_until) <= now_ts:
        raise ValueError("软件授权合同已到期")
    if exp is not None and int(exp) <= now_ts:
        raise ValueError("软件授权凭据已过期")
    if kind == "online" and (int(exp) - iat) > 86400:
        raise ValueError("在线凭据有效期超过 24 小时限制")
    if kind == "offline" and (int(exp) - iat) > 3650 * 86400:
        raise ValueError("离线凭据有效期超过上限")

    bound_mac = claims.get("mac")
    if enforce_device_binding and bound_mac:
        macs = collect_local_mac_hashes() if local_mac_hashes is None else local_mac_hashes
        if bound_mac not in macs:
            raise ValueError("本机网卡 MAC 绑定校验未通过")

    ceiling = claims.get("version_ceiling")
    if ceiling and app_version and not _version_at_most(app_version, str(ceiling)):
        raise ValueError("当前软件版本超出授权版本上限")

    modules = claims.get("modules") or []
    if required_module and required_module not in modules:
        raise ValueError(f"当前授权不包含所需功能模块（{required_module}）")
    return claims


# --------------------------------------------------------------------------- 私密状态存取

def state_path() -> Path:
    d = get_mediar_home() / "auth"
    d.mkdir(parents=True, exist_ok=True)
    return d / "commercial_license.json"


def _dpapi_protect(plain: str) -> bytes:
    if not plain or os.name != "nt":
        return b""
    import ctypes
    from ctypes import wintypes

    class _DATA_BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]

    raw = plain.encode("utf-8")
    buf = (ctypes.c_ubyte * len(raw)).from_buffer_copy(raw)
    in_blob = _DATA_BLOB(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte)))
    ent_buf = (ctypes.c_ubyte * len(_DPAPI_ENTROPY)).from_buffer_copy(_DPAPI_ENTROPY)
    ent_blob = _DATA_BLOB(len(_DPAPI_ENTROPY), ctypes.cast(ent_buf, ctypes.POINTER(ctypes.c_ubyte)))
    out_blob = _DATA_BLOB()
    ok = ctypes.windll.crypt32.CryptProtectData(
        ctypes.byref(in_blob), "WukonLicenseV1", ctypes.byref(ent_blob), None, None, 0x1, ctypes.byref(out_blob)
    )
    if not ok:
        return b""
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(out_blob.pbData)


def _dpapi_unprotect(cipher: bytes) -> str:
    if not cipher or os.name != "nt":
        return ""
    import ctypes
    from ctypes import wintypes

    class _DATA_BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]

    buf = (ctypes.c_ubyte * len(cipher)).from_buffer_copy(cipher)
    in_blob = _DATA_BLOB(len(cipher), ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte)))
    ent_buf = (ctypes.c_ubyte * len(_DPAPI_ENTROPY)).from_buffer_copy(_DPAPI_ENTROPY)
    ent_blob = _DATA_BLOB(len(_DPAPI_ENTROPY), ctypes.cast(ent_buf, ctypes.POINTER(ctypes.c_ubyte)))
    out_blob = _DATA_BLOB()
    ok = ctypes.windll.crypt32.CryptUnprotectData(
        ctypes.byref(in_blob), None, ctypes.byref(ent_blob), None, None, 0x1, ctypes.byref(out_blob)
    )
    if not ok:
        return ""
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData).decode("utf-8")
    finally:
        ctypes.windll.kernel32.LocalFree(out_blob.pbData)


def load_state() -> Dict[str, Any]:
    p = state_path()
    if not p.is_file():
        return {}
    try:
        data = json.loads(p.read_text("utf-8"))
        if not isinstance(data, dict):
            return {}
    except Exception:
        return {}
    if os.name == "nt" and data.get("device_token_dpapi") and not data.get("device_token"):
        try:
            raw_cipher = base64.b64decode(str(data["device_token_dpapi"]).encode("ascii"))
            data["device_token"] = _dpapi_unprotect(raw_cipher)
        except Exception:
            data["device_token"] = ""
    return data


def save_state(data: Dict[str, Any]) -> None:
    persisted = dict(data)
    if os.name == "nt":
        token = str(persisted.pop("device_token", "") or "")
        if token:
            cipher = _dpapi_protect(token)
            if cipher:
                persisted["device_token_dpapi"] = base64.b64encode(cipher).decode("ascii")
            else:
                persisted["device_token"] = token
        else:
            persisted.pop("device_token_dpapi", None)
    private_file.write_private(state_path(), json.dumps(persisted, ensure_ascii=False, indent=2) + "\n")


# --------------------------------------------------------------------------- HTTP 与激活 / 续租

def _http_post_json(url: str, payload: Dict[str, Any], bearer: str = "", timeout: float = 10.0) -> Tuple[int, Dict[str, Any]]:
    if not _is_allowed_endpoint_url(url):
        raise CommercialLicenseError("安全策略拒绝非加密 HTTP 授权地址，请使用 HTTPS 服务地址。", code="hub_unreachable")
    raw = json.dumps(payload).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": f"Mediar-Desktop-Client/{_app_version()}",
    }
    if bearer:
        headers["Authorization"] = f"Bearer {bearer}"
    req = urllib.request.Request(url, data=raw, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        body = err.read().decode("utf-8", errors="replace")
        try:
            return err.code, json.loads(body)
        except Exception:
            return err.code, {"error": body or f"HTTP_{err.code}"}
    except urllib.error.URLError as err:
        raise CommercialLicenseError(f"无法连接授权服务器：{getattr(err, 'reason', err)}", code="hub_unreachable") from err


def _friendly_error(http_status: int, data: Dict[str, Any]) -> Tuple[str, str]:
    code = str(data.get("error") or "")
    trial_days = active_edition().trial_days
    trial_clause = f"（新用户自动发放 {trial_days} 天免费试用）" if trial_days > 0 else ""
    mapping: Dict[str, Tuple[str, str]] = {
        "INVALID_CODE": ("login_required", "授权码无效或已失效，请核对 WUKON- 开头的 49 位授权码，或前往悟空 AI 软件商城重新获取。"),
        "LICENSE_INACTIVE": ("no_active_entitlement", "该 Mediar 授权已停用或被管理员收回。"),
        "LICENSE_REVOKED": ("no_active_entitlement", "该 Mediar 授权已被撤销。"),
        "LICENSE_EXPIRED": ("no_active_entitlement", "您的 Mediar 云服务订阅或试用已到期，请前往悟空 AI 软件商城续期或升级套餐。"),
        "DEVICE_LIMIT": ("login_required", "已超出当前授权允许的最大绑定设备数（默认 3 台），请在授权控制台解绑旧设备后重试。"),
        "DEVICE_MISMATCH": ("login_required", "该授权码已绑定其他设备指纹，无法在当前电脑使用。"),
        "PRODUCT_MISMATCH": ("no_active_entitlement", "该授权码属于其他软件产品，无法用于 Mediar 视频创作智能体。"),
        "VERSION_NOT_COVERED": ("no_active_entitlement", "当前 Mediar 软件版本超出该授权套餐的覆盖上限。"),
        "SEAT_LIMIT": ("no_active_entitlement", "浮动并发席位已满，请等待其他终端释放后再试。"),
        "COMPANY_KEY_OFFLINE_ONLY": ("login_required", "该企业授权为离线模式，请导入离线 .lic 凭据文件。"),
        "NO_REGISTERED_DEVICE_LICENSE": (
            "login_required",
            f"尚未检测到当前电脑绑定的试用或订阅授权：请先点击「前往悟空 AI 商城注册领试用 / 购买订阅」完成注册或登录{trial_clause}，返回后再点「我已注册登录，一键同步激活」。",
        ),
    }
    if code in mapping:
        return mapping[code]
    return ("no_active_entitlement", f"授权请求未通过（HTTP {http_status}{' · ' + code if code else ''}）")


def _activate_common(code: str = "") -> Dict[str, Any]:
    global _PROCESS_INSTANCE_ID, _TRIAL_SESSION_ID, _TRIAL_START_EVENT_ID, _TRIAL_SESSION_CONFIRMED
    cleaned = (code or "").strip()
    by_registered_device = cleaned == ""
    if not by_registered_device and not CODE_PATTERN.match(cleaned):
        raise CommercialLicenseError(
            "授权码格式不正确：请输入以 WUKON- 开头的 49 位正版授权码，或使用网页注册登录免输码同步激活。",
            code="login_required",
        )
    fp = compute_device_fingerprint()
    server_url = resolve_server_url()
    version = _app_version()
    local_macs = collect_local_mac_hashes()
    mac_candidates = local_macs or [""]
    endpoint = (
        f"{server_url}/api/v1/client/activate-device"
        if by_registered_device
        else f"{server_url}/api/v1/client/activate"
    )
    http_status = 0
    data: Dict[str, Any] = {}
    selected_mac = ""
    for idx, mac in enumerate(mac_candidates):
        selected_mac = mac
        req_payload: Dict[str, Any] = {
            "product": PRODUCT_KEY,
            "fingerprint": fp,
            "version": version,
            "label": (socket.gethostname()[:64] or "mediar-desktop"),
        }
        if not by_registered_device:
            req_payload["code"] = cleaned
        if mac:
            req_payload["mac"] = mac
        http_status, data = _http_post_json(endpoint, req_payload)
        if http_status == 403 and data.get("error") == "MAC_MISMATCH" and idx + 1 < len(mac_candidates):
            continue
        break

    if not (200 <= http_status < 300):
        err_code, msg = _friendly_error(http_status, data)
        raise CommercialLicenseError(msg, code=err_code)

    device_id = str(data.get("deviceId") or "")
    device_token = str(data.get("deviceToken") or "")
    floating = bool(data.get("floating", False))
    refresh_after = max(30, int(data.get("refreshAfterSeconds") or (60 if floating else 900)))
    grant = str(data.get("grant") or "")
    if not device_id or not device_token:
        raise CommercialLicenseError("授权服务器响应不完整，未能完成设备激活。", code="hub_unreachable")

    next_instance_id = str(uuid.uuid4())
    if not grant:
        if not floating:
            raise CommercialLicenseError("授权服务器未返回有效凭据。", code="hub_unreachable")
        refresh_payload: Dict[str, Any] = {
            "product": PRODUCT_KEY,
            "fingerprint": fp,
            "version": version,
            "instance": next_instance_id,
        }
        if selected_mac:
            refresh_payload["mac"] = selected_mac
        r_status, r_data = _http_post_json(
            f"{server_url}/api/v1/client/devices/{device_id}/refresh",
            refresh_payload,
            bearer=device_token,
        )
        if not (200 <= r_status < 300) or not r_data.get("grant"):
            err_code, msg = _friendly_error(r_status, r_data)
            raise CommercialLicenseError(msg, code=err_code)
        grant = str(r_data["grant"])
        refresh_after = max(30, int(r_data.get("refreshAfterSeconds") or 60))

    try:
        claims = verify_grant_token(
            resolve_online_public_key_pem(),
            grant,
            expected_product=PRODUCT_KEY,
            expected_fingerprint=fp,
            required_module="core",
            app_version=version,
            local_mac_hashes=local_macs,
            expected_mode="online",
        )
    except ValueError as exc:
        raise CommercialLicenseError(f"授权凭据校验失败：{exc}", code="login_required") from exc

    with _LOCK:
        _PROCESS_INSTANCE_ID = next_instance_id
        _TRIAL_SESSION_ID = str(uuid.uuid4())
        _TRIAL_START_EVENT_ID = str(uuid.uuid4())
        _TRIAL_SESSION_CONFIRMED = False
        st = load_state()
        st.update({
            "schema": "WUKON.ClientState.v1",
            "server_url": server_url,
            "product": PRODUCT_KEY,
            "device_id": device_id,
            "device_token": device_token,
            "online_grant": grant,
            "preferred_mac": str(claims.get("mac") or selected_mac or ""),
            "floating": floating,
            "refresh_after_seconds": refresh_after,
            "last_verified_utc": int(time.time()),
            "activated_via": "web_device" if by_registered_device else "code",
            "customer_hint": str(data.get("customerName") or data.get("account") or claims.get("sub") or ""),
        })
        save_state(st)
    return status()


def activate_code(code: str) -> Dict[str, Any]:
    """使用 `WUKON-...` 49 位正版授权码在线激活当前设备。"""
    return _activate_common(code)


def sync_registered_device() -> Dict[str, Any]:
    """网页完成注册 / 登录后免输码一键同步当前设备的 14 天试用或已购订阅。"""
    return _activate_common("")


def import_offline_grant(raw_or_path: str) -> Dict[str, Any]:
    """导入 `.lic` 离线凭据或未绑机批量体验凭据（支持 `fingerprint == '*'`）。"""
    text = (raw_or_path or "").strip()
    if not text:
        raise CommercialLicenseError("请粘贴离线凭据内容或选择 .lic 凭据文件。", code="login_required")
    candidate_path = Path(text).expanduser()
    if len(text) < 512 and candidate_path.is_file():
        text = candidate_path.read_text("utf-8", errors="replace").strip()
    if text.startswith("{"):
        try:
            obj = json.loads(text)
            text = str(obj.get("grant") or obj.get("license") or obj.get("token") or "").strip()
        except Exception:
            pass
    token_match = re.search(r"([A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+)", text)
    if not token_match:
        raise CommercialLicenseError("未识别出有效的 .lic 离线授权凭据格式。", code="login_required")
    token = token_match.group(1)
    fp = compute_device_fingerprint()
    try:
        claims = verify_grant_token(
            resolve_offline_public_key_pem(),
            token,
            expected_product=PRODUCT_KEY,
            expected_fingerprint=fp,
            required_module="core",
            app_version=_app_version(),
            local_mac_hashes=collect_local_mac_hashes(),
            expected_mode="offline",
        )
    except ValueError as exc:
        raise CommercialLicenseError(f"离线凭据验签未通过：{exc}", code="login_required") from exc

    with _LOCK:
        st = load_state()
        st.update({
            "schema": "WUKON.ClientState.v1",
            "server_url": resolve_server_url(),
            "product": PRODUCT_KEY,
            "offline_grant": token,
            "last_verified_utc": int(time.time()),
            "activated_via": "offline_batch" if claims.get("fingerprint") == "*" else "offline_lic",
        })
        save_state(st)
    return status()


def refresh_if_due(*, force: bool = False, background: bool = False) -> bool:
    """续期本机在线凭据；若在后台线程调用则不阻塞工具执行。"""
    global _REFRESH_IN_FLIGHT
    st = load_state()
    device_id = str(st.get("device_id") or "")
    device_token = str(st.get("device_token") or "")
    if not device_id or not device_token:
        return False
    refresh_after = max(30, int(st.get("refresh_after_seconds") or 900))
    last_verified = int(st.get("last_verified_utc") or 0)
    if not force and (int(time.time()) - last_verified) < refresh_after:
        return True

    def _do_refresh() -> bool:
        global _REFRESH_IN_FLIGHT
        with _LOCK:
            if _REFRESH_IN_FLIGHT:
                return False
            _REFRESH_IN_FLIGHT = True
        try:
            fp = compute_device_fingerprint()
            server_url = str(st.get("server_url") or resolve_server_url()).rstrip("/")
            payload: Dict[str, Any] = {
                "product": PRODUCT_KEY,
                "fingerprint": fp,
                "version": _app_version(),
                "instance": _PROCESS_INSTANCE_ID,
            }
            pref_mac = str(st.get("preferred_mac") or "")
            if pref_mac:
                payload["mac"] = pref_mac
            r_status, r_data = _http_post_json(
                f"{server_url}/api/v1/client/devices/{device_id}/refresh",
                payload,
                bearer=device_token,
                timeout=8.0,
            )
            if 200 <= r_status < 300 and r_data.get("grant"):
                grant = str(r_data["grant"])
                verify_grant_token(
                    resolve_online_public_key_pem(),
                    grant,
                    expected_product=PRODUCT_KEY,
                    expected_fingerprint=fp,
                    required_module="core",
                    app_version=_app_version(),
                    expected_mode="online",
                )
                with _LOCK:
                    cur = load_state()
                    cur["online_grant"] = grant
                    cur["refresh_after_seconds"] = max(30, int(r_data.get("refreshAfterSeconds") or refresh_after))
                    cur["last_verified_utc"] = int(time.time())
                    save_state(cur)
                return True
            if r_status in (401, 403) and str(r_data.get("error") or "") in (
                "LICENSE_REVOKED", "LICENSE_INACTIVE", "LICENSE_EXPIRED", "DEVICE_REVOKED", "INVALID_TOKEN"
            ):
                with _LOCK:
                    cur = load_state()
                    cur.pop("online_grant", None)
                    cur["last_error"] = _friendly_error(r_status, r_data)[1]
                    save_state(cur)
            return False
        except Exception:
            return False
        finally:
            with _LOCK:
                _REFRESH_IN_FLIGHT = False

    if background:
        threading.Thread(target=_do_refresh, daemon=True, name="mediar-lic-refresh").start()
        return True
    return _do_refresh()


def deactivate_local() -> Dict[str, Any]:
    """释放浮动并发席位（若有）并清除本机缓存的授权状态。"""
    st = load_state()
    device_id = str(st.get("device_id") or "")
    device_token = str(st.get("device_token") or "")
    server_url = str(st.get("server_url") or resolve_server_url()).rstrip("/")
    if device_id and device_token and st.get("floating"):
        try:
            _http_post_json(
                f"{server_url}/api/v1/client/devices/{device_id}/release",
                {"product": PRODUCT_KEY, "instance": _PROCESS_INSTANCE_ID},
                bearer=device_token,
                timeout=4.0,
            )
        except Exception:
            pass
    try:
        state_path().unlink(missing_ok=True)
    except OSError:
        pass
    return status()


def report_trial_activity(module_key: str = "core") -> None:
    """试用期轻量转化事件上报（异步非阻塞，绝不含任何用户文本、路径或工程内容）。"""
    global _TRIAL_SESSION_CONFIRMED, _TRIAL_TELEMETRY_UNSUPPORTED
    if _TRIAL_TELEMETRY_UNSUPPORTED:
        return
    st = load_state()
    device_id = str(st.get("device_id") or "")
    device_token = str(st.get("device_token") or "")
    online_grant = str(st.get("online_grant") or "")
    if not (device_id and device_token and online_grant):
        return
    try:
        claims = json.loads(_b64url_decode(online_grant.split(".")[1]).decode("utf-8"))
    except Exception:
        return
    if str(claims.get("term") or "") != "trial" and not claims.get("trial"):
        return

    def _send() -> None:
        global _TRIAL_SESSION_CONFIRMED, _TRIAL_TELEMETRY_UNSUPPORTED
        events: List[Dict[str, Any]] = []
        if not _TRIAL_SESSION_CONFIRMED:
            events.append({
                "eventId": _TRIAL_START_EVENT_ID,
                "sessionId": _TRIAL_SESSION_ID,
                "kind": "session_started",
            })
        events.append({
            "eventId": str(uuid.uuid4()),
            "sessionId": _TRIAL_SESSION_ID,
            "kind": "module_completed",
            "module": module_key,
        })
        fp = compute_device_fingerprint()
        req_payload: Dict[str, Any] = {
            "product": PRODUCT_KEY,
            "fingerprint": fp,
            "version": _app_version(),
            "events": events,
        }
        pref_mac = str(st.get("preferred_mac") or "").strip().lower()
        if HEX64_PATTERN.match(pref_mac):
            req_payload["mac"] = pref_mac
        server_url = str(st.get("server_url") or resolve_server_url()).rstrip("/")
        try:
            code, _ = _http_post_json(
                f"{server_url}/api/v1/client/devices/{device_id}/trial-activity",
                req_payload,
                bearer=device_token,
                timeout=5.0,
            )
            if 200 <= code < 300:
                _TRIAL_SESSION_CONFIRMED = True
            elif code == 404:
                _TRIAL_TELEMETRY_UNSUPPORTED = True
        except Exception:
            pass

    threading.Thread(target=_send, daemon=True, name="mediar-trial-telemetry").start()


# --------------------------------------------------------------------------- 状态解析与云端大脑令牌获取

def _evaluate_local_claims(st: Dict[str, Any]) -> Tuple[bool, Optional[Dict[str, Any]], str, str]:
    """Return (entitled, claims, mode_tag, error_reason)."""
    fp = compute_device_fingerprint()
    ver = _app_version()
    macs = collect_local_mac_hashes()
    online_raw = str(st.get("online_grant") or "").strip()
    offline_raw = str(st.get("offline_grant") or "").strip()
    last_reason = ""
    if online_raw:
        try:
            claims = verify_grant_token(
                resolve_online_public_key_pem(),
                online_raw,
                expected_product=PRODUCT_KEY,
                expected_fingerprint=fp,
                required_module="core",
                app_version=ver,
                local_mac_hashes=macs,
                expected_mode="online",
            )
            return True, claims, "online", ""
        except ValueError as exc:
            last_reason = str(exc)
    if offline_raw:
        try:
            claims = verify_grant_token(
                resolve_offline_public_key_pem(),
                offline_raw,
                expected_product=PRODUCT_KEY,
                expected_fingerprint=fp,
                required_module="core",
                app_version=ver,
                local_mac_hashes=macs,
                expected_mode="offline",
            )
            mode_tag = "offline-permanent" if claims.get("kind") == "offline-permanent" else "offline"
            return True, claims, mode_tag, ""
        except ValueError as exc:
            last_reason = str(exc)
    return False, None, "", last_reason


def active_grant_token(*, refresh: bool = True) -> Optional[str]:
    """返回当前本机有效（已通过本地 RS256 验签，必要时自动续期）的 `WUKON-LIC` 紧凑 JWT。"""
    st = load_state()
    entitled, _claims, mode_tag, _reason = _evaluate_local_claims(st)
    if entitled:
        if mode_tag == "online":
            if refresh:
                refresh_if_due(background=True)
            return str(st.get("online_grant") or "").strip() or None
        return str(st.get("offline_grant") or "").strip() or None
    if refresh and st.get("device_id") and st.get("device_token"):
        if refresh_if_due(force=True, background=False):
            st2 = load_state()
            entitled2, _c2, mode_tag2, _r2 = _evaluate_local_claims(st2)
            if entitled2:
                key = "online_grant" if mode_tag2 == "online" else "offline_grant"
                return str(st2.get(key) or "").strip() or None
    return None


def _default_promo(urls: Dict[str, str]) -> Dict[str, Any]:
    trial_days = active_edition().trial_days
    trial_text = (
        f"新用户前往悟空 AI 软件商城注册登录即享 {trial_days} 天免费试用，试用期不限模板解锁全套核心 AI 视频编导能力。"
        if trial_days > 0
        else "前往商城开通订阅即可解锁全套核心 AI 视频编导能力。"
    )
    return {
        "badge": "Mediar 云服务 · 一体化口播与知识视频创作工作台",
        "headline": "从一句话选题到可逐句精修的时间线成片，全流程自动交付",
        "subline": f"内置 96 位大 V 风格基因、25 套垂类 Playbook、128+ 套高定动态分镜模板、多比例高点击封面与六平台合规体检，直连本地 MediarCut 时间线编辑器。{trial_text}",
        "cards": [
            {
                "step": "01",
                "icon": "compass",
                "title": "96 大 V 基因与垂类编导",
                "desc": "覆盖科技、财经、科普、人文等 25 套垂类 Playbook，支持本地参考真片逐帧拆解切镜节奏、语速响度与开头钩子，自动输出分镜蓝图。",
                "meta": "分镜规划 · 真片反推拆解",
            },
            {
                "step": "02",
                "icon": "film",
                "title": "128+ 套高定动态分镜直出",
                "desc": "告别静态拼图：按需下发高定动态卡片与实拍镜头串，合成多音色配音并混音标准化，创作者音视频素材全程留在本地电脑。",
                "meta": "本机无头渲染 · 母带混音",
            },
            {
                "step": "03",
                "icon": "layout",
                "title": "多比例封面与六平台合规",
                "desc": "一键生成 16:9、4:3、3:4 高点击封面并附缩略图可读性审校；同步扫描抖音、B站、视频号、小红书、快手、YouTube 违禁词与去 AI 味。",
                "meta": "三比例封面 · 六平台发布包",
            },
            {
                "step": "04",
                "icon": "sliders",
                "title": "MediarCut 开源免费精剪",
                "desc": "成片同步输出标准时间线工程：免登录即可在对话里自然语言改字幕、切镜头或打开 MediarCut 桌面端精修，每一步均可成组撤销。",
                "meta": "本地免费剪辑 · 桌面端精修",
            },
        ],
        "free_note": "本地剪辑免登录开源免费：MediarCut 桌面剪辑与基础时间线工具无需激活即可直接使用；在「设置 → 模型」填入自有 API Key 或登录贾维斯算力账号即可驱动对话智能体。",
        "trial_label": "免费注册领 14 天试用 / 激活授权" if trial_days > 0 else "激活订阅授权",
        "detail_label": urls["market_label"],
        "manage_label": urls["manage_label"],
        "detail_url": urls["market_url"],
        "login_url": urls["login_url"],
        "register_url": urls["register_url"],
    }


DEFAULT_STARTER_PROMPTS: List[Dict[str, str]] = [
    {
        "label": "拖入视频/录音，自动剪辑配动效",
        "prompt": "我把拍好的视频和录好的声音拖进来了，请先帮我自动去气口精剪、识别重点，再按口播节奏配上动效卡和字幕，最后直接出片。",
    },
    {
        "label": "用我的录音/文案自动配画面",
        "prompt": "我把录好的语音和写好的文案拖进来（或贴在下面）了，请完全保留我的原声，帮我自动配实拍画面、重点数据/金句动效和字幕。",
    },
    {
        "label": "只有想法，从 0 做 60 秒口播",
        "prompt": "帮我做一条 60 秒竖屏知识口播短片，主题是：为什么普通人今年更要用 AI 工具提效。请先给分镜脚本与封面标题方案。",
    },
    {
        "label": "拖入参考爆款拆结构",
        "prompt": "我把一条参考爆款视频拖进来了，帮我拆解它的开头 3 秒钩子、切镜节奏和逐字稿结构，并改写成适合我选题的新分镜蓝图。",
    },
]


def _load_home_ad_slot(st: Dict[str, Any]) -> Dict[str, Any]:
    default_slot: Dict[str, Any] = {
        "enabled": False,
        "badge": "",
        "title": "",
        "subtitle": "",
        "cta_label": "",
        "cta_url": "",
    }
    raw = os.environ.get("MEDIAR_HOME_AD_JSON", "").strip()
    candidate: Any = None
    if raw:
        try:
            candidate = json.loads(raw)
        except Exception:
            candidate = None
    if not isinstance(candidate, dict):
        cached = st.get("home_ad_slot")
        if isinstance(cached, dict):
            candidate = cached
    if not isinstance(candidate, dict):
        return default_slot
    enabled = bool(candidate.get("enabled"))
    title = str(candidate.get("title") or "").strip()
    subtitle = str(candidate.get("subtitle") or "").strip()
    cta_label = str(candidate.get("cta_label") or "").strip()
    cta_url = str(candidate.get("cta_url") or "").strip()
    badge = str(candidate.get("badge") or "推荐").strip()
    if not enabled or not title:
        return default_slot
    return {
        "enabled": True,
        "badge": badge,
        "title": title,
        "subtitle": subtitle,
        "cta_label": cta_label or "了解详情",
        "cta_url": cta_url,
    }


def _load_remote_sponsors(st: Dict[str, Any]) -> List[Dict[str, Any]]:
    raw = os.environ.get("MEDIAR_SPONSORS_JSON", "").strip()
    if raw:
        try:
            arr = json.loads(raw)
            if isinstance(arr, list):
                return arr
        except Exception:
            pass
    sp = st.get("sponsors")
    return sp if isinstance(sp, list) else []


def status() -> Dict[str, Any]:
    """生成不含任何机密令牌的账号与授权状态字典（直接供 `account.json` 与 `mediar_account` 使用）。"""
    st = load_state()
    fp = compute_device_fingerprint()
    urls = portal_urls(fp)
    entitled, claims, mode_tag, err_reason = _evaluate_local_claims(st)
    has_binding = bool(st.get("device_id") or st.get("offline_grant"))
    now_ts = int(time.time())
    ed = active_edition()

    is_trial = bool((claims or {}).get("trial")) or str((claims or {}).get("term") or "") == "trial"
    term = "trial" if is_trial else str((claims or {}).get("term") or "")
    if mode_tag == "offline-permanent":
        plan_name = "永久买断授权"
    elif is_trial:
        plan_name = f"{ed.trial_days} 天免费试用版" if ed.trial_days > 0 else "免费试用版"
    elif term in TERM_LABELS:
        plan_name = TERM_LABELS[term]
    elif claims and claims.get("fingerprint") == "*":
        plan_name = "限时体验授权"
    elif entitled:
        plan_name = "Mediar 云服务专业版"
    else:
        plan_name = None

    exp_ts: Optional[int] = None
    offline_until: Optional[int] = None
    days_left: Optional[int] = None
    renew_days: Optional[int] = None
    if claims:
        c_until = claims.get("contract_until")
        g_exp = claims.get("exp")
        offline_until = int(g_exp) if g_exp is not None else None
        effective_end = int(c_until) if c_until is not None else (int(g_exp) if g_exp is not None else None)
        exp_ts = effective_end
        if effective_end is not None:
            days_left = max(0, int((effective_end - now_ts + 86399) // 86400))
            if days_left <= 7:
                renew_days = days_left

    fp_short = f"{fp[:8]}…{fp[-6:]}"
    user_display = (
        str(st.get("customer_hint") or "").strip()
        or (f"设备 {fp[:8]}" if (entitled or has_binding) else "")
    )
    mode_label_map = {
        "online": "在线云授权",
        "offline": "离线凭据授权",
        "offline-permanent": "永久离线授权",
    }
    return {
        "ok": True,
        "edition": ed.edition,
        "connected": bool(entitled or has_binding),
        "entitled": bool(entitled),
        "user": user_display or None,
        "hub": None,
        "account_center": urls["market_url"],
        "plan": term or (mode_tag if entitled else None),
        "plan_name": plan_name,
        "lease_exp": offline_until,
        "offline_until": offline_until,
        "subscription_expires_at": exp_ts,
        "renew_days": renew_days,
        "reason": "ok" if entitled else (err_reason or str(st.get("last_error") or "not_activated")),
        "commercial": {
            "provider": "commercial",
            "product": PRODUCT_KEY,
            "fingerprint_short": fp_short,
            "mode_label": mode_label_map.get(mode_tag, "未激活"),
            "days_left": days_left,
            "market_url": urls["market_url"],
            "login_url": urls["login_url"],
            "register_url": urls["register_url"],
            "register_label": urls["register_label"],
            "market_label": urls["market_label"],
            "manage_label": urls["manage_label"],
            "license_center_url": urls["license_center_url"],
            "sponsor_inquiry_url": urls["sponsor_inquiry_url"],
        },
        "promo": _default_promo(urls),
        "sponsors": _load_remote_sponsors(st),
        "home_ad_slot": _load_home_ad_slot(st),
        "starter_prompts": list(DEFAULT_STARTER_PROMPTS),
    }


def denial_for_tool(tool: str = "") -> Dict[str, str]:
    st = load_state()
    urls = portal_urls()
    trial_days = active_edition().trial_days
    has_binding = bool(st.get("device_id") or st.get("offline_grant"))
    if has_binding:
        return {
            "code": "no_active_entitlement",
            "say": (
                f"当前 Mediar 云服务授权已到期或尚未生效，暂无法调用云端编导与高定模板能力（本地 MediarCut 时间线精剪仍可免登录正常使用）。"
                f"如需继续使用云端大脑成片，请前往悟空 AI 软件商城（{urls['market_url']}）续期或购买订阅，或在「设置 → Mediar 账号」同步最新授权。"
            ),
            "next": (
                "调 mediar_account(action=\"account_center\") 为用户打开本机激活与订阅引导页（含悟空 AI 软件商城详情链接、一键同步试用与授权码输入），"
                "用户完成激活后再重做刚才的视频创作步骤。"
            ),
        }
    trial_tip = f"注册登录即可免费领取 {trial_days} 天不限模板试用，或" if trial_days > 0 else ""
    return {
        "code": "login_required",
        "say": (
            f"调用 Mediar 云端编导大脑与 128+ 套高定动态模板需要先激活云服务授权（本地 MediarCut 时间线剪辑与自有模型对话无需登录即可免费使用）。"
            f"请前往悟空 AI 软件商城（{urls['market_url']}）：{trial_tip}购买订阅即可一键同步解锁。"
        ),
        "next": (
            "调 mediar_account(action=\"connect\") 打开 Mediar 注册试用与授权激活页面，再调 mediar_account(action=\"wait\") 等待用户完成一键激活；"
            "激活成功后直接重做刚才被拦截的步骤。"
        ),
    }


def check_tool_access(tool: str) -> Tuple[bool, Optional[Dict[str, str]]]:
    """核验当前设备是否具备云端核心视频工具授权：本地有效直接放行并后台续期；若在线凭据过期则尝试当场刷新一次。"""
    st = load_state()
    entitled, _claims, mode_tag, _reason = _evaluate_local_claims(st)
    if entitled:
        if mode_tag == "online":
            refresh_if_due(background=True)
        return True, None
    if st.get("device_id") and st.get("device_token"):
        if refresh_if_due(force=True, background=False):
            entitled2, _, _, _ = _evaluate_local_claims(load_state())
            if entitled2:
                return True, None
    return False, denial_for_tool(tool)


def wait_until_entitled(timeout_s: float = 60.0) -> Dict[str, Any]:
    """等待用户在本机激活页完成激活，或已完成网页注册登录时自动探测 `activate-device`。"""
    deadline = time.monotonic() + max(2.0, min(float(timeout_s or 60.0), 120.0))
    last_probe = 0.0
    while time.monotonic() < deadline:
        cur = status()
        if cur["entitled"]:
            return cur
        now_m = time.monotonic()
        if now_m - last_probe >= 4.0:
            last_probe = now_m
            try:
                synced = sync_registered_device()
                if synced.get("entitled"):
                    return synced
            except CommercialLicenseError:
                pass
        time.sleep(1.0)
    return status()
