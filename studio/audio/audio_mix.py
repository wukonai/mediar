"""Studio audio mastering & mixing pipeline with beat-anchored SFX and EBU R128 loudness normalization.

Features:
  - Voice chain: 3:1 compressor (-24 dBFS, 5ms/120ms) + -3 dB hard limiter
  - BGM bed: constant -20.5 dB under voice (no pumping) + optional +14 dB outro lift & fade,
             or full clean -15 LUFS mastering when no voiceover is provided
  - Event-anchored SFX track: precise millisecond placement via ffmpeg adelay + amix
  - Final EBU R128 loudness mastering to -12.0 LUFS / -1.5 dBTP
"""
from __future__ import annotations

import json
import re
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional

from studio import ffmpeg_compat
from studio.audio.bgm_synth import synthesize_bgm
from studio.audio.sfx_synth import ensure_sfx_pack

VOICE_COMP = "acompressor=threshold=-24dB:ratio=3:attack=5:release=120:makeup=1"
LUFS_TARGET = -12.0
BGM_REL_DB = -20.5
OUTRO_LIFT_DB = 14.0


def measure_loudness(path: Path) -> Dict[str, float]:
    r = ffmpeg_compat.run(
        ["ffmpeg", "-hide_banner", "-nostats", "-i", str(path), "-af", "ebur128=peak=true", "-f", "null", "-"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    txt = r.stderr or ""
    lufs_m = re.findall(r"\bI:\s*(-?\d+(?:\.\d+)?)\s*LUFS", txt)
    peak_m = re.findall(r"\bPeak:\s*(-?\d+(?:\.\d+)?)\s*dBFS", txt)
    lra_m = re.findall(r"\bLRA:\s*(-?\d+(?:\.\d+)?)\s*LU", txt)
    return {
        "lufs": float(lufs_m[-1]) if lufs_m else -24.0,
        "true_peak_db": float(peak_m[-1]) if peak_m else -3.0,
        "lra": float(lra_m[-1]) if lra_m else 0.0,
    }


def _probe_duration(path: Path) -> float:
    r = ffmpeg_compat.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
        capture_output=True,
        text=True,
        check=True,
    )
    return float(r.stdout.strip() or 0.0)


def mix_studio_audio(
    out_path: Path,
    duration_s: float,
    *,
    voice_path: Optional[Path] = None,
    bgm_path: Optional[Path] = None,
    bgm_mood: str = "apple_clean",
    bgm_rel_db: float = BGM_REL_DB,
    sfx_events: Optional[List[Dict[str, Any]]] = None,
    sfx_gain_db: float = -12.0,
    lufs_target: float = LUFS_TARGET,
    lra_target: Optional[float] = None,
    duck_bgm: bool = False,
    drop_events: Optional[List[Dict[str, Any]]] = None,
    work_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    out_path = Path(out_path).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_ctx = tempfile.TemporaryDirectory(prefix="mediar_audio_") if work_dir is None else None
    wdir = Path(tmp_ctx.name) if tmp_ctx else Path(work_dir)
    wdir.mkdir(parents=True, exist_ok=True)

    try:
        total = max(1.0, float(duration_s))
        inputs: List[str] = []
        filter_parts: List[str] = []
        mix_labels: List[str] = []
        bed_inputs: List[str] = []
        bed_filters: List[str] = []
        bed_labels: List[str] = []
        idx = 0
        bidx = 0

        has_voice = bool(voice_path and Path(voice_path).is_file())
        v_lufs = -16.0
        v_clean_path: Optional[Path] = None
        # Cinema / humanities worlds preserve wider dynamic range (LRA >= 8 LU -> gentler 2:1 compressor)
        eff_lra = float(lra_target) if lra_target is not None else 6.0
        voice_chain = (
            "acompressor=threshold=-22dB:ratio=2:attack=8:release=160:makeup=1"
            if eff_lra >= 8.0
            else VOICE_COMP
        )

        # 1. Voiceover track
        use_duck = bool(has_voice and duck_bgm)
        if has_voice:
            v_clean = wdir / "voice_stem.wav"
            ffmpeg_compat.run(
                [
                    "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                    "-i", str(voice_path),
                    "-af", f"{voice_chain},alimiter=limit=-3dB:level=false,apad=whole_dur={total:.3f}",
                    "-t", f"{total:.3f}", "-ar", "48000", "-ac", "2",
                    str(v_clean),
                ],
                check=True,
            )
            v_clean_path = v_clean.resolve()
            v_lufs = measure_loudness(v_clean)["lufs"]
            inputs += ["-i", str(v_clean)]
            if use_duck:
                filter_parts.append(f"[{idx}:a]aformat=sample_rates=48000:channel_layouts=stereo,asplit=2[v0][v_sc]")
            else:
                filter_parts.append(f"[{idx}:a]aformat=sample_rates=48000:channel_layouts=stereo[v0]")
            mix_labels.append("[v0]")
            idx += 1

        # 2. BGM track (user-supplied, explicit zero-BGM pure speech, or procedurally generated warm ambient bed)
        no_bgm = (not (bgm_path and Path(bgm_path).is_file())) and str(bgm_mood or "").strip().lower() in (
            "none", "off", "zero", "silent", "pure_speech"
        )
        if no_bgm:
            bed_wav = wdir / "bgm_silent.wav"
            ffmpeg_compat.run(
                [
                    "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                    "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo",
                    "-t", f"{total:.3f}", "-ar", "48000", "-ac", "2",
                    str(bed_wav),
                ],
                check=True,
            )
        elif bgm_path and Path(bgm_path).is_file():
            bgm_src = Path(bgm_path)
            src_dur = _probe_duration(bgm_src)
            bed_wav = wdir / "bgm_bed.wav"
            cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error"]
            if src_dur < total + 0.5:
                cmd += ["-stream_loop", "-1"]
            cmd += [
                "-i", str(bgm_src),
                "-t", f"{total:.3f}",
                "-af", f"afade=t=in:st=0:d=0.45,afade=t=out:st={max(0.0, total - 1.1):.3f}:d=1.1",
                "-ar", "48000", "-ac", "2",
                str(bed_wav),
            ]
            ffmpeg_compat.run(cmd, check=True)
        else:
            bed_wav = synthesize_bgm(bgm_mood, total, wdir / f"bgm_{bgm_mood}.wav")

        valid_drops: List[tuple[float, float]] = []
        for de in (drop_events or []):
            try:
                at_s = float(de.get("at_s", -1.0))
            except (TypeError, ValueError):
                continue
            d_dur = max(0.05, min(3.0, float(de.get("dur_s", 0.4))))
            if 0.0 <= at_s < total - 0.05:
                valid_drops.append((round(at_s, 3), round(min(total, at_s + d_dur), 3)))
        drop_chain = "".join(
            f",volume=enable='between(t,{a:.3f},{b:.3f})':volume=0" for a, b in valid_drops
        )

        if no_bgm:
            bed_lufs = -96.0
            bgm_gain = -96.0
        else:
            bed_lufs = measure_loudness(bed_wav)["lufs"]
            target_bgm_lufs = (v_lufs + bgm_rel_db) if has_voice else (lufs_target - 2.5)
            bgm_gain = max(-36.0, min(18.0, target_bgm_lufs - bed_lufs))
        inputs += ["-i", str(bed_wav)]
        if use_duck:
            filter_parts.append(
                f"[{idx}:a]volume={bgm_gain:.2f}dB{drop_chain},aformat=sample_rates=48000:channel_layouts=stereo[b_pre];"
                f"[b_pre][v_sc]sidechaincompress=threshold=0.03:ratio=4:attack=30:release=320[b0]"
            )
        else:
            filter_parts.append(
                f"[{idx}:a]volume={bgm_gain:.2f}dB{drop_chain},aformat=sample_rates=48000:channel_layouts=stereo[b0]"
            )
        mix_labels.append("[b0]")
        idx += 1

        bed_inputs += ["-i", str(bed_wav)]
        bed_filters.append(
            f"[{bidx}:a]volume={bgm_gain:.2f}dB{drop_chain},aformat=sample_rates=48000:channel_layouts=stereo[bb_pre]"
        )
        bidx += 1
        if use_duck and v_clean_path is not None:
            bed_inputs += ["-i", str(v_clean_path)]
            bed_filters.append(
                f"[{bidx}:a]aformat=sample_rates=48000:channel_layouts=stereo[bv_sc];"
                f"[bb_pre][bv_sc]sidechaincompress=threshold=0.03:ratio=4:attack=30:release=320[bb0]"
            )
            bidx += 1
        else:
            bed_filters.append("[bb_pre]anull[bb0]")
        bed_labels.append("[bb0]")

        # 3. Beat / event-anchored SFX events
        def _ev_at(e: Any) -> float:
            try:
                return float((e or {}).get("at_s", -1.0))
            except (TypeError, ValueError):
                return -1.0
        valid_events = [e for e in (sfx_events or []) if 0.0 <= _ev_at(e) < total - 0.05]
        if valid_events:
            sfx_pack = ensure_sfx_pack(wdir / "sfx_pack")
            for k, ev in enumerate(valid_events[:48]):
                sfx_name = str(ev.get("sfx") or "pop_subtle")
                if sfx_name not in sfx_pack:
                    sfx_name = "pop_subtle"
                delay_ms = max(0, int(round(float(ev["at_s"]) * 1000)))
                ev_gain = float(ev.get("gain_db", sfx_gain_db))
                if not has_voice:
                    ev_gain -= 2.5
                inputs += ["-i", str(sfx_pack[sfx_name])]
                lbl = f"[s{k}]"
                filter_parts.append(
                    f"[{idx}:a]volume={ev_gain:.2f}dB,adelay={delay_ms}|{delay_ms},apad=whole_dur={total:.3f},atrim=0:{total:.3f}[s{k}]"
                )
                mix_labels.append(lbl)
                idx += 1

                bed_inputs += ["-i", str(sfx_pack[sfx_name])]
                bed_filters.append(
                    f"[{bidx}:a]volume={ev_gain:.2f}dB,adelay={delay_ms}|{delay_ms},apad=whole_dur={total:.3f},atrim=0:{total:.3f}[bs{k}]"
                )
                bed_labels.append(f"[bs{k}]")
                bidx += 1

        # 4. Combine & master to target LUFS + LRA
        pre_master = wdir / "pre_master.wav"
        fc = ";".join(filter_parts) + f";{''.join(mix_labels)}amix=inputs={len(mix_labels)}:duration=longest:dropout_transition=0:normalize=0,alimiter=limit=-1.5dB:level=false[mix]"
        ffmpeg_compat.run(
            [
                "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                *inputs,
                "-filter_complex", fc,
                "-map", "[mix]",
                "-t", f"{total:.3f}", "-ar", "48000", "-ac", "2",
                str(pre_master),
            ],
            check=True,
        )

        # Loudness calibration pass honoring both LUFS target and world LRA target
        pre_stats = measure_loudness(pre_master)
        desired = lufs_target if has_voice else (lufs_target - 2.0)
        delta_db = max(-18.0, min(18.0, desired - pre_stats["lufs"]))
        if lra_target is not None:
            lra_clamped = max(3.0, min(14.0, eff_lra))
            af_final = f"loudnorm=I={desired:.1f}:LRA={lra_clamped:.1f}:TP=-1.5:linear=true"
        else:
            af_final = f"volume={delta_db:.2f}dB,alimiter=limit=-1.5dB:level=false"
        if out_path.suffix.lower() in (".m4a", ".aac"):
            codec_args = ["-c:a", "aac", "-b:a", "192k"]
        else:
            codec_args = ["-c:a", "pcm_s16le"]
        ffmpeg_compat.run(
            [
                "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                "-i", str(pre_master),
                "-af", af_final,
                "-ar", "48000", "-ac", "2",
                *codec_args,
                str(out_path),
            ],
            check=True,
        )

        # 5. Export separate BGM + SFX bed stem (and calibrated voice stem) for true multi-track .fcproj (A1/A2)
        bed_stem_path: Optional[Path] = None
        if work_dir is not None:
            bed_stem = wdir / "bgm_sfx_stem.wav"
            if len(bed_labels) == 1:
                fc_bed = ";".join(bed_filters) + f";[bb0]volume={delta_db:.2f}dB,alimiter=limit=-1.5dB:level=false[bedout]"
            else:
                fc_bed = ";".join(bed_filters) + f";{''.join(bed_labels)}amix=inputs={len(bed_labels)}:duration=longest:dropout_transition=0:normalize=0,volume={delta_db:.2f}dB,alimiter=limit=-1.5dB:level=false[bedout]"
            ffmpeg_compat.run(
                [
                    "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                    *bed_inputs,
                    "-filter_complex", fc_bed,
                    "-map", "[bedout]",
                    "-t", f"{total:.3f}", "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le",
                    str(bed_stem),
                ],
                check=True,
            )
            bed_stem_path = bed_stem.resolve()
            if v_clean_path is not None:
                v_cal = wdir / "voice_master_stem.wav"
                ffmpeg_compat.run(
                    [
                        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                        "-i", str(v_clean_path),
                        "-af", f"volume={delta_db:.2f}dB,alimiter=limit=-1.5dB:level=false",
                        "-t", f"{total:.3f}", "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le",
                        str(v_cal),
                    ],
                    check=True,
                )
                v_clean_path = v_cal.resolve()

        final_stats = measure_loudness(out_path)
        return {
            "ok": True,
            "path": str(out_path),
            "duration_s": round(total, 3),
            "has_voice": has_voice,
            "lufs_target": round(float(desired), 2),
            "lra_target": round(eff_lra, 2) if lra_target is not None else None,
            "bgm_source": str(bgm_path) if (bgm_path and Path(bgm_path).is_file()) else f"builtin:{bgm_mood}",
            "sfx_count": len(valid_events[:48]),
            "duck_bgm": use_duck,
            "drop_count": len(valid_drops),
            "loudness": final_stats,
            "stems": {
                "voice": str(v_clean_path) if v_clean_path else None,
                "bed": str(bed_stem_path) if bed_stem_path else None,
            },
        }
    finally:
        if tmp_ctx:
            tmp_ctx.cleanup()
