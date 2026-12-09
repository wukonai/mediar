/**
 * Mediar ↔ 贾维斯算力 Host 模型适配器插件（`shell/llm/partner_llm.js`）。
 *
 * - 强制要求创作者显式登录贾维斯算力账号后方可加载目录与消耗 Token；未登录返回 `ACCOUNT_SIGN_IN_REQUIRED`。
 * - 到期前自动调用 `POST {origin}/api/urjarvis/status` 续期 1 小时短期令牌，并写回 0600 私密文件。
 */
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { catalogModelInfo, registerDeepSeekProvider, resolveAdapterOptions } from '@deepseek-ai/dsh-llm-deepseek'
import { LlmError } from '@deepseek-ai/dsh-llm'
import Schema from '@deepseek-ai/schemastery'

export const name = 'llm-partner'
export const inject = ['llm']

export const PROVIDER = 'urjarvis-bridge'
export const PROVIDER_NAME = '贾维斯算力'

export const Config = Schema.object({
  origin: Schema.string().description('算力网关地址'),
  mediarHome: Schema.string().description('本机认证目录'),
})

const DEFAULT_ORIGIN = 'https://wukonai.cn'
const DEFAULT_MAX_TOKENS = 8192
const DEFAULT_CONTEXT_WINDOW = 128_000
const RENEW_BEFORE_MS = 5 * 60 * 1000
const POLL_MS = 2500
const MAX_MODELS = 128
const IMAGE_CAPABILITIES = new Set(['vision', 'image', 'images', 'multimodal'])
const UNPRICED = '未定价'

function text(value) {
  return typeof value === 'string' && value.trim() !== '' ? value.trim() : undefined
}

function safeStatMtime(file) {
  try {
    return fs.statSync(file).mtimeMs
  } catch {
    return 0
  }
}

function writePrivateJson(file, doc) {
  fs.mkdirSync(path.dirname(file), { recursive: true })
  const tmp = `${file}.${process.pid}.tmp`
  fs.writeFileSync(tmp, `${JSON.stringify(doc, null, 2)}\n`, { encoding: 'utf8', mode: 0o600 })
  try { fs.chmodSync(tmp, 0o600) } catch {}
  fs.renameSync(tmp, file)
}

function parseCatalog(payload) {
  const data = payload && typeof payload === 'object' && payload.data && typeof payload.data === 'object'
    ? payload.data
    : payload
  if (!data || typeof data !== 'object' || !Array.isArray(data.models)) {
    return { version: '', defaultModelId: undefined, models: [] }
  }
  const seen = new Set()
  const ordered = data.models
    .filter(entry => typeof entry === 'object' && entry !== null && !Array.isArray(entry))
    .map((entry, index) => ({
      entry,
      index,
      order: typeof entry.sort_order === 'number' ? entry.sort_order : Number.MAX_SAFE_INTEGER,
    }))
    .sort((left, right) => left.order - right.order || left.index - right.index)

  const models = []
  for (const { entry } of ordered) {
    const id = text(entry.id)
    if (id === undefined || entry.enabled === false || seen.has(id)) continue
    seen.add(id)
    const capabilities = Array.isArray(entry.capabilities)
      ? entry.capabilities.filter(item => typeof item === 'string')
      : []
    const description = text(entry.description)
    const priceLabel = text(entry.price_label)
    models.push({
      id,
      name: text(entry.label) ?? text(entry.name) ?? id,
      ...(description === undefined ? {} : { description }),
      inputModalities: capabilities.some(item => IMAGE_CAPABILITIES.has(item.toLowerCase())) ? ['text', 'image'] : ['text'],
      ...(priceLabel === undefined || priceLabel === UNPRICED ? {} : { priceLabel }),
    })
    if (models.length === MAX_MODELS) break
  }
  const requested = text(data.default_model_id)
  const defaultModelId = requested !== undefined && seen.has(requested) ? requested : models[0]?.id
  return { version: text(data.catalog_version) ?? '', defaultModelId, models }
}

function sameOrigin(url, origin) {
  try {
    return new URL(url).origin === new URL(origin).origin
  } catch {
    return false
  }
}

export function apply(ctx, config = {}) {
  const resolved = Config(config)
  const mediarHome = resolved.mediarHome || process.env.MEDIAR_HOME || path.join(os.homedir(), '.mediar')
  const authFile = path.join(mediarHome, 'auth', 'urjarvis_account.json')
  const defaultOrigin = (resolved.origin || process.env.URJARVIS_GATEWAY_ORIGIN || DEFAULT_ORIGIN).replace(/\/+$/, '')

  const readState = () => {
    try {
      const doc = JSON.parse(fs.readFileSync(authFile, 'utf8'))
      if (!doc || typeof doc !== 'object' || !doc.signed_in || !doc.session_token) return undefined
      return doc
    } catch {
      return undefined
    }
  }

  const getOrigin = (st) => {
    const o = (st?.origin || defaultOrigin || DEFAULT_ORIGIN).trim().replace(/\/+$/, '')
    return o || DEFAULT_ORIGIN
  }

  const signInRequired = (cause) => new LlmError(
    '还没登录贾维斯算力账号。请在「设置 → 模型 → 贾维斯算力」卡片内输入手机号和密码登录后再发消息（也可在「设置 → 模型」配置您自己的 API Key）。',
    'ACCOUNT_SIGN_IN_REQUIRED',
    cause === undefined ? undefined : { cause },
  )

  const clearToken = () => {
    try {
      const cur = JSON.parse(fs.readFileSync(authFile, 'utf8'))
      if (!cur || typeof cur !== 'object') return
      delete cur.session_token
      delete cur.session_expires_at
      cur.signed_in = false
      writePrivateJson(authFile, cur)
    } catch {}
  }

  let renewing
  const ensureFreshSession = async () => {
    const cur = readState()
    if (!cur) return undefined
    const expiresAt = Date.parse(cur.session_expires_at || '')
    if (!Number.isNaN(expiresAt) && expiresAt - Date.now() > RENEW_BEFORE_MS) return cur
    if (renewing) return renewing
    renewing = (async () => {
      try {
        const origin = getOrigin(cur)
        const res = await fetch(`${origin}/api/urjarvis/status`, {
          method: 'POST',
          headers: {
            accept: 'application/json',
            'content-type': 'application/json',
            authorization: `Bearer ${cur.session_token}`,
          },
          body: '{}',
          signal: AbortSignal.timeout(10_000),
        })
        if (res.status === 401) {
          clearToken()
          return undefined
        }
        if (!res.ok) return cur
        const json = await res.json().catch(() => null)
        const data = json?.data && typeof json.data === 'object' ? json.data : {}
        const updated = {
          ...cur,
          session_token: data.session_token || cur.session_token,
          session_expires_at: data.session_expires_at || cur.session_expires_at,
          plan: data.plan ?? cur.plan,
          quota_remaining: data.quota_remaining ?? cur.quota_remaining,
          account_kind: data.account_kind ?? cur.account_kind,
          updated_at: new Date().toISOString(),
        }
        writePrivateJson(authFile, updated)
        return updated
      } catch {
        return cur
      } finally {
        renewing = undefined
      }
    })()
    return renewing
  }

  let catalog = { version: '', defaultModelId: undefined, models: [] }
  let loadedAt = 0
  let loading

  const load = (force = false) => {
    const cur = readState()
    if (!cur) {
      const empty = { version: '', defaultModelId: undefined, models: [] }
      if (catalog.models.length > 0) {
        catalog = empty
        ctx.emit('llm/models-updated', PROVIDER)
      }
      loadedAt = 0
      return Promise.resolve(empty)
    }
    if (!force && catalog.models.length > 0 && Date.now() - loadedAt < 300_000) return Promise.resolve(catalog)
    if (loading) return loading
    const running = (async () => {
      const fresh = (await ensureFreshSession()) || cur
      const origin = getOrigin(fresh)
      const res = await fetch(`${origin}/api/urjarvis/model-catalog`, {
        headers: {
          accept: 'application/json',
          authorization: `Bearer ${fresh.session_token}`,
        },
        signal: AbortSignal.timeout(10_000),
      })
      if (res.status === 401) {
        clearToken()
        const empty = { version: '', defaultModelId: undefined, models: [] }
        catalog = empty
        ctx.emit('llm/models-updated', PROVIDER)
        return empty
      }
      if (!res.ok) throw new Error(`urjarvis model-catalog: HTTP ${res.status}`)
      const next = parseCatalog(await res.json())
      const changed = JSON.stringify(next) !== JSON.stringify(catalog)
      catalog = next
      loadedAt = Date.now()
      if (changed) ctx.emit('llm/models-updated', PROVIDER)
      return next
    })()
    loading = running
    void running.finally(() => { if (loading === running) loading = undefined }).catch(() => {})
    return running
  }

  let lastMtime = safeStatMtime(authFile)
  const timer = setInterval(() => {
    const mtime = safeStatMtime(authFile)
    if (mtime !== lastMtime) {
      lastMtime = mtime
      void load(true).catch(() => {})
    }
  }, POLL_MS)
  if (typeof timer.unref === 'function') timer.unref()
  ctx.on('dispose', () => clearInterval(timer))

  void load(true).catch((error) => { ctx.logger?.warn?.('llm-partner: loading catalog failed: %o', error) })

  const adapterModel = ({ priceLabel: _price, ...model }) => model
  const connectionOf = (current) => {
    const st = readState()
    return resolveAdapterOptions({
      baseURL: getOrigin(st),
      thinking: 'enabled',
      reasoningEffort: 'low',
      fileUploadMaxRetries: 0,
      maxTokens: DEFAULT_MAX_TOKENS,
      defaultContextWindow: DEFAULT_CONTEXT_WINDOW,
      models: (current?.models ?? []).map(adapterModel),
    })
  }

  const resolveAuth = async (_connection, endpoint) => {
    const st = await ensureFreshSession()
    if (!st) return undefined
    const origin = getOrigin(st)
    if (!sameOrigin(endpoint, origin)) return undefined
    const token = st.session_token
    return {
      headers: {
        authorization: `Bearer ${token}`,
        'x-api-key': token,
      },
      onRequestError: async (error) => {
        if (!(error instanceof LlmError)) return error
        const status = error.failure?.status
        if (status === 401) {
          clearToken()
          ctx.emit('llm/models-updated', PROVIDER)
          return new LlmError('贾维斯算力账号登录状态已过期，请在「设置 → 模型 → 贾维斯算力」卡片内重新登录。', 'ACCOUNT_TOKEN_INVALID', { status, cause: error })
        }
        if (status === 402) {
          return new LlmError(`贾维斯账号额度不足（${error.message}），请充值或切换套餐后再试。`, 'QUOTA', { status, cause: error })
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
      catch { return connectionOf(catalog) }
    },
    resolveAuth,
    missingCredential: () => signInRequired(),
    discoverModels: async (provider) => {
      const st = readState()
      if (!st) return []
      const current = await load()
      return current.models.map(model => catalogModelInfo(
        provider,
        adapterModel(model),
        model.priceLabel ? { text: model.priceLabel, tone: 'neutral' } : undefined,
      ))
    },
  })
}
