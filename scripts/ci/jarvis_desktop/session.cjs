const { chromium } = require('playwright')
;(async () => {
  const [out, ws, prompt] = process.argv.slice(2)
  const res = {}
  const b = await chromium.connectOverCDP('http://127.0.0.1:9333')
  const page = b.contexts().flatMap(c => c.pages()).find(p => p.url().startsWith('dsh-app://'))
  try {
    await page.getByRole('button', { name: /^(Add workspace|添加工作区)$/ }).first().click()
    const dialog = page.getByRole('dialog', { name: /Select Workspace Directory|选择工作区目录/ })
    await dialog.waitFor({ timeout: 20000 })
    await dialog.getByRole('button', { name: /Edit path|编辑路径/ }).click()
    const box = dialog.getByRole('textbox', { name: /Edit path|编辑路径/ })
    await box.fill(ws); await box.press('Enter')
    await dialog.getByRole('button', { name: /^(Open|打开)$/ }).click()
    const composer = page.locator('[data-composer-input][contenteditable="true"]').last()
    await composer.waitFor({ timeout: 60000 })
    const marker = /已完成，用时|Completed in/
    const count = () => page.evaluate(src => { const re = new RegExp(src); const hit = el => re.test(el.textContent); return [...document.querySelectorAll('body *')].filter(el => hit(el) && ![...el.children].some(hit)).length }, marker.source)
    const before = await count()
    await composer.fill(prompt)
    await page.screenshot({ path: out + '/desk_before.png' })
    await page.getByRole('button', { name: /Send message|发送/ }).last().click()
    const t0 = Date.now()
    while ((await count()) <= before && Date.now() - t0 < 600000) await page.waitForTimeout(1000)
    res.answerSeconds = (Date.now() - t0) / 1000
    await page.waitForTimeout(2000)
    const done = page.getByText(marker).last()
    if (await done.count()) { await done.click(); await page.waitForTimeout(1000) }
    const calls = page.getByText(/已调用工具|Called tools?/).last()
    if (await calls.count()) { await calls.click(); await page.waitForTimeout(1000) }
    res.cards = await page.locator('[data-mediar-card]').evaluateAll(els => els.map(e => e.getAttribute('data-mediar-card')))
    await page.waitForTimeout(1500)
    res.frames = await page.locator('[data-mediar-frame] img').evaluateAll(els => els.map(i => i.complete && i.naturalWidth))
    await page.screenshot({ path: out + '/desk_answer.png' })
    const side = page.getByText(/在右栏看剪辑视图/).last()
    if (await side.count()) {
      await side.click(); await page.waitForTimeout(4000)
      const panel = page.locator('[data-mediar-panel]').last()
      res.panel = (await panel.count()) ? (await panel.innerText()).slice(0, 400) : 'missing'
    }
    await page.screenshot({ path: out + '/desk_panel.png' })
    res.body = (await page.locator('body').innerText()).slice(-1200)
    res.ok = true
  } catch (e) {
    res.ok = false; res.error = String(e).slice(0, 800)
    await page.screenshot({ path: out + '/desk_error.png' }).catch(() => {})
  }
  require('fs').writeFileSync(out + '/desk_session.json', JSON.stringify(res, null, 1))
  console.log(JSON.stringify(res, null, 1).slice(0, 3000))
  await b.close()
})()
