# 更新日志

本文件记录 Mediar 对外发行版本的变化，最新的在最上面。版本号以 `studio/__init__.py` 的 `__version__` 为准，贾维斯接入包 `@mediar/urjarvis-mediar` 与它保持一致。

## [Unreleased]

### 新增

- 出片前的需求访谈（`interview`，免费，只在本机）：分「开工前 / 稿子 / 规划后 / 出片后 / 发布」五个阶段，一次一道题，三个选项加「其他：自己说」，agent 也能自己出题；创作者的偏好记在本机。`plan_video` 要先确认「开工前」，渲染要先确认「规划后」。
- 找选题和数据复盘：`check_topic` 给选题卡打分，`topic_cards` 是本机的选题库，`publish_ledger` 是本机的发布账本（数由创作者从平台后台抄进来，mediar 不登录任何平台），`review_performance` 按四道关诊断、给三个改法；`check_script` 多查开头 15 秒。右栏「mediar 工具」的「找选题」「数据复盘」可以用了。复盘只把时长和数字发到云端，不发标题、稿子和链接。
- 逐词导演的十种片型（FE_12–FE_21）重新开放：生活流实拍按口播的意思逐句、逐词换镜头，源片和画幅比例不同时按画面主体取景；录屏演示按口播的词排光标动作，对谈按说话人亮框；出片的工程素材放进出片目录。

### 修复

- 开源仓 `LICENSE` 的版权行补全为 `Copyright (c) 2026 mediar contributors`。
- 贾维斯接入包 `@mediar/urjarvis-mediar` 的版本号改为跟随发行版本（0.5.0），不再单独停在 0.1.0。
- 出片后能在 mediarcut 里预览生成的工程：`render_engine_a` / `render_engine_s` / `create_video` 新增 `open_in_editor` 参数并在结果里给出 `editor_project`；桌面版启动时直接带上工程路径，不再先打开演示工程；`--studio-only` 会话下 `open_project` 可用（第一次调用时起桌面版）。
- 出片画面：切到证据的那一帧证据窗就在；字幕断行不拆数量和常用词、书名号成对，口播关键词弹字不和字幕重复；参数对比的卡片不再互相盖住；宽银幕黑边里的片名和出处字放大；素材循环的接缝叠化；录屏光标不再画偏。
- 官网取证和拆参考视频取证更稳。

## [0.5.0] - 2026-12-10

首个开源版本，国内站首发。

### 新增

- 一核三态：同一份本地运行时同时提供 Mediar 独立桌面端、贾维斯插件 `@mediar/urjarvis-mediar` 和标准 MCP 服务（`mediar mcp install --client claude-code|cursor|codex|urjarvis`）。
- MediarCut 原生时间线剪辑器（无头命令行与桌面版），与 agent 共用同一份撤销历史。
- 本地免费能力：时间线读写、精剪、撤销、参考片拆解、体检，免登录。
- 可选订阅的云端能力：逐词导演、风格预设、垂类打法、封面与多平台合规审片；试用期与价格以悟空AI软件商城（market.wukonai.cn）为准。
- 生图等按量付费工具先报价，创作者同意后才生成。
- LGPL 洁净构建的 FFmpeg，优先使用系统硬件 H.264 编码。

[Unreleased]: https://github.com/wukonai/mediar/compare/v0.5.0...HEAD
[0.5.0]: https://github.com/wukonai/mediar/releases/tag/v0.5.0
