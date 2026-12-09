// 经渲染进程的调试口操作 mediar 桌面壳（scripts/ci/mediar_desktop.py 调）：
//   install <截图目录> <插件目录> <名字>：插件页「Add plugin」→ 填本地目录 → Install，等插件列表里出现 <名字>
//   enable <截图目录>：点「Enable now」（Host 重启装上新插件），等按钮消失、页面重新连上
//   check <截图目录>：读页面标题、界面文字、mediar 的标志和名字，进设置看分区和「mediar 账号」，结果写 <截图目录>/desk_check.json
// 调试口端口读环境变量 PORT（默认 9333）。要 Playwright（NODE_PATH 指到装它的地方）。
const fs = require('fs')
const path = require('path')
const { chromium } = require('playwright')

const PORT = process.env.PORT || '9333'

async function appPage(b) {
  for (let i = 0; i < 60; i++) {
    const page = b.contexts().flatMap(c => c.pages()).find(p => p.url().startsWith('dsh-app://'))
    if (page) return page
    await new Promise(r => setTimeout(r, 1000))
  }
  throw new Error('没找到 dsh-app:// 的页面')
}

async function closeFirstDialog(page) {
  // 第一次打开会弹窗（贾维斯的登录 / dsh 的预览版说明 / mediar 的欢迎）：点掉
  for (const name of [/^(Cancel|取消)$/, /^(以后再说|Later|Skip|跳过|知道了|Got it|Close|关闭)$/]) {
    const b = page.getByRole('dialog').last().getByRole('button', { name }).first()
    if (await b.count().catch(() => 0)) { await b.click().catch(() => {}); await page.waitForTimeout(800) }
  }
}

async function settle(page) {
  // 第一次打开的弹窗在页面出来几秒以后才弹：一直关，直到连着 6 秒没有弹窗（最多等 40 秒）
  let quiet = 0
  for (let i = 0; i < 40 && quiet < 6; i++) {
    await page.waitForTimeout(1000)
    if (await page.getByRole('dialog').count().catch(() => 0)) { await closeFirstDialog(page); quiet = 0 } else quiet++
  }
}

async function install(page, out, dir, name) {
  await settle(page)
  await page.getByText(/^(Plugins|插件)$/).first().click()
  await page.waitForTimeout(2000)
  await page.getByRole('button', { name: /^(Add plugin|添加插件)$/ }).first().click()
  await page.waitForTimeout(1200)
  const dlg = page.getByRole('dialog').last()
  await dlg.getByRole('textbox').first().fill(dir)
  await dlg.getByRole('button', { name: /^(Install|安装)$/ }).click()
  const t0 = Date.now()
  let state = 'timeout'
  for (let i = 0; i < 150; i++) {
    await page.waitForTimeout(2000)
    const dialogs = await page.getByRole('dialog').count()
    const txt = await page.locator('body').innerText()
    if (!dialogs && txt.includes(name)) { state = 'installed'; break }
    const dt = dialogs ? await dlg.innerText().catch(() => '') : ''
    // 装好以后对话框不关，换成「Installed + 包名 + Enable now」
    if (/^(Installed|已安装)$/m.test(dt) && dt.includes(name)) { state = 'installed'; break }
    if (/fail|error|失败|错误/i.test(dt)) { state = 'failed: ' + dt.slice(0, 600); break }
  }
  await page.screenshot({ path: path.join(out, `installed_${name.replace(/[^\w.-]+/g, '_')}.png`) })
  return { state, seconds: (Date.now() - t0) / 1000 }
}

async function enable(page, out) {
  const t0 = Date.now()
  const btn = () => page.getByRole('button', { name: /^(Enable now|立即启用)$/ }).first()
  if (!(await btn().count())) return { state: 'no-button', seconds: 0 }
  await btn().click()
  let state = 'timeout'
  for (let i = 0; i < 60; i++) {
    await page.waitForTimeout(2000)
    if (!(await btn().count().catch(() => 1))) { state = 'enabled'; break }
  }
  await page.waitForTimeout(3000)
  await page.screenshot({ path: path.join(out, 'after_enable.png') })
  return { state, seconds: (Date.now() - t0) / 1000 }
}

async function check(page, out) {
  const res = { dialogs: [] }
  await page.waitForTimeout(4000)
  // 第一次的弹窗记下标题再点掉（mediar 的壳把「预览版说明」换成了自己的话）
  for (let i = 0; i < 3; i++) {
    const dlg = page.getByRole('dialog').last()
    if (!(await dlg.count())) break
    res.dialogs.push((await dlg.innerText().catch(() => '')).slice(0, 300))
    await page.screenshot({ path: path.join(out, `dialog_${i}.png`) })
    await closeFirstDialog(page)
    await page.keyboard.press('Escape').catch(() => {})
    await page.waitForTimeout(800)
  }
  // 回到首页（新对话）再看
  const fresh = page.getByRole('button', { name: /^(New Session|新会话|新对话)$/ }).first()
  if (await fresh.count()) { await fresh.click().catch(() => {}); await page.waitForTimeout(1500) }
  await page.screenshot({ path: path.join(out, 'desk_home.png') })
  res.title = await page.title()
  res.bodyText = (await page.locator('body').innerText()).slice(0, 4000)
  res.mediarBrand = await page.locator('[data-mediar-brand]').evaluateAll(els => els.map(e => e.getAttribute('data-mediar-brand')))
  res.mediarMarkDrawn = await page.locator('img[data-mediar-brand="mark"]').evaluateAll(els => els.map(e => e.complete && e.naturalWidth > 0))
  res.settings = {}
  try {
    const menu = page.getByRole('button', { name: /^(账号菜单|Account menu)$/ })
    if (await menu.count()) {
      await menu.click()
      await page.getByRole('menuitem', { name: /^(设置|Settings)$/ }).click()
    } else await page.getByRole('button', { name: /^(设置|Settings)$/ }).last().click()
    const dlg = page.getByRole('dialog').last()
    await dlg.waitFor({ timeout: 15_000 })
    await page.waitForTimeout(800)
    res.settings.sections = await dlg.locator('nav').getByRole('button').evaluateAll(els => els.map(e => e.innerText.trim()).filter(Boolean))
    await page.screenshot({ path: path.join(out, 'desk_settings.png') })
    const acct = dlg.getByRole('button', { name: 'mediar 账号', exact: true })
    if (await acct.count()) {
      await acct.click()
      await page.locator('[data-mediar-settings="account"]').waitFor({ timeout: 10_000 })
      await page.waitForTimeout(3500)
      res.settings.mediarAccount = (await page.locator('[data-mediar-settings="account"]').innerText()).slice(0, 800)
      await page.screenshot({ path: path.join(out, 'desk_settings_mediar_account.png') })
    }
    await page.keyboard.press('Escape').catch(() => {})
  } catch (e) {
    res.settings.error = String(e).slice(0, 300)
    await page.screenshot({ path: path.join(out, 'desk_settings_error.png') }).catch(() => {})
  }
  res.titleAfter = await page.title()
  fs.writeFileSync(path.join(out, 'desk_check.json'), JSON.stringify(res, null, 1))
  return { title: res.title, titleAfter: res.titleAfter, mediarBrand: res.mediarBrand, sections: res.settings.sections, error: res.settings.error }
}

;(async () => {
  const [cmd, out, ...rest] = process.argv.slice(2)
  const b = await chromium.connectOverCDP('http://127.0.0.1:' + PORT)
  let r
  try {
    const page = await appPage(b)
    if (cmd === 'install') r = await install(page, out, rest[0], rest[1])
    else if (cmd === 'enable') r = await enable(page, out)
    else if (cmd === 'check') r = await check(page, out)
    else throw new Error('用法：drive.cjs install|enable|check <截图目录> ...')
  } catch (e) {
    r = { state: 'error', error: String(e).slice(0, 800) }
  }
  console.log(JSON.stringify(r))
  await b.close()
})()
