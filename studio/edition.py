"""Mediar 双区编译期封印配置（`studio/edition.py`）。

完全对齐 URJARVIS 双版本物理隔离架构（`MEDIAR_EDITION = 'cn' | 'global'`）：
- 正式发行构建（`studio._build.RELEASE == True`）在打包期直接封印 `EDITION`，运行时忽略环境变量覆盖，
  确保国内版（`cn`）与预留国际版（`global`）在网关域名、AppID、数据目录与登录入口上 100% 物理隔离；
- 开发与 CI 测试态（`RELEASE == False`）允许通过环境变量 `MEDIAR_EDITION=cn|global` 切换验证；
- 首期仅构建与发布 `cn` 版本，`global` 作为代码层零返工预留槽位。
"""
from __future__ import annotations

from dataclasses import dataclass
import os
from typing import Literal, Optional

from studio import _build

EditionId = Literal["cn", "global"]
EDITION_ENV = "MEDIAR_EDITION"


@dataclass(frozen=True)
class EditionSpec:
    edition: EditionId
    product_name: str
    editor_name: str
    company: str
    app_id: str
    editor_app_id: str
    protocol_scheme: str
    artifact_prefix: str
    home_dir_name: str
    desktop_home_dir_name: str
    portal_origin: str
    brain_api_base: str
    license_server_url: str
    market_url: str
    compute_gateway_origin: str
    component_mirror_url: str
    update_origin: str
    update_path_prefix: str
    trial_days: int


CN_EDITION = EditionSpec(
    edition="cn",
    product_name="Mediar",
    editor_name="MediarCut",
    company="WukonAI",
    app_id="cn.wukonai.mediar",
    editor_app_id="cn.wukonai.mediarcut",
    protocol_scheme="mediar",
    artifact_prefix="mediar",
    home_dir_name=".mediar",
    desktop_home_dir_name=".mediar-app",
    portal_origin="https://mediar.wukonai.cn",
    brain_api_base="https://mediar.wukonai.cn/api",
    license_server_url="https://license.wukonai.cn",
    market_url="https://market.wukonai.cn",
    compute_gateway_origin="https://wukonai.cn",
    component_mirror_url="https://mediar.wukonai.cn/downloads/runtime",
    update_origin="https://mediar.wukonai.cn",
    update_path_prefix="downloads/mediar-app",
    trial_days=14,
)

# 国际站零返工预留配置（首期不构建安装包、不在国内客户端与官网露出）
GLOBAL_EDITION = EditionSpec(
    edition="global",
    product_name="Mediar",
    editor_name="MediarCut",
    company="WukonAI",
    app_id="com.wukonai.mediar",
    editor_app_id="com.wukonai.mediarcut",
    protocol_scheme="mediar-global",
    artifact_prefix="Mediar",
    home_dir_name=".mediar-global",
    desktop_home_dir_name=".mediar-global-app",
    portal_origin="https://mediar.wukonai.com",
    brain_api_base="https://mediar.wukonai.com/api",
    license_server_url="https://license.wukonai.com",
    market_url="https://mediar.wukonai.com/pricing",
    compute_gateway_origin="https://wukonai.com",
    component_mirror_url="https://mediar.wukonai.com/downloads/runtime",
    update_origin="https://mediar.wukonai.com",
    update_path_prefix="downloads/mediar-app",
    trial_days=0,
)

_EDITIONS = {
    "cn": CN_EDITION,
    "global": GLOBAL_EDITION,
}


def resolve_edition_id(explicit: Optional[str] = None) -> EditionId:
    """解析当前进程锁定的发行区域（`cn` 或 `global`）。"""
    if explicit is not None:
        cand = explicit.strip().lower()
        if cand not in _EDITIONS:
            raise ValueError(f"无效的发行区域 {explicit!r}，仅支持 'cn' 或 'global'")
        return cand  # type: ignore[return-value]

    compiled = str(getattr(_build, "EDITION", "cn") or "cn").strip().lower()
    if compiled not in _EDITIONS:
        compiled = "cn"

    if getattr(_build, "RELEASE", False):
        return compiled  # type: ignore[return-value]

    raw_env = os.environ.get(EDITION_ENV)
    if raw_env is not None and raw_env.strip() != "":
        cand = raw_env.strip().lower()
        if cand not in _EDITIONS:
            raise ValueError(f"环境变量 {EDITION_ENV}={raw_env!r} 无效，仅支持 'cn' 或 'global'")
        return cand  # type: ignore[return-value]

    return compiled  # type: ignore[return-value]


def active_edition(explicit: Optional[str] = None) -> EditionSpec:
    """返回当前生效的发行版封印规格。"""
    return _EDITIONS[resolve_edition_id(explicit)]


def resolve_brain_api_base(explicit: Optional[str] = None) -> str:
    """解析云端大脑 API 基础地址（如 `https://mediar.wukonai.cn/api`）。"""
    if explicit and explicit.strip():
        return explicit.strip().rstrip("/")
    compiled_base = str(getattr(_build, "BRAIN_API_BASE", "") or "").strip()
    if getattr(_build, "RELEASE", False):
        return (compiled_base or active_edition().brain_api_base).rstrip("/")
    env_base = os.environ.get("MEDIAR_BRAIN_API_BASE", "").strip()
    if env_base:
        return env_base.rstrip("/")
    return (compiled_base or active_edition().brain_api_base).rstrip("/")
