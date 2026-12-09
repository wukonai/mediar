/** mediar 接入包的 Host 一半（integrations/urjarvis/make_bundle.py 生成接入包时拷成 index.js）。
 *
 *  1. 声明同步给网页端模块 client.js 的配置：statePath（mediar-mcp 写的状态文件）、runtime（这台机器上的 mediar 运行时）。
 *     可分发版里两项是 cordis.patch.yml 里的 !!js 表达式，贾维斯在装了接入包的机器上算。
 *  2. 独立版（形态 1）的首次启动引导（开发文档 S-6）：网页端按一个按钮，就把要做的事写进 setupRequest（贾维斯的设置，
 *     存进 profile 的 cordis.patch.yml；不重启插件，这里读到的是新值）。这里每 0.4 秒看一次，是新的就起一次
 *     `<setup.command> <动作> [参数] --dir <setup.dir> --job <编号>`（mediar setup，studio/setup.py），进度由它写进
 *     setup.dir 里的 setup*.json，网页端去读。同一种动作一次只起一个；起不来、半路退出没写结果的，这里补写一个失败。
 *     插件起来时已经在设置里的那个请求不做（是上一次留下的）。onboarding 是网页端自己记的「哪几步做过、跳过」，这里不看。
 *     只有独立版接入包的 patch 里有 setup 这一项，别的接入包什么都不起。
 *     providers（设置里「配音和数字人」的「修改」，S-9）开一个本机一次性网页让创作者填 key：key 不经过这里的设置。
 *     ext（引导的「扩展功能」一步、右栏「mediar 工具」里点的「装」）装一个用到才装的扩展，参数是扩展名。
 *  Schemastery 用贾维斯自己的那份（可选的 peerDependencies，贾维斯的运行时解析把它给到装在 profile 外面的包）。 */
import Schema from '@deepseek-ai/schemastery'
import { spawn } from 'node:child_process'
import { closeSync, mkdirSync, openSync, readFileSync, renameSync, statSync, truncateSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'

export const name = 'mediar-ui'

export const Config = Schema.object({
  statePath: Schema.string().volatile().description('mediar-mcp 写的状态文件（右栏、设置页读它和同目录的 account.json）'),
  runtime: Schema.object({
    ok: Schema.boolean(),
    via: Schema.string(),
    version: Schema.string(),
    home: Schema.string(),
    plat: Schema.string(),
  }).volatile().description('这台机器上的 mediar 运行时：ok 找没找到 mediar 命令，via 是 runtime（按需目录）或 path'),
  setup: Schema.object({
    command: Schema.array(Schema.string()).description('起 mediar setup 的命令（后面接动作和参数）'),
    dir: Schema.string().description('记录目录：进度文件 setup*.json 和输出 setup.log 放这里'),
    env: Schema.dict(Schema.string()).default({}).description('起它时加的环境变量（MEDIAR_HOME、MEDIAR_HUB）'),
  }).description('首次启动引导用的（只有独立版接入包有）'),
  setupRequest: Schema.string().volatile().description('网页端要这台电脑做的一件事：JSON {id, action, args}'),
  onboarding: Schema.string().volatile().description('网页端记的引导进度：JSON {v, steps: {步骤: done | skipped}}'),
})

const ACTIONS = new Set(['status', 'login', 'install', 'workspace', 'providers', 'ext', 'support', 'license', 'license-sync', 'partner-llm', 'mcp-install', 'mcp-uninstall'])
const MCP_CLIENT = /^(workbuddy|dumate|qwen-work|doubao-work|kimi-work|chatgpt|claude-code|antigravity|cursor|codex)$/
const ID = /^[A-Za-z0-9_-]{1,64}$/
const COMPONENT = /^[a-z0-9][a-z0-9-]{0,39}$/   // 组件名、扩展名：不以 - 开头（不会被当成命令行选项）
const LOG_LIMIT = 1 << 20

/**
 * 网页端写的请求：认得的动作、合规的编号和参数才算，别的一律当没有。
 * @param {unknown} raw - setupRequest 的值（JSON 字符串）
 * @returns {{id: string, action: string, args: string[]} | null}
 */
export function parseRequest(raw) {
  if (typeof raw !== 'string' || raw.length > 4096) return null
  let doc
  try { doc = JSON.parse(raw) } catch (e) { return null }   // 不是 JSON：不是网页端写的，不做
  if (!doc || typeof doc !== 'object' || !ID.test(String(doc.id || '')) || !ACTIONS.has(doc.action)) return null
  const args = Array.isArray(doc.args) ? doc.args.filter(a => typeof a === 'string') : []
  if (doc.action === 'install' && !args.every(a => COMPONENT.test(a))) return null
  if (doc.action === 'ext' && !(args.length === 1 && COMPONENT.test(args[0]))) return null
  if (doc.action === 'mcp-install' || doc.action === 'mcp-uninstall') {
    return args.length === 1 && MCP_CLIENT.test(args[0]) ? { id: doc.id, action: doc.action, args } : null
  }
  if (doc.action === 'workspace' && (args.length !== 1 || !args[0].trim() || args[0].length > 1024 || args[0].startsWith('-'))) return null
  if (doc.action === 'providers' || doc.action === 'license' || doc.action === 'login') {
    return { id: doc.id, action: doc.action, args: args.length === 1 && args[0] === 'inline' ? ['inline'] : [] }
  }
  if (doc.action === 'status' || doc.action === 'support' || doc.action === 'license-sync' || doc.action === 'partner-llm') return { id: doc.id, action: doc.action, args: [] }
  return { id: doc.id, action: doc.action, args }
}

function writeJson(path, doc) {
  const tmp = path + '.' + process.pid + '.tmp'
  writeFileSync(tmp, JSON.stringify(doc, null, 1) + '\n', 'utf8')
  renameSync(tmp, path)
}

function readJson(path) {
  try { return JSON.parse(readFileSync(path, 'utf8')) } catch (e) { return null }   // 还没有、正在换：当没有
}

export function apply(ctx, config) {
  ctx.inject(['settings'], (child) => { child.effect(() => child.settings.configure({ auto: false }, ctx.fiber)) })
  const setup = config.setup
  if (!setup || !Array.isArray(setup.command) || !setup.command.length || !setup.dir) return
  const dir = setup.dir
  const log = join(dir, 'setup.log')
  const running = new Map()   // 动作 → 子进程
  const read = () => (config.setupRequest && typeof config.setupRequest.get === 'function' ? config.setupRequest.get() : undefined)

  const fail = (action, id, error) => {
    if (action === 'status') return
    const path = join(dir, `setup-${action}.json`)
    const cur = readJson(path)
    if (cur && cur.id === id && (cur.state === 'done' || cur.state === 'failed')) return   // mediar setup 自己写了结果
    try { writeJson(path, { id, action, state: 'failed', error, at: Date.now() / 1000 }) } catch (e) { console.warn('mediar-ui: 写不了进度文件', e) }
  }

  const start = (action, args, id) => {
    if (running.has(action)) return false
    let fd
    try {
      mkdirSync(dir, { recursive: true })
      try { if (statSync(log).size > LOG_LIMIT) truncateSync(log, 0) } catch (e) { /* 还没有 setup.log */ }
      fd = openSync(log, 'a')
    } catch (e) {
      fail(action, id, `记录目录 ${dir} 写不进去：${e.message}`)
      return false
    }
    let child
    try {
      child = spawn(setup.command[0], [...setup.command.slice(1), action, ...args, '--dir', dir, '--job', id],
        { env: { ...process.env, ...(setup.env || {}) }, stdio: ['ignore', fd, fd], windowsHide: true })
    } catch (e) {
      closeSync(fd)
      fail(action, id, `起不来 mediar setup（${setup.command[0]}）：${e.message}`)
      return false
    }
    closeSync(fd)   // 子进程有自己的一份
    running.set(action, child)
    child.on('error', (e) => {
      running.delete(action)
      fail(action, id, `起不来 mediar setup（${setup.command[0]}）：${e.message}`)
    })
    child.on('exit', (code, signal) => {
      if (running.get(action) === child) running.delete(action)
      if (signal) fail(action, id, `mediar setup ${action} 被停掉了（${signal}），再点一次就好`)
      else if (code !== 0) fail(action, id, `mediar setup ${action} 没做完（退出码 ${code}），详情见 ${log}`)
    })
    return true
  }

  const boot = parseRequest(read())
  let seen = boot ? boot.id : null   // 插件起来之前就在的请求是上一次留下的
  start('status', [], 'boot')
  const timer = setInterval(() => {
    const req = parseRequest(read())
    if (!req || req.id === seen) return
    seen = req.id
    start(req.action, req.args, req.id)
  }, 400)
  ctx.effect(() => () => {
    clearInterval(timer)
    for (const c of running.values()) c.kill()
    running.clear()
  }, 'mediar-ui: setup requests')
}
