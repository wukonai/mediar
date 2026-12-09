# mediar Studio

mediar Studio 是 mediar 的多引擎视频制作、音频母带混音、调色、运行时管理与授权接入层，通过 `scripts/mediar_mcp.py` 对外暴露标准 MCP 工具。

## 主要模块

- `ir.py`：`mediar.edit-ir/1` 公共剪辑中间表示（Edit IR）协议。
- `director.py`：端到端成片与单镜重渲编排，输出 1080p MP4、审片总览图与多轨可编辑 FilmCraft `.fcproj`。
- `engines/`、`audio/`、`color/`、`ffmpeg_compat.py`：本地实拍精剪、地理舆图与公式推导渲染、EBU R128 音频母带混音、调色与 LGPL FFmpeg 兼容执行层。
- `auth/`、`providers/`、`runtime.py`、`installer.py`、`extensions.py`、`updater.py`、`mcp_clients.py`：账号授权、可插拔音视频/生图服务商配置、按需组件与扩展安装管理。
- `research/`：本地参考视频取证与按需扩展启动器（`dissect.py`、`launch.py`、`ext_lock.json`）。

> 配套技能路由说明见 `skills/mediar-studio/SKILL.md` 与 `skills/mediar-workflow/SKILL.md`。
