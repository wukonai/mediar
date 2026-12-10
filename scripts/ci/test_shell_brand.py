"""mediar 独立版的壳（shell/make_shell.py、shell/brand/brand.js）的离线测试，开发文档 S-1 / S-2。

生成壳接入包，核对：package.json 和补丁的行、内联的标志 SVG 是合法的 XML（多行属性拼接少空格时浏览器里是破图）、
client.js 语法；再在 Node 里用假的 ModuleLoader 装上 client.js，取出它交给 locale.transformText 的换字函数，
逐条核对界面文字换成 mediar 的规则；对话模型走 Hub 时（--hub）第一次打开的说明换成「直接说话、登录 mediar 账号」。
再核对侧边栏底部的账号按钮（开发文档 S-8）：只有独立版的 mediar 接入包占这个位置，画出来是账号名和 Hub 钱包的余额，
点了打开设置里的「mediar 账号」；设置页里有余额这一行。要 Node（不用 dsh、不用浏览器）。

用法：python -X utf8 -I scripts/ci/test_shell_brand.py [--node node]
"""
import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
import xml.dom.minidom

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path[:0] = [ROOT, os.path.join(ROOT, "shell"), os.path.join(ROOT, "integrations", "urjarvis")]
import make_bundle  # noqa: E402
import make_shell  # noqa: E402

# (原文, 命名空间, 应该换成)；命名空间 None 是 locale 包自己的字典
CASES = [
    ("贾维斯", "sidebar", "mediar"),
    ("登录贾维斯", "account", "登录 mediar"),
    ("贾维斯里的 mediar", "plugins", "mediar 里的 mediar"),
    ("「贾维斯」已更新", "updates", "「mediar」已更新"),
    ("URJARVIS 账号", "account", "mediar 账号"),
    ("欢迎使用 DeepSeek Harness", "settings", "欢迎使用 mediar"),
    ("Harness settings", "settings", "mediar settings"),
    ("DSH 本地构建", None, "mediar"),
    ("DSH Local Build", None, "mediar"),
    ("探索未至之境", "conversation", "mediar"),
    ("预览版", "conversation", ""),
    ("Preview", "conversation", ""),
    ("描述你想要构建的内容, / 调用指令, @ 文件或对话", "conversation", "把视频、录音、文案直接拖进来（或贴文字），说出要求，交给 mediar 自动剪辑配动效…"),
    ("发消息或创建任务, / 调用指令, @ 文件或对话", "conversation", "继续提修改要求，或拖入新的视频、录音、文案与图片素材…"),
    ("文件或图片拖动到此处即可添加", "conversation", "松手放入对话区：支持视频、录音、文案与整个素材文件夹"),
    ("图片限制：最多 {count} 张，每张 {size}", "conversation", "视频、录音、文案与文件夹直通本机路径不占流量；图片最多 {count} 张，每张 {size}"),
    ("Describe what you want to build, / commands, @ files or sessions", "conversation", "Drop your videos, voiceovers, scripts, or folders here (or paste text) — tell mediar what you want and let it edit & animate…"),
    ("Drag files or images here to add them", "conversation", "Drop into chat: videos, voiceovers, scripts, or whole footage folders"),
    ("预览版说明", "settings.models", "欢迎使用 mediar"),
    ("探索未至之境", "settings", "探索未至之境"),
    ("深度求索中", "chat", "深度思考中"),
    ("开启后，显示轨迹、本轮代码差异，可选择完整的 Agent 预设切换", "settings", "开启后，显示本轮代码差异，可选择完整的 Agent 预设切换"),
    ("填入各提供商的 API 密钥即可使用其模型。", "settings.models", "填入各提供商的 API 密钥即可使用其模型。"),
    ("当前请求的额度已用尽", "chat", "当前请求的额度已用尽"),   # 不走 Hub 时额度是别的模型服务的，不换
]
# 对话模型走 Hub 时（--hub）网页版的两种失败换成 mediar 的说法：(原文, 命名空间, 换成的话里要有的字)
HUB_CASES = [
    ("请先登录 DeepSeek，并确认请求地址支持账号认证。", "chat", "还没登录 mediar 账号"),
    ("Sign in to DeepSeek and ensure the request destination supports account authentication.", "chat", "not signed in to mediar"),
    ("当前请求的额度已用尽", "chat", "mediar 钱包的余额不够"),
    ("Request quota exhausted.", "chat", "mediar balance is too low"),
]

HARNESS = r"""
const path = process.argv[2]
const cases = JSON.parse(process.argv[3])
let mod = null
globalThis.window = { __ModuleLoader__: { load(m) { mod = m } } }
globalThis.document = { title: 'DSH 本地构建', head: { append() {} }, createElement: () => ({ dataset: {}, remove() {} }) }
require(path)
const React = { createElement: (t, p, ...c) => ({ t, p, c }), useState: v => [v, () => {}], useEffect() {}, useMemo: fn => fn(), useCallback: fn => fn }
const plugin = mod.factory(name => { if (name === 'react') return React; throw new Error('require ' + name) })
let transform = null
const slots = []
const sectionTexts = []
const ctx = {
  effect(fn) { fn() },
  locale: { transformText(fn) { transform = fn; return () => {} } },
  slots: {
    inject(name, fn) { const r = fn(); if (r && typeof r.next === 'function') for (const _ of r) {} return () => {} },
    register(opts, comp) {
      slots.push(opts.name + (opts.id ? ':' + opts.id : ''));
      if (opts.name === 'settings.section' && typeof comp === 'function') {
        const flatten = n => n == null ? '' : Array.isArray(n) ? n.map(flatten).join(' ') : typeof n === 'string' || typeof n === 'number' ? String(n) : typeof n === 'object' ? flatten(n.c) : ''
        sectionTexts.push(flatten(comp({})))
      }
      return () => {}
    },
  },
}
plugin.apply(ctx)
const welcome = 'DeepSeek Harness 目前的 0.2 版本仍处于预览阶段，……'
const welcomeEn = 'DeepSeek Harness 0.2 is still in preview, and many areas …'
const out = {
  id: mod.id, inject: plugin.inject, slots, sectionTexts, title: document.title,
  cases: cases.map(([text, ns]) => transform(text, 'zh-CN', ns === null ? undefined : ns)),
  welcome: transform(welcome, 'zh-CN', 'settings.models'),
  welcomeEn: transform(welcomeEn, 'en', 'settings.models'),
}
console.log(JSON.stringify(out))
"""


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--node", default="node")
    a = ap.parse_args()
    fails = []

    def check(name, ok, detail=""):
        print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f"：{detail}" if detail and not ok else ""))
        if not ok:
            fails.append(name)

    with tempfile.TemporaryDirectory(prefix="mediar-shell-") as tmp:
        out = make_shell.build(os.path.join(tmp, "mediar-shell"))
        pkg = json.load(open(os.path.join(out, "package.json"), encoding="utf-8"))
        check("package.json：包名、网页端模块、补丁", pkg["name"] == make_shell.NAME and pkg["dsh"]["client"]["platform"] == "web"
              and pkg["dsh"]["bundle"]["patch"] == "./cordis.patch.yml" and pkg["exports"]["./client"] == "./client.js")
        patch = open(os.path.join(out, "cordis.patch.yml"), encoding="utf-8").read()
        rows = dict(re.findall(r"^- id: (\S+)\n  disabled: (true|false)$", patch, re.M))
        want = {
            "ui-brand-jarvis": "true",
            "remote-workers": "true",
            "worktree-workers": "true",
            "review-loop": "true",
            "task-intake": "true",
            "design-mode": "true",
            "urjarvis-account": "true",
            "llm-urjarvis": "true",
            "ui-settings-models": "false",
            "deepseek-auth": "false",
            "llm-deepseek": "false",
            "web-search-deepseek": "false",
            "web-deepseek-api": "false",
            "genoffice": "false",
            "browser-use": "false",
            "browser-urjarvis": "false",
        }
        check("补丁：关掉贾维斯的品牌与网关账号以及独立版不需要的派活/议题组件，放开模型设置并保留 Office/浏览器与原生能力", rows == want, json.dumps(rows))
        check("补丁：人设设为 mediar 视频创作智能体、新对话默认用 DeepSeek、本包自己插一行",
              "mediar 视频创作智能体" in patch and "provider: deepseek-official" in patch and f"name: '{make_shell.NAME}'" in patch)
        js = open(os.path.join(out, "client.js"), encoding="utf-8").read()
        m = re.search(r"const MARK_SVG = (\".*?\")\n", js)
        svg = json.loads(m.group(1)) if m else ""
        try:
            xml.dom.minidom.parseString(svg)
            svg_ok = svg.startswith("<svg") and "<!--" not in svg
        except Exception as e:  # noqa: BLE001  XML 解析错误的种类很多，都算不合格
            svg_ok, svg = False, f"{e}: {svg[:120]}"
        check("标志 SVG 填进来了、是合法的 XML", svg_ok, svg)
        p = subprocess.run([a.node, "--check", os.path.join(out, "client.js")], capture_output=True, text=True)
        check("client.js 语法", p.returncode == 0, p.stderr[-300:])
        check("设置「用户协议」已移除不必要的复制协议全文按钮", "复制协议全文" not in js)
        check("设置「模型」含贾维斯算力端内登录卡片", "data-mediar-partner-login" in js and "urjarvis-bridge" in js)
        plm = os.path.join(out, "partner_llm.js")
        if os.path.isfile(plm):
            p_llm = subprocess.run([a.node, "--check", plm], capture_output=True, text=True)
            check("partner_llm.js 语法", p_llm.returncode == 0, p_llm.stderr[-300:])
        h = os.path.join(tmp, "harness.cjs")
        with open(h, "w", encoding="utf-8") as f:
            f.write(HARNESS)
        p = subprocess.run([a.node, h, os.path.join(out, "client.js"), json.dumps([c[:2] for c in CASES], ensure_ascii=False)],
                           capture_output=True, text=True, encoding="utf-8")
        if p.returncode != 0:
            check("在 Node 里装上 client.js", False, p.stderr[-500:])
        else:
            r = json.loads(p.stdout)
            check("模块 id 和注入", r["id"] == make_shell.NAME and r["inject"] == ["slots", "locale"])
            want_slots = [
                "conversation.hero.brand.mark",
                "settings.section.icon:mediar-terms",
                "settings.section:mediar-terms",
                "sidebar.brand.mark",
                "sidebar.brand.name",
            ]
            check("占了侧边栏、首页标志、名字及设置「用户协议」插槽", sorted(r["slots"]) == want_slots, r["slots"])
            terms_text = " ".join(r.get("sectionTexts") or [])
            check(
                "设置「用户协议」内嵌中国法律适用协议，含默认安装生效与免责条款",
                "中华人民共和国大陆地区法律" in terms_text and "默认安装" in terms_text and "免责声明" in terms_text and "不会保存" in terms_text,
                terms_text[:200],
            )
            check("页面标题换成 mediar", r["title"] == "mediar", r["title"])
            for (text, ns, want), got in zip(CASES, r["cases"]):
                check(f"换字 {ns}「{text}」→「{want}」", got == want, got)
            check("欢迎说明换成 mediar 自己的话且去掉预览版字样（中文）", r["welcome"].startswith("欢迎使用 mediar") and "预览" not in r["welcome"] and "插件 API" not in r["welcome"], r["welcome"][:80])
            check("欢迎说明换成 mediar 自己的话且去掉预览版字样（英文）", r["welcomeEn"].startswith("Welcome to mediar") and "preview" not in r["welcomeEn"].lower(), r["welcomeEn"][:80])
            check("不走 Hub 时：说明里让创作者先填模型的 key", "API key" in r["welcome"] and "API key" in r["welcomeEn"], r["welcome"][-80:])
        hub_js = os.path.join(tmp, "client_hub.js")
        with open(hub_js, "w", encoding="utf-8") as f:
            f.write(make_shell.brand_client_js(hub_routed=True))
        p = subprocess.run([a.node, h, hub_js, json.dumps([c[:2] for c in HUB_CASES], ensure_ascii=False)], capture_output=True, text=True, encoding="utf-8")
        r = json.loads(p.stdout) if p.returncode == 0 else {"welcome": p.stderr[-300:], "welcomeEn": "", "cases": [""] * len(HUB_CASES)}
        for (text, ns, want), got in zip(HUB_CASES, r["cases"]):
            check(f"走 Hub 时：网页版的失败「{text[:16]}」换成 mediar 的说法", want in got, got)
        check("走 Hub 时：说明里是直接说话、登录 mediar 账号，不提填 key", "登录 mediar 账号" in r["welcome"] and "API key" not in r["welcome"]
              and "sign in to your mediar account" in r["welcomeEn"] and "API key" not in r["welcomeEn"], r["welcome"][-80:])

        # 侧边栏底部的账号按钮（S-8）：只有独立版（--mode standalone，给了 Hub）的接入包占这个位置；形态 3 那里是贾维斯的账号
        flags, outs = {}, {}
        for name, kw in {"独立版": {"hub": "http://127.0.0.1:9", "mode": "standalone"}, "贾维斯插件": {"hub": "http://127.0.0.1:9", "mode": "jarvis"},
                         "不校验订阅": {}}.items():
            b = make_bundle.build(os.path.join(tmp, "bundle-" + str(len(flags))), log_dir=os.path.join(tmp, "logs"), **kw)
            m = re.search(r"const LAUNCHER = (\w+)", open(os.path.join(b["out"], "client.js"), encoding="utf-8").read())
            flags[name] = m.group(1) if m else None
            outs[name] = b["out"]
        check("只有独立版的接入包占侧边栏底部的账号按钮", flags == {"独立版": "true", "贾维斯插件": "false", "不校验订阅": "false"}, json.dumps(flags, ensure_ascii=False))
        wallet = {"available_cny": 19.4638, "total_cny": 19.5938, "held_cny": 0.13}
        cases = [{"launcher": True, "account": None},
                 {"launcher": True, "account": {"connected": False, "enforce": True}},
                 {"launcher": True, "account": {"connected": True, "user": "erin", "entitled": True, "wallet": wallet}},
                 {"launcher": True, "wide": False, "account": {"connected": True, "user": "erin", "entitled": True, "wallet": wallet}},
                 {"settings": "mediar-account", "account": {"connected": True, "enforce": True, "user": "erin", "entitled": True, "plan_name": "独立版月付",
                                                             "wallet": wallet, "account_center": "http://127.0.0.1:9/account"}}]
        p = subprocess.run([a.node, os.path.join(ROOT, "scripts", "ci", "client_card_check.cjs"), os.path.join(outs["独立版"], "client.js")],
                           input=json.dumps(cases, ensure_ascii=False), capture_output=True, text=True, encoding="utf-8")
        if p.returncode != 0:
            check("画侧边栏账号按钮", False, p.stderr[-400:])
        else:
            r = json.loads(p.stdout)
            check("账号按钮：还没读到状态时写「mediar 账号」，点了打开设置里的 mediar 账号", r[0].get("text") == "mediar 账号" and r[0].get("opened") == "mediar-account", json.dumps(r[0], ensure_ascii=False))
            check("账号按钮：没登录时写「登录 mediar 账号」", r[1].get("text") == "登录 mediar 账号", json.dumps(r[1], ensure_ascii=False))
            check("账号按钮：登录了写账号名和可用余额", r[2].get("text") == "erin ¥19.46" and r[2].get("opened") == "mediar-account", json.dumps(r[2], ensure_ascii=False))
            check("账号按钮：窄侧边栏只有标志，余额在无障碍名字里", r[3].get("text") == "" and "余额 ¥19.46" in (r[3].get("aria") or [""])[0], json.dumps(r[3], ensure_ascii=False))
            check("设置页：有余额这一行（可用和正在用的）", "余额 ¥19.46 可用（¥0.13 正在用）" in r[4].get("text", ""), r[4].get("text", "")[:200])
            mcp_txt = r[4].get("text", "")
            mcp_need = ("连接其他 AI 助手", "WorkBuddy", "DuMate", "千问办公", "豆包工作", "Kimi Work", "ChatGPT", "Claude Code", "Antigravity")
            check("设置页：含外部 AI 客户端一键接入卡片（国内 5 + 国外 3 共 8 个客户端）",
                  all(label in mcp_txt for label in mcp_need), mcp_txt[-400:])
        p_form = subprocess.run([a.node, os.path.join(ROOT, "scripts", "ci", "client_card_check.cjs"), os.path.join(outs["独立版"], "client.js")],
                                input=json.dumps([cases[4]], ensure_ascii=False), capture_output=True, text=True, encoding="utf-8",
                                env={**os.environ, "CARD_CHECK_FORM": "1"})
        check("设置页（可写设置表单模式）：ExternalMcpSection 按钮分支无未定义变量崩溃",
              p_form.returncode == 0 and "一键接入" in (json.loads(p_form.stdout)[0].get("text", "") if p_form.returncode == 0 else ""),
              p_form.stderr[-300:])

        # 模型 API 快捷填入、主流原厂直连与合作赞助广告位模块（shell/brand/quick_fill.js）
        qf_js = os.path.join(ROOT, "shell", "brand", "quick_fill.js")
        qf_check = r"""
const fs = require('node:fs')
const vm = require('node:vm')
const code = fs.readFileSync(process.argv[1], 'utf8') + '\nmodule.exports = createModelQuickFill'
const m = { exports: {} }
vm.runInNewContext(code, { module: m, exports: m.exports, URL, atob: s => Buffer.from(s, 'base64').toString('utf8') })
const React = { createElement: (t, p, ...c) => ({ t, p, c }), useState: v => [v, () => {}], useEffect() {}, useMemo: fn => fn(), useCallback: fn => fn, useRef: v => ({ current: v }) }
const qf = m.exports(React, React.createElement)
const mountedSlots = []
qf.mount({
  inject(_deps, cb) {
    cb({
      effect() {},
      remote: { $on: () => () => {} },
      slots: { inject(_n, fn) { fn() }, register(o) { mountedSlots.push(o.name + ':' + o.id) } },
    })
  },
})
const hydrated = qf.mergePresetsWithSponsors([
  { id: 'acme-cloud', shortName: 'Acme 算力云', name: 'Acme 算力云合作网关', baseURL: 'https://api.acme.example.com/v1', models: ['deepseek-chat'] },
])
console.log(JSON.stringify({
  presets: qf.PRESETS.map(p => p.id),
  sponsors: qf.SPONSOR_SLOTS.map(s => s.id),
  hydratedIds: hydrated.map(p => p.id),
  mountedSlots,
  ccUrl: qf.parseClipboardPayload('ccswitch://v1/import?name=MyHub&endpoint=https://example.com&apiKey=sk-test1234567890&model=deepseek-chat'),
  envBlock: qf.parseClipboardPayload('OPENAI_BASE_URL=https://api.deepseek.com/v1\nOPENAI_API_KEY=sk-ds123456789012345'),
  normOpenai: qf.normalizeBaseUrl('https://my-relay.example.com/', 'openai-completions'),
  normAnth: qf.normalizeBaseUrl('https://my-relay.example.com/v1/messages', 'anthropic-messages'),
}))
"""
        p = subprocess.run([a.node, "-e", qf_check, qf_js], capture_output=True, text=True, encoding="utf-8")
        if p.returncode != 0:
            check("快捷填入模块语法与挂载", False, p.stderr[-400:])
        else:
            qr = json.loads(p.stdout)
            removed_relays = {"siliconflow", "openrouter", "aihubmix", "dmxapi", "xai"}
            check("快捷填入：挂载到 settings.models.footer 插槽", qr["mountedSlots"] == ["settings.models.footer:mediar-model-quick-fill"], str(qr["mountedSlots"]))
            check("快捷填入：仅保留 9 家国内外主流官方直连 + 自定义接口，移除第三方聚合中转",
                  len(qr["presets"]) == 10 and "deepseek-official" in qr["presets"] and "dashscope" in qr["presets"]
                  and "custom-relay" in qr["presets"] and not (removed_relays & set(qr["presets"])),
                  str(qr["presets"]))
            check("快捷填入：预留 4 个合作赞助/广告席位，并支持云端动态填充真实赞助商",
                  len(qr["sponsors"]) == 4 and "sponsor-acme-cloud" in qr["hydratedIds"] and "sponsor-slot-2" in qr["hydratedIds"],
                  str(qr["hydratedIds"]))
            check("快捷填入：支持 ccswitch:// 链接解析与自动补全 /v1", qr["ccUrl"]["apiKey"] == "sk-test1234567890" and qr["normOpenai"] == "https://my-relay.example.com/v1" and qr["normAnth"] == "https://my-relay.example.com", json.dumps(qr, ensure_ascii=False))
            check("快捷填入：支持 .env 多行配置自动提取地址与密钥", qr["envBlock"]["baseURL"] == "https://api.deepseek.com/v1" and qr["envBlock"]["apiKey"] == "sk-ds123456789012345", json.dumps(qr["envBlock"], ensure_ascii=False))
        qf_src = open(qf_js, encoding="utf-8").read()
        check("快捷填入：含本地隐私保障说明（密钥仅存本机不上传互联网）", "本地隐私保障" in qf_src and "不会上传到互联网" in qf_src)

        # 配音和数字人：应用内卡片（providers inline）绝不打开外部浏览器 + 回环 JSON 接口 CORS 与本地持久化校验
        from studio import provider_page as PP, setup as SETUP
        opened_urls = []
        with tempfile.TemporaryDirectory(prefix="mediar-inline-media-") as mtd:
            os.environ["MEDIAR_HOME"] = os.path.join(mtd, "home")
            direct_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            p_srv = PP.ProviderPage(ttl_s=600).start()
            try:
                req_get = urllib.request.Request(p_srv.url + "?format=json", headers={"Accept": "application/json", "Origin": "dsh-app://app"})
                with direct_opener.open(req_get, timeout=5) as resp:
                    gdoc = json.loads(resp.read().decode("utf-8"))
                    cors_allow = resp.headers.get("Access-Control-Allow-Origin")
                check("配音数字人回环接口：允许 dsh-app://app 跨域读取表单并带 form_token", gdoc.get("ok") and bool(gdoc.get("form_token")) and cors_allow == "dsh-app://app", gdoc)

                bad_req = urllib.request.Request(p_srv.url + "?format=json", headers={"Accept": "application/json", "Origin": "https://evil.example"})
                bad_code = 0
                try:
                    direct_opener.open(bad_req, timeout=5)
                except urllib.error.HTTPError as he:
                    bad_code = he.code
                check("配音数字人回环接口：拒绝外部网页 Origin 返回 403", bad_code == 403, bad_code)

                cancel_req = urllib.request.Request(
                    p_srv.url,
                    data=json.dumps({"form_token": gdoc["form_token"], "action": "cancel"}).encode("utf-8"),
                    headers={"Content-Type": "application/json", "Origin": "dsh-app://app"},
                    method="POST",
                )
                with direct_opener.open(cancel_req, timeout=5) as resp:
                    cdoc = json.loads(resp.read().decode("utf-8"))
                st_wait, _ = p_srv.wait()
                check("配音数字人回环接口：应用内卡片取消可正常结束等待状态", cdoc.get("cancelled") is True and st_wait == "cancelled", (cdoc, st_wait))
            finally:
                p_srv.close()

            orig_run = PP.run
            PP.run = lambda upd, opener=None, ttl_s=None: (opened_urls.append(opener), upd(state="done", providers=PP.summary()))[1]
            try:
                SETUP.run("providers", ["inline"], dir=mtd, job_id="in1", open_browser=lambda u: opened_urls.append(u))
            finally:
                PP.run = orig_run
                os.environ.pop("MEDIAR_HOME", None)
        check("setup providers inline：绝不向 open_browser 传外部浏览器打开回调", opened_urls == [None], opened_urls)
    client_src = open(os.path.join(make_shell.ROOT, "integrations", "urjarvis", "client", "client.js"), encoding="utf-8").read()
    check(
        "引导页与设置页均走应用内 license inline 安全通道，不再弹出外部浏览器填写授权信息",
        "data-mediar-lic-code" in client_src and "request('license', ['inline'])" in client_src and "request('license')" not in client_src,
    )
    entitled_branch = client_src.split("if (entitled) {", 1)[1].split("return h('div', { className: 'mhp-deck', 'data-mediar-hero-promo': 'banner' }", 1)[0]
    check(
        "激活授权后首页 Hero 不再展示四张自推功能卡片，按大模型连通状态分 need-llm / ready 两态并带预留广告位",
        "mhp-grid" not in entitled_branch
        and "'need-llm'" in entitled_branch
        and "'ready'" in entitled_branch
        and "HomeReservedAdSlot" in entitled_branch
        and "data-mediar-starter-chip" in entitled_branch,
    )
    check(
        "ExternalMcpSection 使用 setupPath('setup.json') 读取本机客户端探测状态",
        "setupPath('setup.json')" in client_src and "setupPath()" not in client_src,
    )
    p_cli_js = subprocess.run([a.node, "--check", os.path.join(make_shell.ROOT, "integrations", "urjarvis", "client", "client.js")], capture_output=True, text=True)
    check("integrations/urjarvis/client/client.js 语法", p_cli_js.returncode == 0, p_cli_js.stderr[-300:])
    if fails:
        sys.exit(f"{len(fails)} 项没过")
    print("全部通过")


if __name__ == "__main__":
    main()
