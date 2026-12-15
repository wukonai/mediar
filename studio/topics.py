"""选题库（本机一半）：创作者攒着的选题卡，存在 `MEDIAR_HOME/topics/cards.json`，不出本机。

一张卡是「这期就讲什么」+ 八格落点和分 + 三个标题 + 封面两行字；过不过线由云端核（`brain_client.topic_card`），
核的结果跟卡存在一起。这里只管存、列、挑、划掉，和「跟库里哪张撞题了」。
"""
from __future__ import annotations

import functools
import re
import secrets
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from studio import localstore
from studio.runtime import get_mediar_home

STATUSES = ("idea", "picked", "published", "dropped")
STATUS_NAMES = {"idea": "备选", "picked": "定了要做", "published": "发了", "dropped": "不做了"}
_ID_RE = re.compile(r"^tp-\d{8}-\d{6}-[0-9a-f]{6}$")
_FUNC = set("的了是在和与及就都也还很吗呢吧啊么着过你我他她它们这那个哪谁怎么为什期讲")


class TopicError(ValueError):
    """选题库的用法错了（agent 照报错改了再调）。"""


def _path() -> Path:
    return get_mediar_home() / "topics" / "cards.json"


_DAMAGED = "_damaged"   # 只在内存里：磁盘上的原文件读不出来、或者里面有坏记录，下次写之前先另存一份


def _shape(raw: Any) -> Tuple[Dict[str, Any], bool]:
    """把读进来的东西整理成认得的样子。返回 (选题库, 有没有丢掉或改掉什么)：手改坏的卡只丢那一张，别的照用。"""
    if raw is None:
        return {"cards": []}, False
    if not isinstance(raw, dict) or not isinstance(raw.get("cards"), list):
        return {"cards": []}, True
    fixed = False
    cards = []
    for c in raw["cards"]:
        if not isinstance(c, dict) or not isinstance(c.get("id"), str) or not c["id"]:
            fixed = True
            continue
        for k in ("created_at", "updated_at"):
            if k in c and not (isinstance(c[k], int) and not isinstance(c[k], bool)):
                fixed = fixed or c[k] is not None
                try:
                    c[k] = int(float(c[k]))
                except (TypeError, ValueError, OverflowError):
                    c[k] = None
        if c.get("status") not in STATUSES:
            fixed = True
            c["status"] = "idea"
        if not isinstance(c.get("titles"), list):
            fixed = fixed or c.get("titles") is not None
            c["titles"] = []
        cards.append(c)
    doc = {k: v for k, v in raw.items() if k != _DAMAGED}
    doc["cards"] = cards
    return doc, fixed


def _load() -> Dict[str, Any]:
    raw, bad = localstore.read(_path())
    doc, fixed = _shape(raw)
    if bad or fixed:
        doc[_DAMAGED] = True
    return doc


def _save(doc: Dict[str, Any]) -> None:
    if doc.pop(_DAMAGED, False):
        localstore.keep_bad(_path())   # 原文件另存成 cards.json.bad-<时间>，再写新的
    doc["updated_at"] = int(time.time())
    localstore.write(_path(), doc)


def _writes(fn: Callable[..., Any]) -> Callable[..., Any]:
    """改选题库的函数：读、改、写这一整段拿着写锁做。"""
    @functools.wraps(fn)
    def wrap(*a: Any, **k: Any) -> Any:
        try:
            with localstore.locked(_path()):
                return fn(*a, **k)
        except localstore.Busy:
            raise TopicError("另一个 mediar 正在写选题库，过几秒再试一次") from None
    return wrap


def damaged_note() -> Optional[str]:
    """选题库文件读不出来、或者里面有坏记录时的一句提醒；好的返回 None。"""
    if not _load().get(_DAMAGED):
        return None
    return (f"选题库 {_path()} 读不出来，或者里面有几张坏卡（读得出来的照用）。原文件没动；"
            f"下次往里存的时候会先把它另存成 {_path().name}.bad-<时间>。")


def _words(text: str) -> set:
    """两字切片，带虚字的不算；只用来看两个选题像不像。"""
    out = set()
    for run in re.findall(r"[一-鿿]+", str(text or "")):
        for i in range(len(run) - 1):
            pair = run[i:i + 2]
            if not (set(pair) & _FUNC):
                out.add(pair)
    out |= {w.lower() for w in re.findall(r"[A-Za-z][A-Za-z0-9]+|\d{2,}", str(text or ""))}
    return out


def _find(doc: Dict[str, Any], card_id: str) -> Dict[str, Any]:
    cid = str(card_id or "").strip()
    for c in doc["cards"]:
        if c.get("id") == cid:
            return c
    if not _ID_RE.match(cid):
        raise TopicError(f"选题卡编号不对：{card_id!r}（应该像 tp-20261215-153012-ab12cd，topic_cards(action=\"list\") 能看到）")
    raise TopicError(f"选题库里没有 {cid}：可能是在别的电脑上存的，topic_cards(action=\"list\") 看现在有哪些")


def brief(card: Dict[str, Any]) -> Dict[str, Any]:
    """列表里的一行：认得出是哪张、过没过线、三个标题。"""
    v = card.get("verdict") if isinstance(card.get("verdict"), dict) else {}
    return {
        "id": card.get("id"), "status": card.get("status"), "status_name": STATUS_NAMES.get(str(card.get("status")), ""),
        "one_thing": card.get("one_thing"), "series": card.get("series") or "",
        "total": v.get("total"), "max": v.get("max"), "passed": v.get("ok"),
        "titles": [t.get("text") for t in (card.get("titles") or []) if isinstance(t, dict)],
        "cover_lines": card.get("cover_lines") or [], "work_id": card.get("work_id"),
        "updated_at": card.get("updated_at"),
    }


def similar(one_thing: str, *, exclude: Optional[str] = None) -> List[Dict[str, Any]]:
    """库里跟这句话像的卡（共用三个以上的词）：提醒撞题，也提醒「这个角度做过了」。"""
    want = _words(one_thing)
    out = []
    for c in _load()["cards"]:
        if c.get("id") == exclude or c.get("status") == "dropped":
            continue
        shared = sorted(want & _words(str(c.get("one_thing") or "")))
        if len(shared) >= 3:
            out.append({"id": c["id"], "one_thing": c.get("one_thing"), "status_name": STATUS_NAMES.get(str(c.get("status")), ""),
                        "shared": shared[:6]})
    return out


@_writes
def save_card(card: Dict[str, Any], *, verdict: Optional[Dict[str, Any]] = None, card_id: Optional[str] = None,
              series: Optional[str] = None) -> Dict[str, Any]:
    """存一张卡（给了 card_id 就改那一张）。verdict 是云端核的结果，只留总分、过没过、没过的地方。"""
    if not isinstance(card, dict):
        raise TopicError("缺少 card：一张选题卡")
    one = str(card.get("one_thing") or card.get("topic") or "").strip()
    if not one:
        raise TopicError("选题卡要有 one_thing：「这期就讲……」一句话")
    doc = _load()
    now = int(time.time())
    if card_id:
        rec = _find(doc, card_id)
    else:
        rec = {"id": time.strftime("tp-%Y%m%d-%H%M%S-", time.localtime(now)) + secrets.token_hex(3), "created_at": now, "status": "idea"}
        doc["cards"].append(rec)
    titles = []
    for t in card.get("titles") or []:
        t = {"text": t} if isinstance(t, str) else t
        if isinstance(t, dict) and str(t.get("text") or "").strip():
            titles.append({"text": str(t["text"]).strip(), "hook": str(t.get("hook") or "").strip(), "plain": bool(t.get("plain"))})
    cl = card.get("cover_lines")
    cl = re.split(r"[\n/｜|]", cl) if isinstance(cl, str) else (cl or [])
    rec.update({
        "updated_at": now, "one_thing": one[:300], "cells": card.get("cells") if isinstance(card.get("cells"), (dict, list)) else {},
        "titles": titles, "cover_lines": [str(x).strip() for x in cl if str(x).strip()][:2],
        "title_delivers": card.get("title_delivers") is True,
    })
    if series is not None or card.get("series") is not None:
        rec["series"] = str(series if series is not None else card.get("series") or "").strip()[:60]
    if isinstance(card.get("note"), str):
        rec["note"] = card["note"].strip()[:500]
    if verdict is not None:
        rec["verdict"] = {"ok": bool(verdict.get("ok")), "total": verdict.get("total"), "max": verdict.get("max"),
                          "fails": [str(x) for x in (verdict.get("fails") or [])][:12],
                          "warns": [str(x) for x in (verdict.get("warns") or [])][:12],
                          "weakest": verdict.get("weakest") or [], "checked_at": now}
    _save(doc)
    return rec


def get(card_id: str) -> Dict[str, Any]:
    return _find(_load(), card_id)


def list_cards(status: Optional[str] = None, *, limit: int = 20) -> List[Dict[str, Any]]:
    if status and status not in STATUSES:
        raise TopicError(f"没有这种状态：{status!r}，可选 {' / '.join(STATUSES)}")
    cards = [c for c in _load()["cards"] if (c.get("status") == status if status else c.get("status") != "dropped")]
    cards.sort(key=lambda c: int(c.get("updated_at") or 0), reverse=True)
    return cards[:max(1, int(limit or 20))]


@_writes
def set_status(card_id: str, status: str, *, note: Optional[str] = None, work_id: Optional[str] = None) -> Dict[str, Any]:
    if status not in STATUSES:
        raise TopicError(f"没有这种状态：{status!r}，可选 {' / '.join(STATUSES)}")
    doc = _load()
    rec = _find(doc, card_id)
    rec["status"], rec["updated_at"] = status, int(time.time())
    if note is not None:
        rec["note"] = str(note).strip()[:500]
    if work_id:
        rec["work_id"] = work_id
    _save(doc)
    return rec


def current_pick() -> Optional[Dict[str, Any]]:
    """定了要做、还没发的那张（最近定的）：开访谈时带上，不让创作者把选题再说一遍。"""
    picked = [c for c in _load()["cards"] if c.get("status") == "picked"]
    return max(picked, key=lambda c: int(c.get("updated_at") or 0)) if picked else None


def counts() -> Dict[str, int]:
    out = {s: 0 for s in STATUSES}
    for c in _load()["cards"]:
        if c.get("status") in out:
            out[c["status"]] += 1
    return out
