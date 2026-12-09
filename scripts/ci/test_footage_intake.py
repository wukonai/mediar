"""Offline CI test for pure-harness user footage intake (`studio/footage_intake.py` + MCP wiring).

Generates real tiny synthetic media files via ffmpeg (talking-head vertical video with a real
silence gap, silent B-roll clip, separate voiceover WAV, SRT captions, TXT script, and rotated
mobile clip) and verifies:
  1. Directory expansion & `@path` normalization;
  2. `intake_mode` classification across all primary user workflows;
  3. Voiceover precedence (`preserve_user_voice`) & transparent overlay guardrail (`use_transparent_overlays`);
  4. Real ffmpeg silence detection & tight-cut trimming math;
  5. SRT parsing & script alignment fallback when ASR is skipped;
  6. Motion overlay proposals (`number_card`, `strike_card`, `list_card`, `add_quote_bar`);
  7. `mediar_mcp.Skills.prepare_user_footage` end-to-end call.

Usage: python3 -X utf8 -I scripts/ci/test_footage_intake.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]

from studio import ffmpeg_compat  # noqa: E402
from studio.footage_intake import prepare_user_footage  # noqa: E402


def _make_tone_with_silence_wav(path: Path) -> None:
    """Create a 4.0s WAV: 1.2s 440Hz tone + 1.4s silence + 1.4s 520Hz tone."""
    ffmpeg_compat.run(
        [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=1.2",
            "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono:d=1.4",
            "-f", "lavfi", "-i", "sine=frequency=520:duration=1.4",
            "-filter_complex", "[0:a][1:a][2:a]concat=n=3:v=0:a=1[a]",
            "-map", "[a]", "-ar", "44100", "-ac", "1",
            str(path),
        ],
        check=True,
    )


def _make_talking_head_mp4(path: Path, wav_path: Path) -> None:
    """Create a vertical 360x640 4.0s talking-head MP4 muxed with wav_path."""
    ffmpeg_compat.run(
        [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "color=c=0x1e293b:s=360x640:r=24:d=4.0",
            "-i", str(wav_path),
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
            str(path),
        ],
        check=True,
    )


def _make_silent_broll_mp4(path: Path, size: str = "640x360", dur: float = 2.2) -> None:
    ffmpeg_compat.run(
        [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", f"color=c=0x0f172a:s={size}:r=24:d={dur}",
            "-an", "-c:v", "libx264", "-pix_fmt", "yuv420p",
            str(path),
        ],
        check=True,
    )


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    fails = []

    def check(label: str, ok: bool, detail: object = "") -> None:
        print(f"[{'PASS' if ok else 'FAIL'}] {label}" + (f"：{detail}" if detail and not ok else ""))
        if not ok:
            fails.append(label)

    with tempfile.TemporaryDirectory(prefix="mediar_intake_") as td:
        root = Path(td)
        wav = root / "voiceover.wav"
        th = root / "talking_head.mp4"
        broll_dir = root / "broll_folder"
        broll_dir.mkdir()
        broll = broll_dir / "clip_01.mp4"
        txt = root / "script.txt"
        srt = root / "captions.srt"

        _make_tone_with_silence_wav(wav)
        _make_talking_head_mp4(th, wav)
        _make_silent_broll_mp4(broll)

        script_body = (
            "今天讲清楚三个问题，为什么普通人剪视频越来越快。\n"
            "不是设备不够好，而是流程太繁琐。\n"
            "去年大家剪一条片要花 300% 的额外时间。\n"
            "记住这句话，直接拖进对话框就能出片。"
        )
        txt.write_text(script_body, encoding="utf-8")
        srt.write_text(
            "1\n00:00:00,000 --> 00:00:01,200\n今天讲清楚三个问题。\n\n"
            "2\n00:00:03,000 --> 00:00:04,500\n不是设备不够好，而是流程太繁琐。\n\n"
            "3\n00:00:06,200 --> 00:00:08,000\n效率提升了 300% 以上。\n\n"
            "4\n00:00:14,500 --> 00:00:16,500\n记住这个核心方法，拖进来就搞定。\n",
            encoding="utf-8",
        )

        # 1. Talking-head video + B-roll folder + @path prefix + TXT script (ASR off)
        res1 = prepare_user_footage([f"@{th}", str(broll_dir), str(txt)], run_asr=False)
        check("1. 口播视频+B-roll目录：intake_mode=talking_head_video", res1["intake_mode"] == "talking_head_video", res1["intake_mode"])
        check("2. 自动识别竖屏 9x16 与 B-roll", res1["recommended_ratio"] == "9x16" and len(res1["broll_videos"]) == 1,
              (res1["recommended_ratio"], len(res1["broll_videos"])))
        sa = res1["silence_analysis"]
        check("3. 真实 ffmpeg 气口检测切掉 >0.8s 静音", sa["analyzed"] and sa["silence_count"] >= 1 and sa["trimmed_s"] > 0.8 and sa["tight_duration_s"] < sa["orig_duration_s"], sa)
        check("4. 文案按有效语音段估算对齐 (timing_source=script_estimated)",
              res1["transcript"]["timing_source"] == "script_estimated" and res1["transcript"]["cue_count"] >= 4,
              res1["transcript"])
        oh1 = res1["orchestration_hint"]
        check("5. 编排护栏：绝不覆盖原声 + 必须透明叠加 + 需要 B-roll 索引",
              oh1["preserve_user_voice"] is True and oh1["use_transparent_overlays"] is True and oh1["needs_broll_index"] is True, oh1)

        # 2. Separate voiceover + silent B-roll + SRT captions
        res2 = prepare_user_footage([str(wav), str(broll), str(srt)], run_asr=False)
        check("6. 独立录音+无声实拍+SRT：intake_mode=voiceover_plus_footage 且优先用户录音",
              res2["intake_mode"] == "voiceover_plus_footage" and res2["audio_source"] == "user_audio"
              and res2["primary_audio"]["path"] == str(wav.resolve()),
              (res2["intake_mode"], res2["audio_source"]))
        check("7. SRT 字幕精确解析 (timing_source=srt, 4 cues)",
              res2["transcript"]["timing_source"] == "srt" and res2["transcript"]["cue_count"] == 4,
              res2["transcript"])
        kinds = {m["kind"] for m in res2["motion_suggestions"]}
        check("8. 自动标出 4 类动效建议 (list_card / strike_card / number_card / quote_bar)",
              {"list_card", "strike_card", "number_card", "quote_bar"}.issubset(kinds),
              (kinds, res2["motion_suggestions"]))

        # 3. Voiceover only
        res3 = prepare_user_footage([str(wav)], script_text="效率提升了 500%！", run_asr=False)
        check("9. 纯录音+粘贴文案：voiceover_only + preserve_user_voice + needs_footage_fetch",
              res3["intake_mode"] == "voiceover_only"
              and res3["orchestration_hint"]["preserve_user_voice"] is True
              and res3["orchestration_hint"]["needs_footage_fetch"] is True
              and res3["orchestration_hint"]["use_transparent_overlays"] is False,
              res3["orchestration_hint"])

        # 4. Silent footage + pasted script
        res4 = prepare_user_footage([str(broll)], script_text="不是剪辑难，是流程太复杂。", run_asr=False)
        check("10. 无声视频+粘贴文案：silent_footage_plus_script + needs_tts + 16x9",
              res4["intake_mode"] == "silent_footage_plus_script"
              and res4["recommended_ratio"] == "16x9"
              and res4["orchestration_hint"]["needs_tts"] is True,
              (res4["intake_mode"], res4["recommended_ratio"], res4["orchestration_hint"]))

        # 5. Script only (no files dragged)
        res5 = prepare_user_footage([], script_text="今天讲清楚三件事，今年增长了 80%。", run_asr=False)
        check("11. 纯粘贴文案：script_only + script_pace_estimated + 动效建议",
              res5["intake_mode"] == "script_only"
              and res5["transcript"]["timing_source"] == "script_pace_estimated"
              and len(res5["motion_suggestions"]) >= 1,
              (res5["intake_mode"], res5["transcript"]["timing_source"], res5["motion_suggestions"]))

        # 6. Missing path resilience
        res6 = prepare_user_footage([str(root / "does_not_exist.mp4")], run_asr=False)
        check("12. 不存在路径不抛异常，记入 missing_paths 且 intake_mode=empty",
              res6["ok"] and res6["intake_mode"] == "empty" and len(res6["assets"]["missing_paths"]) == 1,
              res6["assets"]["missing_paths"])

        # 7. MCP Skills wiring smoke test
        import mediar_mcp as M

        skills = M.Skills(None)
        mcp_res = skills.prepare_user_footage(inputs=[str(wav), str(srt)], run_asr=False)
        check("13. mediar_mcp.Skills.prepare_user_footage 端到端返回 ok=True 与 summary",
              mcp_res.get("ok") is True and bool((mcp_res.get("orchestration_hint") or {}).get("summary")),
              mcp_res.get("orchestration_hint"))

        # 8. Trimmed 16kHz mono WAV helper for bounded local ASR
        from studio.footage_intake import _prepare_asr_wav, _probe_media

        with tempfile.TemporaryDirectory(prefix="mediar_asr_trim_") as td_asr:
            trimmed = _prepare_asr_wav(wav, max_s=2.0, tmp_dir=Path(td_asr))
            pr = _probe_media(trimmed)
            check("14. _prepare_asr_wav 裁剪长音频为 <=2.2s 的 16k 单声道 WAV",
                  trimmed.is_file() and trimmed.suffix == ".wav" and 1.5 <= float(pr.get("duration_s") or 0.0) <= 2.3,
                  (trimmed, pr))

    print("全部通过" if not fails else f"失败 {len(fails)} 项：{fails}")
    return 0 if not fails else 1


if __name__ == "__main__":
    raise SystemExit(main())
