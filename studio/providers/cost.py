"""外部付费调用的花费明细（开发文档 G-2）：配音、数字人、生图每调一次服务记一条，给创作者看这次大概花了多少。

这不是扣费依据。经 mediar 账号（Hub）的，写 Hub 这次实扣的钱；用创作者自己的 key 的，钱由那家服务扣，
这里写服务回的金额，服务没回就按 providers.json 里写的单价估，单价也没写就记「不知道」。

一条记录（entry）的字段：
  kind           tts（配音）/ avatar（数字人）/ image（生图）
  provider       服务（openai_compatible、hub、elevenlabs……），config_source 是配置从哪来（同 list_providers）
  units, unit    用量：配音按字（unit「字」），数字人按成片秒数（「秒」），生图按张（「张」）
  cny            这次的钱（人民币元）；不知道是 None
  basis          charged：mediar 钱包实扣 / reported：服务回的金额 / estimated：按配置的单价估 /
                 free：本机或直通，不花钱 / unknown：服务没回、配置里也没有单价
  unit_cny       估算用的单价（estimated 时），price_field 是单价在配置里的字段名
  model          模型（知道的话）

服务回的金额只认写明人民币的字段 cost_cny（顶层、usage、billing、data、extra_info 里都找），不猜币种。

一次工具调用里可能调好几次服务（一条片要好几张 AI 图），用 collect() 收齐，summarize() 合成一段给创作者看的话。
"""
from __future__ import annotations

import contextlib
import contextvars
from typing import Any, Dict, Iterator, List, Optional

KINDS = ("tts", "avatar", "image")
KIND_LABEL = {"tts": "配音", "avatar": "数字人", "image": "生图"}
UNIT = {"tts": "字", "avatar": "秒", "image": "张"}
# 单价在 providers.json 对应一节里的字段名，和它按多少个 unit 计
PRICE_FIELDS = {"tts": ("price_cny_per_1k_chars", 1000.0), "avatar": ("price_cny_per_minute", 60.0), "image": ("price_cny_per_image", 1.0)}
FREE_PROVIDERS = {"tts": {"passthrough", "local_say"}, "avatar": {"passthrough"}, "image": set()}
BASIS_LABEL = {
    "charged": "mediar 钱包实扣",
    "reported": "服务方报的",
    "estimated": "按配置的单价估",
    "free": "本机，不花钱",
    "unknown": "不知道多少钱",
}

_current: "contextvars.ContextVar[Optional[List[Dict[str, Any]]]]" = contextvars.ContextVar("mediar_cost_items", default=None)


def _money(v: Any) -> Optional[float]:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        if isinstance(v, str):
            try:
                v = float(v.strip())
            except ValueError:
                return None
        else:
            return None
    return float(v) if v >= 0 else None


def reported_cny(doc: Any) -> Optional[float]:
    """服务回的这次花费（只认 cost_cny）。"""
    if not isinstance(doc, dict):
        return None
    for node in (doc, doc.get("usage"), doc.get("billing"), doc.get("data"), doc.get("extra_info")):
        if isinstance(node, dict) and "cost_cny" in node:
            v = _money(node.get("cost_cny"))
            if v is not None:
                return v
    return None


def hub_charged(doc: Any) -> Optional[float]:
    """Hub 转发的回答里带的实扣金额（hub/service.py relay_llm_request 写的 mediar_billing.charged_cny）。"""
    mb = doc.get("mediar_billing") if isinstance(doc, dict) else None
    return _money(mb.get("charged_cny")) if isinstance(mb, dict) else None


def make_entry(kind: str, cfg: Dict[str, Any], *, units: float, charged: Optional[float] = None,
               reported: Optional[float] = None, model: Optional[str] = None) -> Dict[str, Any]:
    """一次服务调用的花费。cfg 是解析好的服务配置（含 provider、config_source 和可能写了的单价）。"""
    prov = str(cfg.get("provider") or "")
    e: Dict[str, Any] = {"kind": kind, "provider": prov, "config_source": str(cfg.get("config_source") or ""),
                         "units": round(float(units), 3), "unit": UNIT[kind]}
    if model:
        e["model"] = str(model)
    field, per = PRICE_FIELDS[kind]
    if charged is not None:
        e.update(cny=round(charged, 4), basis="charged")
    elif reported is not None:
        e.update(cny=round(reported, 4), basis="reported")
    elif prov in FREE_PROVIDERS[kind]:
        e.update(cny=0.0, basis="free")
    else:
        price = _money(cfg.get(field))
        if price is not None:
            e.update(cny=round(float(units) / per * price, 4), basis="estimated", unit_cny=price, price_field=field)
        else:
            e.update(cny=None, basis="unknown", price_field=field)
    return e


def record(entry: Dict[str, Any]) -> Dict[str, Any]:
    """记进当前的 collect()（没有在收就只返回）。"""
    items = _current.get()
    if items is not None:
        items.append(entry)
    return entry


@contextlib.contextmanager
def collect() -> Iterator[List[Dict[str, Any]]]:
    """收集这段代码里所有的付费调用。嵌套时里层收到的结束后也算进外层。"""
    outer = _current.get()
    items: List[Dict[str, Any]] = []
    tok = _current.set(items)
    try:
        yield items
    finally:
        _current.reset(tok)
        if outer is not None:
            outer.extend(items)


def _fmt_units(kind: str, units: float) -> str:
    if kind == "avatar":
        return f"{units:.1f} 秒"
    return f"{int(round(units))} {UNIT[kind]}"


def _fmt_cny(v: float) -> str:
    return f"¥{v:.2f}" if v >= 0.1 or v == 0 else f"¥{v:.3f}".rstrip("0")


def summarize(items: List[Dict[str, Any]]) -> Dict[str, Any]:
    """合成 {total_cny, complete, items, text, hint?}：total_cny 只加知道金额的，complete 是每一条都知道金额；
    text 是给创作者看的话，hint 是给 agent 的（有不知道金额的时候：怎么把单价配上）。"""
    groups: Dict[tuple, Dict[str, Any]] = {}
    for e in items:
        g = groups.setdefault((e["kind"], e["basis"]), {"units": 0.0, "cny": 0.0, "n": 0, "price_field": e.get("price_field")})
        g["units"] += float(e.get("units") or 0)
        g["n"] += 1
        if e.get("cny") is not None:
            g["cny"] += float(e["cny"])
    known = [e for e in items if e.get("cny") is not None]
    total = round(sum(float(e["cny"]) for e in known), 4)
    parts, missing = [], []
    for (kind, basis), g in groups.items():
        what = f"{KIND_LABEL[kind]} {_fmt_units(kind, g['units'])}"
        if basis == "unknown":
            parts.append(f"{what}（{BASIS_LABEL[basis]}）")
            missing.append(f"{kind} 里写 {g['price_field']}")
        elif basis == "free":
            parts.append(f"{what}（{BASIS_LABEL[basis]}）")
        else:
            parts.append(f"{what} {_fmt_cny(g['cny'])}（{BASIS_LABEL[basis]}）")
    complete = len(known) == len(items)
    if not items:
        text = ""
    elif total == 0 and complete:
        text = "这次没有花钱：" + "，".join(parts) + "。"
    else:
        text = ("这次的外部花费约 " if complete else "这次知道金额的外部花费约 ") + _fmt_cny(total) + "：" + "，".join(parts) + "。"
    out = {"total_cny": total, "complete": complete, "items": items, "text": text}
    if missing:
        out["hint"] = ("有的服务没回金额、配置里也没有单价。创作者想看到金额的话，问他那家服务的价目，调 configure_providers 在 "
                       + "；".join(dict.fromkeys(missing)) + "（人民币元）。")
    return out
