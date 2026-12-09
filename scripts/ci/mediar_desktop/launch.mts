/**
 * 在容器里起打了 mediar 品牌补丁的桌面壳（shell/make_desktop.py 搭的覆盖树，未打包的开发启动）。
 * 和 scripts/ci/jarvis_desktop/launch.mts 一样照 apps/desktop/scripts/dev.ts --skip-build 走，差别：
 * - APP 是覆盖树里的 apps/desktop（打过补丁、重编过），dsh 命令行和桌面 Host 经覆盖树的符号链接用检出里的；
 * - JARVIS_BRAND=mediar；不设 DSH_HOME，让品牌自己定数据目录（$HOME/.mediar-app），HOME 由调用方给一个临时目录；
 * - 开发工程、Electron 浏览器数据放 <目录>，不写进覆盖树和检出；
 * - 环境变量 MEDIAR_DESKTOP_CDP_PORT 换调试口（默认 9333），MEDIAR_DESKTOP_LANG 换界面语言。
 * 用法（Node 24，在覆盖树根目录）：xvfb-run -a node --import tsx/esm <本文件> <覆盖树> <目录>
 */
import { spawn, execFileSync } from 'node:child_process'
import { readFileSync, writeFileSync, mkdirSync } from 'node:fs'
import { createRequire } from 'node:module'
import { join } from 'node:path'

const [tree, out] = process.argv.slice(2)
if (!tree || !out) throw new Error('usage: launch.mts <tree> <dir>')
process.env.JARVIS_BRAND = 'mediar'   // 开发工程的 profile bundles 也按 mediar 品牌算（project-manager.ts）
delete process.env.DSH_HOME
const APP = join(tree, 'apps', 'desktop')
const { prepareDevelopmentProject } = await import(join(APP, 'scripts', 'development-project.ts'))
const { DESKTOP_HOST_PROTOCOL_VERSION } = await import(join(APP, 'src', 'host-protocol.ts'))

const require = createRequire(join(APP, 'package.json'))
const electron = require('electron') as string
const version = (JSON.parse(readFileSync(join(APP, 'package.json'), 'utf8')) as { version: string }).version
const pnpmVersion = (JSON.parse(readFileSync(join(APP, 'node_modules', 'pnpm', 'package.json'), 'utf8')) as { version: string }).version
const nodeVersion = execFileSync(electron, ['-p', 'process.versions.node'], { encoding: 'utf8', env: { ...process.env, ELECTRON_RUN_AS_NODE: '1' } }).trim()
const project = join(out, 'project')
prepareDevelopmentProject({
  projectDir: project,
  cliDir: join(tree, 'apps', 'cli'),
  hostDir: join(tree, 'apps', 'desktop-host'),
  dependencyDir: join(tree, 'node_modules', '.pnpm', 'node_modules'),
  release: { schemaVersion: 1, version, hostProtocolVersion: DESKTOP_HOST_PROTOCOL_VERSION, nodeVersion, pnpmVersion },
  target: 'mac-x64',   // 桌面版的构建目标只有 mac / win；这里只决定运行描述文件里的 platform / arch，下面改回本机的
})
const descriptor = join(project, 'desktop-runtime.json')
const runtime = JSON.parse(readFileSync(descriptor, 'utf8')) as Record<string, unknown>
writeFileSync(descriptor, JSON.stringify({ ...runtime, platform: process.platform, arch: process.arch }, undefined, 2) + '\n')
for (const d of ['userdata', 'runtime']) mkdirSync(join(out, d), { recursive: true })
const port = process.env.MEDIAR_DESKTOP_CDP_PORT ?? '9333'
const env = {
  ...process.env,
  DSH_DESKTOP_USER_DATA_DIR: join(out, 'userdata'),
  DSH_DESKTOP_DSH_DIR: project,
  DSH_DESKTOP_PRIMARY_RUNTIME_DIR: join(out, 'runtime'),
  DSH_DESKTOP_OPEN_DEVTOOLS: '0',
  ELECTRON_ENABLE_LOGGING: '1',
}
console.log(`desk_launch: electron ${electron} (node ${nodeVersion}), HOME=${env.HOME}, app=${APP}`)
// 界面语言：MEDIAR_DESKTOP_LANG（比如 zh-CN）给 Electron 的 --lang，app.getLocale() 和网页的 navigator.language 都跟着变
const lang = process.env.MEDIAR_DESKTOP_LANG ? [`--lang=${process.env.MEDIAR_DESKTOP_LANG}`] : []
const child = spawn(electron, ['--no-sandbox', ...lang, `--remote-debugging-port=${port}`, `--user-data-dir=${join(out, 'userdata')}`, APP],
  { cwd: APP, env, stdio: 'inherit' })
for (const s of ['SIGTERM', 'SIGINT'] as const) process.on(s, () => child.kill('SIGTERM'))
child.on('exit', (code, signal) => { console.log(`desk_launch: electron exited ${String(code ?? signal)}`); process.exit(code ?? 1) })
