"""`mediar update`：形态 2 的自更新（开发文档 C-6）。形态 1 由桌面壳自己更新（S-10），不走这条。

下载站上放一份版本清单 `releases.json`（`packaging/build.py releases` 生成）：
    {"schema": "mediar.releases/1",
     "payload": {"channel", "published_at", "core": {"version", "notes", "platforms": {<平台>: {"url", "sha256", "size"}}}},
     "signatures": [{"kid", "signature"}]}
签名是离线根钥对 payload 的 Ed25519 签名（和 Hub 公钥列表一样的规范 JSON，studio/auth/keys.py）。认哪些钥：发行版只认
包里的 `_build.ROOT_PUBLIC_KEY_PEM` / `LEASE_PUBLIC_KEY_PEM`，开发时只认环境变量 `MEDIAR_ROOT_PUBLIC_KEY_PEM` /
`MEDIAR_LEASE_PUBLIC_KEY_PEM`（或 `_PATH`）。一个都没有就不更新，没签或签不对也不更新。

清单地址：`--feed`（地址或本机文件）→ 开发时的 `MEDIAR_UPDATE_URL` → 包里的 `_build.UPDATE_URL`。只收 https（本机回环
地址可以 http）。比本机当前的 core 新才装：经 `studio/installer.py` 下载（断了接着下）、核对 sha256、解到
`MEDIAR_HOME/runtime/core/<新版本>/`、原子换 `current.json`；旧版本留着，`mediar runtime use core <旧版本>` 回退，
`mediar runtime prune` 删。客户端配置里写的是固定入口 `runtime/core/mediar.py`（studio/components.py 生成），
所以 Claude Code、Cursor、Codex 重开以后就是新版本，不用改配置；贾维斯的接入包本来就按 current.json 找。

撤回和最低版本（payload.core 里可选的两项，同一份签名管着）：
    "revoked": [{"version": "0.3.0", "reason": "改数字卡会丢字"}, …]   发出去有大问题的版本
    "min_version": "0.2.5"                                             比它旧的都要更新
本机的版本在撤回名单里或低于最低版本时，`check()` 的 `required` 不是 None：MCP 的 mediar_runtime(status) 让 agent 当场
告诉创作者、每次会话第一个工具结果里带一次 `update_required`，`mediar update --check` 和 `mediar doctor` 也报。只提醒、
不拦工具（拦了离线的人就什么都做不了）。还是只升不降：撤回最新的那个版本时要同时发一个更高的版本（内容可以是旧的），
所以撤回名单里只能是比这次发的旧的版本，最低版本也不能比这次发的新（`packaging/build.py releases` 和这里都核）。
"""
from __future__ import annotations

import copy
import json
import re
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from studio import _build, components as C, installer as INST
from studio.auth.entitlement import _canonical_payload
from studio.auth.keys import _signed_by, anchors, kid_of

FEED_SCHEMA = "mediar.releases/1"
MAX_FEED_BYTES = 1 << 20
ROOT = Path(__file__).resolve().parents[1]


class UpdateError(Exception):
    """code：no_feed 不知道清单地址；network 拿不到清单；malformed 清单格式不对；no_anchor 本机没有认的钥；
    bad_signature 签名对不上；no_platform 这个平台没有包；install 下载或安装失败。"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def version_key(v: str) -> Tuple[int, ...]:
    """「0.10.2」→ (0, 10, 2)。只比数字段，「0.2.0-rc1」当 (0, 2, 0, 1)。"""
    return tuple(int(x) for x in re.findall(r"\d+", str(v or "")))


def feed_url(override: Optional[str] = None) -> str:
    import os
    if override:
        return override
    if not _build.RELEASE and os.environ.get("MEDIAR_UPDATE_URL"):
        return os.environ["MEDIAR_UPDATE_URL"].strip()
    url = str(getattr(_build, "UPDATE_URL", "") or "").strip()
    if not url:
        raise UpdateError("no_feed", "不知道去哪查新版本：这是开发版，设 MEDIAR_UPDATE_URL 或用 --feed <releases.json 的地址或文件>。")
    return url


def fetch_feed(url: str, timeout: float = 30) -> Dict[str, Any]:
    p = Path(url[7:] if url.startswith("file://") else url)
    if url.startswith("file://") or ("://" not in url and p.is_file()):
        try:
            raw = p.read_bytes()[:MAX_FEED_BYTES + 1]
        except OSError as e:
            raise UpdateError("network", f"读不了版本清单 {p}：{e}") from e
    else:
        if not INST._url_ok(url):
            raise UpdateError("network", f"版本清单只从 https 地址取：{url}")
        try:
            with INST._opener().open(urllib.request.Request(url, headers={"User-Agent": "mediar-update"}), timeout=timeout) as r:
                raw = r.read(MAX_FEED_BYTES + 1)
        except Exception as e:   # noqa: BLE001  网络错误五花八门，统一成「拿不到」
            raise UpdateError("network", f"拿不到版本清单（{urllib.parse.urlsplit(url).netloc}）：{e}。连不上外网时可以在别处下好 releases.json 用 --feed <文件>。") from e
    if len(raw) > MAX_FEED_BYTES:
        raise UpdateError("malformed", "版本清单太大，不像是真的")
    try:
        return json.loads(raw.decode("utf-8"))
    except ValueError as e:
        raise UpdateError("malformed", f"版本清单不是 JSON：{e}") from e


def verify_feed(doc: Any) -> Dict[str, Any]:
    """验过签名的 payload。"""
    if not isinstance(doc, dict) or doc.get("schema") != FEED_SCHEMA or not isinstance(doc.get("payload"), dict):
        raise UpdateError("malformed", f"版本清单格式不对（要 {FEED_SCHEMA}）")
    roots, pinned = anchors()
    keys = {kid_of(p): p for p in roots + pinned if kid_of(p)}
    if not keys:
        raise UpdateError("no_anchor", "本机没有认的签名公钥，没法确认新版本是真的，不更新。"
                                       + ("" if _build.RELEASE else "开发时设 MEDIAR_ROOT_PUBLIC_KEY_PEM（或 _PATH）。"))
    sigs = [s for s in (doc.get("signatures") or []) if isinstance(s, dict) and s.get("kid") and s.get("signature")]
    if not _signed_by(_canonical_payload(doc["payload"]), sigs, keys):
        raise UpdateError("bad_signature", "版本清单的签名对不上本机认的公钥，可能被改过或不是 mediar 发的，不更新。")
    core = doc["payload"].get("core")
    if not isinstance(core, dict) or not core.get("version") or not isinstance(core.get("platforms"), dict):
        raise UpdateError("malformed", "版本清单里没有 core 的版本")
    problem = policy_problem(core)
    if problem:
        raise UpdateError("malformed", problem)
    return doc["payload"]


def revocations(core: Dict[str, Any]) -> Dict[str, str]:
    """{撤回的版本: 原因}；名单里写字符串（只有版本）或 {version, reason} 都认。"""
    out: Dict[str, str] = {}
    for r in core.get("revoked") or []:
        if isinstance(r, str) and r.strip():
            out[r.strip()] = ""
        elif isinstance(r, dict) and str(r.get("version") or "").strip():
            out[str(r["version"]).strip()] = str(r.get("reason") or "").strip()
    return out


def policy_problem(core: Dict[str, Any]) -> Optional[str]:
    """撤回名单、最低版本和这次发的版本对不上时说哪里不对（只升不降：撤回的、最低的都不能比这次发的新）。"""
    latest = str(core.get("version") or "")
    revoked = core.get("revoked")
    if revoked is not None and not isinstance(revoked, list):
        return "版本清单里的 revoked 要是列表"
    for v in revocations(core):
        if version_key(v) >= version_key(latest):
            return f"撤回名单里有 {v}，不比这次发的 {latest} 旧：撤回最新的版本时要同时发一个更高的版本"
    mv = core.get("min_version")
    if mv is not None and (not isinstance(mv, str) or not version_key(mv)):
        return "版本清单里的 min_version 要是版本号"
    if mv and version_key(mv) > version_key(latest):
        return f"最低版本 {mv} 比这次发的 {latest} 还新"
    return None


def required_update(cur: Optional[str], min_version: Optional[str], revoked: Dict[str, str]) -> Optional[Dict[str, Any]]:
    """本机的版本要不要赶紧更新：在撤回名单里（why=revoked）或低于最低版本（why=below_min）。text 是给创作者说的。"""
    if not cur:
        return None
    hit = next((v for v in revoked if version_key(v) == version_key(cur)), None)
    if hit is not None:
        reason = revoked[hit]
        return {"why": "revoked", "reason": reason,
                "text": f"本机的 mediar {cur} 已经撤回" + (f"（{reason}）" if reason else "（发出去以后发现有问题）")}
    if min_version and version_key(cur) < version_key(min_version):
        return {"why": "below_min", "min_version": min_version, "text": f"本机的 mediar {cur} 太旧，最低要 {min_version}"}
    return None


def current_version() -> Optional[str]:
    cur = C.current("core")
    return str(cur["version"]) if cur else None


def running_from_checkout() -> bool:
    """跑着的这份代码是开发目录（不是安装包解出来的）。"""
    return not (ROOT / "MEDIAR_CORE.json").is_file()


def check(feed: Optional[str] = None, timeout: float = 30) -> Dict[str, Any]:
    """{current, latest, available, notes, published_at, channel, spec, feed}；available 是有比本机新的、这个平台有包。"""
    url = feed_url(feed)
    payload = verify_feed(fetch_feed(url, timeout=timeout))
    core = payload["core"]
    plat = C.platform_key()
    spec = core["platforms"].get(plat or "")
    if not isinstance(spec, dict) or not spec.get("url") or not spec.get("sha256"):
        raise UpdateError("no_platform", f"新版本 {core['version']} 没有 {plat or '这个平台'} 的包。")
    cur = current_version()
    revoked = revocations(core)
    return {"current": cur, "latest": str(core["version"]), "notes": str(core.get("notes") or ""),
            "published_at": payload.get("published_at"), "channel": payload.get("channel"),
            "available": cur is None or version_key(core["version"]) > version_key(cur), "spec": spec, "feed": url,
            "min_version": core.get("min_version") or None, "revoked": revoked,
            "required": required_update(cur, core.get("min_version"), revoked)}


def manifest_for(version: str, spec: Dict[str, Any]) -> Dict[str, Any]:
    """本机的组件清单，core 换成新版本的地址和校验值（解法、入口还是清单里的）。"""
    doc = copy.deepcopy(C.load_manifest())
    core = C.get("core", doc)
    plat = C.platform_key() or ""
    core["version"] = version
    core.pop("pending", None)
    base = core.setdefault("platforms", {}).get(plat) or {}
    base.update({"url": spec["url"], "sha256": spec["sha256"], "size": spec.get("size")})
    base.pop("pending", None)
    core["platforms"] = {plat: base}   # 只装这个平台；别的平台在这份临时清单里用不着
    problems = [p for p in C.validate(doc) if "core" in p]
    if problems:
        raise UpdateError("malformed", "新版本的地址或校验值不对：" + "；".join(problems))
    return doc


def apply(info: Dict[str, Any], progress: Optional[INST.Progress] = None) -> Dict[str, Any]:
    try:
        return INST.install("core", doc=manifest_for(info["latest"], info["spec"]), progress=progress)
    except INST.InstallError as e:
        raise UpdateError("install", str(e)) from e


def other_versions() -> List[str]:
    cur = current_version()
    return [v for v in INST.installed_versions("core") if v != cur]


# ---- 给 MCP 的 mediar_runtime(action="status") 用：查过的结果记 12 小时，查不成记 1 小时，不每次都去下载站 ----
CHECK_TTL_S = 12 * 3600
CHECK_FAIL_TTL_S = 3600
CHECK_TIMEOUT_S = 5


def _check_cache() -> Path:
    return C.runtime_home() / "core" / "update-check.json"


def remember(info: Optional[Dict[str, Any]] = None, error: Optional[UpdateError] = None, feed: str = "") -> Dict[str, Any]:
    """记下这次查的结果（只记最新版本号和说明，「有没有新的」读的时候按本机当前版本现算）。写不进去就算了，下次再查。"""
    rec: Dict[str, Any] = {"at": time.time(), "feed": (info or {}).get("feed") or feed}
    if info:
        rec.update({k: info.get(k) for k in ("latest", "notes", "published_at", "min_version", "revoked")})
    else:
        rec.update({"error": getattr(error, "code", "network"), "message": str(error or "")[:300]})
    p = _check_cache()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(f".{p.name}.tmp")
        tmp.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
        tmp.replace(p)
    except OSError:
        pass
    return rec


def _summary(rec: Dict[str, Any]) -> Dict[str, Any]:
    cur = current_version()
    out: Dict[str, Any] = {"current": cur, "checked_at": rec.get("at"), "from_checkout": running_from_checkout()}
    if rec.get("error"):
        return out | {"available": False, "error": rec["error"], "message": rec.get("message") or ""}
    latest = str(rec.get("latest") or "")
    revoked = rec.get("revoked") if isinstance(rec.get("revoked"), dict) else {}
    return out | {"latest": latest, "notes": str(rec.get("notes") or ""), "published_at": rec.get("published_at"),
                  "available": bool(latest) and (cur is None or version_key(latest) > version_key(cur)),
                  "required": required_update(cur, rec.get("min_version"), revoked)}


def check_cached(max_age_s: float = CHECK_TTL_S) -> Optional[Dict[str, Any]]:
    """有没有新版本，给 agent 看的一小段：{current, latest, available, notes, published_at, checked_at, from_checkout}，
    查不成时 {available: False, error, message}。不知道去哪查（开发版没设 MEDIAR_UPDATE_URL、发行版没写下载站）返回 None。
    只在缓存过期时联网，超时 5 秒；签名验不过的清单当查不成，不报新版本。"""
    try:
        url = feed_url()
    except UpdateError:
        return None
    try:
        rec = json.loads(_check_cache().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        rec = None
    if isinstance(rec, dict) and rec.get("feed") == url and isinstance(rec.get("at"), (int, float)):
        age = time.time() - rec["at"]
        if 0 <= age < (min(max_age_s, CHECK_FAIL_TTL_S) if rec.get("error") else max_age_s):
            return _summary(rec)
    try:
        rec = remember(check(timeout=CHECK_TIMEOUT_S))
    except UpdateError as e:
        rec = remember(error=e, feed=url)
    return _summary(rec)


NOTICE_MAX_AGE_S = 30 * 86400


def cached_required() -> Optional[Dict[str, Any]]:
    """只读上次查的结果（不联网）：本机的版本被撤回或太旧时 {current, latest, why, reason?, min_version?, text}，否则 None。
    给每次会话第一个工具结果、mediar doctor 用；30 天前查的不算。"""
    try:
        url = feed_url()
        rec = json.loads(_check_cache().read_text(encoding="utf-8"))
    except (UpdateError, OSError, ValueError):
        return None
    if not isinstance(rec, dict) or rec.get("feed") != url or not isinstance(rec.get("at"), (int, float)) \
            or not 0 <= time.time() - rec["at"] < NOTICE_MAX_AGE_S:
        return None
    s = _summary(rec)
    if not s.get("required"):
        return None
    return {"current": s["current"], "latest": s.get("latest"), **s["required"]}
