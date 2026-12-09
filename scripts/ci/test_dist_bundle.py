"""可分发的接入包（make_bundle.py --dist，开发文档 J-2）的离线测试，只要 Node（不要 dsh）：

1. 生成的包里没有本机路径（仓库、生成目录、家目录、Python）；package.json 声明可选的 schemastery 对等依赖，index.js 声明同步配置
   statePath、runtime 两项（还有首次启动引导的 setupRequest、onboarding）；不给 --hub、和 --project 这类开发版选项一起用都拒绝。
2. 把 cordis.patch.yml 里每个 !!js 表达式拿出来用 Node 算（dsh 也是 eval），四种机器：
   没装运行时、MEDIAR_HOME 里装了 core（current.json）、只有 PATH 里有 mediar、current.json 的版本号想跳出目录。
   核对 mediar 命令、--log-dir、MEDIAR_HOME / MEDIAR_HUB、技能目录、网页端的 statePath 和 runtime 都对得上。
3. 开发版接入包照旧：命令是这个 Python、路径指向仓库。

用法：python3 -X utf8 -I scripts/ci/test_dist_bundle.py [--node node]
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "integrations" / "urjarvis"))
import make_bundle  # noqa: E402

HUB = "https://hub.example.invalid"
EVAL_JS = "const exprs = JSON.parse(require('fs').readFileSync(process.argv[2], 'utf8')); process.stdout.write(JSON.stringify(exprs.map(e => eval(e))))"


def expressions(patch_text):
    """cordis.patch.yml 里的 !!js：{键: 表达式}（列表项的键写成「上一个键[序号]」）"""
    out, key, idx = {}, None, {}
    for line in patch_text.splitlines():
        m = re.match(r"^\s*(?:-\s*)?([A-Za-z]+):\s*(.*)$", line)
        item = re.match(r"^\s*-\s+(.*)$", line)
        val = None
        if m and not line.lstrip().startswith("- "):
            key, val = m.group(1), m.group(2)
        elif item:
            idx[key] = idx.get(key, -1) + 1
            val = item.group(1)
            if val.startswith("!!js"):
                out[f"{key}[{idx[key]}]"] = json.loads(val[5:])
            continue
        if val and val.startswith("!!js"):
            out[key] = json.loads(val[5:])
    return out


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--node", default=os.environ.get("NODE", "node"))
    a = ap.parse_args()
    checks = []

    def check(label, ok, detail=""):
        checks.append((label, bool(ok)))
        print(f"[{'PASS' if ok else 'FAIL'}] {label}" + (f"：{detail}" if detail and not ok else ""))

    tmp = Path(tempfile.mkdtemp(prefix="mediar_dist_"))
    try:
        r = make_bundle.build(str(tmp / "build"), hub=HUB, dist=True)
        out = Path(r["out"])
        texts = {str(p.relative_to(out)).replace("\\", "/"): p.read_text(encoding="utf-8") for p in out.rglob("*") if p.is_file()}
        needles = [str(ROOT), str(ROOT).replace("\\", "/"), str(tmp), str(tmp).replace("\\", "/"), os.path.expanduser("~") + os.sep,
                   sys.executable, sys.executable.replace("\\", "/")]
        hits = [f"{n}：{x}" for n, t in texts.items() for x in needles if x in t]
        check("包里没有本机路径（仓库、生成目录、家目录、Python）", not hits, hits)
        want_files = [
            "client.js", "cordis.patch.yml", "icon.svg", "index.js",
            "locale/en.json", "locale/mcp/en.json", "locale/mcp/zh.json",
            "locale/skills/en.json", "locale/skills/zh.json", "locale/zh.json",
            "mcp.js", "package.json", "skills.js",
        ]
        check("包里有 package.json、cordis.patch.yml、index.js、client.js、mcp.js、skills.js、icon.svg 与 locale/*.json",
              sorted(texts) == want_files, sorted(texts))
        pkg = json.loads(texts["package.json"])
        zh_meta = json.loads(texts["locale/zh.json"]).get("meta", {})
        check("package.json 与 locale/zh.json 声明中文展示名、图标与导出",
              pkg.get("icon") == "./icon.svg" and pkg.get("exports", {}).get("./locale/*.json") == "./locale/*.json"
              and pkg.get("exports", {}).get("./mcp/icon") == "./icon.svg"
              and pkg.get("exports", {}).get("./skills/icon") == "./icon.svg"
              and zh_meta.get("title") == "mediar 视频创作智能体")
        want_peers = {
            "@deepseek-ai/dsh-mcp-client": "*",
            "@deepseek-ai/dsh-skill-filesystem": "*",
            "@deepseek-ai/schemastery": "*",
        }
        check("package.json：mcp-client、skill-filesystem 与 schemastery 是可选的对等依赖（用 dsh 自己那份）",
              pkg.get("peerDependencies") == want_peers
              and all(pkg.get("peerDependenciesMeta", {}).get(k, {}).get("optional") is True for k in want_peers))
        js = texts["index.js"]
        check("index.js：statePath、runtime 两项是同步给网页端的（.volatile()），引导用的 setupRequest、onboarding 也是",
              all(re.search(rf"\b{k}: Schema\.[^\n]*\.volatile\(\)", js) or (k == "runtime" and "}).volatile().description(" in js)
                  for k in ("statePath", "runtime", "setupRequest", "onboarding")) and js.count(".volatile()") == 4)
        check("client.js：读同步配置，开发版的状态文件位置留空", "synced('statePath')" in texts["client.js"] and "const STATE = null /*__MEDIAR_STATE__*/" in texts["client.js"])
        for kw, label in (({}, "不给 --hub"), ({"hub": HUB, "project": "x.fcproj"}, "和 --project 一起用"), ({"hub": HUB, "log_dir": "/x"}, "和 --log-dir 一起用")):
            try:
                make_bundle.build(str(tmp / "bad"), dist=True, **kw)
                check(f"{label}时拒绝", False)
            except SystemExit as e:
                check(f"{label}时拒绝", "--dist" in str(e), str(e))

        ex = expressions(texts["cordis.patch.yml"])
        want = {"command", "args[7]", "env", "customSkillDirs[0]", "statePath", "runtime"}
        check("cordis.patch.yml 里的表达式：命令、--log-dir、环境变量、技能目录、statePath、runtime", set(ex) == want, sorted(ex))
        keys = sorted(ex)
        (tmp / "exprs.json").write_text(json.dumps([ex[k] for k in keys]), encoding="utf-8")
        (tmp / "eval.cjs").write_text(EVAL_JS, encoding="utf-8")

        def evaluate(home, path_env):
            env = {k: v for k, v in os.environ.items() if not k.startswith("MEDIAR_")}
            env.update(MEDIAR_HOME=str(home), PATH=path_env)
            p = subprocess.run([a.node, str(tmp / "eval.cjs"), str(tmp / "exprs.json")], capture_output=True, text=True, encoding="utf-8", env=env, timeout=60)
            if p.returncode:
                raise RuntimeError(p.stderr[-600:])
            return dict(zip(keys, json.loads(p.stdout)))

        fwd = lambda p: str(p).replace("\\", "/")  # noqa: E731
        win = os.name == "nt"
        exe = "mediar.cmd" if win else "mediar"
        node_dir = os.path.dirname(shutil.which(a.node) or a.node)
        base_path = os.pathsep.join(x for x in [node_dir, *os.environ.get("PATH", "").split(os.pathsep)]
                                    if x and not os.path.isfile(os.path.join(x, exe)))

        home = (tmp / "home-empty").resolve()
        home.mkdir()
        v = evaluate(home, base_path)
        check("没装运行时：命令退回 PATH 里的 mediar，网页端 runtime.ok=false",
              v["command"] == "mediar" and v["runtime"]["ok"] is False and v["runtime"]["home"] == fwd(home), (v["command"], v["runtime"]))
        check("没装运行时：记录目录和状态文件在 MEDIAR_HOME/logs，环境变量带上 MEDIAR_HOME、MEDIAR_HUB",
              v["args[7]"] == fwd(home) + "/logs" and v["statePath"] == fwd(home) + "/logs/state.json"
              and v["env"] == {"MEDIAR_HOME": fwd(home), "MEDIAR_HUB": HUB}, (v["args[7]"], v["statePath"], v["env"]))

        home = (tmp / "home-rt").resolve()
        core = home / "runtime" / "core" / "0.1.0"
        (core / "bin").mkdir(parents=True)
        (core / "skills").mkdir()
        (core / "bin" / exe).write_text("@echo off\n" if win else "#!/bin/sh\n", encoding="utf-8")
        (home / "runtime" / "core" / "current.json").write_text(json.dumps({"version": "0.1.0"}), encoding="utf-8")
        v = evaluate(home, base_path)
        check("装了 core：命令是 MEDIAR_HOME/runtime/core/0.1.0/bin/mediar，技能目录是它旁边的 skills/",
              v["command"] == fwd(core / "bin" / exe) and v["customSkillDirs[0]"] == fwd(core / "skills"), (v["command"], v["customSkillDirs[0]"]))
        check("装了 core：网页端 runtime = {ok, via: runtime, version}", v["runtime"] == {"ok": True, "via": "runtime", "version": "0.1.0", "home": fwd(home),
                                                                                    "plat": v["runtime"].get("plat")} and v["runtime"]["plat"], v["runtime"])

        (home / "runtime" / "core" / "current.json").write_text(json.dumps({"version": ".."}), encoding="utf-8")
        bindir = (tmp / "elsewhere" / "bin").resolve()
        bindir.mkdir(parents=True)
        (bindir / exe).write_text("@echo off\n" if win else "#!/bin/sh\n", encoding="utf-8")
        v = evaluate(home, os.pathsep.join([str(bindir), base_path]))
        check("current.json 的版本号想跳出目录时不认，改用 PATH 里的 mediar，技能目录跟着它",
              v["command"] == fwd(bindir / exe) and v["runtime"]["via"] == "path" and v["runtime"]["version"] == ""
              and v["customSkillDirs[0]"] == fwd(bindir.parent / "skills"), (v["command"], v["runtime"], v["customSkillDirs[0]"]))

        dev = make_bundle.build(str(tmp / "dev"), python=sys.executable, studio_only=True, log_dir=str(tmp / "logs"))
        dev_patch = (tmp / "dev" / "cordis.patch.yml").read_text(encoding="utf-8")
        check("开发版照旧：命令是这个 Python、路径指向仓库、没有表达式",
              dev["command"] == make_bundle.fwd(sys.executable) and make_bundle.fwd(str(ROOT)) in dev_patch and "!!js" not in dev_patch)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    failed = [l for l, ok in checks if not ok]
    print("全部通过" if not failed else f"有 {len(failed)} 项没过")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
