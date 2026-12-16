"""Pluggable Provider-Agnostic TTS Engine with Unified Word-Level Timing Contract.

Every adapter outputs the exact same contract so downstream Edit IR, subtitles, cue->at_s alignment,
and FilmCraft `import_word_timing` never depend on any specific TTS vendor:
  {
    "ok": True,
    "provider": "...",
    "config_source": "call_override | user_byok | jarvis_managed | local_fallback",
    "audio_path": "/abs/path/voice.wav",
    "words_path": "/abs/path/voice.words.json",
    "duration_s": 12.34,
    "sample_rate": 48000,
    "timing_source": "provider_word_timestamps | provider_char_timestamps | estimated_by_clause",
    "words": [{"text": "...", "start": 0.0, "end": 0.35}, ...],
    "segments": [{"id": "s01", "text": "...", "start": 0.0, "end": 4.2, "duration_s": 4.2}],
    "cost": {...}   # 这次大概花了多少（studio.providers.cost 的一条记录，开发文档 G-2）
  }
"""
from __future__ import annotations

import base64
import json
import os
import re
import shutil
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from studio import ffmpeg_compat
from studio.providers import cost as cost_meter
from studio.providers.config import resolve_provider_config


def _probe_audio_duration(path: Path) -> float:
    out = ffmpeg_compat.check_output(
        [
            "ffprobe", "-v", "error", "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1", str(path),
        ],
        text=True,
    ).strip()
    return round(max(0.0, float(out or 0.0)), 3)


def _transcode_to_master_wav(src: Path, dst: Path, sample_rate: int = 48000) -> float:
    dst.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg_compat.run(
        [
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
            "-i", str(src), "-ac", "2", "-ar", str(sample_rate), "-c:a", "pcm_s16le",
            str(dst),
        ],
        check=True,
    )
    return _probe_audio_duration(dst)


def _tokenize_for_timing(text: str) -> List[str]:
    """Split mixed Chinese + English/number narration into atomic spoken tokens (never splits 'Token' or '2025')."""
    tokens = re.findall(r"[A-Za-z0-9]+(?:[.\-+/][A-Za-z0-9]+)*|[\u4e00-\u9fff]", str(text or ""))
    return [t for t in tokens if t.strip()]


def estimate_word_timings(text: str, duration_s: float, offset_s: float = 0.0) -> List[Dict[str, Any]]:
    """Estimate word-level timing proportionally across clauses & punctuation pauses when a TTS API doesn't return timestamps."""
    raw = str(text or "").strip()
    if not raw or duration_s <= 0:
        return []
    # Keep punctuation weights to model breath pauses accurately
    units = re.findall(r"[A-Za-z0-9]+(?:[.\-+/][A-Za-z0-9]+)*|[\u4e00-\u9fff]|[，,、；;：:。！？!?]", raw)
    if not units:
        return []

    weights: List[Tuple[str, float, bool]] = []
    for u in units:
        if u in "。！？!?":
            weights.append((u, 1.8, False))
        elif u in "，,、；;：:":
            weights.append((u, 0.9, False))
        elif re.match(r"^[A-Za-z0-9]", u):
            # English words / numbers take slightly longer than 1 CJK char
            weights.append((u, max(1.1, min(3.2, len(u) * 0.45)), True))
        else:
            weights.append((u, 1.0, True))

    total_w = sum(w for _, w, _ in weights) or 1.0
    lead = min(0.04, duration_s * 0.03)
    usable = max(0.05, duration_s - lead * 1.5)
    cur = offset_s + lead
    words: List[Dict[str, Any]] = []
    for tok, w, is_word in weights:
        span = usable * (w / total_w)
        if is_word:
            words.append({
                "text": tok,
                "start": round(cur, 3),
                "end": round(cur + span, 3),
            })
        cur += span
    return words


def _chars_alignment_to_words(alignment: Dict[str, Any], offset_s: float = 0.0) -> List[Dict[str, Any]]:
    """Convert ElevenLabs-style character alignment {characters, character_start_times_seconds, character_end_times_seconds} to unified words."""
    chars = alignment.get("characters") or []
    starts = alignment.get("character_start_times_seconds") or []
    ends = alignment.get("character_end_times_seconds") or []
    n = min(len(chars), len(starts), len(ends))
    if n == 0:
        return []

    words: List[Dict[str, Any]] = []
    buf = ""
    buf_s: Optional[float] = None
    buf_e: Optional[float] = None

    def flush():
        nonlocal buf, buf_s, buf_e
        if buf and buf_s is not None and buf_e is not None:
            words.append({"text": buf, "start": round(offset_s + buf_s, 3), "end": round(offset_s + buf_e, 3)})
        buf, buf_s, buf_e = "", None, None

    for i in range(n):
        ch = str(chars[i])
        st = float(starts[i])
        en = float(ends[i])
        if re.match(r"[\u4e00-\u9fff]", ch):
            flush()
            words.append({"text": ch, "start": round(offset_s + st, 3), "end": round(offset_s + en, 3)})
        elif re.match(r"[A-Za-z0-9._\-+]", ch):
            if buf_s is None:
                buf_s = st
            buf += ch
            buf_e = en
        else:
            flush()
    flush()
    return words


def _http_request(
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
        raise RuntimeError(f"TTS HTTP {exc.code} ({url}): {body}") from exc


def _extract_audio_from_json_payload(doc: Dict[str, Any], raw_out: Path, headers: Optional[Dict[str, str]] = None,
                                    meter: Optional[Dict[str, Any]] = None) -> Tuple[Path, Optional[List[Dict[str, Any]]], str]:
    """Handle common TTS JSON shapes (Jarvis gateway, ElevenLabs, MiniMax, custom_http)."""
    if meter is not None:
        reported = cost_meter.reported_cny(doc)
        if reported is not None:
            meter["reported_calls"] += 1
            meter["reported_cny"] += reported
    words: Optional[List[Dict[str, Any]]] = None
    timing_source = "estimated_by_clause"

    if isinstance(doc.get("words"), list) and doc["words"]:
        words = [
            {"text": str(w.get("text") or w.get("word") or ""), "start": round(float(w.get("start", 0.0)), 3), "end": round(float(w.get("end", 0.0)), 3)}
            for w in doc["words"]
            if str(w.get("text") or w.get("word") or "").strip()
        ]
        timing_source = "provider_word_timestamps"
    elif isinstance(doc.get("alignment"), dict):
        words = _chars_alignment_to_words(doc["alignment"])
        if words:
            timing_source = "provider_char_timestamps"

    # Extract audio bytes from base64 / hex / url
    b64 = doc.get("audio_base64") or doc.get("audio")
    if isinstance(b64, str) and b64.strip():
        s = b64.strip()
        if s.startswith("data:") and "," in s:
            s = s.split(",", 1)[1]
        # MiniMax returns hex string under data.audio
        raw_bytes = base64.b64decode(s)
        raw_out.write_bytes(raw_bytes)
        return raw_out, words, timing_source

    if isinstance(doc.get("data"), dict):
        d = doc["data"]
        if isinstance(d.get("audio"), str) and d["audio"].strip():
            raw_hex = d["audio"].strip()
            try:
                raw_out.write_bytes(bytes.fromhex(raw_hex))
            except ValueError:
                raw_out.write_bytes(base64.b64decode(raw_hex))
            return raw_out, words, timing_source
        if isinstance(d.get("audio_url"), str):
            data, _ = _http_request(d["audio_url"], method="GET", headers=headers)
            raw_out.write_bytes(data)
            return raw_out, words, timing_source

    audio_url = doc.get("audio_url") or doc.get("url")
    if isinstance(audio_url, str) and audio_url.strip():
        data, _ = _http_request(audio_url.strip(), method="GET", headers=headers)
        raw_out.write_bytes(data)
        return raw_out, words, timing_source

    raise RuntimeError(f"TTS 响应中未找到音频字段（期望 audio_base64 / audio_url / data.audio），收到 keys={sorted(doc.keys())}")


def _synth_single_text(text: str, out_wav: Path, cfg: Dict[str, Any], **kw: Any) -> Tuple[float, List[Dict[str, Any]], str]:
    """调一次配音；这一次失败了就不记这次的调用和字数（服务报错一般不收钱），已经成功的几次照记。"""
    meter = kw.get("meter")
    before = {k: meter[k] for k in ("calls", "chars", "all_chars")} if meter is not None else None
    try:
        return _synth_single_text_raw(text, out_wav, cfg, **kw)
    except Exception:
        if meter is not None and before is not None:
            meter.update(before)
        raise


def _synth_single_text_raw(
    text: str,
    out_wav: Path,
    cfg: Dict[str, Any],
    *,
    speed: float = 1.0,
    language: str = "zh",
    sample_rate: int = 48000,
    meter: Optional[Dict[str, Any]] = None,
) -> Tuple[float, List[Dict[str, Any]], str]:
    """meter（_new_meter()）：调了付费的服务就记一次调用和字数，服务回了金额也记下。"""
    prov = str(cfg.get("provider") or "unconfigured").lower()
    if prov == "unconfigured":
        raise RuntimeError(
            "未配置任何 TTS Provider（也未传 audio_path）。"
            "请传入自己的 API（provider_config）或在 ~/.mediar/providers.json / 环境变量 MEDIAR_TTS_* 配置，"
            "或接入贾维斯配置（JARVIS_API_BASE + JARVIS_API_KEY / JARVIS_PROVIDERS_CONFIG）。"
        )

    if meter is not None:
        meter["all_chars"] += _billable_chars(text)
    with tempfile.TemporaryDirectory(prefix="mediar_tts_seg_") as td:
        tdir = Path(td)
        if prov == "passthrough":
            src = Path(str(cfg.get("audio_path") or "")).expanduser().resolve()
            if not src.is_file():
                raise FileNotFoundError(f"passthrough TTS 音频不存在：{src}")
            dur = _transcode_to_master_wav(src, out_wav, sample_rate=sample_rate)
            words = cfg.get("words")
            if not words and cfg.get("words_json_path"):
                wp = Path(str(cfg["words_json_path"])).expanduser()
                if wp.is_file():
                    raw_w = json.loads(wp.read_text(encoding="utf-8"))
                    words = raw_w.get("words", raw_w) if isinstance(raw_w, dict) else raw_w
            if isinstance(words, list) and words:
                return dur, words, "provider_word_timestamps"
            return dur, estimate_word_timings(text, dur), "estimated_by_clause"

        if prov == "local_say":
            if not shutil.which("say"):
                raise RuntimeError("local_say 仅支持 macOS（未检测到 `say` 命令）")
            voice = str(cfg.get("voice_id") or cfg.get("voice") or ("Tingting" if language.startswith("zh") else "Samantha"))
            wpm = max(120, min(320, int(round(205 * float(speed or 1.0)))))
            aiff = tdir / "seg.aiff"
            ffmpeg_compat.run(["say", "-v", voice, "-r", str(wpm), "-o", str(aiff), text], check=True)
            dur = _transcode_to_master_wav(aiff, out_wav, sample_rate=sample_rate)
            return dur, estimate_word_timings(text, dur), "estimated_by_clause"

        api_base = str(cfg.get("api_base") or "").rstrip("/")
        api_key = str(cfg.get("api_key") or "").strip()
        extra_headers = dict(cfg.get("headers") or {}) if isinstance(cfg.get("headers"), dict) else {}
        if meter is not None and prov not in cost_meter.FREE_PROVIDERS["tts"]:
            meter["calls"] += 1
            meter["chars"] += _billable_chars(text)

        if prov == "jarvis":
            if not api_base:
                raise RuntimeError("Jarvis TTS 缺少 api_base（请设置 JARVIS_API_BASE 或 JARVIS_PROVIDERS_CONFIG）")
            endpoint = str(cfg.get("endpoint") or "/v1/tts/synthesize")
            url = endpoint if endpoint.startswith("http") else f"{api_base}/{endpoint.lstrip('/')}"
            headers = {**extra_headers}
            if api_key:
                headers.setdefault("Authorization", f"Bearer {api_key}")
            payload = {
                "text": text,
                "voice_id": cfg.get("voice_id") or "",
                "model": cfg.get("model") or "",
                "speed": float(speed or 1.0),
                "language": language,
                "format": "wav",
                "return_timestamps": True,
                **(cfg.get("extra_payload") or {}),
            }
            body, ctype = _http_request(url, headers=headers, json_body=payload)
            if "json" in ctype or body.lstrip().startswith(b"{"):
                raw_file, words, tsrc = _extract_audio_from_json_payload(json.loads(body.decode("utf-8")), tdir / "raw.bin", headers=headers, meter=meter)
            else:
                raw_file = tdir / "raw.audio"
                raw_file.write_bytes(body)
                words, tsrc = None, "estimated_by_clause"
            dur = _transcode_to_master_wav(raw_file, out_wav, sample_rate=sample_rate)
            return dur, (words or estimate_word_timings(text, dur)), tsrc

        if prov == "openai_compatible":
            base = api_base or "https://api.openai.com"
            endpoint = str(cfg.get("endpoint") or "/v1/audio/speech")
            url = endpoint if endpoint.startswith("http") else f"{base}/{endpoint.lstrip('/')}"
            headers = {**extra_headers}
            if api_key:
                headers.setdefault("Authorization", f"Bearer {api_key}")
            payload = {
                "model": cfg.get("model") or "gpt-4o-mini-tts",
                "input": text,
                "voice": cfg.get("voice_id") or cfg.get("voice") or "alloy",
                "speed": float(speed or 1.0),
                "response_format": str(cfg.get("response_format") or "wav"),
                **(cfg.get("extra_payload") or {}),
            }
            body, ctype = _http_request(url, headers=headers, json_body=payload)
            if "json" in ctype or body.lstrip().startswith(b"{"):
                raw_file, words, tsrc = _extract_audio_from_json_payload(json.loads(body.decode("utf-8")), tdir / "raw.bin", headers=headers, meter=meter)
            else:
                raw_file = tdir / "raw.audio"
                raw_file.write_bytes(body)
                words, tsrc = None, "estimated_by_clause"
            dur = _transcode_to_master_wav(raw_file, out_wav, sample_rate=sample_rate)
            return dur, (words or estimate_word_timings(text, dur)), tsrc

        if prov == "elevenlabs":
            voice_id = str(cfg.get("voice_id") or "").strip()
            if not api_key or not voice_id:
                raise RuntimeError("ElevenLabs BYOK 适配器需要用户提供 api_key 与 voice_id（mediar 不写死任何个人音色 ID）")
            base = api_base or "https://api.elevenlabs.io"
            url = f"{base}/v1/text-to-speech/{voice_id}/with-timestamps?output_format=mp3_44100_128"
            headers = {"xi-api-key": api_key, **extra_headers}
            payload = {
                "text": text,
                "model_id": cfg.get("model") or "eleven_multilingual_v2",
                "language_code": language,
                "voice_settings": {
                    "stability": float(cfg.get("stability", 0.46)),
                    "similarity_boost": float(cfg.get("similarity_boost", 0.80)),
                    "speed": round(max(0.70, min(1.20, float(speed or 1.0))), 3),
                },
            }
            body, _ = _http_request(url, headers=headers, json_body=payload)
            doc = json.loads(body.decode("utf-8"))
            raw_file, words, tsrc = _extract_audio_from_json_payload(doc, tdir / "raw.mp3", meter=meter)
            dur = _transcode_to_master_wav(raw_file, out_wav, sample_rate=sample_rate)
            return dur, (words or estimate_word_timings(text, dur)), tsrc

        if prov == "minimax":
            voice_id = str(cfg.get("voice_id") or "").strip()
            if not api_key or not voice_id:
                raise RuntimeError("MiniMax BYOK 适配器需要用户提供 api_key 与 voice_id（可选 group_id）")
            base = api_base or "https://api.minimax.chat"
            group_id = str(cfg.get("group_id") or "").strip()
            url = f"{base}/v1/t2a_v2" + (f"?GroupId={group_id}" if group_id else "")
            headers = {"Authorization": f"Bearer {api_key}", **extra_headers}
            payload = {
                "model": cfg.get("model") or "speech-02-hd",
                "text": text,
                "voice_setting": {"voice_id": voice_id, "speed": float(speed or 1.0)},
                "audio_setting": {"sample_rate": sample_rate, "format": "mp3"},
            }
            body, _ = _http_request(url, headers=headers, json_body=payload)
            doc = json.loads(body.decode("utf-8"))
            raw_file, words, tsrc = _extract_audio_from_json_payload(doc, tdir / "raw.mp3", meter=meter)
            dur = _transcode_to_master_wav(raw_file, out_wav, sample_rate=sample_rate)
            return dur, (words or estimate_word_timings(text, dur)), tsrc

        if prov == "custom_http":
            url = str(cfg.get("url") or api_base).strip()
            if not url:
                raise RuntimeError("custom_http TTS 需要提供 url 或 api_base")
            headers = {**extra_headers}
            if api_key:
                headers.setdefault("Authorization", f"Bearer {api_key}")
            text_key = str(cfg.get("text_field") or "text")
            payload = {
                text_key: text,
                **({"voice_id": cfg["voice_id"]} if cfg.get("voice_id") else {}),
                **({"model": cfg["model"]} if cfg.get("model") else {}),
                "speed": float(speed or 1.0),
                **(cfg.get("extra_payload") or {}),
            }
            body, ctype = _http_request(url, method=str(cfg.get("method") or "POST"), headers=headers, json_body=payload)
            if "json" in ctype or body.lstrip().startswith(b"{"):
                raw_file, words, tsrc = _extract_audio_from_json_payload(json.loads(body.decode("utf-8")), tdir / "raw.bin", headers=headers, meter=meter)
            else:
                raw_file = tdir / "raw.audio"
                raw_file.write_bytes(body)
                words, tsrc = None, "estimated_by_clause"
            dur = _transcode_to_master_wav(raw_file, out_wav, sample_rate=sample_rate)
            return dur, (words or estimate_word_timings(text, dur)), tsrc

        raise ValueError(f"不支持的 TTS provider: {prov}")


def _billable_chars(text: str) -> int:
    """按字计费的服务大多按字符数算：不算空白。"""
    return len(re.sub(r"\s+", "", text or ""))


def _new_meter() -> Dict[str, Any]:
    return {"calls": 0, "chars": 0, "all_chars": 0, "reported_calls": 0, "reported_cny": 0.0}


def _record_cost(cfg: Dict[str, Any], meter: Dict[str, Any]) -> Dict[str, Any]:
    """整次配音的花费：每段都回了金额才用服务的金额，不然按字数和配置的单价估；一段都没调付费服务（直通、本机）就是不花钱。"""
    if meter["calls"] == 0:
        entry = cost_meter.make_entry("tts", {**cfg, "provider": "passthrough"}, units=meter["all_chars"])
        entry["provider"] = str(cfg.get("provider") or "")
    else:
        reported = meter["reported_cny"] if meter["reported_calls"] == meter["calls"] else None
        entry = cost_meter.make_entry("tts", cfg, units=meter["chars"], reported=reported, model=cfg.get("model") or None)
    return cost_meter.record(entry)


def estimate_natural_duration_s(text: str) -> float:
    """按中英字数与标点停顿估算 1.0x 语速下的自然口播时长（秒）。"""
    raw = str(text or "").strip()
    if not raw:
        return 0.0
    cjk = len(re.findall(r"[\u4e00-\u9fff]", raw))
    en_words = len(re.findall(r"[A-Za-z0-9]+(?:[.\-+/][A-Za-z0-9]+)*", raw))
    major_p = len(re.findall(r"[。！？!?；;\n]", raw))
    minor_p = len(re.findall(r"[，,、：:]", raw))
    return round(cjk / 4.25 + en_words * 0.38 + major_p * 0.36 + minor_p * 0.16 + 0.35, 2)


def _fit_speed_for_target(
    full_text: str,
    target_s: Optional[float],
    req_speed: Optional[float],
    provider: str,
    extra_gap_s: float = 0.0,
) -> Tuple[float, Optional[Dict[str, Any]]]:
    base_spd = float(req_speed if req_speed is not None else 1.0)
    if (provider or "").lower() == "elevenlabs":
        # 服务只收 0.70–1.20：超出的发出去也是被压回这个范围，报的语速要和实际发出去的一样
        base_spd = max(0.70, min(1.20, base_spd))
    if not target_s or float(target_s) <= 0:
        return base_spd, None
    tgt = float(target_s)
    usable_tgt = max(1.0, tgt - max(0.0, extra_gap_s))
    est_1x = estimate_natural_duration_s(full_text)
    if est_1x <= 0.1:
        return base_spd, None
    prov = (provider or "").lower()
    lo_spd, hi_spd = (0.75, 1.20) if prov == "elevenlabs" else (0.80, 1.45)
    raw_spd = est_1x / usable_tgt
    chosen = base_spd if (req_speed is not None and abs(base_spd - 1.0) > 1e-3) else round(max(lo_spd, min(hi_spd, raw_spd)), 2)
    est_at_chosen = round(est_1x / max(0.5, chosen) + max(0.0, extra_gap_s), 2)
    rec_chars = max(10, int(round(usable_tgt * 4.25 * hi_spd * 0.90)))
    cur_chars = _billable_chars(full_text)
    need_trim = est_at_chosen > tgt * 1.06 and cur_chars > rec_chars
    hint = (
        f"文案约 {cur_chars} 字，按最大自然语速 {hi_spd}x 预计仍约 {est_at_chosen}s（目标 {tgt}s），建议精简至 ≤{rec_chars} 字"
        if need_trim
        else f"已按目标时长 {tgt}s 自动匹配语速 {chosen}x（1.0x 自然估算 {est_1x}s）"
    )
    return chosen, {
        "target_duration_s": round(tgt, 2),
        "estimated_1x_s": est_1x,
        "applied_speed": chosen,
        "recommended_max_chars": rec_chars,
        "needs_script_trim": bool(need_trim),
        "hint": hint,
    }


_SPOKEN_CHAR_RE = re.compile(r"[0-9A-Za-z\u3400-\u9fff]")


def _split_words_to_segments(words: List[Dict[str, Any]], seg_list: List[Dict[str, Any]], dur: float) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """一条录音的逐词时间按各段稿子的字数分给各段（数字、汉字、字母算字，标点不算）。"""
    bounds: List[int] = []
    acc = 0
    for sg in seg_list:
        acc += len(_SPOKEN_CHAR_RE.findall(str(sg.get("text") or "")))
        bounds.append(acc)
    total = max(1, acc)
    spoken = sum(len(_SPOKEN_CHAR_RE.findall(str(w.get("text", w.get("word")) or ""))) for w in words) or 1
    ids = [str(sg.get("id") or f"s{k + 1:02d}") for k, sg in enumerate(seg_list)]
    out: List[Dict[str, Any]] = []
    pos = 0
    for w in words:
        n = len(_SPOKEN_CHAR_RE.findall(str(w.get("text", w.get("word")) or "")))
        # 录音转写的字数和稿子不完全一样时按比例换算
        at = pos * total / spoken
        k = next((i for i, b in enumerate(bounds) if at < b), len(bounds) - 1)
        out.append({
            "text": w.get("text", w.get("word")),
            "start": round(float(w.get("start", 0.0)), 3),
            "end": round(float(w.get("end", w.get("start", 0.0))), 3),
            "scene_id": ids[k],
        })
        pos += n
    seg_meta: List[Dict[str, Any]] = []
    for k, sid in enumerate(ids):
        mine = [w for w in out if w["scene_id"] == sid]
        start = 0.0 if k == 0 else (mine[0]["start"] if mine else (seg_meta[-1]["end"] if seg_meta else 0.0))
        end = mine[-1]["end"] if mine else start
        if k == len(ids) - 1:
            end = max(end, float(dur))
        seg_meta.append({"id": sid, "text": str(seg_list[k].get("text") or ""), "start": round(start, 3), "end": round(end, 3), "duration_s": round(end - start, 3)})
    return out, seg_meta


def _synthesize_voice(
    *,
    _meter: Dict[str, Any],
    out_path: Path,
    text: str = "",
    segments: Optional[Sequence[Dict[str, Any]]] = None,
    provider_config: Optional[Dict[str, Any]] = None,
    speed: float = 1.0,
    target_duration_s: Optional[float] = None,
    language: str = "zh",
    gap_s: float = 0.16,
    sample_rate: int = 48000,
    user_config_path: Optional[Path] = None,
    jarvis_config_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Synthesize full or scene-segmented voiceover via resolved BYOK / Jarvis / local TTS provider."""
    cfg = resolve_provider_config(
        "tts",
        provider_config,
        user_config_path=user_config_path,
        jarvis_config_path=jarvis_config_path,
    )
    out_wav = Path(out_path).expanduser().resolve()
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    words_path = Path(str(out_wav) + ".words.json")

    seg_list = [s for s in (segments or []) if str(s.get("text") or "").strip()]
    joined_txt = "。".join(str(s["text"]).strip() for s in seg_list) if seg_list else str(text or "")
    extra_gaps = max(0, len(seg_list) - 1) * float(gap_s) if seg_list else 0.0
    eff_speed, fit_meta = _fit_speed_for_target(joined_txt, target_duration_s, speed, str(cfg.get("provider") or ""), extra_gaps)

    meter = _meter
    meter["cfg"] = cfg
    if not seg_list:
        if not str(text or "").strip() and cfg.get("provider") != "passthrough":
            raise ValueError("必须提供 text 或 segments 才能合成配音")
        dur, words, tsrc = _synth_single_text(
            str(text or ""), out_wav, cfg, speed=eff_speed, language=language, sample_rate=sample_rate, meter=meter
        )
        # Local zero-cost `local_say` second-pass fine calibration when target_duration_s is requested
        if fit_meta is not None and str(cfg.get("provider") or "").lower() == "local_say" and dur > 0.2:
            tgt_s = float(fit_meta["target_duration_s"])
            if abs(dur - tgt_s) / max(1.0, tgt_s) > 0.06 and abs(float(speed or 1.0) - 1.0) <= 1e-3:
                refined = round(max(0.78, min(1.52, eff_speed * (dur / tgt_s))), 2)
                if abs(refined - eff_speed) >= 0.04:
                    eff_speed = refined
                    fit_meta["applied_speed"] = eff_speed
                    dur, words, tsrc = _synth_single_text(
                        str(text or ""), out_wav, cfg, speed=eff_speed, language=language, sample_rate=sample_rate, meter=meter
                    )
        if fit_meta is not None:
            fit_meta["actual_duration_s"] = dur
        seg_meta = [{"id": "s01", "text": str(text or ""), "start": 0.0, "end": dur, "duration_s": dur}]
        words_path.write_text(json.dumps({"words": words, "segments": seg_meta, "timing_source": tsrc}, ensure_ascii=False, indent=2), encoding="utf-8")
        return {
            "ok": True,
            "provider": cfg["provider"],
            "config_source": cfg["config_source"],
            "audio_path": str(out_wav),
            "words_path": str(words_path),
            "duration_s": dur,
            "applied_speed": eff_speed,
            **({"duration_fit": fit_meta} if fit_meta else {}),
            "sample_rate": sample_rate,
            "timing_source": tsrc,
            "words": words,
            "segments": seg_meta,
            "cost": _record_cost(cfg, meter),
        }

    if str(cfg.get("provider") or "").lower() == "passthrough" and not any(sg.get("audio_path") for sg in seg_list):
        # 一整条现成的录音配好几幕：只读一遍，按字数把每个词分给各幕（逐幕再读一遍会把整条录音重复 N 次）
        dur, words, tsrc = _synth_single_text(joined_txt, out_wav, cfg, speed=eff_speed, language=language, sample_rate=sample_rate, meter=meter)
        all_words, seg_meta = _split_words_to_segments(words, seg_list, dur)
        words_path.write_text(json.dumps({"words": all_words, "segments": seg_meta, "timing_source": tsrc}, ensure_ascii=False, indent=2), encoding="utf-8")
        return {
            "ok": True,
            "provider": cfg["provider"],
            "config_source": cfg["config_source"],
            "audio_path": str(out_wav),
            "words_path": str(words_path),
            "duration_s": dur,
            "applied_speed": eff_speed,
            "sample_rate": sample_rate,
            "timing_source": tsrc,
            "words": all_words,
            "segments": seg_meta,
            "cost": _record_cost(cfg, meter),
        }

    # Multi-segment mode: synthesize per scene & concatenate with clean silence padding
    with tempfile.TemporaryDirectory(prefix="mediar_tts_concat_") as td:
        tdir = Path(td)
        wav_files: List[Path] = []
        all_words: List[Dict[str, Any]] = []
        seg_meta: List[Dict[str, Any]] = []
        cursor = 0.0
        timing_sources: set[str] = set()

        gap_wav: Optional[Path] = None
        if gap_s > 0.01:
            gap_wav = tdir / "gap.wav"
            ffmpeg_compat.run(
                [
                    "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                    "-f", "lavfi", "-i", f"anullsrc=r={sample_rate}:cl=stereo",
                    "-t", f"{gap_s:.3f}", "-c:a", "pcm_s16le", str(gap_wav),
                ],
                check=True,
            )

        for idx, seg in enumerate(seg_list):
            sid = str(seg.get("id") or f"s{idx + 1:02d}")
            stext = str(seg["text"]).strip()
            swav = tdir / f"{idx:03d}_{sid}.wav"
            seg_cfg = dict(cfg)
            if seg.get("audio_path"):
                seg_cfg = {**seg_cfg, "provider": "passthrough", "audio_path": seg["audio_path"]}
            sdur, swords, tsrc = _synth_single_text(
                stext, swav, seg_cfg, speed=float(seg.get("speed") or eff_speed), language=language, sample_rate=sample_rate, meter=meter
            )
            timing_sources.add(tsrc)
            for w in swords:
                all_words.append({
                    "text": w["text"],
                    "start": round(cursor + float(w["start"]), 3),
                    "end": round(cursor + float(w["end"]), 3),
                    "scene_id": sid,
                })
            seg_meta.append({
                "id": sid,
                "text": stext,
                "start": round(cursor, 3),
                "end": round(cursor + sdur, 3),
                "duration_s": round(sdur, 3),
            })
            wav_files.append(swav)
            cursor += sdur
            if gap_wav is not None and idx < len(seg_list) - 1:
                wav_files.append(gap_wav)
                cursor += gap_s

        concat_txt = tdir / "concat.txt"
        concat_txt.write_text(
            "\n".join(f"file '{str(p).replace(chr(39), chr(39) + chr(92) + chr(39) + chr(39))}'" for p in wav_files) + "\n",
            encoding="utf-8",
        )
        ffmpeg_compat.run(
            [
                "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                "-f", "concat", "-safe", "0", "-i", str(concat_txt),
                "-ac", "2", "-ar", str(sample_rate), "-c:a", "pcm_s16le",
                str(out_wav),
            ],
            check=True,
        )
        total_dur = _probe_audio_duration(out_wav)

    final_tsrc = (
        "provider_word_timestamps" if timing_sources == {"provider_word_timestamps"}
        else "provider_char_timestamps" if timing_sources <= {"provider_word_timestamps", "provider_char_timestamps"}
        else "estimated_by_clause"
    )
    words_path.write_text(
        json.dumps({"words": all_words, "segments": seg_meta, "timing_source": final_tsrc}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    if fit_meta is not None:
        fit_meta["actual_duration_s"] = total_dur
    return {
        "ok": True,
        "provider": cfg["provider"],
        "config_source": cfg["config_source"],
        "audio_path": str(out_wav),
        "words_path": str(words_path),
        "duration_s": total_dur,
        "applied_speed": eff_speed,
        **({"duration_fit": fit_meta} if fit_meta else {}),
        "sample_rate": sample_rate,
        "timing_source": final_tsrc,
        "words": all_words,
        "segments": seg_meta,
        "cost": _record_cost(cfg, meter),
    }


def synthesize_voice(**kwargs: Any) -> Dict[str, Any]:
    """Synthesize full or scene-segmented voiceover via resolved BYOK / Jarvis / local TTS provider.

    参数同 ``_synthesize_voice``。多段配音中途有一段失败时，前面已经成功的付费调用照样记一笔花费再把错误往外抛，
    这样报错里能告诉创作者已经花了多少。
    """
    meter = _new_meter()
    try:
        return _synthesize_voice(_meter=meter, **kwargs)
    except Exception:
        if meter["calls"] > 0 and isinstance(meter.get("cfg"), dict):
            _record_cost(meter["cfg"], meter)
        raise
