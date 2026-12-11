"""运行时组件清单（开发文档 R-1）：`packaging/components.json` 记 mediar 要的每个组件（Python、Node、FFmpeg、Chrome、
编辑器、字体、core）在各平台从哪下、校验值、怎么解压、解压后可执行文件在哪。

按需装的组件放 `MEDIAR_HOME/runtime/<组件>/<版本>/`，`<组件>/current.json` 记现在用哪个版本（换版本是原子地替换这个文件，
Windows 上不用符号链接或目录联接，不要管理员权限）。`studio/runtime.py` 找二进制时认这一级（来源记作 managed）。
下载、核对、解压、删旧版本在 `studio/installer.py`（C-3 的 `mediar runtime`），这里只管读清单、找已装的、换版本。
"""
from __future__ import annotations

import json
import os
import platform
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from studio import REPO_ROOT

SCHEMA = "mediar.components/1"
MANIFEST = REPO_ROOT / "packaging" / "components.json"
PLATFORMS = ("win-x64", "mac-arm64", "mac-x64", "linux-x64")
UNPACK = ("zip", "tar.gz", "tar.xz", "dmg", "none")
REQUIRED = ("core", "on_demand")


class ComponentError(ValueError):
    """清单写错了、组件或平台不存在。"""


def platform_key(system: Optional[str] = None, machine: Optional[str] = None) -> Optional[str]:
    """本机对应清单里的哪个平台；认不出（比如 32 位、ARM 的 Linux）返回 None。
    开发版可以用 MEDIAR_PLATFORM 指定（CI 在 Apple 芯片的 Mac 上经 Rosetta 测 mac-x64 的包）；发行版不认。"""
    if system is None and machine is None:
        from studio import _build
        forced = os.environ.get("MEDIAR_PLATFORM")
        if forced and not _build.RELEASE:
            return forced if forced in PLATFORMS else None
    system = system or platform.system()
    m = (machine or platform.machine()).lower()
    arch = "arm64" if m in ("arm64", "aarch64") else "x64" if m in ("x86_64", "amd64", "x64") else None
    if not arch:
        return None
    key = {"Windows": "win", "Darwin": "mac", "Linux": "linux"}.get(system)
    key = f"{key}-{arch}" if key else None
    return key if key in PLATFORMS else None


def url_ok(url: str) -> bool:
    """下载地址只收 https；本机回环地址（测试、内网镜像跑在本机）可以 http。studio/installer.py 下载时同一个规矩。"""
    import ipaddress
    import urllib.parse
    u = urllib.parse.urlsplit(url)
    if u.scheme == "https":
        return True
    if u.scheme != "http" or not u.hostname:
        return False
    if u.hostname == "localhost":
        return True
    try:
        return ipaddress.ip_address(u.hostname).is_loopback
    except ValueError:
        return False


def validate(doc: Dict[str, Any], require_notice: bool = False) -> List[str]:
    """清单的毛病，一条一句；空列表就是没毛病。sha256 为 null 不算毛病（是还没核对、装的时候拒绝）。
    require_notice：每个组件都要有 notice（仓库里的清单和生成许可声明时要；装组件用不到，测试用的清单可以不写）。"""
    out: List[str] = []
    if doc.get("schema") != SCHEMA:
        out.append(f"schema 应该是 {SCHEMA}")
    names = set()
    for i, c in enumerate(doc.get("components") or []):
        n = c.get("name")
        where = f"第 {i + 1} 个组件（{n}）"
        if not n or n in names:
            out.append(f"{where}：name 为空或重复")
        names.add(n)
        for k in ("version", "license"):
            if not c.get(k):
                out.append(f"{where}：缺 {k}")
        if c.get("required") not in REQUIRED:
            out.append(f"{where}：required 应该是 {' / '.join(REQUIRED)}")
        nt = c.get("notice")   # 许可清单 THIRD_PARTY_NOTICES 从这里生成（开发文档 X-3，packaging/notices.py）
        if nt is None or not isinstance(nt, dict) or not nt.get("spdx"):
            if require_notice or nt is not None:
                out.append(f"{where}：缺 notice.spdx（许可清单要用）")
        else:
            for t in nt.get("texts") or []:
                if not isinstance(t, str) or not t or Path(t).is_absolute() or ".." in Path(t).parts:
                    out.append(f"{where}：notice.texts 要是包里的相对路径")
            if nt.get("source") and not str(nt["source"]).startswith("https://"):
                out.append(f"{where}：notice.source 只收 https")
            for j, b in enumerate(nt.get("bundles") or []):   # 组件里静态链进去的库；text 是 packaging/licenses/ 下的许可原文
                bw = f"{where} 的 notice.bundles 第 {j + 1} 项"
                if not isinstance(b, dict) or not b.get("name") or not b.get("spdx"):
                    out.append(f"{bw}：要有 name、spdx")
                    continue
                t = b.get("text")
                if t is not None and (not isinstance(t, str) or not t or Path(t).is_absolute() or ".." in Path(t).parts):
                    out.append(f"{bw}：text 要是 packaging/licenses/ 下的相对路径")
                if any(x not in PLATFORMS for x in b.get("platforms") or []):
                    out.append(f"{bw}：platforms 里有不认识的平台")
        plats = c.get("platforms")
        if not isinstance(plats, dict):
            out.append(f"{where}：platforms 应该是对象")
            continue
        if not plats and not c.get("pending"):
            out.append(f"{where}：一个平台都没有，要写 pending 说明为什么")
        for pk, p in plats.items():
            w = f"{where} 的 {pk}"
            if pk not in PLATFORMS:
                out.append(f"{w}：不认识的平台")
            for t in p.get("notice_texts") or []:   # 这个平台的包里许可文本放的地方不一样（macOS 的 Python 在 lib/python3.12/ 下）
                if not isinstance(t, str) or not t or Path(t).is_absolute() or ".." in Path(t).parts:
                    out.append(f"{w}：notice_texts 要是包里的相对路径")
            pv = p.get("version")
            if pv is not None and not (isinstance(pv, str) and pv and Path(pv).name == pv and pv not in (".", "..")):
                out.append(f"{w}：version 要是能当目录名的非空字符串")
            if p.get("unpack") not in UNPACK:
                out.append(f"{w}：unpack 应该是 {' / '.join(UNPACK)}")
            sha = p.get("sha256")
            if sha is not None and not (isinstance(sha, str) and len(sha) == 64 and all(ch in "0123456789abcdef" for ch in sha)):
                out.append(f"{w}：sha256 应该是 64 位小写十六进制或 null")
            if p.get("url") and not url_ok(str(p["url"])):
                out.append(f"{w}：url 只收 https（本机回环地址可以 http）")
            if p.get("url") and not sha:
                out.append(f"{w}：有 url 就要有 sha256")
            if not sha and not (p.get("pending") or c.get("pending")):
                out.append(f"{w}：没有 sha256 就要写 pending 说明为什么")
            ents = p.get("entries")
            if not isinstance(ents, dict) or not ents:
                out.append(f"{w}：entries 至少要有一个可执行文件")
                continue
            for ek, ev in ents.items():
                if not ev or Path(ev).is_absolute() or ".." in Path(ev).parts:
                    out.append(f"{w}：entries.{ek} 要是包里的相对路径")
    return out


def manifest_path() -> Path:
    """用哪份清单：开发版可以用 MEDIAR_COMPONENTS_MANIFEST 换一份（测试用）；发行版（studio/_build.py 的 RELEASE）只认包里的。"""
    from studio import _build
    env = os.environ.get("MEDIAR_COMPONENTS_MANIFEST")
    return Path(env) if env and not _build.RELEASE else MANIFEST


def load_manifest(path: Optional[Path] = None) -> Dict[str, Any]:
    """读清单并检查，写错了抛 ComponentError（每条毛病一行）。"""
    p = Path(path) if path else manifest_path()
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ComponentError(f"读不了组件清单 {p}：{e}") from e
    bad = validate(doc)
    if bad:
        raise ComponentError(f"组件清单 {p} 有毛病：\n" + "\n".join(bad))
    return doc


def get(name: str, doc: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    doc = doc or load_manifest()
    for c in doc["components"]:
        if c["name"] == name:
            return c
    raise ComponentError(f"清单里没有组件 {name}")


def platform_spec(name: str, plat: Optional[str] = None, doc: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    """组件在这个平台上的那一段（url、sha256、entries……）；这个平台没有就 None。"""
    return get(name, doc).get("platforms", {}).get(plat or platform_key() or "")


def version_for(name: str, plat: Optional[str] = None, doc: Optional[Dict[str, Any]] = None) -> str:
    """这个组件在这个平台上装哪个版本：平台那一段写了 version 就用它（比如 macOS 的 Python 比 Windows 的新），否则用组件的 version。"""
    spec = platform_spec(name, plat, doc) or {}
    return str(spec.get("version") or get(name, doc)["version"])


def installable(name: str, plat: Optional[str] = None, doc: Optional[Dict[str, Any]] = None) -> bool:
    """有地址、有校验值才能装。"""
    p = platform_spec(name, plat, doc)
    return bool(p and p.get("url") and p.get("sha256"))


def runtime_home() -> Path:
    env = os.environ.get("MEDIAR_HOME")
    home = Path(env).expanduser().resolve() if env else (Path.home() / ".mediar")
    return home / "runtime"


def current(name: str) -> Optional[Dict[str, Any]]:
    """这个组件现在用的版本：{"version", "platform", "sha256", "installed_at", "dir"}；没装或记录坏了返回 None。"""
    base = runtime_home() / name
    try:
        rec = json.loads((base / "current.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    ver = str(rec.get("version") or "")
    if not ver or Path(ver).name != ver or ver in (".", ".."):
        return None
    d = base / ver
    if not d.is_dir():
        return None
    return {**rec, "dir": str(d)}


def activate(name: str, version: str, *, sha256: Optional[str] = None, plat: Optional[str] = None) -> Dict[str, Any]:
    """把已经解压在 MEDIAR_HOME/runtime/<name>/<version>/ 的版本设成当前版本（原子替换 current.json）。"""
    if not version or Path(version).name != version or version in (".", ".."):
        raise ComponentError(f"版本号不能当目录名：{version!r}")
    base = runtime_home() / name
    if not (base / version).is_dir():
        raise ComponentError(f"{base / version} 不存在，先解压再换版本")
    rec = {"name": name, "version": version, "platform": plat or platform_key(), "sha256": sha256, "installed_at": int(time.time())}
    tmp = base / f"current.json.{os.getpid()}.tmp"
    tmp.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, base / "current.json")
    # 同一个版本号再写一份纯文本：bin/mediar、bin/mediar.cmd 找按需装的 Python 时读它（批处理解析不了 JSON）
    tmp = base / f"current.txt.{os.getpid()}.tmp"
    tmp.write_text(version, encoding="utf-8")   # 不带换行：批处理的 set /p 读一行
    os.replace(tmp, base / "current.txt")
    if name == "core":
        write_core_entry()
    return rec


CORE_ENTRY = '''"""mediar 的固定入口（studio/components.py 生成，别改）：跑 runtime/core/current.txt 记的那个版本的 scripts/mediar.py。
客户端配置（mediar mcp install）写的是这个文件，mediar update、mediar runtime use core 换版本以后不用改配置。"""
import os
import runpy
import sys

here = os.path.dirname(os.path.abspath(__file__))
try:
    with open(os.path.join(here, "current.txt"), encoding="utf-8") as f:
        ver = f.read().strip()
except OSError:
    ver = ""
script = os.path.join(here, ver, "scripts", "mediar.py")
if not ver or ver in (".", "..") or "/" in ver or "\\\\" in ver or not os.path.isfile(script):
    sys.exit("mediar：" + here + " 里没有能用的版本（current.txt 坏了或那个版本被删了），重装：mediar runtime install core")
sys.argv[0] = script
sys.path[0] = os.path.dirname(script)
runpy.run_path(script, run_name="__main__")
'''


def core_entry() -> Path:
    """固定入口的位置：MEDIAR_HOME/runtime/core/mediar.py。"""
    return runtime_home() / "core" / "mediar.py"


def write_core_entry() -> Path:
    p = core_entry()
    if not (p.is_file() and p.read_text(encoding="utf-8") == CORE_ENTRY):
        tmp = p.with_name(f"mediar.py.{os.getpid()}.tmp")
        tmp.write_text(CORE_ENTRY, encoding="utf-8")
        os.replace(tmp, p)
    return p


def running_core_entry(root: Path) -> Optional[Path]:
    """root（跑着的代码的根目录）是 MEDIAR_HOME/runtime/core/<版本>/ 时返回固定入口（没有就补上）；开发目录返回 None。"""
    try:
        base = (runtime_home() / "core").resolve()
        if Path(root).resolve().parent != base:
            return None
        if not (base / "current.txt").is_file():
            cur = current("core")
            ver = str((cur or {}).get("version") or "").strip()
            if not ver or ver in (".", "..") or "/" in ver or "\\" in ver or not (base / ver).is_dir():
                return None
            tmp = base / f"current.txt.{os.getpid()}.tmp"
            tmp.write_text(ver + "\n", encoding="utf-8")
            os.replace(tmp, base / "current.txt")
    except OSError:
        return None
    return write_core_entry()


def entry_path(name: str, entry: str, doc: Optional[Dict[str, Any]] = None) -> Optional[Path]:
    """已装的组件里某个可执行文件的路径（按清单的 root + entries）；没装、清单里没有、文件不在都返回 None。
    清单坏了也返回 None（找二进制不能因为清单写错就全挂，`mediar doctor` 会单独报清单的毛病）。"""
    cur = current(name)
    if not cur:
        return None
    try:
        spec = platform_spec(name, cur.get("platform") or None, doc)
    except ComponentError:
        return None
    rel = (spec or {}).get("entries", {}).get(entry)
    if not rel:
        return None
    p = Path(cur["dir"]) / (spec.get("root") or "") / rel
    return p if p.is_file() else None


def status(doc: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """每个组件一行：清单要的版本、本机装的版本、这个平台能不能装、为什么还不能装（`mediar runtime list` 用）。"""
    doc = doc or load_manifest()
    plat = platform_key()
    rows = []
    for c in doc["components"]:
        spec = c.get("platforms", {}).get(plat or "")
        cur = current(c["name"])
        rows.append({
            "name": c["name"], "version": (spec or {}).get("version") or c["version"], "required": c["required"], "license": c["license"],
            "installed": cur["version"] if cur else None, "installable": bool(spec and spec.get("url") and spec.get("sha256")),
            "size": (spec or {}).get("size"),
            "pending": (spec or {}).get("pending") or c.get("pending") or (None if spec else f"清单里没有 {plat} 平台"),
        })
    return rows
