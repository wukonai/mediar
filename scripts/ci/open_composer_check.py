"""在容器里（不用 Windows、不用 FilmCraft）测「一个窗口」演示里打开输入框那一段：起公开版 dsh web（和 agent_panel_demo.py
同一个 profile 配置：模拟模型、页内目录选择框），用 Node 版 Playwright（open_composer_check.cjs，容器里没有 Python 版）开一个
和 Agent 面板一样窄的页面，照 agent_panel_demo.open_composer 的步骤过掉第一次打开的弹窗、连上工作区，再往输入框里打一句话。

用法：python3 -X utf8 -I scripts/ci/open_composer_check.py --urjarvis-cmd "node <贾维斯>/apps/cli/lib/bin.js" --out <目录> [--width 420]
"""
import argparse
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time

CI = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, CI)
from agent_panel_demo import PROFILE, PROMPT  # noqa: E402
from urjarvis_e2e import run  # noqa: E402

PATCH = """- id: llm-pi-ai
  config:
    providers:
      mock:
        displayName: Mock
        api: anthropic-messages
        baseURL: http://127.0.0.1:9
        apiKeyEnv: MOCK_LLM_KEY
        models:
          - id: mock-editor
            name: Mock Editor
            contextWindow: 200000
            maxTokens: 8192
- id: agent-default-model
  config:
    provider: mock
    model: mock-editor
- id: directory-picker
  disabled: true
- insert:
    - id: directory-picker-browse
      name: '@deepseek-ai/dsh-host-directory-picker-browse'
    - id: ui-directory-picker-browse
      name: '@deepseek-ai/dsh-client-ui-directory-picker-browse'
"""


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--urjarvis-cmd", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--width", type=int, default=420)
    ap.add_argument("--port", type=int, default=18093)
    a = ap.parse_args()
    out = os.path.abspath(a.out)
    shutil.rmtree(out, ignore_errors=True)
    os.makedirs(out)
    ws = tempfile.mkdtemp(prefix="mediar-composer-ws-")
    home = os.path.join(out, "dsh-home")
    env = dict(os.environ, DSH_HOME=home, MOCK_LLM_KEY="mock-key", NO_UPDATE_NOTIFIER="1", DSH_PERMISSION_MODE="danger-full-access")
    dsh = [os.path.abspath(t) if os.path.exists(t) else t for t in shlex.split(a.urjarvis_cmd)]
    p = run(dsh + ["--profile", PROFILE, "--from-default-profile", "web", "--dump-config"], env, ws, os.path.join(out, "1_init.txt"), 300)
    if p.returncode:
        sys.exit("dsh profile 建不起来，见 1_init.txt")
    with open(os.path.join(home, "profiles", PROFILE, "cordis.patch.yml"), "w", encoding="utf-8", newline="\n") as f:
        f.write(PATCH)
    srv = subprocess.Popen(dsh + ["--profile", PROFILE, "--no-open", "--port", str(a.port)], env=env, cwd=ws,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
    url, log = None, open(os.path.join(out, "2_web_server.txt"), "w", encoding="utf-8")

    def pump():
        nonlocal url
        for line in srv.stdout:
            log.write(line)
            log.flush()
            if url is None and "http://" in line and "token=" in line:
                url = line[line.index("http://"):].split()[0]
    threading.Thread(target=pump, daemon=True).start()
    res = {"宽": a.width}
    try:
        t0 = time.perf_counter()
        while url is None and time.perf_counter() - t0 < 180 and srv.poll() is None:
            time.sleep(0.5)
        if url is None:
            raise RuntimeError("dsh web 没起来，见 2_web_server.txt")
        r = subprocess.run(["node", os.path.join(CI, "open_composer_check.cjs"), url, out, str(a.width), ws, PROMPT],
                           capture_output=True, text=True, encoding="utf-8", timeout=600)
        res |= json.loads(r.stdout.strip().splitlines()[-1]) if r.stdout.strip() else {"出错": r.stderr[-1500:], "通过": False}
    except Exception as err:  # noqa: BLE001  报出来，结果照样写
        res["出错"] = f"{type(err).__name__}: {err}"[:1500]
        res["通过"] = False
    finally:
        srv.terminate()
        try:
            srv.wait(timeout=20)
        except subprocess.TimeoutExpired:
            srv.kill()
    print(json.dumps(res, ensure_ascii=False, indent=1))
    with open(os.path.join(out, "open_composer_check.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump(res, f, ensure_ascii=False, indent=1)
    sys.exit(0 if res["通过"] else 1)


if __name__ == "__main__":
    main()
