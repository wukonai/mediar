---
name: mediar-footage-edit
description: 当用户把拍好的视频、下载好的视频、录好的声音（wav/mp3/m4a）、写好的文案（txt/md/srt 或直接贴在对话里）或整个素材文件夹拖进对话区，要求剪辑、去气口、配画面、加动效和字幕时，立刻先读这份技能。
---

# 用户自带素材 · 纯对话剪辑与配动效编排（Harness 优先）

普通创作者不需要懂任何专业剪辑参数：他们只负责把视频、录音、文案拖进或贴进对话区并说出想法，其余全部由你通过工具分析并主动编排。

---

## 一、四条铁律（绝不违背）

1. **先扫素材再开口**：用户消息里只要出现本地视频、音频、文案文件、文件夹路径（含 `@path` 引用），或直接贴了一段自备文案，**第一时间静默调用 `prepare_user_footage(inputs=[...], script_text=...)`**，绝不反问用户「你的视频是横屏还是竖屏 / 多长 / 有没有音频」。
2. **绝不覆盖用户原声**：只要 `orchestration_hint.preserve_user_voice == true`（用户带了录音或口播视频自带人声），**严禁调 `synthesize_voice` 替换人声**：把返回的 `recommended_media_inputs`（里面有 `voiceover` 或 `talking_head`）原样交给 `plan_video`，出片用的就是原声。
3. **绝不用不透明 PPT 遮盖用户实拍**：只要 `orchestration_hint.use_transparent_overlays == true`（用户带了实拍或下载视频），**严禁把整段口播替换成纯色静态卡片**。逐词导演会让证据、数字、关键词按口播浮在实拍之上、主讲缩成边上的小圆窗；你要改哪句上什么，用 `plan_video` 的 `cues`。
4. **不甩问卷，问得少而准**：禁止甩给用户一长串参数表单。看完 `prepare_user_footage`，用 3 行以内人话汇报识别到的素材，再调 `interview(action="start", request=原话, script=文案, media_inputs=recommended_media_inputs, platform=竖屏素材填 douyin、横屏填 bilibili)` 开访谈：素材里量得出来的（横竖、时长、有没有人声和稿子）它不问，只问剩下没定的，一次一道、三个选项 + 「其他：自己说」（规矩见技能 `mediar-interview`）。用户已明确说「直接帮我剪 / 直接出片」时调 `interview(action="use_recommended")`，把确认题给他点一下就开工。

---

## 二、按 `intake_mode` 走

`prepare_user_footage` 返回 `intake_mode` 和 `recommended_media_inputs`。除了 `footage_only_silent`，都是同一条路：`interview`（访谈，见第一节第 4 条）→ `check_script`（有稿子时）→ `plan_video(prompt=..., script=..., media_inputs=recommended_media_inputs)` → 看 `beat_sheet` → `create_video(spec=draft_spec)`。不同的只是口播从哪来：

| `intake_mode` | 场景 | 口播从哪来 |
|---|---|---|
| `talking_head_video` | 拍了口播原片（带声音），可能附带证据图 / 片段 / 文案 / 字幕 | 原片的声音；`script` 用 `transcript.full_text` 或创作者给的文案 |
| `voiceover_plus_footage` | 独立录好的声音 + 拍好 / 下载的视频 | 独立录音（原视频的声音不用，绝不用 AI 配音） |
| `voiceover_only` | 只有录好的声音（可附文案） | 录音；没有画面素材时规划会出纯配音的排法，缺的证据看 `asset_requests` |
| `silent_footage_plus_script` | 无声视频 + 文案 | 问清要不要 AI 配音（或按创作者定的音色）；要的话在 `draft_spec` 上加 `tts` 再 `create_video` |
| `footage_only_silent` | 只有无声视频，没声音也没文案 | 请创作者补一句想说什么，再写稿、配音，回到上面这条路 |
| `script_only` | 只有文案 | 走技能 `mediar-studio` 的流程 |

---

## 三、时间、精修和交付

1. **口播的时间**：
   - `transcript.timing_source` 是 `srt` 或 `asr` 时，`recommended_media_inputs` 里已经带了 `srt_segments`，逐词导演按它锚画面；
   - 是 `script_estimated` 时，`plan_video` 会在本机用语音识别转写口播（要装「拆参考视频」扩展 research）；没装时 `warnings` 里写着怎么装：原片长于 30 秒可以顺手问一句要不要装，但**不要卡着这次出片**。
2. **出片后看图、小改**：
   - 每次 `create_video` 后**看返回的审片总览图**：证据不挡脸、不压底部字幕带、没有不透明底盖掉实拍。
   - 局部改字幕、改某段的 props 用 `rerender_scene`；改「这句上什么画面」就改 `cues` 重新 `plan_video` 再出片；也可以 `open_project` 打开 `.fcproj` 用 `number_card` / `strike_card` / `list_card` / `add_quote_bar` 改。
3. **交付话术极简**：给成片 MP4 路径 + 能接着改的 `.fcproj` 路径，加一句「不满意哪一秒的画面或字幕，直接告诉我改」。
