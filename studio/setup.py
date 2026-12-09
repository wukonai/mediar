"""首次启动引导（开发文档 S-6）在这台电脑上要做的事：看状态、登录、装编辑器、定工作区。

形态 1 的网页界面（integrations/urjarvis/client/client.js 里的引导步骤）按一个按钮，mediar-ui 的 Host 一半
（integrations/urjarvis/client/host.js）就起一次 `mediar setup <动作> --dir <记录目录> --job <编号>`。结果和进度写进记录目录：
  setup.json            这台电脑现在的样子（`status`：账号、要用的程序找没找到、编辑器能不能装、工作区），每个动作做完也重写一次；
  setup-<动作>.json     某个动作这一次的进度（login：网址、验证码、结果；install：装到哪个、下了多少；workspace：结果；
                        providers：配音和数字人的本机一次性网页的网址，studio/provider_page.py，S-9；
                        ext：装拆参考视频扩展下了多少，引导的「扩展功能」一步和右栏「mediar 工具」点的；
                        support：设置「mediar 账号」里「导出排查包」打的 zip 在哪，C-7）。
网页端每秒读一次这几个文件（经贾维斯的 api/file）。文件都是先写临时文件再改名，读的人不会读到半截。
不给 --dir 时只把结果打到标准输出（在终端里直接用）。这里不写凭据：登录的令牌照旧由 studio/auth/session.py 写，
配音和数字人的 key 由 studio/provider_page.py 写进 providers.json；setup*.json 里只有「填没填」。
"""
from __future__ import annotations

import importlib
import json
import os
import re
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from studio import components as C
from studio import extensions as E
from studio import installer
from studio import mcp_clients as MC
from studio import provider_page
from studio import runtime as R
from studio import workspace as W
from studio.auth import session as S

ACTIONS = ("status", "login", "install", "workspace", "providers", "ext", "support", "license", "license-sync", "partner-llm", "mcp-install", "mcp-uninstall")
EDITOR = ("editor-cli", "editor-desktop")
MODE = "standalone"
CLIENT_NAME = "mediar 独立版"
JOB_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
# 样片的稿子（引导最后一步替创作者发出去）：讲一件谁都能验证的小事，不带事实性数字，约 30 秒
SAMPLE_TEXT = ("很多人以为剪口播最花时间的是剪，其实是想：哪句话配什么画面、哪个数字要放大、哪里该停一下。"
               "mediar 把这些想法变成一句话就能改的步骤：你说「这里加个数字卡」，它就去时间线上加；说「撤销」，它就退回去。"
               "剪辑软件还在，只是你不用再一格一格地拖。")
SAMPLE_PROMPT = "用这段文字做一条 30 秒的竖屏口播片子：" + SAMPLE_TEXT


class SetupError(Exception):
    pass


def _write(path: Path, doc: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    os.replace(tmp, path)


class Job:
    """一个动作的进度文件 setup-<动作>.json；dir 是 None 时什么都不写。"""

    def __init__(self, action: str, dir: Optional[str], job_id: Optional[str]):
        self.action, self.id = action, job_id or ""
        self.path = Path(dir) / f"setup-{action}.json" if dir else None
        self.doc: Dict[str, Any] = {"id": self.id, "action": action, "state": "running", "started_at": time.time()}

    def update(self, **kw: Any) -> Dict[str, Any]:
        self.doc.update(kw, at=time.time())
        if self.path:
            _write(self.path, self.doc)
        return self.doc


# ---------------------------------------------------------------------------------------------------- 状态

def _component_rows(doc: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    out = {}
    for n in EDITOR:
        try:
            sp = C.platform_spec(n, None, doc) or {}
            installable = C.installable(n, None, doc)
        except C.ComponentError:
            sp, installable = {}, False
        out[n] = {"installable": bool(installable), "size": sp.get("size"), "sha256": sp.get("sha256"),
                  "pending": sp.get("pending") or None}
    return out


def checks() -> List[Dict[str, Any]]:
    """要用的程序找没找到。need：sample 是出第一条片子就要的；edit 是改已有工程、出帧要的；refine 是人接着精修要的。
    installable 的能在引导里一键装（按组件清单下载、核对校验值）；别的现在要自己装（安装包 R-8 以后会带上）。"""
    try:
        doc = C.load_manifest()
        comps = _component_rows(doc)
    except C.ComponentError:
        comps = {n: {"installable": False, "size": None, "sha256": None, "pending": "组件清单读不了"} for n in EDITOR}
    chrome = R.resolve_chrome()
    rows = [
        {"id": "ffmpeg", "label": "ffmpeg（混音、拼接）", "need": "sample", **R.locate_ffmpeg()},
        {"id": "ffprobe", "label": "ffprobe（读音视频长度）", "need": "sample", **R.locate_ffprobe()},
        {"id": "node", "label": "Node.js（画面渲染脚本）", "need": "sample", **R.locate_node()},
        {"id": "chrome", "label": "Chrome（无头渲染画面）", "need": "sample", "path": chrome.get("path"), "source": chrome.get("source")},
        {"id": "editor-cli", "label": "mediar 编辑器命令行（改已有工程、出帧）", "need": "edit", **R.locate_filmcraft_cli(),
         "component": "editor-cli", **{k: comps["editor-cli"][k] for k in ("installable", "size", "pending")}},
        {"id": "editor-desktop", "label": "mediar 编辑器桌面版（人接着精修）", "need": "refine", **R.locate_mediar_editor(),
         "component": "editor-desktop", **{k: comps["editor-desktop"][k] for k in ("installable", "size", "pending")}},
    ]
    for r in rows:
        r["ok"] = bool(r.get("path"))
        r.setdefault("installable", False)
    return rows


def editor_plan(rows: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """引导里「装 mediar 编辑器」一个按钮装哪些、一共多大（命令行和桌面版常是同一个包，只算一次）。"""
    rows = rows if rows is not None else checks()
    missing = [r for r in rows if r.get("component") and not r["ok"]]
    todo = [r["component"] for r in missing if r["installable"]]
    try:
        doc = C.load_manifest()
        sizes = {(C.platform_spec(n, None, doc) or {}).get("sha256"): (C.platform_spec(n, None, doc) or {}).get("size") or 0 for n in todo}
    except C.ComponentError:
        sizes = {}
    return {"missing": [r["component"] for r in missing], "install": todo, "size": sum(sizes.values()) or None,
            "blocked": [{"component": r["component"], "why": r.get("pending") or "这个平台没有现成的包"} for r in missing if not r["installable"]]}


def _commercial_modules() -> Optional[Tuple[Any, Any]]:
    """当未配置 Hub 会话时，加载标准 WUKON-LIC 云服务授权协议连接器。"""
    if os.environ.get("MEDIAR_DISABLE_COMMERCIAL") == "1" or os.environ.get("MEDIAR_HUB") or S.load_session():
        return None
    try:
        mod_c = importlib.import_module("studio.auth.wukon_license")
        mod_p = importlib.import_module("studio.auth.license_portal")
        return mod_c, mod_p
    except ImportError:
        return None


def _partner_llm_module() -> Optional[Any]:
    """加载贾维斯算力网关连接器。"""
    if os.environ.get("MEDIAR_DISABLE_COMMERCIAL") == "1":
        return None
    try:
        return importlib.import_module("studio.auth.jarvis_compute")
    except ImportError:
        return None


def status() -> Dict[str, Any]:
    """setup.json 的内容：这台电脑现在的样子。不联网（账号只看本机的会话和租约）。"""
    comm = _commercial_modules()
    rows = checks()
    ws = W.workspace_info()
    if comm is not None:
        cst = comm[0].status()
        acc_doc: Dict[str, Any] = {
            "logged_in": cst["connected"],
            "user": cst.get("user"),
            "entitled": cst["entitled"],
            "plan": cst.get("plan_name") or cst.get("plan"),
            "pending": None,
            "commercial": cst.get("commercial"),
        }
        hub_val = None
    else:
        st = S.status(MODE)
        pend = S.load_pending()
        acc_doc = {"logged_in": st["logged_in"], "user": st.get("user"), "entitled": st["entitled"], "plan": st.get("plan"),
                   "pending": {k: pend.get(k) for k in ("verification_url", "user_code", "expires_at")} if pend else None}
        hub_val = (os.environ.get("MEDIAR_HUB") or st.get("hub") or "").rstrip("/") or None
    return {
        "at": time.time(),
        "hub": hub_val,
        "account": acc_doc,
        "checks": rows,
        "sample_ready": all(r["ok"] for r in rows if r["need"] == "sample"),
        "editor": editor_plan(rows),
        "workspace": {"path": str(ws["path"]), "source": ws["source"], "exists": ws["path"].is_dir(),
                      "default": str((Path.home() / "Mediar").resolve()), "saved": W.saved_workspace()},
        "sample_prompt": SAMPLE_PROMPT,
        "providers": provider_page.summary(),   # 配音、数字人现在用哪个服务（设置里「配音和数字人」，S-9；key 只说填没填）
        "extensions": _extensions(),            # 用到才装的扩展（引导的「扩展功能」一步、右栏「mediar 工具」）
        "mcp_clients": _mcp_clients(),          # 外部 AI 客户端一键接入（WorkBuddy / Cursor / Claude Code）
    }


def _mcp_clients() -> List[Dict[str, Any]]:
    try:
        return MC.ui_rows()
    except (MC.ClientConfigError, OSError, ValueError, KeyError):
        return []


def _extensions() -> List[Dict[str, Any]]:
    try:
        return E.ui_rows()
    except (E.ExtensionError, OSError, ValueError, KeyError) as e:   # 锁文件坏了这类：引导照常走，扩展这一步说读不了
        return [{"id": "research", "title": "拆参考视频", "installed": False, "usable": False, "where": "terminal",
                 "blocked": f"读不了扩展的清单：{e}", "command": "mediar ext install research"}]


def write_status(dir: Optional[str]) -> Dict[str, Any]:
    doc = status()
    if dir:
        _write(Path(dir) / "setup.json", doc)
        comm = _commercial_modules()
        pmod = _partner_llm_module()
        acc_file = Path(dir) / "account.json"
        if comm is not None:
            cst = comm[0].status()
            existing_denial = None
            if acc_file.is_file():
                try:
                    existing_denial = json.loads(acc_file.read_text("utf-8")).get("last_denial")
                except Exception:
                    existing_denial = None
            out = dict(cst)
            out.update({
                "updated": int(time.time()),
                "mode": MODE,
                "where": "在 mediar 独立版 App 里",
                "enforce": True,
                "last_denial": None if cst.get("entitled") else existing_denial,
            })
            if pmod is not None:
                out["partner_llm"] = pmod.status()
            _write(acc_file, out)
        elif pmod is not None and acc_file.is_file():
            try:
                cur = json.loads(acc_file.read_text("utf-8"))
                if isinstance(cur, dict):
                    cur["partner_llm"] = pmod.status()
                    cur["updated"] = int(time.time())
                    _write(acc_file, cur)
            except Exception:
                pass
    return doc


# ---------------------------------------------------------------------------------------------------- 动作

def _sync_account_file(dir: Optional[str], cst: Dict[str, Any]) -> None:
    if not dir:
        return
    pmod = _partner_llm_module()
    out = dict(cst)
    out.update({"updated": int(time.time()), "mode": MODE, "where": "在 mediar 独立版 App 里", "enforce": True})
    if pmod is not None:
        out["partner_llm"] = pmod.status()
    _write(Path(dir) / "account.json", out)
    write_status(dir)


def partner_llm(job: Job, dir: Optional[str] = None) -> Dict[str, Any]:
    """开启端内闭源算力登录与额度查看本地通道（绝不弹出外部浏览器）。"""
    pmod = _partner_llm_module()
    if pmod is None:
        raise SetupError("当前环境未启用算力桥接模块")
    try:
        return pmod.run_setup_channel(job, on_change=lambda: write_status(dir))
    except RuntimeError as e:
        raise SetupError(str(e)) from e


def license_portal(job: Job, dir: Optional[str] = None, open_browser: Optional[Callable[[str], Any]] = None,
                   args: Optional[List[str]] = None) -> Dict[str, Any]:
    """开启本机商业授权激活通道（免输码注册试用同步 / 授权码 / 离线凭据）；传 inline 时仅限端内卡片消费，不弹浏览器。"""
    comm = _commercial_modules()
    if comm is None:
        raise SetupError("当前环境未启用商业授权模块")
    _, mod_p = comm
    is_inline = bool(args and "inline" in args)
    opener = None if (is_inline or os.environ.get("MEDIAR_NO_BROWSER", "0") == "1") else open_browser
    try:
        return mod_p.run_setup_portal(
            job,
            on_change=lambda new_st: _sync_account_file(dir, new_st),
            open_browser=opener,
            inline=is_inline,
        )
    except RuntimeError as e:
        raise SetupError(str(e)) from e


def license_sync(job: Job, dir: Optional[str] = None) -> Dict[str, Any]:
    """网页已完成注册/登录时，直接一键免输码同步本机试用或已购授权。"""
    comm = _commercial_modules()
    if comm is None:
        raise SetupError("当前环境未启用商业授权模块")
    mod_c, _ = comm
    try:
        new_st = mod_c.sync_registered_device()
    except RuntimeError as e:
        raise SetupError(str(e)) from e
    _sync_account_file(dir, new_st)
    return job.update(
        state="done",
        entitled=bool(new_st.get("entitled")),
        user=new_st.get("user"),
        plan_name=new_st.get("plan_name"),
        say=f"同步激活成功！当前套餐：{new_st.get('plan_name') or '有效'}",
    )


def login(job: Job, hub: Optional[str] = None, open_browser: Optional[Callable[[str], Any]] = None,
          dir: Optional[str] = None, args: Optional[List[str]] = None) -> Dict[str, Any]:
    """浏览器确认登录（和 `mediar auth login --mode standalone` 一样）：网址和验证码写进进度文件，等创作者在浏览器里确认。"""
    hub = (hub or S.default_hub() or "").rstrip("/")
    if not hub:
        if _commercial_modules() is not None:
            return license_portal(job, dir=dir, open_browser=open_browser, args=args)
        raise SetupError("不知道 mediar 服务器的地址（MEDIAR_HUB 没设）")
    sess = S.load_session()
    if sess and (sess.get("hub") or "").rstrip("/") == hub:
        return job.update(state="done", already=True, user=sess.get("user"), say=f"已经登录了 {sess.get('user') or ''}".strip())
    try:
        dl = S.DeviceLogin(hub, MODE, client_name=CLIENT_NAME).start()
    except S.AuthError as e:
        raise SetupError(f"连不上 mediar 服务器，拿不到登录用的验证码：{e}") from e
    job.update(state="pending", verification_url=dl.verification_url, user_code=dl.user_code, expires_at=int(dl.expires_at))
    if open_browser and os.environ.get("MEDIAR_NO_BROWSER", "0") != "1":
        try:
            open_browser(dl.verification_url)
        except Exception:   # noqa: BLE001  打不开浏览器：网页里有「在浏览器里打开」的按钮
            pass
    state = dl.wait(dl.expires_at - time.time() + 5)
    if state == "connected":
        say = f"登录好了：{dl.user}" + ("（还没有能用的订阅，开通以后就能出片）" if dl.lease_error else "")
        return job.update(state="done", user=dl.user, lease_error=dl.lease_error or None, say=say,
                          verification_url=None, user_code=None)
    reasons = {"denied": "浏览器里点了「不是我」，没有登录", "expired": "10 分钟内没有确认，验证码过期了，再点一次登录"}
    raise SetupError(reasons.get(state) or f"登录没成功：{dl.error or state}")


def install(job: Job, names: Optional[List[str]] = None) -> Dict[str, Any]:
    """按组件清单装（studio/installer.py：下载、核对校验值、解压、换 current.json）。不给 names 装「mediar 编辑器」缺的那几个。"""
    plan = editor_plan()
    names = list(names or plan["install"])
    if not names:
        if plan["blocked"]:
            raise SetupError("这个平台现在还不能自动装：" + "；".join(f"{b['component']}：{b['why']}" for b in plan["blocked"]))
        return job.update(state="done", already=True, done=[], say="mediar 编辑器已经装好了")
    doc = C.load_manifest()
    for n in names:
        if n not in EDITOR:
            raise SetupError(f"引导里只装编辑器（{'、'.join(EDITOR)}），不认识 {n}")
        if not C.installable(n, None, doc):
            sp = C.platform_spec(n, None, doc) or {}
            raise SetupError(f"{n} 这个平台现在还不能自动装：{sp.get('pending') or '没有现成的包'}")
    # 进度是几个组件合起来的（同一个包只算一次，装第二个时直接用下好的），进度条不会装完一个又从 0 开始
    specs = {n: C.platform_spec(n, None, doc) or {} for n in names}
    sizes: Dict[str, int] = {}
    for n in names:
        sizes.setdefault(specs[n].get("sha256") or n, int(specs[n].get("size") or 0))
    overall = sum(sizes.values()) if all(sizes.values()) else None
    base = [0]
    counted: set = set()
    done: List[str] = []
    job.update(state="running", components=names, component=names[0], got=0, total=overall, done=done)
    last = [0.0]

    def progress(_label: str, got: int, total: Optional[int]) -> None:
        now = time.time()
        if now - last[0] >= 0.5 or (total and got >= total):
            last[0] = now
            job.update(got=base[0] + got, total=overall) if overall else job.update(got=got, total=total)

    for n in names:
        key = specs[n].get("sha256") or n
        job.update(component=n, got=base[0] if overall else 0, total=overall or specs[n].get("size"))
        r = installer.install(n, doc=doc, progress=progress)
        if overall and key not in counted:
            counted.add(key)
            base[0] += sizes[key]
        done.append(f"{n} {r['version']}")
        job.update(done=list(done), **({"got": base[0]} if overall else {}))
    return job.update(state="done", done=done, say="装好了：" + "、".join(done))


def install_extension(job: Job, names: List[str]) -> Dict[str, Any]:
    """装一个扩展（独立版里创作者看过要下什么、自己点了「装」）：只装界面里列的（extensions.UI_TEXT，现在只有拆参考视频，
    开源许可），许可记成 app。remotion 是商业许可，要人自己在终端里看完许可、输入「同意」（mediar ext install remotion），这里不装。"""
    if len(names) != 1:
        raise SetupError("ext 要给一个扩展名（research）")
    name = names[0]
    if name not in E.EXTENSIONS:
        raise SetupError(f"没有叫 {name} 的扩展，有：{'、'.join(E.EXTENSIONS)}")
    if "app" not in E.get(name)["accept"] or name not in E.UI_TEXT:
        raise SetupError(f"这个扩展是商业许可，要你自己在终端里运行 mediar ext install {name}、看完许可输入「同意」，界面里不替你装")
    row = next(r for r in E.ui_rows() if r["id"] == name)
    if row["installed"] and not row["stale"]:
        return job.update(state="done", already=True, component=name, say=f"{row['title']}扩展已经装好了")
    if row["blocked"]:
        raise SetupError(row["blocked"])
    last = [0.0]
    job.update(state="running", component=name, got=0, total=row["size"])

    def progress(_label: str, got: int, total: Optional[int]) -> None:
        now = time.time()
        if now - last[0] >= 0.5 or (total and got >= total):
            last[0] = now
            job.update(got=got, total=total or row["size"])

    r = E.install(name, "app", progress=progress)
    return job.update(state="done", component=name, version=r.get("version"), got=row["size"], total=row["size"],
                      say=f"装好了：{row['title']}扩展（faster-whisper {r.get('version')} + 语音识别模型）")


def set_workspace(job: Job, path: str) -> Dict[str, Any]:
    try:
        p = W.save_workspace(path)
    except W.WorkspaceError as e:
        raise SetupError(str(e)) from e
    return job.update(state="done", path=str(p), say=f"成片、封面会放在 {p}")


def providers(job: Job, args: Optional[List[str]] = None, open_browser: Optional[Callable[[str], Any]] = None) -> Dict[str, Any]:
    """开启配音与数字人本机安全配置通道（studio/provider_page.py）。
    应用内弹窗传入 `inline` 时绝不打开系统浏览器，仅在 `127.0.0.1` 监听应用内配置卡片请求。"""
    is_inline = bool(args and "inline" in args)
    opener = None if (is_inline or os.environ.get("MEDIAR_NO_BROWSER", "0") == "1") else open_browser
    try:
        return provider_page.run(job.update, opener)
    except provider_page.PageError as e:
        raise SetupError(str(e)) from e


def mcp_client_action(job: Job, action: str, args: List[str]) -> Dict[str, Any]:
    if len(args) != 1 or args[0] not in MC.UI_CLIENTS:
        raise SetupError(f"{action} 需要目标客户端：{' / '.join(MC.UI_CLIENTS)}")
    client = args[0]
    label = MC.LABELS.get(client, client)
    if action == "mcp-install":
        res = MC.install(client, skills=(client == "claude-code"))
        row = next((r for r in MC.ui_rows() if r.get("id") == client), {})
        tip = str(row.get("setup_tip") or "")
        return job.update(
            state="done",
            client=client,
            label=label,
            path=res.get("path"),
            changed=res.get("changed"),
            backup=res.get("backup"),
            setup_tip=tip,
            say=f"已接入 {label}（{res.get('path')}）。{tip}".strip(),
        )
    res = MC.uninstall(client)
    return job.update(
        state="done",
        client=client,
        label=label,
        path=res.get("path"),
        changed=res.get("changed"),
        say=f"已移除 {label} 中的 mediar MCP 接入（{res.get('path')}）",
    )


def support(job: Job, log_dir: Optional[str]) -> Dict[str, Any]:
    """打排查包（同 `mediar support-bundle`，studio/support.py）放进工作区 support/ 下的新目录：体检、版本、记录目录里几个文件的
    最后一段，不放凭据、key、截图和素材。log_dir 是接入包的记录目录（mediar-mcp 和 setup 共用的那个）。"""
    from studio import support as SUP
    st = status()
    if st.get("account"):
        st["account"] = {k: v for k, v in st["account"].items() if k != "pending"}   # 等确认的验证码不进包
    doctor = {"setup": st, "runtime": R.runtime_doctor(), "credential_files": S.credential_permissions()}
    out = W.new_output_dir("support", "排查包") / time.strftime("mediar-support-%Y%m%d-%H%M%S.zip")
    r = SUP.build(out, [Path(log_dir)] if log_dir else None, doctor=doctor)
    return job.update(state="done", path=r["path"], folder=str(out.parent), size=r["size"], files=len(r["files"]),
                      say=f"排查包在 {r['path']}：里面是体检、版本和最近的记录，没有登录凭据、key、截图和素材，家目录写成 ~。")


def run(action: str, args: List[str], dir: Optional[str] = None, job_id: Optional[str] = None, hub: Optional[str] = None,
        open_browser: Optional[Callable[[str], Any]] = None) -> Dict[str, Any]:
    """做一个动作，返回进度文件最后的内容（status 返回 setup.json 的内容）。做完（成没成都）重写一次 setup.json。"""
    if action not in ACTIONS:
        raise SetupError(f"不认识的动作 {action}；有 {'、'.join(ACTIONS)}")
    if job_id is not None and not JOB_RE.match(job_id):
        raise SetupError("--job 只能是字母、数字、- 和 _")
    if action == "status":
        return write_status(dir)
    job = Job(action, dir, job_id)
    job.update(state="running")
    try:
        if action == "login":
            return login(job, hub, open_browser, dir=dir, args=args)
        if action == "license":
            return license_portal(job, dir=dir, open_browser=open_browser, args=args)
        if action == "license-sync":
            return license_sync(job, dir=dir)
        if action == "partner-llm":
            return partner_llm(job, dir=dir)
        if action == "install":
            return install(job, args)
        if action == "providers":
            return providers(job, args, open_browser)
        if action == "ext":
            return install_extension(job, args)
        if action in ("mcp-install", "mcp-uninstall"):
            return mcp_client_action(job, action, args)
        if action == "support":
            return support(job, dir)
        if len(args) != 1:
            raise SetupError("workspace 要给一个文件夹")
        return set_workspace(job, args[0])
    except (SetupError, installer.InstallError, C.ComponentError, E.ExtensionError, MC.ClientConfigError, OSError) as e:
        job.update(state="failed", error=str(e))
        raise SetupError(str(e)) from e
    finally:
        try:
            write_status(dir)
        except OSError:
            pass
