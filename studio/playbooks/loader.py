"""客户端 Playbook 薄代理（核心语料与匹配规则位于云端 `cloud/brain/playbooks/`）。"""
from __future__ import annotations

from typing import Any, Dict, Optional

from studio import brain_client


def list_playbooks(platform: Optional[str] = None, query: Optional[str] = None) -> Dict[str, Any]:
    return brain_client.list_playbooks(platform=platform, query=query)

