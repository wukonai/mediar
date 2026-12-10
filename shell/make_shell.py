"""mediar 独立版（形态 1）的壳：贾维斯的界面 + mediar 品牌 + mediar 接入包，装成贾维斯的一个 profile（开发文档 S-1）。

和形态 3（贾维斯里装 mediar 插件）是同一个 agent、同一套 mediar 工具和卡片，区别只在壳：
  贾维斯底座的 web 模板 → 贾维斯 bundle（urjarvis 固定提交，只读）→ 壳接入包 @mediar/urjarvis-mediar-shell（本脚本生成）→ mediar 接入包
壳接入包做三件事：
  1. 品牌：关掉贾维斯的品牌插件，由 shell/brand/brand.js 占同样的位置（界面里的产品名、标志、首页标语换成 mediar）；
  2. 账号和模型：贾维斯的账号插件登录的是贾维斯网关，关掉；mediar 的账号在 Hub（决策记录 #71）。
     给了 --hub：加 mediar 的模型路由（shell/llm/llm.js，开发文档 S-3），对话走 Hub 的 /v1/messages、扣 Hub 钱包，
     用三种形态共用的登录（MEDIAR_HOME/auth/session.json），没登录时起浏览器确认登录；新对话默认用它。
     没给 --hub：没有 mediar 的模型，放开贾维斯自己的「模型」设置页，创作者填自己的模型 key。
     两种情况下贾维斯的「模型」设置页都开着（也能自带 key）；mediar 收费工具的订阅照形态 3 的做法在对话里连（mediar_account）；
  3. 关掉剪视频用不上的：贾维斯的 Office 引擎（GenOffice）和浏览器工具。
mediar 接入包按形态 1 生成（--mode standalone：收费工具认独立版的套餐）。

用法：
  python3 -X utf8 -I shell/make_shell.py build [--out shell/build/mediar-shell]
  python3 -X utf8 -I shell/make_shell.py profile --urjarvis-cmd "<贾维斯命令行>" --jarvis-bundle <urjarvis>/packages/jarvis/bundle \\
          [--hub <Hub 地址>] [--project <工程> --save-to <另存>] [--editor <mediar 编辑器目录>] [--profile mediar]
  装好以后：<贾维斯命令行> --profile mediar   （网页版；桌面版的品牌补丁是 S-5）
"""
import argparse
import base64
import json
import os
import re
import shlex
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "integrations", "urjarvis"))
import make_bundle  # noqa: E402

NAME = "@mediar/urjarvis-mediar-shell"
VERSION = "0.1.0"
PROFILE = "mediar"

PATCH = f"""# mediar 独立版的壳（shell/make_shell.py 生成，不要手改）：叠在贾维斯 bundle 后面，按 id 改它的行。

# ── 品牌与人设：贾维斯的品牌插件关掉，由本包的网页端模块（shell/brand/brand.js）占同样的位置 ───────
- id: ui-brand-jarvis
  disabled: true

- id: system-prompt
  config:
    includeHarnessIdentity: false
    personaPrefix: >-
      你是 mediar 视频创作智能体（AI Video Creation Studio），专注于口播与知识视频创作、参考片拆解、分镜编排、时间线精剪、字幕动效、高点击封面与多平台发布包生成。当前所选模型为 `{{{{model}}}}`。当用户询问你的身份时，请说明你是 mediar 视频创作智能体，不要猜测模型别名背后的上游供应商。

# ── 精简侧边栏：关闭独立视频工作台不需要的编码评审、议题与多电脑派活组件 ─────────────────────────
- id: remote-workers
  disabled: true
- id: worktree-workers
  disabled: true
- id: review-loop
  disabled: true
- id: task-intake
  disabled: true
- id: design-mode
  disabled: true

# ── 账号和模型 ─────────────────────────────────────────────────────────────────────
# 贾维斯的账号插件登录的是贾维斯网关；mediar 的账号在 Hub 或自有授权中心。关掉贾维斯的账号和模型路由，
# 放开「模型」设置页与自带 API Key 凭据解析（deepseek-auth），同时完整保留 Office（GenOffice）与本地浏览器能力，
# 让未登录 mediar 云服务的用户也能填入自带 API Key 正常使用通用智能体能力。
- id: urjarvis-account
  disabled: true
- id: llm-urjarvis
  disabled: true
- id: ui-settings-models
  disabled: false
- id: deepseek-auth
  disabled: false
- id: llm-deepseek
  disabled: false
- id: web-search-deepseek
  disabled: false
- id: web-deepseek-api
  disabled: false
- id: genoffice
  disabled: false
- id: browser-use
  disabled: false
- id: browser-urjarvis
  disabled: false
__DEFAULT_MODEL__

# ── 本包自己当一个插件：网页端模块经以包名为名的这一行加载 ──────────────────────────────────
- insert:
    - id: mediar-shell-brand
      name: '{NAME}'
__LLM_ROW__"""

DEFAULT_MODEL_OWN_KEY = """# 没有 mediar 的模型路由（生成时没给 Hub）：新对话默认用 DeepSeek，创作者在「设置 → 模型」里填 key。
- id: agent-default-model
  config:
    provider: deepseek-official
    model: deepseek-flash
"""

DEFAULT_MODEL_HUB = """# 新对话默认用 mediar 的模型路由；模型 ID 是 Hub 目录里的默认模型，读到 Hub 的目录以后换成它的默认模型。
- id: agent-default-model
  config:
    provider: mediar
    model: __HUB_MODEL__
"""
HUB_DEFAULT_MODEL = "deepseek-chat"   # Hub 默认目录（hub/db.py DEFAULT_MODELS）里的默认模型


def yq(v):
    return json.dumps(v, ensure_ascii=False)


def llm_row(hub, login_command, mediar_home=None):
    lines = [
        "    # mediar 的模型路由（shell/llm/llm.js）：对话走 Hub 的 /v1/messages，扣 Hub 钱包",
        "    - id: llm-mediar",
        f"      name: '{NAME}/llm'",
        "      config:",
        f"        hub: {yq(hub)}",
    ]
    if mediar_home:
        lines.append(f"        mediarHome: {yq(mediar_home)}")
    lines.append("        loginCommand:")
    lines += [f"          - {yq(x)}" for x in login_command]
    return "\n".join(lines)


PARTNER_LLM_SRC = os.path.join(HERE, "llm", "partner_llm.js")


def partner_llm_row(mediar_home=None):
    lines = [
        "    # 贾维斯算力网关连接器（shell/llm/partner_llm.js）：须先显式登录算力账号方可消费其余额",
        "    - id: llm-partner",
        f"      name: '{NAME}/partner-llm'",
    ]
    if mediar_home:
        lines += ["      config:", f"        mediarHome: {yq(mediar_home)}"]
    return "\n".join(lines) + "\n"


# llm.js 直接按包名引用贾维斯的模块：链接装进来的插件声明成 peer 的包，贾维斯按 profile 里的那一份解析（和贾维斯用的同一份）
LLM_PEERS = ("@deepseek-ai/dsh-llm", "@deepseek-ai/dsh-llm-deepseek", "@deepseek-ai/schemastery")


def login_command(hub, python=None):
    return [make_bundle.fwd(python or sys.executable), "-X", "utf8", "-I", make_bundle.fwd(os.path.join(ROOT, "scripts", "mediar.py")),
            "auth", "login", "--hub", hub, "--mode", "standalone", "--client-name", "mediar 独立版"]


def _skin_assets_data_uris():
    assets_dir = os.path.join(HERE, "skin", "assets")
    out = {}
    for key, fname in (
        ("director", "showreel-director.webp"),
        ("teal", "showreel-teal.webp"),
        ("ivory", "showreel-ivory.webp"),
        ("gold", "showreel-gold.webp"),
        ("cover", "showreel-cover.webp"),
        ("timeline", "showreel-timeline.webp"),
    ):
        p = os.path.join(assets_dir, fname)
        if os.path.isfile(p):
            with open(p, "rb") as f:
                out[key] = "data:image/webp;base64," + base64.b64encode(f.read()).decode("ascii")
    return out


def brand_client_js(hub_routed=False):
    """壳的网页端模块（brand/brand.js + brand/quick_fill.js + skin/skin.js）：填上标志 SVG、电影暗室皮肤与视觉图、
    模型 API 快捷填入面板与用户协议文本；hub_routed 时第一次打开的说明写「直接说话、登录 mediar 账号」。"""
    js = open(os.path.join(HERE, "brand", "brand.js"), encoding="utf-8").read()
    qf = open(os.path.join(HERE, "brand", "quick_fill.js"), encoding="utf-8").read()
    skin_js_path = os.path.join(HERE, "skin", "skin.js")
    skin_css_path = os.path.join(HERE, "skin", "skin.css")
    skin_js = open(skin_js_path, encoding="utf-8").read() if os.path.isfile(skin_js_path) else ""
    skin_css = open(skin_css_path, encoding="utf-8").read() if os.path.isfile(skin_css_path) else ""
    skin_assets = _skin_assets_data_uris()
    svg = open(os.path.join(ROOT, "editor", "brand", "mediar-mark.svg"), encoding="utf-8").read()
    svg = re.sub(r"\s+", " ", re.sub(r"<!--.*?-->", "", svg, flags=re.S)).replace("> <", "><").strip()
    ua_path = os.path.join(ROOT, "packaging", "licenses", "USER_AGREEMENT_ZH.txt")
    ua = open(ua_path, encoding="utf-8").read().strip() if os.path.isfile(ua_path) else ""
    js = js.replace("/*__MEDIAR_SKIN_JS__*/", skin_js, 1)
    js = js.replace("'' /*__MEDIAR_SKIN_CSS__*/", json.dumps(skin_css, ensure_ascii=False), 1)
    js = js.replace("{} /*__MEDIAR_SKIN_ASSETS__*/", json.dumps(skin_assets, ensure_ascii=False), 1)
    js = js.replace("/*__MEDIAR_QUICK_FILL__*/", qf, 1)
    js = js.replace("'' /*__MEDIAR_USER_AGREEMENT__*/", json.dumps(ua, ensure_ascii=False), 1)
    js = js.replace("'' /*__MEDIAR_MARK_SVG__*/", json.dumps(svg, ensure_ascii=False), 1)
    return js.replace("false /*__MEDIAR_HUB_ROUTED__*/", "true" if hub_routed else "false", 1)


def build(out, hub=None, python=None, mediar_home=None, default_model=None):
    """生成壳接入包。给了 hub 就带上 mediar 的模型路由；default_model 是新对话
    默认用的 Hub 模型 ID（不给用 Hub 默认目录里的默认模型）。返回包目录。"""
    os.makedirs(out, exist_ok=True)
    has_partner_llm = os.path.isfile(PARTNER_LLM_SRC)
    exports = {".": "./index.js", "./client": "./client.js", "./package.json": "./package.json", "./locale/*.json": "./locale/*.json"}
    if hub:
        hub = hub.rstrip("/")
        exports["./llm"] = "./llm.js"
    if has_partner_llm:
        exports["./partner-llm"] = "./partner_llm.js"
    pkg = {
        "name": NAME, "version": VERSION, "private": True, "license": "UNLICENSED", "type": "module",
        "description": "mediar 独立版的壳：贾维斯界面换成 mediar 品牌，保留贾维斯 Office/浏览器与原生能力，放开自定义模型 API",
        "engines": {"dsh": make_bundle.URJARVIS_RANGE},
        "main": "index.js", "exports": exports,
        "dsh": {"bundle": {"patch": "./cordis.patch.yml"}, "client": {"platform": "web"}},
    }
    icon_src = os.path.join(ROOT, "integrations", "urjarvis", "icon.svg")
    if not os.path.isfile(icon_src):
        icon_src = os.path.join(ROOT, "editor", "brand", "mediar-mark.svg")
    if os.path.isfile(icon_src):
        with open(icon_src, "rb") as src, open(os.path.join(out, "icon.svg"), "wb") as dst:
            dst.write(src.read())
        pkg["icon"] = "./icon.svg"
        exports["./icon"] = "./icon.svg"
    loc_dir = os.path.join(out, "locale")
    os.makedirs(loc_dir, exist_ok=True)
    for lang, data in {
        "zh": {"meta": {"title": "mediar 界面壳", "description": "为 mediar 独立版提供品牌标识、界面文案与模型路由。"}},
        "en": {"meta": {"title": "mediar Shell", "description": "Provides mediar branding, UI copy, and model routing for the standalone edition."}},
    }.items():
        with open(os.path.join(loc_dir, f"{lang}.json"), "w", encoding="utf-8", newline="\n") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.write("\n")
    pkg["files"] = (
        ["locale/*.json"]
        + (["icon.svg"] if "icon" in pkg else [])
        + ["cordis.patch.yml", "index.js", "client.js"]
        + (["llm.js"] if hub else [])
        + (["partner_llm.js"] if has_partner_llm else [])
    )
    if hub or has_partner_llm:   # optional：pnpm 不去仓库装它们，用 profile 里贾维斯自己的
        pkg["peerDependencies"] = {n: "*" for n in LLM_PEERS}
        pkg["peerDependenciesMeta"] = {n: {"optional": True} for n in LLM_PEERS}
    with open(os.path.join(out, "package.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump(pkg, f, ensure_ascii=False, indent=2)
        f.write("\n")
    with open(os.path.join(out, "client.js"), "w", encoding="utf-8", newline="\n") as f:
        f.write(brand_client_js(hub_routed=bool(hub)))
    with open(os.path.join(out, "index.js"), "w", encoding="utf-8", newline="\n") as f:
        f.write("/** mediar 壳的 Host 一半：什么都不做，品牌全在网页端模块 client.js 里。 */\nexport function apply() {}\n")
    hub_model = DEFAULT_MODEL_HUB.replace("__HUB_MODEL__", yq(default_model or HUB_DEFAULT_MODEL))
    patch = PATCH.replace("__DEFAULT_MODEL__", hub_model if hub else DEFAULT_MODEL_OWN_KEY)
    extra_rows = []
    if hub:
        extra_rows.append(llm_row(hub, login_command(hub, python), mediar_home))
    if has_partner_llm:
        extra_rows.append(partner_llm_row(mediar_home))
    patch = patch.replace("__LLM_ROW__", "\n".join(extra_rows))
    llm_path = os.path.join(out, "llm.js")
    if hub:
        shutil.copyfile(os.path.join(HERE, "llm", "llm.js"), llm_path)
    elif os.path.exists(llm_path):
        os.remove(llm_path)
    partner_llm_path = os.path.join(out, "partner_llm.js")
    if has_partner_llm:
        shutil.copyfile(PARTNER_LLM_SRC, partner_llm_path)
    elif os.path.exists(partner_llm_path):
        os.remove(partner_llm_path)
    with open(os.path.join(out, "cordis.patch.yml"), "w", encoding="utf-8", newline="\n") as f:
        f.write(patch)
    return out


def build_plugins(out, mediar_kwargs=None):
    """生成形态 1 要装的两个接入包：壳（<out>/mediar-shell）和独立版的 mediar 接入包（<out>/urjarvis-mediar）。
    mediar_kwargs 给 make_bundle.build（另认 default_model、python）。返回 (壳目录, make_bundle 的结果)。
    网页版由 install() 装进贾维斯 profile；桌面壳（S-5）从它自己的插件页装。"""
    kw = dict(mediar_kwargs or {})
    shell_dir = build(os.path.join(out, "mediar-shell"), hub=kw.get("hub"), python=kw.get("python"),
                      default_model=kw.pop("default_model", None))
    kw.setdefault("mode", "standalone")   # 不给 hub 时 mode 只影响插件页上的说明（不提贾维斯）
    mediar = make_bundle.build(os.path.join(out, "urjarvis-mediar"), python=kw.pop("python", sys.executable), **kw)
    return shell_dir, mediar


def install(urjarvis, jarvis_bundle, out, profile=PROFILE, env=None, cwd=None, mediar_kwargs=None, log=None, base="web"):
    """建贾维斯 profile（从贾维斯的 base 默认 profile 起：web 是网页版，headless 给测试一句话跑完）并按顺序装上
    贾维斯 bundle、壳接入包、mediar 接入包。返回 {ok, steps: {步骤: 退出码}, shell: 壳目录, mediar: make_bundle 的结果}。"""
    env = env or dict(os.environ)
    cwd = cwd or os.getcwd()
    steps = {}

    def run(name, args):
        p = subprocess.run([*urjarvis, *args], env=env, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=900)
        if log:
            with open(os.path.join(log, f"{len(steps) + 1}_{name}.txt"), "w", encoding="utf-8", newline="\n") as f:
                f.write(f"$ {' '.join(args)}\n退出码 {p.returncode}\n--- stdout\n{p.stdout}\n--- stderr\n{p.stderr}\n")
        steps[name] = p.returncode
        return p.returncode == 0

    shell_dir, mediar = build_plugins(out, mediar_kwargs)
    ok = run("init", ["--profile", profile, "--from-default-profile", base, "--dump-config"])
    ok = ok and run("add_jarvis", ["plugin", "--profile", profile, "add", "link:" + os.path.abspath(jarvis_bundle)])
    ok = ok and run("add_shell", ["plugin", "--profile", profile, "add", shell_dir])
    ok = ok and run("add_mediar", ["plugin", "--profile", profile, "add", mediar["out"]])
    return {"ok": ok, "steps": steps, "shell": shell_dir, "mediar": mediar}


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build", help="只生成壳接入包")
    b.add_argument("--out", default=os.path.join(HERE, "build", "mediar-shell"))
    b.add_argument("--hub", default=None, help="带上 mediar 的模型路由，对话走这个 Hub")
    b.add_argument("--default-model", default=None, help="新对话默认用的 Hub 模型 ID（不给用 deepseek-chat）")
    p = sub.add_parser("profile", help="建贾维斯 profile 并装上贾维斯 bundle、壳、mediar 接入包")
    p.add_argument("--urjarvis-cmd", required=True, help="起贾维斯的命令，比如 \"node <urjarvis>/apps/cli/lib/bin.js\"")
    p.add_argument("--jarvis-bundle", required=True, help="贾维斯 bundle 的目录（urjarvis 的 packages/jarvis/bundle）")
    p.add_argument("--out", default=os.path.join(HERE, "build"))
    p.add_argument("--profile", default=PROFILE)
    p.add_argument("--hub", default=None, help="mediar Hub 地址：给了就校验订阅（形态 1 的套餐），对话模型也走它、扣 Hub 钱包")
    p.add_argument("--default-model", default=None, help="给了 --hub 时：新对话默认用的 Hub 模型 ID（不给用 deepseek-chat）")
    p.add_argument("--project", default=None, help="无头编辑器打开的工程（不给就连 FilmCraft 桌面版，--launch auto）")
    p.add_argument("--save-to", default=None)
    p.add_argument("--studio-only", action="store_true", help="只要从 0 出片的 Studio 工具")
    p.add_argument("--editor", default=None, help="用这个目录里的 mediar 编辑器（filmcraft 和 filmcraft-cli 放在一起）；不给就用 tools/ 里的官方 FilmCraft")
    a = ap.parse_args()
    if a.cmd == "build":
        print(build(os.path.abspath(a.out), hub=a.hub, default_model=a.default_model))
        return 0
    urjarvis = [os.path.abspath(x) if os.path.exists(x) else x for x in shlex.split(a.urjarvis_cmd)]
    kw = {"hub": a.hub, "studio_only": a.studio_only, "default_model": a.default_model}
    if a.editor:   # 同 make_bundle.py --editor：mediar-mcp 起桌面版时找和命令行放在一起的那个程序
        cli = os.path.join(os.path.abspath(a.editor), "filmcraft-cli.exe" if os.name == "nt" else "filmcraft-cli")
        if not os.path.isfile(cli):
            raise SystemExit(f"{a.editor} 里没有 {os.path.basename(cli)}")
        kw["env"] = {"FILMCRAFT_CLI": make_bundle.fwd(cli)}
    if a.project:
        kw |= {"headless": True, "project": os.path.abspath(a.project), "save_to": os.path.abspath(a.save_to) if a.save_to else None}
    res = install(urjarvis, a.jarvis_bundle, os.path.abspath(a.out), a.profile, mediar_kwargs=kw)
    print(json.dumps(res, ensure_ascii=False, indent=1))
    if res["ok"]:
        print(f"装好了：{a.urjarvis_cmd} --profile {a.profile}")
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
