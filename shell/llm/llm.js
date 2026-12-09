/**
 * mediar 的模型路由（provider `mediar`，开发文档 S-3）：形态 1 的对话模型走 mediar Hub 的 /v1/messages，
 * 用量从 Hub 钱包里扣（Hub 先按上限冻结、答完按实际结算，G-4），创作者不用自带模型的 key。
 *
 * 登录状态只认三种形态共用的那一份：MEDIAR_HOME/auth/session.json（studio/auth/session.py 写，本插件只读）。
 * 每次请求现读，带上里面的会话令牌；Hub 地址对不上就不带。没登录时起 `mediar auth login`（浏览器确认登录，B-4），
 * 等它写出 MEDIAR_HOME/auth/pending.json，把网址和验证码写进这次请求的报错里，创作者确认以后再发一次。
 *
 * 贾维斯的三个包在壳的 package.json 里是 peerDependencies：壳是 link: 装进 profile 的，贾维斯按 profile 里的那一份解析
 * 链接进来的插件声明的 peer，所以 LlmError 等类和贾维斯里的是同一份，生成时不用填本机路径（网页版、桌面壳、安装包一样）。
 * 贾维斯的 llm-urjarvis（packages/jarvis/llm-urjarvis，同样把 dsh-llm、dsh-llm-deepseek 写成 peer）是照着写的样子。
 */
import { catalogModelInfo, registerDeepSeekProvider, resolveAdapterOptions } from '@deepseek-ai/dsh-llm-deepseek'
import { LlmError } from '@deepseek-ai/dsh-llm'
import Schema from '@deepseek-ai/schemastery'
import { spawn } from 'node:child_process'
import { closeSync, mkdirSync, openSync, readFileSync } from 'node:fs'
import { homedir } from 'node:os'
import { join } from 'node:path'

export const name = 'llm-mediar'
export const inject = ['llm']

/** 路由 id，模型选择器里的名字。 */
export const PROVIDER = 'mediar'
export const PROVIDER_NAME = 'mediar'

export const Config = Schema.object({
  hub: Schema.string().required().description('mediar Hub 地址，如 https://hub.example.com'),
  mediarHome: Schema.string().description('登录状态所在的目录；不填用 MEDIAR_HOME，再不行用 ~/.mediar'),
  loginCommand: Schema.array(Schema.string()).description('没登录时起的浏览器确认登录命令（mediar auth login …）'),
  maxTokens: Schema.number().step(1).min(1).default(8192),
  defaultContextWindow: Schema.number().step(1).min(1).default(128_000),
  catalogMaxAgeMs: Schema.number().min(0).default(5 * 60_000),
  adoptDefaultModel: Schema.boolean().default(true),
  pendingWaitMs: Schema.number().min(0).default(8000).description('起登录后最多等多久拿到验证码'),
})

/** 读一个 JSON 文件，读不了就 undefined。 */
function readJson(path) {
  try { return JSON.parse(readFileSync(path, 'utf8')) } catch { return undefined }
}

function sameOrigin(a, b) {
  try { return new URL(a).origin === new URL(b).origin } catch { return false }
}

const sleep = (ms) => new Promise(resolve => setTimeout(resolve, ms))

function alive(pid) {
  try { process.kill(pid, 0); return true } catch (error) { return error?.code === 'EPERM' }
}

/** 每百万 Token 的价钱，模型选择器里显示成「¥2/8/M」。 */
function priceLabel(model) {
  const n = (v) => {
    const x = Number(v)
    return Number.isFinite(x) ? String(Math.round(x * 100) / 100) : '?'
  }
  return `¥${n(model.input_cny_per_m)}/${n(model.output_cny_per_m)}/M`
}

/**
 * Hub 的公开模型目录（GET /v1/catalog/models）里能对话的那些。
 * @returns {{defaultModelId: string|undefined, models: Array<{id, name, inputModalities, priceLabel}>}}
 */
export function parseCatalog(doc) {
  const rows = Array.isArray(doc?.models) ? doc.models : []
  const models = []
  let defaultModelId
  for (const row of rows) {
    if (typeof row?.id !== 'string' || row.id === '' || row.billing_unit !== 'tokens') continue
    models.push({ id: row.id, name: typeof row.display_name === 'string' && row.display_name ? row.display_name : row.id,
      inputModalities: ['text'], priceLabel: priceLabel(row) })
    if (row.is_default && defaultModelId === undefined) defaultModelId = row.id
  }
  return { defaultModelId: defaultModelId ?? models[0]?.id, models }
}

export function apply(ctx, config) {
  const resolved = Config(config)
  const hub = String(resolved.hub).replace(/\/+$/u, '')
  const home = resolved.mediarHome || process.env.MEDIAR_HOME || join(homedir(), '.mediar')
  const sessionFile = join(home, 'auth', 'session.json')
  const pendingFile = join(home, 'auth', 'pending.json')

  /** 共用的登录：Hub 地址得是这个 Hub。 */
  const readSession = () => {
    const doc = readJson(sessionFile)
    if (!doc || typeof doc.token !== 'string' || doc.token === '' || !sameOrigin(String(doc.hub || ''), hub)) return undefined
    return doc
  }
  const readPending = () => {
    const doc = readJson(pendingFile)
    if (!doc || typeof doc.user_code !== 'string' || Number(doc.expires_at) * 1000 <= Date.now()) return undefined
    if (doc.hub && !sameOrigin(String(doc.hub), hub)) return undefined
    if (Number.isInteger(doc.pid) && !alive(doc.pid)) return undefined   // 起它的进程没了，没人在等 Hub 的确认
    return doc
  }

  // ── 浏览器确认登录：同一时间只起一个 ───────────────────────────────────────────────
  // 登录程序和贾维斯分开跑（detached）：创作者关掉 mediar 以后再去浏览器里确认，登录照样存下来；
  // 它自己在确认、拒绝或 10 分钟过期后退出。输出记在 MEDIAR_HOME/logs/login.log。
  let login
  let loginProblem = ''
  const logFile = join(home, 'logs', 'login.log')
  const startLogin = () => {
    if ((login !== undefined && alive(login.pid)) || readPending() !== undefined) return
    const cmd = resolved.loginCommand
    if (!Array.isArray(cmd) || cmd.length === 0) {
      loginProblem = '这个 mediar 没配置登录命令'
      return
    }
    loginProblem = ''
    let fd
    try {
      mkdirSync(join(home, 'logs'), { recursive: true })
      fd = openSync(logFile, 'a')
    } catch (error) {
      ctx.logger.warn('llm-mediar: opening the sign-in log failed: %o', error)
    }
    try {
      const child = spawn(cmd[0], cmd.slice(1), {
        env: { ...process.env, MEDIAR_HOME: home }, stdio: ['ignore', fd ?? 'ignore', fd ?? 'ignore'],
        detached: true, windowsHide: true,
      })
      login = child
      child.on('error', (error) => {
        loginProblem = `登录程序起不来：${error.message}`
        ctx.logger.warn('llm-mediar: starting the sign-in command failed: %o', error)
      })
      child.on('exit', (code) => {
        if (login === child) login = undefined
        if (code !== 0 && readSession() === undefined) {
          loginProblem = `登录没成功（退出码 ${code}），详情见 ${logFile}`
          ctx.logger.warn('llm-mediar: the sign-in command exited with %s; see %s', code, logFile)
        }
      })
      child.unref()
    } finally {
      if (fd !== undefined) closeSync(fd)
    }
  }

  /** 起登录后等一会儿，拿到网址和验证码（或者已经登录了）就回来。 */
  const loginAndWait = async () => {
    startLogin()
    const end = Date.now() + resolved.pendingWaitMs
    while (Date.now() < end) {
      if (readPending() !== undefined || readSession() !== undefined) return
      if (login === undefined || loginProblem !== '') return
      await sleep(200)
    }
  }

  const signInMessage = () => {
    const pending = readPending()
    if (pending !== undefined) {
      return `还没登录 mediar 账号。浏览器里已经打开登录确认页：${pending.verification_url}`
        + `（页面上的验证码应该是 ${pending.user_code}）。在那里登录或注册、点确认，然后把刚才的话再发一次。`
        + '「设置 → mediar 账号」里也看得到这个网址和验证码。'
    }
    return `还没登录 mediar 账号，也没能打开登录页${loginProblem ? `（${loginProblem}）` : ''}。`
      + `在终端里运行 mediar auth login --hub ${hub}，登录以后再发一次。`
  }
  const signInRequired = (cause) => new LlmError(signInMessage(), 'ACCOUNT_SIGN_IN_REQUIRED', cause === undefined ? undefined : { cause })

  // ── 模型目录 ────────────────────────────────────────────────────────────────────
  let catalog
  let loadedAt = 0
  let loading
  const load = (force = false) => {
    if (!force && catalog !== undefined && Date.now() - loadedAt < resolved.catalogMaxAgeMs) return Promise.resolve(catalog)
    if (loading !== undefined) return loading
    const running = (async () => {
      const response = await fetch(`${hub}/v1/catalog/models`, { headers: { accept: 'application/json' }, signal: AbortSignal.timeout(10_000) })
      if (!response.ok) throw new Error(`mediar Hub model catalog: HTTP ${response.status}`)
      const next = parseCatalog(await response.json())
      const changed = JSON.stringify(next) !== JSON.stringify(catalog)
      catalog = next
      loadedAt = Date.now()
      if (changed) ctx.emit('llm/models-updated', PROVIDER)
      void adoptDefault(next).catch((error) => { ctx.logger.warn('llm-mediar: saving the default model failed: %o', error) })
      return next
    })()
    loading = running
    void running.finally(() => { if (loading === running) loading = undefined }).catch(() => {})
    return running
  }

  /** 新对话的默认模型不是 mediar 目录里的就换成目录的默认模型。 */
  const adoptDefault = async (current) => {
    const defaults = ctx.get('agentDefaultModel')
    if (!resolved.adoptDefaultModel || defaults === undefined || current.defaultModelId === undefined) return
    const selection = defaults.currentSelection()
    if (selection.provider === PROVIDER && current.models.some(model => model.id === selection.model)) return
    if (selection.provider !== PROVIDER) return   // 创作者自己选了别的模型服务就不动
    await defaults.saveSelection({ provider: PROVIDER, model: current.defaultModelId })
  }
  void load().catch((error) => { ctx.logger.warn('llm-mediar: reading the model catalog failed: %o', error) })

  const adapterModel = ({ priceLabel: _price, ...model }) => model
  const connectionOf = (current) => resolveAdapterOptions({
    baseURL: hub,
    thinking: 'disabled',
    reasoningEffort: 'off',
    maxTokens: resolved.maxTokens,
    defaultContextWindow: resolved.defaultContextWindow,
    models: (current?.models ?? []).map(adapterModel),
  })

  // ── 每次请求的凭据和报错 ─────────────────────────────────────────────────────────
  const resolveAuth = async (_connection, endpoint) => {
    if (!sameOrigin(endpoint, hub)) return undefined
    const session = readSession()
    if (session === undefined) {
      await loginAndWait()
      if (readSession() === undefined) return undefined   // → missingCredential：报错里带登录网址和验证码
    }
    const token = readSession().token
    return {
      headers: { authorization: `Bearer ${token}`, 'x-mediar-product': 'mediar' },
      onRequestError: async (error) => {
        if (!(error instanceof LlmError)) return error
        const status = error.failure.status
        if (status === 401) {
          // Hub 说这个会话不能用了（过期、在账号中心退出了这一处）：重新起登录
          await loginAndWait()
          return new LlmError(`mediar 账号的登录失效了。${signInMessage().replace(/^还没登录 mediar 账号。/u, '')}`,
            'ACCOUNT_TOKEN_INVALID', { status, cause: error })
        }
        if (status === 402) {
          return new LlmError(`mediar 钱包的余额不够这次对话（${error.message}）。`
            + '打开「设置 → mediar 账号」里的账号中心，充值或开通含额度的套餐，然后把刚才的话再发一次。', 'QUOTA', { status, cause: error })
        }
        return error
      },
    }
  }

  registerDeepSeekProvider(ctx, PROVIDER, {
    providerName: PROVIDER_NAME,
    options: () => connectionOf(catalog),
    connect: async () => {
      try { return connectionOf(await load()) }
      catch {
        // 目录读不到就用上一次的；Hub 连不上由这次请求自己报
        return connectionOf(catalog)
      }
    },
    resolveAuth,
    missingCredential: () => signInRequired(),
    discoverModels: async (provider) => {
      const current = await load()
      return current.models.map(model => catalogModelInfo(provider, adapterModel(model), { text: model.priceLabel, tone: 'neutral' }))
    },
  })
}
