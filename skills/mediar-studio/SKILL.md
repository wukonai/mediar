---
name: mediar-studio
description: 用 mediar 从口播稿和素材做一条新视频（9:16 竖屏或 16:9 横屏）：逐词导演按每句口播排画面、出片、审片、局部重渲、做封面、出发布包。创作者要求从头做片、给口播配画面、做封面或出发布包时先读这份。
---

# mediar 出片：逐词导演

> **用户自带素材**：创作者拖进了视频、录音、文案文件或素材文件夹时，先读技能 `mediar-footage-edit`，第一步调 `prepare_user_footage`。

## 零、红线

0. **先访谈再动手**：做新片子先 `interview(action="start", request=创作者的原话, …)`，一次一道题（三个具体选项 + 「其他：自己说」），开工前这一段确认了才规划；规划完、出片后、写完稿子都还要问（细则读技能 `mediar-interview`）。`plan_video` / `create_video` / `render_engine_a` / `render_engine_s` 没确认对应阶段时返回 `[interview_required]` 和该问的那道题：把题问创作者，不要绕过。
1. **不手画画面**：不用 `PIL / ImageDraw / ffmpeg drawtext` 拼静态卡片。默认通道走 `check_script` → `plan_video` → `create_video`（逐词导演出一个 `FE_12–FE_21` 场景的 `draft_spec`）；创作者点名要引擎 A / 引擎 S 时才走 `plan_video(engine="engine_a"|"engine_s")` → `configure_brand` → `render_engine_a` / `render_engine_s`。
2. **画面跟着口播走，不拿无关素材凑**：画面要的是和这句口播对得上的证据（官网截图、真实数据图、实物照片、录屏、口播视频本身）。缺证据时看 `plan_video` 返回的 `asset_requests` 去找创作者要，或用 `capture_web_evidence` 截官网，不要拿风景、空镜、讲座片段充数。AI 生成的示意图只画比喻、概念和道具（见第四节），不能顶替证据。
3. **先看节拍表再出片，出完看图验收**：`plan_video` 返回的 `beat_sheet` 要看一遍再出片；`create_video` / `render_engine_s` / `render_engine_a` / `review_video` 返回的审片总览图要看一遍再交付。
4. **品牌 Slogan 与 UI 配色先向创作者确认**：使用引擎 S 或引擎 A 写稿、编排或出片前，必须先调 `configure_brand(action="get")` 检查是否已确认创作者专属品牌档案；未确认时，必须先向创作者询问并确认「频道名 / 片尾 Slogan」、「要不要开场口播身份句（或纯内容模式）」以及「UI 配色主题（`obsidian_gold` / `cobalt_tech` / `crimson_press` / `emerald_quant` / `violet_studio` / `signal_orange`）或自定义品牌 HEX 主色」，经创作者本人确认后调 `configure_brand(action="set", ...)` 保存（一次确认长期复用）。绝不擅自套用固定配色或默认口号。

## 一、流程

> **选题和复盘**：创作者还没定讲什么、问「这个题能不能做」，或者发完片带着后台的数回来，先读技能 `mediar-growth`（`check_topic` 核选题卡、`publish_ledger` 记数、`review_performance` 复盘）。上期复盘定下来要改的那件事会出现在访谈的确认题里，这一期照着改。

0. **需求访谈（`interview`）**：开工前问清主题、平台、时长、观众、调性、画面、声音（说清了的、上次选过的不再问），确认后 `plan_video` 带上 `interview_id`，访谈定的东西自动带进去。稿子是你写的，写完用 `stage="script"` 问一遍。
1. **体检口播稿（`check_script`）**：去 AI 味、开头 15 秒（接不接得上标题、有没有数字或「你」、是不是念名单，见 `stats.opening.rows`）、中段钩子间隔、六平台合规。标题定了就把 `titles` 带上（选题库里定了卡的会自动用）。要改的先和创作者对一遍。
2. **规划（`plan_video`）**：
   - 传 `prompt`（创作者的原话，只用来选风格，不上屏）、`script`（口播稿原文）、`title`（要上屏的标题，不给就不上）、`media_inputs`（素材，见下表）。
   - 风格：创作者点名要某种风格时，先 `list_creator_presets_96(query=...)` 查到 `preset_id`，当 `creator_id` 传；没点名就让 `plan_video` 按素材形态和稿子自己选（结果里 `style_preset_96.why_selected` 写着为什么）。
   - 口播的时间：给 `words`（逐词时间）或 `srt`；都没有时本机用语音识别转写口播（要装「拆参考视频」扩展 research，文件不上传）。没装或转不了时 `warnings` 里写着原因和怎么装，时间按字数估；不想转写写 `media_inputs.transcribe=false`。
   - 没有口播稿、也转写不出来时返回 `needs_script=true`：向创作者要稿子，不要自己编内容。
3. **看节拍表、问「规划后」（`beat_sheet` + 结果里的 `interview`）**：规划结果里的 `interview` 是规划后这一段的题（缺的素材怎么补、品牌没配过时的主色 / 身份句 / 片尾、按不按这份规划出片），问完确认了才能出片。默认出的是 `draft_spec`（一个 `FE_12–FE_21` 场景，见第三节），交给 `create_video`；显式指定 `engine="engine_a"`（输出 `engine_a_spec.json`）或 `engine="engine_s"`（输出 `engine_s_spec.json`）才走老引擎。
   - 声音从哪来：`media_inputs` 里有录好的口播（`talking_head` / `voiceover`）就用原声，绝不换成 AI 配音；只有稿子、没有录音时，先按访谈里定的声音问清要不要配音、用哪个服务（`list_providers`），要的话在 `draft_spec` 上加 `tts`（服务配置）再 `create_video`，或先 `synthesize_voice` 出音频再当 `voiceover` 交给 `plan_video`；创作者自己录就等他录好再规划。
4. **出片（`create_video`；老引擎是 `configure_brand` → `render_engine_a` / `render_engine_s`）**：`create_video` 带上 `interview_id`，出 1080p MP4、混音母带、多轨 `.fcproj`、审片总览图和质检。老引擎：品牌在访谈「规划后」那一段问过就已经存好；没问过先调 `configure_brand(action="get")`；确认品牌配色与 Slogan 后，配合 `case_dir` 调 `render_engine_a` 或 `render_engine_s` 产出 1080p 双画幅 MP4、可编辑 `.fcproj`、全栈 QA 报告和审片总览图。
5. **验收和小改**：看审片总览图，再问结果里 `interview` 那道「这一版怎么样」；引擎 S 增量微调可复用已渲舞台（`reuse_stages=True`），需要重写文稿或换构图结构时调整规格后重渲。
6. **封面（`create_cover` / `check_cover`）**：8–12 字有冲突感的主标题，多比例出图，上线前 `check_cover`。
7. **发布包（`create_publish_pack`）**：3 个候选标题（第一个是主标题）、简介、5–8 个标签，生成工作区 `publish/` 下的「发布包.md」。先修完 `fails` 再重跑；`warns` 里写「以后台为准」的提醒创作者自己核对。只出文字，不登录、不上传、不代发。
8. **发了记一笔（`publish_ledger`）**：创作者说发了，`publish_ledger(action="log", …)` 记进账本，告诉他 24 小时、72 小时、7 天各读一次后台的数回来复盘（技能 `mediar-growth`）。

## 二、`media_inputs`

| 字段 | 是什么 |
|---|---|
| `talking_head` | 口播视频；人不在画面正中时写成 `{path, presenter_x: 脸在画面宽度的哪里（0–1）}` |
| `voiceover` | 单独录好的配音 |
| `evidence_images` | 证据图：路径，或 `{img, about: 这张图讲的是谁, title, domain, kind, crop}` |
| `evidence_urls` | 官网网址，出片时在本机截图 |
| `screen_recording` | 录屏 |
| `speaker_a_media` / `speaker_b_media` | 双人对谈的两路机位 |
| `compare_media_a` / `compare_media_b` | 两个产品对比；两边叫什么写 `compare_a_name` / `compare_b_name`（不写时从提示词「甲和乙」里读，读不出来画面不写标签、规划结果里提醒） |
| `archival_clips` / `broll_clips` | 和口播对得上的片段：路径，或 `{path, about: 这条拍的是什么（几个关键词）}`。生活流（跟练 / 手作 / 旅行纪录）按口播的句子换镜头，每个镜头用哪条素材就看 `about` 和这句话对不对得上；一句话里念到另一条素材的关键词（`about` 里两个字以上的词）就在这个词上换镜头，所以 `about` 要写口播里真会说出来的词；不写就轮着用，规划结果会提醒 `clips_undescribed`。素材比用到的那段短时，从头再放的接缝做叠化。素材和画幅比例不同（横屏素材放竖屏）时，镜头稳、动的东西集中在一处就按它取景，否则取正中；规格里写 `subject_framing: false` 一律取正中 |
| `words` / `srt` | 口播的逐词时间或字幕；不给时找声音文件旁边同名的 `.words.json` / `.srt` |
| `transcribe` | `false` 时不转写 |
| `illustrations` | 示意图：`generate_illustrations` 结果里的 `illustrations` 原样放进来（`{img, subject, at}`），念到 `at` 时出 |

素材只在本机量（比例、时长），文件不上传。

## 三、原语（`FE_12`–`FE_21`）

规划会按素材形态和稿子从下面选一种，按口播逐句往里填画面，不用你手挑（`FE_19` 不自动选，见那一行）：

- `FE_12_evidence_over_presenter`：横屏真人口播，证据图、数据卡、关键词按口播浮出，主讲缩成边上的小圆窗；
- `FE_13_vertical_shell_presenter`：竖屏口播，主讲铺满画面，大字卡压在画面下部，常驻标题和章节条；放证据时主讲缩成贴边的小圆窗（规格写 `shell_layout: "dock"` 是上面主讲、下面一条深色区放卡片的上下分区）；
- `FE_14_whiteboard_progressive`：知识白板 / 黑板，一步步写出来；
- `FE_15_meme_essay_stream`：纯配音、黑底大字硬切的锐评，证据盖章；
- `FE_16_cinema_letterbox_commentary`：宽银幕黑边的影视解说（要有实拍 / 影视片段素材）；
- `FE_17_screen_demo_zoom`：录屏多点放大、光标波纹、快捷键提示；
- `FE_18_product_spec_compare`：双品对比、跑分柱状图、参数面板（要给了 `compare_media_a` 和 `compare_media_b`）；
- `FE_19_tactics_telestrator`：赛事定格画线、战术板；规划不会自动选它，只有你在规格里写了 `tactics_config`（站位、跑位线）时才用；
- `FE_20_dual_speaker_podcast`：双机位 / 双声道对谈，说话的人高亮；
- `FE_21_cinematic_vlog_coach`：跟练清单和倒计时、竖排题签、旅行遥测（要有实拍素材）。

## 四、示意图（AI 生成，按张收费）

- **只画说法**：口播打比方（「就像一座护城河」）、讲抽象的概念、需要一个道具或氛围的地方可以放示意图。截图、数据图、表格、文件、新闻、标志、实物照片、真人一律不画（生成前云端会核对，越界的整批不生成、不花钱），这些要真材料。
- **从哪来**：`plan_video` 在口播打比方、附近又没有别的画面的句子建议一张（`asset_requests` 里 `kind=illustration`）；你也可以在 `cues` 里写 `{type: "illustration", at, subject}`。
- **先报价、创作者同意了才生成**：把那几条直接交给 `generate_illustrations(items=…)`。第一次调只报价，报 `[cost_confirm_required]`（几张、每张多少、从 mediar 钱包还是创作者自己的生图服务扣）：把这段原样告诉创作者，他同意了再调一次，`items` 不变、加 `accept_quote`（报价里给的编号，30 分钟内有效）。不替创作者同意；他不同意就不生成，那几句照常不放示意图。
- **生成以后**：结果里的 `illustrations` 原样放进 `media_inputs.illustrations`，口播稿和 `cues` 不变，再 `plan_video` 一次。同一段有证据或实拍时示意图让给真材料；生成的图不能放进 `evidence_images` 当证据。
- 图上不加任何标识；成片里有 AI 生成的画面，发布时由创作者自己在平台上声明。

## 五、配音、数字人和花费

- 配音、数字人不写死厂商和音色：先 `list_providers` 看现在用哪个（单次参数 → `MEDIAR_HOME/providers.json` → 宿主托管 → 本机直通），要存就 `configure_providers`。key 只向创作者要，不自己编。
- 调过付费服务（配音、数字人、示意图）的结果里有 `cost`：做完把 `cost.text` 如实告诉创作者；有 `cost.hint` 时问创作者这个服务的单价，写进 `configure_providers`，不自己编价格。报错说「已经调过付费服务」时也要告诉创作者这一步没做完但已经花了钱。

## 六、输出目录

- 不给 `out_dir` / `out_path` 时放进 mediar 工作区（`MEDIAR_WORKSPACE`，默认 `~/Mediar`）按种类分的新目录（`videos/`、`covers/`、`audio/`、`avatar/`、`media/`、`publish/`），不覆盖以前的作品；做完把结果里的路径告诉创作者。创作者指定了路径就按指定的传。
- 出的 `.fcproj` 在 mediarcut 里预览、接着改：`render_engine_a` / `render_engine_s` 的结果里 `editor_project` 就是要打开的工程（有 16:9 取 16:9，只有竖版取 9:16）。已经连着 mediarcut 桌面版时出完片自动打开，结果里 `opened_in_editor` 为 true；没连时 `editor_hint` 写着怎么开：调 `open_project(path=<editor_project>)`（没起桌面版会起它，并直接打开这个工程），或者出片时带 `open_in_editor=true`。出完片要让创作者看工程时照这个做，别只报一个 `.fcproj` 路径；`open_editor_note` 里有 `[editor_missing]` 就先问创作者要不要装编辑器（`mediar_runtime`）。改工程里的图层、关键帧和字幕轨时照技能 `mediar-workflow`。
