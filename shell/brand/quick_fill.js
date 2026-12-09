// mediar 独立版「设置 → 模型」的快捷填入、一键切换与合作赞助位面板。
// 仅内置国内外主流大模型原厂官方直连与「自定义接口」，其余席位预留为合作赞助/广告位（可由闭源商业层动态下发）。
function createModelQuickFill(React, h, opts) {
  const { useState, useEffect, useMemo, useCallback, useRef } = React
  const getAccountPath = opts && typeof opts.getAccountPath === 'function' ? opts.getAccountPath : () => null

  // 仅保留国内外主流大模型原厂官方直连 + 自定义接口（不含免费第三方聚合中转）
  const OFFICIAL_PRESETS = [
    {
      id: 'deepseek-official',
      group: 'cn',
      popular: true,
      kind: 'deepseek',
      route: 'deepseek-official',
      shortName: 'DeepSeek',
      name: 'DeepSeek 官方',
      sub: '官方原生直连',
      api: 'openai-completions',
      baseURL: 'https://api.deepseek.com',
      keyUrl: 'https://platform.deepseek.com/api_keys',
      models: ['deepseek-chat', 'deepseek-reasoner'],
    },
    {
      id: 'dashscope',
      group: 'cn',
      popular: true,
      kind: 'custom',
      route: 'dashscope',
      shortName: '阿里云百炼',
      name: '阿里云百炼（通义千问）',
      sub: 'Qwen3 / Coding',
      api: 'openai-completions',
      baseURL: 'https://dashscope.aliyuncs.com/compatible-mode/v1',
      altEndpoints: [
        { label: '标准按量（北京）', url: 'https://dashscope.aliyuncs.com/compatible-mode/v1' },
        { label: 'Coding Plan 专线', url: 'https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1' },
      ],
      keyUrl: 'https://bailian.console.aliyun.com/?apiKey=1',
      models: ['qwen3-max', 'qwen3-coder-plus', 'qwen-plus-latest', 'qwen-vl-max-latest'],
    },
    {
      id: 'volcengine-ark',
      group: 'cn',
      popular: true,
      kind: 'custom',
      route: 'volcengine-ark',
      shortName: '火山方舟',
      name: '火山方舟（豆包）',
      sub: '豆包 / ep 接入点',
      api: 'openai-completions',
      baseURL: 'https://ark.cn-beijing.volces.com/api/v3',
      keyUrl: 'https://console.volcengine.com/ark/region:ark+cn-beijing/apiKey',
      modelHint: '可直接点选预置模型，或在下方输入火山方舟推理接入点（ep-xxxx）',
      models: ['doubao-seed-1-6-250615', 'doubao-1-5-pro-32k-250115', 'deepseek-v3-250324', 'deepseek-r1-250528'],
    },
    {
      id: 'moonshotai-cn',
      group: 'cn',
      popular: true,
      kind: 'catalog',
      route: 'moonshotai-cn',
      shortName: '月之暗面 Kimi',
      name: '月之暗面 Kimi 官方',
      sub: 'Kimi K2 官方',
      api: 'openai-completions',
      baseURL: 'https://api.moonshot.cn/v1',
      altEndpoints: [
        { label: '开放平台标准接口', url: 'https://api.moonshot.cn/v1' },
        { label: 'Kimi Coding 专线', url: 'https://api.kimi.com/coding/v1' },
      ],
      keyUrl: 'https://platform.moonshot.cn/console/api-keys',
      models: [],
    },
    {
      id: 'bigmodel-cn',
      group: 'cn',
      popular: true,
      kind: 'custom',
      route: 'bigmodel-cn',
      shortName: '智谱 GLM',
      name: '智谱开放平台 BigModel',
      sub: 'GLM-4.5 / Coding',
      api: 'openai-completions',
      baseURL: 'https://open.bigmodel.cn/api/paas/v4',
      altEndpoints: [
        { label: '标准按量 PaaS v4', url: 'https://open.bigmodel.cn/api/paas/v4' },
        { label: 'GLM Coding 专线', url: 'https://open.bigmodel.cn/api/coding/paas/v4' },
      ],
      keyUrl: 'https://open.bigmodel.cn/usercenter/apikeys',
      models: ['glm-4.5', 'glm-4.5-air', 'glm-4-plus', 'glm-4v-plus-0111'],
    },
    {
      id: 'minimax-cn',
      group: 'cn',
      popular: true,
      kind: 'catalog',
      route: 'minimax-cn',
      shortName: 'MiniMax',
      name: 'MiniMax 开放平台',
      sub: '国内官方直连',
      api: 'anthropic-messages',
      baseURL: 'https://api.minimaxi.com/anthropic',
      keyUrl: 'https://platform.minimaxi.com/user-center/basic-information/interface-key',
      models: [],
    },
    {
      id: 'anthropic',
      group: 'global',
      popular: true,
      kind: 'catalog',
      route: 'anthropic',
      shortName: 'Anthropic',
      name: 'Anthropic 官方',
      sub: 'Messages 原生',
      api: 'anthropic-messages',
      baseURL: 'https://api.anthropic.com',
      keyUrl: 'https://console.anthropic.com/settings/keys',
      models: [],
    },
    {
      id: 'openai',
      group: 'global',
      popular: true,
      kind: 'catalog',
      route: 'openai',
      shortName: 'OpenAI',
      name: 'OpenAI 官方',
      sub: 'Responses 原生',
      api: 'openai-responses',
      baseURL: 'https://api.openai.com/v1',
      keyUrl: 'https://platform.openai.com/api-keys',
      models: [],
    },
    {
      id: 'google',
      group: 'global',
      popular: true,
      kind: 'catalog',
      route: 'google',
      shortName: 'Google AI',
      name: 'Google AI Studio',
      sub: 'Gemini 官方',
      api: 'google-generative-ai',
      baseURL: 'https://generativelanguage.googleapis.com/v1beta',
      keyUrl: 'https://aistudio.google.com/apikey',
      models: ['gemini-2.5-flash', 'gemini-2.5-pro'],
    },
    {
      id: 'custom-relay',
      group: 'custom',
      popular: true,
      kind: 'custom-user',
      route: 'custom-relay',
      shortName: '自定义接口',
      name: '自定义模型接口（兼容 OpenAI / Anthropic）',
      sub: '自建或任意网关',
      api: 'openai-completions',
      baseURL: '',
      keyUrl: '',
      models: [],
    },
  ]

  // 默认预留的赞助商 / 合作伙伴广告席位（当云端下发真实赞助商列表时自动按席位填充替换）
  const DEFAULT_SPONSOR_SLOTS = [
    {
      id: 'sponsor-slot-1',
      group: 'sponsor',
      popular: true,
      kind: 'sponsor-placeholder',
      route: 'sponsor-slot-1',
      shortName: '合作席位 A',
      name: '算力与模型 API 合作伙伴（黄金席位 A）',
      sub: '广告位 · 虚位以待',
      sponsorTag: '赞助位',
      desc: '面向优质算力云、企业模型网关提供一键预置接入与创作者直达曝光。',
    },
    {
      id: 'sponsor-slot-2',
      group: 'sponsor',
      popular: true,
      kind: 'sponsor-placeholder',
      route: 'sponsor-slot-2',
      shortName: '合作席位 B',
      name: '算力与模型 API 合作伙伴（黄金席位 B）',
      sub: '广告位 · 虚位以待',
      sponsorTag: '广告位',
      desc: '支持预置专属优惠领券链接、推荐模型列表与一键免填地址接入。',
    },
    {
      id: 'sponsor-slot-3',
      group: 'sponsor',
      popular: false,
      kind: 'sponsor-placeholder',
      route: 'sponsor-slot-3',
      shortName: '合作席位 C',
      name: '生态算力合作伙伴（席位 C）',
      sub: '广告位 · 虚位以待',
      sponsorTag: '赞助位',
      desc: '展示于「合作推荐」专区，直达视频创作者与开发者高频配置入口。',
    },
    {
      id: 'sponsor-slot-4',
      group: 'sponsor',
      popular: false,
      kind: 'sponsor-placeholder',
      route: 'sponsor-slot-4',
      shortName: '合作席位 D',
      name: '生态算力合作伙伴（席位 D）',
      sub: '广告位 · 虚位以待',
      sponsorTag: '广告位',
      desc: '展示于「合作推荐」专区，支持动态下发配置无需客户端发版。',
    },
  ]

  const GROUPS = [
    { id: 'popular', label: '常用推荐' },
    { id: 'cn', label: '国内官方' },
    { id: 'global', label: '海外官方' },
    { id: 'sponsor', label: '合作推荐 · 赞助' },
  ]

  const PROTOCOLS = [
    { id: 'openai-completions', label: 'OpenAI 兼容（/chat/completions）' },
    { id: 'anthropic-messages', label: 'Anthropic 兼容（/v1/messages）' },
    { id: 'openai-responses', label: 'OpenAI Responses（/responses）' },
    { id: 'google-generative-ai', label: 'Google Gemini 原生' },
  ]

  function deriveKeyRef(route) {
    if (route === 'deepseek-official') return 'DEEPSEEK_API_KEY'
    return String(route).toUpperCase().replace(/[^A-Z0-9]+/g, '_') + '_API_KEY'
  }

  function slugifyRoute(name) {
    const clean = String(name || '').toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '')
    if (!clean) return 'custom-relay'
    return /^[a-z]/.test(clean) ? clean : 'relay-' + clean
  }

  function normalizeBaseUrl(raw, api) {
    const u = String(raw || '').trim().replace(/\/+$/, '')
    if (!u) return ''
    try {
      const parsed = new URL(u)
      if ((parsed.pathname === '' || parsed.pathname === '/') && api === 'openai-completions') {
        return u + '/v1'
      }
      if (parsed.pathname.endsWith('/chat/completions')) {
        return u.slice(0, -'/chat/completions'.length)
      }
      if (parsed.pathname.endsWith('/v1/messages') && api === 'anthropic-messages') {
        return u.slice(0, -'/v1/messages'.length)
      }
      return u
    } catch (e) {
      return u
    }
  }

  // 把云端下发的真实赞助商配置与预留广告位合并（真实赞助商自动变成可一键填入的 custom 预设）
  function mergePresetsWithSponsors(remoteSponsors) {
    const validRemote = Array.isArray(remoteSponsors)
      ? remoteSponsors.filter(s => s && typeof s.id === 'string' && typeof s.baseURL === 'string' && s.baseURL.startsWith('https://'))
      : []
    const slots = DEFAULT_SPONSOR_SLOTS.map((slot, idx) => {
      const sp = validRemote[idx]
      if (!sp) return slot
      const route = slugifyRoute(sp.route || sp.id)
      return {
        id: 'sponsor-' + route,
        group: 'sponsor',
        popular: idx < 2,
        kind: 'custom',
        route,
        shortName: String(sp.shortName || sp.name || route).slice(0, 12),
        name: String(sp.name || sp.shortName || route),
        sub: String(sp.sub || '官方合作赞助'),
        sponsorTag: String(sp.sponsorTag || '赞助'),
        api: sp.api || 'openai-completions',
        baseURL: sp.baseURL,
        keyUrl: sp.keyUrl || sp.promoUrl || '',
        promoNote: sp.promoNote || '',
        models: Array.isArray(sp.models) ? sp.models.filter(x => typeof x === 'string') : [],
      }
    })
    return [...OFFICIAL_PRESETS, ...slots]
  }

  function parseClipboardPayload(raw) {
    const text = String(raw || '').trim()
    if (!text) return null
    if (/^ccswitch:\/\//i.test(text)) {
      try {
        const u = new URL(text)
        const p = u.searchParams
        let data = {
          name: p.get('name') || p.get('provider') || '',
          baseURL: p.get('endpoint') || p.get('baseUrl') || p.get('base_url') || p.get('url') || '',
          apiKey: p.get('apiKey') || p.get('api_key') || p.get('key') || p.get('token') || '',
          model: p.get('model') || p.get('defaultModel') || '',
          api: p.get('protocol') || p.get('api') || '',
        }
        const b64 = p.get('data') || p.get('config')
        if (b64) {
          try {
            const decoded = JSON.parse(atob(b64.replace(/-/g, '+').replace(/_/g, '/')))
            data = {
              name: decoded.name || data.name,
              baseURL: decoded.endpoint || decoded.baseURL || decoded.base_url || (decoded.env && (decoded.env.ANTHROPIC_BASE_URL || decoded.env.OPENAI_BASE_URL)) || data.baseURL,
              apiKey: decoded.apiKey || decoded.api_key || (decoded.env && (decoded.env.ANTHROPIC_AUTH_TOKEN || decoded.env.ANTHROPIC_API_KEY || decoded.env.OPENAI_API_KEY)) || data.apiKey,
              model: decoded.model || (decoded.env && decoded.env.ANTHROPIC_MODEL) || data.model,
              api: decoded.api || ((decoded.env && (decoded.env.ANTHROPIC_BASE_URL || decoded.env.ANTHROPIC_AUTH_TOKEN)) ? 'anthropic-messages' : data.api),
            }
          } catch (e) {}
        }
        return data
      } catch (e) {}
    }
    if (text.startsWith('{') || text.includes('\n') || /(?:BASE_URL|API_KEY|AUTH_TOKEN)\s*[:=]/i.test(text)) {
      let baseURL = ''
      let apiKey = ''
      let model = ''
      let api = ''
      try {
        const obj = JSON.parse(text)
        const env = (obj && typeof obj.env === 'object' && obj.env) || obj || {}
        baseURL = env.ANTHROPIC_BASE_URL || env.OPENAI_BASE_URL || env.baseURL || env.base_url || env.endpoint || ''
        apiKey = env.ANTHROPIC_AUTH_TOKEN || env.ANTHROPIC_API_KEY || env.OPENAI_API_KEY || env.DEEPSEEK_API_KEY || env.apiKey || env.api_key || ''
        model = env.ANTHROPIC_MODEL || env.OPENAI_MODEL || env.model || ''
        if (env.ANTHROPIC_BASE_URL || env.ANTHROPIC_AUTH_TOKEN || env.ANTHROPIC_API_KEY) api = 'anthropic-messages'
      } catch (e) {
        const urlMatch = text.match(/https?:\/\/[^\s"'`,;]+/i)
        if (urlMatch) baseURL = urlMatch[0]
        const anthMatch = /ANTHROPIC_(?:BASE_URL|AUTH_TOKEN|API_KEY)/i.test(text)
        if (anthMatch) api = 'anthropic-messages'
        const keyMatch = text.match(/\b(sk-[A-Za-z0-9._-]{12,}|[A-Za-z0-9]{32,}\.[A-Za-z0-9._-]+)\b/)
        if (keyMatch) apiKey = keyMatch[1]
        const modelMatch = text.match(/(?:MODEL|model)\s*[:=]\s*["']?([A-Za-z0-9._/-]+)["']?/)
        if (modelMatch) model = modelMatch[1]
      }
      if (baseURL || apiKey) return { baseURL, apiKey, model, api }
    }
    if (!/\s/.test(text) && text.length >= 8) {
      return { apiKey: text }
    }
    return null
  }

  function injectStyles() {
    if (typeof document === 'undefined' || document.querySelector('style[data-mediar-quickfill-css]')) return () => {}
    const style = document.createElement('style')
    style.dataset.mediarQuickfillCss = '1'
    style.textContent = `
      [data-mediar-models-sec="1"] { gap: 16px !important; }
      [data-mediar-models-sec="1"] > :first-child { order: -3; }
      [data-mediar-models-sec="1"] > [data-mediar-quickfill-slot="1"] { order: -2; }
      [data-mediar-models-sec="1"] > ul > li[class*="setupCard"] { display: none !important; }
      [data-mediar-models-sec="1"] > ul:empty { display: none; }

      .mqf-root {
        order: -2;
        display: flex;
        flex-direction: column;
        gap: 12px;
        color: var(--dsw-alias-label-primary);
      }
      .mqf-active-bar {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        justify-content: space-between;
        gap: 8px;
        padding: 9px 12px;
        border-radius: var(--dsw-radius-xl, 12px);
        border: 0.5px solid var(--dsw-alias-settings-card-stroke, rgba(255,255,255,0.1));
        background: var(--dsw-alias-settings-card-fill, rgba(255,255,255,0.03));
      }
      .mqf-switch-pills {
        display: flex;
        flex-wrap: wrap;
        gap: 6px;
        align-items: center;
      }
      .mqf-switch-pill {
        display: inline-flex;
        align-items: center;
        gap: 5px;
        height: 26px;
        padding: 0 9px;
        border-radius: 999px;
        border: 0.5px solid var(--dsw-alias-border-l2, rgba(255,255,255,0.12));
        background: transparent;
        color: var(--dsw-alias-label-secondary);
        font-size: 12px;
        font-weight: 500;
        cursor: pointer;
        transition: border-color 0.14s ease, background 0.14s ease, color 0.14s ease;
      }
      .mqf-switch-pill:hover {
        border-color: var(--dsw-alias-border-l1, rgba(255,255,255,0.24));
        color: var(--dsw-alias-label-primary);
      }
      .mqf-switch-pill[data-active="true"] {
        border-color: #ff6a00;
        background: rgba(255, 106, 0, 0.12);
        color: var(--dsw-alias-label-primary);
      }
      .mqf-card {
        display: flex;
        flex-direction: column;
        gap: 11px;
        padding: 14px;
        border-radius: var(--dsw-radius-xl, 12px);
        border: 0.5px solid var(--dsw-alias-settings-card-stroke, rgba(255,255,255,0.1));
        background: var(--dsw-alias-settings-card-fill, rgba(255,255,255,0.03));
      }
      .mqf-toolbar {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        justify-content: space-between;
        gap: 8px;
      }
      .mqf-tabs {
        display: inline-flex;
        gap: 2px;
        padding: 2px;
        border-radius: 8px;
        background: var(--dsw-alias-bg-layer-2, rgba(255,255,255,0.04));
        border: 0.5px solid var(--dsw-alias-border-l3, rgba(255,255,255,0.08));
      }
      .mqf-tab {
        border: none;
        background: transparent;
        color: var(--dsw-alias-label-secondary);
        font-size: 12px;
        line-height: 18px;
        padding: 3px 9px;
        border-radius: 6px;
        cursor: pointer;
        font-weight: 500;
      }
      .mqf-tab[data-selected="true"] {
        background: var(--dsw-alias-bg-layer-3, rgba(255,255,255,0.1));
        color: var(--dsw-alias-label-primary);
      }
      .mqf-grid {
        display: grid;
        grid-template-columns: repeat(4, minmax(0, 1fr));
        gap: 6px;
      }
      @media (max-width: 600px) {
        .mqf-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
      }
      .mqf-preset {
        text-align: left;
        display: flex;
        flex-direction: column;
        gap: 2px;
        padding: 7px 9px;
        border-radius: 8px;
        border: 0.5px solid var(--dsw-alias-border-l3, rgba(255,255,255,0.09));
        background: var(--dsw-alias-bg-layer-1, rgba(255,255,255,0.02));
        color: var(--dsw-alias-label-primary);
        cursor: pointer;
        transition: border-color 0.12s ease, background 0.12s ease;
      }
      .mqf-preset:hover {
        border-color: var(--dsw-alias-border-l1, rgba(255,255,255,0.22));
        background: var(--dsw-alias-bg-layer-2, rgba(255,255,255,0.045));
      }
      .mqf-preset[data-sponsor="placeholder"] {
        border-style: dashed;
        border-color: rgba(255, 169, 64, 0.28);
        background: rgba(255, 169, 64, 0.03);
      }
      .mqf-preset[data-sponsor="placeholder"]:hover {
        border-color: rgba(255, 169, 64, 0.5);
        background: rgba(255, 169, 64, 0.06);
      }
      .mqf-preset[data-selected="true"] {
        border-style: solid;
        border-color: #ff6a00;
        background: rgba(255, 106, 0, 0.1);
      }
      .mqf-form {
        display: flex;
        flex-direction: column;
        gap: 10px;
        padding: 12px;
        border-radius: 10px;
        border: 0.5px solid var(--dsw-alias-border-l3, rgba(255,255,255,0.08));
        background: var(--dsw-alias-bg-layer-1, rgba(0,0,0,0.16));
      }
      .mqf-input, .mqf-select {
        width: 100%;
        box-sizing: border-box;
        height: 32px;
        padding: 0 10px;
        border-radius: 7px;
        border: 0.5px solid var(--dsw-alias-border-l2, rgba(255,255,255,0.14));
        background: var(--dsw-alias-bg-layer-2, rgba(255,255,255,0.04));
        color: var(--dsw-alias-label-primary);
        font-size: 13px;
        outline: none;
      }
      .mqf-input:focus, .mqf-select:focus {
        border-color: var(--dsw-alias-label-secondary, rgba(255,255,255,0.38));
      }
      .mqf-btn {
        display: inline-flex;
        align-items: center;
        justify-content: center;
        gap: 5px;
        height: 32px;
        padding: 0 11px;
        border-radius: 7px;
        border: 0.5px solid var(--dsw-alias-border-l2, rgba(255,255,255,0.16));
        background: transparent;
        color: var(--dsw-alias-label-primary);
        font-size: 12px;
        font-weight: 500;
        cursor: pointer;
        white-space: nowrap;
      }
      .mqf-btn:hover:not(:disabled) {
        background: var(--dsw-alias-bg-layer-2, rgba(255,255,255,0.06));
      }
      .mqf-btn:disabled {
        opacity: 0.45;
        cursor: not-allowed;
      }
      .mqf-btn-primary {
        background: var(--dsw-alias-label-primary, #fff);
        color: var(--dsw-alias-bg-base, #111);
        border-color: transparent;
        font-weight: 600;
        padding: 0 14px;
      }
      .mqf-btn-primary:hover:not(:disabled) {
        opacity: 0.9;
        background: var(--dsw-alias-label-primary, #fff);
      }
      .mqf-chip {
        display: inline-flex;
        align-items: center;
        height: 23px;
        padding: 0 8px;
        border-radius: 6px;
        border: 0.5px solid var(--dsw-alias-border-l2, rgba(255,255,255,0.14));
        background: transparent;
        color: var(--dsw-alias-label-secondary);
        font-size: 11.5px;
        cursor: pointer;
      }
      .mqf-chip[data-selected="true"] {
        border-color: #ff6a00;
        color: var(--dsw-alias-label-primary);
        background: rgba(255, 106, 0, 0.12);
      }
      .mqf-dot {
        width: 6.5px;
        height: 6.5px;
        border-radius: 50%;
        flex: none;
      }
      .mqf-privacy-bar {
        display: flex;
        align-items: flex-start;
        gap: 8px;
        padding: 9px 12px;
        border-radius: 9px;
        border: 0.5px solid var(--dsw-alias-border-l3, rgba(127, 127, 127, 0.16));
        background: var(--dsw-alias-bg-layer-2, rgba(127, 127, 127, 0.04));
        font-size: 12px;
        line-height: 18px;
        color: var(--dsw-alias-label-secondary);
      }
      .mqf-sponsor-badge {
        font-size: 10px;
        padding: 0 4px;
        border-radius: 4px;
        border: 0.5px solid rgba(255, 106, 0, 0.36);
        color: #ff6a00;
        flex: none;
        line-height: 15px;
      }
    `
    document.head.append(style)
    return () => { style.remove() }
  }

  function mount(ctx) {
    ctx.inject(['remote', 'remote.credentials', 'remote.llm', 'remote.settings', 'remote.session'], (sub) => {
      sub.effect(() => injectStyles(), 'mediar-shell: quick-fill model styles')

      function QuickFillPanel() {
        const rootRef = useRef ? useRef(null) : { current: null }
        const partnerChannelRef = useRef ? useRef(null) : { current: null }
        const [group, setGroup] = useState('popular')
        const [selectedId, setSelectedId] = useState('deepseek-official')
        const [remoteSponsors, setRemoteSponsors] = useState([])
        const [sponsorInquiryUrl, setSponsorInquiryUrl] = useState('')
        const [partnerLlm, setPartnerLlm] = useState(null)
        const [snapshot, setSnapshot] = useState({
          ready: false,
          credentials: {},
          piAiProviders: {},
          deepseekCfg: {},
          defaultSel: null,
          catalogGroups: [],
        })
        const [keyText, setKeyText] = useState('')
        const [showKey, setShowKey] = useState(false)
        const [customName, setCustomName] = useState('')
        const [baseURL, setBaseURL] = useState('https://api.deepseek.com')
        const [protocol, setProtocol] = useState('openai-completions')
        const [modelId, setModelId] = useState('deepseek-chat')
        const [discovered, setDiscovered] = useState([])
        const [showEndpoint, setShowEndpoint] = useState(false)
        const [activateNow, setActivateNow] = useState(true)
        const [busy, setBusy] = useState(false)
        const [probing, setProbing] = useState(false)
        const [partnerPhone, setPartnerPhone] = useState('')
        const [partnerPwd, setPartnerPwd] = useState('')
        const [showPartnerPwd, setShowPartnerPwd] = useState(false)
        const [partnerBusy, setPartnerBusy] = useState(false)
        const [notice, setNotice] = useState(null)

        const allPresets = useMemo(() => {
          const merged = mergePresetsWithSponsors(remoteSponsors)
          const hasBridge = typeof window !== 'undefined' && !!window.__MEDIAR_SETUP_BRIDGE__
          if (partnerLlm || hasBridge) {
            const pName = (partnerLlm && partnerLlm.brand_name) || '贾维斯算力'
            const pRoute = (partnerLlm && partnerLlm.provider) || 'urjarvis-bridge'
            const pModels = (partnerLlm && Array.isArray(partnerLlm.model_ids)) ? partnerLlm.model_ids : []
            return [
              ...merged.slice(0, 1),
              {
                id: 'partner-urjarvis',
                group: 'popular',
                popular: true,
                kind: 'partner-account',
                route: pRoute,
                shortName: pName,
                name: `${pName}（Token / 订阅互通）`,
                sub: partnerLlm && partnerLlm.signed_in
                  ? `已登录 ${partnerLlm.phone_masked || ''}`.trim()
                  : '登录账号拉取额度与模型',
                models: pModels,
              },
              ...merged.slice(1),
            ]
          }
          return merged
        }, [remoteSponsors, partnerLlm])

        useEffect(() => {
          const el = rootRef.current
          if (!el) return
          let cur = el
          while (cur && cur.parentElement) {
            const p = cur.parentElement
            if (p.firstElementChild && p.firstElementChild.querySelector && p.firstElementChild.querySelector('h2')) {
              p.setAttribute('data-mediar-models-sec', '1')
              cur.setAttribute('data-mediar-quickfill-slot', '1')
              break
            }
            cur = p
          }
        }, [])

        // 读取闭源商业层写进 account.json 的动态赞助商与算力账号互通状态
        const pullAccountInfo = useCallback(async () => {
          const accPath = getAccountPath()
          if (!accPath || typeof fetch !== 'function') return null
          try {
            const r = await fetch('/api/file?path=' + encodeURIComponent(accPath), { credentials: 'same-origin', cache: 'no-store' })
            if (!r.ok) return null
            const doc = await r.json()
            if (!doc) return null
            if (Array.isArray(doc.sponsors)) setRemoteSponsors(doc.sponsors)
            if (doc.commercial && typeof doc.commercial.sponsor_inquiry_url === 'string') {
              setSponsorInquiryUrl(doc.commercial.sponsor_inquiry_url)
            }
            if (doc.partner_llm && typeof doc.partner_llm === 'object') {
              setPartnerLlm(doc.partner_llm)
            }
            return doc
          } catch (e) {
            return null
          }
        }, [])

        useEffect(() => {
          void pullAccountInfo()
          return () => {
            const ch = partnerChannelRef.current
            partnerChannelRef.current = null
            if (ch && ch.url && ch.formToken && typeof fetch === 'function') {
              void fetch(ch.url, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ form_token: ch.formToken, op: 'close' }),
              }).catch(() => {})
            }
          }
        }, [pullAccountInfo])

        const preset = useMemo(
          () => allPresets.find(p => p.id === selectedId) || allPresets[0],
          [allPresets, selectedId],
        )

        const loadState = useCallback(async () => {
          try {
            const [settingsRes, catalogRes] = await Promise.all([
              sub.remote.settings.describe(),
              sub.remote.session.modelCatalog(),
            ])
            const namespaces = new Map(
              settingsRes.ok && settingsRes.value ? settingsRes.value.namespaces.map(v => [v.ns, v]) : [],
            )
            const piAiView = namespaces.get('llm-pi-ai')
            const piAiProviders = (piAiView && piAiView.value && piAiView.value.providers) || {}
            const deepseekView = namespaces.get('llm-deepseek')
            const deepseekCfg = (deepseekView && deepseekView.value) || {}
            const defView = namespaces.get('agent-default-model')
            let defaultSel = (defView && defView.value && defView.value.provider)
              ? { provider: defView.value.provider, model: defView.value.model || '' }
              : null

            if (!defaultSel) {
              try {
                const listed = await sub.remote.session.list({})
                const items = (listed.ok && listed.value && listed.value.items) || []
                if (items.length > 0) {
                  const proj = await sub.remote.session.projections({ sessionId: items[0].sessionId })
                  const ms = proj.ok && proj.value && proj.value.projections && proj.value.projections.modelSelection
                  if (ms && ms.provider) defaultSel = { provider: ms.provider, model: ms.model || '' }
                }
              } catch (e) {}
            }

            const refs = new Set(['DEEPSEEK_API_KEY'])
            for (const p of allPresets) {
              if (p.kind !== 'sponsor-placeholder') refs.add(deriveKeyRef(p.route))
            }
            for (const [r, prof] of Object.entries(piAiProviders)) {
              refs.add((prof && prof.apiKeyEnv) || deriveKeyRef(r))
            }
            const refList = [...refs].slice(0, 64)
            const credRes = refList.length > 0 ? await sub.remote.credentials.describe(refList) : { ok: true, value: {} }
            const credentials = (credRes.ok && credRes.value) || {}
            const catalogGroups = (catalogRes.ok && catalogRes.value && catalogRes.value.groups) || []

            setSnapshot({
              ready: true,
              credentials,
              piAiProviders,
              deepseekCfg,
              defaultSel,
              catalogGroups,
            })
          } catch (e) {
            setNotice({ kind: 'err', text: '读取模型配置失败：' + String(e && e.message ? e.message : e) })
          }
        }, [allPresets])

        useEffect(() => {
          void loadState()
          const disposers = [
            sub.remote.$on('settings/document-updated', () => { void loadState() }),
            sub.remote.$on('credentials/record-updated', () => { void loadState() }),
            sub.remote.$on('credentials/reference-updated', () => { void loadState() }),
            sub.remote.$on('llm/adapters-updated', () => { void loadState() }),
            sub.remote.$on('llm/models-updated', () => { void loadState() }),
          ]
          return () => { for (const d of disposers) d() }
        }, [loadState])

        const selectPreset = useCallback((p, snapOverride) => {
          const s = snapOverride || snapshot
          setSelectedId(p.id)
          setKeyText('')
          setDiscovered([])
          setNotice(null)
          if (p.kind === 'sponsor-placeholder') return
          if (p.kind === 'partner-account') {
            setShowEndpoint(false)
            setModelId((s.defaultSel && s.defaultSel.provider === p.route && s.defaultSel.model)
              || (partnerLlm && partnerLlm.default_model_id)
              || (p.models && p.models[0]) || '')
            return
          }
          if (p.kind === 'deepseek') {
            setBaseURL((s.deepseekCfg && s.deepseekCfg.baseURL) || p.baseURL)
            setProtocol(p.api)
            setModelId((s.defaultSel && s.defaultSel.provider === p.route && s.defaultSel.model) || p.models[0] || 'deepseek-chat')
            setShowEndpoint(false)
            return
          }
          const saved = s.piAiProviders && s.piAiProviders[p.route]
          const nextUrl = (saved && saved.baseURL) || p.baseURL || ''
          const nextApi = (saved && saved.api) || p.api || 'openai-completions'
          setBaseURL(nextUrl)
          setProtocol(nextApi)
          setShowEndpoint(p.kind === 'custom-user')
          const catGroup = (s.catalogGroups || []).find(g => g.id === p.route)
          const savedModels = (saved && Array.isArray(saved.models) && saved.models.map(m => m.id).filter(Boolean)) || []
          const catModels = (catGroup && Array.isArray(catGroup.models) && catGroup.models.map(m => m.id).filter(Boolean)) || []
          const firstModel = (s.defaultSel && s.defaultSel.provider === p.route && s.defaultSel.model)
            || (p.models && p.models[0]) || savedModels[0] || catModels[0] || ''
          setModelId(firstModel)
        }, [snapshot, partnerLlm])

        const isRouteReady = useCallback((route) => {
          if (route === 'urjarvis-bridge' || (partnerLlm && route === partnerLlm.provider)) {
            return Boolean(partnerLlm && partnerLlm.signed_in)
          }
          if (route === 'deepseek-official') {
            const ref = (snapshot.deepseekCfg && snapshot.deepseekCfg.apiKeyEnv) || 'DEEPSEEK_API_KEY'
            return Boolean(snapshot.credentials[ref] && snapshot.credentials[ref].configured)
          }
          const prof = snapshot.piAiProviders && snapshot.piAiProviders[route]
          if (!prof) return false
          const ref = prof.apiKeyEnv || deriveKeyRef(route)
          return Boolean(snapshot.credentials[ref] && snapshot.credentials[ref].configured)
        }, [snapshot, partnerLlm])

        const readyGroups = useMemo(() => {
          const out = []
          for (const g of snapshot.catalogGroups || []) {
            if (g && g.models && g.models.length > 0) {
              const matched = allPresets.find(p => p.route === g.id)
              out.push({
                provider: g.id,
                name: (matched && matched.shortName) || g.name || g.id,
                models: g.models,
              })
            }
          }
          return out
        }, [snapshot.catalogGroups, allPresets])

        const applyActiveSelection = useCallback(async (provider, targetModel) => {
          let chosenModel = targetModel
          const freshCat = await sub.remote.session.modelCatalog()
          if (freshCat.ok && freshCat.value && freshCat.value.groups) {
            const g = freshCat.value.groups.find(x => x.id === provider)
            if (g && g.models && g.models.length > 0) {
              if (!chosenModel || !g.models.some(m => m.id === chosenModel)) {
                chosenModel = g.models[0].id
              }
            }
          }
          if (!chosenModel) return { ok: false, message: '该提供商下暂无可选模型，请先填入或拉取一个模型 ID' }

          try {
            await sub.remote.settings.mutate(
              'agent-default-model',
              [
                { op: 'set', path: ['provider'], value: provider },
                { op: 'set', path: ['model'], value: chosenModel },
              ],
              undefined,
            )
          } catch (e) {}

          try {
            const listed = await sub.remote.session.list({})
            const items = (listed.ok && listed.value && listed.value.items) || []
            for (const item of items.slice(0, 3)) {
              await sub.remote.session.selectModel({
                sessionId: item.sessionId,
                provider,
                model: chosenModel,
              })
            }
          } catch (e) {}

          await loadState()
          return { ok: true, model: chosenModel }
        }, [loadState])

        const handleSmartPaste = async () => {
          setNotice(null)
          try {
            const raw = await navigator.clipboard.readText()
            const parsed = parseClipboardPayload(raw)
            if (!parsed) {
              setNotice({ kind: 'err', text: '剪贴板为空或未识别出有效的 API 密钥 / 配置' })
              return
            }
            if (parsed.baseURL) {
              const lower = parsed.baseURL.toLowerCase()
              const hit = allPresets.find(p => p.baseURL && p.kind !== 'sponsor-placeholder' && lower.startsWith(p.baseURL.toLowerCase().replace(/\/v\d+$/, '')))
              if (hit && hit.id !== 'custom-relay') {
                setSelectedId(hit.id)
                setProtocol(parsed.api || hit.api)
                setBaseURL(normalizeBaseUrl(parsed.baseURL, parsed.api || hit.api))
                if (parsed.model) setModelId(parsed.model)
                else if (hit.models && hit.models[0]) setModelId(hit.models[0])
              } else {
                setSelectedId('custom-relay')
                setGroup('popular')
                if (parsed.name) setCustomName(parsed.name)
                const nextApi = parsed.api || 'openai-completions'
                setProtocol(nextApi)
                setBaseURL(normalizeBaseUrl(parsed.baseURL, nextApi))
                setShowEndpoint(true)
                if (parsed.model) setModelId(parsed.model)
              }
            }
            if (parsed.apiKey) setKeyText(parsed.apiKey.trim())
            setNotice({ kind: 'ok', text: parsed.baseURL ? '已自动识别剪贴板中的接口地址与密钥，点「保存并启用」即可' : '已填入剪贴板中的 API 密钥' })
          } catch (e) {
            setNotice({ kind: 'err', text: '无法直接读取剪贴板，请在密钥框按 Cmd+V / Ctrl+V 粘贴' })
          }
        }

        const handleProbeModels = async () => {
          setProbing(true)
          setNotice(null)
          try {
            const targetRoute = preset.kind === 'custom-user' ? slugifyRoute(customName) : preset.route
            const settingsNs = preset.kind === 'deepseek' ? 'llm-deepseek' : 'llm-pi-ai'
            const normUrl = normalizeBaseUrl(baseURL || preset.baseURL, protocol)
            const req = {
              settingsNs,
              provider: targetRoute,
              ...(normUrl ? { baseURL: normUrl } : {}),
              ...(preset.kind === 'deepseek' ? {} : { api: protocol }),
              ...(keyText.trim() ? { apiKey: keyText.trim() } : {}),
            }
            const res = await sub.remote.llm.discoverModels(settingsNs, req)
            if (!res.ok) {
              setNotice({ kind: 'err', text: '接口探测未通过：' + res.error.message })
              return
            }
            const list = (res.value || []).map(m => m.id).filter(Boolean)
            setDiscovered(list)
            if (list.length > 0 && (!modelId || !list.includes(modelId))) {
              setModelId(list[0])
            }
            setNotice({ kind: 'ok', text: `连通正常，共拉取到 ${list.length} 个可用模型` })
          } catch (e) {
            setNotice({ kind: 'err', text: '探测出错：' + String(e && e.message ? e.message : e) })
          } finally {
            setProbing(false)
          }
        }

        const handleSave = async () => {
          setBusy(true)
          setNotice(null)
          try {
            const targetRoute = preset.kind === 'custom-user' ? slugifyRoute(customName) : preset.route
            const targetName = preset.kind === 'custom-user' ? (customName.trim() || '自定义接口') : preset.name
            const keyVal = keyText.trim()
            const alreadyHasKey = isRouteReady(targetRoute)
            if (!keyVal && !alreadyHasKey) {
              setNotice({ kind: 'err', text: `请先填入 ${targetName} 的 API 密钥` })
              return
            }

            if (preset.kind === 'deepseek') {
              const normUrl = normalizeBaseUrl(baseURL || preset.baseURL, 'openai-completions')
              if (normUrl && normUrl !== 'https://api.deepseek.com') {
                const wr = await sub.remote.settings.mutate(
                  'llm-deepseek',
                  [{ op: 'set', path: ['baseURL'], value: normUrl }],
                  undefined,
                )
                if (!wr.ok) {
                  setNotice({ kind: 'err', text: wr.error.message })
                  return
                }
              }
              if (keyVal) {
                const cr = await sub.remote.credentials.set('DEEPSEEK_API_KEY', keyVal)
                if (!cr.ok) {
                  setNotice({ kind: 'err', text: cr.error.message })
                  return
                }
              }
            } else {
              const keyRef = deriveKeyRef(targetRoute)
              const normUrl = normalizeBaseUrl(baseURL || preset.baseURL, protocol)
              const existing = (snapshot.piAiProviders && snapshot.piAiProviders[targetRoute]) || {}
              let profile
              if (preset.kind === 'catalog' && (!normUrl || normUrl === preset.baseURL) && (!modelId || (preset.models || []).length === 0)) {
                profile = {
                  ...existing,
                  apiKeyEnv: keyRef,
                }
              } else {
                if (!normUrl) {
                  setNotice({ kind: 'err', text: '请填写接口地址（如 https://your-api.example.com/v1）' })
                  return
                }
                const mergedIds = [...new Set([
                  ...(modelId.trim() ? [modelId.trim()] : []),
                  ...(preset.models || []),
                  ...discovered.slice(0, 12),
                  ...((existing.models || []).map(m => m && m.id).filter(Boolean)),
                ])]
                if (mergedIds.length === 0) {
                  setNotice({ kind: 'err', text: '请至少填写一个模型 ID（或先点「测速拉取模型」）' })
                  return
                }
                profile = {
                  ...existing,
                  displayName: targetName,
                  apiKeyEnv: keyRef,
                  api: protocol,
                  baseURL: normUrl,
                  defaultInput: ['text', 'image'],
                  models: mergedIds.map(id => ({ id, name: id })),
                }
              }
              const wr = await sub.remote.settings.mutate(
                'llm-pi-ai',
                [{ op: 'set', path: ['providers', targetRoute], value: profile }],
                undefined,
              )
              if (!wr.ok) {
                setNotice({ kind: 'err', text: wr.error.message })
                return
              }
              if (keyVal) {
                const cr = await sub.remote.credentials.set(keyRef, keyVal)
                if (!cr.ok) {
                  setNotice({ kind: 'err', text: cr.error.message })
                  return
                }
              }
            }

            setKeyText('')
            if (activateNow) {
              const sw = await applyActiveSelection(targetRoute, modelId.trim())
              if (sw.ok) {
                setNotice({ kind: 'ok', text: `已启用 ${targetName}（默认模型：${sw.model}），返回对话即可直接使用` })
              } else {
                await loadState()
                setNotice({ kind: 'ok', text: `已保存 ${targetName} 密钥；${sw.message}` })
              }
            } else {
              await loadState()
              setNotice({ kind: 'ok', text: `已保存 ${targetName} 配置` })
            }
          } finally {
            setBusy(false)
          }
        }

        const ensurePartnerChannel = useCallback(async () => {
          const existing = partnerChannelRef.current
          if (existing && existing.url && existing.formToken) {
            try {
              const probe = await fetch(existing.url, { cache: 'no-store' })
              if (probe.ok) return existing
            } catch (e) {}
            partnerChannelRef.current = null
          }
          const bridge = typeof window !== 'undefined' ? window.__MEDIAR_SETUP_BRIDGE__ : null
          if (!bridge || typeof bridge.request !== 'function' || typeof bridge.setupPath !== 'function') {
            throw new Error('当前页面未连接本地安全通道，请在 mediar 独立桌面应用中使用此功能')
          }
          const jobFilePath = bridge.setupPath('setup-partner-llm.json')
          if (!jobFilePath) throw new Error('无法定位本地通道状态文件')
          const reqId = await bridge.request('partner-llm', [])
          if (!reqId) throw new Error('无法拉起端内账号通道，请稍后重试')
          const deadline = Date.now() + 9000
          while (Date.now() < deadline) {
            try {
              const r = await fetch('/api/file?path=' + encodeURIComponent(jobFilePath), { credentials: 'same-origin', cache: 'no-store' })
              if (r.ok) {
                const job = await r.json()
                if (job && job.id === reqId && job.state === 'waiting' && job.url && job.form_token) {
                  const ch = { url: job.url, formToken: job.form_token }
                  partnerChannelRef.current = ch
                  return ch
                }
                if (job && job.id === reqId && job.state === 'failed') {
                  throw new Error(job.error || '启动账号安全通道失败')
                }
              }
            } catch (err) {
              if (err && /启动账号安全通道失败/.test(err.message)) throw err
            }
            await new Promise(resolve => setTimeout(resolve, 120))
          }
          throw new Error('等待本地账号通道超时，请重试')
        }, [])

        const callPartnerOp = useCallback(async (op, extra = {}) => {
          const ch = await ensurePartnerChannel()
          const res = await fetch(ch.url, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ form_token: ch.formToken, op, ...extra }),
          })
          const doc = await res.json().catch(() => ({}))
          if (!res.ok || doc.ok === false) {
            if (res.status === 403) partnerChannelRef.current = null
            throw new Error(doc.error || `操作失败（HTTP ${res.status}）`)
          }
          if (doc.status) setPartnerLlm(doc.status)
          void pullAccountInfo()
          return doc
        }, [ensurePartnerChannel, pullAccountInfo])

        const handlePartnerLogin = async () => {
          const phone = partnerPhone.trim()
          const pwd = partnerPwd
          if (!/^1\d{10}$/.test(phone)) {
            setNotice({ kind: 'err', text: '请输入 11 位中国大陆手机号（支持与 mediar 相同或不同手机号）' })
            return
          }
          if (pwd.length < 8 || pwd.length > 32) {
            setNotice({ kind: 'err', text: '密码长度需为 8 至 32 位' })
            return
          }
          setPartnerBusy(true)
          setNotice(null)
          try {
            const doc = await callPartnerOp('login', { phone, password: pwd })
            setPartnerPwd('')
            const st = doc.status || {}
            const targetModel = (st.default_model_id || (Array.isArray(st.model_ids) && st.model_ids[0]) || '').trim()
            if (targetModel) setModelId(targetModel)
            let activated = false
            const deadline = Date.now() + 3600
            while (Date.now() < deadline) {
              await loadState()
              if (activateNow) {
                const cat = await sub.remote.session.modelCatalog().catch(() => null)
                const groups = (cat && cat.ok && cat.value && cat.value.groups) || []
                const pg = groups.find(g => g.id === (st.provider || 'urjarvis-bridge'))
                if (pg && Array.isArray(pg.models) && pg.models.length > 0) {
                  const chosen = targetModel && pg.models.some(m => m.id === targetModel) ? targetModel : pg.models[0].id
                  const sw = await applyActiveSelection(pg.id, chosen)
                  activated = sw.ok
                  break
                }
              } else {
                break
              }
              await new Promise(resolve => setTimeout(resolve, 350))
            }
            const mask = st.phone_masked || phone
            const qText = st.quota_remaining !== null && st.quota_remaining !== undefined ? `，剩余额度 ${st.quota_remaining}` : ''
            setNotice({
              kind: 'ok',
              text: activated
                ? `已登录算力账号 ${mask}${qText}，并设为默认模型，返回对话即可直接使用`
                : `已登录算力账号 ${mask}${qText}；已同步模型目录，可在下方点击「设为默认」切换使用`,
            })
          } catch (e) {
            setNotice({ kind: 'err', text: String(e && e.message ? e.message : e) })
          } finally {
            setPartnerBusy(false)
          }
        }

        const handlePartnerRefresh = async () => {
          setPartnerBusy(true)
          setNotice(null)
          try {
            const doc = await callPartnerOp('refresh')
            await loadState()
            const st = doc.status || {}
            setNotice({ kind: 'ok', text: `已刷新额度与模型目录（剩余额度：${st.quota_remaining ?? '—'}）` })
          } catch (e) {
            setNotice({ kind: 'err', text: String(e && e.message ? e.message : e) })
          } finally {
            setPartnerBusy(false)
          }
        }

        const handlePartnerLogout = async () => {
          setPartnerBusy(true)
          setNotice(null)
          try {
            await callPartnerOp('logout')
            setPartnerPwd('')
            await loadState()
            setNotice({ kind: 'ok', text: '已退出算力账号，若需切换其他手机号请重新登录' })
          } catch (e) {
            setNotice({ kind: 'err', text: String(e && e.message ? e.message : e) })
          } finally {
            setPartnerBusy(false)
          }
        }

        const visiblePresets = useMemo(() => {
          if (group === 'popular') return allPresets.filter(p => p.popular)
          if (group === 'cn') return allPresets.filter(p => p.group === 'cn' || p.id === 'custom-relay')
          if (group === 'global') return allPresets.filter(p => p.group === 'global' || p.id === 'custom-relay')
          return allPresets.filter(p => p.group === 'sponsor' || p.id === 'custom-relay')
        }, [allPresets, group])

        const candidateModels = useMemo(() => {
          if (preset.kind === 'sponsor-placeholder') return []
          const saved = snapshot.piAiProviders && snapshot.piAiProviders[preset.route]
          const savedIds = (saved && Array.isArray(saved.models) && saved.models.map(m => m.id).filter(Boolean)) || []
          const catGroup = (snapshot.catalogGroups || []).find(g => g.id === preset.route)
          const catIds = (catGroup && Array.isArray(catGroup.models) && catGroup.models.slice(0, 6).map(m => m.id).filter(Boolean)) || []
          return [...new Set([...discovered.slice(0, 8), ...(preset.models || []), ...savedIds, ...catIds])]
        }, [preset, discovered, snapshot.piAiProviders, snapshot.catalogGroups])

        const activeProvider = snapshot.defaultSel && snapshot.defaultSel.provider
        const activeModel = snapshot.defaultSel && snapshot.defaultSel.model
        const activeGroup = readyGroups.find(g => g.provider === activeProvider)
        const currentPresetReady = preset.kind !== 'sponsor-placeholder'
          && isRouteReady(preset.kind === 'custom-user' ? slugifyRoute(customName) : preset.route)

        return h('div', { ref: rootRef, className: 'mqf-root', 'data-mediar-quickfill': '1' },
          // 0. 本地隐私保障声明：自配 API Key 与接口地址仅存在本机电脑
          h('div', { className: 'mqf-privacy-bar', 'data-mediar-privacy-note': '1' },
            h('svg', {
              width: 15, height: 15, viewBox: '0 0 24 24', fill: 'none', stroke: 'currentColor', strokeWidth: 1.7,
              strokeLinecap: 'round', strokeLinejoin: 'round', 'aria-hidden': 'true',
              style: { flex: 'none', marginTop: 2, color: 'var(--dsw-alias-state-success-primary, #2a9d4b)' },
            },
            h('rect', { x: 4, y: 11, width: 16, height: 10, rx: 2 }),
            h('path', { d: 'M8 11V7a4 4 0 0 1 8 0v4' })),
            h('span', null,
              h('strong', { style: { color: 'var(--dsw-alias-label-primary)', fontWeight: 600 } }, '本地隐私保障：'),
              '您自行配置的 API Key 与接口地址仅保存在您自己的本地电脑，请求直连您指定的模型服务商，不会上传到互联网，mediar 也不会保存、转发或浏览。')),
          // 1. 顶部秒切状态栏
          readyGroups.length > 0
            ? h('div', { className: 'mqf-active-bar' },
                h('div', { style: { display: 'flex', alignItems: 'center', gap: 7, flexWrap: 'wrap', minWidth: 0 } },
                  h('span', { className: 'mqf-dot', style: { background: activeGroup ? '#2a9d4b' : '#c98a00' } }),
                  h('span', { style: { fontSize: 12, color: 'var(--dsw-alias-label-secondary)' } }, '当前默认：'),
                  h('strong', { style: { fontSize: 13, fontWeight: 600 } }, activeGroup ? activeGroup.name : (activeProvider || '未选择')),
                  activeGroup && activeGroup.models.length > 0
                    ? h('select', {
                        className: 'mqf-select',
                        style: { width: 'auto', maxWidth: 230, height: 26, fontSize: 12, padding: '0 8px' },
                        value: activeModel || activeGroup.models[0].id,
                        onChange: e => { void applyActiveSelection(activeGroup.provider, e.target.value) },
                      }, activeGroup.models.map(m => h('option', { key: m.id, value: m.id }, m.name || m.id)))
                    : null,
                ),
                h('div', { className: 'mqf-switch-pills' },
                  readyGroups.map(g => {
                    const isAct = g.provider === activeProvider
                    return h('button', {
                      key: g.provider,
                      type: 'button',
                      className: 'mqf-switch-pill',
                      'data-active': isAct ? 'true' : 'false',
                      title: isAct ? '当前正在使用' : `一键切换默认提供商为 ${g.name}`,
                      onClick: () => {
                        if (!isAct) void applyActiveSelection(g.provider, g.models[0] && g.models[0].id)
                      },
                    },
                    h('span', { className: 'mqf-dot', style: { background: '#2a9d4b' } }),
                    g.name,
                    isAct ? h('span', { style: { fontSize: 11, color: '#ff6a00' } }, '使用中') : null)
                  }),
                ),
              )
            : null,

          // 2. 主卡片（主流官方直连 + 自定义接口 + 赞助商预留广告位）
          h('div', { className: 'mqf-card' },
            h('div', { className: 'mqf-toolbar' },
              h('div', { className: 'mqf-tabs', role: 'tablist' },
                GROUPS.map(g => h('button', {
                  key: g.id,
                  type: 'button',
                  role: 'tab',
                  className: 'mqf-tab',
                  'data-selected': group === g.id ? 'true' : 'false',
                  onClick: () => setGroup(g.id),
                }, g.label)),
              ),
              h('button', {
                type: 'button',
                className: 'mqf-btn',
                style: { height: 28, fontSize: 12 },
                onClick: handleSmartPaste,
                title: '自动识别剪贴板里的 API Key、.env 配置或 ccswitch:// 导入链接',
              }, '智能粘贴导入'),
            ),

            // 4 列网格
            h('div', { className: 'mqf-grid' },
              visiblePresets.map(p => {
                const isPlaceholder = p.kind === 'sponsor-placeholder'
                const ready = !isPlaceholder && isRouteReady(p.route)
                const isActive = !isPlaceholder && activeProvider === p.route && ready
                const isSel = preset.id === p.id
                return h('button', {
                  key: p.id,
                  type: 'button',
                  className: 'mqf-preset',
                  'data-selected': isSel ? 'true' : 'false',
                  'data-sponsor': isPlaceholder ? 'placeholder' : (p.sponsorTag ? 'active' : 'none'),
                  'data-preset-id': p.id,
                  onClick: () => selectPreset(p),
                },
                h('div', { style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 4, width: '100%' } },
                  h('span', { style: { fontSize: 12.5, fontWeight: 600, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' } }, p.shortName),
                  isActive
                    ? h('span', { style: { fontSize: 10, padding: '0 4px', borderRadius: 4, background: 'rgba(255,106,0,0.16)', color: '#ff6a00', fontWeight: 600, flex: 'none' } }, '默认')
                    : p.kind === 'partner-account'
                      ? (ready
                          ? h('span', { className: 'mqf-dot', title: '已登录可用额度', style: { background: '#2a9d4b' } })
                          : h('span', {
                              style: {
                                fontSize: 10, padding: '0 4px', borderRadius: 4,
                                background: 'rgba(127,127,127,0.12)', color: 'var(--dsw-alias-label-secondary)', fontWeight: 500, flex: 'none',
                              },
                            }, '需登录'))
                      : p.sponsorTag
                        ? h('span', { className: 'mqf-sponsor-badge' }, p.sponsorTag)
                        : ready
                          ? h('span', { className: 'mqf-dot', title: '已保存密钥', style: { background: '#2a9d4b' } })
                          : null,
                ),
                h('span', { style: { fontSize: 11, color: 'var(--dsw-alias-label-tertiary)', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis', width: '100%' } }, p.sub))
              }),
            ),

            // 底部详情区：预留赞助广告位 / 算力账号互通卡片 / 极简 API 密钥填入表单
            preset.kind === 'sponsor-placeholder'
              ? h('div', {
                  className: 'mqf-form',
                  style: { borderStyle: 'dashed', borderColor: 'rgba(255, 169, 64, 0.3)', background: 'rgba(255, 169, 64, 0.03)' },
                },
                h('div', { style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8, flexWrap: 'wrap' } },
                  h('div', { style: { display: 'flex', alignItems: 'center', gap: 8 } },
                    h('span', { style: { fontSize: 13.5, fontWeight: 600 } }, preset.name),
                    h('span', { className: 'mqf-sponsor-badge' }, '虚位以待'),
                  ),
                  sponsorInquiryUrl
                    ? h('a', {
                        href: sponsorInquiryUrl,
                        target: '_blank',
                        rel: 'noopener noreferrer',
                        style: { fontSize: 12, color: '#ff6a00', textDecoration: 'none', fontWeight: 500 },
                      }, '了解合作详情 ↗')
                    : null,
                ),
                h('div', { style: { fontSize: 12, lineHeight: '19px', color: 'var(--dsw-alias-label-secondary)' } },
                  preset.desc + ' 若您手头已有其他兼容接口密钥，可直接点击上方「自定义接口」填入地址与密钥使用。'),
                h('div', { style: { display: 'flex', gap: 8 } },
                  h('button', {
                    type: 'button',
                    className: 'mqf-btn',
                    onClick: () => selectPreset(OFFICIAL_PRESETS.find(x => x.id === 'custom-relay')),
                  }, '去填自定义接口'),
                ))
              : preset.kind === 'partner-account'
                ? h('div', { className: 'mqf-form', 'data-mediar-partner-card': '1' },
                    h('div', { style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8, flexWrap: 'wrap' } },
                      h('div', { style: { display: 'flex', alignItems: 'center', gap: 8 } },
                        h('span', { style: { fontSize: 13.5, fontWeight: 600 } }, preset.name),
                        partnerLlm && partnerLlm.signed_in
                          ? h('span', {
                              style: {
                                fontSize: 11, padding: '1px 7px', borderRadius: 999,
                                background: 'rgba(42, 157, 75, 0.14)', color: 'var(--dsw-alias-state-success-primary, #2a9d4b)', fontWeight: 600,
                              },
                            }, `已登录 · ${partnerLlm.phone_masked || ''}`)
                          : h('span', {
                              style: {
                                fontSize: 11, padding: '1px 7px', borderRadius: 999,
                                background: 'rgba(127, 127, 127, 0.12)', color: 'var(--dsw-alias-label-secondary)',
                              },
                            }, '未登录（登录后可用额度）'),
                      ),
                    ),
                    h('div', { style: { fontSize: 11.5, lineHeight: '18px', color: 'var(--dsw-alias-label-secondary)' } },
                      '支持使用与 mediar 账号相同或不同手机号的贾维斯账号；无论是否同号，均需在此端内显式登录贾维斯账号后，才会拉取其 Token 额度与订阅模型用于对话消费。'),
                    partnerLlm && partnerLlm.signed_in
                      ? h('div', { style: { display: 'flex', flexDirection: 'column', gap: 8 } },
                          h('div', {
                            style: {
                              display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 10, flexWrap: 'wrap',
                              padding: '8px 10px', borderRadius: 7, background: 'var(--dsw-alias-bg-layer-1, rgba(255,255,255,0.03))',
                              fontSize: 12,
                            },
                          },
                            h('span', null, `订阅套餐：${partnerLlm.plan || '按量/订阅'}`),
                            h('span', null, `剩余额度：${partnerLlm.quota_remaining !== null && partnerLlm.quota_remaining !== undefined ? partnerLlm.quota_remaining : '—'}`),
                            h('span', null, `可用模型：${Array.isArray(partnerLlm.models) ? partnerLlm.models.length : 0} 个`),
                          ),
                          Array.isArray(partnerLlm.models) && partnerLlm.models.length > 0
                            ? h('div', { style: { display: 'flex', alignItems: 'center', gap: 5, flexWrap: 'wrap' } },
                                h('span', { style: { fontSize: 11.5, color: 'var(--dsw-alias-label-secondary)' } }, '订阅模型：'),
                                partnerLlm.models.slice(0, 6).map(m => h('button', {
                                  key: m.id,
                                  type: 'button',
                                  className: 'mqf-chip',
                                  'data-selected': modelId === m.id ? 'true' : 'false',
                                  onClick: () => setModelId(m.id),
                                }, m.label || m.name || m.id)),
                              )
                            : null,
                          h('div', { style: { display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' } },
                            h('button', {
                              type: 'button',
                              className: 'mqf-btn mqf-btn-primary',
                              disabled: partnerBusy,
                              onClick: async () => {
                                setPartnerBusy(true)
                                setNotice(null)
                                try {
                                  const sw = await applyActiveSelection(preset.route, modelId || partnerLlm.default_model_id || '')
                                  if (sw.ok) setNotice({ kind: 'ok', text: `已将贾维斯算力（${sw.model}）设为默认模型` })
                                  else setNotice({ kind: 'err', text: sw.message || '请先等待模型目录同步完成或点击刷新' })
                                } finally {
                                  setPartnerBusy(false)
                                }
                              },
                            }, '设为当前默认模型'),
                            h('button', {
                              type: 'button',
                              className: 'mqf-btn',
                              disabled: partnerBusy,
                              onClick: handlePartnerRefresh,
                            }, partnerBusy ? '刷新中…' : '刷新额度与模型'),
                            h('button', {
                              type: 'button',
                              className: 'mqf-btn',
                              disabled: partnerBusy,
                              onClick: handlePartnerLogout,
                            }, '退出 / 切换手机号'),
                          ),
                        )
                      : h('div', { style: { display: 'flex', flexDirection: 'column', gap: 8 } },
                          h('div', { style: { display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 8 } },
                            h('input', {
                              className: 'mqf-input',
                              type: 'tel',
                              autoComplete: 'off',
                              'data-mediar-partner-phone': '1',
                              placeholder: '输入贾维斯账号 11 位手机号（支持不同手机号）',
                              value: partnerPhone,
                              onChange: e => setPartnerPhone(e.target.value),
                            }),
                            h('div', { style: { display: 'flex', gap: 6, alignItems: 'center' } },
                              h('input', {
                                className: 'mqf-input',
                                type: showPartnerPwd ? 'text' : 'password',
                                autoComplete: 'off',
                                'data-mediar-partner-password': '1',
                                placeholder: '输入账号密码（8-32 位）',
                                value: partnerPwd,
                                onChange: e => setPartnerPwd(e.target.value),
                              }),
                              h('button', {
                                type: 'button',
                                className: 'mqf-btn',
                                onClick: () => setShowPartnerPwd(v => !v),
                              }, showPartnerPwd ? '隐藏' : '显示'),
                            ),
                          ),
                          h('div', { style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8, flexWrap: 'wrap' } },
                            h('label', { style: { display: 'inline-flex', alignItems: 'center', gap: 5, cursor: 'pointer', fontSize: 11.5, color: 'var(--dsw-alias-label-secondary)' } },
                              h('input', {
                                type: 'checkbox',
                                checked: activateNow,
                                onChange: e => setActivateNow(e.target.checked),
                              }),
                              '登录后立即设为当前默认模型',
                            ),
                            h('button', {
                              type: 'button',
                              className: 'mqf-btn mqf-btn-primary',
                              disabled: partnerBusy,
                              'data-mediar-partner-login': '1',
                              onClick: handlePartnerLogin,
                            }, partnerBusy ? '正在登录并同步额度…' : '登录并拉取额度与模型'),
                          ),
                        ),
                    notice
                      ? h('div', {
                          role: 'status',
                          style: {
                            fontSize: 12,
                            lineHeight: '18px',
                            padding: '7px 10px',
                            borderRadius: 7,
                            background: notice.kind === 'ok' ? 'rgba(42, 157, 75, 0.14)' : 'rgba(217, 48, 37, 0.14)',
                            color: notice.kind === 'ok' ? 'var(--dsw-alias-state-success-primary, #3ec464)' : 'var(--dsw-alias-state-error-primary, #ff6b6b)',
                          },
                        }, notice.text)
                      : null,
                  )
              : h('div', { className: 'mqf-form' },
                  h('div', { style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8, flexWrap: 'wrap' } },
                    h('div', { style: { display: 'flex', alignItems: 'center', gap: 8 } },
                      h('span', { style: { fontSize: 13.5, fontWeight: 600 } }, preset.name),
                      preset.sponsorTag
                        ? h('span', { className: 'mqf-sponsor-badge' }, preset.sponsorTag)
                        : null,
                      h('span', {
                        style: {
                          fontSize: 11, padding: '1px 7px', borderRadius: 999,
                          border: '0.5px solid var(--dsw-alias-border-l2)', color: 'var(--dsw-alias-label-secondary)',
                        },
                      }, preset.kind === 'deepseek'
                        ? 'DeepSeek 原生'
                        : (PROTOCOLS.find(x => x.id === protocol) || PROTOCOLS[0]).label.split('（')[0]),
                      currentPresetReady
                        ? h('span', { style: { fontSize: 11, color: '#2a9d4b' } }, '● 已配密钥')
                        : null,
                    ),
                    preset.keyUrl
                      ? h('a', {
                          href: preset.keyUrl,
                          target: '_blank',
                          rel: 'noopener noreferrer',
                          style: { fontSize: 12, color: '#ff6a00', textDecoration: 'none', fontWeight: 500 },
                        }, preset.sponsorTag ? '领取专属密钥 / 优惠 ↗' : '获取 API Key ↗')
                      : null,
                  ),

                  preset.promoNote
                    ? h('div', { style: { fontSize: 11.5, color: '#ffa940' } }, preset.promoNote)
                    : null,

                  preset.kind === 'custom-user'
                    ? h('div', { style: { display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 8 } },
                        h('input', {
                          className: 'mqf-input',
                          type: 'text',
                          placeholder: '名称（如：自建网关）',
                          value: customName,
                          onChange: e => setCustomName(e.target.value),
                        }),
                        h('select', {
                          className: 'mqf-select',
                          value: protocol,
                          onChange: e => setProtocol(e.target.value),
                        }, PROTOCOLS.map(pt => h('option', { key: pt.id, value: pt.id }, pt.label))),
                      )
                    : null,

                  preset.altEndpoints && preset.altEndpoints.length > 0
                    ? h('div', { style: { display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' } },
                        h('span', { style: { fontSize: 11.5, color: 'var(--dsw-alias-label-secondary)' } }, '线路：'),
                        preset.altEndpoints.map(ep => h('button', {
                          key: ep.url,
                          type: 'button',
                          className: 'mqf-chip',
                          'data-selected': baseURL === ep.url ? 'true' : 'false',
                          onClick: () => setBaseURL(ep.url),
                        }, ep.label)),
                      )
                    : null,

                  h('div', { style: { display: 'flex', gap: 6, alignItems: 'center' } },
                    h('input', {
                      className: 'mqf-input',
                      type: showKey ? 'text' : 'password',
                      autoComplete: 'off',
                      spellCheck: false,
                      'data-mediar-quickfill-key': '1',
                      placeholder: currentPresetReady ? '已保存密钥（留空可直接切换模型，输入新值则覆盖）' : `粘贴 ${preset.shortName} 的 API 密钥（sk-...）`,
                      value: keyText,
                      onChange: e => setKeyText(e.target.value),
                    }),
                    h('button', {
                      type: 'button',
                      className: 'mqf-btn',
                      onClick: () => setShowKey(v => !v),
                    }, showKey ? '隐藏' : '显示'),
                    h('button', {
                      type: 'button',
                      className: 'mqf-btn mqf-btn-primary',
                      disabled: busy,
                      'data-mediar-quickfill-save': '1',
                      onClick: handleSave,
                    }, busy
                      ? '保存中…'
                      : (!keyText.trim() && currentPresetReady && activateNow ? '设为默认' : '保存并启用')),
                  ),

                  h('div', { style: { display: 'flex', flexDirection: 'column', gap: 6 } },
                    h('div', { style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8, flexWrap: 'wrap' } },
                      h('div', { style: { display: 'flex', alignItems: 'center', gap: 5, flexWrap: 'wrap' } },
                        h('span', { style: { fontSize: 11.5, color: 'var(--dsw-alias-label-secondary)' } }, '默认模型：'),
                        candidateModels.length > 0
                          ? candidateModels.slice(0, 4).map(m => h('button', {
                              key: m,
                              type: 'button',
                              className: 'mqf-chip',
                              'data-selected': modelId === m ? 'true' : 'false',
                              onClick: () => setModelId(m),
                            }, m))
                          : h('span', { style: { fontSize: 11.5, color: 'var(--dsw-alias-label-tertiary)' } }, '保存后自动加载内置模型目录'),
                      ),
                      h('button', {
                        type: 'button',
                        className: 'mqf-btn',
                        style: { height: 24, padding: '0 8px', fontSize: 11 },
                        disabled: probing || (!keyText.trim() && !currentPresetReady),
                        onClick: handleProbeModels,
                      }, probing ? '测速中…' : '测速拉取模型'),
                    ),
                    preset.modelHint
                      ? h('div', { style: { fontSize: 11, color: 'var(--dsw-alias-label-tertiary)' } }, preset.modelHint)
                      : null,
                    (preset.kind !== 'catalog' || modelId)
                      ? h('input', {
                          className: 'mqf-input',
                          style: { height: 29, fontSize: 12 },
                          type: 'text',
                          placeholder: '或手动输入模型 ID / 推理接入点 ep-xxxx',
                          value: modelId,
                          onChange: e => setModelId(e.target.value),
                        })
                      : null,
                  ),

                  showEndpoint || preset.kind === 'custom-user'
                    ? h('div', { style: { display: 'flex', flexDirection: 'column', gap: 6 } },
                        h('input', {
                          className: 'mqf-input',
                          style: { height: 30, fontSize: 12 },
                          type: 'url',
                          placeholder: protocol === 'anthropic-messages' ? '接口地址：https://your-relay.example.com' : '接口地址：https://your-relay.example.com/v1（输入域名自动补 /v1）',
                          value: baseURL,
                          onChange: e => setBaseURL(e.target.value),
                        }),
                      )
                    : null,

                  h('div', { style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8, flexWrap: 'wrap', fontSize: 11.5, color: 'var(--dsw-alias-label-tertiary)' } },
                    h('label', { style: { display: 'inline-flex', alignItems: 'center', gap: 5, cursor: 'pointer', color: 'var(--dsw-alias-label-secondary)' } },
                      h('input', {
                        type: 'checkbox',
                        checked: activateNow,
                        onChange: e => setActivateNow(e.target.checked),
                      }),
                      '保存后立即切换为当前默认模型',
                    ),
                    !showEndpoint && preset.kind !== 'custom-user'
                      ? h('span', { style: { display: 'inline-flex', alignItems: 'center', gap: 6 } },
                          h('span', null, baseURL || preset.baseURL),
                          h('button', {
                            type: 'button',
                            style: { border: 'none', background: 'none', color: 'var(--dsw-alias-label-secondary)', fontSize: 11.5, cursor: 'pointer', padding: 0, textDecoration: 'underline' },
                            onClick: () => setShowEndpoint(true),
                          }, '改地址'),
                        )
                      : null,
                  ),

                  notice
                    ? h('div', {
                        role: 'status',
                        style: {
                          fontSize: 12,
                          lineHeight: '18px',
                          padding: '7px 10px',
                          borderRadius: 7,
                          background: notice.kind === 'ok' ? 'rgba(42, 157, 75, 0.14)' : 'rgba(217, 48, 37, 0.14)',
                          color: notice.kind === 'ok' ? 'var(--dsw-alias-state-success-primary, #3ec464)' : 'var(--dsw-alias-state-error-primary, #ff6b6b)',
                        },
                      }, notice.text)
                    : null,
                ),
          ),
        )
      }

      sub.slots.inject('settings.models.footer', () =>
        sub.slots.register({ name: 'settings.models.footer', id: 'mediar-model-quick-fill', order: -10 }, QuickFillPanel))
    })
  }

  return {
    mount,
    PRESETS: OFFICIAL_PRESETS,
    SPONSOR_SLOTS: DEFAULT_SPONSOR_SLOTS,
    mergePresetsWithSponsors,
    parseClipboardPayload,
    normalizeBaseUrl,
    deriveKeyRef,
  }
}
