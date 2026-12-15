---
name: mediar-10m-playbooks
description: 规划新视频、定风格、对标某种头部口播的做法或拆解参考视频时的工具路由。
---

# 风格预设与拆参考视频

行业节奏、字幕位置、中段钩子、响度和调色这些参数都由 mediar 服务端按蒸馏的真片自动配，不用在提示词里手填经验数字，按下面的流程调工具。

## 一、有参考视频：先拆解，再规划

1. 调 `dissect_reference_video(video_path=...)` 拆参考片（不给 `out_dir` 时放进 mediar 工作区的 `research/`，不往参考视频旁边写；实际路径看返回的 `out_dir`）。
2. 返回的 `blueprint` 是反推的生产参数（最接近的垂类打法、调色、字幕风格、节奏、目标响度），说给创作者听，作为这一条的方向参考；出片照常走 `plan_video`（见技能 `mediar-studio`），不用把这些参数手抄进规格。
3. 缺依赖时：
   - `[research_deps_missing]`：拆参考视频要先装「拆参考视频」扩展（报错里写着大小和来源，约 550 MB：Python 依赖和语音识别模型）。先把大小和来源告诉创作者，同意了再调 `mediar_runtime(action="install", component="research")` 和 `mediar_runtime(action="wait")`，装完重做。装了以后 `plan_video` 也能用它转写口播。
   - `[vc_runtime_missing]`（Windows 缺微软 VC++ 运行库）或 `[ffmpeg_missing]`：把报错原文告诉创作者，等创作者自己装好再继续，不要替创作者下载安装。
   - 创作者不装、或不拆参考片，直接进第二步。

## 二、没有参考视频：规划 → 出片

1. 想先看有哪些方向时调 `list_creator_playbooks`（垂类打法）或 `list_creator_presets_96`（96 套风格预设，可按垂类、平台、关键词筛）。创作者点名要某种风格时，把查到的 `preset_id` 当 `plan_video` 的 `creator_id`。
2. 先按技能 `mediar-interview` 访谈（选了哪套风格也是一道题），再调 `plan_video(prompt, script, media_inputs, …, interview_id=…)`：长片会按中段钩子的间隔排转折。看完 `beat_sheet` 再把 `draft_spec` 交给 `create_video`。
3. 小改用 `rerender_scene`；大改（换稿子、换素材、换风格）重新 `plan_video`。
