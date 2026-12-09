// 按一串步骤用真浏览器操作一个网页（开发文档 T-3：假浏览器的真浏览器那一半）。步骤从标准输入读 JSON：
//   {"viewport": [宽, 高], "shots": "<截图目录>", "steps": [[动作, ...参数], ...]}
// 动作：goto 网址 | fill 选择器 值 | click 选择器 | visible 选择器（等它显示出来）| text 名字 选择器（记下文字）
//      | until 名字 JS 表达式（等表达式为真，记下它的值）| eval 名字 JS 表达式 | shot 文件名（没给截图目录时跳过）
// 结果：最后一行打印 JSON {ok, values, shots, error, at}，at 是出错那一步的序号。要 Playwright（require('playwright')）。
'use strict'
const fs = require('fs')
const path = require('path')

async function main() {
  const spec = JSON.parse(fs.readFileSync(0, 'utf8'))
  const res = { ok: false, values: {}, shots: [], error: null, at: null }
  const { chromium } = require('playwright')
  const browser = await chromium.launch()
  try {
    const [w, h] = spec.viewport || [480, 900]
    // 页面的 CSP 不许 eval，Playwright 的 until / eval 要靠它，所以测试浏览器绕过 CSP（CSP 头本身由调用方另外核对）
    const page = await browser.newPage({ viewport: { width: w, height: h }, deviceScaleFactor: 1, locale: 'zh-CN', bypassCSP: true })
    for (let i = 0; i < spec.steps.length; i++) {
      res.at = i
      const [op, a, b] = spec.steps[i]
      if (op === 'goto') await page.goto(a)
      else if (op === 'fill') await page.fill(a, b)
      else if (op === 'click') await page.click(a)
      else if (op === 'visible') await page.waitForSelector(a, { state: 'visible', timeout: 15000 })
      else if (op === 'text') res.values[a] = ((await page.textContent(b)) || '').trim()
      else if (op === 'until') res.values[a] = await (await page.waitForFunction(b, null, { timeout: 15000 })).jsonValue()
      else if (op === 'eval') res.values[a] = await page.evaluate(b)
      else if (op === 'shot') {
        if (!spec.shots) continue   // 没给截图目录就不截
        fs.mkdirSync(spec.shots, { recursive: true })
        const p = path.join(spec.shots, a)
        await page.screenshot({ path: p, fullPage: true })
        res.shots.push(p)
      } else throw new Error('不认识的动作：' + op)
    }
    res.at = null
    res.ok = true
  } catch (e) {
    res.error = String((e && e.message) || e).split('\n')[0]
  } finally {
    await browser.close()
  }
  process.stdout.write(JSON.stringify(res) + '\n')
}

main()
