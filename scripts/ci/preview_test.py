"""实时预览测试：桌面版打开真实的 SEG_01 A 路工程，经控制通道量「人一边看一边改」的几个数（验证报告第 9 节的 Mac 补测清单）。

  1. 播放：从 0 秒、26 秒（高斯模糊 + 宫格，最重的一段）各播 10 秒，读显示帧数和丢帧数
  2. 拖播放头：跳到 6 个时刻，从发出 playhead.set 到 Program 监视器截图返回的往返时间
  3. 改字：agent 经控制通道改一条字幕，到 Program 截图返回的往返时间；再撤销
  4. 界面帧率（ui.inspect 的 fps）、显卡和渲染后端（看 FilmCraft 日志）

用法：python -X utf8 -I scripts/ci/preview_test.py --app <桌面版可执行文件> --project <工程> --out <目录> [--export <成片.mp4>]
"""
import argparse
import json
import os
import secrets
import socket
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from gui_smoke import PORT, Control  # noqa: E402


def wait_port(proc, token, limit=120):
    t0 = time.perf_counter()
    while time.perf_counter() - t0 < limit:
        if proc.poll() is not None:
            return None, round(time.perf_counter() - t0, 1)
        try:
            return Control(token), round(time.perf_counter() - t0, 1)
        except OSError:
            time.sleep(1)
    return None, round(time.perf_counter() - t0, 1)


def state(c):
    r = c.call("ui.inspect").get("result") or {}
    pb = r.get("playback") or {}
    return {"ui_fps": r.get("fps"), "dropped": pb.get("dropped"), "shown": pb.get("shown"), "playing": pb.get("playing")}


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--app", required=True)
    ap.add_argument("--project", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--export", default=None, help="测完以后在桌面版里导出 1080p MP4 到这个路径，计时")
    a = ap.parse_args()
    out = os.path.abspath(a.out).replace("\\", "/")
    os.makedirs(out, exist_ok=True)
    project = os.path.abspath(a.project).replace("\\", "/")
    token = secrets.token_hex(32)
    log = open(os.path.join(out, "app_stdout.txt"), "wb")
    proc = subprocess.Popen([a.app, "--control", str(PORT)], env=dict(os.environ, FILMCRAFT_CONTROL_TOKEN=token), stdout=log, stderr=subprocess.STDOUT)
    c, secs = wait_port(proc, token)
    res = {"app": a.app, "启动到控制通道可用（秒）": secs}
    if c is None:
        res["启动"] = f"失败（退出码 {proc.poll()}）"
        proc.kill()
        json.dump(res, open(os.path.join(out, "preview_result.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        sys.exit(res["启动"])
    try:
        time.sleep(5)
        c.call("ui.playback", action="stop")
        r = c.ex("file.open", path=project)
        res["打开工程"] = r.get("result") if r.get("ok") else r.get("error")
        time.sleep(3)
        res["空闲"] = state(c)

        plays = []
        for start in (0.0, 26.0):
            c.ex("playhead.set", seconds=start)
            time.sleep(2)
            s0 = state(c)
            t = time.perf_counter()
            c.call("ui.playback", action="play")
            time.sleep(5)
            c.call("ui.screenshot", path=f"{out}/playing_from_{start:g}s.png", panel="Program")
            time.sleep(5)
            s1 = state(c)
            wall = time.perf_counter() - t
            stop = c.call("ui.playback", action="stop").get("result") or {}
            shown = (s1["shown"] or 0) - (s0["shown"] or 0)
            dropped = (s1["dropped"] or 0) - (s0["dropped"] or 0)
            plays.append({"从（秒）": start, "播了（秒）": round(wall, 1), "停下时播放头（秒）": round((stop.get("playhead") or 0) / 254_016_000_000, 2),
                          "显示帧": shown, "丢帧": dropped, "显示帧率": round(shown / wall, 1), "播放中界面帧率": s1["ui_fps"],
                          "计数器（前/后）": [s0, s1]})
        res["播放"] = plays

        scrub = []
        for s in (3.0, 9.9, 15.8, 26.0, 34.0, 46.0):
            t = time.perf_counter()
            c.ex("playhead.set", seconds=s)
            c.call("ui.screenshot", path=f"{out}/scrub_{s:g}s.png", panel="Program")
            scrub.append({"秒": s, "往返（秒）": round(time.perf_counter() - t, 2)})
        res["拖播放头"] = scrub

        # 改字：第 14 条字幕「牌桌上坐着董事会」，停在 21.5 秒
        seq = c.ex("sequence.inspect").get("result") or {}
        subs = sorted(seq.get("video", [{}] * 7)[6].get("items", []), key=lambda x: x["startFrame"])
        if len(subs) >= 14:
            clip = subs[13]["clip"]
            c.ex("playhead.set", seconds=21.5)
            c.call("ui.screenshot", path=f"{out}/edit_before.png", panel="Program")
            t = time.perf_counter()
            c.ex("graphics.setText", clip=clip, layer=0, text="牌桌上坐着董事会和华尔街")
            c.call("ui.screenshot", path=f"{out}/edit_after.png", panel="Program")
            res["改字到看见（秒）"] = round(time.perf_counter() - t, 2)
            c.ex("edit.undo")
            c.call("ui.screenshot", path=f"{out}/edit_undone.png", panel="Program")
        res["结束时"] = state(c)
        c.call("ui.screenshot", path=f"{out}/window.png")

        if a.export:   # 桌面版里导出（这台机器上没有命令行版时，导出也走控制通道）
            c.s.settimeout(3600)
            t = time.perf_counter()
            r = c.ex("file.exportMedia", path=os.path.abspath(a.export).replace("\\", "/"), preset="YouTube 1080p Full HD", wait=True)
            res["导出"] = {"秒": round(time.perf_counter() - t, 1), "ok": r.get("ok"),
                         "结果": r.get("result") if r.get("ok") else r.get("error")}
    finally:
        res["控制通道调用"] = c.log
        try:
            c.call("app.quit")
            proc.wait(timeout=30)
            res["退出码"] = proc.returncode
        except Exception as e:  # noqa: BLE001
            proc.kill()
            res["退出"] = f"强制结束：{e}"
        log.close()
        with open(os.path.join(out, "preview_result.json"), "w", encoding="utf-8", newline="\n") as f:
            json.dump(res, f, ensure_ascii=False, indent=1)
    print(json.dumps({k: v for k, v in res.items() if k != "控制通道调用"}, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
