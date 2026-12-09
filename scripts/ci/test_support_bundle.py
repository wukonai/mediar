"""`mediar logs`、`mediar support-bundle`（开发文档 C-7）：给客服的排查包里有该有的，没有不该有的。

临时 HOME 里摆一个用过的 MEDIAR_HOME：auth/ 里有会话令牌，记录目录里 600 次工具调用（有一条报错里漏了令牌、一条带 Bearer、
一条带一次性免登录链接、参数里有家目录下的路径），state.json 里有字幕文字，account.json 里有等确认的验证码，
旁边还有截的帧、视频、工程和写着 key 的 providers.json；另一个记录目录里有桌面版日志。跑真的 scripts/mediar.py，核对：

1. zip 里有 README.txt、doctor.json、versions.json、runtime.json、两个记录目录的记录；工具调用只留最后 500 次。
2. 没有 auth/ 下的任何东西、没有 providers.json、没有图片 / 视频 / 工程。
3. 每个文件里都找不到令牌原文、Bearer 后面的串、一次性链接的码、家目录的绝对路径（换成 ~）、密码。
4. state.json 只留元素个数不留文字；account.json 去掉等确认的验证码；doctor.json 有账号名、没有令牌。
5. mediar logs：最后 N 次、只看出错的、--json、没有记录时说没有；打出来的也换掉令牌和家目录。

用法：python3 -X utf8 -I scripts/ci/test_support_bundle.py
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TOKEN = "mst_7f3a9c1e5b2d8f4a6c0e9b1d3f5a7c9e"
PASSWORD = "Hunter2-Secret!"


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    checks = []

    def check(label, ok, detail=""):
        checks.append((label, bool(ok)))
        print(f"[{'PASS' if ok else 'FAIL'}] {label}" + (f"：{detail}" if detail and not ok else ""))

    tmp = Path(tempfile.mkdtemp(prefix="mediar_sb_")).resolve()
    home = tmp / "home"
    mh = home / ".mediar"
    logs, other = mh / "logs", tmp / "proj-logs"
    for d in (mh / "auth", logs / "frames", other):
        d.mkdir(parents=True)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("MEDIAR_", "FILMCRAFT_"))}
    env.update(HOME=str(home), USERPROFILE=str(home), MEDIAR_HOME=str(mh), PYTHONIOENCODING="utf-8")

    def mediar(*args):
        p = subprocess.run([sys.executable, "-X", "utf8", "-I", str(ROOT / "scripts" / "mediar.py"), *args], env=env, cwd=str(tmp),
                           capture_output=True, text=True, encoding="utf-8", timeout=300)
        return p.returncode, p.stdout + p.stderr

    try:
        (mh / "auth" / "session.json").write_text(json.dumps({"hub": "http://127.0.0.1:9", "token": TOKEN, "user": "carol", "mode": "mcp"}), encoding="utf-8")
        (mh / "auth" / "lease.json").write_text('{"lease": "x"}', encoding="utf-8")
        video = home / "Videos" / "黄仁勋.mp4"
        rows = []
        for i in range(600):
            r = {"at": f"2026-12-02T10:{i // 60:02d}:{i % 60:02d}+0800", "tool": "set_text", "args": {"element": f"V7#{i}", "text": "改一句"},
                 "ok": True, "seconds": 0.1}
            if i == 590:
                r = {**r, "tool": "create_cover", "ok": False, "error": f"SkillError: Hub 回 401，令牌 {TOKEN} 失效"}
            if i == 591:
                r = {**r, "tool": "mediar_account", "args": {"action": "account_center"}, "error": "Authorization: Bearer abcDEF1234567890xyz"}
            if i == 592:
                r = {**r, "tool": "mediar_account", "args": {"link": "http://127.0.0.1:9/account#wl=ZXCVBNM1234567"}}
            if i == 593:
                r = {**r, "tool": "create_video", "args": {"footage": str(video), "password": PASSWORD}}
            if i == 599:
                r = {**r, "tool": "export_video", "ok": False, "error": "SkillError: 导出失败：磁盘满了"}
            rows.append(json.dumps(r, ensure_ascii=False))
        (logs / "mediar_tool_calls.jsonl").write_text("\n".join(rows) + "\n", encoding="utf-8")
        (logs / "state.json").write_text(json.dumps({"project": str(home / "工程" / "a.fcproj"), "duration_s": 50.5,
                                                     "elements": [{"id": "V7#14", "text": "牌桌上坐着董事会"}] * 3}, ensure_ascii=False), encoding="utf-8")
        (logs / "account.json").write_text(json.dumps({"user": "carol", "entitled": False, "pending": {"user_code": "ABCD-EFGH"}}), encoding="utf-8")
        (logs / "frames" / "after.png").write_bytes(b"\x89PNG fake")
        (logs / "out.mp4").write_bytes(b"fake mp4")
        (logs / "a.fcproj").write_text("{}", encoding="utf-8")
        (logs / "providers.json").write_text('{"api_key": "sk-abcdefghijklmnopqrstuvwxyz"}', encoding="utf-8")
        (mh / "providers.json").write_text('{"api_key": "sk-abcdefghijklmnopqrstuvwxyz"}', encoding="utf-8")
        (other / "filmcraft_app.log").write_text("".join(f"line {i}\n" for i in range(3000)) + f"opened {home}/工程/a.fcproj\n", encoding="utf-8")

        out = tmp / "out" / "sb.zip"
        code, text = mediar("support-bundle", "--out", str(out), "--log-dir", str(logs), "--log-dir", str(other))
        check("support-bundle：生成 zip、说了里面没有凭据和素材", code == 0 and out.is_file() and "没有登录凭据" in text, text)
        z = zipfile.ZipFile(out)
        names = [n.removeprefix("mediar-support/") for n in z.namelist()]
        body = {n: z.read("mediar-support/" + n).decode("utf-8") for n in names}
        want = {"README.txt", "doctor.json", "versions.json", "runtime.json", "logs/1/mediar_tool_calls.jsonl", "logs/1/state.json",
                "logs/1/account.json", "logs/2/filmcraft_app.log"}
        check("有 README、体检、版本、运行时、两个记录目录的记录", want <= set(names), names)
        check("没有 auth/、providers.json、图片、视频、工程", not [n for n in names if "auth" in n.split("/") or "providers" in n
                                                         or n.endswith((".png", ".mp4", ".fcproj", "lease.json", "session.json"))], names)
        calls = body.get("logs/1/mediar_tool_calls.jsonl", "").splitlines()
        check("工具调用只留最后 500 次", len(calls) == 500 and "磁盘满了" in calls[-1], len(calls))
        app_log = body.get("logs/2/filmcraft_app.log", "").splitlines()
        check("桌面版日志只留最后一段", 0 < len(app_log) <= 2000 and app_log[-1].startswith("opened"), len(app_log))
        allt = "\n".join(body.values())
        leaks = [s for s in (TOKEN, "abcDEF1234567890xyz", "ZXCVBNM1234567", PASSWORD, str(home), str(home).replace("\\", "/"),
                             json.dumps(str(home))[1:-1], "sk-abcdefghijklmnop", "ABCD-EFGH", "牌桌上坐着董事会") if s in allt]
        check("令牌、Bearer、一次性链接的码、密码、家目录、key、验证码、字幕文字都不在包里", not leaks, leaks)
        check("家目录写成 ~：参数里的视频路径还看得出是哪个文件", "~/Videos/黄仁勋.mp4" in allt.replace("\\\\", "/").replace("\\", "/"),
              [l for l in calls if "create_video" in l][:1])
        check("报错里漏的令牌换成「<已去掉>」，报错本身还在", any("<已去掉>" in l and "失效" in l for l in calls))
        st = json.loads(body.get("logs/1/state.json", "{}"))
        check("state.json：留工程和时长，元素只留个数", st.get("duration_s") == 50.5 and "3 个" in str(st.get("elements")), st)
        acc = json.loads(body.get("logs/1/account.json", "{}"))
        check("account.json：去掉等确认的验证码", acc.get("user") == "carol" and "pending" not in acc, acc)
        doc = json.loads(body.get("doctor.json", "{}"))
        check("doctor.json：有运行时体检和账号名", "runtime" in doc and doc.get("auth", {}).get("user") == "carol", list(doc))
        ver = json.loads(body.get("versions.json", "{}"))
        check("versions.json：mediar、Python、系统版本", ver.get("mediar") and ver.get("python") and ver.get("platform"), ver)

        code, text = mediar("logs", "--tail", "3", "--log-dir", str(logs))
        lines = [l for l in text.splitlines() if l.startswith("  ")]
        check("mediar logs --tail 3：最后 3 次，出错的带报错", code == 0 and len(lines) == 3 and "export_video" in lines[-1] and "磁盘满了" in lines[-1], text)
        code, text = mediar("logs", "--errors", "--log-dir", str(logs))
        lines = [l for l in text.splitlines() if l.startswith("  ")]
        check("mediar logs --errors：只看出错的", code == 0 and len(lines) == 2 and all("✗" in l for l in lines), text)
        check("mediar logs 打出来的也换掉令牌、家目录（会被贴给客服）", TOKEN not in text and str(home) not in text and "<已去掉>" in text, text)
        code, text = mediar("logs", "--json", "--tail", "2", "--log-dir", str(logs))
        check("mediar logs --json", code == 0 and [r["tool"] for r in json.loads(text)] == ["set_text", "export_video"], text[:300])
        code, text = mediar("logs", "--log-dir", str(tmp / "nothing"))
        check("没有记录：说还没有", code == 0 and "还没有" in text, text)
        code, text = mediar("logs")
        check("不给 --log-dir：看 MEDIAR_HOME/logs", code == 0 and "最近 20 次" in text, text[:200])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    failed = [l for l, ok in checks if not ok]
    print("全部通过" if not failed else f"有 {len(failed)} 项没过")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
