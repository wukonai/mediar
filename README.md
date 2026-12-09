# Mediar — 开源 AI 视频创作工作台与原生时间线剪辑器 (MediarCut)

`Mediar` 是面向口播创作者与内容团队的开源视频执行引擎、原生非破坏性剪辑器（`MediarCut`）、标准 MCP 服务与桌面工作台。

- **国内官网与高速下载**：<https://mediar.wukonai.cn>
- **贾维斯插件生态联动**：<https://wukonai.cn/plugins/>
- **云服务试用与订阅商城**：<https://market.wukonai.cn>（新用户注册即享 **14 天免费试用**）

## 核心特性

1. **音视频与工程草稿 100% 不出本机**：本地素材扫描、逐字时间转写与对齐、证据自动取景、参考片镜头/响度拆解、无头浏览器逐帧合成、H.264/ProRes 编码与 `.fcproj` 工程拼装全部在创作者本地电脑完成。
2. **真开源本地免费 + 自带 API Key 零门槛**：`MediarCut` 桌面剪辑器与全部本地时间线读写工具免登录开箱即用；支持配置自有大模型 API Key 或一键登录贾维斯算力账号。
3. **一核三态无缝接入**：同一份本地运行时同时驱动 **Mediar 独立桌面端**、**贾维斯（URJARVIS）官方旗舰插件（`@mediar/urjarvis-mediar`）** 与 **Claude Code / Cursor / Codex 标准 MCP 服务**。
4. **Mediar 云端逐词导演大脑（可选订阅）**：激活云服务授权后，按需调用云端逐词导演编排、96 套风格预设、25 套垂类打法库、示意图边界核对、多比例高点击封面与六平台合规审片。

## 目录结构

- `mediarcut/`：原生非破坏性桌面与无头时间线剪辑器（Rust，内嵌开源商用免费中文字体支持与成组撤销）
- `studio/`：本地音视频流水线、逐字时间锚点与证据取景、内存环回无头渲染服务与云端大脑桥接器
- `bin/`、`scripts/`：`mediar` 命令行与标准 MCP 工具服务入口
- `skills/`：面向智能体的工具路由 SOP 技能包
- `integrations/urjarvis/`：贾维斯插件包生成器
- `shell/`：Mediar 独立桌面工作台壳层与品牌定制模块
- `packaging/`：可复现打包、LGPL FFmpeg 构建配置与第三方开源许可证审计工具

## 快速开始

```bash
# 1. 检查本地运行环境
python3 -X utf8 -I scripts/mediar.py doctor

# 2. 一键接入 Claude Code / Cursor / Codex
python3 -X utf8 -I scripts/mediar.py mcp install --client claude-code
```

## 许可证

本仓库客户端与工作台代码采用 [MIT License](./LICENSE) 开源；`mediarcut/` 与随附第三方开源组件许可证详见 `packaging/licenses/`。
