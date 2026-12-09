"""本机认哪些验签公钥：按 kid 认多把，Hub 换钥不用发新客户端（开发文档 B-5，Hub 那一半在 hub/keys.py）。

记在 MEDIAR_HOME/auth/lease_keys.json：{"hub", "anchor", "keys": {kid: {"public_key_pem", "not_after"}}, "updated_at"}。

Hub 的 /v1/public-keys 给一份公钥列表（mediar.keyset/1）：payload 是 {alg, keys: [{kid, public_key_pem, not_after}]}，
signatures 是 Hub 手上每把钥（和可选的离线根钥）对 payload 的签名。收不收这份列表：
  - 被「锚」签过就收。锚是根公钥（发行版 _build.ROOT_PUBLIC_KEY_PEM，开发时 MEDIAR_ROOT_PUBLIC_KEY_PEM / _PATH）
    和写死的租约公钥（发行版 _build.LEASE_PUBLIC_KEY_PEM，开发时 MEDIAR_LEASE_PUBLIC_KEY_PEM / _PATH）。
  - 被本机已经认的某把钥签过就收：旧钥给新钥背书。过了 not_after 的旧钥不再用来验租约，但还能背书（只证明是同一个 Hub）。
  - 有锚时（发行版一定有）以上都不满足就拒绝。没有锚（开发版）时：本机还没认过任何钥（第一次登录）就首次信任，
    列表要被它自己列出的某把钥签过；认过而对不上，就当成换了 Hub，拒绝，除非明确接受（--trust-new-key）。
本机记下的钥带着收下时的锚，锚变了（比如开发时新设了写死的公钥）就不算数。
B-5 之前登录时存的 lease_public_key.pem 第一次用到时搬进这里（首次信任的那一把）。
"""
from __future__ import annotations

import hashlib
import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from studio import _build
from studio.auth import ed25519
from studio.auth.entitlement import _b64u_decode, _canonical_payload, auth_dir, saved_public_key_path
from studio.auth.private_file import write_private

KEYSET_SCHEMA = "mediar.keyset/1"


class KeyTrustError(Exception):
    """code：anchored 和锚对不上；no_anchor 发行版里没有锚；changed 和本机认的对不上（开发版，可以明确接受）；
    malformed 列表格式不对；network 连不上 Hub。"""

    def __init__(self, message: str, code: str):
        super().__init__(message)
        self.code = code


def kid_of(public_key_pem: str) -> Optional[str]:
    """kid = 裸公钥 sha256 的前 16 位十六进制（和 hub/keys.py 一样）。"""
    raw = ed25519.public_key_from_pem(public_key_pem)
    return hashlib.sha256(raw).hexdigest()[:16] if raw else None


def keyring_path() -> Path:
    return auth_dir() / "lease_keys.json"


def _env_pem(name: str) -> str:
    pem = os.environ.get(name, "").strip()
    path = os.environ.get(name.replace("_PEM", "_PATH"), "").strip()
    if not pem and path and Path(path).is_file():
        pem = Path(path).read_text(encoding="utf-8").strip()
    return pem


def anchors() -> Tuple[List[str], List[str]]:
    """（根公钥，写死的租约公钥）。发行版只看 _build，开发时只看环境变量。"""
    if _build.RELEASE:
        roots = [str(getattr(_build, "ROOT_PUBLIC_KEY_PEM", "") or "").strip()]
        pinned = [str(_build.LEASE_PUBLIC_KEY_PEM or "").strip()]
    else:
        roots, pinned = [_env_pem("MEDIAR_ROOT_PUBLIC_KEY_PEM")], [_env_pem("MEDIAR_LEASE_PUBLIC_KEY_PEM")]
    return [p for p in roots if p], [p for p in pinned if p]


def anchor_id() -> str:
    roots, pinned = anchors()
    kids = sorted(f"r:{kid_of(p)}" for p in roots) + sorted(f"p:{kid_of(p)}" for p in pinned)
    return ",".join(kids) if kids else "tofu"


def _write_ring(doc: Dict[str, Any]) -> None:
    write_private(keyring_path(), json.dumps(doc, ensure_ascii=False, indent=1) + "\n")


def load_keyring() -> Dict[str, Any]:
    p = keyring_path()
    if p.is_file():
        try:
            doc = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(doc, dict) and isinstance(doc.get("keys"), dict):
                return doc
        except (OSError, ValueError):
            pass
        return {"hub": "", "anchor": "", "keys": {}}
    legacy = saved_public_key_path()
    if legacy.is_file():   # B-5 之前登录时存的那一把：当成首次信任的钥搬过来
        pem = legacy.read_text(encoding="utf-8").strip()
        kid = kid_of(pem)
        if kid:
            from studio.auth.session import load_session
            doc = {"hub": str((load_session() or {}).get("hub") or ""), "anchor": "tofu",
                   "keys": {kid: {"public_key_pem": pem + "\n", "not_after": None}}, "updated_at": int(time.time()), "migrated": True}
            _write_ring(doc)
            try:
                legacy.unlink()
            except OSError:
                pass
            return doc
    return {"hub": "", "anchor": "", "keys": {}}


def _ring_keys(include_expired: bool, now: Optional[float] = None) -> Dict[str, str]:
    ring = load_keyring()
    if ring.get("anchor") != anchor_id():
        return {}
    now = float(now if now is not None else time.time())
    out = {}
    for kid, k in (ring.get("keys") or {}).items():
        na = (k or {}).get("not_after")
        if include_expired or not na or float(na) > now:
            out[kid] = str(k.get("public_key_pem") or "")
    return out


def trusted_keys(now: Optional[float] = None) -> Dict[str, str]:
    """现在能用来验租约的公钥 {kid: PEM}：写死的那把 + 本机按同一个锚收下、还没过 not_after 的。"""
    _, pinned = anchors()
    out = {kid_of(p): p for p in pinned if kid_of(p)}
    out.update(_ring_keys(False, now))
    return out


def candidates(lease_doc: Dict[str, Any]) -> List[str]:
    """验这张租约该试哪些公钥：带 kid 的只试那一把（本机不认就是空的）；B-5 之前的租约没有 kid，挨个试。"""
    keys = trusted_keys()
    kid = str(lease_doc.get("kid") or "")
    if kid:
        return [keys[kid]] if kid in keys else []
    return list(keys.values())


def _parse(doc: Any) -> Tuple[Dict[str, Any], bytes, List[Dict[str, Any]]]:
    if not isinstance(doc, dict) or doc.get("schema") != KEYSET_SCHEMA or not isinstance(doc.get("payload"), dict):
        raise KeyTrustError("Hub 给的公钥列表格式不对", "malformed")
    payload = doc["payload"]
    keys = payload.get("keys")
    if payload.get("alg") != "Ed25519" or not isinstance(keys, list) or not keys:
        raise KeyTrustError("Hub 给的公钥列表是空的或算法不对", "malformed")
    for k in keys:
        if not isinstance(k, dict) or not k.get("kid") or kid_of(str(k.get("public_key_pem") or "")) != k["kid"]:
            raise KeyTrustError("Hub 给的公钥列表里有一把的编号和公钥对不上", "malformed")
    sigs = [s for s in (doc.get("signatures") or []) if isinstance(s, dict) and s.get("kid") and s.get("signature")]
    return payload, _canonical_payload(payload), sigs


def _signed_by(msg: bytes, sigs: List[Dict[str, Any]], keys: Dict[str, str]) -> bool:
    for s in sigs:
        pem = keys.get(str(s["kid"]))
        if not pem:
            continue
        try:
            raw = _b64u_decode(str(s["signature"]))
        except Exception:   # noqa: BLE001  编码坏了的签名就是没签
            continue
        if ed25519.verify_pem(pem, msg, raw):
            return True
    return False


def accept_keyset(hub: str, doc: Any, *, trust_new: bool = False) -> List[str]:
    """按上面的规则决定收不收 Hub 给的公钥列表；收下就整份换掉本机记的（返回 kid）。不收抛 KeyTrustError，本机记录不动。"""
    payload, msg, sigs = _parse(doc)
    roots, pinned = anchors()
    anchor_keys = {kid_of(p): p for p in [*roots, *pinned] if kid_of(p)}
    endorsers = {**_ring_keys(True), **anchor_keys}
    if not _signed_by(msg, sigs, endorsers):
        if _build.RELEASE and not anchor_keys:
            raise KeyTrustError("这个安装包里没有验签公钥，登录不了：安装包有问题，请重新下载。", "no_anchor")
        if anchor_keys:
            where = "安装包里的" if _build.RELEASE else "本机写死的（MEDIAR_ROOT_PUBLIC_KEY_PEM / MEDIAR_LEASE_PUBLIC_KEY_PEM 或对应的 _PATH）"
            raise KeyTrustError(f"Hub 的验签公钥和{where}对不上：拒绝。确认 Hub 地址没写错。", "anchored")
        if _ring_keys(True) and not trust_new:
            raise KeyTrustError(f"Hub 的验签公钥和上次登录时存下的（{keyring_path()}）不一样：拒绝。确认是换了 Hub 再明确接受新公钥。",
                                "changed")
        own = {k["kid"]: k["public_key_pem"] for k in payload["keys"]}
        if not _signed_by(msg, sigs, own):
            raise KeyTrustError("Hub 给的公钥列表没有被它自己列出的任何一把钥签过", "malformed")
    keys = {k["kid"]: {"public_key_pem": k["public_key_pem"], "not_after": k.get("not_after")} for k in payload["keys"]}
    _write_ring({"hub": hub.rstrip("/"), "anchor": anchor_id(), "keys": keys, "active_kid": doc.get("active_kid"),
                 "updated_at": int(time.time())})
    return sorted(keys)


def fetch_keyset(hub: str, timeout: float = 15.0) -> Dict[str, Any]:
    req = urllib.request.Request(f"{hub.rstrip('/')}/v1/public-keys", headers={"User-Agent": "mediar-studio/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        raise KeyTrustError(f"Hub 没给公钥列表（HTTP {e.code}）", "malformed") from e
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise KeyTrustError(f"连不上 Hub {hub} 取公钥列表：{e}", "network") from e
    return body.get("keyset") if isinstance(body, dict) else None


def refresh_from_hub(hub: str, *, trust_new: bool = False) -> List[str]:
    """从 Hub 重新拉一次公钥列表，按规则收下。"""
    return accept_keyset(hub, fetch_keyset(hub), trust_new=trust_new)
