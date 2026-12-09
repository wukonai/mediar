"""列出 python-build-standalone 发布页上 macOS 的 Python 安装包：文件名、大小、sha256、地址。只读发布页的元数据，不下载。

R-3（决策记录 #114）：macOS 的 Python 用 python-build-standalone，要先把具体文件报给负责人、同意后再下。
这个容器连不上它的发布页，所以在 CI 里查（`mediar-core.yml` 的 Linux 作业）。

    python3 -I scripts/ci/list_pbs_assets.py [--version 3.12.10] [--out <json>]

按 `--tags` 的顺序一次看一个发布，找含这个版本 `install_only` 包的；再看最新一次发布里这条 3.12 线最新的小版本。环境变量 `GITHUB_TOKEN` 有就带上（免得被限流）。
"""
import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

API = "https://api.github.com/repos/astral-sh/python-build-standalone/releases"
TARGETS = {"mac-arm64": "aarch64-apple-darwin", "mac-x64": "x86_64-apple-darwin"}


def _get(url):
    req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json", "User-Agent": "mediar-ci"})
    tok = os.environ.get("GITHUB_TOKEN")
    if tok:
        req.add_header("Authorization", f"Bearer {tok}")
    for i in range(4):   # 发布页带几百个文件，偶尔 502 / 504，隔一会儿再要
        try:
            with urllib.request.urlopen(req, timeout=90) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            if e.code < 500 or i == 3:
                raise
        time.sleep(10 * (i + 1))


def _pick(release, version):
    """这次发布里 version 的两个 macOS install_only 包；缺一个就返回 None。"""
    out = {}
    for plat, triple in TARGETS.items():
        pat = re.compile(rf"^cpython-{re.escape(version)}\+\d+-{triple}-install_only\.tar\.gz$")
        hit = [a for a in release.get("assets", []) if pat.match(a["name"])]
        if not hit:
            return None
        a = hit[0]
        out[plat] = {"name": a["name"], "size": a["size"], "size_mb": round(a["size"] / 1e6, 1),
                     "sha256": (a.get("digest") or "").removeprefix("sha256:") or None,
                     "url": a["browser_download_url"]}
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--version", default="3.12.10")
    ap.add_argument("--tags", default="20250604,20250529,20250517,20250409",
                    help="按顺序看这几次发布（一次一个发布，不翻整个列表：带全部文件的列表太大会 504）")
    ap.add_argument("--out")
    a = ap.parse_args()
    line = ".".join(a.version.split(".")[:2])
    found = None
    for tag in [x for x in a.tags.split(",") if x]:
        rel = _get(f"{API}/tags/{tag}")
        if rel and (pick := _pick(rel, a.version)):
            found = {"release": rel["tag_name"], "version": a.version, "published_at": rel.get("published_at"), "assets": pick}
            break
    newest = None
    rel = _get(f"{API}/latest")
    if rel:
        vers = sorted({m.group(1) for x in rel.get("assets", [])
                       if (m := re.match(rf"^cpython-({re.escape(line)}\.\d+)\+\d+-aarch64-apple-darwin-install_only\.tar\.gz$", x["name"]))},
                      key=lambda v: tuple(int(p) for p in v.split(".")))
        if vers:
            newest = {"release": rel["tag_name"], "version": vers[-1], "assets": _pick(rel, vers[-1])}
    res = {"requested": found, "newest_in_line": newest}
    text = json.dumps(res, ensure_ascii=False, indent=2)
    print(text)
    if a.out:
        with open(a.out, "w", encoding="utf-8") as f:
            f.write(text + "\n")
    if not found:
        print(f"没找到 {a.version} 的 macOS install_only 包（看过 {a.tags}）", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
