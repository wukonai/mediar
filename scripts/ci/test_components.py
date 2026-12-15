"""组件清单和按需目录（开发文档 R-1）的离线测试：

1. 仓库里的 packaging/components.json 没毛病；写错的清单（坏校验值、http 地址、有地址没校验值、包外路径、不认识的平台）都报出来。
2. 平台名：Windows / macOS / Linux × x64 / arm64 对得上，认不出的返回 None。
3. 按需目录：在临时 MEDIAR_HOME 里按清单的 root + entries 摆出 editor-cli、ffmpeg 的假可执行文件，
   没写 current.json 时找不到；activate 以后 studio/runtime.py 找到的是它、来源 managed；环境变量照样优先；
   current.json 里的版本号想跳出目录（../x）时不认。
4. runtime_doctor() 的 sources 里每个二进制都有来源，components 报清单没毛病、装了哪些。

用法：python3 -X utf8 -I scripts/ci/test_components.py
"""
import copy
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from studio import components as C  # noqa: E402
from studio import runtime as R  # noqa: E402

EXE = ".exe" if os.name == "nt" else ""


def fake_exe(p: Path):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("@echo off\n" if os.name == "nt" else "#!/bin/sh\n", encoding="utf-8")
    p.chmod(0o755)


def place(name: str, version: str, plat: str) -> dict:
    """按清单在 MEDIAR_HOME/runtime/<name>/<version>/ 摆出这个平台的每个可执行文件，返回 {entry: 路径}"""
    spec = C.platform_spec(name, plat)
    assert spec, f"清单里 {name} 没有 {plat}"
    out = {}
    for key, rel in spec["entries"].items():
        p = C.runtime_home() / name / version / (spec.get("root") or "") / rel
        fake_exe(p)
        out[key] = p.resolve()
    return out


def main():
    checks = []

    def check(label, ok, detail=""):
        checks.append((label, bool(ok)))
        print(f"[{'PASS' if ok else 'FAIL'}] {label}" + (f"：{detail}" if detail and not ok else ""))

    # 1. 清单
    doc = C.load_manifest()
    check("仓库里的组件清单没毛病", C.validate(doc, require_notice=True) == [])
    names = [c["name"] for c in doc["components"]]
    check("清单里有开发文档 R-1 列的 8 个组件",
          set(names) == {"core", "python", "node", "ffmpeg", "chromium", "editor-cli", "editor-desktop", "fonts"} and len(names) == 8,
          names)
    check("有地址的都有校验值，没核对过的写了原因",
          all((p.get("url") is None) or p.get("sha256") for c in doc["components"] for p in c["platforms"].values())
          and all(p.get("sha256") or p.get("pending") or c.get("pending") for c in doc["components"] for p in c["platforms"].values()))
    bad = copy.deepcopy(doc)
    ec = next(c for c in bad["components"] if c["name"] == "editor-cli")
    ec["platforms"]["win-x64"]["sha256"] = "XYZ"
    alt_p = "mac-arm64" if "mac-arm64" in ec["platforms"] else next(k for k in ec["platforms"] if k != "win-x64")
    ec["platforms"][alt_p]["url"] = "http://example.invalid/a.tar.gz"
    ec["platforms"][alt_p]["entries"]["filmcraft_cli"] = "../../bin/sh"
    ec["platforms"]["solaris"] = {"url": "https://example.invalid/x", "sha256": None, "unpack": "zip", "entries": {"x": "x"}}
    ec["notice"]["texts"] = ["../LICENSE"]
    ec["notice"]["source"] = "http://example.invalid/src"
    del next(c for c in bad["components"] if c["name"] == "node")["notice"]
    problems = C.validate(bad, require_notice=True)
    check("写错的清单逐条报出来（坏校验值、http、包外路径、不认识的平台、有地址没校验值）",
          any("sha256 应该是" in x for x in problems) and any("只收 https" in x for x in problems)
          and any("相对路径" in x for x in problems) and any("不认识的平台" in x for x in problems)
          and any("有 url 就要有 sha256" in x for x in problems), problems)
    check("许可声明写错的也报出来（缺 notice、许可文本在包外、源码地址不是 https）",
          any("缺 notice.spdx" in x for x in problems) and any("notice.texts" in x for x in problems)
          and any("notice.source" in x for x in problems), problems)

    # 2. 平台名
    pk = {(s, m): C.platform_key(s, m) for s, m in (("Windows", "AMD64"), ("Darwin", "arm64"), ("Darwin", "x86_64"),
                                                    ("Linux", "x86_64"), ("Linux", "aarch64"), ("Windows", "x86"))}
    check("平台名对得上", list(pk.values()) == ["win-x64", "mac-arm64", "mac-x64", "linux-x64", None, None], pk)
    check("能不能装：有官方核对 URL 的组件能装，url 为空的不能装",
          C.installable("node", "mac-arm64") and C.installable("node", "win-x64") and not C.installable("core", "win-x64"))
    from studio import _build
    old_p, old_r = os.environ.get("MEDIAR_PLATFORM"), _build.RELEASE
    try:
        os.environ["MEDIAR_PLATFORM"] = "mac-x64"
        forced, given = C.platform_key(), C.platform_key("Windows", "AMD64")
        os.environ["MEDIAR_PLATFORM"] = "mac-ppc"
        bad = C.platform_key()
        os.environ["MEDIAR_PLATFORM"] = "mac-x64"
        _build.RELEASE = True
        rel = C.platform_key()
    finally:
        _build.RELEASE = old_r
        if old_p is None:
            os.environ.pop("MEDIAR_PLATFORM", None)
        else:
            os.environ["MEDIAR_PLATFORM"] = old_p
    check("开发版 MEDIAR_PLATFORM 指定平台（传了 system / machine 的不管它）、不认识的平台算认不出；发行版不认",
          forced == "mac-x64" and given == "win-x64" and bad is None and rel == C.platform_key(), (forced, given, bad, rel))

    # 3. 按需目录
    plat = C.platform_key()
    home = Path(tempfile.mkdtemp(prefix="mediar_comp_"))
    saved = {k: os.environ.get(k) for k in ("MEDIAR_HOME", "FILMCRAFT_CLI", "MEDIAR_EDITOR_CLI", "MEDIAR_FFMPEG_BIN", "FFMPEG_BIN", "MEDIAR_PLATFORM")}
    try:
        os.environ["MEDIAR_HOME"] = str(home)
        for k in list(saved)[1:5]:
            os.environ.pop(k, None)
        if plat and not C.platform_spec("ffmpeg", plat):
            # 清单只填了清单里有包的平台（Linux 的包没批）。按需目录怎么摆、怎么找跟平台无关，
            # 借清单里有的平台来摆假文件（开发版 MEDIAR_PLATFORM 指定平台），断言一条没改
            plat = next(p for p in ("win-x64", "mac-arm64", "mac-x64") if C.platform_spec("ffmpeg", p))
            os.environ["MEDIAR_PLATFORM"] = plat
        if plat is None:
            check("本机平台认不出，按需目录这一节跳过", True)
        else:
            cli = place("editor-cli", "0.20.1", plat) if C.platform_spec("editor-cli", plat) and C.platform_spec("editor-cli", plat).get("url") else None
            ff = place("ffmpeg", "test", plat)
            check("没写 current.json 时不认", C.current("ffmpeg") is None and R.locate_ffmpeg()["path"] != str(ff["ffmpeg"]))
            C.activate("ffmpeg", "test", plat=plat)
            got, probe = R.locate_ffmpeg(), R.locate_ffprobe()
            check("换成这个版本以后 ffmpeg、ffprobe 从按需目录找到，来源 managed",
                  got == {"path": str(ff["ffmpeg"]), "source": "managed"} and probe == {"path": str(ff["ffprobe"]), "source": "managed"}, (got, probe))
            if cli:
                C.activate("editor-cli", "0.20.1", sha256=C.platform_spec("editor-cli", plat)["sha256"], plat=plat)
                got = R.locate_filmcraft_cli()
                check("编辑器命令行从按需目录找到（排在仓库 tools/ 前面）", got == {"path": str(cli["filmcraft_cli"]), "source": "managed"}, got)
            mine = home / "elsewhere" / f"ffmpeg{EXE}"
            fake_exe(mine)
            os.environ["MEDIAR_FFMPEG_BIN"] = str(mine)
            got = R.locate_ffmpeg()
            check("环境变量照样优先", got == {"path": str(mine.resolve()), "source": "env:MEDIAR_FFMPEG_BIN"}, got)
            os.environ.pop("MEDIAR_FFMPEG_BIN")
            (C.runtime_home() / "ffmpeg" / "current.json").write_text(json.dumps({"version": "../ffmpeg"}), encoding="utf-8")
            check("current.json 的版本号想跳出目录时不认", C.current("ffmpeg") is None and R.locate_ffmpeg()["source"] != "managed")
            try:
                C.activate("ffmpeg", "..")
                check("activate 拒绝不能当目录名的版本号", False)
            except C.ComponentError:
                check("activate 拒绝不能当目录名的版本号", True)
            C.activate("ffmpeg", "test", plat=plat)
            rows = {r["name"]: r for r in C.status()}
            check("status：装了哪个版本、能不能装、为什么不能",
                  rows["ffmpeg"]["installed"] == "test" and not rows["core"]["installable"] and rows["core"]["pending"]
                  and rows["fonts"]["installed"] is None, rows["ffmpeg"])

        # 4. doctor
        d = R.runtime_doctor()
        check("doctor：每个二进制都有来源", set(d["sources"]) == {"ffmpeg", "ffprobe", "node", "chrome", "filmcraft_cli", "mediar_editor"}
              and all(v in ("bundled", "managed", "dev", "system", "missing") or v.startswith("env:") for v in d["sources"].values()), d["sources"])
        check("doctor：清单没毛病、报出装了哪些", d["components"]["ok"] and (plat is None or d["components"]["installed"].get("ffmpeg") == "test"), d["components"])
        check("来源有中文说法", R.source_label("managed") == "按需目录" and R.source_label("env:FFMPEG_BIN") == "环境变量 FFMPEG_BIN")
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(home, ignore_errors=True)

    failed = [l for l, ok in checks if not ok]
    print("全部通过" if not failed else f"有 {len(failed)} 项没过")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
