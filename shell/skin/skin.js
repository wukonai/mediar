// mediar 多套高端视觉皮肤插件（嵌入 @mediar/urjarvis-mediar-shell，可在「设置 → 外观皮肤」实时切换）
// 注：所有 DOM/localStorage 访问都做了运行环境防护，以便在 Node 无头测试中也能安全加载。
function createMediarSkin(React, h, config) {
  const SKIN_KEY = 'mediar.ui.skin'
  const SKIN_DEFAULT = 'obsidian'
  const VALID_SKINS = new Set(['obsidian', 'cinema-teal', 'editorial-ivory', 'director-gold', 'classic'])
  const SKIN_CSS = (config && config.css) || ''
  const SKIN_ASSETS = (config && config.assets) || {}

  function normalizeSkin(id) {
    return VALID_SKINS.has(id) ? id : SKIN_DEFAULT
  }

  function readSkin() {
    try {
      const v = typeof window !== 'undefined' && window.localStorage && window.localStorage.getItem(SKIN_KEY)
      return normalizeSkin(v)
    } catch (_) {
      return SKIN_DEFAULT
    }
  }

  function applySkinToDom(id) {
    const next = normalizeSkin(id)
    if (typeof document === 'undefined' || !document.head) return next
    let styleEl = typeof document.querySelector === 'function'
      ? document.querySelector('style[data-mediar-skin-css="1"]')
      : null
    if (!styleEl && SKIN_CSS) {
      styleEl = document.createElement('style')
      styleEl.dataset.mediarSkinCss = '1'
      styleEl.textContent = SKIN_CSS
      document.head.append(styleEl)
    }
    if (document.body && document.body.dataset) {
      document.body.dataset.mediarSkin = next
    }
    if (typeof window !== 'undefined') {
      window.__MEDIAR_STUDIO_SKIN__ = {
        skin: next,
        assets: SKIN_ASSETS,
        setSkin,
        getSkin: readSkin,
      }
      if (typeof window.dispatchEvent === 'function' && typeof CustomEvent === 'function') {
        try {
          window.dispatchEvent(new CustomEvent('mediar:skin-change', { detail: next }))
        } catch (_) {}
      }
    }
    return next
  }

  function setSkin(id) {
    const next = normalizeSkin(id)
    try {
      if (typeof window !== 'undefined' && window.localStorage) {
        window.localStorage.setItem(SKIN_KEY, next)
      }
    } catch (_) {}
    applySkinToDom(next)
    return next
  }

  function SkinIcon() {
    return h('svg', {
      width: 16, height: 16, viewBox: '0 0 24 24', fill: 'none', stroke: 'currentColor',
      strokeWidth: 1.7, strokeLinecap: 'round', strokeLinejoin: 'round', 'aria-hidden': 'true',
    },
    h('circle', { cx: 12, cy: 12, r: 9 }),
    h('path', { d: 'M14.31 8l5.74 9.94M9.69 8h11.48M7.38 12l5.74-9.94M9.69 16L3.95 6.06M14.31 16H2.83M16.62 12l-5.74 9.94' }))
  }

  const SKINS = [
    {
      id: 'obsidian',
      tag: 'DEFAULT',
      name: '电影暗室 Studio',
      desc: '参考达芬奇调色台与 XDR 暗室规范：曜石黑灰阶 + 琥珀录影指示点，专为长时审片与分镜编导打造。',
      accent: '#f97316',
      swatches: ['#0b0a09', '#171513', '#f97316', '#f3efe8'],
    },
    {
      id: 'cinema-teal',
      tag: 'DI GRADE',
      name: '胶片冷调 Cinema Grade',
      desc: '电影数字中间片冷调暗室：深青石板底色搭配矢量示波器青绿点亮，营造严谨工程调色棚质感。',
      accent: '#14b8a6',
      swatches: ['#070b0e', '#111a1f', '#14b8a6', '#eaf2f4'],
    },
    {
      id: 'editorial-ivory',
      tag: 'DAYLIGHT',
      name: '杂志片场 Editorial Ivory',
      desc: '日光建筑画廊质感（恒定亮色）：暖象牙白石材纸张底色 + 电影场记朱红点缀，极简优雅、零压迫感。',
      accent: '#dc2626',
      swatches: ['#f2ece2', '#faf7f1', '#dc2626', '#1b1917'],
    },
    {
      id: 'director-gold',
      tag: '2.39:1',
      name: '黑金导演席 Director\'s Cut',
      desc: '宽银幕旗舰工坊风：哑光深炭大理石纹理底色配合拉丝香槟金铜焦点色，表达电影级制片格调。',
      accent: '#d4a24c',
      swatches: ['#080808', '#141311', '#d4a24c', '#f4efe4'],
    },
    {
      id: 'classic',
      tag: 'NATIVE',
      name: '极简原生 Classic',
      desc: '保留系统级纯中性灰阶与紧凑通用排版，适合习惯轻量客户端风格的创作者。',
      accent: '#4d93f8',
      swatches: ['#151517', '#232324', '#4d93f8', '#f5f6f7'],
    },
  ]

  function SkinSection() {
    const [active, setActive] = React.useState(readSkin)
    const select = id => { setActive(setSkin(id)) }
    return h('div', { 'data-mediar-settings': 'skin', style: { color: 'var(--dsw-alias-label-primary)', fontSize: 13.5, lineHeight: '21px' } },
      h('div', { style: { marginBottom: 14 } },
        h('div', { style: { fontSize: 16, fontWeight: 600, marginBottom: 4 } }, '界面视觉皮肤'),
        h('div', { style: { color: 'var(--dsw-alias-label-secondary)', fontSize: 12.5 } },
          '提供 4 套影视工作站高定皮肤与原生极简版，切换后实时生效（明/暗色调随「常规 → 外观」自动联动，「杂志片场」恒定明亮画廊风格）')),
      h('div', { style: { display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: 12 } },
        SKINS.map(s => {
          const on = active === s.id
          return h('button', {
            key: s.id,
            type: 'button',
            'data-mediar-skin-option': s.id,
            'aria-pressed': on,
            onClick: () => select(s.id),
            style: {
              all: 'unset',
              boxSizing: 'border-box',
              cursor: 'pointer',
              display: 'flex',
              flexDirection: 'column',
              justifyContent: 'space-between',
              gap: 12,
              padding: '14px 16px',
              borderRadius: 12,
              border: on ? '1.5px solid ' + s.accent : '1px solid var(--dsw-alias-border-l2, rgba(127,127,127,0.18))',
              background: on ? 'color-mix(in srgb, ' + s.accent + ' 10%, var(--dsw-alias-bg-layer-1, transparent))' : 'var(--dsw-alias-bg-layer-1, rgba(127,127,127,0.03))',
              textAlign: 'left',
              transition: 'border-color 0.14s ease, background-color 0.14s ease',
            },
          },
          h('div', null,
            h('div', { style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8, marginBottom: 6 } },
              h('span', { style: { fontSize: 14, fontWeight: 600, color: 'var(--dsw-alias-label-primary)' } }, s.name),
              h('span', {
                style: {
                  fontSize: 10.5, fontWeight: 600,
                  fontFamily: 'ui-monospace, SFMono-Regular, Menlo, Consolas, monospace',
                  color: on ? s.accent : 'var(--dsw-alias-label-tertiary)',
                },
              }, on ? '● 使用中' : s.tag)),
            h('div', { style: { fontSize: 12, lineHeight: '18px', color: 'var(--dsw-alias-label-secondary)' } }, s.desc)),
          h('div', { style: { display: 'flex', alignItems: 'center', gap: 6 } },
            s.swatches.map((hex, i) => h('span', {
              key: i,
              style: {
                width: 22, height: 12, borderRadius: 3, background: hex,
                border: '1px solid rgba(127,127,127,0.28)',
              },
            }))))
        })))
  }

  function mount(ctx) {
    applySkinToDom(readSkin())
    if (ctx && ctx.effect) {
      ctx.effect(() => {
        applySkinToDom(readSkin())
        return () => {
          if (typeof document !== 'undefined' && document.body && document.body.dataset) {
            delete document.body.dataset.mediarSkin
          }
        }
      }, 'mediar-shell: studio UI skin')
    }
    if (ctx && ctx.slots) {
      ctx.slots.inject('settings.section', () => ctx.slots.register({
        name: 'settings.section', id: 'mediar-skin', order: 42, label: () => '外观皮肤',
      }, SkinSection))
      ctx.slots.inject('settings.section.icon', () => ctx.slots.register({
        name: 'settings.section.icon', id: 'mediar-skin',
      }, SkinIcon))
    }
  }

  return { mount, readSkin, setSkin, assets: SKIN_ASSETS }
}
