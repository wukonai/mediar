"""S-5 第一刀：mediar 桌面壳在容器里开发启动走一遍（虚拟显示、未打包，开发文档 S-5，决策记录 #99）。

  1. shell/make_desktop.py 搭覆盖树、打品牌补丁、换图标、重编（给了 --tree 就用搭好的）；
  2. 补丁的单元测试（覆盖树里 apps/desktop/tests/ 的 jarvis-brand.spec.ts 和 directory-picker.spec.ts（补丁 0003 的选视频窗口），
     vitest 的缓存放 --out，不进检出）；
  3. JARVIS_BRAND=mediar、临时 HOME、不设 DSH_HOME 起桌面版：数据目录是 $HOME/.mediar-app，没有 .urjarvis-agent / .dsh；
  4. 在它自己的插件页装 mediar 的壳接入包和 mediar 接入包（桌面版的 profile 只许桌面版自己改，dsh 命令行装不进去）；
  5. 界面上没有贾维斯 / URJARVIS / DeepSeek Harness，侧边栏是 mediar 的标志和名字，设置里有「mediar 账号」；
  6. 关掉以后 urjarvis 的检出没多一个文件（git status 不变，检出里没有比开始时新的文件、链接，没有新目录）。

要 urjarvis 检出（固定提交、装过依赖、构建过）、Electron（检出里装好的）、xvfb-run、Playwright、Pillow，只在本机或容器跑：
  python3 -X utf8 -I scripts/ci/mediar_desktop.py --out <目录> [--urjarvis <检出>] [--node <Node 24>] [--tree <搭好的覆盖树>]
截图和结果（mediar_desktop.json）在 --out。pnpm 缓存热的时候约 1 分钟；第一次插件页装插件（profile 里的 pnpm install）要几分钟。
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "shell"), str(ROOT / "integrations" / "urjarvis")]
import make_desktop  # noqa: E402
import make_shell  # noqa: E402
import make_bundle  # noqa: E402

HERE = Path(__file__).resolve().parent / "mediar_desktop"
FOREIGN = ("贾维斯", "URJARVIS", "DeepSeek Harness")


def snapshot(u: Path) -> dict:
    dirs = set()
    for d, sub, _files in os.walk(u):
        if d == str(u) and ".git" in sub:
            sub.remove(".git")
        dirs.add(d)
    status = subprocess.run(["git", "-C", str(u), "status", "--porcelain", "--ignored=no"], capture_output=True, text=True).stdout
    return {"dirs": dirs, "status": status}


def changed_since(u: Path, before: dict, marker: Path) -> list:
    """检出里比开始时多出来的东西：新目录、比 marker 新的文件和链接、git status 的变化"""
    t0 = marker.stat().st_mtime
    out = []
    for d, sub, files in os.walk(u):
        if d == str(u) and ".git" in sub:
            sub.remove(".git")
        if d not in before["dirs"]:
            out.append(d + "/")
        for f in files:
            p = os.path.join(d, f)
            try:
                if os.lstat(p).st_mtime > t0:
                    out.append(p)
            except FileNotFoundError:
                pass
    status = subprocess.run(["git", "-C", str(u), "status", "--porcelain", "--ignored=no"], capture_output=True, text=True).stdout
    if status != before["status"]:
        out.append("git status：" + status.strip()[:500])
    return out


def cdp_ready(port: int, timeout: float = 120) -> bool:
    t = time.time()
    while time.time() - t < timeout:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=3) as r:
                if any(str(x.get("url", "")).startswith("dsh-app://") for x in json.load(r)):
                    return True
        except OSError:
            pass
        time.sleep(1)
    return False


class Desktop:
    def __init__(self, tree: Path, out: Path, node: str, home: Path, port: int, mediar_home: Path, lang: str = "zh-CN",
                 extra_env: dict | None = None, pick_dir: Path | None = None, pick_file: Path | None = None):
        """起覆盖树里的桌面壳：HOME 是 home（数据目录落在 home/.mediar-app），开发工程和浏览器数据在 out/desk；
        extra_env 是另加的环境变量（shell_web_onboarding.py 的桌面模式给本机镜像、测试清单）；
        给了 pick_dir 时系统的选文件夹窗口直接返回它、选文件的窗口返回 pick_file（mediar_desktop/pick_stub.cjs 预加载进主进程）"""
        self.tree, self.out, self.node, self.home, self.port, self.mediar_home = tree, out, node, home, port, mediar_home
        self.lang, self.extra_env, self.pick_dir, self.pick_file = lang, dict(extra_env or {}), pick_dir, pick_file
        self.proc = None

    def start(self, log: Path) -> bool:
        env = {k: v for k, v in os.environ.items() if k not in ("DSH_HOME", "JARVIS_BRAND")}
        env |= {"HOME": str(self.home), "MEDIAR_HOME": str(self.mediar_home), "MEDIAR_DESKTOP_CDP_PORT": str(self.port),
                "MEDIAR_DESKTOP_LANG": self.lang, "LANG": self.lang.replace("-", "_") + ".UTF-8",
                "PATH": os.path.dirname(self.node) + os.pathsep + env.get("PATH", "")}
        env |= self.extra_env
        env.pop("NODE_OPTIONS", None)   # Electron 不认 --use-openssl-ca 这类选项
        if self.pick_dir is not None:
            env |= {"NODE_OPTIONS": f"--require {HERE / 'pick_stub.cjs'}", "MEDIAR_TEST_PICK_DIR": str(self.pick_dir)}
            if self.pick_file is not None:
                env["MEDIAR_TEST_PICK_FILE"] = str(self.pick_file)
        self.log = open(log, "w", encoding="utf-8")
        self.proc = subprocess.Popen(["xvfb-run", "-a", "-s", "-screen 0 1600x1000x24", self.node, "--import", "tsx/esm",
                                      str(HERE / "launch.mts"), str(self.tree), str(self.out / "desk")],
                                     cwd=self.tree, env=env, stdout=self.log, stderr=subprocess.STDOUT, start_new_session=True)
        return cdp_ready(self.port)

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            try:
                os.killpg(self.proc.pid, signal.SIGTERM)
                self.proc.wait(timeout=30)
            except (ProcessLookupError, subprocess.TimeoutExpired):
                try:
                    os.killpg(self.proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
        if getattr(self, "log", None):
            self.log.close()


def drive(node: str, port: int, *args: str, timeout: int = 420) -> dict:
    env = {**os.environ, "PORT": str(port)}
    if not env.get("NODE_PATH"):
        root = subprocess.run(["npm", "root", "-g"], capture_output=True, text=True).stdout.strip()
        env["NODE_PATH"] = root
    p = subprocess.run([node, str(HERE / "drive.cjs"), *args], capture_output=True, text=True, env=env, timeout=timeout)
    try:
        return json.loads(p.stdout.strip().splitlines()[-1])
    except (IndexError, json.JSONDecodeError):
        return {"state": "error", "error": (p.stdout + p.stderr)[-800:]}


def brand_spec(tree: Path, out: Path, node: str) -> dict:
    """覆盖树里跑补丁的单元测试（品牌、选文件夹和选视频窗口）；配置文件和缓存在 out（配置放在检出外面，vite 才不会往检出的 node_modules 写临时文件）"""
    cfg = out / "vitest.brand.config.mjs"
    cfg.write_text("export default { cacheDir: %s, test: { root: %s, include: ['apps/desktop/tests/jarvis-brand.spec.ts', 'apps/desktop/tests/directory-picker.spec.ts'] } }\n"
                   % (json.dumps(str(out / "vite-cache")), json.dumps(str(tree))), encoding="utf-8")
    p = subprocess.run([node, str(tree / "node_modules" / "vitest" / "vitest.mjs"), "run", "--config", str(cfg)],
                       cwd=tree, capture_output=True, text=True, timeout=300)
    tail = (p.stdout + p.stderr).strip().splitlines()[-6:]
    return {"ok": p.returncode == 0, "tail": tail}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="mediar 桌面壳在容器里开发启动走一遍（S-5）")
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--urjarvis", type=Path, default=Path("/home/user/urjarvis-2026-11-27"))
    ap.add_argument("--node", default=shutil.which("node") or "node", help="Node 24")
    ap.add_argument("--tree", type=Path, default=None, help="用 make_desktop.py prepare 搭好的覆盖树（不给就搭一棵到 <out>/tree）")
    ap.add_argument("--port", type=int, default=9333)
    ap.add_argument("--lang", default="zh-CN", help="界面语言（Electron 的 --lang），默认中文")
    a = ap.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")
    out = a.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    u = a.urjarvis.resolve()
    shots = out / "shots"
    shots.mkdir(exist_ok=True)
    res: dict = {}
    ok = True
    before = snapshot(u)
    marker = out / ".start"
    marker.write_text("", encoding="utf-8")
    time.sleep(0.05)

    if a.tree:
        tree = a.tree.resolve()
        res["覆盖树"] = {"用的": str(tree)}
    else:
        tree = out / "tree"
        if tree.exists():
            shutil.rmtree(tree)
        t = time.time()
        info = make_desktop.prepare(u, tree, a.node)
        res["覆盖树"] = {"补丁": info["patches"], "图标": info["icons"], "秒": round(time.time() - t, 1)}
    main_js = (tree / "apps" / "desktop" / "lib" / "main.js").read_text(encoding="utf-8")
    res["编进主进程的品牌"] = {k: k in main_js for k in ("cn.mediar.app", ".mediar-app", "mediarApp")}
    ok &= all(res["编进主进程的品牌"].values())
    res["品牌单元测试"] = brand_spec(tree, out, a.node)
    ok &= res["品牌单元测试"]["ok"]

    home = out / "home"
    if home.exists():
        shutil.rmtree(home)
    home.mkdir()
    desk = Desktop(tree, out, a.node, home, a.port, out / "mediar-home", a.lang)
    try:
        if not desk.start(out / "launch.log"):
            raise RuntimeError("桌面版两分钟没起来，看 launch.log")
        pkg = home / ".mediar-app" / "profiles" / "desktop" / "package.json"
        for _ in range(60):   # 窗口起来以后 profile 才写完，最多等 30 秒
            if pkg.is_file():
                break
            time.sleep(0.5)
        res["数据目录"] = {".mediar-app": pkg.is_file(),
                         ".urjarvis-agent": (home / ".urjarvis-agent").exists(), ".dsh": (home / ".dsh").exists()}
        ok &= res["数据目录"][".mediar-app"] and not res["数据目录"][".urjarvis-agent"] and not res["数据目录"][".dsh"]
        shell_dir = make_shell.build(str(out / "mediar-shell"))
        mediar = make_bundle.build(str(out / "urjarvis-mediar"), studio_only=True, log_dir=str(out / "mediar-logs"), mode="standalone")
        steps = {}
        for name, d in (("@mediar/urjarvis-mediar-shell", shell_dir), ("@mediar/urjarvis-mediar", mediar["out"])):
            steps[name] = {"装": drive(a.node, a.port, "install", str(shots), d, name)}
            steps[name]["启用"] = drive(a.node, a.port, "enable", str(shots))
            ok &= steps[name]["装"].get("state") == "installed" and steps[name]["启用"].get("state") == "enabled"
        res["插件页装插件"] = steps
        res["界面"] = drive(a.node, a.port, "check", str(shots))
        chk = json.loads((shots / "desk_check.json").read_text(encoding="utf-8")) if (shots / "desk_check.json").is_file() else {}
        text = " ".join([chk.get("bodyText") or "", chk.get("titleAfter") or "", *chk.get("dialogs", [])])
        res["界面上的别家产品名"] = [w for w in FOREIGN if w in text]
        res["页面标题"] = chk.get("titleAfter")
        res["mediar 的标志和名字"] = chk.get("mediarBrand")
        res["标志画出来了"] = chk.get("mediarMarkDrawn")
        st = chk.get("settings") or {}
        res["设置里的分区"] = st.get("sections") or st.get("error")
        res["设置里的 mediar 账号"] = (st.get("mediarAccount") or "")[:300]
        ok &= not res["界面上的别家产品名"] and "mark" in (chk.get("mediarBrand") or []) and "name" in (chk.get("mediarBrand") or [])
        ok &= bool(chk.get("mediarMarkDrawn")) and all(chk.get("mediarMarkDrawn"))
        ok &= "mediar 账号" in (st.get("sections") or [])
        ok &= "mediar" in (chk.get("titleAfter") or "")
    except Exception as e:  # noqa: BLE001 —— 结果文件照写，带上是哪一步出的错
        res["出错"] = f"{type(e).__name__}: {e}"
        ok = False
    finally:
        desk.stop()
    res["检出里多出来的"] = changed_since(u, before, marker)[:30]
    ok &= not res["检出里多出来的"]
    res["ok"] = bool(ok)
    (out / "mediar_desktop.json").write_text(json.dumps(res, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(json.dumps(res, ensure_ascii=False, indent=1))
    print("通过" if ok else "没通过", f"（截图在 {shots}）")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
