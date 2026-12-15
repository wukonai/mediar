---
name: mediar-workflow
description: 用 mediar 剪辑工具（timeline_overview、set_text、retime、split_caption、set_number、number_card、list_card、add_quote_bar、undo 等）修改已有 FilmCraft / mediar 编辑器原生工程时的工作顺序、撤销、存盘与运维规范。
---

# 用 mediar 改片的工作顺序

> **路由提示**：若创作者要**从 0 制作一条新视频**、换整体风格或做高定多引擎成片，请先读 `mediar-studio`。本技能用于**修改已经打开的 mediar 编辑器 / FilmCraft 原生工程**。
> 跟创作者沟通时，窗口标题为「mediar」就叫「mediar 编辑器」，官方版窗口为「FilmCraft」就叫「FilmCraft」。

## 一、每次改片的标准四步

1. **先定位，不让用户报 ID**
   - 创作者说「这条」「这里」「这个」时，先调 `editor_context` 获取当前选中项、播放头时刻与画面元素。
   - 按文字找用 `find_elements`；首次接手工程先调 `timeline_overview` 看全貌；查单元素详细样式/动画/转场用 `inspect_element`。
   - 按口播词找时刻用 `locate_words`（若返回按字幕估算的结果，回话说明是估的；手上有逐字时间先 `import_word_timing`）。
   - 确认某时刻画面构图或遮挡用 `preview_frame`（`return_image=true` 可直接看图）。
   - **要求有两种以上理解时先问**（「这里太乱了」「节奏不对」）：调 `interview(action="ask", question=…, options=[三个具体改法])` 让创作者挑（第四个「其他：自己说」mediar 自动加），挑完再动手；规矩见技能 `mediar-interview`。
2. **选对工具动手改**
   - **改字 / 重点 / 数字 / 全片替换**：`set_text`（局部换词给 `replace`，贴身框会自动适配）；标/去重点色用 `emphasize`（去掉加 `clear=true`）；改数字卡目标值用 `set_number`（若质检报停不到目标值，先 `undo` 再带 `land=true` 重做）；全片统一改词用 `replace_all`。
   - **改时间 / 动画 / 拆合字幕 / 删挪**：改起止用 `retime`（留意返回的 `linked_moved` / `linked_skipped` 并告知未联动项）；只调内部动画时刻用 `shift_animation`；拆合字幕用 `split_caption` / `merge_captions`；删除用 `delete_element`（只删某层给 `contains`；删舞台卡后若 `linked_left` 留有空底板且不补卡，撤销后带 `linked=true` 重删）；挪位置用 `move_element`（字幕位置不动，别的元素让位）。
   - **样式与中文字体**：`set_style` 改字号/颜色/字体（修中文字体缺失用 `role="全部", font="Noto Sans CJK SC", cjk_only=true`，只改原生字幕轨用 `role="字幕轨"`）；若 `editor_context` 的 `font_hint` 提示编辑器默认字体缺中文，询问创作者是否用 `set_default_font` 修正。
   - **加卡片与叠加层**：
     - 金句条用 `add_quote_bar`（不给 `y` 时自动避让，可先 `dry_run=true` 预览）；
     - 数字卡用 `number_card`、反转卡用 `strike_card`、目录/宫格卡用 `list_card`：若传 `element` 整张替换旧卡，**务必先 `dry_run=true`** 看 `removed_texts` 并征得创作者确认；缺出处时先问创作者再调 `source_line`，**绝不编造出处**；口播时刻直接填原时刻，工具会自动做提前量对齐；
     - 实拍眉标与新闻条用 `footage_text`；未知事实先问创作者，不要填「待确认 / TODO」类占位字；
     - 建整条字幕轨用 `captions_from_words`。
   - **主动给修改建议**：创作者问「还能怎么改」时先调只读的 `suggest_edits`，整理成清单（改什么、在几秒、原因与替换代价）确认后再逐项执行；`apply` 为空的口播转折建议（如 `rehook`）直接口头建议，用户不要的不再重复提。
   - **ID 会随增删变化**：拆、删、合并后同轨后续元素编号会变，后续操作请用返回值的新 ID 或稳定 `clip:<片段号>`，不确定时重新 `find_elements`。
3. **必读质检（`qa`）**：`fail` 必须修复或撤销；`warn` 修复或向创作者说明原因（细节见 `mediar-qa`）。
4. **核对再回话**：`ok` 不为 `true` 时**不要说改好了**；确认无误后一两句简明交代改了什么和质检结论。

## 二、撤销与历史管理

- 撤销最近一步用 `undo`，重做用 `redo`；撤销更早某一步而保留后续改动用 `undo_skill(n)`（对应右栏与 `history` 中的编号 `#n`，若有无法重做的依赖项会在 `failed` 里列出，需如实告知）。
- 若宿主界面发来「撤销第 n 步」：是最新一步用 `undo`，否则用 `undo_skill`。
- **官方版历史步数有限**：若 `dry_run` 返回 `would_drop_undo`、结果带 `undo_room` 或 `too_old_to_undo`，需如实告知创作者。
- **人工改动保护**：人在编辑器里手动改过或按过 Ctrl+Z 后，`undo` 会拒绝回退以免覆盖人的操作，此时请创作者在编辑器里直接撤销。
- 技能执行中途失败时会自动回滚已完成子步骤，工程保持原样。

## 三、组件安装与版本更新

- **缺编辑器（`[editor_missing]`）**：先把报错里提示的大小和来源告知创作者，征得同意（或创作者点击「装 mediar 编辑器」）后再调 `mediar_runtime(action="install")` + `mediar_runtime(action="wait")`，装完重做失败那步；装不上时按报错原文说明，不换非官方源。
- **新版本提醒**：`mediar_runtime(action="status")` 返回 `update.available: true` 时，等当前创作告一段落再温和提醒，同意后调 `mediar_runtime(action="update")` + `wait`，并告知需重启宿主客户端后生效；查询失败（`update.error`）不必打扰。
- **强制/撤回版本（`update_required` / `update.required`）**：做完当前一步即告知原因并建议尽快更新；若创作者暂不更新仍继续配合干活。

## 四、存盘与三条底线

- **存盘**：连接桌面版时存盘由人决定，只在创作者要求时调 `save`；无头模式下每次改片已自动落盘。切换工程用 `open_project`（若有未保存改动先问人是否保存）。
- **不要编造**：数字、时间、地点、出处不清楚就先问，绝不脑补。
- **不要擅自删改**：删片段或整张替换原有舞台卡前，先确认创作者同意。
- **尊重创作者偏好**：默认走规范值；创作者明确要别的风格时照办，并简短说明偏离默认规范之处。
