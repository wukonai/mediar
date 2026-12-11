"""客户端规划薄包装：一句需求 + 口播稿 + 素材描述交给云端逐词导演，拿回一条规格和逐句节拍表（本机只负责按规格出片）。"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from studio import brain_client


def plan_video_from_prompt(
    prompt: str,
    *,
    platform: Optional[str] = None,
    duration_s: Optional[float] = None,
    script: Optional[str] = None,
    creator_id: Optional[str] = None,
    playbook_id: Optional[str] = None,
    preview_s: Optional[float] = None,
    media_inputs: Any = None,
    title: Optional[str] = None,
    cues: Optional[List[Dict[str, Any]]] = None,
    cue_mode: Optional[str] = None,
    multi_scene: Optional[bool] = None,
    engine: Optional[str] = None,
    out_dir: Any = None,
    spec_path: Any = None,
    **_ignored: Any,
) -> Dict[str, Any]:
    """``style``、``key_points``、``use_hypit_director`` 照收不用（老的调用方还会传）。"""
    return brain_client.plan_video(
        prompt,
        platform=platform,
        duration_s=duration_s,
        script=script,
        creator_id=creator_id,
        playbook_id=playbook_id,
        preview_s=preview_s,
        media_inputs=media_inputs,
        title=title,
        cues=cues,
        cue_mode=cue_mode,
        multi_scene=multi_scene,
        engine=engine,
        out_dir=out_dir,
        spec_path=spec_path,
    )
