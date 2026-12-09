"""FilmCraft 原生图层与线性光合成通用默认常量（供客户端 MCP 图层构建与测试工程共用）。"""
from __future__ import annotations

CUT_FADE_F = 5
LEAD_F = 2
RISE_F = 9
SETTLE_F = 9
LIT_F = 8
OUT_F = 9
SWEEP_S = 2.40


def lin_bright(a: float) -> float:
    """亮色盖暗底：sRGB 百分比不透明度换算为 FilmCraft 线性光不透明度。"""
    return round(100 * (a / 100) ** 2.2, 1)


def lin_dark(a: float) -> float:
    """暗色盖亮底：sRGB 百分比不透明度换算为 FilmCraft 线性光不透明度。"""
    return round(100 * (1 - (1 - a / 100) ** 2.2), 1)


GRID_DIM = lin_bright(45)
AGENDA_DIM = lin_bright(42)
TINT = 5.0
ACCENT, INK, SOFT, MUTED = "#FF6A00", "#FFFFFF", "#CCCCCC", "#999999"
CARD_FILL, CARD_LINE = "#1d1a17", "#3a3530"
