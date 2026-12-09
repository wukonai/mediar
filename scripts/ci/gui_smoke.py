"""GitHub Actions Windows 虚拟机上的桌面版检查：能不能启动、控制通道能不能用、截图，以及播放 10 秒丢多少帧。

先跑 scripts/ci/smoke.py（要用它存的 work/ci/ci_min.fcproj）。控制通道令牌每次随机生成，只放在子进程的环境变量里。
用法：python -X utf8 -I scripts/ci/gui_smoke.py
产出：work/ci/gui/（截图、gui_result.json、桌面版的标准输出）
"""
import json
import os
import secrets
import socket
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from fcmcp import CLI  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
EXE = os.path.join(os.path.dirname(CLI), "filmcraft.exe")
OUT = os.path.join(ROOT, "work", "ci", "gui").replace("\\", "/")
PROJECT = os.path.join(ROOT, "work", "ci", "ci_min.fcproj").replace("\\", "/")
PORT = 9876


class Control:
    def __init__(self, token):
        self.token, self.n, self.log = token, 0, []
        self.s = socket.create_connection(("127.0.0.1", PORT), timeout=120)
        self.f = self.s.makefile("rw", encoding="utf-8", newline="\n")

    def call(self, method, **params):
        self.n += 1
        t = time.perf_counter()
        self.f.write(json.dumps({"id": self.n, "token": self.token, "method": method, "params": params}, ensure_ascii=False) + "\n")
        self.f.flush()
        r = json.loads(self.f.readline())
        self.log.append({"method": method, "params": params, "seconds": round(time.perf_counter() - t, 2),
                         "ok": r.get("ok"), "reply": json.dumps(r.get("result") if r.get("ok") else r.get("error"), ensure_ascii=False)[:1500]})
        print(method, json.dumps(params, ensure_ascii=False)[:100], "→", "ok" if r.get("ok") else "出错", json.dumps(r, ensure_ascii=False)[:200])
        return r

    def ex(self, command, **params):
        return self.call("engine.execute", command=command, params=params)


def playback_state(c):
    r = c.call("ui.inspect")
    res = r.get("result") or {}
    return {"fps": res.get("fps"), "playback": res.get("playback")}


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    os.makedirs(OUT, exist_ok=True)
    result = {"exe": EXE}
    token = secrets.token_hex(32)
    env = dict(os.environ, FILMCRAFT_CONTROL_TOKEN=token)
    out = open(os.path.join(OUT, "filmcraft_stdout.txt"), "wb")
    t0 = time.perf_counter()
    proc = subprocess.Popen([EXE, "--control", str(PORT)], env=env, cwd=ROOT, stdout=out, stderr=subprocess.STDOUT)

    c = None
    while time.perf_counter() - t0 < 120:
        if proc.poll() is not None:
            break
        try:
            c = Control(token)
            break
        except OSError:
            time.sleep(1)
    result["启动到控制通道可用（秒）"] = round(time.perf_counter() - t0, 1)
    if c is None:
        result["启动"] = f"失败：进程退出码 {proc.poll()}" if proc.poll() is not None else "失败：120 秒内控制通道没起来"
        proc.kill()
        json.dump(result, open(os.path.join(OUT, "gui_result.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        sys.exit(result["启动"])
    result["启动"] = "成功"

    try:
        time.sleep(5)  # 给窗口时间画出来
        result["刚启动"] = playback_state(c)
        c.call("ui.screenshot", path=f"{OUT}/window_start.png")
        c.call("ui.playback", action="stop")    # 启动时默认打开 Demo 工程并自动播放
        r = c.ex("file.open", path=PROJECT)
        result["打开工程"] = r.get("result") if r.get("ok") else r.get("error")
        time.sleep(2)

        c.ex("playhead.set", seconds=9)
        time.sleep(3)
        c.call("ui.screenshot", path=f"{OUT}/program_9s_paused.png", panel="Program")
        c.call("ui.screenshot", path=f"{OUT}/window_project.png")
        result["播放前"] = playback_state(c)

        # 从 0 秒开始播 10 秒。ui.playback 的开始动作名没在文档里核实过，按顺序试，记下哪个管用
        c.ex("playhead.set", seconds=0)
        started = None
        for action in ("play", "start", "toggle"):
            if c.call("ui.playback", action=action).get("ok"):
                started = action
                break
        if started is None:
            c.call("ui.focus")
            if c.call("ui.key", key="Space").get("ok"):
                started = "ui.key Space"
        result["开始播放的方式"] = started
        time.sleep(5)
        c.call("ui.screenshot", path=f"{OUT}/program_playing_5s.png", panel="Program")
        time.sleep(5)
        result["播放 10 秒后"] = playback_state(c)
        c.call("ui.playback", action="stop")
        result["停止后"] = playback_state(c)
    finally:
        result["控制通道调用"] = c.log
        try:
            c.call("app.quit")
        except Exception as e:  # noqa: BLE001
            result["退出"] = f"app.quit 出错：{e}"
        try:
            proc.wait(timeout=30)
            result["退出码"] = proc.returncode
        except subprocess.TimeoutExpired:
            proc.kill()
            result["退出码"] = "30 秒没退出，已强制结束"
        out.close()
        with open(os.path.join(OUT, "gui_result.json"), "w", encoding="utf-8", newline="\n") as f:
            json.dump(result, f, ensure_ascii=False, indent=1)
    print(json.dumps({k: v for k, v in result.items() if k != "控制通道调用"}, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
