# mediarcut

`mediarcut` 是贾维斯（Jarvis）与 `mediar` 生态内置的纯 Rust 非线性视频剪辑器与多轨时间线引擎（兼容 `.fcproj` 工程协议与标准 MCP / 本地控制通道）。

## 核心定制特性

1. **贾维斯与 mediar 统一品牌视觉**：采用统一黑底橙条品牌标志与 `mediarcut` 顶栏字标、应用图标及语言包。
2. **纯净离线工作台**：彻底移除原版顶栏社交推广按钮、首页及菜单外部社区导流卡片，并永久关闭一切后台版本检测与升级弹窗。
3. **深度中文剪辑与智能体协同增强**：
   - 支持跨命令原子撤销分组（`history.beginGroup` / `endGroup` / `cancelGroup`），智能体单步技能在历史面板中合并为一步撤销；
   - 中文语音识别逐字时间戳切分与无多余空格中文字幕排版；
   - 修复 CFF/OTF 中文字形合成粗体轮廓尖刺，并优先选择简体中文字体回退。

## 本地编译（macOS / Windows / Linux）

```bash
# 1. 拉取并校验 22 款 OFL-1.1 开源内置字体（在仓库根目录执行）
python3 -X utf8 -I scripts/fetch_craft_fonts.py tools/craft-fonts

# 2. 编译 mediarcut 桌面端与无头命令行
cd mediarcut
CRAFT_FONTS_DIR="$PWD/../tools/craft-fonts" CRAFT_FONTS_REQUIRED=1 \
  cargo build --release -p filmcraft -p filmcraft-cli
```

## 开源许可与致谢（Attribution）

`mediarcut` 基于 ArtCraft 团队开源的 [FilmCraft](https://github.com/storytold/filmcraft)（`v0.20.1`）定制开发，遵循 **MIT OR Apache-2.0** 双重开源许可（详见本目录 [LICENSE-MIT](./LICENSE-MIT)、[LICENSE-APACHE](./LICENSE-APACHE)、[NOTICE](./NOTICE) 与 [ATTRIBUTION.md](./ATTRIBUTION.md)）。上游非开源商标资产已按其品牌许可要求完整移除并替换为 `assets/mediarcut/` 自有开源图标与字标。
