"""`mediar mcp install --client <名>`（开发文档 C-4）：把 mediar 的 MCP 服务写进 Claude Code、Cursor、Codex、贾维斯（urjarvis）的配置。

临时 HOME 里摆好各家客户端原有的配置（别的键、别的服务、注释、旧版 mediar 那一段），跑真的 `scripts/mediar.py`，核对：

1. 快照：四种客户端写出来的配置各一份，路径换成 <PYTHON> <MEDIAR> <TMP>，和 scripts/ci/expected/mcp_install/ 里的比
   （改了写法以后 --update 重写快照，看 diff 再提交）。Claude Code、Codex 是写进原有文件以后的整份，Cursor 是新建的文件，
   贾维斯是接入包的 cordis.patch.yml。
2. 别人的东西不动：别的键、别的服务、注释原样留着；原文件备份在同一目录、内容和原来一样；再装一次内容一样就不写、不多备份；
   uninstall 只删 mediar（Codex 删完和没装过时一模一样）。
3. 解析不了的不动：坏 JSON、坏 TOML、Codex 里 mediar 是内联表写的，都报错退出 1，文件一个字节没变。
4. --print 只打印不写；--scope project 写项目目录、提醒别提交；--scope local 写 ~/.claude.json 里那个项目的一段（别的设置、
   别的项目不动，卸的时候别处还在用的技能留着）；CLAUDE_CONFIG_DIR、CODEX_HOME 认；`--` 后面的参数、MEDIAR_HUB 写进去。
5. 写进去的那条真能起：拿 Claude Code 配置里的 command / args / env，只带 PATH 和 HOME（像 Codex 那样不传别的环境变量）
   起 MCP 服务，tools/list 里有 mediar 的工具；mediar doctor 列出接过的客户端，路径不在了的标出来。
6. 给了 --urjarvis-cmd 时真装进贾维斯的一个 profile（要 pnpm）：profile 链到 MEDIAR_HOME/integrations/urjarvis/urjarvis-mediar；没装运行时
   提醒「看不到 mediar 的工具」，装了（fake_runtime.py）就不提醒；uninstall 从 profile 里删掉。没给就只测 --print 和
   「没找到贾维斯命令行」。

用法：python3 -X utf8 -I scripts/ci/test_mcp_install.py [--urjarvis-cmd "<贾维斯命令行>"] [--update]
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CI = ROOT / "scripts" / "ci"
EXPECTED = CI / "expected" / "mcp_install"
sys.path.insert(0, str(CI))
import fake_runtime  # noqa: E402

CLAUDE_SEED = {"numStartups": 12, "theme": "dark", "projects": {"/work/a": {"allowedTools": []}},
               "mcpServers": {"github": {"type": "http", "url": "https://example.invalid/mcp"}}}
CODEX_SEED = """# 我的 Codex 配置
model = "o5"
approval_policy = "on-request"

# mediar：mediar mcp install --client codex 写的；删掉用 mediar mcp uninstall --client codex
[mcp_servers.mediar]
command = "/old/python"
args = ["/old/mediar.py", "mcp"]

[mcp_servers.mediar.env]
MEDIAR_HOME = "/old/home"

[mcp_servers.docs]   # 文档检索
command = "npx"
args = ["-y", "docs-mcp"]

[profiles.fast]
model = "o5-mini"
"""
CODEX_WITHOUT_MEDIAR = """# 我的 Codex 配置
model = "o5"
approval_policy = "on-request"

[mcp_servers.docs]   # 文档检索
command = "npx"
args = ["-y", "docs-mcp"]

[profiles.fast]
model = "o5-mini"
"""


def fwd(p):
    return str(p).replace("\\", "/")


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--urjarvis-cmd", default=None, help="真装进贾维斯的 profile（要 pnpm）；不给只测 --print")
    ap.add_argument("--update", action="store_true", help="重写快照")
    a = ap.parse_args()
    checks = []

    def check(label, ok, detail=""):
        checks.append((label, bool(ok)))
        print(f"[{'PASS' if ok else 'FAIL'}] {label}" + (f"：{detail}" if detail and not ok else ""))

    tmp = Path(tempfile.mkdtemp(prefix="mediar_mcpi_")).resolve()   # Windows 的临时目录是 8.3 短名
    home, mh, proj = tmp / "home", tmp / "mediar-home", tmp / "proj"
    for d in (home, proj):
        d.mkdir()
    # PATH 里不留 mediar 命令：贾维斯那条要看「没装运行时」的提醒
    path = os.pathsep.join(d for d in os.environ.get("PATH", "").split(os.pathsep)
                           if d and not any((Path(d) / n).is_file() for n in ("mediar", "mediar.cmd")))
    base = {k: v for k, v in os.environ.items() if not k.startswith((
        "MEDIAR_", "FILMCRAFT_", "CLAUDE_CONFIG_DIR", "CODEX_HOME", "DSH_",
        "WORKBUDDY_CONFIG_DIR", "DUMATE_CONFIG_DIR", "QWENWORK_CONFIG_DIR",
        "DOUBAO_CONFIG_DIR", "KIMI_CODE_HOME", "ANTIGRAVITY_CONFIG_DIR",
    ))}
    base.update(HOME=str(home), USERPROFILE=str(home), MEDIAR_HOME=str(mh), PATH=path, PYTHONIOENCODING="utf-8", MEDIAR_NO_BROWSER="1")

    def mediar(*args, env=None, cwd=None):
        p = subprocess.run([sys.executable, "-X", "utf8", "-I", str(ROOT / "scripts" / "mediar.py"), *args], env=env or base,
                           cwd=cwd or str(tmp), capture_output=True, text=True, encoding="utf-8", timeout=900)
        return p.returncode, p.stdout + p.stderr

    def norm(text):
        """本机路径换成 <PYTHON> <MEDIAR> <TMP>，Windows 上路径里的（JSON / TOML 转义过的）反斜杠换成 /；别处的反斜杠不动。"""
        t = text
        for src, dst in ((os.path.abspath(sys.executable), "<PYTHON>"), (str(ROOT), "<MEDIAR>"), (str(tmp), "<TMP>")):
            for form in (json.dumps(src)[1:-1], src, fwd(src)):
                t = t.replace(form, dst)
        return re.sub(r"(<PYTHON>|<MEDIAR>|<TMP>)([^\"\s]*)", lambda m: m.group(1) + m.group(2).replace("\\\\", "/").replace("\\", "/"), t)

    def snapshot(name, text):
        f = EXPECTED / f"{name}.txt"
        got = norm(text)
        if a.update:
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(got, encoding="utf-8", newline="\n")
        want = f.read_text(encoding="utf-8") if f.is_file() else None
        check(f"快照 {name}：和 expected/mcp_install/{name}.txt 一样", want == got, f"\n---- 现在 ----\n{got}\n---- 快照 ----\n{want}")

    def backups(p):
        return sorted(p.parent.glob(p.name + ".mediar-bak-*"))

    try:
        # ---- Claude Code：写进原有的 ~/.claude.json ----
        cc = home / ".claude.json"
        seed = json.dumps(CLAUDE_SEED, ensure_ascii=False, indent=2) + "\n"
        cc.write_text(seed, encoding="utf-8")
        code, out = mediar("mcp", "install", "--client", "claude-code")
        doc = json.loads(cc.read_text(encoding="utf-8"))
        check("Claude Code：接好了、提示重启", code == 0 and "接好了：Claude Code" in out and "重启" in out, out)
        check("Claude Code：别的键和别的服务原样留着", {k: v for k, v in doc.items() if k != "mcpServers"}
              == {k: v for k, v in CLAUDE_SEED.items() if k != "mcpServers"} and doc["mcpServers"]["github"] == CLAUDE_SEED["mcpServers"]["github"], doc)
        bk = backups(cc)
        check("Claude Code：原文件备份在同一目录，内容和原来一样", len(bk) == 1 and bk[0].read_text(encoding="utf-8") == seed, bk)
        snapshot("claude-code", cc.read_text(encoding="utf-8"))
        code, out = mediar("mcp", "install", "--client", "claude-code")
        check("Claude Code：再装一次内容一样，不写、不多备份", code == 0 and "没改" in out and len(backups(cc)) == 1, out)
        check("没登录时提醒 mediar auth login", "mediar auth login" in out, out)

        # ---- Claude Code 的技能：拷进 ~/.claude/skills，带标记；别人的、改过的不动 ----
        sd = home / ".claude" / "skills"
        names = sorted(d.name for d in (ROOT / "skills").iterdir() if (d / "SKILL.md").is_file())
        same_files = lambda d: sorted(p.relative_to(sd / d).as_posix() for p in (sd / d).rglob("*") if p.is_file() and p.name != ".mediar-skill.json") \
            == sorted(p.relative_to(ROOT / "skills" / d).as_posix() for p in (ROOT / "skills" / d).rglob("*") if p.is_file() and "__pycache__" not in p.parts)
        check(f"技能：{len(names)} 个拷进 ~/.claude/skills，每个带标记、文件和仓库里一样", names and all(
            (sd / n / ".mediar-skill.json").is_file() and same_files(n) and (sd / n / "SKILL.md").read_bytes() == (ROOT / "skills" / n / "SKILL.md").read_bytes()
            for n in names), sorted(p.name for p in sd.iterdir()) if sd.is_dir() else "没有目录")
        check("技能：装好的提示里说了技能在哪", "技能（" in out and str(sd) in out, out)
        foreign, mine = names[0], names[-1]
        shutil.rmtree(sd / foreign)
        (sd / foreign).mkdir()
        (sd / foreign / "SKILL.md").write_text("别人的同名技能\n", encoding="utf-8")
        (sd / mine / "SKILL.md").write_text((sd / mine / "SKILL.md").read_text(encoding="utf-8") + "\n我自己加的一行\n", encoding="utf-8")
        (sd / "my-own").mkdir()
        (sd / "my-own" / "SKILL.md").write_text("创作者自己的技能\n", encoding="utf-8")
        stale = sd / "mediar-old"   # 以前版本装的、现在没有了的
        shutil.copytree(sd / names[1], stale)
        mark = json.loads((stale / ".mediar-skill.json").read_text(encoding="utf-8"))
        code, out = mediar("mcp", "install", "--client", "claude-code")
        check("技能：同名但不是 mediar 装的，没动、说出来", (sd / foreign / "SKILL.md").read_text(encoding="utf-8") == "别人的同名技能\n"
              and "已经有别的技能了" in out and foreign in out, out)
        check("技能：mediar 装的被改过，不覆盖、说出来", "我自己加的一行" in (sd / mine / "SKILL.md").read_text(encoding="utf-8")
              and "被改过" in out and mine in out, out)
        check("技能：仓库里没有了的旧 mediar 技能删掉，创作者自己的留着", not stale.exists() and (sd / "my-own" / "SKILL.md").is_file()
              and "mediar-old" in out and mark.get("source") == "mediar", out)
        code, out = mediar("mcp", "uninstall", "--client", "claude-code")
        left = sorted(p.name for p in sd.iterdir())
        check("技能：uninstall 只删 mediar 装的、没改过的", left == sorted([foreign, mine, "my-own"]) and "删掉了 mediar 技能" in out, f"{left}\n{out}")
        shutil.rmtree(sd / mine)
        code, out = mediar("mcp", "install", "--client", "claude-code", "--no-skills")
        check("--no-skills：只写配置，不装技能", code == 0 and sorted(p.name for p in sd.iterdir()) == sorted([foreign, "my-own"]) and "技能（" not in out, out)
        code, out = mediar("mcp", "install", "--client", "claude-code", "--print")
        check("--print：说会拷哪些技能、到哪，不拷", code == 0 and "还会把 mediar 的技能" in out and str(sd) in out
              and sorted(p.name for p in sd.iterdir()) == sorted([foreign, "my-own"]), out)
        mediar("mcp", "install", "--client", "claude-code")
        stamp = (sd / names[1] / ".mediar-skill.json").read_text(encoding="utf-8")
        code, out = mediar("mcp", "install", "--client", "claude-code")
        check("技能：再装一次内容一样，不重拷", code == 0 and "没改" in out and "删掉了" not in out
              and (sd / names[1] / ".mediar-skill.json").read_text(encoding="utf-8") == stamp, out)

        # ---- 写进去的那条真能起（只带 PATH 和 HOME） ----
        m = doc["mcpServers"]["mediar"]
        env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "TEMP", "TMP", "LANG") if k in os.environ}
        env.update(HOME=str(home), USERPROFILE=str(home), **m["env"])
        p = subprocess.Popen([m["command"], *m["args"]], env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             text=True, encoding="utf-8", cwd=str(proj))
        try:
            msgs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize",
                     "params": {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}}},
                    {"jsonrpc": "2.0", "method": "notifications/initialized"},
                    {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}]
            out, err = p.communicate("".join(json.dumps(x) + "\n" for x in msgs), timeout=120)
        except subprocess.TimeoutExpired:
            p.kill()
            out, err = p.communicate()
        tools = []
        for line in out.splitlines():
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if r.get("id") == 2:
                tools = [t["name"] for t in r["result"]["tools"]]
        check("写进去的命令真能起：只带 PATH 和 HOME 起 MCP 服务，有 mediar 的工具", "mediar_account" in tools and "create_video" in tools,
              f"tools={tools[:8]} stderr={err[-600:]}")

        # ---- Cursor：--print 不写，再新建 ----
        cur = home / ".cursor" / "mcp.json"
        code, out = mediar("mcp", "install", "--client", "cursor", "--print")
        check("--print：打印那一段，不写文件", code == 0 and '"mediar"' in out and not cur.exists(), out)
        code, out = mediar("mcp", "install", "--client", "cursor")
        check("Cursor：新建 ~/.cursor/mcp.json，没有原文件就不备份", code == 0 and cur.is_file() and not backups(cur), out)
        snapshot("cursor", cur.read_text(encoding="utf-8"))

        # ---- WorkBuddy：--print 不写，新建 ~/.workbuddy/mcp.json，认 WORKBUDDY_CONFIG_DIR，uninstall 只删 mediar ----
        wb = home / ".workbuddy" / "mcp.json"
        code, out = mediar("mcp", "install", "--client", "workbuddy", "--print")
        check("WorkBuddy --print：打印那一段，不写文件", code == 0 and '"mediar"' in out and not wb.exists(), out)
        code, out = mediar("mcp", "install", "--client", "workbuddy")
        wb_doc = json.loads(wb.read_text(encoding="utf-8")) if wb.is_file() else {}
        check("WorkBuddy：新建 ~/.workbuddy/mcp.json 并写入 mediar", code == 0 and wb.is_file() and not backups(wb)
              and "mediar" in wb_doc.get("mcpServers", {}), out)
        wb_dir = tmp / "workbuddy-cfg"
        wb_dir.mkdir()
        code, out = mediar("mcp", "install", "--client", "workbuddy", env=dict(base, WORKBUDDY_CONFIG_DIR=str(wb_dir)))
        check("WORKBUDDY_CONFIG_DIR 认", code == 0 and "mediar" in json.loads((wb_dir / "mcp.json").read_text(encoding="utf-8")).get("mcpServers", {}), out)
        code, out = mediar("mcp", "uninstall", "--client", "workbuddy")
        wb_after = json.loads(wb.read_text(encoding="utf-8")) if wb.is_file() else {}
        check("WorkBuddy：uninstall 只删 mediar", code == 0 and "mediar" not in wb_after.get("mcpServers", {}), out)

        # ---- 国内 4 个新客户端（DuMate / 千问办公 / 豆包工作 / Kimi Work）+ Antigravity + ChatGPT ----
        extra_json = [
            ("dumate", home / ".dumate" / "mcp.json", "DUMATE_CONFIG_DIR"),
            ("qwen-work", home / ".qwenwork" / "mcp.json", "QWENWORK_CONFIG_DIR"),
            ("doubao-work", home / ".doubao" / "mcp.json", "DOUBAO_CONFIG_DIR"),
            ("kimi-work", home / ".kimi-code" / "mcp.json", "KIMI_CODE_HOME"),
            ("antigravity", home / ".gemini" / "config" / "mcp_config.json", "ANTIGRAVITY_CONFIG_DIR"),
        ]
        for cid, cfg_p, env_k in extra_json:
            code, out = mediar("mcp", "install", "--client", cid)
            c_doc = json.loads(cfg_p.read_text(encoding="utf-8")) if cfg_p.is_file() else {}
            check(f"{cid}：写入 {cfg_p.name} 并包含 mediar", code == 0 and "mediar" in c_doc.get("mcpServers", {}), out)
            ov = tmp / f"ov-{cid}"
            ov.mkdir()
            code, out = mediar("mcp", "install", "--client", cid, env=dict(base, **{env_k: str(ov)}))
            check(f"{cid}：认环境变量 {env_k}", code == 0 and "mediar" in json.loads((ov / cfg_p.name).read_text(encoding="utf-8")).get("mcpServers", {}), out)
            code, out = mediar("mcp", "uninstall", "--client", cid)
            c_after = json.loads(cfg_p.read_text(encoding="utf-8")) if cfg_p.is_file() else {}
            check(f"{cid}：uninstall 只删 mediar", code == 0 and "mediar" not in c_after.get("mcpServers", {}), out)

        gpt_dir = tmp / "codex-gpt"
        gpt_dir.mkdir()
        gpt_toml = gpt_dir / "config.toml"
        gpt_toml.write_text(CODEX_WITHOUT_MEDIAR, encoding="utf-8")
        gpt_env = dict(base, CODEX_HOME=str(gpt_dir))
        code, out = mediar("mcp", "install", "--client", "chatgpt", env=gpt_env)
        gpt_txt = gpt_toml.read_text(encoding="utf-8")
        check("ChatGPT：写入 config.toml 的 [mcp_servers.mediar] 且保留原有配置",
              code == 0 and "[mcp_servers.mediar]" in gpt_txt and "# 文档检索" in gpt_txt, gpt_txt + out)
        code, out = mediar("mcp", "uninstall", "--client", "chatgpt", env=gpt_env)
        check("ChatGPT：uninstall 完整还原 config.toml", code == 0 and gpt_toml.read_text(encoding="utf-8") == CODEX_WITHOUT_MEDIAR, gpt_toml.read_text(encoding="utf-8"))

        # ---- MC.ui_rows() 返回国内 5 + 国外 3（含 JSON / TOML 已安装检测）----
        mediar("mcp", "install", "--client", "workbuddy")
        mediar("mcp", "install", "--client", "chatgpt", env=gpt_env)
        ui_probe = subprocess.run(
            [sys.executable, "-X", "utf8", "-I", "-c",
             "import json, sys; sys.path.insert(0, sys.argv[1]); from studio import mcp_clients as mc; print(json.dumps(mc.ui_rows(), ensure_ascii=False))",
             str(ROOT)],
            env=gpt_env, capture_output=True, text=True, encoding="utf-8",
        )
        ui_list = json.loads(ui_probe.stdout) if ui_probe.returncode == 0 else []
        ui_map = {r["id"]: r for r in ui_list}
        want_ids = ["workbuddy", "dumate", "qwen-work", "doubao-work", "kimi-work", "chatgpt", "claude-code", "antigravity"]
        check("ui_rows：返回国内 5 + 国外 3 共 8 个客户端且含 site_url/snippet 与 JSON/TOML 状态检测",
              ui_probe.returncode == 0 and [r["id"] for r in ui_list] == want_ids
              and sum(1 for r in ui_list if r.get("region") == "cn") == 5
              and sum(1 for r in ui_list if r.get("region") == "global") == 3
              and all(r.get("site_url", "").startswith("https://") and r.get("snippet") for r in ui_list)
              and ui_map.get("workbuddy", {}).get("installed") is True
              and ui_map.get("chatgpt", {}).get("installed") is True,
              ui_probe.stderr or str(ui_list)[:400])
        mediar("mcp", "uninstall", "--client", "workbuddy")
        mediar("mcp", "uninstall", "--client", "chatgpt", env=gpt_env)

        # ---- Codex：原有 config.toml 中间有旧版 mediar ----
        cx = home / ".codex" / "config.toml"
        cx.parent.mkdir()
        cx.write_text(CODEX_SEED, encoding="utf-8")
        code, out = mediar("mcp", "install", "--client", "codex")
        text = cx.read_text(encoding="utf-8")
        t = tomllib.loads(text)
        check("Codex：换掉旧版 mediar，别的服务、profile、注释留着", code == 0 and t["mcp_servers"]["docs"]["command"] == "npx"
              and t["profiles"]["fast"]["model"] == "o5-mini" and "# 文档检索" in text and "# 我的 Codex 配置" in text
              and "/old/python" not in text and text.count("[mcp_servers.mediar]") == 1, text)
        check("Codex：启动等 60 秒、工具调用 900 秒（导出约 10 分钟）", t["mcp_servers"]["mediar"]["startup_timeout_sec"] == 60
              and t["mcp_servers"]["mediar"]["tool_timeout_sec"] == 900, t["mcp_servers"]["mediar"])
        snapshot("codex", text)
        code, out = mediar("mcp", "uninstall", "--client", "codex")
        check("Codex：uninstall 以后和没装过 mediar 时一模一样", code == 0 and cx.read_text(encoding="utf-8") == CODEX_WITHOUT_MEDIAR, cx.read_text(encoding="utf-8"))

        # ---- 解析不了的不动 ----
        bad = [(cx, '[mcp_servers]\nmediar = { command = "x", args = [] }\n', "codex", "内联表"),
               (cx, 'model = "o5\n', "codex", "坏 TOML"),
               (cc, '{"numStartups": 3,', "claude-code", "坏 JSON")]
        for f, content, client, what in bad:
            f.write_text(content, encoding="utf-8")
            n = len(backups(f))
            code, out = mediar("mcp", "install", "--client", client)
            check(f"{what}：报错退出 1，文件一个字节没变、没备份", code == 1 and f.read_text(encoding="utf-8") == content and len(backups(f)) == n
                  and "没有动它" in out, out)

        # ---- --scope project、CLAUDE_CONFIG_DIR、CODEX_HOME、-- 后面的参数、MEDIAR_HUB ----
        code, out = mediar("mcp", "install", "--client", "claude-code", "--scope", "project", "--dir", str(proj))
        check("--scope project：写 <目录>/.mcp.json、提醒别提交", code == 0 and (proj / ".mcp.json").is_file() and "别提交" in out, out)
        check("--scope project：技能装进 <目录>/.claude/skills", all((proj / ".claude" / "skills" / n / ".mediar-skill.json").is_file() for n in names), out)
        code, out = mediar("mcp", "install", "--client", "codex", "--scope", "project")
        check("Codex 没有 --scope project：报错", code == 1 and "Codex 只写用户级" in out, out)
        e2 = dict(base, CLAUDE_CONFIG_DIR=str(tmp / "claude-cfg"), CODEX_HOME=str(tmp / "codex-home"), MEDIAR_HUB="https://hub.example.invalid")
        code, out = mediar("mcp", "install", "--client", "claude-code", "--", "--launch", "auto", env=e2)
        c2 = json.loads((tmp / "claude-cfg" / ".claude.json").read_text(encoding="utf-8"))["mcpServers"]["mediar"]
        check("CLAUDE_CONFIG_DIR 认；-- 后面的参数写进 args；MEDIAR_HUB 写进 env", code == 0 and c2["args"][-3:] == ["mcp", "--launch", "auto"]
              and c2["env"].get("MEDIAR_HUB") == "https://hub.example.invalid", c2)
        check("CLAUDE_CONFIG_DIR：技能装进 <它>/skills", all((tmp / "claude-cfg" / "skills" / n / "SKILL.md").is_file() for n in names), out)
        code, out = mediar("mcp", "install", "--client", "codex", env=e2)
        check("CODEX_HOME 认", code == 0 and (tmp / "codex-home" / "config.toml").is_file(), out)

        # ---- --scope local（Claude Code）：~/.claude.json 里 projects[<目录>].mcpServers ----
        cfg3 = tmp / "claude-local"
        cfg3.mkdir()
        e3 = dict(base, CLAUDE_CONFIG_DIR=str(cfg3))
        other_proj = str(tmp / "other-proj")
        seed3 = {"numStartups": 7, "mcpServers": {"github": {"type": "stdio", "command": "gh-mcp"}},
                 "projects": {other_proj: {"mcpServers": {"x": {"command": "x"}}},
                              str(proj) + "/": {"allowedTools": ["Bash"], "mcpServers": {"pg": {"command": "pg-mcp"}}}}}
        cl = cfg3 / ".claude.json"
        cl.write_text(json.dumps(seed3, indent=2), encoding="utf-8")
        code, out = mediar("mcp", "install", "--client", "claude-code", "--scope", "local", "--dir", str(proj), env=e3)
        d3 = json.loads(cl.read_text(encoding="utf-8"))
        pnode = d3["projects"].get(str(proj) + "/") or {}
        check("--scope local：写进 projects 里这个项目（已有的键原样用），这个项目的别的设置和服务、别的项目、用户级的都不动",
              code == 0 and set(d3["projects"]) == {other_proj, str(proj) + "/"} and pnode.get("allowedTools") == ["Bash"]
              and set(pnode.get("mcpServers", {})) == {"pg", "mediar"} and pnode["mcpServers"]["mediar"]["type"] == "stdio"
              and d3["projects"][other_proj] == seed3["projects"][other_proj] and d3["mcpServers"] == seed3["mcpServers"]
              and d3["numStartups"] == 7 and "只在这个项目里" in out, out + json.dumps(d3)[:400])
        check("--scope local：技能装进用户级的技能目录", all((cfg3 / "skills" / n / ".mediar-skill.json").is_file() for n in names), out)
        code, out = mediar("mcp", "install", "--client", "claude-code", "--scope", "local", "--dir", str(tmp / "new-proj"), env=e3)
        d3 = json.loads(cl.read_text(encoding="utf-8"))
        ckey = lambda d: str(Path(d).resolve()).replace("\\", "/") if os.name == "nt" else str(Path(d).resolve())  # noqa: E731  Claude Code 在 Windows 上记正斜杠
        check("--scope local：没打开过的项目新建一项（Windows 上键写成正斜杠）",
              code == 0 and "mediar" in d3["projects"].get(ckey(tmp / "new-proj"), {}).get("mcpServers", {}), out + str(list(d3["projects"])))
        code, out = mediar("mcp", "install", "--client", "claude-code", "--scope", "local", "--dir", str(proj), "--print", env=e3)
        check("--scope local --print：打出 projects 那一段，不写", code == 0 and '"projects"' in out and json.dumps(ckey(proj))[1:-1] in out, out)
        code, out = mediar("mcp", "install", "--client", "cursor", "--scope", "local", env=e3)
        check("Cursor 没有 --scope local：报错", code == 1 and "只有 Claude Code" in out, out)
        mediar("mcp", "install", "--client", "claude-code", env=e3)   # 用户级也装一份：技能目录是同一个
        code, out = mediar("mcp", "uninstall", "--client", "claude-code", "--scope", "local", "--dir", str(proj), env=e3)
        d3 = json.loads(cl.read_text(encoding="utf-8"))
        pnode = d3["projects"].get(str(proj) + "/") or {}
        check("--scope local uninstall：只删这个项目的 mediar；用户级的 mediar 还在用技能，技能留着",
              code == 0 and set(pnode.get("mcpServers", {})) == {"pg"} and pnode.get("allowedTools") == ["Bash"]
              and "mediar" in d3["mcpServers"] and "留着没删" in out and all((cfg3 / "skills" / n / "SKILL.md").is_file() for n in names), out)
        mediar("mcp", "uninstall", "--client", "claude-code", "--scope", "local", "--dir", str(tmp / "new-proj"), env=e3)
        code, out = mediar("mcp", "uninstall", "--client", "claude-code", env=e3)
        check("最后一处也卸了：技能跟着删", code == 0 and not any((cfg3 / "skills" / n).exists() for n in names), out)

        # ---- uninstall Claude Code ----
        cc.write_text(seed, encoding="utf-8")
        mediar("mcp", "install", "--client", "claude-code")
        code, out = mediar("mcp", "uninstall", "--client", "claude-code")
        doc = json.loads(cc.read_text(encoding="utf-8"))
        check("Claude Code：uninstall 只删 mediar，github 留着", code == 0 and "mediar" not in doc["mcpServers"] and "github" in doc["mcpServers"]
              and doc["numStartups"] == 12, doc)
        code, out = mediar("mcp", "uninstall", "--client", "claude-code")
        check("再 uninstall：本来就没有，没改", code == 0 and "本来就没有" in out, out)

        # ---- doctor 列出接过的客户端，路径不在了的标出来 ----
        rec = json.loads((mh / "mcp_clients.json").read_text(encoding="utf-8"))
        rec["clients"]["cursor:user:/gone"] = {"client": "cursor", "scope": "user", "path": "/gone/mcp.json", "command": str(tmp / "no-python"),
                                              "args": ["/gone/scripts/mediar.py", "mcp"]}
        (mh / "mcp_clients.json").write_text(json.dumps(rec), encoding="utf-8")
        code, out = mediar("doctor")
        check("doctor：列出接过的客户端，路径不在了的叫你重跑 install", f"Cursor（{cur}）" in out and "路径不在了" in out
              and "Claude Code（" in out, out)
        # 12-09 以前贾维斯这一项叫 dsh：旧记录读出来认成 urjarvis
        rec = json.loads((mh / "mcp_clients.json").read_text(encoding="utf-8"))
        rec["clients"]["dsh:old"] = {"client": "dsh", "scope": "old", "path": "/gone/dsh-mediar", "command": "", "args": []}
        (mh / "mcp_clients.json").write_text(json.dumps(rec), encoding="utf-8")
        code, out = mediar("doctor")
        check("doctor：旧的 dsh 记录认成贾维斯（urjarvis）", "贾维斯（profile old）" in out and "dsh" not in out, out)
        rec["clients"].pop("dsh:old")
        (mh / "mcp_clients.json").write_text(json.dumps(rec), encoding="utf-8")

        # ---- 贾维斯（urjarvis） ----
        hub = ["--hub", "https://hub.example.invalid"]
        code, out = mediar("mcp", "install", "--client", "urjarvis", "--profile", "t", "--print", *hub)
        check("urjarvis --print：打印接入包的配置和要跑的命令，不生成", code == 0 and "@mediar/urjarvis-mediar/mcp" in out and "plugin --profile t add" in out
              and not (mh / "integrations").exists(), out)
        patch = out[out.index("- insert:"):] if "- insert:" in out else out
        snapshot("urjarvis", patch)
        code, out = mediar("mcp", "install", "--client", "urjarvis", *hub)
        check("urjarvis 不给 --profile：报错", code == 1 and "--profile" in out, out)
        code, out = mediar("mcp", "install", "--client", "urjarvis", "--profile", "t", *hub, "--urjarvis-cmd", str(tmp / "no-urjarvis"))
        code2, out2 = mediar("mcp", "install", "--client", "urjarvis", "--profile", "t", *hub, env=dict(base, PATH=str(tmp)))
        check("没找到贾维斯命令行：报错，说接入包已经生成、怎么接着装", code == 1 and code2 == 1 and "没找到贾维斯命令行" in out2
              and "--urjarvis-cmd" in out2 and (mh / "integrations" / "urjarvis" / "urjarvis-mediar" / "cordis.patch.yml").is_file(), out + out2)
        if a.urjarvis_cmd:
            de = dict(base, DSH_HOME=str(tmp / "urjarvis-home"))
            code, out = mediar("mcp", "install", "--client", "urjarvis", "--profile", "t", *hub, "--urjarvis-cmd", a.urjarvis_cmd, env=de)
            pj = tmp / "urjarvis-home" / "profiles" / "t" / "package.json"
            deps = json.loads(pj.read_text(encoding="utf-8")).get("dependencies", {}) if pj.is_file() else {}
            link = deps.get("@mediar/urjarvis-mediar", "")
            check("urjarvis：装进 profile，链到 MEDIAR_HOME/integrations/urjarvis/urjarvis-mediar", code == 0 and "装好了：贾维斯的 profile t" in out
                  and fwd(link).endswith(fwd(mh / "integrations" / "urjarvis" / "urjarvis-mediar")), f"{out}\n{deps}")
            check("urjarvis：没装运行时，提醒看不到 mediar 的工具", "没装 mediar 运行时" in out, out)
            fake_runtime.install(mh, editor_cli=False)
            code, out = mediar("mcp", "install", "--client", "urjarvis", "--profile", "t", *hub, "--urjarvis-cmd", a.urjarvis_cmd, env=de)
            check("urjarvis：装了运行时再装，不提醒", code == 0 and "没装 mediar 运行时" not in out, out)
            code, out = mediar("mcp", "uninstall", "--client", "urjarvis", "--profile", "t", "--urjarvis-cmd", a.urjarvis_cmd, env=de)
            deps = json.loads(pj.read_text(encoding="utf-8")).get("dependencies", {})
            check("urjarvis：uninstall 从 profile 里删掉", code == 0 and "@mediar/urjarvis-mediar" not in deps, f"{out}\n{deps}")
        else:
            print("（没给 --urjarvis-cmd：不真装进贾维斯的 profile）")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    failed = [l for l, ok in checks if not ok]
    print("全部通过" if not failed else f"有 {len(failed)} 项没过")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
