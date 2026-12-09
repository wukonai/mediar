"""把工程里的素材路径换到另一台机器的仓库根目录下（FilmCraft 工程存的是绝对路径，换机器要重新链接）。

只改值以 <旧根>/inputs/ 开头的 "path" 字段；旧根从工程里自动找。改完逐个确认新路径的文件存在。
用法：python -X utf8 -I scripts/ci/relink.py <输入.fcproj> <输出.fcproj> [--root <新仓库根，默认本仓库>]
"""
import argparse
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("src")
    ap.add_argument("dst")
    ap.add_argument("--root", default=ROOT)
    a = ap.parse_args()
    new_root = os.path.abspath(a.root).replace("\\", "/").rstrip("/")
    d = json.load(open(a.src, encoding="utf-8"))
    changed, missing = [], []

    def walk(o):
        if isinstance(o, dict):
            for k, v in o.items():
                if k == "path" and isinstance(v, str):
                    m = re.match(r"^(.*?)/inputs/(.+)$", v.replace("\\", "/"))
                    if m:
                        nv = f"{new_root}/inputs/{m.group(2)}"
                        o[k] = nv
                        changed.append((m.group(1), nv))
                        if not os.path.exists(nv):
                            missing.append(nv)
                        continue
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)
    walk(d)
    with open(a.dst, "w", encoding="utf-8", newline="\n") as f:
        json.dump(d, f, ensure_ascii=False, separators=(",", ":"))
    roots = sorted({r for r, _ in changed})
    print(f"重新链接 {len(changed)} 个素材：{roots} → {new_root}")
    if missing:
        sys.exit(f"新路径下缺 {len(missing)} 个文件：{missing[:5]}")


if __name__ == "__main__":
    main()
