"""工具收费表（对齐开源本地免费 + 云端核心算法订阅边界）。

- free：本地 MediarCut 时间线读写与精剪、本地素材扫描、参考视频本地拆解、本地音频混音与证据截图、目录摘要、账号与运行时管理，免登录直接可用；
- subscription：调用云端大脑 `/api/v1/brain/*`（逐词导演编排、96 套风格预设、25 套垂类打法库、原语页面与多比例封面切片渲染、去味与六平台合规审片、发布包、选题卡过线与发布后数据诊断），须激活有效的云服务授权（含新用户 14 天免费试用）；
- paid：调用外部按量计费生成服务（配音、数字人、AI 示意图生成），须激活有效的云服务授权，算力/外部接口按创作者自带 API Key 或所连网关结算。

`scripts/mediar_mcp.py` 的 `TOOLS` 里每个工具都要在这里出现恰好一次（`scripts/ci/test_tiers.py` 守着）：新加的工具忘了分档测试就失败。
"""
from __future__ import annotations

from typing import Dict, FrozenSet

FREE = "free"
SUBSCRIPTION = "subscription"
PAID = "paid"
TIERS = (FREE, SUBSCRIPTION, PAID)

TIER_NAMES = {FREE: "免费", SUBSCRIPTION: "订阅", PAID: "订阅 + 按用量付费"}

TOOL_TIERS: Dict[str, str] = {
    # 1. 本地只读体检、工程巡检与离线兜底建议（免登录开源免费）
    "timeline_overview": FREE, "find_elements": FREE, "inspect_element": FREE, "locate_words": FREE,
    "preview_frame": FREE, "check_quality": FREE, "suggest_edits": FREE, "editor_context": FREE, "history": FREE,
    # 2. 本地素材分析、参考片本地拆解、音频混音与网页证据截图（免登录开源免费）
    "dissect_reference_video": FREE,
    "prepare_user_footage": FREE,
    "capture_web_evidence": FREE,
    "mix_audio": FREE,
    # 3. 公开目录摘要、配置、账号与运行时管理（免登录开源免费）
    "list_creator_playbooks": FREE, "list_creator_presets_96": FREE, "list_engine_s_components": FREE, "list_engine_a_templates": FREE,
    "list_providers": FREE, "configure_providers": FREE, "configure_brand": FREE,
    "mediar_account": FREE, "mediar_runtime": FREE, "mediar_status": FREE,
    "interview": FREE,   # 需求访谈：本机问答和偏好，不调云端
    "topic_cards": FREE, "publish_ledger": FREE,   # 选题库、发布账本：本机的两份记录，不调云端
    # 4. 本地 MediarCut 时间线工程打开、编辑与保存（免登录开源免费）
    "set_text": FREE, "emphasize": FREE, "set_number": FREE, "add_quote_bar": FREE,
    "strike_card": FREE, "captions_from_words": FREE, "retime": FREE, "shift_animation": FREE,
    "move_element": FREE, "delete_element": FREE, "split_caption": FREE, "merge_captions": FREE,
    "replace_all": FREE, "set_style": FREE, "number_card": FREE, "list_card": FREE,
    "source_line": FREE, "footage_text": FREE, "undo": FREE, "undo_skill": FREE,
    "redo": FREE, "import_word_timing": FREE, "set_default_font": FREE,
    "open_project": FREE, "save": FREE,
    # 5. 云端逐词导演大脑与原语 / 封面切片渲染（须激活 14 天免费试用或正式订阅）
    "plan_video": SUBSCRIPTION,
    "preview_video_frames": SUBSCRIPTION,
    "create_video": SUBSCRIPTION,
    "render_engine_s": SUBSCRIPTION,
    "render_engine_a": SUBSCRIPTION,
    "rerender_scene": SUBSCRIPTION,
    "create_cover": SUBSCRIPTION,
    "check_script": SUBSCRIPTION,
    "check_cover": SUBSCRIPTION,
    "review_video": SUBSCRIPTION,
    "create_publish_pack": SUBSCRIPTION,
    "check_topic": SUBSCRIPTION, "review_performance": SUBSCRIPTION,   # 选题卡过线、发布后四关诊断：规则在云端
    # 6. 外部生成式服务调用（自带 API Key 或所连网关）
    "synthesize_voice": PAID, "generate_avatar": PAID, "generate_illustrations": PAID,
}


def tier_of(tool: str) -> str:
    """工具的档；表里没有的按订阅算（宁可多拦，测试会报出来）。"""
    return TOOL_TIERS.get(tool, SUBSCRIPTION)


def gated_tools() -> FrozenSet[str]:
    """要验有效授权的工具：订阅档和按用量付费档。"""
    return frozenset(t for t, tier in TOOL_TIERS.items() if tier != FREE)
