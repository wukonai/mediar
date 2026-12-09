"""mediar 运行时离线安装包的引导（开发文档 R-8，形态 2）。install.sh / install.ps1 先把包里的 Python 解到临时目录，
再用它跑这个脚本；这个脚本只用标准库，自己把包里的 core 解到临时目录、借它的 studio/installer.py 装组件：

1. 读 bundle.json（出包时写的：版本、平台、组件清单、每个组件的文件）；平台和本机对不上就停；
2. 按 python → core → 其余的顺序 `installer.install(名字, doc=包里的清单, from_file=包里的文件)`：
   核对 sha256、解到 MEDIAR_HOME/runtime/<组件>/<版本>/、切 current（core 顺带写固定入口 runtime/core/mediar.py）；
3. 安装包带着拆参考视频扩展（bundle.json 的 extensions.research，`packaging/build.py runtime --research`）时，用刚装好的
   Python 和 core 照 `mediar ext install research --from` 的办法装上（核对 sha256、自检，许可记成随安装包装的）；
   已经装了同样版本的不重装；装不上不算整个安装失败，结果里写原因，之后可以 `mediar ext install research` 联网装；
4. 在 MEDIAR_HOME/bin/ 写 `mediar` 命令（找 runtime/core/current.txt 记的那个版本的 bin/mediar），拷卸载脚本；
5. 写 MEDIAR_HOME/install.json（装了什么、几时装的），打印结果。

不碰 PATH（安装脚本自己加）、不联网、不动 MEDIAR_HOME 里的登录和设置。重跑一遍是幂等的（已装的版本不重装）。

    <包里的 python> -I bootstrap.py --bundle <解开的安装包目录> [--home <MEDIAR_HOME>] [--json]
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import zipfile
from pathlib import Path

POSIX_LAUNCHER = """#!/bin/sh
# mediar 命令（运行时安装包写的，别改）：跑 runtime/core/current.txt 记的那个版本
home=$(cd "$(dirname "$0")/.." && pwd)
export MEDIAR_HOME="$home"
ver=""
[ -f "$home/runtime/core/current.txt" ] && read -r ver < "$home/runtime/core/current.txt"
case "$ver" in
  ""|.|..|*/*) echo "mediar：$home/runtime/core 里没有能用的版本，重新运行安装包" >&2; exit 1 ;;
esac
exec "$home/runtime/core/$ver/bin/mediar" "$@"
"""

WIN_LAUNCHER = """@echo off
rem mediar command (written by the runtime installer, do not edit): runs the core version in runtime\\core\\current.txt
setlocal
for %%I in ("%~dp0..") do set "MEDIAR_HOME=%%~fI"
set "MEDIAR_VER="
if exist "%MEDIAR_HOME%\\runtime\\core\\current.txt" set /p MEDIAR_VER=<"%MEDIAR_HOME%\\runtime\\core\\current.txt"
if not defined MEDIAR_VER (
  echo mediar: no usable version in %MEDIAR_HOME%\\runtime\\core, run the installer again 1>&2
  exit /b 1
)
call "%MEDIAR_HOME%\\runtime\\core\\%MEDIAR_VER%\\bin\\mediar.cmd" %*
exit /b %ERRORLEVEL%
"""


class BootstrapError(Exception):
    pass


def unpack(archive: Path, dest: Path) -> None:
    """包里的 core 解到临时目录（只为 import studio；正式装由 installer 做）。拒绝绝对路径和 ..。"""
    def safe(name: str) -> bool:
        p = Path(name)
        return not p.is_absolute() and ".." not in p.parts
    if archive.name.endswith(".zip"):
        with zipfile.ZipFile(archive) as z:
            bad = [n for n in z.namelist() if not safe(n)]
            if bad:
                raise BootstrapError(f"{archive.name} 里有不安全的路径：{bad[:3]}")
            z.extractall(dest)
    else:
        with tarfile.open(archive) as t:
            members = t.getmembers()
            bad = [m.name for m in members if not safe(m.name) or not (m.isfile() or m.isdir())]
            if bad:
                raise BootstrapError(f"{archive.name} 里有不安全的条目：{bad[:3]}")
            t.extractall(dest, members=members, **({"filter": "data"} if hasattr(tarfile, "data_filter") else {}))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="mediar 运行时离线安装包的引导")
    ap.add_argument("--bundle", required=True, type=Path, help="解开的安装包目录（有 bundle.json）")
    ap.add_argument("--home", type=Path, help="装到哪个 MEDIAR_HOME（默认环境变量 MEDIAR_HOME，再默认 ~/.mediar）")
    ap.add_argument("--json", action="store_true", help="结果打印成 JSON")
    a = ap.parse_args(argv)
    try:
        out = install(a.bundle.resolve(), a.home)
    except BootstrapError as e:
        print(f"安装没完成：{e}", file=sys.stderr)
        return 2
    if a.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        for r in out["components"]:
            if r["status"] == "failed":
                print(f"  {r['name']}：没装上（{r.get('error')}）；mediar 本身装好了，之后可以 mediar ext install {r['name']} 联网装")
                continue
            print(f"  {r['name']} {r['version']}：{'已经装过' if r['status'] == 'already' else '装好了'}")
        print(f"mediar {out['version']} 装在 {out['home']}；命令是 {out['command']}")
    return 0


def install(bundle: Path, home=None) -> dict:
    try:
        info = json.loads((bundle / "bundle.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise BootstrapError(f"{bundle} 不是 mediar 运行时安装包（读不了 bundle.json：{e}）") from e
    home = Path(home or os.environ.get("MEDIAR_HOME") or (Path.home() / ".mediar")).expanduser().resolve()
    os.environ["MEDIAR_HOME"] = str(home)   # studio 的模块按它找 runtime/
    files = info["files"]
    order = ["python", "core"] + sorted(n for n in files if n not in ("python", "core"))
    with tempfile.TemporaryDirectory(prefix="mediar-bootstrap-") as td:
        core_tmp = Path(td) / "core"
        unpack(bundle / "components" / files["core"], core_tmp)
        sys.path.insert(0, str(core_tmp))
        from studio import components as C   # noqa: E402  包里的 core
        from studio import installer as I    # noqa: E402
        here = C.platform_key()
        if here != info["platform"]:
            raise BootstrapError(f"这个安装包是 {info['platform']} 的，这台电脑是 {here or '不支持的平台'}，换对应平台的安装包。")
        problems = C.validate(info["manifest"])
        if problems:
            raise BootstrapError("安装包里的组件清单有问题：" + "；".join(problems))
        results = []
        for name in order:
            if name not in files:
                continue
            try:
                r = I.install(name, doc=info["manifest"], from_file=str(bundle / "components" / files[name]))
            except I.InstallError as e:
                raise BootstrapError(f"装 {name} 失败：{e}") from e
            results.append({"name": r["name"], "version": r["version"], "status": r["status"]})
        ext = info.get("extensions") or {}
        if "research" in ext:
            results.append(install_research(bundle / ext["research"]["dir"], C, info["manifest"], td))
    bindir = home / "bin"
    bindir.mkdir(parents=True, exist_ok=True)
    if info["platform"].startswith("win"):
        cmd = bindir / "mediar.cmd"
        cmd.write_bytes(WIN_LAUNCHER.replace("\n", "\r\n").encode("ascii"))
        uninstall = ["uninstall.ps1"]
    else:
        cmd = bindir / "mediar"
        cmd.write_text(POSIX_LAUNCHER, encoding="utf-8")
        cmd.chmod(0o755)
        uninstall = ["uninstall.sh"]
    for u in uninstall:
        dst = bindir / ("mediar-" + u)
        shutil.copyfile(bundle / u, dst)
        if not u.endswith(".ps1"):
            dst.chmod(0o755)
    record = {"version": info["version"], "platform": info["platform"], "installed_at": int(time.time()),
              "components": results, "command": str(cmd), "bundle": bundle.name}
    (home / "install.json").write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {**record, "home": str(home)}


RESEARCH = r"""
import json, sys
core, src, out = sys.argv[1:4]
sys.path.insert(0, core)
from studio import extensions as E
st = E.research_status()
if st.get("installed") and not st.get("stale"):
    r, status = st, "already"
else:
    print("  装拆参考视频扩展（核对文件、自检，约 1 分钟）", flush=True)
    r, status = E.install("research", "installer", from_dir=src, log=lambda m: print("    " + m, flush=True)), "installed"
open(out, "w", encoding="utf-8").write(json.dumps({"version": r.get("version"), "status": status}))
"""


def install_research(src: Path, C, manifest: dict, td: str) -> dict:
    """用装好的 Python 和 core 装安装包里带的拆参考视频扩展；装不上返回 status=failed 和原因，不抛。"""
    py, core = C.entry_path("python", "python", manifest), C.current("core")
    if not py or not core:
        return {"name": "research", "version": None, "status": "failed", "error": "没找到刚装的 Python 或 core"}
    out = Path(td) / "research.json"
    try:
        p = subprocess.run([str(py), "-X", "utf8", "-I", "-c", RESEARCH, core["dir"], str(src), str(out)],
                           stdout=None, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", timeout=1800)
    except (OSError, subprocess.TimeoutExpired) as e:
        return {"name": "research", "version": None, "status": "failed", "error": str(e)}
    if p.returncode != 0 or not out.is_file():
        tail = " ".join((p.stderr or "").strip().splitlines()[-2:])[-400:]
        return {"name": "research", "version": None, "status": "failed", "error": tail or f"退出码 {p.returncode}"}
    r = json.loads(out.read_text(encoding="utf-8"))
    return {"name": "research", "version": r.get("version"), "status": r["status"]}


if __name__ == "__main__":
    sys.exit(main())
