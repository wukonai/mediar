// 测试用（scripts/ci/mediar_desktop.py 的 Desktop(pick_dir=…, pick_file=…)）：经 NODE_OPTIONS=--require 预加载进桌面壳的主进程，
// 把系统的选文件夹窗口换成直接返回 MEDIAR_TEST_PICK_DIR，选文件的窗口（补丁 0003 的选视频）直接返回 MEDIAR_TEST_PICK_FILE，
// 相当于人在窗口里选了它们（Xvfb 里的系统窗口点不了）。
// 只动 Electron 主进程；同一个 NODE_OPTIONS 传给其他 node 子进程时什么都不做。
// 预加载时 Electron 还没登记 'electron' 模块，所以等事件循环转起来再换（创作者点按钮远在这之后）；换没换上写在 stderr 里。
'use strict'
if (process.versions.electron && process.type === 'browser' && process.env.MEDIAR_TEST_PICK_DIR) {
  const dir = process.env.MEDIAR_TEST_PICK_DIR
  const patch = tries => {
    let dialog
    try {
      ({ dialog } = require('electron'))
    } catch (e) {
      if (tries > 0) return setTimeout(() => patch(tries - 1), 50)
      return process.stderr.write('pick_stub: 拿不到 electron 模块，系统窗口没换：' + e.message + '\n')
    }
    const file = process.env.MEDIAR_TEST_PICK_FILE || null
    dialog.showOpenDialog = async (...args) => {
      const opts = args.find(a => a && Array.isArray(a.properties)) || { properties: [] }
      const wantsFile = opts.properties.includes('openFile')
      process.stderr.write('pick_stub: ' + (wantsFile ? '选文件' : '选文件夹') + '窗口，过滤 ' + JSON.stringify(opts.filters || null) + '\n')
      if (wantsFile) return file ? { canceled: false, filePaths: [file] } : { canceled: true, filePaths: [] }
      return { canceled: false, filePaths: [dir] }
    }
    process.stderr.write('pick_stub: 选文件夹窗口换成直接返回 ' + dir + '，选文件窗口返回 ' + (file || '（取消）') + '\n')
  }
  setImmediate(() => patch(200))
}
