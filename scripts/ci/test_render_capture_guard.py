#!/usr/bin/env python3
"""逐帧截图守卫的测试：`chrome_html_renderer.mjs` 的 shotLooksValid 要认出半截的、尺寸不对的 JPEG / PNG。

背景：逐帧检查在战术画板那条片里查到过整帧乱掉（3×3 拼贴）的单帧；渲染循环现在每帧连截两次、
不一致就重截，并先用 shotLooksValid 挡掉半截图。这里只测那个函数（从脚本里原样抠出来跑）。
"""
import io
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[2]
SRC = (ROOT / "studio/core/scripts/chrome_html_renderer.mjs").read_text(encoding="utf-8")
m = re.search(r"function shotLooksValid\(.*?\n}\n", SRC, re.S)
fails = []


def check(name, ok, info=""):
    print(("PASS " if ok else "FAIL ") + name, "" if ok else info)
    if not ok:
        fails.append(name)


check("0 脚本里有 shotLooksValid", bool(m))
if not m:
    sys.exit(1)

img = Image.effect_noise((320, 180), 40).convert("RGB")
jb, pb = io.BytesIO(), io.BytesIO()
img.save(jb, "JPEG", quality=90)
img.save(pb, "PNG")
j, p = jb.getvalue(), pb.getvalue()
cases = {
    "jpeg 完整": (j, 320, 180, "jpeg", True),
    "jpeg 尺寸不对": (j, 640, 360, "jpeg", False),
    "jpeg 半截": (j[: len(j) // 2], 320, 180, "jpeg", False),
    "jpeg 空": (b"", 320, 180, "jpeg", False),
    "png 完整": (p, 320, 180, "png", True),
    "png 尺寸不对": (p, 321, 180, "png", False),
    "png 不是 png": (j, 320, 180, "png", False),
}
tmp = Path(tempfile.mkdtemp())
(tmp / "t.mjs").write_text(
    "import { readFileSync } from 'node:fs';\n" + m.group(0) + "\n"
    "const cases = JSON.parse(readFileSync(process.argv[2], 'utf8'));\n"
    "console.log(JSON.stringify(cases.map(c => shotLooksValid(Buffer.from(c[0], 'base64'), c[1], c[2], c[3]))));\n",
    encoding="utf-8")
import base64
arg = json.dumps([[base64.b64encode(b).decode(), w, h, f] for b, w, h, f, _ in cases.values()])
(tmp / "cases.json").write_text(arg, encoding="utf-8")
r = subprocess.run(["node", str(tmp / "t.mjs"), str(tmp / "cases.json")], capture_output=True, text=True)
got = json.loads(r.stdout) if r.returncode == 0 else None
check("1 node 能跑", got is not None, r.stderr[-300:])
for (name, (_, _, _, _, want)), g in zip(cases.items(), got or [None] * len(cases)):
    check(f"2 {name} → {want}", g is want, g)
print("\n失败 %d 项" % len(fails))
sys.exit(1 if fails else 0)
