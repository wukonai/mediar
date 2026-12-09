"""测试用：在一个 MEDIAR_HOME 里摆出「装好了的 mediar 运行时」，和以后 `mediar runtime install`（C-3）装出来的样子一样：

  MEDIAR_HOME/runtime/core/<版本>/{bin,scripts,studio,skills,packaging,integrations}   仓库里这几个目录的副本（R-8 的 core 包就是它们）
  MEDIAR_HOME/runtime/core/current.json                                  记现在用哪个版本（studio/components.py 的 activate）
  MEDIAR_HOME/runtime/editor-cli/<版本>/<清单的 root>/…                    有官方 Linux 版命令行时链过去（可选）
  MEDIAR_HOME/runtime/python/3.12/                                       Windows 上是跑这个脚本的 Python 的目录联接（不要管理员
                                                                         权限）：可分发的接入包按清单找到 python.exe 设 MEDIAR_PYTHON

副本里没有 tools/、没有 .git，所以从副本里起的 mediar 只能经按需目录找编辑器命令行，和别人机器上一样。
"""
import os
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from studio import components  # noqa: E402

CORE_DIRS = ("bin", "scripts", "studio", "skills", "packaging", "integrations")
IGNORE = shutil.ignore_patterns("__pycache__", "*.pyc", "node_modules", "build", ".pytest_cache")


def _with_home(mediar_home, fn):
    saved = os.environ.get("MEDIAR_HOME")
    os.environ["MEDIAR_HOME"] = str(mediar_home)
    try:
        return fn()
    finally:
        if saved is None:
            os.environ.pop("MEDIAR_HOME", None)
        else:
            os.environ["MEDIAR_HOME"] = saved


def install(mediar_home, version="0.1.0", editor_cli=True):
    """摆好运行时，返回 {"core": core 目录, "editor_cli": 命令行路径或 None}。"""
    mediar_home = Path(mediar_home).resolve()
    core = mediar_home / "runtime" / "core" / version
    if core.exists():
        shutil.rmtree(core)
    for d in CORE_DIRS:
        shutil.copytree(ROOT / d, core / d, ignore=IGNORE, symlinks=False)
    for p in (core / "bin").iterdir():
        p.chmod(0o755)
    _with_home(mediar_home, lambda: components.activate("core", version))
    cli = None
    plat = components.platform_key()
    spec = components.platform_spec("editor-cli", plat) if plat else None
    src = ROOT / "tools" / "filmcraft-0.20.1-linux" / (spec or {}).get("root", "")
    if editor_cli and spec and spec.get("root") and plat == "linux-x64" and src.is_dir():
        dst = mediar_home / "runtime" / "editor-cli" / "0.20.1" / spec["root"]
        dst.parent.mkdir(parents=True, exist_ok=True)
        if not dst.exists():
            dst.symlink_to(src, target_is_directory=True)
        _with_home(mediar_home, lambda: components.activate("editor-cli", "0.20.1", sha256=spec["sha256"], plat=plat))
        cli = str(dst / spec["entries"]["filmcraft_cli"])
    py = None
    if plat == "win-x64" and (Path(sys.base_prefix) / "python.exe").is_file():
        import _winapi
        dst = mediar_home / "runtime" / "python" / "3.12"
        dst.parent.mkdir(parents=True, exist_ok=True)
        if not dst.exists():
            _winapi.CreateJunction(str(Path(sys.base_prefix)), str(dst))
        _with_home(mediar_home, lambda: components.activate("python", "3.12", plat=plat))
        py = str(dst / "python.exe")
    return {"core": str(core), "editor_cli": cli, "python": py}


if __name__ == "__main__":
    print(install(sys.argv[1]))
