# shell：mediar 独立版（形态 1）的壳

形态 1 = 贾维斯的界面 + mediar 品牌 + mediar 接入包，装成贾维斯的一个 profile `mediar`。和形态 3（贾维斯里装 mediar 插件）是同一个 agent、同一套 mediar 工具和卡片，只是外面换成 mediar 的样子、收费按独立版的套餐。

## 怎么装

要 Node 24.9+、贾维斯（urjarvis 固定提交里的 `apps/cli/lib/bin.js`）和贾维斯 bundle（同一个检出里的 `packages/jarvis/bundle`）。

```bash
python3 -X utf8 -I shell/make_shell.py profile --urjarvis-cmd "node <urjarvis>/apps/cli/lib/bin.js" --jarvis-bundle <urjarvis>/packages/jarvis/bundle
```

```bash
node <urjarvis>/apps/cli/lib/bin.js --profile mediar
```

或者用 mediar 的命令行起（开发文档 C-8，找不到 profile 时说怎么装；`--` 后面的参数给贾维斯网页版，比如 `--no-open`）：

```bash
bin/mediar app --urjarvis-cmd "node <urjarvis>/apps/cli/lib/bin.js"
```

- 加 `--hub <Hub 地址>`：对话模型走这个 Hub、扣 Hub 钱包，收费工具要 mediar 账号和独立版订阅（接入包带 `--mode standalone --enforce-auth`），两边用同一个登录；不加就全放行，模型在「设置 → 模型」里自带 key。
- `--default-model <Hub 模型 ID>`：给了 `--hub` 时新对话默认用哪个模型（不给是 `deepseek-chat`；读到 Hub 的目录以后换成目录里的默认模型）。
- 加 `--project <工程> [--save-to <另存>]`：用无头编辑器打开这个工程；不加就是第一次要用时起 mediar 编辑器桌面版（`--launch auto`）。
- `--studio-only`：只要从 0 出片的 Studio 工具。
- 装的顺序：贾维斯的 web 模板 → 贾维斯 bundle（`link:`，只读）→ 壳接入包 `@mediar/urjarvis-mediar-shell` → mediar 接入包。只生成壳接入包：`make_shell.py build --out <目录>`。

## 壳接入包做什么

- **品牌**（`brand/brand.js`，贾维斯的网页端模块）：关掉贾维斯的品牌插件，占同样的插槽（侧边栏和首页的标志、侧边栏的名字），用 `locale.transformText` 把界面文字里的产品名（贾维斯、URJARVIS、DeepSeek Harness、Harness、源码版的「DSH 本地构建」）换成 mediar，首页标语换成 mediar，第一次打开的「预览版说明」换成 mediar 自己的话（中英两种）。标志在生成时从 `editor/brand/mediar-mark.svg` 填进来，和编辑器同一个来源。
- **账号和模型**：贾维斯的账号插件登录的是贾维斯网关，mediar 的账号在 Hub（#71），所以关掉贾维斯的账号和模型路由，放开贾维斯的「设置 → 模型」。
  - 给了 `--hub`：壳带上 mediar 的模型路由 `llm-mediar`（`llm/llm.js`，接入包的 `./llm` 出口）。对话发到 Hub 的 `/v1/messages`（流式，Hub 按上限预扣、按上游报的用量扣钱包），模型目录读 Hub 的 `/v1/catalog/models`，名字后面标价钱。登录状态读三种形态共用的 `MEDIAR_HOME/auth/session.json`；没登录就说话时，插件在后台起 `mediar auth login --mode standalone --client-name "mediar 独立版"`，报错里给浏览器确认的网址和验证码（也写在 `auth/pending.json`，设置页「mediar 账号」里看得到），确认完再说一遍就行。钱包不够时报错让创作者去账号中心充值或开通。侧边栏最下面是 mediar 的账号按钮（账号名 + 钱包的可用余额，mediar-mcp 后台半分钟查一次 Hub，点了打开设置里的「mediar 账号」，那一页也有余额，S-8）；网页界面遇到余额不够、没登录这两种码时会换成贾维斯自己的话，`brand.js` 再把它换回 mediar 的说法；第一次打开的说明写「直接说话、登录 mediar 账号」，不提填 key。`llm.js` 按包名引用贾维斯的 `dsh-llm`、`dsh-llm-deepseek`、`schemastery`，壳的 `package.json` 把它们写成 peerDependencies：壳是 `link:` 装的，贾维斯按 profile 里的那一份解析链接插件声明的 peer（贾维斯的 `llm-urjarvis` 也这样），所以生成的壳里没有本机路径，网页版、桌面壳用同一份。
  - 不给 `--hub`：创作者填 DeepSeek 的 key 或加一个自己的模型服务，新对话默认 DeepSeek。mediar 账号和订阅在对话里连（`mediar_account`），和形态 3 一样。
  - 给了 `--hub` 时还有首次启动引导（S-6）：空白对话开着时 mediar 的接入包一步一步弹「欢迎 → 登录 mediar 账号 → 看看这台电脑缺什么（编辑器能一键装，带进度条）→ 成片放在哪（顺带开成贾维斯的工作区）→ 做一条样片」，欢迎那一步顶替贾维斯的「预览版说明」，每步都能跳过，设置里「mediar 账号」最下面能重新走一遍。要这台电脑做的事由接入包的 Host 一半起 `mediar setup`（`studio/setup.py`），进度在记录目录的 `setup*.json`。设置里还有「配音和数字人」（S-9）：「修改」同样经 Host 一半起 `mediar setup providers`，在 127.0.0.1 开一个一次性网页填服务和 key（只写进 `providers.json`）。
- **关掉剪视频用不上的**：贾维斯的 Office 引擎（GenOffice）和浏览器工具。联网搜索在贾维斯 bundle 里本来就关着，没动。

## 桌面版（S-5，第一刀）

形态 1 的桌面版是贾维斯的 Electron 桌面壳（urjarvis 的 `apps/desktop`）打上 mediar 的品牌补丁，不改 urjarvis 检出（开发文档 S-5，决策记录 #99）。

```bash
python3 -X utf8 -I shell/make_desktop.py prepare --urjarvis <urjarvis 检出> --out <目录> --node <Node 24>
```

- 检出要在固定提交 `bb116d33`、装过依赖（`pnpm install`）、构建过（`apps/desktop/lib`、`apps/desktop-host/lib`、`apps/cli/lib`，见 `scripts/ci/jarvis_desktop/README.md`）；生成图标要 Playwright 和 Pillow。
- `--out` 里是一棵覆盖树：别的都是指回检出的符号链接，`apps/desktop` 和根目录 `scripts/` 是复制的；补丁 `patches/*.patch` 打在副本上（只许改 `apps/desktop/`），图标从 `editor/brand/mediar-mark.svg` 生成进 `apps/desktop/resources/`，再只重编 `apps/desktop/lib`。约 11 秒。
- `JARVIS_BRAND=mediar` 起这份副本就是 mediar：产品名、应用 ID `cn.mediar.app`、`mediar://`、数据目录 `~/.mediar-app`（和贾维斯的 `~/.urjarvis-agent` 分开）、Windows 上贾维斯命令的登记名 `mediarApp`。
- mediar 的壳接入包（`make_shell.py build`）和 mediar 接入包（`integrations/urjarvis/make_bundle.py`）不编进桌面壳，在它自己的插件页装（桌面版的 profile 只许桌面版自己改，贾维斯命令行装不进去）。
- 打安装包（`package:win:x64`、`package:mac`）还没做：要 CI 能检出 urjarvis，或在负责人机器上打，和 R-8 一起。负责人 12-03 定先不打包（决策记录 #125）。公司名先写 mediar；自动更新关着（`patches/0002-mediar-no-auto-update.patch`：品牌的更新地址留空，打包时不写更新源）。`patches/0003-mediar-video-picker.patch` 给拆参考视频加系统的选视频窗口（页面上的 `__MEDIAR_VIDEO_PICKER__`，决策记录 #133）。

容器里起来看：`scripts/ci/mediar_desktop.py --out <目录> --node <Node 24>`（Xvfb + 开发启动，中文界面；pnpm 缓存热的时候约 1 分钟，第一次装插件要几分钟）：搭树 → 品牌单元测试 → 起桌面版 → 插件页装壳和 mediar 接入包 → 界面上没有别家的产品名、侧边栏是 mediar、设置里有「mediar 账号」→ 关掉以后检出没多一个文件。启动脚本是 `scripts/ci/mediar_desktop/launch.mts`，操作页面的是同目录 `drive.cjs`。

## 测试

- `scripts/ci/shell_web_onboarding.py --urjarvis-cmd <…> --jarvis-bundle <…> --out <目录>`：网页版的首次启动引导走一遍（S-6，Playwright，本机 Hub + 模拟模型 + 本机镜像装编辑器），再从设置里重新走、点「以后再说」；最后在设置「配音和数字人」里经一次性网页存一个假 key（核对它只在 `providers.json`），在右栏「mediar 工具」按「让 mediar 做封面」（S-9）。加 `--desktop-tree <make_desktop.py 搭的覆盖树>` 在桌面壳里走同样的步骤（起法同 `mediar_desktop.py`，从插件页装壳和独立版接入包，多核对数据目录和检出没多文件；约 3 分钟）。要 urjarvis 检出，只在本机或容器跑；`mediar setup` 本身的离线测试是 `scripts/ci/test_setup.py`、Host 一半是 `node scripts/ci/test_setup_host.mjs`，右栏页签和「配音和数字人」是 `scripts/ci/test_tools_ui.py`（CI `[ci:core]`）。
- `python3 -X utf8 -I scripts/ci/test_shell_brand.py`：离线，生成接入包，核对补丁的行、标志 SVG 合法、在 Node 里逐条核对换字规则。CI `mediar-urjarvis-e2e.yml`（`[ci:urjarvis]`）。
- `scripts/ci/jarvis_web_demo.py --jarvis-bundle <…> --shell`：网页版真跑一遍：界面上没有贾维斯 / URJARVIS / DeepSeek Harness，页面标题是 mediar，标志真的画出来了，设置里有「模型」，对话里改字、卡片照常。要 urjarvis 检出，只在本机或容器跑。
- `scripts/ci/three_forms_e2e.py --jarvis-bundle <…>`：形态 1 和形态 2、3 同一句话、同一份剧本：没连账号被拒 → 连接 → 没订阅被拒 → 账号中心开通独立版 → 放行；三种形态调工具的顺序一样。
- `scripts/ci/shell_hub_e2e.py --urjarvis-cmd "<Node 24> <贾维斯>/apps/cli/lib/bin.js" --jarvis-bundle <…> --out <目录>`：形态 1 的对话模型走 Hub：没登录说话 → 报错里有确认网址和验证码 → 浏览器确认 → 钱包空被 Hub 拒 → 开通独立版月付 → 经 Hub 流式对话改片、出封面，收费工具放行，钱包按用量扣、后台流水看得到。还核对设置页状态里有钱包余额。上游默认是脚本化的模拟模型（约 1 分钟）；加 `--upstream <网关地址> --upstream-model <上游模型ID>` 换成真实上游网关（设 `HUB_UPSTREAM_GATEWAY_KEY`）。要 urjarvis 检出，只在本机或容器跑。

- `scripts/ci/shell_web_account.py --urjarvis-cmd "<Node 24> <贾维斯>/apps/cli/lib/bin.js" --jarvis-bundle <…> --node <Node 24> --out <目录>`：网页版（Playwright）里看左下角的账号按钮：钱包空时 ¥0.00、说话报的是 mediar 的「余额不够」→ 开通后不刷新页面变成 ¥20.00 → 说一句话余额自己变少、和 Hub 钱包一样 → 点按钮打开设置页，套餐和余额都在。模拟上游，约 2 分钟，截图在输出目录。加 `--desktop-tree <覆盖树>` 在桌面壳里走（同 `shell_web_onboarding.py`；桌面壳的「添加工作区」是系统窗口，这时在首页用贾维斯的默认工作区说话，测试放一个假的 `xdg-user-dir`）。要 urjarvis 检出和 Playwright，只在本机或容器跑。

## 没做的

- 正式标志（现在是临时标志，S-2 等负责人）；关于页。
- 桌面版的安装包、两个接入包预装进桌面壳（S-5 剩下的，和 R-8 一起）；网页客户端里的启动字标要打包时重编客户端。
- 打包成一个 profile 包（`dsh.profile.bundles`）：要贾维斯 bundle 的 tarball，和安装器一起做（R-8 `app`）。现在用贾维斯的 `plugin add` 一步步装。
