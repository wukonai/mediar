"""Automated official webpage evidence screenshot capturer (`studio/research/web_evidence.py`).

Uses zero-dependency local Chrome CDP (`studio/core/scripts/capture_web_evidence.mjs`) to capture clean,
popup-free 2x retina official web/pricing/announcement screenshots (with optional live DOM highlighting
and CSS selector clipping) directly usable by `FE_12`, `FE_13`, `FE_14`, and `FE_15`.
"""
from __future__ import annotations

import json
import urllib.parse
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from studio import CORE_ROOT, ffmpeg_compat

CAPTURE_SCRIPT = CORE_ROOT / "scripts" / "capture_web_evidence.mjs"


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
) -> Dict[str, Any]:
    """Capture a crisp 2x retina screenshot of an official webpage for video evidence overlays."""
    target_url = (url or "").strip()
    if not target_url.startswith(("http://", "https://")):
        raise ValueError(f"无效网页 URL：{url!r}")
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
    ]
    if selector:
        cmd += ["--selector", str(selector)]
    if highlight_text:
        cmd += ["--highlight", str(highlight_text)]
    if not dismiss_popups:
        cmd += ["--no-dismiss"]

    r = ffmpeg_compat.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        raise RuntimeError(f"官网证据截图失败（exit {r.returncode}）：{r.stderr[-600:] or r.stdout[-600:]}")
    raw = (r.stdout or "").strip().splitlines()[-1]
    res = json.loads(raw)
    parsed = urllib.parse.urlsplit(target_url)
    res["url"] = target_url
    res["domain"] = parsed.netloc + (parsed.path if len(parsed.path) <= 32 else parsed.path[:32] + "…")
    return res
