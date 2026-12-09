"""租约验签（studio/auth/ed25519.py + entitlement.py）：不用 openssl、不用网络，Windows / macOS / Linux 都要过。

    python3 -X utf8 -I scripts/ci/test_lease_verify.py

1–2 用 RFC 8032 第 7.1 节的向量和一份预先签好的租约（私钥已丢弃）；3 是发行版开关（studio/_build.py）；
4 在有 openssl 的机器上和 Hub 的签名对一遍，没有就跳过；5 是防时钟回拨（A-5）；最后报一下这台机器的 openssl 能不能验 Ed25519（只报不判）。
"""
import atexit
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

# 不碰跑测试的人自己的 ~/.mediar：会话、租约、公钥和时钟记录、工具调用记录都在那里
os.environ["MEDIAR_HOME"] = tempfile.mkdtemp(prefix="mediar_home_test_")
atexit.register(shutil.rmtree, os.environ["MEDIAR_HOME"], True)

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from studio import _build  # noqa: E402
from studio.auth import ed25519, resolve_entitlement, sign_lease_ed25519, sign_lease_hmac, verify_lease_document  # noqa: E402

RFC8032 = [   # (公钥, 消息, 签名)
    ("d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a", "",
     "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e065224901555fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b"),
    ("3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c", "72",
     "92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69da085ac1e43e15996e458f3613d0f11d8c387b2eaeb4302aeeb00d291612bb0c00"),
    ("fc51cd8e6218a1a38da47ed00230f0580816ed13ba3303ac5deb911548908025", "af82",
     "6291d657deec24024827e69c3abe01a30ce548a284743a445e3680d7db5ac3ac18ff9b538d16f290ae67f760984dc6594a7c15e9716ed28dc027beceea1ec40a"),
]
L = 2**252 + 27742317777372353535851937790883648493

FIXTURE_PUB = """-----BEGIN PUBLIC KEY-----
MCowBQYDK2VwAyEAbbdwOSTkk/PyPEBAOpUeGBCRNtcI95tZzhsbEe+r+Z4=
-----END PUBLIC KEY-----
"""
FIXTURE_LEASE = {
    "schema": "mediar.lease/1", "alg": "Ed25519",
    "payload": {"sub": "u_fixture", "mode": "mcp", "plan": "mediar_mcp", "iat": 1796000000, "exp": 1796086400,
                "offline_grace_until": 1796345600, "note": "测试夹具，私钥已丢弃"},
    "signature": "wYGsrGanuVJ4pV_cL77HUKiMUytkhSLAgOakCdgJ-W_oIGKfIBFprifbc2IaAPlXut9Y0nsCn0CqS1U--vsaDw",
}
T0 = 1796000000
OTHER_PUB = FIXTURE_PUB.replace("bbdwOSTkk", "bbdwOSTkl")


class Env:
    """临时改环境变量和 _build 常量，出来时还原。"""
    def __init__(self, env=None, **build):
        self.env, self.build = env or {}, build

    def __enter__(self):
        self.old_env = {k: os.environ.get(k) for k in self.env}
        for k, v in self.env.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
        self.old_build = {k: getattr(_build, k) for k in self.build}
        for k, v in self.build.items():
            setattr(_build, k, v)

    def __exit__(self, *exc):
        for k, v in self.old_env.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
        for k, v in self.old_build.items():
            setattr(_build, k, v)


CLEAN = {k: None for k in ("MEDIAR_DEV_MODE", "MEDIAR_ENFORCE_AUTH", "JARVIS_SESSION_TOKEN", "MEDIAR_LAUNCH_MODE",
                           "MEDIAR_LEASE_PUBLIC_KEY_PEM", "MEDIAR_LEASE_PUBLIC_KEY_PATH", "MEDIAR_LEASE_HMAC_SECRET", "MEDIAR_LEASE_PATH")}


def main():
    # 1. RFC 8032 向量；改一位、S 加上群的阶、长度不对都要拒绝
    for i, (pk, msg, sig) in enumerate(RFC8032):
        pk, msg, sig = bytes.fromhex(pk), bytes.fromhex(msg), bytes.fromhex(sig)
        other = bytes.fromhex(RFC8032[(i + 1) % 3][0])
        assert ed25519.verify(pk, msg, sig)
        assert not ed25519.verify(pk, msg + b"\x00", sig)
        assert not ed25519.verify(pk, msg, bytes([sig[0] ^ 1]) + sig[1:])
        assert not ed25519.verify(pk, msg, sig[:63] + bytes([sig[63] ^ 0x10]))
        s_plus_l = (int.from_bytes(sig[32:], "little") + L).to_bytes(32, "little")
        assert not ed25519.verify(pk, msg, sig[:32] + s_plus_l)          # 不规范的 S
        assert not ed25519.verify(pk[:31], msg, sig) and not ed25519.verify(pk, msg, sig[:63])
        assert not ed25519.verify(other, msg, sig)                        # 别人的公钥
    assert not ed25519.verify(b"\xff" * 32, b"", bytes(64))              # 公钥不在曲线上
    assert ed25519.public_key_from_pem("不是 PEM") is None
    assert ed25519.public_key_from_pem("-----BEGIN PUBLIC KEY-----\nAAAA\n-----END PUBLIC KEY-----") is None
    print("[PASS] 1. RFC 8032 向量 3 组；改消息、改签名、S 不规范、长度不对、坏公钥都拒绝")

    # 2. 预先签好的租约：验得过；改内容、换公钥、过了宽限期、套餐不对都不行
    with Env(CLEAN, RELEASE=False):
        t = time.perf_counter()
        r = verify_lease_document(FIXTURE_LEASE, mode="mcp", now_ts=T0 + 10, ed25519_public_pem=FIXTURE_PUB)
        first_ms = (time.perf_counter() - t) * 1000
        assert r["valid"] and r["plan"] == "mediar_mcp" and not r["in_offline_grace"], r
        t = time.perf_counter()
        for _ in range(50):
            verify_lease_document(FIXTURE_LEASE, mode="mcp", now_ts=T0 + 10, ed25519_public_pem=FIXTURE_PUB)
        cached_ms = (time.perf_counter() - t) * 1000 / 50
        bad = json.loads(json.dumps(FIXTURE_LEASE))
        bad["payload"]["plan"] = "jarvis_all"
        assert verify_lease_document(bad, mode="mcp", now_ts=T0, ed25519_public_pem=FIXTURE_PUB)["reason"] == "invalid_signature"
        assert verify_lease_document(FIXTURE_LEASE, mode="mcp", now_ts=T0, ed25519_public_pem=OTHER_PUB)["reason"] == "invalid_signature"
        assert verify_lease_document(FIXTURE_LEASE, mode="mcp", now_ts=T0, ed25519_public_pem="乱写")["reason"] == "invalid_ed25519_public_key"
        assert verify_lease_document(FIXTURE_LEASE, mode="mcp", now_ts=T0)["reason"] == "missing_ed25519_public_key"
        g = verify_lease_document(FIXTURE_LEASE, mode="mcp", now_ts=T0 + 86400 + 3600, ed25519_public_pem=FIXTURE_PUB)
        assert g["valid"] and g["in_offline_grace"] and g["needs_refresh"], g
        assert verify_lease_document(FIXTURE_LEASE, mode="mcp", now_ts=T0 + 86400 + 73 * 3600, ed25519_public_pem=FIXTURE_PUB)["reason"] == "lease_expired"
        assert verify_lease_document(FIXTURE_LEASE, mode="standalone", now_ts=T0, ed25519_public_pem=FIXTURE_PUB)["reason"].startswith("plan_not_allowed")
    print(f"[PASS] 2. 预签租约：纯 Python 验签 {first_ms:.0f} 毫秒，之后走缓存 {cached_ms:.2f} 毫秒；改内容 / 换公钥 / 过期 / 套餐不对都拒绝")

    # 3. 发行版开关
    with tempfile.TemporaryDirectory(prefix="mediar_lease_") as td:
        lp = Path(td) / "lease.json"
        none = Path(td) / "none.json"
        lp.write_text(json.dumps(FIXTURE_LEASE), encoding="utf-8")
        with Env(CLEAN, RELEASE=False):                       # 开发版：不强制时放行，MEDIAR_DEV_MODE 也放行
            assert resolve_entitlement(mode="mcp", lease_path=none)["source"] == "dev_unrestricted"
            with Env({"MEDIAR_DEV_MODE": "1"}):
                assert resolve_entitlement(mode="mcp", lease_path=none, enforce=True)["ok"]
            assert not resolve_entitlement(mode="mcp", lease_path=none, enforce=True)["ok"]
        with Env(CLEAN, RELEASE=True, LEASE_PUBLIC_KEY_PEM=FIXTURE_PUB):
            ok = resolve_entitlement(mode="mcp", lease_path=lp, now_ts=T0 + 10)
            assert ok["ok"] and ok["enforced"] and ok["source"] == "signed_offline_lease", ok
            assert not resolve_entitlement(mode="mcp", lease_path=none, enforce=False)["ok"]            # 参数关不掉
            with Env({"MEDIAR_DEV_MODE": "1", "MEDIAR_ENFORCE_AUTH": "0"}):
                assert not resolve_entitlement(mode="mcp", lease_path=none)["ok"]                        # 环境变量关不掉
            with Env({"JARVIS_SESSION_TOKEN": "随便写"}):
                j = resolve_entitlement(mode="jarvis", lease_path=none)
                assert not j["ok"] and j["mode"] == "jarvis", j                                          # 有这个变量不等于有授权
                assert resolve_entitlement(mode="jarvis", lease_path=lp, now_ts=T0 + 10)["ok"]           # 形态 3 同样验租约
            hs = sign_lease_hmac(dict(FIXTURE_LEASE["payload"]), "s3cret")
            with Env({"MEDIAR_LEASE_HMAC_SECRET": "s3cret"}):
                assert verify_lease_document(hs, mode="mcp", now_ts=T0)["reason"] == "unsupported_alg:HS256"
        with Env({**CLEAN, "MEDIAR_LEASE_PUBLIC_KEY_PEM": FIXTURE_PUB}, RELEASE=True, LEASE_PUBLIC_KEY_PEM=OTHER_PUB):
            r = resolve_entitlement(mode="mcp", lease_path=lp, now_ts=T0 + 10)                           # 只认包里的公钥
            assert not r["ok"] and r["reason"] == "invalid_signature", r
            assert not verify_lease_document(FIXTURE_LEASE, mode="mcp", now_ts=T0, ed25519_public_pem=FIXTURE_PUB)["valid"]
        with Env(CLEAN, RELEASE=True, LEASE_PUBLIC_KEY_PEM=""):
            assert resolve_entitlement(mode="mcp", lease_path=lp, now_ts=T0 + 10)["reason"] == "missing_ed25519_public_key"
        with Env({**CLEAN, "JARVIS_SESSION_TOKEN": "x"}, RELEASE=False):                                 # 开发版也一样：开关删了（J-1 以后）
            j = resolve_entitlement(mode="jarvis", lease_path=none, enforce=True)
            assert not j["ok"] and j.get("source") != "jarvis_host_session", j
    print("[PASS] 3. 发行版：强制校验关不掉，MEDIAR_DEV_MODE / JARVIS_SESSION_TOKEN 不放行，只认包里的公钥，不收 HS256")

    # 4. 和 openssl 对一遍（Hub 用它签）；这台机器没有或签不了就跳过
    openssl = shutil.which("openssl")
    signed = None
    if openssl:
        with tempfile.TemporaryDirectory(prefix="mediar_lease_") as td:
            key = Path(td) / "k.pem"
            try:
                subprocess.run([openssl, "genpkey", "-algorithm", "ed25519", "-out", str(key)], check=True, capture_output=True)
                pub = subprocess.run([openssl, "pkey", "-in", str(key), "-pubout"], check=True, capture_output=True, text=True).stdout
                signed = [(sign_lease_ed25519({"sub": f"u{i}", "plan": "mediar_mcp", "exp": T0 + i, "n": "字" * i}, key.read_text()), pub) for i in range(8)]
            except Exception as e:
                print(f"[SKIP] 4. 这台机器的 openssl 签不了 Ed25519：{type(e).__name__}")
        if signed:
            with Env(CLEAN, RELEASE=False):
                for doc, pub in signed:
                    assert verify_lease_document(doc, mode="mcp", now_ts=T0 - 1, ed25519_public_pem=pub)["valid"]
                    doc["payload"]["exp"] += 1
                    assert verify_lease_document(doc, mode="mcp", now_ts=T0 - 1, ed25519_public_pem=pub)["reason"] == "invalid_signature"
            print("[PASS] 4. openssl 现签的 8 份租约，纯 Python 都验得过，改一个字段都验不过")
    else:
        print("[SKIP] 4. 这台机器没有 openssl（验签不需要它）")

    clock_rollback()

    # 只报不判：系统 openssl 的情况，说明为什么验签不能靠它
    if openssl:
        v = subprocess.run([openssl, "version"], capture_output=True, text=True).stdout.strip()
        print(f"[INFO] 系统 openssl：{v}（{openssl}）")
    else:
        print("[INFO] 系统 openssl：没有")
    print("全部通过")


def clock_rollback():
    """5. 防时钟回拨（开发文档 A-5）：用预签租约（iat=T0，到期 T0+1 天，宽限到 T0+4 天）和假的本机时钟。"""
    from studio.auth import entitlement as E
    exp, grace = FIXTURE_LEASE["payload"]["exp"], FIXTURE_LEASE["payload"]["offline_grace_until"]
    saved = E._wall_clock
    with tempfile.TemporaryDirectory(prefix="mediar_clock_") as td, \
            Env({**CLEAN, "MEDIAR_HOME": td, "MEDIAR_LEASE_PUBLIC_KEY_PEM": FIXTURE_PUB}, RELEASE=False):
        (Path(td) / "auth").mkdir()
        (Path(td) / "auth" / "lease.json").write_text(json.dumps(FIXTURE_LEASE), encoding="utf-8")
        clock = Path(td) / "auth" / "clock.json"

        def at(ts):
            E._wall_clock = lambda: float(ts)
            return resolve_entitlement(mode="mcp", enforce=True)

        def seen():
            return json.loads(clock.read_text(encoding="utf-8"))["max_seen"]

        try:
            r = at(T0 + 3600)
            assert r["ok"] and abs(seen() - (T0 + 3600)) < 1, (r, clock.read_text())
            r = at(T0 - 5 * 86400)                        # 拨到签发之前：按记的时间算，照样能用
            assert r["ok"] and not r.get("in_offline_grace"), r
            r = at(grace + 3600)                          # 宽限期也过了
            assert not r["ok"] and r["reason"] == "lease_expired", r
            r = at(T0 + 7200)                             # 拨回去：过期的租约不复活
            assert not r["ok"] and r["reason"] == "lease_expired", r
            E._wall_clock = lambda: float(seen() - 300)   # 慢 5 分钟（正常的误差）：用本机时间，不当成回拨
            assert E.effective_now(T0) == seen() - 300
            E._wall_clock = lambda: float(seen() - 601)   # 慢 10 分钟以上：按记的时间
            assert E.effective_now(T0) == seen()
            clock.unlink()                                # 没有记录：租约的 iat 是下限，不会把人锁死
            r = at(T0 - 86400)
            assert r["ok"], r
            clock.write_text(json.dumps({"max_seen": grace + 10 * 86400}), encoding="utf-8")   # 本机时钟往后跳过
            r = at(T0 + 3600)
            assert not r["ok"] and r["reason"] == "lease_expired", r
            bad = json.loads(json.dumps(FIXTURE_LEASE))
            bad["payload"]["iat"] = T0 + 3600
            assert not E.reset_clock_from_lease(bad) and seen() == grace + 10 * 86400   # 签名不对的不认
            assert E.reset_clock_from_lease(FIXTURE_LEASE) and seen() == T0             # 续到新租约：按 Hub 的 iat 重置
            r = at(T0 + 3600)
            assert r["ok"], r
        finally:
            E._wall_clock = saved
    print("[PASS] 5. 防时钟回拨：拨到签发之前照样能用、拨回去过期的不复活、慢 5 分钟不误判、没有记录不锁死、"
          "往后跳过的时钟在续到新租约时按 Hub 的时间纠正、签名不对的租约不能改记录")


if __name__ == "__main__":
    main()
