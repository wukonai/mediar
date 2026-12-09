"""给客服排查用的记录（开发文档 C-7，命令在 scripts/mediar.py：`mediar logs`、`mediar support-bundle`）。

support-bundle 打一个 zip，只放白名单里的东西：
  README.txt        里面有什么、故意没放什么
  doctor.json       mediar doctor --json 的内容（运行时、二进制从哪找到的、登录状态、工作区、接过的客户端）
  versions.json     mediar / Python / 系统版本、按需目录里装的组件和版本、编辑器命令行报的版本
  runtime.json      mediar runtime list --json 的内容
  logs/<n>/…        记录目录里认识的几个文件，只取最后一段：工具调用、编辑器调用、桌面版日志、
                    state.json（去掉每个元素的文字，只留个数）、account.json（去掉等确认的验证码）

**不放**：MEDIAR_HOME/auth/（会话、租约、公钥）、任何 providers.json（模型的 key）、记录目录里别的文件（截的帧、
渲出来的图和视频、工程）。放进去的每个文件写之前都过一遍 scrub()：家目录换成 ~，会话令牌、Bearer、
"token" / "password" / "api_key" 这类字段的值、一次性免登录链接里的码都换成「<已去掉>」。
"""
import json
import os
import platform
import re
import subprocess
import sys
import time
import zipfile
from collections import deque
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

ROOT = Path(__file__).resolve().parents[1]
REDACTED = "<已去掉>"
TAIL_LINES = {"mediar_tool_calls.jsonl": 500, "mediar_paid_calls.jsonl": 300, "mediar_engine_calls.jsonl": 300, "mediar_frame_calls.jsonl": 100, "filmcraft_app.log": 2000}
JSON_FILES = ("state.json", "account.json")
MAX_FILE_BYTES = 2 * 1024 * 1024
# 字段名是这些（或以 _token、-api-key 这类结尾）的值一律当密钥
_SECRET_NAME = r"(?:[a-z0-9]+[_-])*(?:token|password|passwd|secret|api[_-]?key|apikey|authorization|cookie|device[_-]?code)"
_SECRET_KEY_RE = re.compile(r"(?i)^" + _SECRET_NAME + r"$")
_PATTERNS = [
    (re.compile(r'("' + _SECRET_NAME + r'"\s*:\s*)"[^"]*"', re.I), r'\1"' + REDACTED + '"'),
    (re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._~+/=-]{8,}"), r"\1 " + REDACTED),
    (re.compile(r"(#wl=)[A-Za-z0-9._~+/=-]+"), r"\1" + REDACTED),
    (re.compile(r"\b(sk-|mk_|mhub_|urj_session_)[A-Za-z0-9_-]{16,}"), r"\1" + REDACTED),
]


def mediar_home() -> Path:
    from studio.components import runtime_home
    return runtime_home().parent


def default_log_dir() -> Path:
    return mediar_home() / "logs"


def secrets() -> List[str]:
    """本机真在用的令牌：出现在哪儿都换掉（不靠字段名）。"""
    out = []
    try:
        from studio.auth import session as S
        sess = S.load_session() or {}
        if len(str(sess.get("token") or "")) >= 8:
            out.append(str(sess["token"]))
    except Exception:   # noqa: BLE001  读不到会话就只靠下面的规则
        pass
    return out


def scrub_patterns(text: str) -> str:
    """只按规则换：密钥字段的值、Bearer 后面的串、一次性链接的码、sk- / mhub_ 这类前缀的串。不碰路径。"""
    for pat, rep in _PATTERNS:
        text = pat.sub(rep, text)
    return text


def redact(obj: Any) -> Any:
    """写进本机记录之前用（工具调用记录的参数）：字段名像密钥的值换成「<已去掉>」，字符串再过一遍 scrub_patterns。

    agent 会把创作者自带的 API key 放在 configure_providers / synthesize_voice 的参数里，记录里不能有原文。
    """
    if isinstance(obj, dict):
        return {k: (REDACTED if _SECRET_KEY_RE.match(str(k)) and v not in (None, "") else redact(v)) for k, v in obj.items()}
    if isinstance(obj, list):
        return [redact(v) for v in obj]
    if isinstance(obj, str):
        return scrub_patterns(obj)
    return obj


def scrub(text: str, known: Optional[Iterable[str]] = None) -> str:
    for s in known if known is not None else secrets():
        text = text.replace(s, REDACTED)
    text = scrub_patterns(text)
    home = str(Path.home())
    if len(home) > 1:
        for form in (json.dumps(home)[1:-1], home, home.replace("\\", "/")):
            text = text.replace(form, "~")
    return text


def tail_lines(path: Path, n: int) -> List[str]:
    with open(path, encoding="utf-8", errors="replace") as f:
        return list(deque(f, maxlen=n))


def read_calls(log_dir: Optional[Path] = None, n: int = 20, errors_only: bool = False,
               name: str = "mediar_tool_calls.jsonl") -> List[Dict[str, Any]]:
    """最近 n 次工具调用（mediar_tool_calls.jsonl），旧的在前。name 换成 mediar_paid_calls.jsonl 是最近 n 次付费调用（开发文档 G-2）。"""
    p = Path(log_dir or default_log_dir()) / name
    if not p.is_file():
        return []
    rows = []
    for line in tail_lines(p, max(n * 20, 500) if errors_only else n):
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if isinstance(r, dict) and (not errors_only or r.get("ok") is False):
            rows.append(r)
    return rows[-n:]


def _summ_state(doc: Dict[str, Any]) -> Dict[str, Any]:
    out = {k: v for k, v in doc.items() if k != "elements"}
    if isinstance(doc.get("elements"), list):
        out["elements"] = f"{len(doc['elements'])} 个（文字没放进来）"
    return out


def _log_files(log_dir: Path) -> Dict[str, str]:
    """记录目录里认识的文件 → 要放进去的内容（已经截短，还没 scrub）。"""
    out = {}
    for name, n in TAIL_LINES.items():
        p = log_dir / name
        if p.is_file():
            out[name] = "".join(tail_lines(p, n))[-MAX_FILE_BYTES:]
    for name in JSON_FILES:
        p = log_dir / name
        if not p.is_file():
            continue
        try:
            doc = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            out[name] = f"读不了：{e}\n"
            continue
        if name == "state.json" and isinstance(doc, dict):
            doc = _summ_state(doc)
        if name == "account.json" and isinstance(doc, dict):
            doc = {k: v for k, v in doc.items() if k != "pending"}
        out[name] = json.dumps(doc, ensure_ascii=False, indent=1)[-MAX_FILE_BYTES:] + "\n"
    return out


def _editor_version() -> Optional[str]:
    try:
        from studio.runtime import resolve_filmcraft_cli
        cli = resolve_filmcraft_cli()
        if not cli:
            return None
        p = subprocess.run([cli, "--version"], capture_output=True, text=True, timeout=20, encoding="utf-8", errors="replace")
        return (p.stdout or p.stderr).strip()[:200]
    except Exception as e:   # noqa: BLE001  体检里另有编辑器在不在，这里只是顺手问版本
        return f"问不到：{e}"


def versions() -> Dict[str, Any]:
    from studio import _build, components as C
    core = C.current("core")
    try:   # 安装包里带的（packaging/build.py 写的）：正在跑的这份代码是哪个版本、哪个提交
        built = json.loads((ROOT / "MEDIAR_CORE.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        built = None
    comps = {}
    for c in (C.load_manifest().get("components") or []):
        cur = C.current(c["name"])
        if cur:
            comps[c["name"]] = {"version": cur.get("version"), "sha256": cur.get("sha256"), "installed_at": cur.get("installed_at")}
    git = None
    if not core and not built and (ROOT / ".git").exists():
        try:
            git = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--short", "HEAD"], capture_output=True, text=True, timeout=10).stdout.strip() or None
        except (OSError, subprocess.TimeoutExpired):
            git = None
    return {"mediar": (built or core or {}).get("version") or "开发目录", "git": (built or {}).get("commit") or git, "release": bool(_build.RELEASE),
            "python": sys.version.split()[0], "platform": platform.platform(), "machine": platform.machine(),
            "components": comps, "editor_cli": _editor_version()}


README = """mediar 排查包（mediar support-bundle 生成，{when}）

里面有：
  doctor.json    运行时体检、登录状态（只有账号名和套餐，没有令牌）、工作区、接过 mediar 的客户端
  versions.json  mediar、Python、系统、按需装的组件和编辑器的版本
  runtime.json   每个组件装没装、装在哪
  logs/          记录目录里最后一段工具调用和编辑器日志（{dirs}）

故意没放：登录凭据（MEDIAR_HOME/auth/ 整个目录）、模型的 key（providers.json）、截的帧、图片、视频、工程文件。
家目录写成 ~，令牌、密码、一次性链接里的码都换成「{redacted}」。发给客服前可以自己打开看一遍。
"""


def build(out: Path, log_dirs: Optional[List[Path]] = None, doctor: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """打 zip，返回 {path, size, files}。doctor 是 mediar doctor --json 的那份（命令行算好传进来）。"""
    from studio import installer
    known = secrets()
    dirs = [Path(d) for d in (log_dirs or [default_log_dir()])]
    entries: Dict[str, str] = {}
    entries["doctor.json"] = json.dumps(doctor or {}, ensure_ascii=False, indent=1) + "\n"
    entries["versions.json"] = json.dumps(versions(), ensure_ascii=False, indent=1) + "\n"
    try:
        entries["runtime.json"] = json.dumps(installer.rows(), ensure_ascii=False, indent=1) + "\n"
    except Exception as e:   # noqa: BLE001  清单坏了 doctor.json 里有，这里写明就行
        entries["runtime.json"] = json.dumps({"error": str(e)}, ensure_ascii=False) + "\n"
    shown = []
    for i, d in enumerate(dirs, 1):
        files = _log_files(d) if d.is_dir() else {}
        shown.append(f"{i}：{d}" + ("" if files else "（没有记录）"))
        for name, text in files.items():
            entries[f"logs/{i}/{name}"] = text
    entries["README.txt"] = README.format(when=time.strftime("%Y-%m-%d %H:%M"), dirs="；".join(shown), redacted=REDACTED)
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".part")
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
        for name, text in entries.items():
            z.writestr("mediar-support/" + name, scrub(text, known))
    os.replace(tmp, out)
    return {"path": str(out), "size": out.stat().st_size, "files": sorted(entries)}
