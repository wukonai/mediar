"""`packaging/build.py core`（开发文档 R-8）的测试。不联网，约半分钟。

1. 同一个提交出两遍，包逐字节一样（tar.gz 和 zip 都是）；自检过了，MCP 工具不是 0 个。
2. 包里只有该有的：`studio/`、`skills/`、`bin/`、`integrations/urjarvis/`、几个 scripts、组件清单、MEDIAR_CORE.json；
   没有测试、Hub、工具、缓存；`bin/mediar` 可执行（tar 的权限和 zip 的外部属性）。
3. 用 `--manifest-out` 写的清单 `mediar runtime install core --from <包>` 装进空的 MEDIAR_HOME；装好的 `bin/mediar`
   在仓库外面跑 `doctor --json`；排查包的 versions.json 报包里的版本和提交。
5. 装好的 `bin/mediar` 找 Python：`MEDIAR_PYTHON` → `MEDIAR_HOME/runtime/python/<current.txt 记的版本>/`（mac 的
   `python/bin/python3`、Windows 的 `python.exe`）→ 系统的；版本号带路径的、目录里没有的不认。
4. `--release`：包里的 `studio/_build.py` 是发行版（RELEASE、根公钥、默认 Hub），`MEDIAR_COMPONENTS_MANIFEST` 不起作用；
   不给公钥、给私钥、Hub 不是 https、不加 --release 却给 --hub，都拒绝（退出码 2），不出包。

用法：python3 -X utf8 -I scripts/ci/test_build_core.py
"""
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from studio import components as C  # noqa: E402

PY = [sys.executable, "-X", "utf8", "-I"]
BUILD = [*PY, str(ROOT / "packaging" / "build.py"), "core"]
PLAT = C.platform_key()
WIN = os.name == "nt"
results = []


def check(name, ok, detail=""):
    results.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  —— {detail}" if detail and not ok else ""))


def run(cmd, **kw):
    kw.setdefault("capture_output", True)
    return subprocess.run(cmd, text=True, encoding="utf-8", errors="replace", timeout=600, **kw)


def clean_env(home: Path, **extra):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTHON", "MEDIAR_"))}
    env.update({"MEDIAR_HOME": str(home), "PYTHONIOENCODING": "utf-8"}, **extra)
    return env


def names(archive: Path):
    """{路径: 可执行}"""
    if archive.suffix == ".zip":
        with zipfile.ZipFile(archive) as z:
            return {i.filename: bool((i.external_attr >> 16) & 0o111) for i in z.infolist()}
    with tarfile.open(archive) as t:
        return {m.name: bool(m.mode & 0o111) for m in t.getmembers()}


def launcher_python(home: Path, launcher, work: Path, tmp: Path):
    """⑤ 启动器用按需装的 Python：MEDIAR_PYTHON 优先，其次 MEDIAR_HOME/runtime/python/<current.txt>/，坏的记录不认。
    按需装的 Python 用 venv 假扮（sys.executable 是 venv 里的路径），用没用上看 doctor 报的 python.source。"""
    rt = home / "runtime" / "python"
    d = rt / "9.9.9"
    venv = d if WIN else d / "python"   # 组件清单：Windows 解到版本目录根上、入口 python.exe；mac 解到 python/、入口 bin/python3
    if WIN:   # Windows 的 venv 把 python.exe 放在 Scripts\ 里，挪到根上（转发程序在自己旁边或上一层找 pyvenv.cfg）
        tmpv = tmp / "venv"
        if run([sys.executable, "-m", "venv", "--without-pip", str(tmpv)]).returncode:
            print("SKIP  ⑤ 建不了 venv，假扮不了按需装的 Python")
            return
        d.mkdir(parents=True)
        shutil.copy2(tmpv / "Scripts" / "python.exe", d / "python.exe")
        shutil.copy2(tmpv / "pyvenv.cfg", d / "pyvenv.cfg")
    elif run([sys.executable, "-m", "venv", "--without-pip", str(venv)]).returncode or not (venv / "bin" / "python3").exists():
        print("SKIP  ⑤ 建不了 venv，假扮不了按需装的 Python")
        return
    (rt / "current.txt").write_text("9.9.9", encoding="utf-8")

    def doctor_with(**extra):
        r = run([*launcher, "doctor", "--json"], env=clean_env(home, **extra), cwd=work)
        try:
            py = json.loads(r.stdout).get("python") or {}
        except ValueError:
            py = {}
        return r.returncode in (0, 1) and bool(py), py.get("source") == "managed", r, py

    ok, used, r, py = doctor_with()
    check("⑤ 没设 MEDIAR_PYTHON：用按需装的 Python，doctor 报 managed", ok and used, f"python={py} {r.stderr[-300:]}")
    ok, used, r, py = doctor_with(MEDIAR_PYTHON=sys.executable)
    check("⑤ 设了 MEDIAR_PYTHON：用它", ok and not used and py.get("source") == "system", f"python={py} {r.stderr[-300:]}")
    if not WIN:   # Windows 上回退到 py -3.12，CI 机器不一定有，只在 mac / Linux 上测
        for bad in ("../9.9.9", "8.8.8"):
            (rt / "current.txt").write_text(bad, encoding="utf-8")
            ok, used, r, py = doctor_with()
            check(f"⑤ current.txt 是 {bad!r}：不用按需目录、回退到 python3", ok and not used, f"python={py} {r.stderr[-300:]}")


def main():
    tmp = Path(tempfile.mkdtemp(prefix="mediar_build_core_"))
    try:
        plats = sorted({"linux-x64", "win-x64", PLAT})
        a, b = tmp / "a", tmp / "b"
        p_flags = [x for p in plats for x in ("--platform", p)]
        r1 = run([*BUILD, *p_flags, "--out", str(a), "--manifest-out", str(a / "components.json")])
        check("出包（带自检）退出码 0", r1.returncode == 0, r1.stdout[-800:] + r1.stderr[-800:])
        r2 = run([*BUILD, *p_flags, "--out", str(b), "--no-check"])
        check("不自检也能出包", r2.returncode == 0, r2.stderr[-500:])
        infos = {p: json.loads((a / f).read_text(encoding="utf-8")) for p in plats
                 for f in os.listdir(a) if f.endswith(".json") and f.startswith("mediar-core-") and f"-{p}." in f}
        same = all((a / i["file"]).read_bytes() == (b / i["file"]).read_bytes() for i in infos.values())
        check("① 出两遍逐字节一样（tar.gz、zip）", len(infos) == len(plats) and same)
        chk = infos["linux-x64"].get("check") or {}
        check("① 自检过了、MCP 工具不是 0 个", chk.get("ok") and (chk.get("tools") or 0) > 0, json.dumps(chk, ensure_ascii=False)[:600])

        # ② 内容
        for p in ("linux-x64", "win-x64"):
            n = names(a / infos[p]["file"])
            bad = [x for x in n if x.startswith(("scripts/ci/", "hub/", "cloud/", "research_lab/", "tools/", "editor/", "work/", "inputs/", "docs/", "shell/", "app/"))
                   or "/references/" in f"/{x}" or "/core/research/" in f"/{x}"
                   or x.endswith(".html")
                   or x.rsplit("/", 1)[-1] in ("build_seg01.py", "empirical_corpus.json", "playbooks.json", "presets.json",
                                               "style_presets_96.json", "de_ai_check.py", "platform_compliance_check.py",
                                               "preflight_check.py", "registry_fe.json")
                   or "__pycache__" in x or x.endswith(".pyc") or x.startswith("/") or ".." in x.split("/")]
            need = ["MEDIAR_CORE.json", "bin/mediar", "bin/mediar.cmd", "scripts/mediar.py", "scripts/mediar_mcp.py",
                    "packaging/components.json", "studio/__init__.py", "integrations/urjarvis/make_bundle.py"]
            check(f"② {p}：没有不该带的、该有的都在", not bad and all(x in n for x in need),
                  f"多了 {bad[:5]}，缺 {[x for x in need if x not in n]}")
            check(f"② {p}：bin/mediar 可执行、其余不是", n.get("bin/mediar") and not n.get("scripts/mediar.py"))
            arc_path = a / infos[p]["file"]
            leaked_docs = []
            leak_tokens = ("empirical_corpus", "playbooks.json", "ENGINE.md", "qa_s.py", "de_ai_check.py", "PRIVATE KEY")
            if p == "win-x64":
                with zipfile.ZipFile(arc_path) as zf:
                    for name in n:
                        if (name.startswith("skills/") and name.endswith(".md")) or name == "studio/README.md":
                            txt = zf.read(name).decode("utf-8", errors="replace")
                            hits = [tok for tok in leak_tokens if tok.lower() in txt.lower()]
                            if hits:
                                leaked_docs.append(f"{name}:{hits}")
            else:
                with tarfile.open(arc_path) as tf:
                    for name in n:
                        if (name.startswith("skills/") and name.endswith(".md")) or name == "studio/README.md":
                            txt = tf.extractfile(name).read().decode("utf-8", errors="replace")
                            hits = [tok for tok in leak_tokens if tok.lower() in txt.lower()]
                            if hits:
                                leaked_docs.append(f"{name}:{hits}")
            check(f"② {p}：skills/ 与 studio/README.md 不含内部仓库与机密引用", not leaked_docs, str(leaked_docs[:5]))
            meta = json.loads(zipfile.ZipFile(a / infos[p]["file"]).read("MEDIAR_CORE.json") if p == "win-x64"
                              else tarfile.open(a / infos[p]["file"]).extractfile("MEDIAR_CORE.json").read())
            check(f"② {p}：MEDIAR_CORE.json 写着平台和版本", meta["platform"] == p and meta["version"] == infos[p]["version"]
                  and meta["release"] is False and meta["files"] == len(n))
        # 校验 MCP 工具对外暴露的 tools/list 文案不含内部引用
        sys.path.insert(0, str(ROOT / "scripts"))
        import mediar_mcp as _mm  # noqa: E402
        tool_leak_tokens = ("empirical_corpus", "ENGINE.md", "qa_s.py", "assets_s.py", "build_audio", "de_ai_check")
        leaked_tools = [f"{name}:{[t for t in tool_leak_tokens if t.lower() in desc.lower()]}"
                        for name, desc, _, _ in _mm.TOOLS
                        if any(t.lower() in desc.lower() for t in tool_leak_tokens)]
        check("② MCP tools/list 描述不含内部仓库与机密引用", not leaked_tools, str(leaked_tools[:5]))

        # ③ 用 mediar runtime install --from 装，装好的跑起来
        home = tmp / "home"
        home.mkdir()
        env = clean_env(home, MEDIAR_COMPONENTS_MANIFEST=str(a / "components.json"))
        info = infos[PLAT]
        r = run([*PY, str(ROOT / "scripts" / "mediar.py"), "runtime", "install", "core", "--from", str(a / info["file"])], env=env, cwd=tmp)
        cur_path = home / "runtime" / "core" / "current.json"
        cur = json.loads(cur_path.read_text(encoding="utf-8")) if cur_path.exists() else {}
        inst = home / "runtime" / "core" / info["version"]
        check("③ runtime install core --from 装上了", r.returncode == 0 and cur.get("sha256") == info["sha256"]
              and (inst / "MEDIAR_CORE.json").is_file(), r.stdout[-400:] + r.stderr[-400:])
        work = tmp / "elsewhere"
        work.mkdir()
        launcher = [str(inst / "bin" / "mediar.cmd")] if WIN else [str(inst / "bin" / "mediar")]
        env2 = clean_env(home, MEDIAR_PYTHON=sys.executable)
        r = run([*launcher, "doctor", "--json"], env=env2, cwd=work)
        try:
            doc = json.loads(r.stdout)
        except ValueError:
            doc = {}
        check("③ 装好的 bin/mediar 在仓库外面跑 doctor", r.returncode in (0, 1) and "runtime" in doc, r.stdout[-300:] + r.stderr[-400:])
        sb = tmp / "sb.zip"
        r = run([*launcher, "support-bundle", "--out", str(sb)], env=env2, cwd=work)
        try:
            ver = json.loads(zipfile.ZipFile(sb).read("mediar-support/versions.json"))
        except (OSError, KeyError, ValueError, zipfile.BadZipFile):
            ver = {}
        check("③ 排查包报包里的版本和提交", ver.get("mediar") == info["version"] and ver.get("git") == info["commit"] + ("-dirty" if info["dirty"] else "")
              and (ver.get("components") or {}).get("core", {}).get("version") == info["version"], json.dumps(ver, ensure_ascii=False)[:400] + r.stderr[-300:])
        launcher_python(home, launcher, work, tmp)

        # ④ 发行版
        keys = tmp / "keys"
        keys.mkdir()
        openssl = shutil.which("openssl")
        if not openssl:
            print("SKIP  ④ 没有 openssl，生成不了测试公钥")
        else:
            priv = run([openssl, "genpkey", "-algorithm", "ED25519"]).stdout
            (keys / "root.key").write_text(priv, encoding="utf-8")
            (keys / "root.pub").write_text(run([openssl, "pkey", "-pubout"], input=priv).stdout, encoding="utf-8")
            rel = tmp / "rel"
            r = run([*BUILD, "--platform", "linux-x64", "--out", str(rel), "--release", "--hub", "https://hub.example.invalid/",
                     "--root-pubkey", str(keys / "root.pub")])
            check("④ 发行版出包、自检过了", r.returncode == 0, r.stdout[-600:] + r.stderr[-400:])
            tree = tmp / "rel_tree"
            with tarfile.open(next(rel.glob("*.tar.gz"))) as t:
                t.extractall(tree, **({"filter": "data"} if hasattr(tarfile, "data_filter") else {}))
            probe = ("import json, sys; sys.path.insert(0, sys.argv[1])\n"
                     "from studio import _build, components as C\n"
                     "print(json.dumps({'release': _build.RELEASE, 'hub': _build.DEFAULT_HUB, 'root': _build.ROOT_PUBLIC_KEY_PEM,"
                     " 'manifest': str(C.manifest_path())}))")
            r = run([*PY, "-c", probe, str(tree)], env=clean_env(tmp / "home2", MEDIAR_COMPONENTS_MANIFEST=str(a / "components.json"),
                                                               MEDIAR_DEV_MODE="1"), cwd=work)
            try:
                got = json.loads(r.stdout)
            except ValueError:
                got = {}
            check("④ 包里是发行版：RELEASE、根公钥、默认 Hub", got.get("release") is True and got.get("hub") == "https://hub.example.invalid"
                  and "PUBLIC KEY" in (got.get("root") or ""), r.stdout[-300:] + r.stderr[-300:])
            check("④ 发行版不认 MEDIAR_COMPONENTS_MANIFEST", Path(got.get("manifest") or "/").resolve() == (tree / "packaging" / "components.json").resolve())
            meta = json.loads((tree / "MEDIAR_CORE.json").read_text(encoding="utf-8"))
            check("④ MEDIAR_CORE.json 写着 release", meta.get("release") is True)
            bads = [
                ("不给公钥", ["--release", "--hub", "https://h.example.invalid"]),
                ("给私钥", ["--release", "--root-pubkey", str(keys / "root.key")]),
                ("Hub 不是 https", ["--release", "--hub", "http://h.example.invalid", "--root-pubkey", str(keys / "root.pub")]),
                ("没加 --release 给 --hub", ["--hub", "https://h.example.invalid"]),
            ]
            for label, extra in bads:
                out = tmp / f"bad_{len(results)}"
                r = run([*BUILD, "--platform", "linux-x64", "--out", str(out), "--no-check", *extra])
                check(f"④ 拒绝：{label}", r.returncode == 2 and not list(out.glob("*.tar.gz")) and "出包失败" in r.stderr, r.stderr[-300:])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    failed = [n for n, ok in results if not ok]
    print(f"\n{len(results) - len(failed)}/{len(results)} 通过")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
