"""只做验签的纯 Python Ed25519（RFC 8032 第 5.1.7 节），不依赖 openssl 命令和第三方包。

租约在用户机器上验：Windows 默认没有 openssl，macOS 自带的是 LibreSSL，所以验签不能靠系统命令。
签名只在 Hub 上做，仍然用 openssl（`sign_lease_ed25519`）。一次验签几十毫秒，调用方按租约文件缓存结果。
"""
from __future__ import annotations

import base64
import hashlib
from typing import Optional, Tuple

_P = 2**255 - 19
_L = 2**252 + 27742317777372353535851937790883648493
_D = -121665 * pow(121666, _P - 2, _P) % _P
_SQRT_M1 = pow(2, (_P - 1) // 4, _P)
_SPKI_PREFIX = bytes.fromhex("302a300506032b6570032100")   # Ed25519 公钥的 DER 头，后面是 32 字节裸公钥

Point = Tuple[int, int, int, int]   # 扩展坐标 (X, Y, Z, T)，x = X/Z，y = Y/Z，x*y = T/Z


def _add(a: Point, b: Point) -> Point:
    A = (a[1] - a[0]) * (b[1] - b[0]) % _P
    B = (a[1] + a[0]) * (b[1] + b[0]) % _P
    C = 2 * a[3] * b[3] * _D % _P
    Dd = 2 * a[2] * b[2] % _P
    E, F, G, H = B - A, Dd - C, Dd + C, B + A
    return (E * F % _P, G * H % _P, F * G % _P, E * H % _P)


def _mul(s: int, pt: Point) -> Point:
    q: Point = (0, 1, 1, 0)
    while s > 0:
        if s & 1:
            q = _add(q, pt)
        pt = _add(pt, pt)
        s >>= 1
    return q


def _equal(a: Point, b: Point) -> bool:
    return (a[0] * b[2] - b[0] * a[2]) % _P == 0 and (a[1] * b[2] - b[1] * a[2]) % _P == 0


def _recover_x(y: int, sign: int) -> Optional[int]:
    if y >= _P:
        return None
    x2 = (y * y - 1) * pow(_D * y * y + 1, _P - 2, _P) % _P
    if x2 == 0:
        return None if sign else 0
    x = pow(x2, (_P + 3) // 8, _P)
    if (x * x - x2) % _P != 0:
        x = x * _SQRT_M1 % _P
    if (x * x - x2) % _P != 0:
        return None
    if (x & 1) != sign:
        x = _P - x
    return x


def _decompress(raw: bytes) -> Optional[Point]:
    if len(raw) != 32:
        return None
    y = int.from_bytes(raw, "little")
    sign = y >> 255
    y &= (1 << 255) - 1
    x = _recover_x(y, sign)
    if x is None:
        return None
    return (x, y, 1, x * y % _P)


_GY = 4 * pow(5, _P - 2, _P) % _P
_G: Point = (_recover_x(_GY, 0), _GY, 1, _recover_x(_GY, 0) * _GY % _P)   # type: ignore[assignment,operator]


def verify(public_key: bytes, message: bytes, signature: bytes) -> bool:
    """public_key 32 字节裸公钥，signature 64 字节。格式不对、点不在曲线上、S 不规范都返回 False，不抛异常。"""
    if len(public_key) != 32 or len(signature) != 64:
        return False
    a = _decompress(public_key)
    r = _decompress(signature[:32])
    if a is None or r is None:
        return False
    s = int.from_bytes(signature[32:], "little")
    if s >= _L:
        return False
    h = int.from_bytes(hashlib.sha512(signature[:32] + public_key + message).digest(), "little") % _L
    return _equal(_mul(s, _G), _add(r, _mul(h, a)))


def public_key_from_pem(pem: str) -> Optional[bytes]:
    """从 `-----BEGIN PUBLIC KEY-----` 的 PEM 里取 32 字节裸公钥；不是 Ed25519 公钥返回 None。"""
    body = "".join(ln.strip() for ln in str(pem or "").splitlines() if ln.strip() and not ln.startswith("-----"))
    try:
        der = base64.b64decode(body, validate=True)
    except Exception:
        return None
    if len(der) != 44 or not der.startswith(_SPKI_PREFIX):
        return None
    return der[12:]


def verify_pem(public_key_pem: str, message: bytes, signature: bytes) -> bool:
    raw = public_key_from_pem(public_key_pem)
    return bool(raw) and verify(raw, message, signature)
