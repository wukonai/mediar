"""生成「拆参考视频」扩展的锁文件 studio/research/ext_lock.json（开发时跑，要联网、要 pip；装扩展的机器上不用 pip）。

锁文件里每个平台一组 wheel（文件名、PyPI 地址、sha256、大小、许可），加 whisper-small 模型的每个文件（Hugging Face 上
钉死到一个提交）。`mediar ext install research`（studio/extensions.py）照它下、核对 sha256、把 wheel 解进扩展目录。

Windows 上另记 VC_RUNTIME：ctranslate2、onnxruntime 链接的微软 VC++ 运行库（msvcp140.dll、msvcp140_1.dll），wheel 里不带，
mediar 自带的 embeddable Python 只带 vcruntime140*.dll。从 PyPI 的 msvc-runtime 包（原样打包微软签过名的可再发行文件）里只取
这两个，生成时核对：带微软的签名证书、版本 ≥ 14.40（onnxruntime 1.19 要）、它从 vcruntime140*.dll 调的函数 mediar 自带的
Python（packaging/components.json 的 python）里都有。真验签名在 CI 的 Windows 上（research_ext_real.py，Get-AuthenticodeSignature）。

只装 dissect 真用到的包（PINS），不装 SKIP 里的：每个装上的包 METADATA 里写的依赖（按目标平台算环境标记）要么也在 PINS，
要么在 SKIP 里写了为什么不装，不然这个脚本报错。SKIP 里的 av、huggingface_hub 在 studio/research/launch.py 里放占位模块。

用法：python3 -X utf8 packaging/research_lock.py [--work <下载缓存目录>] [--out studio/research/ext_lock.json]
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import re
import struct
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from email.parser import Parser
from pathlib import Path

try:
    from packaging.markers import Marker  # type: ignore
    from packaging.requirements import Requirement  # type: ignore
except ImportError:   # 系统 Python 没装 packaging 时用 pip 带的那份
    from pip._vendor.packaging.markers import Marker  # type: ignore
    from pip._vendor.packaging.requirements import Requirement  # type: ignore

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "studio" / "research" / "ext_lock.json"
PYTHON = "3.12"   # mediar 自带的 Python（组件清单的 python）

PINS = [
    "faster-whisper==1.2.1",
    "ctranslate2==4.9.1",
    "pyyaml==6.0.4",            # ctranslate2 要
    "tokenizers==0.23.3",
    "onnxruntime==1.19.2",      # faster-whisper 的 VAD；1.20 以后的 macOS 包只有 Apple 芯片、macOS 14 以上，Intel Mac 没有
    "numpy==2.5.5",
    "pillow==13.0.0",
    "tqdm==4.70.1",
    "colorama==0.4.6; platform_system == 'Windows'",   # tqdm 在 Windows 上要
]

SKIP = {
    "av": "faster-whisper 只在 decode_audio 里用 PyAV 解音频文件；dissect 把 mediar 的 ffmpeg 解好的 16 kHz 音频直接交给它。"
          "PyAV 的 wheel 带编进 x264、x265 的 GPL 版 FFmpeg，不装（launch.py 放占位模块）",
    "huggingface-hub": "faster-whisper 只在按名字下模型时用、tokenizers 只在 from_pretrained 里用；扩展按清单下好模型、按目录加载"
                       "（launch.py 放占位模块）",
    "coloredlogs": "onnxruntime 1.19.2 写了要，跑 Silero VAD 用不到（import 时不加载）",
    "flatbuffers": "同上",
    "packaging": "同上",
    "protobuf": "同上",
    "sympy": "同上",
}

VC_RUNTIME = {
    "platforms": ["win-x64"],
    "pin": "msvc-runtime==14.44.35112",      # VS 2022 17.14 的运行库
    "files": ["msvcp140.dll", "msvcp140_1.dll"],
    "min": (14, 40),
    "license": "微软 Visual C++ 可再发行文件（Visual Studio 2022 的 Distributable Code 条款：只许原样随程序分发；"
               "分发方要有 Visual Studio 的有效许可）",
}

PLATFORMS = {
    "win-x64": {"pip": ["win_amd64"],
                "env": {"platform_system": "Windows", "sys_platform": "win32", "os_name": "nt", "platform_machine": "AMD64"}},
    "mac-arm64": {"pip": ["macosx_11_0_arm64"],
                  "env": {"platform_system": "Darwin", "sys_platform": "darwin", "os_name": "posix", "platform_machine": "arm64"}},
    "mac-x64": {"pip": ["macosx_11_0_x86_64"],
                "env": {"platform_system": "Darwin", "sys_platform": "darwin", "os_name": "posix", "platform_machine": "x86_64"}},
    "linux-x64": {"pip": ["manylinux_2_28_x86_64", "manylinux_2_27_x86_64", "manylinux_2_17_x86_64", "manylinux2014_x86_64"],
                  "env": {"platform_system": "Linux", "sys_platform": "linux", "os_name": "posix", "platform_machine": "x86_64"},
                  "note": "开发和 CI 用（发行版没有 Linux）"},
}

MODEL = {
    "name": "whisper-small",
    "repo": "Systran/faster-whisper-small",
    "revision": "536b0662742c02347bc0e980a01041f333bce120",
    "license": "MIT",
    "files": ["config.json", "model.bin", "tokenizer.json", "vocabulary.txt"],
}

PYPI_FILES = "https://files.pythonhosted.org"
HF = "https://huggingface.co"


def norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def http_json(url: str):
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "mediar-lock/1"}), timeout=60) as r:
        return json.loads(r.read().decode("utf-8"))


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def marker_env(plat: str) -> dict:
    return {"python_version": PYTHON, "python_full_version": PYTHON + ".0", "implementation_name": "cpython",
            "platform_python_implementation": "CPython", "platform_release": "", "platform_version": "", "extra": "",
            **PLATFORMS[plat]["env"]}


def metadata(whl: Path):
    with zipfile.ZipFile(whl) as z:
        name = next(n for n in z.namelist() if re.match(r"[^/]+\.dist-info/METADATA$", n))
        return Parser().parsestr(z.read(name).decode("utf-8"))


# METADATA 只写了分类（「Apache Software License」「BSD License」）的，按包里的许可原文核过以后写 SPDX
LICENSE_FIX = {"tokenizers": "Apache-2.0", "onnxruntime": "MIT", "colorama": "BSD-3-Clause"}


def license_of(md) -> str:
    if norm(md["Name"]) in LICENSE_FIX:
        return LICENSE_FIX[norm(md["Name"])]
    if md.get("License-Expression"):
        return md["License-Expression"].strip()
    lic = (md.get("License") or "").strip()
    if lic and "\n" not in lic and len(lic) <= 60:
        return lic
    cls = [c.split("::")[-1].strip() for c in md.get_all("Classifier") or [] if c.startswith("License ::")]
    return "、".join(cls) or "（METADATA 没写，见包里的许可文件）"


def pe_info(data: bytes) -> dict:
    """PE 文件的导出名、导入（DLL → 函数名）、签名证书那一段、文件版本。"""
    pe = struct.unpack_from("<I", data, 0x3C)[0]
    if data[pe:pe + 4] != b"PE\0\0":
        raise SystemExit("不是 PE 文件")
    nsec, optsz = struct.unpack_from("<H", data, pe + 6)[0], struct.unpack_from("<H", data, pe + 20)[0]
    opt = pe + 24
    pe64 = struct.unpack_from("<H", data, opt)[0] == 0x20B
    dd = opt + (112 if pe64 else 96)
    secs = [struct.unpack_from("<4I", data, opt + optsz + i * 40 + 8) for i in range(nsec)]

    def off(rva):
        for vs, va, rs, rp in secs:
            if va <= rva < va + max(vs, rs):
                return rva - va + rp
        raise SystemExit(f"RVA {rva:#x} 不在任何节里")

    def cstr(o):
        return data[o:data.index(b"\0", o)].decode("ascii")

    exports, imports = set(), {}
    exp = struct.unpack_from("<I", data, dd)[0]
    if exp:
        o = off(exp)
        n, names = struct.unpack_from("<I", data, o + 24)[0], off(struct.unpack_from("<I", data, o + 32)[0])
        exports = {cstr(off(struct.unpack_from("<I", data, names + 4 * i)[0])) for i in range(n)}
    imp = struct.unpack_from("<I", data, dd + 8)[0]
    o = off(imp) if imp else None
    while o is not None:
        oft, _, _, name, ft = struct.unpack_from("<5I", data, o)
        if not name:
            break
        fns, t = [], off(oft or ft)
        while True:
            v = struct.unpack_from("<Q" if pe64 else "<I", data, t)[0]
            if not v:
                break
            if not v >> (63 if pe64 else 31):   # 按序号导入的不记名字
                fns.append(cstr(off(v & 0x7FFFFFFF) + 2))
            t += 8 if pe64 else 4
        imports[cstr(off(name)).lower()] = fns
        o += 20
    cert_off, cert_size = struct.unpack_from("<II", data, dd + 4 * 8)   # 安全目录是文件偏移，不是 RVA
    i = data.find(struct.pack("<I", 0xFEEF04BD))                     # VS_FIXEDFILEINFO
    ms, ls = struct.unpack_from("<II", data, i + 8) if i >= 0 else (0, 0)
    return {"exports": exports, "imports": imports, "cert": data[cert_off:cert_off + cert_size] if cert_size else b"",
            "version": (ms >> 16, ms & 0xFFFF, ls >> 16, ls & 0xFFFF)}


def embedded_python_exports(work: Path) -> dict:
    """mediar 自带的 Windows Python（组件清单的 python）里 vcruntime140*.dll 的导出名。"""
    comps = json.loads((ROOT / "packaging" / "components.json").read_text(encoding="utf-8"))["components"]
    spec = next(c for c in comps if c["name"] == "python")["platforms"]["win-x64"]
    dst = work / "python-embed.zip"
    if not dst.is_file() or sha256_file(dst) != spec["sha256"]:
        urllib.request.urlretrieve(spec["url"], dst)
    if sha256_file(dst) != spec["sha256"]:
        raise SystemExit(f"{spec['url']} 和组件清单的 sha256 对不上")
    with zipfile.ZipFile(dst) as z:
        return {n: pe_info(z.read(n))["exports"] for n in ("vcruntime140.dll", "vcruntime140_1.dll")}


def lock_vc_runtime(plat: str, work: Path) -> dict:
    r = Requirement(VC_RUNTIME["pin"])
    version = str(next(iter(r.specifier)).version)
    d = work / plat / "vc"
    d.mkdir(parents=True, exist_ok=True)
    argv = [sys.executable, "-m", "pip", "download", "--quiet", "--no-deps", "--only-binary=:all:", "--python-version", PYTHON,
            "--implementation", "cp", "--abi", "cp" + PYTHON.replace(".", ""), "-d", str(d)]
    for p in PLATFORMS[plat]["pip"]:
        argv += ["--platform", p]
    subprocess.run(argv + [VC_RUNTIME["pin"]], check=True)
    whl = next(d.glob("*.whl"))
    info = http_json(f"https://pypi.org/pypi/{r.name}/{version}/json")
    entry = next((u for u in info["urls"] if u["filename"] == whl.name), None)
    if not entry or sha256_file(whl) != entry["digests"]["sha256"] or whl.stat().st_size != entry["size"]:
        raise SystemExit(f"{whl.name} 和 PyPI 记的对不上")
    vcrt = embedded_python_exports(work)
    files = []
    with zipfile.ZipFile(whl) as z:
        for name in VC_RUNTIME["files"]:
            member = f"{norm(r.name).replace('-', '_')}-{version}.data/data/{name}"
            data = z.read(member)
            pe = pe_info(data)
            if b"Microsoft Corporation" not in pe["cert"] or b"Microsoft Code Signing" not in pe["cert"]:
                raise SystemExit(f"{member} 没有微软的签名证书")
            if pe["version"][:2] < VC_RUNTIME["min"]:
                raise SystemExit(f"{name} 是 {pe['version']}，要 {VC_RUNTIME['min']} 以上")
            for dll, fns in pe["imports"].items():
                miss = [f for f in fns if dll in vcrt and f not in vcrt[dll]]
                if miss:
                    raise SystemExit(f"{name} 要 {dll} 的 {miss}，mediar 自带的 Python 里没有")
            files.append({"name": name, "member": member, "sha256": hashlib.sha256(data).hexdigest(), "size": len(data),
                          "version": ".".join(map(str, pe["version"]))})
    return {"name": norm(r.name), "version": version, "file": whl.name, "url": entry["url"], "sha256": entry["digests"]["sha256"],
            "size": entry["size"], "license": VC_RUNTIME["license"], "files": files}


def lock_platform(plat: str, work: Path) -> dict:
    env = marker_env(plat)
    reqs = [Requirement(r) for r in PINS]
    reqs = [r for r in reqs if not r.marker or r.marker.evaluate(env)]
    d = work / plat
    d.mkdir(parents=True, exist_ok=True)
    argv = [sys.executable, "-m", "pip", "download", "--quiet", "--no-deps", "--only-binary=:all:", "--python-version", PYTHON,
            "--implementation", "cp", "--abi", "cp" + PYTHON.replace(".", ""), "-d", str(d)]
    for p in PLATFORMS[plat]["pip"]:
        argv += ["--platform", p]
    subprocess.run(argv + [f"{r.name}{r.specifier}" for r in reqs], check=True)   # 标记已按目标平台算过，别让 pip 按本机再算
    wheels, have = [], {norm(r.name) for r in reqs}
    for r in reqs:
        version = str(next(iter(r.specifier)).version)
        files = [p for p in d.glob("*.whl") if norm(p.name.split("-")[0]) == norm(r.name) and p.name.split("-")[1] == version]
        if len(files) != 1:
            raise SystemExit(f"{plat}：{r} 下到 {len(files)} 个 wheel：{files}")
        whl = files[0]
        info = http_json(f"https://pypi.org/pypi/{r.name}/{version}/json")
        entry = next((u for u in info["urls"] if u["filename"] == whl.name), None)
        if not entry:
            raise SystemExit(f"PyPI 上 {r.name} {version} 没有 {whl.name}")
        sha = sha256_file(whl)
        if sha != entry["digests"]["sha256"] or whl.stat().st_size != entry["size"]:
            raise SystemExit(f"{whl.name} 和 PyPI 记的 sha256 / 大小对不上")
        if not entry["url"].startswith(PYPI_FILES + "/"):
            raise SystemExit(f"{whl.name} 的地址不在 {PYPI_FILES}：{entry['url']}")
        md = metadata(whl)
        missing = []
        for dep in md.get_all("Requires-Dist") or []:
            q = Requirement(dep)
            if q.marker and not q.marker.evaluate(env):
                continue
            n = norm(q.name)
            if n not in have and n not in SKIP:
                missing.append(dep)
        if missing:
            raise SystemExit(f"{plat}：{whl.name} 还要 {missing}，加进 PINS 或在 SKIP 里写为什么不装")
        wheels.append({"name": norm(r.name), "version": version, "file": whl.name, "url": entry["url"], "sha256": sha,
                       "size": entry["size"], "license": license_of(md)})
    tags = " ".join(w["file"] for w in wheels)
    mac = [tuple(map(int, m)) for m in re.findall(r"macosx_(\d+)_(\d+)_", tags)]
    out = {"wheels": wheels, "size": sum(w["size"] for w in wheels)}
    if plat in VC_RUNTIME["platforms"]:
        out["vc_runtime"] = lock_vc_runtime(plat, work)
        out["size"] += out["vc_runtime"]["size"]
    if mac:
        out["min_macos"] = "%d.%d" % max(mac)
    if PLATFORMS[plat].get("note"):
        out["note"] = PLATFORMS[plat]["note"]
    return out


def lock_model(work: Path) -> dict:
    tree = {f["path"]: f for f in http_json(f"{HF}/api/models/{MODEL['repo']}/tree/{MODEL['revision']}")}
    files = []
    for path in MODEL["files"]:
        f = tree[path]
        url = f"{HF}/{MODEL['repo']}/resolve/{MODEL['revision']}/{path}"
        if f.get("lfs"):
            sha, size = f["lfs"]["oid"], f["lfs"]["size"]
        else:
            dst = work / "model" / path
            dst.parent.mkdir(parents=True, exist_ok=True)
            urllib.request.urlretrieve(url, dst)
            sha, size = sha256_file(dst), dst.stat().st_size
            if size != f["size"]:
                raise SystemExit(f"{path} 下到 {size} 字节，Hugging Face 记的是 {f['size']}")
        files.append({"path": path, "url": url, "sha256": sha, "size": size})
    return {**{k: MODEL[k] for k in ("name", "repo", "revision", "license")}, "files": files,
            "size": sum(f["size"] for f in files)}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--work", default=None, help="下载缓存目录（默认临时目录）")
    ap.add_argument("--out", default=str(OUT))
    a = ap.parse_args()
    work = Path(a.work or tempfile.mkdtemp(prefix="mediar-research-lock-"))
    doc = {
        "schema": "mediar.research-ext/1",
        "doc": "packaging/research_lock.py 生成，别手改；studio/extensions.py 照它装「拆参考视频」扩展",
        "python": PYTHON,
        "sources": {"pypi": PYPI_FILES, "hf": HF},
        "skipped": SKIP,
        "platforms": {p: lock_platform(p, work) for p in PLATFORMS},
        "model": lock_model(work),
    }
    Path(a.out).write_text(json.dumps(doc, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    for p, v in doc["platforms"].items():
        print(f"{p}：{len(v['wheels'])} 个包 {v['size'] / 1e6:.1f} MB" + (f"，macOS {v['min_macos']} 以上" if v.get("min_macos") else ""))
    print(f"模型 {doc['model']['name']}：{doc['model']['size'] / 1e6:.1f} MB → {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
