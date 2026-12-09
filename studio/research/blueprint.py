"""客户端参考片反推蓝图薄代理（蓝图生成逻辑位于云端 `cloud/brain/blueprint.py`）。"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Optional, Union

from studio import brain_client


def dissect_to_blueprint(
    forensics_or_path: Union[Dict[str, Any], str, Path],
    *,
    topic: Optional[str] = None,
) -> Dict[str, Any]:
    return brain_client.dissect_to_blueprint(forensics_or_path, topic=topic)
