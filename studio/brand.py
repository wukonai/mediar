"""Creator brand profile & UI palette configuration (`studio/brand.py`).

Every creator owns their own channel identity, slogan, spoken intro (or pure-content no-intro),
and visual UI palette (one of 6 restrained single-accent themes or any custom brand HEX).
No creator name, slogan, or fixed single accent color is ever silently forced on users:
before Engine S plans or renders a video, if neither a saved profile nor a per-call `brand`
override has been confirmed, core logic returns a structured `BrandConfirmRequired` prompt.
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from studio.runtime import get_mediar_home

HEX_RE = re.compile(r"^#?([0-9a-fA-F]{6})$")
DEFAULT_CTA_BUTTONS = ["点赞", "关注", "收藏", "转发"]

# Six curated high-contrast restrained palettes (neutral charcoal/black + ONE signature accent)
ENGINE_S_THEMES: Dict[str, Dict[str, Any]] = {
    "obsidian_gold": {
        "id": "obsidian_gold",
        "name": "黑曜熔金",
        "accent": "#F5B942",
        "accent_strong": "#C88A1E",
        "tone": "warm",
        "best_for": "商业财经、公司兴衰、深度产业拆解",
    },
    "cobalt_tech": {
        "id": "cobalt_tech",
        "name": "深海钴蓝",
        "accent": "#3B82F6",
        "accent_strong": "#1D4ED8",
        "tone": "cool",
        "best_for": "AI 硬核技术、芯片算力、开发者与工程拆解",
    },
    "crimson_press": {
        "id": "crimson_press",
        "name": "社论绛红",
        "accent": "#EF4444",
        "accent_strong": "#B91C1C",
        "tone": "warm",
        "best_for": "突发快评、消费避坑打假、危机复盘",
    },
    "emerald_quant": {
        "id": "emerald_quant",
        "name": "量化翠绿",
        "accent": "#10B981",
        "accent_strong": "#047857",
        "tone": "cool",
        "best_for": "数据量化研究、科普医疗、效率方法论",
    },
    "violet_studio": {
        "id": "violet_studio",
        "name": "极光靛紫",
        "accent": "#8B5CF6",
        "accent_strong": "#6D28D9",
        "tone": "cool",
        "best_for": "AI 产品评测、设计审美、创意工具",
    },
    "signal_orange": {
        "id": "signal_orange",
        "name": "信号暖橙",
        "accent": "#FF6A00",
        "accent_strong": "#CC5500",
        "tone": "warm",
        "best_for": "高能强节奏口播、犀利观点输出",
    },
}

THEME_ALIASES = {
    "gold": "obsidian_gold",
    "black_gold": "obsidian_gold",
    "slate_gold": "obsidian_gold",
    "blue": "cobalt_tech",
    "tech_blue": "cobalt_tech",
    "red": "crimson_press",
    "crimson": "crimson_press",
    "green": "emerald_quant",
    "emerald": "emerald_quant",
    "purple": "violet_studio",
    "violet": "violet_studio",
    "orange": "signal_orange",
}


class BrandConfirmRequired(ValueError):
    """Raised when a creator has not yet confirmed their own slogan & UI palette."""

    code = "brand_confirm_required"

    def __init__(self, message: str, payload: Dict[str, Any]):
        super().__init__(message)
        self.payload = payload


def normalize_hex(raw: Optional[str]) -> str:
    s = str(raw or "").strip()
    if not s:
        return ""
    m = HEX_RE.match(s)
    if not m:
        raise ValueError(f"accent_hex 必须是 6 位十六进制颜色（例如 #3B82F6），收到：{raw!r}")
    return "#" + m.group(1).upper()


def normalize_theme(raw: Optional[str]) -> str:
    s = str(raw or "").strip().lower()
    if not s:
        return ""
    if s == "custom":
        return "custom"
    if s in ENGINE_S_THEMES:
        return s
    if s in THEME_ALIASES:
        return THEME_ALIASES[s]
    raise ValueError(f"不支持的主题 '{raw}'，可选：{', '.join(ENGINE_S_THEMES)}，或直接传 accent_hex 自定义主色")


def profile_path() -> Path:
    return get_mediar_home() / "brand_profile.json"


def list_theme_options() -> List[Dict[str, Any]]:
    return [dict(v) for v in ENGINE_S_THEMES.values()]


def load_brand_profile() -> Optional[Dict[str, Any]]:
    p = profile_path()
    if not p.is_file():
        return None
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
        return doc if isinstance(doc, dict) else None
    except Exception:
        return None


def _clean_profile(raw: Dict[str, Any]) -> Dict[str, Any]:
    theme = normalize_theme(raw.get("theme")) if raw.get("theme") else ""
    accent_hex = normalize_hex(raw.get("accent_hex")) if raw.get("accent_hex") else ""
    if not theme and accent_hex:
        theme = "custom"
    channel_name = str(raw.get("channel_name") or "").strip()
    slogan = str(raw.get("slogan") or "").strip()
    use_identity = raw.get("use_identity_line")
    identity_line = str(raw.get("identity_line") or "").strip()
    if use_identity is False:
        identity_line = ""
    elif use_identity is None:
        use_identity = bool(identity_line)
    ctas_raw = raw.get("cta_buttons")
    if isinstance(ctas_raw, list) and ctas_raw:
        cta_buttons = [str(x).strip() for x in ctas_raw if str(x).strip()][:4]
    else:
        cta_buttons = list(DEFAULT_CTA_BUTTONS)
    panel_tone = str(raw.get("panel_tone") or "").strip().lower()
    if panel_tone not in ("warm", "cool"):
        panel_tone = ENGINE_S_THEMES.get(theme, {}).get("tone", "cool" if accent_hex else "")
    return {
        "channel_name": channel_name,
        "slogan": slogan,
        "use_identity_line": bool(use_identity),
        "identity_line": identity_line,
        "theme": theme,
        "accent_hex": accent_hex,
        "panel_tone": panel_tone or "cool",
        "cta_buttons": cta_buttons,
        "confirmed": bool(raw.get("confirmed", False)),
        "updated_at": raw.get("updated_at"),
    }


def save_brand_profile(
    *,
    channel_name: Optional[str] = None,
    slogan: Optional[str] = None,
    identity_line: Optional[str] = None,
    use_identity_line: Optional[bool] = None,
    theme: Optional[str] = None,
    accent_hex: Optional[str] = None,
    panel_tone: Optional[str] = None,
    cta_buttons: Optional[List[str]] = None,
    reset: bool = False,
) -> Dict[str, Any]:
    p = profile_path()
    if reset:
        p.unlink(missing_ok=True)
        return {"ok": True, "reset": True, "profile": None, "path": str(p)}

    cur = load_brand_profile() or {}
    merged = dict(cur)
    if channel_name is not None:
        merged["channel_name"] = str(channel_name).strip()
    if slogan is not None:
        merged["slogan"] = str(slogan).strip()
    if use_identity_line is not None:
        merged["use_identity_line"] = bool(use_identity_line)
        if not use_identity_line:
            merged["identity_line"] = ""
    if identity_line is not None:
        merged["identity_line"] = str(identity_line).strip()
        if use_identity_line is None:
            merged["use_identity_line"] = bool(merged["identity_line"])
    if theme is not None:
        merged["theme"] = normalize_theme(theme) if str(theme).strip() else ""
        if merged["theme"] and accent_hex is None:
            merged["accent_hex"] = ""  # switching to a preset clears stale custom hex
    if accent_hex is not None:
        merged["accent_hex"] = normalize_hex(accent_hex) if str(accent_hex).strip() else ""
        if merged["accent_hex"] and not merged.get("theme"):
            merged["theme"] = "custom"
    if panel_tone is not None:
        pt = str(panel_tone).strip().lower()
        if pt not in ("warm", "cool", ""):
            raise ValueError("panel_tone 只支持 'warm' 或 'cool'")
        merged["panel_tone"] = pt
    if cta_buttons is not None:
        merged["cta_buttons"] = [str(x).strip() for x in cta_buttons if str(x).strip()][:4]

    cleaned = _clean_profile(merged)
    if not cleaned["theme"] and not cleaned["accent_hex"]:
        raise ValueError("请先选择一套 UI 配色主题（theme），或传自定义品牌主色 accent_hex（如 #3B82F6）")
    cleaned["confirmed"] = True
    cleaned["updated_at"] = int(time.time())
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f"brand_profile.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(cleaned, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, p)
    return {"ok": True, "path": str(p), "profile": cleaned}


def brand_confirm_payload(existing: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    return {
        "needs_brand_confirm": True,
        "code": "brand_confirm_required",
        "message": (
            "[brand_confirm_required] 生成引擎 S / 引擎 A 视频前，需要先由创作者确认自己的专属品牌 Slogan 与 UI 配色"
            "（不会默认套用固定橙色或任何预设账号口号）。"
            " 下一步：向创作者确认以下 3 项后调用 configure_brand 保存（一次确认长期复用），或在本次入参中传入 brand。"
        ),
        "existing_profile": existing,
        "questions": [
            {
                "field": "theme / accent_hex",
                "question": "你的频道视频要用哪套 UI 主色？（可从 6 套高定主题中选 1 套，或直接给你的品牌主色 HEX，如 #0EA5E9）",
                "options": list_theme_options(),
            },
            {
                "field": "channel_name & slogan",
                "question": "片尾展示的频道名 / 专属 Slogan 是什么？（例如「用第一性原理看懂科技变局」，也可留空只留点赞关注按钮）",
            },
            {
                "field": "use_identity_line & identity_line",
                "question": "开场 30–65 秒内是否需要一句口播自报身份？（如需，请给原话；如不要，选纯内容模式 use_identity_line=false）",
            },
        ],
    }


def resolve_brand(
    override: Optional[Dict[str, Any]] = None,
    *,
    require_confirmed: bool = True,
) -> Dict[str, Any]:
    """Resolve effective creator brand from saved profile + optional per-call override.

    Raises BrandConfirmRequired if `require_confirmed=True` and the user has neither a saved
    confirmed profile nor an explicit color + identity choice in `override`.
    """
    saved = load_brand_profile()
    merged: Dict[str, Any] = {}
    if isinstance(saved, dict):
        merged.update(saved)
    has_override_color = False
    has_override_identity = False
    if isinstance(override, dict) and override:
        for k, v in override.items():
            if v is not None:
                merged[k] = v
        has_override_color = bool(override.get("theme") or override.get("accent_hex"))
        has_override_identity = any(
            k in override for k in ("slogan", "channel_name", "identity_line", "use_identity_line")
        )
        if override.get("theme") and not override.get("accent_hex"):
            merged["accent_hex"] = ""

    saved_confirmed = bool(saved and saved.get("confirmed") and (saved.get("theme") or saved.get("accent_hex")))
    explicitly_provided = has_override_color and (has_override_identity or saved_confirmed)

    if require_confirmed and not (saved_confirmed or explicitly_provided):
        p = brand_confirm_payload(saved)
        raise BrandConfirmRequired(p["message"], p)

    cleaned = _clean_profile(merged)
    if not cleaned["theme"] and not cleaned["accent_hex"]:
        if require_confirmed:
            p = brand_confirm_payload(saved)
            raise BrandConfirmRequired(p["message"], p)
        cleaned["theme"] = "obsidian_gold"
        cleaned["panel_tone"] = "warm"
    return cleaned
