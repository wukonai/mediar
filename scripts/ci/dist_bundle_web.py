"""可分发的接入包（make_bundle.py --dist，开发文档 J-2）在 dsh 网页界面里的验收：

1. 这台机器没装 mediar 运行时（MEDIAR_HOME 是空的，PATH 里也没有 mediar）：dsh 照样起得来，右栏「mediar 剪辑」写
   「需要安装 mediar 运行时」。
2. 装了运行时（fake_runtime.py 摆出 core 副本 + current.json）：模型调一次 mediar_status，运行时里的 mediar-mcp 把状态写进
   这台机器的 MEDIAR_HOME/logs/state.json；右栏读的是 dsh 在这台机器上算出来、经同步配置给到网页端的同一个文件
   （页面请求的 /api/file 路径核对），画出状态（连着编辑器窗口：可分发版默认 --launch auto）。

接入包生成以后挪到另一个目录再装，生成的目录删掉。模型是脚本化的模拟模型（mock_llm.py）：没装运行时答一句话；装了运行时
调一次免费的 mediar_status（卡片上有打开右栏的按钮）。Hub 不用真在跑（--hub 只写进配置）。

用法：python -X utf8 -I scripts/ci/dist_bundle_web.py --urjarvis-cmd "node <贾维斯>/apps/cli/lib/bin.js" --out <目录> [--node node] [--port 18120]
"""
import argparse
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time

CI = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(CI))
sys.path.insert(0, CI)
sys.path.insert(0, os.path.join(ROOT, "integrations", "urjarvis"))
import fake_runtime  # noqa: E402
import make_bundle  # noqa: E402
from jarvis_account_e2e import mock_patch  # noqa: E402
from mock_llm import MockLLM  # noqa: E402

PROFILE = "mediar-dist-web"
ANSWER = "看过了，mediar 这边"


def play(body, rounds, results):
    tools = [t.get("name", "") for t in body.get("tools") or []]
    if rounds == 0 and any(t.endswith("__mediar_status") for t in tools):
        return ("tool", "mediar_status", {})
    return ("text", ANSWER + ("准备好了" if rounds else "还没有工具"))


def run(cmd, env, cwd, log, timeout):
    p = subprocess.run(cmd, env=env, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
    with open(log, "w", encoding="utf-8", newline="\n") as f:
        f.write(f"$ {' '.join(cmd)}\n退出码 {p.returncode}\n--- stdout\n{p.stdout}\n--- stderr\n{p.stderr}\n")
    return p


def case(name, dsh, node, out, bundle_dir, base_env, port, runtime):
    d = os.path.join(out, name)
    os.makedirs(d)
    ws = tempfile.mkdtemp(prefix="mediar-dist-ws-")
    mediar_home = os.path.join(d, "mediar-home")
    os.makedirs(mediar_home)
    env = dict(base_env, DSH_HOME=os.path.join(d, "dsh-home"), MEDIAR_HOME=mediar_home, NO_UPDATE_NOTIFIER="1",
               DSH_PERMISSION_MODE="danger-full-access", MOCK_LLM_KEY="mock-key", MEDIAR_NO_BROWSER="1")
    info = {}
    if runtime:
        info["运行时"] = fake_runtime.install(mediar_home)
    ok = run([*dsh, "--profile", PROFILE, "--from-default-profile", "web", "--dump-config"], env, ws, os.path.join(d, "1_init.txt"), 300).returncode == 0
    ok &= run([*dsh, "plugin", "--profile", PROFILE, "add", bundle_dir], env, ws, os.path.join(d, "2_plugin_add.txt"), 600).returncode == 0
    info["装上"] = ok
    llm = MockLLM(play, os.path.join(d, "requests.jsonl")).__enter__()
    with open(os.path.join(d, "dsh-home", "profiles", PROFILE, "cordis.patch.yml"), "w", encoding="utf-8", newline="\n") as f:
        f.write(mock_patch(llm.port))
    log = open(os.path.join(d, "3_web.txt"), "w", encoding="utf-8")
    srv = subprocess.Popen([*dsh, "--profile", PROFILE, "--no-open", "--port", str(port)], env=env, cwd=ws, stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
    url, t0, lines = None, time.time(), []
    try:
        while time.time() - t0 < 120 and not url:
            line = srv.stdout.readline()
            if not line:
                break
            lines.append(line)
            log.write(line)
            if "http://" in line and "token=" in line:
                url = line[line.index("http://"):].split()[0]
        info["网页起来了"] = bool(url)
        if url:
            cp = subprocess.run([node, os.path.join(CI, "dist_panel_drive.cjs"), url, os.path.join(ws, "project"), "看看 mediar 能不能用", ANSWER,
                                 os.path.join(d, "panel.png")], capture_output=True, text=True, encoding="utf-8", timeout=300)
            info["右栏"] = json.loads(cp.stdout) if cp.stdout.strip() else {"error": cp.stderr[-600:]}
    finally:
        srv.terminate()
        try:
            rest = srv.communicate(timeout=20)[0] or ""
        except subprocess.TimeoutExpired:
            srv.kill()
            rest = srv.communicate()[0] or ""
        log.write(rest)
        log.close()
        llm.__exit__(None, None, None)
        shutil.rmtree(ws, ignore_errors=True)
    info["mediar-mcp 起不来的报错"] = [x.strip()[:300] for x in (lines + rest.splitlines()) if "mediar" in x and ("fail" in x.lower() or "ENOENT" in x)][:3]
    return info, mediar_home


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--urjarvis-cmd", default="dsh")
    ap.add_argument("--node", default="node", help="跑 Playwright 的 node")
    ap.add_argument("--out", required=True)
    ap.add_argument("--port", type=int, default=18120)
    a = ap.parse_args()
    dsh = shlex.split(a.urjarvis_cmd)
    dsh = [os.path.abspath(x) if (os.sep in x or "/" in x) and os.path.exists(x) else x for x in dsh]
    out = os.path.abspath(a.out)
    shutil.rmtree(out, ignore_errors=True)
    os.makedirs(out)
    built = make_bundle.build(os.path.join(out, "build", "urjarvis-mediar"), hub="https://hub.example.invalid", dist=True)
    bundle_dir = os.path.join(out, "elsewhere", "urjarvis-mediar")
    shutil.copytree(built["out"], bundle_dir)
    shutil.rmtree(os.path.join(out, "build"))
    base_env = {k: v for k, v in os.environ.items() if not k.startswith(("MEDIAR_", "JARVIS_")) and k != "FILMCRAFT_CLI"}
    base_env["PATH"] = os.pathsep.join(x for x in base_env.get("PATH", "").split(os.pathsep) if not os.path.abspath(x or ".").startswith(ROOT))

    res = {}
    res["没装运行时"], _ = case("no-runtime", dsh, a.node, out, bundle_dir, base_env, a.port, runtime=False)
    res["装了运行时"], home2 = case("with-runtime", dsh, a.node, out, bundle_dir, base_env, a.port + 1, runtime=True)
    p1, p2 = res["没装运行时"].get("右栏") or {}, res["装了运行时"].get("右栏") or {}
    state2 = os.path.join(home2, "logs", "state.json").replace("\\", "/")
    try:
        written = json.load(open(state2, encoding="utf-8"))
    except (OSError, ValueError):
        written = {}
    res["装了运行时"]["mediar 写的状态"] = written
    checks = {
        "没装运行时：接入包装得上、dsh 网页起得来": res["没装运行时"].get("装上") and res["没装运行时"].get("网页起来了"),
        "没装运行时：右栏写「需要安装 mediar 运行时」": p1.get("panel") == "no-runtime" and "需要安装 mediar 运行时" in p1.get("text", ""),
        "装了运行时：接入包装得上、dsh 网页起得来": res["装了运行时"].get("装上") and res["装了运行时"].get("网页起来了"),
        "装了运行时：右栏读的是这台机器的 MEDIAR_HOME/logs/state.json": state2 in p2.get("fileReads", []),
        "装了运行时：运行时里的 mediar 调完 mediar_status 把状态写在这台机器的 MEDIAR_HOME/logs": (written.get("last") or {}).get("tool") == "mediar_status",
        "装了运行时：右栏画出 mediar 写的状态、对话里有 mediar 卡片": p2.get("panel") == "state" and "连着编辑器窗口" in p2.get("text", "")
                                                       and "mediar_status" in (p2.get("cards") or []),
    }
    res["核对"] = checks
    with open(os.path.join(out, "dist_bundle_web.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump(res, f, ensure_ascii=False, indent=1)
    for k, v in checks.items():
        print(f"[{'PASS' if v else 'FAIL'}] {k}")
    if not all(checks.values()):
        sys.exit("没通过，细节在 " + os.path.join(out, "dist_bundle_web.json"))
    print("全部通过")


if __name__ == "__main__":
    main()
