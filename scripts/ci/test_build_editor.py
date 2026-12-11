"""`packaging/build.py editor`（开发文档 R-5）的测试：把编好的 mediar 编辑器打成组件包 editor-cli / editor-desktop。

离线部分用假的程序（Python 脚本冒充 filmcraft-cli，答 --version 和 commands），FilmCraft 源码的补丁核对换成假的：
1. 源码没打全 editor/patches/：拒绝（退出码 2）。
2. Linux 的命令行 + 桌面版：同样的输入出两遍逐字节一样；包里是 bin/ 下的程序（可执行）、LICENSE-MIT / LICENSE-APACHE /
   NOTICE、MEDIAR_EDITOR.json（补丁的 sha256 和仓库里的一样、程序的 sha256）；给了 --fonts 带上每个字体家族的 OFL 原文。
3. 自检：这台机器的平台时跑一下命令行；命令表里没有补丁 0002 的 history.beginGroup 就不过（退出码 1）。
4. Windows 要 .exe、出 zip；macOS 桌面版给 .app 目录，入口按 Info.plist 的 CFBundleExecutable，里面有符号链接拒绝。
5. --manifest-out：两次（两个平台）写进同一份清单，官方版的平台去掉、版本换成 mediar 编辑器的，清单验得过；
   `mediar runtime install editor-cli --from <包>` 装上，`mediar doctor` 报命令行来自按需目录（只在 Linux 上）。
6. 给了 --src 和 --cli（真源码检出、真编好的命令行）：真出一个包，自检要真跑过。

用法：python3 -X utf8 -I scripts/ci/test_build_editor.py [--src <打好补丁的 FilmCraft 源码> --cli <filmcraft-cli>]
"""
import argparse
import hashlib
import io
import json
import os
import plistlib
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "packaging"))
import build as B  # noqa: E402
from studio import components as C  # noqa: E402

results = []

FAKE_CLI = """#!/usr/bin/env python3
import json, sys
a = sys.argv[1:]
if a == ["--version"]:
    print("filmcraft-cli 0.20.1")
elif a[:1] == ["commands"]:
    print(json.dumps([{"id": i} for i in %r]))
else:
    sys.exit(2)
"""


def check(name, ok, detail=""):
    results.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  —— {detail}" if detail and not ok else ""))


def run_main(argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        try:
            code = B.main(argv)
        except SystemExit as e:
            code = e.code
    return code, out.getvalue() + err.getvalue()


def members(path):
    if str(path).endswith(".zip"):
        with zipfile.ZipFile(path) as z:
            return {i.filename: ((i.external_attr >> 16) & 0o111 != 0, z.read(i)) for i in z.infolist()}
    with tarfile.open(path) as t:
        return {m.name: (bool(m.mode & 0o111), t.extractfile(m).read()) for m in t.getmembers() if m.isfile()}


def fake_cli(path, commands=("history.beginGroup", "history.endGroup")):
    path.write_text(FAKE_CLI % (list(commands),), encoding="utf-8")
    path.chmod(0o755)
    return path


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", type=Path, help="打好 editor/patches/ 的 FilmCraft 源码检出")
    ap.add_argument("--cli", type=Path, help="用它编好的 filmcraft-cli")
    a = ap.parse_args()
    tmp = Path(tempfile.mkdtemp(prefix="mediar_build_editor_"))
    real_info = B.editor_source_info
    try:
        src = tmp / "src"
        src.mkdir()
        (src / "Cargo.toml").write_text("[workspace]\n", encoding="utf-8")
        for lic in B.EDITOR_LICENSES:
            (src / lic).write_bytes(f"{lic} 的原文\n".encode())
        subprocess.run(["git", "init", "-q", str(src)], check=True)

        # ① 没打补丁的源码
        cli = fake_cli(tmp / "filmcraft-cli")
        code, out = run_main(["editor", "--platform", "linux-x64", "--src", str(src), "--cli", str(cli), "--out", str(tmp / "o0")])
        check("① 源码没打全补丁：拒绝，退出码 2", code == 2 and "补丁" in out and not (tmp / "o0").exists(), out[-300:])

        patches = sorted((ROOT / "editor" / "patches").glob("*.patch"))
        B.editor_source_info = lambda s: {"filmcraft_tag": "v0.20.1", "src_commit": "0" * 40,
                                          "patches": [{"file": p.name, "sha256": B.sha256_of(p)} for p in patches]}

        # ② Linux：命令行 + 桌面版，可复现、内容
        desk = fake_cli(tmp / "filmcraft")
        shas = []
        for o in ("o1", "o2"):
            code, out = run_main(["editor", "--platform", "linux-x64", "--src", str(src), "--cli", str(cli), "--desktop", str(desk),
                                  "--out", str(tmp / o), "--no-check"])
            shas.append({f.name: B.sha256_of(f) for f in (tmp / o).glob("*.tar.gz")})
        ver = f"0.20.1-mediar.{len(patches)}"
        names = {f"mediar-editor-cli-{ver}-linux-x64.tar.gz", f"mediar-editor-desktop-{ver}-linux-x64.tar.gz"}
        check("② 出了命令行、桌面版两个包，版本默认「标签-mediar.补丁个数」", code == 0 and set(shas[0]) == names, f"{out[-300:]} {shas[0]}")
        check("② 同样的输入出两遍逐字节一样", shas[0] == shas[1] and shas[0], str(shas))
        m = members(tmp / "o1" / f"mediar-editor-cli-{ver}-linux-x64.tar.gz")
        meta = json.loads(m["MEDIAR_EDITOR.json"][1])
        check("② 包里：bin/filmcraft-cli（可执行）、三个许可文件、MEDIAR_EDITOR.json", set(m) == {"bin/filmcraft-cli", "MEDIAR_EDITOR.json", *B.EDITOR_LICENSES}
              and m["bin/filmcraft-cli"][0] and m["LICENSE-MIT"][1] == "LICENSE-MIT 的原文\n".encode(), sorted(m))
        check("② MEDIAR_EDITOR.json：补丁和仓库里的对得上，程序的 sha256、入口", [p["file"] for p in meta["patches"]] == [p.name for p in patches]
              and meta["binaries"] == {"bin/filmcraft-cli": hashlib.sha256(cli.read_bytes()).hexdigest()}
              and meta["entries"] == {"filmcraft_cli": "bin/filmcraft-cli"} and meta["version"] == ver, meta)
        md = members(tmp / "o1" / f"mediar-editor-desktop-{ver}-linux-x64.tar.gz")
        check("② 桌面版的入口是 bin/filmcraft（mediar_editor）", "bin/filmcraft" in md
              and json.loads(md["MEDIAR_EDITOR.json"][1])["entries"] == {"mediar_editor": "bin/filmcraft"}, sorted(md))

        fonts = tmp / "craft-fonts"
        for fam in ("noto-sans-cjk-sc", "biz-ud-pgothic"):
            (fonts / "fonts" / fam).mkdir(parents=True)
            (fonts / "fonts" / fam / "OFL.txt").write_bytes(f"SIL OPEN FONT LICENSE {fam}\n".encode())
        code, out = run_main(["editor", "--platform", "linux-x64", "--src", str(src), "--cli", str(cli), "--fonts", str(fonts),
                              "--out", str(tmp / "of"), "--no-check"])
        mf_ = members(tmp / "of" / f"mediar-editor-cli-{ver}-linux-x64.tar.gz") if code == 0 else {}
        check("② 给了 --fonts：每个字体家族的 OFL 原文放成 OFL-<家族>.txt", code == 0 and mf_.get("OFL-noto-sans-cjk-sc.txt", (0, b""))[1]
              == b"SIL OPEN FONT LICENSE noto-sans-cjk-sc\n" and "OFL-biz-ud-pgothic.txt" in mf_, out[-300:])

        # ③ 自检
        here = C.platform_key()
        if here == "linux-x64" or (here or "").startswith("mac-"):
            code, out = run_main(["editor", "--platform", here, "--src", str(src), "--cli", str(cli), "--out", str(tmp / "o3")])
            info = json.loads(next((tmp / "o3").glob("*.json")).read_text(encoding="utf-8"))
            check("③ 本机平台：自检跑了命令行，版本号、撤销分组命令都在", code == 0 and info["check"]["ok"] and info["check"]["ran"]
                  and info["check"]["version"] == "filmcraft-cli 0.20.1", info.get("check"))
            bad = fake_cli(tmp / "old-cli", commands=("history.undo",))
            code, out = run_main(["editor", "--platform", here, "--src", str(src), "--cli", str(bad), "--out", str(tmp / "o3b")])
            check("③ 命令表里没有 history.beginGroup（补丁没编进去）：自检不过，退出码 1", code == 1 and "history.beginGroup" in out, out[-300:])
        else:
            print("（Windows：假的命令行是 Python 脚本，跑不起来，③ 只在 Linux / macOS 上测）")

        # ④ Windows、macOS
        code, out = run_main(["editor", "--platform", "win-x64", "--src", str(src), "--cli", str(cli), "--out", str(tmp / "o4")])
        check("④ win-x64 给的不是 .exe：拒绝", code == 2 and ".exe" in out, out[-300:])
        exe = tmp / "filmcraft-cli.exe"
        shutil.copy2(cli, exe)
        on_win = here == "win-x64"   # Windows 上会真去跑这个假 .exe（其实是 Python 脚本），不自检
        code, out = run_main(["editor", "--platform", "win-x64", "--src", str(src), "--cli", str(exe), "--out", str(tmp / "o4"), *(["--no-check"] if on_win else [])])
        z = tmp / "o4" / f"mediar-editor-cli-{ver}-win-x64.zip"
        check("④ win-x64 出 zip，入口 bin/filmcraft-cli.exe" + ("" if on_win else "；别的平台不跑，只看文件"), code == 0 and z.is_file()
              and "bin/filmcraft-cli.exe" in members(z) and (on_win or "只看了文件" in out), out[-300:])
        app = tmp / "mediar.app"
        (app / "Contents" / "MacOS").mkdir(parents=True)
        (app / "Contents" / "Info.plist").write_bytes(plistlib.dumps({"CFBundleExecutable": "mediar", "CFBundleName": "mediar"}))
        fake_cli(app / "Contents" / "MacOS" / "mediar")
        (app / "Contents" / "Resources").mkdir()
        (app / "Contents" / "Resources" / "icon.icns").write_bytes(b"icns")
        code, out = run_main(["editor", "--platform", "mac-arm64", "--src", str(src), "--desktop", str(app), "--out", str(tmp / "o5"), "--no-check"])
        mm = members(tmp / "o5" / f"mediar-editor-desktop-{ver}-mac-arm64.tar.gz") if code == 0 else {}
        check("④ macOS 桌面版给 .app：整个目录进包，入口按 CFBundleExecutable，程序可执行、资源不可执行",
              code == 0 and mm.get("mediar.app/Contents/MacOS/mediar", (False,))[0] and not mm["mediar.app/Contents/Resources/icon.icns"][0]
              and json.loads(mm["MEDIAR_EDITOR.json"][1])["entries"] == {"mediar_editor": "mediar.app/Contents/MacOS/mediar"}, out[-300:])
        if os.name != "nt":
            (app / "Contents" / "Frameworks").symlink_to("Resources")
            code, out = run_main(["editor", "--platform", "mac-arm64", "--src", str(src), "--desktop", str(app), "--out", str(tmp / "o6"), "--no-check"])
            check("④ .app 里有符号链接：拒绝", code == 2 and "符号链接" in out, out[-300:])
        code, out = run_main(["editor", "--platform", "linux-x64", "--src", str(src), "--desktop", str(app), "--out", str(tmp / "o7"), "--no-check"])
        check("④ 不是 macOS 却给目录：拒绝", code == 2 and ".app" in out, out[-300:])

        # ⑤ --manifest-out，装上（先给一份版本不同的底本清单，验证跨版本写入会去掉旧版本的平台并合并同版本多平台）
        mf = tmp / "manifest" / "components.json"
        mf.parent.mkdir(parents=True, exist_ok=True)
        seed_doc = json.loads((ROOT / "packaging" / "components.json").read_text(encoding="utf-8"))
        for _c in seed_doc["components"]:
            if _c["name"] in ("editor-cli", "editor-desktop"):
                _c["version"] = "0.20.1"
                _c["platforms"] = {"mac-arm64": {"url": None, "sha256": None, "size": None, "unpack": "tar.gz", "root": "", "entries": {"x": "x"}, "pending": "old"}}
        mf.write_text(json.dumps(seed_doc, ensure_ascii=False), encoding="utf-8")
        run_main(["editor", "--platform", "win-x64", "--src", str(src), "--cli", str(exe), "--out", str(tmp / "o8"), "--manifest-out", str(mf), "--no-check"])
        code, out = run_main(["editor", "--platform", "linux-x64", "--src", str(src), "--cli", str(cli), "--desktop", str(desk), "--out", str(tmp / "o8"),
                              "--manifest-out", str(mf), "--no-check", "--base-url", "https://download.example.invalid/editor/"])
        doc = json.loads(mf.read_text(encoding="utf-8"))
        ec, ed = C.get("editor-cli", doc), C.get("editor-desktop", doc)
        check("⑤ 两次写进同一份清单：editor-cli 有 win-x64 和 linux-x64，官方版的平台去掉了", sorted(ec["platforms"]) == ["linux-x64", "win-x64"]
              and ec["version"] == ver and sorted(ed["platforms"]) == ["linux-x64"], json.dumps(ec, ensure_ascii=False)[:400])
        check("⑤ 给了 --base-url 的写下载地址，没给的标 pending（只能 --from 装）", ec["platforms"]["linux-x64"]["url"].startswith("https://download.example.invalid/editor/")
              and ec["platforms"]["win-x64"]["url"] is None and "pending" in ec["platforms"]["win-x64"], ec["platforms"])
        check("⑤ 清单验得过", not C.validate(doc), C.validate(doc))
        if here == "linux-x64":
            home = tmp / "home"
            env = {k: v for k, v in os.environ.items() if not k.startswith(("MEDIAR_", "FILMCRAFT_", "PYTHON"))}
            env.update(MEDIAR_HOME=str(home), MEDIAR_COMPONENTS_MANIFEST=str(mf), PYTHONIOENCODING="utf-8")
            pkg = tmp / "o8" / f"mediar-editor-cli-{ver}-linux-x64.tar.gz"
            r = subprocess.run([sys.executable, "-X", "utf8", "-I", str(ROOT / "scripts" / "mediar.py"), "runtime", "install", "editor-cli", "--from", str(pkg)],
                               env=env, cwd=str(tmp), capture_output=True, text=True, encoding="utf-8")
            d = subprocess.run([sys.executable, "-X", "utf8", "-I", str(ROOT / "scripts" / "mediar.py"), "doctor", "--json"],
                               env=env, cwd=str(tmp), capture_output=True, text=True, encoding="utf-8")
            try:
                src_of = json.loads(d.stdout)["runtime"]["sources"].get("filmcraft_cli")
            except (ValueError, KeyError):
                src_of = None
            check("⑤ runtime install editor-cli --from 装上，doctor 报命令行来自按需目录", r.returncode == 0 and src_of == "managed"
                  and (home / "runtime" / "editor-cli" / ver / "bin" / "filmcraft-cli").is_file(), r.stdout[-300:] + r.stderr[-300:] + d.stderr[-300:])

        # ⑥ 真的
        B.editor_source_info = real_info
        if a.src and a.cli:
            code, out = run_main(["editor", "--platform", here, "--src", str(a.src), "--cli", str(a.cli), "--out", str(tmp / "real")])
            infos = [json.loads(f.read_text(encoding="utf-8")) for f in (tmp / "real").glob("*.json")] if (tmp / "real").is_dir() else []
            check("⑥ 真源码 + 真命令行：补丁核对过了，自检真跑过", code == 0 and infos and infos[0]["check"]["ran"] and infos[0]["check"]["ok"], out[-500:])
        else:
            print("（没给 --src / --cli：不测真编好的命令行）")
    finally:
        B.editor_source_info = real_info
        shutil.rmtree(tmp, ignore_errors=True)
    failed = [n for n, ok in results if not ok]
    print(f"\n{len(results) - len(failed)}/{len(results)} 通过")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
