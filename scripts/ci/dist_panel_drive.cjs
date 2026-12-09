// 打开 dsh 网页界面：连一个工作区、说一句话（模拟模型答），再打开右栏「mediar 剪辑」——先点卡片上的「在右栏看剪辑视图」，
// 没有卡片（比如没装运行时、mediar 的工具都不在）就展开右侧栏、在引导页里点「mediar 剪辑」。读右栏画的是哪种
// （data-mediar-panel）和字、页面经 /api/file 读了哪些文件，截图。给 scripts/ci/dist_bundle_web.py 调用。
// 用法：node dist_panel_drive.cjs <地址> <工作区目录> <要说的话> <等这几个字> <截图路径>，结果 JSON 打到标准输出。
const { chromium } = require('playwright')
const fs = require('fs')

async function main() {
  const [url, workspace, prompt, expectText, shot] = process.argv.slice(2)
  const res = { steps: [] }
  const browser = await chromium.launch()
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, locale: 'zh-CN' })
  const fileReads = []
  page.on('request', r => {
    const u = new URL(r.url())
    if (u.pathname.endsWith('/api/file')) fileReads.push(u.searchParams.get('path'))
  })
  try {
    await page.goto(url, { waitUntil: 'load', timeout: 60_000 })
    // 纯 dsh 第一次打开弹「预览版说明」：「继续」过几秒才能点；别的弹窗点取消、关闭或按 Esc
    for (let i = 0; i < 4; i++) {
      const dialog = page.getByRole('dialog').first()
      if (!(await dialog.waitFor({ timeout: i ? 3_000 : 8_000 }).then(() => true, () => false))) break
      const name = ((await dialog.innerText()).split('\n')[0] || '').slice(0, 30)
      const btn = dialog.getByRole('button', { name: /^(取消|继续|Cancel|Continue|知道了|OK|关闭)$/ }).first()
      let done = false
      for (let t = 0; t < 40 && (await btn.count()); t++) {
        if (await btn.isEnabled()) { await btn.click(); done = true; break }
        await page.waitForTimeout(500)
      }
      if (!done) await page.keyboard.press('Escape')
      res.steps.push('弹窗：' + name)
      await page.waitForTimeout(500)
    }
    fs.mkdirSync(workspace, { recursive: true })
    await page.getByRole('button', { name: '添加工作区', exact: true }).click()
    const dialog = page.getByRole('dialog', { name: '选择工作区目录' })
    await dialog.waitFor({ timeout: 15_000 })
    await dialog.getByRole('button', { name: '编辑路径' }).click()
    const pathInput = dialog.getByRole('textbox', { name: '编辑路径' })
    await pathInput.fill(workspace)
    await pathInput.press('Enter')
    await dialog.getByRole('button', { name: '打开', exact: true }).click()
    const composer = page.locator('[data-composer-input][contenteditable="true"]').last()
    await composer.waitFor({ timeout: 60_000 })
    await composer.fill(prompt)
    await page.getByRole('button', { name: /Send message|发送/ }).last().click()
    await page.getByText(expectText).last().waitFor({ timeout: 120_000 })
    res.steps.push('答了')
    await page.waitForTimeout(1500)
    const side = page.getByText('在右栏看剪辑视图').last()
    if ((await side.count()) && (await side.isVisible())) {   // 工具调用默认收着，按钮看不见时走引导页
      await side.click()
      res.steps.push('点卡片上的「在右栏看剪辑视图」')
    } else {
      const expand = page.getByRole('button', { name: '打开右侧边栏' }).first()
      if (await expand.isVisible().catch(() => false)) { await expand.click(); res.steps.push('展开右侧栏') }
      const entry = page.getByText('mediar 剪辑', { exact: true }).first()
      await entry.waitFor({ timeout: 15_000 })
      await entry.click()
      res.steps.push('引导页里点「mediar 剪辑」')
    }
    const panel = page.locator('[data-mediar-panel]').last()
    await panel.waitFor({ timeout: 20_000 })
    await page.waitForTimeout(3000)   // 右栏每 2 秒读一次 state.json
    res.panel = await panel.getAttribute('data-mediar-panel')
    res.text = (await panel.innerText()).slice(0, 800)
    res.cards = await page.locator('[data-mediar-card]').evaluateAll(els => els.map(e => e.getAttribute('data-mediar-card')))
    await page.screenshot({ path: shot })
  } catch (e) {
    res.error = String(e).slice(0, 600)
    res.buttons = await page.getByRole('button').evaluateAll(els => els.map(e => e.getAttribute('aria-label') || e.innerText).filter(Boolean).slice(0, 60)).catch(() => [])
    await page.screenshot({ path: shot }).catch(() => {})
  }
  res.fileReads = [...new Set(fileReads)]
  await browser.close()
  process.stdout.write(JSON.stringify(res))
}

main()
