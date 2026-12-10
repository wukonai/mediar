// mediar 壳的品牌（开发文档 S-1，S-2 的第一刀）：mediar 独立版用贾维斯的界面，这个网页端模块把它换成 mediar 的样子。
// 照贾维斯自己的品牌插件（urjarvis: packages/jarvis/ui-brand-jarvis）做：界面文字里的产品名（DeepSeek Harness / Harness /
// 贾维斯 / URJARVIS）换成 mediar，首页标语换成 mediar，侧边栏和首页的标志换成 mediar 的标志，对话「思考中」去掉 DeepSeek 的鲸鱼。
// 壳的接入包（shell/make_shell.py）关掉贾维斯的品牌插件，由这个模块占同样的位置。贾维斯的 ModuleLoader 格式，不用构建；
// 标志在生成接入包时从 editor/brand/mediar-mark.svg 填进来（和编辑器同一个来源）。
window.__ModuleLoader__.load({
  id: '@mediar/urjarvis-mediar-shell',
  factory(require) {
    const React = require('react')
    const h = React.createElement
    const NAME = 'mediar'
    const MARK_SVG = '' /*__MEDIAR_MARK_SVG__*/
    const MARK = MARK_SVG ? 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(MARK_SVG) : null
    const USER_AGREEMENT_TEXT = '' /*__MEDIAR_USER_AGREEMENT__*/

    // 上游首页标语（ui-conversation hero.headline，各语言），首页标题换成产品名；首页「预览版」角标清空并隐藏
    const HERO_SLOGANS = new Set(['探索未至之境', 'Into the Unknown', '未知への挑戦', 'Hacia lo desconocido', "Dans l'inconnu", 'Ins Unbekannte',
      'В неизвестность', 'Para o desconhecido'])
    const PREVIEW_BADGES = new Set(['预览版', 'Preview', 'プレビュー', 'Vista previa', 'Aperçu', 'Vorschau', 'Предпросмотр', 'Prévia'])
    const WELCOME_TITLES = new Map([['预览版说明', '欢迎使用 mediar'], ['Preview notice', 'Welcome to mediar'], ['Preview Notice', 'Welcome to mediar']])
    // 对话区原生占位与拖放提示（ui-conversation locales.ts）：纯对话式素材拖入引导，零额外表单
    const CONVERSATION_COPY = new Map([
      ['描述你想要构建的内容, / 调用指令, @ 文件或对话', '把视频、录音、文案直接拖进来（或贴文字），说出要求，交给 mediar 自动剪辑配动效…'],
      ['发消息或创建任务, / 调用指令, @ 文件或对话', '继续提修改要求，或拖入新的视频、录音、文案与图片素材…'],
      ['文件或图片拖动到此处即可添加', '松手放入对话区：支持视频、录音、文案与整个素材文件夹'],
      ['图片限制：最多 {count} 张，每张 {size}', '视频、录音、文案与文件夹直通本机路径不占流量；图片最多 {count} 张，每张 {size}'],
      ['Describe what you want to build, / commands, @ files or sessions', 'Drop your videos, voiceovers, scripts, or folders here (or paste text) — tell mediar what you want and let it edit & animate…'],
      ['Message or run a task, / commands, @ files or sessions', 'Ask for edits, or drop more video clips, audio recordings, scripts, and images…'],
      ['Drag files or images here to add them', 'Drop into chat: videos, voiceovers, scripts, or whole footage folders'],
      ['Image limit: up to {count} images, {size} each', 'Videos, audio, scripts & folders stay local via @path; images up to {count} ({size} each)'],
    ])
    // 中文「思考中」用的是 DeepSeek 中文名「深度求索」的双关
    const PUNS = new Map([['深度求索中', '深度思考中'], ['深度求索中，用时 {duration} ···', '深度思考中，用时 {duration} ···']])
    // 设置页开发者工具的说明提到「轨迹」，贾维斯 bundle 把轨迹视图关了
    const TRAJECTORY = new Map([
      ['开启后，显示轨迹、本轮代码差异，可选择完整的 Agent 预设切换', '开启后，显示本轮代码差异，可选择完整的 Agent 预设切换'],
      ['Shows trajectory, code diffs, and all Agent presets', 'Shows code diffs and all Agent presets'],
    ])
    // 第一次打开的「预览版说明」（ui-settings-models 的 welcomeBody）讲的是贾维斯 0.2、插件 API 和开发者社区，换成 mediar 自己的说明。
    // 按开头认（上游改了别处的字也认得出）；中英以外的语言只换产品名。
    // 对话模型走不走 mediar 的 Hub（make_shell.py --hub，开发文档 S-3）：走的话不用自己填 key，第一次说话时登录 mediar 账号
    const HUB_ROUTED = false /*__MEDIAR_HUB_ROUTED__*/
    const WELCOME = [
      ['DeepSeek Harness 目前的', '欢迎使用 mediar：在对话里说想怎么出片或改片，mediar 就会在你的工程里动手，每一步都能撤销。\n\n' + (HUB_ROUTED
        ? '直接说话就行：第一次会请你在浏览器里登录 mediar 账号，对话和出片用的都是这个账号的余额（左下角看得到）。'
        : '先在「设置 → 模型」里填一个模型的 API key；mediar 账号和订阅在对话里连。')],
      ['DeepSeek Harness 0.2 is still in preview', 'Welcome to mediar: say in the chat how the video should change; mediar edits your project, and every step can be undone. ' + (HUB_ROUTED
        ? 'Just start talking: the first time, you sign in to your mediar account in the browser. Chats and renders use that account\'s balance, shown at the bottom left.'
        : 'First add a model API key in Settings → Models; connect your mediar account and subscription in the chat.')],
    ]
    // 对话模型走 Hub 时，网页版对两种失败不显示模型服务给的原文，换成贾维斯自己的通用话（ui-chat 的 failureMessage）：
    // 没登录说「请先登录 DeepSeek」，余额不够说「额度已用尽」。换成 mediar 的说法，告诉创作者去哪儿（左下角的 mediar 账号）。
    const HUB_FAILURES = new Map([
      ['请先登录 DeepSeek，并确认请求地址支持账号认证。', '还没登录 mediar 账号。浏览器里已经打开了登录确认页，在那里登录或注册、点确认，然后把刚才的话再发一次。网址和验证码在左下角的「mediar 账号」里也看得到。'],
      ['Sign in to DeepSeek and ensure the request destination supports account authentication.', 'You are not signed in to mediar yet. A confirmation page has opened in your browser: sign in or sign up there, confirm, then send your message again. The link and code are also under your mediar account at the bottom left.'],
      ['当前请求的额度已用尽', 'mediar 钱包的余额不够这次对话。点左下角的「mediar 账号」，打开账号中心充值或开通含额度的套餐，然后把刚才的话再发一次。'],
      ['Request quota exhausted.', 'Your mediar balance is too low for this request. Open your mediar account at the bottom left, top up or subscribe in the account center, then send your message again.'],
    ])
    const CJK = /[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}]/u

    // 中文里的「贾维斯」换成拉丁字母的 mediar：和汉字挨着时中间加一个空格（标点旁边不加）
    function renameHan(text, from) {
      let out = ''
      let i = 0
      for (let j = text.indexOf(from); j >= 0; j = text.indexOf(from, i)) {
        const before = text[j - 1] || ''
        const after = text[j + from.length] || ''
        out += text.slice(i, j) + (CJK.test(before) ? ' ' : '') + NAME + (CJK.test(after) ? ' ' : '')
        i = j + from.length
      }
      return out + text.slice(i)
    }

    function rename(text) {
      if (typeof text !== 'string') return text
      let t = text.split('DeepSeek Harness').join(NAME).replace(/\bHarness\b/g, NAME).replace(/\bURJARVIS\b/g, NAME)
      if (t.includes('贾维斯')) t = renameHan(t, '贾维斯')
      return t
    }

    // 源码版（没设 DSH_CLIENT_TITLE）的产品名：侧边栏兜底名字和页面标题都用它（locale 包的 brand.localBuild）
    const LOCAL_BUILD = new Set(['DSH 本地构建', 'DSH Local Build'])

    function brandText(text, locale, namespace) {
      if (LOCAL_BUILD.has(text)) return NAME
      if (namespace === 'conversation' && HERO_SLOGANS.has(text)) return NAME
      if (namespace === 'conversation' && PREVIEW_BADGES.has(text)) return ''
      if (namespace === 'conversation' && CONVERSATION_COPY.has(text)) return CONVERSATION_COPY.get(text)
      if (namespace === 'chat' && PUNS.has(text)) return PUNS.get(text)
      if (namespace === 'chat' && HUB_ROUTED && HUB_FAILURES.has(text)) return HUB_FAILURES.get(text)
      if (namespace === 'settings' && TRAJECTORY.has(text)) return rename(TRAJECTORY.get(text))
      if (namespace === 'settings.models' && typeof text === 'string') {
        if (WELCOME_TITLES.has(text)) return WELCOME_TITLES.get(text)
        const hit = WELCOME.find(([start]) => text.startsWith(start))
        if (hit) return hit[1]
      }
      return rename(text)
    }

    function Mark(props) {
      const size = (props && props.size) || 28
      if (!MARK) return h('span', { 'aria-hidden': 'true', style: { display: 'block', width: size, height: size, borderRadius: Math.round(size * 0.22), background: '#2a1f19' } })
      return h('img', { src: MARK, width: size, height: size, alt: '', 'aria-hidden': 'true', draggable: false, 'data-mediar-brand': 'mark',
        style: { display: 'block', borderRadius: Math.round(size * 0.22) } })
    }

    function Name() {
      return h('span', { 'data-mediar-brand': 'name', 'aria-label': NAME,
        style: { display: 'inline-flex', alignItems: 'baseline', whiteSpace: 'nowrap', color: 'var(--dsw-alias-label-primary)', fontWeight: 600, lineHeight: 1, fontSize: 17 } },
        NAME)
    }

    // 对话「思考中」前面 DeepSeek 的鲸鱼尾巴，以及首页标题旁的「预览版」角标：直接用样式隐藏
    function hideWhale() {
      const style = document.createElement('style')
      style.dataset.mediarBrand = 'running-status'
      style.textContent = '[data-chat-running] [class*="_runningIcon"], [class*="previewBadge"] { display: none !important; }'
      document.head.append(style)
      return () => { style.remove() }
    }

    /*__MEDIAR_SKIN_JS__*/
    const studioSkin = typeof createMediarSkin === 'function'
      ? createMediarSkin(React, h, {
          css: '' /*__MEDIAR_SKIN_CSS__*/,
          assets: {} /*__MEDIAR_SKIN_ASSETS__*/,
        })
      : null

    /*__MEDIAR_QUICK_FILL__*/
    const quickFill = typeof createModelQuickFill === 'function'
      ? createModelQuickFill(React, h, {
          getAccountPath: () => (typeof window !== 'undefined' && window.__MEDIAR_ACCOUNT_PATH__) || null,
        })
      : null

    function TermsIcon() {
      return h('svg', {
        width: 16, height: 16, viewBox: '0 0 24 24', fill: 'none', stroke: 'currentColor',
        strokeWidth: 1.7, strokeLinecap: 'round', strokeLinejoin: 'round', 'aria-hidden': 'true',
      },
      h('path', { d: 'M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z' }),
      h('polyline', { points: '14 2 14 8 20 8' }),
      h('line', { x1: 8, y1: 13, x2: 16, y2: 13 }),
      h('line', { x1: 8, y1: 17, x2: 13, y2: 17 }))
    }

    function TermsSection() {
      const fullText = USER_AGREEMENT_TEXT || '用户协议加载中，安装并使用 mediar 即视为同意适用中华人民共和国大陆地区法律的软件许可、用户服务及免责条款。'
      return h('div', { 'data-mediar-settings': 'terms', style: { color: 'var(--dsw-alias-label-primary)', fontSize: 13.5, lineHeight: '21px' } },
        h('div', { style: { display: 'flex', alignItems: 'flex-start', justifyContent: 'space-between', gap: 12, flexWrap: 'wrap', marginBottom: 12 } },
          h('div', null,
            h('div', { style: { fontSize: 16, fontWeight: 600, marginBottom: 4 } }, '用户协议与免责声明'),
            h('div', { style: { color: 'var(--dsw-alias-label-secondary)', fontSize: 12.5 } },
              '适用中华人民共和国大陆地区法律 · 软件安装、启动或使用时默认即视为同意并受本协议约束')),
          h('span', {
            'data-mediar-terms-status': '1',
            style: {
              padding: '2px 9px', borderRadius: 999, fontSize: 11.5, fontWeight: 600,
              background: 'rgba(42, 157, 75, 0.14)', color: 'var(--dsw-alias-state-success-primary, #2a9d4b)',
            },
          }, '默认安装/使用已生效')),
        h('div', {
          style: {
            display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(170px, 1fr))', gap: 8, marginBottom: 12,
          },
        },
        [
          ['安装即生效', '安装勾选或实际启动、登录、使用即视为同意受本协议约束。'],
          ['本地密钥安全', '自配 API Key 与接口地址仅存本机电脑，绝不上传互联网或被浏览。'],
          ['AIGC 合规免责', '生成内容合规与显著标识由用户依法自担；AI 输出请人工核验。'],
        ].map(([t, d], i) => h('div', {
          key: i,
          style: {
            padding: '10px 12px', borderRadius: 10,
            border: '0.5px solid var(--dsw-alias-border-l3, rgba(127,127,127,0.16))',
            background: 'var(--dsw-alias-bg-layer-2, rgba(127,127,127,0.04))',
          },
        },
        h('div', { style: { fontSize: 12.5, fontWeight: 600, marginBottom: 3 } }, t),
        h('div', { style: { fontSize: 12, lineHeight: '17px', color: 'var(--dsw-alias-label-secondary)' } }, d)))),
        h('div', {
          'data-mediar-terms-body': '1',
          style: {
            maxHeight: 380, overflowY: 'auto', padding: '14px 16px', borderRadius: 10,
            border: '0.5px solid var(--dsw-alias-border-l2, rgba(127,127,127,0.18))',
            background: 'var(--dsw-alias-bg-layer-1, rgba(127,127,127,0.02))',
            whiteSpace: 'pre-wrap', fontSize: 12.5, lineHeight: '20px', color: 'var(--dsw-alias-label-secondary)',
          },
        }, fullText))
    }

    return {
      inject: ['slots', 'locale'],
      apply(ctx) {
        ctx.effect(() => ctx.locale.transformText(brandText), 'mediar-shell: product name in interface text')
        ctx.effect(() => hideWhale(), 'mediar-shell: no DeepSeek whale in the running status')
        if (studioSkin && typeof ctx.inject === 'function') {
          studioSkin.mount(ctx)
        }
        if (quickFill && typeof ctx.inject === 'function') {
          quickFill.mount(ctx)
        }
        ctx.slots.inject('sidebar.brand.mark', () =>
          ctx.slots.inject('sidebar.brand.name', function* () {
            yield ctx.slots.register({ name: 'sidebar.brand.mark' }, Mark)
            yield ctx.slots.register({ name: 'sidebar.brand.name' }, Name)
          }))
        ctx.slots.inject('conversation.hero.brand.mark', () => ctx.slots.register({ name: 'conversation.hero.brand.mark' }, Mark))
        ctx.slots.inject('settings.section', () => ctx.slots.register({
          name: 'settings.section', id: 'mediar-terms', order: 45, label: () => '用户协议',
        }, TermsSection))
        ctx.slots.inject('settings.section.icon', () => ctx.slots.register({
          name: 'settings.section.icon', id: 'mediar-terms',
        }, TermsIcon))
        // 模块装上之前页面已经有标题了（「会话名 — DSH 本地构建」），先换一次；之后由界面按换过的字重设
        if (typeof document !== 'undefined' && document.title) {
          let title = document.title
          for (const s of LOCAL_BUILD) title = title.split(s).join(NAME)
          document.title = rename(title)
        }
      },
    }
  },
})
