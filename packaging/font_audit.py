"""字体许可核对（开发文档 R-6）：mediar 编辑器编进去的字体包 craft-fonts（CRAFT_FONTS_DIR，见 editor/README.md）。

    python3 packaging/font_audit.py --fonts tools/craft-fonts [--out <audit.json>]

按字体包的 fonts/manifest.txt 逐个核对：
- 文件在、sha256 和清单一样；
- 清单写的许可是 OFL-1.1，许可文件在、原文确实是 SIL Open Font License 1.1（认几句固定的话）；
- 字体文件自己的 name 表：版权（nameID 0）、许可说明（13）、许可网址（14）；许可说明没提 OFL 的只记提示（老字体的元数据，以许可文件为准）；
- 抽出许可文件里的「保留字体名」（Reserved Font Name）：mediar 不改字体文件（合成粗体是画的时候算的），用不着改名，
  但保留名要列进许可声明，以后真要改字体时知道哪些名字不能用。
有一项不对就退出码 1。packaging/notices.py --fonts 用同一个 audit() 生成许可声明里的字体那一节。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import struct
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

OFL_MARKERS = ("SIL OPEN FONT LICENSE", "Version 1.1", "PERMISSION & CONDITIONS", "Reserved Font Name",
               "Original or Modified Versions of the Font Software may be bundled")
NAME_IDS = {0: "copyright", 1: "family", 13: "license", 14: "license_url"}


def read_manifest(root: Path) -> List[Dict[str, str]]:
    """fonts/manifest.txt：每行 family | style | file | scripts | licence | licence file | sha256 | source。"""
    rows = []
    for line in (root / "fonts" / "manifest.txt").read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        f = [x.strip() for x in line.split(" | ")]
        if len(f) != 8:
            raise ValueError(f"manifest.txt 这一行不是 8 列：{line[:120]}")
        rows.append(dict(zip(("family", "style", "file", "scripts", "licence", "licence_file", "sha256", "source"), f)))
    return rows


def name_table(path: Path) -> Dict[str, str]:
    """TrueType / OpenType 的 name 表里几个字段（Windows 英文的优先，没有再用 Mac 的）。读不了是空的。"""
    try:
        data = path.read_bytes()
        num = struct.unpack(">H", data[4:6])[0]
        off = None
        for i in range(num):
            tag, _, t_off, _ = struct.unpack(">4sIII", data[12 + 16 * i: 28 + 16 * i])
            if tag == b"name":
                off = t_off
        if off is None:
            return {}
        _, count, str_off = struct.unpack(">HHH", data[off: off + 6])
        found: Dict[int, tuple] = {}
        for i in range(count):
            pid, eid, lid, nid, ln, o = struct.unpack(">HHHHHH", data[off + 6 + 12 * i: off + 18 + 12 * i])
            if nid not in NAME_IDS:
                continue
            raw = data[off + str_off + o: off + str_off + o + ln]
            if pid == 3:
                rank, text = (0 if lid == 0x409 else 1), raw.decode("utf-16-be", "replace")
            elif pid == 1 and eid == 0:
                rank, text = 2, raw.decode("latin-1")
            else:
                continue
            if nid not in found or rank < found[nid][0]:
                found[nid] = (rank, text.strip())
        return {NAME_IDS[k]: v[1] for k, v in found.items()}
    except (OSError, struct.error, IndexError):
        return {}


def licence_header(text: str) -> Dict[str, Any]:
    """许可文件开头（「This Font Software is licensed under」之前）的版权行和保留字体名。"""
    head = re.split(r"This Font Software is licensed under", text, maxsplit=1)[0]
    copyright_lines = [ln.strip() for ln in head.splitlines() if ln.strip().lower().startswith("copyright")]
    flat = " ".join(head.split())
    reserved: List[str] = []
    for m in re.finditer(r"Reserved Font Names?\s+(.+?)(?:\.\s|\.$|\)|$)", flat):
        reserved += [x.strip().strip('"“”') for x in re.split(r",|\band\b", m.group(1)) if x.strip()]
    return {"copyright": copyright_lines, "reserved_names": reserved}


def audit(root: Path, verify_hash: bool = True) -> Dict[str, Any]:
    root = Path(root)
    problems: List[str] = []
    notes: List[str] = []
    fonts: List[Dict[str, Any]] = []
    licences: Dict[str, Dict[str, Any]] = {}
    try:
        rows = read_manifest(root)
    except (OSError, ValueError) as e:
        return {"root": str(root), "fonts": [], "licences": {}, "problems": [f"读不了字体清单：{e}"], "notes": []}
    for r in rows:
        p = root / r["file"]
        item: Dict[str, Any] = {k: r[k] for k in ("family", "style", "file", "scripts", "licence", "licence_file", "source")}
        if not p.is_file():
            problems.append(f"{r['file']}：文件不在")
            fonts.append(item)
            continue
        item["bytes"] = p.stat().st_size
        if verify_hash and hashlib.sha256(p.read_bytes()).hexdigest() != r["sha256"]:
            problems.append(f"{r['file']}：sha256 和清单不一样")
        if r["licence"] != "OFL-1.1":
            problems.append(f"{r['file']}：清单写的许可是 {r['licence']}，不是 OFL-1.1")
        names = name_table(p)
        item["name_table"] = names
        lic_text = " ".join([names.get("license", ""), names.get("license_url", "")])
        if "open font license" not in lic_text.lower() and "ofl" not in lic_text.lower():   # 老字体的元数据（NanumGothic）：以许可文件为准
            notes.append(f"{r['file']}：字体自己的许可说明里没提 OFL（{lic_text[:80] or '空'}），以清单和许可文件为准")
        lf = r["licence_file"]
        if lf not in licences:
            lp = root / lf
            if not lp.is_file():
                problems.append(f"{lf}：许可文件不在")
                licences[lf] = {"ok": False}
            else:
                text = lp.read_text(encoding="utf-8", errors="replace")
                flat = " ".join(text.split()).lower()
                missing = [m for m in OFL_MARKERS if m.lower() not in flat]
                if missing:
                    problems.append(f"{lf}：不像 SIL OFL 1.1 原文（缺「{missing[0]}」）")
                licences[lf] = {"ok": not missing, **licence_header(text)}
        fonts.append(item)
    for lf, info in licences.items():   # 许可文件里没写版权行的（Noto CJK）：版权在字体的 name 表里，要有
        if info.get("ok") and not info.get("copyright"):
            users = [f for f in fonts if f["licence_file"] == lf]
            if not all((f.get("name_table") or {}).get("copyright") for f in users):
                problems.append(f"{lf}：许可文件和字体文件里都没有版权声明")
    return {"root": str(root), "fonts": fonts, "licences": licences, "problems": problems, "notes": notes}


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="核对 craft-fonts 的许可（R-6）")
    ap.add_argument("--fonts", required=True, help="字体包目录（里面有 fonts/manifest.txt）")
    ap.add_argument("--out", help="把结果写成 JSON")
    a = ap.parse_args(argv)
    res = audit(Path(a.fonts))
    if a.out:
        Path(a.out).parent.mkdir(parents=True, exist_ok=True)
        Path(a.out).write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    reserved = sorted({n for i in res["licences"].values() for n in i.get("reserved_names", [])})
    print(f"字体 {len(res['fonts'])} 个、许可文件 {len(res['licences'])} 份；保留字体名：{'、'.join(reserved) or '没有'}")
    for p in res["problems"]:
        print(f"  不对：{p}")
    for n in res["notes"]:
        print(f"  提示：{n}")
    return 1 if res["problems"] else 0


if __name__ == "__main__":
    sys.exit(main())
