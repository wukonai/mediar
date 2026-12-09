"""FilmCraft 官方字体包 storytold/craft-fonts：按固定提交下载清单里的字体和许可文件，逐个核对 sha256；--check 只核对已有的目录。
负责人 2026-11-28 同意全下（决策记录 #54）：22 个字体约 48 MB，都是 OFL-1.1，放 tools/craft-fonts/，不进 git。
编译 mediar 的 FilmCraft 时设 CRAFT_FONTS_DIR=<这个目录的绝对路径>、CRAFT_FONTS_REQUIRED=1（和官方发布版一样，见 editor/README.md）。

用法：
  python -I scripts/fetch_craft_fonts.py tools/craft-fonts            下载（目录要不存在或是空的）
  python -I scripts/fetch_craft_fonts.py --check tools/craft-fonts    只核对（CI 里 actions/checkout 检出以后用）
"""
import argparse
import hashlib
import os
import sys
import time
import urllib.request

COMMIT = "baf0f2ccd1745893aa6337a35141ec12a23d4fc1"   # storytold/craft-fonts main，2026-11-28
RAW = "https://raw.githubusercontent.com/storytold/craft-fonts"


def fetch(url, dest):
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    for i in range(5):
        try:
            with urllib.request.urlopen(url, timeout=300) as r, open(dest + ".part", "wb") as f:
                while True:
                    b = r.read(1 << 20)
                    if not b:
                        break
                    f.write(b)
            os.replace(dest + ".part", dest)
            return
        except OSError as e:
            if i == 4:
                raise SystemExit(f"下载失败：{url}：{e}")
            time.sleep(2 * (i + 1))


def safe(rel):
    parts = rel.replace("\\", "/").split("/")
    if not rel or rel.startswith("/") or ".." in parts or any(not p for p in parts) or ":" in parts[0]:
        sys.exit(f"清单里的路径不安全：{rel!r}")
    return os.path.join(*parts)


def manifest(root):
    rows = []
    with open(os.path.join(root, "fonts", "manifest.txt"), encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            f = [x.strip() for x in line.split(" | ")]
            if len(f) < 7:
                sys.exit(f"清单行格式不对：{line}")
            rows.append({"family": f[0], "style": f[1], "file": safe(f[2]), "licence": f[4], "licence_file": safe(f[5]), "sha256": f[6].lower()})
    return rows


def check(root):
    rows, total = manifest(root), 0
    for r in rows:
        p = os.path.join(root, r["file"])
        if not os.path.isfile(p):
            sys.exit(f"缺字体：{r['file']}")
        with open(p, "rb") as fh:
            h = hashlib.sha256(fh.read()).hexdigest()
        if h != r["sha256"]:
            sys.exit(f"sha256 对不上：{r['file']}：{h} ≠ {r['sha256']}")
        if not os.path.isfile(os.path.join(root, r["licence_file"])):
            sys.exit(f"缺许可文件：{r['licence_file']}")
        total += os.path.getsize(p)
    head = os.path.join(root, ".git")
    if os.path.isdir(head):   # actions/checkout 检出的：提交要和这里写的一样
        import subprocess
        got = subprocess.run(["git", "-C", root, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
        if got != COMMIT:
            sys.exit(f"craft-fonts 检出的提交是 {got}，应为 {COMMIT}")
    print(f"craft-fonts 核对通过：{len(rows)} 个字体，{total:,} 字节，sha256 都对得上（提交 {COMMIT[:7]}）")


def download(root):
    if os.path.exists(root) and os.listdir(root):
        sys.exit(f"{root} 不是空的；只核对用 --check")
    fetch(f"{RAW}/{COMMIT}/fonts/manifest.txt", os.path.join(root, "fonts", "manifest.txt"))
    rows = manifest(root)
    for r in rows:
        fetch(f"{RAW}/{COMMIT}/{r['file'].replace(os.sep, '/')}", os.path.join(root, r["file"]))
        print(f"  {r['file']}")
    for lf in sorted({r["licence_file"] for r in rows}):
        fetch(f"{RAW}/{COMMIT}/{lf.replace(os.sep, '/')}", os.path.join(root, lf))
    with open(os.path.join(root, "SOURCE.txt"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(f"storytold/craft-fonts @ {COMMIT}\n按 fonts/manifest.txt 逐个下载、核对 sha256（mediar 决策记录 #54）。只下了清单里的字体和许可文件。\n")
    check(root)


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("dir")
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args()
    root = os.path.abspath(a.dir)
    check(root) if a.check else download(root)


if __name__ == "__main__":
    main()
