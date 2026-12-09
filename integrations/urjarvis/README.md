# mediar 接入贾维斯

mediar 和贾维斯「独立又融合」（决策记录 #47）：

- **独立**：剪辑能力是一个独立的 MCP 服务 `scripts/mediar_mcp.py`，方法论写在 `skills/*/SKILL.md`。这两样都不引用贾维斯的任何代码，Claude Code 等别的 agent 也能直接用。
- **融合**：贾维斯里只装一个接入包。包里是配置，加一个界面模块（决策记录 #62）：
  - 一行 `@deepseek-ai/dsh-mcp-client`，接 `mediar-mcp`；
  - 一行 `@deepseek-ai/dsh-skill-filesystem`，加 mediar 的技能目录。它是一个单独的 provider，不动贾维斯自带的那一行。
- 界面模块 `client/client.js`：在对话里给 mediar 的每个工具画卡片（改了哪条、改前 → 改后、编辑器渲染的改前 / 改后两帧、这一步的质检提醒，点「详情」看完整结果）。两帧是 mediar-mcp 改完截的（`--no-frames` 不截），经贾维斯网页端的 `/api/file?path=` 显示，不发给模型；贾维斯的文件权限不让读记录目录时只显示路径。
- 右栏「mediar 剪辑」：工程、最近一帧、质检条数、改过的步骤、按角色分组的时间线。卡片上点「在右栏看剪辑视图」，或右栏「+」里选。数据是 mediar-mcp 每次调完工具写的 `<记录目录>/state.json`，右栏每 2 秒读一次（开发版接入包把位置填进 `client.js`，记录目录换了要重新生成；可分发版由贾维斯在装的机器上算出来，见下面「可分发版」）。它是贾维斯的网页端模块格式，只用页面给的 react，不用构建；插件装上，打开的页面就有，不用重编贾维斯。不要卡片就 `make_bundle.py --no-ui`。
- 右栏「mediar 工具」（S-9）：「做封面」填主标题、副标题、风格、眉标，「查稿子」贴稿子；按钮往对话里替你发一句（「做一套封面：主标题「…」……」「查一下这段稿子……」），由 agent 去调工具，和自己打字一样走收费校验、记录和卡片。下面显示最近一次的封面和查出的问题（mediar-mcp 写在 `<记录目录>/studio.json`，稿子只存前 40 个字）。`create_cover`、`check_script` 的卡片上点按钮也打开这一页。
- 独立版接入包（`--hub` + `--mode standalone`）的设置里还有「配音和数字人」：用哪家、音色 / 形象、key 填没填（不显示 key）。「修改」打开这台电脑上的一次性网页（127.0.0.1，10 分钟，保存一次就关），key 在那里填、只写进 `MEDIAR_HOME/providers.json`，不经对话、不经贾维斯的设置。形态 3 的设置页归贾维斯，同一页在终端里用 `mediar setup providers` 打开。
- 接入包只用 npm 上公开的底座插件，不引用 `@urjarvis/*`。贾维斯自己的品牌、账号、网关怎么改都碰不到 mediar。
- 贾维斯升级底座时，`mediar-urjarvis-e2e.yml` 会把接入包装进新版贾维斯，跑一遍不用 key 的端到端测试，不兼容的话提前报警。

## 装进贾维斯桌面版（负责人的 Windows 电脑）

一步一步的生成与安装说明见下文；快速环境检查说明见仓库根目录 `README.md`。
用改名版编辑器时第 1 步加 `--editor <放 filmcraft.exe 和 filmcraft-cli.exe 的目录>`。

1. 生成接入包。按本机路径写好 Python、`mediar_mcp.py`、技能目录；生成的目录不进 git：

```powershell
py -3.12 -X utf8 -I integrations/urjarvis/make_bundle.py
```

2. 打开贾维斯桌面版，进插件页，选「从本地目录安装」，选中 `integrations/urjarvis/build/urjarvis-mediar`。装好后它会自动启用。
3. 在贾维斯里说「打开 D:\…\seg01.fcproj」，或者先在 FilmCraft 里自己打开工程，然后说「第一句字幕改成……」。
   - 第一次用到剪辑工具时，`mediar-mcp` 会把 FilmCraft 桌面版带起来：随机端口、随机令牌，令牌不落盘。
   - 贾维斯和 FilmCraft 两个窗口并排，你在 FilmCraft 里能当场看到改动，也能直接手改、按 Ctrl+Z。

mediar 的代码以后更新，不用重装：接入包里的路径指向这个仓库本身。仓库挪了位置，重跑第 1 步再装一次就行。

## 要校验订阅：连 mediar 账号

生成时加 `--hub <Hub 地址>`，接入包就按 mediar 账号的订阅放行收费工具（出片、改片、封面、配音、数字人、整理素材），
别的工具照常免费。不加就是开发模式，全部放行。

```powershell
py -3.12 -X utf8 -I integrations/urjarvis/make_bundle.py --hub https://hub.example.com
```

没连账号时，第一次调收费工具会被拒，agent 接着调 `mediar_account` 连接：对话里出现一张「mediar 账号」卡片，上面是验证码和「在浏览器里打开」按钮。
在浏览器里登录或注册、核对验证码、点确认，回到对话就能用。只连一次：会话存在 `~/.mediar/auth/`，和命令行 `mediar auth login` 是同一份。
连上了但没订阅，卡片上是「打开账号中心开通」。开发文档 J-1。

设置里还有一页「mediar 账号」（左边导航里带 mediar 图标）：连没连、账号、套餐、不联网能用到几时、钱包余额（登录着时 mediar-mcp 后台半分钟查一次 Hub）、正在等确认的验证码、上一次被拒时的话，和「打开账号中心」按钮（网页上自己登录，可以开通、续费、看订单、退出某一台电脑）。数据是 mediar-mcp 启动时、每次 `mediar_account` 和收费工具检查后写的 `<记录目录>/account.json`，不含令牌和一次性链接，设置页每 3 秒读一次。连接和断开在对话里说：设置页不经模型，也不碰登录凭据。开发文档 S-4。带 `--hub` 的独立版接入包（`--mode standalone`，形态 1 的壳用）另外占侧边栏最下面的账号按钮（贾维斯的 `settings.launcher`）：账号名 + 可用余额，点了打开这一页；形态 3 里那个按钮是贾维斯账号的，接入包不占（S-8）。

`--studio-only` 只带从 0 出片的工具、不连编辑器。

## 可分发版：拷到别的机器直接装（开发文档 J-2）

上面生成的都是**开发版**：里面写的是这台机器上的 Python、仓库、记录目录，只能在这台机器上用。要发给别人（以后上插件市场）的用 `--dist`：

```bash
python3 -X utf8 -I integrations/urjarvis/make_bundle.py --dist --hub https://hub.example.com --out <目录>
```

- 包里没有一个本机路径。`cordis.patch.yml` 里的命令、`--log-dir`、环境变量、技能目录都是 `!!js` 表达式，贾维斯读配置时在装的那台机器上算：
  先找 `MEDIAR_HOME`（默认 `~/.mediar`）`/runtime/core/current.json` 记的 core 版本，用那个版本目录里的 `bin/mediar`（Windows 是 `mediar.cmd`）和它旁边的 `skills/`；
  没装就找 `PATH` 里的 `mediar`。按需目录里装了 Python（R-3）时设 `MEDIAR_PYTHON`。登录状态、记录目录都在同一个 `MEDIAR_HOME` 下。
- 命令写的是找到的绝对路径，不是光秃秃的 `mediar`：macOS 上从访达打开的贾维斯拿不到终端里的 `PATH`。
- 界面模块要的状态文件位置经贾维斯的同步配置给网页端：Host 一半 `index.js` 声明 `statePath`、`runtime` 两项（`.volatile()`），
  用的是贾维斯自己那份 Schemastery（可选的 `peerDependencies`）。贾维斯老版本没有同步配置时，界面模块读不到位置，只是右栏和设置页空着，对话照常。
- 这台机器没装运行时：贾维斯照样起，mediar 的工具不在，右栏「mediar 剪辑」写「需要安装 mediar 运行时」（清单里各组件有了大小以后带上「约 × MB」）。
  安装按钮等 R-8 有了安装包、C-3 有了 `mediar runtime install` 再加。
- 一定要给 `--hub`：`mediar mcp` 总是校验订阅。`--project`、`--log-dir`、`--editor` 这些写本机路径的选项只给开发版，和 `--dist` 一起用会报错。

## 装进别的贾维斯 profile

```bash
python3 -X utf8 -I integrations/urjarvis/make_bundle.py --out /tmp/urjarvis-mediar
```

```bash
<贾维斯命令行> plugin --profile <名字> add /tmp/urjarvis-mediar
```

`<贾维斯命令行>` 是贾维斯底座的命令行（npm 版装好后程序名叫 `dsh`，源码检出里是 `node <贾维斯>/apps/cli/lib/bin.js`）。也可以一步做完：`bin/mediar mcp install --client urjarvis --profile <名字> --urjarvis-cmd "<贾维斯命令行>"`。

`desktop` 这个 profile 归贾维斯桌面版管，npm 版命令行管不了它。桌面版要从它自己的插件页装。

## 不用贾维斯，直接接 Claude Code、Cursor、Codex

形态 2（MCP 订阅版）用 `mediar mcp install`（开发文档 C-4），它把配置写进那个客户端的配置文件，先备份原文件：

```bash
bin/mediar mcp install --client claude-code
```

`--client` 还可以是 `cursor`、`codex`、`urjarvis`（贾维斯，要 `--profile <名字>`）；`--print` 只打印要加的那段；要连编辑器桌面版加 `-- --launch auto`；删掉用 `mediar mcp uninstall --client <名>`。

开发时也可以直接起 `mediar_mcp.py`（不校验订阅）：

```bash
claude mcp add mediar -- python -X utf8 -I scripts/mediar_mcp.py --launch auto
```

技能文件放进 `.claude/skills/`（复制或软链 `skills/` 下的四个目录）。

## 测试

不用真 key 的端到端测试：

- 公开版贾维斯底座；
- 这个接入包，用贾维斯命令行的 `plugin add` 安装，和插件页走同一个安装器；
- 脚本化的模拟模型 `scripts/ci/mock_llm.py`；
- FilmCraft 命令行。

```bash
python3 -X utf8 -I scripts/ci/urjarvis_e2e.py --urjarvis-cmd "<贾维斯命令行>" --project work/cp1/view_a.fcproj --out /tmp/e2e
```

它核对这几项：
- 模型收到了 15 个 `mcp__mediar__*` 工具；
- 提示词里有 mediar 的说明（MCP instructions）和 4 份技能；
- 工具调用能把工程真的改掉；
- 最终回答对得上。

连账号的端到端测试（本机起 Hub，有订阅、没订阅两个账号各走一遍；不要 FilmCraft）：

```bash
python3 -X utf8 -I scripts/ci/jarvis_account_e2e.py --urjarvis-cmd "<贾维斯命令行>" --out /tmp/acct
```

它核对：没连账号时收费工具报 `[login_required]`；`mediar_account connect` 给出 Hub 的确认网址和验证码，确认页上写着「贾维斯里的 mediar」；
确认后放行，没订阅的报 `[no_active_entitlement]` 并带账号中心网址；卡片（`scripts/ci/client_card_check.cjs` 不开浏览器画一遍）上有按钮和验证码；
会话令牌不出现在模型请求、工具记录和贾维斯的目录里。
没订阅的账号接着走账号中心：`account_center` 给一次性免登录链接，有 Playwright 时用真浏览器开通并截图，开通后不用重连就放行。

可分发版：

```bash
python3 -X utf8 -I scripts/ci/test_dist_bundle.py
python3 -X utf8 -I scripts/ci/jarvis_account_e2e.py --dist --urjarvis-cmd "<贾维斯命令行>" --out /tmp/acct-dist
python3 -X utf8 -I scripts/ci/dist_bundle_web.py --urjarvis-cmd "<贾维斯命令行>" --node node --out /tmp/dist-web
```

- `test_dist_bundle.py`（离线，只要 Node）：包里没有本机路径；把 `cordis.patch.yml` 里每个表达式拿出来用 Node 算，没装运行时、装了 core、只有 `PATH` 里有 mediar、`current.json` 的版本号想跳出目录四种机器都算对。
- `jarvis_account_e2e.py --dist`：`MEDIAR_HOME` 里先摆好运行时（`scripts/ci/fake_runtime.py`：core 的副本加 `current.json`，Windows 上再把 Python 接成按需目录里的组件），接入包生成后挪到别的目录再装，`PATH` 里没有仓库的 `bin/`；上面的连账号流程照走一遍，另外核对贾维斯起的 `mediar.py` 是运行时里那份（Linux 上看 `/proc`）、记录写在 `MEDIAR_HOME/logs`、模型看到 mediar 的技能。
- `dist_bundle_web.py`（要 Playwright）：网页界面里，没装运行时时右栏写「需要安装 mediar 运行时」；装了时右栏读的是贾维斯在这台机器上算出来的 `MEDIAR_HOME/logs/state.json`，画出运行时里的 mediar 写的状态。

收费工具被拒时的报错是「`[码] 对创作者说的话 下一步：给 agent 的操作`」（`studio/auth/gate.py`），码有 `login_required`、`no_active_entitlement`、`lease_expired`、`hub_unreachable` 四种；卡片上只显示对创作者说的话。每种情况的原文在 `scripts/ci/expected/gate_messages.txt`，改话术后跑 `python3 -X utf8 -I scripts/ci/test_gate_messages.py --update`。

三种形态同一句话的端到端（开发文档 T-4，要官方 Linux 版 FilmCraft 命令行）：「数字卡改成 9600亿，再出一张封面」在形态 2（`mediar mcp`）和形态 3（贾维斯 + 接入包）里用同一份剧本各走一遍被拒、连接、开通：

```bash
python3 -X utf8 -I scripts/ci/three_forms_e2e.py --urjarvis-cmd "<贾维斯命令行>" --out /tmp/three-forms
```
