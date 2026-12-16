"""mediar 工作区（开发文档 R-7）：Studio 工具不给输出位置时，成片、封面、配音、素材放在哪。

工作区按顺序取：环境变量 `MEDIAR_WORKSPACE` → 宿主启动时传的 `--workspace`（`mediar_mcp.py`、`mediar mcp`）→
创作者在首次启动引导里选的（`MEDIAR_HOME/settings.json` 的 `workspace`，开发文档 S-6，`mediar setup workspace <目录>`）→ `~/Mediar`。
每次现读 settings.json：引导里改了，已经在跑的 MCP 服务下一次出东西就放到新位置。
不用进程的当前目录：贾维斯起 MCP 服务时的当前目录是贾维斯自己的启动目录，不是会话选的工作区，桌面版里可能是安装目录。
每次出东西在工作区下按种类分一层（`videos/`、`covers/`……），再建一个「时刻-名字」的新子目录，不覆盖以前的。
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any, Dict, Optional

KINDS = ("videos", "previews", "covers", "media", "footage", "audio", "avatar", "research", "publish", "support")


def settings_path() -> Path:
    """mediar 自己的偏好设置（不放凭据）：MEDIAR_HOME/settings.json。"""
    from studio.runtime import get_mediar_home
    return Path(get_mediar_home()) / "settings.json"


def load_settings() -> Dict[str, Any]:
    try:
        doc = json.loads(settings_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


def saved_workspace() -> Optional[str]:
    v = load_settings().get("workspace")
    return v.strip() if isinstance(v, str) and v.strip() else None


def workspace_info(explicit: Optional[str] = None) -> Dict[str, Any]:
    """工作区在哪、从哪来的：source 是 env（MEDIAR_WORKSPACE）/ flag（--workspace）/ saved（引导里选的）/ default（~/Mediar）。"""
    for source, cand in (("env", os.environ.get("MEDIAR_WORKSPACE", "").strip()), ("flag", (explicit or "").strip()),
                         ("saved", saved_workspace() or "")):
        if cand:
            return {"path": Path(cand).expanduser().resolve(), "source": source}
    return {"path": (Path.home() / "Mediar").resolve(), "source": "default"}


def get_workspace(explicit: Optional[str] = None) -> Path:
    """工作区的绝对路径（不建目录）。explicit 是宿主传进来的 `--workspace`。"""
    return workspace_info(explicit)["path"]


class WorkspaceError(ValueError):
    pass


def check_workspace(path: str) -> Path:
    """创作者选的工作区能不能用：要绝对路径（可以用 ~），不能是根目录、家目录本身、mediar 自己的目录。不建目录。"""
    raw = str(path or "").strip()
    if not raw:
        raise WorkspaceError("没给文件夹")
    if len(raw) > 1024 or "\0" in raw:
        raise WorkspaceError("文件夹路径太长或者有不能用的字")
    p = Path(raw).expanduser()
    if not p.is_absolute():
        raise WorkspaceError(f"要写完整的位置（比如 {Path.home() / 'Mediar'}），不认相对路径：{raw}")
    p = p.resolve()
    from studio.runtime import get_mediar_home
    home, mh = Path.home().resolve(), Path(get_mediar_home()).resolve()
    if p == Path(p.anchor):
        raise WorkspaceError(f"不能直接用磁盘的根目录 {p}：在下面建一个文件夹")
    if p == home:
        raise WorkspaceError(f"不能直接用家目录 {p}：成片会和别的东西混在一起，在下面建一个文件夹（比如 {home / 'Mediar'}）")
    if p == mh or mh in p.parents:
        raise WorkspaceError(f"{p} 在 mediar 自己的目录（{mh}）里，换个地方")
    if p.exists() and not p.is_dir():
        raise WorkspaceError(f"{p} 是个文件，不是文件夹")
    return p


def save_workspace(path: str) -> Path:
    """记下创作者选的工作区：检查、建好目录、试写一下，再写进 settings.json（先写临时文件再改名）。返回绝对路径。"""
    p = check_workspace(path)
    try:
        p.mkdir(parents=True, exist_ok=True)
        probe = p / f".mediar-write-test-{os.getpid()}"
        probe.write_text("", encoding="utf-8")
        probe.unlink()
    except OSError as e:
        raise WorkspaceError(f"{p} 建不了或写不进去：{e.strerror or e}") from e
    doc = load_settings()
    doc["workspace"] = str(p)
    sp = settings_path()
    sp.parent.mkdir(parents=True, exist_ok=True)
    tmp = sp.with_name(f".{sp.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    os.replace(tmp, sp)
    return p


def slug(label: str, limit: int = 24) -> str:
    """目录名里用的名字：留汉字、字母、数字，别的换成「-」，最长 limit 个字。"""
    s = re.sub(r"[^\w一-鿿]+", "-", str(label or ""), flags=re.UNICODE).strip("-_")
    return s[:limit].strip("-_")


def new_output_dir(kind: str, label: str = "", explicit: Optional[str] = None) -> Path:
    """在工作区的 kind 子目录下新建一个「YYYYmmdd-HHMMSS-名字」目录并返回；同一秒建第二个时加 -2、-3。"""
    if kind not in KINDS:
        raise ValueError(f"不认识的输出种类：{kind}")
    base = get_workspace(explicit) / kind
    name = time.strftime("%Y%m%d-%H%M%S") + (f"-{slug(label)}" if slug(label) else "")
    base.mkdir(parents=True, exist_ok=True)
    for i in range(1, 1000):
        d = base / (name if i == 1 else f"{name}-{i}")
        try:
            d.mkdir()
            return d
        except FileExistsError:
            continue
    raise OSError(f"{base} 里同名目录太多")


def new_output_file(kind: str, stem: str, suffix: str, explicit: Optional[str] = None) -> Path:
    """工作区里一个新的输出文件路径：<工作区>/<kind>/<时刻-名字>/<stem><suffix>（目录建好，文件不建）。"""
    return new_output_dir(kind, stem, explicit) / f"{slug(stem) or kind}{suffix}"
