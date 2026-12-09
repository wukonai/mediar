// 「一个窗口」演示里打开输入框那一段，在容器里用 Node 版 Playwright 照 agent_panel_demo.open_composer 的步骤走一遍
// （容器里没有 Python 版 Playwright）：过掉第一次打开的弹窗（点完等它关）、默认工作区能用就用、不能用就展开左栏添加，
// 再往输入框里打一句话。顺带记下 dsh 页面的行为：弹窗点完多久关、窄页面有没有默认工作区。
// 用法（由 open_composer_check.py 调）：node open_composer_check.cjs <url> <输出目录> <宽> <工作区> <一句话>
const { chromium } = require('playwright')
const fs = require('fs')
const path = require('path')

async function main() {
  const [url, out, width, workspace, prompt] = process.argv.slice(2)
  const res = { 弹窗: [] }
  const browser = await chromium.launch()
  try {
    const page = await browser.newPage({ viewport: { width: Number(width), height: 1000 } })
    await page.goto(url, { waitUntil: 'load', timeout: 60_000 })
    const t0 = Date.now()
    for (let i = 0; i < 3; i++) {
      const dialog = page.getByRole('dialog').first()
      if (!(await dialog.waitFor({ timeout: i ? 3_000 : 10_000 }).then(() => true, () => false))) break
      const btn = dialog.getByRole('button', { name: /^(取消|继续|Cancel|Continue|知道了|OK)$/ }).first()
      if (!(await btn.count())) break
      const handle = await dialog.elementHandle()
      const name = ((await dialog.innerText()) || '').split('\n')[0].slice(0, 30)
      const t1 = Date.now()
      if (await btn.isEnabled()) await btn.click()
      const disabledAfterClick = !(await btn.isEnabled().catch(() => true))
      await handle.waitForElementState('hidden', { timeout: 120_000 })
      res.弹窗.push({ name, 点完到关掉_秒: (Date.now() - t1) / 1000, 点完按钮变灰: disabledAfterClick })
    }
    fs.mkdirSync(workspace, { recursive: true })
    const composer = page.locator('[data-composer-input][contenteditable="true"]').last()
    if (await composer.waitFor({ timeout: 15_000 }).then(() => true, () => false)) {
      res.工作区 = 'dsh 的默认工作区'
    } else {
      const closed = page.locator('[data-sidebar-drawer][data-sidebar-collapsed]')
      res.左栏收起 = (await closed.count()) > 0
      if (res.左栏收起) {
        await page.locator('[data-shell-leading]').getByRole('button', { name: /^(打开侧边栏|Open sidebar)$/ }).click()
        await closed.waitFor({ state: 'detached', timeout: 10_000 })
      }
      await page.getByRole('button', { name: /^(添加工作区|Add workspace)$/ }).click()
      const dialog = page.getByRole('dialog', { name: /选择工作区目录|Select Workspace Directory/ })
      await dialog.waitFor({ timeout: 20_000 })
      await dialog.getByRole('button', { name: /编辑路径|Edit path/ }).click()
      const box = dialog.getByRole('textbox', { name: /编辑路径|Edit path/ })
      await box.fill(workspace)
      await box.press('Enter')
      await dialog.getByRole('button', { name: /^(打开|Open)$/ }).click()
      await composer.waitFor({ timeout: 60_000 })
      res.工作区 = workspace
    }
    res.打开输入框用时_秒 = (Date.now() - t0) / 1000
    await composer.fill(prompt)
    res.输入框里的字 = (await composer.innerText()).trim()
    await page.screenshot({ path: path.join(out, 'composer.png') })
    // 发送按钮要点得到（展开的左栏抽屉带遮罩，可能挡住）；模型地址是假的，只看这句话发出去了
    await page.getByRole('button', { name: /Send message|发送/ }).last().click({ timeout: 10_000 })
    res.发出去了 = await page.getByText(prompt, { exact: true }).first().waitFor({ timeout: 15_000 }).then(() => true, () => false)
    await page.screenshot({ path: path.join(out, 'sent.png') })
    res.通过 = res.输入框里的字 === prompt && res.发出去了
  } catch (err) {
    res.出错 = String(err).slice(0, 1500)
    res.通过 = false
  } finally {
    await browser.close()
  }
  console.log(JSON.stringify(res))
}

main()
