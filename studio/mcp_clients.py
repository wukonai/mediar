"""把 mediar 的 MCP 服务接进各家 agent 客户端（开发文档 C-4，命令在 scripts/mediar.py 的 `mediar mcp install`）。

四种客户端，各写各的配置文件：

  claude-code  用户级 ~/.claude.json（设了 CLAUDE_CONFIG_DIR 就是那个目录里的 .claude.json）的 mcpServers；
               --scope project 写 <目录>/.mcp.json；--scope local 写 ~/.claude.json 里 projects[<目录>].mcpServers
               （只在这个项目里、只有你能用，和 `claude mcp add` 默认的作用域一样；技能装进用户级的技能目录）
  cursor       用户级 ~/.cursor/mcp.json；--scope project 写 <目录>/.cursor/mcp.json
  codex        $CODEX_HOME（默认 ~/.codex）/config.toml 的 [mcp_servers.mediar]
  urjarvis     生成可分发的贾维斯接入包（integrations/urjarvis/make_bundle.py --dist）放进 MEDIAR_HOME/integrations/urjarvis/，
               再用贾维斯命令行 `plugin --profile <名> add` 装进那个 profile

写进去的命令是跑这个 mediar 的 Python 加 scripts/mediar.py 的绝对路径（不走 bin/mediar.cmd：Node 起 .cmd 要经 cmd，
各家客户端处理不一样；从按需目录装的 core 跑时写固定入口 MEDIAR_HOME/runtime/core/mediar.py，mediar update 以后不用改）；环境变量写 MEDIAR_HOME，和装的时候设了的 MEDIAR_HUB、MEDIAR_WORKSPACE、MEDIAR_MIRROR
（Codex 起 MCP 服务时只传少数几个环境变量）。

改别人的配置文件时：
- 先完整解析原文件，解析不了就不动它、报错（JSON、TOML 都是）；
- 只换 mediar 这一项，别的键、别的服务原样留着；内容没变就不写；
- 要改时先在同一目录备份成 <文件名>.mediar-bak-<时间>，再写临时文件、原子替换，保留原文件的权限；
- TOML 改完再解析一遍，和「原来的内容只换了 mediar」逐项比对，对不上就不写（比如 mediar 是用内联表写的）。
装过的记在 MEDIAR_HOME/mcp_clients.json，`mediar doctor` 列出来，命令路径不在了的标出来（C-6 更新后据此重写）。
"""
import copy
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from studio import _build
from studio.components import current, running_core_entry, runtime_home

ROOT = Path(__file__).resolve().parents[1]
CLIENTS = ("workbuddy", "dumate", "qwen-work", "doubao-work", "kimi-work", "chatgpt", "claude-code", "antigravity", "cursor", "codex", "urjarvis")
TOML_CLIENTS = ("codex", "chatgpt")
UI_CLIENTS = ("workbuddy", "dumate", "qwen-work", "doubao-work", "kimi-work", "chatgpt", "claude-code", "antigravity")
LABELS = {
    "workbuddy": "WorkBuddy（腾讯）",
    "dumate": "百度搭子 DuMate",
    "qwen-work": "千问办公",
    "doubao-work": "豆包工作（字节）",
    "kimi-work": "Kimi Work",
    "chatgpt": "ChatGPT",
    "claude-code": "Claude Code",
    "antigravity": "Antigravity",
    "cursor": "Cursor",
    "codex": "Codex",
    "urjarvis": "贾维斯",
}
CLIENT_META = {
    "workbuddy": {
        "region": "cn",
        "site_url": "https://www.workbuddy.cn",
        "setup_tip": "写入 ~/.workbuddy/mcp.json；打开 WorkBuddy「连接器管理」信任/启用（或重启客户端）即可一句话出片。",
    },
    "dumate": {
        "region": "cn",
        "site_url": "https://www.dumate.cn",
        "setup_tip": "支持一键写入本地配置；也可点「复制配置」在百度搭子左侧「连接应用 → 添加 → JSON 导入」粘贴。",
    },
    "qwen-work": {
        "region": "cn",
        "site_url": "https://www.aliyun.com/product/qwenwork",
        "setup_tip": "支持一键写入本地配置；也可点「复制配置」在千问办公「扩展 → 连接器 → + 添加 → 粘贴 JSON 配置」粘贴。",
    },
    "doubao-work": {
        "region": "cn",
        "site_url": "https://www.doubao.com/work",
        "setup_tip": "支持一键写入本地配置；也可点「复制配置」在豆包工作「技能 · 连接器 · 伙伴 → 新建自定义连接器」粘贴。",
    },
    "kimi-work": {
        "region": "cn",
        "site_url": "https://www.kimi.com",
        "setup_tip": "写入 ~/.kimi-code/mcp.json；也可点「复制配置」在 Kimi Work 插件/连接器中导入，新开会话即生效。",
    },
    "chatgpt": {
        "region": "global",
        "site_url": "https://chatgpt.com",
        "setup_tip": "写入 ~/.codex/config.toml（ChatGPT 桌面端 / Codex 通用）；重启客户端或在 Settings → MCP servers 启用即可。",
    },
    "claude-code": {
        "region": "global",
        "site_url": "https://claude.ai/code",
        "setup_tip": "写入 ~/.claude.json 并同步 mediar 技能包；新开 Claude Code 会话即可在对话中直接调用。",
    },
    "antigravity": {
        "region": "global",
        "site_url": "https://antigravity.google",
        "setup_tip": "写入 ~/.gemini/config/mcp_config.json；在 Antigravity 右上角「⋯ → MCP Servers」刷新或新开会话即可调用。",
    },
}
SERVER = "mediar"
WORKBUDDY_SKILL_HINT = CLIENT_META["workbuddy"]["setup_tip"]
FORWARD_ENV = ("MEDIAR_HUB", "MEDIAR_WORKSPACE", "MEDIAR_MIRROR")
CODEX_MARK = "# mediar：mediar mcp install --client codex 写的；删掉用 mediar mcp uninstall --client codex"
CODEX_STARTUP_S = 60    # mediar mcp 起来时要等一次续租约（Hub 连不上最多十几秒）；Codex 默认只等 10 秒
CODEX_TOOL_S = 900      # 导出约 10 分钟；Codex 默认一次工具调用 60 秒


def toml_mark(client: str = "codex") -> str:
    return f"# mediar：mediar mcp install --client {client} 写的；删掉用 mediar mcp uninstall --client {client}"


class ClientConfigError(Exception):
    pass


def mediar_home() -> Path:
    return runtime_home().parent


def server_entry(extra: Optional[List[str]] = None, hub: Optional[str] = None) -> Dict[str, Any]:
    """{command, args, env}：各家客户端起 `mediar mcp` 的那一条。"""
    env = {"MEDIAR_HOME": str(mediar_home())}
    for k in FORWARD_ENV:
        if os.environ.get(k):
            env[k] = os.environ[k]
    if hub and hub.rstrip("/") != (_build.DEFAULT_HUB or "").rstrip("/"):
        env["MEDIAR_HUB"] = hub.rstrip("/")
    # 从按需目录装的 core 跑时写固定入口 runtime/core/mediar.py：mediar update 换版本以后配置不用改（开发文档 C-6）
    script = running_core_entry(ROOT) or (ROOT / "scripts" / "mediar.py")
    return {"command": os.path.abspath(sys.executable),
            "args": ["-X", "utf8", "-I", str(script), "mcp", *(extra or [])],
            "env": env}


SCOPES = ("user", "project", "local")


def local_project_key(project_dir: Optional[str] = None) -> str:
    """Claude Code 在 ~/.claude.json 的 projects 里记项目用的键：绝对路径（Windows 上写成正斜杠）。"""
    key = str(Path(project_dir or os.getcwd()).resolve())
    return key.replace("\\", "/") if os.name == "nt" else key


def _same_project(a: str, b: str) -> bool:
    norm = lambda x: x.replace("\\", "/").rstrip("/")  # noqa: E731
    return norm(a).casefold() == norm(b).casefold() if os.name == "nt" else norm(a) == norm(b)


def config_path(client: str, scope: str = "user", project_dir: Optional[str] = None) -> Path:
    if client == "urjarvis":
        return mediar_home() / "integrations" / "urjarvis" / "urjarvis-mediar"
    if scope not in SCOPES:
        raise ClientConfigError(f"--scope 只能是 user、project 或 local，不是 {scope}")
    if scope == "local" and client != "claude-code":
        raise ClientConfigError(f"--scope local 只有 Claude Code 有（{LABELS.get(client, client)} 用 user 或 project）")
    proj = Path(project_dir or os.getcwd()).resolve()
    if client == "claude-code":
        if scope == "project":
            return proj / ".mcp.json"
        cfg = os.environ.get("CLAUDE_CONFIG_DIR")
        return (Path(cfg).expanduser() if cfg else Path.home()) / ".claude.json"
    if client == "cursor":
        return (proj if scope == "project" else Path.home()) / ".cursor" / "mcp.json"
    _JSON_USER_DIRS = {
        "workbuddy": ("WORKBUDDY_CONFIG_DIR", ".workbuddy"),
        "dumate": ("DUMATE_CONFIG_DIR", ".dumate"),
        "qwen-work": ("QWENWORK_CONFIG_DIR", ".qwenwork"),
        "doubao-work": ("DOUBAO_CONFIG_DIR", ".doubao"),
        "kimi-work": ("KIMI_CODE_HOME", ".kimi-code"),
    }
    if client in _JSON_USER_DIRS:
        env_key, folder = _JSON_USER_DIRS[client]
        if scope == "project":
            return proj / folder / "mcp.json"
        cfg = os.environ.get(env_key)
        return (Path(cfg).expanduser() if cfg else Path.home() / folder) / "mcp.json"
    if client == "antigravity":
        if scope == "project":
            return proj / ".gemini" / "mcp_config.json"
        cfg = os.environ.get("ANTIGRAVITY_CONFIG_DIR")
        return (Path(cfg).expanduser() if cfg else Path.home() / ".gemini" / "config") / "mcp_config.json"
    if client in TOML_CLIENTS:
        if scope != "user":
            name = LABELS.get(client, client)
            raise ClientConfigError(f"{name} 只写用户级的 $CODEX_HOME/config.toml，没有 --scope project")
        home = os.environ.get("CODEX_HOME")
        return (Path(home).expanduser() if home else Path.home() / ".codex") / "config.toml"
    raise ClientConfigError(f"不认识的客户端 {client}：只有 {'、'.join(CLIENTS)}")


# ---- JSON（Claude Code、Cursor）----

def json_item(client: str, entry: Dict[str, Any]) -> Dict[str, Any]:
    item = {"command": entry["command"], "args": entry["args"], "env": entry["env"]}
    return {"type": "stdio", **item} if client == "claude-code" else item


def render_json(client: str, text: Optional[str], entry: Optional[Dict[str, Any]], path: Path, project: Optional[str] = None) -> str:
    """原文件内容 → 新内容；entry 为 None 是删掉 mediar。project 给了（Claude Code 的 --scope local）就改
    projects[<项目>].mcpServers：项目已经在里面（Claude Code 打开过）就用原来的键，路径写法不同也认得出。"""
    if text is None or not text.strip():
        doc: Dict[str, Any] = {}
    else:
        try:
            doc = json.loads(text)
        except ValueError as e:
            raise ClientConfigError(f"{path} 不是合法的 JSON（{e}），没有动它。先修好它，或者手动把 --print 打出来的那段加进去。")
        if not isinstance(doc, dict):
            raise ClientConfigError(f"{path} 最外层不是对象，没有动它。")
    if project is not None:
        projects = doc.get("projects")
        if projects is None:
            projects = {}
        if not isinstance(projects, dict):
            raise ClientConfigError(f"{path} 里的 projects 不是对象，没有动它。")
        key = next((k for k in projects if _same_project(k, project)), project)
        node = projects.get(key)
        if node is None:
            if entry is None:
                return text or ""
            node = {}
        if not isinstance(node, dict):
            raise ClientConfigError(f"{path} 里 projects 下的 {key} 不是对象，没有动它。")
        inner = render_json(client, json.dumps(node), entry, path)
        if inner == json.dumps(node):   # 删的时候里面本来就没有 mediar
            return text or ""
        projects = dict(projects)
        projects[key] = json.loads(inner)
        doc = dict(doc)
        doc["projects"] = projects
        return json.dumps(doc, ensure_ascii=False, indent=2) + "\n"
    servers = doc.get("mcpServers")
    if servers is None:
        servers = {}
    if not isinstance(servers, dict):
        raise ClientConfigError(f"{path} 里的 mcpServers 不是对象，没有动它。")
    if entry is None:
        if SERVER not in servers:
            return text or ""
        servers = {k: v for k, v in servers.items() if k != SERVER}
    else:
        servers = dict(servers)
        servers[SERVER] = json_item(client, entry)   # 原来就有就原地换，没有就加在最后
    doc = dict(doc)
    doc["mcpServers"] = servers
    return json.dumps(doc, ensure_ascii=False, indent=2) + "\n"


# ---- TOML（Codex）----

_HDR = re.compile(r"^\s*\[\[?(.*?)\]\]?\s*(?:#.*)?$")


def _toml_key(raw: str) -> List[str]:
    """表头里的键按点分开，去掉引号和空白：[mcp_servers . "mediar"] → ["mcp_servers", "mediar"]。"""
    parts, cur, quote = [], "", None
    for ch in raw:
        if quote:
            if ch == quote:
                quote = None
            else:
                cur += ch
        elif ch in "\"'":
            quote = ch
        elif ch == ".":
            parts.append(cur.strip())
            cur = ""
        else:
            cur += ch
    parts.append(cur.strip())
    return parts


def _toml_str(s: str) -> str:
    return json.dumps(s, ensure_ascii=False)   # JSON 的转义（\" \\ \n \uXXXX）TOML 的基本字符串都认


def toml_block(entry: Dict[str, Any], client: str = "codex") -> str:
    lines = [toml_mark(client), f"[mcp_servers.{SERVER}]",
             f"command = {_toml_str(entry['command'])}",
             "args = [" + ", ".join(_toml_str(a) for a in entry["args"]) + "]",
             f"startup_timeout_sec = {CODEX_STARTUP_S}",
             f"tool_timeout_sec = {CODEX_TOOL_S}",
             "", f"[mcp_servers.{SERVER}.env]",
             *[f"{k} = {_toml_str(v)}" for k, v in entry["env"].items()]]
    return "\n".join(lines) + "\n"


def toml_value(entry: Dict[str, Any]) -> Dict[str, Any]:
    return {"command": entry["command"], "args": list(entry["args"]), "startup_timeout_sec": CODEX_STARTUP_S,
            "tool_timeout_sec": CODEX_TOOL_S, "env": dict(entry["env"])}


def _without_empty_servers(doc: Dict[str, Any]) -> Dict[str, Any]:
    if doc.get("mcp_servers") == {}:
        doc = {k: v for k, v in doc.items() if k != "mcp_servers"}
    return doc


def render_toml(text: Optional[str], entry: Optional[Dict[str, Any]], path: Path, client: str = "codex") -> str:
    import tomllib
    text = text or ""
    try:
        orig = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise ClientConfigError(f"{path} 不是合法的 TOML（{e}），没有动它。先修好它，或者手动把 --print 打出来的那段加进去。")
    servers = orig.get("mcp_servers", {})
    if not isinstance(servers, dict):
        raise ClientConfigError(f"{path} 里的 mcp_servers 不是表，没有动它。")
    if entry is None and SERVER not in servers:
        return text
    out, skipping = [], False
    for line in text.splitlines(keepends=True):
        m = _HDR.match(line)
        if m:
            key = _toml_key(m.group(1))
            skipping = key[:2] == ["mcp_servers", SERVER]
            if skipping and out and out[-1].rstrip("\r\n").startswith("# mediar：mediar mcp install --client "):
                out.pop()
        if not skipping:
            out.append(line)
    new = "".join(out).rstrip("\r\n")
    new = new + "\n" if new else ""
    if entry is not None:
        new += ("\n" if new else "") + toml_block(entry, client=client)
    expect = copy.deepcopy(orig)
    exp_servers = expect.setdefault("mcp_servers", {})
    if entry is None:
        exp_servers.pop(SERVER, None)
    else:
        exp_servers[SERVER] = toml_value(entry)
    try:
        got = tomllib.loads(new)
    except tomllib.TOMLDecodeError:
        got = None
    if got is None or _without_empty_servers(got) != _without_empty_servers(expect):
        raise ClientConfigError(f"{path} 里的 mediar 不是用 [mcp_servers.mediar] 表写的（或者表头不在行首），我改不了，没有动它。"
                                "手动删掉原来那段，再重跑；或者把 --print 打出来的那段换进去。")
    return new


def render(client: str, text: Optional[str], entry: Optional[Dict[str, Any]], path: Path, project: Optional[str] = None) -> str:
    if client in TOML_CLIENTS:
        return render_toml(text, entry, path, client=client)
    return render_json(client, text, entry, path, project)


def snippet(client: str, entry: Dict[str, Any], project: Optional[str] = None) -> str:
    """--print 打的那段：要手动加的话加这些。"""
    if client in TOML_CLIENTS:
        return toml_block(entry, client=client)
    doc: Dict[str, Any] = {"mcpServers": {SERVER: json_item(client, entry)}}
    return json.dumps({"projects": {project: doc}} if project else doc, ensure_ascii=False, indent=2) + "\n"


# ---- 写文件 ----

def _backup_name(path: Path) -> Path:
    stamp = time.strftime("%Y%m%d-%H%M%S")
    cand = path.with_name(f"{path.name}.mediar-bak-{stamp}")
    n = 1
    while cand.exists():
        cand = path.with_name(f"{path.name}.mediar-bak-{stamp}-{n}")
        n += 1
    return cand


def write_config(path: Path, new: str) -> Dict[str, Any]:
    """内容变了才写：先备份原文件，写临时文件，原子替换。返回 {changed, backup}。"""
    old = path.read_text(encoding="utf-8") if path.is_file() else None
    if old == new:
        return {"changed": False, "backup": None}
    path.parent.mkdir(parents=True, exist_ok=True)
    backup = None
    if old is not None:
        backup = _backup_name(path)
        shutil.copy2(path, backup)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            f.write(new)
        if old is not None:
            shutil.copymode(path, tmp)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:   # 已经换过去了或者没建出来，都不用再删
            pass
        raise
    return {"changed": True, "backup": str(backup) if backup else None}


# ---- 装过哪些 ----

def records_path() -> Path:
    return mediar_home() / "mcp_clients.json"


def load_records() -> Dict[str, Any]:
    try:
        doc = json.loads(records_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"clients": {}}
    if not (isinstance(doc, dict) and isinstance(doc.get("clients"), dict)):
        return {"clients": {}}
    for key in [k for k in doc["clients"] if k.startswith("dsh:")]:   # 12-09 以前贾维斯这一项叫 dsh
        r = doc["clients"].pop(key)
        if isinstance(r, dict) and r.get("client") == "dsh":
            r["client"] = "urjarvis"
        doc["clients"]["urjarvis:" + key[4:]] = r
    return doc


def _save_records(doc: Dict[str, Any]) -> None:
    p = records_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    os.replace(tmp, p)


def _record(key: str, value: Optional[Dict[str, Any]]) -> None:
    doc = load_records()
    if value is None:
        doc["clients"].pop(key, None)
    else:
        doc["clients"][key] = value
    _save_records(doc)


_DETECT_APPS = {
    "workbuddy": {"apps": ("WorkBuddy.app",), "app_support": ("WorkBuddy",)},
    "dumate": {"apps": ("DuMate.app", "百度搭子.app"), "app_support": ("DuMate",)},
    "qwen-work": {"apps": ("QwenWork.app", "千问办公.app"), "app_support": ("QwenWork",)},
    "doubao-work": {"apps": ("Doubao.app", "豆包.app"), "app_support": ("Doubao",)},
    "kimi-work": {"apps": ("Kimi.app", "Kimi Work.app"), "app_support": ("Kimi",), "bins": ("kimi",)},
    "chatgpt": {"apps": ("ChatGPT.app",), "app_support": ("com.openai.chat", "ChatGPT")},
    "claude-code": {"app_support": ("Claude",), "bins": ("claude",), "extra_dirs": (".claude",)},
    "antigravity": {"apps": ("Antigravity.app",), "app_support": ("Antigravity",), "bins": ("agy",), "extra_dirs": (".gemini/antigravity",)},
}


def _client_detected(client: str, path: Path) -> bool:
    if path.is_file():
        return True
    if client != "claude-code" and path.parent.is_dir():
        return True
    spec = _DETECT_APPS.get(client, {})
    home = Path.home()
    for rel in spec.get("extra_dirs", ()):
        if (home / rel).is_dir():
            return True
    for b in spec.get("bins", ()):
        if shutil.which(b):
            return True
    for app in spec.get("apps", ()):
        if Path("/Applications", app).exists() or (home / "Applications" / app).exists():
            return True
    appdata = os.environ.get("APPDATA")
    localappdata = os.environ.get("LOCALAPPDATA")
    for name in spec.get("app_support", ()):
        if (home / "Library" / "Application Support" / name).is_dir():
            return True
        if appdata and (Path(appdata) / name).is_dir():
            return True
        if localappdata and (Path(localappdata) / "Programs" / name).is_dir():
            return True
    return False


def _entry_stale(item: Dict[str, Any]) -> bool:
    cmd = str(item.get("command") or "")
    script = next((a for a in (item.get("args") or []) if isinstance(a, str) and a.endswith("mediar.py")), None)
    return bool(cmd) and (not os.path.exists(cmd) or (script is not None and not os.path.exists(script)))


def ui_rows() -> List[Dict[str, Any]]:
    """桌面端设置页「外接 AI 助手」用：检查国内 5 + 国外 3 客户端的接入状态并附带可复制配置。"""
    import tomllib
    default_entry = server_entry()
    rows: List[Dict[str, Any]] = []
    for client in UI_CLIENTS:
        meta = CLIENT_META[client]
        path = config_path(client, "user")
        installed = False
        stale = False
        if path.is_file():
            try:
                raw = path.read_text(encoding="utf-8")
                if client in TOML_CLIENTS:
                    doc = tomllib.loads(raw)
                    servers = doc.get("mcp_servers")
                else:
                    doc = json.loads(raw)
                    servers = doc.get("mcpServers") if isinstance(doc, dict) else None
                item = servers.get(SERVER) if isinstance(servers, dict) else None
                if isinstance(item, dict):
                    installed = True
                    stale = _entry_stale(item)
            except (OSError, ValueError):
                pass
        rows.append({
            "id": client,
            "label": LABELS[client],
            "region": meta["region"],
            "site_url": meta["site_url"],
            "path": str(path),
            "detected": _client_detected(client, path),
            "installed": installed,
            "stale": stale,
            "setup_tip": meta["setup_tip"],
            "command": f"mediar mcp install --client {client}",
            "snippet": snippet(client, default_entry),
        })
    return rows


def recorded_clients() -> List[Dict[str, Any]]:
    """mediar doctor 用：每条 {client, scope, path, command, stale}，stale 是命令或 mediar.py 不在了。"""
    rows = []
    for key, r in sorted(load_records()["clients"].items()):
        cmd = r.get("command") or ""
        script = next((a for a in r.get("args") or [] if a.endswith("mediar.py")), None)
        stale = bool(cmd) and (not os.path.exists(cmd) or (script is not None and not os.path.exists(script)))
        rows.append({"key": key, **r, "stale": stale})
    return rows


# ---- 贾维斯 ----

def _urjarvis_cmd(urjarvis_cmd: Optional[str]) -> Optional[List[str]]:
    if urjarvis_cmd:
        return shlex.split(urjarvis_cmd, posix=os.name != "nt")
    found = shutil.which("dsh")   # 贾维斯底座命令行的程序名，不归 mediar 改
    return [found] if found else None


def _make_bundle():
    sys.path.insert(0, str(ROOT / "integrations" / "urjarvis"))
    try:
        import make_bundle
    finally:
        sys.path.pop(0)
    return make_bundle


def urjarvis_bundle(out: Path, hub: str, extra: List[str]) -> Dict[str, Any]:
    if [a for a in extra if a not in ("--launch", "auto", "--studio-only")]:
        raise ClientConfigError("贾维斯接入包只认 -- --launch auto（连编辑器桌面版）；别的 mediar mcp 参数写不进可分发的接入包")
    mb = _make_bundle()
    if out.exists():
        shutil.rmtree(out)
    return mb.build(str(out), hub=hub, dist=True, mode="mcp", studio_only="--launch" not in extra)


def _run_urjarvis(cmd: List[str], args: List[str]) -> subprocess.CompletedProcess:
    try:
        return subprocess.run([*cmd, *args], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=900)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise ClientConfigError(f"起不来贾维斯（{' '.join(cmd)}）：{e}")


def install_urjarvis(*, profile: Optional[str], hub: Optional[str], extra: List[str], print_only: bool, urjarvis_cmd: Optional[str]) -> Dict[str, Any]:
    if not profile:
        raise ClientConfigError("urjarvis 要给 --profile <名字>：装进贾维斯的哪个 profile（没有会新建）。贾维斯桌面版由桌面版自己的插件页装。")
    hub = (hub or "").rstrip("/")
    if not hub:
        raise ClientConfigError("不知道 Hub 地址：先 mediar auth login --hub <地址>，或者加 --hub <地址>。贾维斯接入包总是按 mediar 账号的订阅放行。")
    out = config_path("urjarvis")
    cmd = _urjarvis_cmd(urjarvis_cmd)
    add = ["plugin", "--profile", profile, "add", str(out)]
    if print_only:
        tmp = Path(tempfile.mkdtemp(prefix="urjarvis-mediar-"))
        try:
            urjarvis_bundle(tmp / "urjarvis-mediar", hub, extra)
            patch = (tmp / "urjarvis-mediar" / "cordis.patch.yml").read_text(encoding="utf-8")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        return {"client": "urjarvis", "printed": patch, "path": str(out), "command": " ".join([*(cmd or ["<贾维斯命令行>"]), *add])}
    r = urjarvis_bundle(out, hub, extra)
    if not cmd:
        raise ClientConfigError(f"接入包生成在 {out}，但没找到贾维斯命令行。用 --urjarvis-cmd 指定贾维斯命令行怎么起再装一次，或者在贾维斯桌面版的插件页里添加这个目录")
    p = _run_urjarvis(cmd, add)
    if p.returncode != 0:
        raise ClientConfigError(f"贾维斯 plugin add 没成功（退出码 {p.returncode}）：{(p.stderr or p.stdout).strip()[-800:]}")
    _record(f"urjarvis:{profile}", {"client": "urjarvis", "scope": profile, "path": str(out), "command": "", "args": r["args"],
                                    "hub": hub, "installed_at": time.time()})
    warn = None
    if not current("core") and not shutil.which("mediar"):   # 接入包按这两处找 mediar（make_bundle.runtime_js）
        warn = (f"这台电脑的 {mediar_home()} 里没装 mediar 运行时，PATH 里也没有 mediar 命令：贾维斯里看不到 mediar 的工具，"
                "右栏写「需要安装 mediar 运行时」。装好运行时或者把 mediar 的 bin/ 放进 PATH 以后重开贾维斯。")
    return {"client": "urjarvis", "path": str(out), "profile": profile, "changed": True, "backup": None, "warning": warn}


def uninstall_urjarvis(*, profile: Optional[str], urjarvis_cmd: Optional[str]) -> Dict[str, Any]:
    if not profile:
        raise ClientConfigError("urjarvis 要给 --profile <名字>：从贾维斯的哪个 profile 删")
    cmd = _urjarvis_cmd(urjarvis_cmd)
    if not cmd:
        raise ClientConfigError("没找到贾维斯命令行（用 --urjarvis-cmd 指定贾维斯命令行怎么起）")
    p = _run_urjarvis(cmd, ["plugin", "--profile", profile, "remove", _make_bundle().NAME])
    if p.returncode != 0:
        raise ClientConfigError(f"贾维斯 plugin remove 没成功（退出码 {p.returncode}）：{(p.stderr or p.stdout).strip()[-800:]}")
    _record(f"urjarvis:{profile}", None)
    return {"client": "urjarvis", "profile": profile, "changed": True, "backup": None}


# ---- Claude Code 的技能 ----
# skills/<名>/ 整个目录拷进 Claude Code 的技能目录。拷过去的目录里放一个标记文件，记着拷的时候的内容摘要：
# 没有标记的同名目录（别人的）不碰；有标记但内容和摘要对不上（创作者自己改过）不覆盖、不删。

SKILL_MARK = ".mediar-skill.json"


def skills_dir(scope: str = "user", project_dir: Optional[str] = None) -> Path:
    """project 装进项目的 .claude/skills；user 和 local 装进用户级的（Claude Code 没有只给一个项目、又不进项目目录的技能位置）。"""
    if scope == "project":
        return Path(project_dir or os.getcwd()).resolve() / ".claude" / "skills"
    cfg = os.environ.get("CLAUDE_CONFIG_DIR")
    return (Path(cfg).expanduser() if cfg else Path.home() / ".claude") / "skills"


def source_skills(root: Path = ROOT) -> Dict[str, Path]:
    base = Path(root) / "skills"
    return {d.name: d for d in sorted(base.iterdir()) if (d / "SKILL.md").is_file()} if base.is_dir() else {}


def _digest(d: Path) -> str:
    h = hashlib.sha256()
    for f in sorted(p for p in d.rglob("*") if p.is_file() and p.name != SKILL_MARK and "__pycache__" not in p.parts):
        h.update(f.relative_to(d).as_posix().encode("utf-8") + b"\0")
        h.update(f.read_bytes() + b"\0")
    return h.hexdigest()


def _mark(d: Path) -> Optional[Dict[str, Any]]:
    try:
        m = json.loads((d / SKILL_MARK).read_text(encoding="utf-8"))
        return m if isinstance(m, dict) and m.get("sha256") else None
    except (OSError, ValueError):
        return None


def _ours_untouched(d: Path) -> bool:
    m = _mark(d)
    return bool(m) and _digest(d) == m["sha256"]


def sync_skills(dest: Path, root: Path = ROOT) -> Dict[str, List[str]]:
    """把 root/skills 里的技能同步到 dest。返回 {installed, updated, same, removed, foreign, modified}：
    foreign 是 dest 里同名、不是 mediar 装的（没动）；modified 是 mediar 装的、被改过的（没覆盖也没删）。"""
    out: Dict[str, List[str]] = {k: [] for k in ("installed", "updated", "same", "removed", "foreign", "modified")}
    src = source_skills(root)
    dest.mkdir(parents=True, exist_ok=True)
    for name, sdir in src.items():
        target = dest / name
        want = _digest(sdir)
        if target.exists():
            if not _mark(target):
                out["foreign"].append(name)
                continue
            if not _ours_untouched(target):
                out["modified"].append(name)
                continue
            if _mark(target)["sha256"] == want:
                out["same"].append(name)
                continue
        tmp = dest / f".{name}.mediar-tmp-{os.getpid()}"
        if tmp.exists():
            shutil.rmtree(tmp)
        shutil.copytree(sdir, tmp, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        (tmp / SKILL_MARK).write_text(json.dumps({"sha256": want, "source": "mediar", "installed_at": int(time.time())},
                                                 ensure_ascii=False) + "\n", encoding="utf-8")
        existed = target.exists()
        if existed:
            shutil.rmtree(target)
        os.replace(tmp, target)
        out["updated" if existed else "installed"].append(name)
    for d in sorted(dest.iterdir()):
        if d.is_dir() and d.name not in src and _mark(d):
            if _ours_untouched(d):
                shutil.rmtree(d)
                out["removed"].append(d.name)
            else:
                out["modified"].append(d.name)
    return out


def remove_skills(dest: Path) -> Dict[str, List[str]]:
    """删 dest 里 mediar 装的、没改过的技能。"""
    out: Dict[str, List[str]] = {"removed": [], "modified": []}
    if dest.is_dir():
        for d in sorted(dest.iterdir()):
            if d.is_dir() and _mark(d):
                if _ours_untouched(d):
                    shutil.rmtree(d)
                    out["removed"].append(d.name)
                else:
                    out["modified"].append(d.name)
    return out


def refresh_skills(root: Path) -> List[Dict[str, Any]]:
    """mediar update、mediar runtime use core 以后：装过技能的 Claude Code 都同步成 root（新版本目录）里的技能。"""
    done, seen = [], set()
    for r in load_records()["clients"].values():
        d = r.get("skills_dir")
        if r.get("client") == "claude-code" and d and d not in seen:   # user 和 local 共用一个技能目录：只同步一次
            seen.add(d)
            try:
                done.append({"dir": d, **sync_skills(Path(d), root)})
            except OSError as e:
                done.append({"dir": d, "error": str(e)})
    return done


# ---- 入口 ----

def install(client: str, *, scope: str = "user", project_dir: Optional[str] = None, extra: Optional[List[str]] = None,
            hub: Optional[str] = None, print_only: bool = False, profile: Optional[str] = None,
            urjarvis_cmd: Optional[str] = None, skills: bool = True) -> Dict[str, Any]:
    """装进一个客户端。返回 {client, path, changed, backup[, skills, skills_dir]} 或 --print 时 {client, path, printed}。
    skills：Claude Code 顺带装 mediar 的技能（skills/*，sync_skills）。"""
    extra = list(extra or [])
    if client == "urjarvis":
        return install_urjarvis(profile=profile, hub=hub, extra=extra, print_only=print_only, urjarvis_cmd=urjarvis_cmd)
    path = config_path(client, scope, project_dir)
    proj = local_project_key(project_dir) if scope == "local" else None
    entry = server_entry(extra, hub)
    sdir = skills_dir(scope, project_dir) if client == "claude-code" and skills else None
    if print_only:
        return {"client": client, "path": str(path), "printed": snippet(client, entry, proj), "project": proj,
                "skills_dir": str(sdir) if sdir else None, "skills": {"installed": list(source_skills())} if sdir else None}
    old = path.read_text(encoding="utf-8") if path.is_file() else None
    new = render(client, old, entry, path, proj)
    w = write_config(path, new)
    synced = sync_skills(sdir) if sdir else None
    _record(_record_key(client, scope, path, proj), {"client": client, "scope": scope, "path": str(path), "command": entry["command"],
                                                    "args": entry["args"], "installed_at": time.time(),
                                                    **({"project": proj} if proj else {}), **({"skills_dir": str(sdir)} if sdir else {})})
    return {"client": client, "path": str(path), "project": proj, **w, "skills": synced, "skills_dir": str(sdir) if sdir else None}


def _record_key(client: str, scope: str, path: Path, project: Optional[str]) -> str:
    return f"{client}:{scope}:{path}" + (f"#{project}" if project else "")


def _remove_skills_unless_shared(sdir: Path, key: str) -> Dict[str, Any]:
    """卸掉一处时删它装的技能；同一个技能目录还有别处在用（比如 user 和 local 都装了）就留着。"""
    others = [k for k, r in load_records()["clients"].items() if k != key and r.get("skills_dir") == str(sdir)]
    if others:
        return {"removed": [], "modified": [], "kept": True}
    return remove_skills(sdir)


def uninstall(client: str, *, scope: str = "user", project_dir: Optional[str] = None, profile: Optional[str] = None,
              urjarvis_cmd: Optional[str] = None) -> Dict[str, Any]:
    if client == "urjarvis":
        return uninstall_urjarvis(profile=profile, urjarvis_cmd=urjarvis_cmd)
    path = config_path(client, scope, project_dir)
    proj = local_project_key(project_dir) if scope == "local" else None
    key = _record_key(client, scope, path, proj)
    gone = _remove_skills_unless_shared(skills_dir(scope, project_dir), key) if client == "claude-code" else None
    if not path.is_file():
        _record(key, None)
        return {"client": client, "path": str(path), "project": proj, "changed": False, "backup": None, "skills": gone}
    old = path.read_text(encoding="utf-8")
    w = write_config(path, render(client, old, None, path, proj))
    _record(key, None)
    return {"client": client, "path": str(path), "project": proj, **w, "skills": gone}
