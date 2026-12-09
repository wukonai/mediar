const { chromium } = require('playwright')
;(async () => {
  const out = process.argv[2]
  const b = await chromium.connectOverCDP('http://127.0.0.1:9333')
  const page = b.contexts().flatMap(c => c.pages()).find(p => p.url().startsWith('dsh-app://'))
  const en = page.getByRole('button', { name: /^(Enable now|立即启用)$/ }).first()
  if (await en.count()) await en.click()
  for (let i = 0; i < 40; i++) { await page.waitForTimeout(2000); if (!(await page.getByRole('button', { name: /^(Enable now|立即启用)$/ }).count())) break }
  await page.waitForTimeout(3000)
  await page.screenshot({ path: out + '/after_enable.png' })
  const t = await page.locator('body').innerText()
  console.log(t.slice(t.indexOf('Installed plugins'), t.indexOf('Installed plugins') + 600))
  await b.close()
})()
