// 把一页 HTML（里面是 SVG 标志或字标）截成透明底的 PNG，给 make_brand.py 用。
// 优先用 Playwright；本机未装 Playwright 时自动使用 Node 内置 WebSocket + 本机 Chrome CDP 零依赖渲染。
const { spawn } = require('child_process')
const fs = require('fs')
const os = require('os')
const path = require('path')

function findChrome() {
  const candidates = [
    process.env.MEDIAR_CHROME_BIN,
    process.env.CHROME_BIN,
    '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
    '/Applications/Chromium.app/Contents/MacOS/Chromium',
  ].filter(Boolean)
  for (const p of candidates) {
    if (fs.existsSync(p)) return p
  }
  return 'google-chrome'
}

async function renderViaPlaywright(playwright, jobs) {
  let browser
  try {
    browser = await playwright.chromium.launch()
  } catch {
    browser = await playwright.chromium.launch({ executablePath: findChrome() })
  }
  try {
    for (const j of jobs) {
      const page = await browser.newPage({ viewport: { width: j.width, height: j.height }, deviceScaleFactor: 1 })
      await page.setContent(j.html, { waitUntil: 'load' })
      await page.evaluate(() => document.fonts.ready)
      await page.screenshot({ path: j.out, omitBackground: true })
      await page.close()
    }
  } finally {
    await browser.close()
  }
}

async function renderViaCDP(jobs) {
  const chromeBin = findChrome()
  const tmpProfile = fs.mkdtempSync(path.join(os.tmpdir(), 'mediarcut-brand-'))
  const proc = spawn(chromeBin, [
    '--headless=new',
    '--remote-debugging-port=0',
    `--user-data-dir=${tmpProfile}`,
    '--no-first-run',
    '--no-default-browser-check',
    '--hide-scrollbars',
    'about:blank',
  ], { stdio: ['ignore', 'pipe', 'pipe'] })

  const wsUrl = await new Promise((resolve, reject) => {
    let buf = ''
    const timer = setTimeout(() => reject(new Error('Chrome startup timeout')), 30000)
    proc.stderr.on('data', (c) => {
      buf += c.toString()
      const m = buf.match(/DevTools listening on (ws:\/\/[^\s]+)/)
      if (m) {
        clearTimeout(timer)
        resolve(m[1])
      }
    })
    proc.on('exit', (code) => {
      clearTimeout(timer)
      reject(new Error(`Chrome exited ${code}: ${buf}`))
    })
  })

  const ws = new WebSocket(wsUrl)
  let nextId = 1
  const pending = new Map()
  await new Promise((res, rej) => {
    ws.addEventListener('open', res)
    ws.addEventListener('error', rej)
  })
  ws.addEventListener('message', (ev) => {
    const msg = JSON.parse(typeof ev.data === 'string' ? ev.data : ev.data.toString())
    if (msg.id && pending.has(msg.id)) {
      const { resolve, reject } = pending.get(msg.id)
      pending.delete(msg.id)
      if (msg.error) reject(new Error(msg.error.message))
      else resolve(msg.result)
    }
  })
  const send = (method, params = {}, sessionId = undefined) => {
    const id = nextId++
    return new Promise((resolve, reject) => {
      pending.set(id, { resolve, reject })
      ws.send(JSON.stringify(sessionId ? { id, method, params, sessionId } : { id, method, params }))
    })
  }

  try {
    for (const j of jobs) {
      const { targetId } = await send('Target.createTarget', { url: 'about:blank' })
      const { sessionId } = await send('Target.attachToTarget', { targetId, flatten: true })
      await send('Page.enable', {}, sessionId)
      await send('Runtime.enable', {}, sessionId)
      await send('Emulation.setDeviceMetricsOverride', { width: j.width, height: j.height, deviceScaleFactor: 1, mobile: false }, sessionId)
      await send('Emulation.setDefaultBackgroundColorOverride', { color: { r: 0, g: 0, b: 0, a: 0 } }, sessionId)
      const { frameTree } = await send('Page.getFrameTree', {}, sessionId)
      await send('Page.setDocumentContent', { frameId: frameTree.frame.id, html: j.html }, sessionId)
      await send('Runtime.evaluate', {
        awaitPromise: true,
        expression: `(async () => { if (document.fonts && document.fonts.ready) await document.fonts.ready; await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r))); return true; })()`,
      }, sessionId)
      const { data } = await send('Page.captureScreenshot', {
        format: 'png',
        omitBackground: true,
        clip: { x: 0, y: 0, width: j.width, height: j.height, scale: 1 },
      }, sessionId)
      fs.writeFileSync(j.out, Buffer.from(data, 'base64'))
      await send('Target.closeTarget', { targetId }).catch(() => {})
    }
  } finally {
    try { ws.close() } catch {}
    proc.kill('SIGTERM')
    try { fs.rmSync(tmpProfile, { recursive: true, force: true }) } catch {}
  }
}

async function main() {
  const jobs = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'))
  let pw = null
  try { pw = require('playwright') } catch {}
  if (pw) await renderViaPlaywright(pw, jobs)
  else await renderViaCDP(jobs)
}

main().catch((e) => { console.error(e); process.exit(1) })
