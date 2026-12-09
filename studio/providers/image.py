"""生图服务（开发文档 G-1）：和配音、数字人一样按服务配置找，不再只认 .env 里的 GPTIMG_API_KEY。

找的顺序（resolve_image_config）：
1. 单次参数：调用方给的 api_base / api_key / model（call_override）；
2. 创作者自己的 key：providers.json 的 image 一节（configure_providers 存的，user_byok）；
3. 开发时的环境变量：GPTIMG_API_BASE / GPTIMG_API_KEY / GPTIMG_MODEL（或 OPENAI_*），只在开发版认（dev_env）；
   发行版（studio/_build.py 的 RELEASE）不认，免得装在别人机器上的 mediar 读到环境里别的程序的 key；
4. mediar 账号：已登录（MEDIAR_HOME/auth/session.json）就经 Hub 的 /v1/llm/images/generations 生成，按张扣钱包
   （hub_managed），模型用 Hub 目录里按张计费的那个（is_default 优先）；
5. 都没有：报 [image_unconfigured]，说清楚两条路（存自己的 key，或者连 mediar 账号）。

providers.json 的 image 一节写 {"provider": "hub"} 时跳过 2、3，一定走 Hub。model 是自己的服务用的模型名；
走 Hub 时要指定 Hub 目录里的哪个，写 hub_model（不写就用目录里按张计费、is_default 优先的那个）。

报错都是「[码] 对创作者说的话 下一步：给 agent 的操作」（和收费工具被拒的格式一样，studio/auth/gate.py）。

每张图的花费（开发文档 G-2，studio.providers.cost）：经 Hub 的写 Hub 回答里实扣的 mediar_billing.charged_cny（旧的 Hub
不回就按目录的单价）；自己的服务回了 cost_cny 用它的，没回按 image 一节的 price_cny_per_image 估。
"""
from __future__ import annotations

import base64
import json
import os
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from studio.providers import cost as cost_meter
from studio.providers.config import _clean_dict, _mask_secret, load_user_provider_file

SUPPORTED_IMAGE_PROVIDERS = ("openai_compatible", "hub")
DEV_DEFAULT_BASE = "https://api.bajieapi.com"   # 仅在本地开发态的环境变量兼容路径上用
DEV_DEFAULT_MODEL = "gpt-image-2.6-sunburst"
_CONFIGURE_NEXT = ('问创作者用哪条：① 有自己的生图服务（OpenAI 格式的 /v1/images/generations）就调 configure_providers，'
                   'image 里给 api_base、api_key、model；② 没有就连接 mediar 账号（mediar_account 的 connect，再 wait），'
                   "之后经 mediar 生成、按张从钱包扣。配好后重做这一步。")


class ImageProviderError(RuntimeError):
    """生图失败。code：image_unconfigured / login_required / wallet_insufficient / image_unavailable / hub_unreachable /
    image_service_error。文字是「[code] 说的话 下一步：……」。"""

    def __init__(self, code: str, say: str, nxt: str):
        super().__init__(f"[{code}] {say} 下一步：{nxt}")
        self.code = code


def _release() -> bool:
    from studio import _build
    return bool(getattr(_build, "RELEASE", False))


def _session() -> Optional[Dict[str, Any]]:
    from studio.auth.session import load_session
    return load_session()


def _user_section(user_config_path: Optional[Path]) -> Tuple[Dict[str, Any], Optional[str]]:
    doc, path = load_user_provider_file(user_config_path)
    sec = doc.get("image") if isinstance(doc.get("image"), dict) else {}
    return dict(sec), path


def resolve_image_config(override: Optional[Dict[str, Any]] = None, *, user_config_path: Optional[Path] = None) -> Dict[str, Any]:
    """现在生图会用哪个服务。返回 {provider, config_source, api_base, api_key / token, model, ...}；provider 是
    openai_compatible、hub 或 unconfigured。不联网（Hub 的模型名留到生成时再问目录）。"""
    ov = _clean_dict(dict(override or {}))
    sec, user_file = _user_section(user_config_path)
    want = str(ov.get("provider") or sec.get("provider") or "").strip().lower()
    if want and want not in SUPPORTED_IMAGE_PROVIDERS + ("auto",):
        return {"provider": "unconfigured", "config_source": "unconfigured", "why": f"不认识的生图服务 {want}（只有 {' / '.join(SUPPORTED_IMAGE_PROVIDERS)}）"}
    if want != "hub":
        if ov.get("api_key") or ov.get("api_base"):
            return {**sec, **ov, "provider": "openai_compatible", "config_source": "call_override"}
        if sec.get("api_key"):
            return {**sec, **ov, "provider": "openai_compatible", "config_source": "user_byok", "_config_file": user_file}
        if not _release():
            key = (os.environ.get("GPTIMG_API_KEY") or os.environ.get("OPENAI_API_KEY") or "").strip()
            if key:
                base = (os.environ.get("GPTIMG_API_BASE") or os.environ.get("OPENAI_BASE_URL", "").removesuffix("/v1") or DEV_DEFAULT_BASE)
                return {"provider": "openai_compatible", "config_source": "dev_env", "api_base": base, "api_key": key,
                        "model": ov.get("model") or (os.environ.get("GPTIMG_MODEL") or DEV_DEFAULT_MODEL).strip()}
    sess = _session()
    if sess:
        return {"provider": "hub", "config_source": "hub_managed", "api_base": str(sess["hub"]).rstrip("/"), "token": sess["token"],
                "user": sess.get("user") or "",
                "model": ov.get("hub_model") or sec.get("hub_model") or os.environ.get("MEDIAR_IMAGE_MODEL") or ""}
    why = "providers.json 的 image 写了走 mediar 账号，但还没连接账号" if want == "hub" else ""
    return {"provider": "unconfigured", "config_source": "unconfigured", **({"why": why} if why else {})}


def inspect_image_provider(*, user_config_path: Optional[Path] = None) -> Dict[str, Any]:
    """list_providers 里的 image 一节：现在用哪个（key 和令牌打码）、支持哪些、能不能用。"""
    cfg = resolve_image_config(user_config_path=user_config_path)
    shown = {k: (_mask_secret(v) if k in ("api_key", "token") else v) for k, v in cfg.items()}
    return {"active": shown, "supported_providers": list(SUPPORTED_IMAGE_PROVIDERS), "ready": cfg["provider"] != "unconfigured",
            "resolution_order": ["1. 单次参数", "2. MEDIAR_HOME/providers.json 的 image（创作者自己的 key）",
                                 "3. 开发版的环境变量 GPTIMG_*（发行版不认）", "4. 已连接的 mediar 账号（经 Hub，按张扣钱包）"]}


def _post(url: str, body: Dict[str, Any], headers: Dict[str, str], timeout: float) -> Tuple[int, Dict[str, Any]]:
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), method="POST",
                                 headers={"Content-Type": "application/json", "User-Agent": "mediar/1.0", **headers})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as e:
        try:
            doc = json.loads(e.read().decode("utf-8") or "{}")
        except ValueError:
            doc = {}
        return e.code, doc if isinstance(doc, dict) else {}


def _get_json(url: str, timeout: float) -> Dict[str, Any]:
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "mediar/1.0"}), timeout=timeout) as r:
        doc = json.loads(r.read().decode("utf-8") or "{}")
    return doc if isinstance(doc, dict) else {}


def _hub_image_model(hub: str, timeout: float = 10.0) -> Dict[str, Any]:
    """Hub 目录里按张计费的生图模型（is_default 优先）；没有报 [image_unavailable]。"""
    try:
        rows = _get_json(f"{hub}/v1/catalog/models", timeout).get("models") or []
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise ImageProviderError("hub_unreachable", "这次没连上 mediar 服务器，图没生成。", "过一会儿再试；一直不行请创作者检查网络。") from e
    imgs = [m for m in rows if isinstance(m, dict) and m.get("billing_unit") == "image"]
    if not imgs:
        raise ImageProviderError("image_unavailable", "mediar 服务器上还没开放生图。",
                                 "告诉创作者现在只能用自己的生图服务：调 configure_providers 在 image 里给 api_base、api_key、model。")
    return sorted(imgs, key=lambda m: (not m.get("is_default"),))[0]


def _num(v: Any) -> Optional[float]:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f >= 0 else None


def quote_image(override: Optional[Dict[str, Any]] = None, *, user_config_path: Optional[Path] = None,
                timeout: float = 10.0) -> Dict[str, Any]:
    """生成之前报价：现在会用哪个服务、每张多少钱、谁付。返回 {provider, config_source, model, unit_cny（不知道是 None）,
    payer}；payer 是 mediar_wallet（经 Hub 从 mediar 钱包扣）或 own_service（创作者自己的生图服务，钱在那边扣）。
    没有能用的服务抛 [image_unconfigured]。"""
    cfg = resolve_image_config(override, user_config_path=user_config_path)
    if cfg["provider"] == "unconfigured":
        why = f"（{cfg['why']}）" if cfg.get("why") else ""
        raise ImageProviderError("image_unconfigured", f"还没有能用的生图服务{why}，示意图没法生成。", _CONFIGURE_NEXT)
    out: Dict[str, Any] = {"provider": cfg["provider"], "config_source": cfg["config_source"]}
    if cfg["provider"] == "hub":
        want = str(cfg.get("model") or "")
        if want:
            try:
                rows = _get_json(f"{cfg['api_base']}/v1/catalog/models", timeout).get("models") or []
            except (urllib.error.URLError, OSError, ValueError) as e:
                raise ImageProviderError("hub_unreachable", "这次没连上 mediar 服务器，没拿到生图的价格。", "过一会儿再试；一直不行请创作者检查网络。") from e
            m = next((r for r in rows if isinstance(r, dict) and r.get("id") == want), {})
        else:
            m = _hub_image_model(cfg["api_base"], timeout)
        out.update(model=want or m.get("id") or "", unit_cny=_num(m.get("unit_cny")), payer="mediar_wallet")
        return out
    out.update(model=str(cfg.get("model") or ""), unit_cny=_num(cfg.get("price_cny_per_image")), payer="own_service")
    return out


def _hub_error(status: int, doc: Dict[str, Any], model: str, price: Optional[float]) -> ImageProviderError:
    code, msg = str(doc.get("code") or ""), str(doc.get("error") or doc.get("message") or "")
    if status == 401:
        return ImageProviderError("login_required", "mediar 账号要重新连接一下才能生图。", '调 mediar_account(action="connect") 再 wait，连好后重做这一步。')
    if status == 402:
        cost = f"（这张约 ¥{price:g}）" if price else ""
        return ImageProviderError("wallet_insufficient", f"mediar 钱包的余额不够生成这张图{cost}。",
                                  '调 mediar_account(action="account_center") 拿链接给创作者充值或开通，好了以后重做这一步。')
    if status in (403, 404, 503) or code in ("model_not_allowed", "model_unpriced", "gateway_unconfigured"):
        return ImageProviderError("image_unavailable", f"mediar 服务器现在生不了图（{msg or status}）。",
                                  f"告诉创作者稍后再试，或者调 configure_providers 用自己的生图服务（这次的模型是 {model}）。")
    if status == 429:
        return ImageProviderError("image_service_error", "同时生成的图太多了。", "等前面的完成再重做这一步。")
    return ImageProviderError("image_service_error", f"mediar 服务器生图失败（HTTP {status}：{msg[:200]}）。", "过一会儿再试。")


def _image_bytes(doc: Dict[str, Any], timeout: float) -> bytes:
    item = (doc.get("data") or [{}])[0] if isinstance(doc.get("data"), list) else {}
    if isinstance(item, dict) and item.get("b64_json"):
        return base64.b64decode(item["b64_json"])
    if isinstance(item, dict) and item.get("url"):
        with urllib.request.urlopen(urllib.request.Request(item["url"], headers={"User-Agent": "mediar/1.0"}), timeout=timeout) as r:
            return r.read()
    raise ImageProviderError("image_service_error", "生图服务回的内容里没有图。", "过一会儿再试；一直这样请检查生图服务的地址是不是 OpenAI 格式。")


def generate_image(prompt: str, size: str, *, quality: str = "high", override: Optional[Dict[str, Any]] = None,
                   user_config_path: Optional[Path] = None, timeout: float = 300.0) -> Tuple[bytes, Dict[str, Any]]:
    """生成一张图，返回 (图片字节, {provider, config_source, model, unit_cny?, cost})。失败抛 ImageProviderError。"""
    cfg = resolve_image_config(override, user_config_path=user_config_path)
    if cfg["provider"] == "unconfigured":
        why = f"（{cfg['why']}）" if cfg.get("why") else ""
        raise ImageProviderError("image_unconfigured", f"还没有能用的生图服务{why}，这张 AI 图没法生成。", _CONFIGURE_NEXT)
    info: Dict[str, Any] = {"provider": cfg["provider"], "config_source": cfg["config_source"]}
    if cfg["provider"] == "hub":
        hub = cfg["api_base"]
        model, price = cfg.get("model") or "", None
        if not model:
            m = _hub_image_model(hub)
            model, price = m["id"], m.get("unit_cny")
        info.update(model=model, **({"unit_cny": price} if price is not None else {}))
        body = {"model": model, "prompt": prompt, "size": size, "n": 1, "quality": quality}
        try:
            status, doc = _post(f"{hub}/v1/llm/images/generations", body,
                                {"Authorization": f"Bearer {cfg['token']}", "X-Mediar-Product": "mediar"}, timeout)
        except (urllib.error.URLError, OSError) as e:
            raise ImageProviderError("hub_unreachable", "这次没连上 mediar 服务器，图没生成。", "过一会儿再试；一直不行请创作者检查网络。") from e
        if status != 200:
            if status == 401:
                from studio.auth.session import session_rejected
                session_rejected()
            raise _hub_error(status, doc, model, price)
        data = _image_bytes(doc, timeout)
        priced = {**cfg, "price_cny_per_image": price} if price is not None else cfg
        info["cost"] = cost_meter.record(cost_meter.make_entry("image", priced, units=1, charged=cost_meter.hub_charged(doc), model=model))
        return data, info
    base = str(cfg.get("api_base") or "").rstrip("/").removesuffix("/v1")
    model = str(cfg.get("model") or "")
    if not base or not model:
        miss = "、".join(x for x, v in (("api_base", base), ("model", model)) if not v)
        raise ImageProviderError("image_unconfigured", f"生图服务的配置缺 {miss}。", "调 configure_providers 在 image 里补上 " + miss + "，再重做这一步。")
    info["model"] = model
    try:
        status, doc = _post(f"{base}/v1/images/generations", {"model": model, "prompt": prompt, "size": size, "n": 1, "quality": quality},
                            {"Authorization": f"Bearer {cfg['api_key']}"}, timeout)
    except (urllib.error.URLError, OSError) as e:
        raise ImageProviderError("image_service_error", f"生图服务连不上（{getattr(e, 'reason', e)}）。",
                                 "请创作者检查生图服务的地址和网络（list_providers 看现在用的是哪个）。") from e
    if status != 200:
        err = doc.get("error")
        msg = (err.get("message") if isinstance(err, dict) else err) or doc.get("message") or ""
        from studio.support import scrub_patterns
        raise ImageProviderError("image_service_error", f"生图服务报错（HTTP {status}：{scrub_patterns(str(msg))[:200]}）。",
                                 "把原因告诉创作者（常见是 key 不对或额度用完），请他检查生图服务的配置（list_providers 看现在用的是哪个）。")
    data = _image_bytes(doc, timeout)
    info["cost"] = cost_meter.record(cost_meter.make_entry("image", cfg, units=1, reported=cost_meter.reported_cny(doc), model=model))
    return data, info
