"""生成安装包里带的第三方许可声明 THIRD_PARTY_NOTICES.md（开发文档 X-3）。

    python3 packaging/notices.py --out <目录> [--editor-audit <license_audit.py 的输出>] [--editor-src <FilmCraft 源码目录>]
        [--fonts <craft-fonts 目录>] [--manifest packaging/components.json] [--strict]

写出 <目录>/THIRD_PARTY_NOTICES.md 和 <目录>/licenses/：
- 运行时组件：来自组件清单每一项的 notice（许可、源码在哪、我们要做的、还缺什么）。
- mediar 编辑器：FilmCraft 的 NOTICE 原文（--editor-src），它按固定提交引用的 craft-libs 等仓库的 NOTICE 原文；
  编进去的 Rust 包（--editor-audit，按平台合并），弱传染（MPL-2.0）和「任选其一」的单列；
  编进去的字体（--fonts，packaging/font_audit.py 核对：每个字体的版权、许可文件、保留字体名），OFL 原文复制到 licenses/fonts/。
- licenses/<包>-<版本>/：每个 Rust 包自带的 LICENSE* / COPYING* / NOTICE* 原样复制（MIT、BSD 要求带上各家的版权声明）。
  包里没有许可文件的列在末尾，要人补。

--strict：还有没定的（组件清单里的 pending、审计里不能带的、没给审计结果）就退出码 1；出安装包时用（R-8）。
"""
from __future__ import annotations

import argparse
import json
import shutil
import re
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parents[1]
STANDARD = ROOT / "packaging" / "licenses"   # 包里没带许可文件时补的标准原文（只有不用写版权人的那几种）
MIT_TEMPLATE = STANDARD / "MIT.template.txt"   # MIT 原文要写版权人：按包的 Cargo.toml authors 填
HOLDERS = STANDARD / "copyright_holders.json"   # 没写 authors 的：按上游仓库许可文件里的版权人（人核过的）
sys.path.insert(0, str(Path(__file__).resolve().parent))
from license_audit import alternatives  # noqa: E402
import font_audit  # noqa: E402
LICENSE_GLOBS = ("LICENSE*", "LICENCE*", "COPYING*", "NOTICE*", "COPYRIGHT*", "UNLICENSE*")
NOT_IN_MANIFEST = [
    ("形态 1 的桌面壳（贾维斯桌面版：Electron + 贾维斯底座）", "随贾维斯的安装包带它自己的许可清单；S-5、R-8 打 mediar 品牌的安装包时并进来"),
    ("贾维斯底座（DeepSeek Harness，MIT）", "接入包和壳里只引用、不复制贾维斯的代码；随贾维斯安装包"),
]


def _md(text: str) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ")


def _repo_root_with_notice(manifest_dir: Path) -> Optional[Path]:
    """git 引用的包（craft-libs、egui、winit 的 fork）：往上找仓库根上的 NOTICE。"""
    for d in [manifest_dir, *manifest_dir.parents][:4]:
        if (d / "NOTICE").is_file():
            return d
    return None


def _license_files(d: Path) -> List[Path]:
    out: List[Path] = []
    for g in LICENSE_GLOBS:
        out.extend(p for p in sorted(d.glob(g)) if p.is_file())
    return out


def standard_texts(expr: str) -> List[Path]:
    """挑一种选法，它要的每个许可在 packaging/licenses/ 里都有标准原文；没有就空。"""
    try:
        alts = alternatives(expr)
    except (IndexError, ValueError):
        return []
    for alt in alts:
        paths = [STANDARD / f"{t}.txt" for t in alt]
        if alt and all(p.is_file() for p in paths):
            return paths
    return []


def copyright_holders(authors: Sequence[str]) -> str:
    """Cargo.toml 的 authors 去掉邮箱，拿来写 MIT 的版权行；没有就空。"""
    names = [re.sub(r"\s*<[^>]*>", "", a).strip() for a in authors or []]
    return ", ".join(n for n in names if n)


def _repo_key(url: str) -> str:
    u = (url or "").strip().lower().rstrip("/")
    u = u[:-4] if u.endswith(".git") else u
    return "https://" + u.split("://", 1)[1] if "://" in u else u


def mit_holder(r: Dict[str, Any], holders: Dict[str, Any]) -> Tuple[str, str]:
    """MIT 版权行写谁、依据是什么：先用 Cargo.toml 的 authors，没有再查 copyright_holders.json；都没有是 ("", "")。"""
    who = copyright_holders(r.get("authors") or [])
    if who:
        return who, "Cargo.toml 的 authors"
    h = holders.get(_repo_key(r.get("repository") or ""))
    if isinstance(h, dict) and h.get("holder"):
        return h["holder"], f"上游 {h.get('from', '?')}（{h.get('checked', '?')} 核）"
    return "", ""


def mit_only(expr: str) -> bool:
    """有一种选法只要 MIT。"""
    try:
        return ["MIT"] in alternatives(expr)
    except (IndexError, ValueError):
        return False


def merge_targets(audit: Dict[str, Any]) -> List[Dict[str, Any]]:
    """各平台的包合成一张表，记每个包出现在哪些平台。"""
    rows: Dict[tuple, Dict[str, Any]] = {}
    targets = list((audit.get("targets") or {}).keys())
    for t, res in (audit.get("targets") or {}).items():
        for r in res.get("packages") or []:
            k = (r["name"], r["version"])
            if k not in rows:
                rows[k] = {**r, "targets": []}
            rows[k]["targets"].append(t)
    for r in rows.values():
        r["where"] = "全部" if len(r["targets"]) == len(targets) else "、".join(r["targets"])
    return sorted(rows.values(), key=lambda r: (r["name"], r["version"]))


def build(out_dir: Path, manifest: Dict[str, Any], audit: Optional[Dict[str, Any]], editor_src: Optional[Path],
          fonts: Optional[Path] = None) -> Dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    lic_dir = out_dir / "licenses"
    if lic_dir.exists():
        shutil.rmtree(lic_dir)
    lic_dir.mkdir()
    todo: List[str] = []
    L: List[str] = ["# mediar 第三方软件许可声明", "",
                    f"生成于 {time.strftime('%Y-%m-%d %H:%M:%S')}，由 `packaging/notices.py` 按组件清单（`packaging/components.json`）"
                    "和 mediar 编辑器的依赖审计（`packaging/license_audit.py`）生成。mediar 自己的代码（命令行、MCP 服务、技能、Hub）不是开源软件，不在这里。",
                    "各个包自带的许可原文在旁边的 `licenses/` 目录。", ""]

    # 1. 运行时组件
    L += ["## 1. 运行时组件", "", "| 组件 | 版本 | 许可 | 源码 | 我们要做的 | 还缺 |", "|---|---|---|---|---|---|"]
    for c in manifest.get("components") or []:
        nt = c.get("notice") or {}
        if nt.get("own"):
            continue
        if not nt.get("spdx"):
            todo.append(f"组件 {c['name']}：组件清单里没写 notice")
        pend = nt.get("pending") or ""
        if pend:
            todo.append(f"组件 {c['name']}：{pend}")
        if not nt.get("source"):
            todo.append(f"组件 {c['name']}：没写源码在哪")
        pv = sorted({f"{p['version']}（{k}）" for k, p in (c.get("platforms") or {}).items() if p.get("version") and p["version"] != c["version"]})
        ver = c["version"] + ("；" + "、".join(pv) if pv else "")   # 有的平台单独写了版本（macOS 的 Python）
        pt = sorted({f"{'、'.join(p['notice_texts'])}（{k}）" for k, p in (c.get("platforms") or {}).items() if p.get("notice_texts")})
        L.append(f"| {c['name']} | {_md(ver)} | {_md(nt.get('spdx') or c.get('license'))} | {_md(nt.get('source') or '（待补）')} "
                 f"| {_md(nt.get('obligations') or '')}{'；许可文本：' + '、'.join(nt['texts']) if nt.get('texts') else ''}{'；' + '、'.join(pt) if pt else ''} | {_md(pend) or '—'} |")
        for b in nt.get("bundles") or []:   # 组件里静态链进去的库：原文从 packaging/licenses/ 拷到 licenses/<组件>/
            got = ""
            if b.get("text"):
                src = STANDARD / b["text"]
                if Path(b["text"]).is_absolute() or ".." in Path(b["text"]).parts:
                    todo.append(f"组件 {c['name']} 的 {b['name']}：text 要是 packaging/licenses/ 下的相对路径")
                elif src.is_file():
                    (lic_dir / c["name"]).mkdir(exist_ok=True)
                    shutil.copy2(src, lic_dir / c["name"] / src.name)
                    got = f"licenses/{c['name']}/{src.name}"
                else:
                    todo.append(f"组件 {c['name']} 的 {b['name']}：packaging/licenses/{b['text']} 不在")
            where = "（" + "、".join(b["platforms"]) + "）" if b.get("platforms") else ""
            what = "；".join(x for x in (b.get("note"), f"原文 {got}" if got else "") if x) or "附它自己的许可文件"
            L.append(f"| └ {_md(b['name'])}（随 {c['name']}{where}） | {_md(b.get('version') or '')} | {_md(b['spdx'])} | | {_md(what)} | |")
    L.append("")
    for c in manifest.get("components") or []:   # LGPL 要写明构建配置（packaging/build.py ffmpeg 写进来的）
        bc = (c.get("notice") or {}).get("build_config")
        if isinstance(bc, dict) and bc:
            L += [f"{c['name']} {c['version']} 每个平台的构建配置（configure 参数）：", ""]
            L += [f"- {plat}：`{conf}`" for plat, conf in sorted(bc.items())]
            L.append("")

    # 2. 编辑器
    L += ["## 2. mediar 编辑器（FilmCraft 0.20.1 + mediar 的补丁）", "",
          "mediar 编辑器是开源剪辑软件 FilmCraft 0.20.1 打上 mediar 的补丁（`editor/patches/`）编出来的。"
          "FilmCraft 按 MIT 或 Apache-2.0 许可发布；ArtCraft 的名字、字标和标志不在开源许可里，mediar 编辑器不用它们（补丁 0006）。", ""]
    notices_seen = set()
    if editor_src and (editor_src / "NOTICE").is_file():
        L += ["### FilmCraft 的 NOTICE", "", "```", (editor_src / "NOTICE").read_text(encoding="utf-8", errors="replace").rstrip(), "```", ""]
        for f in _license_files(editor_src):
            shutil.copy2(f, lic_dir / f"filmcraft-{f.name}")
    else:
        todo.append("编辑器：没给 --editor-src，FilmCraft 的 NOTICE 没附上")
    rows = merge_targets(audit) if audit else []
    for r in rows:
        if r.get("source", "").startswith("git+") and r.get("manifest_dir"):
            root = _repo_root_with_notice(Path(r["manifest_dir"]))
            if root and root not in notices_seen:
                notices_seen.add(root)
                repo = r["source"].split("+", 1)[1].split("?")[0]
                L += [f"### {repo} 的 NOTICE（编辑器按固定提交引用）", "", "```",
                      (root / "NOTICE").read_text(encoding="utf-8", errors="replace").rstrip(), "```", ""]

    # 字体（R-6）：编进编辑器的 craft-fonts
    if any(c.get("name") == "fonts" for c in manifest.get("components") or []):
        if not fonts:
            todo.append("编辑器的字体：没给 --fonts，字体的许可没附上")
        else:
            fa = font_audit.audit(fonts)
            todo += [f"编辑器的字体：{p}" for p in fa["problems"]]
            fdir = lic_dir / "fonts"
            fdir.mkdir()
            L += ["### 编进编辑器的字体（craft-fonts）", "",
                  f"共 {len(fa['fonts'])} 个字体，都按 SIL Open Font License 1.1 发布，字体文件原样编进程序；"
                  "每个字体的 OFL 原文在 `licenses/fonts/`。mediar 不改字体文件（粗体是画的时候合成的）。", "",
                  "| 字体 | 字重 | 版权 | 许可原文 | 保留字体名 |", "|---|---|---|---|---|"]
            for f in fa["fonts"]:
                info = fa["licences"].get(f["licence_file"]) or {}
                cr = (f.get("name_table") or {}).get("copyright") or "；".join(info.get("copyright") or [])
                dst = f"{Path(f['licence_file']).parent.name}-{Path(f['licence_file']).name}"
                src = Path(fonts) / f["licence_file"]
                if src.is_file() and not (fdir / dst).exists():
                    shutil.copy2(src, fdir / dst)
                L.append(f"| {_md(f['family'])} | {_md(f['style'])} | {_md(cr)} | licenses/fonts/{dst} | {_md('、'.join(info.get('reserved_names') or [])) or '—'} |")
            L.append("")

    # 3. Rust 依赖
    if not audit:
        todo.append("编辑器：没给 --editor-audit，Rust 依赖没列")
    else:
        third = [r for r in rows if r.get("source") != "workspace"]
        L += ["## 3. mediar 编辑器编进去的 Rust 包", "",
              f"平台：{'、'.join(audit['targets'])}；FilmCraft 源码 {audit.get('src_rev', '?')}；"
              f"从 filmcraft-cli 和 filmcraft 两个程序往下走普通依赖和构建依赖，共 {len(third)} 个第三方包"
              f"（另有 FilmCraft 自己的 {len(rows) - len(third)} 个，许可同上）。", ""]
        weak = [r for r in third if r["class"] == "weak"]
        choose = [r for r in third if r["class"] == "choose"]
        bad = [r for r in third if r["class"] == "bad"]
        if weak:
            L += ["### 弱传染的（按文件）", "",
                  "这些包按 MPL-2.0 这类许可发布：没改过，源码就是 crates.io 上同一个版本，也可以从下面的仓库地址取。", ""]
            L += [f"- {r['name']} {r['version']}（{r['license']}）{r['repository']}" for r in weak] + [""]
        if choose:
            L += ["### 几种许可任选一种的", ""] + [f"- {r['name']} {r['version']}：{r['license']}，选 {r['pick']}" for r in choose] + [""]
        if bad:
            L += ["### 还不能带的（要换掉或者拿到别的许可）", ""] + [f"- {r['name']} {r['version']}：{r['why']}" for r in bad] + [""]
            todo += [f"Rust 包 {r['name']} {r['version']}：{r['why']}" for r in bad]
        no_file: List[Dict[str, Any]] = []
        std_used: List[str] = []
        mit_filled: List[str] = []
        raw = json.loads(HOLDERS.read_text(encoding="utf-8")) if HOLDERS.is_file() else {}
        holders = {_repo_key(k): v for k, v in raw.items() if not k.startswith("_")}
        L += ["### 全部", "", "| 包 | 版本 | 许可 | 平台 | 仓库 |", "|---|---|---|---|---|"]
        for r in third:
            L.append(f"| {r['name']} | {r['version']} | {_md(r['license'])} | {_md(r['where'])} | {_md(r['repository'])} |")
            d = Path(r["manifest_dir"]) if r.get("manifest_dir") else None
            files = _license_files(d) if d and d.is_dir() else []
            if not files and d and r.get("source", "").startswith("git+"):   # git 引用的多包仓库：许可在仓库根上
                for up in list(d.parents)[:3]:
                    files = _license_files(up)
                    if files:
                        break
            dst = lic_dir / f"{r['name']}-{r['version']}"
            if files:
                dst.mkdir(exist_ok=True)
                for f in files:
                    shutil.copy2(f, dst / f.name)
                continue
            std = standard_texts(r.get("license") or "")
            if std:
                dst.mkdir(exist_ok=True)
                for p in std:
                    shutil.copy2(p, dst / p.name)
                std_used.append(f"{r['name']} {r['version']}（{r['license']}，附 {'、'.join(p.stem for p in std)} 原文）")
            elif mit_only(r.get("license") or "") and mit_holder(r, holders)[0]:
                who, basis = mit_holder(r, holders)
                dst.mkdir(exist_ok=True)
                (dst / "LICENSE-MIT").write_text(MIT_TEMPLATE.read_text(encoding="utf-8").replace("{copyright}", who), encoding="utf-8")
                mit_filled.append(f"{r['name']} {r['version']}：Copyright (c) {who}（按 {basis}）")
            else:
                no_file.append(r)
        L.append("")
        if std_used:
            L += ["### 包里没带许可文件、补了标准原文的", ""] + [f"- {x}" for x in std_used] + [""]
        if mit_filled:
            L += ["### 包里没带许可文件、按 MIT 原文补的", "",
                  "这些包只按 MIT 发布，包里没带许可文件；MIT 原文里的版权行按包的 Cargo.toml 写的作者填（去掉邮箱），"
                  "没写作者的按上游仓库许可文件里的版权人填（`packaging/licenses/copyright_holders.json`，每条写明出处）。", ""] + [f"- {x}" for x in mit_filled] + [""]
        if no_file:
            L += ["### 包里没带许可文件、也没有现成标准原文的", "", "要人补（这几种许可的原文里要写版权人）：", ""]
            L += [f"- {r['name']} {r['version']}（{r['license']}）" for r in no_file] + [""]
            todo += [f"Rust 包 {r['name']} {r['version']}：包里没带许可文件" for r in no_file]

    # 4. 还没并进来的
    L += ["## 4. 还没并进来的", ""] + [f"- {a}：{b}" for a, b in NOT_IN_MANIFEST] + [""]
    if todo:
        L += ["## 还缺什么（出正式安装包前要补齐）", ""] + [f"- {t}" for t in todo] + [""]
    (out_dir / "THIRD_PARTY_NOTICES.md").write_text("\n".join(L), encoding="utf-8")
    return {"todo": todo, "packages": len(rows), "license_dirs": len(list(lic_dir.iterdir()))}


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="生成 THIRD_PARTY_NOTICES.md（X-3）")
    ap.add_argument("--out", required=True, help="输出目录")
    ap.add_argument("--manifest", default=str(ROOT / "packaging" / "components.json"))
    ap.add_argument("--editor-audit", help="packaging/license_audit.py 的输出")
    ap.add_argument("--editor-src", help="FilmCraft 源码目录（取 NOTICE 和许可文件）")
    ap.add_argument("--fonts", help="编进编辑器的字体包 craft-fonts 的目录（R-6）")
    ap.add_argument("--strict", action="store_true", help="还有没定的就退出码 1（出安装包时用）")
    ap.add_argument("--strict-editor", action="store_true",
                    help="只看编辑器这一半（NOTICE、Rust 包）：有没定的就退出码 1（CI 用：运行时组件还等 R-2 到 R-4）")
    a = ap.parse_args(argv)
    manifest = json.loads(Path(a.manifest).read_text(encoding="utf-8"))
    audit = json.loads(Path(a.editor_audit).read_text(encoding="utf-8")) if a.editor_audit else None
    res = build(Path(a.out), manifest, audit, Path(a.editor_src) if a.editor_src else None, Path(a.fonts) if a.fonts else None)
    print(f"写到 {Path(a.out) / 'THIRD_PARTY_NOTICES.md'}：Rust 包 {res['packages']} 个，许可原文 {res['license_dirs']} 份")
    for t in res["todo"]:
        print(f"  还缺：{t}")
    editor_todo = [t for t in res["todo"] if t.startswith(("编辑器", "Rust 包"))]
    return 1 if (a.strict and res["todo"]) or (a.strict_editor and editor_todo) else 0


if __name__ == "__main__":
    sys.exit(main())
