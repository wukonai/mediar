"""Pluggable Provider-Agnostic Digital Human (Avatar) Engine + Native Lip-Sync Contract (G10).

Supports:
- `jarvis`: Jarvis-managed avatar gateway (`JARVIS_API_BASE` + `JARVIS_API_KEY` or `JARVIS_PROVIDERS_CONFIG`)
- `heygen`: User BYOK HeyGen v2 video generation + polling (`api_key`, `avatar_id` supplied by user)
- `custom_http`: Generic sync/async HTTP avatar provider (Jimeng/Kling/RunningHub/LiveTalking/MuseTalk/etc.)
- `passthrough`: Pre-rendered local avatar MP4 with mandatory native-audio & lip-sync verification

Native lip-sync verification contract (vendor-neutral):
- Verifies native audio stream presence (`has_native_audio=True`)
- Verifies `|native_duration_s / speed - expected_duration_s| <= 0.08s` when `expected_duration_s` is given
- Writes vendor-neutral `<stem>.avatar_job.json` manifest binding clip to current case/project
"""
from __future__ import annotations

import base64
import json
import shutil
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from studio import ffmpeg_compat
from studio.providers import cost as cost_meter
from studio.providers.config import resolve_provider_config


def _probe_video(path: Path) -> Dict[str, Any]:
    out = ffmpeg_compat.check_output(
        ["ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", str(path)],
        text=True,
    )
    doc = json.loads(out)
    v_streams = [s for s in doc.get("streams") or [] if s.get("codec_type") == "video"]
    a_streams = [s for s in doc.get("streams") or [] if s.get("codec_type") == "audio"]
    if not v_streams:
        raise RuntimeError(f"数字人视频缺少视频轨：{path}")
    vs = v_streams[0]
    dur = float(doc.get("format", {}).get("duration") or vs.get("duration") or 0.0)
    return {
        "width": int(vs.get("width") or 0),
        "height": int(vs.get("height") or 0),
        "duration_s": round(dur, 3),
        "has_native_audio": len(a_streams) > 0,
    }


def verify_avatar_lipsync(
    video_path: Path,
    *,
    expected_duration_s: Optional[float] = None,
    speed: float = 1.0,
    max_delta_s: float = 0.08,
) -> Dict[str, Any]:
    """Verify G10 native lip-sync invariant on any avatar MP4 regardless of vendor."""
    vp = Path(video_path).expanduser().resolve()
    if not vp.is_file():
        raise FileNotFoundError(f"数字人视频文件不存在：{vp}")
    info = _probe_video(vp)
    effective_dur = round(info["duration_s"] / max(0.25, float(speed or 1.0)), 3)
    delta = round(abs(effective_dur - float(expected_duration_s)), 3) if expected_duration_s is not None else 0.0
    ok = bool(info["has_native_audio"]) and (expected_duration_s is None or delta <= max_delta_s)
    issues = []
    if not info["has_native_audio"]:
        issues.append("数字人视频缺少原生配音音轨（严禁静音套外部配音导致嘴型错位）")
    if expected_duration_s is not None and delta > max_delta_s:
        issues.append(f"数字人口型时长偏差 {delta:.3f}s > {max_delta_s:.2f}s（native={info['duration_s']}s / speed={speed} vs target={expected_duration_s}s）")
    return {
        **info,
        "effective_duration_s": effective_dur,
        "speed": float(speed or 1.0),
        "delta_s": delta,
        "max_allowed_s": max_delta_s,
        "ok": ok,
        "issues": issues,
    }


def _http_json_or_bytes(
    url: str,
    *,
    method: str = "POST",
    headers: Optional[Dict[str, str]] = None,
    json_body: Optional[Dict[str, Any]] = None,
    timeout_s: float = 120.0,
) -> Tuple[bytes, str]:
    req_headers = {"User-Agent": "mediar-studio/1.0", **(headers or {})}
    data = None
    if json_body is not None:
        data = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
        req_headers.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            ctype = str(resp.headers.get("Content-Type") or "").lower()
            return resp.read(), ctype
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")[:400]
        raise RuntimeError(f"Avatar HTTP {exc.code} ({url}): {body}") from exc


def _download_to(url: str, out_path: Path, headers: Optional[Dict[str, str]] = None) -> Path:
    data, _ = _http_json_or_bytes(url, method="GET", headers=headers, timeout_s=240.0)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(data)
    return out_path


def _poll_until_video(
    poll_url: str,
    headers: Dict[str, str],
    *,
    timeout_s: float = 600.0,
    interval_s: float = 3.0,
) -> str:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        body, _ = _http_json_or_bytes(poll_url, method="GET", headers=headers)
        doc = json.loads(body.decode("utf-8"))
        node = doc.get("data") if isinstance(doc.get("data"), dict) else doc
        status = str(node.get("status") or doc.get("status") or "").lower()
        video_url = node.get("video_url") or doc.get("video_url") or node.get("url")
        if status in ("completed", "succeeded", "done", "success") and video_url:
            return str(video_url)
        if status in ("failed", "error", "cancelled"):
            raise RuntimeError(f"数字人渲染任务失败：{doc}")
        time.sleep(interval_s)
    raise TimeoutError(f"数字人渲染轮询超时（>{timeout_s}s）：{poll_url}")


def generate_avatar(
    *,
    out_path: Path,
    audio_path: Optional[str] = None,
    audio_url: Optional[str] = None,
    text: str = "",
    ratio: str = "16x9",
    case_id: str = "",
    expected_duration_s: Optional[float] = None,
    speed: float = 1.0,
    provider_config: Optional[Dict[str, Any]] = None,
    poll_timeout_s: float = 600.0,
    user_config_path: Optional[Path] = None,
    jarvis_config_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Generate or validate a digital human / avatar video via pluggable BYOK / Jarvis / passthrough provider."""
    cfg = resolve_provider_config(
        "avatar",
        provider_config,
        user_config_path=user_config_path,
        jarvis_config_path=jarvis_config_path,
    )
    prov = str(cfg.get("provider") or "unconfigured").lower()
    out_mp4 = Path(out_path).expanduser().resolve()
    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    width, height = (1920, 1080) if ratio == "16x9" else (1080, 1920)

    if prov == "unconfigured":
        raise RuntimeError(
            "未配置任何数字人 Provider（也未传 video_path 直通素材）。"
            "请传入用户自有 API（provider_config）或在 ~/.mediar/providers.json / 环境变量 MEDIAR_AVATAR_* 配置，"
            "或接入贾维斯配置（JARVIS_API_BASE + JARVIS_API_KEY / JARVIS_PROVIDERS_CONFIG）。"
        )

    remote_job_id = ""
    reported = None   # 服务回的这次花费（cost_cny，开发文档 G-2）
    extra_headers = dict(cfg.get("headers") or {}) if isinstance(cfg.get("headers"), dict) else {}
    api_base = str(cfg.get("api_base") or "").rstrip("/")
    api_key = str(cfg.get("api_key") or "").strip()

    if prov == "passthrough":
        src = Path(str(cfg.get("video_path") or "")).expanduser().resolve()
        if not src.is_file():
            raise FileNotFoundError(f"passthrough 数字人视频不存在：{src}")
        if src != out_mp4:
            shutil.copy2(src, out_mp4)
    elif prov == "jarvis":
        if not api_base:
            raise RuntimeError("Jarvis 数字人网关缺少 api_base（请设置 JARVIS_API_BASE 或 JARVIS_PROVIDERS_CONFIG）")
        endpoint = str(cfg.get("endpoint") or "/v1/avatar/generate")
        url = endpoint if endpoint.startswith("http") else f"{api_base}/{endpoint.lstrip('/')}"
        headers = {**extra_headers}
        if api_key:
            headers.setdefault("Authorization", f"Bearer {api_key}")
        payload: Dict[str, Any] = {
            "avatar_id": cfg.get("avatar_id") or "",
            "model": cfg.get("model") or "",
            "text": text,
            "audio_url": audio_url or "",
            "width": width,
            "height": height,
            "ratio": ratio,
            "case_id": case_id,
            **(cfg.get("extra_payload") or {}),
        }
        if audio_path and Path(audio_path).is_file() and not audio_url:
            payload["audio_base64"] = base64.b64encode(Path(audio_path).read_bytes()).decode("ascii")
        body, ctype = _http_json_or_bytes(url, headers=headers, json_body=payload)
        if "json" in ctype or body.lstrip().startswith(b"{"):
            doc = json.loads(body.decode("utf-8"))
            reported = cost_meter.reported_cny(doc)
            if doc.get("video_base64"):
                out_mp4.write_bytes(base64.b64decode(doc["video_base64"]))
            elif doc.get("video_url"):
                _download_to(str(doc["video_url"]), out_mp4, headers=headers)
            elif doc.get("status_url") or doc.get("job_id"):
                remote_job_id = str(doc.get("job_id") or "")
                poll_url = str(doc.get("status_url") or f"{api_base}/v1/avatar/jobs/{remote_job_id}")
                vurl = _poll_until_video(poll_url, headers, timeout_s=poll_timeout_s)
                _download_to(vurl, out_mp4, headers=headers)
            else:
                raise RuntimeError(f"Jarvis 数字人响应格式无法识别：{doc}")
        else:
            out_mp4.write_bytes(body)
    elif prov == "heygen":
        avatar_id = str(cfg.get("avatar_id") or "").strip()
        if not api_key or not avatar_id:
            raise RuntimeError("HeyGen BYOK 适配器需要用户提供 api_key 与 avatar_id（mediar 不写死任何账号或人物 ID）")
        base = api_base or "https://api.heygen.com"
        headers = {"X-Api-Key": api_key, **extra_headers}
        if audio_url:
            voice_spec: Dict[str, Any] = {"type": "audio", "audio_url": audio_url}
        elif text and cfg.get("voice_id"):
            voice_spec = {"type": "text", "input_text": text, "voice_id": str(cfg["voice_id"])}
        else:
            raise RuntimeError("HeyGen 需要 audio_url（推荐：同源 TTS 音频）或 text + voice_id")
        payload = {
            "video_inputs": [
                {
                    "character": {"type": "avatar", "avatar_id": avatar_id, "avatar_style": str(cfg.get("avatar_style") or "normal")},
                    "voice": voice_spec,
                }
            ],
            "dimension": {"width": width, "height": height},
        }
        body, _ = _http_json_or_bytes(f"{base}/v2/video/generate", headers=headers, json_body=payload)
        doc = json.loads(body.decode("utf-8"))
        reported = cost_meter.reported_cny(doc)
        vid = (doc.get("data") or {}).get("video_id") or doc.get("video_id")
        if not vid:
            raise RuntimeError(f"HeyGen 未返回 video_id：{doc}")
        remote_job_id = str(vid)
        vurl = _poll_until_video(f"{base}/v1/video_status.get?video_id={vid}", headers, timeout_s=poll_timeout_s)
        _download_to(vurl, out_mp4)
    elif prov == "custom_http":
        url = str(cfg.get("url") or api_base).strip()
        if not url:
            raise RuntimeError("custom_http 数字人适配器需要提供 url 或 api_base")
        headers = {**extra_headers}
        if api_key:
            headers.setdefault("Authorization", f"Bearer {api_key}")
        payload = {
            "avatar_id": cfg.get("avatar_id") or "",
            "text": text,
            "audio_url": audio_url or "",
            "width": width,
            "height": height,
            "ratio": ratio,
            **(cfg.get("extra_payload") or {}),
        }
        if audio_path and Path(audio_path).is_file() and not audio_url:
            payload["audio_base64"] = base64.b64encode(Path(audio_path).read_bytes()).decode("ascii")
        body, ctype = _http_json_or_bytes(url, method=str(cfg.get("method") or "POST"), headers=headers, json_body=payload)
        if "json" in ctype or body.lstrip().startswith(b"{"):
            doc = json.loads(body.decode("utf-8"))
            reported = cost_meter.reported_cny(doc)
            if doc.get("video_base64"):
                out_mp4.write_bytes(base64.b64decode(doc["video_base64"]))
            elif doc.get("video_url"):
                _download_to(str(doc["video_url"]), out_mp4, headers=headers)
            elif doc.get("status_url") or (doc.get("job_id") and cfg.get("poll_url_template")):
                remote_job_id = str(doc.get("job_id") or "")
                poll_url = str(doc.get("status_url") or str(cfg["poll_url_template"]).format(job_id=remote_job_id))
                vurl = _poll_until_video(poll_url, headers, timeout_s=poll_timeout_s)
                _download_to(vurl, out_mp4, headers=headers)
            else:
                raise RuntimeError(f"custom_http 数字人响应缺少 video_url/video_base64/status_url：{doc}")
        else:
            out_mp4.write_bytes(body)
    else:
        raise ValueError(f"不支持的数字人 provider: {prov}")

    lip_sync = verify_avatar_lipsync(out_mp4, expected_duration_s=expected_duration_s, speed=speed)
    # 口型对不上也已经花了钱：照样记
    spent = cost_meter.record(cost_meter.make_entry("avatar", cfg, units=float(lip_sync.get("duration_s") or 0.0),
                                                    reported=reported, model=cfg.get("model") or None))
    manifest_path = Path(str(out_mp4) + ".avatar_job.json")
    manifest_doc = {
        "schema": "mediar.avatar-job/1",
        "case": case_id or out_mp4.parent.name,
        "provider": prov,
        "config_source": cfg["config_source"],
        "remote_job_id": remote_job_id,
        "video_path": str(out_mp4),
        "avatar_audio_source": "avatar_mp4_native",
        "avatar_speed_sync": True,
        "lip_sync_check": lip_sync,
    }
    manifest_path.write_text(json.dumps(manifest_doc, ensure_ascii=False, indent=2), encoding="utf-8")

    return {
        "ok": lip_sync["ok"],
        "provider": prov,
        "config_source": cfg["config_source"],
        "video_path": str(out_mp4),
        "job_manifest": str(manifest_path),
        "width": lip_sync["width"],
        "height": lip_sync["height"],
        "duration_s": lip_sync["duration_s"],
        "has_native_audio": lip_sync["has_native_audio"],
        "avatar_audio_source": "avatar_mp4_native",
        "lip_sync_check": lip_sync,
        "cost": spent,
    }
