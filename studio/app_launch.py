"""`mediar app`：起 mediar 独立版（形态 1，开发文档 C-8）。

找的顺序：
1. 桌面版：组件清单里有 `app`、这台电脑上按需装过（MEDIAR_HOME/runtime/app/current.json），就起它的 `app` 入口，
   不等它退出。桌面版的品牌补丁和打包是 S-5、R-8，现在的清单里还没有这一项，所以这一步现在总是跳过；
2. 网页版：贾维斯的 profile（默认 `mediar`，shell/make_shell.py 装的）在贾维斯的数据目录 `$DSH_HOME/profiles/<名>`（没设 DSH_HOME 是 ~/.dsh；这两个名字是贾维斯底座定的），
   就在前台跑 `<贾维斯命令行> --profile <名> [参数]`，贾维斯退出时带回它的退出码。贾维斯命令行用 `--urjarvis-cmd` 给的，没给找 PATH 里的 `dsh`（贾维斯底座的程序名）
   （和 `mediar mcp install --client urjarvis` 一样）；
3. 都没有：说缺什么、怎么装（`plan()` 的 `missing`），不起任何东西。
"""
from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from studio import components

ROOT = Path(__file__).resolve().parents[1]
PROFILE = "mediar"
APP_COMPONENT = "app"


def urjarvis_home() -> Path:
    env = (os.environ.get("DSH_HOME") or "").strip()   # 贾维斯自己也把空白的 DSH_HOME 当没设
    return Path(env).expanduser() if env else Path.home() / ".dsh"


def profile_dir(profile: str = PROFILE) -> Path:
    return urjarvis_home() / "profiles" / profile


def profile_installed(profile: str = PROFILE) -> bool:
    return (profile_dir(profile) / "package.json").is_file()


def desktop_entry() -> Optional[Path]:
    """装好的桌面版的可执行文件；清单里没有这个组件、没装、文件不在都是 None。"""
    try:
        components.get(APP_COMPONENT)
    except (components.ComponentError, OSError, ValueError, KeyError):
        return None
    return components.entry_path(APP_COMPONENT, APP_COMPONENT)


def urjarvis_command(urjarvis_cmd: Optional[str]) -> Optional[List[str]]:
    if urjarvis_cmd:
        return shlex.split(urjarvis_cmd, posix=os.name != "nt")
    found = shutil.which("dsh")
    return [found] if found else None


def _q(x: str) -> str:
    return subprocess.list2cmdline([x]) if os.name == "nt" else shlex.quote(x)


def _install_hint(urjarvis_cmd: Optional[List[str]], profile: str) -> str:
    launcher = " ".join(_q(x) for x in urjarvis_cmd) if urjarvis_cmd else "<贾维斯命令行>"
    return (f"{_q(sys.executable)} -X utf8 -I {_q(str(ROOT / 'shell' / 'make_shell.py'))} profile "
            f"--urjarvis-cmd {_q(launcher)} --jarvis-bundle <贾维斯 bundle> [--hub <Hub 地址>]"
            + (f" --profile {_q(profile)}" if profile != PROFILE else ""))


def plan(*, profile: str = PROFILE, urjarvis_cmd: Optional[str] = None, args: Optional[List[str]] = None) -> Dict[str, Any]:
    """决定起哪个：{"kind": "desktop" | "web", "command": [...]}；都起不了时 {"kind": None, "missing": [...], "say": 给人看的话}。"""
    args = list(args or [])
    exe = desktop_entry()
    if exe:
        return {"kind": "desktop", "command": [str(exe), *args], "path": str(exe)}
    cmd = urjarvis_command(urjarvis_cmd)
    has_profile = profile_installed(profile)
    if cmd and has_profile:
        return {"kind": "web", "command": [*cmd, "--profile", profile, *args], "profile": profile, "profile_dir": str(profile_dir(profile))}
    missing: List[str] = []
    lines = ["mediar 独立版还没装好，起不来。", "桌面版还没发布（以后从下载页装，装好 `mediar app` 就起它）。"]
    if not has_profile:
        missing.append("profile")
        lines.append(f"网页版：这台电脑的贾维斯里还没有 profile「{profile}」（{profile_dir(profile)}）。装法（要 Node 24.9+、贾维斯和贾维斯 bundle，见 shell/README.md）：")
        lines.append("  " + _install_hint(cmd, profile))
    if not cmd:
        missing.append("urjarvis")
        lines.append("PATH 里找不到贾维斯命令行：用 --urjarvis-cmd 告诉 mediar 怎么起它，比如 --urjarvis-cmd \"node <贾维斯>/apps/cli/lib/bin.js\"。")
    return {"kind": None, "missing": missing, "say": "\n".join(lines)}


def status(profile: str = PROFILE) -> Dict[str, Any]:
    """`mediar doctor` 的一节：独立版的桌面版、网页版 profile 装没装（不找贾维斯：它可能不在 PATH 里）。"""
    exe = desktop_entry()
    return {"desktop": str(exe) if exe else None, "web_profile": profile_installed(profile), "profile": profile,
            "profile_dir": str(profile_dir(profile))}


def launch(p: Dict[str, Any]) -> int:
    """照 plan() 起：桌面版放到后台、马上返回 0；网页版在前台跑，返回贾维斯的退出码。起不了返回 2。"""
    if p.get("kind") == "desktop":
        kw: Dict[str, Any] = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
        if os.name == "nt":
            kw["creationflags"] = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        else:
            kw["start_new_session"] = True
        subprocess.Popen(p["command"], **kw)
        return 0
    if p.get("kind") == "web":
        try:
            return subprocess.call(p["command"])
        except OSError as e:
            print(f"起不来贾维斯（{' '.join(p['command'][:2])}）：{e}", file=sys.stderr)
            return 2
        except KeyboardInterrupt:   # 创作者在终端里按了 Ctrl+C：贾维斯收到同一个信号自己退出
            return 130
    return 2
