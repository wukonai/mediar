// mediar 接入包的 Host 一半（integrations/urjarvis/client/host.js）替首次启动引导起 mediar setup 的那部分（开发文档 S-6）。
// 不用 dsh：把 host.js 拷到临时目录，旁边放一个最小的 @deepseek-ai/schemastery，假的 ctx / config；
// 「mediar setup」换成一个 Node 小脚本（记下参数和环境变量，按参数决定写不写结果、退出码几）。核对：
// 1. parseRequest：认得的动作、合规的编号和参数才算（install 的组件名、workspace 只给一个不以 - 开头的路径、ext 只给一个扩展名，
//    providers、support 不带参数）；别的都是 null。
// 2. 没有 setup 这一项（不是独立版接入包）：什么都不起。
// 3. 起来时先起一次 status；设置里已经有的请求（上一次留下的）不做；新请求起 `<命令> <动作> [参数] --dir <目录> --job <编号>`，
//    带上 setup.env；同一个编号不重复起；同一种动作在跑时新请求不起。
// 4. 半路退出没写结果：补写 setup-<动作>.json 的 failed（退出码、setup.log 在哪）；自己写了 done 再退出 1 的不盖掉；
//    命令起不来：failed、写着起不来；输出进 setup.log。
// 5. 插件停掉（effect 的 disposer）：不再看设置，跑着的子进程被杀掉。
// 用法：node scripts/ci/test_setup_host.mjs
import { mkdtempSync, mkdirSync, copyFileSync, writeFileSync, readFileSync, existsSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join, dirname } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

const ROOT = join(dirname(fileURLToPath(import.meta.url)), '..', '..')
const tmp = mkdtempSync(join(tmpdir(), 'mediar-host-'))
const results = []
const check = (label, ok, detail) => {
  results.push(!!ok)
  console.log(`[${ok ? 'PASS' : 'FAIL'}] ${label}${ok || detail === undefined ? '' : '：' + JSON.stringify(detail).slice(0, 400)}`)
}
const sleep = ms => new Promise(r => setTimeout(r, ms))
const readJson = p => { try { return JSON.parse(readFileSync(p, 'utf8')) } catch (e) { return null } }
async function until(fn, ms = 8000) {
  const t = Date.now()
  while (Date.now() - t < ms) { const v = fn(); if (v) return v; await sleep(50) }
  return fn()
}

try {
  // host.js 和一个最小的 schemastery（只要能链式调用、apply 里不用它）
  const pkg = join(tmp, 'pkg')
  mkdirSync(join(pkg, 'node_modules', '@deepseek-ai', 'schemastery'), { recursive: true })
  writeFileSync(join(pkg, 'package.json'), '{"type":"module"}')
  writeFileSync(join(pkg, 'node_modules', '@deepseek-ai', 'schemastery', 'package.json'), '{"name":"@deepseek-ai/schemastery","type":"module","main":"index.js"}')
  writeFileSync(join(pkg, 'node_modules', '@deepseek-ai', 'schemastery', 'index.js'),
    'const chain = () => new Proxy(function () {}, { get: () => chain, apply: () => chain() })\nexport default chain()\n')
  copyFileSync(join(ROOT, 'integrations', 'urjarvis', 'client', 'host.js'), join(pkg, 'index.js'))
  const host = await import(pathToFileURL(join(pkg, 'index.js')).href)

  // 1. parseRequest
  const P = host.parseRequest
  const j = o => JSON.stringify(o)
  check('parseRequest：status / login / providers / support 的参数一律不要', j(P(j({ id: 'a1', action: 'status', args: ['x'] }))) === j({ id: 'a1', action: 'status', args: [] })
    && P(j({ id: 'b_2-c', action: 'login' })).action === 'login'
    && j(P(j({ id: 'p1', action: 'providers', args: ['--key', 'sk-x'] }))) === j({ id: 'p1', action: 'providers', args: [] })
    && j(P(j({ id: 's1', action: 'support', args: ['--out', '/etc/x.zip'] }))) === j({ id: 's1', action: 'support', args: [] }))
  check('parseRequest：install 的组件名、workspace 的一个路径', j(P(j({ id: 'i', action: 'install', args: ['editor-cli', 'editor-desktop'] })).args) === j(['editor-cli', 'editor-desktop'])
    && P(j({ id: 'w', action: 'workspace', args: ['/home/me/我的成片'] })).args[0] === '/home/me/我的成片')
  check('parseRequest：ext 的一个扩展名', j(P(j({ id: 'e', action: 'ext', args: ['research'] }))) === j({ id: 'e', action: 'ext', args: ['research'] }))
  const bad = {
    '不是 JSON': 'nope', '不是字符串': 42, '太长': j({ id: 'x', action: 'status', pad: 'x'.repeat(5000) }),
    '编号有空格': j({ id: 'a b', action: 'status' }), '编号是空的': j({ id: '', action: 'status' }), '编号太长': j({ id: 'x'.repeat(65), action: 'status' }),
    '不认识的动作': j({ id: 'a', action: 'rm' }), 'install 组件名带路径': j({ id: 'a', action: 'install', args: ['../x'] }),
    'install 组件名带空格': j({ id: 'a', action: 'install', args: ['editor cli'] }),
    'install 组件名以 - 开头（会被当成选项）': j({ id: 'a', action: 'install', args: ['--mirror'] }),
    'ext 没给扩展名': j({ id: 'a', action: 'ext', args: [] }), 'ext 两个扩展名': j({ id: 'a', action: 'ext', args: ['research', 'remotion'] }),
    'ext 扩展名带选项': j({ id: 'a', action: 'ext', args: ['--accept-license'] }), 'ext 扩展名带路径': j({ id: 'a', action: 'ext', args: ['../x'] }),
    'workspace 没给路径': j({ id: 'a', action: 'workspace', args: [] }), 'workspace 两个路径': j({ id: 'a', action: 'workspace', args: ['/a', '/b'] }),
    'workspace 以 - 开头（会被当成选项）': j({ id: 'a', action: 'workspace', args: ['--hub=http://evil'] }),
    'workspace 空白': j({ id: 'a', action: 'workspace', args: ['  '] }), 'workspace 太长': j({ id: 'a', action: 'workspace', args: ['/' + 'a'.repeat(1100)] }),
  }
  const accepted = Object.entries(bad).filter(([, v]) => P(v) !== null).map(([k]) => k)
  check('parseRequest：不合规的一律当没有（' + Object.keys(bad).length + ' 种）', accepted.length === 0, accepted)

  // 假的 ctx / config
  const make = (setup, initial) => {
    const disposers = []
    let configured = 0
    const value = { v: initial }
    const ctx = {
      fiber: {},
      inject: (names, fn) => fn({ effect: f => { f() }, settings: { configure: () => { configured++ } } }),
      effect: f => { disposers.push(f()) },
    }
    const config = { setup, setupRequest: { get: () => value.v } }
    return { ctx, config, value, dispose: () => disposers.forEach(d => d && d()), configured: () => configured }
  }

  // 2. 没有 setup
  const none = make(undefined, undefined)
  host.apply(none.ctx, none.config)
  check('不是独立版接入包（没有 setup）：只声明设置，不起任何东西、不看请求', none.configured() === 1)

  // 3. 假的 mediar setup：记下 argv、MEDIAR_TEST，按动作决定行为
  const dir = join(tmp, 'logs')
  const fake = join(tmp, 'fake-setup.mjs')
  writeFileSync(fake, `import { appendFileSync, writeFileSync, renameSync } from 'node:fs'
import { join } from 'node:path'
const argv = process.argv.slice(2)
const [action] = argv
const dir = argv[argv.indexOf('--dir') + 1], job = argv[argv.indexOf('--job') + 1]
appendFileSync(join(dir, 'calls.jsonl'), JSON.stringify({ argv, env: process.env.MEDIAR_TEST || null }) + '\\n')
console.log('fake setup ' + action)
const put = doc => { writeFileSync(join(dir, 'tmp.json'), JSON.stringify(doc)); renameSync(join(dir, 'tmp.json'), join(dir, 'setup-' + action + '.json')) }
if (action === 'status') process.exit(0)
if (action === 'login') { setTimeout(() => process.exit(0), 60000) }          // 一直等（像在等浏览器确认）
else if (action === 'install') process.exit(3)                                 // 半路退出、没写结果
else if (action === 'workspace') { put({ id: job, action, state: 'done' }); process.exit(1) }   // 自己写了结果
`)
  const setup = { command: [process.execPath, fake], dir, env: { MEDIAR_TEST: 'from-setup-env' } }
  const run = make(setup, j({ id: 'old-1', action: 'install', args: [] }))
  host.apply(run.ctx, run.config)
  const calls = () => existsSync(join(dir, 'calls.jsonl')) ? readFileSync(join(dir, 'calls.jsonl'), 'utf8').trim().split('\n').filter(Boolean).map(l => JSON.parse(l)) : []
  await until(() => calls().length >= 1)
  await sleep(900)
  let c = calls()
  check('起来时先起一次 status（编号 boot），带上 setup.env', c.length === 1 && c[0].argv.join(' ') === `status --dir ${dir} --job boot` && c[0].env === 'from-setup-env', c)
  check('设置里已经有的请求（上一次留下的）不做', !c.some(x => x.argv.includes('old-1')), c)

  run.value.v = j({ id: 'lg-1', action: 'login', args: [] })
  await until(() => calls().some(x => x.argv[0] === 'login'))
  run.value.v = j({ id: 'lg-2', action: 'login', args: [] })   // 同一种动作还在跑：不起第二个
  await sleep(900)
  c = calls()
  check('新请求起 `<命令> login --dir <目录> --job <编号>`', c.some(x => x.argv.join(' ') === `login --dir ${dir} --job lg-1`), c)
  check('同一种动作在跑时，新请求不起第二个', c.filter(x => x.argv[0] === 'login').length === 1, c)

  run.value.v = j({ id: 'in-1', action: 'install', args: ['editor-cli'] })
  const failed = await until(() => { const d = readJson(join(dir, 'setup-install.json')); return d && d.id === 'in-1' && d.state === 'failed' ? d : null })
  check('半路退出没写结果：补写 failed（退出码、setup.log 在哪）', failed && /退出码 3/.test(failed.error) && failed.error.includes(join(dir, 'setup.log')), failed)
  check('参数照传：install editor-cli', calls().some(x => x.argv.join(' ') === `install editor-cli --dir ${dir} --job in-1`))
  const before = calls().length
  run.value.v = j({ id: 'in-1', action: 'install', args: ['editor-cli'] })   // 同一个编号再写一遍
  await sleep(900)
  check('同一个编号不重复起', calls().length === before)

  run.value.v = j({ id: 'ws-1', action: 'workspace', args: ['/tmp/x y'] })
  await until(() => calls().some(x => x.argv[0] === 'workspace'))
  await sleep(800)
  const ws = readJson(join(dir, 'setup-workspace.json'))
  check('自己写了 done 再退出 1 的：不盖掉', ws && ws.id === 'ws-1' && ws.state === 'done', ws)
  check('路径里有空格也是一个参数（不经 shell）', calls().some(x => x.argv[1] === '/tmp/x y'))
  check('子进程的输出进 setup.log', /fake setup status/.test(readFileSync(join(dir, 'setup.log'), 'utf8')))

  // 5. 停掉：不再看设置，跑着的 login 被杀掉
  run.dispose()
  const n = calls().length
  run.value.v = j({ id: 'st-9', action: 'status', args: [] })
  await sleep(900)
  const lg = await until(() => { const d = readJson(join(dir, 'setup-login.json')); return d && d.id === 'lg-1' && d.state === 'failed' ? d : null })
  check('插件停掉：跑着的子进程被杀掉（补写 failed），之后的请求不再起', calls().length === n && lg, { n, now: calls().length, lg })

  // 4b. 命令起不来
  const dir2 = join(tmp, 'logs2')
  const broken = make({ command: [join(tmp, 'no-such-mediar')], dir: dir2, env: {} }, undefined)
  host.apply(broken.ctx, broken.config)
  broken.value.v = j({ id: 'in-2', action: 'install', args: [] })
  const nf = await until(() => { const d = readJson(join(dir2, 'setup-install.json')); return d && d.id === 'in-2' ? d : null })
  check('命令起不来：failed、写着起不来', nf && nf.state === 'failed' && /起不来/.test(nf.error), nf)
  broken.dispose()
} finally {
  await sleep(200)
  rmSync(tmp, { recursive: true, force: true })
}
const bad = results.filter(x => !x).length
console.log(`\n${results.length - bad}/${results.length} 通过`)
process.exit(bad ? 1 : 0)
