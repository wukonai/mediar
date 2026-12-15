"""Unified Runtime & LGPL Codec Resolver for mediar-runtime (One Core, Three Surfaces).

找二进制的顺序，每一级在 runtime_doctor() 的 sources 里记成一种来源：
1. 环境变量（`MEDIAR_FFMPEG_BIN`、`MEDIAR_CHROME_BIN`、`MEDIAR_NODE_BIN`、`FILMCRAFT_CLI` 等）→ `env:<变量名>`
2. 安装包自带的（`MEDIAR_RUNTIME_ROOT` 或 `<mediar>/runtime/`）→ `bundled`
3. 按需装的组件（`studio/components.py`：`MEDIAR_HOME/runtime/<组件>/<current.json 记的版本>/`，开发文档 R-1；
   以及旧的 `MEDIAR_HOME/runtime/<名字>/` 平铺目录）→ `managed`
4. `<mediar>/bin/`（仓库检出里算 `dev`，装好的 core 里算 `bundled`）和仓库的 `tools/` → `dev`
5. PATH 和系统默认安装位置 → `system`；都没有 → `missing`

Also implements LGPL-first H.264 hardware encoder selection (macOS VideoToolbox / Windows Media Foundation
-> BSD OpenH264 -> dev-only libx264 fallback) to keep commercial bundles free of GPL libx264 entanglement.
"""
from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from studio import REPO_ROOT


def get_mediar_home() -> Path:
    env = os.environ.get("MEDIAR_HOME")
    return Path(env).expanduser().resolve() if env else (Path.home() / ".mediar")


FE_DISABLED_ERROR_CODE = "fe_primitives_disabled"
FE_DISABLED_MESSAGE = (
    "[fe_primitives_disabled] FE_12–FE_21 原语通道被 MEDIAR_ENABLE_FE_PRIMITIVES=0 关掉了；去掉这个环境变量即可重新开放。"
    "请改用引擎 A（engine='engine_a'，45 套全模态模板 + render_engine_a）或引擎 S（engine='engine_s'，40 个意图组件 + render_engine_s）。"
)


def fe_primitives_enabled() -> bool:
    """Open-core client mirror of cloud FE_12-FE_21 feature switch (default on; 0/false/no/off turns it off)."""
    return os.environ.get("MEDIAR_ENABLE_FE_PRIMITIVES", "").strip().lower() not in ("0", "false", "no", "off")


def require_fe_primitives_enabled() -> None:
    """Guard against invoking disabled FE_12-FE_21 render paths."""
    if not fe_primitives_enabled():
        raise ValueError(FE_DISABLED_MESSAGE)


def get_runtime_root() -> Optional[Path]:
    env = os.environ.get("MEDIAR_RUNTIME_ROOT")
    if env:
        p = Path(env).expanduser().resolve()
        if p.exists():
            return p
    bundled = REPO_ROOT / "runtime"
    return bundled if bundled.is_dir() else None


def _is_exe(p: Optional[Path]) -> bool:
    return bool(p and p.is_file() and (platform.system() == "Windows" or os.access(p, os.X_OK)))


def _first_existing(candidates: List[Optional[Path]]) -> Optional[Path]:
    for c in candidates:
        if c and _is_exe(c):
            return c.resolve()
    return None


def _bin_name(base: str) -> str:
    return f"{base}.exe" if platform.system() == "Windows" else base


SOURCE_LABELS = {"bundled": "安装包", "managed": "按需目录", "dev": "开发目录", "system": "系统", "missing": "没找到"}


def source_label(source: str) -> str:
    """doctor 里给人看的来源：环境变量 X / 安装包 / 按需目录 / 开发目录 / 系统 / 没找到。"""
    if source.startswith("env:"):
        return f"环境变量 {source[4:]}"
    return SOURCE_LABELS.get(source, source)


def _repo_source() -> str:
    """仓库检出（有 .git）里的 bin/ 算开发目录；装好的 core 组件里的 bin/ 算安装包。"""
    return "dev" if (REPO_ROOT / ".git").exists() else "bundled"


def _managed(component: str, entry: str) -> Optional[Path]:
    """按需装的组件（studio/components.py：MEDIAR_HOME/runtime/<组件>/<当前版本>/）里的可执行文件。"""
    from studio import components
    return components.entry_path(component, entry)


def _locate(env_keys: Tuple[str, ...], cands: List[Tuple[Optional[Path], str]], which: Tuple[str, ...] = ()) -> Dict[str, Optional[str]]:
    """按顺序找：环境变量 → cands（每项带来源）→ PATH。返回 {"path", "source"}，没找到 path 是 None、source 是 missing。"""
    for k in env_keys:
        v = os.environ.get(k)
        if v and _is_exe(Path(v).expanduser()):
            return {"path": str(Path(v).expanduser().resolve()), "source": f"env:{k}"}
    for p, src in cands:
        if p and _is_exe(p):
            return {"path": str(p.resolve()), "source": src}
    for name in which:
        w = shutil.which(name)
        if w:
            return {"path": w, "source": "system"}
    return {"path": None, "source": "missing"}


def _ffmpeg_tool(tool: str, env_keys: Tuple[str, ...]) -> Dict[str, Optional[str]]:
    rt, home, name = get_runtime_root(), get_mediar_home(), _bin_name(tool)
    return _locate(env_keys, [
        ((rt / "ffmpeg" / name) if rt else None, "bundled"),
        ((rt / "bin" / name) if rt else None, "bundled"),
        (_managed("ffmpeg", tool), "managed"),
        (home / "runtime" / "ffmpeg" / name, "managed"),
        (REPO_ROOT / "bin" / name, _repo_source()),
    ], (tool,))


def locate_ffmpeg() -> Dict[str, Optional[str]]:
    return _ffmpeg_tool("ffmpeg", ("MEDIAR_FFMPEG_BIN", "FFMPEG_BIN"))


def locate_ffprobe() -> Dict[str, Optional[str]]:
    return _ffmpeg_tool("ffprobe", ("MEDIAR_FFPROBE_BIN", "FFPROBE_BIN"))


def resolve_ffmpeg() -> Optional[str]:
    return locate_ffmpeg()["path"]


def resolve_ffprobe() -> Optional[str]:
    return locate_ffprobe()["path"]


def locate_node() -> Dict[str, Optional[str]]:
    rt, home, name = get_runtime_root(), get_mediar_home(), _bin_name("node")
    pr = os.environ.get("DSH_PRIMARY_RUNTIME")
    pr_node = (Path(pr).expanduser() / "dependencies" / "node" / "bin" / name) if pr else None
    return _locate(("MEDIAR_NODE_BIN", "NODE_BIN"), [
        ((rt / "node" / "bin" / name) if rt else None, "bundled"),
        ((rt / "node" / name) if rt else None, "bundled"),
        (pr_node, "bundled"),
        (_managed("node", "node"), "managed"),
        (home / "runtime" / "node" / "bin" / name, "managed"),
        (home / "runtime" / "node" / name, "managed"),
    ], ("node",))


def resolve_node() -> Optional[str]:
    return locate_node()["path"]


def _chromium_glob_candidates(base_dir: Path) -> List[Path]:
    if not base_dir.is_dir():
        return []
    pats = [
        "**/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing",
        "**/chrome-headless-shell",
        "**/chrome-headless-shell.exe",
        "**/chrome.exe",
        "**/chrome",
    ]
    hits: List[Path] = []
    for pat in pats:
        for p in sorted(base_dir.glob(pat)):
            if _is_exe(p):
                hits.append(p)
    return hits


def resolve_chrome() -> Dict[str, Any]:
    """Chrome for Testing / Chromium / 系统 Chrome。返回 {"path", "source", "needs_download"}，没找到时多一个 target_dir（首次下载放哪）。"""
    rt, home = get_runtime_root(), get_mediar_home()
    cands: List[Tuple[Optional[Path], str]] = [(p, "bundled") for p in (_chromium_glob_candidates(rt / "chromium") if rt else [])]
    cands.append((_managed("chromium", "chrome"), "managed"))
    cands += [(p, "managed") for p in _chromium_glob_candidates(home / "runtime" / "chromium")]
    sys_name = platform.system()
    if sys_name == "Darwin":
        cands += [(Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"), "system"),
                  (Path("/Applications/Chromium.app/Contents/MacOS/Chromium"), "system")]
    elif sys_name == "Windows":
        for d in (os.environ.get("PROGRAMFILES"), os.environ.get("PROGRAMFILES(X86)"), os.environ.get("LOCALAPPDATA")):
            if d:
                cands.append((Path(d) / "Google" / "Chrome" / "Application" / "chrome.exe", "system"))
                cands.append((Path(d) / "Microsoft" / "Edge" / "Application" / "msedge.exe", "system"))
    hit = _locate(("MEDIAR_CHROME_BIN", "CHROME_BIN"), cands, ("google-chrome", "chromium", "chromium-browser"))
    if hit["path"]:
        return {**hit, "needs_download": False}
    return {**hit, "needs_download": True, "target_dir": str((home / "runtime" / "chromium").resolve())}


def locate_filmcraft_cli() -> Dict[str, Optional[str]]:
    rt, home = get_runtime_root(), get_mediar_home()
    mc_name, name = _bin_name("mediarcut-cli"), _bin_name("filmcraft-cli")
    return _locate(("MEDIARCUT_CLI", "FILMCRAFT_CLI", "MEDIAR_EDITOR_CLI"), [
        ((rt / "editor" / mc_name) if rt else None, "bundled"),
        ((rt / "editor" / name) if rt else None, "bundled"),
        ((rt / "bin" / mc_name) if rt else None, "bundled"),
        ((rt / "bin" / name) if rt else None, "bundled"),
        (_managed("editor-cli", "filmcraft_cli"), "managed"),
        (home / "runtime" / "editor" / mc_name, "managed"),
        (home / "runtime" / "editor" / name, "managed"),
        (REPO_ROOT / "bin" / mc_name, _repo_source()),
        (REPO_ROOT / "bin" / name, _repo_source()),
        (REPO_ROOT / "tools" / "mac" / "mediarcut.app" / "Contents" / "MacOS" / mc_name, "dev"),
        (REPO_ROOT / "tools" / "mac" / "mediarcut.app" / "Contents" / "MacOS" / name, "dev"),
        (REPO_ROOT / "tools" / "mediarcut-editor" / mc_name, "dev"),
        (REPO_ROOT / "tools" / "mediarcut-editor" / name, "dev"),
        (REPO_ROOT / "mediarcut" / "target" / "release" / name, "dev"),
        (REPO_ROOT / "tools" / "mediar-editor" / name, "dev"),
        (REPO_ROOT / "tools" / "mac" / "cli" / "filmcraft-cli-0.20.1-macos-universal" / "filmcraft-cli", "dev"),
        (REPO_ROOT / "tools" / "filmcraft-0.20.1-linux" / "filmcraft-0.20.1-linux-x86_64" / "bin" / "filmcraft-cli", "dev"),
        (REPO_ROOT / "tools" / "filmcraft-0.20.1" / "filmcraft-0.20.1-windows-x64-portable" / "filmcraft-cli.exe", "dev"),
    ], ("mediarcut-cli", "filmcraft-cli"))


def resolve_filmcraft_cli() -> Optional[str]:
    return locate_filmcraft_cli()["path"]


def locate_mediar_editor() -> Dict[str, Optional[str]]:
    rt, home = get_runtime_root(), get_mediar_home()
    sys_name = platform.system()
    cands: List[Tuple[Optional[Path], str]] = []
    if sys_name == "Darwin":
        if rt:
            cands += [(rt / "editor" / "mediarcut.app" / "Contents" / "MacOS" / "mediarcut", "bundled"),
                      (rt / "editor" / "Mediar.app" / "Contents" / "MacOS" / "mediar", "bundled"),
                      (rt / "editor" / "FilmCraft.app" / "Contents" / "MacOS" / "FilmCraft", "bundled"),
                      (rt / "editor" / "FilmCraft.app" / "Contents" / "MacOS" / "filmcraft", "bundled")]
        cands += [(_managed("editor-desktop", "mediar_editor"), "managed"),
                  (home / "runtime" / "editor" / "mediarcut.app" / "Contents" / "MacOS" / "mediarcut", "managed"),
                  (home / "runtime" / "editor" / "Mediar.app" / "Contents" / "MacOS" / "mediar", "managed"),
                  (REPO_ROOT / "tools" / "mac" / "mediarcut.app" / "Contents" / "MacOS" / "mediarcut", "dev"),
                  (REPO_ROOT / "mediarcut" / "target" / "release" / "filmcraft", "dev"),
                  (Path("/Applications/mediarcut.app/Contents/MacOS/mediarcut"), "system"),
                  (REPO_ROOT / "tools" / "mac" / "FilmCraft.app" / "Contents" / "MacOS" / "FilmCraft", "dev"),
                  (REPO_ROOT / "tools" / "mac" / "FilmCraft.app" / "Contents" / "MacOS" / "filmcraft", "dev")]
    elif sys_name == "Windows":
        if rt:
            cands += [(rt / "editor" / "mediarcut.exe", "bundled"),
                      (rt / "editor" / "mediar-editor.exe", "bundled"),
                      (rt / "editor" / "filmcraft.exe", "bundled")]
        cands += [(_managed("editor-desktop", "mediar_editor"), "managed"),
                  (home / "runtime" / "editor" / "mediarcut.exe", "managed"),
                  (home / "runtime" / "editor" / "mediar-editor.exe", "managed"),
                  (REPO_ROOT / "tools" / "mediarcut-editor" / "mediarcut.exe", "dev"),
                  (REPO_ROOT / "mediarcut" / "target" / "release" / "filmcraft.exe", "dev"),
                  (REPO_ROOT / "tools" / "mediar-editor" / "filmcraft.exe", "dev"),
                  (REPO_ROOT / "tools" / "filmcraft-0.20.1" / "filmcraft-0.20.1-windows-x64-portable" / "filmcraft.exe", "dev")]
    else:
        if rt:
            cands += [(rt / "editor" / "mediarcut", "bundled"),
                      (rt / "editor" / "filmcraft", "bundled")]
        cands += [(_managed("editor-desktop", "mediar_editor"), "managed"),
                  (home / "runtime" / "editor" / "mediarcut", "managed"),
                  (home / "runtime" / "editor" / "filmcraft", "managed"),
                  (REPO_ROOT / "tools" / "mediarcut-editor" / "mediarcut", "dev"),
                  (REPO_ROOT / "mediarcut" / "target" / "release" / "filmcraft", "dev"),
                  (REPO_ROOT / "tools" / "mediar-editor" / "filmcraft", "dev"),
                  (REPO_ROOT / "tools" / "filmcraft-0.20.1-linux" / "filmcraft-0.20.1-linux-x86_64" / "bin" / "filmcraft", "dev")]
    return _locate(("MEDIARCUT_BIN", "MEDIAR_EDITOR_BIN", "FILMCRAFT_BIN"), cands)


def resolve_mediar_editor() -> Optional[str]:
    return locate_mediar_editor()["path"]


def resolve_remotion_extension() -> Dict[str, Any]:
    """可选的 Remotion 扩展（核心四个引擎不用它）。MEDIAR_REMOTION_DIR → MEDIAR_HOME/extensions/remotion（mediar ext install
    装的，带许可同意记录，studio/extensions.py）→ 安装包里的 extensions/remotion。"""
    from studio import extensions
    env = os.environ.get("MEDIAR_REMOTION_DIR")
    rt = get_runtime_root()
    lic = "商用：4 人及以上的公司要买 Remotion Company License"
    for c, src in ((Path(env).expanduser() if env else None, "env:MEDIAR_REMOTION_DIR"),
                   (None, "managed"),
                   ((rt / "extensions" / "remotion") if rt else None, "bundled")):
        if src == "managed":
            try:
                st = extensions.status("remotion")
            except extensions.ExtensionError as e:
                st = {"installed": False, "error": str(e)}
            if st.get("installed"):
                agreed = st.get("license") or {}
                return {"installed": True, "optional": True, "path": st["path"], "source": src, "version": st.get("version"),
                        "license": agreed or None, "stale": st.get("stale") or [],
                        "note": (f"已装 Remotion {st.get('version')}（{agreed.get('accepted_at', '?')} 同意了许可）；" if agreed
                                 else f"已装 Remotion {st.get('version')}，没有同意许可的记录；") + lic}
            continue
        if c and c.is_dir() and (c / "node_modules" / "remotion").is_dir():
            ver = None
            try:
                ver = json.loads((c / "node_modules" / "remotion" / "package.json").read_text(encoding="utf-8")).get("version")
            except (OSError, ValueError):
                pass
            return {"installed": True, "optional": True, "path": str(c.resolve()), "source": src, "version": ver,
                    "license": None, "stale": [], "note": f"Remotion 扩展已挂载；{lic}"}
    return {
        "installed": False,
        "optional": True,
        "path": str((get_mediar_home() / "extensions" / "remotion").resolve()),
        "source": "missing",
        "note": "没装（正常：四个核心引擎走 Chrome 无头 + ffmpeg，不要授权费）；要用动效素材库的模板再 mediar ext install remotion",
    }


def resolve_research_extension() -> Dict[str, Any]:
    """可选的拆参考视频扩展（dissect_reference_video 要；studio/extensions.py 的 research）。"""
    from studio import extensions
    try:
        st = extensions.research_status()
        rr = extensions.research_runtime() if st["installed"] else {"ok": False}
    except extensions.ExtensionError as e:
        return {"installed": False, "optional": True, "source": "missing", "note": f"用不了：{e}"}
    if not st["installed"]:
        try:
            what = extensions.summary("research")
        except extensions.ExtensionError as e:
            return {"installed": False, "optional": True, "source": "missing", "note": f"没装；{e}"}
        return {"installed": False, "optional": True, "path": st["path"], "source": "missing",
                "note": f"没装（正常：只有拆参考视频要）；要用就 mediar ext install research（{what}）"}
    note = f"已装 faster-whisper {st['version']} + 模型"
    if not rr.get("ok"):
        note += f"，但现在用不了：{rr.get('reason')}"
    elif st["stale"]:
        note += f"，版本和现在要的不一样：{'、'.join(st['stale'])}，重装 mediar ext install research"
    return {"installed": True, "optional": True, "path": st["path"], "source": "managed", "version": st["version"],
            "usable": bool(rr.get("ok")), "python": st.get("python"), "license": st.get("license"), "stale": st["stale"], "note": note}


@lru_cache(maxsize=8)
def _probe_ffmpeg_encoders(ffmpeg_bin: str) -> str:
    try:
        r = subprocess.run(
            [ffmpeg_bin, "-hide_banner", "-encoders"],
            capture_output=True, text=True, timeout=10,
        )
        return (r.stdout or "") + "\n" + (r.stderr or "")
    except Exception:
        return ""


def detect_h264_encoder(
    ffmpeg_bin: Optional[str] = None,
    *,
    prefer_lgpl: bool = True,
    allow_gpl_fallback: Optional[bool] = None,
) -> Dict[str, Any]:
    """Choose best H.264 encoder respecting LGPL-first commercial packaging policy.

    Order when prefer_lgpl=True:
      1. macOS `h264_videotoolbox` (native HW, LGPL-clean)
      2. Windows `h264_mf` (native HW, LGPL-clean)
      3. `libopenh264` (Cisco BSD SW encoder, LGPL-clean)
      4. `libx264` (GPL fallback — allowed in dev unless MEDIAR_ALLOW_GPL_X264=0)
    """
    ff = ffmpeg_bin or resolve_ffmpeg()
    if not ff:
        return {"encoder": None, "args": [], "gpl_free": True, "hardware": False, "reason": "ffmpeg_missing"}

    forced = os.environ.get("MEDIAR_VIDEO_ENCODER", "").strip().lower()
    if allow_gpl_fallback is None:
        allow_gpl_fallback = os.environ.get("MEDIAR_ALLOW_GPL_X264", "1").strip() != "0"

    enc_text = _probe_ffmpeg_encoders(ff)
    has = lambda name: (f" {name} " in enc_text or f" {name}\n" in enc_text)

    specs = {
        "h264_videotoolbox": {
            "encoder": "h264_videotoolbox",
            "args": ["-c:v", "h264_videotoolbox", "-q:v", "65", "-pix_fmt", "yuv420p", "-colorspace", "bt709"],
            "gpl_free": True,
            "hardware": True,
        },
        "h264_mf": {
            "encoder": "h264_mf",
            "args": ["-c:v", "h264_mf", "-rate_control", "quality", "-quality", "82", "-pix_fmt", "yuv420p"],
            "gpl_free": True,
            "hardware": True,
        },
        "libopenh264": {
            "encoder": "libopenh264",
            "args": ["-c:v", "libopenh264", "-b:v", "8M", "-pix_fmt", "yuv420p", "-colorspace", "bt709"],
            "gpl_free": True,
            "hardware": False,
        },
        "libx264": {
            "encoder": "libx264",
            "args": ["-c:v", "libx264", "-crf", "17", "-preset", "veryfast", "-pix_fmt", "yuv420p", "-colorspace", "bt709"],
            "gpl_free": False,
            "hardware": False,
        },
    }

    if forced and forced != "auto" and forced in specs and has(forced):
        return {**specs[forced], "ffmpeg": ff, "source": "env_override"}

    sys_name = platform.system()
    order: List[str] = []
    if prefer_lgpl:
        if sys_name == "Darwin":
            order.append("h264_videotoolbox")
        elif sys_name == "Windows":
            order.append("h264_mf")
        order.append("libopenh264")
        if allow_gpl_fallback:
            order.append("libx264")
    else:
        order = ["libx264", "h264_videotoolbox", "h264_mf", "libopenh264"]

    for name in order:
        if has(name):
            return {**specs[name], "ffmpeg": ff, "source": "auto"}

    return {"encoder": None, "args": [], "gpl_free": True, "hardware": False, "ffmpeg": ff, "reason": "no_h264_encoder"}


def runtime_doctor() -> Dict[str, Any]:
    """运行时体检：每个二进制在哪（binaries）、从哪找到的（sources：env:<变量> / bundled 安装包 / managed 按需目录 /
    dev 开发目录 / system 系统 / missing）、组件清单有没有毛病（components）。"""
    from studio import components
    found = {"ffmpeg": locate_ffmpeg(), "ffprobe": locate_ffprobe(), "node": locate_node(),
             "filmcraft_cli": locate_filmcraft_cli(), "mediar_editor": locate_mediar_editor()}
    ff, fp, nd = found["ffmpeg"]["path"], found["ffprobe"]["path"], found["node"]["path"]
    ch = resolve_chrome()
    fc_cli, editor = found["filmcraft_cli"]["path"], found["mediar_editor"]["path"]
    try:
        comp = {"ok": True, "platform": components.platform_key(), "problems": [],
                "installed": {r["name"]: r["installed"] for r in components.status() if r["installed"]}}
    except components.ComponentError as e:
        comp = {"ok": False, "platform": components.platform_key(), "problems": str(e).splitlines()[1:] or [str(e)], "installed": {}}
    remotion = resolve_remotion_extension()
    h264 = detect_h264_encoder(ff, prefer_lgpl=True)

    missing_core = [
        name for name, val in (
            ("ffmpeg", ff),
            ("ffprobe", fp),
            ("node", nd),
            ("chrome", ch.get("path")),
        )
        if not val
    ]
    return {
        "ok": len(missing_core) == 0,
        "platform": platform.system(),
        "arch": platform.machine(),
        "mediar_home": str(get_mediar_home()),
        "runtime_root": str(get_runtime_root()) if get_runtime_root() else None,
        "missing_core": missing_core,
        "sources": {**{k: v["source"] for k, v in found.items()}, "chrome": ch["source"]},
        "components": comp,
        "binaries": {
            "ffmpeg": ff,
            "ffprobe": fp,
            "node": nd,
            "chrome": ch,
            "filmcraft_cli": fc_cli,
            "mediar_editor": editor,
        },
        "video_encoder": h264,
        "extensions": {
            "remotion": remotion,
            "research": resolve_research_extension(),
        },
    }
