"""`mediar update`（开发文档 C-6）的测试。本机起一个下载站（回环 http），不联网，约半分钟。

出两个版本的 core 包（0.1.0、0.2.0），0.1.0 用 `mediar runtime install core --from` 装进空的 MEDIAR_HOME，之后的命令都经
固定入口 `runtime/core/mediar.py` 跑（客户端配置里写的就是它）。签名用测试里的纯 Python Ed25519（Windows 上没有 openssl）。

1. 固定入口：装 core 以后有 `runtime/core/mediar.py`，经它跑 doctor；`mediar mcp install --client claude-code` 写的是它，
   不是某个版本的目录。
2. 不更新的情况（每种都不下载、不换版本）：没有认的公钥（退出码 2）、清单被改过、别的钥签的、清单地址是外网 http、
   清单写的校验值和包对不上（下载后核对不过）、这个平台没有包。
3. `--check` 报有新版本不装；`update` 装上 0.2.0，客户端配置不用改、经它跑的就是 0.2.0，Claude Code 里的 mediar 技能跟着换；再查是最新的；
   清单给旧版本（0.1.0）不降级；`mediar runtime use core 0.1.0` 回退，配置照样跟着走。
4. 发行版：清单地址用包里的 `UPDATE_URL`、公钥只认包里的，`MEDIAR_UPDATE_URL`、`MEDIAR_ROOT_PUBLIC_KEY_PATH` 不起作用。
5. 有 openssl 时：`packaging/build.py releases` 出的清单验得过；没给下载地址、有没提交的改动时拒绝。
6. MCP 的 `mediar_runtime`：status 报有没有新版本（查过的记 12 小时，过期才去查；签名不对当查不成），update 在后台换成新版本、
   Claude Code 的技能跟着换，wait 说要重开 mediar、怎么回退；没有清单地址时不报。

用法：python3 -X utf8 -I scripts/ci/test_update.py
"""
import base64
import functools
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import zipfile
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from studio import components as C  # noqa: E402
from studio.auth import ed25519 as E  # noqa: E402
from studio.auth.entitlement import _b64u_encode, _canonical_payload  # noqa: E402
from studio.auth.keys import kid_of  # noqa: E402

PY = [sys.executable, "-X", "utf8", "-I"]
PLAT = C.platform_key()
results = []


def check(name, ok, detail=""):
    results.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  —— {detail}" if detail and not ok else ""))


def run(cmd, **kw):
    kw.setdefault("capture_output", True)
    return subprocess.run(cmd, text=True, encoding="utf-8", errors="replace", timeout=600, **kw)


# ---- 测试用的签名（RFC 8032 5.1.6），验签用产品里的 studio/auth/ed25519.py ----

def _compress(pt):
    zi = pow(pt[2], E._P - 2, E._P)
    x, y = pt[0] * zi % E._P, pt[1] * zi % E._P
    return (y | ((x & 1) << 255)).to_bytes(32, "little")


class Key:
    def __init__(self, seed: bytes):
        h = hashlib.sha512(seed).digest()
        a = int.from_bytes(h[:32], "little")
        a &= (1 << 254) - 8
        a |= 1 << 254
        self.a, self.prefix = a, h[32:]
        self.pub = _compress(E._mul(a, E._G))
        self.pem = "-----BEGIN PUBLIC KEY-----\n" + base64.b64encode(E._SPKI_PREFIX + self.pub).decode() + "\n-----END PUBLIC KEY-----\n"

    def sign(self, msg: bytes) -> bytes:
        r = int.from_bytes(hashlib.sha512(self.prefix + msg).digest(), "little") % E._L
        R = _compress(E._mul(r, E._G))
        k = int.from_bytes(hashlib.sha512(R + self.pub + msg).digest(), "little") % E._L
        return R + ((r + k * self.a) % E._L).to_bytes(32, "little")


def feed(key: Key, version: str, platforms: dict, notes: str = "", **policy) -> dict:
    payload = {"channel": "stable", "published_at": 1764633600,
               "core": {"version": version, "notes": notes, "platforms": platforms, **policy}}
    return {"schema": "mediar.releases/1", "payload": payload,
            "signatures": [{"kid": kid_of(key.pem), "signature": _b64u_encode(key.sign(_canonical_payload(payload)))}]}


def main():
    tmp = Path(tempfile.mkdtemp(prefix="mediar_update_"))
    site = tmp / "site"
    site.mkdir()
    srv = ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(SimpleHTTPRequestHandler, directory=str(site)))
    SimpleHTTPRequestHandler.log_message = lambda *a, **k: None
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        key, other = Key(b"mediar-update-test-root".ljust(32, b"\0")), Key(b"somebody-else".ljust(32, b"\0"))
        check("测试的签名验得过（产品的验签）", E.verify(key.pub, b"x", key.sign(b"x")) and not E.verify(other.pub, b"x", key.sign(b"x")))
        (tmp / "root.pub").write_text(key.pem, encoding="utf-8")

        infos = {}
        for ver in ("0.1.0", "0.2.0"):
            out = tmp / f"build-{ver}"
            r = run([*PY, str(ROOT / "packaging" / "build.py"), "core", "--platform", PLAT, "--version", ver, "--out", str(out),
                     "--base-url", f"{base}/core/{ver}/", "--no-check", "--manifest-out", str(out / "components.json")])
            assert r.returncode == 0, r.stderr
            infos[ver] = json.loads(next(out.glob("mediar-core-*.json")).read_text(encoding="utf-8"))
            (site / "core" / ver).mkdir(parents=True)
            shutil.copy2(out / infos[ver]["file"], site / "core" / ver / infos[ver]["file"])
        spec = {v: {PLAT: {"url": i["url"], "sha256": i["sha256"], "size": i["size"]}} for v, i in infos.items()}

        home, work = tmp / "home", tmp / "work"
        home.mkdir(), work.mkdir()
        env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTHON", "MEDIAR_", "CLAUDE_CONFIG_DIR"))}
        env.update({"MEDIAR_HOME": str(home), "PYTHONIOENCODING": "utf-8", "MEDIAR_UPDATE_URL": f"{base}/releases.json",
                    "MEDIAR_ROOT_PUBLIC_KEY_PATH": str(tmp / "root.pub"), "CLAUDE_CONFIG_DIR": str(tmp / "claude"),
                    "NO_PROXY": "127.0.0.1,localhost", "no_proxy": "127.0.0.1,localhost"})
        r = run([*PY, str(ROOT / "scripts" / "mediar.py"), "runtime", "install", "core", "--from", str(site / "core" / "0.1.0" / infos["0.1.0"]["file"])],
                env={**env, "MEDIAR_COMPONENTS_MANIFEST": str(tmp / "build-0.1.0" / "components.json")}, cwd=work)
        check("装上 core 0.1.0", r.returncode == 0, r.stderr[-400:])

        # ① 固定入口
        entry = home / "runtime" / "core" / "mediar.py"
        mediar = [*PY, str(entry)]
        r = run([*mediar, "doctor", "--json"], env=env, cwd=work)
        check("① 有固定入口 runtime/core/mediar.py，经它跑 doctor", entry.is_file() and r.stdout.lstrip().startswith("{"), r.stderr[-400:])
        # 0.1.0 的技能和 0.2.0 不一样：mediar-qa 多一行，多一个 0.2.0 没有的 mediar-gone
        v1 = home / "runtime" / "core" / "0.1.0" / "skills"
        qa = v1 / "mediar-qa" / "SKILL.md"
        qa.write_text(qa.read_text(encoding="utf-8") + "\n0.1.0 才有的一行\n", encoding="utf-8")
        (v1 / "mediar-gone").mkdir()
        (v1 / "mediar-gone" / "SKILL.md").write_text("---\nname: mediar-gone\n---\n0.2.0 里没有了\n", encoding="utf-8")
        skills = tmp / "claude" / "skills"
        r = run([*mediar, "mcp", "install", "--client", "claude-code"], env=env, cwd=work)
        check("① mcp install 把这个版本的技能装进 Claude Code", "0.1.0 才有的一行" in (skills / "mediar-qa" / "SKILL.md").read_text(encoding="utf-8")
              and (skills / "mediar-gone").is_dir(), r.stdout[-300:] + r.stderr[-300:])
        try:
            cfg = json.loads((tmp / "claude" / ".claude.json").read_text(encoding="utf-8"))["mcpServers"]["mediar"]
        except (OSError, ValueError, KeyError):
            cfg = {}
        same = lambda a, b: os.path.normcase(str(Path(a).resolve())) == os.path.normcase(str(Path(b).resolve()))  # noqa: E731  Windows 的临时目录可能是 8.3 短名
        check("① mcp install 写的是固定入口，不是版本目录", any(a.endswith("mediar.py") and same(a, entry) for a in cfg.get("args") or []),
              f"{cfg} {r.stderr[-300:]}")
        client = [cfg.get("command") or sys.executable, *[a for a in (cfg.get("args") or []) if a != "mcp"]]

        def running_version():
            sb = tmp / "sb.zip"
            sb.unlink(missing_ok=True)
            rr = run([*client, "support-bundle", "--out", str(sb)], env=env, cwd=work)
            try:
                return json.loads(zipfile.ZipFile(sb).read("mediar-support/versions.json"))["mediar"]
            except (OSError, KeyError, ValueError, zipfile.BadZipFile):
                return f"跑不了：{rr.stderr[-300:]}"

        check("① 经客户端配置跑的是 0.1.0", running_version() == "0.1.0")

        def update(*args, extra_env=None, feed_doc=None):
            if feed_doc is not None:
                (site / "releases.json").write_text(json.dumps(feed_doc), encoding="utf-8")
            r = run([*mediar, "update", "--json", *args], env={**env, **(extra_env or {})}, cwd=work)
            try:
                return r.returncode, json.loads(r.stdout.strip().splitlines()[-1])
            except (ValueError, IndexError):
                return r.returncode, {"raw": r.stdout[-300:] + r.stderr[-300:]}

        def untouched():
            cur = json.loads((home / "runtime" / "core" / "current.json").read_text(encoding="utf-8"))
            return cur["version"] == "0.1.0" and not (home / "runtime" / "core" / "0.2.0").exists()

        # ② 不更新的情况
        good = feed(key, "0.2.0", spec["0.2.0"], notes="测试用的新版本")
        noanchor = {k: v for k, v in env.items() if k != "MEDIAR_ROOT_PUBLIC_KEY_PATH"}
        (site / "releases.json").write_text(json.dumps(good), encoding="utf-8")
        r = run([*mediar, "update", "--json"], env=noanchor, cwd=work)
        check("② 没有认的公钥：不更新，退出码 2", r.returncode == 2 and '"no_anchor"' in r.stdout and untouched(), r.stdout[-300:])
        tampered = json.loads(json.dumps(good))
        tampered["payload"]["core"]["platforms"][PLAT]["url"] = f"{base}/core/0.1.0/{infos['0.1.0']['file']}"
        rc, d = update(feed_doc=tampered)
        check("② 清单被改过：签名对不上，不更新", rc == 1 and d.get("code") == "bad_signature" and untouched(), str(d))
        rc, d = update(feed_doc=feed(other, "0.2.0", spec["0.2.0"]))
        check("② 别的钥签的：不更新", rc == 1 and d.get("code") == "bad_signature" and untouched(), str(d))
        rc, d = update("--feed", "http://example.invalid/releases.json")
        check("② 清单地址是外网 http：不取", rc == 1 and d.get("code") == "network" and untouched(), str(d))
        wrong = {PLAT: {**spec["0.2.0"][PLAT], "sha256": infos["0.1.0"]["sha256"]}}
        rc, d = update(feed_doc=feed(key, "0.2.0", wrong))
        check("② 清单的校验值和包对不上：核对不过，不换版本", rc == 1 and d.get("code") == "install" and untouched(), str(d))
        noplat = {p: spec["0.2.0"][PLAT] for p in ("win-x64", "mac-arm64", "mac-x64", "linux-x64") if p != PLAT}
        rc, d = update(feed_doc=feed(key, "0.2.0", noplat))
        check("② 这个平台没有包：不更新", rc == 1 and d.get("code") == "no_platform" and untouched(), str(d))

        # ③ 更新、不降级、回退
        rc, d = update("--check", feed_doc=good)
        check("③ --check：报有新版本，不装", rc == 0 and d.get("status") == "available" and d.get("latest") == "0.2.0"
              and d.get("notes") == "测试用的新版本" and untouched(), str(d))
        rc, d = update()
        check("③ update：装上 0.2.0", rc == 0 and d.get("status") == "updated" and d.get("previous") == "0.1.0"
              and (home / "runtime" / "core" / "0.1.0").is_dir(), str(d))
        check("③ 客户端配置没改，经它跑的是 0.2.0", running_version() == "0.2.0")
        sk = (d.get("skills") or [{}])[0]
        check("③ Claude Code 的技能跟着换成 0.2.0 的：改过的换掉，没有了的删掉", sk.get("updated") == ["mediar-qa"] and sk.get("removed") == ["mediar-gone"]
              and "0.1.0 才有的一行" not in (skills / "mediar-qa" / "SKILL.md").read_text(encoding="utf-8") and not (skills / "mediar-gone").exists(), str(d))
        rc, d = update()
        check("③ 再查：已经是最新的", rc == 0 and d.get("status") == "up_to_date" and d.get("current") == "0.2.0", str(d))
        rc, d = update(feed_doc=feed(key, "0.1.0", spec["0.1.0"]))
        check("③ 清单给旧版本：不降级", rc == 0 and d.get("status") == "up_to_date" and d.get("current") == "0.2.0", str(d))
        r = run([*mediar, "runtime", "use", "core", "0.1.0"], env=env, cwd=work)
        check("③ runtime use core 0.1.0 回退，配置照样跟着走", r.returncode == 0 and running_version() == "0.1.0", r.stderr[-300:])
        check("③ 回退时技能也回到 0.1.0 的", "0.1.0 才有的一行" in (skills / "mediar-qa" / "SKILL.md").read_text(encoding="utf-8")
              and (skills / "mediar-gone").is_dir() and "技能跟着换了" in r.stdout, r.stdout[-300:])

        # ⑥ MCP 里的 mediar_runtime：status 报新版本（查过的记 12 小时）、update 问过创作者以后在后台换
        def mcp_call(proc, n, name, args):
            proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": n, "method": "tools/call", "params": {"name": name, "arguments": args}}) + "\n")
            proc.stdin.flush()
            while True:
                line = proc.stdout.readline()
                if not line:
                    return True, {"raw": "MCP 服务退出了"}
                msg = json.loads(line)
                if msg.get("id") == n:
                    r = msg["result"]
                    text = "".join(c.get("text", "") for c in r.get("content", []) if c.get("type") == "text")
                    try:
                        return bool(r.get("isError")), json.loads(text)
                    except ValueError:
                        return bool(r.get("isError")), {"raw": text}

        cache = home / "runtime" / "core" / "update-check.json"
        (site / "releases.json").write_text(json.dumps(good), encoding="utf-8")
        srv_mcp = subprocess.Popen([*PY, str(home / "runtime" / "core" / "0.1.0" / "scripts" / "mediar_mcp.py"), "--studio-only",
                                    "--log-dir", str(tmp / "logs")], env=env, cwd=work, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL, text=True, encoding="utf-8")
        try:
            n = iter(range(1, 100))
            err, d = mcp_call(srv_mcp, next(n), "mediar_runtime", {"action": "status"})
            up = d.get("update") or {}
            check("⑥ status：12 小时内查过（刚才 mediar update 记下最新是 0.1.0）就不再去查，不报新版本",
                  not err and up.get("available") is False and up.get("latest") == "0.1.0" and "next" not in d, str(d)[:400])
            cache.unlink()
            err, d = mcp_call(srv_mcp, next(n), "mediar_runtime", {"action": "status"})
            up = d.get("update") or {}
            check("⑥ status：过期了再查，报有新版本 0.2.0 和这一版的说明，next 说先问创作者、要重开",
                  not err and up.get("available") is True and up.get("latest") == "0.2.0" and up.get("current") == "0.1.0"
                  and "测试用的新版本" in d.get("next", "") and 'mediar_runtime(action="update")' in d.get("next", "") and "重开" in d.get("next", "")
                  and cache.is_file(), str(d)[:400])
            cache.unlink()
            (site / "releases.json").write_text(json.dumps(feed(other, "0.3.0", spec["0.2.0"])), encoding="utf-8")
            err, d = mcp_call(srv_mcp, next(n), "mediar_runtime", {"action": "status"})
            up = d.get("update") or {}
            check("⑥ status：别的钥签的清单当查不成，不报新版本", not err and up.get("available") is False and up.get("error") == "bad_signature"
                  and "next" not in d, str(d)[:400])
            (site / "releases.json").write_text(json.dumps(good), encoding="utf-8")
            err, d = mcp_call(srv_mcp, next(n), "mediar_runtime", {"action": "update"})
            check("⑥ update：在后台换成 0.2.0（不看缓存，现查一遍）", not err and d.get("started") is True and (d.get("job") or {}).get("latest") == "0.2.0",
                  str(d)[:400])
            err, d = mcp_call(srv_mcp, next(n), "mediar_runtime", {"action": "wait", "timeout_s": 120})
            job = d.get("job") or {}
            cur = json.loads((home / "runtime" / "core" / "current.json").read_text(encoding="utf-8"))
            check("⑥ wait：装好了，next 说重开 mediar 才用上、怎么回退；current.json 是 0.2.0，0.1.0 还在",
                  not err and job.get("state") == "done" and "重开" in d.get("next", "") and "mediar runtime use core 0.1.0" in d.get("next", "")
                  and cur["version"] == "0.2.0" and (home / "runtime" / "core" / "0.1.0").is_dir(), str(d)[:400])
            check("⑥ Claude Code 的技能跟着换成 0.2.0 的", set(job.get("skills") or []) >= {"mediar-qa", "mediar-gone"}
                  and "0.1.0 才有的一行" not in (skills / "mediar-qa" / "SKILL.md").read_text(encoding="utf-8"), str(job)[:300])
            err, d = mcp_call(srv_mcp, next(n), "mediar_runtime", {"action": "status"})
            check("⑥ 再看 status：已经是最新的", not err and (d.get("update") or {}).get("available") is False
                  and (d.get("update") or {}).get("current") == "0.2.0", str(d)[:400])
            err, d = mcp_call(srv_mcp, next(n), "mediar_runtime", {"action": "update"})
            check("⑥ 再 update：已经是最新的，不下载", not err and d.get("already") is True and "最新" in d.get("next", ""), str(d)[:400])
        finally:
            srv_mcp.stdin.close()
            srv_mcp.terminate()
            srv_mcp.wait(timeout=20)
        r = run([*mediar, "runtime", "use", "core", "0.1.0"], env=env, cwd=work)   # 后面的测试从 0.1.0 接着
        nofeed = run([*PY, "-c", "import json, sys; sys.path.insert(0, sys.argv[1]); from studio import updater as U; print(json.dumps(U.check_cached()))",
                      str(ROOT)], env={k: v for k, v in env.items() if k != "MEDIAR_UPDATE_URL"}, cwd=work)
        check("⑥ 不知道去哪查（开发版没设 MEDIAR_UPDATE_URL）：不报，也不联网", nofeed.stdout.strip() == "null", nofeed.stdout + nofeed.stderr[-300:])

        # ⑦ 撤回和最低版本：本机的版本撤回了 / 太旧时提醒尽快更新（不拦工具）
        revoked = feed(key, "0.2.0", spec["0.2.0"], notes="修了丢字", revoked=[{"version": "0.1.0", "reason": "改数字卡会丢字"}])
        rc, d = update("--check", feed_doc=revoked)
        req = d.get("required") or {}
        check("⑦ --check：本机 0.1.0 在撤回名单里，required 是 revoked、带原因", rc == 0 and d.get("status") == "available"
              and req.get("why") == "revoked" and "改数字卡会丢字" in req.get("text", "") and running_version() == "0.1.0", str(d))
        r = run([*mediar, "update", "--check"], env=env, cwd=work)
        check("⑦ --check 的文字：说已经撤回、请尽快更新", r.returncode == 0 and "已经撤回" in r.stdout and "尽快更新到 0.2.0" in r.stdout, r.stdout[-300:])
        r = run([*mediar, "doctor"], env=env, cwd=work)
        rj = run([*mediar, "doctor", "--json"], env=env, cwd=work)
        try:
            dj = json.loads(rj.stdout)
        except ValueError:
            dj = {}
        check("⑦ doctor 按上次查的结果报撤回（不联网），--json 里是 update_required", "已经撤回" in r.stdout and "mediar update" in r.stdout
              and (dj.get("update_required") or {}).get("why") == "revoked", r.stdout[-300:] + rj.stdout[-200:])
        r = run([*mediar, "runtime", "use", "core", "0.1.0"], env=env, cwd=work)
        check("⑦ runtime use 换到撤回的版本：照换，说一声", r.returncode == 0 and "注意" in r.stdout and "已经撤回" in r.stdout, r.stdout[-300:])
        srv_mcp = subprocess.Popen([*PY, str(home / "runtime" / "core" / "0.1.0" / "scripts" / "mediar_mcp.py"), "--studio-only",
                                    "--log-dir", str(tmp / "logs")], env=env, cwd=work, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL, text=True, encoding="utf-8")
        try:
            n = iter(range(1, 100))
            err, d1 = mcp_call(srv_mcp, next(n), "mediar_account", {"action": "status"})
            err2, d2 = mcp_call(srv_mcp, next(n), "mediar_account", {"action": "status"})
            ur = d1.get("update_required") or {}
            check("⑦ MCP：这次会话第一个工具结果带一次 update_required（工具照常用），第二个不带",
                  not err and not err2 and ur.get("why") == "revoked" and ur.get("latest") == "0.2.0" and "改数字卡会丢字" in ur.get("next", "")
                  and "update_required" not in d2 and "connected" in json.dumps(d1), str(d1)[:400])
            err, d = mcp_call(srv_mcp, next(n), "mediar_runtime", {"action": "status"})
            check("⑦ MCP status：next 说现在就告诉创作者、建议马上更新", not err and "已经撤回" in d.get("next", "")
                  and "现在就告诉创作者" in d.get("next", "") and (d.get("update") or {}).get("required", {}).get("why") == "revoked", str(d)[:400])
        finally:
            srv_mcp.stdin.close()
            srv_mcp.terminate()
            srv_mcp.wait(timeout=20)
        rc, d = update("--check", feed_doc=feed(key, "0.2.0", spec["0.2.0"], min_version="0.2.0"))
        check("⑦ 最低版本 0.2.0：本机 0.1.0 太旧，required 是 below_min", rc == 0 and (d.get("required") or {}).get("why") == "below_min"
              and "最低要 0.2.0" in (d.get("required") or {}).get("text", ""), str(d))
        rc, d = update("--check", feed_doc=good)
        check("⑦ 清单里不再撤回、没有最低版本：required 是 null", rc == 0 and d.get("required") is None and d.get("status") == "available", str(d))
        rc, d = update("--check", feed_doc=feed(key, "0.2.0", spec["0.2.0"], revoked=["0.2.0"]))
        check("⑦ 撤回名单里有这次发的版本（签名是对的）：清单不对，不更新", rc == 1 and d.get("code") == "malformed" and "更高的版本" in d.get("error", ""), str(d))
        rc, d = update("--check", feed_doc=feed(key, "0.2.0", spec["0.2.0"], min_version="0.3.0"))
        check("⑦ 最低版本比这次发的还新：清单不对", rc == 1 and d.get("code") == "malformed", str(d))
        (home / "runtime" / "core" / "update-check.json").unlink(missing_ok=True)

        # ④ 发行版
        rel = tmp / "rel"
        r = run([*PY, str(ROOT / "packaging" / "build.py"), "core", "--platform", "linux-x64", "--out", str(rel), "--no-check",
                 "--release", "--root-pubkey", str(tmp / "root.pub"), "--update-url", "https://download.example.invalid/releases.json"])
        tree = tmp / "rel_tree"
        if r.returncode == 0:
            with tarfile.open(next(rel.glob("*.tar.gz"))) as t:
                t.extractall(tree, **({"filter": "data"} if hasattr(tarfile, "data_filter") else {}))
        other_pub = tmp / "other.pub"
        other_pub.write_text(other.pem, encoding="utf-8")
        probe = ("import json, sys; sys.path.insert(0, sys.argv[1])\n"
                 "from studio import updater as U\nfrom studio.auth.keys import anchors, kid_of\n"
                 "print(json.dumps({'feed': U.feed_url(), 'kids': [kid_of(p) for p in sum(anchors(), [])]}))")
        rr = run([*PY, "-c", probe, str(tree)], env={**env, "MEDIAR_ROOT_PUBLIC_KEY_PATH": str(other_pub)}, cwd=work)
        try:
            got = json.loads(rr.stdout)
        except ValueError:
            got = {}
        check("④ 发行版：清单地址和公钥只用包里的，环境变量不起作用", r.returncode == 0
              and got.get("feed") == "https://download.example.invalid/releases.json" and got.get("kids") == [kid_of(key.pem)],
              f"{got} {r.stderr[-300:]} {rr.stderr[-300:]}")
        r = run([*PY, str(ROOT / "packaging" / "build.py"), "core", "--platform", "linux-x64", "--out", str(tmp / "bad"), "--no-check",
                 "--release", "--root-pubkey", str(tmp / "root.pub"), "--update-url", "http://download.example.invalid/releases.json"])
        check("④ 发行版的 --update-url 不是 https：拒绝", r.returncode == 2)

        # ⑤ packaging/build.py releases（要 openssl 签名）
        openssl = shutil.which("openssl")
        if not openssl:
            print("SKIP  ⑤ 没有 openssl，测不了 build.py releases 的签名")
        else:
            priv = run([openssl, "genpkey", "-algorithm", "ED25519"]).stdout
            (tmp / "real.key").write_text(priv, encoding="utf-8")
            (tmp / "real.pub").write_text(run([openssl, "pkey", "-pubout"], input=priv).stdout, encoding="utf-8")
            out = tmp / "releases.json"
            pub_dir = tmp / "build-https"   # 正式的下载地址只收 https
            run([*PY, str(ROOT / "packaging" / "build.py"), "core", "--platform", PLAT, "--version", "0.2.0", "--out", str(pub_dir),
                 "--base-url", "https://download.example.invalid/core/0.2.0/", "--no-check"])
            r = run([*PY, str(ROOT / "packaging" / "build.py"), "releases", "--core-dir", str(pub_dir), "--sign-key",
                     str(tmp / "real.key"), "--out", str(out), "--notes", "修了几个问题"], env={**env, "SOURCE_DATE_EPOCH": "1764633600"})
            dirty = infos["0.2.0"]["dirty"]
            if dirty:
                check("⑤ 有没提交的改动：build.py releases 拒绝", r.returncode == 2 and "-dirty" in r.stderr, r.stderr[-300:])
            else:
                rr = run([*mediar, "update", "--check", "--json", "--feed", str(out)],
                         env={**env, "MEDIAR_ROOT_PUBLIC_KEY_PATH": str(tmp / "real.pub")}, cwd=work)
                check("⑤ build.py releases 出的清单验得过", r.returncode == 0 and '"latest": "0.2.0"' in rr.stdout, r.stderr[-300:] + rr.stdout[-300:])
                rr = run([*mediar, "update", "--check", "--json", "--feed", str(out)], env=env, cwd=work)
                check("⑤ 换一把认的钥就验不过", '"bad_signature"' in rr.stdout, rr.stdout[-300:])
                out2 = tmp / "releases-revoke.json"
                r = run([*PY, str(ROOT / "packaging" / "build.py"), "releases", "--core-dir", str(pub_dir), "--sign-key", str(tmp / "real.key"),
                         "--out", str(out2), "--revoke", "0.1.0:改数字卡会丢字", "--min-version", "0.1.5"], env=env)
                rr = run([*mediar, "update", "--check", "--json", "--feed", str(out2)],
                         env={**env, "MEDIAR_ROOT_PUBLIC_KEY_PATH": str(tmp / "real.pub")}, cwd=work)
                try:
                    req = json.loads(rr.stdout.strip().splitlines()[-1]).get("required") or {}
                except (ValueError, IndexError):
                    req = {}
                check("⑤ build.py releases --revoke --min-version：签进清单，本机 0.1.0 报撤回", r.returncode == 0 and req.get("why") == "revoked"
                      and "改数字卡会丢字" in req.get("text", ""), r.stderr[-300:] + rr.stdout[-300:])
                r = run([*PY, str(ROOT / "packaging" / "build.py"), "releases", "--core-dir", str(pub_dir), "--sign-key", str(tmp / "real.key"),
                         "--out", str(tmp / "y.json"), "--revoke", "0.2.0"], env=env)
                check("⑤ build.py releases 撤回这次发的版本：拒绝", r.returncode == 2 and "更高的版本" in r.stderr and not (tmp / "y.json").exists(),
                      r.stderr[-300:])
            nourl = tmp / "build-nourl"
            run([*PY, str(ROOT / "packaging" / "build.py"), "core", "--platform", PLAT, "--out", str(nourl), "--no-check"])
            r = run([*PY, str(ROOT / "packaging" / "build.py"), "releases", "--core-dir", str(nourl), "--sign-key", str(tmp / "real.key"),
                     "--out", str(tmp / "x.json")])
            check("⑤ 包没有下载地址：build.py releases 拒绝", r.returncode == 2 and not (tmp / "x.json").exists(), r.stderr[-300:])
    finally:
        srv.shutdown()
        shutil.rmtree(tmp, ignore_errors=True)
    failed = [n for n, ok in results if not ok]
    print(f"\n{len(results) - len(failed)}/{len(results)} 通过")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
