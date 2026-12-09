# mediarcut 编辑器定制与品牌生成说明

定制后的完整编辑器源码树现已直接落位在本仓库顶层 `mediarcut/` 目录（纳入 `packaging/split_repos.py` 的 `open_core` 待开源清单）：

- 基线：`storytold/filmcraft` 的 `v0.20.1`（`cedf0c9b`），已合入下方 `editor/patches/0001–0006` 全部引擎与中文排版补丁，并进一步完成 **`mediarcut`** 品牌重塑与去广告/去升级提示改造：
  - 产品名统一为 `mediarcut`（窗口标题、macOS 应用菜单、关于页、命令行 `--version`、内置演示工程名）；
  - 应用图标与字标统一使用 `editor/brand/make_brand.py --mark editor/brand/mediar-mark.svg --out mediarcut/assets/mediarcut --name mediarcut` 生成的圆角黑底白 `m` + 橙色时间线图标与 `mediarcut` 字标，并移除上游非开源的 `docs/brand/` 商标资产；
  - 彻底关闭后台自动更新检查、弹窗提示（`updates_ui`）及退出时自动替换逻辑，彻底移除顶栏 Discord 按钮及菜单栏/首页/关于页中的外部社区推广链接。
- `editor/patches/` 保留原始 6 个历史基线补丁以备溯源：

| 补丁 | 接缝 | 改了什么 |
| --- | --- | --- |
| `0001-mediar-agent-panel.patch` | 第 7 节第 2 项：Agent 面板（11-28 起搁置，#59） | 界面层：新增一种 `PanelKind::Agent`，从 Window 菜单打开（11-28 以前默认的 Editing 布局在最外层右边加一整列 Agent，方向改了以后去掉了，#61）。面板只把自己的位置写进 egui 的临时数据。应用层：`MEDIAR_AGENT_URL` 设了时，用 wry 建一个子 webview，每帧结束按面板位置摆好，面板不显示时藏起来（Windows WebView2、macOS WKWebView；Linux 不编）。测试要的 WebView2 参数（远程调试口）走 `MEDIAR_AGENT_BROWSER_ARGS`（wry 自己总设浏览器参数，WebView2 就不看 `WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS` 了）。依赖：`wry` 0.58，Apache-2.0 / MIT，关掉默认特性，免得 gtk 和 muda 的 gtk-3 冲突 |
| `0002-mediar-history-groups.patch` | 人和 agent 共用一份历史 | 引擎：`history.beginGroup {label}` / `history.endGroup` / `history.cancelGroup`。开着分组时历史不限步数；结束时把这期间的步并成一步、名字就是 label；取消时工程、编辑状态、撤销和重做历史都回到开始时。分组不能嵌套。`history.list` 在开着分组时多给一个 `openGroup`。做法照引擎里已有的 `edit_group`（一条命令内），只是能跨多条命令。mediar 技能层在引擎支持时一个技能开一个分组：历史面板里一行「mediar：改时间 V4#5…」，按一下 Ctrl+Z 撤回整个技能。带 3 个引擎单元测试（`history_tests.rs`） |
| `0003-mediar-cjk-words.patch` | 中文的逐字时间 | 语音识别：whisper 的词是按「token 以空格开头」分的，中文没有空格，一整句成了一个词、一个时间（第 0 步 A 实测 small 一共 10 段）。`group_words` 改成遇到中日韩的字（或跟在中日韩的字、全角标点后面）也起一个新词；一个字的 UTF-8 字节被拆在两个 token 里时还是一个词；标点仍跟着前一个词。每个字就有了自己的时间（引擎本来就用交叉注意力 + 动态时间规整给每个 token 定时）。排字幕、拼文稿：`filmcraft_project::transcript::join_words` 在中日韩的字和全角标点旁边不加空格（以前生成的中文字幕是「这 个 叫」），一行按字数算，「。？！」也算句末。带测试：分词器 1 个（自造的小词表，含拆成两个 token 的「老」）、拼词 1 个、字幕排版 1 个；引擎原有的转写、字幕测试照样过 |
| `0004-mediar-embolden-closing-point.patch` | 中文字体的粗体 | 文字渲染：字体只有常规体、层要粗体时，`Path::embolden` 把轮廓往外推来合成粗体。OTF（CFF）字形和三次曲线画的形状，每个轮廓最后一点回到第一点，这个重复点让第一点的「来边」长度为 0，法线算成 0，被 0.35 的下限截住，往外顶出 d / 0.35（约 2.9 倍）：Noto Sans CJK SC 的 8、9、冒号、问号冒尖刺，大字号汉字的转角有小尖角，连自带 Inter 的「S」也有一个像素的尖。改成先去掉和第一点重合的末尾点（1e-4 px 内算重合）。带测试 1 个（方块、`Path::ellipse` 各一个，没修时方块下沿顶到 1.14、应为 3.0）；黄金图像 `graphic_rich_text.png` 里存着老的尖刺（「STYLES」两个 S 的底部 12 个像素），按 `FILMCRAFT_BLESS=1` 重新生成，放在补丁里（二进制 diff，所以补丁有 67 KB）；文字库 56 个测试、黄金图像 33 个测试都过。11-28 带 craft-fonts 编的补丁版上全分辨率实测：官方版 `Noto Sans CJK SC` 合成粗体的 8、9、冒号、问号冒尖刺，补丁版干净 |
| `0005-mediar-chinese-fallback.patch` | 中文的后备字体 | 文字排版：一段字里没有假名就算中文段，汉字和全角标点优先用中文字体（craft-fonts 里标 `Hans` / `Hant` 的，或常见的中文系统字体），挑最接近的字重；以前一个字一个字找，craft-fonts 里日文的 BIZ UDPGothic 排在前面，中日共用的字画成日文写法、简体才有的字落到 Noto Sans CJK SC 常规体，一句里粗细、写法都不一样。带假名的段落照旧用日文字体。后备字体只有常规体、层要粗体时，后备字形也合成粗体（以前只看主字体，Inter Bold 不合成，后备的汉字就是常规体）。对 mediar 的用处：没写字体的旧工程、模板里的字，和数字卡上滚动的「亿」（滚动的字没法按位置单独设字体）都画对。带测试 1 个（中文段、日文段、粗体下的合成粗体、排版出来每个汉字都是中文字体）；文字库 57 个测试、黄金图像 33 个测试都过。11-28 带 craft-fonts 编的补丁版上截帧对比：数字卡「7332亿」的「亿」原来细一截、现在和数字一样粗，字幕「整条AI产业链」原来「整条」粗、「产业链」细，现在一样粗，来源行的「：」从半角变成全角 |
| `0006-mediar-rename.patch` | 改名 mediar、换成我们的标志（决策记录 #60） | 界面上的「FilmCraft」显示成 mediar：翻译表查字（`Language::tr`）的出口统一换，所以菜单、对话框、提示、各语言的译文一起改；提到 ArtCraft 团队的句子不换（品牌许可允许写「基于 ArtCraft 团队的 FilmCraft」）。窗口标题、关于里的标题、系统消息框、启动失败的提示、macOS 应用菜单用 `i18n::APP_NAME`。顶栏和首页、关于里的字标换成 mediar 的，程序图标（窗口、任务栏、Windows exe 的图标和版本信息、更新提示里的图）换成 `assets/mediar/` 的。去掉 ArtCraft 的 Discord 按钮和 Help 菜单、首页、关于里的 ArtCraft 社区链接和 FilmCraft 问题反馈，只留一个「FilmCraft 源代码（ArtCraft 团队）」；去掉「检查更新」、启动时也不查（它找的是官方 FilmCraft 的新版本，装上就把 mediar 换掉了）。新句子补了西班牙语和中文译文；标志文件是本仓库 `editor/brand/make_brand.py` 从 `editor/brand/mediar-mark.svg` 生成的（现在是临时标志），带说明文件和 `ATTRIBUTION.md` 的行。内置演示工程的名字改成「mediar – Demo Project」（引擎里写死的，不经翻译表）。程序名、`.fcproj`、设置目录、上游的 ArtCraft 标志文件（`docs/brand/`，不再编进程序）不动 |

改动都带 `mediar line:` 或 `mediar:` 注释。0001 约 130 行，分布在 6 个文件里，另外 `Cargo.lock` 新增了 wry 的依赖；0002 约 90 行（含测试），在引擎的 2 个文件里；0003 约 120 行（含测试），在 project、edit、engine、speech 4 个 crate 里；0004 约 30 行（含测试）加一张参考图，在 text、golden 2 个 crate 里；0005 约 120 行（含测试），在 text crate 的 2 个文件里；0006 改了 ui-egui 和 filmcraft 两个 crate 的 13 个文件、两张译文表，加上 `assets/mediar/` 的标志（约 320 KB）。六个补丁按顺序打在干净的 v0.20.1 上都能打上。

## Windows 上的结果（11-28，CI 运行 46166948752，`[ci:editor]`）

0001–0006 打在 v0.20.1 上编译 29 分钟通过；起改名后的编辑器 1.1 秒，`editor_shots.py` 全过：窗口标题「mediar」，
菜单里有「About mediar」、没有「FilmCraft」字样、没有 ArtCraft 的 Discord / 官网 / 应用页、没有「检查更新」；
首页是 mediar 字标 +「Based on FilmCraft by the ArtCraft team」+ 一个 FilmCraft 源代码链接；关于里标题、字标、说明都是 mediar；
默认布局右边没有空的 Agent 列。截图里还漏了一处：内置演示工程叫「FilmCraft – Demo Project」（引擎里写死的名字，不经翻译表），
之后在 0006 里改成「mediar – Demo Project」（引擎测试过了，没再上虚拟机编）。编好的 `filmcraft.exe`、`filmcraft-cli.exe`
在构件 `mediar-editor-windows` 里（存到 12-05）。

## 已知的不完美

- **上游测试**：11-28 在容器里跑了 ui-egui 的全部界面测试（`cargo test -p filmcraft-ui-egui --test it`）。0001 原来在默认布局右边加了一整列 Agent，有 11 个和默认布局有关的测试不过（混音器宽度、时间线、浮动面板、标尺菜单）；0001 搁置以后（决策记录 #59、#61）不再改默认布局，0001–0006 全打上是 797 个里 796 个过，剩下的 `program_monitor_plays_on_while_a_value_is_dragged` 是测播放时拖数值画面不卡的，全部测试一起跑、机器忙时偶尔不过，单独跑两次都过。库测试（`--lib`）358 个全过。桌面版程序本身（`-p filmcraft`）的测试在容器里编不了（缺 ALSA 开发文件），0006 改的启动失败提示的测试要在 Windows / Mac 上跑。
- **Linux**：webview 要 webkit2gtk，这里没做。

## 本机怎么打补丁

```bash
git clone --branch v0.20.1 https://github.com/storytold/filmcraft.git
```

```bash
cd filmcraft && for p in <mediar>/editor/patches/*.patch; do git apply "$p"; done
```

```bash
cargo build --release -p filmcraft -p filmcraft-cli
```

发给创作者的版本要和官方发布版一样接字体包 `storytold/craft-fonts`：编译时设 `CRAFT_FONTS_DIR=<字体包检出的绝对路径>` 和 `CRAFT_FONTS_REQUIRED=1`
（`crates/text/build.rs` 把清单里 22 个字体全编进程序，约 48 MB，都是 OFL-1.1）。不接的话，mediar 给中文层写的 `Noto Sans CJK SC` 找不到，
中文退回系统字体，没有中文系统字体的机器上画成方块（决策记录 #51）。负责人 11-28 同意全下（#54）：`python -I scripts/fetch_craft_fonts.py tools/craft-fonts` 按固定提交下载清单里的字体和许可文件、逐个核对 sha256（`--check` 只核对）；CI 的两个源码编译工作流按同一提交检出、编译前核对。

运行前设 `MEDIAR_AGENT_URL`，值是 harness web 版启动时打印的带令牌地址：

```bash
dsh --profile <名字> --no-open --port 18080
```
