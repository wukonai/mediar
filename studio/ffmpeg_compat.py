"""调 ffmpeg / ffprobe / node 的地方都经这里（开发文档 R-2、R-4 的准备，决策记录 #109）。

做三件事，用的 ffmpeg 什么都有时命令原样不动（开发机和 CI 上装的是带 GPL 的 ffmpeg，出片和原来一个字节都不差）：

1. 找二进制：命令写的是裸的 `ffmpeg` / `ffprobe` 时换成 `studio.runtime` 找到的那个（环境变量 → 安装包 → `mediar runtime install`
   装的 → 系统），不然装进 `MEDIAR_HOME/runtime/` 的 LGPL 版永远用不上。
2. 换编码器：命令里有 `-c:v libx264`，而这个 ffmpeg 没有 libx264（LGPL 版）或 `MEDIAR_ALLOW_GPL_X264=0` 时，换成
   `runtime.detect_h264_encoder()` 挑的（macOS VideoToolbox → Windows Media Foundation → OpenH264），去掉 x264 专用的
   `-crf` / `-preset` / `-tune` / `-x264-params`。
3. 换滤镜：`eq`（亮度、对比度、饱和度、伽马）在 FFmpeg 里要 `--enable-gpl` 才有。这个 ffmpeg 没有 `eq` 时，把写死数值的
   `eq=...` 换成 `format`（eq 收的同一张像素格式表）+ `lut`（都是 LGPL），查找表照 libavfilter/vf_eq.c 一个值一个值地算
   （参数先按 av_clipf 截范围、变 float；没有伽马时是 mplayer 的整数算法，有伽马时查浮点表）。容器里 FFmpeg 6.1 实测：
   7 种输入像素格式 × 用到的全部 eq，输出和 eq 逐字节一样（scripts/ci/test_ffmpeg_compat.py）。

起 node（Chrome 渲染脚本）时把找到的 ffmpeg、要用的 H.264 参数、Chrome 写进子进程的环境变量
（`MEDIAR_FFMPEG_BIN`、`MEDIAR_H264_ARGS`、`MEDIAR_CHROME_BIN`），两个 .mjs 读它们。

用法：把 `subprocess.run(cmd, ...)` 换成 `ffmpeg_compat.run(cmd, ...)`（`Popen`、`check_output` 同理）；cmd 不是这三样的原样执行。
"""
from __future__ import annotations

import json
import os
import re
import struct
import subprocess
from typing import Any, Dict, List, Optional, Sequence

_X264_ONLY = {"-crf", "-preset", "-tune", "-x264-params", "-x264opts"}
_FILTER_OPTS = {"-vf", "-filter:v", "-filter_complex", "-lavfi", "-af", "-filter:a"}
_info_cache: Dict[str, Dict[str, Any]] = {}


def _base(cmd0: str) -> str:
    b = os.path.basename(str(cmd0)).lower()
    return b[:-4] if b.endswith(".exe") else b


def resolve(name: str) -> Optional[str]:
    """ffmpeg / ffprobe / node 的路径（studio.runtime 的找法）；找不到返回 None。"""
    from studio import runtime
    fn = {"ffmpeg": runtime.resolve_ffmpeg, "ffprobe": runtime.resolve_ffprobe, "node": runtime.resolve_node}.get(name)
    try:
        return fn() if fn else None
    except Exception:   # 找法本身出错（坏的组件清单）时退回 PATH，不让出片停下
        return None


def info(ffmpeg_bin: Optional[str] = None) -> Dict[str, Any]:
    """这个 ffmpeg 有没有 libx264、eq，H.264 用什么参数。按路径缓存。"""
    ff = ffmpeg_bin or resolve("ffmpeg") or "ffmpeg"
    if ff in _info_cache:
        return _info_cache[ff]
    from studio import runtime
    try:
        r = subprocess.run([ff, "-hide_banner", "-filters"], capture_output=True, text=True, timeout=15)
        filters = {ln.split()[1] for ln in (r.stdout or "").splitlines() if len(ln.split()) > 2 and ln.startswith(" ") and "->" in ln}
    except (OSError, subprocess.SubprocessError):
        filters = set()
    encoders_listed = bool(runtime._probe_ffmpeg_encoders(ff).strip())
    # prefer_lgpl=False：有 libx264 就是它（和原来一样）；MEDIAR_VIDEO_ENCODER 指定了别的就用指定的
    enc = runtime.detect_h264_encoder(ff, prefer_lgpl=False)
    allow_x264 = os.environ.get("MEDIAR_ALLOW_GPL_X264", "1").strip() != "0"
    if enc.get("encoder") == "libx264" and not allow_x264:
        enc = runtime.detect_h264_encoder(ff, prefer_lgpl=True, allow_gpl_fallback=False)
    h264 = [a for a in _strip_pairs(enc.get("args") or [], {"-pix_fmt", "-colorspace"})]
    res = {"ffmpeg": ff, "filters": filters, "h264_encoder": enc.get("encoder"), "h264_args": h264,
           # 问不出编码器列表（ffmpeg 起不来）时不动命令，让 ffmpeg 自己报错
           "x264_ok": enc.get("encoder") == "libx264" or not encoders_listed,
           "eq_ok": (not filters) or ("eq" in filters)}
    _info_cache[ff] = res
    return res


def has_filter(name: str) -> bool:
    """这个 ffmpeg 有没有某个滤镜（问不出列表时当作有，让 ffmpeg 自己报错）。"""
    filters = info().get("filters") or set()
    return (not filters) or (name in filters)


def push_zoom_filter(*, width: int, height: int, fps: int, frames: int, start_zoom: str, end_zoom: str,
                     fx: float = 0.5, fy: float = 0.5) -> str:
    """推拉：每帧把一块随时间缩放的窗口拉满 ``width``×``height``（输入是放大好的整幅画面）。

    ``start_zoom`` / ``end_zoom`` 是相对输入画面的倍数（≥1，可以是式子），第 0 帧到第 ``frames`` 帧之间匀速变。
    有 perspective（GPL 版 ffmpeg）用它，亚像素插值；LGPL 版没有它，用 zoompan，先放大两倍再取窗口，减小取整造成的抖动。
    """
    if has_filter("perspective"):
        z = f"({start_zoom}+(({end_zoom})-({start_zoom}))*min(1,in/{frames}))"
        cx = f"max(W/(2*{z}),min(W-W/(2*{z}),W*{fx:.4f}))"
        cy = f"max(H/(2*{z}),min(H-H/(2*{z}),H*{fy:.4f}))"
        x0, x1 = f"{cx}-W/(2*{z})", f"{cx}+W/(2*{z})"
        y0, y1 = f"{cy}-H/(2*{z})", f"{cy}+H/(2*{z})"
        return (f"perspective=x0='{x0}':y0='{y0}':x1='{x1}':y1='{y0}':x2='{x0}':y2='{y1}':x3='{x1}':y3='{y1}'"
                f":interpolation=linear:eval=frame,scale={width}:{height}:flags=lanczos")
    z = f"({start_zoom}+(({end_zoom})-({start_zoom}))*min(1,on/{frames}))"
    zx = f"max(0,min(iw-iw/zoom,iw*{fx:.4f}-iw/zoom/2))"
    zy = f"max(0,min(ih-ih/zoom,ih*{fy:.4f}-ih/zoom/2))"
    return f"scale=iw*2:ih*2,zoompan=z='{z}':x='{zx}':y='{zy}':d=1:s={width}x{height}:fps={fps}"


class FfmpegCompatError(RuntimeError):
    """这个 ffmpeg 出不了 H.264（没有 libx264，也没有 VideoToolbox / Media Foundation / OpenH264；或不许用 libx264）。"""


def _strip_pairs(args: Sequence[str], opts: set) -> List[str]:
    out: List[str] = []
    skip = False
    for a in args:
        if skip:
            skip = False
            continue
        if a in opts:
            skip = True
            continue
        out.append(a)
    return out


# ------------------------------------------------------------------ eq → lutyuv

# 一个滤镜的开头（滤镜图开头、逗号、分号、]、空白之后）写的 eq=键=数值:键=数值...，后面是滤镜图结尾或下一个分隔符
_EQ_RE = re.compile(r"(?:^|(?<=[,;\]\s]))eq=((?:[a-z_]+=[-+0-9.]+)(?::[a-z_]+=[-+0-9.]+)*)(?=$|[,;\[\]\s])")


def _num(x: float) -> str:
    return repr(float(x))


# eq 收的像素格式（别的格式 ffmpeg 自动先转成其中一种）；换成 lutyuv 时前面加同一张表的 format，转换和 eq 一样
EQ_PIX_FMTS = "gray|yuv410p|yuv411p|yuv420p|yuv422p|yuv444p|yuva420p|yuva422p|yuva444p"


def _c_div(a: int, b: int) -> int:
    """C 的整数除法（向 0 取整）。"""
    q = abs(a) // abs(b)
    return q if (a >= 0) == (b >= 0) else -q


def _f32(x: float, lo: float, hi: float) -> float:
    """eq 用 av_clipf 收参数：截到范围、变成 float。"""
    return struct.unpack("f", struct.pack("f", min(max(x, lo), hi)))[0]


def _eq_plane(contrast: float, brightness: float, gamma: float) -> str:
    """eq 对一个平面做的事 → lutyuv 的表达式（8 位，val 0–255）。照 libavfilter/vf_eq.c：参数都不动时原样（val；lutyuv
    不写的那一路默认是 clipval，会截到 16–235，所以要写）；没有伽马、|对比度| < 7.9 时是 mplayer 的整数算法
    （x86 的 SSE2 版、C 版结果一样），不然查表（浮点，截断取整）。"""
    if contrast == 1.0 and brightness == 0.0 and gamma == 1.0:
        return "val"
    if gamma == 1.0 and abs(contrast) < 7.9:
        ci = int(contrast * 256 * 16)
        bi = _c_div(int(100.0 * brightness + 100.0) * 511, 200) - 128 - _c_div(ci, 32)
        return f"'clip(floor(val*{ci}/4096)+{bi},0,255)'"
    v = f"({_num(contrast)}*(val/255.0-0.5)+0.5+{_num(brightness)})"
    w = f"pow({v},{_num(1.0 / gamma)})"
    return f"'if(lte({v},0),0,if(gte({w},1),255,floor(256*{w})))'"


def eq_to_lutyuv(params: Dict[str, float]) -> Optional[str]:
    """eq 的参数（数值）→ 结果一样的 format + lutyuv（LGPL）；有不认识的参数（gamma_r 等）返回 None（不换）。
    亮度一路用 contrast / brightness / gamma，两路色度用 contrast = saturation（brightness 0、gamma 1）。"""
    if set(params) - {"contrast", "brightness", "saturation", "gamma"}:
        return None
    c = _f32(params.get("contrast", 1.0), -1000.0, 1000.0)
    b = _f32(params.get("brightness", 0.0), -1.0, 1.0)
    g = _f32(params.get("gamma", 1.0), 0.1, 10.0)
    s = _f32(params.get("saturation", 1.0), 0.0, 3.0)
    y, ch = _eq_plane(c, b, g), _eq_plane(s, 0.0, 1.0)
    fmt = f"format=pix_fmts={EQ_PIX_FMTS}"
    return fmt if y == ch == "val" else f"{fmt},lut=c0={y}:c1={ch}:c2={ch}:c3=val"


def rewrite_eq(graph: str) -> str:
    def sub(m: "re.Match[str]") -> str:
        try:
            params = {k: float(v) for k, v in (p.split("=", 1) for p in m.group(1).split(":"))}
        except ValueError:
            return m.group(0)
        rep = eq_to_lutyuv(params)
        return rep if rep is not None else m.group(0)
    return _EQ_RE.sub(sub, graph)


# ------------------------------------------------------------------ 命令改写

def _swap_x264(args: List[str], h264: List[str]) -> List[str]:
    out: List[str] = []
    i = 0
    while i < len(args):
        a = args[i]
        if a in ("-c:v", "-vcodec", "-codec:v") and i + 1 < len(args) and args[i + 1] == "libx264":
            out += h264
            i += 2
            continue
        out.append(a)
        i += 1
    if out == args:
        return args
    # 换过编码器才去掉 x264 专用的参数对（-crf / -preset 只有 x264 那一路输出会写；ProRes 那一路用 -qscale:v、-profile:v，不动）
    return _strip_pairs(out, _X264_ONLY)


def fix(cmd: Sequence[Any]) -> List[Any]:
    """改写一条命令（见模块说明）。不是 ffmpeg / ffprobe 的原样返回。"""
    cmd = list(cmd)
    if not cmd:
        return cmd
    name = _base(cmd[0])
    if name not in ("ffmpeg", "ffprobe"):
        return cmd
    if os.path.basename(str(cmd[0])) == str(cmd[0]):   # 裸名字才换，调用方给了路径就用它的
        cmd[0] = resolve(name) or cmd[0]
    if name == "ffprobe":
        return cmd
    inf = info(cmd[0])
    if not inf["x264_ok"] and "libx264" in (str(a) for a in cmd[1:]):
        if not inf["h264_args"]:
            why = "设了 MEDIAR_ALLOW_GPL_X264=0" if os.environ.get("MEDIAR_ALLOW_GPL_X264", "").strip() == "0" else "它没有 libx264"
            raise FfmpegCompatError(f"{cmd[0]} 出不了 H.264：{why}，也没有 VideoToolbox（macOS）/ Media Foundation（Windows）/ "
                                    "OpenH264。换一个带这些编码器的 ffmpeg（mediar runtime install ffmpeg），或设 MEDIAR_FFMPEG_BIN 指过去。")
        cmd = [cmd[0]] + _swap_x264([str(a) for a in cmd[1:]], inf["h264_args"])
    if not inf["eq_ok"]:
        cmd = [cmd[0]] + [rewrite_eq(str(cmd[i])) if str(cmd[i - 1]) in _FILTER_OPTS else cmd[i] for i in range(1, len(cmd))]
    return cmd


def child_env(env: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    """起 node 渲染脚本时用的环境变量：在 env（不给就是当前进程的）上补 MEDIAR_FFMPEG_BIN、MEDIAR_H264_ARGS、MEDIAR_CHROME_BIN。"""
    out = dict(os.environ if env is None else env)
    ff = resolve("ffmpeg")
    if ff and not out.get("MEDIAR_FFMPEG_BIN"):
        out["MEDIAR_FFMPEG_BIN"] = ff
    if ff:
        inf = info(ff)
        if not inf["x264_ok"] and inf["h264_args"] and not out.get("MEDIAR_H264_ARGS"):
            out["MEDIAR_H264_ARGS"] = json.dumps(inf["h264_args"])
    if not out.get("MEDIAR_CHROME_BIN") and not out.get("CHROME_BIN"):
        try:
            from studio import runtime
            ch = runtime.resolve_chrome()
            if isinstance(ch, dict):
                ch = ch.get("path")
            if ch:
                out["MEDIAR_CHROME_BIN"] = str(ch)
        except Exception:   # 找不到 Chrome 时让渲染脚本自己按它的候选找、报它自己的错
            pass
    return out


def _prep(cmd: Any, kwargs: Dict[str, Any]) -> Any:
    if isinstance(cmd, (list, tuple)) and cmd:
        name = _base(cmd[0])
        if name in ("ffmpeg", "ffprobe"):
            return fix(cmd)
        if name == "node":
            cmd = list(cmd)
            if os.path.basename(str(cmd[0])) == str(cmd[0]):
                cmd[0] = resolve("node") or cmd[0]
            kwargs["env"] = child_env(kwargs.get("env"))
            return cmd
    return cmd


def run(cmd: Any, *args: Any, **kwargs: Any) -> subprocess.CompletedProcess:
    cmd = _prep(cmd, kwargs)
    return subprocess.run(cmd, *args, **kwargs)


def Popen(cmd: Any, *args: Any, **kwargs: Any) -> subprocess.Popen:  # noqa: N802 照 subprocess 的名字
    cmd = _prep(cmd, kwargs)
    return subprocess.Popen(cmd, *args, **kwargs)


def check_output(cmd: Any, *args: Any, **kwargs: Any) -> Any:
    cmd = _prep(cmd, kwargs)
    return subprocess.check_output(cmd, *args, **kwargs)
