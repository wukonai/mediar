"""mediar 命令行（形态 2「Mediar MCP」的入口，架构方案 8.5 P1；开发文档 C-1、C-2）。

    mediar auth login [--hub <地址>]               在浏览器里登录并确认，拿 72 小时离线租约
    mediar auth login --user <账号>                账号密码登录（没有浏览器的机器、测试用）
    mediar auth status | refresh | logout
    mediar auth secure                             把会话、租约、key 这些文件收紧成只有你能读（新写的本来就是）
    mediar mcp [mediar_mcp.py 的参数]               起 MCP 服务（stdio），默认 --studio-only，强制校验租约
    mediar doctor [--json]                          运行时体检 + 登录状态
    mediar runtime list [--json]                    每个组件装没装、版本、占多大、为什么还不能装
    mediar runtime install <组件>… | --all [--from <文件>] [--force]
                                                    按清单下载（断了重跑接着下）、核对 sha256、解压、切过去；镜像设 MEDIAR_MIRROR
    mediar runtime use <组件> <版本>                  切回本机已装的另一个版本
    mediar runtime prune [--dry-run]                删旧版本、装了一半的和下载缓存
    mediar update [--check] [--feed <地址或文件>] [--json]
                                                    查有没有新版本（签名的 releases.json），有就下载、核对、换过去；旧版本留着能回退
    mediar mcp install --client workbuddy|dumate|qwen-work|doubao-work|kimi-work|chatgpt|claude-code|antigravity|cursor|codex|urjarvis [--scope user|project] [--print] [-- <mediar mcp 的参数>]
                                                    把 mediar 的 MCP 服务写进那个客户端的配置（先备份原文件）；urjarvis 要 --profile
    mediar mcp uninstall --client <名>               从那个客户端的配置里删掉 mediar
    mediar logs [--tail N] [--errors] [--log-dir <目录>] [--json]   最近的工具调用（哪个工具、成没成、多久、报错、花了多少）
    mediar logs --costs [--tail N]                              最近的付费调用（配音、数字人、生图）和合计
    mediar support-bundle [--out <zip>] [--log-dir <目录>…]          给客服的排查包：体检、版本、最近的记录；不含登录凭据、key、素材
    mediar app [--profile mediar] [--urjarvis-cmd "<贾维斯命令行>"] [--print] [-- <给贾维斯的参数>]
                                                    起 mediar 独立版：装了桌面版起它，没有就起网页版（贾维斯的 profile），都没有说怎么装
    mediar ext list [--json]                         可选扩展（Remotion、拆参考视频）装没装、版本、什么时候同意的许可
    mediar ext install remotion [--accept-license] [--registry <npm 源>]
                                                    先显示 Remotion 的许可（4 人及以上的公司要买商用授权），输入「同意」才装
    mediar ext install research [--accept-license] [--pypi-mirror <地址>] [--hf-mirror <地址>] [--from <目录>]
                                                    拆参考视频（faster-whisper + whisper-small 模型，约 550 MB）：先列要下什么、许可，输入「同意」才装
    mediar ext uninstall remotion | research
    mediar setup status | login | install [组件…] | workspace <文件夹> | providers [--dir <记录目录>] [--job <编号>] [--json]
                                                    首次启动引导做的事（开发文档 S-6）：看状态、浏览器确认登录、装编辑器、定工作区；
                                                    形态 1 的网页引导经 mediar-ui 起它，进度写 <记录目录>/setup*.json

登录状态由 studio/auth/session.py 管，文件在 MEDIAR_HOME/auth/（默认 ~/.mediar/auth/）：
会话 session.json（不存密码）、租约 lease.json、认哪些验签公钥 lease_keys.json（第一次登录时从 Hub 取）。
这几个和 providers.json 只有本人能读写（POSIX 0600，Windows 用 icacls 去掉继承来的权限；studio/auth/private_file.py）。
同一台机器上 MCP、贾维斯里的 mediar、Mediar App 用的是这同一份。

- Hub 换签名钥时旧钥给新钥背书，客户端续租时自己跟上；Hub 给的公钥和认过的对不上就拒绝登录，除非加 --trust-new-key。
  开发时可以用 MEDIAR_ROOT_PUBLIC_KEY_PEM / MEDIAR_LEASE_PUBLIC_KEY_PEM（或 _PATH）写死根钥 / 公钥；发行版（studio/_build.py 的
  RELEASE）只认被包里的根钥或公钥签过的，这些都不起作用，Hub 地址默认用包里的 DEFAULT_HUB。规则在 studio/auth/keys.py。
- 密码只从 MEDIAR_PASSWORD 或交互输入拿，不进命令行参数。退出码：0 正常，1 出错，2 没登录 / 没有有效订阅。
- `mediar mcp` 的标准输出是 MCP 通道，提示只写标准错误。
- `mediar runtime` 装到 MEDIAR_HOME/runtime/<组件>/<版本>/（studio/installer.py，开发文档 C-3）。退出码：0 正常，
  1 出错（连不上、校验不过……，提示里写了怎么办），3 清单里这个组件现在还不能装（地址或校验值没核对）。
- `mediar ext install` 装到 MEDIAR_HOME/extensions/<名字>/（studio/extensions.py，开发文档 C-5）：Remotion 用 node 自带的 npm、
  版本写死；拆参考视频照 studio/research/ext_lock.json 下 wheel 和模型、核对 sha256、不用 pip。
  不是终端又没加 --accept-license 时不装。退出码：0 正常，1 出错，4 没同意许可。
- `mediar mcp install` 写别人的配置文件（studio/mcp_clients.py，开发文档 C-4）：解析不了的不动、只换 mediar 这一项、
  内容没变不写、写之前在同一目录备份成 <文件名>.mediar-bak-<时间>。退出码：0 正常，1 出错。
"""
import argparse
import getpass
import json
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path

sys.dont_write_bytecode = True
os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from studio.auth import session as S  # noqa: E402
from studio.runtime import runtime_doctor, source_label  # noqa: E402
from studio.workspace import get_workspace  # noqa: E402
from studio.providers.cost import _fmt_cny  # noqa: E402
from studio import app_launch as APP, components as COMP, extensions as EXT, installer as INST, mcp_clients as MC, setup as SETUP, support as SUP  # noqa: E402

MODE = "mcp"
NO_SUB_HINT = "这个账号没有开通 mediar 的有效订阅（MCP 版 ¥10/月，或独立版 / 贾维斯全家桶）。开通后再 mediar auth refresh。"


class CliError(Exception):
    def __init__(self, msg, code=1):
        super().__init__(msg)
        self.code = code


def _cli_error(e):
    """session 模块的错误换成命令行的退出码。"""
    if e.code == "no_active_entitlement":
        return CliError(NO_SUB_HINT, 2)
    if e.code == "login_required":
        return CliError("登录已失效，请重新 mediar auth login。", 2)
    if e.code in ("device_limit", "device_mismatch"):
        return CliError(f"{e} 运行 mediar auth login。", 2)
    if e.code == "login_failed":
        return CliError(str(e), 2)
    return CliError(str(e), 1)


def _fmt_ts(ts):
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(float(ts))) if ts else "-"


def _print_status(s):
    if not s["logged_in"]:
        print("没登录。先 mediar auth login")
    else:
        print(f"账号 {s['user']} @ {s['hub']}")
    if s["entitled"]:
        grace = "（已过期，在离线宽限期内，联网后会自动续）" if s["in_offline_grace"] else ""
        print(f"订阅有效：{s['plan']}，租约到 {_fmt_ts(s['lease_exp'])}，离线最晚用到 {_fmt_ts(s['offline_grace_until'])}{grace}")
        if s.get("renew_days"):
            where = f"{s['hub'].rstrip('/')}/account" if s.get("hub") else "账号中心"
            print(f"订阅还有 {s['renew_days']} 天到期（{_fmt_ts(s['subscription_expires_at'])}），续费：{where}")
    else:
        print(f"没有有效租约：{_lease_reason_text(s['reason'])}")


_LEASE_REASONS = {
    "no_lease_file": "还没有开通订阅，或者开通以后还没取到（开通后 mediar auth refresh）",
    "lease_expired": "租约过期了，离线宽限也用完了：联网后 mediar auth refresh",
    "unknown_kid": "Hub 换了签名钥、本机还没认：mediar auth refresh",
    "missing_ed25519_public_key": "本机没有 Hub 的验签公钥：重新 mediar auth login",
    "device_mismatch": "租约是别的电脑的（拷过来的，或者 MEDIAR_HOME 换过）：在这台电脑上 mediar auth login",
    "device_missing": "租约没绑设备（不是正式 Hub 签的？）：mediar auth refresh；还不行重新 mediar auth login",
}


def _lease_reason_text(reason):
    """租约验不过的原因码换成人话，码留在括号里给客服对。"""
    reason = str(reason or "")
    if reason.startswith("plan_not_allowed_for_"):
        return f"现在的套餐不含这种用法：在账号中心换个套餐（{reason}）"
    text = _LEASE_REASONS.get(reason, "租约验不过：重新 mediar auth login；还不行就 mediar support-bundle 发给客服")
    return f"{text}（{reason}）" if reason else text


def _login_browser(hub, trust_new_key, mode=MODE, client_name="mediar 命令行"):
    dl = S.DeviceLogin(hub, mode, client_name=client_name).start(trust_new_key)
    print(f"在浏览器里打开：{dl.verification_url}", file=sys.stderr)
    print(f"确认页上的验证码应该是：{dl.user_code}（和这里一样才确认）", file=sys.stderr, flush=True)
    if os.environ.get("MEDIAR_NO_BROWSER", "0") != "1":
        try:
            import webbrowser
            webbrowser.open(dl.verification_url)
        except Exception:   # noqa: BLE001  打不开浏览器就让人自己复制网址
            pass
    print("等你在浏览器里确认（Ctrl+C 取消）…", file=sys.stderr, flush=True)
    state = dl.wait(dl.expires_at - time.time() + 5)
    if state == "connected":
        return dl
    if state == "denied":
        raise CliError("浏览器里点了「不是我」，没有登录。", 2)
    if state == "expired":
        raise CliError("10 分钟内没有确认，验证码过期了。重新 mediar auth login。", 2)
    raise CliError(f"登录没成功：{dl.error or state}", 1)


def cmd_login(a):
    hub = (a.hub or S.default_hub()).rstrip("/")
    if not hub:
        raise CliError("要给 Hub 地址：--hub 或环境变量 MEDIAR_HUB")
    try:
        if a.user or a.password:
            user = a.user or os.environ.get("MEDIAR_USER") or input("账号（用户名 / 手机号 / 邮箱）：").strip()
            pw = os.environ.get("MEDIAR_PASSWORD") or getpass.getpass("密码：")
            sess = S.login_password(hub, user, pw, a.mode, a.trust_new_key)
            try:
                S.refresh_lease(sess, a.mode)
            except S.AuthError as e:
                err = _cli_error(e)
                print(f"已登录 {user} @ {hub}，但没拿到租约：{err}", file=sys.stderr)
                return err.code
        else:
            dl = _login_browser(hub, a.trust_new_key, a.mode,
                            a.client_name or ("mediar 命令行" if a.mode == MODE else S.CLIENT_NAMES[a.mode]))
            if dl.lease_error:
                err = _cli_error(S.AuthError("", dl.lease_error))
                print(f"已登录 {dl.user} @ {hub}，但没拿到租约：{err}", file=sys.stderr)
                return err.code
    except S.AuthError as e:
        raise _cli_error(e) from e
    _print_status(S.status(a.mode))
    return 0


def cmd_refresh(a):
    if not S.load_session():
        raise CliError("没登录。先 mediar auth login", 2)
    try:
        S.refresh_lease(mode=MODE)
    except S.AuthError as e:
        raise _cli_error(e) from e
    _print_status(S.status(MODE))
    return 0


def cmd_status(a):
    s = S.status(MODE)
    if a.json:
        print(json.dumps(s, ensure_ascii=False, indent=2))
    else:
        _print_status(s)
    return 0 if s["entitled"] else 2


def cmd_logout(a):
    if not S.logout():
        print("（Hub 没连上，只删了本机的登录）", file=sys.stderr)
    print("已退出登录，本机的租约也删了（验签公钥留着，下次登录要对得上）。")
    return 0


def cmd_mcp(rest):
    i = rest.index("--mode") if "--mode" in rest else -1
    mode = rest[i + 1] if 0 <= i < len(rest) - 1 else MODE
    err = S.ensure_fresh(mode, wait=True, min_interval_s=0)   # 起服务时等一下也无妨；之后由 mediar_mcp.py 在后台续
    if err:
        print(f"mediar：租约没续上（{err}），先用本机现有的。", file=sys.stderr)
    if not S.status(mode)["entitled"]:
        print("mediar：没有有效订阅，生产类工具（出片、改片、封面、配音…）会被拒绝；"
              "先 mediar auth login，或者让 agent 调 mediar_account 连接账号。", file=sys.stderr)
    if not any(x in rest for x in ("--project", "--bridge", "--launch", "--studio-only")):
        rest = ["--studio-only", *rest]
    if "--mode" not in rest:
        rest = [*rest, "--mode", mode]
    if "--enforce-auth" not in rest:
        rest = [*rest, "--enforce-auth"]
    import mediar_mcp
    sys.argv = ["mediar mcp", *rest]
    mediar_mcp.main()
    return 0


def _mcp_client_parser(verb):
    ap = argparse.ArgumentParser(prog=f"mediar mcp {verb}",
                                 description="把 mediar 的 MCP 服务写进 agent 客户端的配置" if verb == "install" else "从 agent 客户端的配置里删掉 mediar")
    ap.add_argument("--client", required=True, choices=MC.CLIENTS)
    ap.add_argument("--scope", choices=MC.SCOPES, default="user",
                    help="user（默认）：这台电脑上所有项目都能用；project：写进 --dir（默认当前目录）这个项目的配置文件（Claude Code、Cursor），"
                         "跟着项目走；local：只在这个项目里、只有你能用，写在你自己的 ~/.claude.json 里（Claude Code）")
    ap.add_argument("--dir", default=None, help="--scope project / local 时是哪个项目目录（默认当前目录）")
    ap.add_argument("--profile", default=None, help="urjarvis：装进贾维斯的哪个 profile")
    ap.add_argument("--urjarvis-cmd", default=None, help="urjarvis：怎么起贾维斯命令行（默认在 PATH 里找），比如 \"node <贾维斯>/apps/cli/lib/bin.js\"")
    if verb == "install":
        ap.add_argument("--print", dest="print_only", action="store_true", help="只打印要加的那段，不写文件")
        ap.add_argument("--hub", default=None, help="Hub 地址（默认已登录的那个 / MEDIAR_HUB）")
        ap.add_argument("--no-skills", action="store_true", help="Claude Code：不装 mediar 的技能（默认装进 ~/.claude/skills，project 装进 <目录>/.claude/skills）")
    return ap


def _print_skills(r, verb):
    sk = r.get("skills")
    if not sk:
        return
    names = sk.get("installed", []) + sk.get("updated", []) + sk.get("same", [])
    if verb == "install" and names:
        print(f"技能（{len(names)} 个，{'、'.join(names)}）在 {r.get('skills_dir')}：Claude Code 按需自己读。")
    if sk.get("removed"):
        print(("删掉了" if verb == "uninstall" else "删掉了不再有的") + " mediar 技能：" + "、".join(sk["removed"]))
    if sk.get("foreign"):
        print("这些名字那里已经有别的技能了，没动：" + "、".join(sk["foreign"]))
    if sk.get("modified"):
        print("这些 mediar 技能被改过，没覆盖也没删（要换回原样就删掉那个目录再装一遍）：" + "、".join(sk["modified"]))


def cmd_mcp_client(verb, argv):
    extra = []
    if "--" in argv:
        i = argv.index("--")
        argv, extra = argv[:i], argv[i + 1:]
    a = _mcp_client_parser(verb).parse_args(argv)
    label = MC.LABELS[a.client]
    try:
        if verb == "uninstall":
            r = MC.uninstall(a.client, scope=a.scope, project_dir=a.dir, profile=a.profile, urjarvis_cmd=a.urjarvis_cmd)
            where = f"profile {a.profile}" if a.client == "urjarvis" else r["path"] + (f" 里项目 {r['project']} 的那一段" if r.get("project") else "")
            print(f"从 {label}（{where}）删掉了 mediar。" if r["changed"] else f"{label}（{where}）里本来就没有 mediar，没改。")
            if r.get("backup"):
                print(f"原文件备份在 {r['backup']}")
            _print_skills(r, "uninstall")
            if (r.get("skills") or {}).get("kept"):
                print("mediar 的技能还有别处装的 mediar 在用，留着没删。")
            return 0
        r = MC.install(a.client, scope=a.scope, project_dir=a.dir, extra=extra, hub=a.hub or S.default_hub(),
                       print_only=a.print_only, profile=a.profile, urjarvis_cmd=a.urjarvis_cmd, skills=not a.no_skills)
    except MC.ClientConfigError as e:
        raise CliError(str(e))
    if a.print_only:
        if a.client == "urjarvis":
            print(f"# 会生成接入包 {r['path']}，再运行：{r['command']}\n# 接入包的 cordis.patch.yml：")
        else:
            print(f"# 要加进 {r['path']} 的一段（没写文件）：")
        print(r["printed"], end="")
        if r.get("skills_dir"):
            print(f"# 还会把 mediar 的技能（{'、'.join(r['skills']['installed'])}）拷进 {r['skills_dir']}")
        return 0
    if a.client == "urjarvis":
        print(f"装好了：贾维斯的 profile {r['profile']}（接入包在 {r['path']}）。用贾维斯打开 profile {r['profile']} 就能用 mediar 的工具（独立版：mediar app --profile {r['profile']}）。")
        if r.get("warning"):
            print(f"注意：{r['warning']}")
    elif r["changed"]:
        where = r["path"] + (f" 里项目 {r['project']} 的那一段" if r.get("project") else "")
        print(f"接好了：{label}（{where}）。重启 {label} 后就能看到 mediar 的工具"
              + ("（只在这个项目里）。" if r.get("project") else "。"))
        if r.get("backup"):
            print(f"原文件备份在 {r['backup']}")
    else:
        print(f"{label} 已经接好了（{r['path']}" + (f" 里项目 {r['project']} 的那一段" if r.get("project") else "") + "），内容一样，没改。")
    _print_skills(r, "install")
    if a.scope == "project":
        print("注意：这个文件里写的是这台电脑上的路径，别提交进 git。")
    if not S.status(MODE)["logged_in"]:
        print("还没登录 mediar：mediar auth login；或者在对话里让 agent 调 mediar_account 连接账号。")
    return 0


def _python_info():
    """跑着这个命令的 Python：路径、版本、从哪来（managed 按需装的 / system）。启动器 bin/mediar 的找法见那个文件。"""
    from pathlib import Path
    from studio import components as C
    exe = Path(sys.executable)
    try:
        managed = exe.resolve().is_relative_to((C.runtime_home() / "python").resolve()) or exe.absolute().is_relative_to(C.runtime_home() / "python")
    except (OSError, ValueError):
        managed = False
    return {"path": str(exe), "version": sys.version.split()[0], "source": "managed" if managed else "system"}


def _doctor_doc(rt=None, cred=None):
    from studio import updater as UP
    return {"runtime": rt or runtime_doctor(), "python": _python_info(), "auth": S.status(MODE), "workspace": str(get_workspace()), "mcp_clients": MC.recorded_clients(),
            "credential_files": cred or S.credential_permissions(), "app": APP.status(), "update_required": UP.cached_required()}


def _print_credential_files(cred):
    if cred["loose"]:
        print("带凭据的文件别人也能读：" + "、".join(cred["loose"]) + "。mediar auth secure 收紧成只有你能读")
    elif cred["unknown"]:
        why = next((cred["files"][f].get("why") for f in cred["unknown"] if cred["files"][f].get("why")), "")
        print("查不了带凭据的文件谁能读：" + "、".join(cred["unknown"]) + (f"（{why}）" if why else ""))
    elif cred["files"]:
        print(f"带凭据的文件只有你能读（{len(cred['files'])} 个）")


def cmd_doctor(a):
    rt = runtime_doctor()
    s = S.status(MODE)
    cred = S.credential_permissions()
    if a.json:
        print(json.dumps(_doctor_doc(rt, cred), ensure_ascii=False, indent=2))
    else:
        b, src = rt["binaries"], rt.get("sources") or {}
        print(f"平台 {rt['platform']} {rt['arch']}，MEDIAR_HOME {rt['mediar_home']}")
        print(f"工作区 {get_workspace()}（Studio 工具不给输出位置时放这里；改用 MEDIAR_WORKSPACE 或 mediar mcp --workspace）")
        py = _python_info()
        print(f"  {'python':14} {py['path']}（{py['version']}，{'按需装的' if py['source'] == 'managed' else '系统的或 MEDIAR_PYTHON'}）")
        for name in ("ffmpeg", "ffprobe", "node", "filmcraft_cli", "mediar_editor"):
            print(f"  {name:14} {b.get(name) or '没找到'}" + (f"（{source_label(src[name])}）" if b.get(name) and src.get(name) else ""))
        ch = b.get("chrome") or {}
        print(f"  {'chrome':14} {ch.get('path') or '没找到'}" + (f"（{source_label(ch['source'])}）" if ch.get("path") and ch.get("source") else ""))
        comp = rt.get("components") or {}
        if not comp.get("ok", True):
            print("组件清单有毛病：" + "；".join(comp.get("problems") or []))
        enc = rt.get("video_encoder") or {}
        print(f"  H.264 编码器   {enc.get('encoder') or '没有'}{'' if enc.get('gpl_free', True) else '（GPL，只能开发用）'}")
        if rt["missing_core"]:
            print("缺：" + "、".join(rt["missing_core"]))
        for c in MC.recorded_clients():
            where = f"profile {c['scope']}" if c["client"] == "urjarvis" else c["path"] + (f" 里的项目 {c['project']}" if c.get("project") else "")
            print(f"接了 mediar 的客户端：{MC.LABELS.get(c['client'], c['client'])}（{where}）"
                  + ("：里面写的 mediar 路径不在了，重跑 mediar mcp install --client " + c["client"] if c["stale"] else ""))
        rem = (rt.get("extensions") or {}).get("remotion") or {}
        print("Remotion 扩展：" + (rem.get("note") or "没装") + (f"（{rem['path']}）" if rem.get("installed") else ""))
        res = (rt.get("extensions") or {}).get("research") or {}
        print("拆参考视频扩展：" + (res.get("note") or "没装") + (f"（{res['path']}）" if res.get("installed") else ""))
        app = APP.status()
        print("mediar 独立版：" + (f"桌面版 {app['desktop']}" if app["desktop"] else
                                 f"网页版（贾维斯的 profile {app['profile']}）" if app["web_profile"] else "没装（mediar app 看怎么装）")
              + ("，mediar app 起" if app["desktop"] or app["web_profile"] else ""))
        _print_status(s)
        _print_credential_files(cred)
        from studio import updater as UP
        need = UP.cached_required()   # 只看上次查的结果，不联网
        if need:
            print(f"{need['text']}：mediar update 更新到 {need.get('latest') or '新版本'}")
    return 0 if rt["ok"] else 1


def cmd_secure(a):
    done = S.secure_credential_files()
    if not done:
        print("还没有带凭据的文件")
        return 0
    for path, ok in done.items():
        print(f"  {'收紧了' if ok else '没收紧'} {path}")
    if not all(done.values()):
        print("有的没收紧：Windows 上要能跑 icacls（系统自带）；也可能是文件读不了、所在目录写不了", file=sys.stderr)
        return 1
    return 0


_BASIS = {"charged": "钱包实扣", "reported": "服务报的", "estimated": "按单价估", "free": "不花钱", "unknown": "没单价"}
_KIND = {"tts": "配音", "avatar": "数字人", "image": "生图"}


def cmd_costs(a, log_dir, secrets):
    """mediar logs --costs：付费调用一行一条（开发文档 G-2）。给人看的明细，不是账单：经 mediar 账号的以账号中心为准。"""
    rows = SUP.read_calls(log_dir, a.tail, name="mediar_paid_calls.jsonl")
    if a.json:
        print(SUP.scrub(json.dumps(rows, ensure_ascii=False, indent=1), secrets))
        return 0
    path = os.path.join(log_dir, "mediar_paid_calls.jsonl")
    if not rows:
        print(f"还没有付费调用的记录（{SUP.scrub(path, secrets)}）")
        return 0
    print(f"最近 {len(rows)} 次付费调用（{SUP.scrub(path, secrets)}）：")
    total, unknown = 0.0, 0
    for r in rows:
        at = str(r.get("at") or "")[5:19].replace("T", " ")
        units = float(r.get("units") or 0)
        amount = f"{units:.1f} 秒" if r.get("kind") == "avatar" else f"{int(round(units))} {r.get('unit') or ''}"
        cny = r.get("cny")
        if cny is None:
            unknown += 1
        else:
            total += float(cny)
        money = "     ?" if cny is None else f"¥{float(cny):6.3f}"
        who = SUP.scrub(" ".join(str(x) for x in (r.get("provider"), r.get("model")) if x), secrets)
        print(f"  {at}  {_KIND.get(r.get('kind'), r.get('kind') or ''):4} {amount:>9}  {money}  {_BASIS.get(r.get('basis'), r.get('basis') or ''):6}  "
              f"{str(r.get('tool') or ''):18} {who}")
    print(f"合计约 {_fmt_cny(total)}" + (f"，另有 {unknown} 次不知道金额（那家服务没回金额，providers.json 里也没写单价）" if unknown else "")
          + "。经 mediar 账号扣的以账号中心的流水为准。")
    return 0


def cmd_logs(a):
    log_dir = a.log_dir or str(SUP.default_log_dir())
    if a.costs:
        return cmd_costs(a, log_dir, SUP.secrets())
    rows = SUP.read_calls(log_dir, a.tail, a.errors)
    secrets = SUP.secrets()   # 打出来的会被贴给客服：和排查包一样，令牌、密码、一次性链接的码换掉，家目录写成 ~
    if a.json:
        print(SUP.scrub(json.dumps(rows, ensure_ascii=False, indent=1), secrets))
        return 0
    path = os.path.join(log_dir, "mediar_tool_calls.jsonl")
    if not rows:
        print(f"还没有{'出错的' if a.errors else ''}工具调用记录（{SUP.scrub(path, secrets)}）")
        return 0
    print(f"最近 {len(rows)} 次{'出错的' if a.errors else ''}工具调用（{SUP.scrub(path, secrets)}）：")
    for r in rows:
        at = str(r.get("at") or "")[5:19].replace("T", " ")
        mark = "✓" if r.get("ok") else ("✗" if r.get("ok") is False else "·")
        err = str(r.get("error") or "").replace("SkillError: ", "")
        err = SUP.scrub(err, secrets)
        err = (err[:117] + "…") if len(err) > 118 else err
        cost = f"  {_fmt_cny(float(r['cost_cny']))}" if isinstance(r.get("cost_cny"), (int, float)) and r["cost_cny"] else ""
        print(f"  {at}  {mark} {str(r.get('tool') or ''):24} {float(r.get('seconds') or 0):7.2f}s" + cost + (f"  {err}" if err else ""))
    return 0


def cmd_app(argv):
    """mediar app（开发文档 C-8）。退出码：网页版是贾维斯的退出码，桌面版起了是 0，没装好是 2。"""
    extra = []
    if "--" in argv:
        i = argv.index("--")
        argv, extra = argv[:i], argv[i + 1:]
    ap = argparse.ArgumentParser(prog="mediar app", description="起 mediar 独立版（形态 1）：装了桌面版起它，没有就起网页版（贾维斯的 profile）")
    ap.add_argument("--profile", default=APP.PROFILE, help=f"网页版用贾维斯的哪个 profile（默认 {APP.PROFILE}，shell/make_shell.py 装的）")
    ap.add_argument("--urjarvis-cmd", default=None, help="怎么起贾维斯命令行（默认在 PATH 里找），比如 \"node <贾维斯>/apps/cli/lib/bin.js\"")
    ap.add_argument("--print", dest="print_only", action="store_true", help="只打印会起什么，不起")
    a = ap.parse_args(argv)
    p = APP.plan(profile=a.profile, urjarvis_cmd=a.urjarvis_cmd, args=extra)
    if not p["kind"]:
        print(p["say"], file=sys.stderr)
        return 2
    what = "桌面版" if p["kind"] == "desktop" else f"网页版（贾维斯的 profile {a.profile}）"
    if a.print_only:
        print(f"# 会起 mediar 独立版的{what}：")
        print(subprocess.list2cmdline(p["command"]) if os.name == "nt" else " ".join(shlex.quote(x) for x in p["command"]))
        return 0
    print(f"起 mediar 独立版的{what}" + ("……" if p["kind"] == "desktop" else "，按 Ctrl+C 退出。"), file=sys.stderr)
    return APP.launch(p)


def cmd_support_bundle(a):
    out = a.out or os.path.join(os.getcwd(), time.strftime("mediar-support-%Y%m%d-%H%M%S.zip"))
    r = SUP.build(out, [__import__("pathlib").Path(d) for d in (a.log_dir or [str(SUP.default_log_dir())])], doctor=_doctor_doc())
    print(f"排查包在 {r['path']}（{_mb(r['size'])}，{len(r['files'])} 个文件）")
    print("里面是体检、版本和最近的记录；没有登录凭据、模型的 key、截图和素材，家目录写成 ~。发给客服前可以自己打开看一遍。")
    return 0


def _mb(n):
    if not n:
        return "-"
    return f"{n / 1e6:.0f} MB" if n >= 1e6 else f"{n / 1e3:.0f} KB" if n >= 1e3 else f"{n} 字节"


def cmd_runtime_list(a):
    rows = INST.rows()
    if a.json:
        print(json.dumps({"platform": COMP.platform_key(), "runtime_home": str(COMP.runtime_home()), "components": rows},
                         ensure_ascii=False, indent=2))
        return 0
    print(f"平台 {COMP.platform_key() or '认不出'}，装在 {COMP.runtime_home()}")
    for r in rows:
        if r["installed"]:
            st = f"已装 {r['installed']}" + ("" if r["installed"] == r["version"] else f"（清单要 {r['version']}，mediar runtime install {r['name']} 升级）")
        elif r["installable"]:
            st = "没装，可以装" + (f"（约 {_mb(r['size'])}）" if r["size"] else "") + f"：mediar runtime install {r['name']}"
        else:
            st = f"还不能装：{r['pending']}"
        others = [v for v in r["versions"] if v != r["installed"]]
        disk = f"，占 {_mb(r['disk'])}" if r["disk"] else ""
        more = f"，另有 {'、'.join(others)}（mediar runtime prune 删掉）" if others else ""
        ver = r["version"] if len(r["version"]) <= 12 else r["version"][:10] + "…"
        print(f"  {r['name']:15} {ver:12} {'必装' if r['required'] == 'core' else '按需'}  {st}{disk}{more}")
    return 0


def _progress():
    tty = sys.stderr.isatty()
    state = {"step": -1}

    def show(label, got, total):
        if tty:
            pct = f" {got * 100 // total}%" if total else ""
            print(f"\r  下载 {label}：{_mb(got)} / {_mb(total) if total else '?'}{pct}   ", end="", file=sys.stderr, flush=True)
            if total and got >= total:
                print(file=sys.stderr)
        else:                       # 不是终端（agent、日志）就每 25% 一行
            step = got * 4 // total if total else 0
            if step != state["step"]:
                state["step"] = step
                print(f"  下载 {label}：{_mb(got)} / {_mb(total) if total else '?'}", file=sys.stderr, flush=True)
    return show


def cmd_runtime_install(a):
    doc = COMP.load_manifest()
    if a.all:
        names = [c["name"] for c in doc["components"]]
    elif a.names:
        names = a.names
    else:
        raise CliError("要装哪个？mediar runtime install <组件>，或者 --all。组件有：" + "、".join(c["name"] for c in doc["components"]))
    if a.from_file and len(names) != 1:
        raise CliError("--from 一次只能装一个组件。")
    failed, pending = [], []
    for n in names:
        try:
            COMP.get(n, doc)
        except COMP.ComponentError as e:
            raise CliError(f"{e}。组件有：" + "、".join(c["name"] for c in doc["components"]))
        try:
            r = INST.install(n, doc=doc, from_file=a.from_file, force=a.force, progress=_progress())
        except INST.InstallError as e:
            if e.code in ("pending", "unsupported"):
                pending.append(n)
                if not a.all:
                    print(f"mediar：{e}", file=sys.stderr)
                continue
            failed.append(n)
            print(f"mediar：{e}", file=sys.stderr)
            continue
        if r["status"] == "already":
            print(f"{n} {r['version']} 已经装好了（{r['dir']}）。要重装加 --force。")
        else:
            print(f"装好了 {n} {r['version']}：{r['dir']}")
    if a.all and pending:
        print("这些现在还不能装（清单里地址或校验值还没核对）：" + "、".join(pending))
    if failed:
        return 1
    return 3 if pending and not a.all else 0


def cmd_runtime_use(a):
    try:
        r = INST.use(a.name, a.version)
    except (INST.InstallError, COMP.ComponentError) as e:
        raise CliError(str(e))
    print(f"{a.name} 现在用 {r['version']}。")
    if a.name == "core":
        _refresh_skills(Path(COMP.runtime_home()) / "core" / r["version"])
        from studio import updater as UP
        need = UP.cached_required()   # 换回去的这个版本撤回了：说一声，不拦（人可能就是要临时回退）
        if need:
            print(f"注意：{need['text']}，用完尽快 mediar update。")
    return 0


def _refresh_skills(root, quiet=False):
    """core 换了版本：装过技能的 Claude Code 跟着换成那个版本的技能。"""
    done = MC.refresh_skills(root)
    for d in [] if quiet else done:
        ch = d.get("installed", []) + d.get("updated", []) + d.get("removed", [])
        if d.get("error"):
            print(f"同步 Claude Code 的 mediar 技能（{d['dir']}）没成功：{d['error']}", file=sys.stderr)
        elif ch:
            print(f"Claude Code 的 mediar 技能跟着换了（{d['dir']}）：{'、'.join(ch)}")
        if d.get("modified"):
            print("被改过的 mediar 技能没覆盖：" + "、".join(d["modified"]))
    return done


def cmd_update(a):
    from studio import updater as UP
    try:
        info = UP.check(a.feed)
    except UP.UpdateError as e:
        if a.json:
            print(json.dumps({"ok": False, "code": e.code, "error": str(e)}, ensure_ascii=False))
        else:
            print(f"mediar：{e}", file=sys.stderr)
        return 2 if e.code in ("no_feed", "no_anchor") else 1
    if not a.feed:
        UP.remember(info)   # MCP 的 mediar_runtime(action="status") 读这份，不用再去查
    out = {k: info[k] for k in ("current", "latest", "available", "notes", "published_at", "channel", "required")}
    when = time.strftime("%Y-%m-%d", time.localtime(info["published_at"])) if info.get("published_at") else "?"
    if not info["available"]:
        out["status"] = "up_to_date"
        print(json.dumps(out, ensure_ascii=False) if a.json else f"已经是最新的了（{info['current']}，最新发布 {info['latest']}，{when}）。")
        return 0
    if a.check:
        out["status"] = "available"
        if a.json:
            print(json.dumps(out, ensure_ascii=False))
        else:
            if info["required"]:
                print(f"{info['required']['text']}，请尽快更新到 {info['latest']}（{when} 发布）：mediar update")
            else:
                print(f"有新版本 {info['latest']}（{when} 发布；本机 {info['current'] or '没装'}）。更新：mediar update")
            if info["notes"]:
                print("这一版：" + info["notes"])
        return 0
    if not a.json:
        print(f"更新 mediar：{info['current'] or '没装'} → {info['latest']}")
    try:
        r = UP.apply(info, progress=None if a.json else _progress())
    except UP.UpdateError as e:
        if a.json:
            print(json.dumps({**out, "ok": False, "code": e.code, "error": str(e)}, ensure_ascii=False))
        else:
            print(f"mediar：{e}", file=sys.stderr)
        return 1
    out.update({"status": "updated", "dir": r["dir"], "previous": info["current"]})
    if a.json:
        out["skills"] = _refresh_skills(Path(r["dir"]), quiet=True)
        print(json.dumps(out, ensure_ascii=False))
        return 0
    print(f"更新好了：{info['latest']}（{r['dir']}）。")
    _refresh_skills(Path(r["dir"]))
    print("Claude Code、Cursor、Codex、贾维斯里的 mediar 重开以后用新版本（配置不用改）；正在跑的 mediar mcp 还是旧版本。")
    if info["current"]:
        print(f"要回退：mediar runtime use core {info['current']}；旧版本不要了：mediar runtime prune")
    if UP.running_from_checkout():
        print("注意：这个命令是从开发目录跑的，更新的是 MEDIAR_HOME 里装的 core，开发目录本身用 git pull。")
    return 0


def cmd_runtime_prune(a):
    r = INST.prune(dry_run=a.dry_run)
    if not r["removed"] and not r["kept"]:
        print("没有要删的。")
        return 0
    verb = "会删" if a.dry_run else "删了"
    if r["removed"]:
        print(f"{verb}：" + "、".join(r["removed"]) + f"，共 {_mb(r['freed'])}")
    if r["kept"]:
        print("没删：" + "、".join(r["kept"]))
    return 0


_EXT_VIA = {"typed": "输入同意", "flag": "加 --accept-license", "agent": "在对话里问过、", "installer": "装离线安装包时", "app": "在 mediar 里点「装」时"}


def cmd_ext_list(a):
    rows = EXT.list_all()
    if a.json:
        print(json.dumps({"extensions_home": str(EXT.extensions_home()), "extensions": rows}, ensure_ascii=False, indent=2))
        return 0
    for r in rows:
        if not r["installed"]:
            print(f"  {r['name']:10} 没装：mediar ext install {r['name']}（{r['title']}）")
            continue
        lic = r.get("license") or {}
        agreed = (f"{lic.get('accepted_at')} {_EXT_VIA.get(lic.get('via'), lic.get('via'))}同意了许可"
                  if lic else "没有同意许可的记录")
        stale = f"；版本和现在要的不一样：{'、'.join(r['stale'])}，重装 mediar ext install {r['name']}" if r["stale"] else ""
        what = r["version"] if r["name"] != "research" else f"faster-whisper {r['version']} + 模型（给 Python {r.get('python')} 的）"
        print(f"  {r['name']:10} 已装 {what}，{agreed}（{r['path']}）{stale}")
    return 0


def cmd_ext_install(a):
    try:
        ext = EXT.get(a.name)
        notice, what = EXT.notice_text(a.name), EXT.summary(a.name)
    except EXT.ExtensionError as e:
        raise CliError(str(e), 3 if e.code == "unsupported" else 1)
    if ext["kind"] == "npm" and (a.pypi_mirror or a.hf_mirror or a.from_dir):
        raise CliError("--pypi-mirror、--hf-mirror、--from 是给 research 的；Remotion 用 --registry")
    if ext["kind"] == "python" and a.registry:
        raise CliError("--registry 是给 Remotion 的 npm 源；拆参考视频用 --pypi-mirror、--hf-mirror")
    print(notice, file=sys.stderr)
    print(f"\n要装：{ext['title']}，{what}，装到 {EXT.extensions_home() / a.name}", file=sys.stderr)
    no_tty = CliError(f"这里不是终端，没法问你同不同意：在终端里跑，或者看过上面的说明以后加 --accept-license。", 4)
    if a.accept_license:
        via = "flag"
        print("加了 --accept-license：当作看过上面的说明、同意了。", file=sys.stderr)
    elif sys.stdin.isatty():   # Windows 上标准输入是 NUL 时也算终端，读到头再按不是终端说
        try:
            typed = input(f"同意就输入「{EXT.CONFIRM_WORD}」，别的都不装：").strip()
        except EOFError:
            raise no_tty
        if typed != EXT.CONFIRM_WORD:
            raise CliError("没同意，没装。", 4)
        via = "typed"
    else:
        raise no_tty
    tty = sys.stderr.isatty()
    last = [0.0]

    def progress(_label, got, total):
        if tty and total and time.monotonic() - last[0] > 0.5:
            last[0] = time.monotonic()
            print(f"\r  已下 {got / 1e6:.0f} / {total / 1e6:.0f} MB", end="", file=sys.stderr, flush=True)

    def log(m):
        if tty and last[0]:
            print(file=sys.stderr)
            last[0] = 0.0
        print(f"  {m}", file=sys.stderr)

    try:
        r = EXT.install(a.name, via, registry=a.registry, log=log, pypi_mirror=a.pypi_mirror, hf_mirror=a.hf_mirror,
                        from_dir=a.from_dir, progress=progress)
    except EXT.ExtensionError as e:
        raise CliError(str(e), 4 if e.code == "license" else 3 if e.code == "unsupported" else 1)
    print(f"装好了 {a.name} {r['version']}：{r['path']}")
    return 0


def cmd_ext_uninstall(a):
    try:
        r = EXT.uninstall(a.name)
    except EXT.ExtensionError as e:
        raise CliError(str(e))
    print(f"删了 {r['removed']}")
    return 0


def cmd_setup(a):
    """首次启动引导的一个动作（studio/setup.py）。给 --dir 时进度写进那个目录，标准输出总是最后的 JSON（加 --json 不打别的）。"""
    import webbrowser

    def open_browser(url):
        if not a.dir and not a.json:   # 在终端里用：先把网址打出来（浏览器打不开也能自己复制）；--dir 时网址只进进度文件
            print(f"在浏览器里打开：{url}", flush=True)
        webbrowser.open(url)

    try:
        doc = SETUP.run(a.action, a.args, dir=a.dir, job_id=a.job, hub=a.hub, open_browser=open_browser)
    except SETUP.SetupError as e:
        raise CliError(str(e), 1) from e
    if a.json or a.dir:
        print(json.dumps(doc, ensure_ascii=False, indent=1))
    elif a.action == "status":
        acc = doc["account"]
        print("账号：" + (f"{acc['user']}" + ("，订阅能用" if acc["entitled"] else "，还没有能用的订阅") if acc["logged_in"] else "没登录"))
        for r in doc["checks"]:
            print(f"  {'✓' if r['ok'] else '✗'} {r['label']}" + (f"  {r['path']}" if r["ok"] else ("（能一键装：mediar setup install）" if r["installable"] else "")))
        ws = doc["workspace"]
        print(f"工作区：{ws['path']}（{ {'env': 'MEDIAR_WORKSPACE', 'flag': '--workspace', 'saved': '引导里选的', 'default': '默认'}[ws['source']] }）")
        for r in doc.get("extensions") or []:
            state = ("已装" + ("" if r.get("usable") else f"，但用不了：{r.get('note')}") if r.get("installed")
                     else f"没装（{r['blocked']}）" if r.get("blocked") else f"没装：{r['command']}")
            print(f"扩展「{r['title']}」：{state}")
    else:
        print(doc.get("say") or json.dumps(doc, ensure_ascii=False))
    return 0


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["mcp"]:
        try:
            if argv[1:2] in (["install"], ["uninstall"]):
                return cmd_mcp_client(argv[1], argv[2:])
            return cmd_mcp(argv[1:])
        except CliError as e:
            print(f"mediar：{e}", file=sys.stderr)
            return e.code
    if argv[:1] == ["app"]:   # 「--」后面的参数原样给贾维斯，argparse 的子命令接不住
        return cmd_app(argv[1:])
    ap = argparse.ArgumentParser(prog="mediar", description="mediar 命令行：登录、起 MCP、体检、装运行时组件、看记录、打排查包")
    sub = ap.add_subparsers(dest="cmd", required=True)
    auth = sub.add_parser("auth", help="mediar 账号登录和租约").add_subparsers(dest="auth_cmd", required=True)
    lg = auth.add_parser("login", help="登录并拿租约（默认在浏览器里确认）")
    lg.add_argument("--hub", default=None, help="Hub 地址，如 https://hub.example.com；也可设 MEDIAR_HUB")
    lg.add_argument("--user", default=None, help="改用账号密码登录：用户名 / 手机号 / 邮箱；密码交互输入或设 MEDIAR_PASSWORD")
    lg.add_argument("--password", action="store_true", help="改用账号密码登录（账号交互输入）")
    lg.add_argument("--trust-new-key", action="store_true", help="Hub 换了验签公钥时接受新的")
    lg.add_argument("--mode", choices=sorted(S.VALID_MODES), default=MODE,
                    help="按哪种形态换租约（默认 mcp；mediar 独立版的壳用 standalone）")
    lg.add_argument("--client-name", default=None, help="账号中心「已登录的地方」里这一处叫什么")
    lg.set_defaults(fn=cmd_login)
    stt = auth.add_parser("status", help="登录和租约状态")
    stt.add_argument("--json", action="store_true")
    stt.set_defaults(fn=cmd_status)
    auth.add_parser("refresh", help="续租约").set_defaults(fn=cmd_refresh)
    auth.add_parser("logout", help="退出登录").set_defaults(fn=cmd_logout)
    auth.add_parser("secure", help="把会话、租约、key 这些文件收紧成只有你能读").set_defaults(fn=cmd_secure)
    sub.add_parser("mcp", help="起 MCP 服务（后面的参数原样给 mediar_mcp.py）；mcp install / uninstall --client <名> 接进 agent 客户端")
    dr = sub.add_parser("doctor", help="运行时体检 + 登录状态")
    dr.add_argument("--json", action="store_true")
    dr.set_defaults(fn=cmd_doctor)
    rt = sub.add_parser("runtime", help="运行时组件：看、装、换版本、删旧的").add_subparsers(dest="rt_cmd", required=True)
    rl = rt.add_parser("list", help="每个组件装没装、版本、占多大")
    rl.add_argument("--json", action="store_true")
    rl.set_defaults(fn=cmd_runtime_list)
    ri = rt.add_parser("install", help="按清单下载、核对、解压、切过去（断了重跑接着下；镜像设 MEDIAR_MIRROR）")
    ri.add_argument("names", nargs="*", metavar="组件")
    ri.add_argument("--all", action="store_true", help="清单里这个平台能装的都装")
    ri.add_argument("--from", dest="from_file", default=None, metavar="文件", help="用已经下好的文件装（一样核对 sha256）")
    ri.add_argument("--force", action="store_true", help="已经装好了也重装")
    ri.set_defaults(fn=cmd_runtime_install)
    ru = rt.add_parser("use", help="切回本机已装的另一个版本")
    ru.add_argument("name", metavar="组件")
    ru.add_argument("version", metavar="版本")
    ru.set_defaults(fn=cmd_runtime_use)
    rp = rt.add_parser("prune", help="删旧版本、装了一半的和下载缓存")
    rp.add_argument("--dry-run", action="store_true", help="只列出会删什么")
    rp.set_defaults(fn=cmd_runtime_prune)
    up = sub.add_parser("update", help="查新版本，有就下载、核对、换过去（版本清单要有签名）")
    up.add_argument("--check", action="store_true", help="只看有没有新版本，不装")
    up.add_argument("--feed", default=None, metavar="地址或文件", help="版本清单 releases.json 的地址或本机文件（默认用安装包里写的）")
    up.add_argument("--json", action="store_true")
    up.set_defaults(fn=cmd_update)
    ex = sub.add_parser("ext", help="可选扩展（Remotion、拆参考视频）：看、装（先同意许可）、删").add_subparsers(dest="ext_cmd", required=True)
    el = ex.add_parser("list", help="装没装、版本、什么时候同意的许可")
    el.add_argument("--json", action="store_true")
    el.set_defaults(fn=cmd_ext_list)
    ei = ex.add_parser("install", help="先显示许可和要下什么、输入「同意」再装（版本、校验值写死）")
    ei.add_argument("name", choices=sorted(EXT.EXTENSIONS), metavar="扩展")
    ei.add_argument("--accept-license", action="store_true", help="看过许可、同意（脚本里用；不是终端时必须加）")
    ei.add_argument("--registry", default=None, help="remotion：npm 源，如 https://registry.npmmirror.com（也可设 MEDIAR_NPM_REGISTRY）")
    ei.add_argument("--pypi-mirror", default=None, metavar="地址",
                    help="research：换掉 https://files.pythonhosted.org，如 https://pypi.tuna.tsinghua.edu.cn（也可设 MEDIAR_PYPI_MIRROR）")
    ei.add_argument("--hf-mirror", default=None, metavar="地址",
                    help="research：换掉 https://huggingface.co，如 https://hf-mirror.com（也可设 MEDIAR_HF_MIRROR）")
    ei.add_argument("--from", dest="from_dir", default=None, metavar="目录",
                    help="research：用下好的文件装（wheel 放目录里，模型文件放 <目录>/whisper-small/），一样核对 sha256")
    ei.set_defaults(fn=cmd_ext_install)
    eu = ex.add_parser("uninstall", help="删掉扩展目录")
    eu.add_argument("name", choices=sorted(EXT.EXTENSIONS), metavar="扩展")
    eu.set_defaults(fn=cmd_ext_uninstall)
    lgs = sub.add_parser("logs", help="最近的工具调用：哪个工具、成没成、多久、报错")
    lgs.add_argument("--tail", type=int, default=20, help="看最后几次（默认 20）")
    lgs.add_argument("--errors", action="store_true", help="只看出错的")
    lgs.add_argument("--costs", action="store_true", help="看付费调用（配音、数字人、生图）：每次多少钱、怎么算的、合计")
    lgs.add_argument("--log-dir", default=None, help="记录目录（默认 MEDIAR_HOME/logs；mediar mcp --log-dir 换过就写那个）")
    lgs.add_argument("--json", action="store_true")
    lgs.set_defaults(fn=cmd_logs)
    sb = sub.add_parser("support-bundle", help="给客服的排查包（zip）：体检、版本、最近的记录；不含登录凭据、key、素材")
    sb.add_argument("--out", default=None, help="zip 放哪（默认当前目录下 mediar-support-<时间>.zip）")
    sb.add_argument("--log-dir", action="append", default=None, help="记录目录（默认 MEDIAR_HOME/logs；可以给几次）")
    sb.set_defaults(fn=cmd_support_bundle)
    sub.add_parser("app", help="起 mediar 独立版：装了桌面版起它，没有就起网页版（贾维斯的 profile），都没有说怎么装")
    su = sub.add_parser("setup", help="首次启动引导做的事：status / login / install [组件…] / workspace <文件夹> / providers（配音和数字人的本机网页）/ ext research（装拆参考视频扩展）")
    su.add_argument("action", choices=SETUP.ACTIONS)
    su.add_argument("args", nargs="*", help="install：组件名（不给装 mediar 编辑器缺的）；workspace：文件夹；ext：扩展名")
    su.add_argument("--dir", default=None, help="进度写进这个目录（setup.json、setup-<动作>.json）")
    su.add_argument("--job", default=None, help="这一次的编号（写进进度文件，网页端认它）")
    su.add_argument("--hub", default=None, help="login 用的 Hub 地址（默认 MEDIAR_HUB）")
    su.add_argument("--json", action="store_true")
    su.set_defaults(fn=cmd_setup)
    a = ap.parse_args(argv)
    try:
        return a.fn(a)
    except CliError as e:
        print(f"mediar：{e}", file=sys.stderr)
        return e.code
    except COMP.ComponentError as e:
        print(f"mediar：{e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("取消了。", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
