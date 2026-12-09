"""许可清单（开发文档 X-3）的离线测试：

1. 许可表达式分类：MIT / 老写法 MIT/Apache-2.0 / 带括号的 AND / WITH 例外 → 能直接带；Apache-2.0 OR GPL → 任选其一、选 Apache；
   MPL-2.0 → 弱传染；GPL、LGPL、认不出的、没写的、只给 license-file 的 → 不能带。
2. 假的 cargo metadata：只算两个程序往下的普通依赖和构建依赖（只在测试依赖里的 GPL 包不算）；有 GPL 包时退出码 1，去掉就是 0。
3. 生成 THIRD_PARTY_NOTICES：FilmCraft 的 NOTICE 原文、git 引用仓库的 NOTICE、各包自带的许可文件原样复制；
   没带许可文件的 MPL / Apache / BSL 包补 packaging/licenses/ 的标准原文；「MIT OR Apache-2.0」补 Apache；
   只有 MIT 又没带文件的按 MIT 原文补、版权行用 Cargo.toml 的 authors（去掉邮箱），没写 authors 的按
   packaging/licenses/copyright_holders.json（上游仓库的版权人）；都没有的列出来要人补。
   --strict：组件清单有没定的、有不能带的包、有要人补的就退出码 1，齐了是 0。
4. 仓库里的组件清单：每个组件都有 notice；不给审计结果时报「Rust 依赖没列」。
5. 编进编辑器的字体（R-6，packaging/font_audit.py）：假字体包（现拼的 TTF name 表 + OFL 原文）核对通过，许可声明里列每个字体的
   版权（字体 name 表里的）、保留字体名，OFL 原文复制到 licenses/fonts/；sha256 不对、清单许可不是 OFL、许可文件不是 OFL 原文都报，
   --strict-editor 因此退出码 1；name 表里没提 OFL 只记提示；不给 --fonts 时编辑器一半算缺。

用法：python3 -X utf8 -I scripts/ci/test_license_audit.py
"""
import copy
import hashlib
import json
import shutil
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "packaging"))
import font_audit as FA  # noqa: E402
import license_audit as LA  # noqa: E402
sys.path.insert(0, str(ROOT))
from studio import components as COMP  # noqa: E402

AUDIT = [sys.executable, "-X", "utf8", "-I", str(ROOT / "packaging" / "license_audit.py")]
NOTICES = [sys.executable, "-X", "utf8", "-I", str(ROOT / "packaging" / "notices.py")]


def pkg(name, lic, d, source="registry+https://github.com/rust-lang/crates.io-index", license_file=None, authors=()):
    return {"id": f"{name} 1.0.0", "name": name, "version": "1.0.0", "license": lic, "license_file": license_file, "authors": list(authors),
            "repository": f"https://example.invalid/{name}", "source": source, "manifest_path": str(d / name / "Cargo.toml")}


OFL_TEXT = """{head}
This Font Software is licensed under the SIL Open Font License, Version 1.1.

SIL OPEN FONT LICENSE Version 1.1 - 26 February 2007

PREAMBLE ... "Reserved Font Name" refers to any names specified as such after the copyright statement(s).

PERMISSION & CONDITIONS
2) Original or Modified Versions of the Font Software may be bundled,
redistributed and/or sold with any software.
"""


def ttf(names):
    """只有 name 表的最小 TrueType：{nameID: 文字}，Windows 英文、UTF-16BE。"""
    items = sorted(names.items())
    blobs = [v.encode("utf-16-be") for _, v in items]
    recs, off = b"", 0
    for (nid, _), b in zip(items, blobs):
        recs += struct.pack(">HHHHHH", 3, 1, 0x409, nid, len(b), off)
        off += len(b)
    table = struct.pack(">HHH", 0, len(items), 6 + 12 * len(items)) + recs + b"".join(blobs)
    return struct.pack(">IHHHH", 0x00010000, 1, 0, 0, 0) + struct.pack(">4sIII", b"name", 0, 28, len(table)) + table


def font_pack(root, *, licence="OFL-1.1", ofl_ok=True, bad_hash=False):
    """假的 craft-fonts：两个字体，一个许可文件写了保留字体名、一个版权只在字体 name 表里。"""
    rows = []
    for d, fam, names, head in (
            ("demo-sans", "Demo Sans", {0: "Copyright 2026 Demo Authors", 1: "Demo Sans", 13: "This Font Software is licensed under the SIL Open Font License, Version 1.1."},
             "Copyright 2026 Demo Authors,\nwith Reserved Font Names Demo, Demo Sans."),
            ("cjk-demo", "CJK Demo", {0: "© 2026 Example Corp.", 1: "CJK Demo", 13: "Example Corp."}, "")):
        (root / "fonts" / d).mkdir(parents=True)
        data = ttf(names)
        (root / "fonts" / d / f"{d}.ttf").write_bytes(data)
        (root / "fonts" / d / "OFL.txt").write_text(OFL_TEXT.format(head=head) if ofl_ok else "All rights reserved.\n", encoding="utf-8")
        sha = "0" * 64 if bad_hash else hashlib.sha256(data).hexdigest()
        rows.append(f"{fam} | Regular | fonts/{d}/{d}.ttf | Latn | {licence} | fonts/{d}/OFL.txt | {sha} | https://example.invalid/{d}")
    (root / "fonts" / "manifest.txt").write_text("# test\n" + "\n".join(rows) + "\n", encoding="utf-8")
    return root


def dep(name, kind=None):
    return {"pkg": f"{name} 1.0.0", "dep_kinds": [{"kind": kind}]}


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    checks = []

    def check(label, ok, detail=""):
        checks.append(bool(ok))
        print(f"[{'PASS' if ok else 'FAIL'}] {label}" + (f"：{detail}" if detail and not ok else ""))

    # 1. 分类
    cases = {"MIT": "ok", "MIT/Apache-2.0": "ok", "(MIT OR Apache-2.0) AND OFL-1.1 AND Ubuntu-font-1.0": "ok",
             "Apache-2.0 WITH LLVM-exception OR Apache-2.0 OR MIT": "ok", "(Apache-2.0 OR MIT) AND BSD-3-Clause": "ok",
             "Apache-2.0 OR GPL-2.0-only": "choose", "MPL-2.0": "weak", "MIT AND (LGPL-2.1 OR MPL-2.0)": "weak",
             "GPL-3.0": "bad", "LGPL-2.1-or-later": "bad", "Foo-1.0": "bad", "": "bad"}
    got = {e: LA.classify(e)["class"] for e in cases}
    check("许可表达式分类：能直接带 / 任选其一 / 弱传染 / 不能带", got == cases, got)
    check("任选其一时选不带传染的那种", LA.classify("Apache-2.0 OR GPL-2.0-only")["pick"] == "Apache-2.0")
    check("只给 license-file 的要人看", "license-file" in LA.classify(None, "LICENSE.txt")["why"])

    td = Path(tempfile.mkdtemp(prefix="mediar_x3_"))
    try:
        reg = td / "registry"
        for n in ("filmcraft-cli", "filmcraft-core", "good", "weak", "choice", "devonly", "gpl", "bare-mit", "anon-mit", "repo-mit", "bare-dual", "bare-bsl"):
            (reg / n).mkdir(parents=True)
        (reg / "good" / "LICENSE-MIT").write_text("MIT License\n\nCopyright (c) 2026 Good Authors\n", encoding="utf-8")
        gitrepo = td / "git" / "craft-libs"
        (gitrepo / "crates" / "craft-x").mkdir(parents=True)
        (gitrepo / "NOTICE").write_text("craft-libs NOTICE 原文\n", encoding="utf-8")
        (gitrepo / "LICENSE-MIT").write_text("MIT License craft-libs\n", encoding="utf-8")
        packages = [pkg("filmcraft-cli", "MIT OR Apache-2.0", reg, source=None), pkg("filmcraft-core", "MIT OR Apache-2.0", reg, source=None),
                    pkg("good", "MIT", reg), pkg("weak", "MPL-2.0", reg), pkg("choice", "Apache-2.0 OR GPL-2.0-only", reg),
                    pkg("devonly", "GPL-3.0", reg), pkg("gpl", "GPL-3.0", reg), pkg("bare-mit", "MIT", reg, authors=["Mads Example <mads@example.invalid>", "Second Dev"]),
                    pkg("anon-mit", "MIT", reg), pkg("bare-dual", "MIT OR Apache-2.0", reg), pkg("bare-bsl", "BSL-1.0", reg),
                    {**pkg("repo-mit", "MIT", reg), "repository": "https://github.com/wravery/webview2-rs.git"},
                    {**pkg("craft-x", "MIT OR Apache-2.0", gitrepo / "crates",
                           source="git+https://github.com/storytold/craft-libs?rev=b72cb4d#b72cb4d")}]
        nodes = [{"id": "filmcraft-cli 1.0.0", "deps": [dep("filmcraft-core"), dep("devonly", "dev")]},
                 {"id": "filmcraft-core 1.0.0", "deps": [dep("good"), dep("weak"), dep("choice", "build"), dep("gpl"),
                                                         dep("bare-mit"), dep("anon-mit"), dep("repo-mit"), dep("bare-dual"), dep("bare-bsl"), dep("craft-x")]}]
        meta = {"packages": packages, "workspace_members": ["filmcraft-cli 1.0.0", "filmcraft-core 1.0.0"], "resolve": {"nodes": nodes}}
        mpath = td / "meta.json"
        mpath.write_text(json.dumps(meta), encoding="utf-8")

        # 2. 审计
        p = subprocess.run([*AUDIT, "--metadata", str(mpath), "--target", "x86_64-pc-windows-msvc", "--out", str(td / "audit.json")],
                           capture_output=True, text=True, encoding="utf-8")
        audit = json.loads((td / "audit.json").read_text(encoding="utf-8"))
        t = audit["targets"]["x86_64-pc-windows-msvc"]
        names = sorted(r["name"] for r in t["packages"])
        check("只算普通依赖和构建依赖（测试依赖里的 GPL 包不算）", "devonly" not in names and "choice" in names, names)
        check("有 GPL 包时退出码 1，并说出是哪个", p.returncode == 1 and "gpl 1.0.0" in p.stdout and t["summary"]["bad"] == 1,
              p.stdout + p.stderr)
        meta2 = copy.deepcopy(meta)
        meta2["resolve"]["nodes"][1]["deps"] = [d for d in meta2["resolve"]["nodes"][1]["deps"] if d["pkg"] != "gpl 1.0.0"]
        (td / "meta2.json").write_text(json.dumps(meta2), encoding="utf-8")
        p2 = subprocess.run([*AUDIT, "--metadata", str(td / "meta2.json"), "--target", "x86_64-pc-windows-msvc", "--out", str(td / "audit2.json")],
                            capture_output=True, text=True, encoding="utf-8")
        a2 = json.loads((td / "audit2.json").read_text(encoding="utf-8"))["targets"]["x86_64-pc-windows-msvc"]["summary"]
        check("去掉 GPL 包退出码 0：弱传染 1、任选其一 1", p2.returncode == 0 and a2["weak"] == 1 and a2["choose"] == 1 and a2["bad"] == 0,
              (p2.stdout, a2))

        # 3. 生成许可声明
        fc = td / "filmcraft-src"
        fc.mkdir()
        (fc / "NOTICE").write_text("FilmCraft NOTICE 原文\n", encoding="utf-8")
        (fc / "LICENSE-MIT").write_text("MIT License FilmCraft\n", encoding="utf-8")
        manifest = json.loads((ROOT / "packaging" / "components.json").read_text(encoding="utf-8"))
        clean = copy.deepcopy(manifest)
        for c in clean["components"]:
            c["notice"].pop("pending", None)
            c["notice"].setdefault("source", "https://example.invalid/src")
        (td / "clean.json").write_text(json.dumps(clean, ensure_ascii=False), encoding="utf-8")
        fonts = font_pack(td / "craft-fonts")
        out = td / "out"
        p3 = subprocess.run([*NOTICES, "--out", str(out), "--manifest", str(td / "clean.json"), "--editor-audit", str(td / "audit2.json"),
                             "--editor-src", str(fc), "--fonts", str(fonts), "--strict"], capture_output=True, text=True, encoding="utf-8")
        md = (out / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
        lic = out / "licenses"
        check("FilmCraft 的 NOTICE 和 git 引用仓库（craft-libs）的 NOTICE 原文都附上", "FilmCraft NOTICE 原文" in md and "craft-libs NOTICE 原文" in md
              and "github.com/storytold/craft-libs 的 NOTICE" in md, md[:600])
        check("包自带的许可文件原样复制；git 仓库里的包取仓库根上的", (lic / "good-1.0.0" / "LICENSE-MIT").read_text(encoding="utf-8").startswith("MIT License")
              and (lic / "craft-x-1.0.0" / "LICENSE-MIT").is_file() and (lic / "filmcraft-LICENSE-MIT").is_file())
        check("没带文件的 MPL 包补 MPL-2.0 原文，BSL 补 BSL-1.0，「MIT OR Apache-2.0」补 Apache-2.0",
              (lic / "weak-1.0.0" / "MPL-2.0.txt").read_text(encoding="utf-8").startswith("Mozilla Public License Version 2.0")
              and (lic / "bare-bsl-1.0.0" / "BSL-1.0.txt").read_text(encoding="utf-8").startswith("Boost Software License")
              and (lic / "bare-dual-1.0.0" / "Apache-2.0.txt").is_file())
        mit = (lic / "bare-mit-1.0.0" / "LICENSE-MIT").read_text(encoding="utf-8") if (lic / "bare-mit-1.0.0" / "LICENSE-MIT").is_file() else ""
        check("只有 MIT 又没带文件的按 MIT 原文补，版权行用 authors（去掉邮箱），单列出来",
              "Copyright (c) Mads Example, Second Dev\n" in mit and "{copyright}" not in mit and "@" not in mit
              and "Permission is hereby granted" in mit and "bare-mit 1.0.0：Copyright (c) Mads Example, Second Dev（按 Cargo.toml 的 authors）" in md, mit[:200])
        rmit = (lic / "repo-mit-1.0.0" / "LICENSE-MIT").read_text(encoding="utf-8") if (lic / "repo-mit-1.0.0" / "LICENSE-MIT").is_file() else ""
        check("没写 authors 的按 copyright_holders.json（仓库地址带 .git 也认），写明出处",
              "Copyright (c) 2021 Bill Avery\n" in rmit and "repo-mit 1.0.0：Copyright (c) 2021 Bill Avery（按 上游 https://github.com/wravery/webview2-rs/blob/main/LICENSE" in md,
              rmit[:120])
        check("连 authors 都没有的列出来要人补；--strict 因此退出码 1", "anon-mit 1.0.0（MIT）" in md and "bare-mit 1.0.0（MIT）" not in md
              and p3.returncode == 1, p3.stdout)
        real_manifest = ["--editor-audit", str(td / "audit2.json"), "--editor-src", str(fc), "--fonts", str(fonts), "--strict-editor"]
        pe = subprocess.run([*NOTICES, "--out", str(td / "out_e"), *real_manifest], capture_output=True, text=True, encoding="utf-8")
        check("--strict-editor 只看编辑器一半：有要人补的 Rust 包退出码 1", pe.returncode == 1 and "anon-mit" in pe.stdout, pe.stdout)
        check("弱传染和任选其一的单列", "weak 1.0.0（MPL-2.0）" in md and "choice 1.0.0：Apache-2.0 OR GPL-2.0-only，选 Apache-2.0" in md)
        check("FilmCraft 自己的 crate 不当第三方", "| filmcraft-core |" not in md)
        (reg / "anon-mit" / "LICENSE").write_text("MIT License\n\nCopyright (c) 2026 Anon\n", encoding="utf-8")
        p4 = subprocess.run([*NOTICES, "--out", str(out), "--manifest", str(td / "clean.json"), "--editor-audit", str(td / "audit2.json"),
                             "--editor-src", str(fc), "--fonts", str(fonts), "--strict"], capture_output=True, text=True, encoding="utf-8")
        check("都齐了 --strict 退出码 0", p4.returncode == 0, p4.stdout + p4.stderr)
        pe2 = subprocess.run([*NOTICES, "--out", str(td / "out_e"), *real_manifest], capture_output=True, text=True, encoding="utf-8")
        check("--strict-editor：编辑器一半齐了就是 0，仓库清单里 R-2 到 R-4 还没定的组件不拦",
              pe2.returncode == 0 and "组件 ffmpeg" in pe2.stdout, pe2.stdout)

        md4 = (out / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
        check("5. 字体：许可声明列每个字体的版权（许可文件没写的用字体 name 表里的）、保留字体名，OFL 原文复制到 licenses/fonts/",
              "| Demo Sans | Regular | Copyright 2026 Demo Authors | licenses/fonts/demo-sans-OFL.txt | Demo、Demo Sans |" in md4
              and "| CJK Demo | Regular | © 2026 Example Corp. | licenses/fonts/cjk-demo-OFL.txt | — |" in md4
              and (out / "licenses" / "fonts" / "cjk-demo-OFL.txt").is_file(), md4[md4.find("编进编辑器的字体"):][:600])
        good = FA.audit(fonts)
        bad = [FA.audit(font_pack(td / n, **kw))["problems"] for n, kw in
               (("f_hash", {"bad_hash": True}), ("f_lic", {"licence": "Proprietary"}), ("f_text", {"ofl_ok": False}))]
        pb = subprocess.run([*NOTICES, "--out", str(td / "out_f"), "--editor-audit", str(td / "audit2.json"), "--editor-src", str(fc),
                             "--fonts", str(td / "f_hash"), "--strict-editor"], capture_output=True, text=True, encoding="utf-8")
        pn = subprocess.run([*NOTICES, "--out", str(td / "out_n"), "--editor-audit", str(td / "audit2.json"), "--editor-src", str(fc),
                             "--strict-editor"], capture_output=True, text=True, encoding="utf-8")
        check("5. 字体：sha256 不对、清单许可不是 OFL、许可文件不是 OFL 原文都报，--strict-editor 退出码 1；name 表没提 OFL 只是提示；不给 --fonts 算缺",
              not good["problems"] and any("cjk-demo.ttf" in n for n in good["notes"])
              and all(len(b) == 2 for b in bad) and "sha256" in bad[0][0] and "OFL-1.1" in bad[1][0] and "不像 SIL OFL" in bad[2][0]
              and pb.returncode == 1 and "编辑器的字体" in pb.stdout and pn.returncode == 1 and "没给 --fonts" in pn.stdout,
              (good, bad, pb.stdout[-300:], pn.stdout[-300:]))

        # 4. 仓库里的清单
        p5 = subprocess.run([*NOTICES, "--out", str(td / "out_real")], capture_output=True, text=True, encoding="utf-8")
        md5 = (td / "out_real" / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
        check("仓库里的清单：每个第三方组件一行，不给审计结果时报「Rust 依赖没列」、R-2 的 FFmpeg 还缺",
              p5.returncode == 0 and all(f"| {n} |" in md5 for n in ("python", "node", "ffmpeg", "chromium", "editor-cli", "fonts"))
              and "| core |" not in md5 and "Rust 依赖没列" in md5 and "R-2" in md5, p5.stdout)
        pyb = td / "out_real" / "licenses" / "python"
        check("组件里静态链进去的库（macOS 的 Python）：每个一行带版本和平台，原文从 packaging/licenses/ 拷到 licenses/python/，sha256 和 README 记的一样",
              "| └ OpenSSL（随 python（mac-arm64、mac-x64）） | 3.5.10 | Apache-2.0 |" in md5
              and "licenses/python/LICENSE.tcl.txt" in md5 and "| └ Tk（随 python" in md5
              and len([f for f in pyb.glob("LICENSE.*.txt")]) == 10 and (pyb / "Apache-2.0.txt").is_file()
              and all(hashlib.sha256(f.read_bytes()).hexdigest() in (ROOT / "packaging" / "licenses" / "python-build-standalone" / "README.md").read_text(encoding="utf-8")
                      for f in pyb.glob("LICENSE.*.txt")), md5[md5.find("| python |"):][:1500])
        bad_b = copy.deepcopy(manifest)
        pyc = [c for c in bad_b["components"] if c["name"] == "python"][0]
        pyc["notice"]["bundles"][0]["text"] = "../x.txt"
        pyc["notice"]["bundles"][1]["text"] = "python-build-standalone/没有.txt"
        (td / "bad_b.json").write_text(json.dumps(bad_b, ensure_ascii=False), encoding="utf-8")
        p6 = subprocess.run([*NOTICES, "--out", str(td / "out_b"), "--manifest", str(td / "bad_b.json")], capture_output=True, text=True, encoding="utf-8")
        check("bundles 的 text 带 .. 清单校验不过；文件不在算缺",
              any("text 要是 packaging/licenses/ 下的相对路径" in x for x in COMP.validate(bad_b))
              and ("没有.txt 不在" in p6.stdout or "没有.txt 不在" in p6.stderr), (p6.stdout[-600:], p6.stderr[-600:]))
    finally:
        shutil.rmtree(td, ignore_errors=True)

    if all(checks):
        print("全部通过")
        return 0
    print(f"有 {checks.count(False)} 项没过")
    return 1


if __name__ == "__main__":
    sys.exit(main())
