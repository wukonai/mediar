"""出 mediar 的安装包（开发文档 R-8）。子命令：`core`（mediar 自己的代码）、`editor`（R-5，mediar 编辑器）、`ffmpeg`（R-2，LGPL 的
FFmpeg）、`runtime`（形态 2 的离线安装包）、`research-files`（离线安装包要带的拆参考视频扩展文件）、`releases`（C-6，版本清单）。下面是 `core` 的说明，别的看各自函数的说明。

    python3 -X utf8 -I packaging/build.py core --platform linux-x64 [--platform win-x64 ...] --out <目录>
        [--version 0.1.0] [--base-url https://下载站/core/0.1.0/] [--manifest-out <清单副本>]
        [--release --hub <Hub 地址> (--root-pubkey <PEM> | --lease-pubkey <PEM>)] [--no-check]

包里是什么（`git ls-files` 里的，缓存和生成目录进不来）：`studio/`、`skills/`、`bin/`、`integrations/urjarvis/`（生成贾维斯接入包）、
`packaging/components.json`（`mediar runtime` 读它），`scripts/` 里 mediar 命令和 MCP 服务用到的几个文件（CORE_SCRIPTS）；
加两个生成的：`MEDIAR_CORE.json`（版本、平台、提交、是不是发行版、文件数）；`--release` 时覆盖 `studio/_build.py`（RELEASE、
验签公钥、默认 Hub，读它的地方见那个文件的说明）。四个平台内容一样，Windows 出 zip，其余 tar.gz（解法写在组件清单里）。

同一个提交、同样的参数出的包逐字节一样：文件按路径排序，时间戳用提交时间（`SOURCE_DATE_EPOCH` 优先），权限只分可执行和不可执行。

出完默认自检（`--no-check` 跳过）：解到临时目录，在仓库外面、用 `python -I`、一个空的 `MEDIAR_HOME`：
① `mediar doctor --json` 跑得通；② `mediar mcp` 答 initialize 和 tools/list；③ `studio` 里每个模块都 import 得了（缺第三方包的
记下来，不算失败）。顺带按语法树列出包里的代码 import 的第三方包（R-3 定带哪些轮子）。

每个包旁边写 `<包名>.json`：sha256、大小、地址（给了 `--base-url`）、自检结果、第三方包。`--manifest-out` 写一份把 `core`
填好的组件清单（`MEDIAR_COMPONENTS_MANIFEST` 指过去就能 `mediar runtime install core --from <包>`；发行版只认包里的清单，
发布脚本把地址和校验值写回 `packaging/components.json`）。
"""
from __future__ import annotations

import argparse
import ast
import gzip
import hashlib
import io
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
from typing import Any, Dict, List, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parents[1]
PLATFORMS = ("win-x64", "mac-arm64", "mac-x64", "linux-x64")
CORE_DIRS = ("studio", "skills", "bin", "integrations/urjarvis")
CORE_FILES = ("packaging/components.json",)
# mediar 命令和 MCP 服务用到的 scripts/ 里的文件（改了 import 要跟着改；自检会发现漏的）
CORE_SCRIPTS = ("scripts/mediar.py", "scripts/mediar_mcp.py", "scripts/mediar_cli.py", "scripts/fcmcp.py",
                "scripts/captions_zh.py")
# 防泄漏兜底：即便将来有人往 studio/ 里放研究文档、大脑语料/质检源码、自测原型或采集脚本，也不打进客户端 core 包
CORE_EXCLUDE_PREFIXES = ("studio/core/references/", "studio/core/research/", "research_lab/", "cloud/")
# 云端的东西（语料、行业库、风格预设、审稿脚本、模板页和注册表）不进 core 包，哪怕有人误放进 studio/
CORE_EXCLUDE_BASENAMES = frozenset({"build_seg01.py", "empirical_corpus.json", "playbooks.json", "presets.json",
                                    "style_presets_96.json", "de_ai_check.py", "platform_compliance_check.py",
                                    "preflight_check.py", "footage_hud.html", "cover_stage.html", "registry_fe.json"})
EXEC_FILES = ("bin/mediar",)


class BuildError(RuntimeError):
    pass


def git(*args: str) -> str:
    r = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
    if r.returncode:
        raise BuildError(f"git {' '.join(args)} 失败：{r.stderr.strip()[:300]}（要在 mediar 的 git 检出里跑）")
    return r.stdout


def core_files() -> List[str]:
    """包里的仓库文件（相对路径，/ 分隔，排好序）。"""
    tracked = [p for p in git("ls-files", "-z", "--", *CORE_DIRS, *CORE_FILES, *CORE_SCRIPTS).split("\0") if p]
    files = sorted(p for p in tracked if "__pycache__" not in p.split("/") and not p.endswith(".pyc")
                   and "/build/" not in f"/{p}"
                   and not p.startswith(CORE_EXCLUDE_PREFIXES)
                   and p.rsplit("/", 1)[-1] not in CORE_EXCLUDE_BASENAMES
                   and (ROOT / p).is_file())
    missing = [p for p in (*CORE_FILES, *CORE_SCRIPTS) if p not in files]
    if missing:
        raise BuildError(f"这些文件不在 git 里或不存在：{missing}")
    return files


def build_py(hub: str, lease_pem: str, root_pem: str, update_url: str = "", *,
             edition: str = "", brain_api_base: str = "") -> bytes:
    """发行版的 studio/_build.py。"""
    eff_edition = (edition or "cn").strip().lower()
    if eff_edition not in ("cn", "global"):
        raise BuildError(f"--edition 仅支持 cn 或 global：{edition!r}")
    if not edition and not (lease_pem or root_pem):
        raise BuildError("--release 要给 --edition（WUKON-LIC 云服务模式）或 --root-pubkey / --lease-pubkey")
    sys.path.insert(0, str(ROOT))
    from studio.auth.ed25519 import public_key_from_pem
    for name, pem in (("--lease-pubkey", lease_pem), ("--root-pubkey", root_pem)):
        if "PRIVATE" in pem:
            raise BuildError(f"{name} 给的是私钥，安装包里只能放公钥")
        if pem and public_key_from_pem(pem) is None:
            raise BuildError(f"{name} 不是 Ed25519 公钥的 PEM")
    if hub and not hub.startswith("https://"):
        raise BuildError("发行版的 --hub 要 https:// 开头")
    if brain_api_base and not brain_api_base.startswith("https://"):
        raise BuildError("发行版的 --brain-api-base 要 https:// 开头")
    if update_url and not update_url.startswith("https://"):
        raise BuildError("发行版的 --update-url 要 https:// 开头")
    return ('"""发行版的构建常量（packaging/build.py 生成，说明见仓库里的 studio/_build.py）。"""\n'
            "RELEASE = True\n"
            f"EDITION = {eff_edition!r}\n"
            f"BRAIN_API_BASE = {brain_api_base.rstrip('/')!r}\n"
            f"LEASE_PUBLIC_KEY_PEM = {lease_pem.strip()!r}\n"
            f"ROOT_PUBLIC_KEY_PEM = {root_pem.strip()!r}\n"
            f"DEFAULT_HUB = {hub.rstrip('/')!r}\n"
            f"UPDATE_URL = {update_url!r}\n").encode("utf-8")


def collect(version: str, plat: str, release: Optional[bytes], commit: str,
            manifest_bytes: Optional[bytes] = None) -> List[Tuple[str, bytes, bool]]:
    """(路径, 内容, 可执行) 的列表，按路径排好序。"""
    items: Dict[str, Tuple[bytes, bool]] = {}
    for p in core_files():
        items[p] = ((ROOT / p).read_bytes(), p in EXEC_FILES)
    if manifest_bytes is not None:
        items["packaging/components.json"] = (manifest_bytes, False)
    if release is not None:
        items["studio/_build.py"] = (release, False)
    meta = {"name": "core", "version": version, "platform": plat, "commit": commit, "release": release is not None,
            "files": len(items) + 1}
    items["MEDIAR_CORE.json"] = ((json.dumps(meta, ensure_ascii=False, indent=2) + "\n").encode("utf-8"), False)
    return [(p, *items[p]) for p in sorted(items)]


def write_zip(path: Path, items: Sequence[Tuple[str, bytes, bool]], mtime: int) -> None:
    dt = time.gmtime(max(mtime, 315532800))[:6]   # zip 的时间最早 1980 年
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for name, data, exe in items:
            zi = zipfile.ZipInfo(name, date_time=dt)
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.create_system = 3
            zi.external_attr = ((0o100755 if exe else 0o100644) & 0xFFFF) << 16
            z.writestr(zi, data)


def write_targz(path: Path, items: Sequence[Tuple[str, bytes, bool]], mtime: int) -> None:
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.PAX_FORMAT) as t:
        for name, data, exe in items:
            ti = tarfile.TarInfo(name)
            ti.size, ti.mtime, ti.mode = len(data), mtime, (0o755 if exe else 0o644)
            ti.uid = ti.gid = 0
            ti.uname = ti.gname = ""
            t.addfile(ti, io.BytesIO(data))
    with open(path, "wb") as f, gzip.GzipFile(filename="", mode="wb", fileobj=f, mtime=0, compresslevel=9) as g:
        g.write(raw.getvalue())


def unpack_kind(plat: str) -> str:
    manifest = json.loads((ROOT / "packaging" / "components.json").read_text(encoding="utf-8"))
    core = next(c for c in manifest["components"] if c["name"] == "core")
    return core["platforms"][plat]["unpack"]


# ------------------------------------------------------------------ 自检

def third_party_imports(tree: Path) -> Dict[str, List[str]]:
    """包里的 .py import 了哪些既不是标准库、也不是包里自己的模块：{包名: [哪些文件]}。"""
    local = {p.name for p in tree.iterdir() if p.is_dir()} | {p.stem for p in tree.rglob("*.py")}
    std = set(getattr(sys, "stdlib_module_names", ())) | {"__future__"}
    found: Dict[str, set] = {}
    for f in sorted(tree.rglob("*.py")):
        try:
            mod = ast.parse(f.read_bytes(), filename=str(f))
        except SyntaxError:
            continue
        for node in ast.walk(mod):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                names = [node.module]
            for n in names:
                top = n.split(".")[0]
                if top not in std and top not in local:
                    found.setdefault(top, set()).add(f.relative_to(tree).as_posix())
    return {k: sorted(v) for k, v in sorted(found.items())}


def self_check(archive: Path, kind: str, python: str = sys.executable) -> Dict[str, Any]:
    """解到临时目录，在仓库外面用 python -I 跑一遍。返回 {ok, problems, tools, modules, import_missing, third_party}。"""
    res: Dict[str, Any] = {"ok": False, "problems": []}
    with tempfile.TemporaryDirectory(prefix="mediar_core_check_") as td:
        td = Path(td)
        tree, home, cwd = td / "core", td / "home", td / "cwd"
        tree.mkdir(); home.mkdir(); cwd.mkdir()
        if kind == "zip":
            with zipfile.ZipFile(archive) as z:
                z.extractall(tree)
        else:
            with tarfile.open(archive) as t:
                t.extractall(tree, **({"filter": "data"} if hasattr(tarfile, "data_filter") else {}))
        env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTHON", "MEDIAR_"))}
        env.update({"MEDIAR_HOME": str(home), "PYTHONIOENCODING": "utf-8"})
        py = [python, "-X", "utf8", "-I"]

        r = subprocess.run([*py, str(tree / "scripts" / "mediar.py"), "doctor", "--json"], cwd=cwd, env=env,
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
        try:
            doc = json.loads(r.stdout)
            if "runtime" not in doc:
                res["problems"].append("doctor 的结果里没有 runtime")
        except ValueError:
            res["problems"].append(f"mediar doctor 没出 JSON（退出码 {r.returncode}）：{(r.stderr or r.stdout)[-400:]}")

        msgs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}]
        r = subprocess.run([*py, str(tree / "scripts" / "mediar.py"), "mcp"], cwd=cwd, env=env, input="".join(json.dumps(m) + "\n" for m in msgs),
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
        try:
            lines = [json.loads(x) for x in r.stdout.splitlines() if x.strip()]
            tools = [t["name"] for t in lines[-1]["result"]["tools"]]
            res["tools"] = len(tools)
            if not tools:
                res["problems"].append("mediar mcp 的 tools/list 是空的")
        except (ValueError, KeyError, IndexError):
            res["problems"].append(f"mediar mcp 没答 tools/list（退出码 {r.returncode}）：{(r.stderr or r.stdout)[-400:]}")

        probe = ("import importlib, json, pkgutil, sys\n"
                 f"sys.path.insert(0, {str(tree)!r})\n"
                 "import studio\n"
                 "ok, bad, miss = [], [], {}\n"
                 "for m in pkgutil.walk_packages(studio.__path__, 'studio.'):\n"
                 "    try:\n"
                 "        importlib.import_module(m.name); ok.append(m.name)\n"
                 "    except ModuleNotFoundError as e:\n"
                 f"        (miss.setdefault(e.name.split('.')[0], []).append(m.name)) if not e.name.startswith(('studio', 'scripts')) and not __import__('os').path.exists(__import__('os').path.join({str(tree)!r}, e.name.split('.')[0])) else bad.append(f'{{m.name}}: {{e}}')\n"
                 "    except SystemExit as e:\n"
                 "        ok.append(m.name)\n"
                 "    except Exception as e:\n"
                 "        bad.append(f'{m.name}: {type(e).__name__}: {e}')\n"
                 "print(json.dumps({'ok': len(ok), 'bad': bad, 'missing': miss}, ensure_ascii=False))\n")
        r = subprocess.run([*py, "-c", probe], cwd=cwd, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)
        try:
            m = json.loads(r.stdout.strip().splitlines()[-1])
            res["modules"], res["import_missing"] = m["ok"], m["missing"]
            res["problems"] += [f"import 不了：{b}" for b in m["bad"]]
        except (ValueError, IndexError, KeyError):
            res["problems"].append(f"逐个 import studio 的模块没跑完：{(r.stderr or r.stdout)[-400:]}")
        res["third_party"] = third_party_imports(tree)
    res["ok"] = not res["problems"]
    return res


# ------------------------------------------------------------------ 命令

def sha256_of(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def build_core(plats: Sequence[str], out: Path, *, version: str, base_url: str = "", release: Optional[bytes] = None,
               check: bool = True, manifest_out: Optional[Path] = None,
               merge_manifests: Sequence[Path] = ()) -> Dict[str, Dict[str, Any]]:
    out.mkdir(parents=True, exist_ok=True)
    commit = git("rev-parse", "HEAD").strip()
    dirty = bool(git("status", "--porcelain", "--untracked-files=no", "--", *CORE_DIRS, *CORE_FILES, *CORE_SCRIPTS).strip())
    mtime = int(os.environ.get("SOURCE_DATE_EPOCH") or git("log", "-1", "--format=%ct").strip())
    base_manifest = merged_manifest(merge_manifests) if merge_manifests else None
    manifest_bytes = (json.dumps(base_manifest, ensure_ascii=False, indent=1) + "\n").encode("utf-8") if base_manifest else None
    results: Dict[str, Dict[str, Any]] = {}
    checked: Dict[str, Dict[str, Any]] = {}
    for plat in plats:
        kind = unpack_kind(plat)
        name = f"mediar-core-{version}-{plat}.{'zip' if kind == 'zip' else 'tar.gz'}"
        path = out / name
        items = collect(version, plat, release, commit + ("-dirty" if dirty else ""), manifest_bytes=manifest_bytes)
        (write_zip if kind == "zip" else write_targz)(path, items, mtime)
        info: Dict[str, Any] = {"file": name, "platform": plat, "unpack": kind, "version": version, "sha256": sha256_of(path),
                                "size": path.stat().st_size, "files": len(items), "commit": commit, "dirty": dirty,
                                "release": release is not None, "url": (base_url.rstrip("/") + "/" + name) if base_url else None}
        if check:
            if kind not in checked:   # 四个平台内容一样，zip 和 tar.gz 各验一次
                checked[kind] = self_check(path, kind)
            info["check"] = checked[kind]
        (out / f"{name}.json").write_text(json.dumps(info, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        results[plat] = info
    if manifest_out:
        manifest = json.loads(json.dumps(base_manifest)) if base_manifest else json.loads((ROOT / "packaging" / "components.json").read_text(encoding="utf-8"))
        core = next(c for c in manifest["components"] if c["name"] == "core")
        core["version"] = version
        for plat, info in results.items():
            spec = core["platforms"][plat]
            spec.update({"url": info["url"], "sha256": info["sha256"], "size": info["size"]})
        if all(core["platforms"][p].get("url") for p in core["platforms"]):
            core.pop("pending", None)
        else:   # 没给 --base-url（或只出了几个平台）：有校验值的能 --from 装，不能下载
            core["pending"] = "这份清单是 packaging/build.py 生成的，没写下载地址的平台只能 mediar runtime install core --from <包> 装"
        manifest_out.parent.mkdir(parents=True, exist_ok=True)
        manifest_out.write_text(json.dumps(manifest, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return results


# ------------------------------------------------------------------ 编辑器（R-5）

EDITOR_LICENSES = ("LICENSE-MIT", "LICENSE-APACHE", "NOTICE")   # 组件清单 editor-* 的 notice.texts，放在包的根上


def git_in(repo: Path, *args: str) -> str:
    r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, encoding="utf-8")
    return r.stdout.strip() if r.returncode == 0 else ""


def editor_source_info(src: Path) -> Dict[str, Any]:
    """FilmCraft / MediarCut 源码检出：支持直接打包已合入补丁的顶层 `mediarcut/` 目录，或校验打过 `editor/patches/` 的源码检出。"""
    patches = sorted((ROOT / "editor" / "patches").glob("*.patch"))
    if not patches:
        raise BuildError("editor/patches/ 里没有补丁")
    if not (src / "Cargo.toml").is_file():
        raise BuildError(f"--src 不是编辑器的源码检出：{src}")
    if (src / "assets" / "mediarcut").is_dir():
        return {"filmcraft_tag": "v0.20.1-mediarcut", "src_commit": git_in(src, "rev-parse", "HEAD") or None,
                "patches": [{"file": p.name, "sha256": sha256_of(p)} for p in patches]}
    r = subprocess.run(["git", "-C", str(src), "apply", "--check", "-R", *[str(p) for p in reversed(patches)]],
                       capture_output=True, text=True, encoding="utf-8")
    if r.returncode:
        raise BuildError("--src 没有按顺序打全 editor/patches/ 的补丁（倒着撤不回去）：" + (r.stderr.strip()[:400] or "git apply 失败"))
    return {"filmcraft_tag": git_in(src, "describe", "--tags", "--abbrev=0") or None, "src_commit": git_in(src, "rev-parse", "HEAD") or None,
            "patches": [{"file": p.name, "sha256": sha256_of(p)} for p in patches]}


def _tree_items(base: Path, prefix: str) -> List[Tuple[str, bytes, bool]]:
    """目录（比如 macOS 的 .app）里的文件，保留可执行位；有符号链接就拒绝（解包不跟链接，别的平台也放不了）。"""
    out = []
    for p in sorted(base.rglob("*")):
        if p.is_symlink():
            raise BuildError(f"{p} 是符号链接，编辑器包里不放链接")
        if p.is_file():
            # Contents/MacOS/ 下的都是程序：在没有可执行位的文件系统（Windows）上拼的 .app 也对
            out.append((f"{prefix}/{p.relative_to(base).as_posix()}", p.read_bytes(), bool(p.stat().st_mode & 0o111) or p.parent.name == "MacOS"))
    return out


def _app_entry(app: Path) -> str:
    import plistlib
    try:
        exe = plistlib.loads((app / "Contents" / "Info.plist").read_bytes()).get("CFBundleExecutable")
    except (OSError, ValueError) as e:
        raise BuildError(f"{app} 的 Info.plist 读不了：{e}") from e
    if not exe or not (app / "Contents" / "MacOS" / exe).is_file():
        raise BuildError(f"{app} 里找不到 CFBundleExecutable 写的程序")
    return f"{app.name}/Contents/MacOS/{exe}"


def editor_items(kind: str, binary: Path, plat: str, src: Path, meta: Dict[str, Any],
                 fonts: Optional[Path] = None) -> Tuple[List[Tuple[str, bytes, bool]], Dict[str, str]]:
    """(包里的文件, 组件清单的 entries)。kind：cli / desktop。fonts：编进去的 craft-fonts，每个字体家族的 OFL 原文
    放成 OFL-<家族>.txt（和 FilmCraft 自己的 packaging/env.sh copy_font_licences 一样）。"""
    exe = ".exe" if plat == "win-x64" else ""
    items: List[Tuple[str, bytes, bool]] = []
    if binary.is_dir():
        if kind != "desktop" or not plat.startswith("mac-") or binary.suffix != ".app":
            raise BuildError(f"{binary} 是目录：只有 macOS 的桌面版能给 .app")
        entries = {"mediar_editor": _app_entry(binary)}
        items += _tree_items(binary, binary.name)
    else:
        if not binary.is_file():
            raise BuildError(f"没有这个文件：{binary}")
        name = ("filmcraft-cli" if kind == "cli" else "filmcraft") + exe
        if exe and binary.suffix.lower() != ".exe":
            raise BuildError(f"win-x64 的包要给 .exe：{binary}")
        entries = {("filmcraft_cli" if kind == "cli" else "mediar_editor"): f"bin/{name}"}
        items.append((f"bin/{name}", binary.read_bytes(), True))
    for lic in EDITOR_LICENSES:
        f = src / lic
        if not f.is_file():
            raise BuildError(f"源码里没有 {lic}（组件清单 notice.texts 要它）")
        items.append((lic, f.read_bytes(), False))
    if fonts:
        lics = sorted((fonts / "fonts").glob("*/OFL.txt"))
        if not lics:
            raise BuildError(f"--fonts 里没有 fonts/<家族>/OFL.txt：{fonts}")
        items += [(f"OFL-{f.parent.name}.txt", f.read_bytes(), False) for f in lics]
    doc = {**meta, "component": f"editor-{kind}", "platform": plat, "entries": entries,
           "binaries": {path: hashlib.sha256(data).hexdigest() for path, data, _ in items if path in entries.values()}}
    items.append(("MEDIAR_EDITOR.json", (json.dumps(doc, ensure_ascii=False, indent=2) + "\n").encode("utf-8"), False))
    return sorted(items), entries


def editor_self_check(archive: Path, kind: str, entries: Dict[str, str], plat: str) -> Dict[str, Any]:
    """解开，入口文件在、可执行；是这台机器的平台、又是命令行时跑一下：版本号、补丁 0002 的撤销分组命令在不在。"""
    res: Dict[str, Any] = {"ok": False, "problems": [], "ran": False}
    with tempfile.TemporaryDirectory(prefix="mediar_editor_check_") as td:
        tree = Path(td)
        if kind == "zip":
            with zipfile.ZipFile(archive) as z:
                z.extractall(tree)
        else:
            with tarfile.open(archive) as t:
                t.extractall(tree, **({"filter": "data"} if hasattr(tarfile, "data_filter") else {}))
        for key, rel in entries.items():
            p = tree / rel
            if not p.is_file():
                res["problems"].append(f"包里没有入口 {key}：{rel}")
            elif kind != "zip" and os.name != "nt" and not os.access(p, os.X_OK):   # zip 只有 Windows 用，extractall 也不还原权限
                res["problems"].append(f"{rel} 解出来不是可执行的")
        sys.path.insert(0, str(ROOT))
        from studio import components as C
        cli = entries.get("filmcraft_cli")
        if cli and C.platform_key() == plat and not res["problems"]:
            exe = str(tree / cli)
            try:
                v = subprocess.run([exe, "--version"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
                cmds = subprocess.run([exe, "commands", "history", "--json"], capture_output=True, text=True, encoding="utf-8",
                                      errors="replace", timeout=60)
            except (OSError, subprocess.TimeoutExpired) as e:
                res["problems"].append(f"命令行跑不起来：{e}")
            else:
                res["ran"] = True
                res["version"] = v.stdout.strip()
                if v.returncode or not v.stdout.strip():
                    res["problems"].append(f"--version 失败：{(v.stderr or v.stdout)[-300:]}")
                if "history.beginGroup" not in cmds.stdout:
                    res["problems"].append("命令表里没有 history.beginGroup（补丁 0002 没编进去？）")
    res["ok"] = not res["problems"]
    return res


def build_editor(plat: str, out: Path, *, src: Path, cli: Optional[Path], desktop: Optional[Path], version: Optional[str],
                 base_url: str = "", fonts: Optional[Path] = None, check: bool = True,
                 manifest_out: Optional[Path] = None) -> Dict[str, Dict[str, Any]]:
    if not (cli or desktop):
        raise BuildError("--cli、--desktop 至少给一个")
    srcinfo = editor_source_info(src)
    if not version:   # 「<FilmCraft 标签>-mediar.<补丁个数>」
        version = f"{(srcinfo['filmcraft_tag'] or 'v0').lstrip('v')}-mediar.{len(srcinfo['patches'])}"
    if Path(version).name != version or version in (".", ".."):
        raise BuildError(f"版本号不能当目录名：{version!r}")
    meta = {"name": "mediar-editor", "version": version, **srcinfo, "mediar_commit": git("rev-parse", "HEAD").strip()}
    if fonts:
        meta["craft_fonts_commit"] = git_in(fonts, "rev-parse", "HEAD") or None
    mtime = int(os.environ.get("SOURCE_DATE_EPOCH") or git("log", "-1", "--format=%ct").strip())
    kind = "zip" if plat == "win-x64" else "tar.gz"
    out.mkdir(parents=True, exist_ok=True)
    results: Dict[str, Dict[str, Any]] = {}
    for comp, binary in (("cli", cli), ("desktop", desktop)):
        if not binary:
            continue
        items, entries = editor_items(comp, Path(binary), plat, src, meta, fonts)
        name = f"mediar-editor-{comp}-{version}-{plat}.{kind}"
        path = out / name
        (write_zip if kind == "zip" else write_targz)(path, items, mtime)
        info: Dict[str, Any] = {"file": name, "component": f"editor-{comp}", "platform": plat, "unpack": kind, "version": version,
                                "sha256": sha256_of(path), "size": path.stat().st_size, "entries": entries,
                                "url": (base_url.rstrip("/") + "/" + name) if base_url else None,
                                **{k: meta[k] for k in ("filmcraft_tag", "src_commit", "patches", "mediar_commit")}}
        if check:
            info["check"] = editor_self_check(path, kind, entries, plat)
        (out / f"{name}.json").write_text(json.dumps(info, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        results[f"editor-{comp}"] = info
    if manifest_out:
        manifest = json.loads((manifest_out if manifest_out.is_file() else ROOT / "packaging" / "components.json").read_text(encoding="utf-8"))
        for comp_name, info in results.items():
            c = next(x for x in manifest["components"] if x["name"] == comp_name)
            spec = {"url": info["url"], "sha256": info["sha256"], "size": info["size"], "unpack": info["unpack"], "root": "",
                    "entries": info["entries"]}
            if not info["url"]:
                spec["pending"] = "build.py editor 出的包，没写下载地址：mediar runtime install " + comp_name + " --from <包>"
            if c.get("version") != version or not c.get("mediar_editor"):   # 换成 mediar 编辑器：官方版的那些平台不再算数
                c["platforms"] = {}
            c.update({"version": version, "mediar_editor": True})
            c["about"] = (c.get("about") or "").split("。")[0] + "。这份清单里是 packaging/build.py editor 出的 mediar 编辑器（打了 editor/patches/）"
            c["platforms"][plat] = spec
            c.pop("pending", None)
        manifest_out.parent.mkdir(parents=True, exist_ok=True)
        manifest_out.write_text(json.dumps(manifest, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return results


# ------------------------------------------------------------------ FFmpeg（R-2）

FFMPEG_LICENSES = ("LICENSE.md", "COPYING.LGPLv2.1")   # 组件清单 ffmpeg 的 notice.texts
FFMPEG_FORBIDDEN = ("--enable-gpl", "--enable-nonfree", "--enable-libx264", "--enable-libx265")
# studio 和 FilmCraft 工程用到的（R-2 的功能清单，开发文档 12-02 #109）；少一个就不出包
FFMPEG_NEED = {"encoders": ("prores_ks", "png", "aac", "pcm_s16le", "mjpeg"),
               "decoders": ("h264", "hevc", "prores", "png", "mjpeg", "aac", "mp3", "pcm_s16le", "opus", "vp9"),
               # 按 studio/ 和 mediar_mcp.py 里的滤镜图整理（全部为 LGPL 滤镜）；
               # drawtext 要 libfreetype，LGPL 包里没有，只有 review_grid 的格子标签用它、已经有不带标签的退路
               "filters": ("acompressor", "adelay", "aecho", "afade", "aformat", "alimiter", "alphamerge", "amix", "anull", "anullsrc", "apad", "asplit",
                           "atrim", "color", "colorbalance", "colorchannelmixer", "concat", "crop", "drawbox", "drawgrid", "ebur128",
                           "fade", "format", "fps", "freezedetect", "gblur", "geq", "gradients", "highpass", "hstack", "hue", "loop", "loudnorm",
                           "lut", "noise", "normalize", "null", "overlay", "pad", "reverse", "scale", "scdet", "setpts", "setsar", "settb",
                           "sidechaincompress", "silencedetect", "split", "tblend", "testsrc2", "threshold", "tpad", "trim", "vignette", "volume", "vstack", "xfade",
                           "xstack", "zoompan"),
               "muxers": ("mp4", "mov", "wav", "image2", "null"),
               # `-f lavfi`（testsrc2、color、anullsrc 当输入）在 FFmpeg 里算输入设备；configure 关掉设备时要单独开它
               "devices": ("lavfi",)}
# 每个平台必须有的 H.264 编码器（LGPL 版没有 libx264，studio/ffmpeg_compat.py 换成它们）
FFMPEG_H264 = {"win-x64": "h264_mf", "mac-arm64": "h264_videotoolbox", "mac-x64": "h264_videotoolbox"}


def ffmpeg_source_info(src: Path) -> Dict[str, Any]:
    """编好的 FFmpeg 源码目录：版本（RELEASE）、configure 参数、许可（config.h）。不是 LGPL 或者带了 GPL / nonfree 的拒绝。"""
    rel, conf_h = src / "RELEASE", src / "config.h"
    if not rel.is_file() or not conf_h.is_file():
        raise BuildError(f"--src 不是 configure 过的 FFmpeg 源码目录（要有 RELEASE、config.h）：{src}")
    text = conf_h.read_text(encoding="utf-8", errors="replace")
    def define(name: str) -> str:
        for line in text.splitlines():
            if line.startswith(f"#define {name} "):
                return json.loads(line.split(" ", 2)[2])
        raise BuildError(f"config.h 里没有 {name}")
    conf, lic = define("FFMPEG_CONFIGURATION"), define("FFMPEG_LICENSE")
    bad = [f for f in FFMPEG_FORBIDDEN if f in conf.split()]
    if bad or not lic.startswith("LGPL"):
        raise BuildError(f"这个 FFmpeg 不是 LGPL 构建（许可「{lic}」，参数里有 {'、'.join(bad) or '—'}），不能放进 mediar")
    return {"ffmpeg_version": rel.read_text(encoding="utf-8").strip(), "configuration": conf, "license": lic}


def ffmpeg_items(plat: str, ffmpeg: Path, ffprobe: Path, src: Path, meta: Dict[str, Any]) -> Tuple[List[Tuple[str, bytes, bool]], Dict[str, str]]:
    exe = ".exe" if plat == "win-x64" else ""
    entries = {"ffmpeg": f"bin/ffmpeg{exe}", "ffprobe": f"bin/ffprobe{exe}"}
    items: List[Tuple[str, bytes, bool]] = []
    for key, binary in (("ffmpeg", ffmpeg), ("ffprobe", ffprobe)):
        if not binary.is_file():
            raise BuildError(f"没有这个文件：{binary}")
        if exe and binary.suffix.lower() != ".exe":
            raise BuildError(f"win-x64 的包要给 .exe：{binary}")
        items.append((entries[key], binary.read_bytes(), True))
    for lic in FFMPEG_LICENSES:
        f = src / lic
        if not f.is_file():
            raise BuildError(f"源码里没有 {lic}（组件清单 notice.texts 要它）")
        items.append((lic, f.read_bytes(), False))
    doc = {**meta, "component": "ffmpeg", "platform": plat, "entries": entries,
           "binaries": {path: hashlib.sha256(data).hexdigest() for path, data, _ in items if path in entries.values()}}
    items.append(("MEDIAR_FFMPEG.json", (json.dumps(doc, ensure_ascii=False, indent=2) + "\n").encode("utf-8"), False))
    return sorted(items), entries


def _ff_names(exe: str, what: str) -> List[str]:
    """`ffmpeg -encoders / -decoders / -filters / -muxers / -devices` 的名字（跳过表头）。"""
    r = subprocess.run([exe, "-hide_banner", f"-{what}"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    names, body = [], False
    for line in r.stdout.splitlines():
        if line.strip().startswith("--") or (what == "filters" and line.startswith("Filters:")):
            body = True
            continue
        parts = line.split()
        if body and len(parts) >= 2:
            names.append(parts[1])
    return names


def ffmpeg_self_check(archive: Path, kind: str, entries: Dict[str, str], plat: str) -> Dict[str, Any]:
    """解开，入口在、可执行；是这台机器的平台时跑：-version 里没有 GPL 参数，功能清单（FFMPEG_NEED）和本平台的 H.264 编码器都在，
    GPL 的 libx264 / eq 不在；macOS 上 otool -L 只连系统库，Windows 上只连系统 DLL（有 objdump 时）。"""
    res: Dict[str, Any] = {"ok": False, "problems": [], "ran": False}
    with tempfile.TemporaryDirectory(prefix="mediar_ffmpeg_check_") as td:
        tree = Path(td)
        if kind == "zip":
            with zipfile.ZipFile(archive) as z:
                z.extractall(tree)
        else:
            with tarfile.open(archive) as t:
                t.extractall(tree, **({"filter": "data"} if hasattr(tarfile, "data_filter") else {}))
        for key, rel in entries.items():
            p = tree / rel
            if not p.is_file():
                res["problems"].append(f"包里没有入口 {key}：{rel}")
            elif kind != "zip" and os.name != "nt" and not os.access(p, os.X_OK):
                res["problems"].append(f"{rel} 解出来不是可执行的")
        sys.path.insert(0, str(ROOT))
        from studio import components as C
        if C.platform_key() != plat or res["problems"]:
            res["ok"] = not res["problems"]
            return res
        ff, fp = str(tree / entries["ffmpeg"]), str(tree / entries["ffprobe"])
        try:
            v = subprocess.run([ff, "-hide_banner", "-version"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
            pv = subprocess.run([fp, "-hide_banner", "-version"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
        except (OSError, subprocess.TimeoutExpired) as e:
            res["problems"].append(f"跑不起来：{e}")
            return res
        res["ran"], res["version"] = True, (v.stdout.splitlines() or [""])[0]
        if v.returncode or pv.returncode:
            res["problems"].append(f"-version 失败：{(v.stderr or pv.stderr)[-300:]}")
        conf = next((l for l in v.stdout.splitlines() if l.startswith("configuration:")), "")
        bad = [f for f in FFMPEG_FORBIDDEN if f in conf.split()]
        if bad:
            res["problems"].append(f"configure 参数里有 {'、'.join(bad)}")
        have = {w: set(_ff_names(ff, w)) for w in FFMPEG_NEED}
        for what, need in FFMPEG_NEED.items():
            miss = [n for n in need if n not in have[what]]
            if miss:
                res["problems"].append(f"{what} 缺 {'、'.join(miss)}")
        res["counts"] = {w: len(have[w]) for w in have}
        h264 = FFMPEG_H264.get(plat)
        if h264 and h264 not in have["encoders"]:
            res["problems"].append(f"没有本平台的 H.264 编码器 {h264}")
        res["h264"] = sorted(n for n in have["encoders"] if "264" in n)
        for gpl, what in (("libx264", "encoders"), ("eq", "filters")):
            if gpl in have[what]:
                res["problems"].append(f"有 GPL 的 {gpl}")
        libs: List[str] = []
        if plat.startswith("mac-"):
            o = subprocess.run(["otool", "-L", ff], capture_output=True, text=True)
            libs = [l.strip().split(" (")[0] for l in o.stdout.splitlines()[1:] if l.strip()]
            other = [l for l in libs if not l.startswith(("/usr/lib/", "/System/"))]
        elif plat == "win-x64" and shutil.which("objdump"):
            o = subprocess.run(["objdump", "-p", ff], capture_output=True, text=True, errors="replace")
            libs = [l.split("DLL Name:")[1].strip() for l in o.stdout.splitlines() if "DLL Name:" in l]
            system = ("kernel32", "user32", "advapi32", "bcrypt", "ole32", "oleaut32", "shell32", "shlwapi", "ws2_32", "secur32",
                      "crypt32", "mfplat", "mfuuid", "mf", "strmiids", "psapi", "gdi32", "msvcrt", "ucrtbase", "d3d11", "dxgi", "propsys")
            other = [l for l in libs if not (l.lower().startswith("api-ms-win-") or l.lower().removesuffix(".dll") in system)]
        else:
            other = []
        res["linked"] = libs
        if other:
            res["problems"].append(f"连了系统以外的库（装到别人电脑上找不到）：{'、'.join(other)}")
    res["ok"] = not res["problems"]
    return res


def build_ffmpeg(plat: str, out: Path, *, src: Path, ffmpeg: Path, ffprobe: Path, version: Optional[str] = None,
                 source_url: str = "", source_sha256: str = "", base_url: str = "", check: bool = True,
                 manifest_out: Optional[Path] = None) -> Dict[str, Any]:
    """FFmpeg 的组件包：bin/ffmpeg、bin/ffprobe、LICENSE.md、COPYING.LGPLv2.1、MEDIAR_FFMPEG.json（版本、configure 参数、源码地址和
    校验值：LGPL 要能拿到对应的源码）。"""
    srcinfo = ffmpeg_source_info(src)
    version = version or srcinfo["ffmpeg_version"]
    if Path(version).name != version or version in (".", ".."):
        raise BuildError(f"版本号不能当目录名：{version!r}")
    if source_url and not source_url.startswith("https://"):
        raise BuildError("--source-url 只收 https")
    meta = {"name": "ffmpeg", "version": version, **srcinfo, "source": {"url": source_url or None, "sha256": source_sha256 or None},
            "mediar_commit": git("rev-parse", "HEAD").strip()}
    mtime = int(os.environ.get("SOURCE_DATE_EPOCH") or git("log", "-1", "--format=%ct").strip())
    kind = "zip" if plat == "win-x64" else "tar.gz"
    out.mkdir(parents=True, exist_ok=True)
    items, entries = ffmpeg_items(plat, ffmpeg, ffprobe, src, meta)
    name = f"mediar-ffmpeg-{version}-{plat}.{kind}"
    path = out / name
    (write_zip if kind == "zip" else write_targz)(path, items, mtime)
    info: Dict[str, Any] = {"file": name, "component": "ffmpeg", "platform": plat, "unpack": kind, "version": version,
                            "sha256": sha256_of(path), "size": path.stat().st_size, "entries": entries,
                            "url": (base_url.rstrip("/") + "/" + name) if base_url else None,
                            **{k: meta[k] for k in ("configuration", "license", "source", "mediar_commit")}}
    if check:
        info["check"] = ffmpeg_self_check(path, kind, entries, plat)
    (out / f"{name}.json").write_text(json.dumps(info, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if manifest_out:
        manifest = json.loads((manifest_out if manifest_out.is_file() else ROOT / "packaging" / "components.json").read_text(encoding="utf-8"))
        c = next(x for x in manifest["components"] if x["name"] == "ffmpeg")
        spec = {"url": info["url"], "sha256": info["sha256"], "size": info["size"], "unpack": kind, "root": "", "entries": entries}
        if not info["url"]:
            spec["pending"] = "build.py ffmpeg 出的包，没写下载地址：mediar runtime install ffmpeg --from <包>"
        if c.get("version") != version:
            c["platforms"] = {}
            c["notice"].pop("build_config", None)
        c["version"] = version
        c["platforms"][plat] = spec
        c.pop("pending", None)
        c["notice"].pop("pending", None)
        bc = c["notice"].get("build_config")
        c["notice"]["build_config"] = {**(bc if isinstance(bc, dict) else {}), plat: srcinfo["configuration"]}   # 每个平台的 configure 参数不一样
        if source_url:
            c["notice"]["source"] = source_url
        manifest_out.parent.mkdir(parents=True, exist_ok=True)
        manifest_out.write_text(json.dumps(manifest, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return info


# ------------------------------------------------------------------ 运行时离线安装包（R-8 形态 2）

RUNTIME_DIR = ROOT / "packaging" / "runtime"
RUNTIME_SCRIPTS = {"win": ("install.ps1", "uninstall.ps1"), "posix": ("install.sh", "uninstall.sh")}


def merged_manifest(extra: Sequence[Path]) -> Dict[str, Any]:
    """仓库的组件清单，再用 --manifest 给的几份覆盖（core / editor / ffmpeg 出包时 --manifest-out 写的）：
    支持多平台分批出包（如 mac 与 win 各自出 manifest 后合并），同一版本按平台追加合并，版本升级或切换 mediar_editor 时替换旧条目。"""
    doc = json.loads((ROOT / "packaging" / "components.json").read_text(encoding="utf-8"))
    for m in extra:
        other = json.loads(Path(m).read_text(encoding="utf-8"))
        for c in other.get("components") or []:
            verified_plats = {pk: ps for pk, ps in (c.get("platforms") or {}).items() if (ps or {}).get("sha256")}
            if not verified_plats:
                continue
            existing = next((x for x in doc["components"] if x["name"] == c["name"]), None)
            if (
                existing is None
                or existing.get("version") != c.get("version")
                or bool(existing.get("mediar_editor")) != bool(c.get("mediar_editor"))
            ):
                doc["components"] = [x for x in doc["components"] if x["name"] != c["name"]] + [json.loads(json.dumps(c))]
            else:
                existing.setdefault("platforms", {}).update(json.loads(json.dumps(verified_plats)))
                if not c.get("pending"):
                    existing.pop("pending", None)
                other_bc = (c.get("notice") or {}).get("build_config")
                if isinstance(other_bc, dict):
                    cur_bc = (existing.setdefault("notice", {})).get("build_config")
                    existing["notice"]["build_config"] = {**(cur_bc if isinstance(cur_bc, dict) else {}), **other_bc}
                if (c.get("notice") or {}).get("source"):
                    existing.setdefault("notice", {})["source"] = c["notice"]["source"]
                    existing["notice"].pop("pending", None)
    return doc


def core_research_lock(core: Path) -> Dict[str, Any]:
    """core 包里的拆参考视频锁文件（studio/research/ext_lock.json）：离线安装包带的扩展文件要和装进去的 core 认的一样。
    开发时 MEDIAR_RESEARCH_LOCK 换一份（测试用假的 wheel 和模型），和 studio/extensions.py 的规矩一样。"""
    env = os.environ.get("MEDIAR_RESEARCH_LOCK")
    if env:
        return json.loads(Path(env).read_text(encoding="utf-8"))
    member = "studio/research/ext_lock.json"
    try:
        if zipfile.is_zipfile(core):
            with zipfile.ZipFile(core) as z:
                return json.loads(z.read(member))
        with tarfile.open(core, "r:gz") as t:
            f = t.extractfile(member)
            if f is None:
                raise KeyError(member)
            return json.loads(f.read())
    except (KeyError, OSError, ValueError, tarfile.TarError, zipfile.BadZipFile) as e:
        raise BuildError(f"core 的包里读不了 {member}：{e}") from e


def research_file_list(lock: Dict[str, Any], plat: str) -> List[Dict[str, Any]]:
    """锁文件里这个平台要的每个文件，摆法同 studio/extensions.py 的 research_files（--from 目录认的）。"""
    spec = (lock.get("platforms") or {}).get(plat)
    if not spec:
        raise BuildError(f"拆参考视频扩展没有 {plat} 的包（锁文件里有：{'、'.join(lock.get('platforms') or {})}）")
    out = [{"rel": w["file"], "url": w["url"], "sha256": w["sha256"], "size": w["size"]} for w in spec["wheels"]]
    if spec.get("vc_runtime"):
        vc = spec["vc_runtime"]
        out.append({"rel": vc["file"], "url": vc["url"], "sha256": vc["sha256"], "size": vc["size"]})
    m = lock["model"]
    out += [{"rel": f"{m['name']}/{f['path']}", "url": f["url"], "sha256": f["sha256"], "size": f["size"]} for f in m["files"]]
    return out


def fetch_research_files(plat: str, out: Path, *, pypi_mirror: str = "", hf_mirror: str = "") -> Dict[str, Any]:
    """照仓库的锁文件把一个平台的扩展文件下到 out（wheel 和运行库的包直接放，模型放 <模型名>/ 下），给 runtime --research 用。
    已经有、sha256 对的不重下；下完核对 sha256 和大小，对不上删掉报错。镜像只换地址的前缀，路径不变。"""
    env = os.environ.get("MEDIAR_RESEARCH_LOCK")   # 开发时换一份（测试），同 core_research_lock
    lock = json.loads((Path(env) if env else ROOT / "studio" / "research" / "ext_lock.json").read_text(encoding="utf-8"))
    files = research_file_list(lock, plat)
    sources = lock.get("sources") or {}
    got = 0
    for f in files:
        dst = out / f["rel"]
        if dst.is_file() and sha256_of(dst) == f["sha256"]:
            continue
        url = f["url"]
        for base, mirror in ((sources.get("pypi"), pypi_mirror), (sources.get("hf"), hf_mirror)):
            if base and mirror and url.startswith(base):
                url = mirror.rstrip("/") + url[len(base):]
        dst.parent.mkdir(parents=True, exist_ok=True)
        part = dst.with_name(dst.name + ".part")
        print(f"  下载 {f['rel']}（{f['size'] / 1e6:.1f} MB）", flush=True)
        try:
            import urllib.request
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "mediar-build"}), timeout=60) as r, \
                    open(part, "wb") as w:
                shutil.copyfileobj(r, w, 1 << 20)
        except OSError as e:
            part.unlink(missing_ok=True)
            raise BuildError(f"下不了 {url}：{e}") from e
        if part.stat().st_size != f["size"] or sha256_of(part) != f["sha256"]:
            part.unlink(missing_ok=True)
            raise BuildError(f"{f['rel']} 的大小或 sha256 和锁文件对不上（{url}）")
        os.replace(part, dst)
        got += f["size"]
    return {"platform": plat, "files": len(files), "size": sum(f["size"] for f in files), "downloaded": got, "out": str(out)}


def build_runtime(plat: str, out: Path, *, files: Dict[str, Path], manifests: Sequence[Path] = (),
                  research: Optional[Path] = None) -> Dict[str, Any]:
    """形态 2 的离线安装包：包里有组件的原包（components/）、只含这些组件这个平台的清单（bundle.json）、引导脚本和
    安装 / 卸载脚本。装的时候不联网：install.sh / install.ps1 → 包里的 Python 跑 bootstrap.py → studio/installer.py 逐个装。
    给了 research（fetch_research_files 下好的目录）就把拆参考视频扩展的文件也放进去（extensions/research/，约 0.55 GB），
    按 core 包里的锁文件逐个核对 sha256；bootstrap.py 装完组件以后用 `--from` 的办法装上它。"""
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from studio import components as C
    if plat not in PLATFORMS:
        raise BuildError(f"不认识的平台 {plat}")
    for need in ("python", "core"):
        if need not in files:
            raise BuildError(f"安装包至少要带 python 和 core，缺 {need}")
    doc = merged_manifest(manifests)
    by_name = {c["name"]: c for c in doc["components"]}
    comps = []
    for name, path in sorted(files.items()):
        c = by_name.get(name)
        if c is None:
            raise BuildError(f"组件清单里没有 {name}")
        spec = (c.get("platforms") or {}).get(plat)
        if not spec:
            raise BuildError(f"组件清单里 {name} 没有 {plat} 平台")
        if not spec.get("sha256"):
            raise BuildError(f"组件清单里 {name} 的 {plat} 没有校验值（{c.get('pending') or spec.get('pending') or '没核对过'}）："
                             "用 --manifest 给出包时写的清单")
        if not Path(path).is_file():
            raise BuildError(f"{name} 的包不存在：{path}")
        got = sha256_of(Path(path))
        if got != spec["sha256"]:
            raise BuildError(f"{name} 的包 {Path(path).name} 和清单的校验值对不上（{got[:12]}… ≠ {spec['sha256'][:12]}…）")
        one = {k: v for k, v in c.items() if k != "platforms"}
        one.pop("pending", None)
        one["platforms"] = {plat: {k: v for k, v in spec.items() if k != "pending"}}
        comps.append(one)
    manifest = {k: v for k, v in doc.items() if k != "components"}
    manifest["components"] = comps
    problems = C.validate(manifest)
    if problems:
        raise BuildError("清单有问题：" + "；".join(problems))
    py = next(c for c in comps if c["name"] == "python")["platforms"][plat]
    if py["unpack"] != ("zip" if plat.startswith("win") else "tar.gz"):
        raise BuildError(f"python 的包要是 {'zip' if plat.startswith('win') else 'tar.gz'}（安装脚本只会解这种）")
    core = next(c for c in comps if c["name"] == "core")
    version = core["platforms"][plat].get("version") or core["version"]
    commit = git("rev-parse", "HEAD").strip()
    names = {n: Path(p).name for n, p in files.items()}
    boot_python = "/".join(x for x in ((py.get("root") or ""), py["entries"]["python"]) if x)
    info = {"schema": "mediar.runtime-bundle/1", "version": version, "platform": plat, "commit": commit,
            "files": names, "boot_archive": names["python"], "boot_python": boot_python, "manifest": manifest}
    ext_items: List[Tuple[str, Path]] = []
    if research is not None:
        want = research_file_list(core_research_lock(Path(files["core"])), plat)
        for f in want:
            src = Path(research) / f["rel"]
            if not src.is_file():
                raise BuildError(f"拆参考视频扩展的目录里没有 {f['rel']}（先 packaging/build.py research-files --platform {plat} --out {research}）")
            if src.stat().st_size != f["size"] or sha256_of(src) != f["sha256"]:
                raise BuildError(f"拆参考视频扩展的 {f['rel']} 和锁文件对不上")
            ext_items.append((f"extensions/research/{f['rel']}", src))
        info["extensions"] = {"research": {"dir": "extensions/research", "files": len(want), "size": sum(f["size"] for f in want)}}
    win = plat.startswith("win")
    items: List[Tuple[str, bytes, bool]] = [
        ("bundle.json", (json.dumps(info, ensure_ascii=False, indent=1) + "\n").encode("utf-8"), False),
        ("bootstrap.py", (RUNTIME_DIR / "bootstrap.py").read_bytes(), False),
    ]
    if not win:
        items.append(("bundle.env", f"boot_archive={names['python']}\nboot_python={boot_python}\n".encode("utf-8"), False))
    for sname in RUNTIME_SCRIPTS["win" if win else "posix"]:
        items.append((sname, (RUNTIME_DIR / sname).read_bytes(), sname.endswith(".sh")))
    for n, p in sorted(files.items()):
        items.append((f"components/{names[n]}", Path(p).read_bytes(), False))
    for rel, src in ext_items:
        items.append((rel, src.read_bytes(), False))
    stem = f"mediar-runtime-{version}-{plat}"
    items = [(f"{stem}/{n}", d, x) for n, d, x in sorted(items)]
    mtime = int(os.environ.get("SOURCE_DATE_EPOCH") or git("log", "-1", "--format=%ct").strip())
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"{stem}.{'zip' if win else 'tar.gz'}"
    (write_zip if win else write_targz)(path, items, mtime)
    res = {"file": path.name, "platform": plat, "version": version, "sha256": sha256_of(path), "size": path.stat().st_size,
           "components": {c["name"]: c["platforms"][plat].get("version") or c["version"] for c in comps}, "commit": commit,
           "extensions": sorted(info.get("extensions") or {})}
    (out / f"{path.name}.json").write_text(json.dumps(res, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return res


def build_releases(core_dir: Path, sign_key_pem: str, *, notes: str = "", channel: str = "stable",
                   min_version: str = "", revoke: Sequence[str] = ()) -> Dict[str, Any]:
    """读 core 出包目录里的 <包>.json，生成签好名的 releases.json（格式见 studio/updater.py）。签名用 openssl。
    revoke 每项是「版本」或「版本:原因」，和 min_version 都只能比这次发的版本旧（只升不降，studio/updater.py 的 policy_problem）。"""
    sys.path.insert(0, str(ROOT))
    from studio.auth.entitlement import _b64u_encode, _canonical_payload, sign_ed25519
    from studio.auth.keys import kid_of
    from studio.updater import policy_problem
    infos = []
    for f in sorted(core_dir.glob("mediar-core-*.json")):
        try:
            infos.append(json.loads(f.read_text(encoding="utf-8")))
        except ValueError as e:
            raise BuildError(f"{f.name} 不是 JSON：{e}") from e
    if not infos:
        raise BuildError(f"{core_dir} 里没有 core 出包的记录（mediar-core-*.json）")
    versions = {i["version"] for i in infos}
    if len(versions) != 1:
        raise BuildError(f"目录里有几个版本的包：{sorted(versions)}，一次只发一个")
    if any(not i.get("url") for i in infos):
        raise BuildError("有的包没有下载地址：出包时要给 --base-url")
    if any(not str(i["url"]).startswith("https://") for i in infos):
        raise BuildError("下载地址只收 https")
    if any(i.get("dirty") for i in infos):
        raise BuildError("包里有没提交的改动（-dirty），不发")
    if "PRIVATE KEY" not in sign_key_pem:
        raise BuildError("--sign-key 要给根私钥的 PEM")
    try:
        pub = subprocess.run(["openssl", "pkey", "-pubout"], input=sign_key_pem, check=True, capture_output=True, text=True).stdout
    except (OSError, subprocess.CalledProcessError) as e:
        raise BuildError(f"openssl 读不了这把私钥：{e}") from e
    payload = {"channel": channel, "published_at": int(os.environ.get("SOURCE_DATE_EPOCH") or time.time()),
               "core": {"version": versions.pop(), "notes": notes, "commit": infos[0].get("commit"),
                        "platforms": {i["platform"]: {"url": i["url"], "sha256": i["sha256"], "size": i["size"]} for i in infos}}}
    revoked = []
    for r in revoke:
        v, _, why = str(r).partition(":")
        if not v.strip():
            raise BuildError(f"--revoke 要写成「版本」或「版本:原因」：{r!r}")
        revoked.append({"version": v.strip(), "reason": why.strip()} if why.strip() else {"version": v.strip()})
    if revoked:
        payload["core"]["revoked"] = revoked
    if min_version:
        payload["core"]["min_version"] = min_version
    problem = policy_problem(payload["core"])
    if problem:
        raise BuildError(problem)
    sig = sign_ed25519(_canonical_payload(payload), sign_key_pem)
    return {"schema": "mediar.releases/1", "payload": payload, "signatures": [{"kid": kid_of(pub), "signature": _b64u_encode(sig)}]}


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="packaging/build.py", description="出 mediar 的安装包（开发文档 R-8）")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("core", help="mediar 自己的代码（组件 core）")
    c.add_argument("--platform", action="append", choices=PLATFORMS, help="可以给几次；不给就四个平台都出")
    c.add_argument("--out", required=True, type=Path)
    c.add_argument("--version", help="不给就用组件清单里 core 的版本")
    c.add_argument("--base-url", default="", help="下载站上这个版本的目录，写进 <包>.json 的 url")
    c.add_argument("--manifest-out", type=Path, help="写一份把 core 填好的组件清单")
    c.add_argument("--merge-manifest", action="append", default=[], type=Path,
                   help="打包前先合并其他组件（editor / ffmpeg）的 --manifest-out 清单，使 core 内置完整组件校验值")
    c.add_argument("--release", action="store_true", help="发行版：覆盖 studio/_build.py")
    c.add_argument("--edition", default="", choices=("", "cn", "global"), help="编译期封印区域（cn 或 global，采用内置 WUKON-LIC 公钥信任根）")
    c.add_argument("--brain-api-base", default="", help="发行版云端大脑 API 根地址覆盖（https://...）")
    c.add_argument("--hub", default="", help="发行版的默认 Hub（https://）")
    c.add_argument("--lease-pubkey", type=Path, help="Hub 的验签公钥 PEM 文件")
    c.add_argument("--root-pubkey", type=Path, help="根公钥 PEM 文件")
    c.add_argument("--update-url", default="", help="发行版的版本清单地址（https://…/releases.json，mediar update 查它）")
    c.add_argument("--no-check", action="store_true", help="不自检")
    rt = sub.add_parser("runtime", help="形态 2 的离线安装包：自带 Python + mediar 自己的代码（+ 可选的其他组件），装时不联网")
    rt.add_argument("--platform", required=True, choices=PLATFORMS)
    rt.add_argument("--core", required=True, type=Path, help="core 的包（packaging/build.py core 出的）")
    rt.add_argument("--python", required=True, type=Path, help="Python 的包（组件清单里那个官方包）")
    rt.add_argument("--component", action="append", default=[], metavar="名字=包", help="再带的组件，比如 node=… chrome=…，可以给几次")
    rt.add_argument("--manifest", action="append", default=[], type=Path, help="出包时 --manifest-out 写的清单（core、编辑器、ffmpeg 的校验值从这里来），可以给几次")
    rt.add_argument("--research", type=Path, help="再带拆参考视频扩展：research-files 下好的目录（约 0.55 GB），装包时一起装上")
    rt.add_argument("--out", required=True, type=Path)
    rf = sub.add_parser("research-files", help="照锁文件把一个平台的拆参考视频扩展文件下好（给 runtime --research），核对 sha256")
    rf.add_argument("--platform", required=True, choices=PLATFORMS)
    rf.add_argument("--out", required=True, type=Path)
    rf.add_argument("--pypi-mirror", default="", help="换掉 https://files.pythonhosted.org，如 https://pypi.tuna.tsinghua.edu.cn")
    rf.add_argument("--hf-mirror", default="", help="换掉 https://huggingface.co，如 https://hf-mirror.com")
    r = sub.add_parser("releases", help="版本清单 releases.json（mediar update 读它），用离线根钥签名")
    r.add_argument("--core-dir", required=True, type=Path, help="core 出包的目录（里面的 <包>.json 要有 url：出包时给 --base-url）")
    r.add_argument("--sign-key", required=True, type=Path, help="根私钥 PEM（python3 -m hub.keys root-keygen 生成，离线保存）")
    r.add_argument("--out", required=True, type=Path)
    r.add_argument("--notes", default="", help="这一版改了什么（mediar update --check 显示给创作者）")
    r.add_argument("--channel", default="stable")
    r.add_argument("--min-version", default="", help="比它旧的版本提醒尽快更新（不拦；不能比这次发的新）")
    r.add_argument("--revoke", action="append", default=[], metavar="版本[:原因]",
                   help="撤回发出去有大问题的版本（可以给几次；只能比这次发的旧），装着它的人会被提醒尽快更新")
    e = sub.add_parser("editor", help="mediar 编辑器（打了 editor/patches/ 的 FilmCraft，组件 editor-cli / editor-desktop）")
    e.add_argument("--platform", required=True, choices=PLATFORMS, help="编出来的程序是哪个平台的")
    e.add_argument("--src", required=True, type=Path, help="编它的 FilmCraft 源码检出（要按顺序打全 editor/patches/，许可文件从这里取）")
    e.add_argument("--cli", type=Path, help="编好的 filmcraft-cli（Windows 是 .exe）")
    e.add_argument("--desktop", type=Path, help="编好的桌面版：filmcraft(.exe)，macOS 给 .app 目录")
    e.add_argument("--out", required=True, type=Path)
    e.add_argument("--version", help="不给就是「<FilmCraft 标签>-mediar.<补丁个数>」，比如 0.20.1-mediar.6")
    e.add_argument("--base-url", default="")
    e.add_argument("--fonts", type=Path, help="编进去的 craft-fonts 检出（记它的提交）")
    e.add_argument("--manifest-out", type=Path, help="写一份把 editor-cli / editor-desktop 换成这些包的组件清单（文件已经有就在它上面改，几个平台可以接着写）")
    e.add_argument("--no-check", action="store_true")
    f = sub.add_parser("ffmpeg", help="LGPL 的 FFmpeg（组件 ffmpeg；CI 从 ffmpeg.org 的源码编）")
    f.add_argument("--platform", required=True, choices=PLATFORMS)
    f.add_argument("--src", required=True, type=Path, help="configure 过、编好的 FFmpeg 源码目录（读 RELEASE、config.h、许可文件）")
    f.add_argument("--ffmpeg", required=True, type=Path)
    f.add_argument("--ffprobe", required=True, type=Path)
    f.add_argument("--out", required=True, type=Path)
    f.add_argument("--version", help="不给就是源码的 RELEASE，比如 9.1")
    f.add_argument("--source-url", default="", help="源码包的下载地址（https，LGPL 要写明）")
    f.add_argument("--source-sha256", default="")
    f.add_argument("--base-url", default="")
    f.add_argument("--manifest-out", type=Path, help="写一份把 ffmpeg 换成这个包的组件清单（文件已经有就在它上面改）")
    f.add_argument("--no-check", action="store_true")
    a = ap.parse_args(argv)
    if a.cmd == "ffmpeg":
        try:
            info = build_ffmpeg(a.platform, a.out, src=a.src, ffmpeg=a.ffmpeg, ffprobe=a.ffprobe, version=a.version, source_url=a.source_url,
                                source_sha256=a.source_sha256, base_url=a.base_url, check=not a.no_check, manifest_out=a.manifest_out)
        except BuildError as e:
            print(f"出包失败：{e}", file=sys.stderr)
            return 2
        chk = info.get("check")
        state = "没自检" if chk is None else (("自检过了" + ("（跑过）" if chk.get("ran") else "（别的平台的，只看了文件）")) if chk["ok"] else "自检没过")
        print(f"{info['file']}  {info['size'] / 1e6:.1f} MB  sha256 {info['sha256'][:16]}…  {state}")
        print(f"{info['license']}；configure {info['configuration']}")
        if chk and chk.get("ran"):
            print(f"H.264 编码器：{'、'.join(chk.get('h264') or []) or '没有'}；连的库：{'、'.join(chk.get('linked') or []) or '（没查）'}")
        for p in (chk or {}).get("problems", []):
            print(f"    {p}")
        return 1 if chk and not chk["ok"] else 0
    if a.cmd == "editor":
        try:
            res = build_editor(a.platform, a.out, src=a.src, cli=a.cli, desktop=a.desktop, version=a.version, base_url=a.base_url,
                               fonts=a.fonts, check=not a.no_check, manifest_out=a.manifest_out)
        except BuildError as e:
            print(f"出包失败：{e}", file=sys.stderr)
            return 2
        bad = False
        for info in res.values():
            chk = info.get("check")
            state = "没自检" if chk is None else (("自检过了" + ("（跑过）" if chk.get("ran") else "（没跑：桌面版或别的平台的，只看了文件）")) if chk["ok"] else "自检没过")
            print(f"{info['file']}  {info['size'] / 1e6:.1f} MB  sha256 {info['sha256'][:16]}…  {state}")
            if chk and not chk["ok"]:
                bad = True
                for p in chk["problems"]:
                    print(f"    {p}")
        print("FilmCraft " + str(next(iter(res.values()))["filmcraft_tag"]) + " + " + "、".join(p["file"][:4] for p in next(iter(res.values()))["patches"]))
        return 1 if bad else 0
    if a.cmd == "runtime":
        files = {"core": a.core, "python": a.python}
        try:
            for kv in a.component:
                n, _, p = kv.partition("=")
                if not n or not p or n in files:
                    raise BuildError(f"--component 要写成 名字=包，不能重复：{kv}")
                files[n] = Path(p)
            res = build_runtime(a.platform, a.out, files=files, manifests=a.manifest, research=a.research)
        except (BuildError, OSError, ValueError) as e:
            print(f"出安装包失败：{e}", file=sys.stderr)
            return 2
        print(f"{res['file']}  {res['size'] / 1e6:.1f} MB  sha256 {res['sha256'][:16]}…  组件："
              + "、".join(f"{k} {v}" for k, v in sorted(res["components"].items()))
              + (f"；扩展：{'、'.join(res['extensions'])}" if res["extensions"] else ""))
        return 0
    if a.cmd == "research-files":
        try:
            res = fetch_research_files(a.platform, a.out, pypi_mirror=a.pypi_mirror, hf_mirror=a.hf_mirror)
        except (BuildError, OSError, ValueError) as e:
            print(f"下载失败：{e}", file=sys.stderr)
            return 2
        print(f"{a.out}：{res['platform']} 的 {res['files']} 个文件，共 {res['size'] / 1e6:.0f} MB（这次下了 {res['downloaded'] / 1e6:.0f} MB）")
        return 0
    if a.cmd == "releases":
        try:
            doc = build_releases(a.core_dir, a.sign_key.read_text(encoding="utf-8"), notes=a.notes, channel=a.channel,
                                 min_version=a.min_version, revoke=a.revoke)
        except (BuildError, OSError) as e:
            print(f"出版本清单失败：{e}", file=sys.stderr)
            return 2
        a.out.parent.mkdir(parents=True, exist_ok=True)
        a.out.write_text(json.dumps(doc, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        core = doc["payload"]["core"]
        print(f"{a.out}：core {core['version']}，{len(core['platforms'])} 个平台（{'、'.join(core['platforms'])}），签名钥 {doc['signatures'][0]['kid']}"
              + (f"，撤回 {'、'.join(r['version'] for r in core['revoked'])}" if core.get("revoked") else "")
              + (f"，最低版本 {core['min_version']}" if core.get("min_version") else ""))
        return 0
    try:
        manifest = json.loads((ROOT / "packaging" / "components.json").read_text(encoding="utf-8"))
        version = a.version or next(x for x in manifest["components"] if x["name"] == "core")["version"]
        if Path(version).name != version or version in (".", ".."):
            raise BuildError(f"版本号不能当目录名：{version!r}")
        release = None
        if a.release:
            release = build_py(a.hub, a.lease_pubkey.read_text(encoding="utf-8") if a.lease_pubkey else "",
                               a.root_pubkey.read_text(encoding="utf-8") if a.root_pubkey else "", a.update_url,
                               edition=a.edition, brain_api_base=a.brain_api_base)
        elif a.hub or a.lease_pubkey or a.root_pubkey or a.update_url or a.edition or a.brain_api_base:
            raise BuildError("--edition / --brain-api-base / --hub / --lease-pubkey / --root-pubkey / --update-url 只在 --release 时用")
        res = build_core(a.platform or PLATFORMS, a.out, version=version, base_url=a.base_url, release=release,
                         check=not a.no_check, manifest_out=a.manifest_out, merge_manifests=a.merge_manifest)
    except BuildError as e:
        print(f"出包失败：{e}", file=sys.stderr)
        return 2
    bad = False
    for plat, info in res.items():
        chk = info.get("check")
        state = "没自检" if chk is None else ("自检过了" if chk["ok"] else "自检没过")
        print(f"{info['file']}  {info['size'] / 1e6:.1f} MB  {info['files']} 个文件  sha256 {info['sha256'][:16]}…  {state}")
        if chk and not chk["ok"]:
            bad = True
            for p in chk["problems"]:
                print(f"    {p}")
    first = next((i["check"] for i in res.values() if i.get("check")), None)
    if first:
        print(f"MCP 工具 {first.get('tools')} 个，studio 模块 import 了 {first.get('modules')} 个")
        if first.get("import_missing"):
            print("缺第三方包 import 不了的模块（R-3 要带的轮子）：" + "；".join(f"{k}：{', '.join(v)}" for k, v in first["import_missing"].items()))
        print("包里 import 的第三方包：" + ("、".join(first["third_party"]) or "没有"))
    if any(i["dirty"] for i in res.values()):
        print("注意：包里的文件有没提交的改动（MEDIAR_CORE.json 的 commit 带 -dirty），正式发布前先提交")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
