#!/usr/bin/env python3
"""assets_s.py — Local asset pipeline for Engine S: real news reels (yt-dlp + shot cut), web screenshots, licensed stock, AI stills.

Strictly local-first (creator files never leave this machine); uses studio.ffmpeg_compat and studio.providers.image.
"""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import os
import re
import shutil
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

from studio import CHROME_HTML_RENDERER, ffmpeg_compat

UA = "mediar-engine-s/1.4 (asset pipeline; python urllib)"
REQ_KEYS = ("ai", "stock", "shot", "news")
NEWS_WINDOW_S = 90.0
NEWS_SHOTS = 6
NEWS_MIN_S, NEWS_MAX_S = 2.0, 6.0
NEWS_SCENE = 0.30
NEWS_SEARCH_PREFIX = {"youtube": "ytsearch", "bilibili": "bilisearch"}
IMG_FILE = re.compile(r"\.(png|jpe?g|webp|gif|svg|avif|bmp)$", re.I)
URL = re.compile(r"^(file|https?|data):", re.I)
AI_SIZES = {"16x9": "1536x1024", "4x3": "1536x1024", "9x16": "1024x1536", "3x4": "1024x1536", "1x1": "1024x1024"}
AI_STYLE = (
    "Photorealistic documentary photograph, natural light, true-to-life detail. "
    "No text, letters, numbers, captions, logos or watermarks anywhere in the image."
)
FREE_LICENSE = re.compile(r"^\s*(cc0|public domain|pd\b|pd-|cc[ -]by(-sa)?[ -]\d)", re.I)
COMMONS = "https://commons.wikimedia.org/w/api.php"
THUMB_STEPS = (1280, 1920)
STILL_CLIP_S = 8.0
MIN_SIDE = 720
SOURCE_EM = 39.0
CREDIT_TAIL = "等，署名见简介"
CREDIT_KEYS = ("file", "origin", "credit", "page", "author", "license", "prompt", "source", "title", "date")


def _ssl_context() -> ssl.SSLContext:
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


SSL_CTX = _ssl_context()


def is_request(v: Any) -> bool:
    return isinstance(v, dict) and any(k in v for k in REQ_KEYS)


def user_agent() -> str:
    c = os.environ.get("WIKIMEDIA_CONTACT", "").strip()
    return f"{UA[:-1]}; {c})" if c else UA


def http(url: str, *, data: bytes | None = None, headers: dict | None = None, timeout: int = 60, retries: int = 3) -> bytes:
    h = {"User-Agent": user_agent(), **(headers or {})}
    last: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            req = urllib.request.Request(url, data=data, headers=h, method="POST" if data is not None else "GET")
            with urllib.request.urlopen(req, timeout=timeout, context=SSL_CTX) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            last = RuntimeError(f"HTTP {e.code} {url.split('?')[0]}: {e.read().decode('utf-8', 'ignore')[:300]}")
            if e.code not in (429, 500, 502, 503, 504):
                raise last from e
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            last = e
        time.sleep(2.0 * attempt)
    raise last  # type: ignore[misc]


def plain(s: str, n: int = 18) -> str:
    t = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", s or ""))).strip()
    return t if len(t) <= n else t[: n - 1] + "…"


def probe_s(p: Path) -> float:
    r = ffmpeg_compat.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(p)],
        capture_output=True, text=True,
    )
    try:
        return float(r.stdout.strip())
    except ValueError:
        return 0.0


def size_of(p: Path) -> tuple[int, int]:
    r = ffmpeg_compat.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height", "-of", "csv=p=0", str(p)],
        capture_output=True, text=True,
    )
    try:
        w, h = (int(x) for x in r.stdout.strip().split(",")[:2])
        return w, h
    except ValueError:
        return 0, 0


def run_ffmpeg(args: list[str]) -> None:
    r = ffmpeg_compat.run(["ffmpeg", "-y", "-loglevel", "error", *args], capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode:
        raise RuntimeError(f"[assets_s] ffmpeg failed: {r.stderr[-300:]}")


def tsec(v: Any) -> float:
    if v is None or v == "":
        return 0.0
    if isinstance(v, (int, float)):
        return float(v)
    s = 0.0
    for part in str(v).strip().split(":"):
        s = s * 60 + float(part)
    return s


def ytdlp(args: list[str], timeout: int = 900) -> subprocess.CompletedProcess:
    yt_bin = shutil.which("yt-dlp")
    if yt_bin:
        base_cmd = [yt_bin]
    else:
        import importlib.util
        if importlib.util.find_spec("yt_dlp") is None:
            raise RuntimeError("[assets_s] news footage needs yt-dlp installed on PATH or in Python")
        base_cmd = [sys.executable, "-m", "yt_dlp"]
    proxy = os.environ.get("NEWS_PROXY", "").strip()
    cookies = os.environ.get("NEWS_COOKIES", "").strip()
    node_bin = ffmpeg_compat.resolve("node") or shutil.which("node")
    js = os.environ.get("NEWS_JS_RUNTIME", "").strip() or ("node" if node_bin else "")
    cmd = [
        *base_cmd, "--no-warnings", "--no-playlist", "--socket-timeout", "30",
        *(["--proxy", proxy] if proxy else []),
        *(["--cookies", cookies] if cookies else []),
        *(["--js-runtimes", js] if js else []),
        *args,
    ]
    try:
        return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired as e:
        return subprocess.CompletedProcess(cmd, 124, "", f"timed out after {timeout}s: {e}")


def scene_cuts(p: Path, thr: float = NEWS_SCENE) -> list[float]:
    r = ffmpeg_compat.run(
        ["ffmpeg", "-hide_banner", "-nostats", "-i", str(p), "-an", "-vf", f"select='gt(scene,{thr})',showinfo", "-f", "null", "-"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    return sorted(float(m.group(1)) for m in re.finditer(r"pts_time:([0-9.]+)", r.stderr))


class Assets:
    def __init__(self, case: Path, offline: bool = False):
        self.case = case
        self.dir = case / "assets" / "auto"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.mpath = self.dir / "manifest.json"
        self.man = json.loads(self.mpath.read_text("utf-8")) if self.mpath.exists() else {}
        self.offline = offline or os.environ.get("MEDIAR_ASSETS_OFFLINE") == "1"
        self.fetched = 0

    def get(self, req: dict, kind: str = "image") -> dict:
        k = hashlib.sha1(json.dumps({"kind": kind, **req}, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:12]
        rec = self.man.get(k)
        if rec and (self.case / rec["file"]).exists() and not (rec.get("placeholder") and not self.offline):
            return rec
        what = req.get("shot") or req.get("news") or req.get("stock") or req.get("ai")
        print(f"[assets_s] {kind} ← {str(what)[:70]}", flush=True)
        rec = {**self.fetch(req, kind, k), "request": req}
        self.man[k] = rec
        self.fetched += 1
        self.mpath.write_text(json.dumps(self.man, ensure_ascii=False, indent=1), "utf-8")
        return rec

    def rec(self, f: Path, origin: str, **kw) -> dict:
        return {"file": f.relative_to(self.case).as_posix(), "origin": origin, **{k: v for k, v in kw.items() if v not in (None, "")}}

    def fetch(self, req: dict, kind: str, k: str) -> dict:
        if "shot" in req:
            rec = self.shot(req, k)
            return self.still_clip(rec, k) if kind == "video" else rec
        if "news" in req:
            rec = self.news(req, k)
            return self.frame_of(rec, k) if kind == "image" else rec
        why = ""
        if "stock" in req:
            rec = self.stock(req, kind, k)
            if rec:
                return rec
            why = f"no freely licensed media for “{req['stock']}”"
        if "ai" in req:
            rec = self.ai(req, k)
            return self.still_clip(rec, k) if kind == "video" else rec
        raise RuntimeError(f"[assets_s] {why or 'unsupported request'}")

    def ai(self, req: dict, k: str) -> dict:
        size = AI_SIZES.get(str(req.get("aspect", "16x9")).replace(":", "x"), "1536x1024")
        f = self.dir / f"{k}.png"
        if self.offline:
            self.placeholder(f, size, k)
            return self.rec(f, "ai", source="offline placeholder", prompt=req["ai"], placeholder=True)
        from studio.providers.image import generate_image
        prompt = req["ai"] if req.get("style") == "raw" else f"{req['ai']}\n\n{AI_STYLE}"
        info = generate_image(prompt=prompt, out_path=f, size=size, quality=req.get("quality", "high"))
        return self.rec(f, "ai", source=str(info.get("model") or "ai"), prompt=req["ai"])

    def placeholder(self, f: Path, size: str, k: str) -> None:
        h = int(k, 16)
        c0, c1 = f"0x{h & 0xFFFFFF:06x}", f"0x{(h >> 24) & 0xFFFFFF:06x}"
        run_ffmpeg(["-f", "lavfi", "-i", f"gradients=s={size}:c0={c0}:c1={c1}:speed=0:seed={h % 1000}", "-frames:v", "1", str(f)])

    def stock(self, req: dict, kind: str, k: str) -> dict | None:
        q = req["stock"]
        pexels_key = os.environ.get("PEXELS_API_KEY", "").strip()
        srcs = [req["from"]] if req.get("from") else (["commons", "pexels"] if pexels_key else ["commons"])
        if kind == "video":
            for s in srcs:
                rec = (self.commons_video if s == "commons" else self.pexels_video)(q, k, pexels_key)
                if rec:
                    return rec
        for s in srcs:
            rec = (self.commons_photo if s == "commons" else self.pexels_photo)(q, k, req, MIN_SIDE if kind == "video" else 0, pexels_key)
            if rec:
                return self.still_clip(rec, k) if kind == "video" else rec
        return None

    def commons_search(self, q: str, filetype: str):
        params = {"action": "query", "format": "json", "generator": "search", "gsrsearch": f"{q} filetype:{filetype}",
                  "gsrnamespace": "6", "gsrlimit": "20"}
        if filetype == "video":
            params.update(prop="videoinfo", viprop="url|size|mime|extmetadata|user|derivatives")
        else:
            params.update(prop="imageinfo", iiprop="url|size|mime|extmetadata|user")
        d = json.loads(http(COMMONS + "?" + urllib.parse.urlencode(params)))
        for p in sorted(((d.get("query") or {}).get("pages") or {}).values(), key=lambda p: p.get("index", 0)):
            ii = (p.get("videoinfo") or p.get("imageinfo") or [{}])[0]
            meta = ii.get("extmetadata") or {}
            lic = plain((meta.get("LicenseShortName") or {}).get("value", ""), 40)
            if FREE_LICENSE.match(lic):
                who = next((plain((meta.get(f) or {}).get("value", "")) for f in ("Attribution", "Artist")
                            if plain((meta.get(f) or {}).get("value", ""))), "") or plain(ii.get("user", ""))
                yield ii, lic, who

    @staticmethod
    def commons_credit(author: str, lic: str) -> str:
        if re.match(r"^\s*(cc0|public domain|pd)", lic, re.I):
            return "Wikimedia Commons"
        return f"{author or 'Wikimedia Commons'}／{lic}"

    @staticmethod
    def commons_thumb(url: str, width: int) -> str:
        path = urllib.parse.urlparse(url).path
        head, name = path.rsplit("/", 1)
        step = max([s for s in THUMB_STEPS if s < width] or [THUMB_STEPS[0]])
        return f"https://thumb.wikimedia.org{head.replace('/commons/', '/commons/thumb/', 1)}/{name}/{step}px-{name}"

    def commons_photo(self, q: str, k: str, req: dict, min_side: int = 0, _pk: str = "") -> dict | None:
        for ii, lic, author in self.commons_search(q, "bitmap"):
            w, h = ii.get("width", 0), ii.get("height", 0)
            if ii.get("mime") not in ("image/jpeg", "image/png") or w <= THUMB_STEPS[0] or not 0.4 <= w / max(h, 1) <= 2.6:
                continue
            step = max([s for s in THUMB_STEPS if s < w] or [THUMB_STEPS[0]])
            if min(step, h * step / w) < min_side:
                continue
            f = self.dir / f"{k}{'.png' if ii['mime'] == 'image/png' else '.jpg'}"
            try:
                f.write_bytes(http(self.commons_thumb(ii["url"], w), timeout=180))
            except Exception:
                continue
            return self.rec(f, "stock", source="Wikimedia Commons", page=ii.get("descriptionurl"), author=author, license=lic,
                            query=q, credit=self.commons_credit(author, lic))
        return None

    def commons_video(self, q: str, k: str, _pk: str = "") -> dict | None:
        for ii, lic, author in self.commons_search(q, "video"):
            der = [d for d in ii.get("derivatives") or [] if str(d.get("type", "")).startswith("video/webm")
                   and MIN_SIDE <= min(d.get("width") or 0, d.get("height") or 0) <= 1080]
            if der:
                url = max(der, key=lambda d: min(d["width"], d["height"]))["src"]
            elif (str(ii.get("mime", "")).startswith("video/") and ii.get("size", 0) <= 150e6
                  and min(ii.get("width", 0), ii.get("height", 0)) >= MIN_SIDE):
                url = ii["url"]
            else:
                continue
            try:
                f = self.footage(url, k)
            except Exception:
                continue
            if f:
                return self.rec(f, "stock", source="Wikimedia Commons", page=ii.get("descriptionurl"), author=author, license=lic,
                                query=q, credit=self.commons_credit(author, lic))
        return None

    def pexels_photo(self, q: str, k: str, req: dict, min_side: int = 0, pexels_key: str = "") -> dict | None:
        if not pexels_key:
            return None
        orient = {"9x16": "portrait", "3x4": "portrait", "1x1": "square"}.get(str(req.get("aspect", "")), "landscape")
        data = json.loads(http("https://api.pexels.com/v1/search?" + urllib.parse.urlencode({"query": q, "per_page": 15, "orientation": orient}),
                               headers={"Authorization": pexels_key}))
        for ph in data.get("photos", []):
            if ph.get("width", 0) < 1600:
                continue
            f = self.dir / f"{k}.jpg"
            try:
                f.write_bytes(http(ph["src"].get("large2x") or ph["src"]["original"], timeout=180))
            except Exception:
                continue
            if min(size_of(f)) < min_side:
                f.unlink(missing_ok=True)
                continue
            who = plain(ph.get("photographer", ""))
            return self.rec(f, "stock", source="Pexels", page=ph.get("url"), author=who, license="Pexels License", query=q,
                            credit=f"{who}／Pexels" if who else "Pexels")
        return None

    def pexels_video(self, q: str, k: str, pexels_key: str = "") -> dict | None:
        if not pexels_key:
            return None
        data = json.loads(http("https://api.pexels.com/videos/search?" + urllib.parse.urlencode({"query": q, "per_page": 10, "orientation": "landscape"}),
                               headers={"Authorization": pexels_key}))
        for v in data.get("videos", []):
            files = [x for x in v.get("video_files", []) if x.get("file_type") == "video/mp4" and min(x.get("width") or 0, x.get("height") or 0) >= MIN_SIDE]
            if v.get("duration", 0) < 5 or not files:
                continue
            try:
                f = self.footage(min(files, key=lambda x: abs((x.get("width") or 0) - 1920))["link"], k)
            except Exception:
                continue
            if f:
                who = plain((v.get("user") or {}).get("name", ""))
                return self.rec(f, "stock", source="Pexels", page=v.get("url"), author=who, license="Pexels License", query=q,
                                credit=f"{who}／Pexels" if who else "Pexels")
        return None

    def footage(self, url: str, k: str) -> Path | None:
        raw, f = self.dir / f"{k}.src", self.dir / f"{k}.mp4"
        raw.write_bytes(http(url, timeout=900, retries=2))
        try:
            run_ffmpeg(["-i", str(raw), "-t", "30", "-an", "-vf", "scale='min(1920,iw)':-2,fps=30", "-c:v", "libx264",
                        "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p", str(f)])
        finally:
            raw.unlink(missing_ok=True)
        if probe_s(f) < 4 or min(size_of(f)) < MIN_SIDE:
            f.unlink(missing_ok=True)
            return None
        return f

    def still_clip(self, rec: dict, k: str) -> dict:
        src = self.case / rec["file"]
        w, h = size_of(src)
        if min(w, h) < MIN_SIDE:
            raise RuntimeError(f"[assets_s] {rec['file']} is {w}×{h} (< 720p)")
        W, H = (1080, 1920) if h > w else (1920, 1080)
        f = self.dir / f"{k}_still.mp4"
        run_ffmpeg(["-loop", "1", "-i", str(src), "-t", f"{STILL_CLIP_S}", "-r", "30",
                    "-vf", f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H}",
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "16", "-pix_fmt", "yuv420p", str(f)])
        return {**rec, "file": f.relative_to(self.case).as_posix(), "still": True, "picture": rec["file"]}

    def pick_news(self, spec: dict) -> dict:
        if spec.get("url"):
            r = ytdlp(["-J", spec["url"]], timeout=240)
            if r.returncode:
                raise RuntimeError(f"[assets_s] news video not readable: {spec['url']}: {(r.stderr or r.stdout).strip()[-300:]}")
            return json.loads(r.stdout)
        q = str(spec.get("search") or "").strip()
        if not q:
            raise RuntimeError('[assets_s] "news" needs a URL or search words')
        sites = [spec["site"]] if spec.get("site") else [s.strip() for s in (os.environ.get("NEWS_SEARCH") or "youtube,bilibili").split(",") if s.strip()]
        errs = []
        for site in sites:
            pre = NEWS_SEARCH_PREFIX.get(site)
            if not pre:
                continue
            r = ytdlp(["--flat-playlist", "-J", f"{pre}8:{q}"], timeout=180)
            if r.returncode:
                errs.append(f"{site}: {(r.stderr or r.stdout).strip()[-160:]}")
                continue
            chan = str(spec.get("channel") or "").lower()
            last_err = ""
            for e in json.loads(r.stdout).get("entries") or []:
                if not e:
                    continue
                d = e.get("duration") or 0
                url = e.get("url") or e.get("webpage_url")
                who = f"{e.get('channel') or ''} {e.get('uploader') or ''}".lower()
                if (d and not 20 <= d <= 1500) or not url or (chan and chan not in who):
                    continue
                r2 = ytdlp(["-J", url], timeout=180)
                if r2.returncode:
                    last_err = (r2.stderr or r2.stdout).strip()
                    continue
                info = json.loads(r2.stdout)
                side = max((min(f.get("width") or f.get("height") or 0, f.get("height") or 0)
                            for f in info.get("formats") or [] if f.get("vcodec") not in (None, "none")), default=0)
                if side >= MIN_SIDE:
                    return info
            errs.append(f"{site}: no 720p+ hit ({last_err[-100:]})")
        raise RuntimeError(f"[assets_s] no news video for “{q}”: {'; '.join(errs)}")

    def news(self, req: dict, k: str) -> dict:
        raw = req["news"]
        spec = dict(raw) if isinstance(raw, dict) else ({"url": raw} if re.match(r"^https?://", str(raw)) else {"search": raw})
        for key in ("site", "channel"):
            if req.get(key) and key not in spec:
                spec[key] = req[key]
        info = self.pick_news(spec)
        url = info.get("webpage_url") or spec.get("url")
        dur = float(info.get("duration") or 0)
        w0 = tsec(req.get("from", spec.get("from", 0)))
        to = req.get("to", spec.get("to"))
        w1 = tsec(to) if to not in (None, "") else w0 + NEWS_WINDOW_S
        if dur:
            w1 = min(w1, dur)
        if w1 - w0 < NEWS_MIN_S:
            raise RuntimeError(f"[assets_s] news window {w0:.1f}–{w1:.1f}s too short for {url}")
        for old in self.dir.glob(f"{k}.src.*"):
            old.unlink(missing_ok=True)
        fmt = "bv*[height>=720][height<=1080][vcodec!=none]/bv*[height>=720]/b[height>=720]/b"
        r = ytdlp(["-f", fmt, "--download-sections", f"*{w0:.2f}-{w1:.2f}", "-o", str(self.dir / f"{k}.src.%(ext)s"), url])
        src = next(iter(sorted(self.dir.glob(f"{k}.src.*"))), None)
        if r.returncode or src is None:
            raise RuntimeError(f"[assets_s] news download failed for {url}: {(r.stderr or r.stdout).strip()[-300:]}")
        win = self.dir / f"{k}_win.mp4"
        try:
            run_ffmpeg(["-i", str(src), "-an", "-vf", "scale='min(1920,iw)':-2,fps=30", "-c:v", "libx264", "-preset", "veryfast",
                        "-crf", "18", "-pix_fmt", "yuv420p", str(win)])
        finally:
            src.unlink(missing_ok=True)
        L, (w, h) = probe_s(win), size_of(win)
        if min(w, h) < MIN_SIDE:
            win.unlink(missing_ok=True)
            raise RuntimeError(f"[assets_s] {url} came down at {w}×{h} (< 720p)")
        bounds = [0.0, *[c for c in scene_cuts(win) if 0.3 < c < L - 0.3], L]
        spans = []
        for a, b in zip(bounds, bounds[1:]):
            if b - a < NEWS_MIN_S + 0.3:
                continue
            spans.append((a + 0.15, min(b - 0.15, a + 0.15 + NEWS_MAX_S)))
            if b - a >= 2.5 * NEWS_MAX_S:
                m = (a + b) / 2
                spans.append((m, min(b - 0.15, m + NEWS_MAX_S)))
        spans = sorted(spans)[: int(req.get("shots", spec.get("shots", NEWS_SHOTS)))]
        if not spans:
            win.unlink(missing_ok=True)
            raise RuntimeError(f"[assets_s] {url}: no camera take >= {NEWS_MIN_S}s in {w0:.0f}–{w1:.0f}s")
        shots = []
        for i, (a, b) in enumerate(spans, 1):
            f = self.dir / f"{k}_{i}.mp4"
            run_ffmpeg(["-ss", f"{a:.3f}", "-i", str(win), "-t", f"{b - a:.3f}", "-an", "-c:v", "libx264", "-preset", "veryfast",
                        "-crf", "18", "-pix_fmt", "yuv420p", str(f)])
            shots.append({"file": f.relative_to(self.case).as_posix(), "src_t0": round(w0 + a, 2), "dur": round(b - a, 2)})
        win.unlink(missing_ok=True)
        ch = plain(info.get("channel") or info.get("uploader") or "", 24)
        return self.rec(
            self.case / shots[0]["file"], "news",
            source=ch or urllib.parse.urlparse(url).netloc.removeprefix("www."),
            page=url, author=ch, title=plain(info.get("title") or "", 60), date=info.get("upload_date"),
            query=spec.get("search"), shots=shots,
        )

    def frame_of(self, rec: dict, k: str) -> dict:
        src = self.case / rec["file"]
        f = self.dir / f"{k}_frame.jpg"
        run_ffmpeg(["-ss", f"{max(0.0, probe_s(src) / 2):.2f}", "-i", str(src), "-frames:v", "1", "-q:v", "2", str(f)])
        return {**rec, "file": f.relative_to(self.case).as_posix(), "frame": True}

    def shot(self, req: dict, k: str) -> dict:
        url = req["shot"]
        if not re.match(r"^https?://", url):
            raise RuntimeError(f'[assets_s] "shot" needs an http(s) URL: {url}')
        f = self.dir / f"{k}.png"
        job = {
            "mode": "shot",
            "url": url,
            "outPng": str(f),
            "width": int(req.get("width", 1280)),
            "maxHeight": int(req.get("max_height", 2400)),
            "selector": req.get("selector"),
            "hide": req.get("hide") or [],
            "waitS": float(req.get("wait_s", 2.0)),
        }
        node_bin = ffmpeg_compat.resolve("node") or "node"
        with tempfile.TemporaryDirectory() as td:
            jp = Path(td) / "jobs.json"
            jp.write_text(json.dumps([job]), "utf-8")
            r = ffmpeg_compat.run([node_bin, str(CHROME_HTML_RENDERER), "--jobs", str(jp), "--concurrency", "1"],
                                  capture_output=True, text=True, encoding="utf-8", errors="replace")
        if r.returncode or not f.exists():
            raise RuntimeError(f"[assets_s] screenshot failed for {url}: {(r.stderr or r.stdout)[-400:]}")
        dom = urllib.parse.urlparse(url).netloc.removeprefix("www.")
        return self.rec(f, "shot", source=url, page=url, credit=f"截图 {dom}")


def credit_of(rec: dict) -> str | None:
    o, src = rec.get("origin"), rec.get("source")
    if o == "shot":
        return "截图 " + urllib.parse.urlparse(rec.get("page") or "").netloc.removeprefix("www.")
    if o == "news":
        d = str(rec.get("date") or "")
        return (src or "新闻画面") + (f" {d[:4]}.{d[4:6]}.{d[6:8]}" if len(d) == 8 and d.isdigit() else "")
    if o == "stock" and src == "Wikimedia Commons":
        return Assets.commons_credit(rec.get("author", ""), rec.get("license", ""))
    if o == "stock" and src == "Pexels":
        return f"{rec['author']}／Pexels" if rec.get("author") else "Pexels"
    if o == "stock" and src in ("Mixkit", "NASA"):
        return src
    if o == "stock" and rec.get("author"):
        return f"{rec['author']}／{rec.get('license') or src or '授权'}"
    return None


def em(s: str) -> float:
    w = 0.0
    for ch in s:
        if ord(ch) >= 0x2E80:
            w += 1.03
        elif ch.isupper():
            w += 0.72
        elif ch.isdigit():
            w += 0.62
        elif ch in " .,:;'|!()[]-/·":
            w += 0.33
        else:
            w += 0.56
    return w


def credit_line(assets: list[dict], src: str = "") -> str:
    seen: list[str] = []
    for a in assets:
        c = a.get("credit")
        if c and c not in seen:
            seen.append(c)
    if not seen:
        return ""
    head = f"{src} ｜ 画面：" if src else "来源：画面："
    for n in range(len(seen), 0, -1):
        line = head + "、".join(seen[:n]) + (CREDIT_TAIL if n < len(seen) else "")
        if em(line) <= SOURCE_EM:
            return line
    line = head + "署名见简介"
    return line if em(line) <= SOURCE_EM else src


def about_words(c: dict) -> list[str]:
    if "about" in c:
        a = c["about"]
        a = re.split(r"[\s,，、/|]+", a) if isinstance(a, str) else (a or [])
        return [w.strip() for w in a if w and w.strip()]
    n = c.get("news")
    q = n.get("search") if isinstance(n, dict) else (n if isinstance(n, str) and not re.match(r"^https?://", n) else "")
    return [w for w in re.split(r"[\s,，、/|]+", q or "") if len(w) >= 2]


def resolve(spec: dict, clips: dict, case: Path, offline: bool = False, fetch_all: bool = False) -> dict:
    A = Assets(case, offline)
    clip_rec: dict[str, dict] = {}
    used = {s.get("clip") for seg in spec.get("segments", {}).values() for st in seg.get("stages", [])
            for c in st.get("cutaways") or [] for s in (c.get("shots") or [c])}
    used |= {s.get("clip") for seg in spec.get("segments", {}).values() for st in seg.get("stages", [])
             if isinstance(st.get("bg"), list) for s in st["bg"] if isinstance(s, dict)}
    wanted = lambda cid: cid in used or any(str(u).startswith(f"{cid}.") for u in used if u)
    expanded: list[dict] = []
    for c in clips.get("clips", []):
        expanded.append(c)
        if not wanted(c.get("id")) and not fetch_all:
            continue
        if is_request(c) and not (c.get("path") and (case / c["path"]).exists()):
            try:
                rec = A.get({k: v for k, v in c.items() if k not in ("id", "path", "note", "about", "alias", "reel", "source")}, "video")
                if c.get("source"):
                    rec = {**rec, "source": c["source"]}
            except Exception as e:
                if wanted(c.get("id")):
                    raise
                print(f"[assets_s] pool clip {c.get('id')} skipped: {e}", flush=True)
                continue
            if rec.get("origin") == "news":
                about = about_words(c)
                c.update(path=rec["shots"][0]["file"], alias=True, about=about)
                clip_rec[c["id"]] = {**rec, "file": rec["shots"][0]["file"]}
                for i, s in enumerate(rec["shots"], 1):
                    sid = f"{c['id']}.{i}"
                    expanded.append({"id": sid, "path": s["file"], "origin": "news", "about": about, "reel": c["id"]})
                    clip_rec[sid] = {**rec, "file": s["file"]}
                continue
            c["path"] = rec["file"]
            clip_rec[c["id"]] = rec
        elif c.get("path"):
            clip_rec[c["id"]] = {
                "file": c["path"],
                "origin": c.get("origin", "user"),
                **{k: c[k] for k in ("page", "author", "license", "source", "prompt", "still", "title", "date") if c.get(k)},
            }
    clips["clips"] = expanded
    every: list[dict] = []
    KEEP = ("file", "origin", "placeholder", "page", "author", "license", "prompt", "still", "source", "title", "date")

    def walk(o, path: str, out: list):
        if is_request(o):
            rec = A.get(o, "image")
            out.append({"key": path, **{k: rec[k] for k in KEEP if k in rec and k != "still"},
                        **({"credit": credit_of(rec)} if credit_of(rec) else {})})
            return rec["file"]
        if isinstance(o, dict):
            return {k: walk(v, f"{path}.{k}" if path else k, out) for k, v in o.items()}
        if isinstance(o, list):
            return [walk(v, f"{path}[{i}]", out) for i, v in enumerate(o)]
        if isinstance(o, str) and IMG_FILE.search(o) and not URL.match(o):
            out.append({"key": path, "file": o, "origin": "user"})
        return o

    for seg in spec.get("segments", {}).values():
        for st in seg.get("stages", []):
            assets: list[dict] = []
            if "props" in st:
                st["props"] = walk(st["props"], "", assets)
            for c in st.get("cutaways") or []:
                lower = bool(c.get("lower")) or any(s.get("lower") for s in c.get("shots") or [])
                for s in c.get("shots") or [c]:
                    r = clip_rec.get(s.get("clip"))
                    if r:
                        assets.append({"key": "cutaway", "clip": s.get("clip"), "lower": lower,
                                       **{k: r[k] for k in KEEP if k in r},
                                       **({"credit": credit_of(r)} if credit_of(r) else {})})
            st["_assets"] = assets
            every += assets
            line = credit_line(assets, st.get("source", ""))
            if line:
                st["source"] = line
    credits, seen = [], set()
    for a in every:
        if a.get("origin") in ("ai", "stock", "shot", "news") and a["file"] not in seen:
            seen.add(a["file"])
            credits.append({k: a[k] for k in CREDIT_KEYS if k in a})
    origins: dict[str, int] = {}
    for a in credits:
        origins[a["origin"]] = origins.get(a["origin"], 0) + 1
    return {"fetched": A.fetched, "credits": credits, "origins": origins, "clips": clip_rec}


def credits_text(credits: list[dict]) -> str:
    lines = ["画面来源"]
    for c in credits:
        if c["origin"] == "ai":
            lines.append(f"- AI 生成示意：{c.get('prompt', '')[:60]}")
        elif c["origin"] == "shot":
            lines.append(f"- 网页截图：{c.get('page', '')}")
        elif c["origin"] == "news":
            d = str(c.get("date") or "")
            when = f"{d[:4]}-{d[4:6]}-{d[6:8]}" if len(d) == 8 and d.isdigit() else d
            lines.append(f"- 新闻画面：{c.get('source') or c.get('author') or ''} · {c.get('title', '')} · {when} · {c.get('page', '')}")
        else:
            lines.append(f"- {c.get('author') or '佚名'} · {c.get('license', '')} · {c.get('page', '')}")
    return "\n".join(lines) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description="fetch every asset request of an Engine S spec ahead of the render")
    ap.add_argument("--case", required=True)
    ap.add_argument("--spec", default="engine_s_spec.json")
    ap.add_argument("--offline", action="store_true")
    a = ap.parse_args()
    case = Path(a.case).resolve()
    spec = json.loads((case / a.spec).read_text("utf-8"))
    clips = json.loads((case / "clips.json").read_text("utf-8")) if (case / "clips.json").exists() else {"clips": []}
    info = resolve(spec, clips, case, a.offline)
    print(json.dumps({"fetched": info["fetched"], "origins": info["origins"]}, ensure_ascii=False))
    sys.stdout.write(credits_text(info["credits"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
