"""`mediar app`（开发文档 C-8）的离线测试：假的 dsh、假的桌面版，不用 Node、不用贾维斯 bundle。

1. 什么都没装：退出码 2，说桌面版还没有、网页版的 profile 不在（带 make_shell.py 的装法）、找不到 dsh 时说 --urjarvis-cmd；
   什么都不起；
2. 有 dsh、没有 profile：装法里填好这个 dsh 怎么起；
3. profile 在（`$DSH_HOME/profiles/mediar/package.json`）：前台跑 `<dsh> --profile mediar`，`--` 后面的参数原样给 dsh，
   退出码是 dsh 的；`--profile` 换别的；`--print` 只打印不起；PATH 里的 dsh 也找得到；空白的 DSH_HOME 当没设；
4. 桌面版装过（组件清单里有 `app`、MEDIAR_HOME/runtime/app/current.json 指着它）：起桌面版、不等它退出，退出码 0，
   有 profile 也先起桌面版；
5. `mediar app -h` 有用法；`mediar doctor` 报独立版装没装。

用法：python3 -X utf8 -I scripts/ci/test_app_launch.py
"""
from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from studio import components as C  # noqa: E402

WIN = os.name == "nt"
FAKE = r'''
import json, os, sys
with open(os.environ["FAKE_OUT"], "a", encoding="utf-8") as f:
    f.write(json.dumps({"who": os.environ.get("FAKE_WHO", "dsh"), "argv": sys.argv[1:]}) + "\n")
sys.exit(int(os.environ.get("FAKE_EXIT", "0")))
'''


def launcher(path: Path, script: Path, who: str) -> Path:
    """一个能直接执行的假程序（POSIX 是带 shebang 的脚本，Windows 是 .cmd），转给 script。"""
    if WIN:
        p = path.with_suffix(".cmd")
        p.write_text(f'@set FAKE_WHO={who}\r\n@"{sys.executable}" "{script}" %*\r\n', encoding="utf-8")
    else:
        p = path
        p.write_text(f"#!/bin/sh\nFAKE_WHO={who} exec '{sys.executable}' '{script}' \"$@\"\n", encoding="utf-8")
        p.chmod(p.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return p


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    checks = []

    def check(label, ok, detail=""):
        checks.append(bool(ok))
        print(f"[{'PASS' if ok else 'FAIL'}] {label}" + (f"：{detail}" if detail and not ok else ""))

    td = Path(tempfile.mkdtemp(prefix="mediar_app_"))
    try:
        script = td / "fake.py"
        script.write_text(FAKE, encoding="utf-8")
        out = td / "calls.jsonl"
        bindir = td / "bin"
        bindir.mkdir()
        dsh = launcher(bindir / "dsh", script, "dsh")
        home, dsh_home = td / "mediar_home", td / "dsh_home"
        base_env = {k: v for k, v in os.environ.items() if k not in ("DSH_HOME", "MEDIAR_HOME", "MEDIAR_COMPONENTS_MANIFEST")}
        base_env.update(MEDIAR_HOME=str(home), DSH_HOME=str(dsh_home), FAKE_OUT=str(out),
                        PATH=os.pathsep.join(d for d in os.environ.get("PATH", "").split(os.pathsep)
                                             if not (shutil.which("dsh", path=d) if d else False)))

        def run(*args, env=None):
            if out.exists():
                out.unlink()
            r = subprocess.run([sys.executable, "-X", "utf8", "-I", str(ROOT / "scripts" / "mediar.py"), "app", *args],
                               capture_output=True, text=True, encoding="utf-8", env={**base_env, **(env or {})}, timeout=60)
            calls = [json.loads(x) for x in out.read_text(encoding="utf-8").splitlines()] if out.exists() else []
            return r, calls

        urjarvis_cmd = str(dsh) if WIN else f"'{dsh}'"

        # 1. 什么都没装
        r, calls = run()
        check("什么都没装：退出码 2，说桌面版还没有、profile 不在（带 make_shell.py 的装法）、找不到 dsh 时说 --urjarvis-cmd，什么都不起",
              r.returncode == 2 and "桌面版还没发布" in r.stderr and "profile「mediar」" in r.stderr and "make_shell.py profile" in r.stderr
              and "--urjarvis-cmd" in r.stderr and "PATH 里找不到贾维斯命令行" in r.stderr and not calls, r.stderr)

        # 2. 有 dsh、没有 profile
        r, calls = run("--urjarvis-cmd", urjarvis_cmd)
        check("有 dsh、没有 profile：退出码 2，装法里填好这个 dsh，不说找不到 dsh",
              r.returncode == 2 and str(dsh) in r.stderr and "PATH 里找不到贾维斯命令行" not in r.stderr and not calls, r.stderr)

        # 3. profile 在
        prof = dsh_home / "profiles" / "mediar"
        prof.mkdir(parents=True)
        (prof / "package.json").write_text("{}", encoding="utf-8")
        r, calls = run("--urjarvis-cmd", urjarvis_cmd, "--", "--no-open", "--port", "8123", env={"FAKE_EXIT": "7"})
        check("profile 在：前台跑 <dsh> --profile mediar，-- 后面的参数原样给 dsh，退出码是 dsh 的",
              r.returncode == 7 and calls == [{"who": "dsh", "argv": ["--profile", "mediar", "--no-open", "--port", "8123"]}]
              and "网页版" in r.stderr, (r.returncode, calls, r.stderr))
        r, calls = run("--urjarvis-cmd", urjarvis_cmd, "--print")
        check("--print 只打印要起的命令，不起", r.returncode == 0 and "--profile mediar" in r.stdout and not calls, (r.stdout, calls))
        r, calls = run(env={"PATH": str(bindir) + os.pathsep + base_env["PATH"]})
        check("PATH 里的 dsh 也找得到", r.returncode == 0 and calls and calls[0]["argv"] == ["--profile", "mediar"], (r.stderr, calls))
        r, calls = run("--urjarvis-cmd", urjarvis_cmd, "--profile", "other")
        r2, calls2 = (None, None)
        other = dsh_home / "profiles" / "other"
        other.mkdir(parents=True)
        (other / "package.json").write_text("{}", encoding="utf-8")
        r2, calls2 = run("--urjarvis-cmd", urjarvis_cmd, "--profile", "other")
        check("--profile 换别的：没有那个 profile 时报它的名字，有了就起它",
              r.returncode == 2 and "profile「other」" in r.stderr and not calls
              and r2.returncode == 0 and calls2 and calls2[0]["argv"] == ["--profile", "other"], (r.stderr, calls2))
        blank_home = td / "blank_home"
        (blank_home / ".dsh" / "profiles" / "mediar").mkdir(parents=True)
        (blank_home / ".dsh" / "profiles" / "mediar" / "package.json").write_text("{}", encoding="utf-8")
        r, calls = run("--urjarvis-cmd", urjarvis_cmd, env={"DSH_HOME": "  ", "HOME": str(blank_home), "USERPROFILE": str(blank_home)})
        check("空白的 DSH_HOME 当没设：找家目录下的 .dsh", r.returncode == 0 and calls and calls[0]["argv"] == ["--profile", "mediar"],
              (r.stderr, calls))

        # 4. 桌面版装过
        plat = C.platform_key()
        exe_rel = "mediar.cmd" if WIN else "mediar"
        manifest = {"schema": C.SCHEMA, "platforms": list(C.PLATFORMS), "components": [{
            "name": "app", "version": "1.0", "license": "测试", "required": "on_demand", "about": "假的 mediar 桌面版",
            "platforms": {plat: {"url": "https://example.invalid/app.zip", "sha256": "0" * 64, "unpack": "zip", "root": "mediar-1.0",
                                 "entries": {"app": exe_rel}}}}]}
        problems = C.validate(manifest)
        mpath = td / "components.json"
        mpath.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
        appdir = home / "runtime" / "app" / "1.0" / "mediar-1.0"
        appdir.mkdir(parents=True)
        launcher(appdir / "mediar", script, "desktop")
        (home / "runtime" / "app" / "current.json").write_text(json.dumps({"name": "app", "version": "1.0", "platform": plat}), encoding="utf-8")
        t0 = time.time()
        r, _ = run("--urjarvis-cmd", urjarvis_cmd, "--", "--new-window", env={"MEDIAR_COMPONENTS_MANIFEST": str(mpath), "FAKE_EXIT": "0"})
        waited = time.time() - t0
        calls = []
        for _ in range(100):   # 桌面版是放到后台起的：等它写下参数
            if out.exists() and out.read_text(encoding="utf-8").strip():
                calls = [json.loads(x) for x in out.read_text(encoding="utf-8").splitlines()]
                break
            time.sleep(0.1)
        check("桌面版装过：有 profile 也先起桌面版，参数给它，不等它退出、退出码 0",
              not problems and r.returncode == 0 and calls == [{"who": "desktop", "argv": ["--new-window"]}] and "桌面版" in r.stderr
              and waited < 30, (problems, r.returncode, calls, r.stderr))

        # 5. 帮助、体检
        r, _ = run("-h")
        check("mediar app -h 有用法", r.returncode == 0 and "--urjarvis-cmd" in r.stdout and "--print" in r.stdout, r.stdout[-300:])
        doc_env = {**base_env, "MEDIAR_COMPONENTS_MANIFEST": str(mpath)}
        cli = [sys.executable, "-X", "utf8", "-I", str(ROOT / "scripts" / "mediar.py"), "doctor"]
        dj = subprocess.run(cli + ["--json"], capture_output=True, text=True, encoding="utf-8", env=doc_env, timeout=120)
        dt = subprocess.run(cli, capture_output=True, text=True, encoding="utf-8", env={**base_env, "DSH_HOME": str(td / "none")}, timeout=120)
        app = json.loads(dj.stdout).get("app", {}) if dj.stdout.strip().startswith("{") else {}
        check("mediar doctor 报独立版：桌面版在哪、profile 在不在；都没有时说 mediar app 看怎么装",
              app.get("desktop") and Path(app["desktop"]).name.startswith("mediar") and app.get("web_profile") is True
              and "mediar 独立版：没装（mediar app 看怎么装）" in dt.stdout, (app, dt.stdout[-400:]))
    finally:
        shutil.rmtree(td, ignore_errors=True)

    if all(checks):
        print("全部通过")
        return 0
    print(f"有 {checks.count(False)} 项没过")
    return 1


if __name__ == "__main__":
    sys.exit(main())
