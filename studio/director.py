"""从 0 出片（mediar Studio 的本机一半）。

``create_video`` 只接 plan_video 排好的逐词导演规格（一个场景，template_id 是 FE_12–FE_21 之一）：
  1. 官网证据在本机截图、证据图按规格取景；口播视频自带的人声取出来当成片人声；要配音时按服务配置合成，再按逐字时间重排画面
  2. 云端归一化规格、签 plan_token，本机按单次任务取渲染层，ffmpeg 剪实拍 + 无头 Chrome 画字和证据，合成 1080p
  3. 配乐铺底、响度标准化，出 MP4、可编辑的 FilmCraft 工程（有编辑器时）、studio_manifest.json 和审片总览图
``rerender_scene`` 改一个场景的参数后只重渲这一段再重新合成。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from studio import ffmpeg_compat
from studio import REPO_ROOT, brain_client
from studio.audio.audio_mix import mix_studio_audio
from studio.engines.footage_edit import render_footage_edit_batch
from studio.qa.aesthetic_review import review_video
from studio.runtime import require_fe_primitives_enabled


def _slug(text: str) -> str:
    s = re.sub(r"[^\w\u4e00-\u9fff-]+", "_", (text or "mediar_video").strip()).strip("_")
    return s[:48] or "mediar_video"


def _render_scenes_batch(
    scenes: List[Dict[str, Any]],
    style: Dict[str, Any],
    work_dir: Path,
    fps: int = 30,
    concurrency: int = 3,
    plan_token: Optional[str] = None,
) -> List[Path]:
    """渲染逐词导演的场景（引擎 footage_edit，FE_12–FE_21），别的模板不认。"""
    bad = [f"{sc.get('id')}（{sc.get('template_id')}）" for sc in scenes if sc.get("engine") != "footage_edit"]
    if bad:
        raise ValueError(
            "出片只认逐词导演的原语 FE_12–FE_21，这些场景不是：" + "、".join(bad)
            + "。请先调 plan_video，把它返回的 draft_spec 原样交给 create_video"
        )
    return render_footage_edit_batch(scenes, style, work_dir, fps=fps, concurrency=concurrency, plan_token=plan_token)


_VALID_XFADES = frozenset({
    "fade", "fadeblack", "fadewhite", "dissolve", "wipeleft", "wiperight",
    "wipeup", "wipedown", "slideleft", "slideright", "slideup", "slidedown",
    "smoothleft", "smoothright", "smoothup", "smoothdown", "circleopen", "circleclose",
})


def _mux_final(silent_mp4: Path, audio_wav: Path, final_mp4: Path, total_dur: float, fps: int = 30) -> None:
    """画面（原样拷贝）和混音封成成片。

    不用 ``-shortest``：画面是拷贝流，带 B 帧时 ``-shortest`` 在音频结束处截，会把结尾的好几帧一起截掉
    （逐帧检查里白板那条少了 4 帧）。改成两条都放完，再用 ``-t`` 只拦住比画面多出一帧以上的音频尾巴。
    """
    ffmpeg_compat.run(
        [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-i", str(silent_mp4),
            "-i", str(audio_wav),
            "-map", "0:v:0", "-map", "1:a:0",
            "-c:v", "copy",
            "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
            "-t", f"{float(total_dur) + 1.0 / max(1, int(fps)):.3f}",
            "-movflags", "+faststart",
            str(final_mp4),
        ],
        check=True,
    )


def _concat_with_xfade(
    clips: List[Path],
    durations: List[float],
    out_video: Path,
    *,
    transition: str = "cut",
    transition_s: float = 0.0,
    scene_transitions: Optional[List[Optional[Dict[str, Any]]]] = None,
    fps: int = 30,
) -> Tuple[Path, List[float], float]:
    """Stitch scene clips supporting mixed per-scene transitions (hard cuts `cut`/0s + xfade)."""
    out_video.parent.mkdir(parents=True, exist_ok=True)
    if len(clips) == 1:
        shutil.copy2(clips[0], out_video)
        return out_video, [0.0], round(durations[0], 3)

    # Resolve per-boundary (transition_name, transition_dur_s) for i = 1..N-1
    cuts: List[Tuple[str, float]] = []
    for i in range(1, len(clips)):
        ov = scene_transitions[i] if (scene_transitions and i < len(scene_transitions) and isinstance(scene_transitions[i], dict)) else None
        raw_tr = str((ov.get("transition") if ov and ov.get("transition") is not None else transition) or "cut").strip().lower()
        raw_td = float(ov["duration_s"]) if (ov and ov.get("duration_s") is not None) else float(transition_s)
        if raw_tr in ("cut", "hard_cut", "none", "") or raw_td <= 0.02:
            cuts.append(("cut", 0.0))
        else:
            tr_name = raw_tr if raw_tr in _VALID_XFADES else "fade"
            max_td = min(durations[i - 1], durations[i]) * 0.35
            cuts.append((tr_name, round(min(raw_td, max_td), 3)))

    # Fast exact concat path when every boundary is a hard cut
    if all(tr == "cut" or td <= 0.02 for tr, td in cuts):
        starts: List[float] = []
        acc = 0.0
        for d in durations:
            starts.append(round(acc, 3))
            acc += d
        inputs: List[str] = []
        filters: List[str] = []
        for i, c in enumerate(clips):
            inputs += ["-i", str(c)]
            filters.append(f"[{i}:v]fps={fps},format=yuv420p,setpts=PTS-STARTPTS[v{i}]")
        concat_in = "".join(f"[v{i}]" for i in range(len(clips)))
        filters.append(f"{concat_in}concat=n={len(clips)}:v=1:a=0[vout]")
        ffmpeg_compat.run(
            [
                "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                *inputs,
                "-filter_complex", ";".join(filters),
                "-map", "[vout]",
                "-c:v", "libx264", "-crf", "17", "-preset", "veryfast",
                "-pix_fmt", "yuv420p", "-colorspace", "bt709",
                "-movflags", "+faststart",
                str(out_video),
            ],
            check=True,
        )
        return out_video, starts, round(acc, 3)

    inputs = []
    for c in clips:
        inputs += ["-i", str(c)]

    filters = []
    for i in range(len(clips)):
        filters.append(f"[{i}:v]fps={fps},format=yuv420p,settb=AVTB,setpts=PTS-STARTPTS[v{i}]")

    starts = [0.0]
    cur_label = "[v0]"
    cur_dur = durations[0]
    for i in range(1, len(clips)):
        tr_name, td = cuts[i - 1]
        nxt = f"[x{i}]" if i < len(clips) - 1 else "[vout]"
        if tr_name == "cut" or td <= 0.02:
            starts.append(round(cur_dur, 3))
            filters.append(f"{cur_label}[v{i}]concat=n=2:v=1:a=0,settb=AVTB{nxt}")
            cur_dur = cur_dur + durations[i]
        else:
            offset = max(0.05, cur_dur - td)
            starts.append(round(offset, 3))
            filters.append(f"{cur_label}[v{i}]xfade=transition={tr_name}:duration={td:.3f}:offset={offset:.3f}{nxt}")
            cur_dur = offset + durations[i]
        cur_label = nxt

    ffmpeg_compat.run(
        [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            *inputs,
            "-filter_complex", ";".join(filters),
            "-map", "[vout]",
            "-c:v", "libx264", "-crf", "17", "-preset", "veryfast",
            "-pix_fmt", "yuv420p", "-colorspace", "bt709",
            "-movflags", "+faststart",
            str(out_video),
        ],
        check=True,
    )
    return out_video, starts, round(cur_dur, 3)


def fcproj_media_report(fcproj: Path, root: Path) -> Dict[str, Any]:
    """工程文件里引用的素材是不是都在、都在出片目录里（删掉 _studio_cache 也不离线）。

    返回 ``{"total", "missing", "outside"}``：``missing`` 是文件不在的路径，``outside`` 是不在 ``root`` 下的路径
    （比如还指着缓存目录、临时目录）。两样都空才算这份工程能单独拷走、换台机器重新链接一次就能打开。
    """
    out: Dict[str, Any] = {"total": 0, "missing": [], "outside": []}
    try:
        doc = json.loads(Path(fcproj).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        out["error"] = "unreadable"
        return out
    root_r = Path(root).resolve()
    cache_r = (root_r / "_studio_cache").resolve()
    seen: set = set()

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            for k, v in node.items():
                if k == "path" and isinstance(v, str) and v and v not in seen:
                    seen.add(v)
                elif isinstance(v, (dict, list)):
                    walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(doc)
    for raw in sorted(seen):
        pth = Path(raw)
        if not pth.is_absolute() and not re.match(r"^[A-Za-z]:[/\\]", raw):
            continue
        out["total"] += 1
        if not pth.is_file():
            out["missing"].append(raw)
            continue
        rp = pth.resolve()
        if rp != root_r and root_r not in rp.parents or cache_r in rp.parents:
            out["outside"].append(raw)
    return out


def _try_build_fcproj(
    scenes: List[Dict[str, Any]],
    clips: List[Path],
    durations: List[float],
    audio_path: Optional[Path],
    out_fcproj: Path,
    *,
    title: str,
    ratio: str,
    fps: int = 30,
    voice_stem: Optional[Path] = None,
    bed_stem: Optional[Path] = None,
    transition: str = "cut",
) -> Tuple[Optional[str], Dict[str, Any]]:
    """Assemble a true multi-track FilmCraft `.fcproj` (V1 base/footage, V2 transparent RGBA overlays, A1 voice, A2 BGM+SFX)."""
    scripts_dir = str(REPO_ROOT / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    try:
        import fcmcp  # type: ignore
    except Exception:
        return None, {}

    # Resolve CLI cleanly via unified mediar-runtime locator
    from studio.runtime import resolve_filmcraft_cli

    cli_path = resolve_filmcraft_cli()
    if not cli_path or not os.path.isfile(cli_path):
        return None, {}

    w, h = (1920, 1080) if ratio == "16x9" else (1080, 1920)
    tpf = fcmcp.TICKS // fps
    out_fcproj.parent.mkdir(parents=True, exist_ok=True)
    log_dir = out_fcproj.parent / "_studio_cache" / "fc_logs"
    prev_cli = fcmcp.CLI
    try:
        fcmcp.CLI = cli_path
        # Resolve per-scene V1 base & optional V2 transparent RGBA overlay
        v1_paths: List[Path] = []
        v2_paths: List[Optional[Path]] = []
        for sc, fallback_clip in zip(scenes, clips):
            tr = sc.get("tracks") or {}
            p1 = Path(tr["v1"]) if tr.get("v1") else fallback_clip
            p2 = Path(tr["v2"]) if tr.get("v2") else None
            if p1.is_file() and p2 and p2.is_file():
                v1_paths.append(p1.resolve())
                v2_paths.append(p2.resolve())
            else:
                v1_paths.append(fallback_clip.resolve())
                v2_paths.append(None)

        with fcmcp.FilmCraft(str(log_dir), log_name="fc_build.jsonl") as fc:
            fc.run("file.newSequence", name=title, width=w, height=h, fps=fps, sampleRate=48000, video=6, audio=2)
            v1_items = fc.run("file.import", paths=[str(p) for p in v1_paths])["items"]
            v2_nonnull = [(idx, p) for idx, p in enumerate(v2_paths) if p is not None]
            v2_item_map: Dict[int, Any] = {}
            if v2_nonnull:
                imp_v2 = fc.run("file.import", paths=[str(p) for _, p in v2_nonnull])["items"]
                for (idx, _), item_id in zip(v2_nonnull, imp_v2):
                    v2_item_map[idx] = item_id

            a1_path = voice_stem if (voice_stem and voice_stem.is_file()) else None
            a2_path = bed_stem if (bed_stem and bed_stem.is_file()) else None
            if a1_path is None and a2_path is None and audio_path and audio_path.is_file():
                a1_path = audio_path
            a1_item = fc.run("file.import", paths=[str(a1_path.resolve())])["items"][0] if a1_path else None
            a2_item = fc.run("file.import", paths=[str(a2_path.resolve())])["items"][0] if a2_path else None

            cursor_f = 0
            v2_placed = 0
            for idx, (item_id, dur) in enumerate(zip(v1_items, durations)):
                nf = max(1, int(float(dur) * fps + 0.5))
                res = fc.run(
                    "timeline.place",
                    item=item_id,
                    track="V1",
                    time=cursor_f * tpf,
                    sourceIn=0,
                    duration={"frame": nf},
                    audio=False,
                )
                if idx > 0 and res.get("clips") and str(transition or "cut").strip().lower() not in ("cut", "hard_cut", "none", ""):
                    try:
                        fc.run("sequence.applyVideoTransition", clip=res["clips"][0], effect="cross_dissolve", frames=8, edge="in", align="center")
                    except Exception:
                        pass
                if idx in v2_item_map:
                    fc.run(
                        "timeline.place",
                        item=v2_item_map[idx],
                        track="V2",
                        time=cursor_f * tpf,
                        sourceIn=0,
                        duration={"frame": nf},
                        audio=False,
                    )
                    v2_placed += 1
                cursor_f += nf

            if a1_item is not None:
                fc.run(
                    "timeline.place",
                    item=a1_item,
                    track="A1",
                    time=0,
                    sourceIn=0,
                    duration={"frame": cursor_f},
                )
            if a2_item is not None:
                fc.run(
                    "timeline.place",
                    item=a2_item,
                    track="A2",
                    time=0,
                    sourceIn=0,
                    duration={"frame": cursor_f},
                )
            fc.run("file.save", path=str(out_fcproj.resolve()))
        summary = {
            "v1_clips": len(v1_items),
            "v2_overlays": v2_placed,
            "a1_voice": str(a1_path.resolve()) if a1_path else None,
            "a2_bed": str(a2_path.resolve()) if a2_path else None,
        }
        return str(out_fcproj.resolve()), summary
    except Exception:
        return None, {}
    finally:
        fcmcp.CLI = prev_cli


def _metrics_snapshot(
    manifest: Dict[str, Any],
    qa_report: Dict[str, Any],
    layout_issues: Dict[str, Any],
    audio_info: Dict[str, Any],
    total_dur: float,
) -> Dict[str, Any]:
    """一条成片的轻量指标快照：锚点、字幕可读时长、镜头、响度/削波、质检与版面告警，方便多轮对比。"""
    scenes = manifest.get("scenes") or []
    tts_meta = manifest.get("tts_meta") if isinstance(manifest.get("tts_meta"), dict) else {}
    retimed = tts_meta.get("retimed") if isinstance(tts_meta.get("retimed"), dict) else {}
    anchor_fields = 0
    coverages: List[float] = []
    for v in retimed.values():
        if not isinstance(v, dict):
            continue
        anchor_fields += int(v.get("fields") or 0)
        try:
            if v.get("coverage") is not None:
                coverages.append(float(v["coverage"]))
        except (TypeError, ValueError):
            pass

    caps = []
    for sc in scenes:
        if not isinstance(sc, dict):
            continue
        for c in sc.get("captions") or []:
            if isinstance(c, dict) and isinstance(c.get("t0"), (int, float)) and isinstance(c.get("t1"), (int, float)):
                caps.append((float(c["t0"]), float(c["t1"])))
    caps.sort()
    cap_durs = [max(0.0, b - a) for a, b in caps]
    overlaps = sum(1 for (a0, a1), (b0, b1) in zip(caps, caps[1:]) if b0 < a1 - 1e-6)
    min_cap = round(min(cap_durs), 3) if cap_durs else 0.0
    avg_cap = round(sum(cap_durs) / len(cap_durs), 3) if cap_durs else 0.0
    short_caps = sum(1 for d in cap_durs if d < 0.08 - 1e-6)

    # 镜头 / 事件数：FE 原语里 shots / events / zoom_events / workout_steps / boards 都算一次画面响应
    shot_count = 0
    for sc in scenes:
        if not isinstance(sc, dict):
            continue
        props = sc.get("props") if isinstance(sc.get("props"), dict) else {}
        shot_count += max(1, len([e for e in (props.get("events") or []) if isinstance(e, dict)]))
        shot_count += len([s for s in (props.get("shots") or []) if isinstance(s, dict)])
        shot_count += len([z for z in (props.get("zoom_events") or []) if isinstance(z, dict)])
        shot_count += len([w for w in (props.get("workout_steps") or []) if isinstance(w, dict)])
        shot_count += len([b for b in (props.get("boards") or []) if isinstance(b, dict)])

    loud = qa_report.get("loudness") if isinstance(qa_report.get("loudness"), dict) else {}
    qs = qa_report.get("quality_score") if isinstance(qa_report.get("quality_score"), dict) else {}
    layout_n = sum(len(v) for v in (layout_issues or {}).values() if isinstance(v, list))
    layout_kinds: Dict[str, int] = {}
    for v in (layout_issues or {}).values():
        for it in v or []:
            if isinstance(it, dict) and it.get("kind"):
                k = str(it["kind"])
                layout_kinds[k] = layout_kinds.get(k, 0) + 1

    qa_audio = audio_info if isinstance(audio_info, dict) else {}
    return {
        "duration_s": round(float(total_dur or 0.0), 3),
        "scene_count": len(scenes),
        "shot_events": shot_count,
        "anchors": {
            "retimed_scenes": len(retimed),
            "fields": anchor_fields,
            "coverage": round(sum(coverages) / len(coverages), 4) if coverages else None,
        },
        "captions": {
            "count": len(caps),
            "min_s": min_cap,
            "avg_s": avg_cap,
            "under_min_s": short_caps,
            "overlaps": overlaps,
        },
        "loudness": {
            "lufs": loud.get("lufs"),
            "true_peak_db": loud.get("true_peak_db"),
            "lra": loud.get("lra"),
            "clipping": bool(qa_audio.get("clipping")) if qa_audio.get("clipping") is not None else None,
        },
        "quality": {
            "ok": bool(qa_report.get("ok")),
            "score": qs.get("score"),
            "grade": qs.get("grade"),
            "fails": len(qa_report.get("fails") or []),
            "warns": len(qa_report.get("warns") or []),
        },
        "layout": {"issues": layout_n, "kinds": layout_kinds},
    }


def _assemble_and_master(
    manifest: Dict[str, Any],
    work_dir: Path,
    out_dir: Path,
) -> Dict[str, Any]:
    style = manifest["style_config"]
    scenes = manifest["scenes"]
    fps = int(manifest.get("fps", 30))
    ratio = manifest["ratio"]
    title = manifest["title"]
    slug = _slug(title)

    clips = [work_dir / "scenes" / f"{sc['id']}.mp4" for sc in scenes]
    durations = [float(sc["duration_s"]) for sc in scenes]

    trans_s = float(manifest.get("transition_s", style.get("transition_s", 0.0)))
    trans_name = str(manifest.get("transition") or style.get("transition") or "cut")
    scene_transitions = [
        (
            {"transition": sc.get("transition_in"), "duration_s": sc.get("transition_s")}
            if (sc.get("transition_in") is not None or sc.get("transition_s") is not None)
            else None
        )
        for sc in scenes
    ]
    silent_mp4 = work_dir / f"{slug}_video_only.mp4"
    _, starts, total_dur = _concat_with_xfade(
        clips,
        durations,
        silent_mp4,
        transition=trans_name,
        transition_s=trans_s,
        scene_transitions=scene_transitions,
        fps=fps,
    )

    for sc, st in zip(scenes, starts):
        sc["timeline_start_s"] = st
    manifest["total_duration_s"] = total_dur

    is_silent = bool(manifest.get("silent", False))
    final_mp4 = out_dir / f"{slug}.mp4"
    audio_wav: Optional[Path] = None
    audio_info: Dict[str, Any] = {"ok": True, "silent": True, "duration_s": total_dur}

    if is_silent:
        shutil.copy2(silent_mp4, final_mp4)
    else:
        # SFX schedule: only what the scene spec asks for explicitly (no automatic whoosh on transitions)
        sfx_events: List[Dict[str, Any]] = []
        if manifest.get("sfx", True):
            sfx_prof = style.get("sfx_profile") or {}
            default_gain = float(sfx_prof.get("gain_db", -12.0))
            for idx, sc in enumerate(scenes):
                t0 = float(sc["timeline_start_s"])
                if sc.get("sfx"):
                    sfx_events.append({"at_s": t0 + (0.08 if idx == 0 else 0.14), "sfx": sc["sfx"], "gain_db": default_gain})
                for extra in sc.get("sfx_events") or []:
                    sfx_events.append({
                        "at_s": t0 + float(extra.get("at_s", 0.0)),
                        "sfx": str(extra.get("sfx") or "tick_mech"),
                        "gain_db": float(extra.get("gain_db", default_gain - 1.5)),
                    })

        audio_wav = work_dir / f"{slug}_master.wav"
        default_lufs = float(manifest.get("lufs_target") or style.get("lufs_target") or (-12.5 if ratio == "9x16" else -15.7))
        default_lra = manifest.get("lra_target") or style.get("lra_target")
        default_bgm_rel = float(manifest.get("bgm_rel_db") or style.get("bgm_rel_db") or -16.5)
        audio_info = mix_studio_audio(
            audio_wav,
            total_dur,
            voice_path=_manifest_voice(manifest),
            bgm_path=Path(manifest["bgm"]) if manifest.get("bgm") else None,
            bgm_mood=str(manifest.get("bgm_mood") or style.get("bgm_mood") or "apple_clean"),
            bgm_rel_db=default_bgm_rel,
            lufs_target=default_lufs,
            lra_target=float(default_lra) if default_lra is not None else None,
            sfx_events=sfx_events,
            sfx_gain_db=float((style.get("sfx_profile") or {}).get("gain_db", -12.0)),
            duck_bgm=bool(manifest.get("duck_bgm", False)),
            drop_events=list(manifest.get("drop_events") or []),
            work_dir=work_dir / "audio_work",
        )

        _mux_final(silent_mp4, audio_wav, final_mp4, total_dur, fps)

    # Collect per-scene DOM layout QA (both Engine A `issues` and Engine S `hits`)
    layout_issues: Dict[str, Any] = {}
    qa_dir = work_dir / "scene_qa"
    for sc in scenes:
        qp = qa_dir / f"{sc['id']}_layout.json"
        if qp.is_file():
            try:
                qd = json.loads(qp.read_text(encoding="utf-8"))
                hits = qd.get("issues") or qd.get("hits")
                if hits:
                    layout_issues[sc["id"]] = hits
            except Exception:
                pass

    stems = audio_info.get("stems") or {}
    # Persist media referenced by `.fcproj` into `out_dir/project_media/` so cleaning `_studio_cache/` never makes `.fcproj` offline!
    proj_media_dir = out_dir / "project_media"
    proj_media_dir.mkdir(parents=True, exist_ok=True)
    persisted_clips: List[Path] = []
    persisted_scenes: List[Dict[str, Any]] = []
    for sc_item, cp in zip(scenes, clips):
        sc_cp = dict(sc_item)
        dst_cp = proj_media_dir / cp.name
        if cp.is_file() and cp.resolve() != dst_cp.resolve():
            shutil.copy2(cp, dst_cp)
        persisted_clips.append(dst_cp if dst_cp.is_file() else cp)
        tr = dict(sc_cp.get("tracks") or {})
        if tr.get("v1") and Path(tr["v1"]).is_file():
            dst_v1 = proj_media_dir / Path(tr["v1"]).name
            if Path(tr["v1"]).resolve() != dst_v1.resolve():
                shutil.copy2(tr["v1"], dst_v1)
            tr["v1"] = str(dst_v1.resolve())
        if tr.get("v2") and Path(tr["v2"]).is_file():
            # 透明叠加轨也拷进 project_media：它原来在 _studio_cache 里，删了缓存工程的 V2 就离线了
            dst_v2 = proj_media_dir / Path(tr["v2"]).name
            if Path(tr["v2"]).resolve() != dst_v2.resolve():
                shutil.copy2(tr["v2"], dst_v2)
            tr["v2"] = str(dst_v2.resolve())
        sc_cp["tracks"] = tr
        persisted_scenes.append(sc_cp)

    v_stem_p = Path(stems["voice"]) if stems.get("voice") and Path(stems["voice"]).is_file() else None
    b_stem_p = Path(stems["bed"]) if stems.get("bed") and Path(stems["bed"]).is_file() else None
    if v_stem_p is not None:
        dst_vs = proj_media_dir / "voice_master_stem.m4a"
        ffmpeg_compat.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(v_stem_p), "-c:a", "aac", "-b:a", "192k", str(dst_vs)], capture_output=True)
        if dst_vs.is_file():
            v_stem_p = dst_vs
    if b_stem_p is not None:
        dst_bs = proj_media_dir / "bgm_sfx_stem.m4a"
        ffmpeg_compat.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(b_stem_p), "-c:a", "aac", "-b:a", "192k", str(dst_bs)], capture_output=True)
        if dst_bs.is_file():
            b_stem_p = dst_bs

    # 没有分轨时工程退回整条母带：母带在 _studio_cache 里，同样拷进 project_media
    master_for_proj = audio_wav
    if v_stem_p is None and b_stem_p is None and audio_wav and Path(audio_wav).is_file():
        master_for_proj = proj_media_dir / Path(audio_wav).name
        shutil.copy2(audio_wav, master_for_proj)

    fcproj_path, fcproj_tracks = _try_build_fcproj(
        persisted_scenes,
        persisted_clips,
        durations,
        master_for_proj,
        out_dir / f"{slug}.fcproj",
        title=title,
        ratio=ratio,
        fps=fps,
        voice_stem=v_stem_p,
        bed_stem=b_stem_p,
        transition=trans_name,
    )

    manifest["outputs"] = {
        "mp4": str(final_mp4.resolve()),
        "audio_master": str(audio_wav.resolve()) if audio_wav else None,
        "fcproj": fcproj_path,
        "fcproj_tracks": fcproj_tracks,
        "fcproj_media": fcproj_media_report(Path(fcproj_path), out_dir) if fcproj_path else None,
    }
    manifest["audio"] = audio_info
    manifest["layout_issues"] = layout_issues

    manifest_file = out_dir / "studio_manifest.json"
    manifest_file.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    qa_report = review_video(final_mp4, manifest_path=manifest_file, out_grid=out_dir / f"{slug}_review_grid.png")
    manifest["qa"] = qa_report
    metrics = _metrics_snapshot(manifest, qa_report, layout_issues, audio_info, total_dur)
    manifest["metrics"] = metrics
    manifest_file.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    return {
        "ok": qa_report["ok"],
        "title": title,
        "style": style["id"],
        **({"creator_preset_v3": manifest["creator_preset_v3"]} if manifest.get("creator_preset_v3") else {}),
        **({"source_video_id": manifest["source_video_id"]} if manifest.get("source_video_id") else {}),
        **({"creator": manifest["creator"]} if manifest.get("creator") else {}),
        **({"playbook": manifest["playbook"]} if manifest.get("playbook") else {}),
        "ratio": ratio,
        "duration_s": total_dur,
        "scene_count": len(scenes),
        "mp4": str(final_mp4.resolve()),
        "fcproj": fcproj_path,
        "fcproj_tracks": fcproj_tracks,
        "manifest": str(manifest_file.resolve()),
        "contact_sheet": qa_report["contact_sheet"],
        **({"contact_sheet_jpg": qa_report["contact_sheet_jpg"]} if qa_report.get("contact_sheet_jpg") else {}),
        "audio": audio_info,
        "layout_issues": layout_issues,
        "metrics": metrics,
        "qa": qa_report,
    }


_HYPIT_FE_IDS = frozenset({
    "FE_12_evidence_over_presenter",
    "FE_13_vertical_shell_presenter",
    "FE_14_whiteboard_progressive",
    "FE_15_meme_essay_stream",
    "FE_16_cinema_letterbox_commentary",
    "FE_17_screen_demo_zoom",
    "FE_18_product_spec_compare",
    "FE_19_tactics_telestrator",
    "FE_20_dual_speaker_podcast",
    "FE_21_cinematic_vlog_coach",
})


def _unoverlap_captions(caps: Any) -> None:
    """字幕一次只亮一行：各行按自己的字重排以后，前一行的尾巴（最短停留）会伸进后一行，收到后一行出来为止。"""
    if not isinstance(caps, list):
        return
    rows = [c for c in caps if isinstance(c, dict) and isinstance(c.get("t0"), (int, float)) and isinstance(c.get("t1"), (int, float))]
    rows.sort(key=lambda c: float(c["t0"]))
    min_show = 0.08
    for k, r in enumerate(rows):
        t0 = float(r["t0"])
        t1 = float(r["t1"])
        if t1 < t0 + min_show:
            r["t1"] = round(t0 + min_show, 3)
    for a, b in zip(rows, rows[1:]):
        at0, bt0 = float(a["t0"]), float(b["t0"])
        if bt0 <= at0:
            # 后一行起点不晚于前一行（零时长词 / 同一字重排）：把后一行推到前一行最短停留之后
            bt0 = round(at0 + min_show, 3)
            b["t0"] = bt0
        if float(a["t1"]) > bt0:
            a["t1"] = round(bt0, 3)


def _manifest_voice(manifest: Dict[str, Any]) -> Optional[Path]:
    """工程记的人声文件；记了但文件不在了就报错（悄悄当成没有人声，出来的是一条没声音的片子）。"""
    if not manifest.get("voiceover"):
        return None
    vp = Path(str(manifest["voiceover"]))
    if not vp.is_file():
        raise FileNotFoundError(f"找不到这条片子的人声文件：{vp}（被删了或挪走了）。把人声文件放回原处，或者整条重新出片")
    return vp


def _rescale_hypit_scene_timings(scene: Dict[str, Any], old_dur: float, new_dur: float) -> None:
    """Proportionally rescale time-anchored FE_12..FE_21 props/captions/sfx when TTS changes scene duration."""
    if old_dur <= 0.1 or new_dur <= 0.1 or abs(new_dur - old_dur) < 0.08:
        return
    ratio_s = new_dur / old_dur

    def _walk(node: Any) -> None:
        # 规格里带时间的结构各原语不一样（events、shots、shot_plan、boards[].lines、cutaways…），
        # 一个个点名总会漏：凡是叫 t0 / t1 / at_s 的数、名字以 _times_s 结尾的数列都跟着拉；锚点（念到哪个字）不动
        if isinstance(node, list):
            for it in node:
                _walk(it)
            return
        if not isinstance(node, dict):
            return
        for k, v in node.items():
            if k == "anchor":
                continue
            if k in _RESCALE_TIME_KEYS and isinstance(v, (int, float)) and not isinstance(v, bool):
                node[k] = round(float(v) * ratio_s, 3)
            elif k.endswith("_times_s") and isinstance(v, list):
                node[k] = [round(float(x) * ratio_s, 3) if isinstance(x, (int, float)) and not isinstance(x, bool) else x for x in v]
            elif isinstance(v, (dict, list)):
                _walk(v)

    _walk(scene.get("props"))
    _walk(scene.get("sfx_events"))
    _walk(scene.get("captions"))


_RESCALE_TIME_KEYS = frozenset({"t0", "t1", "at_s"})


def _retime_scene_to_words(scene: Dict[str, Any], words: List[Dict[str, Any]], *, offset_s: float, duration_s: float) -> Optional[Dict[str, Any]]:
    """配音出来以后，把这个场景里带锚点的时间（卡片、证据窗、镜头切点、字幕行）换成「念到那个字」的时刻。

    ``words`` 是配音给的逐词时间（整条配音的时间轴），``offset_s`` 是这个场景在配音里的起点。
    场景没有锚点、或者这份逐词时间对不上稿子时返回 None，由调用方按比例拉伸兜底。
    """
    from studio import anchors

    text = str(scene.get("anchor_text") or "")
    if not text or not words or not anchors.has_anchors(scene):
        return None
    local: List[Dict[str, Any]] = []
    for w in words:
        if not isinstance(w, dict):
            continue
        txt = w.get("text") if w.get("text") is not None else w.get("word")
        try:
            w0 = float(w.get("start", w.get("t0")))
            w1 = float(w.get("end", w.get("t1", w0)))
        except (TypeError, ValueError):
            continue
        local.append({"text": txt, "start": w0 - offset_s, "end": w1 - offset_s})
    table = anchors.build_char_table(text, words=local)
    if table.get("source") != "words":
        return None
    changed = anchors.resolve_anchors(scene, table["times"], duration_s=duration_s)
    if not changed:
        return None
    _unoverlap_captions(scene.get("captions"))
    return {"fields": changed, "coverage": table.get("coverage"), "speech_end_s": table.get("speech_end_s")}


def _voice_from_media(src: Any, out_wav: Path) -> Optional[Path]:
    """只给了口播视频、没另给配音：把视频里的人声取成 wav 当成片的人声（在本机做，素材不外传）。"""
    path = Path(str(src or "")).expanduser()
    if not path.is_file():
        return None
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    try:
        ffmpeg_compat.run(
            [
                "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                "-i", str(path.resolve()),
                "-vn", "-map", "0:a:0", "-ac", "2", "-ar", "48000", "-c:a", "pcm_s16le",
                str(out_wav),
            ],
            check=True, capture_output=True,
        )
    except Exception:
        return None
    return out_wav if out_wav.is_file() and out_wav.stat().st_size > 4096 else None


def _materialize_web_evidence(spec: Dict[str, Any], work_dir: Path) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """Capture live official webpage screenshots for any `evidence_urls` on spec or FE_12..FE_21 scenes.

    事件自己写了 ``url`` 的，只贴那个网址截到的图；没写网址的空位才按顺序分。同一张截图不重复贴。
    """
    raw_urls: List[Any] = list(spec.get("evidence_urls") or [])
    for sc in spec.get("scenes") or []:
        if isinstance(sc, dict) and isinstance(sc.get("props"), dict):
            for u in sc["props"].get("evidence_urls") or []:
                if u not in raw_urls:
                    raw_urls.append(u)
    if not raw_urls:
        return spec, []

    from studio.research.web_evidence import capture_web_evidence

    ev_dir = work_dir / "web_evidence"
    ev_dir.mkdir(parents=True, exist_ok=True)
    captured: List[Dict[str, Any]] = []
    for idx, item in enumerate(raw_urls[:6]):
        if isinstance(item, dict):
            url = str(item.get("url") or "").strip()
            sel = item.get("selector")
            hl = item.get("highlight_text")
            ready = item.get("ready_selector")
            timeout_ms = item.get("timeout_ms")
            dom = item.get("domain")
        else:
            url = str(item or "").strip()
            sel, hl, ready, timeout_ms, dom = None, None, None, None, None
        if not url.startswith(("http://", "https://")):
            continue
        out_png = ev_dir / f"web_evidence_{idx + 1:02d}.png"
        try:
            capture_kwargs = {"selector": sel, "highlight_text": hl}
            if ready:
                capture_kwargs["ready_selector"] = str(ready)
            if timeout_ms is not None:
                capture_kwargs["timeout_ms"] = int(timeout_ms)
            res = capture_web_evidence(url, out_png, **capture_kwargs)
            if res.get("ok") and out_png.is_file():
                captured.append({
                    "ok": True,
                    "schema": res.get("schema") or "mediar.research-evidence/1",
                    "source_type": res.get("source_type") or "webpage",
                    "evidence_type": res.get("evidence_type") or "screenshot",
                    "evidence_id": res.get("evidence_id") or "",
                    "confidence": res.get("confidence") or "low",
                    "confidence_basis": res.get("confidence_basis") or "capture_completeness",
                    "url": url,
                    "img": str(out_png.resolve()),
                    "domain": dom or res.get("domain") or url,
                    "title": res.get("title") or "",
                    "final_url": res.get("final_url") or res.get("url") or url,
                    "canonical_url": res.get("canonical_url") or (res.get("source") or {}).get("canonical_url") or "",
                    "retrieved_at": res.get("retrieved_at") or "",
                    "content_excerpt": res.get("content_excerpt") or "",
                    "content_sha256": res.get("content_sha256") or (res.get("source") or {}).get("content_sha256"),
                    "content_hash_scope": res.get("content_hash_scope") or "excerpt_4000_chars",
                    "screenshot_sha256": res.get("screenshot_sha256") or (res.get("source") or {}).get("screenshot_sha256"),
                    "warnings": list(res.get("warnings") or []),
                })
            else:
                captured.append({
                    "ok": False,
                    "url": url,
                    "error": "截图工具没有返回有效证据",
                    "warnings": list(res.get("warnings") or []),
                })
        except Exception as exc:
            captured.append({"ok": False, "url": url, "error": str(exc)})

    good_imgs = [c for c in captured if c.get("ok") and c.get("img")]
    if not good_imgs:
        return spec, captured

    spec_out = json.loads(json.dumps(spec, ensure_ascii=False))
    by_url = {c["url"]: c for c in good_imgs}
    used_urls: set = set()

    _EVIDENCE_SLOT_TYPES = frozenset({
        "web_evidence_window", "chart_evidence_card", "hazard_audit_banner",
        "cinema_still_card", "evidence_clip_cutaway", "viewport_evidence",
    })

    def _is_empty_evidence_slot(ev: Dict[str, Any]) -> bool:
        if ev.get("img"):
            return False
        return bool(
            "img" in ev
            or ev.get("url")
            or ev.get("layout") == "evidence_doc_board"
            or ev.get("type") in _EVIDENCE_SLOT_TYPES
        )

    def _slots(props: Dict[str, Any]) -> List[Dict[str, Any]]:
        rows: List[Dict[str, Any]] = []
        for list_k in ("events", "boards", "zoom_events"):
            arr = props.get(list_k)
            if isinstance(arr, list):
                rows.extend(ev for ev in arr if isinstance(ev, dict) and _is_empty_evidence_slot(ev))
        return rows

    def _paste(ev: Dict[str, Any], pick: Dict[str, Any]) -> None:
        ev["img"] = pick["img"]
        if not ev.get("domain"):
            ev["domain"] = pick["domain"]
        ev.setdefault("evidence_id", pick.get("evidence_id") or "")
        ev.setdefault("source_url", pick.get("final_url") or pick.get("url") or "")
        ev.setdefault("canonical_url", pick.get("canonical_url") or "")
        ev.setdefault("source_title", pick.get("title") or "")
        ev.setdefault("evidence_confidence", pick.get("confidence") or "low")
        used_urls.add(pick["url"])

    fe_scenes = [sc for sc in spec_out.get("scenes") or [] if isinstance(sc, dict) and sc.get("template_id") in _HYPIT_FE_IDS]
    # 第一遍：事件点名了网址的，只认那个网址（截失败就空着，不拿别的页面顶）
    for sc in fe_scenes:
        for ev in _slots(sc.setdefault("props", {})):
            want = str(ev.get("url") or "").strip()
            if want and want in by_url:
                _paste(ev, by_url[want])
    # 第二遍：没点名网址的空位，按顺序分还没用过的截图
    spare = [c for c in good_imgs if c["url"] not in used_urls]
    for sc in fe_scenes:
        for ev in _slots(sc["props"]):
            if str(ev.get("url") or "").strip() or not spare:
                continue
            _paste(ev, spare.pop(0))
    for c in captured:
        if c.get("ok"):
            c["used"] = c["url"] in used_urls
    return spec_out, captured


def _apply_evidence_focus(spec: Dict[str, Any], work_dir: Path) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """事件带 ``focus`` 的证据图按规格取景裁好；手写/精简掉 ``anchor`` 或 ``focus`` 的证据板自动补齐时间窗与宽高比（不静默丢图）。"""
    from studio import evidence_focus

    scenes = spec.get("scenes")
    if not isinstance(scenes, list):
        return spec, []

    has_any_ev = False
    for sc in scenes:
        if not isinstance(sc, dict) or not isinstance(sc.get("props"), dict):
            continue
        for list_k in evidence_focus.EVENT_LISTS:
            arr = sc["props"].get(list_k)
            if isinstance(arr, list) and any(isinstance(ev, dict) and ev.get("img") for ev in arr):
                has_any_ev = True
                break
    if not has_any_ev:
        return spec, []

    spec_out = json.loads(json.dumps(spec, ensure_ascii=False))
    notes = evidence_focus.apply_to_spec(spec_out, work_dir / "evidence_focus")

    # Fallback protection for stripped/simplified boards/events missing `focus` or `t0/t1`:
    # measure real image aspect ratio and fill default timing window so screenshots are never silently blank!
    for sc in spec_out.get("scenes") or []:
        if not isinstance(sc, dict) or not isinstance(sc.get("props"), dict):
            continue
        sdur = max(1.5, float(sc.get("duration_s") or 15.0))
        for list_k in evidence_focus.EVENT_LISTS:
            arr = sc["props"].get(list_k)
            if not isinstance(arr, list):
                continue
            n_arr = max(1, len(arr))
            for idx_e, ev in enumerate(arr):
                if not isinstance(ev, dict) or not ev.get("img"):
                    continue
                if ev.get("t0") is None or ev.get("t1") is None:
                    seg_w = sdur / n_arr
                    t0_fb = round(idx_e * seg_w, 3)
                    t1_fb = round(min(sdur, (idx_e + 1) * seg_w), 3)
                    ev.setdefault("t0", t0_fb)
                    ev.setdefault("t1", max(t0_fb + 0.5, t1_fb))
                if not ev.get("img_aspect"):
                    p_img = Path(str(ev["img"])).expanduser()
                    if p_img.is_file():
                        sz = evidence_focus.probe_size(p_img)
                        if sz and sz[0] > 0 and sz[1] > 0:
                            ev["img_aspect"] = round(sz[0] / sz[1], 4)
    return spec_out, notes


def coerce_spec_input(spec: Any = None, spec_path: Optional[Any] = None) -> Dict[str, Any]:
    """统一解析 spec（支持原生 dict、JSON 字符串、本地 spec_path 文件路径、或完整 plan_video 返回对象）。"""
    raw = spec
    if (raw is None or raw == "") and spec_path:
        raw = spec_path
    if isinstance(raw, Path):
        p = raw.expanduser().resolve()
        if not p.is_file():
            raise FileNotFoundError(f"找不到规格文件：{p}")
        raw = json.loads(p.read_text(encoding="utf-8"))
    elif isinstance(raw, str):
        s = raw.strip()
        if not s:
            raise ValueError("缺少出片规格：请传入 spec 对象或 spec_path 文件路径")
        if s.startswith("{"):
            try:
                raw = json.loads(s)
            except ValueError as exc:
                raise ValueError(f"spec 字符串不是合法 JSON：{exc}（可直接传 plan_video 落盘的 spec_path）") from exc
        else:
            p = Path(s).expanduser().resolve()
            if p.is_file():
                raw = json.loads(p.read_text(encoding="utf-8"))
            else:
                raise FileNotFoundError(f"spec 既不是对象也不是已存在的规格文件路径：{s}")
    if not isinstance(raw, dict):
        raise ValueError(f"spec 必须是 JSON 对象或 spec_path 路径，收到 {type(raw).__name__}")
    if "scenes" not in raw and isinstance(raw.get("draft_spec"), dict):
        raw = raw["draft_spec"]
    return dict(raw)


def create_video(
    spec: Any = None,
    out_dir: Optional[Path] = None,
    *,
    spec_path: Optional[Any] = None,
    concurrency: int = 3,
) -> Dict[str, Any]:
    """一条逐词导演规格（plan_video 的 draft_spec 或 spec_path）→ 1080p MP4 + .fcproj + 审片总览图。"""
    require_fe_primitives_enabled()
    spec = coerce_spec_input(spec, spec_path)
    if out_dir is None:
        from studio import workspace as studio_workspace
        out_dir = studio_workspace.new_output_dir("videos", str(spec.get("title") or ""))
    out_dir = Path(out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    work_dir = out_dir / "_studio_cache"
    proj_media_dir = out_dir / "project_media"
    work_dir.mkdir(parents=True, exist_ok=True)
    proj_media_dir.mkdir(parents=True, exist_ok=True)

    # Auto-materialize any live official webpage `evidence_urls` into persistent `project_media/` so `rerender_scene` never breaks after `_studio_cache` cleanup!
    spec, web_evidence_meta = _materialize_web_evidence(spec, proj_media_dir)

    # 证据图按规格写的取景裁好（存入持久化的 project_media/evidence_focus，删掉 _studio_cache 后局部重渲依然在线）
    spec, evidence_focus_meta = _apply_evidence_focus(spec, proj_media_dir)

    raw_scenes = spec.get("scenes")
    if not isinstance(raw_scenes, list) or not raw_scenes:
        raise ValueError("spec.scenes 必须是非空数组（至少 1 个场景）")

    # 给了现成的配音（spec.voiceover）而且有逐词时间（spec.voiceover_words 或旁边的 .words.json）：
    # 和出片时配音一样，画面、字幕按「念到那个字」重排、场景时长跟着声音走（不然估的时间和真声音对不上，长出来的话被截掉）
    if spec.get("voiceover") and not isinstance(spec.get("tts"), dict) and not spec.get("silent"):
        vo_words = spec.get("voiceover_words")
        if not vo_words:
            side = Path(str(spec["voiceover"]) + ".words.json")
            vo_words = str(side) if side.is_file() else None
        if vo_words:
            from studio import anchors as _anchors

            if any(_anchors.has_anchors(rs) for rs in raw_scenes if isinstance(rs, dict)):
                pt = {"provider": "passthrough", "audio_path": str(spec["voiceover"])}
                pt["words" if isinstance(vo_words, list) else "words_json_path"] = vo_words
                spec = {k: v for k, v in spec.items() if k not in ("voiceover", "voiceover_words")}
                spec["tts"] = pt

    # 口播视频自带人声（规划时没另给配音）：取出来当成片的人声
    voice_meta: Optional[Dict[str, Any]] = None
    if spec.get("voice_from_media") and not spec.get("voiceover") and not spec.get("silent") and not isinstance(spec.get("tts"), dict):
        got_wav = _voice_from_media(spec["voice_from_media"], work_dir / "voice_from_media.wav")
        if got_wav is not None:
            spec = dict(spec, voiceover=str(got_wav))
            voice_meta = {"source": "talking_head", "media": Path(str(spec["voice_from_media"])).name}
        else:
            voice_meta = {"source": "talking_head", "error": "口播视频里没有取到声音，成片没有人声"}

    # Optional pluggable TTS synthesis (BYOK / Jarvis / local_say) when scenes carry `narration` and no `voiceover` yet
    tts_meta: Optional[Dict[str, Any]] = None
    tts_cfg = spec.get("tts")
    if isinstance(tts_cfg, dict) and not spec.get("voiceover") and not spec.get("silent"):
        narr_segs = [
            {"id": str(rs.get("id") or f"s{i + 1:02d}"), "text": str(rs.get("narration") or rs.get("script") or "").strip()}
            for i, rs in enumerate(raw_scenes)
        ]
        if any(s["text"] for s in narr_segs):
            from studio.providers.tts import synthesize_voice

            auto_wav = work_dir / "auto_voiceover.wav"
            tts_res = synthesize_voice(
                out_path=auto_wav,
                segments=[s for s in narr_segs if s["text"]],
                provider_config=tts_cfg,
                speed=float(tts_cfg.get("speed") or 1.0),
                language=str(tts_cfg.get("language") or "zh"),
                gap_s=float(tts_cfg.get("gap_s") if tts_cfg.get("gap_s") is not None else 0.16),
            )
            spec = dict(spec, voiceover=tts_res["audio_path"])
            tts_meta = {
                "provider": tts_res["provider"],
                "config_source": tts_res["config_source"],
                "words_path": tts_res["words_path"],
                "timing_source": tts_res["timing_source"],
                "duration_s": tts_res["duration_s"],
            }
            if tts_cfg.get("auto_align_duration", True):
                seg_map = {s["id"]: s for s in tts_res.get("segments") or []}
                words_by_scene: Dict[str, List[Dict[str, Any]]] = {}
                for w_tok in tts_res.get("words") or []:
                    wsid = str(w_tok.get("scene_id") or "")
                    if wsid:
                        words_by_scene.setdefault(wsid, []).append(w_tok)
                # Scene length = distance to the next voice segment (+ the crossfade overlap, 0 for hard cuts),
                # so hard-cut scenes stay locked to the voice instead of drifting by a fixed pad per scene.
                trans_pad = float(spec["transition_s"]) if spec.get("transition_s") is not None else 0.0
                seg_order = sorted((s for s in tts_res.get("segments") or [] if s.get("id")), key=lambda s: float(s.get("start") or 0.0))
                next_start = {a["id"]: float(b.get("start") or 0.0) for a, b in zip(seg_order, seg_order[1:])}
                ratio_hint = str(spec.get("ratio") or "9x16")
                updated_scenes: List[Dict[str, Any]] = []
                # 画面走到哪了（这一幕在成片里的起点）。每一幕都收在下一段声音开头：前一幕因为最短时长被垫长了，
                # 垫出来的从这一幕扣掉，不往后传（不然后面每一幕都比声音晚同样多）
                pic_cursor = 0.0
                for i, rs in enumerate(raw_scenes):
                    rs_copy = dict(rs)
                    sid = str(rs_copy.get("id") or f"s{i + 1:02d}")
                    seg_info = seg_map.get(sid)
                    if not seg_info:
                        pic_cursor += max(0.0, float(rs_copy.get("duration_s") or 0.0) - trans_pad)
                    if seg_info:
                        seg_start = float(seg_info.get("start") or 0.0)
                        seg_dur = float(seg_info["duration_s"])
                        scene_end = next_start[sid] if sid in next_start else (seg_start + seg_dur + 0.25)
                        old_dur = float(rs_copy.get("duration_s") or 0.0)
                        new_dur = round(max(1.8, scene_end - pic_cursor + trans_pad), 2)
                        scene_start = pic_cursor
                        pic_cursor += new_dur - trans_pad
                        rs_copy["duration_s"] = new_dur
                        if rs_copy.get("template_id") in _HYPIT_FE_IDS:
                            # 规格带逐词锚点：画面和字幕跟「念到那个字」走；没有锚点或对不上稿子才按比例拉伸
                            retimed = _retime_scene_to_words(
                                rs_copy, words_by_scene.get(sid) or [],
                                offset_s=scene_start, duration_s=new_dur,
                            )
                            if retimed is not None:
                                tts_meta.setdefault("retimed", {})[sid] = retimed
                            else:
                                _rescale_hypit_scene_timings(rs_copy, old_dur, new_dur)
                                if words_by_scene.get(sid):
                                    # Drop synthetic caption timing so word-timed TTS cues below rebuild exact lip/word sync
                                    rs_copy.pop("captions", None)
                        # Build word-timed short captions directly from TTS words when caller didn't pass multi-cue captions
                        if not rs_copy.get("captions") and words_by_scene.get(sid):
                            def _pick_caption_highlight(text_s: str, explicit_s: str = "") -> str:
                                if explicit_s and explicit_s in text_s:
                                    return explicit_s
                                m_hl = re.search(r"\d+(?:\.\d+)?(?:元|块|万|亿|倍|%|％|分钱)|[一二两三四五六七八九十百千万亿]+(?:元|块|万|亿|倍|分钱)", text_s)
                                return m_hl.group(0) if m_hl else ""
                            raw_src_txt = str(rs_copy.get("caption") or rs_copy.get("narration") or rs_copy.get("script") or "").strip()
                            explicit_hl = str(rs_copy.get("caption_highlight") or "")
                            if raw_src_txt:
                                clauses = [c.strip() for c in re.split(r"[，。！？；、：,;!?\n]+", raw_src_txt) if c.strip()]
                                max_c = 10 if ratio_hint == "9x16" else 16
                                unit_orphans = set("倍元块万亿%％年月天个家人次")
                                wrapped: List[str] = []
                                for cl in clauses:
                                    cur_cl = cl
                                    while len(cur_cl) > max_c:
                                        cut_i = max_c - 1
                                        if cur_cl[cut_i - 1].isascii() and (cur_cl[cut_i - 1].isalnum() or cur_cl[cut_i - 1] in "._+-") and cur_cl[cut_i].isascii() and (cur_cl[cut_i].isalnum() or cur_cl[cut_i] in "._+-%"):
                                            s_tok = cut_i
                                            while s_tok > 0 and cur_cl[s_tok - 1].isascii() and (cur_cl[s_tok - 1].isalnum() or cur_cl[s_tok - 1] in "._+-"):
                                                s_tok -= 1
                                            e_tok = cut_i
                                            while e_tok < len(cur_cl) and cur_cl[e_tok].isascii() and (cur_cl[e_tok].isalnum() or cur_cl[e_tok] in "._+-%"):
                                                e_tok += 1
                                            if s_tok >= 3:
                                                cut_i = s_tok
                                            elif e_tok <= min(len(cur_cl) - 1, max_c + 2):
                                                cut_i = e_tok
                                        if 0 < cut_i < len(cur_cl) and cur_cl[cut_i] in unit_orphans and cut_i + 1 <= len(cur_cl):
                                            cut_i += 1
                                        head_part = cur_cl[:cut_i].strip()
                                        tail_part = cur_cl[cut_i:].strip()
                                        if not tail_part:
                                            break
                                        wrapped.append(head_part)
                                        cur_cl = tail_part
                                    if cur_cl:
                                        if wrapped and ((len(cur_cl) == 1 and len(wrapped[-1]) + 1 <= max_c + 2) or (len(cur_cl) <= 3 and len(wrapped[-1]) + len(cur_cl) + 1 <= max_c + 1)):
                                            sep = "" if (wrapped[-1][-1].isdigit() or cur_cl[0] in unit_orphans) else " "
                                            wrapped[-1] = f"{wrapped[-1]}{sep}{cur_cl}".strip()
                                        else:
                                            wrapped.append(cur_cl)
                                sc_words = words_by_scene[sid]
                                if wrapped and sc_words:
                                    tot_chars = max(1, sum(len(re.sub(r"\s+", "", x)) for x in wrapped))
                                    w_idx = 0
                                    cues: List[Dict[str, Any]] = []
                                    for c_idx, c_txt in enumerate(wrapped):
                                        share = len(re.sub(r"\s+", "", c_txt)) / tot_chars
                                        take = max(1, int(round(share * len(sc_words))))
                                        chunk = sc_words[w_idx : w_idx + take] if c_idx < len(wrapped) - 1 else sc_words[w_idx:]
                                        w_idx += len(chunk)
                                        if not chunk:
                                            t0_c = cues[-1]["t1"] if cues else 0.05
                                            t1_c = min(seg_dur, t0_c + max(0.35, seg_dur * share))
                                        else:
                                            t0_c = max(0.04, float(chunk[0]["start"]) - scene_start)
                                            t1_c = max(t0_c + 0.18, float(chunk[-1]["end"]) - scene_start)
                                        cue_obj: Dict[str, Any] = {"t0": round(t0_c, 3), "t1": round(t1_c, 3), "text": c_txt}
                                        hl = _pick_caption_highlight(c_txt, explicit_hl)
                                        if hl:
                                            cue_obj["highlight"] = hl
                                        cues.append(cue_obj)
                                    if cues:
                                        cues[0]["t0"] = 0.05
                                        cues[-1]["t1"] = round(max(cues[-1]["t0"] + 0.25, rs_copy["duration_s"] - 0.06), 3)
                                        rs_copy["captions"] = cues
                    updated_scenes.append(rs_copy)
                raw_scenes = updated_scenes

    # 出片时才生成的人声（口播视频里取出来的、配音服务配的）在 _studio_cache 里：拷进 project_media，
    # 删了缓存以后局部重渲（rerender_scene）重混还找得到人声
    if spec.get("voiceover"):
        vo_p = Path(str(spec["voiceover"]))
        try:
            in_cache = vo_p.resolve().is_relative_to(work_dir.resolve())
        except (OSError, ValueError):
            in_cache = False
        if in_cache and vo_p.is_file():
            proj_media_dir.mkdir(parents=True, exist_ok=True)
            kept = proj_media_dir / ("voice_source" + (vo_p.suffix or ".wav"))
            shutil.copy2(vo_p, kept)
            spec = dict(spec, voiceover=str(kept))

    norm_bundle = brain_client.normalize_spec(spec, assigned_scenes=raw_scenes)
    style = norm_bundle["style"]
    ratio = norm_bundle["ratio"]
    fps = int(spec.get("fps") or 30)
    title = str(spec.get("title") or "mediar 作品").strip()
    scenes = norm_bundle["scenes"]
    default_cap_style = norm_bundle["default_caption_style"]
    default_top_banner = spec.get("top_banner")
    _render_scenes_batch(scenes, style, work_dir, fps=fps, concurrency=concurrency, plan_token=norm_bundle.get("plan_token"))

    manifest: Dict[str, Any] = {
        "schema": "mediar.studio-manifest/1",
        "title": title,
        "platform": str(spec.get("platform") or ("douyin" if ratio == "9x16" else "bilibili")),
        "playbook": spec.get("playbook"),
        "creator_preset_v3": spec.get("creator_preset_v3"),
        "source_video_id": spec.get("source_video_id"),
        "creator": spec.get("creator"),
        "vertical": spec.get("vertical"),
        "style": style["id"],
        "style_config": style,
        "ratio": ratio,
        "fps": fps,
        "silent": bool(spec.get("silent", False)),
        "caption_style": default_cap_style,
        "top_banner": default_top_banner,
        "lufs_target": spec.get("lufs_target") or style.get("lufs_target"),
        "lra_target": spec.get("lra_target") or style.get("lra_target"),
        "bgm_rel_db": spec.get("bgm_rel_db") or style.get("bgm_rel_db"),
        "voiceover": str(Path(spec["voiceover"]).resolve()) if spec.get("voiceover") else None,
        "tts_meta": tts_meta,
        "bgm": str(Path(spec["bgm"]).resolve()) if spec.get("bgm") else None,
        "bgm_mood": spec.get("bgm_mood") or style.get("bgm_mood"),
        "duck_bgm": bool(spec.get("duck_bgm", False)),
        "drop_events": list(spec.get("drop_events") or []),
        "rehook_schedule": list(spec.get("rehook_schedule") or []),
        "sfx": spec.get("sfx", True) is not False,
        "transition": spec.get("transition") or style.get("transition", "cut"),
        "transition_s": float(spec["transition_s"]) if "transition_s" in spec else float(style.get("transition_s", 0.0)),
        **({"web_evidence": web_evidence_meta} if web_evidence_meta else {}),
        "scenes": scenes,
    }
    res = _assemble_and_master(manifest, work_dir, out_dir)
    if web_evidence_meta:
        res["web_evidence"] = web_evidence_meta
    if voice_meta:
        res["voice"] = voice_meta
    if evidence_focus_meta:
        res["evidence_focus"] = evidence_focus_meta
    if tts_meta and tts_meta.get("retimed"):
        res["retimed_to_voice"] = tts_meta["retimed"]
    return res


def rerender_scene(
    project_dir: Path,
    scene_id: str,
    updates: Dict[str, Any],
) -> Dict[str, Any]:
    """Parametrically update ONE scene (text/props/template/style/duration/caption) and rebuild only that scene."""
    require_fe_primitives_enabled()
    out_dir = Path(project_dir).resolve()
    manifest_file = out_dir / "studio_manifest.json"
    if not manifest_file.is_file():
        raise FileNotFoundError(f"找不到 studio_manifest.json：{manifest_file}（请给 create_video 的输出目录）")
    manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
    work_dir = out_dir / "_studio_cache"

    norm_rr = brain_client.normalize_rerender_scene(manifest, scene_id, updates)
    target_idx = int(norm_rr["target_idx"])
    style = norm_rr["style_config"]
    manifest["style"] = norm_rr["style_id"]
    manifest["style_config"] = style
    normalized = norm_rr["normalized_scene"]
    manifest["scenes"][target_idx] = normalized

    # Re-render ONLY this one scene; restore any cleaned sibling scene clips from persistent `project_media/` first!
    scenes_cache = work_dir / "scenes"
    scenes_cache.mkdir(parents=True, exist_ok=True)
    proj_media_dir = out_dir / "project_media"
    to_render = [normalized]
    for idx_s, sc_other in enumerate(manifest["scenes"]):
        if idx_s == target_idx:
            continue
        cached_mp4 = scenes_cache / f"{sc_other['id']}.mp4"
        persisted_mp4 = proj_media_dir / f"{sc_other['id']}.mp4"
        if not cached_mp4.is_file() and persisted_mp4.is_file():
            shutil.copy2(persisted_mp4, cached_mp4)
        if not cached_mp4.is_file():
            to_render.append(sc_other)
    _render_scenes_batch(
        to_render, style, work_dir, fps=int(manifest.get("fps", 30)),
        concurrency=min(4, max(1, len(to_render))), plan_token=norm_rr.get("plan_token"),
    )
    res = _assemble_and_master(manifest, work_dir, out_dir)
    res["rerendered_scene"] = normalized["id"]
    return res


def _preview_canvas_bg_and_props(sc: Dict[str, Any]) -> Tuple[str, Dict[str, Any], Optional[Path]]:
    """Resolve fast preview canvas background color, runtime HUD flags, and optional live background media for still preview."""
    tid = str(sc.get("template_id") or "")
    p = dict(sc.get("props") or {})
    src_raw = p.get("src_media") or sc.get("bg_media")
    if not src_raw and isinstance(p.get("clips"), list) and p["clips"]:
        first_c = p["clips"][0]
        src_raw = (first_c.get("media") or first_c.get("path")) if isinstance(first_c, dict) else first_c
    live_src = Path(str(src_raw)).expanduser().resolve() if src_raw and Path(str(src_raw)).expanduser().is_file() else None

    if tid == "FE_13_vertical_shell_presenter":
        # 规格里的公开字段（mode_segments / shell_layout / shell_pip）在出片时由 footage_edit 折算成几何；
        # 预览帧不进 footage_edit，这里按 1080x1920 的同一套规则补上，不然预览永远是默认 aroll_dock/full
        if not isinstance(p.get("_shell_geom"), dict):
            H13 = 1920
            layout13 = "dock" if str(p.get("shell_layout") or "").strip().lower() == "dock" else "full"
            band13 = int(round(H13 * 0.74 / 2) * 2)
            sp13 = p.get("shell_pip") if isinstance(p.get("shell_pip"), dict) else {}
            try:
                d13 = max(64, int(round(float(sp13.get("d", 1080 * 0.17)) / 2)) * 2)
                x13 = max(0, min(1080 - d13, int(round(float(sp13.get("x", 1080 * 0.044))))))
                y13 = max(0, min(H13 - d13, int(round(float(sp13.get("y", H13 * 0.625))))))
            except (TypeError, ValueError):
                d13 = max(64, int(round(1080 * 0.17 / 2)) * 2)
                x13, y13 = int(round(1080 * 0.044)), int(round(H13 * 0.625))
            p["_shell_geom"] = {
                "layout": layout13, "aroll_h": band13 if layout13 == "dock" else H13,
                "band_top": band13, "pip_x": x13, "pip_y": y13,
                "pip_w": d13, "pip_h": d13, "pip_shape": "circle",
            }
        if not isinstance(p.get("_mode_segments"), list):
            ms13 = p.get("mode_segments")
            dur13 = float(sc.get("duration_s") or 0.0)
            p["_mode_segments"] = list(ms13) if isinstance(ms13, list) and ms13 else [{"t0": 0.0, "t1": dur13, "mode": "aroll_dock"}]
        p["_has_live_video"] = bool(live_src)
        return "#111318", p, live_src
    if tid == "FE_14_whiteboard_progressive":
        th = str(p.get("theme") or "paper_cream").lower()
        bg = "#F6F1E7" if "parchment" in th else ("#F8FAFC" if "clinical" in th else ("#0F141D" if "dark_editorial" in th else ("#1B2026" if ("chalk" in th or "dark" in th) else "#FDFDFB")))
        return bg, p, None
    if tid == "FE_15_meme_essay_stream":
        return "#050609", p, None
    if tid == "FE_16_cinema_letterbox_commentary":
        p["_has_live_video"] = bool(live_src)
        return "#050608", p, live_src
    if tid == "FE_17_screen_demo_zoom":
        p["_has_live_screen"] = bool(live_src)
        return "#0D1117", p, live_src
    if tid == "FE_18_product_spec_compare":
        has_dual = bool(
            p.get("compare_media_a") and Path(str(p["compare_media_a"])).expanduser().is_file()
            and p.get("compare_media_b") and Path(str(p["compare_media_b"])).expanduser().is_file()
        )
        p["_dual_live_compare"] = has_dual
        p["_has_live_video"] = bool(live_src)
        bg = "#F3F5F8" if str(p.get("theme") or "").lower() == "light_review" else "#0B0D12"
        return bg, p, live_src
    if tid == "FE_19_tactics_telestrator":
        p["_has_match_video"] = bool(live_src)
        return "#0A1018", p, live_src
    if tid == "FE_20_dual_speaker_podcast":
        has_dual = bool(
            p.get("speaker_a_media") and Path(str(p["speaker_a_media"])).expanduser().is_file()
            and p.get("speaker_b_media") and Path(str(p["speaker_b_media"])).expanduser().is_file()
        )
        if not has_dual and not live_src:
            p["_audio_podcast_stage"] = True
        return "#111012", p, live_src
    if tid == "FE_21_cinematic_vlog_coach":
        p["_has_live_footage"] = bool(live_src)
        sm21 = str(p.get("sub_mode") or "fitness_coach").lower()
        bg = "#F4F0E6" if sm21 == "poetic_craft" else ("#12161F" if sm21 == "fitness_coach" else "#0E1015")
        return bg, p, live_src
    return "#111318", p, live_src


def render_preview_frames(
    spec: Any = None,
    out_dir: Optional[Path] = None,
    *,
    spec_path: Optional[Any] = None,
    timestamps: Optional[List[float]] = None,
    max_frames: int = 9,
) -> Dict[str, Any]:
    """3 秒级关键帧静帧预检：不编码整条视频、不混音，直接并发渲染各事件与高亮框的 1080p PNG 关键帧 + 总览拼图。"""
    require_fe_primitives_enabled()
    from studio import CHROME_HTML_RENDERER
    from studio.local_render_server import EphemeralRenderServer
    from studio.qa.visual_audit import compact_contact_sheet_jpg

    spec_obj = coerce_spec_input(spec, spec_path)
    if out_dir is None:
        from studio import workspace as studio_workspace
        out_dir = studio_workspace.new_output_dir("previews", str(spec_obj.get("title") or "preview"))
    out_dir = Path(out_dir).expanduser().resolve()
    frames_dir = out_dir / "preview_frames"
    work_dir = out_dir / "_preview_cache"
    frames_dir.mkdir(parents=True, exist_ok=True)
    work_dir.mkdir(parents=True, exist_ok=True)

    spec_obj, web_ev = _materialize_web_evidence(spec_obj, work_dir)
    spec_obj, focus_meta = _apply_evidence_focus(spec_obj, work_dir)
    norm = brain_client.normalize_spec(spec_obj)
    style = norm["style"]
    ratio = norm["ratio"]
    scenes = norm["scenes"]
    w, h = (1920, 1080) if ratio == "16x9" else (1080, 1920)

    # Compute cumulative scene start offsets
    offsets: List[float] = []
    acc = 0.0
    for sc in scenes:
        offsets.append(acc)
        acc += float(sc["duration_s"])
    total_dur = max(0.5, round(acc, 3))

    # Pick target global timestamps (explicit OR auto-extracted from events/boards/highlights)
    picks: List[Tuple[float, str]] = []
    if timestamps:
        for ts in timestamps[: max(1, min(16, int(max_frames or 9)))]:
            gt = round(min(max(0.05, float(ts)), max(0.05, total_dur - 0.08)), 3)
            picks.append((gt, f"{gt:.2f}s"))
    else:
        for sc, st0 in zip(scenes, offsets):
            sd = float(sc["duration_s"])
            sid = sc["id"]
            p = sc.get("props") or {}
            items = (
                list(p.get("events") or [])
                + list(p.get("boards") or [])
                + list(p.get("zoom_events") or [])
                + list(p.get("workout_steps") or [])
            )
            items = sorted((it for it in items if isinstance(it, dict) and it.get("t0") is not None), key=lambda x: float(x["t0"]))
            if not items:
                picks.append((round(st0 + min(sd * 0.5, max(0.2, sd - 0.1)), 3), f"{sid} mid"))
                continue
            for it in items:
                it0 = float(it.get("t0", 0.0))
                it1 = float(it.get("t1", min(sd, it0 + 2.5)))
                mid_local = min(sd - 0.08, max(0.08, it0 + min(0.9, max(0.32, (it1 - it0) * 0.45))))
                lbl = str(it.get("type") or it.get("layout") or sid)[:16]
                picks.append((round(st0 + mid_local, 3), f"{sid} {lbl}"))
                for hl in (it.get("highlights") or []):
                    if isinstance(hl, dict) and hl.get("t0") is not None:
                        ht = min(sd - 0.08, max(0.08, float(hl["t0"]) + 0.36))
                        picks.append((round(st0 + ht, 3), f"{sid} highlight"))
        # Deduplicate close timestamps (< 0.35s apart) and cap to max_frames
        dedup: List[Tuple[float, str]] = []
        for gt, lbl in sorted(picks, key=lambda x: x[0]):
            if dedup and abs(gt - dedup[-1][0]) < 0.35 and "highlight" not in lbl:
                continue
            dedup.append((gt, lbl))
        limit_n = max(1, min(16, int(max_frames or 9)))
        if len(dedup) > limit_n:
            idxs = sorted({round(i * (len(dedup) - 1) / max(1, limit_n - 1)) for i in range(limit_n)})
            dedup = [dedup[i] for i in idxs]
        picks = dedup or [(round(min(0.8, total_dur * 0.5), 3), "s01")]

    tids = sorted({sc["template_id"] for sc in scenes if sc.get("template_id")})
    bundle = brain_client.fetch_render_bundle("footage_edit", tids, plan_token=norm.get("plan_token"))

    jobs: List[Dict[str, Any]] = []
    frame_records: List[Dict[str, Any]] = []
    composite_tasks: List[Tuple[Path, Path, Path]] = []

    with EphemeralRenderServer({"footage_edit": bundle}) as srv:
        shell_url = srv.shell_url("footage_edit")
        for idx, (gt, lbl) in enumerate(picks, start=1):
            # Map global timestamp to (scene, local_t)
            sc_idx = 0
            for k in range(len(scenes)):
                if k == len(scenes) - 1 or gt < offsets[k + 1] - 1e-4:
                    sc_idx = k
                    break
            sc = scenes[sc_idx]
            local_t = round(max(0.0, min(float(sc["duration_s"]) - 0.04, gt - offsets[sc_idx])), 3)
            cbg, hud_props, live_src = _preview_canvas_bg_and_props(sc)
            out_png = frames_dir / f"preview_{idx:02d}_{gt:.2f}s.png"
            omit_bg = live_src is not None
            hud_out = (work_dir / f"hud_{idx:02d}.png") if omit_bg else out_png
            hud_spec = srv.rewrite_spec_media(
                {
                    "template_id": sc["template_id"],
                    "ratio": ratio,
                    "duration_s": float(sc["duration_s"]),
                    "accent": sc.get("caption_accent") or style.get("accent") or "#FF6A00",
                    "props": hud_props,
                    "captions": sc.get("captions") or [],
                    **({} if omit_bg else {"canvas_bg": cbg}),
                },
                base_dir=work_dir,
            )
            jobs.append({
                "id": f"pv_{idx:02d}",
                "mode": "still",
                "stageShell": shell_url,
                "width": w,
                "height": h,
                "seekSec": local_t,
                "omitBackground": omit_bg,
                "format": "png",
                "templateSpec": hud_spec,
                "outPath": str(hud_out),
            })
            if omit_bg and live_src is not None:
                bg_png = work_dir / f"bg_{idx:02d}.png"
                ffmpeg_compat.run(
                    [
                        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                        "-ss", f"{local_t:.2f}", "-i", str(live_src),
                        "-frames:v", "1",
                        "-vf", f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h}",
                        str(bg_png),
                    ],
                    capture_output=True,
                )
                composite_tasks.append((bg_png, hud_out, out_png))
            frame_records.append({
                "index": idx,
                "at_s": gt,
                "scene_id": sc["id"],
                "local_s": local_t,
                "template_id": sc["template_id"],
                "label": lbl,
                "path": str(out_png),
            })

        jobs_file = work_dir / "preview_jobs.json"
        jobs_file.write_text(json.dumps(jobs, ensure_ascii=False, indent=2), encoding="utf-8")
        node_bin = ffmpeg_compat.resolve("node") or "node"
        r = ffmpeg_compat.run(
            [node_bin, str(CHROME_HTML_RENDERER), "--jobs", str(jobs_file), "--concurrency", str(min(4, max(1, len(jobs))))],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
        if r.returncode != 0:
            raise RuntimeError(f"关键帧预览渲染失败（exit {r.returncode}）：\n{r.stderr[-1200:]}")

    for bg_p, hud_p, dst_p in composite_tasks:
        if bg_p.is_file() and hud_p.is_file():
            ffmpeg_compat.run(
                [
                    "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                    "-i", str(bg_p), "-i", str(hud_p),
                    "-filter_complex", "[0:v][1:v]overlay=0:0",
                    "-frames:v", "1", str(dst_p),
                ],
                check=True,
            )
        elif hud_p.is_file():
            shutil.copy2(hud_p, dst_p)

    # Assemble high-res preview sheet
    sheet_png = out_dir / "preview_sheet.png"
    valid_pngs = [Path(fr["path"]) for fr in frame_records if Path(fr["path"]).is_file()]
    if len(valid_pngs) == 1:
        shutil.copy2(valid_pngs[0], sheet_png)
    elif len(valid_pngs) >= 2:
        n_p = len(valid_pngs)
        cols = 3 if n_p >= 5 else 2
        rows = (n_p + cols - 1) // cols
        cell_w = 640 if ratio == "9x16" else 960
        scaled: List[Path] = []
        for k_i, vp in enumerate(valid_pngs):
            sp = work_dir / f"cell_{k_i:02d}.png"
            ffmpeg_compat.run(
                ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(vp), "-vf", f"scale={cell_w}:-2:flags=lanczos", str(sp)],
                check=True,
            )
            scaled.append(sp)
        while len(scaled) < cols * rows:
            scaled.append(scaled[-1])
        in_args: List[str] = []
        for sp in scaled:
            in_args += ["-i", str(sp)]
        st_in = "".join(f"[{i}:v]" for i in range(len(scaled)))
        lay = []
        for idx_l in range(len(scaled)):
            ri, ci = divmod(idx_l, cols)
            xe = "0" if ci == 0 else "+".join(f"w{c}" for c in range(ci))
            ye = "0" if ri == 0 else "+".join(f"h{r_k * cols}" for r_k in range(ri))
            lay.append(f"{xe}_{ye}")
        ffmpeg_compat.run(
            ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", *in_args, "-filter_complex", f"{st_in}xstack=inputs={len(scaled)}:layout={'|'.join(lay)}:fill=0x111111[g]", "-map", "[g]", str(sheet_png)],
            check=True,
        )
    sheet_jpg = compact_contact_sheet_jpg(sheet_png) if sheet_png.is_file() else sheet_png
    shutil.rmtree(work_dir, ignore_errors=True)
    return {
        "ok": True,
        "title": str(spec_obj.get("title") or ""),
        "ratio": ratio,
        "duration_s": total_dur,
        "scene_count": len(scenes),
        "frame_count": len(frame_records),
        "frames": frame_records,
        "preview_sheet": str(sheet_png),
        "preview_sheet_jpg": str(sheet_jpg),
        "out_dir": str(out_dir),
        **({"web_evidence": web_ev} if web_ev else {}),
        **({"evidence_focus": focus_meta} if focus_meta else {}),
    }
