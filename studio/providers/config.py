"""Provider-agnostic configuration resolver for TTS & Digital Human (Avatar) adapters
(image generation has its own order in studio/providers/image.py, G-1).

Design principle:
- NEVER hardcode any API key, vendor endpoint lock-in, personal voice_id, or personal avatar_id.
- Strict 3-tier resolution order:
  1. Per-call override (`provider_config` passed directly by user / calling Agent — BYOK)
  2. User config file (`MEDIAR_PROVIDERS_CONFIG` / `.mediar/providers.json` in the cwd / `MEDIAR_HOME/providers.json`, default `~/.mediar/`) + `MEDIAR_*` env vars (BYOK)
  3. Jarvis managed runtime config (`JARVIS_PROVIDERS_CONFIG` / `JARVIS_API_BASE` + `JARVIS_API_KEY`)
  4. Zero-API fallback (`passthrough` for existing media files, or `local_say` on macOS for TTS)
"""
from __future__ import annotations

import json
import os
import platform
import shutil
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

def user_config_path() -> Path:
    """MEDIAR_HOME/providers.json（默认 ~/.mediar/providers.json），和会话、租约跟着同一个 MEDIAR_HOME 走。"""
    from studio.runtime import get_mediar_home
    return get_mediar_home() / "providers.json"


JARVIS_CONFIG_DEFAULT = Path.home() / ".jarvis" / "mediar_providers.json"

SUPPORTED_TTS_PROVIDERS = (
    "jarvis",
    "openai_compatible",
    "elevenlabs",
    "minimax",
    "custom_http",
    "local_say",
    "passthrough",
)

SUPPORTED_AVATAR_PROVIDERS = (
    "jarvis",
    "heygen",
    "custom_http",
    "passthrough",
)


def _read_json_file(path: Optional[Path]) -> Dict[str, Any]:
    if not path:
        return {}
    try:
        p = Path(path).expanduser()
        if p.is_file():
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return {}


def _load_dotenv_map(env_path: Optional[Path] = None) -> Dict[str, str]:
    """Lightweight non-mutating .env reader (never logs or stores secrets globally)."""
    out: Dict[str, str] = {}
    candidates = [env_path] if env_path else [Path.cwd() / ".env"]
    for cp in candidates:
        if not cp or not cp.is_file():
            continue
        try:
            for raw in cp.read_text(encoding="utf-8").splitlines():
                line = raw.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                k = k.strip()
                v = v.strip().strip('"').strip("'")
                if k and k not in out:
                    out[k] = v
        except Exception:
            continue
    return out


def _env_get(name: str, dotenv: Dict[str, str], default: str = "") -> str:
    val = os.environ.get(name)
    if val is not None and val != "":
        return val
    return dotenv.get(name, default)


def _mask_secret(val: Any) -> Optional[str]:
    s = str(val or "").strip()
    if not s:
        return None
    if len(s) <= 6:
        return "***"
    return f"{s[:3]}***{s[-4:]}"


def _clean_dict(d: Dict[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in d.items() if v not in (None, "")}


def load_user_provider_file(config_path: Optional[Path] = None) -> Tuple[Dict[str, Any], Optional[str]]:
    """Locate and load user BYOK provider config JSON."""
    explicit = config_path or (Path(os.environ["MEDIAR_PROVIDERS_CONFIG"]) if os.environ.get("MEDIAR_PROVIDERS_CONFIG") else None)
    candidates = [explicit, Path.cwd() / ".mediar" / "providers.json", user_config_path()]
    for p in candidates:
        if p and Path(p).expanduser().is_file():
            return _read_json_file(Path(p).expanduser()), str(Path(p).expanduser().resolve())
    return {}, None


def load_jarvis_provider_file(jarvis_config_path: Optional[Path] = None) -> Tuple[Dict[str, Any], Optional[str]]:
    """Locate and load Jarvis-managed provider config JSON (if Jarvis host configured it)."""
    explicit = jarvis_config_path or (
        Path(os.environ["JARVIS_PROVIDERS_CONFIG"]) if os.environ.get("JARVIS_PROVIDERS_CONFIG") else None
    )
    candidates = [explicit, JARVIS_CONFIG_DEFAULT]
    for p in candidates:
        if p and Path(p).expanduser().is_file():
            return _read_json_file(Path(p).expanduser()), str(Path(p).expanduser().resolve())
    return {}, None


def resolve_provider_config(
    kind: str,
    override: Optional[Dict[str, Any]] = None,
    *,
    user_config_path: Optional[Path] = None,
    jarvis_config_path: Optional[Path] = None,
    dotenv_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Resolve effective provider configuration for `kind` ('tts' or 'avatar').

    Returns dict with keys:
      provider, config_source, api_base, api_key, endpoint, voice_id/avatar_id, model, headers, extra...
    """
    if kind not in ("tts", "avatar"):
        raise ValueError(f"Unsupported provider kind: {kind}")

    ov = dict(override or {})
    dotenv = _load_dotenv_map(dotenv_path)
    user_doc, user_file = load_user_provider_file(user_config_path)
    jarvis_doc, jarvis_file = load_jarvis_provider_file(jarvis_config_path)

    user_sec = dict(user_doc.get(kind) or {}) if isinstance(user_doc.get(kind), dict) else {}
    jarvis_sec = dict(jarvis_doc.get(kind) or {}) if isinstance(jarvis_doc.get(kind), dict) else {}

    # 1. Explicit env BYOK section (`MEDIAR_TTS_*` / `MEDIAR_AVATAR_*`)
    pfx = "MEDIAR_TTS_" if kind == "tts" else "MEDIAR_AVATAR_"
    env_byok = _clean_dict({
        "provider": _env_get(pfx + "PROVIDER", dotenv),
        "api_base": _env_get(pfx + "API_BASE", dotenv),
        "api_key": _env_get(pfx + "API_KEY", dotenv),
        "endpoint": _env_get(pfx + "ENDPOINT", dotenv),
        "model": _env_get(pfx + "MODEL", dotenv),
        "voice_id": _env_get("MEDIAR_TTS_VOICE_ID", dotenv) if kind == "tts" else None,
        "avatar_id": _env_get("MEDIAR_AVATAR_ID", dotenv) if kind == "avatar" else None,
        "group_id": _env_get("MEDIAR_TTS_GROUP_ID", dotenv) if kind == "tts" else None,
    })

    # 2. Jarvis managed env (`JARVIS_API_BASE` + `JARVIS_API_KEY` + optional kind overrides)
    jarvis_env = _clean_dict({
        "provider": _env_get(f"JARVIS_{kind.upper()}_PROVIDER", dotenv) or ("jarvis" if _env_get("JARVIS_API_BASE", dotenv) else ""),
        "api_base": _env_get(f"JARVIS_{kind.upper()}_API_BASE", dotenv) or _env_get("JARVIS_API_BASE", dotenv),
        "api_key": _env_get(f"JARVIS_{kind.upper()}_API_KEY", dotenv) or _env_get("JARVIS_API_KEY", dotenv) or _env_get("JARVIS_TOKEN", dotenv),
        "endpoint": _env_get(f"JARVIS_{kind.upper()}_ENDPOINT", dotenv),
        "model": _env_get(f"JARVIS_{kind.upper()}_MODEL", dotenv),
        "voice_id": _env_get("JARVIS_TTS_VOICE_ID", dotenv) if kind == "tts" else None,
        "avatar_id": _env_get("JARVIS_AVATAR_ID", dotenv) if kind == "avatar" else None,
    })

    # Merge layers inside each tier
    jarvis_merged = {**jarvis_sec, **jarvis_env}
    if jarvis_merged.get("api_base") and not jarvis_merged.get("provider"):
        jarvis_merged["provider"] = "jarvis"
    byok_merged = {**user_sec, **env_byok}

    requested = str(ov.get("provider") or "").strip().lower()

    # Fast path: passthrough when caller supplies existing media file
    if requested == "passthrough" or (not requested and (ov.get("audio_path") if kind == "tts" else ov.get("video_path"))):
        return {
            **ov,
            "provider": "passthrough",
            "config_source": "call_override",
        }

    # Explicit request for Jarvis gateway
    if requested == "jarvis":
        merged = {**jarvis_merged, **ov, "provider": "jarvis"}
        merged["config_source"] = "call_override" if ov.get("api_base") or ov.get("api_key") else (
            "jarvis_managed" if (jarvis_merged.get("api_base") or jarvis_file) else "unconfigured"
        )
        if jarvis_file:
            merged["_config_file"] = jarvis_file
        return merged

    # Explicit request for a specific BYOK provider or call override
    if requested and requested != "auto":
        # Allow inheriting user BYOK defaults for the same provider (or Jarvis if Jarvis uses that provider)
        base_layer: Dict[str, Any] = {}
        src = "call_override"
        if byok_merged.get("provider", "").lower() == requested:
            base_layer = dict(byok_merged)
            src = "user_byok" if not (ov.get("api_key") or ov.get("api_base")) else "call_override"
        elif jarvis_merged.get("provider", "").lower() == requested:
            base_layer = dict(jarvis_merged)
            src = "jarvis_managed" if not (ov.get("api_key") or ov.get("api_base")) else "call_override"
        elif requested in ("local_say",):
            src = "local_fallback"

        merged = {**base_layer, **ov, "provider": requested}
        # Optional standard vendor env fallback ONLY when user explicitly chose that provider
        if not merged.get("api_key"):
            vendor_env = {
                "openai_compatible": ("OPENAI_API_KEY",),
                "elevenlabs": ("ELEVENLABS_API_KEY",),
                "minimax": ("MINIMAX_API_KEY",),
                "heygen": ("HEYGEN_API_KEY",),
            }.get(requested, ())
            for ek in vendor_env:
                ev = _env_get(ek, dotenv)
                if ev:
                    merged["api_key"] = ev
                    if src == "call_override":
                        src = "user_byok"
                    break
        merged["config_source"] = src
        return merged

    # Auto-resolution cascade:
    # Tier 1: Call override supplied api_base / api_key
    if ov.get("api_base") or ov.get("api_key"):
        prov = str(ov.get("provider") or ("openai_compatible" if kind == "tts" else "custom_http")).lower()
        return {**ov, "provider": prov, "config_source": "call_override"}

    # Tier 2: User BYOK config file or MEDIAR_* env vars
    if byok_merged.get("provider") or byok_merged.get("api_base") or byok_merged.get("api_key"):
        prov = str(byok_merged.get("provider") or ("openai_compatible" if kind == "tts" else "custom_http")).lower()
        res = {**byok_merged, **ov, "provider": prov, "config_source": "user_byok"}
        if user_file:
            res["_config_file"] = user_file
        return res

    # Tier 3: Jarvis managed config
    if jarvis_merged.get("provider") or jarvis_merged.get("api_base") or jarvis_merged.get("api_key"):
        prov = str(jarvis_merged.get("provider") or "jarvis").lower()
        res = {**jarvis_merged, **ov, "provider": prov, "config_source": "jarvis_managed"}
        if jarvis_file:
            res["_config_file"] = jarvis_file
        return res

    # Tier 4: Zero-API local fallback (TTS on macOS) or unconfigured hint
    if kind == "tts" and platform.system() == "Darwin" and shutil.which("say"):
        return {**ov, "provider": "local_say", "config_source": "local_fallback"}

    return {
        **ov,
        "provider": "unconfigured",
        "config_source": "unconfigured",
    }


def save_user_provider_config(
    *,
    tts: Optional[Dict[str, Any]] = None,
    avatar: Optional[Dict[str, Any]] = None,
    image: Optional[Dict[str, Any]] = None,
    config_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Persist user BYOK or Jarvis gateway settings to MEDIAR_HOME/providers.json (only the owner can read it, A-8).
    image：生图（api_base、api_key、model，或 {"provider": "hub"} 一定走 mediar 账号，G-1）。
    每一节和已有的合并；某个字段给 null 就删掉它。"""
    target = Path(config_path).expanduser() if config_path else user_config_path()
    existing = _read_json_file(target)
    for name, sec in (("tts", tts), ("avatar", avatar), ("image", image)):
        if sec is None:
            continue
        if not isinstance(sec, dict):
            raise ValueError(f"{name} 配置必须是对象")
        merged = {**(existing.get(name) or {}), **sec}
        existing[name] = {k: v for k, v in merged.items() if v is not None}
    from studio.auth.private_file import write_private
    write_private(target, json.dumps(existing, ensure_ascii=False, indent=2))
    return {
        "ok": True,
        "config_path": str(target.resolve()),
        "resolved": inspect_providers(user_config_path=target),
    }


def _sanitize_cfg(cfg: Dict[str, Any]) -> Dict[str, Any]:
    out = {}
    for k, v in cfg.items():
        if any(s in k.lower() for s in ("key", "token", "secret", "auth")):
            out[k] = _mask_secret(v)
        elif k == "headers" and isinstance(v, dict):
            out[k] = {hk: (_mask_secret(hv) if any(s in hk.lower() for s in ("key", "token", "auth")) else hv) for hk, hv in v.items()}
        else:
            out[k] = v
    return out


def inspect_providers(
    *,
    user_config_path: Optional[Path] = None,
    jarvis_config_path: Optional[Path] = None,
    dotenv_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Return sanitized runtime view of resolved TTS & Avatar providers and configuration priority
    (plus image generation, G-1)."""
    from studio.providers.image import inspect_image_provider
    tts_cfg = resolve_provider_config("tts", user_config_path=user_config_path, jarvis_config_path=jarvis_config_path, dotenv_path=dotenv_path)
    av_cfg = resolve_provider_config("avatar", user_config_path=user_config_path, jarvis_config_path=jarvis_config_path, dotenv_path=dotenv_path)
    return {
        "ok": True,
        "resolution_order": [
            "1. Per-call provider_config override (BYOK)",
            "2. User config (MEDIAR_HOME/providers.json, default ~/.mediar/providers.json, or MEDIAR_PROVIDERS_CONFIG or MEDIAR_TTS_*/MEDIAR_AVATAR_* env)",
            "3. Jarvis managed config (JARVIS_PROVIDERS_CONFIG or ~/.jarvis/mediar_providers.json or JARVIS_API_BASE/JARVIS_API_KEY)",
            "4. Zero-API fallback (passthrough local files / macOS local_say)",
        ],
        "tts": {
            "active": _sanitize_cfg(tts_cfg),
            "supported_providers": list(SUPPORTED_TTS_PROVIDERS),
            "ready": tts_cfg.get("provider") != "unconfigured",
        },
        "avatar": {
            "active": _sanitize_cfg(av_cfg),
            "supported_providers": list(SUPPORTED_AVATAR_PROVIDERS),
            "ready": av_cfg.get("provider") != "unconfigured",
        },
        "image": inspect_image_provider(user_config_path=user_config_path),
        "pricing": ("配音、数字人、生图的结果里有 cost：这次大概花了多少（给创作者看的明细，不是扣费依据）。经 mediar 账号的写实扣的钱；"
                    "用自己的 key 时服务回了 cost_cny 就用它的，没回就按这里的单价估（人民币元，configure_providers 存）："
                    "tts 写 price_cny_per_1k_chars，avatar 写 price_cny_per_minute，image 写 price_cny_per_image。"),
    }
