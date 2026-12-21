// 不开浏览器、不要 React，把 integrations/urjarvis/client/client.js 里 mediar 工具的卡片「画」成一棵树，读出上面的字和链接。
// 用法：node scripts/ci/client_card_check.cjs [client.js]  < cases.json  > cards.json
// cases.json 是数组，每项 {tool, text, isError, args}：text 是 MCP 工具结果原文（贾维斯界面里卡片拿到的就是它）；
// 或者 {settings: "mediar-account", account: <account.json 的内容，null 是还没有>}：画设置里的「mediar 账号」一页；
//   设置页的结果里 actions 是带 data-mediar-action 的按钮，c.click 列出的会被按一下（写进设置表单的在 requests）；
// 或者 {launcher: true, account, wide}：画侧边栏底部的账号按钮（形态 1，S-8；没生成过的 client.js 模板按独立版装）。
// 或者 {pane: "<右栏页的 key>", queue: [...]}：画右栏的一页（S-9 的「mediar 工具」），带 data-mediar-action 的按钮按一下；
// queue 是依次给 useState 的值（不给时同设置页：[account, 错]），设置页也认 queue。
// 或者 {onboarding: "<引导一步的 id>", queue, explicit}：画首次启动引导的一步（要 CARD_CHECK_FORM=1，引导只在有设置表单时挂），
// 带 data-mediar-onboarding-action 的按钮记下来，c.click 里列的按一下。
// 右栏页和引导一步的结果里：reserved 是灰着的预留按钮（data-mediar-reserved），requests 是往设置表单里写的（setupRequest 等）。
// 右栏页的 c.videoPicker 给了时（字符串或 null）假装在桌面壳里：页面上有 __MEDIAR_VIDEO_PICKER__，pick() 返回它，结果的 picks 是按了几次。
// c.dshFilePicker 给了时页面上有 __DSH_FILE_PICKER__（新版桌面壳自带），pick(options) 返回 [它]（给的选项在结果的 fileOptions），picks 同样计数。
// 输出同样长度的数组，每项 {text: 卡片上所有的字, links: [{href, target, rel, data}], sent: [按卡片上的按钮替创作者发的话]}
// （带 data-mediar-install 的按钮会被按一下；需求访谈的选项按钮（data-mediar-interview-option）按 c.click 里列的键按一下，
// 结果的 options 是画出来的选项键；c.noInput 为真时不给卡片 inputActions，看没有输入框时画不画按钮）。jarvis_account_e2e.py 用它核对
// 「连接账号」卡片上有网址按钮和验证码、收费工具被拒时写的是该怎么办；three_forms_e2e.py 用它核对设置页。
'use strict'
const fs = require('fs')
const path = require('path')
const vm = require('vm')

const file = process.argv[2] || path.join(__dirname, '..', '..', 'integrations', 'urjarvis', 'client', 'client.js')
const src = fs.readFileSync(file, 'utf8').replace('false /*__MEDIAR_LAUNCHER__*/', 'true')

// 假 React：createElement 只记下树，useState 给初值（卡片按「收起详情」的样子画）；画设置页时前两次 useState
// 依次给 stateQueue 里的值（轮询读到的文件内容、读文件的错）
let stateQueue = []
const React = {
  createElement: (type, props, ...children) => ({ type, props: props || {}, children }),
  useState: v => [stateQueue.length ? stateQueue.shift() : typeof v === 'function' ? v() : v, () => {}],
  useEffect: () => {}, useRef: v => ({ current: v }), useMemo: f => f(), useCallback: f => f,
}
let mod = null
const sandbox = { window: { __ModuleLoader__: { load: m => { mod = m } }, open: () => {} }, console, setTimeout, clearTimeout, setInterval, clearInterval, fetch: () => Promise.reject(new Error('no fetch')) }
vm.runInNewContext(src, sandbox, { filename: file })
if (!mod) throw new Error('client.js 没有调 __ModuleLoader__.load')
const plugin = mod.factory(name => { if (name === 'react') return React; throw new Error('client.js 要了 ' + name) })
const views = {}
const sections = {}
const panes = {}
const onboarding = {}
let launcher = null
let formSets = []   // 假设置表单收到的 set(key, value)：value 是 JSON 的解开
const ctx = {
  slots: { inject: (_n, f) => f(), register: (o, comp) => {
    if (o.name === 'tool.call.toolview') views[o.key] = comp
    if (o.name === 'settings.section') sections[o.id] = { comp, label: typeof o.label === 'function' ? o.label() : o.label }
    if (o.name === 'settings.launcher') launcher = comp
    if (o.name === 'sidebar.right.pane.tab') panes[o.key] = { comp, inject: o.inject }
    if (o.name === 'settings.onboarding') onboarding[o.id] = comp
    return () => {}
  } },
  effect: f => f(), sessions: { scope: () => null }, sidebarRight: { openTab: () => {} },
  sidebarRightTabs: { register: () => () => {} },
  // 可选服务（configForms 等）一律当没有：首次启动引导（S-6）不挂，网页里走一遍见 shell_web_onboarding.py。
  // 环境变量 CARD_CHECK_FORM=1 时给一个假的设置表单（能写，写了只记下来）：画「配音和数字人」的「修改」按钮（S-9）、
  // 右栏和引导里扩展的「装」按钮、引导的各步用
  inject: (deps, cb) => {
    if (process.env.CARD_CHECK_FORM === '1' && deps.includes('configForms')) {
      const form = { getSnapshot: () => ({ status: 'ready', value: {}, writable: true }), subscribe: () => () => {},
        set: async (k, v) => { let x = v; try { x = JSON.parse(v) } catch (e) { /* 不是 JSON 就原样记 */ } formSets.push({ key: k, value: x }); return true } }
      cb({ ...ctx, configForms: { get: () => form }, effect: f => { f() } })
    }
    return () => {}
  },
  get: () => undefined,
}
plugin.apply(ctx)

function render(node, out) {
  if (node == null || node === false || node === true) return
  if (Array.isArray(node)) { for (const n of node) render(n, out); return }
  if (typeof node === 'string' || typeof node === 'number') { out.text.push(String(node)); return }
  if (typeof node.type === 'function') { render(node.type({ ...node.props, children: node.children }), out); return }
  if (node.type === 'button' && node.props['data-mediar-launcher']) {
    out.buttons.push({ aria: node.props['aria-label'], onClick: node.props.onClick })
  }
  if (node.type === 'button' && node.props['data-mediar-action']) {
    out.buttons.push({ action: node.props['data-mediar-action'], disabled: !!node.props.disabled, onClick: node.props.onClick })
  }
  if (node.type === 'button' && node.props['data-mediar-provider-edit']) {
    out.buttons.push({ edit: true, disabled: !!node.props.disabled })
  }
  if (node.type === 'button' && node.props['data-mediar-reserved']) {
    out.buttons.push({ reserved: node.props['data-mediar-reserved'], disabled: !!node.props.disabled })
  }
  if (node.type === 'button' && node.props['data-mediar-onboarding-action']) {
    out.buttons.push({ step: node.props['data-mediar-onboarding-action'], disabled: !!node.props.disabled, onClick: node.props.onClick })
  }
  if (node.type === 'button' && node.props['data-mediar-interview-option']) {
    out.buttons.push({ option: node.props['data-mediar-interview-option'], disabled: !!node.props.disabled, onClick: node.props.onClick })
  }
  if (node.type === 'button' && node.props['data-mediar-install']) {
    out.buttons.push({ install: node.props['data-mediar-install'], onClick: node.props.onClick })
  }
  if (node.type === 'a') {
    const data = Object.fromEntries(Object.entries(node.props).filter(([k]) => k.startsWith('data-')))
    out.links.push({ href: node.props.href, target: node.props.target, rel: node.props.rel, data })
  }
  render(node.children, out)
}

const cases = JSON.parse(fs.readFileSync(0, 'utf8'))
const result = cases.map(c => {
  formSets = []
  if (c.onboarding) {
    const comp = onboarding[c.onboarding]
    if (!comp) return { error: '引导里没有 ' + c.onboarding + ' 这一步（要 CARD_CHECK_FORM=1）' }
    stateQueue = c.queue ? c.queue.slice() : []
    const out = { text: [], links: [], buttons: [] }
    let completed = 0
    render(comp({ complete: () => { completed++ }, explicit: !!c.explicit }), out)
    stateQueue = []
    const btns = out.buttons.filter(b => b.step)
    for (const b of btns) if ((c.click || []).includes(b.step) && !b.disabled && b.onClick) b.onClick()
    return { text: out.text.join(' '), steps: btns.map(b => ({ id: b.step, disabled: b.disabled })), completed, requests: formSets.slice() }
  }
  if (c.launcher) {
    if (!launcher) return { error: '没有登记侧边栏账号按钮（settings.launcher）' }
    stateQueue = [c.account ?? null, c.account ? null : 'empty']
    const out = { text: [], links: [], buttons: [] }
    render(launcher({ wide: c.wide !== false, settingsOpen: false, openSettings: id => { out.opened = id ?? '(默认)' } }), out)
    stateQueue = []
    for (const b of out.buttons) if (b.onClick) b.onClick()
    return { text: out.text.join(' '), aria: out.buttons.map(b => b.aria), opened: out.opened ?? null }
  }
  if (c.settings) {
    const sec = sections[c.settings]
    if (!sec) return { error: '设置里没有 ' + c.settings + ' 这一页' }
    stateQueue = c.queue ? c.queue.slice() : [c.account ?? null, c.account ? null : 'empty']
    const out = { text: [], links: [], buttons: [] }
    render(sec.comp({ close: () => {} }), out)
    stateQueue = []
    for (const b of out.buttons) if (b.action && (c.click || []).includes(b.action) && !b.disabled && b.onClick) b.onClick()
    return { label: sec.label, text: out.text.join(' '), links: out.links, edit: out.buttons.filter(b => b.edit).map(b => ({ disabled: b.disabled })),
      actions: out.buttons.filter(b => b.action).map(b => ({ id: b.action, disabled: b.disabled })), requests: formSets.slice() }
  }
  if (c.pane) {
    const pane = panes[c.pane]
    if (!pane) return { error: '右栏没有 ' + c.pane + ' 这一页' }
    const sent = []
    let picks = 0
    let fileOptions = null
    if (c.videoPicker !== undefined) sandbox.window.__MEDIAR_VIDEO_PICKER__ = { pick: () => { picks++; return Promise.resolve(c.videoPicker) } }
    else delete sandbox.window.__MEDIAR_VIDEO_PICKER__
    if (c.dshFilePicker !== undefined) sandbox.window.__DSH_FILE_PICKER__ = { pick: (options) => { picks++; fileOptions = options || null; return Promise.resolve(c.dshFilePicker ? [c.dshFilePicker] : null) } }
    else delete sandbox.window.__DSH_FILE_PICKER__
    const injected = pane.inject ? pane.inject('s1') : {}
    stateQueue = c.queue ? c.queue.slice() : []
    const out = { text: [], links: [], buttons: [] }
    render(pane.comp({ sessionId: 's1', ...injected, sendNow: t => { sent.push(t); return true } }), out)
    stateQueue = []
    const actions = out.buttons.filter(b => b.action)
    for (const b of actions) if (!b.disabled && b.onClick) b.onClick()
    return { text: out.text.join(' '), links: out.links, actions: actions.map(b => ({ id: b.action, disabled: b.disabled })), sent, picks, fileOptions,
      reserved: out.buttons.filter(b => b.reserved).map(b => ({ id: b.reserved, disabled: b.disabled })), requests: formSets.slice() }
  }
  const key = 'mcp__mediar__' + c.tool
  const View = views[key]
  if (!View) return { error: '没有给 ' + key + ' 注册卡片' }
  const block = { content: [{ type: 'text', text: c.text }], isError: !!c.isError }
  const out = { text: [], links: [], buttons: [] }
  const sent = []
  let draft = ''
  const inputActions = c.noInput ? undefined : { setDraft: t => { draft = t }, submit: () => { sent.push(draft) } }
  render(View({ toolName: key, phase: 'result', block, args: c.args || {}, input: c.args || {}, inputActions }), out)
  for (const b of out.buttons) if (b.install && b.onClick) b.onClick()
  for (const b of out.buttons) if (b.option && (c.click || []).includes(b.option) && !b.disabled && b.onClick) b.onClick()
  return { text: out.text.join(' '), links: out.links, installButtons: out.buttons.filter(b => b.install).map(b => b.install), sent,
    options: out.buttons.filter(b => b.option).map(b => ({ key: b.option, disabled: b.disabled })) }
})
process.stdout.write(JSON.stringify(result, null, 1) + '\n')
