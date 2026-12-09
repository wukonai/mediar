"""本机语音识别：口播录好了却没有逐词时间、也没有字幕时，用「拆参考视频」扩展（faster-whisper）转写出逐词时间。

- 只在本机跑；声音不出本机。转写结果（字和时间）缓存在工作区的 ``transcripts/``：同一个文件（路径、大小、修改时间都没变）不重转。
- 用哪个 Python：``MEDIAR_RESEARCH_PYTHON``（自己装了 numpy、Pillow、faster-whisper 的）→ 拆参考视频扩展
  （``mediar ext install research``）→ 开发版再找本机装了这几个包的 Python。拆参考视频（``dissect_reference_video``）用同一套。
- 转不了（扩展没装、Python 对不上、缺 VC++ 运行库、转写出错）不抛异常，返回 ``{"ok": False, "code", "reason"}``，
  由调用方告诉 agent 怎么办。
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from studio import ffmpeg_compat

LAUNCHER = Path(__file__).resolve().parent / "research" / "launch.py"
# 缓存的格式变了就改这个号，旧缓存自然不再命中
CACHE_VERSION = "1"


class ResearchUnavailable(Exception):
    """扩展用不了：``code`` 是 missing / python / vc_runtime / unsupported，``reason`` 是给人看的原因。"""

    def __init__(self, code: str, reason: str) -> None:
        super().__init__(reason)
        self.code = code
        self.reason = reason


def _has_pkgs(py: str) -> bool:
    return subprocess.run([py, "-c", "import numpy, PIL, faster_whisper"], capture_output=True).returncode == 0


def research_python() -> Tuple[str, str, Dict[str, str], str]:
    """跑 ``studio/research/launch.py`` 的 Python：返回 (python, site 目录或 "-", 环境变量, 来源)。

    来源是 "env"（``MEDIAR_RESEARCH_PYTHON``）、"extension"（扩展）、"local"（开发版找到的本机 Python）。
    都没有时抛 :class:`ResearchUnavailable`。
    """
    from studio import _build
    from studio import extensions as studio_ext

    env = dict(os.environ)
    own = os.environ.get("MEDIAR_RESEARCH_PYTHON", "").strip()
    if own and os.path.isfile(own) and _has_pkgs(own):
        return own, "-", env, "env"
    try:
        rr = studio_ext.research_runtime()
    except studio_ext.ExtensionError as e:
        rr = {"ok": False, "code": e.code, "reason": str(e)}
    if rr.get("ok"):
        if not env.get("MEDIAR_WHISPER_MODEL", "").strip():
            env["MEDIAR_WHISPER_MODEL"] = rr["model"]
        return rr["python"], rr["site"], env, "extension"
    if not _build.RELEASE:   # 开发机上自己装了这几个包的 Python
        for cand in [sys.executable, "/opt/homebrew/bin/python3.14", shutil.which("python3.14"), shutil.which("python3.12"),
                     shutil.which("python3.11"), shutil.which("python3")]:
            if cand and os.path.isfile(str(cand)) and _has_pkgs(str(cand)):
                return str(cand), "-", env, "local"
    code = str(rr.get("code") or "missing")
    raise ResearchUnavailable(code if code in ("python", "vc_runtime", "unsupported") else "missing",
                              str(rr.get("reason") or "拆参考视频扩展没装"))


def default_cache_dir() -> Path:
    """转写缓存放工作区的 ``transcripts/``（不往创作者的素材旁边写）。"""
    from studio.workspace import get_workspace
    return get_workspace() / "transcripts"


def _cache_key(media: Path, language: str) -> str:
    st = media.stat()
    raw = f"{CACHE_VERSION}|{media.resolve()}|{st.st_size}|{st.st_mtime_ns}|{language}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:20]


def _read_cache(p: Path) -> Optional[Dict[str, Any]]:
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if isinstance(doc, dict) and isinstance(doc.get("words"), list) and doc["words"]:
        return doc
    return None


def transcribe(media: Any, *, cache_dir: Optional[Path] = None, language: str = "zh", max_s: float = 1800.0) -> Dict[str, Any]:
    """把一段口播（视频或声音文件）转写成逐词时间。

    成功：``{"ok": True, "words": [{text, start, end}], "segments": [{start, end, text}], "cached": bool,
    "cache": 缓存文件, "python_source": env / extension / local}``。
    转不了：``{"ok": False, "code": missing / python / vc_runtime / unsupported / no_audio / failed, "reason": …}``。
    只转前 ``max_s`` 秒。
    """
    src = Path(str(media)).expanduser()
    if not src.is_file():
        return {"ok": False, "code": "no_audio", "reason": f"文件不存在：{src.name}"}
    cdir = Path(cache_dir) if cache_dir else default_cache_dir()
    cache = cdir / f"{_cache_key(src, language)}.words.json"
    hit = _read_cache(cache)
    if hit:
        return {"ok": True, "words": hit["words"], "segments": hit.get("segments") or [], "cached": True,
                "cache": str(cache), "python_source": hit.get("python_source")}
    try:
        py, site_dir, env, source = research_python()
    except ResearchUnavailable as e:
        return {"ok": False, "code": e.code, "reason": e.reason}

    with tempfile.TemporaryDirectory(prefix="mediar_asr_") as td:
        wav = Path(td) / "voice_16k.wav"
        r = ffmpeg_compat.run(
            ["ffmpeg", "-v", "error", "-y", "-i", str(src), "-t", f"{float(max_s):.3f}", "-vn", "-ac", "1", "-ar", "16000",
             "-c:a", "pcm_s16le", str(wav)],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
        if r.returncode != 0 or not wav.is_file() or wav.stat().st_size <= 44:
            return {"ok": False, "code": "no_audio", "reason": f"从 {src.name} 里取不出声音"}
        secs = max(1.0, (wav.stat().st_size - 44) / 32000.0)
        cmd = [py, *(["-I"] if site_dir != "-" else []), "-X", "utf8", str(LAUNCHER), site_dir,
               "--transcribe", str(wav), language]
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", env=env,
                               timeout=max(180.0, secs * 4.0))
        except subprocess.TimeoutExpired:
            return {"ok": False, "code": "failed", "reason": f"转写超时（{src.name}，{secs:.0f} 秒的声音）"}
    out = (p.stdout or "").strip().splitlines()
    doc: Any = None
    if p.returncode == 0 and out:
        try:
            doc = json.loads(out[-1])
        except ValueError:
            doc = None
    if not isinstance(doc, dict) or not doc.get("words"):
        tail = ((p.stderr or "").strip().splitlines() or [""])[-1][:200]
        why = f"：{tail}" if tail else ("：没认出字" if p.returncode == 0 else "")
        return {"ok": False, "code": "failed", "reason": f"转写没成功{why}"}
    rec = {"media": src.name, "language": language, "python_source": source,
           "words": doc["words"], "segments": doc.get("segments") or []}
    try:
        cdir.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass   # 缓存写不进去只是下次要重转
    return {"ok": True, "words": rec["words"], "segments": rec["segments"], "cached": False, "cache": str(cache),
            "python_source": source}
