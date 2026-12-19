"""mediar 客户端云端大脑桥接器（`studio/brain_client.py`）。

- 发行版（`studio._build.RELEASE == True`）、显式 `MEDIAR_BRAIN_MODE=remote`、或脱离仓库安装的 `mediar-core`（本地无 `cloud/`）：
  严格通过 HTTPS/HTTP + Bearer 会话调用 Hub `/v1/brain/*`，本机不驻留任何方法论、语料与审片源码。
- 仓库内离线开发自测态（`RELEASE == False` 且存在 `cloud/brain/service.py` 且未设 `MEDIAR_BRAIN_MODE=remote`）：
  进程内直调 `cloud.brain.service.BrainService`，保证开发期离线单元测试零配置秒跑。
"""
from __future__ import annotations

import json
import os
import urllib.parse
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

from studio import REPO_ROOT, _build
from studio.auth import session as auth_session
from studio.auth import wukon_license
from studio.edition import resolve_brain_api_base

_LOCAL_SERVICE = None


class BrainClientError(ValueError):
    """云端大脑访问错误（继承 ValueError，以便 MCP 服务按标准用户可操作错误返回）。"""

    def __init__(self, message: str, code: str = "brain_error"):
        super().__init__(message)
        self.code = code


def is_remote_mode() -> bool:
    if _build.RELEASE:
        return True
    mode = os.environ.get("MEDIAR_BRAIN_MODE", "").strip().lower()
    if mode == "remote":
        return True
    has_local = (REPO_ROOT / "cloud" / "brain" / "service.py").is_file()
    if mode == "local" and has_local:
        return False
    return not has_local


def _local_brain():
    global _LOCAL_SERVICE
    if _LOCAL_SERVICE is None:
        from cloud.brain.service import BrainService
        _LOCAL_SERVICE = BrainService()
    return _LOCAL_SERVICE


def _resolve_remote_auth() -> Tuple[str, str, str]:
    """返回 `(base_url, bearer_token, auth_kind)`，优先兼容显式 Hub 会话，默认走 WUKON-LIC 云端大脑鉴权。"""
    sess = auth_session.load_session()
    hub = auth_session.default_hub()
    if sess and sess.get("token"):
        base = str(sess.get("hub") or hub).rstrip("/")
        if base:
            return base, str(sess["token"]), "hub"
    if hub:
        raise BrainClientError(
            "[login_required] 调用 mediar 编导与质检大脑需要先连接 mediar 账号。"
            " 下一步：调 mediar_account(action=\"connect\")，再调 mediar_account(action=\"wait\") 等浏览器确认后重做。",
            code="login_required",
        )
    if os.environ.get("MEDIAR_DISABLE_COMMERCIAL") != "1":
        grant_token = wukon_license.active_grant_token(refresh=True)
        if grant_token:
            return resolve_brain_api_base(), grant_token, "wukon_lic"
        d = wukon_license.denial_for_tool("plan_video")
        raise BrainClientError(f"[{d['code']}] {d['say']} 下一步：{d['next']}", code=d["code"])
    raise BrainClientError(
        "[login_required] 调用 Mediar 编导与质检大脑需要先激活云服务授权。"
        " 下一步：调 mediar_account(action=\"connect\") 打开授权激活页领取 14 天试用或激活订阅。",
        code="login_required",
    )


def _remote_call(
    method: str,
    path: str,
    *,
    body: Optional[Dict[str, Any]] = None,
    params: Optional[Dict[str, Any]] = None,
    timeout: float = 30.0,
) -> Dict[str, Any]:
    base, token, auth_kind = _resolve_remote_auth()
    qs = ""
    if params:
        clean_p = {k: str(v) for k, v in params.items() if v is not None and v != ""}
        if clean_p:
            qs = "?" + urllib.parse.urlencode(clean_p)
    url = f"{base}{path}{qs}"
    try:
        status, doc = auth_session.http(method, url, body=body, token=token, timeout=timeout)
    except auth_session.AuthError as exc:
        if exc.code == "network":
            raise BrainClientError(
                f"[hub_unreachable] 连不上 Mediar 云端大脑服务器（{base}）：{exc}。 下一步：请检查网络或稍后再试。",
                code="hub_unreachable",
            ) from exc
        raise BrainClientError(str(exc), code=exc.code) from exc

    if 200 <= status < 300:
        return doc
    err_code = str(doc.get("code") or "brain_error")
    err_msg = str(doc.get("error") or f"HTTP {status}")
    if status == 401:
        if auth_kind == "hub":
            auth_session.session_rejected()
        raise BrainClientError(
            f"[login_required] Mediar 云服务授权已失效（{err_msg}）。"
            " 下一步：调 mediar_account(action=\"connect\") 重新同步或激活授权后重做。",
            code="login_required",
        )
    if status == 402 or err_code in ("brain_quota_exceeded", "no_active_entitlement", "license_expired"):
        raise BrainClientError(
            f"[no_active_entitlement] {err_msg}"
            " 下一步：调 mediar_account(action=\"account_center\") 打开授权中心续期或购买订阅后重做。",
            code="no_active_entitlement",
        )
    if status == 403 and auth_kind == "hub" and err_code in auth_session.DEVICE_CODES:
        auth_session.session_rejected()
        raise BrainClientError(
            f"[login_required] {auth_session.DEVICE_CODES[err_code]}"
            " 下一步：调 mediar_account(action=\"connect\") 重新连接后重做。",
            code="login_required",
        )
    if status == 403:
        raise BrainClientError(
            f"[no_active_entitlement] {err_msg}"
            " 下一步：调 mediar_account(action=\"account_center\") 检查当前授权状态或续期后重做。",
            code="no_active_entitlement",
        )
    if status == 429:
        raise BrainClientError(f"[rate_limited] {err_msg}", code="rate_limited")
    if status == 400:
        raise ValueError(err_msg)
    raise BrainClientError(f"[{err_code}] {err_msg}", code=err_code)


# ------------------------------------------------------------------ 目录与路由

def _has_session_token() -> bool:
    sess = auth_session.load_session()
    if sess and sess.get("token"):
        return True
    if os.environ.get("MEDIAR_DISABLE_COMMERCIAL") != "1" and not auth_session.default_hub():
        return bool(wukon_license.active_grant_token(refresh=False))
    return False


def list_playbooks(platform: Optional[str] = None, query: Optional[str] = None) -> Dict[str, Any]:
    if is_remote_mode():
        if not _has_session_token():
            return {
                "ok": True,
                "cloud_connected": False,
                "count": 0,
                "playbooks": [],
                "note": "垂类打法库在 mediar 云端：连接 mediar 账号后可查。",
            }
        return _remote_call("GET", "/v1/brain/catalog", params={"kind": "playbooks", "platform": platform, "query": query})
    return _local_brain().catalog(kind="playbooks", platform=platform, query=query, sanitize=False)


def list_presets_96(
    *,
    vertical: Optional[str] = None,
    platform: Optional[str] = None,
    query: Optional[str] = None,
    limit: int = 96,
) -> Dict[str, Any]:
    """Retrieve the 96 distilled big-V creator style presets (local dev brain or remote Hub /v1/brain/catalog)."""
    lim = max(1, min(120, int(limit or 96)))
    if is_remote_mode():
        if not _has_session_token():
            return {
                "ok": True,
                "cloud_connected": False,
                "count": 0,
                "total": 96,
                "presets": [],
                "note": "96 套风格预设库托管于 Mediar 云端；请先调 mediar_account(action=\"connect\") 激活云服务授权后检索与使用。",
            }
        return _remote_call(
            "GET",
            "/v1/brain/catalog",
            params={"kind": "presets_96", "family": vertical, "platform": platform, "query": query, "limit": lim},
        )
    return _local_brain().catalog(kind="presets_96", family=vertical, platform=platform, query=query, limit=lim, sanitize=True)


def list_engine_a_templates(
    *,
    family: Optional[str] = None,
    query: Optional[str] = None,
    limit: int = 100,
) -> Dict[str, Any]:
    """Retrieve the Engine A v6.16 45-template catalog (local dev brain or remote Hub /v1/brain/catalog)."""
    lim = max(1, min(120, int(limit or 100)))
    if is_remote_mode():
        if not _has_session_token():
            return {
                "ok": True,
                "cloud_connected": False,
                "engine": "engine_a",
                "version": "v6.16",
                "count": 0,
                "total": 45,
                "template_count": 0,
                "templates": [],
                "note": "引擎 A 45 套模板目录托管于 Mediar 云端；请先调 mediar_account(action=\"connect\") 激活云服务授权后检索与使用。",
            }
        return _remote_call(
            "GET",
            "/v1/brain/catalog",
            params={"kind": "engine_a", "family": family, "query": query, "limit": lim},
        )
    return _local_brain().catalog(kind="engine_a", family=family, query=query, limit=lim, sanitize=True)


def list_engine_s_components(
    *,
    family: Optional[str] = None,
    query: Optional[str] = None,
    limit: int = 100,
) -> Dict[str, Any]:
    """Retrieve the Engine S v1.4 40-component catalog (local dev brain or remote Hub /v1/brain/catalog)."""
    lim = max(1, min(120, int(limit or 100)))
    if is_remote_mode():
        if not _has_session_token():
            return {
                "ok": True,
                "cloud_connected": False,
                "engine": "engine_s",
                "version": "1.4",
                "count": 0,
                "total": 40,
                "component_count": 0,
                "components": [],
                "note": "引擎 S 40 个意图组件目录托管于 Mediar 云端；请先调 mediar_account(action=\"connect\") 激活云服务授权后检索与使用。",
            }
        return _remote_call(
            "GET",
            "/v1/brain/catalog",
            params={"kind": "engine_s", "family": family, "query": query, "limit": lim},
        )
    return _local_brain().catalog(kind="engine_s", family=family, query=query, limit=lim, sanitize=True)


# ------------------------------------------------------------------ 编导与编译

def _persist_plan_files(
    doc: Dict[str, Any],
    *,
    out_dir: Optional[Union[str, Path]] = None,
    spec_path: Optional[Union[str, Path]] = None,
) -> Dict[str, Any]:
    """当调用方给了 out_dir 或 spec_path 时，将 draft_spec 与 beat_sheet 本地落盘并返回路径（避免 50KB 返回截断）。"""
    if not out_dir and not spec_path:
        return doc
    default_name = str(doc.get("spec_filename") or "draft_spec.json")
    if spec_path:
        sp = Path(spec_path).expanduser().resolve()
        if sp.is_dir():
            sp = sp / default_name
    else:
        sp = Path(str(out_dir)).expanduser().resolve() / default_name
    sp.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(doc.get("draft_spec"), dict):
        sp.write_text(json.dumps(doc["draft_spec"], ensure_ascii=False, indent=2), encoding="utf-8")
        doc["spec_path"] = str(sp)
    if isinstance(doc.get("beat_sheet"), dict):
        bp = sp.parent / "beat_sheet.json"
        bp.write_text(json.dumps(doc["beat_sheet"], ensure_ascii=False, indent=2), encoding="utf-8")
        doc["beat_sheet_path"] = str(bp)
    return doc


def plan_video(
    prompt: str,
    *,
    platform: Optional[str] = None,
    duration_s: Optional[float] = None,
    script: Optional[str] = None,
    creator_id: Optional[str] = None,
    playbook_id: Optional[str] = None,
    preview_s: Optional[float] = None,
    media_inputs: Any = None,
    title: Optional[str] = None,
    cues: Optional[List[Dict[str, Any]]] = None,
    cue_mode: Optional[str] = None,
    multi_scene: Optional[bool] = None,
    engine: Optional[str] = None,
    out_dir: Optional[Union[str, Path]] = None,
    spec_path: Optional[Union[str, Path]] = None,
) -> Dict[str, Any]:
    """让云端编导出一版规格。

    素材先在本机量好（比例、时长、逐字时间），云端只收这些描述；连远端时本机路径换成只带文件名的句柄，
    规格回来再换回本机路径：创作者的文件和目录结构不出本机。
    """
    from studio import media_profile

    described = media_profile.describe_media_inputs(media_inputs, script_given=bool((script or "").strip()))
    payload = {
        "prompt": prompt,
        "platform": platform,
        "duration_s": duration_s,
        "script": script,
        "creator_id": creator_id,
        "playbook_id": playbook_id,
        "preview_s": preview_s,
        "media_inputs": described,
        "title": title,
        "cues": cues,
        "cue_mode": cue_mode,
        "multi_scene": multi_scene,
        "engine": engine,
    }
    if is_remote_mode():
        payload["media_inputs"], handles = media_profile.to_handles(described)
        if cues and handles:
            # agent 在 cue 里按本机路径点名的素材，也换成同一个句柄
            by_path = {local: h for h, local in handles.items()}
            payload["cues"] = [
                ({**c, "asset": by_path.get(str(Path(c["asset"]).expanduser()), c["asset"])}
                 if isinstance(c, dict) and isinstance(c.get("asset"), str) else c)
                for c in cues
            ]
        doc = _remote_call("POST", "/v1/brain/plan", body=payload)
        res = media_profile.restore_handles(doc, handles)
        return _persist_plan_files(res, out_dir=out_dir, spec_path=spec_path)
    res = _local_brain().plan(payload)
    return _persist_plan_files(res, out_dir=out_dir, spec_path=spec_path)


def normalize_spec(spec: Dict[str, Any], assigned_scenes: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    payload = {"mode": "create", "spec": spec, "assigned_scenes": assigned_scenes}
    if is_remote_mode():
        return _remote_normalize(payload)
    return _local_brain().normalize(payload)


def normalize_rerender_scene(manifest: Dict[str, Any], scene_id: str, updates: Dict[str, Any]) -> Dict[str, Any]:
    payload = {"mode": "rerender", "manifest": manifest, "scene_id": scene_id, "updates": updates}
    if is_remote_mode():
        return _remote_normalize(payload)
    return _local_brain().normalize(payload)


def _remote_normalize(payload: Dict[str, Any]) -> Dict[str, Any]:
    # 规格里的本机路径换成只带文件名的句柄再发，回来换回本机路径（和规划时一样，目录结构不出本机）
    from studio import media_profile

    body, handles = media_profile.paths_to_handles(payload)
    doc = _remote_call("POST", "/v1/brain/normalize", body=body)
    return media_profile.restore_handles(doc, handles)


def dissect_to_blueprint(forensics_or_path: Union[Dict[str, Any], str, Path], *, topic: Optional[str] = None) -> Dict[str, Any]:
    if isinstance(forensics_or_path, (str, Path)):
        fp = Path(forensics_or_path).expanduser().resolve()
        if fp.is_dir():
            fp = fp / "forensics.json"
        data = json.loads(fp.read_text(encoding="utf-8"))
    else:
        data = dict(forensics_or_path)
    payload = {"forensics": data, "topic": topic}
    if is_remote_mode():
        return _remote_call("POST", "/v1/brain/blueprint", body=payload)
    return _local_brain().blueprint(payload)


def vet_illustrations(items: List[Dict[str, Any]], *, accent: str = "") -> Dict[str, Any]:
    """生成示意图前让云端核对一批：画的东西过不过边界（截图、数据图、标志、真人等要真材料），
    过了的给出交给生图服务的整段话（``prompt``）和尺寸。返回 ``{"ok", "items": [...]}``。"""
    payload = {"items": items, "accent": accent}
    if is_remote_mode():
        return _remote_call("POST", "/v1/brain/illustration", body=payload)
    return _local_brain().illustration(payload)


# ------------------------------------------------------------------ 质检、建议与发布包

def check_script(
    script_text: str,
    *,
    minutes: Optional[float] = None,
    pace: str = "A",
    check_compliance: bool = True,
    platforms: Optional[List[str]] = None,
    titles: Optional[List[str]] = None,
    cover_lines: Optional[List[str]] = None,
    names: Optional[List[Any]] = None,
) -> Dict[str, Any]:
    payload = {
        "script_text": script_text,
        "minutes": minutes,
        "pace": pace,
        "check_compliance": bool(check_compliance),
        "platforms": platforms,
        "titles": titles,
        "cover_lines": cover_lines,
        "names": names,
    }
    if is_remote_mode():
        return _remote_call("POST", "/v1/brain/check-script", body=payload)
    return _local_brain().check_script(payload)


def topic_card(card: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """选题卡：不带 card 取怎么填；带了核这一张过不过线。"""
    payload = {"card": card}
    if is_remote_mode():
        return _remote_call("POST", "/v1/brain/topic-card", body=payload)
    return _local_brain().topic_card(payload)


def diagnose_performance(payload: Dict[str, Any]) -> Dict[str, Any]:
    """发布后的数按四关看位置。payload 只有时长和数字（本条的、用来比的几条的），不带标题和稿子。"""
    if is_remote_mode():
        return _remote_call("POST", "/v1/brain/performance", body=payload)
    return _local_brain().performance(payload)


def check_compliance(*, script_text: Optional[str] = None, platforms: Optional[List[str]] = None,
                     ocr_lines: Optional[List[str]] = None) -> Dict[str, Any]:
    payload = {"compliance_only": True, "script_text": script_text or "", "platforms": platforms}
    if ocr_lines:
        payload["ocr_lines"] = list(ocr_lines)
    if is_remote_mode():
        return _remote_call("POST", "/v1/brain/check-script", body=payload)
    return _local_brain().check_script(payload)


def score_video_review(probe_info: Dict[str, Any], manifest: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    payload = {"mode": "video", "probe_info": probe_info, "manifest": manifest}
    if is_remote_mode():
        return _remote_call("POST", "/v1/brain/qa/review", body=payload)
    return _local_brain().qa_review(payload)


def qa_review_engine_a(qa_payload: Dict[str, Any], *, strict_warn: bool = False) -> Dict[str, Any]:
    """Evaluate collected Engine A local probe metrics via local dev brain or remote Hub /v1/brain/qa/review."""
    payload = {"mode": "engine_a", "qa_payload": qa_payload, "strict_warn": bool(strict_warn)}
    if is_remote_mode():
        return _remote_call("POST", "/v1/brain/qa/review", body=payload)
    return _local_brain().qa_review(payload)


def qa_review_engine_s(qa_payload: Dict[str, Any]) -> Dict[str, Any]:
    """Evaluate collected Engine S local probe metrics via local dev brain or remote Hub /v1/brain/qa/review."""
    payload = {"mode": "engine_s", "qa_payload": qa_payload}
    if is_remote_mode():
        return _remote_call("POST", "/v1/brain/qa/review", body=payload)
    return _local_brain().qa_review(payload)


def check_cover_copy(
    *,
    theme: str = "",
    hook: str = "",
    extra: Optional[Sequence[str]] = None,
    title: str = "",
    mode: str = "long",
    series: Optional[str] = None,
    ab_minimal: bool = False,
    banned_terms: Optional[Sequence[str]] = None,
    platforms: Optional[List[str]] = None,
) -> Dict[str, Any]:
    payload = {
        "mode": "cover",
        "theme": theme,
        "hook": hook,
        "extra": list(extra) if extra is not None else None,
        "title": title,
        "cover_mode": mode,
        "series": series,
        "ab_minimal": bool(ab_minimal),
        "banned_terms": list(banned_terms) if banned_terms is not None else None,
        "platforms": platforms,
    }
    if is_remote_mode():
        return _remote_call("POST", "/v1/brain/qa/review", body=payload)
    return _local_brain().qa_review(payload)


def suggest_rehooks(
    subs: List[Dict[str, Any]],
    total_s: float,
    *,
    start_s: float = 0.0,
    end_s: Optional[float] = None,
    orientation: Optional[str] = None,
) -> List[Dict[str, Any]]:
    payload = {"subs": subs, "total_s": total_s, "start_s": start_s, "end_s": end_s, "orientation": orientation}
    if is_remote_mode():
        if not _has_session_token():
            from studio.research.rehook import offline_rehook_fallback
            return offline_rehook_fallback(subs, total_s, start_s=start_s, end_s=end_s)
        res = _remote_call("POST", "/v1/brain/suggest", body=payload)
        return list(res.get("rehooks") or [])
    return list(_local_brain().suggest(payload).get("rehooks") or [])


def compute_publish_pack(**kwargs: Any) -> Dict[str, Any]:
    if is_remote_mode():
        return _remote_call("POST", "/v1/brain/publish-pack", body=kwargs)
    return _local_brain().publish_pack(kwargs)


# ------------------------------------------------------------------ 按需单次视觉模板裁剪包

def fetch_render_bundle(
    engine: str,
    template_ids: Sequence[str] = (),
    *,
    plan_token: Optional[str] = None,
) -> Dict[str, Any]:
    """拉取单个引擎针对当前分镜 `template_ids` 裁剪去注释后的 HTML 渲染包。"""
    payload: Dict[str, Any] = {
        "engine": str(engine or "footage_edit").strip().lower(),
        "template_ids": [str(t) for t in (template_ids or ()) if str(t).strip()],
    }
    if plan_token:
        payload["plan_token"] = plan_token
    if is_remote_mode():
        return _remote_call("POST", "/v1/brain/render-bundle", body=payload, timeout=45.0)
    return _local_brain().render_bundle(payload)

