"""生成 mediar 的贾维斯接入包（贾维斯桌面版、贾维斯命令行都能装）。按本机路径写好三行：

  mediar-mcp     @deepseek-ai/dsh-mcp-client：接独立的 mediar-mcp 进程（scripts/mediar_mcp.py）
  mediar-skills  @deepseek-ai/dsh-skill-filesystem：mediar 的技能目录（skills/），单独的 provider，不动贾维斯自带的技能行
  mediar-ui      接入包自己：界面里的 mediar 卡片（integrations/urjarvis/client/client.js，网页端模块，不用构建；--no-ui 不要）

只用 npm 上公开的底座插件，不引用 @urjarvis/* 的任何东西（决策记录 #47「独立又融合」）。生成的目录不进 git。

两种接入包：
  开发版（默认）：路径指向这个仓库本身（Python、scripts/mediar_mcp.py、skills/、记录目录），mediar 的代码更新以后不用重装；
    仓库挪了位置才要重新生成。只能在生成它的这台机器上用。
  可分发版（--dist，开发文档 J-2）：里面没有一个本机路径。mediar 命令、技能目录、记录目录都由贾维斯在装了接入包的那台机器上
    用表达式（!!js）现算：先找 MEDIAR_HOME（默认 ~/.mediar）/runtime/core/current.json 记的 core 版本（R-1），没有再找 PATH
    里的 mediar；网页端模块要的状态文件位置经贾维斯的同步配置给过去。一个包目录拷到哪台装了运行时的机器都能装。

用法：
  python -X utf8 -I integrations/urjarvis/make_bundle.py                       # 连桌面版：第一次要用时把 FilmCraft 带起来
  python -X utf8 -I integrations/urjarvis/make_bundle.py --editor tools/mediar-editor   # 用改名后的 mediar 编辑器（CI 构件 mediar-editor-windows 解压的目录）
  python -X utf8 -I integrations/urjarvis/make_bundle.py --project p.fcproj --save-to out.fcproj --headless   # 无头（测试用）
  python -X utf8 -I integrations/urjarvis/make_bundle.py --dist --hub https://hub.example.com --out <目录>   # 可分发版
装：贾维斯桌面版 → 插件页 → 从本地目录安装 → 选生成的目录；别的贾维斯 profile：<贾维斯命令行> plugin --profile <名字> add <目录>
"""
import argparse
import hashlib
import json
import os
import shutil
import sys
import tarfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)
from studio import components as studio_components  # noqa: E402
from studio import __version__ as STUDIO_VERSION  # noqa: E402
NAME = "@mediar/urjarvis-mediar"
VERSION = STUDIO_VERSION   # 接入包版本跟随对外发行版本（studio/__init__.py），不单独维护
URJARVIS_RANGE = ">=0.2.2-rc.5 <0.5.0"   # 贾维斯底座的版本：兼容 npm 公共版 0.2.2-rc.5 和贾维斯桌面版内置的 0.4.1


def fwd(p):
    return os.path.abspath(p).replace("\\", "/")


def q(s):
    return json.dumps(s, ensure_ascii=False)   # JSON 字符串就是合法的 YAML 双引号标量


def _entry_paths(manifest, name, key):
    """组件在各平台上某个可执行文件相对版本目录的路径（清单的 root + entries），{平台: 路径}。"""
    for c in manifest["components"]:
        if c["name"] == name:
            return {pk: "/".join(x for x in ((p.get("root") or "").strip("/"), p["entries"][key]) if x)
                    for pk, p in c["platforms"].items() if key in (p.get("entries") or {})}
    return {}


def runtime_sizes(manifest):
    """各平台 core 必装组件加起来多少字节；有一个组件不知道大小（size 为 null）的平台不写。"""
    out = {}
    for pk in manifest.get("platforms") or []:
        sizes = [(c.get("platforms") or {}).get(pk, {}).get("size") for c in manifest["components"] if c.get("required") == "core"]
        if sizes and all(isinstance(x, int) and x > 0 for x in sizes):
            out[pk] = sum(sizes)
    return out


def runtime_js(manifest, has_seed=False):
    """贾维斯在装了接入包的机器上算 mediar 运行时位置的 JavaScript 表达式（cordis.yml 的 !!js，贾维斯用 eval 算，Node 24 的
    process.getBuiltinModule 读文件）。结果：{home, plat, bin, via, version, root, skills, logs, python, node}。
    找 mediar 命令：MEDIAR_HOME（默认 ~/.mediar）/runtime/core/current.json 记的版本目录里清单写的那个可执行文件（via runtime），
    若无且当前分发包内嵌了 seed-core.tar.gz 则首次启动自动校验 SHA-256 并解压至 MEDIAR_HOME/runtime/core/<ver>/；
    没有再找 PATH（via path）；都没有 bin 是 null。root 是 bin 往上两级（core 包和仓库都是 bin/mediar 和 skills/ 并排）。
    python 优先用按需目录里装的 Python（R-3），其次复用桌面宿主自带的 DSH_PRIMARY_RUNTIME Python。"""
    entries = {"core": _entry_paths(manifest, "core", "mediar"), "python": _entry_paths(manifest, "python", "python")}
    seed_block = ""
    if has_seed:
        seed_block = (
            " if (!installed('core')) { try {"
            " const zlib = process.getBuiltinModule('node:zlib'), crypto = process.getBuiltinModule('node:crypto');"
            " const cands = [path.join(process.cwd(), 'node_modules/@mediar/urjarvis-mediar'),"
            " path.resolve(path.dirname(process.argv[1] || ''), '../../../@mediar/urjarvis-mediar')];"
            " for (const dir of cands) {"
            " const mp = path.join(dir, 'seed-core.json'), tp = path.join(dir, 'seed-core.tar.gz');"
            " if (!fs.existsSync(mp) || !fs.existsSync(tp)) continue;"
            " const meta = JSON.parse(fs.readFileSync(mp, 'utf8'));"
            " const ver = String(meta.version || '');"
            " if (!ver || ver !== path.basename(ver) || ver === '.' || ver === '..') break;"
            " const gz = fs.readFileSync(tp);"
            " if (meta.sha256 && crypto.createHash('sha256').update(gz).digest('hex') !== meta.sha256) break;"
            " const tar = zlib.gunzipSync(gz);"
            " const baseDir = home + '/runtime/core', dst = baseDir + '/' + ver, stg = baseDir + '/.seed-' + ver + '-' + process.pid;"
            " fs.rmSync(stg, { recursive: true, force: true }); fs.mkdirSync(stg, { recursive: true });"
            " let off = 0, paxPath = '';"
            " while (off + 512 <= tar.length) {"
            " const hdr = tar.subarray(off, off + 512); off += 512;"
            " if (hdr.every(b => b === 0)) break;"
            " const nul = s => { const i = s.indexOf(0); return (i >= 0 ? s.subarray(0, i) : s).toString('utf8'); };"
            " const name0 = nul(hdr.subarray(0, 100)), pref = nul(hdr.subarray(345, 500));"
            " const size = parseInt(nul(hdr.subarray(124, 136)).trim() || '0', 8) || 0;"
            " const mode = parseInt(nul(hdr.subarray(100, 108)).trim() || '644', 8) || 0o644;"
            " const type = hdr[156] ? String.fromCharCode(hdr[156]) : '0';"
            " const body = tar.subarray(off, off + size); off += Math.ceil(size / 512) * 512;"
            " if (type === 'x') {"
            " for (const line of body.toString('utf8').split('\\n')) {"
            " const sp = line.indexOf(' '); if (sp > 0) { const kv = line.slice(sp + 1); if (kv.startsWith('path=')) paxPath = kv.slice(5); }"
            " } continue; }"
            " const rel = (paxPath || (pref ? pref + '/' + name0 : name0)).replace(/^\\/+/, ''); paxPath = '';"
            " if (!rel || rel.split('/').includes('..')) continue;"
            " const out = path.join(stg, rel);"
            " if (type === '5') { fs.mkdirSync(out, { recursive: true }); }"
            " else if (type === '0' || type === '\\0') {"
            " fs.mkdirSync(path.dirname(out), { recursive: true }); fs.writeFileSync(out, body);"
            " if (process.platform !== 'win32' && (mode & 0o111)) fs.chmodSync(out, 0o755);"
            " } }"
            " if (!fs.existsSync(dst)) fs.renameSync(stg, dst); else fs.rmSync(stg, { recursive: true, force: true });"
            " const curTmp = baseDir + '/.current.' + process.pid + '.json';"
            " fs.writeFileSync(curTmp, JSON.stringify({ version: ver, sha256: meta.sha256 || null, platform: plat }, null, 2) + '\\n');"
            " fs.renameSync(curTmp, baseDir + '/current.json');"
            " break; } } catch (e) {} }"
        )
    return ("(() => {"
            " const fs = process.getBuiltinModule('node:fs'), path = process.getBuiltinModule('node:path'), os = process.getBuiltinModule('node:os');"
            " const fwd = p => p.split(path.sep).join('/');"
            " const home = fwd(path.resolve(process.env.MEDIAR_HOME || path.join(os.homedir(), '.mediar')));"
            " const plat = ({ win32: 'win', darwin: 'mac', linux: 'linux' })[process.platform] + '-' + process.arch;"
            f" const ENTRIES = {json.dumps(entries, ensure_ascii=False)};"
            " const installed = name => { try {"
            " const v = String(JSON.parse(fs.readFileSync(home + '/runtime/' + name + '/current.json', 'utf8')).version || '');"
            " const d = home + '/runtime/' + name + '/' + v;"
            " return v && v === path.basename(v) && v !== '.' && v !== '..' && fs.statSync(d).isDirectory() ? { v, d } : null"
            " } catch (e) { return null } };"
            + seed_block +
            " const entry = name => { const c = installed(name), rel = (ENTRIES[name] || {})[plat]; return c && rel && fs.existsSync(c.d + '/' + rel) ? c.d + '/' + rel : null };"
            " const pr = process.env.DSH_PRIMARY_RUNTIME ? fwd(path.resolve(process.env.DSH_PRIMARY_RUNTIME)) : '';"
            " const prPy = pr ? pr + (process.platform === 'win32' ? '/dependencies/python/python.exe' : '/dependencies/python/bin/python3') : '';"
            " const prNode = pr ? pr + (process.platform === 'win32' ? '/dependencies/node/bin/node.exe' : '/dependencies/node/bin/node') : '';"
            " const py = entry('python') || (prPy && fs.existsSync(prPy) ? prPy : null);"
            " const nodeBin = prNode && fs.existsSync(prNode) ? prNode : null;"
            " const exe = process.platform === 'win32' ? 'mediar.cmd' : 'mediar';"
            " let bin = entry('core'), via = bin ? 'runtime' : null;"
            " if (!bin) for (const dir of (process.env.PATH || '').split(path.delimiter)) { if (dir && fs.existsSync(path.join(dir, exe))) { bin = fwd(path.resolve(dir, exe)); via = 'path'; break } }"
            " const core = installed('core'), root = bin ? path.posix.dirname(path.posix.dirname(bin)) : null;"
            " return { home, plat, bin, via, version: core ? core.v : null, root,"
            " skills: root ? root + '/skills' : home + '/runtime/core/skills', logs: home + '/logs', python: py, node: nodeBin };"
            " })()")


# 接入包的 Host 一半（index.js）：声明同步给网页端的配置；独立版里还替首次启动引导起 mediar setup（开发文档 S-6）
HOST_JS = os.path.join(HERE, "client", "host.js")
# Host 一半用贾维斯自己的 Schemastery：可选的 peerDependencies，贾维斯的运行时解析把它给到装在 profile 外面的包
SCHEMASTERY_PEER = {"peerDependencies": {"@deepseek-ai/schemastery": "*"},
                    "peerDependenciesMeta": {"@deepseek-ai/schemastery": {"optional": True}}}


def write_meta(out, pkg, ui=True):
    """写插件展示元信息与子路径包装（标题、简介、统一图标）：贾维斯插件页读 locale/*.json 与 icon。"""
    with open(os.path.join(out, "mcp.js"), "w", encoding="utf-8", newline="\n") as f:
        f.write("export * from '@deepseek-ai/dsh-mcp-client'\n")
    with open(os.path.join(out, "skills.js"), "w", encoding="utf-8", newline="\n") as f:
        f.write("export * from '@deepseek-ai/dsh-skill-filesystem'\n")

    locale_groups = {
        "": {
            "zh": {
                "meta": {
                    "title": "mediar 视频创作智能体",
                    "description": "从参考视频拆解、从 0 出片到自然语言精剪、封面与发布包的一体化视频创作智能体。",
                }
            },
            "en": {
                "meta": {
                    "title": "mediar Video Creation Agent",
                    "description": "End-to-end video creation agent for reference dissection, rendering, editing, covers, and publish packs.",
                }
            },
        },
        "mcp": {
            "zh": {
                "meta": {
                    "title": "mediar 工具服务（MCP）",
                    "description": "连接 mediar-mcp 进程，向智能体提供视频创作、拆解与剪辑工具。",
                }
            },
            "en": {
                "meta": {
                    "title": "mediar MCP Server",
                    "description": "Connects the mediar-mcp process to provide video creation, dissection, and editing tools.",
                }
            },
        },
        "skills": {
            "zh": {
                "meta": {
                    "title": "mediar 创作技能库",
                    "description": "加载 mediar 的口播剪辑、千万粉方法论与审片质检技能目录。",
                }
            },
            "en": {
                "meta": {
                    "title": "mediar Skills",
                    "description": "Loads mediar video editing playbooks and quality-assurance skills.",
                }
            },
        },
    }
    for sub, langs in locale_groups.items():
        loc_dir = os.path.join(out, "locale", sub) if sub else os.path.join(out, "locale")
        os.makedirs(loc_dir, exist_ok=True)
        for lang, data in langs.items():
            with open(os.path.join(loc_dir, f"{lang}.json"), "w", encoding="utf-8", newline="\n") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
                f.write("\n")

    icon_src = os.path.join(HERE, "icon.svg")
    if not os.path.isfile(icon_src):
        icon_src = os.path.join(ROOT, "editor", "brand", "mediar-mark.svg")
    if os.path.isfile(icon_src):
        with open(icon_src, "rb") as src, open(os.path.join(out, "icon.svg"), "wb") as dst:
            dst.write(src.read())
        pkg["icon"] = "./icon.svg"

    exports = dict(pkg.get("exports") or {})
    exports["./mcp"] = "./mcp.js"
    exports["./skills"] = "./skills.js"
    exports["./package.json"] = "./package.json"
    exports["./locale/*.json"] = "./locale/*.json"
    exports["./mcp/locale/*.json"] = "./locale/mcp/*.json"
    exports["./skills/locale/*.json"] = "./locale/skills/*.json"
    if "icon" in pkg:
        exports["./icon"] = "./icon.svg"
        exports["./mcp/icon"] = "./icon.svg"
        exports["./skills/icon"] = "./icon.svg"
    pkg["exports"] = exports

    peers = {"@deepseek-ai/dsh-mcp-client": "*", "@deepseek-ai/dsh-skill-filesystem": "*"}
    if ui:
        peers["@deepseek-ai/schemastery"] = "*"
    pkg["peerDependencies"] = peers
    pkg["peerDependenciesMeta"] = {k: {"optional": True} for k in peers}

    files = ["locale/*.json", "locale/mcp/*.json", "locale/skills/*.json"]
    if "icon" in pkg:
        files.append("icon.svg")
    files += ["cordis.patch.yml", "mcp.js", "skills.js"]
    if ui:
        files += ["index.js", "client.js"]
    if os.path.isfile(os.path.join(out, "seed-core.tar.gz")):
        files += ["seed-core.json", "seed-core.tar.gz"]
    pkg["files"] = files
    return pkg


def host_js():
    return open(HOST_JS, encoding="utf-8").read()


def describe(mode, what):
    """插件页上的一句说明。独立版（形态 1）界面上不提贾维斯：壳的品牌模块会把「贾维斯」换成 mediar，读起来是「让 mediar 的 agent」"""
    if mode == "standalone":
        return f"mediar：做口播视频的 agent 工具，{what}，带界面里的 mediar 卡片"
    return f"mediar：让贾维斯的 agent {what}，带界面里的 mediar 卡片"


def _has_commercial():
    return os.path.isfile(os.path.join(ROOT, "studio", "auth", "wukon_license.py")) and os.environ.get("MEDIAR_DISABLE_COMMERCIAL") != "1"


def build(out, python=None, launch="auto", project=None, save_to=None, headless=False, log_dir=None, timeout_ms=900000, bridge=None, env=None, ui=True,
          hub=None, studio_only=False, mode="jarvis", dist=False, enforce_auth=None, edition=None, seed_core=None):
    if dist:
        return build_dist(out, hub=hub, launch=launch, project=project, save_to=save_to, headless=headless, log_dir=log_dir,
                          timeout_ms=timeout_ms, bridge=bridge, env=env, ui=ui, studio_only=studio_only, mode=mode, edition=edition,
                          seed_core=seed_core)
    python = python or sys.executable
    args = ["-B", "-X", "utf8", "-I", fwd(os.path.join(ROOT, "scripts", "mediar_mcp.py"))]
    if studio_only:   # 只要从 0 出片的 Studio 工具，不连编辑器
        args += ["--studio-only"]
    elif bridge:   # 连已经开着的桌面版（filmcraft --control 端口）：令牌从贾维斯的环境变量传过去，不写进文件
        args += ["--bridge", bridge] + (["--save-to", fwd(save_to)] if save_to else [])
    elif headless:
        if not project:
            raise SystemExit("--headless 要给 --project")
        args += ["--project", fwd(project)] + (["--save-to", fwd(save_to)] if save_to else [])
    else:
        args += ["--launch", launch if launch == "auto" else fwd(launch)] + (["--project", fwd(project)] if project else [])
        args += ["--save-to", fwd(save_to)] if save_to else []
    log_dir = log_dir or os.path.join(os.path.expanduser("~"), ".mediar", "logs")
    args += ["--log-dir", fwd(log_dir)]
    commercial_active = (not hub and _has_commercial())
    should_enforce = bool(hub) if enforce_auth is None else bool(enforce_auth)
    if commercial_active and mode in ("standalone", "jarvis") and enforce_auth is None:
        should_enforce = True
    if hub or should_enforce or mode == "standalone":
        # 两种产品形态：standalone（自有 mediar 独立客户端）与 jarvis（贾维斯内作为插件之一接入）
        args += ["--mode", mode]
        if hub or should_enforce:
            args += ["--enforce-auth"]
    if hub:
        env = {**(env or {}), "MEDIAR_HUB": hub.rstrip("/")}
    use_launcher = bool(mode == "standalone" and (hub or commercial_active or enforce_auth))
    os.makedirs(out, exist_ok=True)
    pkg = {
        "name": NAME, "version": VERSION, "private": True, "license": "UNLICENSED", "type": "module",
        "description": describe(mode, "经 mediar 编辑器剪口播；配置按本机路径生成"),
        "engines": {"dsh": URJARVIS_RANGE},
        "dsh": {"bundle": {"patch": "./cordis.patch.yml"}},
    }
    if ui:   # 界面卡片：贾维斯按 package.json 的 dsh.client（键名是底座定的）找 ./client 导出的网页端模块，插件装上就加载（决策记录 #62）
        pkg |= {"main": "index.js", "exports": {".": "./index.js", "./client": "./client.js"}, **SCHEMASTERY_PEER}
        pkg["dsh"]["client"] = {"platform": "web"}
        # 网页端模块里填上状态文件的位置：右栏「mediar 剪辑」每 2 秒读一次 mediar-mcp 写的 <记录目录>/state.json（决策记录 #64）
        js = open(os.path.join(HERE, "client", "client.js"), encoding="utf-8").read()
        js = js.replace("null /*__MEDIAR_STATE__*/", json.dumps(fwd(os.path.join(log_dir, "state.json")), ensure_ascii=False), 1)
        # 形态 1（独立版）：侧边栏底部的账号按钮由 mediar 占，显示账号和云服务授权状态（开发文档 S-8）
        js = js.replace("false /*__MEDIAR_LAUNCHER__*/", "true" if use_launcher else "false", 1)
        js = js.replace("{} /*__MEDIAR_RUNTIME_SIZES__*/", json.dumps(runtime_sizes(studio_components.load_manifest())), 1)
        with open(os.path.join(out, "client.js"), "w", encoding="utf-8", newline="\n") as f:
            f.write(js)
        with open(os.path.join(out, "index.js"), "w", encoding="utf-8", newline="\n") as f:
            f.write(host_js())
    pkg = write_meta(out, pkg, ui=ui)
    with open(os.path.join(out, "package.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump(pkg, f, ensure_ascii=False, indent=2)
        f.write("\n")
    lines = [
        "# mediar 接入包：integrations/urjarvis/make_bundle.py 按本机路径生成，不要手改（改了重新生成）。",
        "# 只用贾维斯底座的公开插件：dsh-mcp-client 接独立的 mediar-mcp 进程；dsh-skill-filesystem 加 mediar 的技能目录。",
        "- insert:",
        "    - id: mediar-mcp",
        f"      name: '{NAME}/mcp'",
        "      config:",
        "        serverName: mediar",
        "        transport: stdio",
        f"        command: {q(fwd(python))}",
        "        args:",
        *[f"          - {q(a)}" for a in args],
        f"        cwd: {q(fwd(ROOT))}",
        # 贾维斯起 MCP 服务时会滤掉环境变量：要传的写在这里（令牌只引用贾维斯自己的环境变量，不写进文件）
        *(["        env:"] if bridge or env else []),
        *(["          FILMCRAFT_CONTROL_TOKEN: !!js process.env.FILMCRAFT_CONTROL_TOKEN"] if bridge else []),
        *[f"          {k}: {q(v)}" for k, v in (env or {}).items()],
        f"        toolCallTimeoutMs: {int(timeout_ms)}   # 导出约 10 分钟",
        "        startupTimeoutMs: 60000",
        "    - id: mediar-skills",
        f"      name: '{NAME}/skills'",
        "      config:",
        "        providerName: mediar",
        "        includeDefaultRoots: false",
        "        customSkillDirs:",
        f"          - {q(fwd(os.path.join(ROOT, 'skills')))}",
        # 接入包自己当一个插件：网页端模块只经以包名为名的这一行找到（界面卡片）
        *(["    - id: mediar-ui", f"      name: '{NAME}'"] if ui else []),
        # 独立版的引导与本机授权/配置通道（开发文档 S-6）：网页端按按钮时，Host 一半起这个命令（mediar setup），进度写进记录目录
        *(["      config:", "        setup:", "          command:",
           *[f"            - {q(x)}" for x in [fwd(python), "-B", "-X", "utf8", "-I", fwd(os.path.join(ROOT, "scripts", "mediar.py")), "setup"]],
           f"          dir: {q(fwd(log_dir))}",
           *(["          env:", f"            MEDIAR_HUB: {q(hub.rstrip('/'))}"] if hub else [])]
          if ui and use_launcher else []),
    ]
    with open(os.path.join(out, "cordis.patch.yml"), "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines) + "\n")
    return {"out": fwd(out), "command": fwd(python), "args": args}


def _stage_seed_core(out, seed_core):
    """把 mediar-core-*.tar.gz 内嵌为 seed-core.tar.gz + seed-core.json，供桌面版与贾维斯插件首次启动免额外命令自解压。"""
    src = os.path.abspath(seed_core)
    if not os.path.isfile(src) or not src.endswith(".tar.gz"):
        raise SystemExit(f"--seed-core 要给 mediar-core-*.tar.gz 文件：{seed_core}")
    with tarfile.open(src, "r:gz") as tf:
        f = tf.extractfile("MEDIAR_CORE.json")
        if f is None:
            raise SystemExit(f"--seed-core 缺少 MEDIAR_CORE.json：{seed_core}")
        meta = json.loads(f.read().decode("utf-8"))
    h = hashlib.sha256()
    with open(src, "rb") as rf:
        for chunk in iter(lambda: rf.read(1 << 20), b""):
            h.update(chunk)
    sha = h.hexdigest()
    shutil.copyfile(src, os.path.join(out, "seed-core.tar.gz"))
    with open(os.path.join(out, "seed-core.json"), "w", encoding="utf-8", newline="\n") as wf:
        json.dump({"version": meta["version"], "sha256": sha}, wf, ensure_ascii=False, indent=2)
        wf.write("\n")


def build_dist(out, hub=None, launch="auto", project=None, save_to=None, headless=False, log_dir=None, timeout_ms=900000, bridge=None, env=None,
               ui=True, studio_only=False, mode="jarvis", edition=None, seed_core=None):
    """可分发的接入包（开发文档 J-2）：目录里不写任何本机路径，拷到哪台装了 mediar 运行时的机器都能装。"""
    if edition is not None and edition not in ("cn", "global"):
        raise SystemExit("--edition 仅支持 cn 或 global")
    if not hub and not edition:   # mediar mcp 总是校验订阅：不给 --hub 或 --edition 就什么云端工具都无从指向
        raise SystemExit("--dist 要给 --hub 或 --edition：分发出去的接入包按订阅授权放行")
    dev_only = [k for k, v in (("--project", project), ("--save-to", save_to), ("--headless", headless), ("--log-dir", log_dir),
                               ("--bridge", bridge), ("--editor", env)) if v] + (["--launch <路径>"] if launch != "auto" else [])
    if dev_only:
        raise SystemExit(f"--dist 不能和 {'、'.join(dev_only)} 一起用：这些写的是本机路径或本机的桌面版，只给开发版")
    manifest = studio_components.load_manifest()
    rt = runtime_js(manifest, has_seed=bool(seed_core))
    os.makedirs(out, exist_ok=True)
    if seed_core:
        _stage_seed_core(out, seed_core)
    is_public_edition = bool(edition and not hub)
    pkg = {
        "name": NAME,
        "version": VERSION,
        "private": not is_public_edition,
        "license": "MIT" if is_public_edition else "UNLICENSED",
        "type": "module",
        "description": describe(mode, "出片、改片（可分发版：用这台机器上装的 mediar 运行时）"),
        "engines": {"dsh": URJARVIS_RANGE},
        "dsh": {"bundle": {"patch": "./cordis.patch.yml"}},
    }
    if ui:
        pkg |= {"main": "index.js", "exports": {".": "./index.js", "./client": "./client.js"}, **SCHEMASTERY_PEER}
        pkg["dsh"]["client"] = {"platform": "web"}
        js = open(os.path.join(HERE, "client", "client.js"), encoding="utf-8").read()
        js = js.replace("false /*__MEDIAR_LAUNCHER__*/", "true" if mode == "standalone" else "false", 1)
        js = js.replace("{} /*__MEDIAR_RUNTIME_SIZES__*/", json.dumps(runtime_sizes(manifest)), 1)
        with open(os.path.join(out, "client.js"), "w", encoding="utf-8", newline="\n") as f:
            f.write(js)
        with open(os.path.join(out, "index.js"), "w", encoding="utf-8", newline="\n") as f:
            f.write(host_js())
    pkg = write_meta(out, pkg, ui=ui)
    with open(os.path.join(out, "package.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump(pkg, f, ensure_ascii=False, indent=2)
        f.write("\n")
    args = ["mcp", "--mode", mode, "--enforce-auth"] + (["--studio-only"] if studio_only else ["--launch", "auto"])
    if hub:
        env_js = (f"(r => Object.assign({{ MEDIAR_HOME: r.home, MEDIAR_HUB: {json.dumps(hub.rstrip('/'))} }},"
                  f" r.python ? {{ MEDIAR_PYTHON: r.python, PYTHONDONTWRITEBYTECODE: '1' }} : {{}}, r.node ? {{ MEDIAR_NODE_BIN: r.node }} : {{}}))({rt})")
    else:
        env_js = (f"(r => Object.assign({{ MEDIAR_HOME: r.home, MEDIAR_EDITION: {json.dumps(edition)} }},"
                  f" r.python ? {{ MEDIAR_PYTHON: r.python, PYTHONDONTWRITEBYTECODE: '1' }} : {{}}, r.node ? {{ MEDIAR_NODE_BIN: r.node }} : {{}}))({rt})")
    ui_rt = f"(r => ({{ ok: !!r.bin, via: r.via || '', version: r.version || '', home: r.home, plat: r.plat }}))({rt})"
    # 首次启动引导起的 mediar setup：有运行时自带的 Python 就直接用它跑 core 里的 mediar.py（Windows 上 Node 不能不经 shell 起 .cmd），
    # 不然用 mediar 命令（始终带 -B 禁止写 __pycache__ 污染已签名应用目录）
    setup_cmd = (f"(r => r.python && r.root ? [r.python, '-B', '-X', 'utf8', '-I', r.root + '/scripts/mediar.py', 'setup']"
                 f" : [r.bin || 'mediar', 'setup'])({rt})")
    lines = [
        "# mediar 接入包（可分发版）：integrations/urjarvis/make_bundle.py --dist 生成，不要手改（改了重新生成）。",
        "# 里面没有本机路径：!!js 是贾维斯在装了接入包的机器上算的表达式，找 MEDIAR_HOME（默认 ~/.mediar）/runtime/core/current.json",
        "# 记的 mediar 运行时，没有再找 PATH 里的 mediar 命令。几处表达式开头是同一段（找运行时），只取的字段不同。",
        "- insert:",
        "    - id: mediar-mcp",
        f"      name: '{NAME}/mcp'",
        "      config:",
        "        serverName: mediar",
        "        transport: stdio",
        f"        command: !!js {q(f'({rt}).bin || {json.dumps("mediar")}')}",
        "        args:",
        *[f"          - {q(a)}" for a in args],
        "          - --log-dir",
        f"          - !!js {q(f'({rt}).logs')}",
        # 贾维斯起 MCP 服务时会滤掉环境变量：MEDIAR_HOME 按上面算的传过去（登录状态、记录目录和网页端读的是同一处）
        f"        env: !!js {q(env_js)}",
        f"        toolCallTimeoutMs: {int(timeout_ms)}   # 导出约 10 分钟",
        "        startupTimeoutMs: 60000",
        "    - id: mediar-skills",
        f"      name: '{NAME}/skills'",
        "      config:",
        "        providerName: mediar",
        "        includeDefaultRoots: false",
        "        customSkillDirs:",
        f"          - !!js {q(f'({rt}).skills')}",
        *(["    - id: mediar-ui", f"      name: '{NAME}'", "      config:",
           f"        statePath: !!js {q(f'({rt}).logs + {json.dumps("/state.json")}')}",
           f"        runtime: !!js {q(ui_rt)}"] if ui else []),
        *(["        setup:", f"          command: !!js {q(setup_cmd)}", f"          dir: !!js {q(f'({rt}).logs')}", f"          env: !!js {q(env_js)}"]
          if ui and (mode == "standalone" or is_public_edition) else []),
    ]
    with open(os.path.join(out, "cordis.patch.yml"), "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines) + "\n")
    return {"out": fwd(out), "dist": True, "command": "mediar（运行时里的，贾维斯在装的机器上找）", "args": args + ["--log-dir", "<MEDIAR_HOME>/logs"]}


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(HERE, "build", "urjarvis-mediar"))
    ap.add_argument("--python", default=None, help="跑 mediar-mcp 的 Python（默认就是跑这个脚本的这个）")
    ap.add_argument("--launch", default="auto", help="FilmCraft 桌面版：auto 或可执行文件路径")
    ap.add_argument("--project", default=None)
    ap.add_argument("--save-to", default=None)
    ap.add_argument("--headless", action="store_true", help="不连桌面版，用无头引擎（测试用）")
    ap.add_argument("--log-dir", default=None)
    ap.add_argument("--bridge", default=None, help="连已经开着的桌面版：127.0.0.1:端口（令牌放贾维斯的环境变量 FILMCRAFT_CONTROL_TOKEN）")
    ap.add_argument("--no-ui", action="store_true", help="不带界面卡片（只有配置的接入包）")
    ap.add_argument("--studio-only", action="store_true", help="只带从 0 出片的 Studio 工具，不连编辑器")
    ap.add_argument("--hub", default=None, help="mediar Hub 地址：给了就强制校验订阅（贾维斯里的形态 3），没连账号时在对话里连；不给就是开发模式、全部放行")
    ap.add_argument("--edition", default=None, choices=("cn", "global"), help="按指定发行区（cn 或 global）生成可分发的 WUKON-LIC 云服务插件包")
    ap.add_argument("--mode", default="jarvis", choices=("jarvis", "standalone"), help="产品形态：jarvis（作为贾维斯插件）或 standalone（Mediar 独立客户端）")
    ap.add_argument("--seed-core", default=None, help="内嵌 mediar-core-*.tar.gz 种子包，供首次启动自动解压初始化 core")
    ap.add_argument("--dist", action="store_true", help="可分发版：不写本机路径，用装接入包那台机器上的 mediar 运行时（要给 --hub 或 --edition）")
    ap.add_argument("--editor", default=None, help="用这个目录里的 mediar 编辑器（filmcraft.exe 和 filmcraft-cli.exe 放在一起，比如 CI 构件 mediar-editor-windows 解压的目录）；不给就用 tools/ 里的官方 FilmCraft")
    a = ap.parse_args()
    env = None
    if a.editor:   # mediar-mcp 起桌面版时找和命令行放在一起的那个程序（mediar_mcp.default_app）
        cands = ("mediarcut-cli.exe", "filmcraft-cli.exe") if os.name == "nt" else ("mediarcut-cli", "filmcraft-cli")
        cli = next((os.path.join(os.path.abspath(a.editor), c) for c in cands
                    if os.path.isfile(os.path.join(os.path.abspath(a.editor), c))), None)
        if not cli:
            raise SystemExit(f"{a.editor} 里没有 {' / '.join(cands)}")
        env = {"FILMCRAFT_CLI": fwd(cli)}
    r = build(a.out, a.python, a.launch, a.project, a.save_to, a.headless, a.log_dir, bridge=a.bridge, env=env, ui=not a.no_ui, hub=a.hub,
              studio_only=a.studio_only, mode=a.mode, dist=a.dist, edition=a.edition, seed_core=a.seed_core)
    print(json.dumps(r, ensure_ascii=False, indent=1))
    print(f"\n装进贾维斯桌面版：插件页 → 从本地目录安装 → 选 {r['out']}\n装进别的贾维斯 profile：<贾维斯命令行> plugin --profile <名字> add {r['out']}")


if __name__ == "__main__":
    main()
