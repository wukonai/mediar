// mediar 在贾维斯 网页界面里的卡片（架构方案第二步「贾维斯里的剪辑工作台」第一刀，决策记录 #62）。
// 给 mcp__mediar__* 每个工具注册一个 tool.call.toolview：改片工具显示改了哪条、改前 → 改后、前后两帧画面、这一步的质检；
// 读的工具一行摘要。点「详情」看完整结果。不依赖任何贾维斯客户端包（只用页面给的 react），贾维斯的 ModuleLoader 格式，
// 不用构建；make_bundle.py 把它放进接入包，插件页装上就有，不用重编贾维斯。颜色只用主题变量 --dsw-alias-*，跟着明暗主题走。
window.__ModuleLoader__.load({
  id: '@mediar/urjarvis-mediar',
  factory(require) {
    const React = require('react')
    const h = React.createElement
    const PREFIX = 'mcp__mediar__'
    const KIND = 'mediar'   // 右栏「mediar 剪辑」视图（决策记录 #64）
    const TOOLS_KIND = 'mediar-tools'   // 右栏「mediar 工具」：做封面、查稿子、拆参考视频、预留按钮（开发文档 S-9）
    // mediar-mcp 每次调完工具写的状态文件。可分发的接入包（make_bundle.py --dist）里由贾维斯在这台机器上算出来、经同步配置
    // statePath 给过来（Host 一半 index.js 声明成 .volatile()）；开发版接入包生成时直接填成本机记录目录里的 state.json
    const STATE = null /*__MEDIAR_STATE__*/
    // 可分发的接入包：各平台运行时（core 必装的组件）一共多大，按 packaging/components.json 生成时填；不知道的平台没有
    const RUNTIME_SIZES = {} /*__MEDIAR_RUNTIME_SIZES__*/
    // 形态 1（mediar 独立版，接入包 --mode standalone）：侧边栏底部的账号按钮由 mediar 占（贾维斯的账号插件在壳里关了），
    // 显示账号和 Hub 钱包的余额。形态 3 里那个位置是贾维斯的账号，不占。make_bundle.py 生成时填。
    const LAUNCHER = false /*__MEDIAR_LAUNCHER__*/
    const api = {
      openTab: null,
      config: null,
      form: null,
      openOnboarding: null,
      openSettings: null,
      send: null,
      openFolder: null,
      primitives: null,
      reactDom: null,
      remote: null,
      credentials: null,
      settings: null,
      session: null,
      _llmListeners: new Set(),
      notifyLlmChange() {
        for (const fn of this._llmListeners) {
          try { fn() } catch (e) {}
        }
      },
    }
    // 同步配置的一项：贾维斯老版本没有同步配置、开发版接入包不声明，读不到就是 undefined
    const synced = key => {
      try { const ref = api.config && api.config[key]; return ref && typeof ref.get === 'function' ? ref.get() : undefined } catch (e) { return undefined }
    }
    const statePath = () => synced('statePath') || STATE
    const accountPath = () => { const s = statePath(); return s ? s.replace(/state\.json$/, 'account.json') : null }
    // 这台机器上的 mediar 运行时：{ ok, via: runtime|path, version, home, plat }；开发版接入包没有这一项（null）
    const runtimeInfo = () => synced('runtime') || null
    // 工具 → 卡片上的动作名（creator 看得懂的说法）
    const LABELS = {
      timeline_overview: '看时间线', find_elements: '找元素', set_text: '改字', emphasize: '标重点', set_number: '改数字卡',
      add_quote_bar: '加金句条', check_quality: '整体质检', strike_card: '划掉卡', captions_from_words: '建字幕轨', retime: '改时间',
      shift_animation: '挪动画', move_element: '挪位置', delete_element: '删除', split_caption: '拆字幕', merge_captions: '并字幕',
      replace_all: '全片换字', set_style: '改样式', number_card: '数字卡', list_card: '目录卡', source_line: '来源行',
      footage_text: '实拍上的字', undo: '撤销', undo_skill: '撤销更早的一步', redo: '重做', history: '看历史', preview_frame: '看画面',
      inspect_element: '看细节', locate_words: '找念到的时刻', import_word_timing: '导入逐字时间', editor_context: '看编辑器选中了什么',
      suggest_edits: '找可以加的', set_default_font: '改默认字体', open_project: '打开工程', save: '存盘',
      mediar_account: 'mediar 账号', mediar_runtime: 'mediar 组件', mediar_status: '体检', create_cover: '做封面', create_video: '出片', rerender_scene: '重渲一段',
      synthesize_voice: '配音', generate_avatar: '数字人', generate_illustrations: '示意图',
      plan_video: '排分镜', check_script: '查稿子', check_cover: '查封面', review_video: '审片', mix_audio: '混音',
      dissect_reference_video: '拆参考片', configure_providers: '配置服务', list_providers: '看服务',
      list_creator_playbooks: '看打法', list_creator_presets_96: '看风格预设', create_publish_pack: '发布包',
      prepare_user_footage: '看素材', capture_web_evidence: '截官网', interview: '需求访谈', configure_brand: '品牌档案',
      render_engine_a: '出片', render_engine_s: '出片',
      check_topic: '核选题', topic_cards: '选题库', publish_ledger: '发布账本', review_performance: '数据复盘',
    }
    // 收费工具被拒时，mediar-mcp 的报错是「[code] 对创作者说的话 下一步：给 agent 的操作」（studio/auth/gate.py，开发文档 A-9）。
    // 卡片上显示「对创作者说的话」；GATE_TEXT 只在取不到时兜底
    // [editor_missing] 是这台电脑上还没有编辑器（开发文档 S-7），格式一样，卡片上给「装 mediar 编辑器」按钮
    // [image_unconfigured]、[wallet_insufficient] 是 AI 图生成不了（studio/providers/image.py，开发文档 G-1），格式一样，卡片上给按钮
    // [cost_confirm_required] 是生成示意图前的报价（studio/illustrations.py）：卡片上给「同意生成」「不生成」，替创作者说一句
    const GATE_RE = /\[(login_required|no_active_entitlement|lease_expired|hub_unreachable|editor_missing|image_unconfigured|wallet_insufficient|cost_confirm_required)\]/
    const GATE_TEXT = {
      login_required: '要先连接 mediar 账号（只连一次）：跟我说「连接 mediar 账号」，或者等我自动发起。',
      no_active_entitlement: '这个 mediar 账号没有能用的订阅：开通后再说一遍刚才的要求。',
      lease_expired: '太久没联网，mediar 的离线授权过期了：联网后再说一遍。',
      hub_unreachable: '这次没连上 mediar 服务器，过一会儿再说一遍。',
      editor_missing: '这台电脑上还没有 mediar 编辑器：跟我说「装 mediar 编辑器」，装好就能接着改。',
      image_unconfigured: '还没有能用的生图服务，这张 AI 图没法生成。',
      wallet_insufficient: 'mediar 钱包的余额不够这次生成。',
      cost_confirm_required: '生成示意图要花钱，先问过你再生成。',
    }
    const GATE_STATUS = { login_required: '要连接账号', no_active_entitlement: '要开通订阅', lease_expired: '要联网', hub_unreachable: '连不上服务器',
      editor_missing: '要装编辑器', image_unconfigured: '要配生图服务', wallet_insufficient: '余额不够', cost_confirm_required: '等你同意' }
    function gateSay(block, gate) {
      const t = textOf(block)
      const i = t.indexOf('[' + gate + '] ')
      if (i < 0) return GATE_TEXT[gate]
      const say = t.slice(i + gate.length + 3).split(' 下一步：')[0].trim()
      return say || GATE_TEXT[gate]
    }
    // 只认 http(s) 网址，别的（javascript: 之类）一律不画成链接
    function safeUrl(u) { return typeof u === 'string' && /^https?:\/\/[^\s]+$/i.test(u) ? u : null }
    const C = {
      text: 'var(--dsw-alias-label-primary, inherit)', dim: 'var(--dsw-alias-label-secondary, #888)', faint: 'var(--dsw-alias-label-tertiary, #999)',
      border: 'var(--dsw-alias-border-l2, rgba(127,127,127,.25))', bg: 'var(--dsw-alias-bg-layer-1, transparent)',
      ok: 'var(--dsw-alias-state-success-primary, #2a9d4b)', warn: 'var(--dsw-alias-state-warn-primary, #c98a00)',
      err: 'var(--dsw-alias-state-error-primary, #d93025)',
      brand: '#ff6a00',   // mediar 自己的标志色（品牌标记，不跟主题走）
    }

    // 页面给的共享模块里可能没有这一个（老版本贾维斯）：没有就用自己画的
    function optional(req, id) { try { return req(id) } catch (e) { return null } }

    function textOf(block) {
      return (block && block.content ? block.content : []).filter(c => c && c.type === 'text').map(c => c.text || '').join('\n')
    }
    function parse(block) {
      try { return JSON.parse(textOf(block)) } catch (e) { return null }   // 不是 JSON（出错信息、旧版本）：按文字显示
    }
    function argsOf(props) {
      const raw = props.block && props.block.call && props.block.call.argsRaw
      try { return raw ? JSON.parse(raw) : (props.block && props.block.args && typeof props.block.args === 'object' ? props.block.args : {}) } catch (e) { return {} }
    }
    function short(v, n) {
      n = n || 48
      if (v == null) return ''
      if (typeof v === 'string') return v.length > n ? v.slice(0, n) + '…' : v
      if (typeof v === 'number') return String(v)
      if (Array.isArray(v) && v.length === 2 && v.every(x => typeof x === 'number')) return v[0] + '–' + v[1] + ' 秒'
      if (Array.isArray(v)) return v.map(x => short(x, 20)).join('、').slice(0, n)
      if (typeof v === 'object' && 'text' in v) return short(v.text, n) + (v.time ? '（' + short(v.time) + '）' : '')
      const s = JSON.stringify(v)
      return s.length > n ? s.slice(0, n) + '…' : s
    }
    function count(x) { return Array.isArray(x) ? x.length : (x && typeof x === 'object' ? Object.keys(x).length : 0) }

    // 读的工具：一行摘要
    function summary(tool, d, args) {
      if (!d || typeof d !== 'object') return ''
      switch (tool) {
        case 'timeline_overview': return (d.duration_s ? d.duration_s + ' 秒，' : '') + count(d.elements) + ' 个元素'
        case 'find_elements': return '「' + short(d.query || args.text, 20) + '」找到 ' + count(d.matches) + ' 处'
        case 'inspect_element': return (d.id || '') + ' ' + (d.role || '') + ' ' + short(d.texts, 30)
        case 'check_quality': return 'fail ' + count(d.fail) + ' 条 · warn ' + count(d.warn) + ' 条'
        case 'suggest_edits': return count(d.suggestions) + ' 条建议'
        case 'preview_frame': return '第 ' + (d.seconds != null ? d.seconds : (args.seconds != null ? args.seconds : '?')) + ' 秒：画面上 ' + count(d.visible) + ' 个元素'
        case 'locate_words': return '「' + short(args.text || args.words, 16) + '」' + count(d.hits || d.matches) + ' 处'
        case 'history': return count(d.undo || d.skills || d.history) + ' 个技能可撤'
        case 'editor_context': return d.selection ? '选中 ' + short(d.selection, 30) : (d.playhead_s != null ? '播放头 ' + d.playhead_s + ' 秒' : '')
        case 'save': return d.saved_to ? '存到 ' + short(String(d.saved_to).split(/[\\/]/).pop(), 40) : ''
        case 'open_project': return short(d.opened || d.project, 40)
        case 'create_cover': return d.covers ? count(d.covers) + ' 张：' + Object.keys(d.covers).join('、') : ''
        case 'check_script': return 'fail ' + count(d.fails) + ' 条 · warn ' + count(d.warns) + ' 条'
        case 'create_publish_pack': return count(d.platforms) + ' 个平台：' + (d.platforms || []).map(p => p.name).join('、')
        case 'check_topic': return d.verdict ? short(d.verdict, 40) + (d.one_thing ? '　' + short(d.one_thing, 50) : '') : (d.pass_rule ? short(d.pass_rule, 80) : '')
        case 'topic_cards': return Array.isArray(d.cards) ? count(d.cards) + ' 张' + (d.picked ? '，定了要做：' + short(d.picked.one_thing, 40) : '')
          : d.topic ? (d.topic.status_name ? d.topic.status_name + '：' : '') + short(d.topic.one_thing, 60) : ''
        case 'publish_ledger': return Array.isArray(d.works) ? count(d.works) + ' 条' + (count(d.due) ? '，' + count(d.due) + ' 条该读数了' : '')
          : d.next_change ? '下一期要改：' + short(d.next_change.text, 80)
            : d.work ? '《' + short(d.work.title, 30) + '》' + (d.window ? ' · ' + d.window + ' 的数记下了' : '')
              : d.removed ? '删了《' + short(d.removed.title, 30) + '》' : (typeof d.works === 'number' ? d.works + ' 条，' + (d.with_data || 0) + ' 条有数' : '')
        case 'review_performance': return (d.work ? '《' + short(d.work.title, 24) + '》' + (d.window ? ' · ' + d.window : '') + '　' : '') + short(d.say, 160)
        case 'mediar_runtime': {
          const j = d.job
          const core = j && String(j.components) === 'core'
          if (j && j.state === 'running') return (core ? '正在更新 mediar：' : '正在装 ' + (j.component || '') + '：') + mb(j.got) + (j.total ? ' / ' + mb(j.total) : '')
          if (j && j.state === 'done') return core ? 'mediar ' + j.latest + ' 装好了，重开 mediar 以后用上' : '装好了 ' + (j.done || []).join('、')
          const comps = d.components || []
          const up = d.update && d.update.available
            ? (d.update.required ? '；' + d.update.required.text + '，请更新到 ' : '；有新版本 ') + d.update.latest : ''
          return comps.map(c => c.name + (c.installed ? ' ' + c.installed : c.installable ? ' 没装' : ' 还不能装')).join('，') + up
        }
        default: return ''
      }
    }

    function mb(n) { return n ? Math.round(n / 1e6) + ' MB' : '0 MB' }

    function gateOf(block) {
      const m = block && block.isError ? GATE_RE.exec(textOf(block)) : null
      return m ? m[1] : null
    }

    function status(block, d, tool) {
      if (gateOf(block)) return { color: C.warn, mark: '!', text: GATE_STATUS[gateOf(block)] }
      if (block.isError) return { color: C.err, mark: '✗', text: '出错' }
      if (tool === 'mediar_runtime' && d && d.job) {
        const core = String(d.job.components) === 'core'
        if (d.job.state === 'running') return { color: C.warn, mark: '…', text: core ? '正在更新' : '正在装' }
        if (d.job.state === 'done') return { color: C.ok, mark: '✓', text: core ? '更新好了' : '装好了' }
      }
      if (tool === 'mediar_runtime' && d && d.update && d.update.available) return { color: C.warn, mark: '!', text: d.update.required ? '要更新' : '有新版本' }
      if (tool === 'mediar_account' && d && typeof d === 'object') {
        if (d.pending) return { color: C.warn, mark: '…', text: '等你在浏览器里确认' }
        if (d.connected && d.entitled) return { color: C.ok, mark: '✓', text: '已连接' }
        if (d.connected) return { color: C.warn, mark: '!', text: '已连接，没有订阅' }
        return { color: C.dim, mark: '·', text: '没连接' }
      }
      if (!d || typeof d !== 'object') return { color: C.dim, mark: '·', text: '' }
      if (d.code === 'interview_required') return { color: C.warn, mark: '?', text: '先和你确认几件事' }
      if (tool === 'interview') return d.question ? { color: C.warn, mark: '?', text: '等你选' }
        : d.stage_done ? { color: C.ok, mark: '✓', text: '这一段定了' } : { color: C.dim, mark: '·', text: d.awaiting_agent ? '在想候选' : '' }
      if (tool === 'check_script') return count(d.fails) ? { color: C.err, mark: '✗', text: '查出 ' + count(d.fails) + ' 条要改' }
        : count(d.warns) ? { color: C.warn, mark: '!', text: count(d.warns) + ' 条提醒' } : { color: C.ok, mark: '✓', text: '没查出问题' }
      if (tool === 'create_cover') return d.ok ? { color: C.ok, mark: '✓', text: '做好了' } : { color: C.warn, mark: '!', text: '做好了，质检有提醒' }
      if (tool === 'check_topic') return !d.verdict ? { color: C.dim, mark: '·', text: '' }
        : d.ok ? { color: C.ok, mark: '✓', text: '过线，可以做' } : { color: C.err, mark: '✗', text: '先别做，' + count(d.fails) + ' 处没过' }
      if (tool === 'review_performance') {
        // verdict 是云端明说的结论种类；「数不够」不能画成「都过了」
        const v = d.verdict || (d.thin ? 'thin' : d.weakest ? 'fix' : 'no_data')
        return v === 'thin' ? { color: C.dim, mark: '·', text: '播放太少，只记数' }
          : v === 'fix' && d.weakest ? { color: C.warn, mark: '!', text: '先改：' + short(d.weakest.name, 16) }
            : v === 'all_pass' ? { color: C.ok, mark: '✓', text: '几关都过了' }
              : { color: C.dim, mark: '·', text: '数不够，先不下结论' }
      }
      if (tool === 'topic_cards' || tool === 'publish_ledger') return d.warning ? { color: C.warn, mark: '!', text: '有一条提醒' }
        : { color: C.ok, mark: '✓', text: d.topic || d.work || d.next_change || d.removed ? '记下了' : '' }
      if (tool === 'create_publish_pack') return count(d.fails) ? { color: C.err, mark: '✗', text: '排好了，' + count(d.fails) + ' 条要先改' }
        : count(d.warns) ? { color: C.warn, mark: '!', text: '排好了，' + count(d.warns) + ' 条提醒' } : { color: C.ok, mark: '✓', text: '排好了' }
      const qa = d.qa || {}
      if (d.ok === false && d.done) return { color: C.warn, mark: '!', text: '改了，质检新出问题' }
      if (d.ok === false) return { color: C.err, mark: '✗', text: '没改成' }
      if (count(qa.fail)) return { color: C.err, mark: '✗', text: '质检 fail ' + count(qa.fail) + ' 条' }
      if (count(qa.this_step)) return { color: C.warn, mark: '!', text: '新出 ' + count(qa.this_step) + ' 条提醒' }
      if (d.ok === true || d.skill) return { color: C.ok, mark: '✓', text: '改好了' }
      return { color: C.ok, mark: '✓', text: '' }
    }

    // 技能层改片以后截的前后两帧（frame_before / frame_after，决策记录 #63）：经贾维斯网页端自己的 /api/file?path= 显示，
    // 同源、带登录 cookie，图片不进模型；点图在右栏预览里打开。读不了（文件没了、文件权限不让读）就只显示路径
    function fileUrl(path) {
      try { return new URL('api/file?path=' + encodeURIComponent(path), document.baseURI).toString() } catch (e) { return null }
    }
    function Shot(props) {
      const [broken, setBroken] = React.useState(false)
      const fr = props.frame
      if (!fr || !fr.path) return null
      const url = fileUrl(fr.path)
      const cap = h('div', { style: { color: C.faint, fontSize: 12, marginBottom: 2 } }, props.label + (fr.seconds != null ? ' · 第 ' + fr.seconds + ' 秒' : ''))
      const open = () => { if (props.openFile) props.openFile(fr.path) }
      const body = broken || !url
        ? h('button', { type: 'button', onClick: open, style: { all: 'unset', cursor: 'pointer', color: C.dim, fontSize: 12, overflowWrap: 'anywhere' } }, fr.path)
        : h('img', {
          src: url, alt: props.label, onError: () => setBroken(true), onClick: open, title: '点开大图',
          style: { display: 'block', width: '100%', aspectRatio: '16 / 9', objectFit: 'cover', borderRadius: 6, border: '1px solid ' + C.border, cursor: 'zoom-in', background: '#000' },
        })
      return h('div', { style: { flex: '1 1 0', minWidth: 0 }, 'data-mediar-frame': props.label }, cap, body)
    }

    // 一张图（封面、验收图）：按原比例放下，读不了就只显示路径
    function Picture(props) {
      const [broken, setBroken] = React.useState(false)
      const url = props.path ? fileUrl(props.path) : null
      if (!props.path) return null
      const open = () => { if (props.openFile) props.openFile(props.path) }
      return h('div', { style: { minWidth: 0 }, 'data-mediar-picture': props.label },
        h('div', { style: { color: C.faint, fontSize: 12, marginBottom: 2 } }, props.label),
        broken || !url
          ? h('button', { type: 'button', onClick: open, style: { all: 'unset', cursor: 'pointer', color: C.dim, fontSize: 12, overflowWrap: 'anywhere' } }, props.path)
          : h('img', { src: url, alt: props.label, onError: () => setBroken(true), onClick: open, title: '点开大图',
            style: { display: 'block', maxWidth: '100%', maxHeight: props.maxHeight || 220, objectFit: 'contain', borderRadius: 6, border: '1px solid ' + C.border, cursor: 'zoom-in' } }))
    }

    // 右栏「mediar 剪辑」：最近一帧、工程、质检、技能历史、元素表；每 2 秒读一次 state.json（同样经 /api/file）
    const ROLE_ORDER = ['字幕', '舞台组件', '金句条', '插入镜头字卡', '来源角标', '插入镜头', '背景镜头', '面板压暗']
    // 隔 ms 毫秒读一次 mediar-mcp 写的 JSON 文件（经贾维斯的 /api/file）；文件还没有时 err 是 'empty'
    function usePolledJson(path, ms) {
      const [st, setSt] = React.useState(null)
      const [err, setErr] = React.useState(null)
      React.useEffect(() => {
        if (!path) { setErr('接入包没有填状态文件的位置（重新跑 make_bundle.py）'); return undefined }
        let alive = true
        const tick = async () => {
          try {
            const r = await fetch(fileUrl(path), { cache: 'no-store', credentials: 'same-origin' })
            if (!alive) return
            if (r.ok) { setSt(await r.json()); setErr(null) } else setErr(r.status === 404 ? 'empty' : '读不了 ' + path + '（' + r.status + '）')
          } catch (e) { if (alive) setErr(String(e)) }
        }
        tick()
        const t = setInterval(tick, ms)
        return () => { alive = false; clearInterval(t) }
      }, [path, ms])
      return [st, err]
    }
    function usePolledState() { return usePolledJson(statePath(), 2000) }
    function Section(props) {
      const [open, setOpen] = React.useState(props.open !== false)
      return h('div', { style: { marginTop: 12 } },
        h('button', { type: 'button', onClick: () => setOpen(!open), style: { all: 'unset', cursor: 'pointer', fontWeight: 600, fontSize: 13, color: C.text } },
          (open ? '▾ ' : '▸ ') + props.title + (props.count != null ? '（' + props.count + '）' : '')),
        open ? h('div', { style: { marginTop: 4 } }, props.children) : null)
    }
    // 右栏里点元素：在对话输入框的光标处插入「V7#14「牌桌上坐着董事会」」，好接着说要怎么改；点步骤旁的「撤销」：
    // 替创作者发一句「撤销第 n 步「…」」（不动输入框里正在写的字），agent 按编号 undo_skill（决策记录 #65）
    function Panel(props) {
      const [st, err] = usePolledState()
      const editable = props.useInput ? props.useInput(x => x && (x.phase === 'plain' || x.phase === 'claimed')) : false
      const insert = text => {
        const ia = props.inputActions
        if (!ia || !ia.insertText) return
        if (ia.insertText(text, ia.captureInsertion())) { if (props.focusComposer) props.focusComposer() }
      }
      const say = text => {
        if (props.sendNow && props.sendNow(text)) return
        const ia = props.inputActions
        if (ia && ia.setDraft && ia.submit) { ia.setDraft(text); ia.submit() }
      }
      const wrap = { padding: '12px 14px', fontSize: 13, color: C.text, overflow: 'auto', height: '100%', boxSizing: 'border-box' }
      const rt = runtimeInfo()
      if (!st && rt && rt.ok === false) {
        const mb = RUNTIME_SIZES[rt.plat] ? '（约 ' + Math.ceil(RUNTIME_SIZES[rt.plat] / 1048576) + ' MB）' : ''
        return h('div', { style: wrap, 'data-mediar-panel': 'no-runtime' },
          h('div', { style: { fontWeight: 600, marginBottom: 6 } }, 'mediar 剪辑'),
          h('p', { style: { margin: '6px 0', lineHeight: '22px' } }, '需要安装 mediar 运行时' + mb + '。'),
          h('p', { style: { margin: '6px 0', lineHeight: '22px', color: C.dim } },
            '这台电脑上还没有 mediar 运行时（找过 ' + (rt.home || '~/.mediar') + '/runtime/core 和 PATH 里的 mediar 命令）。'
            + '装好以后重启贾维斯，出片、改片、封面这些功能就能用了。'))
      }
      if (!st) {
        return h('div', { style: wrap, 'data-mediar-panel': 'empty' },
          h('div', { style: { fontWeight: 600, marginBottom: 6 } }, 'mediar 剪辑'),
          h('div', { style: { color: C.dim } }, err && err !== 'empty' ? err : '还没有剪辑动作。在对话里让 agent 打开工程或改片，这里会显示当前画面、改过的步骤和时间线。'))
      }
      const els = st.elements || []
      const groups = {}
      for (const e of els) (groups[e.role] = groups[e.role] || []).push(e)
      const roles = Object.keys(groups).sort((a, b) => (ROLE_ORDER.indexOf(a) + 99) % 99 - (ROLE_ORDER.indexOf(b) + 99) % 99)
      const qa = st.qa || {}
      const proj = String(st.project || '').split(/[\\/]/).pop()
      const hist = (st.history || []).slice().reverse()
      return h('div', { style: wrap, 'data-mediar-panel': 'state' },
        h('div', { style: { display: 'flex', gap: 8, alignItems: 'center' } },
          h('span', { style: { color: '#fff', background: C.brand, borderRadius: 4, padding: '0 6px', fontSize: 11, fontWeight: 600, lineHeight: '18px' } }, 'mediar'),
          h('span', { style: { fontWeight: 600 } }, proj || '（没有工程）'),
          h('span', { style: { color: C.faint, marginLeft: 'auto', fontSize: 12 } }, (st.duration_s ? st.duration_s + ' 秒 · ' : '') + els.length + ' 个元素')),
        h('div', { style: { color: C.faint, fontSize: 12, marginTop: 2 } },
          st.desktop ? '连着编辑器窗口（存盘由你在编辑器里按）' : (st.save_to ? '改完自动存到 ' + String(st.save_to).split(/[\\/]/).pop() : '')),
        st.frame && st.frame.path ? h('div', { style: { marginTop: 10 } },
          h(Shot, { frame: st.frame, label: '当前画面' + (st.frame.skill ? ' · ' + st.frame.skill : ''), openFile: api.openFile })) : null,
        h('div', { style: { display: 'flex', gap: 12, marginTop: 10, fontSize: 12 } },
          h('span', { style: { color: qa.fail ? C.err : C.ok } }, '质检 fail ' + (qa.fail || 0)),
          h('span', { style: { color: qa.warn ? C.warn : C.dim } }, 'warn ' + (qa.warn || 0)),
          st.last && st.last.skill ? h('span', { style: { color: C.dim, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' } }, '最近：' + st.last.skill) : null),
        h(Section, { title: '改过的步骤', count: hist.length },
          hist.length ? hist.map(x => h('div', { key: x.n, style: { display: 'flex', gap: 6, lineHeight: '20px', color: x.undoable ? C.text : C.faint }, 'data-mediar-step': x.n },
            h('span', { style: { color: C.faint, minWidth: 24 } }, '#' + x.n), h('span', { style: { overflowWrap: 'anywhere', flex: '1 1 auto' } }, x.skill + (x.undoable ? '' : '（撤不回了）')),
            x.undoable && editable ? h('button', {
              type: 'button', title: '让 agent 撤销这一步（后面的步骤按原样重做）', 'data-mediar-undo': x.n,
              onClick: () => say('撤销第 ' + x.n + ' 步「' + x.skill + '」'),
              style: { all: 'unset', cursor: 'pointer', color: C.dim, fontSize: 12, flex: 'none' },
            }, '撤销') : null))
            : h('div', { style: { color: C.dim } }, '还没有改过')),
        h(Section, { title: '时间线', count: els.length, open: true },
          roles.map(role => h(Section, { key: role, title: role, count: groups[role].length, open: role === '字幕' || role === '舞台组件' || role === '金句条' },
            groups[role].map(e => h('div', {
              key: e.id, 'data-mediar-element': e.id, title: editable ? '点一下：在输入框里插入这个元素，接着说要怎么改' : undefined,
              onClick: editable ? () => insert(e.id + (e.texts && e.texts.length ? '「' + short(e.texts, 24) + '」' : '') + ' ') : undefined,
              style: { display: 'flex', gap: 6, lineHeight: '20px', cursor: editable ? 'pointer' : 'default', borderRadius: 4 },
            },
              h('span', { style: { color: C.faint, minWidth: 52, flex: 'none' } }, e.id),
              h('span', { style: { color: C.faint, minWidth: 82, flex: 'none' } }, (e.start_s != null ? e.start_s.toFixed(2) : '') + '–' + (e.end_s != null ? e.end_s.toFixed(2) : '')),
              h('span', { style: { overflowWrap: 'anywhere' } }, short(e.texts, 40))))))))
    }
    // 设置里的「mediar 账号」（开发文档 S-4 的客户端一半）：读 mediar-mcp 写的 <记录目录>/account.json（不含令牌和一次性链接），
    // 显示连没连、账号、套餐、离线能用到几时、正在等确认的验证码、上一次被拒时的话；按钮打开账号中心网页（在那里登录、开通、
    // 续费，也能退出某一台电脑）。连接和断开在对话里说：设置页不经模型，也不碰 mediar 的登录凭据。
    function yuan(v) {
      const n = Number(v)
      if (!isFinite(n)) return ''
      const m = Math.abs(n)
      return '¥' + (m >= 100 ? n.toFixed(0) : m >= 0.01 || n === 0 ? n.toFixed(2) : n.toFixed(3))
    }
    function when(sec) {
      if (!sec) return ''
      try { return new Date(sec * 1000).toLocaleString('zh-CN', { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit' }) } catch (e) { return '' }
    }
    function LicenseActivateCard(props) {
      const [formToken, setFormToken] = React.useState(props.formToken || '')
      const [urls, setUrls] = React.useState({})
      const [code, setCode] = React.useState('')
      const [lic, setLic] = React.useState('')
      const [showOffline, setShowOffline] = React.useState(false)
      const [busy, setBusy] = React.useState(false)
      const [err, setErr] = React.useState('')
      const [msg, setMsg] = React.useState('')

      React.useEffect(() => {
        if (props.formToken) setFormToken(props.formToken)
      }, [props.formToken])

      React.useEffect(() => {
        if (!props.url || typeof fetch !== 'function') return
        let alive = true
        fetch(props.url + (props.url.includes('?') ? '&' : '?') + 'format=json', { cache: 'no-store' })
          .then(r => r.json())
          .then(doc => {
            if (!alive || !doc) return
            if (doc.form_token) setFormToken(doc.form_token)
            if (doc.urls) setUrls(doc.urls)
          })
          .catch(() => {})
        return () => { alive = false }
      }, [props.url])

      const postOp = async (op, extra) => {
        if (!props.url) return
        setBusy(true); setErr(''); setMsg('')
        try {
          let ft = formToken
          if (!ft) {
            const g = await fetch(props.url + (props.url.includes('?') ? '&' : '?') + 'format=json', { cache: 'no-store' }).then(r => r.json()).catch(() => ({}))
            ft = (g && g.form_token) || ''
            if (ft) setFormToken(ft)
          }
          const r = await fetch(props.url, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ form_token: ft, op, ...(extra || {}) }),
          })
          const doc = await r.json().catch(() => ({}))
          if (!r.ok || doc.ok === false) {
            setErr(doc.error || '操作未成功，请核对后重试')
            setBusy(false)
            return
          }
          setMsg(doc.message || '已完成')
          if ((doc.done || (doc.status && doc.status.entitled)) && props.onActivated) {
            props.onActivated(doc.status || {})
          }
        } catch (e) {
          setErr('连接本机授权通道失败：' + String((e && e.message) || e))
        } finally {
          setBusy(false)
        }
      }

      const regUrl = safeUrl((urls && (urls.market_url || urls.register_url)) || (props.comm && (props.comm.market_url || props.comm.register_url)))
      const regLabel = (urls && urls.register_label) || (props.comm && props.comm.register_label) || '前往软件商城注册领试用 / 购买订阅 ↗'
      const inputStyle = {
        display: 'block', boxSizing: 'border-box', width: '100%', height: 32, padding: '0 10px',
        border: '1px solid ' + C.border, borderRadius: 7,
        background: 'var(--dsw-alias-bg-layer-2, rgba(127,127,127,0.06))',
        color: C.text, font: 'inherit', fontFamily: 'ui-monospace, Menlo, Consolas, monospace', fontSize: 12.5,
      }
      const btnPrim = {
        height: 32, padding: '0 13px', borderRadius: 7, border: 0,
        background: C.brand, color: '#fff', font: 'inherit', fontSize: 12.5, fontWeight: 600,
        cursor: busy ? 'default' : 'pointer', opacity: busy ? 0.6 : 1, whiteSpace: 'nowrap',
      }
      const btnSub = {
        height: 32, padding: '0 12px', borderRadius: 7, border: '1px solid ' + C.border,
        background: 'transparent', color: C.text, font: 'inherit', fontSize: 12.5, fontWeight: 500,
        cursor: busy ? 'default' : 'pointer', whiteSpace: 'nowrap',
      }

      return h('div', {
        'data-mediar-license-card': '1',
        style: {
          marginTop: 8, padding: '12px 13px', borderRadius: 10,
          border: '1px solid ' + C.border, background: C.bg, fontSize: 13, color: C.text,
        },
      },
      h('div', { style: { fontSize: 12, lineHeight: '18px', color: C.dim, marginBottom: 10 } },
        '本机应用内安全通道：授权码与凭据仅加密保存在您自己的本地电脑，全程不弹出外部浏览器填写。'),
      h('div', { style: { display: 'flex', gap: 8, alignItems: 'center' } },
        h('input', {
          type: 'text',
          'data-mediar-lic-code': '1',
          placeholder: '输入正版授权码',
          value: code,
          onChange: e => setCode(e.target.value),
          style: { ...inputStyle, flex: 1 },
        }),
        h('button', {
          type: 'button',
          'data-mediar-lic-submit': '1',
          disabled: busy || !code.trim(),
          onClick: () => postOp('code', { code }),
          style: btnPrim,
        }, busy ? '校验中…' : '激活授权码')),
      h('div', { style: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 10, marginTop: 10 } },
        h('button', {
          type: 'button',
          'data-mediar-lic-sync': '1',
          disabled: busy,
          onClick: () => postOp('sync'),
          style: btnSub,
        }, '我已注册登录，一键同步激活'),
        regUrl
          ? h('a', {
              href: regUrl,
              target: '_blank',
              rel: 'noopener noreferrer',
              style: { fontSize: 12, color: C.brand, textDecoration: 'none', fontWeight: 500 },
            }, regLabel)
          : null,
        h('button', {
          type: 'button',
          onClick: () => setShowOffline(v => !v),
          style: { marginLeft: 'auto', border: 0, background: 'none', color: C.dim, font: 'inherit', fontSize: 12, cursor: 'pointer', padding: 0, textDecoration: 'underline' },
        }, showOffline ? '收起离线凭据' : '导入离线 .lic 凭据')),
      showOffline
        ? h('div', { style: { marginTop: 10 } },
            h('textarea', {
              rows: 3,
              'data-mediar-lic-offline': '1',
              placeholder: '粘贴离线 / 批量体验 .lic 凭据文本…',
              value: lic,
              onChange: e => setLic(e.target.value),
              style: { ...inputStyle, height: 'auto', padding: '7px 10px' },
            }),
            h('div', { style: { display: 'flex', justifyContent: 'flex-end', marginTop: 6 } },
              h('button', {
                type: 'button',
                disabled: busy || !lic.trim(),
                onClick: () => postOp('offline', { lic }),
                style: btnSub,
              }, '导入离线凭据')))
        : null,
      err ? h('div', { style: { marginTop: 8, padding: '6px 9px', borderRadius: 6, background: 'rgba(217,48,37,0.14)', color: C.err, fontSize: 12.5 } }, err) : null,
      msg ? h('div', { style: { marginTop: 8, padding: '6px 9px', borderRadius: 6, background: 'rgba(42,157,75,0.14)', color: C.ok, fontSize: 12.5 } }, msg) : null)
    }

    function LicenseActivateModal(props) {
      const doClose = async () => {
        try {
          if (props.url && props.formToken && typeof fetch === 'function') {
            await fetch(props.url, {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ form_token: props.formToken, op: 'cancel' }),
            })
          }
        } catch (e) {}
        if (props.onClosed) props.onClosed()
      }
      const overlay = h('div', {
        role: 'dialog',
        'aria-modal': 'true',
        'aria-label': '激活 mediar 云服务授权',
        'data-mediar-license-modal': '1',
        style: {
          position: 'fixed', inset: 0, zIndex: 2000, display: 'flex', alignItems: 'center', justifyContent: 'center',
          background: 'rgba(0, 0, 0, 0.54)', padding: 16,
        },
      },
      h('div', {
        style: {
          width: 'min(540px, calc(100vw - 32px))', maxHeight: 'calc(100vh - 48px)', overflowY: 'auto',
          borderRadius: 14, border: '1px solid var(--dsw-alias-border-l2, rgba(127,127,127,0.22))',
          background: 'var(--dsw-alias-bg-layer-1, #1e1e1e)', color: C.text,
          boxShadow: '0 18px 48px rgba(0, 0, 0, 0.36)', padding: '18px 20px', boxSizing: 'border-box',
        },
      },
      h('div', { style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 10, marginBottom: 4 } },
        h('div', { style: { display: 'flex', alignItems: 'center', gap: 9 } },
          h(MediarIcon, { size: 22 }),
          h('span', { style: { fontSize: 16, fontWeight: 600 } }, '激活 mediar 云服务授权')),
        h('button', {
          type: 'button',
          'aria-label': '关闭',
          onClick: doClose,
          style: { all: 'unset', cursor: 'pointer', padding: '2px 6px', fontSize: 18, color: C.dim, lineHeight: 1 },
        }, '×')),
      h(LicenseActivateCard, {
        url: props.url,
        formToken: props.formToken,
        comm: props.comm,
        onActivated: () => { if (props.onClosed) props.onClosed() },
      })))
      const RD = api.reactDom
      return RD && typeof RD.createPortal === 'function' ? RD.createPortal(overlay, document.body) : overlay
    }

    function CommercialAccountControls(props) {
      const a = props.account || {}
      const comm = a.commercial || {}
      const [licMine, setLicMine] = React.useState(null)
      const [syncMine, setSyncMine] = React.useState(null)
      const licJob = useJob('license', licMine)
      const syncJob = useJob('license-sync', syncMine)
      const snap = useForm()
      const canReq = !!(LAUNCHER && api.form && snap.writable)
      const marketUrl = safeUrl(comm.market_url || a.account_center)
      const registerUrl = safeUrl(comm.register_url)
      const portalUrl = licJob && licJob.state === 'pending' && safeUrl(licJob.url) ? licJob.url : null
      const btnPrimary = { display: 'inline-flex', alignItems: 'center', justifyContent: 'center', padding: '7px 15px', borderRadius: 8,
        background: C.brand, color: '#fff', textDecoration: 'none', fontWeight: 600, fontSize: 13, border: 0, cursor: 'pointer', font: 'inherit' }
      const btnGhost = { display: 'inline-flex', alignItems: 'center', justifyContent: 'center', padding: '6px 13px', borderRadius: 8,
        background: 'transparent', color: C.text, textDecoration: 'none', fontWeight: 500, fontSize: 13, border: '1px solid ' + C.border, cursor: 'pointer', font: 'inherit' }
      return h('div', { style: { marginTop: 12 }, 'data-mediar-commercial-controls': '1' },
        comm.fingerprint_short ? Row('设备码', comm.fingerprint_short + '（' + (comm.mode_label || '未激活') + '）', C.dim) : null,
        comm.days_left != null && a.entitled ? Row('有效期', '剩余 ' + comm.days_left + ' 天', comm.days_left <= 7 ? C.warn : C.ok) : null,
        h('div', { style: { display: 'flex', flexWrap: 'wrap', gap: 8, marginTop: 12, alignItems: 'center' } },
          canReq
            ? h('button', {
                type: 'button', 'data-mediar-action': 'license',
                onClick: async () => { setLicMine(await request('license', ['inline'])) },
                style: btnPrimary,
              }, a.entitled ? '授权管理 / 更换授权码' : '免费注册试用 / 激活授权')
            : (registerUrl || marketUrl ? h('a', { href: registerUrl || marketUrl, target: '_blank', rel: 'noopener noreferrer', style: btnPrimary }, comm.register_label || '前往软件商城注册领试用 ↗') : null),
          canReq && !a.entitled
            ? h('button', {
                type: 'button', 'data-mediar-action': 'license-sync',
                disabled: !!(syncMine && syncJob && syncJob.state === 'running'),
                onClick: async () => { setSyncMine(await request('license-sync')) },
                style: btnGhost,
              }, syncJob && syncJob.state === 'running' ? '正在同步…' : '我已注册登录，一键同步激活')
            : null,
          marketUrl
            ? h('a', {
                href: marketUrl, target: '_blank', rel: 'noopener noreferrer', 'data-mediar-account-center': '1',
                style: btnGhost,
              }, comm.market_label || '前往软件商城了解详情与订阅 ↗')
            : null),
        portalUrl
          ? h(LicenseActivateModal, {
              url: portalUrl,
              formToken: licJob.form_token,
              comm,
              onClosed: () => { setLicMine(null); void request('status') },
            })
          : null,
        syncJob && syncJob.id === syncMine && syncJob.state === 'done'
          ? h('div', { style: { marginTop: 8, color: C.ok, fontSize: 13 } }, syncJob.say || '同步激活成功！')
          : null,
        syncJob && syncJob.id === syncMine && syncJob.state === 'failed'
          ? h('div', { style: { marginTop: 8, color: C.warn, fontSize: 12.5 } }, syncJob.error || '尚未检测到绑定授权，请先点击「免费注册试用」完成网页登录。')
          : null,
        h('div', { style: { color: C.faint, fontSize: 12, marginTop: 10, lineHeight: '19px' } },
          '说明：不登录 mediar 云服务也可在「设置 → 模型」填入您自己的模型 API，免费使用贾维斯办公浏览器与通用智能体能力；开通云服务后解锁全套核心 AI 视频出片、封面与精剪工具。'))
    }

    function AccountSection() {
      const [a, err] = usePolledJson(accountPath(), 3000)
      const btn = { display: 'inline-block', padding: '6px 14px', borderRadius: 6, background: C.brand, color: '#fff', textDecoration: 'none', fontWeight: 600, fontSize: 13 }
      const p = (text, color) => h('p', { style: { margin: '6px 0', color: color || C.text, lineHeight: '22px' } }, text)
      let body
      if (!a) {
        body = p(err === 'empty' || !err ? '还没读到 mediar 的状态：稍候片刻或开一个对话即可刷新。' : err, C.dim)
      } else if (a.commercial) {
        const lines = []
        if (!a.enforce) lines.push(p('这里的 mediar 不校验订阅（开发模式），所有功能都能用。', C.dim))
        if (!a.entitled) {
          lines.push(p(a.connected ? '当前设备的 mediar 云服务授权已到期或尚未生效。' : '尚未登录激活 mediar 云服务。核心 AI 视频制作工具需激活试用或订阅后解锁。'))
        } else {
          lines.push(Row('账号', a.user || '已激活设备'))
          lines.push(Row('套餐', a.plan_name || a.plan || 'mediar 云服务'))
          if (a.offline_until) lines.push(Row('离线', '断网容灾可用至 ' + when(a.offline_until), C.dim))
        }
        if (a.last_denial && a.last_denial.say) lines.push(Row('提示', short(a.last_denial.say, 240), C.warn))
        lines.push(h(CommercialAccountControls, { key: 'comm', account: a }))
        body = h('div', null, lines)
      } else {
        const lines = []
        const center = safeUrl(a.account_center)
        if (!a.enforce) lines.push(p('这里的 mediar 不校验订阅（开发模式），所有功能都能用。', C.dim))
        if (!a.connected) {
          lines.push(p(a.enforce ? '还没连接 mediar 账号。出片、做封面这些功能要连接并订阅后才能用。' : '没有连接 mediar 账号。'))
          lines.push(p('连接：在对话里说「连接 mediar 账号」，mediar 会给你一个网址和验证码，在浏览器里确认就好，只连一次。', C.dim))
        } else if (a.entitled) {
          lines.push(Row('账号', a.user || ''))
          lines.push(Row('套餐', a.plan_name || a.plan || '有效'))
          if (a.offline_until) lines.push(Row('离线', '不联网也能用到 ' + when(a.offline_until), C.dim))
          if (a.renew_days) lines.push(Row('续费', '订阅还有 ' + a.renew_days + ' 天到期，在账号中心续费，时间接着往后加', C.warn))
        } else {
          lines.push(Row('账号', a.user || ''))
          lines.push(Row('套餐', '没有能' + (a.where || '在这里') + '用的订阅', C.warn))
        }
        // Hub 钱包（S-8）：形态 1 的对话、mediar 的配音和生图扣的都是它；mediar-mcp 在后台半分钟查一次
        const w = a.connected && a.wallet
        if (w) {
          const held = Number(w.held_cny) > 0 ? '（' + yuan(w.held_cny) + ' 正在用）' : ''
          lines.push(h('div', { 'data-mediar-wallet': '1' }, Row('余额', yuan(w.available_cny) + ' 可用' + held, Number(w.available_cny) > 0 ? C.text : C.warn)))
        }
        const pend = a.pending
        const url = pend && safeUrl(pend.verification_url)
        if (url && (!pend.expires_at || pend.expires_at * 1000 > Date.now())) {
          lines.push(h('div', { style: { marginTop: 10, padding: '8px 10px', border: '1px dashed ' + C.border, borderRadius: 6 }, 'data-mediar-pending': '1' },
            h('div', { style: { color: C.dim, fontSize: 12 } }, '正在等你在浏览器里确认连接，核对页面上的验证码和这里一样：'),
            h('div', { style: { fontFamily: 'ui-monospace, Menlo, Consolas, monospace', fontSize: 20, fontWeight: 700, letterSpacing: 2, margin: '6px 0' } }, pend.user_code || ''),
            h('a', { href: url, target: '_blank', rel: 'noopener noreferrer', style: btn }, '在浏览器里打开')))
        }
        if (a.last_denial && a.last_denial.say) lines.push(Row('上一次', short(a.last_denial.say, 240), C.warn))
        if (center) {
          lines.push(h('div', { style: { marginTop: 12 } },
            h('a', { href: center, target: '_blank', rel: 'noopener noreferrer', style: btn, 'data-mediar-account-center': '1' },
              a.connected && !a.entitled ? '打开账号中心开通' : '打开账号中心'),
            h('div', { style: { color: C.faint, fontSize: 12, marginTop: 6 } },
              '在账号中心开通、续费、看订单，也能退出某一台电脑（网页上要登录）。' + (a.connected ? '断开这台电脑：在对话里说「断开 mediar 账号」。' : ''))))
        }
        body = h('div', null, lines)
      }
      return h('div', { 'data-mediar-settings': 'account', style: { color: C.text, fontSize: 14 } },
        h('div', { style: { fontSize: 16, fontWeight: 600, marginBottom: 4 } }, 'mediar 账号'),
        h('div', { style: { color: C.dim, fontSize: 13, marginBottom: 12 } },
          LAUNCHER ? '对话、出片、做封面、配音用的 mediar 账号、订阅和余额。' : '出片、做封面、配音这些功能用的 mediar 账号和订阅。'),
        body, h(ExternalMcpSection), h(OnboardingAgain), h(SupportExport))
    }

    const FALLBACK_MCP_CLIENTS = [
      { id: 'workbuddy', label: 'WorkBuddy（腾讯）', region: 'cn', site_url: 'https://www.workbuddy.cn', detected: false, installed: false, path: '~/.workbuddy/mcp.json', setup_tip: '写入 ~/.workbuddy/mcp.json；打开 WorkBuddy「连接器管理」信任/启用（或重启客户端）即可一句话出片。' },
      { id: 'dumate', label: '百度搭子 DuMate', region: 'cn', site_url: 'https://www.dumate.cn', detected: false, installed: false, path: '~/.dumate/mcp.json', setup_tip: '支持一键写入本地配置；也可点「复制配置」在百度搭子左侧「连接应用 → 添加 → JSON 导入」粘贴。' },
      { id: 'qwen-work', label: '千问办公', region: 'cn', site_url: 'https://www.aliyun.com/product/qwenwork', detected: false, installed: false, path: '~/.qwenwork/mcp.json', setup_tip: '支持一键写入本地配置；也可点「复制配置」在千问办公「扩展 → 连接器 → + 添加 → 粘贴 JSON 配置」粘贴。' },
      { id: 'doubao-work', label: '豆包工作（字节）', region: 'cn', site_url: 'https://www.doubao.com/work', detected: false, installed: false, path: '~/.doubao/mcp.json', setup_tip: '支持一键写入本地配置；也可点「复制配置」在豆包工作「技能 · 连接器 · 伙伴 → 新建自定义连接器」粘贴。' },
      { id: 'kimi-work', label: 'Kimi Work', region: 'cn', site_url: 'https://www.kimi.com', detected: false, installed: false, path: '~/.kimi-code/mcp.json', setup_tip: '写入 ~/.kimi-code/mcp.json；也可点「复制配置」在 Kimi Work 插件/连接器中导入，新开会话即生效。' },
      { id: 'chatgpt', label: 'ChatGPT', region: 'global', site_url: 'https://chatgpt.com', detected: false, installed: false, path: '~/.codex/config.toml', setup_tip: '写入 ~/.codex/config.toml（ChatGPT 桌面端 / Codex 通用）；重启客户端或在 Settings → MCP servers 启用即可。' },
      { id: 'claude-code', label: 'Claude Code', region: 'global', site_url: 'https://claude.ai/code', detected: false, installed: false, path: '~/.claude.json', setup_tip: '写入 ~/.claude.json 并同步 mediar 技能包；新开 Claude Code 会话即可在对话中直接调用。' },
      { id: 'antigravity', label: 'Antigravity', region: 'global', site_url: 'https://antigravity.google', detected: false, installed: false, path: '~/.gemini/config/mcp_config.json', setup_tip: '写入 ~/.gemini/config/mcp_config.json；在 Antigravity 右上角「⋯ → MCP Servers」刷新或新开会话即可调用。' },
    ]

    function ExternalMcpSection() {
      const [st] = usePolledJson(setupPath('setup.json'), 3000)
      const [instMine, setInstMine] = React.useState(null)
      const [unMine, setUnMine] = React.useState(null)
      const [activeClient, setActiveClient] = React.useState('')
      const [copiedId, setCopiedId] = React.useState('')
      const instJob = useJob('mcp-install', instMine)
      const unJob = useJob('mcp-uninstall', unMine)
      const snap = useForm()
      const canReq = !!(LAUNCHER && api.form && snap.writable)
      const rows = (st && Array.isArray(st.mcp_clients) && st.mcp_clients.length >= 8) ? st.mcp_clients : FALLBACK_MCP_CLIENTS
      const box = { marginTop: 18, paddingTop: 12, borderTop: '1px solid ' + C.border }
      const busy = Boolean((instMine && (!instJob || instJob.state === 'running')) || (unMine && (!unJob || unJob.state === 'running')))
      const latestJob = (instJob && instJob.id === instMine) ? instJob : ((unJob && unJob.id === unMine) ? unJob : null)
      const mcpBtn = { display: 'inline-flex', alignItems: 'center', justifyContent: 'center', borderRadius: 6, border: '1px solid ' + C.border, background: 'transparent', cursor: 'pointer', font: 'inherit', fontWeight: 600 }
      const cnRows = rows.filter(r => r.region !== 'global')
      const globalRows = rows.filter(r => r.region === 'global')

      const copyTextFor = (row) => {
        if (row.snippet) return row.snippet
        if (row.id === 'chatgpt' || row.id === 'codex') return '[mcp_servers.mediar]\ncommand = "mediar"\nargs = ["mcp"]\n'
        const item = row.id === 'claude-code' ? { type: 'stdio', command: 'mediar', args: ['mcp'] } : { command: 'mediar', args: ['mcp'] }
        return JSON.stringify({ mcpServers: { mediar: item } }, null, 2) + '\n'
      }

      const renderRow = (row) => {
        const isBusy = busy && activeClient === row.id
        const isCopied = copiedId === row.id
        const badgeText = row.installed ? (row.stale ? '路径需更新' : '已接入') : (row.detected ? '检测到客户端' : '可快速接入')
        const badgeColor = row.installed ? (row.stale ? C.warn : C.ok) : (row.detected ? C.brand : C.faint)
        return h('div', {
          key: row.id,
          'data-mediar-mcp-row': row.id,
          style: {
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            gap: 12,
            flexWrap: 'wrap',
            padding: '10px 12px',
            borderRadius: 8,
            border: '1px solid ' + C.border,
            background: 'var(--dsw-alias-bg-layer-2, rgba(127, 127, 127, 0.04))',
          },
        },
          h('div', { style: { minWidth: 0, flex: '1 1 260px' } },
            h('div', { style: { display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' } },
              h('span', { style: { fontWeight: 600, fontSize: 13, color: C.text } }, row.label),
              h('span', { style: { fontSize: 11.5, fontWeight: 600, color: badgeColor } }, badgeText),
              row.site_url
                ? h('a', {
                    href: row.site_url,
                    target: '_blank',
                    rel: 'noopener noreferrer',
                    'data-mediar-mcp-site': row.id,
                    style: { fontSize: 11.5, color: C.faint, textDecoration: 'none' },
                  }, '官网 ↗')
                : null),
            h('div', { style: { fontSize: 11.5, color: C.faint, marginTop: 2, overflowWrap: 'anywhere', fontFamily: 'ui-monospace, Menlo, Consolas, monospace' } }, row.path),
            row.setup_tip ? h('div', { style: { fontSize: 11.5, color: C.dim, marginTop: 3, lineHeight: '17px' } }, row.setup_tip) : null),
          h('div', { style: { display: 'flex', gap: 8, alignItems: 'center', flexShrink: 0, flexWrap: 'wrap' } },
            canReq
              ? h('button', {
                  type: 'button',
                  'data-mediar-mcp-install': row.id,
                  disabled: busy,
                  onClick: async () => {
                    setActiveClient(row.id)
                    setUnMine(null)
                    setInstMine(await request('mcp-install', [row.id]))
                  },
                  style: {
                    ...mcpBtn,
                    padding: '5px 11px',
                    fontSize: 12,
                    borderColor: row.installed ? C.border : C.brand,
                    color: row.installed ? C.text : C.brand,
                    opacity: busy ? 0.6 : 1,
                  },
                }, isBusy ? '处理中…' : (row.installed ? '更新接入' : '一键接入'))
              : h('code', { style: { fontSize: 11.5, color: C.dim } }, row.command || ('mediar mcp install --client ' + row.id)),
            h('button', {
              type: 'button',
              'data-mediar-mcp-copy': row.id,
              onClick: async () => {
                try {
                  if (typeof navigator !== 'undefined' && navigator.clipboard && navigator.clipboard.writeText) {
                    await navigator.clipboard.writeText(copyTextFor(row))
                    setCopiedId(row.id)
                    setTimeout(() => setCopiedId(cur => (cur === row.id ? '' : cur)), 2000)
                  }
                } catch (_) {}
              },
              style: { ...mcpBtn, padding: '5px 10px', fontSize: 12, color: isCopied ? C.ok : C.dim, borderColor: isCopied ? C.ok : C.border },
            }, isCopied ? '已复制 ✓' : '复制配置'),
            canReq && row.installed
              ? h('button', {
                  type: 'button',
                  'data-mediar-mcp-uninstall': row.id,
                  disabled: busy,
                  onClick: async () => {
                    setActiveClient(row.id)
                    setInstMine(null)
                    setUnMine(await request('mcp-uninstall', [row.id]))
                  },
                  style: { ...mcpBtn, padding: '5px 10px', fontSize: 12, color: C.dim, opacity: busy ? 0.6 : 1 },
                }, '移除')
              : null))
      }

      const renderGroup = (title, items) => items.length
        ? h('div', { style: { marginTop: 10 } },
            h('div', { style: { fontSize: 12, fontWeight: 600, color: C.dim, marginBottom: 6 } }, title),
            h('div', { style: { display: 'flex', flexDirection: 'column', gap: 8 } }, items.map(renderRow)))
        : null

      return h('div', { style: box, 'data-mediar-external-mcp': '1' },
        h('div', { style: { fontWeight: 600, fontSize: 13 } }, '连接其他 AI 助手（MCP 第三形态）'),
        h('div', { style: { color: C.dim, fontSize: 12.5, marginTop: 4, lineHeight: '19px' } },
          '把 mediar 本地制片与云服务工具一键接入常用 AI 工作台：国内支持 WorkBuddy、百度搭子、千问办公、豆包工作、Kimi Work；国外支持 ChatGPT、Claude Code、Antigravity。'),
        renderGroup('国内办公与创作智能体（5）', cnRows),
        renderGroup('国外主流智能体（3）', globalRows),
        latestJob && latestJob.state === 'done' && latestJob.say
          ? h('div', { style: { marginTop: 8, fontSize: 12.5, color: C.ok }, 'data-mediar-mcp-feedback': 'done' }, latestJob.say)
          : null,
        latestJob && latestJob.state === 'failed'
          ? h('div', { style: { marginTop: 8, fontSize: 12.5, color: C.warn }, 'data-mediar-mcp-feedback': 'failed' }, latestJob.error || '写入外部客户端配置失败')
          : null)
    }

    // 「导出排查包」（开发文档 C-7）：形态 1 经设置通道起 mediar setup support，zip 放进工作区 support/；别的形态给终端里的命令
    function SupportExport() {
      const [mine, setMine] = React.useState(null)
      const job = useJob('support', mine)
      const snap = useForm()
      const box = { marginTop: 18, paddingTop: 12, borderTop: '1px solid ' + C.border }
      const note = h('div', { style: { color: C.faint, fontSize: 12, marginTop: 4 } },
        '遇到问题时发给客服：里面是体检、版本和最近的记录，没有登录凭据、key、截图和素材。发之前可以自己打开看一遍。')
      if (!LAUNCHER || !api.form || !snap.writable) {
        return h('div', { style: box, 'data-mediar-support': '1' },
          h('div', { style: { fontWeight: 600, fontSize: 13 } }, '排查问题'),
          h('div', { style: { color: C.dim, fontSize: 13, marginTop: 4 } }, '在终端里运行 mediar support-bundle，会在当前文件夹打一个 zip。'), note)
      }
      const busy = mine && (!job || job.state === 'running')
      const done = job && job.id === mine && job.state === 'done'
      const failed = job && job.id === mine && job.state === 'failed'
      return h('div', { style: box, 'data-mediar-support': '1' },
        h('button', { type: 'button', 'data-mediar-action': 'support', disabled: !!busy,
          onClick: async () => { const id = await request('support'); setMine(id) },
          style: { all: 'unset', cursor: busy ? 'default' : 'pointer', color: C.brand, fontWeight: 600, fontSize: 13, opacity: busy ? 0.5 : 1 } },
          busy ? '正在打包…' : '导出排查包'),
        note,
        done ? h('div', { style: { marginTop: 6, display: 'flex', gap: 8, alignItems: 'baseline', flexWrap: 'wrap' } },
          h('span', { style: { color: C.ok, fontSize: 13, overflowWrap: 'anywhere' } }, '打好了：' + job.path),
          api.openFile && job.folder ? h('button', { type: 'button', 'data-mediar-action': 'support-open', onClick: () => api.openFile(job.folder),
            style: { all: 'unset', cursor: 'pointer', color: C.brand, fontSize: 13 } }, '打开所在文件夹') : null) : null,
        failed ? h('div', { style: { marginTop: 6, color: C.warn, fontSize: 13 } }, '没打成：' + (job.error || '原因不明')) : null)
    }

    // 侧边栏底部的账号按钮（形态 1，S-8）：mediar 的标志 + 账号名 + 可用余额，点开设置里的「mediar 账号」。窄侧边栏只有标志。
    function Launcher(props) {
      const [a] = usePolledJson(accountPath(), 5000)
      if (props.openOnboarding) api.openOnboarding = props.openOnboarding   // 设置页「重新走一遍开始引导」用
      if (props.openSettings) api.openSettings = props.openSettings
      const [hover, setHover] = React.useState(false)
      const wide = props.wide !== false
      const isComm = !!(a && a.commercial)
      const w = !isComm && a && a.connected && a.wallet
      const bal = w ? yuan(w.available_cny) : ''
      const label = !a ? 'mediar 账号'
        : isComm ? (a.entitled ? (a.plan_name || a.user || 'mediar 云服务') : '登录 / 试用 mediar')
          : a.connected ? (a.user || 'mediar 账号') : '登录 mediar 账号'
      const commBadge = isComm ? (a.entitled ? '已激活' : '领试用') : ''
      const aria = 'mediar 账号' + (a && a.connected && a.user ? '：' + a.user : '') + (bal ? '，余额 ' + bal : '') + '，打开设置'
      const style = wide
        ? { display: 'flex', alignItems: 'center', gap: 8, flex: 1, minWidth: 0, height: 42, padding: '0 10px', margin: 0, border: 0, borderRadius: 8,
          background: hover ? 'var(--dsw-alias-interactive-bg-hover, rgba(127,127,127,.12))' : 'transparent', color: C.text, font: 'inherit', fontSize: 14,
          cursor: 'pointer', boxSizing: 'border-box' }
        : { display: 'flex', alignItems: 'center', justifyContent: 'center', width: 36, height: 36, padding: 0, margin: 0, border: 0, borderRadius: 12,
          background: hover ? 'var(--dsw-alias-interactive-bg-hover, rgba(127,127,127,.12))' : 'transparent', cursor: 'pointer' }
      return h('button', {
        type: 'button', 'data-mediar-launcher': '1', 'aria-label': aria, title: aria, 'aria-haspopup': 'dialog', 'aria-expanded': !!props.settingsOpen,
        'aria-keyshortcuts': props.settingsShortcut && props.settingsShortcut.aria, style,
        onMouseEnter: () => setHover(true), onMouseLeave: () => setHover(false),
        onClick: () => { if (props.openSettings) props.openSettings('mediar-account') },
      },
      h('span', { style: { display: 'flex', flex: 'none' } }, h(MediarIcon, { size: 20 })),
      wide ? h('span', { style: { flex: 1, minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', textAlign: 'left' } }, label) : null,
      wide && commBadge ? h('span', {
        style: {
          flex: 'none', fontSize: 11, fontWeight: 600, padding: '1px 6px', borderRadius: 999,
          background: a && a.entitled ? 'rgba(42,157,75,.16)' : 'rgba(255,106,0,.16)',
          color: a && a.entitled ? C.ok : C.brand,
        },
      }, commBadge) : null,
      wide && bal ? h('span', { 'data-mediar-launcher-balance': '1', style: { flex: 'none', color: w && Number(w.available_cny) > 0 ? C.dim : C.warn,
        fontSize: 13, fontVariantNumeric: 'tabular-nums' } }, bal) : null)
    }

    // ── 首次启动引导（形态 1，开发文档 S-6）──────────────────────────────────────────────────────────────────────
    // 用贾维斯的 settings.onboarding：空白对话开着时，贾维斯一次挂一步，这一步自己决定显示还是直接过（complete）。
    // 欢迎 → 登录 → 环境检查（缺编辑器一键装、带进度）→ 扩展功能（用到才装的，拆参考视频一键装）→ 选工作区 → 样片，
    // 每步都能跳过；设置里的「mediar 账号」能重新走一遍。
    // 要这台电脑做的事（登录、装、记工作区）写进贾维斯的设置 setupRequest，接入包的 Host 一半（host.js）起 mediar setup，
    // 进度在记录目录的 setup*.json，这里每秒读。哪几步做过、跳过记在设置 onboarding 里（存进 profile 的 cordis.patch.yml）。
    const ONBOARDING_V = 1
    const STEPS = [   // welcome 占贾维斯「预览版说明」那一格：同一个 id、priority 比它低（贾维斯的是 0），渲染的就是这一个
      { id: 'welcome-notice', key: 'welcome', order: -100, priority: -10 },
      { id: 'mediar-login', key: 'login', order: -90 },
      { id: 'mediar-environment', key: 'environment', order: -80 },
      { id: 'mediar-extensions', key: 'extensions', order: -75 },
      { id: 'mediar-workspace', key: 'workspace', order: -70 },
      { id: 'mediar-sample', key: 'sample', order: -60 },
    ]
    const setupPath = name => { const s = statePath(); return s ? s.replace(/state\.json$/, name) : null }
    function parseJson(s) { try { return s ? JSON.parse(s) : null } catch (e) { return null } }
    function useForm() {
      const form = api.form
      const [, tick] = React.useState(0)
      React.useEffect(() => form ? form.subscribe(() => tick(n => n + 1)) : undefined, [form])
      return form ? form.getSnapshot() : { status: 'unavailable', value: undefined, writable: false }
    }
    function onboardingOf(snap) {
      const doc = parseJson(snap && snap.value && snap.value.onboarding)
      return doc && doc.v === ONBOARDING_V && doc.steps && typeof doc.steps === 'object' ? doc : { v: ONBOARDING_V, steps: {} }
    }
    // 记下某几步的结果（done / skipped）；读不到设置时（老版本贾维斯）只在这一次打开里记
    const memo = { steps: {} }
    async function mark(entries) {
      const form = api.form
      const doc = onboardingOf(form && form.getSnapshot())
      const steps = { ...memo.steps, ...doc.steps, ...entries }
      memo.steps = steps
      if (!form || !form.getSnapshot().writable) return false
      try { return await form.set('onboarding', JSON.stringify({ v: ONBOARDING_V, steps })) } catch (e) { console.warn('mediar: 记不下引导进度', e); return false }
    }
    async function request(action, args) {
      const form = api.form
      const id = 'w' + Date.now().toString(36) + Math.random().toString(36).slice(2, 8)
      if (!form || !form.getSnapshot().writable) return null
      try { return (await form.set('setupRequest', JSON.stringify({ id, action, args: args || [] }))) ? id : null } catch (e) { console.warn('mediar: 发不出请求', e); return null }
    }
    // 一个动作的进度：自己发的那一次，或者别处起的、还在跑的那一次
    function useJob(action, mine) {
      const [job] = usePolledJson(setupPath('setup-' + action + '.json'), 1000)
      if (!job) return null
      if (mine && job.id === mine) return job
      return job.state === 'running' || job.state === 'pending' ? job : null
    }
    function useSetupStatus() { return usePolledJson(setupPath('setup.json'), 1500)[0] }

    // 贾维斯的弹窗是 380 px 宽：引导里要列程序、放路径，放宽一点（同一个类只加一次样式）
    function dialogStyle() {
      if (document.getElementById('mediar-onboarding-style')) return
      const el = document.createElement('style')
      el.id = 'mediar-onboarding-style'
      el.textContent = '.mediar-onboarding-dialog{width:min(440px,calc(100vw - 32px))!important}'
      document.head.appendChild(el)
    }
    function OnboardingModal(props) {
      React.useEffect(() => {   // 引导这一步占住整个页面：页面本体不能点、读屏也跳过（同贾维斯自己的引导）
        const root = document.getElementById('root')
        if (!root) return undefined
        const before = root.inert
        root.inert = true
        return () => { root.inert = before }
      }, [])
      const P = api.primitives
      const inModal = !!(P && P.Modal)
      const card = h('div', { 'data-mediar-onboarding': props.step, style: { boxSizing: 'border-box', width: inModal ? '100%' : 'min(440px, calc(100vw - 32px))',
        maxHeight: 'calc(100vh - 64px)', overflow: 'auto', padding: inModal ? '22px 24px 0' : '22px 24px 20px', color: C.text, fontSize: 14, lineHeight: '22px' } },
      h('div', { style: { display: 'flex', alignItems: 'center', gap: 10, marginBottom: 10 } }, h(MediarIcon, { size: 24 }),
        h('h2', { style: { margin: 0, fontSize: 18, fontWeight: 600 } }, props.title),
        props.index ? h('span', { style: { marginLeft: 'auto', color: C.faint, fontSize: 12 } }, props.index) : null),
      props.children)
      if (inModal) { dialogStyle(); return h(P.Modal, { open: true, title: props.title, headless: true, onClose: () => {}, className: 'mediar-onboarding-dialog' }, card) }
      const RD = api.reactDom
      const box = h('div', { role: 'dialog', 'aria-modal': 'true', 'aria-label': props.title, style: { position: 'fixed', inset: 0, zIndex: 1000, display: 'flex',
        alignItems: 'center', justifyContent: 'center', background: 'rgba(0,0,0,.45)' } },
      h('div', { style: { background: 'var(--dsw-alias-bg-layer-2, #fff)', borderRadius: 14, boxShadow: '0 12px 40px rgba(0,0,0,.25)' } }, card))
      return RD && RD.createPortal ? RD.createPortal(box, document.body) : box
    }
    function Btn(props) {
      const P = api.primitives
      const attrs = { 'data-mediar-onboarding-action': props.act, disabled: props.disabled, onClick: props.onClick, ...(props.autofocus ? { 'data-modal-autofocus': '' } : {}) }
      if (P && P.Button) return h(P.Button, { variant: props.primary ? 'primary' : 'ghost', ...attrs }, props.children)
      return h('button', { type: 'button', ...attrs, style: { padding: '7px 16px', borderRadius: 8, border: props.primary ? 0 : '1px solid ' + C.border, fontWeight: 600,
        background: props.primary ? C.brand : 'transparent', color: props.primary ? '#fff' : C.text, cursor: props.disabled ? 'default' : 'pointer', opacity: props.disabled ? 0.6 : 1 } },
      props.children)
    }
    const para = (text, color, attrs) => h('p', { style: { margin: '8px 0', color: color || C.text }, ...(attrs || {}) }, text)
    const actions = (...btns) => h('div', { style: { display: 'flex', gap: 8, justifyContent: 'flex-end', marginTop: 18, flexWrap: 'wrap' } }, btns.filter(Boolean))
    function Progress(props) {
      const pct = props.total ? Math.max(0, Math.min(100, Math.round(props.got / props.total * 100))) : null
      return h('div', { 'data-mediar-onboarding-progress': pct == null ? '' : String(pct), style: { margin: '8px 0' } },
        h('div', { style: { height: 6, borderRadius: 3, background: C.border, overflow: 'hidden' } },
          h('div', { style: { width: (pct == null ? 30 : pct) + '%', height: '100%', background: C.brand, transition: 'width .4s' } })),
        h('div', { style: { color: C.dim, fontSize: 12, marginTop: 4 } }, (props.label || '') + mb(props.got) + (props.total ? ' / ' + mb(props.total) : '')))
    }

    // 一步的骨架：做过 / 跳过的（不是从设置里点进来的）直接过；skip 记 skipped，done 记 done；从设置里点进来的接着开下一步
    function useStep(props, key) {
      const snap = useForm()
      const doc = onboardingOf(snap)
      const stored = doc.steps[key] || memo.steps[key]
      const finished = React.useRef(false)
      const next = React.useCallback(async (result, extra, stop) => {
        if (finished.current) return
        finished.current = true
        if (result !== stored || extra) await mark({ [key]: result, ...(extra || {}) })
        props.complete()
        const i = STEPS.findIndex(s => s.key === key)
        if (props.explicit && !stop && STEPS[i + 1] && api.openOnboarding) api.openOnboarding(STEPS[i + 1].id)
      }, [props.complete, props.explicit, key, stored])
      return { loading: snap.status === 'loading', stored, next, index: (STEPS.findIndex(s => s.key === key)) + ' / ' + (STEPS.length - 1) }
    }
    function useAutoPass(cond, st, props) {
      React.useEffect(() => { if (cond && !props.explicit) st.next(st.stored || 'done') }, [cond])
    }

    function WelcomeStep(props) {
      const st = useStep(props, 'welcome')
      const setupSt = useSetupStatus()
      const skipAll = () => st.next('skipped', Object.fromEntries(STEPS.map(s => [s.key, s.key === 'welcome' ? 'skipped' : (onboardingOf(api.form && api.form.getSnapshot()).steps[s.key] || 'skipped')])), true)
      const isCommNoHub = !!(setupSt && !setupSt.hub && setupSt.account && setupSt.account.commercial)
      React.useEffect(() => {
        if (!st.loading && isCommNoHub && !props.explicit && !st.stored) skipAll()
      }, [st.loading, isCommNoHub, props.explicit, st.stored])
      useAutoPass(!st.loading && !!st.stored, st, props)
      if (st.loading || (!props.explicit && (st.stored || !setupSt || isCommNoHub))) return null
      return h(OnboardingModal, { step: 'welcome', title: '欢迎使用 mediar' },
        para('mediar 在对话里帮你剪口播：说想怎么改，它就在工程里动手，每一步都能撤销；人想接着精修，就打开 mediarcut 编辑器。'),
        para('接下来 5 步，大约两分钟：激活 mediar 云服务（也可跳过先用自有 API） → 看看这台电脑缺什么 → 要不要装扩展功能 → 选成片放在哪 → 做一条样片。每一步都能跳过，以后在左下角的「mediar 账号」里能重新走一遍。', C.dim),
        actions(h(Btn, { act: 'skip-all', onClick: skipAll }, '以后再说'), h(Btn, { act: 'start', primary: true, autofocus: true, onClick: () => st.next('done') }, '开始')))
    }

    function LoginStep(props) {
      const st = useStep(props, 'login')
      const [a] = usePolledJson(accountPath(), 1500)
      const status = useSetupStatus()
      const [mine, setMine] = React.useState(null)
      const [licMine, setLicMine] = React.useState(null)
      const [sent, setSent] = React.useState(false)
      const job = useJob('login', mine)
      const licJob = useJob('license', licMine)
      const acc = status && status.account
      const isCommercial = !!(status && !status.hub && ((a && a.commercial) || (acc && acc.commercial)))
      const commEntitled = !!((a && a.entitled) || (acc && acc.entitled) || (licJob && licJob.state === 'done' && licJob.entitled))
      const user = (a && a.connected && a.user) || (acc && acc.logged_in && acc.user) || (job && job.state === 'done' && job.user) || ''
      const ready = !st.loading && (!!st.stored || (isCommercial ? (!!status && commEntitled && !licMine) : (!!status && !!user && !mine)))
      useAutoPass(ready, st, props)
      React.useEffect(() => { if (job && job.state === 'failed' && job.id === mine) setSent(false) }, [job && job.state, mine])
      React.useEffect(() => {
        if (st.loading || !isCommercial || commEntitled || licMine || sent) return
        setSent(true)
        Promise.resolve(request('license', ['inline'])).then(id => { setLicMine(id); if (!id) setSent(false) })
      }, [st.loading, isCommercial, commEntitled, licMine, sent])
      if (st.loading || !status || (ready && !props.explicit)) return null

      if (isCommercial) {
        const inlineUrl = licJob && licJob.state === 'pending' && safeUrl(licJob.url) ? licJob.url : null
        const skipCommercial = async () => {
          try {
            if (inlineUrl && licJob && licJob.form_token && typeof fetch === 'function') {
              await fetch(inlineUrl, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ form_token: licJob.form_token, op: 'cancel' }),
              })
            }
          } catch (e) {}
          st.next('skipped')
        }
        const body = []
        if (commEntitled) {
          const planLabel = (a && (a.plan_name || a.plan)) || (licJob && licJob.plan_name) || 'mediar 云服务'
          body.push(para('已激活 mediar 云服务（' + planLabel + '），可直接制作 AI 视频。', C.ok, { 'data-mediar-onboarding-user': user || planLabel }))
        } else {
          body.push(para('不登录也可先跳过，直接去「设置 → 模型」填写自有 API Key，免费使用贾维斯办公与通用智能体；若需解锁 mediar 云端 AI 视频出片，可在下方应用内直接输入授权码或一键同步激活（全程不弹窗浏览器）。', C.dim))
          if (inlineUrl) {
            body.push(h(LicenseActivateCard, {
              url: inlineUrl,
              formToken: licJob.form_token,
              comm: (a && a.commercial) || (acc && acc.commercial) || {},
              onActivated: () => { void request('status') },
            }))
          } else if (licJob && licJob.state === 'failed' && licJob.id === licMine) {
            body.push(para('未能打开应用内激活通道：' + short(licJob.error || '', 180), C.warn))
          } else {
            body.push(para('正在准备应用内安全激活卡片…', C.dim))
          }
        }
        return h(OnboardingModal, { step: 'login', title: '激活 mediar 云服务', index: st.index }, body,
          actions(!commEntitled ? h(Btn, { act: 'skip', onClick: skipCommercial }, '跳过（先用自有模型 API）') : null,
            commEntitled
              ? h(Btn, { act: 'next', primary: true, autofocus: true, onClick: () => st.next('done') }, '下一步')
              : (!inlineUrl
                  ? h(Btn, { act: 'login', primary: true, onClick: async () => { setSent(true); setLicMine(await request('license', ['inline'])) } }, '重新加载激活卡片')
                  : null)))
      }

      const login = async () => { setSent(true); setMine(await request('login')) }
      const pend = job && job.state === 'pending' && safeUrl(job.verification_url) ? job : null
      const body = []
      if (user) {
        body.push(para('已经登录：' + user, C.ok, { 'data-mediar-onboarding-user': user }))
        if (job && job.lease_error) body.push(para('这个账号还没有能用的订阅：之后在左下角的「mediar 账号」里打开账号中心开通。', C.warn))
      } else if (pend) {
        body.push(para('浏览器里应该已经打开了登录确认页（没打开就点下面的链接）。在那里登录或注册，核对页面上的验证码和这里一样，再点确认：', C.dim))
        body.push(h('div', { 'data-mediar-onboarding-code': '1', style: { fontFamily: 'ui-monospace, Menlo, Consolas, monospace', fontSize: 24, fontWeight: 700, letterSpacing: 3, margin: '8px 0' } }, pend.user_code || ''))
        body.push(h('a', { href: pend.verification_url, target: '_blank', rel: 'noopener noreferrer', 'data-mediar-onboarding-link': '1',
          style: { color: C.brand, fontWeight: 600 } }, '在浏览器里打开确认页'))
      } else if (job && job.state === 'failed') {
        body.push(para('没登录上：' + short(job.error || '', 200), C.err))
      } else if (sent) {
        body.push(para('正在向 mediar 服务器要验证码…', C.dim))
      } else {
        body.push(para('对话、出片、配音用的都是 mediar 账号里的余额。点「在浏览器里登录」，浏览器会打开 mediar 的确认页：登录或注册，核对验证码后点确认就好，只要一次。'))
      }
      return h(OnboardingModal, { step: 'login', title: '登录 mediar 账号', index: st.index }, body,
        actions(!user ? h(Btn, { act: 'skip', onClick: () => st.next('skipped') }, '跳过') : null,
          user ? h(Btn, { act: 'next', primary: true, autofocus: true, onClick: () => st.next('done') }, '下一步')
            : pend ? null   // 在等浏览器里确认：验证码 10 分钟内有效，这时再要一个 Host 也不起第二个
              : h(Btn, { act: 'login', primary: true, autofocus: true, disabled: sent && !(job && job.state === 'failed'), onClick: login },
                job && job.state === 'failed' ? '再试一次' : '在浏览器里登录')))
    }

    function EnvironmentStep(props) {
      const st = useStep(props, 'environment')
      const status = useSetupStatus()
      const [mine, setMine] = React.useState(null)
      const [asked, setAsked] = React.useState(false)
      const job = useJob('install', mine)
      React.useEffect(() => { request('status') }, [])   // 打开这一步时重新看一遍
      const rows = (status && status.checks) || []
      const plan = (status && status.editor) || {}
      const allOk = !!status && rows.length > 0 && rows.every(r => r.ok)
      useAutoPass(!st.loading && (!!st.stored || allOk) && !mine, st, props)
      if (st.loading || !status || ((st.stored || allOk) && !mine && !props.explicit)) return null
      const running = job && job.state === 'running'
      const failed = job && job.state === 'failed' && job.id === mine
      const install = async () => { setAsked(true); setMine(await request('install')) }
      const need = { sample: '出片要', edit: '改已有工程要', refine: '人接着精修要' }
      const list = h('div', { style: { margin: '6px 0 4px' } }, rows.map(r => h('div', { key: r.id, 'data-mediar-onboarding-check': r.id, 'data-ok': r.ok ? '1' : '0',
        style: { display: 'flex', gap: 8, lineHeight: '24px' } },
      h('span', { style: { color: r.ok ? C.ok : r.need === 'sample' ? C.err : C.warn, flex: 'none', width: 14 } }, r.ok ? '✓' : '✗'),
      h('span', { style: { flex: 1, minWidth: 0 } }, r.label),
      h('span', { style: { color: C.faint, fontSize: 12, flex: 'none' } }, r.ok ? '有了' : (need[r.need] || '')))))
      const body = [para('mediar 出片、改片要用到下面这些程序：', C.dim), list]
      const missingSample = rows.filter(r => !r.ok && r.need === 'sample')
      if (missingSample.length) body.push(para('出片要的' + missingSample.map(r => r.label.split('（')[0]).join('、') + '还没有：现在要先自己装好（以后的安装包会带上）。', C.warn))
      const canInstall = (plan.install || []).length > 0
      if (running) body.push(h(Progress, { got: job.got || 0, total: job.total, label: '正在装 ' + (job.component || '') + '：' }))
      else if (job && job.state === 'done' && job.id === mine) body.push(para(job.say || '装好了', C.ok))
      else if (failed) body.push(para('没装上：' + short(job.error || '', 200), C.err))
      else if (canInstall) body.push(para('mediarcut 编辑器可以现在装' + (plan.size ? '（约 ' + Math.round(plan.size / 1e6) + ' MB' : '（') + '，从官方组件源下载，核对过校验值再装）。', C.dim))
      for (const b of plan.blocked || []) body.push(para(b.component + ' 这个平台现在还不能自动装：' + b.why, C.faint))
      return h(OnboardingModal, { step: 'environment', title: '看看这台电脑缺什么', index: st.index }, body,
        actions(h(Btn, { act: 'skip', onClick: () => st.next('skipped') }, running ? '后台接着装，先往下' : '跳过'),
          canInstall && !running && !(job && job.state === 'done' && job.id === mine)
            ? h(Btn, { act: 'install', primary: true, autofocus: true, disabled: asked && !failed && !mine, onClick: install }, failed ? '再试一次' : '装 mediar 编辑器')
            : h(Btn, { act: 'next', primary: true, autofocus: true, disabled: !!running, onClick: () => st.next('done') }, '下一步')))
    }

    // ── 扩展功能（引导的一步、右栏「mediar 工具」共用）──────────────────────────────────────────────────────────
    // 用到才装的扩展（studio/extensions.py 的 ui_rows：setup.json 和 studio.json 的 extensions）。where=app 的（拆参考视频，开源许可）
    // 能在这里点「装」：经 setupRequest 起 mediar setup ext <名字>，进度在 setup-ext.json，许可记成 app；没有设置通道时（形态 3）
    // 改成替创作者发一句、agent 问过再经 mediar_runtime 装。where=terminal 的（商业许可）只告诉在终端里怎么装。
    function ExtensionCard(props) {
      const r = props.row
      const snap = useForm()
      const [mine, setMine] = React.useState(null)
      const [asked, setAsked] = React.useState(false)
      const job = useJob('ext', mine)
      const canRequest = !!(api.form && snap.writable)
      const ours = job && (!job.component || job.component === r.id)
      const running = !!(ours && job.state === 'running')
      const failed = !!(ours && job.state === 'failed' && job.id === mine)
      const doneNow = !!(ours && job.state === 'done' && job.id === mine)
      const installed = (r.installed && !r.stale) || doneNow
      const install = async () => {
        setAsked(true)
        if (props.onStart) props.onStart()
        const id = await request('ext', [r.id])
        setMine(id)
        if (!id) setAsked(false)
      }
      const btn = props.btn || ((a, label) => h(ActionBtn, { id: a.act, quiet: !a.primary, disabled: a.disabled, onClick: a.onClick }, label))
      let state = null
      if (installed) {
        state = r.installed && r.usable === false && r.note && !doneNow ? para('装了，但现在用不了：' + short(r.note, 200), C.warn)
          : para(doneNow ? (job.say || '装好了') : '✓ 已经装好了' + (r.version ? '（' + r.version + '）' : ''), C.ok, { 'data-mediar-ext-installed': '1' })
      } else if (running) {
        state = h(Progress, { got: job.got || 0, total: job.total || r.size, label: '正在下载、核对：' })
      } else if (failed) {
        state = para('没装上：' + short(job.error || '', 240), C.err)
      } else if (r.blocked) {
        state = para('现在装不了：' + short(r.blocked, 260), C.warn, { 'data-mediar-ext-blocked': '1' })
      } else if (r.stale) {
        state = para('装过旧的版本，要重新装一次。', C.warn)
      }
      let action = null
      if (!installed && !running && !r.blocked) {
        if (r.where === 'app' && canRequest) {
          action = btn({ act: 'ext-' + r.id, primary: true, disabled: asked && !failed && !mine, onClick: install },
            (failed ? '再试一次' : '装') + (r.size ? '（约 ' + mb(r.size) + '）' : ''))
        } else if (r.where === 'app' && r.agent && props.say) {
          action = btn({ act: 'ext-' + r.id, onClick: () => props.say('帮我装「' + r.title + '」扩展：先告诉我要下多少、从哪下，我同意了再装。') }, '让 mediar 帮我装')
        } else if (r.where === 'terminal' || !canRequest) {
          action = h('div', { style: { color: C.dim, fontSize: 12, marginTop: 4 } }, '要用时在终端里运行 ',
            h('code', { 'data-mediar-ext-command': r.id, style: { fontFamily: 'ui-monospace, Menlo, Consolas, monospace' } }, r.command))
        }
      }
      return h('div', { 'data-mediar-ext': r.id, 'data-installed': installed ? '1' : '0', style: { marginTop: props.first ? 4 : 10 } },
        props.hideTitle ? null : h('div', { style: { fontWeight: 600 } }, r.title),
        h('div', { style: { color: C.dim, fontSize: 13 } }, r.unlocks),
        installed ? null : h('div', { style: { color: C.faint, fontSize: 12, marginTop: 2 } }, (r.size ? '下载约 ' + mb(r.size) + '。' : '') + (r.license || '')),
        state, action)
    }

    function ExtensionsStep(props) {
      const st = useStep(props, 'extensions')
      const status = useSetupStatus()
      const [touched, setTouched] = React.useState(false)
      const job = useJob('ext', null)
      const rows = status && Array.isArray(status.extensions) ? status.extensions : []
      const todo = rows.filter(r => r.where === 'app' && !(r.installed && !r.stale) && !r.blocked)
      const nothing = !!status && !todo.length   // 能在这里装的都装了（或这个版本没有扩展）：这一步不打扰
      useAutoPass(!st.loading && (!!st.stored || nothing) && !touched, st, props)
      if (st.loading || !status || ((st.stored || nothing) && !touched && !props.explicit)) return null
      const running = !!(job && job.state === 'running')
      const btn = (a, label) => h(Btn, { act: a.act, primary: a.primary, disabled: a.disabled, onClick: a.onClick }, label)
      return h(OnboardingModal, { step: 'extensions', title: '要不要装扩展功能', index: st.index },
        para('mediar 的出片、改片、封面、查稿子装好就能用。下面这些是用到才装的扩展，现在不装也行：以后在右栏「mediar 工具」里随时能装。', C.dim),
        rows.map((r, i) => h(ExtensionCard, { key: r.id, row: r, btn, first: i === 0, onStart: () => setTouched(true) })),
        para('右栏「mediar 工具」里还有几个灰着的按钮，是正在做的功能，做好了会亮。', C.faint),
        actions(h(Btn, { act: 'skip', onClick: () => st.next('skipped') }, running ? '后台接着装，先往下' : '以后再说'),
          h(Btn, { act: 'next', primary: true, autofocus: true, disabled: running, onClick: () => st.next('done') }, '下一步')))
    }

    // 引导里选好的文件夹，没开着对话时顺带开成贾维斯的工作区（同左边的「添加工作区」），样片那一步就能直接发
    function useMainSession(props) {
      return props.useSessions ? props.useSessions(state => {
        const s = Object.values(state.byId || {}).find(x => ((x.retainedBy && x.retainedBy.mainView) || 0) > 0)
        return s ? s.id : null
      }) : null
    }

    // 桌面壳（S-5）的预加载脚本给的系统选文件夹窗口（贾维斯自己「添加工作区」用的同一个）；网页版没有，只有输入框
    function nativePicker() {
      const w = typeof window !== 'undefined' ? window : globalThis
      const p = w && w.__DSH_DIRECTORY_PICKER__
      return p && typeof p.pick === 'function' ? p : null
    }

    function WorkspaceStep(props) {
      const st = useStep(props, 'workspace')
      const status = useSetupStatus()
      const main = useMainSession(props)
      const ws = status && status.workspace
      const [path, setPath] = React.useState(null)
      const [mine, setMine] = React.useState(null)
      const [pickError, setPickError] = React.useState(null)
      const job = useJob('workspace', mine)
      const chosen = ws && ws.source !== 'default'
      useAutoPass(!st.loading && (!!st.stored || !!chosen) && !mine, st, props)
      React.useEffect(() => { if (ws && path === null) setPath(ws.path) }, [ws && ws.path])
      React.useEffect(() => {
        if (!(job && job.state === 'done' && job.id === mine)) return
        if (!main && job.path && api.openFolder) api.openFolder(job.path)
        st.next('done')
      }, [job && job.state, mine])
      if (st.loading || !ws || ((st.stored || chosen) && !mine && !props.explicit)) return null
      const failed = job && job.state === 'failed' && job.id === mine
      const save = async () => setMine(await request('workspace', [String(path || '').trim()]))
      const picker = nativePicker()
      // 系统窗口里选的填进输入框，创作者再按「用这个文件夹」；取消了不动输入框
      const pick = async () => {
        setPickError(null)
        try { const dir = await picker.pick(); if (dir) setPath(dir) } catch (e) { setPickError(String((e && e.message) || e)) }
      }
      return h(OnboardingModal, { step: 'workspace', title: '成片放在哪', index: st.index },
        para('mediar 做出来的成片、封面、配音放在这个文件夹里，每次一个新的子文件夹，不覆盖以前的。', C.dim),
        h('div', { style: { display: 'flex', gap: 8, alignItems: 'center' } },
          h('input', { type: 'text', value: path == null ? '' : path, 'data-mediar-onboarding-path': '1', 'aria-label': '放成片的文件夹', 'data-modal-autofocus': '',
            onChange: e => setPath(e.target.value), onKeyDown: e => { if (e.key === 'Enter') save() },
            style: { flex: 1, minWidth: 0, boxSizing: 'border-box', padding: '8px 10px', borderRadius: 8, border: '1px solid ' + C.border, background: 'transparent', color: C.text,
              font: 'inherit', fontFamily: 'ui-monospace, Menlo, Consolas, monospace', fontSize: 13 } }),
          picker ? h(Btn, { act: 'pick', onClick: pick }, '选择文件夹…') : null),
        pickError ? para('没打开选文件夹的窗口：' + short(pickError, 200) + '。可以直接在上面输入路径。', C.err) : null,
        ws.source === 'env' ? para('现在用的是环境变量 MEDIAR_WORKSPACE 指的文件夹，它比这里选的优先。', C.faint) : null,
        failed ? para(short(job.error || '', 240), C.err) : null,
        main ? null : para('这个文件夹也会在左边打开，接下来的对话就在这里。', C.faint),
        actions(h(Btn, { act: 'skip', onClick: () => st.next('skipped') }, '跳过'),
          h(Btn, { act: 'save', primary: true, disabled: !!mine && !failed, onClick: save }, '用这个文件夹')))
    }

    function SampleStep(props) {
      const st = useStep(props, 'sample')
      const status = useSetupStatus()
      const main = useMainSession(props)
      useAutoPass(!st.loading && !!st.stored, st, props)
      if (st.loading || !status || (st.stored && !props.explicit)) return null
      const prompt = status.sample_prompt || ''
      const go = async () => {
        await st.next('done')
        if (main && api.send) api.send(main, prompt)
      }
      return h(OnboardingModal, { step: 'sample', title: '做一条样片', index: st.index },
        para('mediar 会用下面这段文字做一条 30 秒的竖屏口播片子。配音、画面、字幕都是现做的，会用掉账号里的一点余额，几分钟出来。', C.dim),
        h('blockquote', { 'data-mediar-onboarding-sample': '1', style: { margin: '8px 0', padding: '8px 12px', borderLeft: '3px solid ' + C.brand, color: C.text, fontSize: 13 } },
          prompt.replace(/^[^：]*：/, '')),
        status.sample_ready === false ? para('这台电脑还缺出片要用的程序（上一步列了），现在做多半会失败。', C.warn) : null,
        main ? null : para('还没有开着的对话：先在左边「添加工作区」选一个文件夹，再在对话里发上面这段话也一样。', C.faint),
        actions(h(Btn, { act: 'skip', onClick: () => st.next('skipped') }, '先不做'),
          h(Btn, { act: 'sample', primary: true, autofocus: true, onClick: go }, main ? '做一条样片' : '知道了')))
    }
    const STEP_VIEWS = { welcome: WelcomeStep, login: LoginStep, environment: EnvironmentStep, extensions: ExtensionsStep, workspace: WorkspaceStep, sample: SampleStep }

    // 设置里「mediar 账号」最下面：重新走一遍引导（清掉记下的结果，从欢迎开始）
    function OnboardingAgain() {
      if (!LAUNCHER || !api.form || !api.openOnboarding) return null
      return h('div', { style: { marginTop: 18, paddingTop: 12, borderTop: '1px solid ' + C.border } },
        h('button', { type: 'button', 'data-mediar-onboarding-again': '1',
          onClick: async () => { memo.steps = {}; try { await api.form.set('onboarding', JSON.stringify({ v: ONBOARDING_V, steps: {} })) } catch (e) { console.warn('mediar: 清不掉引导进度', e) }
            api.openOnboarding('welcome-notice') },
          style: { all: 'unset', cursor: 'pointer', color: C.brand, fontWeight: 600, fontSize: 13 } }, '重新走一遍开始引导'),
        h('div', { style: { color: C.faint, fontSize: 12, marginTop: 4 } }, '登录、看这台电脑缺什么、装扩展功能、选成片放在哪、做一条样片。'))
    }

    // ── 右栏「mediar 工具」（开发文档 S-9：原来 app/ 里的封面工坊、合规扫描挪过来；拆参考视频和「即将推出」的预留按钮见下面）──────
    // 表单只是帮创作者把话说完整：按钮替创作者发一句，agent 调 create_cover / check_script（收费工具照样过授权、记花费，
    // 结果卡片在对话里）。下面显示最近一次的结果：mediar-mcp 调完写 <记录目录>/studio.json，这里每 2 秒读一次。
    const COVER_THEMES = [['viral_yellow', '爆款黄'], ['finance_dark', '财经深色'], ['studio_light', '演播室浅色'],
      ['editorial_paper', '杂志纸面'], ['cinema_humanities', '电影人文']]
    const SCRIPT_MAX = 6000
    const field = { display: 'block', boxSizing: 'border-box', width: '100%', marginTop: 2, padding: '6px 8px', border: '1px solid ' + C.border, borderRadius: 6,
      background: 'transparent', color: C.text, font: 'inherit', fontSize: 13 }
    function Field(props) {
      return h('label', { style: { display: 'block', marginTop: 8, color: C.dim, fontSize: 12 } }, props.label, props.children)
    }
    function ActionBtn(props) {
      return h('button', { type: 'button', disabled: props.disabled, onClick: props.onClick, 'data-mediar-action': props.id,
        style: Object.assign({ marginTop: 10, marginRight: 8, padding: '5px 12px', border: props.quiet ? '1px solid ' + C.border : 0, borderRadius: 6,
          background: props.quiet ? 'transparent' : C.brand, color: props.quiet ? C.text : '#fff', font: 'inherit', fontSize: 13, fontWeight: 600,
          cursor: props.disabled ? 'default' : 'pointer', opacity: props.disabled ? 0.5 : 1 }, props.style) }, props.children)
    }
    function codeOf(line) { const m = /^\[([A-Za-z0-9_]+)\]/.exec(String(line || '')); return m ? m[1] : null }
    function CoverTool(props) {
      const [theme, setTheme] = React.useState('')
      const [hook, setHook] = React.useState('')
      const [style, setStyle] = React.useState('viral_yellow')
      const [kicker, setKicker] = React.useState('')
      const last = props.last
      const go = () => {
        const t = theme.trim()
        if (!t) return
        props.say('做一套封面：主标题「' + t + '」' + (hook.trim() ? '，副标题「' + hook.trim() + '」' : '') + '，风格 ' + style
          + (kicker.trim() ? '，眉标「' + kicker.trim() + '」' : '') + '。')
      }
      const shots = last && last.covers ? Object.entries(last.covers) : []
      return h('div', { 'data-mediar-tool': 'cover' },
        h(Field, { label: '主标题（[y:…] 里的字标黄）' }, h('input', { style: field, value: theme, maxLength: 60, placeholder: '比如：[y:8页论文]改写人类文明',
          onChange: e => setTheme(e.target.value), 'data-mediar-input': 'cover-theme' })),
        h(Field, { label: '副标题（选填）' }, h('input', { style: field, value: hook, maxLength: 60, onChange: e => setHook(e.target.value), 'data-mediar-input': 'cover-hook' })),
        h('div', { style: { display: 'flex', gap: 8 } },
          h('div', { style: { flex: 1 } }, h(Field, { label: '风格' }, h('select', { style: field, value: style, onChange: e => setStyle(e.target.value), 'data-mediar-input': 'cover-style' },
            COVER_THEMES.map(([v, t]) => h('option', { key: v, value: v }, t))))),
          h('div', { style: { flex: 1 } }, h(Field, { label: '眉标（选填）' }, h('input', { style: field, value: kicker, maxLength: 16, onChange: e => setKicker(e.target.value), 'data-mediar-input': 'cover-kicker' })))),
        h(ActionBtn, { id: 'cover', disabled: !theme.trim() || !props.editable, onClick: go }, '让 mediar 做封面'),
        h('div', { style: { color: C.faint, fontSize: 12, marginTop: 6 } }, '会出 16:9、4:3、3:4 三张，外加一张 160 px 缩略图验收图；要用订阅。'),
        last ? h('div', { style: { marginTop: 12 }, 'data-mediar-last': 'cover' },
          h('div', { style: { display: 'flex', gap: 8, alignItems: 'center' } },
            h('span', { style: { fontWeight: 600 } }, '最近一次：' + short(last.theme || '', 24)),
            h('span', { style: { marginLeft: 'auto', color: last.ok ? C.ok : C.warn, fontSize: 12 } }, last.ok ? '✓ 质检通过' : '! 质检有提醒'), h('span', { style: { color: C.faint, fontSize: 12 } }, when(last.at))),
          (last.fails || []).slice(0, 3).map((m, i) => h('div', { key: 'f' + i }, Row('要改', short(m, 140), C.err))),
          (last.warns || []).slice(0, 3).map((m, i) => h('div', { key: 'w' + i }, Row('提醒', short(m, 140), C.warn))),
          h('div', { style: { display: 'flex', flexWrap: 'wrap', gap: 8, marginTop: 8 } },
            shots.map(([ratio, path]) => h('div', { key: ratio, style: { flex: '1 1 30%', minWidth: 80 } }, h(Picture, { path, label: ratio.replace('x', ':'), maxHeight: 140, openFile: api.openFile })))),
          last.audit_sheet ? h('div', { style: { marginTop: 8 } }, h(Picture, { path: last.audit_sheet, label: '160 px 缩略图验收', openFile: api.openFile })) : null,
          last.out_dir ? h('div', { style: { color: C.faint, fontSize: 12, marginTop: 6, overflowWrap: 'anywhere' } }, '放在 ' + last.out_dir) : null) : null)
    }
    function ScriptTool(props) {
      const [text, setText] = React.useState('')
      const t = text.trim()
      const last = props.last
      const codes = new Set(((last && last.findings) || []).map(f => f.code))
      const other = last ? [...(last.fails || []).map(m => [m, C.err, '要改']), ...(last.warns || []).map(m => [m, C.warn, '提醒'])].filter(([m]) => !codes.has(codeOf(m))) : []
      return h('div', { 'data-mediar-tool': 'script' },
        h(Field, { label: '口播稿、标题或字幕（' + text.length + ' / ' + SCRIPT_MAX + ' 字）' },
          h('textarea', { style: { ...field, minHeight: 96, resize: 'vertical' }, value: text, maxLength: SCRIPT_MAX, onChange: e => setText(e.target.value), 'data-mediar-input': 'script' })),
        h(ActionBtn, { id: 'check', disabled: !t || !props.editable, onClick: () => props.say('查一下这段稿子（去 AI 味、开头和节奏、六个平台的合规），只查不改：\n' + t) }, '查一遍'),
        h(ActionBtn, { id: 'rewrite', quiet: true, disabled: !t || !props.editable, onClick: () => props.say('把这段稿子改写一下：去掉合规风险和 AI 味，意思不变，改完再查一遍：\n' + t) }, '让 mediar 改写'),
        h('div', { style: { color: C.faint, fontSize: 12, marginTop: 6 } }, '抖音、视频号、B 站、小红书、快手、YouTube 的社区规范，加上去 AI 味和开头钩子；查稿子不用订阅。'),
        last ? h('div', { style: { marginTop: 12 }, 'data-mediar-last': 'script' },
          h('div', { style: { display: 'flex', gap: 8, alignItems: 'center' } },
            h('span', { style: { fontWeight: 600, minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' } }, '最近一次：' + short(last.head || '', 20)),
            h('span', { style: { marginLeft: 'auto', flex: 'none', color: (last.fails || []).length ? C.err : (last.warns || []).length ? C.warn : C.ok, fontSize: 12 } },
              (last.fails || []).length ? '✗ ' + last.fails.length + ' 条要改' : (last.warns || []).length ? '! ' + last.warns.length + ' 条提醒' : '✓ 没查出问题'),
            h('span', { style: { color: C.faint, fontSize: 12, flex: 'none' } }, when(last.at))),
          (last.findings || []).map((f, i) => h('div', { key: 'c' + i, 'data-mediar-finding': f.code || i, style: { marginTop: 8, paddingTop: 6, borderTop: '1px solid ' + C.border } },
            h('div', { style: { display: 'flex', gap: 6 } },
              h('span', { style: { color: f.level === 'FAIL' ? C.err : C.warn, fontWeight: 600, fontSize: 12, flex: 'none' } }, f.level === 'FAIL' ? '要改' : '提醒'),
              h('span', { style: { overflowWrap: 'anywhere' } }, f.summary || f.code || '')),
            f.platforms ? h('div', { style: { color: C.faint, fontSize: 12 } }, f.platforms) : null,
            f.fix_hint ? h('div', { style: { color: C.dim, fontSize: 12 } }, '怎么改：' + f.fix_hint) : null)),
          other.map(([m, color, label], i) => h('div', { key: 'o' + i }, Row(label, short(m, 160), color)))) : null)
    }
    // 桌面壳（S-5）补丁 0003 给的系统选文件窗口（只列视频，也能切到所有文件）；新版桌面壳（urjarvis 0.4.9 起）
    // 自带通用文件选择器 __DSH_FILE_PICKER__ 时也用它；网页版没有，只有输入框
    function videoPicker() {
      const w = typeof window !== 'undefined' ? window : globalThis
      const p = w && w.__MEDIAR_VIDEO_PICKER__
      if (p && typeof p.pick === 'function') return p
      const f = w && w.__DSH_FILE_PICKER__
      if (f && typeof f.pick === 'function') {
        return { pick: () => Promise.resolve(f.pick({
          filters: [{ name: '视频', extensions: ['mp4', 'mov', 'm4v', 'mkv', 'webm', 'avi', 'flv', 'ts', 'mts'] }, { name: '所有文件', extensions: ['*'] }],
        })).then(r => Array.isArray(r) ? (r[0] || null) : (r || null)) }
      }
      return null
    }

    // 拆参考视频（dissect_reference_video，免费、在这台电脑上跑）：要拆参考视频扩展；没装时这里就是装扩展的卡片
    function DissectTool(props) {
      const [path, setPath] = React.useState('')
      const [vertical, setVertical] = React.useState('')
      const [pickError, setPickError] = React.useState(null)
      const r = props.rows ? props.rows.find(x => x.id === 'research') : null
      const last = props.last
      if (!r) {
        return h('div', { 'data-mediar-tool': 'dissect', style: { color: C.faint, fontSize: 12 } }, props.rows
          ? '这个版本的 mediar 还不能拆参考视频，更新以后再看。' : '还没读到拆参考视频的扩展装没装（mediar 刚起来时会查一次）。')
      }
      const ready = r.installed && !r.stale && r.usable !== false
      const p = path.trim().replace(/^["'“”]+|["'“”]+$/g, '')
      const go = () => props.say('拆一下这条参考视频：切镜、画面、响度和开头怎么写的，再反推一份能直接做片的蓝图。' + (vertical.trim() ? '赛道是' + vertical.trim() + '。' : '') + '\n' + p)
      const picker = videoPicker()
      // 系统窗口里选的填进路径框，创作者再按「让 mediar 拆这条」；取消了不动路径框
      const pick = async () => {
        setPickError(null)
        try { const f = await picker.pick(); if (f) setPath(f) } catch (e) { setPickError(String((e && e.message) || e)) }
      }
      return h('div', { 'data-mediar-tool': 'dissect' },
        ready ? [
          h('div', { key: 'u', style: { color: C.dim, fontSize: 12 } }, r.unlocks),
          h(Field, { key: 'p', label: picker ? '参考视频（选一个，或者填完整路径）' : '参考视频在这台电脑上的完整路径' },
            h('div', { style: { display: 'flex', gap: 6, alignItems: 'center' } },
              h('input', { style: Object.assign({}, field, { flex: 1, minWidth: 0, width: 'auto' }), value: path, maxLength: 1024, placeholder: '比如 /Users/你/Downloads/爆款.mp4',
                onChange: e => setPath(e.target.value), 'data-mediar-input': 'dissect-path' }),
              picker ? h(ActionBtn, { id: 'dissect-pick', quiet: true, onClick: pick, style: { marginTop: 2, marginRight: 0, whiteSpace: 'nowrap' } }, '选择视频…') : null)),
          pickError ? h('div', { key: 'pe', style: { color: C.err, fontSize: 12 } }, '没打开选文件的窗口：' + short(pickError, 200) + '。可以直接在上面填路径。') : null,
          h(Field, { key: 'v', label: '赛道（选填，比如 财经、科技、美食）' }, h('input', { style: field, value: vertical, maxLength: 20,
            onChange: e => setVertical(e.target.value), 'data-mediar-input': 'dissect-vertical' })),
          h(ActionBtn, { key: 'b', id: 'dissect', disabled: !p || !props.editable, onClick: go }, '让 mediar 拆这条'),
          h('div', { key: 'n', style: { color: C.faint, fontSize: 12, marginTop: 6 } }, '在这台电脑上拆，不花钱、不用订阅；片子越长越久。拆完说「照这个蓝图做一条讲……的」就能接着出片。'),
        ] : h(ExtensionCard, { row: r, say: props.say, hideTitle: true, first: true }),
        last ? h('div', { style: { marginTop: 12 }, 'data-mediar-last': 'dissect' },
          h('div', { style: { display: 'flex', gap: 8, alignItems: 'center' } },
            h('span', { style: { fontWeight: 600, minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' } }, '最近一次：' + short(last.video || '', 28)),
            h('span', { style: { marginLeft: 'auto', color: C.faint, fontSize: 12, flex: 'none' } }, when(last.at))),
          last.playbook ? Row('像哪一类', last.playbook + (last.style ? ' · ' + last.style : '') + (last.ratio ? ' · ' + last.ratio.replace('x', ':') : '')) : null,
          last.asl_s != null ? Row('节奏', '镜头中位 ' + last.asl_s + ' 秒' + (last.cuts_per_min != null ? '，每分钟 ' + last.cuts_per_min + ' 刀' : '')) : null,
          last.gross_cpm != null ? Row('语速', last.gross_cpm + ' 字/分' + (last.lufs != null ? '，响度 ' + last.lufs + ' LUFS' : '')) : null,
          last.hook ? Row('开头 3 秒', short(last.hook, 60)) : null,
          last.sheet ? h('div', { style: { marginTop: 8 } }, h(Picture, { path: last.sheet, label: '开头 15 秒', openFile: api.openFile })) : null,
          last.out_dir ? h('div', { style: { color: C.faint, fontSize: 12, marginTop: 6, overflowWrap: 'anywhere' } }, '放在 ' + last.out_dir) : null) : null)
    }

    // 发布包（create_publish_pack，免费，决策记录 #134）：六个平台的标题、简介、标签、置顶评论、封面、AI 声明一次排好，
    // 写成工作区 publish/ 里的「发布包.md」；只出文字和清单，不上传、不发布。标题由 agent 按这里填的内容起，再调工具查一遍
    function PublishTool(props) {
      const [about, setAbout] = React.useState('')
      const [coll, setColl] = React.useState('')
      const [next, setNext] = React.useState('')
      const t = about.trim()
      const last = props.last
      const covers = props.cover && props.cover.covers ? Object.entries(props.cover.covers) : []
      const go = () => props.say('给这条视频出一份发布包（抖音、视频号、B站、小红书、快手、YouTube）：先按下面的内容起 3 个标题、简介和标签，再出发布包，'
        + '查出要改的改完再出一遍。只出文字，不要上传、不要发布。'
        + (coll.trim() ? '\n合集：' + coll.trim() : '') + (next.trim() ? '\n下期预告：' + next.trim() : '')
        + (covers.length ? '\n封面用最近做的那套：' + covers.map(([r, p]) => r.replace('x', ':') + ' ' + p).join('；') : '')
        + '\n这条讲的是：\n' + t)
      const nf = last ? (last.fails || []).length : 0
      const nw = last ? (last.warns || []).length : 0
      return h('div', { 'data-mediar-tool': 'publish' },
        h(Field, { label: '这条讲什么（一句话，或者贴口播稿；' + about.length + ' / ' + SCRIPT_MAX + ' 字）' },
          h('textarea', { style: { ...field, minHeight: 72, resize: 'vertical' }, value: about, maxLength: SCRIPT_MAX, onChange: e => setAbout(e.target.value), 'data-mediar-input': 'publish-about' })),
        h('div', { style: { display: 'flex', gap: 8 } },
          h('div', { style: { flex: 1, minWidth: 0 } }, h(Field, { label: '合集（选填）' }, h('input', { style: field, value: coll, maxLength: 40,
            onChange: e => setColl(e.target.value), 'data-mediar-input': 'publish-collection' }))),
          h('div', { style: { flex: 1, minWidth: 0 } }, h(Field, { label: '下期预告（选填）' }, h('input', { style: field, value: next, maxLength: 60,
            onChange: e => setNext(e.target.value), 'data-mediar-input': 'publish-next' })))),
        h(ActionBtn, { id: 'publish', disabled: !t || !props.editable, onClick: go }, '让 mediar 出发布包'),
        h('div', { style: { color: C.faint, fontSize: 12, marginTop: 6 } }, (covers.length ? '封面用上面最近做的那套。' : '')
          + '只出文字和发布前要核对的事，不上传、不发布；不用订阅。国内平台的字数上限以后台为准。'),
        last ? h('div', { style: { marginTop: 12 }, 'data-mediar-last': 'publish' },
          h('div', { style: { display: 'flex', gap: 8, alignItems: 'center' } },
            h('span', { style: { fontWeight: 600, minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' } }, '最近一次：' + short(last.title || '', 24)),
            h('span', { style: { marginLeft: 'auto', flex: 'none', color: nf ? C.err : nw ? C.warn : C.ok, fontSize: 12 } },
              nf ? '✗ ' + nf + ' 条要先改' : nw ? '! ' + nw + ' 条提醒' : '✓ 可以发了'),
            h('span', { style: { color: C.faint, fontSize: 12, flex: 'none' } }, when(last.at))),
          (last.platforms || []).length ? Row('平台', last.platforms.map(p => p.name + (p.fails ? ' ✗' + p.fails : p.warns ? ' !' + p.warns : ' ✓')).join('  ')) : null,
          (last.fails || []).slice(0, 3).map((m, i) => h('div', { key: 'f' + i }, Row('要改', short(m, 140), C.err))),
          (last.warns || []).slice(0, 3).map((m, i) => h('div', { key: 'w' + i }, Row('提醒', short(m, 140), C.warn))),
          last.md ? h('div', { style: { display: 'flex', gap: 8, alignItems: 'center', marginTop: 6 } },
            h('span', { style: { color: C.faint, fontSize: 12, minWidth: 0, overflowWrap: 'anywhere' } }, '发布包在 ' + last.md),
            api.openFile ? h(ActionBtn, { id: 'publish-open', quiet: true, onClick: () => api.openFile(last.md), style: { marginTop: 0, marginRight: 0, whiteSpace: 'nowrap', flex: 'none' } }, '打开') : null) : null) : null)
    }

    // 找选题（check_topic 核选题卡、topic_cards 选题库，决策记录 #210）：按钮替创作者发一句，agent 按赛道出 3 张卡、一张张核，
    // 过线的念给创作者挑。选题库在这台电脑上（studio.json 的 topics 是 mediar-mcp 从它现算的）；这里只显示几张、定了哪张、最近几张
    const TOPIC_MAX = 600
    function TopicTool(props) {
      const [about, setAbout] = React.useState('')
      const t = about.trim()
      const last = props.last
      const c = (last && last.counts) || {}
      const go = () => props.say('帮我找选题：先看选题卡怎么填、我上期复盘定下来要改的那件事，按我的赛道出 3 张候选选题卡，一张张核，'
        + '把过线的念给我挑；没过线的告诉我差在哪一格，不要为了过线把分打高。' + (t ? '\n我的赛道和最近想讲的：\n' + t : ''))
      const add = () => props.say('把这个想法记进选题库，先不核：\n' + t)
      return h('div', { 'data-mediar-tool': 'topic' },
        h(Field, { label: '你的赛道、最近想讲的事（选填；' + about.length + ' / ' + TOPIC_MAX + ' 字）' },
          h('textarea', { style: { ...field, minHeight: 56, resize: 'vertical' }, value: about, maxLength: TOPIC_MAX, onChange: e => setAbout(e.target.value), 'data-mediar-input': 'topic-about' })),
        h(ActionBtn, { id: 'topic', disabled: !props.editable, onClick: go }, '让 mediar 出三张选题卡'),
        h(ActionBtn, { id: 'topic-add', quiet: true, disabled: !t || !props.editable, onClick: add }, '先记下这个想法'),
        h('div', { style: { color: C.faint, fontSize: 12, marginTop: 6 } }, '一张卡是「这期就讲什么」、八格落点、三个标题和封面两行字；过了线再写稿。'
          + '选题库只在这台电脑上；核卡要订阅，记想法不用。'),
        last && (c.idea || c.picked || c.published) ? h('div', { style: { marginTop: 12 }, 'data-mediar-last': 'topic' },
          h('div', { style: { display: 'flex', gap: 8, alignItems: 'center' } },
            h('span', { style: { fontWeight: 600 } }, '选题库'),
            h('span', { style: { color: C.dim, fontSize: 12 } }, '备选 ' + (c.idea || 0) + ' · 定了 ' + (c.picked || 0) + ' · 发了 ' + (c.published || 0)),
            h('span', { style: { marginLeft: 'auto', color: C.faint, fontSize: 12, flex: 'none' } }, when(last.at))),
          last.picked ? Row('定了要做', short(last.picked.one_thing || '', 80), C.ok) : null,
          (last.recent || []).filter(x => !last.picked || x.id !== last.picked.id).slice(0, 4).map((x, i) => h('div', { key: 'r' + i },
            Row(x.status_name || '备选', (x.passed === true ? '✓ ' : x.passed === false ? '✗ ' : '') + (x.total != null ? x.total + (x.max ? '/' + x.max : ' 分') + ' ' : '') + short(x.one_thing || '', 70),
              x.passed === false ? C.warn : undefined)))) : null)
    }

    // 数据复盘（publish_ledger 发布账本、review_performance 四关诊断，决策记录 #210）：数是创作者从平台后台读了贴进来的，mediar 不登录任何平台。
    // 按钮替创作者发一句，agent 记数、复盘、给三个改法让创作者挑一个；账本在这台电脑上（studio.json 的 review 是从它现算的）
    const WINDOWS = [['24h', '24 小时'], ['72h', '72 小时'], ['7d', '7 天']]
    function ReviewTool(props) {
      const [nums, setNums] = React.useState('')
      const [which, setWhich] = React.useState('')
      const [win, setWin] = React.useState('72h')
      const t = nums.trim()
      const last = props.last
      const go = () => props.say('把这条片的数记进发布账本，再复盘：看观众在哪一关走掉，下一期只改一件事，给我三个改法挑一个。'
        + '\n哪条：' + (which.trim() || '最近发的一条') + '\n发布后多久读的：' + win + '\n后台的数：\n' + t)
      const log = () => props.say('我刚发了一条片，记进发布账本：标题、平台、成片多少秒不知道的问我；选题库里定了要做的那张直接对上。')
      const d = last && last.last
      const verdict = d ? (d.verdict || (d.thin ? 'thin' : d.weakest ? 'fix' : 'no_data')) : ''
      const nc = last && last.next_change
      return h('div', { 'data-mediar-tool': 'review' },
        h(Field, { label: '后台的数，照着贴（播放、2 秒跳出、5 秒完播、平均播放时长、点赞、收藏、评论、分享、涨粉、主页访问）' },
          h('textarea', { style: { ...field, minHeight: 72, resize: 'vertical' }, value: nums, maxLength: SCRIPT_MAX, onChange: e => setNums(e.target.value), 'data-mediar-input': 'review-nums' })),
        h('div', { style: { display: 'flex', gap: 8 } },
          h('div', { style: { flex: 1, minWidth: 0 } }, h(Field, { label: '哪条片（标题里的几个字；不填是最近发的）' }, h('input', { style: field, value: which, maxLength: 60,
            onChange: e => setWhich(e.target.value), 'data-mediar-input': 'review-which' }))),
          h('div', { style: { flex: 'none', width: 104 } }, h(Field, { label: '发布后多久' }, h('select', { style: field, value: win,
            onChange: e => setWin(e.target.value), 'data-mediar-input': 'review-window' }, WINDOWS.map(([v, n]) => h('option', { key: v, value: v }, n)))))),
        h(ActionBtn, { id: 'review', disabled: !t || !props.editable, onClick: go }, '记数并复盘'),
        h(ActionBtn, { id: 'review-log', quiet: true, disabled: !props.editable, onClick: log }, '刚发了一条，记一下'),
        h('div', { style: { color: C.faint, fontSize: 12, marginTop: 6 } }, '数由你从平台后台读了贴进来，mediar 不登录任何平台；账本只在这台电脑上，发到云端的只有时长和数字。'
          + '发布后 24 小时、72 小时、7 天各读一次；记账不用订阅，复盘要。'),
        last && last.works ? h('div', { style: { marginTop: 12 }, 'data-mediar-last': 'review' },
          h('div', { style: { display: 'flex', gap: 8, alignItems: 'center' } },
            h('span', { style: { fontWeight: 600 } }, '发布账本'),
            h('span', { style: { color: C.dim, fontSize: 12 } }, last.works + ' 条 · ' + (last.with_data || 0) + ' 条有数'),
            h('span', { style: { marginLeft: 'auto', color: C.faint, fontSize: 12, flex: 'none' } }, when(last.at))),
          (last.due || []).slice(0, 3).map((x, i) => h('div', { key: 'd' + i }, Row('该读数了', '《' + short(x.title || '', 40) + '》发布满 ' + x.window, C.warn))),
          d ? Row('最近一次', '《' + short(d.title || '', 30) + '》' + (d.window ? ' · ' + d.window : '')) : null,
          d ? (verdict === 'thin' ? Row('结论', '播放还太少，只记了数，过几天再读一次', C.dim)
            : verdict === 'fix' && d.weakest ? Row('先改这一关', d.weakest + (d.metric ? '（' + d.metric + '）' : ''), C.warn)
              : verdict === 'all_pass' ? Row('结论', '有数的几关都过了', C.ok)
                : Row('结论', '数还不够，先不下结论：把后台别的几项补上再复盘', C.dim)) : null,
          d && d.say && verdict !== 'thin' ? h('div', { style: { color: C.dim, fontSize: 12, marginTop: 2, overflowWrap: 'anywhere' } }, short(d.say, 200)) : null,
          nc ? Row('下一期要改的一件事', short(nc.next_change || '', 120) + (nc.carried_to ? '（已经有一条照它做了）' : ''), nc.carried_to ? C.dim : C.ok) : null,
          (last.lines || []).map((m, i) => h('div', { key: 'l' + i }, Row('系列', short(m, 120))))) : null)
    }

    // 预留的功能按钮：还在做，按钮灰着、写明打算做什么；做好了换成真的工具（和上面的做封面一样替创作者发一句）。
    // 现在一个都没有（找选题、数据复盘做好了，#210）：这一节有预留的才画
    const RESERVED = []
    function ReservedTools() {
      return h('div', { 'data-mediar-tool': 'reserved' },
        h('div', { style: { color: C.faint, fontSize: 12 } }, '这几个还在做，做好了按钮会亮。'),
        RESERVED.map(f => {
          return h('div', { key: f.id, style: { display: 'flex', gap: 10, alignItems: 'flex-start', marginTop: 8 } },
            h('button', { type: 'button', disabled: true, 'aria-disabled': 'true', 'data-mediar-reserved': f.id, title: f.title + '：即将推出',
              style: { flex: 'none', width: 96, boxSizing: 'border-box', padding: '4px 8px', border: '1px dashed ' + C.border, borderRadius: 6, background: 'transparent',
                color: C.faint, font: 'inherit', fontSize: 13, fontWeight: 600, cursor: 'not-allowed' } }, f.title),
            h('div', { style: { flex: 1, minWidth: 0, fontSize: 12, lineHeight: '18px' } },
              h('span', { style: { color: C.dim } }, f.what),
              h('span', { style: { marginLeft: 6, padding: '0 5px', border: '1px solid ' + C.border, borderRadius: 4, color: C.faint, fontSize: 11, whiteSpace: 'nowrap' } }, '即将推出')))
        }))
    }

    // 扩展装没装：独立版有引导的 setup.json（装完 mediar setup 马上重写），哪一版都有 mediar-mcp 的 studio.json；用新的那份
    function extensionRows(setupDoc, studioDoc) {
      const a = setupDoc && Array.isArray(setupDoc.extensions) ? setupDoc : null
      const b = studioDoc && Array.isArray(studioDoc.extensions) ? studioDoc : null
      if (a && b) return (a.at || 0) >= (b.extensions_at || 0) ? a.extensions : b.extensions
      return a ? a.extensions : b ? b.extensions : null
    }

    function ToolsPanel(props) {
      const [doc, err] = usePolledJson(setupPath('studio.json'), 2000)
      const [setupDoc] = usePolledJson(setupPath('setup.json'), 2000)
      const editable = props.useInput ? props.useInput(x => x && (x.phase === 'plain' || x.phase === 'claimed')) : true
      const say = text => {
        if (props.sendNow && props.sendNow(text)) return
        const ia = props.inputActions
        if (ia && ia.setDraft && ia.submit) { ia.setDraft(text); ia.submit() }
      }
      const d = doc || {}
      const extRows = extensionRows(setupDoc, d)   // null：还没读到
      return h('div', { style: { padding: '12px 14px', fontSize: 13, color: C.text, overflow: 'auto', height: '100%', boxSizing: 'border-box' }, 'data-mediar-panel': 'tools' },
        h('div', { style: { display: 'flex', gap: 8, alignItems: 'center' } },
          h('span', { style: { color: '#fff', background: C.brand, borderRadius: 4, padding: '0 6px', fontSize: 11, fontWeight: 600, lineHeight: '18px' } }, 'mediar'),
          h('span', { style: { fontWeight: 600 } }, '工具')),
        h('div', { style: { color: C.faint, fontSize: 12, marginTop: 2 } }, editable ? '按钮替你在对话里说一句，mediar 去做；结果在对话和这里都看得到。' : '正在回答上一句，答完再点。'),
        err && err !== 'empty' ? h('div', { style: { color: C.warn, fontSize: 12, marginTop: 4 } }, err) : null,
        h(Section, { title: '找选题' }, h(TopicTool, { say, editable, last: d.topics })),
        h(Section, { title: '做封面' }, h(CoverTool, { say, editable, last: d.cover })),
        h(Section, { title: '查稿子' }, h(ScriptTool, { say, editable, last: d.script })),
        h(Section, { title: '拆参考视频' }, h(DissectTool, { say, editable, last: d.research, rows: extRows })),
        h(Section, { title: '发布包' }, h(PublishTool, { say, editable, last: d.publish, cover: d.cover })),
        h(Section, { title: '数据复盘' }, h(ReviewTool, { say, editable, last: d.review })),
        RESERVED.length ? h(Section, { title: '即将推出' }, h(ReservedTools)) : null)
    }

    // ── 设置里「配音和数字人」（形态 1，开发文档 S-9：原来 app/ 的配音 / 数字人配置表）─────────────────────────────────────
    // 显示现在用哪个服务（setup.json 的 providers，mediar setup status 写，key 只说填没填）；「修改」经 Host 一半起
    // mediar setup providers，开一个本机一次性网页（studio/provider_page.py），在那里填 key：key 不经过对话、模型和贾维斯的设置。
    const KIND_LABEL = { tts: '配音', avatar: '数字人' }
    const MEDIA_PROVIDERS_FALLBACK = {
      tts: ['minimax', 'elevenlabs', 'openai_compatible', 'custom_http', 'jarvis', 'local_say', 'passthrough'],
      avatar: ['heygen', 'custom_http', 'jarvis', 'passthrough'],
    }
    function MediaEditModal(props) {
      const [formToken, setFormToken] = React.useState('')
      const [supported, setSupported] = React.useState(MEDIA_PROVIDERS_FALLBACK)
      const [tab, setTab] = React.useState('tts')
      const [drafts, setDrafts] = React.useState({
        tts: { provider: '', voice_id: '', model: '', api_base: '', endpoint: '', group_id: '', price_cny_per_1k_chars: '', api_key: '', clear_key: false, has_key: false, now: '' },
        avatar: { provider: '', avatar_id: '', model: '', api_base: '', endpoint: '', price_cny_per_minute: '', api_key: '', clear_key: false, has_key: false, now: '' },
      })
      const [showKey, setShowKey] = React.useState({ tts: false, avatar: false })
      const [loading, setLoading] = React.useState(true)
      const [saving, setSaving] = React.useState(false)
      const [err, setErr] = React.useState('')

      React.useEffect(() => {
        let alive = true
        setLoading(true)
        setErr('')
        const sep = props.url.indexOf('?') >= 0 ? '&' : '?'
        fetch(props.url + sep + 'format=json', { headers: { Accept: 'application/json' }, cache: 'no-store' })
          .then(async r => {
            const doc = await r.json().catch(() => ({}))
            if (!alive) return
            if (!r.ok || !doc.ok) {
              setErr(doc.error || ('无法读取本机配置（HTTP ' + r.status + '）'))
              setLoading(false)
              return
            }
            setFormToken(doc.form_token || '')
            if (doc.supported) setSupported(doc.supported)
            const v = doc.values || {}
            const t = v.tts || {}
            const av = v.avatar || {}
            setDrafts({
              tts: {
                provider: t.provider || '',
                voice_id: t.voice_id || '',
                model: t.model || '',
                api_base: t.api_base || '',
                endpoint: t.endpoint || '',
                group_id: t.group_id || '',
                price_cny_per_1k_chars: t.price_cny_per_1k_chars != null ? String(t.price_cny_per_1k_chars) : '',
                api_key: '',
                clear_key: false,
                has_key: !!t.has_key,
                now: t.now || '没配置',
                own: !!t.own,
              },
              avatar: {
                provider: av.provider || '',
                avatar_id: av.avatar_id || '',
                model: av.model || '',
                api_base: av.api_base || '',
                endpoint: av.endpoint || '',
                price_cny_per_minute: av.price_cny_per_minute != null ? String(av.price_cny_per_minute) : '',
                api_key: '',
                clear_key: false,
                has_key: !!av.has_key,
                now: av.now || '没配置',
                own: !!av.own,
              },
            })
            setLoading(false)
          })
          .catch(e => {
            if (!alive) return
            setErr('连接本机保存通道失败：' + String((e && e.message) || e))
            setLoading(false)
          })
        return () => { alive = false }
      }, [props.url])

      const doCancel = React.useCallback(async () => {
        if (formToken) {
          try {
            await fetch(props.url, {
              method: 'POST',
              headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
              body: JSON.stringify({ form_token: formToken, action: 'cancel' }),
            })
          } catch (e) {}
        }
        if (props.onClosed) props.onClosed()
      }, [props.url, formToken, props.onClosed])

      React.useEffect(() => {
        const onKey = e => { if (e.key === 'Escape') void doCancel() }
        window.addEventListener('keydown', onKey)
        return () => window.removeEventListener('keydown', onKey)
      }, [doCancel])

      const updateField = (k, fieldName, val) => {
        setDrafts(prev => ({ ...prev, [k]: { ...prev[k], [fieldName]: val } }))
      }

      const doSave = async () => {
        if (!formToken) { setErr('本机配置通道尚未就绪，请稍候或关闭重试。'); return }
        setSaving(true)
        setErr('')
        try {
          const r = await fetch(props.url, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
            body: JSON.stringify({
              form_token: formToken,
              tts: {
                provider: drafts.tts.provider,
                voice_id: drafts.tts.voice_id,
                model: drafts.tts.model,
                api_base: drafts.tts.api_base,
                endpoint: drafts.tts.endpoint,
                group_id: drafts.tts.group_id,
                price_cny_per_1k_chars: drafts.tts.price_cny_per_1k_chars,
                api_key: drafts.tts.api_key,
                clear_key: drafts.tts.clear_key ? '1' : '',
              },
              avatar: {
                provider: drafts.avatar.provider,
                avatar_id: drafts.avatar.avatar_id,
                model: drafts.avatar.model,
                api_base: drafts.avatar.api_base,
                endpoint: drafts.avatar.endpoint,
                price_cny_per_minute: drafts.avatar.price_cny_per_minute,
                api_key: drafts.avatar.api_key,
                clear_key: drafts.avatar.clear_key ? '1' : '',
              },
            }),
          })
          const doc = await r.json().catch(() => ({}))
          if (!r.ok || !doc.ok) {
            setErr(doc.error || ('保存失败（HTTP ' + r.status + '）'))
            setSaving(false)
            return
          }
          if (props.onClosed) props.onClosed()
        } catch (e) {
          setErr('写入本机配置失败：' + String((e && e.message) || e))
          setSaving(false)
        }
      }

      const d = drafts[tab]
      const provList = supported[tab] || []
      const inputStyle = {
        display: 'block', boxSizing: 'border-box', width: '100%', height: 32, marginTop: 4, padding: '0 10px',
        border: '1px solid var(--dsw-alias-border-l2, rgba(127,127,127,0.22))', borderRadius: 7,
        background: 'var(--dsw-alias-bg-layer-2, rgba(127,127,127,0.06))', color: C.text, font: 'inherit', fontSize: 13,
      }
      const lblStyle = { display: 'block', marginTop: 10, fontSize: 12, color: C.dim }

      const overlay = h('div', {
        role: 'dialog',
        'aria-modal': 'true',
        'aria-label': '配置配音和数字人',
        'data-mediar-media-modal': '1',
        style: {
          position: 'fixed', inset: 0, zIndex: 2000, display: 'flex', alignItems: 'center', justifyContent: 'center',
          background: 'rgba(0, 0, 0, 0.54)', padding: 16,
        },
      },
      h('div', {
        style: {
          width: 'min(560px, calc(100vw - 32px))', maxHeight: 'calc(100vh - 48px)', overflowY: 'auto',
          borderRadius: 14, border: '1px solid var(--dsw-alias-border-l2, rgba(127,127,127,0.22))',
          background: 'var(--dsw-alias-bg-layer-1, #1e1e1e)', color: C.text,
          boxShadow: '0 18px 48px rgba(0, 0, 0, 0.36)', padding: '18px 20px', boxSizing: 'border-box',
        },
      },
      // 标题栏
      h('div', { style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 10, marginBottom: 10 } },
        h('div', { style: { display: 'flex', alignItems: 'center', gap: 9 } },
          h(MediarIcon, { size: 22 }),
          h('span', { style: { fontSize: 16, fontWeight: 600 } }, '配置配音和数字人（仅存本机）')),
        h('button', {
          type: 'button',
          'aria-label': '关闭',
          onClick: doCancel,
          style: { all: 'unset', cursor: 'pointer', padding: '2px 6px', fontSize: 18, color: C.dim, lineHeight: 1 },
        }, '×')),

      // 本地隐私说明卡片
      h('div', {
        'data-mediar-media-privacy': '1',
        style: {
          display: 'flex', alignItems: 'flex-start', gap: 8, padding: '9px 11px', borderRadius: 9,
          border: '1px solid var(--dsw-alias-border-l3, rgba(127,127,127,0.16))',
          background: 'var(--dsw-alias-bg-layer-2, rgba(127,127,127,0.05))', fontSize: 12, lineHeight: '18px', color: C.dim,
          marginBottom: 12,
        },
      },
      h('svg', {
        width: 15, height: 15, viewBox: '0 0 24 24', fill: 'none', stroke: 'currentColor', strokeWidth: 1.7,
        strokeLinecap: 'round', strokeLinejoin: 'round', 'aria-hidden': 'true',
        style: { flex: 'none', marginTop: 2, color: C.ok },
      }, h('rect', { x: 4, y: 11, width: 16, height: 10, rx: 2 }), h('path', { d: 'M8 11V7a4 4 0 0 1 8 0v4' })),
      h('span', null,
        '您填写的 API Key 与接口地址仅保存在您自己的本地电脑（~/.mediar/providers.json），不会弹出浏览器、不经对话模型，也不会上传到互联网，mediar 不会保存或浏览。')),

      // 切换 Tab：配音 / 数字人
      h('div', {
        style: {
          display: 'inline-flex', gap: 4, padding: 3, borderRadius: 9,
          background: 'var(--dsw-alias-bg-layer-2, rgba(127,127,127,0.06))',
          border: '1px solid var(--dsw-alias-border-l3, rgba(127,127,127,0.16))', marginBottom: 6,
        },
      },
      [['tts', '配音（TTS）'], ['avatar', '数字人（Avatar）']].map(([k, label]) => h('button', {
        key: k,
        type: 'button',
        'data-mediar-media-tab': k,
        onClick: () => setTab(k),
        style: {
          padding: '5px 14px', borderRadius: 6, border: 0, cursor: 'pointer', font: 'inherit', fontSize: 13, fontWeight: 500,
          background: tab === k ? C.brand : 'transparent',
          color: tab === k ? '#fff' : C.dim,
        },
      }, label))),

      loading
        ? h('div', { style: { padding: '20px 0', color: C.dim, fontSize: 13 } }, '正在读取本机配置…')
        : h('div', null,
            h('label', { style: lblStyle }, '服务商（当前：' + (d.now || '未配置') + '）',
              h('select', {
                style: inputStyle,
                value: d.provider,
                'data-mediar-media-input': tab + '-provider',
                onChange: e => updateField(tab, 'provider', e.target.value),
              },
              h('option', { value: '' }, '（保持当前不变）'),
              d.own ? h('option', { value: '__clear__' }, '清空这里的自定义配置') : null,
              provList.map(p => h('option', { key: p, value: p }, p)))),

            d.provider && d.provider !== '__clear__'
              ? h('div', null,
                  h('div', { style: { display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 10 } },
                    h('label', { style: lblStyle }, tab === 'tts' ? '音色 ID（voice_id）' : '形象 ID（avatar_id）',
                      h('input', {
                        style: inputStyle,
                        value: tab === 'tts' ? d.voice_id : d.avatar_id,
                        placeholder: tab === 'tts' ? '如 female-shaonv / alloy' : '如 anna-normal',
                        onChange: e => updateField(tab, tab === 'tts' ? 'voice_id' : 'avatar_id', e.target.value),
                      })),
                    h('label', { style: lblStyle }, '模型名称（选填）',
                      h('input', {
                        style: inputStyle,
                        value: d.model,
                        placeholder: tab === 'tts' ? '如 speech-02-hd' : '模型 ID',
                        onChange: e => updateField(tab, 'model', e.target.value),
                      }))),
                  h('label', { style: lblStyle }, '接口地址（api_base，仅存本机）',
                    h('input', {
                      style: inputStyle,
                      value: d.api_base,
                      placeholder: 'https://...',
                      onChange: e => updateField(tab, 'api_base', e.target.value),
                    })),
                  h('div', { style: { display: 'grid', gridTemplateColumns: tab === 'tts' ? '1fr 1fr' : '1fr', gap: 10 } },
                    tab === 'tts'
                      ? h('label', { style: lblStyle }, 'Group ID（MiniMax 需要）',
                          h('input', {
                            style: inputStyle,
                            value: d.group_id,
                            onChange: e => updateField(tab, 'group_id', e.target.value),
                          }))
                      : null,
                    h('label', { style: lblStyle }, tab === 'tts' ? '单价估费（元 / 千字，选填）' : '单价估费（元 / 分钟，选填）',
                      h('input', {
                        style: inputStyle,
                        value: tab === 'tts' ? d.price_cny_per_1k_chars : d.price_cny_per_minute,
                        placeholder: '0.00',
                        onChange: e => updateField(tab, tab === 'tts' ? 'price_cny_per_1k_chars' : 'price_cny_per_minute', e.target.value),
                      }))),
                  h('label', { style: lblStyle }, 'API 密钥（' + (d.has_key ? '本机已保存，留空保持不变' : '本机尚未填写') + '）',
                    h('div', { style: { display: 'flex', gap: 8, alignItems: 'center', marginTop: 4 } },
                      h('input', {
                        style: { ...inputStyle, marginTop: 0, flex: 1 },
                        type: showKey[tab] ? 'text' : 'password',
                        autoComplete: 'new-password',
                        spellCheck: false,
                        placeholder: d.has_key ? '留空不改，填入新密钥则覆盖' : '仅保存在本机，不会上传互联网',
                        value: d.api_key,
                        onChange: e => updateField(tab, 'api_key', e.target.value),
                      }),
                      h('button', {
                        type: 'button',
                        onClick: () => setShowKey(s => ({ ...s, [tab]: !s[tab] })),
                        style: {
                          height: 32, padding: '0 10px', borderRadius: 7,
                          border: '1px solid var(--dsw-alias-border-l2, rgba(127,127,127,0.22))',
                          background: 'transparent', color: C.text, font: 'inherit', fontSize: 12, cursor: 'pointer',
                        },
                      }, showKey[tab] ? '隐藏' : '显示'))),
                  d.has_key
                    ? h('label', { style: { display: 'inline-flex', alignItems: 'center', gap: 6, marginTop: 8, fontSize: 12, color: C.dim, cursor: 'pointer' } },
                        h('input', {
                          type: 'checkbox',
                          checked: !!d.clear_key,
                          onChange: e => updateField(tab, 'clear_key', e.target.checked),
                        }),
                        '清除本机已保存的该密钥')
                    : null)
              : h('div', { style: { padding: '12px 0', fontSize: 12.5, color: C.dim } },
                  d.provider === '__clear__'
                    ? '保存后将移除您针对此项的本机自定义配置。'
                    : '请在上方「服务商」下拉框中选择要配置的服务（如 minimax / elevenlabs / openai_compatible / heygen 等）。')),

      err
        ? h('div', { style: { marginTop: 10, padding: '8px 10px', borderRadius: 7, background: 'rgba(217,48,37,0.14)', color: C.err, fontSize: 12.5 } }, err)
        : null,

      h('div', { style: { display: 'flex', justifyContent: 'flex-end', gap: 8, marginTop: 16, paddingTop: 12, borderTop: '1px solid var(--dsw-alias-border-l3, rgba(127,127,127,0.14))' } },
        h('button', {
          type: 'button',
          onClick: doCancel,
          disabled: saving,
          style: {
            height: 34, padding: '0 14px', borderRadius: 8,
            border: '1px solid var(--dsw-alias-border-l2, rgba(127,127,127,0.22))',
            background: 'transparent', color: C.text, font: 'inherit', fontSize: 13, fontWeight: 500, cursor: 'pointer',
          },
        }, '取消'),
        h('button', {
          type: 'button',
          onClick: doSave,
          disabled: loading || saving,
          'data-mediar-media-save': '1',
          style: {
            height: 34, padding: '0 16px', borderRadius: 8, border: 0,
            background: C.brand, color: '#fff', font: 'inherit', fontSize: 13, fontWeight: 600,
            cursor: loading || saving ? 'default' : 'pointer', opacity: loading || saving ? 0.6 : 1,
          },
        }, saving ? '正在保存到本机…' : '保存到本机'))))

      const RD = api.reactDom
      return RD && typeof RD.createPortal === 'function' ? RD.createPortal(overlay, document.body) : overlay
    }

    function MediaSection() {
      const st = useSetupStatus()
      const [mine, setMine] = React.useState(null)
      const [sent, setSent] = React.useState(false)
      const job = useJob('providers', mine)
      const snap = useForm()
      const canEdit = !!(api.form && snap.writable)
      const canModal = !!(api.reactDom && typeof document !== 'undefined')
      const prov = (job && job.state === 'done' && job.providers && (!st || (job.at || 0) > (st.at || 0)) ? job.providers : st && st.providers) || null
      const btn = { display: 'inline-block', padding: '6px 14px', borderRadius: 6, background: C.brand, color: '#fff', textDecoration: 'none', fontWeight: 600, fontSize: 13 }
      const url = job && job.state === 'pending' && safeUrl(job.url) && (!job.expires_at || job.expires_at * 1000 > Date.now()) ? job.url : null
      const rows = prov ? ['tts', 'avatar'].map(k => {
        const r = prov[k] || {}
        const id = k === 'tts' ? r.voice_id : r.avatar_id
        return h('div', { key: k, style: { marginTop: 10 }, 'data-mediar-provider': k },
          h('div', { style: { fontWeight: 600 } }, KIND_LABEL[k]),
          Row('服务', r.ready ? r.provider + '（' + (r.source_label || r.source || '') + '）' : '没配置', r.ready ? C.text : C.warn),
          id ? Row(k === 'tts' ? '音色' : '形象', id, C.dim) : null,
          r.ready && r.source !== 'local_fallback' ? Row('key', r.has_key ? '已填（仅存本机）' : '没填', r.has_key ? C.dim : C.warn, { 'data-mediar-provider-key': k }) : null)
      }) : [h('p', { key: 'none', style: { color: C.dim } }, '还没读到这台电脑上的配置（mediar 刚起来时会查一次）。')]
      let action
      if (url) {
        action = h('div', { style: { marginTop: 14 }, 'data-mediar-provider-page': 'inline' },
          h('div', { style: { color: C.dim, fontSize: 12.5 } }, '已打开应用内配置卡片（全程不经过浏览器，填写后仅保存在本机电脑）。'),
          h(MediaEditModal, { url, onClosed: () => setSent(false) }))
      } else if (!canEdit) {
        action = h('p', { style: { color: C.dim, marginTop: 14 } }, '这里改不了（这个版本的界面不支持）：在终端里运行 mediar setup providers，会打开本机配置窗口。')
      } else {
        action = h('div', { style: { marginTop: 14 } },
          h('button', { type: 'button', 'data-mediar-provider-edit': '1', disabled: sent && (!job || job.state === 'running'),
            onClick: async () => { setSent(true); const id = await request('providers', ['inline']); setMine(id); if (!id) setSent(false) },
            style: { ...btn, border: 0, font: 'inherit', fontWeight: 600, cursor: 'pointer' } }, '修改'),
          job && job.id === mine && job.state === 'done' && !job.cancelled ? h('span', { style: { marginLeft: 10, color: C.ok } }, '已保存在本机电脑') : null,
          job && job.id === mine && job.state === 'failed' ? h('div', { style: { marginTop: 6, color: C.warn } }, job.error || '没改成') : null)
      }
      return h('div', { 'data-mediar-settings': 'media', style: { color: C.text, fontSize: 14 } },
        h('div', { style: { fontSize: 16, fontWeight: 600, marginBottom: 4 } }, '配音和数字人'),
        h('div', { style: { color: C.dim, fontSize: 13 } }, '出片时的配音和数字人用哪家的服务。不填就用 mediar 账号托管的（有的话）或本机能用的。'),
        h('div', {
          'data-mediar-privacy-note': 'media',
          style: {
            marginTop: 10, padding: '8px 11px', borderRadius: 8, fontSize: 12, lineHeight: '18px', color: C.dim,
            border: '1px solid ' + C.border, background: C.bg,
          },
        }, '本地隐私保障：您自行配置的 API Key 与接口地址仅加密保存在您自己的本地电脑（~/.mediar/providers.json），不会上传到互联网，mediar 也不会保存、转发或浏览。点击「修改」仅在应用内弹出卡片填写，不打开外部浏览器。'),
        rows, action,
        h('div', { style: { color: C.faint, fontSize: 12, marginTop: 12 } }, '更细的设置（请求头、自定义接口）可在本地配置卡片或对话里设置；请妥善保管您自己的密钥。'))
    }

    function InlineLicenseButton(props) {
      const [licMine, setLicMine] = React.useState(null)
      const licJob = useJob('license', licMine)
      const portalUrl = licJob && licJob.state === 'pending' && safeUrl(licJob.url) ? licJob.url : null
      return h('div', null,
        h('button', {
          type: 'button',
          onClick: async () => { setLicMine(await request('license', ['inline'])) },
          style: props.btnStyle,
        }, props.label),
        props.center
          ? h('a', {
              href: props.center, target: '_blank', rel: 'noopener noreferrer',
              'data-mediar-account-center': props.accountCenter ? '1' : undefined,
              style: props.ghostStyle,
            }, props.centerLabel)
          : null,
        portalUrl
          ? h(LicenseActivateModal, {
              url: portalUrl,
              formToken: licJob.form_token,
              onClosed: () => { setLicMine(null); void request('status') },
            })
          : null)
    }

    function MediarIcon(props) {
      const size = (props && props.size) || 16
      return h('svg', { viewBox: '0 0 512 512', width: size, height: size, 'aria-hidden': true },
        h('rect', { width: 512, height: 512, rx: 112, fill: '#1d1511' }),
        h('path', { d: 'M146 306 V170 M146 216 a55 55 0 0 1 110 0 V306 M256 216 a55 55 0 0 1 110 0 V306', fill: 'none', stroke: '#fff', strokeWidth: 50, strokeLinecap: 'round', strokeLinejoin: 'round' }),
        h('rect', { x: 121, y: 346, width: 270, height: 30, rx: 15, fill: '#ff6a00' }))
    }

    function Row(label, value, color, attrs) {
      return h('div', { style: { display: 'flex', gap: 8, lineHeight: '20px' }, ...(attrs || {}) },
        h('span', { style: { color: C.faint, minWidth: 36, flex: 'none' } }, label),
        h('span', { style: { color: color || C.text, overflowWrap: 'anywhere' } }, value))
    }

    function MediarCard(props) {
      const tool = String(props.toolName || '').replace(PREFIX, '')
      const label = LABELS[tool] || tool
      const [open, setOpen] = React.useState(false)
      const box = { border: '1px solid ' + C.border, borderRadius: 8, background: C.bg, padding: '8px 10px', margin: '4px 0', fontSize: 13, color: C.text }
      const tag = h('span', { style: { color: '#fff', background: C.brand, borderRadius: 4, padding: '0 6px', fontSize: 11, fontWeight: 600, lineHeight: '18px' } }, 'mediar')
      if (props.phase !== 'result') {
        return h('div', { style: box, 'data-mediar-card': tool },
          h('div', { style: { display: 'flex', gap: 8, alignItems: 'center' } }, tag, h('span', null, label), h('span', { style: { color: C.dim } }, '正在做…')))
      }
      const block = props.block || {}
      const d = parse(block)
      const args = argsOf(props)
      const st = status(block, d, tool)
      const target = (d && (d.element || (d.skill && d.skill.split(' ').slice(1).join(' ')))) || args.element || ''
      const head = h('div', { style: { display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' } },
        tag, h('span', { style: { fontWeight: 600 } }, label), target ? h('span', { style: { color: C.dim } }, short(target, 40)) : null,
        h('span', { style: { marginLeft: 'auto', color: st.color, fontWeight: 600 } }, st.mark + (st.text ? ' ' + st.text : '')))
      const rows = []
      const gate = gateOf(block)
      if (gate) rows.push(Row('需要', short(gateSay(block, gate), 240), C.warn))
      else if (block.isError) rows.push(Row('原因', short(textOf(block), 200), C.err))
      let account = null
      if (tool === 'mediar_account' && d && typeof d === 'object') {
        if (d.connected) rows.push(Row('账号', (d.user || '') + (d.entitled ? '，订阅 ' + (d.plan_name || d.plan || '有效') : '，没有有效订阅')))
        if (d.done) rows.push(Row('结果', short(d.done, 160)))
        const pend = d.pending
        const url = pend && safeUrl(pend.verification_url)
        // 一次性的免登录链接优先（account_center 动作给的），没有就给普通的账号中心网址（要自己登录）
        const center = safeUrl(d.account_center_link) || (!d.pending && d.connected && !d.entitled ? safeUrl(d.account_center) : null)
        const btn = { display: 'inline-block', marginTop: 8, padding: '5px 12px', borderRadius: 6, background: C.brand, color: '#fff',
          textDecoration: 'none', fontWeight: 600, fontSize: 13 }
        if (url) {
          account = h('div', { style: { marginTop: 8, padding: '8px 10px', border: '1px dashed ' + C.border, borderRadius: 6 } },
            h('div', { style: { color: C.dim, fontSize: 12 } }, '在浏览器里登录或注册 mediar 账号，核对页面上的验证码和这里一样，再点确认：'),
            h('div', { style: { fontFamily: 'ui-monospace, Menlo, Consolas, monospace', fontSize: 20, fontWeight: 700, letterSpacing: 2, margin: '6px 0' } },
              pend.user_code || ''),
            h('a', { href: url, target: '_blank', rel: 'noopener noreferrer', style: btn, 'data-mediar-connect': '1' }, '在浏览器里打开'),
            h('div', { style: { color: C.faint, fontSize: 12, marginTop: 6 } }, '验证码 10 分钟内有效。'))
        } else if (center) {
          account = h('div', null,
            h('a', { href: center, target: '_blank', rel: 'noopener noreferrer', style: btn, 'data-mediar-account-center': '1' },
              d.entitled ? '打开账号中心' : '打开账号中心开通'),
            d.account_center_link ? h('div', { style: { color: C.faint, fontSize: 12, marginTop: 6 } }, '这个链接 2 分钟内点一次有效，打开时已经登录。') : null)
        }
      } else if (gate === 'editor_missing' && /mediar_runtime\(action="install"\)/.test(textOf(block))) {
        // 替创作者说一句「装 mediar 编辑器」，agent 调 mediar_runtime 装（不在这里下载：装多大、从哪下都由 agent 先讲清楚）
        const m = /约 (\d+) MB/.exec(textOf(block))
        const send = text => { const ia = props.inputActions; if (ia && ia.setDraft && ia.submit) { ia.setDraft(text); ia.submit() } }
        if (props.inputActions) account = h('button', {
          type: 'button', 'data-mediar-install': 'editor', onClick: () => send('装 mediar 编辑器'),
          style: { all: 'unset', cursor: 'pointer', display: 'inline-block', marginTop: 8, padding: '5px 12px', borderRadius: 6, background: C.brand, color: '#fff', fontWeight: 600, fontSize: 13 },
        }, '装 mediar 编辑器' + (m ? '（约 ' + m[1] + ' MB）' : ''))
      } else if (gate === 'image_unconfigured' || gate === 'wallet_insufficient') {
        // AI 图生成不了：替创作者说一句，agent 照报错里的下一步做（连账号走 mediar_account 的 connect；充值拿一次性的账号中心链接）
        const send = text => { const ia = props.inputActions; if (ia && ia.setDraft && ia.submit) { ia.setDraft(text); ia.submit() } }
        const btnStyle = { all: 'unset', cursor: 'pointer', display: 'inline-block', marginTop: 8, padding: '5px 12px', borderRadius: 6, background: C.brand,
          color: '#fff', fontWeight: 600, fontSize: 13 }
        if (gate === 'image_unconfigured') {
          rows.push(Row('两条路', '连接 mediar 账号，AI 图经 mediar 生成、按张从钱包扣；或者用你自己的生图服务（OpenAI 格式），跟我说怎么配。', C.dim))
          if (props.inputActions) account = h('button', { type: 'button', 'data-mediar-install': 'account', onClick: () => send('连接 mediar 账号'), style: btnStyle },
            '连接 mediar 账号')
        } else if (props.inputActions) {
          account = h('button', { type: 'button', 'data-mediar-install': 'account-center', onClick: () => send('打开 mediar 账号中心，我去充值'), style: btnStyle },
            '打开账号中心充值')
        }
      } else if (gate === 'cost_confirm_required') {
        // 生成示意图前的报价：同意了替创作者说一句，agent 带上报价编号再调一次；不同意也说一句，agent 就不生成
        const send = text => { const ia = props.inputActions; if (ia && ia.setDraft && ia.submit) { ia.setDraft(text); ia.submit() } }
        const m = /一共约 (¥[\d.]+)/.exec(textOf(block))
        const btnStyle = { all: 'unset', cursor: 'pointer', display: 'inline-block', marginTop: 8, marginRight: 8, padding: '5px 12px', borderRadius: 6,
          background: C.brand, color: '#fff', fontWeight: 600, fontSize: 13 }
        const ghostStyle = { all: 'unset', cursor: 'pointer', display: 'inline-block', marginTop: 8, padding: '4px 11px', borderRadius: 6,
          border: '1px solid ' + C.border, color: C.text, fontWeight: 500, fontSize: 13 }
        if (props.inputActions) account = h('div', null,
          h('button', { type: 'button', 'data-mediar-cost-confirm': 'yes', onClick: () => send('同意，生成这批示意图' + (m ? '（约 ' + m[1] + '）' : '')), style: btnStyle },
            '同意生成' + (m ? '（约 ' + m[1] + '）' : '')),
          h('button', { type: 'button', 'data-mediar-cost-confirm': 'no', onClick: () => send('这批示意图不生成了'), style: ghostStyle }, '不生成'))
      } else if (gate === 'no_active_entitlement' || gate === 'login_required') {
        // 报错文字里带着商城或账号中心的网址（mediar_mcp.py check_entitlement）
        const m = /https?:\/\/[^\s，。；）)]+/.exec(gateSay(block, gate)) || /https?:\/\/[^\s，。；）)]+/.exec(textOf(block))
        const center = m && safeUrl(m[0])
        const btnStyle = { display: 'inline-block', marginTop: 8, marginRight: 8, padding: '5px 12px', borderRadius: 6, background: C.brand, color: '#fff', textDecoration: 'none', fontWeight: 600, fontSize: 13 }
        const ghostStyle = { display: 'inline-block', marginTop: 8, padding: '4px 11px', borderRadius: 6, border: '1px solid ' + C.border, color: C.text, textDecoration: 'none', fontWeight: 500, fontSize: 13 }
        if (gate === 'no_active_entitlement' && center) {
          account = LAUNCHER && api.form
            ? h(InlineLicenseButton, { btnStyle, ghostStyle, label: '激活 / 同步授权', center, centerLabel: '打开账号中心开通', accountCenter: true })
            : h('a', { href: center, target: '_blank', rel: 'noopener noreferrer', 'data-mediar-account-center': '1', style: btnStyle }, '打开账号中心开通')
        } else if (gate === 'login_required' && LAUNCHER && api.form) {
          account = h(InlineLicenseButton, { btnStyle, ghostStyle, label: '免费注册试用 / 激活授权', center, centerLabel: '了解网站详情与购买 ↗' })
        }
      } else if (d && typeof d === 'object') {
        if (d.before !== undefined) rows.push(Row('改前', short(d.before, 80), C.dim))
        if (d.after !== undefined) rows.push(Row('改后', short(d.after, 80)))
        const s = summary(tool, d, args)
        if (s) rows.push(Row('结果', s))
        const qa = d.qa || {}
        if (tool === 'check_script' || tool === 'create_cover' || tool === 'create_publish_pack' || tool === 'check_topic') {
          const q = tool === 'create_cover' ? qa : d
          for (const m of (q.fails || []).slice(0, 3)) rows.push(Row('要改', short(m, 140), C.err))
          for (const m of (q.warns || []).slice(0, 2)) rows.push(Row('提醒', short(m, 140), C.warn))
        }
        if (tool === 'review_performance') (d.options || []).slice(0, 3).forEach((m, i) => rows.push(Row('改法 ' + (i + 1), short(m, 140))))
        if (d.warning && typeof d.warning === 'string') rows.push(Row('提醒', short(d.warning, 160), C.warn))
        for (const m of (qa.fail || []).slice(0, 3)) rows.push(Row('fail', short(m, 120), C.err))
        for (const m of (qa.this_step || []).slice(0, 3)) rows.push(Row('提醒', short(m, 120), C.warn))
        if (d.attention) rows.push(Row('注意', short(d.attention, 160), C.warn))
        if (d.note && typeof d.note === 'string') rows.push(Row('说明', short(d.note, 160), C.dim))
        // 这次调了付费服务（配音、数字人、生图）：花了多少、怎么算的（开发文档 G-2）。出错时钱已经花了的话写在报错文字里
        if (d.cost && typeof d.cost.text === 'string' && d.cost.text) rows.push(Row('花费', short(d.cost.text, 200), C.dim, { 'data-mediar-cost': '1' }))
      } else if (!block.isError) {
        const t = textOf(block)
        if (t) rows.push(Row('结果', short(t, 160)))
      }
      const toolsTab = tool === 'create_cover' || tool === 'check_script' || tool === 'create_publish_pack'
        || tool === 'check_topic' || tool === 'topic_cards' || tool === 'publish_ledger' || tool === 'review_performance'
      const side = api.openTab && tool !== 'mediar_account' && tool !== 'mediar_runtime' && !gate ? h('button', {
        type: 'button', onClick: () => api.openTab(toolsTab ? TOOLS_KIND : KIND),
        style: { all: 'unset', cursor: 'pointer', color: C.faint, fontSize: 12, marginTop: 4, marginRight: 14 },
      }, toolsTab ? '在右栏的「mediar 工具」里看' : '在右栏看剪辑视图') : null
      const detail = h('button', {
        type: 'button', onClick: () => setOpen(!open),
        style: { all: 'unset', cursor: 'pointer', color: C.faint, fontSize: 12, marginTop: 4 },
      }, open ? '收起详情 ▴' : '详情 ▾')
      const pre = open ? h('pre', {
        style: { whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', maxHeight: 320, overflow: 'auto', fontSize: 12, color: C.dim, margin: '6px 0 0', borderTop: '1px solid ' + C.border, paddingTop: 6 },
      }, d ? JSON.stringify(d, null, 1) : textOf(block)) : null
      const shots = d && typeof d === 'object' && (d.frame_before || d.frame_after)
        ? h('div', { style: { display: 'flex', gap: 8, marginTop: 8 } },
          d.frame_before ? h(Shot, { frame: d.frame_before, label: '改前', openFile: props.openFile }) : null,
          d.frame_after ? h(Shot, { frame: d.frame_after, label: '改后', openFile: props.openFile }) : null)
        : tool === 'create_cover' && d && d.audit_sheet ? h('div', { style: { marginTop: 8 } }, h(Picture, { path: d.audit_sheet, label: '160 px 缩略图验收', openFile: props.openFile }))
          : null
      const ivp = d && typeof d === 'object' ? (tool === 'interview' && d.question ? d : (d.interview && d.interview.question ? d.interview : null)) : null
      const ask = ivp ? h(InterviewAsk, { p: ivp, inputActions: props.inputActions }) : null
      return h('div', { style: box, 'data-mediar-card': tool }, head, rows.length ? h('div', { style: { marginTop: 6 } }, rows) : null, account, ask, shots,
        h('div', null, side, detail), pre)
    }

    // 需求访谈的一道题（studio/interview.py）：三个选项 + 自己说。点了替创作者往对话里发一句，agent 再调 interview(action="answer")；
    // 只发一次（发过的按钮变灰），没有输入框操作的宿主只显示题目和选项
    function InterviewAsk(props) {
      const p = props.p || {}
      const q = p.question || {}
      const [sent, setSent] = React.useState(null)
      const [draft, setDraft] = React.useState('')
      const ia = props.inputActions
      const can = !!(ia && ia.setDraft && ia.submit) && !sent
      const send = (key, text) => { if (!can) return; setSent(key); ia.setDraft(text); ia.submit() }
      const btn = o => h('button', {
        type: 'button', key: o.key, disabled: !can, 'data-mediar-interview-option': o.key,
        onClick: () => send(o.key, o.key + '. ' + o.label),
        style: { all: 'unset', cursor: can ? 'pointer' : 'default', display: 'block', boxSizing: 'border-box', width: '100%', marginTop: 6,
          padding: '6px 10px', borderRadius: 6, lineHeight: '18px', fontSize: 13, overflowWrap: 'anywhere',
          border: '1px solid ' + (o.recommended ? C.brand : C.border), color: C.text, opacity: sent && sent !== o.key ? 0.5 : 1,
          background: sent === o.key ? 'rgba(255,106,0,.12)' : 'transparent' },
      }, h('b', { style: { marginRight: 6 } }, o.key + '.'), o.label, o.recommended ? h('span', { style: { color: C.brand, marginLeft: 6, fontSize: 12 } }, '推荐') : null)
      const known = q.kind === 'confirm' && Array.isArray(p.known) ? p.known : []
      const custom = q.custom || {}
      const submitOwn = () => { const t = draft.trim(); if (t) send('D', 'D. ' + t) }
      return h('div', { style: { marginTop: 8, padding: '8px 10px', border: '1px dashed ' + C.border, borderRadius: 6 }, 'data-mediar-interview': q.id || '' },
        h('div', { style: { color: C.faint, fontSize: 12 } }, (p.stage_name || '需求访谈') + (p.progress ? ' · 第 ' + p.progress.this_stage_asked + ' 问' : '')),
        h('div', { style: { fontWeight: 600, marginTop: 2 } }, q.text || ''),
        q.why ? h('div', { style: { color: C.dim, fontSize: 12, marginTop: 2 } }, q.why) : null,
        known.length ? h('div', { style: { marginTop: 6 } }, known.map((k, i) => Row(k.label, k.value + (k.from ? '（' + k.from + '）' : ''), null, { key: i }))) : null,
        (q.options || []).map(btn),
        h('div', { style: { display: 'flex', gap: 6, marginTop: 6 } },
          h('input', {
            type: 'text', value: draft, disabled: !can, placeholder: 'D. ' + (custom.placeholder || '其他：自己说'),
            onChange: e => setDraft(e.target.value), onKeyDown: e => { if (e.key === 'Enter' && !e.isComposing) submitOwn() },
            'data-mediar-interview-own': '1',
            style: { flex: '1 1 auto', minWidth: 0, padding: '5px 8px', borderRadius: 6, border: '1px solid ' + C.border, background: 'transparent', color: C.text, fontSize: 13 },
          }),
          h('button', { type: 'button', disabled: !can || !draft.trim(), onClick: submitOwn, 'data-mediar-interview-send': '1',
            style: { all: 'unset', cursor: can && draft.trim() ? 'pointer' : 'default', padding: '5px 12px', borderRadius: 6, background: C.brand, color: '#fff',
              fontWeight: 600, fontSize: 13, opacity: can && draft.trim() ? 1 : 0.5 } }, '发送')))
    }

    // ── 独立版首页下半屏全幅品牌宣传与云服务转化展台（仅在空白新会话 Hero 首屏铺满下部，进入对话后自动收起）───────────────
    const DEFAULT_PROMO_CARDS = [
      {
        step: '01',
        icon: 'compass',
        title: '千万粉视听方法论编导',
        desc: '覆盖科技、财经、科普、人文等 10 大垂类 Playbook，支持本地参考真片逐帧拆解切镜节奏、语速响度与开头钩子，自动输出零重复分镜蓝图。',
        meta: '分镜规划 · 真片反推拆解',
      },
      {
        step: '02',
        icon: 'film',
        title: '96+ 套高定动态分镜直出',
        desc: '告别静态拼图：自动渲染滚动数字卡、议程宫格、正反划掉卡与金句条，合成多音色配音、情绪 BGM、节拍微音效并标准化至 -12 LUFS。',
        meta: '无头动态渲染 · 母带混音',
      },
      {
        step: '03',
        icon: 'layout',
        title: '多比例封面与六平台合规',
        desc: '一键生成 16:9、4:3、3:4 高点击封面并附 160px 缩略图可读性审校；同步扫描抖音、B站、视频号、小红书、快手、YouTube 违禁词与去 AI 味。',
        meta: '三比例封面 · 六平台发布包',
      },
      {
        step: '04',
        icon: 'sliders',
        title: 'mediarcut 自然语言精剪',
        desc: '成片同步输出标准时间线工程：对话里说「把这句数字改成 9600 亿」「加一条金句条」即刻落轨并自动执行安全区质检，每一步均可整条撤销。',
        meta: '对话改时间线 · 桌面端精修',
      },
    ]

    function PromoLineIcon(props) {
      const common = { width: 16, height: 16, viewBox: '0 0 24 24', fill: 'none', stroke: 'currentColor', strokeWidth: 1.6, strokeLinecap: 'round', strokeLinejoin: 'round', 'aria-hidden': 'true' }
      if (props.name === 'film') {
        return h('svg', common,
          h('rect', { x: 2.5, y: 4, width: 19, height: 16, rx: 2.5 }),
          h('path', { d: 'M7 4v16M17 4v16M2.5 9.5h4.5M17 9.5h4.5M2.5 14.5h4.5M17 14.5h4.5' }))
      }
      if (props.name === 'layout') {
        return h('svg', common,
          h('rect', { x: 3, y: 3.5, width: 18, height: 17, rx: 2.5 }),
          h('path', { d: 'M3 9.5h18M9.5 9.5v11' }))
      }
      if (props.name === 'sliders') {
        return h('svg', common,
          h('path', { d: 'M4 7h9M17 7h3M15 5v4M4 12h3M11 12h9M9 10v4M4 17h11M19 17h1M17 15v4' }))
      }
      return h('svg', common,
        h('circle', { cx: 12, cy: 12, r: 9 }),
        h('polygon', { points: '15.8 8.2 13.6 13.6 8.2 15.8 10.4 10.4 15.8 8.2' }))
    }

    function ensureHeroShowcaseStyle() {
      if (typeof document === 'undefined' || document.getElementById('mediar-hero-showcase-css')) return
      const st = document.createElement('style')
      st.id = 'mediar-hero-showcase-css'
      st.textContent = `
        [data-content-phase="hero"] [data-conversation-scroll]:has([data-mediar-hero-promo-host="1"]) {
          justify-content: flex-start !important;
        }
        [data-content-phase="hero"] [data-conversation-scroll]:has([data-mediar-hero-promo-host="1"]) > [data-composer-seat] {
          flex: 0 0 auto !important;
          padding-top: clamp(18px, 3.2vh, 36px) !important;
        }
        [data-content-phase="hero"] [data-conversation-scroll]:has([data-mediar-hero-promo-host="1"]) > [data-composer-seat] [class*="composerHero"] {
          padding-bottom: 10px !important;
        }
        [data-mediar-hero-promo-host="1"] {
          flex: 1 1 auto;
          display: flex;
          flex-direction: column;
          width: 100%;
          max-width: 1180px;
          margin: 0 auto;
          box-sizing: border-box;
          padding: 6px 24px 20px;
          min-height: 0;
        }
        .mhp-deck {
          flex: 1 1 auto;
          display: flex;
          flex-direction: column;
          justify-content: space-between;
          gap: 16px;
          width: 100%;
          box-sizing: border-box;
          padding: 20px 22px 16px;
          border-radius: 16px;
          border: 1px solid var(--dsw-alias-border-l2, rgba(127, 127, 127, 0.16));
          background: var(--dsw-alias-bg-layer-1, rgba(255, 255, 255, 0.025));
          color: var(--dsw-alias-label-primary);
        }
        .mhp-studio-split {
          display: grid;
          grid-template-columns: minmax(290px, 0.94fr) minmax(360px, 1.16fr);
          gap: 22px;
          align-items: stretch;
          min-height: 0;
        }
        @media (max-width: 960px) {
          .mhp-studio-split { grid-template-columns: 1fr; }
        }
        .mhp-studio-left {
          display: flex;
          flex-direction: column;
          justify-content: space-between;
          gap: 14px;
          min-width: 0;
        }
        .mhp-top {
          display: flex;
          align-items: flex-start;
          justify-content: space-between;
          gap: 24px;
          flex-wrap: wrap;
        }
        .mhp-copy {
          flex: 1 1 480px;
          min-width: 0;
        }
        .mhp-eyebrow {
          display: inline-flex;
          align-items: center;
          gap: 8px;
          font-size: 11.5px;
          line-height: 16px;
          font-weight: 500;
          color: var(--dsw-alias-label-secondary);
          margin-bottom: 8px;
        }
        .mhp-dot {
          width: 6px;
          height: 6px;
          border-radius: 50%;
          background: var(--mhp-accent, #f97316);
          flex: none;
        }
        .mhp-headline {
          margin: 0;
          font-size: 20px;
          line-height: 27px;
          font-weight: 600;
          letter-spacing: -0.02em;
          color: var(--dsw-alias-label-primary);
        }
        .mhp-subline {
          margin: 8px 0 0;
          font-size: 13px;
          line-height: 20px;
          color: var(--dsw-alias-label-secondary);
          max-width: 820px;
        }
        .mhp-actions {
          display: flex;
          flex-direction: column;
          align-items: flex-end;
          gap: 8px;
          flex: 0 0 auto;
        }
        @media (max-width: 960px) {
          .mhp-actions { align-items: flex-start; }
        }
        .mhp-btn-row {
          display: flex;
          align-items: center;
          gap: 8px;
          flex-wrap: wrap;
        }
        .mhp-btn-primary {
          display: inline-flex;
          align-items: center;
          justify-content: center;
          height: 36px;
          padding: 0 16px;
          border-radius: 8px;
          border: 0;
          background: var(--mhp-accent, #f97316);
          color: var(--mhp-accent-fg, #fff);
          font: inherit;
          font-size: 13px;
          font-weight: 600;
          cursor: pointer;
          white-space: nowrap;
          text-decoration: none;
          box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.2);
          transition: background-color 0.14s ease, transform 0.1s ease;
        }
        .mhp-btn-primary:hover { background: var(--mhp-accent-hover, #ea580c); }
        .mhp-spec-list {
          display: flex;
          flex-direction: column;
          gap: 8px;
          padding-top: 10px;
          border-top: 1px solid var(--dsw-alias-border-l1, rgba(127, 127, 127, 0.12));
        }
        .mhp-spec-row {
          display: flex;
          align-items: flex-start;
          gap: 10px;
          font-size: 12.5px;
          line-height: 18px;
          color: var(--dsw-alias-label-secondary);
        }
        .mhp-spec-icon {
          width: 24px;
          height: 24px;
          border-radius: 6px;
          border: 1px solid var(--dsw-alias-border-l2, rgba(127, 127, 127, 0.18));
          background: var(--dsw-alias-bg-layer-2, rgba(127, 127, 127, 0.06));
          color: var(--mhp-accent-text, #fb923c);
          display: inline-flex;
          align-items: center;
          justify-content: center;
          flex: none;
          margin-top: 1px;
        }
        .mhp-spec-title {
          color: var(--dsw-alias-label-primary);
          font-weight: 500;
          margin-right: 6px;
        }
        .mhp-monitor {
          display: flex;
          flex-direction: column;
          border-radius: 12px;
          border: 1px solid var(--dsw-alias-border-l2, rgba(127, 127, 127, 0.18));
          background: #0d0c0b;
          overflow: hidden;
          min-width: 0;
        }
        .mhp-monitor-bar {
          display: flex;
          align-items: center;
          justify-content: space-between;
          gap: 10px;
          padding: 8px 12px;
          border-bottom: 1px solid rgba(255, 245, 232, 0.08);
          background: #141210;
          font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
          font-size: 11px;
          font-variant-numeric: tabular-nums;
          color: #a89f94;
        }
        .mhp-rec { display: inline-flex; align-items: center; gap: 6px; color: #f3efe8; font-weight: 500; }
        .mhp-rec-dot { width: 6px; height: 6px; border-radius: 50%; background: var(--mhp-accent, #f97316); }
        .mhp-stage {
          position: relative;
          aspect-ratio: 16 / 9.2;
          min-height: 196px;
          background: #090807;
          overflow: hidden;
        }
        .mhp-stage-img { width: 100%; height: 100%; object-fit: cover; display: block; }
        .mhp-reticles { position: absolute; inset: 10px; width: calc(100% - 20px); height: calc(100% - 20px); pointer-events: none; opacity: 0.78; }
        .mhp-stage-scrim {
          position: absolute;
          left: 0; right: 0; bottom: 0;
          padding: 26px 14px 10px;
          background: linear-gradient(to top, rgba(9, 8, 7, 0.92) 0%, rgba(9, 8, 7, 0.56) 62%, transparent 100%);
          color: #f3efe8;
          display: flex;
          align-items: flex-end;
          justify-content: space-between;
          gap: 12px;
        }
        .mhp-stage-caption-title { font-size: 13px; line-height: 18px; font-weight: 600; color: #f3efe8; }
        .mhp-stage-caption-sub { font-size: 11.5px; line-height: 16px; color: #c6bdb2; margin-top: 2px; }
        .mhp-stage-badge {
          flex: none;
          padding: 2px 8px;
          border-radius: 5px;
          border: 1px solid var(--mhp-accent-border, rgba(249, 115, 22, 0.42));
          background: var(--mhp-accent-soft, rgba(249, 115, 22, 0.14));
          color: var(--mhp-accent-text, #fdba74);
          font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
          font-size: 10.5px;
          font-variant-numeric: tabular-nums;
        }
        .mhp-monitor-tabs {
          display: grid;
          grid-template-columns: repeat(3, minmax(0, 1fr));
          gap: 4px;
          padding: 6px;
          background: #13110f;
          border-top: 1px solid rgba(255, 245, 232, 0.08);
        }
        .mhp-tab-btn {
          display: flex;
          align-items: center;
          justify-content: center;
          gap: 6px;
          height: 30px;
          padding: 0 8px;
          border-radius: 6px;
          border: 1px solid transparent;
          background: transparent;
          color: #9e9589;
          font: inherit;
          font-size: 12px;
          font-weight: 500;
          cursor: pointer;
          white-space: nowrap;
          overflow: hidden;
          text-overflow: ellipsis;
          transition: background-color 0.14s ease, color 0.14s ease, border-color 0.14s ease;
        }
        .mhp-tab-btn:hover { color: #f3efe8; background: rgba(255, 248, 238, 0.05); }
        .mhp-tab-btn[aria-selected="true"] {
          background: #201c18;
          border-color: var(--mhp-accent-border, rgba(249, 115, 22, 0.45));
          color: #f3efe8;
        }
        .mhp-tab-num { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 10.5px; color: var(--mhp-accent, #f97316); }
        .mhp-timeline-strip {
          display: block;
          width: 100%;
          height: 22px;
          background: #0d0c0b;
          border-top: 1px solid rgba(255, 245, 232, 0.06);
        }
        .mhp-btn-secondary {
          display: inline-flex;
          align-items: center;
          justify-content: center;
          height: 36px;
          padding: 0 14px;
          border-radius: 8px;
          border: 1px solid var(--dsw-alias-border-l2, rgba(127, 127, 127, 0.22));
          background: var(--dsw-alias-bg-layer-2, rgba(127, 127, 127, 0.06));
          color: var(--dsw-alias-label-primary);
          font: inherit;
          font-size: 13px;
          font-weight: 500;
          cursor: pointer;
          white-space: nowrap;
          text-decoration: none;
          box-sizing: border-box;
          transition: border-color 0.14s ease, background 0.14s ease;
        }
        .mhp-btn-secondary:hover {
          border-color: var(--dsw-alias-border-l1, rgba(127, 127, 127, 0.36));
        }
        .mhp-grid {
          display: grid;
          grid-template-columns: repeat(4, minmax(0, 1fr));
          gap: 12px;
          flex: 1 1 auto;
          align-items: stretch;
        }
        @media (max-width: 1120px) {
          .mhp-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
        }
        @media (max-width: 640px) {
          .mhp-grid { grid-template-columns: 1fr; }
        }
        .mhp-card {
          display: flex;
          flex-direction: column;
          justify-content: space-between;
          gap: 10px;
          padding: 16px;
          border-radius: 12px;
          border: 1px solid var(--dsw-alias-border-l3, rgba(127, 127, 127, 0.12));
          background: var(--dsw-alias-bg-layer-2, rgba(127, 127, 127, 0.035));
          min-width: 0;
        }
        .mhp-card-head {
          display: flex;
          align-items: center;
          justify-content: space-between;
          gap: 8px;
          color: var(--dsw-alias-label-tertiary);
        }
        .mhp-step {
          font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
          font-size: 11.5px;
          font-variant-numeric: tabular-nums;
          color: var(--dsw-alias-label-tertiary);
        }
        .mhp-card-title {
          margin: 6px 0 4px;
          font-size: 14px;
          line-height: 20px;
          font-weight: 600;
          color: var(--dsw-alias-label-primary);
        }
        .mhp-card-desc {
          margin: 0;
          font-size: 12.5px;
          line-height: 19px;
          color: var(--dsw-alias-label-secondary);
        }
        .mhp-card-meta {
          padding-top: 8px;
          border-top: 1px solid var(--dsw-alias-border-l3, rgba(127, 127, 127, 0.1));
          font-size: 11.5px;
          line-height: 16px;
          color: var(--dsw-alias-label-tertiary);
        }
        .mhp-foot {
          display: flex;
          align-items: center;
          justify-content: space-between;
          gap: 16px;
          flex-wrap: wrap;
          padding-top: 14px;
          border-top: 1px solid var(--dsw-alias-border-l3, rgba(127, 127, 127, 0.12));
          font-size: 12.5px;
          line-height: 19px;
          color: var(--dsw-alias-label-secondary);
        }
        .mhp-link-btn {
          all: unset;
          cursor: pointer;
          color: var(--dsw-alias-label-primary);
          font-weight: 500;
          text-decoration: underline;
          text-underline-offset: 3px;
          white-space: nowrap;
        }
        .mhp-link-btn:hover { color: var(--mhp-accent-text, #f97316); }
        .mhp-bar {
          display: flex;
          align-items: center;
          justify-content: space-between;
          gap: 14px;
          flex-wrap: wrap;
        }
        .mhp-status-row {
          display: flex;
          align-items: center;
          gap: 8px;
          flex-wrap: wrap;
          font-size: 13px;
          line-height: 20px;
          color: var(--dsw-alias-label-secondary);
        }
        .mhp-pill {
          display: inline-flex;
          align-items: center;
          gap: 5px;
          padding: 2px 9px;
          border-radius: 999px;
          font-size: 12px;
          font-weight: 500;
          border: 1px solid var(--dsw-alias-border-l2, rgba(127, 127, 127, 0.2));
          background: var(--dsw-alias-bg-layer-2, rgba(127, 127, 127, 0.05));
          color: var(--dsw-alias-label-primary);
        }
        .mhp-pill-warn {
          border-color: rgba(245, 158, 11, 0.4);
          color: #f59e0b;
        }
        .mhp-chips {
          display: flex;
          align-items: center;
          gap: 8px;
          flex-wrap: wrap;
          padding-top: 12px;
          border-top: 1px solid var(--dsw-alias-border-l3, rgba(127, 127, 127, 0.12));
        }
        .mhp-chips-label {
          font-size: 12px;
          color: var(--dsw-alias-label-tertiary);
          margin-right: 2px;
        }
        .mhp-chip {
          display: inline-flex;
          align-items: center;
          height: 30px;
          padding: 0 12px;
          border-radius: 999px;
          border: 1px solid var(--dsw-alias-border-l2, rgba(127, 127, 127, 0.22));
          background: var(--dsw-alias-bg-layer-2, rgba(127, 127, 127, 0.05));
          color: var(--dsw-alias-label-primary);
          font: inherit;
          font-size: 12.5px;
          cursor: pointer;
          transition: border-color 0.14s ease, color 0.14s ease, background 0.14s ease;
        }
        .mhp-chip:hover {
          border-color: var(--mhp-accent, #f97316);
          color: var(--mhp-accent-text, #fb923c);
        }
        .mhp-ad-card {
          display: flex;
          align-items: center;
          justify-content: space-between;
          gap: 14px;
          flex-wrap: wrap;
          margin-top: 10px;
          padding: 12px 16px;
          border-radius: 12px;
          border: 1px solid var(--dsw-alias-border-l2, rgba(127, 127, 127, 0.16));
          background: var(--dsw-alias-bg-layer-1, rgba(255, 255, 255, 0.02));
        }
      `
      document.head.appendChild(st)
    }

    const DEFAULT_STARTER_PROMPTS = [
      {
        label: '拖入视频/录音，自动剪辑配动效',
        prompt: '我把拍好的视频和录好的声音拖进来了，请先帮我自动去气口精剪、识别重点，再按口播节奏配上动效卡和字幕，最后直接出片。',
      },
      {
        label: '用我的录音/文案自动配画面',
        prompt: '我把录好的语音和写好的文案拖进来（或贴在下面）了，请完全保留我的原声，帮我自动配实拍画面、重点数据/金句动效和字幕。',
      },
      {
        label: '只有想法，从 0 做 60 秒口播',
        prompt: '帮我做一条 60 秒竖屏知识口播短片，主题是：为什么普通人今年更要用 AI 工具提效。请先给分镜脚本与封面标题方案。',
      },
      {
        label: '拖入参考爆款拆结构',
        prompt: '我把一条参考爆款视频拖进来了，帮我拆解它的开头 3 秒钩子、切镜节奏和逐字稿结构，并改写成适合我选题的新分镜蓝图。',
      },
    ]
    const KNOWN_LLM_REFS = ['DEEPSEEK_API_KEY', 'OPENAI_API_KEY', 'ANTHROPIC_API_KEY', 'GEMINI_API_KEY', 'OPENROUTER_API_KEY', 'MOONSHOT_API_KEY', 'MINIMAX_API_KEY', 'DASHSCOPE_API_KEY', 'ARK_API_KEY', 'ZHIPUAI_API_KEY']

    function fillComposerPrompt(prompt) {
      if (!prompt || typeof document === 'undefined') return false
      const el = document.querySelector('[data-composer-input="true"]')
      if (!el) return false
      try {
        el.focus()
        if (typeof document.execCommand === 'function') {
          document.execCommand('selectAll', false)
          if (document.execCommand('insertText', false, prompt)) return true
        }
        el.textContent = prompt
        if (typeof InputEvent === 'function') {
          el.dispatchEvent(new InputEvent('input', { bubbles: true, data: prompt, inputType: 'insertText' }))
        }
        return true
      } catch (e) {
        return false
      }
    }

    function useLlmReady(partnerLlm) {
      const [localConfigured, setLocalConfigured] = React.useState(false)
      const [rev, setRev] = React.useState(0)
      React.useEffect(() => {
        const bump = () => setRev(n => n + 1)
        api._llmListeners.add(bump)
        return () => { api._llmListeners.delete(bump) }
      }, [])
      React.useEffect(() => {
        let alive = true
        const check = async () => {
          if (partnerLlm && partnerLlm.signed_in) {
            if (alive) setLocalConfigured(true)
            return
          }
          if (!api.credentials || typeof api.credentials.describe !== 'function') {
            if (alive) setLocalConfigured(false)
            return
          }
          try {
            const refs = new Set(KNOWN_LLM_REFS)
            let providers = {}
            if (api.settings && typeof api.settings.describe === 'function') {
              const sres = await api.settings.describe()
              if (sres && sres.ok && sres.value && Array.isArray(sres.value.namespaces)) {
                const map = new Map(sres.value.namespaces.map(v => [v.ns, v]))
                const ds = map.get('llm-deepseek')
                if (ds && ds.value && ds.value.apiKeyEnv) refs.add(ds.value.apiKeyEnv)
                const pi = map.get('llm-pi-ai')
                providers = (pi && pi.value && pi.value.providers) || {}
                for (const [route, prof] of Object.entries(providers)) {
                  const clean = String(route || '').toUpperCase().replace(/[^A-Z0-9]+/g, '_').replace(/^_+|_+$/g, '') || 'CUSTOM'
                  refs.add((prof && prof.apiKeyEnv) || `LLM_${clean}_API_KEY`)
                }
              }
            }
            const cres = await api.credentials.describe([...refs].slice(0, 64))
            const credMap = (cres && cres.ok && cres.value) || {}
            let ok = Object.values(credMap).some(v => v && v.configured)
            if (!ok) {
              ok = Object.values(providers).some(prof => prof && typeof prof.baseURL === 'string' && /^https?:\/\/(127\.0\.0\.1|localhost)\b/i.test(prof.baseURL.trim()))
            }
            if (alive) setLocalConfigured(ok)
          } catch (e) {
            if (alive) setLocalConfigured(false)
          }
        }
        void check()
        return () => { alive = false }
      }, [partnerLlm && partnerLlm.signed_in, rev])
      return Boolean((partnerLlm && partnerLlm.signed_in) || localConfigured)
    }

    function HomeReservedAdSlot(props) {
      const ad = props && props.ad
      if (!ad || !ad.enabled || !ad.title) return null
      const url = safeUrl(ad.cta_url)
      return h('div', { className: 'mhp-ad-card', 'data-mediar-ad-slot': '1' },
        h('div', { style: { minWidth: 0, flex: '1 1 320px' } },
          h('div', { style: { display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' } },
            ad.badge ? h('span', { className: 'mhp-pill' }, ad.badge) : null,
            h('span', { style: { fontSize: 13.5, fontWeight: 600, color: 'var(--dsw-alias-label-primary)' } }, ad.title)),
          ad.subtitle ? h('div', { style: { fontSize: 12.5, color: 'var(--dsw-alias-label-secondary)', marginTop: 3 } }, ad.subtitle) : null),
        url ? h('a', { href: url, target: '_blank', rel: 'noopener noreferrer', className: 'mhp-btn-secondary' }, ad.cta_label || '查看详情 ↗') : null)
    }

    const SHOWREEL_REELS = [
      {
        id: 'director',
        num: '01',
        tab: '逐词动态导演',
        timecode: 'TC 00:00:12:08',
        badge: '96 大 V 基因 · 25 打法',
        title: '96 套风格预设与参考真片反推拆解',
        sub: '自动渲染滚动数字卡、议程宫格、证据视窗，多音色配音并标准化至 -12 LUFS',
      },
      {
        id: 'cover',
        num: '02',
        tab: '多比例封面与合规',
        timecode: 'TC 00:00:24:16',
        badge: '16:9 · 4:3 · 3:4',
        title: '三比例高点击封面与六平台违禁词审校',
        sub: '附 160px 缩略图可读性体检与去 AI 味改写，一键直出多平台发布包',
      },
      {
        id: 'timeline',
        num: '03',
        tab: 'MediarCut 精剪',
        timecode: 'TC 00:00:36:04',
        badge: 'MIT 开源免登录',
        title: '自然语言直接改时间线，每一步可成组撤销',
        sub: '成片同步交付标准工程：对话改字切镜或呼出 MediarCut 桌面端，安全区自动质检',
      },
    ]

    const SKIN_MONITOR_META = {
      obsidian: { assetKey: 'director', hud: 'MEDIAR PGM', accent: '#f97316', badge: 'Studio 暗室版' },
      'cinema-teal': { assetKey: 'teal', hud: 'ARRI SCOPE', accent: '#14b8a6', badge: 'DI 胶片冷调' },
      'editorial-ivory': { assetKey: 'ivory', hud: 'SLATE 01', accent: '#dc2626', badge: '杂志片场日光' },
      'director-gold': { assetKey: 'gold', hud: 'SCOPE 2.39:1', accent: '#d4a24c', badge: '黑金导演席' },
    }

    function MonitorReticleSvg({ accent }) {
      const strokeAccent = accent || '#f97316'
      return h('svg', {
        className: 'mhp-reticles',
        viewBox: '0 0 640 360',
        preserveAspectRatio: 'none',
        'aria-hidden': 'true',
      },
      h('path', { d: 'M18 10H10V18 M622 10H630V18 M18 350H10V342 M622 350H630V342', fill: 'none', stroke: 'rgba(243,239,232,0.55)', strokeWidth: 1.4 }),
      h('path', { d: 'M312 180H328 M320 172V188', fill: 'none', stroke: strokeAccent, strokeOpacity: 0.6, strokeWidth: 1.1 }),
      h('rect', { x: 26, y: 22, width: 588, height: 316, fill: 'none', stroke: 'rgba(243,239,232,0.12)', strokeDasharray: '4 4', strokeWidth: 0.8 }))
    }

    function MonitorFallbackArt({ reelId, accent }) {
      const c = accent || '#f97316'
      return h('svg', {
        className: 'mhp-stage-img',
        viewBox: '0 0 640 360',
        preserveAspectRatio: 'xMidYMid slice',
        'aria-hidden': 'true',
      },
      h('rect', { width: 640, height: 360, fill: '#0d0c0b' }),
      h('g', { stroke: 'rgba(243,239,232,0.08)', strokeWidth: 1 },
        h('line', { x1: 0, y1: 120, x2: 640, y2: 120 }),
        h('line', { x1: 0, y1: 240, x2: 640, y2: 240 }),
        h('line', { x1: 213, y1: 0, x2: 213, y2: 360 }),
        h('line', { x1: 426, y1: 0, x2: 426, y2: 360 })),
      reelId === 'cover'
        ? h('g', null,
            h('rect', { x: 84, y: 68, width: 230, height: 130, rx: 8, fill: '#171513', stroke: c, strokeOpacity: 0.65, strokeWidth: 1.5 }),
            h('rect', { x: 342, y: 68, width: 170, height: 196, rx: 8, fill: '#191614', stroke: 'rgba(243,239,232,0.22)', strokeWidth: 1.2 }),
            h('rect', { x: 112, y: 214, width: 168, height: 90, rx: 8, fill: '#171513', stroke: 'rgba(243,239,232,0.2)', strokeWidth: 1.2 }))
        : reelId === 'timeline'
          ? h('g', null,
              h('rect', { x: 48, y: 74, width: 220, height: 42, rx: 6, fill: c, fillOpacity: 0.22, stroke: c, strokeWidth: 1.2 }),
              h('rect', { x: 278, y: 74, width: 314, height: 42, rx: 6, fill: '#1c1916', stroke: 'rgba(243,239,232,0.18)', strokeWidth: 1 }),
              h('rect', { x: 48, y: 128, width: 360, height: 34, rx: 6, fill: '#221e1a', stroke: c, strokeOpacity: 0.45, strokeWidth: 1 }),
              h('rect', { x: 418, y: 128, width: 174, height: 34, rx: 6, fill: '#171513', stroke: 'rgba(243,239,232,0.16)', strokeWidth: 1 }),
              h('line', { x1: 248, y1: 54, x2: 248, y2: 240, stroke: c, strokeWidth: 1.6 }))
          : h('g', null,
              h('rect', { x: 64, y: 64, width: 512, height: 188, rx: 10, fill: '#161412', stroke: 'rgba(243,239,232,0.16)', strokeWidth: 1.2 }),
              h('circle', { cx: 146, cy: 158, r: 42, fill: 'none', stroke: c, strokeWidth: 8, strokeDasharray: '176 264' }),
              h('rect', { x: 356, y: 112, width: 174, height: 14, rx: 4, fill: c, opacity: 0.88 }),
              h('rect', { x: 356, y: 140, width: 136, height: 14, rx: 4, fill: 'rgba(243,239,232,0.34)' }),
              h('rect', { x: 356, y: 168, width: 96, height: 14, rx: 4, fill: 'rgba(243,239,232,0.2)' })))
    }

    function MonitorTimelineStrip({ activeIdx, accent }) {
      const c = accent || '#f97316'
      const playX = activeIdx === 0 ? 182 : activeIdx === 1 ? 378 : 514
      const bars = []
      for (let i = 0; i < 64; i += 1) {
        const amp = 3 + ((i * 7 + activeIdx * 3) % 7)
        bars.push(h('rect', {
          key: i,
          x: 10 + i * 9.7,
          y: 12 - amp / 2,
          width: 4,
          height: amp,
          rx: 1,
          fill: Math.abs(10 + i * 9.7 - playX) < 36 ? c : 'rgba(243,239,232,0.22)',
        }))
      }
      return h('svg', {
        className: 'mhp-timeline-strip',
        viewBox: '0 0 640 22',
        preserveAspectRatio: 'none',
        'aria-hidden': 'true',
      },
      bars,
      h('line', { x1: playX, y1: 0, x2: playX, y2: 22, stroke: c, strokeWidth: 1.5 }),
      h('polygon', { points: `${playX - 4},0 ${playX + 4},0 ${playX},5`, fill: c }))
    }

    function HeroPromoBanner() {
      React.useEffect(() => { ensureHeroShowcaseStyle() }, [])
      const [a] = usePolledJson(accountPath(), 2500)
      const [licMine, setLicMine] = React.useState(null)
      const [syncMine, setSyncMine] = React.useState(null)
      const [copiedTip, setCopiedTip] = React.useState('')
      const [reelIdx, setReelIdx] = React.useState(0)
      const [skinId, setSkinId] = React.useState(() => {
        if (typeof window !== 'undefined' && window.__MEDIAR_STUDIO_SKIN__) {
          return window.__MEDIAR_STUDIO_SKIN__.skin || 'obsidian'
        }
        return 'obsidian'
      })
      React.useEffect(() => {
        if (typeof window === 'undefined' || typeof window.addEventListener !== 'function') return undefined
        const onSkin = e => { if (e && e.detail) setSkinId(e.detail) }
        window.addEventListener('mediar:skin-change', onSkin)
        return () => window.removeEventListener('mediar:skin-change', onSkin)
      }, [])
      const licJob = useJob('license', licMine)
      const syncJob = useJob('license-sync', syncMine)
      const snap = useForm()
      const canReq = !!(api.form && snap.writable)

      const promo = (a && a.promo) || {}
      const comm = (a && a.commercial) || {}
      const partnerLlm = (a && a.partner_llm) || {}
      const llmReady = useLlmReady(partnerLlm)
      const entitled = !!(a && a.entitled)
      const detailUrl = safeUrl(promo.detail_url || comm.market_url || (a && a.account_center))
      const topupUrl = safeUrl(partnerLlm.topup_url)
      const portalUrl = licJob && licJob.state === 'pending' && safeUrl(licJob.url) ? licJob.url : null
      const cards = Array.isArray(promo.cards) && promo.cards.length ? promo.cards : DEFAULT_PROMO_CARDS
      const starters = Array.isArray(a && a.starter_prompts) && a.starter_prompts.length ? a.starter_prompts : DEFAULT_STARTER_PROMPTS
      const partnerBrand = partnerLlm.brand_name || '官方算力'
      const skinObj = typeof window !== 'undefined' && window.__MEDIAR_STUDIO_SKIN__
      const skinAssets = (skinObj && skinObj.assets) || {}
      const skinMeta = SKIN_MONITOR_META[skinId] || SKIN_MONITOR_META.obsidian
      const activeReel = SHOWREEL_REELS[reelIdx] || SHOWREEL_REELS[0]
      const assetKey = activeReel.id === 'director' ? skinMeta.assetKey : activeReel.id
      const activeImgSrc = skinAssets[assetKey] || skinAssets[activeReel.id] || ''
      const serverSpecs = cards.slice(0, 3).map((c, idx) => ({
        icon: c.icon || ['compass', 'film', 'sliders'][idx],
        title: c.title,
        meta: c.meta || '',
        desc: c.desc,
      }))

      const openModels = () => {
        if (api.openSettings) { api.openSettings('models'); return }
        const btn = typeof document !== 'undefined' && document.querySelector('[data-mediar-launcher]')
        if (btn && typeof btn.click === 'function') btn.click()
      }
      const openAccount = () => {
        if (api.openSettings) { api.openSettings('mediar-account'); return }
        const btn = typeof document !== 'undefined' && document.querySelector('[data-mediar-launcher]')
        if (btn && typeof btn.click === 'function') btn.click()
      }

      if (entitled) {
        const days = comm.days_left != null ? ` · 剩余 ${comm.days_left} 天` : ''
        const videosLeft = partnerLlm.approx_videos_left
        if (!llmReady) {
          return h('div', { style: { width: '100%' } },
            h('div', { className: 'mhp-deck', 'data-mediar-hero-promo': 'need-llm' },
              h('div', { className: 'mhp-top' },
                h('div', { className: 'mhp-copy' },
                  h('div', { className: 'mhp-eyebrow' },
                    h('span', { className: 'mhp-dot', style: { background: C.ok } }),
                    h('span', null, '已激活 mediar 云服务 · ' + (a.plan_name || '有效授权') + days)),
                  h('h2', { className: 'mhp-headline' }, '只差一步：连上「大模型」，马上就能自动出片'),
                  h('p', { className: 'mhp-subline' },
                    `支持直接登录「${partnerBrand}」账户按需调用云端大模型（按次计费、做完一条是一条）；也支持填入 DeepSeek / 通义 / Kimi 等自带 API Key（不限次数、零平台抽成）。`)),
                h('div', { className: 'mhp-actions' },
                  h('div', { className: 'mhp-btn-row' },
                    h('button', {
                      type: 'button',
                      className: 'mhp-btn-primary',
                      'data-mediar-hero-cta': 'partner-llm',
                      onClick: openModels,
                    }, `一键登录「${partnerBrand}」连接模型`),
                    h('button', {
                      type: 'button',
                      className: 'mhp-btn-secondary',
                      'data-mediar-hero-cta': 'models',
                      onClick: openModels,
                    }, '填入自带 API Key')),
                  detailUrl
                    ? h('a', { href: detailUrl, target: '_blank', rel: 'noopener noreferrer', className: 'mhp-link-btn', style: { fontSize: 12, color: 'var(--dsw-alias-label-secondary)' } },
                        promo.manage_label || comm.manage_label || '软件商城与订阅管理 ↗')
                    : null)),
              h('div', { className: 'mhp-foot' },
                h('div', { style: { flex: '1 1 420px', minWidth: 0 } },
                  `新手提示：点击上方按钮进入「设置 → 模型」可选择「${partnerBrand}」登录使用，或直接填入自带 API Key（密钥仅保存于本地电脑，绝不上传）。`),
                h('button', { type: 'button', className: 'mhp-link-btn', onClick: openModels }, '打开模型设置 →'))),
            h(HomeReservedAdSlot, { ad: a && a.home_ad_slot }))
        }

        return h('div', { style: { width: '100%' } },
          h('div', { className: 'mhp-deck', 'data-mediar-hero-promo': 'ready' },
            h('div', { className: 'mhp-bar' },
              h('div', { className: 'mhp-status-row' },
                h('span', { className: 'mhp-dot', style: { background: C.ok } }),
                h('span', { style: { fontWeight: 600, color: 'var(--dsw-alias-label-primary)' } }, 'mediar 已就绪'),
                h('span', null, (a.plan_name || '有效授权') + days),
                partnerLlm.signed_in
                  ? h('span', { className: 'mhp-pill' },
                      `${partnerBrand}${partnerLlm.phone_masked ? ' ' + partnerLlm.phone_masked : ''}`)
                  : h('span', { className: 'mhp-pill' }, '自有模型已连通'),
                partnerLlm.signed_in && videosLeft != null
                  ? h('span', { className: 'mhp-pill' + (partnerLlm.low_balance ? ' mhp-pill-warn' : '') },
                      partnerLlm.low_balance ? `余额偏低 · 约够 ${videosLeft} 条片` : `余量约够做 ${videosLeft} 条视频`)
                  : null,
                partnerLlm.signed_in && topupUrl
                  ? h('a', { href: topupUrl, target: '_blank', rel: 'noopener noreferrer', className: 'mhp-link-btn', style: { fontSize: 12 } }, '购买 Token 包 / 月卡 ↗')
                  : null),
              h('div', { className: 'mhp-btn-row' },
                api.openTab ? h('button', { type: 'button', className: 'mhp-btn-primary', onClick: () => api.openTab(TOOLS_KIND) }, '打开创作工具栏') : null,
                h('button', { type: 'button', className: 'mhp-btn-secondary', onClick: openModels }, '切换模型 / 充值'),
                detailUrl ? h('a', { href: detailUrl, target: '_blank', rel: 'noopener noreferrer', className: 'mhp-btn-secondary' }, '订阅管理 ↗') : null)),
            h('div', { className: 'mhp-chips' },
              h('span', { className: 'mhp-chips-label' }, '把拍好的视频、录好的声音或文案直接拖进上方对话框即可，或点一句试试：'),
              starters.slice(0, 4).map((item, idx) => h('button', {
                key: idx,
                type: 'button',
                className: 'mhp-chip',
                'data-mediar-starter-chip': String(idx),
                onClick: () => {
                  const ok = fillComposerPrompt(item.prompt)
                  setCopiedTip(ok ? `已填入「${item.label}」，把素材拖进输入框后按回车即可开始` : '请点击上方对话框直接输入创作指令或拖入素材')
                },
              }, item.label)),
              copiedTip ? h('span', { style: { fontSize: 12, color: C.ok } }, copiedTip) : null)),
          h(HomeReservedAdSlot, { ad: a && a.home_ad_slot }))
      }

      return h('div', { className: 'mhp-deck', 'data-mediar-hero-promo': 'banner' },
        h('div', { className: 'mhp-studio-split' },
          // 1. 左侧精炼产品定位、核心 CTA 与三项引擎规格
          h('div', { className: 'mhp-studio-left' },
            h('div', null,
              h('div', { className: 'mhp-eyebrow' },
                h('span', { className: 'mhp-dot' }),
                h('span', null, promo.badge || 'mediar Studio · 电影级 AI 视频创作工作台')),
              h('h2', { className: 'mhp-headline' },
                promo.headline || '从一句话选题到可逐句精修的时间线成片，全流程自动交付'),
              h('p', { className: 'mhp-subline' },
                promo.subline || '内置千万粉视听方法论、96 套风格预设、128+ 套动态分镜、多比例高点击封面与六平台合规审片，直连 MIT 开源免费 MediarCut 时间线。新用户享 14 天不限模板试用。'),
              h('div', { className: 'mhp-btn-row', style: { marginTop: 14 } },
                h('button', {
                  type: 'button',
                  className: 'mhp-btn-primary',
                  'data-mediar-hero-cta': 'trial',
                  onClick: async () => {
                    if (canReq) setLicMine(await request('license', ['inline']))
                    else openAccount()
                  },
                }, promo.trial_label || '免费注册领 14 天试用 / 激活授权'),
                detailUrl
                  ? h('a', {
                      href: detailUrl,
                      target: '_blank',
                      rel: 'noopener noreferrer',
                      className: 'mhp-btn-secondary',
                      'data-mediar-hero-cta': 'detail',
                    }, promo.detail_label || '了解详情与购买 ↗')
                  : null),
              canReq
                ? h('div', { style: { marginTop: 8 } },
                    h('button', {
                      type: 'button',
                      className: 'mhp-link-btn',
                      style: { fontSize: 12, color: 'var(--dsw-alias-label-secondary)' },
                      'data-mediar-hero-cta': 'sync',
                      disabled: !!(syncMine && syncJob && syncJob.state === 'running'),
                      onClick: async () => { setSyncMine(await request('license-sync')) },
                    }, syncJob && syncJob.state === 'running' ? '正在同步本机授权…' : '已完成网页注册登录？一键免输码同步激活 →'))
                : null),

            h('div', { className: 'mhp-spec-list' },
              serverSpecs.map((spec, idx) => h('div', { key: idx, className: 'mhp-spec-row' },
                h('span', { className: 'mhp-spec-icon' }, h(PromoLineIcon, { name: spec.icon })),
                h('div', { style: { minWidth: 0 } },
                  h('span', { className: 'mhp-spec-title' }, spec.title),
                  h('span', null, spec.meta || spec.desc)))))),

          // 2. 右侧广播级参考监视器与 GPT 高清视听展演舞台
          h('div', { className: 'mhp-monitor', 'data-mediar-studio-monitor': activeReel.id },
            h('div', { className: 'mhp-monitor-bar' },
              h('span', { className: 'mhp-rec' },
                h('span', { className: 'mhp-rec-dot' }),
                h('span', null, skinMeta.hud + ' · ' + activeReel.timecode)),
              h('span', null, '4K 60FPS · -12 LUFS')),
            h('div', { className: 'mhp-stage' },
              activeImgSrc
                ? h('img', {
                    key: assetKey,
                    src: activeImgSrc,
                    alt: activeReel.title,
                    className: 'mhp-stage-img',
                    draggable: false,
                  })
                : h(MonitorFallbackArt, { reelId: activeReel.id, accent: skinMeta.accent }),
              h(MonitorReticleSvg, { accent: skinMeta.accent }),
              h('div', { className: 'mhp-stage-scrim' },
                h('div', { style: { minWidth: 0 } },
                  h('div', { className: 'mhp-stage-caption-title' }, activeReel.title),
                  h('div', { className: 'mhp-stage-caption-sub' }, activeReel.sub)),
                h('span', { className: 'mhp-stage-badge' }, activeReel.badge))),
            h(MonitorTimelineStrip, { activeIdx: reelIdx, accent: skinMeta.accent }),
            h('div', { className: 'mhp-monitor-tabs', role: 'tablist', 'aria-label': 'Mediar 制片能力演示' },
              SHOWREEL_REELS.map((reel, idx) => h('button', {
                key: reel.id,
                type: 'button',
                role: 'tab',
                'aria-selected': idx === reelIdx,
                className: 'mhp-tab-btn',
                'data-mediar-reel-tab': reel.id,
                onClick: () => setReelIdx(idx),
              },
              h('span', { className: 'mhp-tab-num' }, reel.num),
              h('span', null, reel.tab)))))),

        // 端内授权弹窗与同步反馈
        portalUrl
          ? h(LicenseActivateModal, {
              url: portalUrl,
              formToken: licJob.form_token,
              comm,
              onClosed: () => { setLicMine(null); void request('status') },
            })
          : null,
        syncJob && syncJob.id === syncMine && syncJob.state === 'failed'
          ? h('div', {
              style: {
                padding: '8px 12px', borderRadius: 8, fontSize: 12.5,
                border: '1px solid var(--dsw-alias-border-l2)',
                background: 'var(--dsw-alias-bg-layer-2)',
                color: C.warn,
              },
            },
            syncJob.error || '尚未检测到当前电脑已绑定的试用授权，请先点击「免费注册领 14 天试用 / 激活授权」完成注册或输入授权码。')
          : null,

        // 3. 底部双模式清晰边界与本地密钥隐私说明栏
        h('div', { className: 'mhp-foot' },
          h('div', { style: { flex: '1 1 460px', minWidth: 0 } },
            promo.free_note || '免费使用本地剪辑与开源时间线；对话大模型全面支持自带 API Key（密钥仅保存于本机，零平台抽成）或按需登录贾维斯算力。'),
          h('button', {
            type: 'button',
            className: 'mhp-link-btn',
            'data-mediar-hero-cta': 'models',
            onClick: openModels,
          }, '去配置自有模型 API →')))
    }

    function HeroPromoPortal(props) {
      const [hostEl, setHostEl] = React.useState(null)
      React.useEffect(() => {
        if (typeof document === 'undefined') return undefined
        ensureHeroShowcaseStyle()
        let container = null
        let obs = null
        const attach = () => {
          const root = (props.frameRef && props.frameRef.current) || document
          const scroll = root.querySelector && root.querySelector('[data-conversation-scroll]')
          if (!scroll) return false
          if (!container) {
            container = document.createElement('div')
            container.setAttribute('data-mediar-hero-promo-host', '1')
            scroll.appendChild(container)
            setHostEl(container)
          }
          return true
        }
        if (!attach() && typeof MutationObserver !== 'undefined') {
          obs = new MutationObserver(() => {
            if (attach() && obs) { obs.disconnect(); obs = null }
          })
          obs.observe((props.frameRef && props.frameRef.current) || document.body, { childList: true, subtree: true })
        }
        return () => {
          if (obs) obs.disconnect()
          if (container) container.remove()
          setHostEl(null)
        }
      }, [])
      const RD = api.reactDom
      if (!hostEl || !RD || typeof RD.createPortal !== 'function') return null
      return RD.createPortal(h(HeroPromoBanner), hostEl)
    }

    function HeroPromoFrame(props) {
      const frameRef = React.useRef(null)
      return h('div', { ref: frameRef, style: { display: 'contents' } },
        props.children,
        props.hero ? h(HeroPromoPortal, { frameRef }) : null)
    }

    return {
      inject: ['slots', 'sessions', 'sidebarRight', 'sidebarRightTabs'],
      apply(ctx, config) {
        api.config = config || null   // 同步配置（statePath、runtime）；见上面 synced()
        if (typeof window !== 'undefined') {
          window.__MEDIAR_ACCOUNT_PATH__ = accountPath()
          if (LAUNCHER) {
            window.__MEDIAR_SETUP_BRIDGE__ = {
              request: (action, args) => request(action, args),
              setupPath: (name) => setupPath(name),
              isWritable: () => !!(api.form && api.form.getSnapshot && api.form.getSnapshot().writable),
            }
          }
        }
        for (const tool of Object.keys(LABELS)) {
          ctx.slots.inject('tool.call.toolview', () => ctx.slots.register({ name: 'tool.call.toolview', key: PREFIX + tool }, MediarCard))
        }
        // 右栏「mediar 剪辑」：先登记这种页（右栏的「+」和引导页里能打开），再登记页的内容
        const id = '@mediar/urjarvis-mediar'
        ctx.effect(() => ctx.sidebarRightTabs.register({
          id, kind: KIND, priority: 'extension', title: () => 'mediar 剪辑',
          guide: [{ id: KIND, order: 40, title: () => 'mediar 剪辑', description: () => '当前画面、改过的步骤、时间线', icon: MediarIcon }],
        }), 'mediar: sidebar page')
        // 右栏页的内容：按会话给「聚焦输入框」「替创作者发一句」两个动作（对话服务从会话的作用域里取）
        const conv = sessionId => {
          try {
            const scope = ctx.sessions.scope(sessionId)
            const c = scope && scope.get('conversation')
            return c ? { c, input: c.input.for(scope) } : null
          } catch (e) { return null }
        }
        ctx.slots.inject('sidebar.right.pane.tab', () => ctx.slots.register({
          name: 'sidebar.right.pane.tab', key: id,
          inject: sessionId => ({
            focusComposer: () => { const x = conv(sessionId); if (x) x.input.focus() },
            sendNow: text => { const x = conv(sessionId); if (!x || !x.c.send) return false; x.c.send(text); return true },
          }),
        }, Panel))
        // 右栏「mediar 工具」（S-9）：做封面、查稿子、拆参考视频，加「即将推出」的预留按钮
        const toolsId = '@mediar/urjarvis-mediar-tools'
        ctx.effect(() => ctx.sidebarRightTabs.register({
          id: toolsId, kind: TOOLS_KIND, priority: 'extension', title: () => 'mediar 工具',
          guide: [{ id: TOOLS_KIND, order: 41, title: () => 'mediar 工具', description: () => '做封面、查稿子、拆参考视频', icon: MediarIcon }],
        }), 'mediar: tools page')
        ctx.slots.inject('sidebar.right.pane.tab', () => ctx.slots.register({
          name: 'sidebar.right.pane.tab', key: toolsId,
          inject: sessionId => ({
            sendNow: text => { const x = conv(sessionId); if (!x || !x.c.send) return false; x.c.send(text); return true },
          }),
        }, ToolsPanel))
        // 设置里的「mediar 账号」一页（左边导航里用 mediar 的图标）
        ctx.slots.inject('settings.section', () => ctx.slots.register({
          name: 'settings.section', id: 'mediar-account', order: 40, label: () => 'mediar 账号',
        }, AccountSection))
        ctx.slots.inject('settings.section.icon', () => ctx.slots.register({ name: 'settings.section.icon', id: 'mediar-account' }, MediarIcon))
        if (LAUNCHER) ctx.slots.inject('settings.launcher', () => ctx.slots.register({ name: 'settings.launcher' }, Launcher))
        // 设置里「配音和数字人」（形态 1，S-9）：改配置要 Host 一半起 mediar setup providers，只有独立版接入包有
        if (LAUNCHER) {
          ctx.slots.inject('settings.section', () => ctx.slots.register({
            name: 'settings.section', id: 'mediar-media', order: 41, label: () => '配音和数字人',
          }, MediaSection))
          ctx.slots.inject('settings.section.icon', () => ctx.slots.register({ name: 'settings.section.icon', id: 'mediar-media' }, MediarIcon))
        }
        // 首次启动引导（形态 1，S-6）：要贾维斯的设置（configForms）记进度、发请求；老版本贾维斯没有就不挂
        if (LAUNCHER) {
          api.primitives = optional(require, '@deepseek-ai/dsh-client-ui-primitives')
          api.reactDom = optional(require, 'react-dom')
          api.send = (sessionId, text) => { const x = conv(sessionId); if (x && x.c.send) x.c.send(text) }
          api.openFolder = async (path) => {   // 贾维斯的工作区服务（可选的：老版本没有就不开）
            try {
              const workspaces = ctx.get('workspaces')
              const ui = ctx.get('uiWorkspace')
              if (!workspaces || !ui) return
              const view = await workspaces.create({ path })
              await ui.openWorkspace(view.workspaceId)
            } catch (e) { console.warn('mediar: 没能把文件夹开成工作区', e) }
          }
          ctx.inject(['configForms'], (child) => {
            api.form = child.configForms.get('mediar-ui')
            child.effect(() => () => { api.form = null }, 'mediar: onboarding settings')
            for (const s of STEPS) {
              child.slots.inject('settings.onboarding', () => child.slots.register({ name: 'settings.onboarding', id: s.id, order: s.order, ...(s.priority ? { priority: s.priority } : {}) }, STEP_VIEWS[s.key]))
            }
          })
          ctx.slots.inject('conversation.hero.frame', () => ctx.slots.register({
            name: 'conversation.hero.frame', id: 'mediar-hero-promo',
          }, HeroPromoFrame))
          if (typeof ctx.inject === 'function') {
            ctx.inject(['remote', 'remote.credentials', 'remote.settings', 'remote.session'], (sub) => {
              api.remote = sub.remote || null
              api.credentials = (sub.remote && sub.remote.credentials) || sub['remote.credentials'] || null
              api.settings = (sub.remote && sub.remote.settings) || sub['remote.settings'] || null
              api.session = (sub.remote && sub.remote.session) || sub['remote.session'] || null
              api.notifyLlmChange()
              const disposers = sub.remote && typeof sub.remote.$on === 'function' ? [
                sub.remote.$on('credentials/record-updated', () => api.notifyLlmChange()),
                sub.remote.$on('credentials/reference-updated', () => api.notifyLlmChange()),
                sub.remote.$on('settings/document-updated', () => api.notifyLlmChange()),
                sub.remote.$on('llm/adapters-updated', () => api.notifyLlmChange()),
                sub.remote.$on('llm/models-updated', () => api.notifyLlmChange()),
              ] : []
              if (typeof sub.effect === 'function') {
                sub.effect(() => () => {
                  for (const d of disposers) { try { d() } catch (e) {} }
                  api.remote = null
                  api.credentials = null
                  api.settings = null
                  api.session = null
                }, 'mediar: llm status observer')
              }
            })
          }
        }
        api.openTab = kind => { try { ctx.sidebarRight.openTab(kind || KIND) } catch (e) { console.warn('mediar: 打不开右栏', e) } }
        api.openFile = path => { const u = fileUrl(path); if (u) window.open(u, '_blank', 'noopener') }   // 右栏里点图：新标签页看大图
      },
    }
  },
})
