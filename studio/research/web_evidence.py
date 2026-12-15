"""Automated official webpage evidence screenshot capturer (`studio/research/web_evidence.py`).

Uses zero-dependency local Chrome CDP (`studio/core/scripts/capture_web_evidence.mjs`) to capture clean,
popup-free 2x retina official web/pricing/announcement screenshots (with optional live DOM highlighting
and CSS selector clipping) directly usable by `FE_12`, `FE_13`, `FE_14`, and `FE_15`.
"""
from __future__ import annotations

import hashlib
import json
import subprocess
from datetime import datetime, timezone
import urllib.parse
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from studio import CORE_ROOT, ffmpeg_compat

CAPTURE_SCRIPT = CORE_ROOT / "scripts" / "capture_web_evidence.mjs"
EVIDENCE_SCHEMA = "mediar.research-evidence/1"


def capture_web_evidence(
    url: str,
    out_png: str | Path,
    *,
    selector: Optional[str] = None,
    highlight_text: Optional[str] = None,
    dismiss_popups: bool = True,
    viewport: Tuple[int, int] = (1440, 960),
    device_scale: float = 2.0,
    wait_ms: int = 2500,
    ready_selector: Optional[str] = None,
    timeout_ms: int = 45_000,
) -> Dict[str, Any]:
    """Capture a crisp 2x retina screenshot and retain enough provenance to audit it later."""
    target_url = (url or "").strip()
    if not target_url.startswith(("http://", "https://")):
        raise ValueError(f"无效网页 URL：{url!r}")
    if int(wait_ms) < 0:
        raise ValueError("wait_ms 不能小于 0")
    if int(timeout_ms) < 1_000:
        raise ValueError("timeout_ms 不能小于 1000")
    out_path = Path(out_png).expanduser().resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)

    node_bin = ffmpeg_compat.resolve("node") or "node"
    cmd = [
        node_bin,
        str(CAPTURE_SCRIPT),
        "--url", target_url,
        "--out", str(out_path),
        "--width", str(int(viewport[0])),
        "--height", str(int(viewport[1])),
        "--scale", str(float(device_scale)),
        "--wait-ms", str(int(wait_ms)),
        "--timeout-ms", str(int(timeout_ms)),
    ]
    if selector:
        cmd += ["--selector", str(selector)]
    if highlight_text:
        cmd += ["--highlight", str(highlight_text)]
    if ready_selector:
        cmd += ["--ready-selector", str(ready_selector)]
    if not dismiss_popups:
        cmd += ["--no-dismiss"]

    try:
        r = ffmpeg_compat.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=max(5.0, int(timeout_ms) / 1000.0 + 5.0),
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"官网证据截图超时（{timeout_ms}ms）：{target_url}") from exc
    if r.returncode != 0:
        raise RuntimeError(f"官网证据截图失败（exit {r.returncode}）：{r.stderr[-600:] or r.stdout[-600:]}")
    raw = (r.stdout or "").strip().splitlines()[-1]
    res = json.loads(raw)
    status = res.get("http_status")
    if isinstance(status, int) and status >= 400:
        out_path.unlink(missing_ok=True)
        raise RuntimeError(f"官网证据截图失败：网页返回 HTTP {status}（{res.get('title') or '无标题'}），截到的是错误页，不能当证据：{target_url}")
    parsed = urllib.parse.urlsplit(target_url)
    if not out_path.is_file() or out_path.stat().st_size == 0:
        raise RuntimeError(f"官网证据截图没有生成有效图片：{out_path}")
    screenshot_sha256 = hashlib.sha256(out_path.read_bytes()).hexdigest()
    excerpt = str(res.get("content_excerpt") or "")
    res["url"] = target_url
    res["out_path"] = str(out_path)
    res["domain"] = parsed.netloc + (parsed.path if len(parsed.path) <= 32 else parsed.path[:32] + "…")
    res["schema"] = EVIDENCE_SCHEMA
    res["source_type"] = "webpage"
    res["evidence_type"] = "screenshot"
    res["retrieved_at"] = datetime.now(timezone.utc).isoformat()
    res["screenshot_sha256"] = screenshot_sha256
    res["content_sha256"] = hashlib.sha256(excerpt.encode("utf-8")).hexdigest() if excerpt else None
    res["content_hash_scope"] = res.get("content_hash_scope") or "excerpt_4000_chars"
    warnings = list(res.get("warnings") or [])
    target_found = res.get("target_found", True) is not False
    ready_found = res.get("ready_selector_found", True) is not False
    res["warnings"] = warnings
    res["confidence"] = "medium" if target_found and ready_found and not warnings else "low"
    res["confidence_basis"] = "capture_completeness"
    res["evidence_id"] = f"web:{screenshot_sha256[:16]}"
    res["source"] = {
        "schema": EVIDENCE_SCHEMA,
        "source_type": "webpage",
        "url": target_url,
        "canonical_url": res.get("canonical_url") or res.get("final_url") or target_url,
        "retrieved_at": res["retrieved_at"],
        "screenshot_sha256": screenshot_sha256,
        "content_sha256": res["content_sha256"],
        "content_hash_scope": res["content_hash_scope"],
        "evidence_id": res["evidence_id"],
    }
    return res
