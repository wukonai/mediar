"""发布账本（本机一半）：发出去的每条片和它在后台的数，存在 `MEDIAR_HOME/ledger/works.json`，不出本机。

- 一条片一行：标题、平台、时长、哪天发的、属于哪个系列、是从哪张选题卡来的。
- 数按读数的时间点记（24h / 72h / 7d……），创作者从平台后台看了报过来，这里不登录任何平台。
- 复盘的结论只记一句「下一期要改的一件事」，下次开访谈、找选题时带上。

判断好坏的门槛不在这里：把数字（不带标题）交给云端 `brain_client.diagnose_performance`，结果再记回来。
"""
from __future__ import annotations

import functools
import math
import re
import secrets
import statistics
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from studio import localstore
from studio.runtime import get_mediar_home

WINDOWS = ("1h", "6h", "24h", "72h", "7d", "30d")
_WINDOW_S = {"1h": 3600, "6h": 21600, "24h": 86400, "72h": 259200, "7d": 604800, "30d": 2592000}
READ_AT = ("24h", "72h", "7d")
_ID_RE = re.compile(r"^wk-\d{8}-\d{6}-[0-9a-f]{6}$")

# 后台各家叫法不一样：这里认常见的写法，统一成一套键
_ALIASES: Dict[str, Tuple[str, ...]] = {
    "plays": ("plays", "views", "play", "播放", "播放量", "播放数", "观看", "观看量"),
    "impressions": ("impressions", "曝光", "曝光量", "展现", "展现量"),
    "ctr": ("ctr", "cover_click_rate", "点击率", "封面点击率"),
    "bounce_2s": ("bounce_2s", "two_second_exit_rate", "2秒跳出", "2秒跳出率", "2s跳出", "2s跳出率"),
    "play_5s": ("play_5s", "retention_5s", "5秒完播", "5秒完播率", "5s完播", "5s完播率"),
    "avg_watch_s": ("avg_watch_s", "平均播放时长", "平均观看时长", "平均观看", "平均播放"),
    "avg_share": ("avg_share", "avg_view_ratio", "average_play_ratio", "平均播放占比", "平均播放进度", "平均观看比例"),
    "completion": ("completion", "completion_rate", "完播率", "完播"),
    "likes": ("likes", "like", "点赞", "点赞数", "点赞量"),
    "comments": ("comments", "comment", "评论", "评论数", "评论量"),
    "collects": ("collects", "favorites", "收藏", "收藏数", "收藏量"),
    "shares": ("shares", "share", "分享", "分享数", "转发", "转发数"),
    "new_followers": ("new_followers", "new_follows", "follower_gain", "涨粉", "新增关注", "新增粉丝", "粉丝增量"),
    "profile_visits": ("profile_visits", "主页访问", "主页访问量", "主页访问数"),
}
RATES = ("ctr", "bounce_2s", "play_5s", "avg_share", "completion")
METRIC_NAMES = {"plays": "播放", "impressions": "曝光", "ctr": "点击率", "bounce_2s": "2 秒跳出率", "play_5s": "5 秒完播率",
                "avg_watch_s": "平均播放时长（秒）", "avg_share": "平均播放占比", "completion": "完播率", "likes": "点赞",
                "comments": "评论", "collects": "收藏", "shares": "分享", "new_followers": "涨粉", "profile_visits": "主页访问"}


def _norm_key(k: Any) -> str:
    """项名归一：先去掉括号里的单位（「（秒）」「(s)」「（%）」）和「秒数」，再去掉空白和标点。"""
    t = re.sub(r"[（(]\s*(?:秒|s|S|%|％)\s*[）)]|秒数", "", str(k or ""))
    return re.sub(r"[\s_\-/（）()：:·%％]", "", t).lower()


_KEY_OF = {_norm_key(a): key for key, names in _ALIASES.items() for a in names}


class LedgerError(ValueError):
    """账本的用法错了（agent 照报错改了再调）。"""


def _path() -> Path:
    return get_mediar_home() / "ledger" / "works.json"


_DAMAGED = "_damaged"   # 只在内存里：磁盘上的原文件读不出来、或者里面有坏记录，下次写之前先另存一份


def _int(v: Any) -> Optional[int]:
    if v is None or isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return int(f) if math.isfinite(f) else None


def _shape(raw: Any) -> Tuple[Dict[str, Any], bool]:
    """把读进来的东西整理成认得的样子。返回 (账本, 有没有丢掉或改掉什么)：手改坏的记录只丢那一条，别的照用。"""
    if raw is None:
        return {"works": []}, False
    if not isinstance(raw, dict) or not isinstance(raw.get("works"), list):
        return {"works": []}, True
    fixed = False
    works = []
    for w in raw["works"]:
        if not isinstance(w, dict) or not isinstance(w.get("id"), str) or not w["id"]:
            fixed = True
            continue
        for k in ("published_ts", "created_at", "updated_at"):
            if k in w and not (isinstance(w[k], int) and not isinstance(w[k], bool)):
                fixed = fixed or w[k] is not None
                w[k] = _int(w[k])
        snaps = w.get("snapshots")
        if not isinstance(snaps, dict):
            fixed = fixed or snaps is not None
            snaps = {}
        w["snapshots"] = {k: v for k, v in snaps.items() if k in WINDOWS and isinstance(v, dict)}
        fixed = fixed or len(w["snapshots"]) != len(snaps)
        dg = w.get("diagnoses")
        if not isinstance(dg, list):
            fixed = fixed or dg is not None
            dg = []
        w["diagnoses"] = [d for d in dg if isinstance(d, dict)]
        fixed = fixed or len(w["diagnoses"]) != len(dg)
        if "next_change" in w and not (isinstance(w["next_change"], dict) and isinstance(w["next_change"].get("text"), str)):
            fixed = True
            del w["next_change"]
        works.append(w)
    doc = {k: v for k, v in raw.items() if k != _DAMAGED}
    doc["works"] = works
    return doc, fixed


def _load() -> Dict[str, Any]:
    raw, bad = localstore.read(_path())
    doc, fixed = _shape(raw)
    if bad or fixed:
        doc[_DAMAGED] = True
    return doc


def _save(doc: Dict[str, Any]) -> None:
    if doc.pop(_DAMAGED, False):
        localstore.keep_bad(_path())   # 原文件另存成 works.json.bad-<时间>，再写新的
    doc["updated_at"] = int(time.time())
    localstore.write(_path(), doc)


def _writes(fn: Callable[..., Any]) -> Callable[..., Any]:
    """改账本的函数：读、改、写这一整段拿着写锁做。"""
    @functools.wraps(fn)
    def wrap(*a: Any, **k: Any) -> Any:
        try:
            with localstore.locked(_path()):
                return fn(*a, **k)
        except localstore.Busy:
            raise LedgerError("另一个 mediar 正在写发布账本，过几秒再试一次") from None
    return wrap


def damaged_note() -> Optional[str]:
    """账本文件读不出来、或者里面有坏记录时的一句提醒；好的返回 None。"""
    if not _load().get(_DAMAGED):
        return None
    return (f"发布账本 {_path()} 读不出来，或者里面有几条坏记录（读得出来的照用）。原文件没动；"
            f"下次往里记的时候会先把它另存成 {_path().name}.bad-<时间>，要找回手改之前的数看那一份。")


# ------------------------------------------------------------------ 读数字和时间

def parse_number(v: Any, *, seconds: bool = False) -> Optional[float]:
    """「1.2万」「6.1%」「3,500」这种写法都认；seconds=True 时「1:05」算 65 秒。读不出来返回 None。"""
    if v is None or v == "" or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip().replace(",", "").replace("，", "")
    if seconds and re.fullmatch(r"\d{1,2}(:\d{1,2}){1,2}", s):
        out = 0.0
        for part in s.split(":"):
            out = out * 60 + float(part)
        return out
    m = re.fullmatch(r"([-+]?\d+(?:\.\d+)?)\s*(万|w|W|千|k|K|亿)?\s*(?:%|％|秒|s|次|个|人)?", s)
    if not m:
        return None
    return float(m.group(1)) * {"万": 1e4, "w": 1e4, "W": 1e4, "千": 1e3, "k": 1e3, "K": 1e3, "亿": 1e8}.get(m.group(2) or "", 1.0)


_DATE_RE = re.compile(
    r"^(?:(?:(\d{4})\s*[-/.年]\s*)?(\d{1,2})\s*[-/.月]\s*(\d{1,2})\s*[日号]?|(今天|昨天|前天))"
    r"(?:[T\s]*(\d{1,2})\s*[:：点时]\s*(\d{1,2})?\s*分?(?:\s*[:：]\s*(\d{1,2}))?\s*秒?)?$")


def parse_time(v: Any, *, now: Optional[float] = None) -> Optional[int]:
    """发布时间。认：时间戳、「2026-12-15 20:30」「2026/1/5」「2026年12月5日 20:00」「12月15日 20:30」「昨天 21:00」和 ISO 写法。

    没写年份按今年算（算出来在将来就按去年）。只写了日期没写几点：是今天就按现在算，是以前的某天按那天的最后一刻算
    （「发布满 24 小时」宁可晚报，不提前让人去读还没满的数）。读不出来返回 None。"""
    if v is None or v == "" or isinstance(v, bool):
        return None
    t_now = float(now if now is not None else time.time())
    if isinstance(v, (int, float)):
        if not math.isfinite(float(v)):
            return None
        return int(v / 1000) if v > 1e12 else (int(v) if v > 1e9 else None)
    s = str(v).strip()
    m = _DATE_RE.match(s)
    today = datetime.fromtimestamp(t_now)

    def day_only(day: datetime) -> int:
        if day.date() == today.date():
            return int(t_now)
        return int(day.replace(hour=23, minute=59, second=59).timestamp())

    if not m:
        try:
            dt = datetime.fromisoformat(s.replace("/", "-").replace("Z", "+00:00"))
        except ValueError:
            return None
        if re.fullmatch(r"\d{8}|\d{4}-\d{2}-\d{2}", s.replace("/", "-")):   # 只有日期（「20261215」）：同下面的规矩
            return day_only(dt)
        return int(dt.timestamp())
    try:
        if m.group(4):
            day = (today - timedelta(days={"今天": 0, "昨天": 1, "前天": 2}[m.group(4)])).replace(hour=0, minute=0, second=0, microsecond=0)
        else:
            year = int(m.group(1)) if m.group(1) else today.year
            day = datetime(year, int(m.group(2)), int(m.group(3)))
            if not m.group(1) and day.timestamp() > t_now + 86400:
                day = datetime(year - 1, int(m.group(2)), int(m.group(3)))
        if m.group(5) is not None:
            return int(day.replace(hour=int(m.group(5)), minute=int(m.group(6) or 0), second=int(m.group(7) or 0)).timestamp())
    except ValueError:
        return None
    return day_only(day)


def normalize_metrics(metrics: Any, *, duration_s: Optional[float] = None) -> Tuple[Dict[str, float], List[str]]:
    """把创作者报的数整理成统一的键。返回 (数, 没认出来的项)。数不合理（比率不在 0–100、平均播放比片长还长）直接报错。"""
    if not isinstance(metrics, dict) or not metrics:
        raise LedgerError("缺少 metrics：至少要播放数，如 {\"播放\": 1200, \"5秒完播率\": \"44%\", \"涨粉\": 3}")
    out: Dict[str, float] = {}
    ignored: List[str] = []
    for k, v in metrics.items():
        key = _KEY_OF.get(_norm_key(k))
        if key is None:
            ignored.append(str(k))
            continue
        num = parse_number(v, seconds=(key == "avg_watch_s"))
        if num is None:
            raise LedgerError(f"「{k}」的数读不出来：{v!r}（写数字，「1.2万」「6.1%」这种也行）")
        if num < 0:
            raise LedgerError(f"「{k}」不能是负数：{v!r}")
        if key in RATES and num > 100:
            raise LedgerError(f"「{k}」是比率，应该在 0–100 之间：{v!r}")
        out[key] = round(num, 4)
    if not out:
        raise LedgerError("这些项一个都没认出来：" + "、".join(ignored) + "。认得的有：" + "、".join(METRIC_NAMES.values()))
    if duration_s and out.get("avg_watch_s") is not None and out["avg_watch_s"] > float(duration_s) * 1.05:
        raise LedgerError(f"平均播放时长 {out['avg_watch_s']:g} 秒比片长 {float(duration_s):g} 秒还长：核对一下是不是把占比填成了时长")
    return out, ignored


def suspicious(nums: Dict[str, float]) -> List[str]:
    """看着像抄错了的数（只提醒）：开头两项比率不到 1%，多半是把 0.44 这样的小数当成了百分数。"""
    out = []
    for key in ("bounce_2s", "play_5s"):
        v = nums.get(key)
        if v is not None and 0 < v < 1:
            out.append(f"「{METRIC_NAMES[key]}」记成了 {v:g}%：后台写的要是 {v * 100:g}%，就是把小数当成了百分数，改了重记一次")
    return out


def _curve_points(retention: Any) -> List[Dict[str, float]]:
    """流失曲线上读的点，整理成 [{t 秒, own, peer?}]，按时间排；同一秒读了两次以后一次为准。"""
    if retention in (None, "", []):
        return []
    hint = "写成 [{\"t\": \"0:14\", \"own\": 25.5, \"peer\": 28.6}, …]，peer 是同类均值，没有可以不写"
    if not isinstance(retention, (list, tuple)):
        raise LedgerError(f"retention 要是一串点：{hint}")
    by_t: Dict[float, Dict[str, float]] = {}
    for p in retention:
        if isinstance(p, dict):
            t, own, peer = p.get("t", p.get("time")), p.get("own", p.get("pct")), p.get("peer")
        elif isinstance(p, (list, tuple)):
            t, own, peer = (list(p) + [None, None, None])[:3]
        else:
            raise LedgerError(f"流失曲线的点读不出来：{p!r}（{hint}）")
        ts, o = parse_number(str(t).replace("：", ":") if isinstance(t, str) else t, seconds=True), parse_number(own)
        if ts is None or o is None or not 0 <= o <= 100 or not 0 <= ts <= 86400:
            raise LedgerError(f"流失曲线的点读不出来：{p!r}（{hint}）")
        pt = {"t": ts, "own": o}
        pk = parse_number(peer)
        if pk is not None:
            pt["peer"] = pk
        by_t[ts] = pt
    return [by_t[k] for k in sorted(by_t)]


# ------------------------------------------------------------------ 作品

def _find(doc: Dict[str, Any], work: Any) -> Dict[str, Any]:
    works = doc["works"]
    if not works:
        raise LedgerError("账本里还没有作品：先调 publish_ledger(action=\"log\", title=…, platform=…, duration_s=…) 记一条")
    key = str(work or "").strip()
    if not key or key.lower() in ("latest", "last", "最近", "上一期", "上期"):
        return max(works, key=lambda w: (int(w.get("published_ts") or 0), int(w.get("created_at") or 0)))
    for w in works:
        if w.get("id") == key:
            return w
    if _ID_RE.match(key):
        raise LedgerError(f"账本里没有 {key}：publish_ledger(action=\"list\") 看现在有哪些")
    hits = [w for w in works if key in str(w.get("title") or "")]
    if len(hits) == 1:
        return hits[0]
    if not hits:
        raise LedgerError(f"账本里没有标题带「{key}」的作品：publish_ledger(action=\"list\") 看现在有哪些")
    raise LedgerError(f"标题带「{key}」的作品有 {len(hits)} 条，用编号指定：" + "、".join(f"{w['id']}《{w.get('title')}》" for w in hits[:5]))


def latest_window(work: Dict[str, Any]) -> Optional[str]:
    snaps = work.get("snapshots") or {}
    have = [w for w in WINDOWS if w in snaps]
    return have[-1] if have else None


def brief(work: Dict[str, Any]) -> Dict[str, Any]:
    """列表里的一行。"""
    win = latest_window(work)
    snap = (work.get("snapshots") or {}).get(win) or {}
    nc = work.get("next_change") if isinstance(work.get("next_change"), dict) else {}
    return {"id": work.get("id"), "title": work.get("title"), "platform": work.get("platform"), "duration_s": work.get("duration_s"),
            "published_at": work.get("published_at"), "series": work.get("series") or "", "topic_id": work.get("topic_id"),
            "windows": [w for w in WINDOWS if w in (work.get("snapshots") or {})], "latest_window": win,
            "plays": snap.get("plays"), "new_followers": snap.get("new_followers"),
            "weakest": (work.get("diagnoses") or [{}])[-1].get("weakest"), "next_change": nc.get("text")}


@_writes
def log_work(*, title: str, platform: str = "", duration_s: Any = None, published_at: Any = None, url: str = "",
             series: str = "", tags: Any = None, topic_id: str = "", case_dir: str = "", work: Any = None) -> Dict[str, Any]:
    """记一条发出去的片（给了 work 就改那一条；同平台同标题的不重复记）。

    返回的记录多两项：existing（是不是改的已有的一条）、topic_linked（选题卡是不是这一次才对上的）。"""
    doc = _load()
    now = int(time.time())
    ttl = str(title or "").strip()
    plat = str(platform or "").strip().lower()[:30]
    rec = None
    if work:
        rec = _find(doc, work)
    elif ttl:
        same = [w for w in doc["works"] if str(w.get("title") or "").strip() == ttl]
        if plat:   # 说了平台：同平台的那条，或者当时没记平台的那条
            hits = [w for w in same if str(w.get("platform") or "") == plat] or [w for w in same if not w.get("platform")]
        else:      # 没说平台（多半是回来补时长、补系列）：同标题只有一条就是它
            hits = same
        if len(hits) > 1:
            raise LedgerError(f"标题是《{ttl}》的作品有 {len(hits)} 条，用 work 指定改哪一条：" +
                              "、".join(f"{w['id']}（{w.get('platform') or '没记平台'}）" for w in hits[:5]))
        rec = hits[0] if hits else None
    existing = rec is not None
    ts = None
    if published_at not in (None, ""):
        ts = parse_time(published_at, now=now)
        if ts is None:
            raise LedgerError(f"published_at 读不出来：{published_at!r}（写成「2026-12-15 20:30」这样；刚发的可以不写，按现在算）")
    if rec is None:
        if not ttl:
            raise LedgerError("记一条作品要有 title：发出去用的那个标题")
        rec = {"id": time.strftime("wk-%Y%m%d-%H%M%S-", time.localtime(now)) + secrets.token_hex(3), "created_at": now,
               "snapshots": {}, "diagnoses": []}
        doc["works"].append(rec)
    if ttl:
        rec["title"] = ttl[:200]
    if plat:
        rec["platform"] = plat
    if duration_s not in (None, ""):
        d = parse_number(duration_s, seconds=True)
        if not d or d <= 0:
            raise LedgerError(f"duration_s 读不出来：{duration_s!r}（成片多少秒）")
        rec["duration_s"] = round(d, 2)
    if ts is not None:
        rec["published_at"] = str(published_at).strip()[:40]
        rec["published_ts"] = ts
    elif not existing:
        rec["published_at"], rec["published_ts"] = time.strftime("%Y-%m-%d %H:%M", time.localtime(now)), now
    topic_linked = bool(topic_id) and str(topic_id).strip()[:40] != str(rec.get("topic_id") or "")
    for key, val, cap in (("url", url, 300), ("series", series, 60), ("topic_id", topic_id, 40), ("case_dir", case_dir, 500)):
        if val:
            rec[key] = str(val).strip()[:cap]
    if tags:
        rec["tags"] = [str(t).strip()[:30] for t in (tags if isinstance(tags, list) else re.split(r"[,，、\s]+", str(tags))) if str(t).strip()][:10]
    rec["updated_at"] = now
    # 最近一次复盘定的「下一期要改的一件事」落到这条新片上：只认定下来以后才发的片（回头补记的老片不算）
    if not existing:
        concluded = [w["next_change"] for w in doc["works"] if w is not rec and isinstance(w.get("next_change"), dict)]
        latest = max(concluded, key=lambda nc: int(nc.get("at") or 0), default=None)
        if latest and not latest.get("carried_to") and int(latest.get("at") or 0) <= int(rec.get("published_ts") or 0):
            latest["carried_to"] = rec["id"]
    _save(doc)
    return {**rec, "existing": existing, "topic_linked": topic_linked}


def _window(window: Any) -> str:
    win = str(window or "").strip().lower()
    if win not in WINDOWS:
        raise LedgerError(f"window 要写是发布后多久读的数：{' / '.join(WINDOWS)}（一般读 24h、72h、7d 三次）")
    return win


@_writes
def add_snapshot(work: Any, window: str, metrics: Any, *, retention: Any = None) -> Dict[str, Any]:
    """记一次读数。同一个时间点再记一次是覆盖（后台的数会变，以后读的为准）；这次没带流失曲线的，原来记的那条曲线留着。"""
    win = _window(window)
    doc = _load()
    rec = _find(doc, work)
    nums, ignored = normalize_metrics(metrics, duration_s=rec.get("duration_s"))
    snap = {**nums, "captured_at": int(time.time())}
    pts = _curve_points(retention)
    old = (rec.get("snapshots") or {}).get(win) or {}
    if pts:
        snap["retention"] = pts
    elif old.get("retention"):
        snap["retention"] = old["retention"]
    rec.setdefault("snapshots", {})[win] = snap
    rec["updated_at"] = int(time.time())
    _save(doc)
    return {"work": rec, "window": win, "metrics": nums, "ignored": ignored, "suspicious": suspicious(nums)}


@_writes
def add_retention(work: Any, window: Any, retention: Any) -> Dict[str, Any]:
    """给已经记过数的那个时间点补一条流失曲线（数不动）。window 不写就是最近读的那一次。"""
    pts = _curve_points(retention)
    if not pts:
        raise LedgerError("retention 是空的：流失曲线上读几个点，[{\"t\": \"0:14\", \"own\": 25.5}, …]")
    doc = _load()
    rec = _find(doc, work)
    win = _window(window) if window else latest_window(rec)
    snap = (rec.get("snapshots") or {}).get(win or "")
    if not snap:
        raise LedgerError(f"《{rec.get('title')}》{('「' + win + '」') if win else ''}还没记过数，曲线没地方挂：把 metrics 一起带上")
    snap["retention"] = pts
    rec["updated_at"] = int(time.time())
    _save(doc)
    return {"work": rec, "window": win, "points": len(pts)}


def get(work: Any = None) -> Dict[str, Any]:
    return _find(_load(), work)


def list_works(*, limit: int = 20) -> List[Dict[str, Any]]:
    works = sorted(_load()["works"], key=lambda w: (int(w.get("published_ts") or 0), int(w.get("created_at") or 0)), reverse=True)
    return works[:max(1, int(limit or 20))]


@_writes
def remove(work: Any) -> Dict[str, Any]:
    doc = _load()
    rec = _find(doc, work)
    doc["works"] = [w for w in doc["works"] if w is not rec]
    for w in doc["works"]:   # 记错删掉的这条要是领走过上期的复盘结论，结论放回去等下一条
        nc = w.get("next_change")
        if isinstance(nc, dict) and nc.get("carried_to") == rec.get("id"):
            nc.pop("carried_to", None)
    _save(doc)
    return rec


# ------------------------------------------------------------------ 复盘

def diagnose_payload(work: Any = None, window: Optional[str] = None) -> Tuple[Dict[str, Any], Dict[str, Any], str, bool]:
    """交给云端诊断的那一份：只有时长和数字，没有标题、稿子和链接。返回 (payload, 作品, 用的时间点, 对比的片读数时间点是不是不齐)。"""
    doc = _load()
    rec = _find(doc, work)
    win = str(window or "").strip().lower() or latest_window(rec)
    snaps = rec.get("snapshots") or {}
    if not win or win not in snaps:
        raise LedgerError(f"《{rec.get('title')}》还没有{('「' + win + '」的') if win else ''}数：先调 publish_ledger(action=\"snapshot\", "
                          f"work=\"{rec['id']}\", window=\"72h\", metrics={{…}}) 记一次")
    if not rec.get("duration_s"):
        raise LedgerError(f"《{rec.get('title')}》没记时长：publish_ledger(action=\"log\", work=\"{rec['id']}\", duration_s=成片秒数) 补上")
    snap = dict(snaps[win])
    retention = snap.pop("retention", None)
    snap.pop("captured_at", None)
    baseline, mixed = [], False
    order = {w: i for i, w in enumerate(WINDOWS)}
    for w in doc["works"]:
        ws = w.get("snapshots") or {}
        if w is rec or not ws or not w.get("duration_s"):
            continue
        pick = win if win in ws else min(ws, key=lambda x: abs(order.get(x, 0) - order[win]))
        mixed = mixed or pick != win
        row = {k: v for k, v in ws[pick].items() if k not in ("retention", "captured_at")}
        baseline.append({"duration_s": w["duration_s"], "metrics": row})
    payload = {"duration_s": rec["duration_s"], "metrics": snap, "retention": retention, "baseline": baseline}
    return payload, rec, win, mixed


@_writes
def record_diagnosis(work: Any, window: str, result: Dict[str, Any]) -> Dict[str, Any]:
    """把诊断的结论记回这条片（只留最弱一关、那句话和三个改法；最多留 6 次）。"""
    doc = _load()
    rec = _find(doc, work)
    weakest = result.get("weakest") if isinstance(result.get("weakest"), dict) else None
    rec.setdefault("diagnoses", []).append({
        "at": int(time.time()), "window": window, "thin": bool(result.get("thin")), "verdict": str(result.get("verdict") or ""),
        "weakest": weakest.get("name") if weakest else None, "metric": weakest.get("metric") if weakest else None,
        "say": str(result.get("say") or "")[:600], "options": [str(x) for x in (result.get("options") or [])][:3],
    })
    rec["diagnoses"] = rec["diagnoses"][-6:]
    rec["updated_at"] = int(time.time())
    _save(doc)
    return rec


@_writes
def conclude(work: Any, next_change: str) -> Dict[str, Any]:
    """复盘的结论：下一期要改的一件事（创作者自己挑的那一句）。"""
    text = str(next_change or "").strip()
    if not text:
        raise LedgerError("conclude 要带 next_change：创作者挑定的那一句「下一期要改的一件事」")
    doc = _load()
    rec = _find(doc, work)
    rec["next_change"] = {"text": text[:300], "at": int(time.time()),
                          "weakest": (rec.get("diagnoses") or [{}])[-1].get("weakest")}
    rec["updated_at"] = int(time.time())
    _save(doc)
    return rec


def last_review() -> Optional[Dict[str, Any]]:
    """最近一次复盘定下来的那件事：开访谈、找选题时带上。carried_to 有值说明已经有一条新片是照它做的。"""
    best = None
    for w in _load()["works"]:
        nc = w.get("next_change")
        if isinstance(nc, dict) and nc.get("text") and (best is None or int(nc.get("at") or 0) > int(best[1].get("at") or 0)):
            best = (w, nc)
    if best is None:
        return None
    w, nc = best
    return {"work_id": w.get("id"), "work": w.get("title"), "next_change": nc["text"], "weakest": nc.get("weakest"),
            "at": nc.get("at"), "carried_to": nc.get("carried_to")}


def carried_from(work: Any) -> Optional[Dict[str, Any]]:
    """这条片是照哪一次复盘的结论做的：复盘这条时对着看「上期说要改的那件事改了没有」。"""
    doc = _load()
    rec = _find(doc, work)
    hits = [w for w in doc["works"] if isinstance(w.get("next_change"), dict) and w["next_change"].get("carried_to") == rec.get("id")]
    if not hits:
        return None
    w = max(hits, key=lambda x: int(x["next_change"].get("at") or 0))
    nc = w["next_change"]
    return {"work_id": w.get("id"), "work": w.get("title"), "next_change": nc.get("text"), "weakest": nc.get("weakest")}


def due(now: Optional[float] = None) -> List[Dict[str, Any]]:
    """到了该读数的时间点、还没记数的作品（只看 45 天内发的；一条片只提最晚到的那个时间点）。"""
    t = float(now if now is not None else time.time())
    out = []
    for w in _load()["works"]:
        ts = w.get("published_ts")
        if not ts or t - ts > 45 * 86400:
            continue
        snaps = w.get("snapshots") or {}
        reached = [x for x in READ_AT if t - ts >= _WINDOW_S[x]]
        if not reached:
            continue
        win = reached[-1]
        later = WINDOWS[WINDOWS.index(win):]
        if any(x in snaps for x in later):
            continue
        out.append({"work_id": w["id"], "title": w.get("title"), "window": win, "hours_since": round((t - ts) / 3600, 1)})
    return sorted(out, key=lambda x: -x["hours_since"])


def summary() -> Dict[str, Any]:
    """账本的总账：每个系列带来多少播放和新粉、最近发了几条。只做加减乘除，不下好坏的判断。"""
    works = _load()["works"]
    rows = []
    for w in works:
        win = latest_window(w)
        snap = (w.get("snapshots") or {}).get(win) or {}
        rows.append({"work": w, "plays": snap.get("plays"), "follows": snap.get("new_followers"), "avg_watch_s": snap.get("avg_watch_s")})
    with_data = [r for r in rows if r["plays"] is not None]
    plays_all = sum(r["plays"] or 0 for r in with_data)
    follows_all = sum(r["follows"] or 0 for r in with_data)
    groups: Dict[str, List[Dict[str, Any]]] = {}
    for r in with_data:
        groups.setdefault(str(r["work"].get("series") or "").strip() or "（没归系列）", []).append(r)
    series = []
    for name, rs in groups.items():
        p, f = sum(r["plays"] or 0 for r in rs), sum(r["follows"] or 0 for r in rs)
        watch = [r["avg_watch_s"] for r in rs if r["avg_watch_s"] is not None]
        series.append({"series": name, "n": len(rs), "plays": p, "plays_share": round(p / plays_all * 100, 1) if plays_all else None,
                       "new_followers": f, "followers_share": round(f / follows_all * 100, 1) if follows_all else None,
                       "follows_per_1k_plays": round(f / p * 1000, 2) if p else None,
                       "median_avg_watch_s": round(statistics.median(watch), 1) if watch else None})
    series.sort(key=lambda s: (-(s["new_followers"] or 0), -(s["plays"] or 0)))
    now = time.time()
    recent = lambda days: sum(1 for w in works if w.get("published_ts") and now - w["published_ts"] <= days * 86400)  # noqa: E731
    lines = []
    if len(with_data) >= 4:
        for s in series:
            if s["n"] >= 2 and s["series"] != "（没归系列）" and s["plays_share"] is not None:
                line = f"「{s['series']}」{s['n']} 条，占累计播放的 {s['plays_share']:g}%"
                if s["followers_share"] is not None:
                    line += f"、新粉的 {s['followers_share']:g}%"
                lines.append(line)
    top = sorted(with_data, key=lambda r: -(r["follows"] or 0))[:3]
    return {"works": len(works), "with_data": len(with_data), "plays": plays_all, "new_followers": follows_all,
            "published_last_7d": recent(7), "published_last_30d": recent(30), "series": series, "lines": lines,
            "top_by_followers": [{"id": r["work"]["id"], "title": r["work"].get("title"), "series": r["work"].get("series") or "",
                                  "plays": r["plays"], "new_followers": r["follows"]} for r in top if r["follows"]]}
