# FFmpeg 的 configure 参数（R-2）

`.github/workflows/mediar-ffmpeg.yml` 从 ffmpeg.org 的官方源码编 LGPL 版 FFmpeg 时用的参数，一个平台一个文件（每行原样拼进 `./configure`）：

- `configure-win-x64.txt`：MSYS2 UCRT64，静态链接，H.264 用 Media Foundation（`h264_mf`）
- `configure-mac.txt`：arm64 和 x86_64 共用，x86_64 另加交叉编译的参数（写在工作流里）；H.264 用 VideoToolbox

规矩：不加 `--enable-gpl`、`--enable-nonfree`（`packaging/build.py ffmpeg` 见到就拒绝出包）；`--disable-autodetect`，只开列出来的库，免得连上编译机上碰巧装着的库；设备全关只留 lavfi（`-f lavfi` 算输入设备，Windows 的采集设备会连 `AVICAP32.dll`）。

CI 按「源码校验值 + 这些文件」缓存编好的程序，改了参数才重新编（Windows 约一小时）。
