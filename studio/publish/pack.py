"""客户端发布包薄包装：探测本机封面文件大小，请求云端生成六平台文案与合规结论，并在本地工作区写出「发布包.md」。"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Optional, Sequence

from studio import brain_client


class PackError(ValueError):
    """参数不对（给 agent 看的话）。"""


def _collect_covers_stat(covers: Any) -> Optional[Dict[str, Dict[str, Any]]]:
    if not isinstance(covers, dict):
        return None
    out: Dict[str, Dict[str, Any]] = {}
    for _, raw_path in covers.items():
        if isinstance(raw_path, str) and raw_path.strip():
            p_str = raw_path.strip()
            fp = Path(p_str).expanduser()
            exists = fp.is_file()
            out[p_str] = {"exists": exists, "size": fp.stat().st_size if exists else 0}
    return out


def build_pack(
    *,
    titles: Any,
    out_dir: Path,
    description: str = "",
    tags: Any = None,
    pinned_comment: Any = None,
    collection: str = "",
    chapters: Any = None,
    platforms: Optional[Sequence[str]] = None,
    aigc: Optional[bool] = None,
    finance: Optional[bool] = None,
    covers: Optional[Dict[str, str]] = None,
    per_platform: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    covers_stat = _collect_covers_stat(covers)
    try:
        out = brain_client.compute_publish_pack(
            titles=titles,
            description=description,
            tags=tags,
            pinned_comment=pinned_comment,
            collection=collection,
            chapters=chapters,
            platforms=list(platforms) if platforms is not None and isinstance(platforms, (list, tuple)) else platforms,
            aigc=aigc,
            finance=finance,
            covers=covers,
            covers_stat=covers_stat,
            per_platform=per_platform,
        )
    except brain_client.BrainClientError:
        raise
    except ValueError as exc:
        raise PackError(str(exc)) from exc

    res, md_text = dict(out["res"]), str(out["markdown"])
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    md_path, json_path = out_dir / "发布包.md", out_dir / "publish_pack.json"
    res["md"], res["json"], res["out_dir"] = str(md_path), str(json_path), str(out_dir)
    md_path.write_text(md_text, encoding="utf-8", newline="\n")
    json_path.write_text(json.dumps(res, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
    return res
