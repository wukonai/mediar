/**
 * 在容器里起贾维斯 / dsh 桌面版（未打包的开发启动），照 apps/desktop/scripts/dev.ts 的 --skip-build 走，差别：
 * - 开发工程（dsh 命令行和桌面 Host 的投影）、DSH_HOME、Electron 浏览器数据都放在 scratchpad，不写进 urjarvis；
 * - 不准备 primary runtime（要另外下载 Node、pnpm、Python），DSH_DESKTOP_PRIMARY_RUNTIME_DIR 指向一个空目录；
 * - 只开渲染进程的调试口（给 Playwright connect_over_cdp），不开主进程和 Host 的 inspector。
 * 用法（在 urjarvis 根目录，Node 24）：xvfb-run -a node --import tsx/esm scripts/ci/jarvis_desktop/launch.mts <目录>（见同目录 README.md）
 */
import { spawn, execFileSync } from 'node:child_process'
import { readFileSync, writeFileSync, mkdirSync } from 'node:fs'
import { createRequire } from 'node:module'
import { join } from 'node:path'

const REPO = '/home/user/urjarvis-2026-11-27'
const APP = join(REPO, 'apps', 'desktop')
const out = process.argv[2]
if (!out) throw new Error('usage: launch.mts <dir>')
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
  cliDir: join(REPO, 'apps', 'cli'),
  hostDir: join(REPO, 'apps', 'desktop-host'),
  dependencyDir: join(REPO, 'node_modules', '.pnpm', 'node_modules'),
  release: { schemaVersion: 1, version, hostProtocolVersion: DESKTOP_HOST_PROTOCOL_VERSION, nodeVersion, pnpmVersion },
  target: 'mac-x64',   // 桌面版的构建目标只有 mac / win；这里只决定运行描述文件里的 platform / arch，下面改回本机的
})
const descriptor = join(project, 'desktop-runtime.json')
const runtime = JSON.parse(readFileSync(descriptor, 'utf8')) as Record<string, unknown>
writeFileSync(descriptor, JSON.stringify({ ...runtime, platform: process.platform, arch: process.arch }, undefined, 2) + '\n')
for (const d of ['home', 'userdata', 'runtime']) mkdirSync(join(out, d), { recursive: true })
const env = {
  ...process.env,
  DSH_HOME: join(out, 'home'),
  DSH_DESKTOP_USER_DATA_DIR: join(out, 'userdata'),
  DSH_DESKTOP_DSH_DIR: project,
  DSH_DESKTOP_PRIMARY_RUNTIME_DIR: join(out, 'runtime'),
  DSH_DESKTOP_OPEN_DEVTOOLS: '0',
  ELECTRON_ENABLE_LOGGING: '1',
}
console.log(`desk_launch: electron ${electron} (node ${nodeVersion}), DSH_HOME=${env.DSH_HOME}`)
const child = spawn(electron, ['--no-sandbox', '--remote-debugging-port=9333', `--user-data-dir=${join(out, 'userdata')}`, APP],
  { cwd: APP, env, stdio: 'inherit' })
child.on('exit', (code, signal) => { console.log(`desk_launch: electron exited ${String(code ?? signal)}`); process.exit(code ?? 1) })
