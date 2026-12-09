"""mediar 编辑器（FilmCraft 源码 + editor/patches/）编进程序的 Rust 包各是什么许可（开发文档 X-3）。

    python3 packaging/license_audit.py --src <FilmCraft 源码目录> --out <audit.json>
        [--target x86_64-pc-windows-msvc --target aarch64-apple-darwin ...] [--offline] [--metadata <cargo metadata 的 JSON>]

每个目标平台跑一次 `cargo metadata --filter-platform`，从 filmcraft-cli、filmcraft 两个程序往下走普通依赖和构建依赖
（不算测试依赖），按许可表达式（SPDX）分四类：
- ok：可以直接带（MIT、Apache-2.0、BSD、ISC、Zlib、Unicode、OFL 这类），只要附许可和版权声明；
- choose：几种许可任选一种，里面有 GPL 一类的，我们选不带传染的那种（记下来选了哪个）；
- weak：MPL-2.0 这类按文件的弱传染：可以带，要附声明、写明这些文件的源码在哪（没改过就指向上游）；
- bad：GPL / AGPL / LGPL（Rust 是静态链接，LGPL 的「用户可替换」做不到）、认不出、只给了 license-file 的。有就退出码 1。

不联网时（--offline）只认本机 cargo 缓存里有的包；别的平台专用的包没下载过就会失败，所以 CI 上联网跑。
--metadata 直接读现成的 cargo metadata 输出（测试用），这时只算一个平台。
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

DEFAULT_TARGETS = ("x86_64-pc-windows-msvc", "aarch64-apple-darwin", "x86_64-apple-darwin", "x86_64-unknown-linux-gnu")
ROOTS = ("filmcraft-cli", "filmcraft")

PERMISSIVE = {
    "MIT", "MIT-0", "Apache-2.0", "Apache-2.0 WITH LLVM-exception", "BSD-2-Clause", "BSD-3-Clause", "ISC", "Zlib",
    "Unicode-3.0", "Unicode-DFS-2016", "CC0-1.0", "Unlicense", "BSL-1.0", "0BSD", "OFL-1.1", "Ubuntu-font-1.0",
    "NCSA", "Unicode-TOU", "bzip2-1.0.6", "CDLA-Permissive-2.0",
}
WEAK = {"MPL-2.0"}
RANK = {"ok": 0, "weak": 1, "bad": 2}


# ---- 许可表达式
def _tokens(expr: str) -> List[str]:
    expr = expr.replace("/", " OR ")   # 老写法 MIT/Apache-2.0
    return re.findall(r"\(|\)|[^\s()]+", expr)


def _parse(tokens: List[str], i: int = 0) -> Tuple[List[List[str]], int]:
    """解析成「或」的列表，每一项是「且」的许可列表（析取范式）。"""
    alts: List[List[str]] = []
    cur: Optional[List[List[str]]] = None   # 当前「且」链的析取范式
    op = "AND"
    while i < len(tokens):
        t = tokens[i]
        if t == ")":
            break
        if t in ("AND", "OR"):
            if t == "OR":
                alts.extend(cur or [])
                cur = None
            op = t
            i += 1
            continue
        if t == "(":
            sub, i = _parse(tokens, i + 1)
            i += 1   # 跳过 )
        else:
            term = t
            if i + 2 < len(tokens) and tokens[i + 1] == "WITH":
                term, i = f"{t} WITH {tokens[i + 2]}", i + 2
            sub = [[term]]
            i += 1
        cur = sub if cur is None else [a + b for a in cur for b in sub]
        op = "AND"
    alts.extend(cur or [])
    return alts, i


def alternatives(expr: str) -> List[List[str]]:
    """许可表达式的每一种选法（每种选法要同时遵守的那几个许可）。"""
    alts, _ = _parse(_tokens(expr.strip()))
    return alts


def _term_class(term: str) -> str:
    if term in PERMISSIVE:
        return "ok"
    if term in WEAK:
        return "weak"
    return "bad"


def classify(expr: Optional[str], license_file: Optional[str] = None) -> Dict[str, Any]:
    """{class: ok|choose|weak|bad, pick: 我们选的那种, why}。"""
    if not expr:
        why = f"只给了 license-file（{license_file}），要人看" if license_file else "没写许可"
        return {"class": "bad", "pick": None, "why": why}
    try:
        alts = alternatives(expr)
    except (IndexError, ValueError):
        alts = []
    if not alts:
        return {"class": "bad", "pick": None, "why": f"许可表达式读不懂：{expr}"}
    ranked = sorted(((max(RANK[_term_class(t)] for t in a), a) for a in alts), key=lambda x: x[0])
    best_rank, best = ranked[0]
    pick = " AND ".join(best)
    if best_rank == RANK["bad"]:
        return {"class": "bad", "pick": None, "why": f"没有能直接带的选法：{expr}"}
    if best_rank == RANK["weak"]:
        return {"class": "weak", "pick": pick, "why": "按文件的弱传染：附声明、写明源码在哪"}
    if any(r == RANK["bad"] for r, _ in ranked):
        return {"class": "choose", "pick": pick, "why": f"任选其一，选 {pick}"}
    return {"class": "ok", "pick": pick, "why": ""}


# ---- cargo metadata
def cargo_metadata(src: Path, target: str, offline: bool) -> Dict[str, Any]:
    cmd = ["cargo", "metadata", "--format-version", "1", "--filter-platform", target]
    if offline:
        cmd.append("--offline")
    p = subprocess.run(cmd, cwd=str(src), capture_output=True, text=True, encoding="utf-8", errors="replace")
    if p.returncode != 0:
        raise SystemExit(f"cargo metadata（{target}）失败：{p.stderr.strip()[-800:]}")
    return json.loads(p.stdout)


def reachable(meta: Dict[str, Any], roots: Sequence[str] = ROOTS) -> List[Dict[str, Any]]:
    """从两个程序往下走普通依赖和构建依赖能到的包（含 FilmCraft 自己的 crate）。"""
    pk = {p["id"]: p for p in meta["packages"]}
    nodes = {n["id"]: n for n in (meta.get("resolve") or {}).get("nodes") or []}
    start = [i for i in meta.get("workspace_members") or [] if pk[i]["name"] in roots]
    if not start:
        raise SystemExit(f"cargo metadata 里没有 {' / '.join(roots)}：--src 指的是 FilmCraft 源码目录吗？")
    seen, stack = set(), list(start)
    while stack:
        i = stack.pop()
        if i in seen:
            continue
        seen.add(i)
        for d in (nodes.get(i) or {}).get("deps") or []:
            if any(k.get("kind") in (None, "build") for k in d.get("dep_kinds") or [{"kind": None}]):
                stack.append(d["pkg"])
    return [pk[i] for i in sorted(seen)]


def audit_packages(pkgs: List[Dict[str, Any]], workspace: Sequence[str] = ()) -> Dict[str, Any]:
    rows = []
    for p in pkgs:
        c = classify(p.get("license"), p.get("license_file"))
        rows.append({"name": p["name"], "version": p["version"], "license": p.get("license") or "",
                     "repository": p.get("repository") or "", "authors": list(p.get("authors") or []),
                     "source": "workspace" if p["id"] in workspace else (p.get("source") or ""),
                     "manifest_dir": str(Path(p["manifest_path"]).parent) if p.get("manifest_path") else "", **c})
    rows.sort(key=lambda r: (r["name"], r["version"]))
    by = {k: [r for r in rows if r["class"] == k] for k in ("ok", "choose", "weak", "bad")}
    counts: Dict[str, int] = {}
    for r in rows:
        counts[r["license"] or "（没写）"] = counts.get(r["license"] or "（没写）", 0) + 1
    return {"packages": rows, "counts": dict(sorted(counts.items(), key=lambda kv: -kv[1])),
            "summary": {k: len(v) for k, v in by.items()},
            "bad": [f"{r['name']} {r['version']}：{r['why']}" for r in by["bad"]],
            "weak": [f"{r['name']} {r['version']}（{r['license']}）" for r in by["weak"]],
            "choose": [f"{r['name']} {r['version']}：{r['why']}" for r in by["choose"]]}


def git_rev(src: Path) -> str:
    p = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(src), capture_output=True, text=True)
    dirty = subprocess.run(["git", "status", "--porcelain"], cwd=str(src), capture_output=True, text=True).stdout.strip()
    return (p.stdout.strip() or "?") + ("（工作区有改动：打了补丁）" if dirty else "")


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="mediar 编辑器的 Rust 依赖许可审计（X-3）")
    ap.add_argument("--src", help="FilmCraft 源码目录（打好 editor/patches/ 的）")
    ap.add_argument("--target", action="append", help=f"目标平台，可以给多个（默认 {', '.join(DEFAULT_TARGETS)}）")
    ap.add_argument("--offline", action="store_true", help="只用本机 cargo 缓存")
    ap.add_argument("--metadata", help="直接读现成的 cargo metadata 输出（只算一个平台，名字用 --target 的第一个）")
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    targets = a.target or list(DEFAULT_TARGETS)
    doc: Dict[str, Any] = {"generated_at": time.strftime("%Y-%m-%d %H:%M:%S"), "roots": list(ROOTS), "targets": {}}
    if a.metadata:
        metas = {targets[0]: json.loads(Path(a.metadata).read_text(encoding="utf-8"))}
        doc["src_rev"] = "（现成的 metadata）"
    else:
        if not a.src:
            ap.error("要 --src 或 --metadata")
        src = Path(a.src).resolve()
        doc["src_rev"] = git_rev(src)
        metas = {t: cargo_metadata(src, t, a.offline) for t in targets}
    bad = 0
    for t, meta in metas.items():
        res = audit_packages(reachable(meta), meta.get("workspace_members") or [])
        doc["targets"][t] = res
        s = res["summary"]
        print(f"{t}：{len(res['packages'])} 个包；直接能带 {s['ok']}，任选其一 {s['choose']}，弱传染 {s['weak']}，不能带 {s['bad']}")
        for line in res["bad"]:
            print(f"  不能带：{line}")
        bad += s["bad"]
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps(doc, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"写到 {a.out}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
