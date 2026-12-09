const { chromium } = require('playwright')
;(async () => {
  const [out, dir] = process.argv.slice(2)
  const b = await chromium.connectOverCDP('http://127.0.0.1:9333')
  const page = b.contexts().flatMap(c => c.pages()).find(p => p.url().startsWith('dsh-app://'))
  // 第一次打开会弹窗（登录 / 预览版说明）：先关掉；再到左边「插件」页点「Add plugin」
  const cancel = page.getByRole('button', { name: /^(Cancel|取消)$/ }).first()
  if (await cancel.count()) { await cancel.click(); await page.waitForTimeout(800) }
  await page.getByText(/^(Plugins|插件)$/).first().click()
  await page.waitForTimeout(2000)
  await page.screenshot({ path: out + '/plugins.png' })
  await page.getByRole('button', { name: /^(Add plugin|添加插件)$/ }).first().click()
  await page.waitForTimeout(1500)
  await page.screenshot({ path: out + '/add_plugin.png' })
  const dlg = page.getByRole('dialog').last()
  await dlg.getByRole('textbox').first().fill(dir)
  await dlg.getByRole('button', { name: /^(Install|安装)$/ }).click()
  const t0 = Date.now()
  for (let i = 0; i < 90; i++) {
    await page.waitForTimeout(2000)
    const txt = await page.locator('body').innerText()
    if (/mediar/i.test(txt) && !(await page.getByRole('dialog').count())) break
    if (/fail|error|失败|错误/i.test(await dlg.innerText().catch(() => ''))) break
  }
  console.log('seconds', (Date.now() - t0) / 1000)
  await page.screenshot({ path: out + '/after_install.png' })
  console.log((await page.locator('body').innerText()).slice(0, 1800))
  await b.close()
})()
