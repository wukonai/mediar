"""示意图：生成前先报价，创作者同意了才生成；生成的图在本机登记，认得出哪些图是 mediar 生成的。

示意图只画「说法」（比喻、抽象的概念、道具和氛围），不当证据。画什么能画、什么不能画由云端定
（``brain_client.vet_illustrations``），本机只照着做。

一次 ``generate_illustrations`` 的流程：

1. 交给云端核对一批要画的东西；有越界的整批不生成，报出每张为什么不行、该用什么真材料。
2. 报价（``providers.image.quote_image``）：张数、单价、谁付（mediar 钱包，或创作者自己的生图服务）。
   没带 ``accept_quote`` 时只报价、不生成，报 ``[cost_confirm_required]``；报价单记在
   ``MEDIAR_HOME/illustrations/quotes.json``，30 分钟内有效。
3. agent 把报价原样告诉创作者，创作者同意了带上 ``accept_quote`` 再调一次：同一批图、没过期、单价没涨、
   付款方没变才生成，报价单用一次就作废。
4. 每张图存进工作区 ``media/<时刻>-示意图/``，sha256 登记在 ``MEDIAR_HOME/illustrations/registry.json``
   （``media_profile`` 靠它认出被当成证据传进来的示意图）。

图上不加任何标识；成片里有 AI 生成的画面，发布时由创作者自己在平台上声明。
"""
from __future__ import annotations

import hashlib
import json
import re
import secrets
import struct
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple, Union

QUOTE_TTL_S = 30 * 60
MAX_PER_CALL = 12
_KEEP_QUOTES = 20


class IllustrationError(RuntimeError):
    """生成示意图做不了：文字是「[码] 对创作者说的话 下一步：给 agent 的操作」。"""

    def __init__(self, code: str, say: str, nxt: str, **extra: Any):
        super().__init__(f"[{code}] {say} 下一步：{nxt}")
        self.code = code
        self.extra = extra


# ---------------------------------------------------------------------------
# 本机的登记和报价单
# ---------------------------------------------------------------------------
def _home() -> Path:
    from studio.support import mediar_home
    return mediar_home() / "illustrations"


def _load(name: str) -> Dict[str, Any]:
    p = _home() / name
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


def _save(name: str, doc: Dict[str, Any]) -> None:
    p = _home() / name
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(p)


def file_sha256(path: Any) -> Optional[str]:
    try:
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return None


def registry() -> Dict[str, Dict[str, Any]]:
    """sha256 → 这张示意图生成时的信息（subject、at、nth、layout、style、size、file、created）。"""
    items = _load("registry.json").get("items")
    return items if isinstance(items, dict) else {}


def lookup(path: Any) -> Optional[Dict[str, Any]]:
    """这个文件是不是 mediar 生成的示意图；是的话返回登记的信息。"""
    reg = registry()
    if not reg:
        return None
    sha = file_sha256(path)
    return dict(reg[sha], sha256=sha) if sha and sha in reg else None


def _register(sha: str, entry: Dict[str, Any]) -> None:
    doc = _load("registry.json")
    items = doc.get("items") if isinstance(doc.get("items"), dict) else {}
    items[sha] = entry
    _save("registry.json", {"items": items})


def _batch_key(vetted: List[Dict[str, Any]]) -> str:
    body = json.dumps([[x["prompt"], x["size"]] for x in vetted], ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def _quotes(now: float) -> Dict[str, Dict[str, Any]]:
    q = _load("quotes.json").get("quotes")
    q = q if isinstance(q, dict) else {}
    return {k: v for k, v in q.items() if isinstance(v, dict) and float(v.get("expires", 0)) > now}


def _put_quote(rec: Dict[str, Any], now: float) -> None:
    q = _quotes(now)
    q[rec["id"]] = rec
    keep = sorted(q.values(), key=lambda r: r.get("created", 0))[-_KEEP_QUOTES:]
    _save("quotes.json", {"quotes": {r["id"]: r for r in keep}})


def _take_quote(qid: str, now: float) -> Optional[Dict[str, Any]]:
    q = _quotes(now)
    rec = q.pop(qid, None)
    _save("quotes.json", {"quotes": q})
    return rec


# ---------------------------------------------------------------------------
# 报价的话
# ---------------------------------------------------------------------------
def _cny(v: float) -> str:
    from studio.providers.cost import _fmt_cny
    return _fmt_cny(v)


def quote_text(n: int, price: Dict[str, Any]) -> str:
    """给创作者看的一句：几张、每张多少、一共多少、从哪扣。"""
    unit = price.get("unit_cny")
    if price.get("payer") == "mediar_wallet":
        if unit is None:
            return f"生成 {n} 张示意图，从 mediar 钱包按张扣（这次没拿到单价，以实扣为准）"
        return f"生成 {n} 张示意图，每张 {_cny(unit)}，一共约 {_cny(unit * n)}，从 mediar 钱包扣"
    if unit is None:
        return f"生成 {n} 张示意图，用你自己的生图服务，钱在那边按它的价格扣（mediar 不知道单价）"
    return f"生成 {n} 张示意图，用你自己的生图服务，按配置的单价每张 {_cny(unit)}，一共约 {_cny(unit * n)}"


def _price_changed(rec: Dict[str, Any], now: Dict[str, Any]) -> Optional[str]:
    if rec.get("payer") != now.get("payer") or rec.get("provider") != now.get("provider"):
        return "付款方变了（生图服务的配置改过）"
    a, b = rec.get("unit_cny"), now.get("unit_cny")
    if a is None and b is not None:
        return f"这次拿到了单价（每张 {_cny(b)}）"
    if a is not None and b is not None and b > a + 1e-9:
        return f"单价从每张 {_cny(a)} 变成了 {_cny(b)}"
    if a is not None and b is None:
        return "这次拿不到单价了"
    return None


# ---------------------------------------------------------------------------
# 生成
# ---------------------------------------------------------------------------
def _ext_and_size(data: bytes) -> Tuple[str, Optional[int], Optional[int]]:
    """图片字节 → (扩展名, 宽, 高)。只认 PNG、JPEG、WebP 的头，认不出宽高写 None。"""
    if data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) >= 24:
        w, h = struct.unpack(">II", data[16:24])
        return ".png", int(w), int(h)
    if data[:2] == b"\xff\xd8":
        i = 2
        while i + 9 < len(data):
            if data[i] != 0xFF:
                i += 1
                continue
            marker = data[i + 1]
            if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                h, w = struct.unpack(">HH", data[i + 5:i + 9])
                return ".jpg", int(w), int(h)
            if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
                i += 2
                continue
            seg = struct.unpack(">H", data[i + 2:i + 4])[0]
            i += 2 + seg
        return ".jpg", None, None
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp", None, None
    return ".png", None, None


def _fname(k: int, subject: str, ext: str) -> str:
    stem = re.sub(r"[\\/:*?\"<>|\s，。、；：！？,.;:!?()（）【】\[\]'`]+", "", subject)[:16] or "示意图"
    return f"{k:02d}-{stem}{ext}"


def generate(items: List[Dict[str, Any]], *, accept_quote: Optional[str] = None, out_dir: Union[Path, Callable[[], Path]],
             accent: str = "", provider_config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """核对 → 报价 →（创作者同意后）生成。没同意时抛 ``[cost_confirm_required]``，生成不了抛 ``IllustrationError``
    或 ``providers.image.ImageProviderError``。返回值里的 ``illustrations`` 原样放进 ``plan_video`` 的
    ``media_inputs.illustrations``。``out_dir`` 可以是一个返回目录的函数：真要生成时才建目录（只报价时不留空目录）。"""
    from studio import brain_client
    from studio.providers import image as image_provider

    rows = [x if isinstance(x, dict) else {"subject": str(x or "")} for x in (items or [])]
    rows = [r for r in rows if str(r.get("subject") or r.get("prompt") or "").strip()]
    if not rows:
        raise IllustrationError("illustration_empty", "没说要画什么。",
                                "items 里每条写 subject（要画的东西）和 at（念到哪几个字时出），可以直接用 plan_video 的 "
                                "asset_requests 里 kind=illustration 的那几条。")
    if len(rows) > MAX_PER_CALL:
        raise IllustrationError("illustration_too_many", f"一次最多生成 {MAX_PER_CALL} 张示意图（这次 {len(rows)} 张）。",
                                f"分几次调，每次不超过 {MAX_PER_CALL} 张。")
    asks = [{"subject": str(r.get("subject") or r.get("prompt") or "").strip(), "style": r.get("style"), "size": r.get("size"),
             "accent": r.get("accent")} for r in rows]
    vetted = brain_client.vet_illustrations(asks, accent=accent).get("items") or []
    if len(vetted) != len(rows):
        raise IllustrationError("illustration_vet_failed", "核对要画的东西时出错了。", "过一会儿再试。")
    bad = [(k, v) for k, v in enumerate(vetted) if not v.get("ok")]
    if bad:
        lines = "；".join(f"第 {k + 1} 张「{v.get('subject')}」{v.get('why')}" for k, v in bad)
        raise IllustrationError("illustration_out_of_bounds", f"有 {len(bad)} 张要画的东西越界了，这批都没生成，也没花钱：{lines}。",
                                "越界的换成真材料（截图用 capture_web_evidence，数据图、照片、标志请创作者提供），"
                                "或者改成只画比喻 / 概念 / 道具；剩下的重新调一次 generate_illustrations。",
                                bad=[{"n": k + 1, "subject": v.get("subject"), "why": v.get("why")} for k, v in bad])

    override = dict(provider_config or {}) or None
    price = image_provider.quote_image(override)
    n = len(vetted)
    key = _batch_key(vetted)
    now = time.time()
    rec = _take_quote(str(accept_quote), now) if accept_quote else None
    why_new = ""
    if accept_quote and rec is None:
        why_new = "报价单已经过期或用过了，"
    elif rec is not None and rec.get("key") != key:
        why_new = "这次要画的和报价时不一样，"
        rec = None
    elif rec is not None and (changed := _price_changed(rec, price)):
        why_new = changed + "，"
        rec = None
    if rec is None:
        qid = "q_" + secrets.token_hex(6)
        unit = price.get("unit_cny")
        total = round(unit * n, 4) if unit is not None else None
        text = quote_text(n, price)
        _put_quote({"id": qid, "key": key, "n": n, "unit_cny": unit, "total_cny": total, "payer": price.get("payer"),
                    "provider": price.get("provider"), "model": price.get("model"), "created": now, "expires": now + QUOTE_TTL_S}, now)
        subjects = "；".join(f"{k + 1}. {v['subject']}" for k, v in enumerate(vetted))
        raise IllustrationError(
            "cost_confirm_required", f"{why_new}{text}。要画的：{subjects}。",
            f"把这段原样告诉创作者，问他要不要生成；他同意了再调一次 generate_illustrations，items 不变，加 accept_quote=\"{qid}\""
            f"（30 分钟内有效）。他不同意就别生成，这几句口播照常不放示意图。",
            quote={"id": qid, "n": n, "unit_cny": unit, "total_cny": total, "payer": price.get("payer"), "text": text})

    out_dir = Path(out_dir() if callable(out_dir) else out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    done: List[Dict[str, Any]] = []
    failed: List[Dict[str, Any]] = []
    stop: Optional[BaseException] = None
    for k, (row, v) in enumerate(zip(rows, vetted), start=1):
        if stop is not None:
            failed.append({"n": k, "subject": v["subject"], "error": "前面一张出错，后面的没生成"})
            continue
        try:
            data, info = image_provider.generate_image(v["prompt"], v["size"], override=override)
        except image_provider.ImageProviderError as e:
            failed.append({"n": k, "subject": v["subject"], "error": str(e)})
            if e.code != "image_service_error":
                stop = e
            continue
        ext, w, h = _ext_and_size(data)
        path = out_dir / _fname(k, v["subject"], ext)
        path.write_bytes(data)
        sha = hashlib.sha256(data).hexdigest()
        at = str(row.get("at") or "").strip()
        nth = row.get("nth") if isinstance(row.get("nth"), int) and row["nth"] > 0 else 1
        layout = str(row.get("layout") or "").strip()
        _register(sha, {"subject": v["subject"], "at": at, "nth": nth, "layout": layout, "style": v["style"], "size": v["size"],
                        "file": str(path), "created": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "model": info.get("model") or ""})
        item: Dict[str, Any] = {"img": str(path), "subject": v["subject"], "at": at, "nth": nth}
        if layout:
            item["layout"] = layout
        if w and h:
            item.update(w=w, h=h)
        done.append(item)
    if not done:
        _put_quote(rec, time.time())   # 一张都没生成（多半是余额不够、没连账号）：报价单留着，处理好了还按这一单生成
    if not done and stop is not None:
        raise stop
    if not done:
        raise IllustrationError("image_service_error", "示意图一张也没生成出来：" + "；".join(f"第 {f['n']} 张：{f['error']}" for f in failed),
                                "把原因告诉创作者；过一会儿再试，或者这几句先不放示意图。")
    res: Dict[str, Any] = {
        "ok": not failed,
        "generated": len(done),
        "illustrations": done,
        "out_dir": str(out_dir),
        "next": "把 illustrations 原样放进 plan_video 的 media_inputs.illustrations，口播稿和 cues 照旧，再规划一次："
                "每张念到它的 at 时出，同一段有证据或实拍时让给真材料。图上不加任何标识；成片发布时由创作者自己在平台上声明含 AI 生成的画面。",
    }
    if failed:
        res.update(done=True, failed=failed,
                   attention=f"{len(failed)} 张没生成（见 failed）：先把生成好的放进去规划；没生成的告诉创作者，要补再调一次（会重新报价）。")
    return res
