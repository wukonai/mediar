"""可选扩展（开发文档 C-5）：Remotion（remotion）和拆参考视频（research）。装在 MEDIAR_HOME/extensions/<名字>/，`mediar ext` 管。
拆参考视频的装法见本文件后半（_install_research）。

Remotion 不是开源许可：个人、3 人及以下的营利公司、非营利组织免费；4 人及以上的公司要买 Company License。所以：
- 装之前把 LICENSE_NOTICE 给人看，要人自己输入「同意」（脚本里加 --accept-license，等于说看过了）；
  同意的时间、方式、看到的那段话的 sha256 记在扩展目录的 mediar-ext.json，`mediar ext list`、`mediar doctor` 报。
- mediar 的四个核心引擎不用它（Chrome 无头 + ffmpeg），不装照样出片。

装法：在 extensions/.staging-<名字>-* 里写一份 package.json（依赖照抄 studio/core/package.json 的 dependencies，
版本写死），npm 缓存放同目录的临时文件夹、装完删掉，跑 `npm install --omit=dev --ignore-scripts --no-audit --no-fund`，核对每个依赖装上的版本，写 mediar-ext.json，
再整个目录换过去（旧的先挪开，换好了再删；装失败旧的不动）。npm 用找到的 node 旁边那份 npm-cli.js，没有再找 PATH 里的 npm；
镜像给 registry（命令行 --registry 或 MEDIAR_NPM_REGISTRY）。开发版可以用 MEDIAR_NPM_CLI 换一个 npm-cli.js（测试用），发行版不认。
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.parse
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from studio.runtime import REPO_ROOT, get_mediar_home, get_runtime_root, locate_node

META = "mediar-ext.json"
CONFIRM_WORD = "同意"

LICENSE_NOTICE = """Remotion 的许可（以 https://www.remotion.dev/license 原文为准）：
  · Remotion 不是开源软件，用的是 Remotion License。
  · 个人、3 人及以下的营利公司、非营利组织：免费用。
  · 4 人及以上的公司（按公司总人数算，不只是做视频的人）：要先在 https://www.remotion.pro 买 Company License。
  · mediar 不替你买授权，也不替你判断要不要买；mediar 的四个核心引擎不用 Remotion，不装也能出片。
装 Remotion 就是你确认自己符合免费条件，或者你的公司已经买了授权。"""

EXTENSIONS: Dict[str, Dict[str, Any]] = {
    "remotion": {
        "kind": "npm",
        "title": "Remotion 扩展（动效素材库的模板渲染）",
        "package_json": REPO_ROOT / "studio" / "core" / "package.json",
        "notice": LICENSE_NOTICE,
        "check": "remotion",          # 装好以后 node_modules/<它>/package.json 必须在
        "accept": ("typed", "flag"),  # 商业许可：只认人自己同意，agent 不能替人装
    },
    "research": {
        "kind": "python",
        "title": "拆参考视频扩展（faster-whisper 语音识别 + whisper-small 模型，dissect_reference_video 要）",
        "lock": REPO_ROOT / "studio" / "research" / "ext_lock.json",
        # 都是开源许可，要同意的是下多少、从哪下：agent 问过创作者可以替他装；installer 是离线安装包里带着、装包时一起装的；
        # app 是创作者在独立版的引导或右栏「mediar 工具」里看过要下什么、自己点了装（mediar setup ext research）
        "accept": ("typed", "flag", "agent", "installer", "app"),
    },
}

# 独立版的引导（「扩展功能」一步）和右栏「mediar 工具」列的扩展和介绍（ui_rows()）。动效模板要的 remotion 不列：
# 那个功能还没做（右栏「即将推出」里是个灰按钮），现在装了也用不上；要装照旧在终端里 mediar ext install remotion
UI_TEXT: Dict[str, Dict[str, str]] = {
    "research": {"title": "拆参考视频",
                 "unlocks": "对标爆款：拆一条参考视频的切镜、画面、响度和逐字稿，反推一份能直接拿去做片的蓝图",
                 "license": "Python 包是开源许可（MIT、BSD、Apache 2.0、MPL 2.0 等，以各项目的原文为准），语音识别模型 whisper-small 是 MIT 许可"},
}


class ExtensionError(Exception):
    """code：unknown 没这个扩展；license 没同意许可；npm 找不到 npm；install 装失败；missing 没装；
    unsupported 这个平台没有；python 跑 mediar 的 Python 版本和扩展的包对不上；offline / checksum 等下载的错（同 studio/installer.py）。"""

    def __init__(self, msg: str, code: str = "install"):
        super().__init__(msg)
        self.code = code


def extensions_home() -> Path:
    return get_mediar_home() / "extensions"


def get(name: str) -> Dict[str, Any]:
    if name not in EXTENSIONS:
        raise ExtensionError(f"没有叫 {name} 的扩展，有：" + "、".join(EXTENSIONS), "unknown")
    return EXTENSIONS[name]


def notice_text(name: str) -> str:
    """装之前给人看的那段话（拆参考视频的按本机平台从锁文件算：要下的包、许可、大小）。"""
    ext = get(name)
    return ext["notice"] if ext["kind"] == "npm" else research_notice()


def notice_sha256(name: str) -> str:
    return hashlib.sha256(notice_text(name).encode("utf-8")).hexdigest()


def summary(name: str) -> str:
    """一行「要装什么」，`mediar ext install` 在许可后面打。"""
    ext = get(name)
    if ext["kind"] == "npm":
        deps = pinned_dependencies(name)
        return f"{len(deps)} 个 npm 包（{name} {deps.get(name, '')}）"
    lock, spec = research_lock(), research_platform()
    vc = " + 微软 VC++ 运行库" if spec.get("vc_runtime") else ""
    return (f"{len(spec['wheels'])} 个 Python 包{vc} + 语音识别模型 {lock['model']['name']}，"
            f"共约 {_mb(spec['size'] + lock['model']['size'])}")


def pinned_dependencies(name: str) -> Dict[str, str]:
    """要装的依赖和版本。Remotion：照抄 studio/core/package.json 的 dependencies（只要写死的版本，^ ~ 这类不收）；
    拆参考视频：锁文件里本平台的 wheel。"""
    if get(name)["kind"] == "python":
        spec = research_platform()
        vc = spec.get("vc_runtime")
        return {**{w["name"]: w["version"] for w in spec["wheels"]}, **({vc["name"]: vc["version"]} if vc else {})}
    src = Path(get(name)["package_json"])
    try:
        deps = json.loads(src.read_text(encoding="utf-8")).get("dependencies") or {}
    except (OSError, ValueError) as e:
        raise ExtensionError(f"读不了 {src}：{e}") from e
    bad = [f"{k}@{v}" for k, v in deps.items() if not isinstance(v, str) or not v[:1].isdigit()]
    if not deps or bad:
        raise ExtensionError(f"{src} 的 dependencies 要写死版本：" + ("、".join(bad) or "是空的"))
    return dict(sorted(deps.items()))


def _read_json(p: Path) -> Optional[Dict[str, Any]]:
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def status(name: str) -> Dict[str, Any]:
    """装没装、装的哪个版本、许可什么时候怎么同意的、依赖齐不齐（和现在要的版本比）。"""
    ext = get(name)
    if ext["kind"] == "python":
        return research_status()
    d = extensions_home() / name
    meta = _read_json(d / META) or {}
    pkg = _read_json(d / "node_modules" / ext["check"] / "package.json")
    want = pinned_dependencies(name)
    have = {k: (_read_json(d / "node_modules" / k / "package.json") or {}).get("version") for k in want} if pkg else {}
    stale = sorted(k for k, v in want.items() if have.get(k) != v) if pkg else []
    return {"name": name, "title": ext["title"], "path": str(d), "installed": bool(pkg),
            "version": (pkg or {}).get("version"), "license": meta.get("license"),
            "installed_at": meta.get("installed_at"), "stale": stale}


def list_all() -> List[Dict[str, Any]]:
    return [status(n) for n in EXTENSIONS]


def ui_rows() -> List[Dict[str, Any]]:
    """独立版的引导和右栏「mediar 工具」显示的扩展（setup.json 和 mediar-mcp 的 studio.json 里的 extensions）。不联网。
    where：app 在界面里点一下就能装（mediar setup ext <名字>），terminal 要人自己在终端里同意许可再装；
    agent：agent 问过创作者能不能替他装（mediar_runtime）；blocked：现在装不了的原因（这个平台没有、缺 VC++ 运行库）；
    usable=false 而 installed 时 note 是为什么用不了。"""
    rows = []
    for name in UI_TEXT:   # 拆参考视频在前
        ext = EXTENSIONS[name]
        row: Dict[str, Any] = {"id": name, **UI_TEXT[name], "installed": False, "usable": False, "stale": False, "version": None,
                               "via": None, "size": None, "where": "app" if "app" in ext["accept"] else "terminal",
                               "agent": "agent" in ext["accept"], "command": f"mediar ext install {name}", "blocked": None, "note": None}
        try:
            st = status(name)
            row.update(installed=bool(st["installed"]), stale=bool(st["stale"]), version=st.get("version"),
                       via=(st.get("license") or {}).get("via"))
            if ext["kind"] == "python":
                lock = research_lock()
                spec = research_platform()
                row["size"] = spec["size"] + lock["model"]["size"]
                if spec.get("vc_runtime"):
                    row["license"] += "；还带微软 VC++ 运行库的两个文件（按微软的可再发行条款原样随程序分发）"
                if st["installed"]:
                    rr = research_runtime()
                    row["usable"], row["note"] = bool(rr["ok"]), (None if rr["ok"] else rr["reason"])
                else:
                    if _resolve_existing_research_python(lock["python"]) is None:
                        mspec = _managed_python_spec(lock["python"])
                        if mspec:
                            row["size"] += int(mspec[1].get("size") or 0)
                        else:
                            row["blocked"] = f"当前平台暂不支持自动安装 Python {lock['python']} 运行时"
                    vc = vc_precheck()
                    if not vc["ok"]:
                        row["blocked"] = vc_runtime_hint(vc["problem"])
            else:
                row["usable"] = row["installed"]
        except ExtensionError as e:
            row["blocked"] = str(e)
        rows.append(row)
    return rows


def locate_npm() -> Dict[str, Optional[str]]:
    """npm 怎么起：{"argv": [...] 或 None, "source"}。node 旁边的 npm-cli.js（用那个 node 跑，Windows 上不经 .cmd）→ PATH 里的 npm。"""
    from studio import _build
    node = locate_node()["path"]
    env = os.environ.get("MEDIAR_NPM_CLI")
    if env and not _build.RELEASE:
        if not node:
            return {"argv": None, "source": "missing"}
        return {"argv": [node, str(Path(env).resolve())], "source": "env:MEDIAR_NPM_CLI"}
    if node:
        nd = Path(node).resolve().parent
        for cli in (nd.parent / "lib" / "node_modules" / "npm" / "bin" / "npm-cli.js",   # POSIX：<prefix>/bin/node
                    nd.parent / "libexec" / "lib" / "node_modules" / "npm" / "bin" / "npm-cli.js",  # macOS Homebrew：<cellar>/bin/node
                    nd / "node_modules" / "npm" / "bin" / "npm-cli.js"):               # Windows：<目录>\node.exe
            if cli.is_file():
                return {"argv": [node, str(cli)], "source": "node"}
    w = shutil.which("npm")
    return {"argv": [w], "source": "system"} if w else {"argv": None, "source": "missing"}


def _rmtree(p: Path) -> None:
    shutil.rmtree(p, ignore_errors=True)


def install(name: str, accepted_via: str, registry: Optional[str] = None,
            log: Optional[Callable[[str], None]] = None, timeout: int = 1800, *, pypi_mirror: Optional[str] = None,
            hf_mirror: Optional[str] = None, from_dir: Optional[str] = None, progress=None) -> Dict[str, Any]:
    """装扩展。accepted_via 是人怎么同意许可的（"typed" 自己输入了「同意」、"flag" 加了 --accept-license、
    "agent" agent 在对话里问过创作者、他同意了；Remotion 不认 "agent"）；调用的人负责先把 notice_text 给人看。
    返回 status(name) 加 {"npm": 来源}（拆参考视频加 {"downloaded": 字节}）。"""
    ext = get(name)
    if accepted_via not in ext["accept"]:
        raise ExtensionError(f"没同意{ext['title']}的许可，没装。" + ("Remotion 是商业许可，要人自己在终端里同意。" if name == "remotion" else ""),
                             "license")
    if ext["kind"] == "python":
        return _install_research(accepted_via, pypi_mirror=pypi_mirror, hf_mirror=hf_mirror, from_dir=from_dir,
                                 log=log, progress=progress)
    deps = pinned_dependencies(name)
    npm = locate_npm()
    if not npm["argv"]:
        raise ExtensionError("没找到 npm：装 Remotion 要 Node.js 自带的 npm。先装 Node.js（mediar doctor 看找没找到 node）。", "npm")
    home = extensions_home()
    home.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=f".staging-{name}-", dir=home))
    cache = Path(tempfile.mkdtemp(prefix=".staging-npm-cache-", dir=home))   # 装完就删，不在用户机器上留一份 npm 缓存
    try:
        (stage / "package.json").write_text(json.dumps(
            {"name": f"mediar-ext-{name}", "private": True, "description": ext["title"], "dependencies": deps},
            ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        reg = registry or os.environ.get("MEDIAR_NPM_REGISTRY")
        argv = [*npm["argv"], "install", "--omit=dev", "--ignore-scripts", "--no-audit", "--no-fund", "--no-update-notifier",
                *(["--registry", reg] if reg else [])]
        env = dict(os.environ, npm_config_cache=str(cache))
        if log:
            log(f"npm install（{len(deps)} 个包{'，源 ' + reg if reg else ''}）")
        try:
            p = subprocess.run(argv, cwd=str(stage), env=env, capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=timeout)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise ExtensionError(f"npm 没跑完：{e}") from e
        (stage / "npm-install.log").write_text((p.stdout or "") + (p.stderr or ""), encoding="utf-8")
        if p.returncode != 0:
            tail = " ".join(((p.stderr or p.stdout or "").strip().splitlines() or [""])[-3:])[-400:]
            raise ExtensionError(f"npm install 失败（退出码 {p.returncode}）：{tail}。连不上 npm 时可以换镜像："
                                 "--registry https://registry.npmmirror.com")
        wrong = []
        for k, v in deps.items():
            got = (_read_json(stage / "node_modules" / k / "package.json") or {}).get("version")
            if got != v:
                wrong.append(f"{k}（要 {v}，装上的是 {got or '没有'}）")
        if wrong:
            raise ExtensionError("装上的版本不对：" + "、".join(wrong))
        now = _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds")
        (stage / META).write_text(json.dumps({
            "name": name, "installed_at": now, "dependencies": deps, "npm": npm["source"], "registry": reg,
            "license": {"accepted_at": now, "via": accepted_via, "notice_sha256": notice_sha256(name)},
        }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        dest = home / name
        old = None
        if dest.exists():
            old = Path(tempfile.mkdtemp(prefix=f".old-{name}-", dir=home))
            os.replace(dest, old / name)
        try:
            os.replace(stage, dest)
        except OSError:
            if old:
                os.replace(old / name, dest)
            raise
        if old:
            _rmtree(old)
    finally:
        _rmtree(cache)
        if stage.exists():
            _rmtree(stage)
    return {**status(name), "npm": npm["source"]}


def uninstall(name: str) -> Dict[str, Any]:
    get(name)
    home = extensions_home()
    dest = home / name
    if not dest.exists():
        raise ExtensionError(f"{name} 没装。", "missing")
    trash = Path(tempfile.mkdtemp(prefix=f".old-{name}-", dir=home))
    os.replace(dest, trash / name)
    _rmtree(trash)
    return {"name": name, "removed": str(dest)}


# ---------- 拆参考视频（research） ----------
#
# 锁文件 studio/research/ext_lock.json（packaging/research_lock.py 生成）：每个平台一组 wheel，加 whisper-small 模型的每个文件，
# 都写死地址、sha256、大小。只有 dissect 真用到的 8–9 个包，不装 PyAV（带 GPL 版 FFmpeg）、huggingface_hub
# （studio/research/launch.py 放占位模块）。装法：
# - 先全部下到 MEDIAR_HOME/runtime/.downloads/<sha256>（studio/installer.py 的 fetch：断点续传、核对 sha256 和大小）。
#   镜像：--pypi-mirror / MEDIAR_PYPI_MIRROR 换掉 https://files.pythonhosted.org，--hf-mirror / MEDIAR_HF_MIRROR 换掉
#   https://huggingface.co，后面的路径不变、sha256 照样核对；--from <目录> 用下好的文件（wheel 按文件名找，模型文件在
#   <目录>/whisper-small/ 下或直接在 <目录> 下）。
# - 在 extensions/.staging-research-* 里：wheel 解进 site/（不用 pip：wheel 是 zip，.data/purelib、platlib 并进 site，脚本和
#   头文件不要，跳出目录的路径拒绝），模型文件挪进 models/whisper-small/。
# - 用跑 mediar 的这个 Python 起 launch.py --check：包都能 import、VAD 能起来、模型能加载。
# - 写 mediar-ext.json，整个目录换过去，删 .downloads 里下的 wheel。没装成时挪走的模型文件放回 .downloads，重跑不用再下 480 MB。
# 包是给锁文件写的 Python 版本（mediar 自带的 3.12）编的：跑 mediar 的不是这个版本就不装。

MIRROR_HINT = ("国内网络可以用镜像：mediar ext install research --pypi-mirror https://pypi.tuna.tsinghua.edu.cn "
               "--hf-mirror https://hf-mirror.com（或设 MEDIAR_PYPI_MIRROR、MEDIAR_HF_MIRROR）；也可以在别处下好以后 --from <目录>。")


def _mb(n: int) -> str:
    return f"{n / 1e6:.0f} MB"


def research_lock() -> Dict[str, Any]:
    """锁文件。开发版可以用 MEDIAR_RESEARCH_LOCK 换一份（测试用本机的假 wheel、假模型），发行版不认。"""
    from studio import _build
    env = os.environ.get("MEDIAR_RESEARCH_LOCK")
    p = Path(env) if env and not _build.RELEASE else Path(get("research")["lock"])
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ExtensionError(f"读不了 {p}：{e}") from e
    if doc.get("schema") != "mediar.research-ext/1":
        raise ExtensionError(f"{p} 不是拆参考视频扩展的锁文件（schema {doc.get('schema')}）")
    return doc


def research_platform(plat: Optional[str] = None) -> Dict[str, Any]:
    from studio import components as C
    plat = plat or C.platform_key()
    plats = research_lock().get("platforms") or {}
    spec = plats.get(plat or "")
    if not spec:
        raise ExtensionError(f"拆参考视频扩展没有这个平台（{plat or '认不出的平台'}）的包，有：" + "、".join(plats), "unsupported")
    return spec


def research_files(plat: Optional[str] = None) -> List[Dict[str, Any]]:
    """这个平台的扩展要的每个文件：{"kind": wheel / vcrt / model, "rel", "url", "sha256", "size"}。rel 是放在 --from 目录里的
    相对路径（wheel 和运行库的包直接放，模型文件放 <模型名>/ 下），离线安装包（packaging/build.py runtime --research）按它摆。"""
    lock, spec = research_lock(), research_platform(plat)
    out = [{"kind": "wheel", "rel": w["file"], "url": w["url"], "sha256": w["sha256"], "size": w["size"]} for w in spec["wheels"]]
    vc = spec.get("vc_runtime")
    if vc:
        out.append({"kind": "vcrt", "rel": vc["file"], "url": vc["url"], "sha256": vc["sha256"], "size": vc["size"]})
    m = lock["model"]
    out += [{"kind": "model", "rel": f"{m['name']}/{f['path']}", "url": f["url"], "sha256": f["sha256"], "size": f["size"]}
            for f in m["files"]]
    return out


def research_notice() -> str:
    lock, spec = research_lock(), research_platform()
    m = lock["model"]
    pkgs = "、".join(f"{w['name']} {w['version']}（{w['license']}）" for w in spec["wheels"])
    lines = [
        "「拆参考视频」扩展要从网上下这些文件（以各项目的许可原文为准）：",
        f"  · {len(spec['wheels'])} 个 Python 包，约 {_mb(spec['size'])}，从 PyPI（files.pythonhosted.org）下：{pkgs}。",
        f"  · 语音识别模型 {m['name']}（Hugging Face 上的 {m['repo']}，{m['license']}），约 {_mb(m['size'])}，从 huggingface.co 下。",
        "  · 每个文件的版本和 sha256 都写死在 mediar 里，对不上就不装；装到 MEDIAR_HOME/extensions/research/，只在这台电脑上用。",
        "  · 不装 PyAV（它的包里带 GPL 版 FFmpeg）：音频由 mediar 自带的 ffmpeg 解好再交给语音识别。",
    ]
    vc = spec.get("vc_runtime")
    if vc:
        names = "、".join(f["name"] for f in vc["files"])
        lines.append(f"  · 另带微软 VC++ 运行库的 {names}（{vc['files'][0]['version']}，约 {_mb(vc['size'])}）：语音识别的两个包要它，"
                     f"从 PyPI 的 {vc['name']} 包里取微软签过名的原文件，按微软的可再发行条款随 mediar 分发；"
                     "只放在扩展目录里给拆参考视频用，不装进系统。")
    if spec.get("min_macos"):
        lines.append(f"  · 要 macOS {spec['min_macos']} 以上。")
    lines.append("装就是你同意从这两个地方下这些文件、按它们各自的许可使用。")
    return "\n".join(lines)


def research_dir() -> Path:
    return extensions_home() / "research"


def research_status() -> Dict[str, Any]:
    ext = get("research")
    d = research_dir()
    meta = _read_json(d / META) or {}
    mm = meta.get("model") or {}
    model = d / "models" / mm.get("name", "whisper-small")
    vcm = meta.get("vc_runtime") or {}
    installed = (bool(mm) and (d / "site").is_dir() and all((model / f).is_file() for f in mm.get("files") or [""])
                 and all((d / "vcrt" / f["name"]).is_file() for f in vcm.get("files") or []))
    stale: List[str] = []
    if installed:
        try:
            have = meta.get("wheels") or {}
            stale = sorted(k for k, v in pinned_dependencies("research").items() if have.get(k) != v)
            lm = research_lock()["model"]
            if mm.get("revision") != lm["revision"]:
                stale.append(lm["name"])
        except ExtensionError:
            pass
    return {"name": "research", "title": ext["title"], "path": str(d), "installed": installed,
            "version": (meta.get("wheels") or {}).get("faster-whisper") if installed else None,
            "license": meta.get("license"), "installed_at": meta.get("installed_at"), "stale": stale,
            "python": (meta.get("python") or {}).get("version"), "model": str(model) if installed else None,
            "site": str(d / "site") if installed else None, "size": meta.get("size")}


def _python_now() -> str:
    return f"{sys.version_info[0]}.{sys.version_info[1]}"


_PY_VER_CACHE: Dict[Tuple[str, int], Optional[str]] = {}


def _minor_ver(version: str) -> str:
    parts = [p for p in str(version or "").strip().split(".") if p.isdigit()]
    return f"{parts[0]}.{parts[1]}" if len(parts) >= 2 else ""


def _probe_python_version(exe: str) -> Optional[str]:
    p = Path(exe)
    if not p.is_file():
        return None
    try:
        if os.path.samefile(p, sys.executable):
            return _python_now()
    except OSError:
        pass
    try:
        key = (str(p.resolve()), p.stat().st_mtime_ns)
    except OSError:
        return None
    if key in _PY_VER_CACHE:
        return _PY_VER_CACHE[key]
    ver: Optional[str] = None
    try:
        res = subprocess.run(
            [str(p), "-c", "import sys; print(f'{sys.version_info[0]}.{sys.version_info[1]}')"],
            capture_output=True, text=True, encoding="utf-8", timeout=10,
        )
        if res.returncode == 0:
            ver = _minor_ver(res.stdout) or None
    except (OSError, subprocess.SubprocessError):
        ver = None
    _PY_VER_CACHE[key] = ver
    return ver


def _managed_python_spec(target_ver: str) -> Optional[Tuple[Dict[str, Any], Dict[str, Any]]]:
    from studio import components as C
    try:
        doc = C.load_manifest()
        if not C.installable("python", None, doc):
            return None
        if _minor_ver(C.version_for("python", None, doc)) != target_ver:
            return None
        spec = C.platform_spec("python", None, doc)
        return (doc, spec) if spec else None
    except C.ComponentError:
        return None


def _resolve_existing_research_python(target_ver: str, recorded: Optional[str] = None) -> Optional[str]:
    from studio import components as C
    if not target_ver:
        return None
    if _python_now() == target_ver:
        return sys.executable
    cands: List[Optional[Path]] = [C.entry_path("python", "python")]
    rt = get_runtime_root()
    if rt:
        exe_name = "python.exe" if os.name == "nt" else "bin/python3"
        cands.append(rt / "python" / exe_name)
        cands.append(rt / "python" / ("python.exe" if os.name == "nt" else "python3"))
    if recorded:
        cands.append(Path(recorded))
    seen: set = set()
    for cand in cands:
        if not cand or not cand.is_file():
            continue
        try:
            resolved = str(cand.resolve())
        except OSError:
            resolved = str(cand)
        if resolved in seen:
            continue
        seen.add(resolved)
        if _probe_python_version(resolved) == target_ver:
            return resolved
    return None


def _find_local_python_archive(from_dir: Path, spec: Dict[str, Any]) -> Optional[Path]:
    raw_name = Path(urllib.parse.urlsplit(str(spec.get("url") or "")).path).name
    names = [n for n in dict.fromkeys((urllib.parse.unquote(raw_name), raw_name)) if n]
    for base in (from_dir, from_dir / "python"):
        for name in names:
            p = base / name
            if p.is_file():
                return p
    return None


# Windows 上 ctranslate2、onnxruntime 链接微软 VC++ 运行库（msvcp140.dll、msvcp140_1.dll），wheel 里不带，mediar 自带的
# embeddable Python 只带 vcruntime140*.dll；onnxruntime 1.19 是 VS 17.10 编的，msvcp140 低于 14.40 时在 std::mutex 上崩
VC_REDIST_URL = "https://aka.ms/vs/17/release/vc_redist.x64.exe"
VC_MIN = (14, 40)
VC_DLLS = ("msvcp140.dll", "msvcp140_1.dll", "vcruntime140.dll", "vcruntime140_1.dll")


def _dll_version(path: str) -> Optional[tuple]:
    import ctypes
    ver = ctypes.WinDLL("version")
    n = ver.GetFileVersionInfoSizeW(path, None)
    if not n:
        return None
    buf = ctypes.create_string_buffer(n)
    if not ver.GetFileVersionInfoW(path, 0, n, buf):
        return None
    ptr, size = ctypes.c_void_p(), ctypes.c_uint()
    if not ver.VerQueryValueW(buf, "\\", ctypes.byref(ptr), ctypes.byref(size)) or size.value < 52:
        return None
    ms, ls = ctypes.cast(ptr, ctypes.POINTER(ctypes.c_uint32 * 13)).contents[2:4]   # VS_FIXEDFILEINFO 的 dwFileVersionMS / LS
    return (ms >> 16, ms & 0xFFFF, ls >> 16, ls & 0xFFFF)


def vc_runtime_probe(bundled: Optional[Dict[str, Optional[str]]] = None) -> Dict[str, Any]:
    """Windows 上拆参考视频扩展要的 VC++ 运行库：{"ok", "dlls": {名字: {path, version, bundled}}, "problem"}；不是 Windows 时 ok、不查。
    bundled 是扩展自带（或要装）的 {DLL 名: 版本}：装的时候核对过 sha256，不再找系统的。别的按 Python 加载扩展模块时的
    搜索范围（Python 所在目录、AddDllDirectory 加的目录、System32）找，不看 PATH。"""
    bundled = bundled or {}
    if sys.platform != "win32":
        return {"ok": True, "dlls": {}, "problem": None}
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.LoadLibraryExW.restype = wintypes.HMODULE
    k32.LoadLibraryExW.argtypes = [wintypes.LPCWSTR, wintypes.HANDLE, wintypes.DWORD]
    k32.GetModuleFileNameW.argtypes = [wintypes.HMODULE, wintypes.LPWSTR, wintypes.DWORD]
    k32.FreeLibrary.argtypes = [wintypes.HMODULE]
    dlls: Dict[str, Any] = {}
    missing, old = [], []
    for name in VC_DLLS:
        if name in bundled:
            dlls[name] = {"path": str(research_dir() / "vcrt" / name), "version": bundled[name], "bundled": True}
            continue
        h = k32.LoadLibraryExW(name, None, 0x00001000)   # LOAD_LIBRARY_SEARCH_DEFAULT_DIRS
        if not h:
            dlls[name] = None
            missing.append(name)
            continue
        try:
            buf = ctypes.create_unicode_buffer(32768)
            k32.GetModuleFileNameW(h, buf, len(buf))
            v = _dll_version(buf.value)
        finally:
            k32.FreeLibrary(h)
        dlls[name] = {"path": buf.value, "version": ".".join(map(str, v)) if v else None, "bundled": False}
        if name.startswith("msvcp140") and (not v or v[:2] < VC_MIN):
            old.append(f"{name} {dlls[name]['version'] or '版本读不出'}")
    problem = None
    if missing:
        problem = f"这台 Windows 缺微软 VC++ 运行库（{'、'.join(missing)}）"
    elif old:
        problem = f"这台 Windows 的微软 VC++ 运行库太旧（{'、'.join(old)}，要 {VC_MIN[0]}.{VC_MIN[1]} 以上）"
    return {"ok": problem is None, "dlls": dlls, "problem": problem}


def vc_precheck() -> Dict[str, Any]:
    """装拆参考视频扩展之前查 VC++ 运行库：锁文件给这个平台带了的（Windows 的 msvcp140*.dll）算有，别的找系统的。"""
    vc = research_platform().get("vc_runtime") or {}
    return vc_runtime_probe({f["name"]: f["version"] for f in vc.get("files") or []})


def vc_runtime_hint(problem: str) -> str:
    return (f"{problem}：拆参考视频的语音识别（ctranslate2、onnxruntime）要它。先从微软官网装「Visual C++ 2015–2022 可再发行组件包」"
            f"x64（{VC_REDIST_URL}，装的时候要管理员权限），装好再试。")


def research_runtime() -> Dict[str, Any]:
    """拆参考视频（mediar_mcp.py 的 dissect_reference_video）用扩展时怎么起：{"ok": True, "python", "site", "model"}；
    用不了时 {"ok": False, "code": missing / python / vc_runtime, "reason"}。优先用与扩展版本匹配的独立/托管 Python。"""
    st = research_status()
    if not st["installed"]:
        return {"ok": False, "code": "missing", "reason": "拆参考视频扩展没装"}
    meta = _read_json(research_dir() / META) or {}
    py_exe = _resolve_existing_research_python(str(st.get("python") or ""), recorded=(meta.get("python") or {}).get("executable"))
    if not py_exe:
        return {"ok": False, "code": "python",
                "reason": f"拆参考视频扩展的包是给 Python {st.get('python')} 的，现在跑 mediar 的是 Python {_python_now()}（{sys.executable}）"}
    vcm = meta.get("vc_runtime") or {}
    vc = vc_runtime_probe({f["name"]: f.get("version") for f in vcm.get("files") or []})
    if not vc["ok"]:
        return {"ok": False, "code": "vc_runtime", "reason": vc_runtime_hint(vc["problem"])}
    return {"ok": True, "python": py_exe, "site": st["site"], "model": st["model"], "stale": st["stale"]}


def _mirrored(url: str, default: str, mirror: Optional[str], what: str) -> str:
    from studio import components as C
    if not mirror:
        return url
    if not C.url_ok(mirror):
        raise ExtensionError(f"{what}镜像只收 https 地址（本机回环地址可以用 http）：{mirror}", "bad_mirror")
    if not url.startswith(default + "/"):
        raise ExtensionError(f"锁文件里的地址不在 {default}：{url}")
    return mirror.rstrip("/") + url[len(default):]


def _unpack_wheel(whl: Path, site: Path) -> None:
    from studio.installer import InstallError, _safe_rel
    import zipfile
    try:
        with zipfile.ZipFile(whl) as z:
            for info in z.infolist():
                if info.is_dir():
                    continue
                parts = _safe_rel(info.filename).parts
                if parts and parts[0].endswith(".data"):
                    if len(parts) < 3 or parts[1] not in ("purelib", "platlib"):
                        continue   # scripts、headers、data：拆参考视频用不到
                    parts = parts[2:]
                target = site.joinpath(*parts)
                target.parent.mkdir(parents=True, exist_ok=True)
                with z.open(info) as src, open(target, "wb") as out:
                    shutil.copyfileobj(src, out, 1 << 20)
    except InstallError as e:
        raise ExtensionError(f"{whl.name}：{e}", e.code) from e
    except (OSError, zipfile.BadZipFile) as e:
        raise ExtensionError(f"解不开 {whl.name}：{e}") from e


def _unpack_vc_runtime(whl: Path, vc: Dict[str, Any], dest: Path) -> None:
    """从 msvc-runtime 的 wheel 里只取锁文件写的那几个 DLL，逐个核对 sha256；别的（它自己的 .pyd、别的运行库）不要。"""
    import zipfile
    dest.mkdir(parents=True, exist_ok=True)
    try:
        with zipfile.ZipFile(whl) as z:
            for f in vc["files"]:
                data = z.read(f["member"])
                if hashlib.sha256(data).hexdigest() != f["sha256"]:
                    raise ExtensionError(f"{whl.name} 里的 {f['name']} 校验不过", "checksum")
                (dest / f["name"]).write_bytes(data)
    except (KeyError, OSError, zipfile.BadZipFile) as e:
        raise ExtensionError(f"从 {whl.name} 取不出 VC++ 运行库：{e}") from e


def _swap_in(stage: Path, dest: Path) -> None:
    """stage 整个换成 dest：旧的先挪开，换好了再删；换不过去旧的放回去。"""
    home = dest.parent
    old = None
    if dest.exists():
        old = Path(tempfile.mkdtemp(prefix=f".old-{dest.name}-", dir=home))
        os.replace(dest, old / dest.name)
    try:
        os.replace(stage, dest)
    except OSError:
        if old:
            os.replace(old / dest.name, dest)
        raise
    if old:
        _rmtree(old)


def _install_research(accepted_via: str, *, pypi_mirror: Optional[str] = None, hf_mirror: Optional[str] = None,
                      from_dir: Optional[str] = None, log: Optional[Callable[[str], None]] = None, progress=None) -> Dict[str, Any]:
    from studio import components as C, installer as I
    lock = research_lock()
    spec = research_platform()
    target_py = lock["python"]
    pypi_mirror = pypi_mirror or os.environ.get("MEDIAR_PYPI_MIRROR") or None
    hf_mirror = hf_mirror or os.environ.get("MEDIAR_HF_MIRROR") or None
    src = Path(from_dir).expanduser().resolve() if from_dir else None
    if src and not src.is_dir():
        raise ExtensionError(f"--from 要给一个目录：{src}", "missing")

    py_exe = _resolve_existing_research_python(target_py)
    py_doc, py_spec, py_local = None, None, None
    if py_exe is None:
        found = _managed_python_spec(target_py)
        if found is None:
            raise ExtensionError(
                f"拆参考视频扩展的包是给 Python {target_py} 编的，现在跑 mediar 的是 Python {_python_now()}"
                f"（{sys.executable}）：用 mediar 自带的 Python 跑 mediar（mediar runtime install python）。",
                "python",
            )
        py_doc, py_spec = found
        if src:
            py_local = _find_local_python_archive(src, py_spec)
            if py_local is None:
                raise ExtensionError(f"{src} 里没有独立 Python {target_py} 安装包，无法离线安装。", "missing")

    vc = vc_precheck()
    if not vc["ok"]:   # 下 550 MB 之前先查
        raise ExtensionError(vc_runtime_hint(vc["problem"]), "vc_runtime")
    model = lock["model"]
    items = [{"kind": "wheel", "label": w["file"], "url": _mirrored(w["url"], lock["sources"]["pypi"], pypi_mirror, "PyPI "),
              "sha256": w["sha256"], "size": w["size"], "rels": [w["file"]]} for w in spec["wheels"]]
    vcspec = spec.get("vc_runtime")
    if vcspec:
        items.append({"kind": "vcrt", "label": vcspec["file"], "url": _mirrored(vcspec["url"], lock["sources"]["pypi"], pypi_mirror, "PyPI "),
                      "sha256": vcspec["sha256"], "size": vcspec["size"], "rels": [vcspec["file"]]})
    items += [{"kind": "model", "label": f"{model['name']}/{f['path']}", "path": f["path"],
               "url": _mirrored(f["url"], lock["sources"]["hf"], hf_mirror, "Hugging Face "), "sha256": f["sha256"], "size": f["size"],
               "rels": [f"{model['name']}/{f['path']}", f["path"]]} for f in model["files"]]
    py_size = int((py_spec or {}).get("size") or 0) if py_exe is None else 0
    total = py_size + sum(it["size"] for it in items)
    home = extensions_home()
    home.mkdir(parents=True, exist_ok=True)
    downloads = C.runtime_home() / ".downloads"
    with I._locked(home / ".research.lock", "拆参考视频扩展"):
        done = 0
        if py_exe is None and py_doc is not None and py_spec is not None:
            if log:
                log(f"自动安装独立 Python {py_spec.get('version') or target_py} 运行时（约 {_mb(py_size)}）")
            try:
                I.install(
                    "python",
                    doc=py_doc,
                    from_file=str(py_local) if py_local else None,
                    progress=(lambda _l, got, _t: progress("research", min(got, py_size), total)) if progress else None,
                )
            except I.InstallError as e:
                raise ExtensionError(f"自动安装独立 Python {target_py} 运行时失败：{e}", e.code) from e
            py_exe = _resolve_existing_research_python(target_py)
            if not py_exe:
                raise ExtensionError(f"独立 Python {target_py} 运行时安装后校验未通过，请重试。", "python")
            done = py_size
            if progress:
                progress("research", done, total)
        # 1. 下载（或从 --from 目录找），都核对过 sha256
        for n, it in enumerate(items, 1):
            if log:
                log(f"{'找' if src else '下载'} {it['label']}（{n}/{len(items)}，{_mb(it['size'])}）")
            try:
                if src:
                    p = next((src / r for r in it["rels"] if (src / r).is_file()), None)
                    if not p:
                        raise ExtensionError(f"{src} 里没有 {it['rels'][0]}", "missing")
                    it["file"], it["fetched"] = I.verify_local(p, it["sha256"], it["label"]), False
                else:
                    base = done
                    it["file"] = I.fetch(it["url"], it["sha256"], it["size"], it["label"],
                                         (lambda _l, got, _t, base=base: progress("research", base + got, total)) if progress else None)
                    it["fetched"] = True
            except I.InstallError as e:
                hint = MIRROR_HINT if e.code in ("offline", "http", "checksum", "size") else ""
                raise ExtensionError(f"{e} {hint}".strip(), e.code) from e
            done += it["size"]
            if progress:
                progress("research", done, total)
        # 2. 搭目录、自检、换过去
        stage = Path(tempfile.mkdtemp(prefix=".staging-research-", dir=home))
        site, mdir = stage / "site", stage / "models" / model["name"]
        moved: List[tuple] = []
        try:
            for it in items:
                if it["kind"] == "wheel":
                    _unpack_wheel(it["file"], site)
                elif it["kind"] == "vcrt":
                    _unpack_vc_runtime(it["file"], vcspec, stage / "vcrt")
            for it in items:
                if it["kind"] == "model":
                    dst = mdir / it["path"]
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    if it["fetched"]:
                        shutil.move(str(it["file"]), str(dst))
                        moved.append((dst, it["file"]))
                    else:
                        shutil.copyfile(it["file"], dst)
            if log:
                log("自检：import、语音活动检测、加载模型")
            try:
                p = subprocess.run([py_exe, "-I", "-X", "utf8", str(REPO_ROOT / "studio" / "research" / "launch.py"),
                                    str(site), "--check", str(mdir)], capture_output=True, text=True, encoding="utf-8",
                                   errors="replace", timeout=900)
            except (OSError, subprocess.TimeoutExpired) as e:
                raise ExtensionError(f"自检没跑完：{e}") from e
            if p.returncode != 0:
                tail = " ".join(((p.stderr or p.stdout or "").strip().splitlines() or [""])[-3:])[-500:]
                if sys.platform == "win32" and "DLL load failed" in (p.stderr or "") + (p.stdout or ""):
                    raise ExtensionError(f"装好的包起不来：{tail} " + vc_runtime_hint("可能是缺微软 VC++ 运行库"), "vc_runtime")
                raise ExtensionError(f"装好的包起不来（自检退出码 {p.returncode}）：{tail}")
            try:
                check = json.loads((p.stdout or "").strip().splitlines()[-1])
            except (ValueError, IndexError):
                check = {}
            now = _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds")
            size = sum(f.stat().st_size for f in stage.rglob("*") if f.is_file())
            (stage / META).write_text(json.dumps({
                "name": "research", "installed_at": now, "platform": C.platform_key(),
                "python": {"version": lock["python"], "executable": py_exe},
                "wheels": pinned_dependencies("research"),
                "vc_runtime": ({"name": vcspec["name"], "version": vcspec["version"],
                                "files": [{"name": f["name"], "version": f["version"], "sha256": f["sha256"]} for f in vcspec["files"]]}
                               if vcspec else None),
                "model": {"name": model["name"], "repo": model["repo"], "revision": model["revision"],
                          "files": [f["path"] for f in model["files"]]},
                "size": size, "check": check,
                "sources": {"pypi": pypi_mirror or lock["sources"]["pypi"], "hf": hf_mirror or lock["sources"]["hf"],
                            "from": str(src) if src else None},
                "license": {"accepted_at": now, "via": accepted_via, "notice_sha256": notice_sha256("research")},
            }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            _swap_in(stage, research_dir())
            moved = []
        finally:
            for dst, back in moved:   # 没装成：模型文件放回 .downloads，重跑不用再下
                if dst.is_file():
                    shutil.move(str(dst), str(back))
            if stage.exists():
                _rmtree(stage)
        for it in items:
            if it.get("fetched") and it["kind"] in ("wheel", "vcrt"):
                (downloads / it["sha256"]).unlink(missing_ok=True)
    return {**research_status(), "downloaded": sum(it["size"] for it in items if it.get("fetched"))}
