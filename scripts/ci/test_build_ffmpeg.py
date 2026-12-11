"""packaging/build.py ffmpeg（开发文档 R-2）的离线测试：假的源码目录（RELEASE、config.h、许可文件）+ 假的 ffmpeg / ffprobe。

① config.h 写着 GPL、或者参数里有 --enable-gpl / --enable-nonfree：拒绝，退出码 2
② 出包：bin/ffmpeg、bin/ffprobe（可执行）、LICENSE.md、COPYING.LGPLv2.1、MEDIAR_FFMPEG.json（版本、configure 参数、源码地址）；
   同样的输入出两遍逐字节一样；版本默认是源码的 RELEASE
③ 本机平台自检真跑假程序：功能清单都在就过；缺滤镜、有 libx264 都报出来，退出码 1
④ 两个平台接着写进同一份清单：每个平台的 configure 参数分开记，源码地址写进 notice.source；清单验得过；--from 装得上
⑤ win-x64 给的不是 .exe：拒绝

    python3 -X utf8 -I scripts/ci/test_build_ffmpeg.py
（Windows 上假程序是 Python 脚本跑不了，③ 跳过）
"""
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

os.environ["MEDIAR_HOME"] = tempfile.mkdtemp(prefix="mediar_home_buildff_")
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "packaging"))
import build as B  # noqa: E402
from studio import components as C  # noqa: E402

FAILS = []


def check(name, ok, detail=""):
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + ("" if ok else f"\n      {str(detail)[:1500]}"), flush=True)
    if not ok:
        FAILS.append(name)


def fake_src(d: Path, conf: str, lic: str = "LGPL version 2.1 or later") -> Path:
    d.mkdir(parents=True)
    (d / "RELEASE").write_bytes(b"9.1\n")
    (d / "config.h").write_bytes((f'#define FFMPEG_CONFIGURATION "{conf}"\n#define FFMPEG_LICENSE "{lic}"\n').encode())
    (d / "LICENSE.md").write_bytes(b"FFmpeg license\n")
    (d / "COPYING.LGPLv2.1").write_bytes(b"LGPL 2.1 text\n")
    return d


def fake_bin(path: Path, drop=(), extra_enc=()):
    """假的 ffmpeg：-version、-encoders / -decoders / -filters / -muxers 按 build.FFMPEG_NEED 打印（drop 去掉、extra_enc 加上）。"""
    lists = {w: [n for n in names if n not in drop] for w, names in B.FFMPEG_NEED.items()}
    lists["encoders"] += list(extra_enc)
    path.write_text("#!" + sys.executable + " -I\n" + f"""import sys
L = {json.dumps(lists)}
a = sys.argv[1:]
if "-version" in a:
    print("ffmpeg version 9.1 Copyright (c) 2000-2026 the FFmpeg developers")
    print("configuration: --disable-autodetect --enable-zlib")
    sys.exit(0)
for w, names in L.items():
    if "-" + w in a:
        print(w.capitalize() + ":")
        print(" ------")
        for n in names:
            print(" V..... " + n + "  something")
        sys.exit(0)
sys.exit(1)
""", encoding="utf-8")
    path.chmod(0o755)
    return path


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    tmp = Path(tempfile.mkdtemp(prefix="mediar_buildff_"))
    plat = C.platform_key()
    try:
        # ① 不是 LGPL
        for i, (conf, lic) in enumerate((("--enable-gpl --enable-libx264", "GPL version 2 or later"),
                                         ("--enable-nonfree", "LGPL version 2.1 or later"))):
            src = fake_src(tmp / f"bad{i}", conf, lic)
            ff = fake_bin(tmp / f"bad{i}" / "ffmpeg")
            r = subprocess.run([sys.executable, "-X", "utf8", "-I", str(ROOT / "packaging" / "build.py"), "ffmpeg", "--platform", "linux-x64",
                                "--src", str(src), "--ffmpeg", str(ff), "--ffprobe", str(ff), "--out", str(tmp / "o")],
                               capture_output=True, text=True, encoding="utf-8")
            check(f"① 不是 LGPL 构建（{conf}）：拒绝，退出码 2", r.returncode == 2 and "不是 LGPL" in r.stderr, (r.returncode, r.stderr))

        # ② 出包
        conf = "--prefix=/opt/mediar-ffmpeg --disable-autodetect --enable-zlib --enable-pthreads"
        src = fake_src(tmp / "src", conf)
        ff, fp = fake_bin(tmp / "src" / "ffmpeg"), fake_bin(tmp / "src" / "ffprobe")
        url = "https://ffmpeg.org/releases/ffmpeg-9.1.tar.xz"
        infos = [B.build_ffmpeg("linux-x64", tmp / f"pkg{i}", src=src, ffmpeg=ff, ffprobe=fp, source_url=url, source_sha256="ab" * 32,
                                check=False) for i in (1, 2)]
        a1, a2 = (tmp / "pkg1" / infos[0]["file"]), (tmp / "pkg2" / infos[1]["file"])
        check("② 版本默认是源码的 RELEASE（9.1）；同样的输入出两遍逐字节一样",
              infos[0]["version"] == "9.1" and infos[0]["file"] == "mediar-ffmpeg-9.1-linux-x64.tar.gz" and a1.read_bytes() == a2.read_bytes(), infos[0])
        with tarfile.open(a1) as t:
            mem = {m.name: m for m in t.getmembers()}
            meta = json.loads(t.extractfile("MEDIAR_FFMPEG.json").read())
        check("② 包里：bin/ffmpeg、bin/ffprobe（可执行）、两个许可文件、MEDIAR_FFMPEG.json",
              set(mem) == {"bin/ffmpeg", "bin/ffprobe", "LICENSE.md", "COPYING.LGPLv2.1", "MEDIAR_FFMPEG.json"}
              and mem["bin/ffmpeg"].mode & 0o111 and not mem["LICENSE.md"].mode & 0o111, sorted(mem))
        check("② MEDIAR_FFMPEG.json：configure 参数、许可、源码地址和校验值、程序的 sha256",
              meta["configuration"] == conf and meta["license"].startswith("LGPL") and meta["source"] == {"url": url, "sha256": "ab" * 32}
              and set(meta["binaries"]) == {"bin/ffmpeg", "bin/ffprobe"}, meta)

        # ③ 自检真跑（本机平台）
        if os.name == "nt":
            print("SKIP  ③ Windows 上假程序跑不了")
        else:
            info = B.build_ffmpeg(plat, tmp / "pkg3", src=src, ffmpeg=ff, ffprobe=fp, check=True)
            chk = info["check"]
            need_h264 = B.FFMPEG_H264.get(plat)
            if need_h264:   # macOS 上本平台要 h264_videotoolbox：先确认没有它时报出来，再加上
                check(f"③ 没有本平台的 {need_h264}：自检报出来", not chk["ok"] and any(need_h264 in p for p in chk["problems"]), chk)
                fake_bin(tmp / "src" / "ffmpeg", extra_enc=(need_h264,))
                chk = B.build_ffmpeg(plat, tmp / "pkg3", src=src, ffmpeg=ff, ffprobe=fp, check=True)["check"]
            check("③ 功能清单都在：自检跑过、过了", chk["ran"] and chk["ok"], chk)
            fake_bin(tmp / "src" / "ffmpeg", drop=("loudnorm", "xfade"), extra_enc=("libx264",) + ((need_h264,) if need_h264 else ()))
            r = subprocess.run([sys.executable, "-X", "utf8", "-I", str(ROOT / "packaging" / "build.py"), "ffmpeg", "--platform", plat,
                                "--src", str(src), "--ffmpeg", str(ff), "--ffprobe", str(fp), "--out", str(tmp / "pkg4")],
                               capture_output=True, text=True, encoding="utf-8")
            check("③ 缺 loudnorm、xfade，有 libx264：自检不过、都报出来，退出码 1",
                  r.returncode == 1 and "loudnorm" in r.stdout and "xfade" in r.stdout and "libx264" in r.stdout, r.stdout + r.stderr)
            fake_bin(tmp / "src" / "ffmpeg")

        # ④ 两个平台写进同一份清单（从一份还没填过 ffmpeg 的底本清单起步，验证两个平台合并与去掉 pending）
        man = tmp / "manifest.json"
        seed_ff = json.loads((ROOT / "packaging" / "components.json").read_text(encoding="utf-8"))
        for _c in seed_ff["components"]:
            if _c["name"] == "ffmpeg":
                _c["version"] = "9.0"
                _c["pending"] = "R-2 待编"
                _c["notice"].pop("build_config", None)
                _c["platforms"] = {"win-x64": {"url": None, "sha256": None, "size": None, "unpack": "zip", "root": "", "entries": {"ffmpeg": "bin/ffmpeg.exe", "ffprobe": "bin/ffprobe.exe"}, "pending": "R-2"}}
        man.write_text(json.dumps(seed_ff, ensure_ascii=False), encoding="utf-8")
        B.build_ffmpeg("linux-x64", tmp / "pkg5", src=src, ffmpeg=ff, ffprobe=fp, source_url=url, check=False, manifest_out=man)
        src2 = fake_src(tmp / "src-mac", conf.replace("--enable-pthreads", "--enable-pthreads --enable-videotoolbox"))
        B.build_ffmpeg("mac-arm64", tmp / "pkg5", src=src2, ffmpeg=ff, ffprobe=fp, source_url=url, check=False, manifest_out=man)
        doc = json.loads(man.read_text(encoding="utf-8"))
        c = next(x for x in doc["components"] if x["name"] == "ffmpeg")
        check("④ 清单：两个平台，每个平台的 configure 参数分开记，源码地址、版本写上，没有 pending",
              set(c["platforms"]) == {"linux-x64", "mac-arm64"} and c["version"] == "9.1" and c["notice"]["source"] == url
              and c["notice"]["build_config"] == {"linux-x64": conf, "mac-arm64": conf.replace("--enable-pthreads", "--enable-pthreads --enable-videotoolbox")}
              and "pending" not in c and "pending" not in c["notice"] and all(p.get("pending") for p in c["platforms"].values()), c)
        check("④ 清单验得过", not C.validate(doc, require_notice=True), C.validate(doc, require_notice=True))
        if plat == "linux-x64":
            home = tmp / "home"
            env = {**{k: v for k, v in os.environ.items() if not k.startswith("MEDIAR_")}, "MEDIAR_HOME": str(home),
                   "MEDIAR_COMPONENTS_MANIFEST": str(man)}
            r = subprocess.run([sys.executable, "-X", "utf8", "-I", str(ROOT / "scripts" / "mediar.py"), "runtime", "install", "ffmpeg",
                                "--from", str(tmp / "pkg5" / "mediar-ffmpeg-9.1-linux-x64.tar.gz")], env=env, capture_output=True, text=True, encoding="utf-8")
            check("④ --from 装得上", r.returncode == 0 and (home / "runtime" / "ffmpeg" / "9.1" / "bin" / "ffmpeg").is_file(), r.stdout + r.stderr)

        # ⑤ win-x64 要 .exe
        try:
            B.build_ffmpeg("win-x64", tmp / "pkg6", src=src, ffmpeg=ff, ffprobe=fp, check=False)
            check("⑤ win-x64 给的不是 .exe：拒绝", False, "没拒绝")
        except B.BuildError as e:
            check("⑤ win-x64 给的不是 .exe：拒绝", ".exe" in str(e), e)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        shutil.rmtree(os.environ["MEDIAR_HOME"], ignore_errors=True)
    print("全部通过" if not FAILS else f"有 {len(FAILS)} 项没过")
    sys.exit(1 if FAILS else 0)


if __name__ == "__main__":
    main()
