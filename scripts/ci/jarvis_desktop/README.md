# 在 Linux 容器里跑贾维斯桌面版 + mediar 插件

贾维斯桌面版（urjarvis 的 `apps/desktop`，Electron）只出 macOS / Windows 包，这里用它的未打包开发启动在容器的虚拟显示（Xvfb）里起来，
从它自己的插件页装 mediar 接入包，用贾维斯网关的真模型说话，看对话里的 mediar 卡片和右栏「mediar 剪辑」。11-29 跑通（决策记录 #66）。

前提：urjarvis 检出在 `/home/user/urjarvis-2026-11-27`、已经构建过（`apps/desktop/lib`、`apps/desktop-host/lib`、`apps/cli/lib`）；
Electron 44.7.0 的程序用 `apps/desktop/node_modules/.bin/install-electron` 装（负责人 11-29 同意下载，约 100 MB，官方 GitHub 发布页，核对 `checksums.json`）；Node 24（`/opt/node24`）。

1. 生成 mediar 接入包（无头，工程副本）：`python3 -X utf8 -I integrations/urjarvis/make_bundle.py --out <目录>/mediar-bundle --project <工程副本> --save-to <另存> --headless --log-dir <记录目录>`
2. 模型：`<目录>/home/cordis.patch.yml` 写贾维斯网关的 OpenAI 兼容路线（同 `jarvis_web_demo.py`；key 由云端环境的网络密钥在代理里注入，环境变量 `MEDIAR_GATEWAY_KEY=proxy-injected` 只是占位）。
3. 起桌面版（在 urjarvis 根目录）：`MEDIAR_GATEWAY_KEY=proxy-injected xvfb-run -a -s "-screen 0 1600x1000x24" node --import tsx/esm scripts/ci/jarvis_desktop/launch.mts <目录>`。
   照 `apps/desktop/scripts/dev.ts --skip-build`，但开发工程、DSH_HOME、浏览器数据都放 `<目录>`；不准备 primary runtime（它要另外下载 Node、pnpm、Python），指向空目录；渲染进程调试口 9333。
4. 插件页装、启用 mediar：`node install_plugin.cjs <目录> <目录>/mediar-bundle`，`node enable_plugin.cjs <目录>`（Playwright 经调试口点插件页的「Add plugin」→ 填本地目录 → Install → Enable now）。
5. 说一句话：`node session.cjs <目录> <工作区目录> "<创作者的话>"`：添加工作区、发话、等「Completed in」、展开工具调用、点卡片上的「在右栏看剪辑视图」，结果写 `<目录>/desk_session.json`，截图 `desk_answer.png`、`desk_panel.png`。
