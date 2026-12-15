"""FE_21 多段实拍轮换：素材条数少于分段数时轮着用（每段约 3.5 秒），总帧数正好等于计划帧数。"""
import os, subprocess, sys, tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("MEDIAR_HOME", tempfile.mkdtemp(prefix="mediar-home-"))
from studio.engines.footage_edit import _render_fe_21_cinematic_vlog_coach  # noqa: E402


def frames(p: Path) -> int:
    out = subprocess.run(["ffprobe", "-v", "error", "-count_frames", "-select_streams", "v:0", "-show_entries",
                          "stream=nb_read_frames", "-of", "csv=p=0", str(p)], capture_output=True, text=True, check=True).stdout
    return int(out.strip())


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="fe21-"))
    clips = []
    for i, col in enumerate(["red", "green", "blue"]):
        c = tmp / f"c{i}.mp4"
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"color=c={col}:s=640x360:r=30:d=20",
                        "-pix_fmt", "yuv420p", str(c)], check=True)
        clips.append(str(c))
    bad = 0
    for dur in (10.0, 33.417):
        work = tmp / f"w{int(dur)}"
        work.mkdir()
        sc = {"id": "s01", "duration_s": dur, "props": {"clips": clips, "sub_mode": "poetic_craft"}}
        out, _p = _render_fe_21_cinematic_vlog_coach(sc, work, width=640, height=360, fps=30, grade_id="none")
        n, want = frames(out), int(round(dur * 30))
        segs = len(list((work / "s01_fe21").glob("clip_*.mp4")))
        print(f"时长 {dur}s：帧数 {n}（计划 {want}），分段 {segs}")
        if n != want:
            print("FAIL 帧数不等于计划帧数"); bad += 1
        if segs < int(round(dur / 3.5)):
            print("FAIL 分段太少，不是快切"); bad += 1
    print("PASS" if not bad else "FAIL")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
