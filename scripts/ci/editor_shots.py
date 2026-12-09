"""改名后的 mediar 编辑器（FilmCraft 打了 editor/patches/ 0001–0006）在 Windows 上起得来、看着对：起桌面版，经控制通道
截首页（mediar 字标、基于 ArtCraft 团队的 FilmCraft）、关于（mediar）、剪辑界面（默认布局右边没有空的 Agent 列），
再截整个屏幕（任务栏上的图标和标题），读回菜单核对：有「About mediar」，没有 ArtCraft 的 Discord、官网、检查更新。

用法：python -X utf8 -I scripts/ci/editor_shots.py --app <filmcraft.exe> --out <目录> [--project <工程>]
"""
import argparse
import json
import os
import secrets
import subprocess
import sys
import time

CI = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, CI)
from gui_smoke import PORT, Control  # noqa: E402


def screen(path):
    if sys.platform == "win32":
        from agent_panel_demo import screen as win_screen
        return win_screen(path)
    if sys.platform == "darwin":
        r = subprocess.run(["screencapture", "-x", path], capture_output=True, text=True, timeout=15)
        return {"ok": r.returncode == 0 and os.path.exists(path)}
    return {"ok": False}


def window_title(pid):
    if sys.platform == "win32":
        ps = f"(Get-Process -Id {pid}).MainWindowTitle"
        r = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, timeout=60)
        return r.stdout.strip()
    if sys.platform == "darwin":
        osa = f'tell application "System Events" to get name of first application process whose unix id is {pid}'
        r = subprocess.run(["osascript", "-e", osa], capture_output=True, text=True, timeout=15)
        if r.returncode == 0 and r.stdout.strip():
            return r.stdout.strip()
        r2 = subprocess.run(["lsappinfo", "info", "-only", "name", "-pid", str(pid)], capture_output=True, text=True, timeout=15)
        for line in r2.stdout.splitlines():
            if "=" in line:
                return line.split("=", 1)[1].strip().strip('"')
    return ""


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--app", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--project", default=None)
    a = ap.parse_args()
    out = os.path.abspath(a.out)
    os.makedirs(out, exist_ok=True)
    token = secrets.token_hex(32)
    env = dict(os.environ, FILMCRAFT_CONTROL_TOKEN=token)
    argv = [os.path.abspath(a.app), "--control", str(PORT)] + ([os.path.abspath(a.project)] if a.project else [])
    proc = subprocess.Popen(argv, env=env, stdout=open(os.path.join(out, "editor_stdout.txt"), "wb"), stderr=subprocess.STDOUT)
    res, ok, ctl = {"程序": a.app}, True, None
    try:
        t0 = time.perf_counter()
        while ctl is None and time.perf_counter() - t0 < 180 and proc.poll() is None:
            try:
                ctl = Control(token)
            except OSError:
                time.sleep(1)
        if ctl is None:
            raise RuntimeError("控制通道没起来，见 editor_stdout.txt")
        res["起来用时（秒）"] = round(time.perf_counter() - t0, 1)
        time.sleep(3)
        shots = {}
        for name, steps in (("home", [("ui.set", {"mode": "import"})]),
                            ("edit", [("ui.set", {"mode": "edit"})]),
                            ("about", [("engine.execute", {"command": "app.about", "params": {}})])):
            for method, params in steps:
                ctl.call(method, **params)
            time.sleep(2)
            path = os.path.join(out, f"editor_{name}.png")
            r = ctl.call("ui.screenshot", path=path)
            shots[name] = bool(r.get("ok")) and os.path.exists(path)
            if name == "about":
                res["整个屏幕"] = screen(os.path.join(out, "editor_screen.png"))
        res["截图"] = shots
        res["窗口标题"] = window_title(proc.pid)
        menu = json.dumps((ctl.call("ui.menu.list").get("result")), ensure_ascii=False)
        with open(os.path.join(out, "editor_menu.json"), "w", encoding="utf-8") as f:
            f.write(menu)
        res["菜单"] = {
            "有 About mediarcut": ("About mediarcut" in menu) or ("关于 mediarcut" in menu),
            "还有 FilmCraft 字样": any(x in menu for x in ("About FilmCraft", "关于 FilmCraft", "Quit FilmCraft", "退出 FilmCraft")),
            "还有外部推广链接": any(x in menu for x in ("help.discord", "help.website", "help.appPage", "help.filmcraftGithub", "help.filmcraftIssues")),
            "还有检查更新": "app.checkForUpdates" in menu,
        }
        ok &= all(shots.values()) and res["窗口标题"].lower().startswith("mediarcut") and res["菜单"]["有 About mediarcut"] \
            and not res["菜单"]["还有 FilmCraft 字样"] and not res["菜单"]["还有外部推广链接"] and not res["菜单"]["还有检查更新"]
    except Exception as e:  # noqa: BLE001  任何一步失败都截屏留证、照常收尾
        res["出错"] = f"{type(e).__name__}: {e}"[:1500]
        res["出错时"] = screen(os.path.join(out, "editor_error.png"))
        ok = False
    finally:
        if proc.poll() is None:
            try:
                Control(token).call("app.quit")
                proc.wait(timeout=60)
            except Exception:  # noqa: BLE001  关不掉就强关
                proc.kill()
    res["通过"] = bool(ok)
    with open(os.path.join(out, "editor_shots.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump(res, f, ensure_ascii=False, indent=1)
    print(json.dumps(res, ensure_ascii=False, indent=1))
    if not ok:
        sys.exit("没通过，细节在 " + out)


if __name__ == "__main__":
    main()
