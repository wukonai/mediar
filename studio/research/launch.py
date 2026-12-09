"""起拆参考视频（dissect.py）的启动器：`python -I -X utf8 launch.py <扩展的 site 目录或 -> <dissect.py 的参数…>`。

- 给了 site 目录（`mediar ext install research` 装的，studio/extensions.py）：放到 sys.path 最前面。Windows 的 embeddable
  Python 有 ._pth，不认 PYTHONPATH，所以在这里插；目录里的 .pth 照常处理。
- 扩展没装 PyAV、huggingface_hub（packaging/research_lock.py 的 SKIP）：faster-whisper 在模块顶上 import 它们，真用到的地方
  dissect 走不到（音频是 mediar 的 ffmpeg 解好的数组，模型按目录加载）。没有时放占位模块，万一用到了报清楚的错。
  自己装了 faster-whisper 全套的 Python（MEDIAR_RESEARCH_PYTHON）能 import 到真的，就不放。
- Windows 上扩展带的微软 VC++ 运行库（site 旁边的 vcrt/，msvcp140*.dll）用 os.add_dll_directory 加进 DLL 搜索范围：
  Python 加载 .pyd 时先找 .pyd 所在目录、Python 所在目录、加进来的目录，最后才是 System32，所以系统没装或装的太旧都用这一份。
只用标准库。
"""
import os
import runpy
import site
import sys
import types

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
OPTIONAL = {
    "av": "PyAV（拆参考视频扩展没装：音频由 mediar 的 ffmpeg 解好再交给 faster-whisper）",
    "huggingface_hub": "huggingface_hub（拆参考视频扩展没装：模型按目录加载，不从网上按名字下）",
}


def _placeholder(name: str, what: str) -> types.ModuleType:
    mod = types.ModuleType(name)
    mod.__mediar_placeholder__ = True

    def __getattr__(attr):
        if attr.startswith("__"):
            raise AttributeError(attr)
        raise ImportError(f"{name}.{attr} 用不了：{what}")

    mod.__getattr__ = __getattr__
    return mod


_DLL_DIRS = []


def prepare(site_dir: str) -> None:
    if site_dir and site_dir != "-":
        sys.path.insert(0, site_dir)
        site.addsitedir(site_dir)   # 已经在 sys.path 里就不再加，只处理里面的 .pth
        vcrt = os.path.join(os.path.dirname(os.path.abspath(site_dir)), "vcrt")
        if sys.platform == "win32" and os.path.isdir(vcrt):
            _DLL_DIRS.append(os.add_dll_directory(vcrt))   # 留着引用：关掉就从搜索范围里拿掉了
    if ROOT not in sys.path:
        sys.path.insert(1 if site_dir and site_dir != "-" else 0, ROOT)
    for name, what in OPTIONAL.items():
        try:
            __import__(name)
        except ImportError:
            sys.modules[name] = _placeholder(name, what)


def check(model_dir: str) -> None:
    """装完的自检（studio/extensions.py）：拆参考视频要的包都能 import、VAD 能起来、模型能加载，打一行 JSON。"""
    import json

    import ctranslate2
    import numpy
    import onnxruntime
    import PIL
    import faster_whisper
    from faster_whisper.vad import get_vad_model

    get_vad_model()
    if model_dir and model_dir != "-":
        faster_whisper.WhisperModel(model_dir, device="cpu", compute_type="int8", cpu_threads=2)
    print(json.dumps({"numpy": numpy.__version__, "pillow": PIL.__version__, "faster_whisper": faster_whisper.__version__,
                      "ctranslate2": ctranslate2.__version__, "onnxruntime": onnxruntime.__version__,
                      "placeholders": sorted(n for n in OPTIONAL if getattr(sys.modules.get(n), "__mediar_placeholder__", False))}))


def transcribe(wav: str, language: str) -> None:
    """口播转写（studio/transcribe.py）：16 kHz 单声道 WAV → 一行 JSON {"words": [{text, start, end}], "segments": [{start, end, text}]}。
    模型目录照拆参考视频的找法（MEDIAR_WHISPER_MODEL → 扩展装的 → MEDIAR_HOME/models/whisper-small）。"""
    import json
    import wave

    import numpy as np
    from studio.research.dissect import _get_whisper

    with wave.open(wav, "rb") as wf:
        raw = wf.readframes(wf.getnframes())
    audio = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    zh = (language or "").lower().startswith("zh")
    segs, _info = _get_whisper().transcribe(
        audio,
        language=language or None,
        word_timestamps=True,
        vad_filter=True,
        beam_size=3,
        initial_prompt="以下是简体中文口播，请准确输出标点与数字。" if zh else None,
    )
    hall = ("请准确输出标点与数字", "以下是简体中文口播")
    words, rows = [], []
    for s in segs:
        txt = (s.text or "").strip()
        if not txt or any(h in txt for h in hall):
            continue
        rows.append({"start": round(float(s.start), 3), "end": round(float(s.end), 3), "text": txt})
        for w in s.words or []:
            wt = (w.word or "").strip()
            if wt:
                words.append({"text": wt, "start": round(float(w.start), 3), "end": round(float(w.end), 3)})
    print(json.dumps({"words": words, "segments": rows}, ensure_ascii=False))


def main() -> None:
    if len(sys.argv) < 2:
        sys.exit("用法：launch.py <site 目录或 -> <dissect.py 的参数…>；launch.py <site 目录> --check <模型目录或 ->；"
                 "launch.py <site 目录或 -> --transcribe <16k WAV> <语言>")
    prepare(sys.argv[1])
    if sys.argv[2:3] == ["--check"]:
        check(sys.argv[3] if len(sys.argv) > 3 else "-")
        return
    if sys.argv[2:3] == ["--transcribe"]:
        transcribe(sys.argv[3], sys.argv[4] if len(sys.argv) > 4 else "zh")
        return
    script = os.path.join(HERE, "dissect.py")
    sys.argv = [script] + sys.argv[2:]
    runpy.run_path(script, run_name="__main__")


if __name__ == "__main__":
    main()
