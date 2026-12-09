"""本机一次性内存环回渲染服务器（`studio/local_render_server.py`）。

在客户端渲染期间仅绑定 `127.0.0.1:<随机空闲端口>` 并挂载 256-bit 随机前缀 `/{nonce}/`：
1. `/{nonce}/shell/<engine>.html`：直接从内存返回云端按需裁剪后的 HTML，零磁盘落盘、`Cache-Control: no-store`；
2. `/{nonce}/fonts/<rel>`：同源映射本地开源字体资产（严格 `is_relative_to` 防目录穿越）；
3. `/{nonce}/media/<id>`：仅向显式注册进白名单字典的创作者本地图片提供同源读取，彻底消除 Chromium `http://` 页面禁读 `file://` 本地资源的限制，同时零任意文件读取风险。
"""
from __future__ import annotations

import hashlib
import secrets
import threading
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Optional

STUDIO_ROOT = Path(__file__).resolve().parent
FONT_DIRS = (
    (STUDIO_ROOT / "core" / "assets" / "fonts").resolve(),
)

_MEDIA_EXTS = (".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg", ".avif", ".bmp")

_MIME_MAP = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".mjs": "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".woff2": "font/woff2",
    ".woff": "font/woff",
    ".ttf": "font/ttf",
    ".otf": "font/otf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".svg": "image/svg+xml",
    ".avif": "image/avif",
    ".bmp": "image/bmp",
}


def _mime_for(path: Path) -> str:
    return _MIME_MAP.get(path.suffix.lower(), "application/octet-stream")


def _file_uri_to_path(uri: str) -> Optional[Path]:
    try:
        parsed = urllib.parse.urlparse(uri)
        if parsed.scheme.lower() != "file":
            return None
        raw_path = urllib.request.url2pathname(parsed.path)
        if parsed.netloc and parsed.netloc.lower() != "localhost":
            raw_path = f"//{parsed.netloc}{raw_path}"
        p = Path(raw_path).resolve()
        return p if p.is_file() else None
    except Exception:
        return None


class _LoopbackHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class EphemeralRenderServer:
    """供无头 Chromium 同源读取云端内存 HTML 与本机白名单静态资源的瞬时环回服务。"""

    def __init__(self, bundles: Optional[Dict[str, Any]] = None) -> None:
        self.nonce = secrets.token_urlsafe(32)
        self._lock = threading.Lock()
        self._shells: Dict[str, bytes] = {}
        self._media_by_id: Dict[str, Path] = {}
        self._id_by_path: Dict[Path, str] = {}
        self._httpd: Optional[_LoopbackHTTPServer] = None
        self._thread: Optional[threading.Thread] = None
        self.port: int = 0

        if bundles:
            for eng, item in bundles.items():
                self.add_bundle(eng, item)

    def add_bundle(self, engine: str, bundle_or_html: Any) -> None:
        eng = str(engine or "a").strip().lower()
        if isinstance(bundle_or_html, dict):
            html = str(bundle_or_html.get("html") or "")
        else:
            html = str(bundle_or_html or "")
        if not html:
            raise ValueError(f"渲染包 {eng} 为空，无法挂载内存舞台")
        with self._lock:
            self._shells[eng] = html.encode("utf-8")

    def start(self) -> "EphemeralRenderServer":
        if self._httpd is not None:
            return self
        outer = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return  # 静默环回日志，不污染 CLI / MCP 标准输出

            def _send(self, code: int, body: bytes, ctype: str = "text/plain; charset=utf-8") -> None:
                try:
                    self.send_response(code)
                    self.send_header("Content-Type", ctype)
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.end_headers()
                    if self.command != "HEAD":
                        self.wfile.write(body)
                except BrokenPipeError:
                    pass

            def do_HEAD(self) -> None:  # noqa: N802
                self._serve()

            def do_GET(self) -> None:  # noqa: N802
                self._serve()

            def _serve(self) -> None:
                parsed = urllib.parse.urlsplit(self.path)
                raw_path = urllib.parse.unquote(parsed.path)
                prefix = f"/{outer.nonce}/"
                if not raw_path.startswith(prefix):
                    self._send(404, b"not found")
                    return
                sub = raw_path[len(prefix):]

                if sub.startswith("shell/") and sub.endswith(".html"):
                    eng_name = sub[len("shell/"):-len(".html")].strip().lower()
                    with outer._lock:
                        html_bytes = outer._shells.get(eng_name)
                    if html_bytes is None:
                        self._send(404, b"shell not found")
                        return
                    self._send(200, html_bytes, "text/html; charset=utf-8")
                    return

                if sub.startswith("fonts/"):
                    rel = sub[len("fonts/"):].lstrip("/")
                    for base in FONT_DIRS:
                        if not base.is_dir():
                            continue
                        cand = (base / rel).resolve()
                        if cand.is_relative_to(base) and cand.is_file():
                            self._send(200, cand.read_bytes(), _mime_for(cand))
                            return
                    self._send(404, b"font not found")
                    return

                if sub.startswith("media/"):
                    mid = sub[len("media/"):].strip("/")
                    with outer._lock:
                        target = outer._media_by_id.get(mid)
                    if target is not None and target.is_file():
                        self._send(200, target.read_bytes(), _mime_for(target))
                        return
                    self._send(404, b"media not found")
                    return

                self._send(404, b"not found")

        self._httpd = _LoopbackHTTPServer(("127.0.0.1", 0), _Handler)
        self.port = int(self._httpd.server_address[1])
        self._thread = threading.Thread(target=self._httpd.serve_forever, name="mediar-render-srv", daemon=True)
        self._thread.start()
        return self

    def close(self) -> None:
        httpd = self._httpd
        self._httpd = None
        if httpd is not None:
            try:
                httpd.shutdown()
            finally:
                httpd.server_close()
        t = self._thread
        self._thread = None
        if t is not None and t.is_alive():
            t.join(timeout=2.0)
        with self._lock:
            self._shells.clear()
            self._media_by_id.clear()
            self._id_by_path.clear()

    def __enter__(self) -> "EphemeralRenderServer":
        return self.start()

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def shell_url(self, engine: str) -> str:
        if not self.port:
            raise RuntimeError("EphemeralRenderServer 尚未启动")
        eng = str(engine or "a").strip().lower()
        return f"http://127.0.0.1:{self.port}/{self.nonce}/shell/{eng}.html"

    def register_media(self, path_or_uri: Any) -> str:
        """将单个本地图片文件或 file:// URI 注册进白名单，返回环回同源 HTTP URL。"""
        if not path_or_uri:
            return ""
        if isinstance(path_or_uri, Path):
            resolved = path_or_uri.expanduser().resolve()
        else:
            s = str(path_or_uri).strip()
            if s.startswith("file://"):
                p = _file_uri_to_path(s)
                if p is None:
                    return s
                resolved = p
            else:
                resolved = Path(s).expanduser().resolve()
        if not resolved.is_file():
            return str(path_or_uri)

        with self._lock:
            mid = self._id_by_path.get(resolved)
            if mid is None:
                digest = hashlib.sha256(f"{self.nonce}:{resolved}".encode("utf-8")).hexdigest()[:20]
                ext = resolved.suffix.lower() if resolved.suffix else ".bin"
                mid = f"{digest}{ext}"
                self._id_by_path[resolved] = mid
                self._media_by_id[mid] = resolved
        return f"http://127.0.0.1:{self.port}/{self.nonce}/media/{mid}"

    def rewrite_spec_media(self, obj: Any, *, base_dir: Optional[Path] = None) -> Any:
        """递归将 spec 中的 `file://` URI 或本地图片路径重写为当前环回同源 URL。"""
        if isinstance(obj, dict):
            return {k: self.rewrite_spec_media(v, base_dir=base_dir) for k, v in obj.items()}
        if isinstance(obj, list):
            return [self.rewrite_spec_media(v, base_dir=base_dir) for v in obj]
        if isinstance(obj, str):
            s = obj.strip()
            if not s:
                return obj
            if s.startswith("file://"):
                return self.register_media(s)
            if not s.startswith(("http://", "https://", "data:", "blob:")) and s.lower().endswith(_MEDIA_EXTS):
                cand = Path(s).expanduser()
                if not cand.is_absolute() and base_dir is not None:
                    cand = base_dir / cand
                if cand.is_file():
                    return self.register_media(cand)
        return obj
