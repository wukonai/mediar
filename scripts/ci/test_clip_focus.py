"""源片比目标画幅更竖 / 更横时，多出来的那一边按 focus_xy 取，不一律取正中。

用一条合成片：竖条 9:16，上面 12% 是白、其余黑。塞进横窗（980x620）：
取偏上（focus_y=0.15）时窗口顶部要有白；默认（0.45）时窗口顶部不该是整条白。
"""
import os, subprocess, sys, tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("MEDIAR_HOME", tempfile.mkdtemp(prefix="mediar-home-"))
from studio.engines.footage_edit import _prepare_clean_clip  # noqa: E402


def top_luma(mp4: Path) -> float:
    out = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(mp4), "-vf", "crop=iw:40:0:0,scale=1:1", "-frames:v", "1",
         "-f", "rawvideo", "-pix_fmt", "gray", "-"], capture_output=True, check=True).stdout
    return out[0]


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="clipfocus-"))
    src = tmp / "tall.mp4"
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "color=c=black:s=540x960:r=30:d=1",
         "-vf", "drawbox=x=0:y=0:w=540:h=115:color=white:t=fill", "-pix_fmt", "yuv420p", str(src)], check=True)
    bad = 0
    up = tmp / "up.mp4"
    _prepare_clean_clip(src, up, width=980, height=620, duration_s=0.5, grade_id="none", push_pct_per_s=0.0, vignette=False, focus_xy=(0.5, 0.15))
    mid = tmp / "mid.mp4"
    _prepare_clean_clip(src, mid, width=980, height=620, duration_s=0.5, grade_id="none", push_pct_per_s=0.0, vignette=False)
    lu, lm = top_luma(up), top_luma(mid)
    print(f"偏上取景：窗口顶部亮度 {lu}；默认取景：{lm}")
    if lu < 200:
        print("FAIL 偏上取景时顶部应该是白条"); bad += 1
    if lm > 100:
        print("FAIL 默认取景不该把顶部白条取进来"); bad += 1
    print("PASS" if not bad else "FAIL")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
