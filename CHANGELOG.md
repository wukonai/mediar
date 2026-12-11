# 更新日志

本文件记录 Mediar 对外发行版本的变化，最新的在最上面。版本号以 `studio/__init__.py` 的 `__version__` 为准，贾维斯接入包 `@mediar/urjarvis-mediar` 与它保持一致。

## [Unreleased]

### 修复

- 开源仓 `LICENSE` 的版权行补全为 `Copyright (c) 2026 mediar contributors`。
- 贾维斯接入包 `@mediar/urjarvis-mediar` 的版本号改为跟随发行版本（0.5.0），不再单独停在 0.1.0。
- 出片后能在 mediarcut 里预览生成的工程：`render_engine_a` / `render_engine_s` / `create_video` 新增 `open_in_editor` 参数并在结果里给出 `editor_project`；桌面版启动时直接带上工程路径，不再先打开演示工程；`--studio-only` 会话下 `open_project` 可用（第一次调用时起桌面版）。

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
