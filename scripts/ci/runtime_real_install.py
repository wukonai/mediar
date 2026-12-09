"""`mediar runtime install` 真联网装一次（开发文档 C-3；只在 CI 里跑，容器里的测试用 test_runtime_install.py 的本机镜像）。

从清单里的地址（FilmCraft 官方发布页 0.20.1，决策记录 #37 同意过的那个包）装编辑器命令行，核对：
1. 装好、`mediar doctor` 里编辑器命令行的来源是按需目录，跑得起来（--version 是 0.20.1）；
2. 再装桌面版：和命令行是同一个包，用留着的下载缓存，不再下；装完缓存删掉；
3. 再装一次说已经装好了；prune 没有要删的。

用法：python -X utf8 -I scripts/ci/runtime_real_install.py
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from studio import components as C  # noqa: E402


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    checks = []

    def check(label, ok, detail=""):
        checks.append((label, bool(ok)))
        print(f"[{'PASS' if ok else 'FAIL'}] {label}" + (f"：{detail}" if detail and not ok else ""))

    home = Path(tempfile.mkdtemp(prefix="mediar_rt_real_")).resolve()   # Windows 的临时目录是 8.3 短名
    env = {k: v for k, v in os.environ.items() if not k.startswith(("MEDIAR_", "FILMCRAFT_"))}
    env.update(MEDIAR_HOME=str(home), PYTHONIOENCODING="utf-8")

    def mediar(*args):
        p = subprocess.run([sys.executable, "-X", "utf8", "-I", str(ROOT / "scripts" / "mediar.py"), *args], env=env,
                           capture_output=True, text=True, encoding="utf-8", timeout=900)
        return p.returncode, p.stdout + p.stderr

    try:
        spec = C.platform_spec("editor-cli")
        if not (spec and spec.get("url")):
            print(f"这个平台（{C.platform_key()}）的编辑器命令行还不能装，跳过")
            return
        t0 = time.time()
        code, out = mediar("runtime", "install", "editor-cli")
        print(out.strip())
        check(f"从官方发布页装编辑器命令行（{time.time() - t0:.0f} 秒）", code == 0 and "装好了 editor-cli 0.20.1" in out, out)
        code, out = mediar("doctor", "--json")
        d = json.loads(out[out.index("{"):])["runtime"]
        cli = d["binaries"]["filmcraft_cli"]
        check("doctor：编辑器命令行来源是按需目录", d["sources"]["filmcraft_cli"] == "managed" and cli
              and Path(cli).is_relative_to(home / "runtime" / "editor-cli"), (d["sources"], cli))
        v = subprocess.run([cli, "--version"], capture_output=True, text=True, timeout=60) if cli else None
        check("装好的命令行跑得起来：--version 是 0.20.1", v and "0.20.1" in v.stdout, v and (v.stdout, v.stderr))
        cache = home / "runtime" / ".downloads" / spec["sha256"]
        shared = (C.platform_spec("editor-desktop") or {}).get("sha256") == spec["sha256"]
        if shared:
            check("和桌面版是同一个包：下载缓存留着", cache.is_file())
            t0 = time.time()
            code, out = mediar("runtime", "install", "editor-desktop")
            check(f"桌面版用缓存装好（{time.time() - t0:.0f} 秒），装完缓存删掉", code == 0 and "装好了 editor-desktop" in out and not cache.exists(), out)
        else:
            check("和桌面版不是同一个包：缓存装完就删了", not cache.exists())
        code, out = mediar("runtime", "install", "editor-cli")
        check("再装一次：说已经装好了", code == 0 and "已经装好了" in out, out)
        code, out = mediar("runtime", "prune")
        check("prune：没有要删的", code == 0 and "没有要删的" in out, out)
        code, out = mediar("runtime", "list")
        print(out.strip())
    finally:
        shutil.rmtree(home, ignore_errors=True)

    failed = [l for l, ok in checks if not ok]
    print("全部通过" if not failed else f"有 {len(failed)} 项没过")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
