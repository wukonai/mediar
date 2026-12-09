"""mediar Studio 客户端本地执行与渲染桥接包（核心大脑位于服务端 `cloud/brain/`）。"""
from pathlib import Path

STUDIO_ROOT = Path(__file__).resolve().parent
REPO_ROOT = STUDIO_ROOT.parent
CORE_ROOT = STUDIO_ROOT / "core"
BRAIN_SCRIPTS_ROOT = REPO_ROOT / "cloud" / "brain" / "scripts"
TEMPLATES_CLOUD_ROOT = REPO_ROOT / "cloud" / "templates"

CHROME_HTML_RENDERER = CORE_ROOT / "scripts" / "chrome_html_renderer.mjs"

# 以下脚本仅存在于仓库云端目录 `cloud/brain/scripts/`，客户端安装包中不包含
DE_AI_SCRIPT = BRAIN_SCRIPTS_ROOT / "de_ai_check.py"
PREFLIGHT_SCRIPT = BRAIN_SCRIPTS_ROOT / "preflight_check.py"
COMPLIANCE_SCRIPT = BRAIN_SCRIPTS_ROOT / "platform_compliance_check.py"
