"""Pluggable provider-agnostic TTS & Digital Human (Avatar) layer for mediar Studio.

Supports user BYOK credentials, Jarvis-managed configuration, and zero-API local/passthrough modes
without hardcoding any vendor keys or personal voice/avatar IDs.
"""
from studio.providers.avatar import generate_avatar, verify_avatar_lipsync
from studio.providers.config import (
    SUPPORTED_AVATAR_PROVIDERS,
    SUPPORTED_TTS_PROVIDERS,
    inspect_providers,
    resolve_provider_config,
    save_user_provider_config,
)
from studio.providers.tts import estimate_word_timings, synthesize_voice

__all__ = [
    "SUPPORTED_AVATAR_PROVIDERS",
    "SUPPORTED_TTS_PROVIDERS",
    "estimate_word_timings",
    "generate_avatar",
    "inspect_providers",
    "resolve_provider_config",
    "save_user_provider_config",
    "synthesize_voice",
    "verify_avatar_lipsync",
]
