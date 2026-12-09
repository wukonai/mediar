"""Unified cinematic color grading, vignette, live-base dim/blur, and smooth Ken Burns push/pull."""
from __future__ import annotations


from studio import ffmpeg_compat
from pathlib import Path
from typing import Dict, Optional

COLOR_GRADES: Dict[str, Dict[str, str]] = {
    "apple_clean": {
        "name": "苹果清透中性灰",
        "grade": "eq=contrast=1.06:brightness=0.02:saturation=0.88,colorbalance=rs=-0.02:gs=0.0:bs=0.03:rm=-0.01:bm=0.02",
        "vignette": "vignette=angle=PI/5.2",
        "live_dim": "eq=contrast=1.02:brightness=0.10:saturation=0.45,gblur=sigma=10",
    },
    "wallstreet_navy": {
        "name": "华尔街深蓝暖金",
        "grade": "eq=contrast=1.10:brightness=-0.05:saturation=0.82,colorbalance=rs=-0.05:gs=-0.02:bs=0.07:rh=0.05:gh=0.02:bh=-0.03",
        "vignette": "vignette=angle=PI/4.2",
        "live_dim": "eq=contrast=1.06:brightness=-0.16:saturation=0.58,gblur=sigma=8",
    },
    "ft_warm": {
        "name": "金融时报暖胶片",
        "grade": "eq=contrast=1.05:brightness=0.01:saturation=0.84,colorbalance=rs=0.04:gs=0.01:bs=-0.05:rh=0.05:gh=0.02:bh=-0.04",
        "vignette": "vignette=angle=PI/5.0",
        "live_dim": "eq=contrast=1.02:brightness=0.08:saturation=0.42,gblur=sigma=10",
    },
    "documentary_dark": {
        "name": "纪实暗调压暗",
        "grade": "eq=contrast=1.08:brightness=-0.09:saturation=0.68,colorbalance=rs=0.02:gs=-0.01:bs=-0.02",
        "vignette": "vignette=angle=PI/3.8",
        "live_dim": "eq=contrast=1.05:brightness=-0.18:saturation=0.55,gblur=sigma=6",
    },
    "tech_slate": {
        "name": "深空科技冷青",
        "grade": "eq=contrast=1.10:brightness=-0.06:saturation=0.78,colorbalance=rs=-0.06:gs=0.01:bs=0.08:rh=-0.02:gh=0.02:bh=0.05",
        "vignette": "vignette=angle=PI/4.0",
        "live_dim": "eq=contrast=1.06:brightness=-0.16:saturation=0.52,gblur=sigma=8",
    },
    "cinema_teal_orange": {
        "name": "电影青橙暗调（拉片感）",
        "grade": "eq=contrast=1.12:brightness=-0.04:saturation=0.92,colorbalance=rs=-0.08:gs=0.02:bs=0.08:rh=0.08:gh=0.02:bh=-0.06",
        "vignette": "vignette=angle=PI/3.9",
        "live_dim": "eq=contrast=1.08:brightness=-0.16:saturation=0.60,gblur=sigma=7",
    },
    "science_matte_slate": {
        "name": "科普冷石板哑光",
        "grade": "eq=contrast=1.05:brightness=-0.03:saturation=0.76,colorbalance=rs=-0.04:gs=0.01:bs=0.05",
        "vignette": "vignette=angle=PI/4.5",
        "live_dim": "eq=contrast=1.04:brightness=-0.15:saturation=0.48,gblur=sigma=9",
    },
    "epic_gold_ink": {
        "name": "历史暖金墨韵胶片",
        "grade": "eq=contrast=1.08:brightness=-0.02:saturation=0.80,colorbalance=rs=0.05:gs=0.02:bs=-0.06:rh=0.07:gh=0.03:bh=-0.05",
        "vignette": "vignette=angle=PI/4.0",
        "live_dim": "eq=contrast=1.04:brightness=0.04:saturation=0.45,gblur=sigma=9",
    },
    "warm_food_film": {
        "name": "美食生活暖胶片食欲色",
        "grade": "eq=contrast=1.08:brightness=0.03:saturation=1.14,colorbalance=rs=0.05:gs=0.02:bs=-0.05:rh=0.06:gh=0.02:bh=-0.04",
        "vignette": "vignette=angle=PI/5.2",
        "live_dim": "eq=contrast=1.02:brightness=0.08:saturation=0.62,gblur=sigma=8",
    },
    "douyin_vivid_punch": {
        "name": "抖音高反差吸睛通透色",
        "grade": "eq=contrast=1.14:brightness=0.01:saturation=1.12,colorbalance=rs=0.02:gs=0.0:bs=0.02",
        "vignette": "vignette=angle=PI/4.6",
        "live_dim": "eq=contrast=1.08:brightness=-0.14:saturation=0.65,gblur=sigma=6",
    },
    "clinical_skin_bright": {
        "name": "美妆医普清透肤色亮调",
        "grade": "eq=contrast=1.03:brightness=0.04:saturation=0.92,colorbalance=rs=0.02:gs=0.01:bs=-0.01:rh=0.02:gh=0.01:bh=0.0",
        "vignette": "vignette=angle=PI/5.6",
        "live_dim": "eq=contrast=1.01:brightness=0.12:saturation=0.45,gblur=sigma=10",
    },
    "doc_natural_film": {
        "name": "纪实访谈自然胶片（去滤镜真实质感）",
        "grade": "eq=contrast=1.07:brightness=-0.01:saturation=0.78,colorbalance=rs=0.02:gs=0.0:bs=-0.03:rh=0.03:gh=0.01:bh=-0.02",
        "vignette": "vignette=angle=PI/4.1",
        "live_dim": "eq=contrast=1.05:brightness=-0.14:saturation=0.50,gblur=sigma=8",
    },
    "outdoor_landscape_crisp": {
        "name": "户外风光通透锐利色",
        "grade": "eq=contrast=1.11:brightness=0.02:saturation=1.06,colorbalance=rs=-0.02:gs=0.01:bs=0.03:rh=0.03:gh=0.01:bh=-0.02",
        "vignette": "vignette=angle=PI/5.0",
        "live_dim": "eq=contrast=1.04:brightness=-0.10:saturation=0.56,gblur=sigma=7",
    },
    "blueprint_neutral_sharp": {
        "name": "录屏评测与手工工程中性锐利灰",
        "grade": "eq=contrast=1.08:brightness=0.01:saturation=0.90,colorbalance=rs=-0.01:gs=0.0:bs=0.02",
        "vignette": "vignette=angle=PI/5.4",
        "live_dim": "eq=contrast=1.02:brightness=0.09:saturation=0.42,gblur=sigma=10",
    },
    "ecommerce_vivid_clean": {
        "name": "带货选品棚拍通透质感色",
        "grade": "eq=contrast=1.07:brightness=0.03:saturation=1.05,colorbalance=rs=0.02:gs=0.01:bs=-0.01:rh=0.02:gh=0.01:bh=0.0",
        "vignette": "vignette=angle=PI/5.6",
        "live_dim": "eq=contrast=1.02:brightness=0.11:saturation=0.52,gblur=sigma=9",
    },
    "sports_broadcast_punch": {
        "name": "赛事转播高对比饱满草皮色",
        "grade": "eq=contrast=1.13:brightness=0.0:saturation=1.10,colorbalance=rs=-0.02:gs=0.02:bs=0.03:rh=0.03:gh=0.01:bh=-0.02",
        "vignette": "vignette=angle=PI/4.4",
        "live_dim": "eq=contrast=1.07:brightness=-0.15:saturation=0.58,gblur=sigma=7",
    },
}


ENGINE_S_GRADES: Dict[str, str] = {
    "amber": "colorchannelmixer=rr=1.00:rg=0.00:rb=0.00:gr=0.00:gg=0.70:gb=0.00:br=0.00:bg=0.00:bb=0.06",
    "blue": "colorchannelmixer=rr=0.14:rg=0.00:rb=0.00:gr=0.00:gg=0.34:gb=0.00:br=0.00:bg=0.00:bb=1.00",
    "mono": "hue=s=0",
}


def build_footage_filter(
    width: int,
    height: int,
    duration_s: float,
    fps: int = 30,
    grade_id: str = "apple_clean",
    *,
    live_base: bool = False,
    push_pct_per_s: float = 1.9,
    vignette: bool = True,
    blur_sigma: Optional[float] = None,
    dim_footage: bool = False,
    grade_tint: Optional[str] = None,
) -> str:
    g = COLOR_GRADES.get(grade_id) or COLOR_GRADES["apple_clean"]
    frames = max(1, int(round(duration_s * fps)))
    parts = [f"fps={fps}"]

    if abs(push_pct_per_s) > 0.05:
        # Smooth sub-pixel scale + animated crop (faster and sharper than zoompan for video clips)
        max_zoom = 1.0 + abs(push_pct_per_s) / 100.0 * duration_s
        max_zoom = min(1.18, max(1.02, max_zoom))
        sw = int(round(width * max_zoom / 2)) * 2
        sh = int(round(height * max_zoom / 2)) * 2
        parts.append(f"scale={sw}:{sh}:force_original_aspect_ratio=increase")
        parts.append(f"crop={sw}:{sh}")
        if push_pct_per_s > 0:
            # Gentle push-in from full scaled frame -> tighter center
            parts.append(
                f"crop=w='round({sw}-({sw}-{width})*min(1,n/{frames}))':h='round({sh}-({sh}-{height})*min(1,n/{frames}))'"
                f":x='round((iw-ow)/2)':y='round((ih-oh)/2)'"
            )
        else:
            # Gentle pull-out
            parts.append(
                f"crop=w='round({width}+({sw}-{width})*min(1,n/{frames}))':h='round({height}+({sh}-{height})*min(1,n/{frames}))'"
                f":x='round((iw-ow)/2)':y='round((ih-oh)/2)'"
            )
        parts.append(f"scale={width}:{height}:flags=lanczos")
    else:
        parts.append(f"scale={width}:{height}:force_original_aspect_ratio=increase")
        parts.append(f"crop={width}:{height}")

    parts.append("setsar=1")
    if blur_sigma is not None:
        # Explicit Engine A §3.2 (sigma=4) or Engine S 1.4 (sigma=14 dark / 4.5 light washed) live-footage backdrop mode
        if dim_footage:
            parts.append("eq=saturation=0.55:brightness=-0.10:contrast=1.05")
        elif live_base:
            parts.append("eq=contrast=1.02:brightness=0.06:saturation=0.45")
        else:
            parts.append(g["grade"])
        if blur_sigma > 0.1:
            short_side = min(width, height)
            scaled_sig = max(0.5, float(blur_sigma) * (short_side / 1080.0))
            parts.append(f"gblur=sigma={scaled_sig:.2f}")
    elif dim_footage:
        parts.append("eq=saturation=0.55:brightness=-0.10:contrast=1.05")
    else:
        parts.append(g["live_dim"] if live_base else g["grade"])

    if grade_tint and grade_tint.lower() in ENGINE_S_GRADES:
        parts.append(ENGINE_S_GRADES[grade_tint.lower()])

    if vignette:
        parts.append(g["vignette"])
    parts.append("format=yuv420p")
    return ",".join(parts)


def prepare_graded_footage(
    src_path: Path,
    out_path: Path,
    *,
    width: int,
    height: int,
    duration_s: float,
    start_s: float = 0.0,
    fps: int = 30,
    grade_id: str = "apple_clean",
    live_base: bool = False,
    push_pct_per_s: float = 1.9,
    blur_sigma: Optional[float] = None,
    dim_footage: bool = False,
    grade_tint: Optional[str] = None,
    vignette: bool = True,
) -> Path:
    src = Path(src_path).resolve()
    out = Path(out_path).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    is_img = src.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp", ".bmp")
    vf = build_footage_filter(
        width,
        height,
        duration_s,
        fps=fps,
        grade_id=grade_id,
        live_base=live_base,
        push_pct_per_s=push_pct_per_s,
        vignette=vignette,
        blur_sigma=blur_sigma,
        dim_footage=dim_footage,
        grade_tint=grade_tint,
    )
    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error"]
    if is_img:
        cmd += ["-loop", "1", "-framerate", str(fps), "-i", str(src)]
    else:
        cmd += ["-stream_loop", "-1", "-ss", f"{max(0.0, start_s):.3f}", "-i", str(src)]
    cmd += [
        "-t", f"{duration_s:.3f}",
        "-vf", vf,
        "-an",
        "-c:v", "libx264", "-crf", "17", "-preset", "veryfast",
        "-pix_fmt", "yuv420p", "-colorspace", "bt709",
        str(out),
    ]
    ffmpeg_compat.run(cmd, check=True)
    return out
