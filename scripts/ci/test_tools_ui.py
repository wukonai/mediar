"""开发文档 S-9：app/ 退役以后，封面工坊、合规扫描、配音 / 数字人配置在 client.js 里的样子，和配音 / 数字人的本机一次性网页。

1. 本机一次性网页（studio/provider_page.py）：只认 127.0.0.1 / localhost 的 Host、只认网址上的码；表单要带页面里的码、
   Origin 不对拒；服务不认识、网址不是 http(s)、单价不是数、两样都不改的都 400；保存一次以后关；过期的关。
   key 只进 providers.json（POSIX 上 0600），页面、进度文件、setup.json 里只有「已填 / 没填」；留空不改 key、勾「删掉」删 key、
   「删掉这里的配置」回到没配置；没配的那一种不动。
2. `mediar setup providers`（studio/setup.py）：进度文件先写网址和到期时间，保存以后写 done 和新的配置摘要；过期写 failed。
   setup.json 里有 providers 摘要。
3. mediar-mcp 调完 create_cover / check_script / dissect_reference_video / create_publish_pack 写 <记录目录>/studio.json（只留稿子开头 40 个字；
   拆参考视频只记文件名、几个数、蓝图像哪一类和开头 15 秒的图，没拆成的不记；发布包记主标题、每个平台几条要改 / 提醒、发布包.md 在哪，
   不记简介原文）；调了 mediar_runtime、拆参考视频以后
   重写扩展装没装（extensions：拆参考视频）；别的工具不写。
4. client.js（scripts/ci/client_card_check.cjs 在 Node 里画，不要浏览器）：
   - 封面、查稿子的卡片：摘要、状态、要改的几条、验收图、「在右栏的 mediar 工具里看」；
   - 右栏「mediar 工具」：没填主标题时按钮是灰的；填了以后替创作者发的话里有主标题、副标题、风格、眉标；查稿子、改写两个按钮发的话；
     最近一次的封面（三张、验收图、放在哪）和查稿结果（每条要改 / 提醒、平台、怎么改）；
   - 右栏「拆参考视频」：扩展装好了时填路径、赛道，按钮替创作者发的话里有路径（去掉引号）和赛道，最近一次拆的结果；
     没装、没有设置表单（形态 3）时按钮替创作者请 agent 装；有设置表单（形态 1）时「装（约 N MB）」直接经 setupRequest 起
     mediar setup ext research；还没读到扩展状态时不说「这个版本不能」；
   - 右栏「发布包」（决策记录 #134）：没填「这条讲什么」时按钮是灰的；填了以后替创作者发的话里有内容、合集、下期预告、最近做的封面，
     说明只出文字、不上传不发布；最近一次（主标题、每个平台的 ✗ / !、要改的几条、发布包.md 在哪）；发布包的卡片（几个平台、几条要先改）；
   - 右栏「找选题」「数据复盘」（决策记录 #210）：不再是灰按钮，没有「即将推出」一节了；找选题不填也能按（替创作者请 agent 出三张卡），
     「先记下这个想法」要填了才能按；数据复盘填了后台的数才能按，发的话里有哪条片、发布后多久、贴的数；两节各显示本机的选题库和账本
     （几张、定了哪张、该读数的、最近一次复盘先改哪一关、下一期要改的一件事）；四个工具的卡片；界面上没有「Remotion」，没有「动效模板」；
   - 引导「扩展功能」一步：列出拆参考视频（「装」按钮经 setupRequest），不提 Remotion；能装的都装了时不画；
   - 设置里「配音和数字人」：读到的服务、音色、key 填没填；等保存时给「在浏览器里打开」；出错写原因；页面上没有 key。
5. 接入包里不再有 mediar_modules.js，仓库里没有 app/。

用法：python -X utf8 -I scripts/ci/test_tools_ui.py [--node node]
"""
from __future__ import annotations

import argparse
import atexit
import http.client
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "integrations" / "urjarvis"))

os.environ["MEDIAR_HOME"] = tempfile.mkdtemp(prefix="mediar_home_test_")
atexit.register(shutil.rmtree, os.environ["MEDIAR_HOME"], True)
for k in list(os.environ):   # 跑测试的人自己的服务配置不算
    if k.startswith(("MEDIAR_TTS_", "MEDIAR_AVATAR_", "JARVIS_")) or k in ("MEDIAR_PROVIDERS_CONFIG", "OPENAI_API_KEY", "ELEVENLABS_API_KEY",
                                                                          "MINIMAX_API_KEY", "HEYGEN_API_KEY"):
        del os.environ[k]
os.environ["MEDIAR_NO_BROWSER"] = "1"
WORK = Path(tempfile.mkdtemp(prefix="mediar_tools_ui_"))
atexit.register(shutil.rmtree, str(WORK), True)
os.chdir(WORK)   # 当前目录下的 .env、.mediar/providers.json 也会被读：换到空目录

from studio import provider_page as PP  # noqa: E402
from studio import setup as SETUP  # noqa: E402
from studio.providers import config as PC  # noqa: E402

KEY = "sk-test-SECRET-9f3a77c1e2"
KEY2 = "sk-test-OTHER-41b0d2aa"
FAILS = []


def check(name, ok, detail=""):
    print(("[PASS] " if ok else "[FAIL] ") + name + ("" if ok else f"  {detail}"))
    if not ok:
        FAILS.append(name)


def req(page, method="GET", path=None, body=None, host=None, headers=None):
    c = http.client.HTTPConnection("127.0.0.1", page.port, timeout=10)
    h = {"Host": host or f"127.0.0.1:{page.port}", **(headers or {})}
    data = None
    if body is not None:
        data = urllib.parse.urlencode(body).encode()
        h["Content-Type"] = "application/x-www-form-urlencoded"
    c.request(method, path or urllib.parse.urlsplit(page.url).path, body=data, headers=h)
    r = c.getresponse()
    out = r.status, r.read().decode("utf-8", "replace"), dict(r.getheaders())
    c.close()
    return out


def form(page, **kw):
    base = {"form_token": page.form_token, "tts.provider": PP.KEEP, "avatar.provider": PP.KEEP}
    base.update({k.replace("__", "."): v for k, v in kw.items()})
    return base


def providers_doc():
    p = PC.user_config_path()
    return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}


def all_text(d: Path):
    out = []
    for f in d.rglob("*"):
        if f.is_file():
            try:
                out.append((f, f.read_text(encoding="utf-8", errors="replace")))
            except OSError:
                pass
    return out


def part_page():
    s = PP.summary()
    has_mac_say = bool(shutil.which("say"))
    exp_tts_src = "local_fallback" if has_mac_say else "unconfigured"
    check("1. 没配过：数字人没配置，配音无 key（macOS 落本机 say 兜底，其余平台没配置）",
          (s["tts"]["ready"] == has_mac_say) and not s["avatar"]["ready"] and not s["tts"]["has_key"] and s["tts"]["source"] == exp_tts_src, s)

    page = PP.ProviderPage().start()
    try:
        st, body, hdr = req(page)
        check("1. 网页：对的网址 200，带 CSP、no-store、Referrer-Policy same-origin（不带到别处、自己提交时有 Origin）、不让嵌",
              st == 200 and "default-src 'none'" in hdr.get("Content-Security-Policy", "") and hdr.get("Cache-Control") == "no-store"
              and hdr.get("Referrer-Policy") == "same-origin" and hdr.get("X-Frame-Options") == "DENY", (st, hdr))
        check("1. 网页：两样默认都是「不在这里配」", body.count(f"<option value='{PP.KEEP}' selected>") == 2, body[:400])
        check("1. 网页：localhost 的 Host 也认", req(page, host=f"localhost:{page.port}")[0] == 200)
        check("1. 网页：别的 Host（DNS 重绑定）400", req(page, host=f"evil.example:{page.port}")[0] == 400)
        check("1. 网页：码不对 404", req(page, path="/p/" + "x" * 32)[0] == 404 and req(page, path="/")[0] == 404)
        check("1. 保存：没带页面里的码 403", req(page, "POST", body={"tts.provider": "minimax"})[0] == 403)
        check("1. 保存：别的网站提交的（Origin 不对）403",
              req(page, "POST", body=form(page, tts__provider="minimax"), headers={"Origin": "https://evil.example"})[0] == 403)
        check("1. 保存：Origin 是 null 的（沙箱里的页面、file:// 提交的）也 403",
              req(page, "POST", body=form(page, tts__provider="minimax"), headers={"Origin": "null"})[0] == 403)
        bad = {
            "服务不认识": form(page, tts__provider="evil_tts"),
            "接口地址不是 http(s)": form(page, tts__provider="openai_compatible", tts__api_base="file:///etc/passwd"),
            "单价不是数": form(page, avatar__provider="heygen", avatar__price_cny_per_minute="一块"),
            "两样都不改": form(page),
            "字段里有换行": form(page, tts__provider="minimax", tts__voice_id="a\nb"),
        }
        got = {k: req(page, "POST", body=v) for k, v in bad.items()}
        check("1. 保存：填错的都 400，页面上写原因，什么都没存（" + "、".join(bad) + "）",
              all(r[0] == 400 and "class=err" in r[1] for r in got.values()) and not PC.user_config_path().exists(),
              {k: (r[0], r[1][-200:]) for k, r in got.items()})
        st, body, _ = req(page, "POST", body=form(page, tts__provider="openai_compatible", tts__voice_id="alloy",
                                                  tts__api_base="https://api.example.com/v1", tts__api_key=KEY,
                                                  tts__price_cny_per_1k_chars="0.2"))
        check("1. 保存：对的 200「保存好了」", st == 200 and "保存好了" in body, (st, body[-300:]))
        state, cur = page.wait()
        doc = providers_doc()
        check("1. 保存以后：providers.json 里有配音这一节和 key，数字人那一节没动",
              doc.get("tts", {}).get("api_key") == KEY and doc["tts"].get("voice_id") == "alloy" and doc["tts"].get("price_cny_per_1k_chars") == 0.2
              and "avatar" not in doc, doc)
        if os.name == "posix":
            mode = stat.S_IMODE(PC.user_config_path().stat().st_mode)
            check("1. providers.json 只有本人能读（0600）", mode == 0o600, oct(mode))
        check("1. wait() 返回保存了和新的摘要（key 只说已填）",
              state == "saved" and cur["tts"]["has_key"] and cur["tts"]["provider"] == "openai_compatible" and KEY not in json.dumps(cur), (state, cur))
    finally:
        page.close()
    try:
        req(page)
        closed = False
    except OSError:
        closed = True
    check("1. 保存一次以后网页关了", closed)

    page = PP.ProviderPage().start()
    try:
        st, body, _ = req(page)
        check("1. 再开：配音预先选好 openai_compatible、key 写「已填，留空不改」，页面里没有 key",
              st == 200 and "<option value='openai_compatible' selected>" in body and "已填，留空不改" in body and KEY not in body
              and "alloy" in body, body[:600])
        st, _, _ = req(page, "POST", body=form(page, tts__provider="openai_compatible", tts__voice_id="nova"))
        doc = providers_doc()
        check("1. key 留空：改了音色，key 还在", st == 200 and doc["tts"].get("api_key") == KEY and doc["tts"]["voice_id"] == "nova", doc)
        check("1. 保存过的网页再提交 410", req(page, "POST", body=form(page, tts__provider="minimax"))[0] in (410, -1))
    except OSError:
        check("1. 保存过的网页再提交 410", True)
    finally:
        page.close()

    page = PP.ProviderPage().start()
    try:
        req(page, "POST", body=form(page, tts__provider="openai_compatible", tts__clear_key="1", avatar__provider="heygen",
                                    avatar__avatar_id="anna", avatar__api_key=KEY2))
        page.wait()
    finally:
        page.close()
    doc = providers_doc()
    check("1. 勾「删掉已填的 key」删配音的 key；数字人这次配上", "api_key" not in doc["tts"] and doc["avatar"].get("api_key") == KEY2
          and doc["avatar"]["avatar_id"] == "anna", doc)

    page = PP.ProviderPage().start()
    try:
        _, body, _ = req(page)
        req(page, "POST", body=form(page, tts__provider=PP.CLEAR))
        page.wait()
    finally:
        page.close()
    doc = providers_doc()
    s = PP.summary()
    check("1. 自己配过的那一种有「删掉这里的配置」；删了以后回到默认状态，数字人还在",
          f"value='{PP.CLEAR}'" in body and not doc.get("tts") and s["tts"]["source"] == exp_tts_src and not s["tts"]["has_key"]
          and s["avatar"]["ready"] and s["avatar"]["has_key"], (doc, s))

    page = PP.ProviderPage(ttl_s=0.4).start()
    t0 = time.time()
    state, cur = page.wait()
    check("1. 过期：10 分钟（这里 0.4 秒）没人保存就关，返回 expired", state == "expired" and cur is None and time.time() - t0 < 5, state)


def part_setup():
    d = WORK / "logs"
    seen = {}

    def browser(url):   # 「浏览器」：看一眼进度文件里的网址，再替创作者填表
        def go():
            time.sleep(0.2)
            seen["pending"] = json.loads((d / "setup-providers.json").read_text(encoding="utf-8"))
            u = urllib.parse.urlsplit(url)
            c = http.client.HTTPConnection(u.hostname, u.port, timeout=10)
            c.request("GET", u.path)
            r = c.getresponse()
            html = r.read().decode()
            ft = html.split("name=form_token value='")[1].split("'")[0]
            c.close()
            c = http.client.HTTPConnection(u.hostname, u.port, timeout=10)
            c.request("POST", u.path, body=urllib.parse.urlencode({"form_token": ft, "tts.provider": "minimax", "tts.group_id": "g1",
                                                                     "tts.api_key": KEY, "avatar.provider": "heygen"}),
                      headers={"Content-Type": "application/x-www-form-urlencoded"})
            seen["status"] = c.getresponse().status
            c.close()
        threading.Thread(target=go, daemon=True).start()

    os.environ.pop("MEDIAR_NO_BROWSER", None)
    try:
        doc = SETUP.run("providers", [], dir=str(d), job_id="p1", open_browser=browser)
    finally:
        os.environ["MEDIAR_NO_BROWSER"] = "1"
    pend = seen.get("pending") or {}
    check("2. mediar setup providers：等保存时进度文件里有网址和到期时间", pend.get("state") == "pending" and pend.get("id") == "p1"
          and str(pend.get("url", "")).startswith("http://127.0.0.1:") and pend.get("expires_at", 0) > time.time(), pend)
    check("2. 保存以后进度文件写 done 和新的配置摘要，网址清掉", seen.get("status") == 200 and doc["state"] == "done" and doc.get("url") is None
          and doc["providers"]["tts"]["provider"] == "minimax" and doc["providers"]["tts"]["has_key"], doc)
    st = json.loads((d / "setup.json").read_text(encoding="utf-8"))
    check("2. setup.json 里有 providers 摘要", st.get("providers", {}).get("tts", {}).get("provider") == "minimax", st.get("providers"))
    leaked = [str(f) for f, t in all_text(d) if KEY in t]
    check("2. key 不在记录目录的任何文件里（只在 providers.json）", not leaked and providers_doc()["tts"]["api_key"] == KEY, leaked)

    PP.TTL_S, old = 0.4, PP.TTL_S
    try:
        SETUP.run("providers", [], dir=str(d), job_id="p2")
        failed = None
    except SETUP.SetupError as e:
        failed = str(e)
    finally:
        PP.TTL_S = old
    job = json.loads((d / "setup-providers.json").read_text(encoding="utf-8"))
    check("2. 过期：报错、进度文件写 failed 和原因", failed and "没有保存" in failed and job["state"] == "failed" and job["id"] == "p2", (failed, job))
    check("2. ACTIONS 里有 providers", "providers" in SETUP.ACTIONS)


def part_studio_json():
    import mediar_mcp as M
    d = WORK / "mcp-logs"
    fake = M.Skills.__new__(M.Skills)   # 不起 FilmCraft：只用写 studio.json 的几个方法
    fake.log_dir = str(d)
    text = "全网第一最强 AI 视频工具！加我微信 vx123456 立刻暴富，" + "后面还有很长的一段稿子。" * 20
    M.Skills.write_studio(fake, "check_script", {"script_text": text}, {
        "ok": False, "stats": {"chars": len(text)}, "fails": ["[G11_P1_PRIVATE_TRAFFIC_DIVERSION] 检出站外导流"], "warns": ["[W_DE_AI] 句式重复"],
        "compliance": {"summary": {"FAIL": 1}, "findings": [{"level": "FAIL", "code": "G11_P1_PRIVATE_TRAFFIC_DIVERSION", "platforms": "视频号/小红书",
                                                              "summary": "检出站外导流", "fix_hint": "删掉加微", "examples": [text]}]}})
    M.Skills.write_studio(fake, "create_cover", {"theme_lines": ["[y:8页论文]", "改写人类文明"]}, {
        "ok": True, "cover_theme": "finance_dark", "covers": {"16x9": "/w/c16.png", "4x3": "/w/c43.png", "3x4": "/w/c34.png"},
        "audit_sheet": "/w/audit.png", "qa": {"fails": [], "warns": ["多平台封面尚缺比例"]}, "out_dir": "/w"})
    M.Skills.write_studio(fake, "set_text", {}, {"ok": True})
    doc = json.loads((d / "studio.json").read_text(encoding="utf-8"))
    check("3. 别的工具不写 studio.json", set(doc) == {"script", "cover"}, list(doc))
    from studio.publish.pack import build_pack
    titles = ["大模型开始收税了", "DeepSeek 一年少了 15% 的用户", "2026 大模型群雄割据"]
    pres = build_pack(titles=titles, out_dir=WORK / "publish", tags=["AI", "大模型"],
                      description="详见 https://example.com 。2026 年大模型从比谁聪明变成抢地盘，这段简介不进 studio.json。",
                      covers={"16x9": "/w/c16.png", "4x3": "/w/c43.png", "3x4": "/w/c34.png"})
    M.Skills.write_studio(fake, "create_publish_pack", {"titles": titles}, pres)
    pb = json.loads((d / "studio.json").read_text(encoding="utf-8")).get("publish", {})
    check("3. studio.json：发布包记主标题、六个平台各几条要改 / 提醒、要改的几条、发布包.md 在哪，不记简介原文",
          pb.get("title") == titles[0] and pb.get("ok") is False and [x["name"] for x in pb["platforms"]] == ["抖音", "视频号", "B站", "小红书", "快手", "YouTube"]
          and pb["platforms"][0]["fails"] >= 1 and pb["platforms"][5]["fails"] == 0 and any("外链" in m for m in pb["fails"])
          and pb["md"].endswith("发布包.md") and Path(pb["md"]).is_file() and "这段简介不进" not in json.dumps(pb, ensure_ascii=False), pb)
    dres = {"ok": True, "out_dir": "/w/research/爆款参考", "meta": {"orientation": "portrait", "duration_s": 62.5},
            "cuts": {"asl_median_s": 2.1, "cuts_per_min": 24.3}, "transcript": {"gross_cpm": 296, "hook_anatomy": {"verbatim_0_3s": "你知道吗？" * 20}},
            "audio": {"lufs": -14.2}, "blueprint": {"matched_playbook": "finance_explainer", "recommended_style": "finance_dark", "ratio": "9x16"},
            "sheets": {"opening_0_15s": "/w/research/爆款参考/opening_0_15s.png"}}
    M.Skills.write_studio(fake, "dissect_reference_video", {"video_path": "/Users/x/Downloads/爆款参考.mp4"}, dres)
    M.Skills.write_studio(fake, "dissect_reference_video", {"video_path": "/v/坏的.mp4"}, {"ok": False, "error": "[ffmpeg_missing] 没有 ffmpeg"})
    doc = json.loads((d / "studio.json").read_text(encoding="utf-8"))
    rs = doc.get("research", {})
    check("3. studio.json：拆参考视频记文件名（不记完整路径）、节奏、语速、响度、开头 3 秒（最多 60 字）、蓝图、开头 15 秒的图；没拆成的不记",
          rs.get("video") == "爆款参考.mp4" and rs.get("asl_s") == 2.1 and rs.get("cuts_per_min") == 24.3 and rs.get("gross_cpm") == 296
          and rs.get("lufs") == -14.2 and len(rs.get("hook", "")) == 60 and rs.get("playbook") == "finance_explainer" and rs.get("ratio") == "9x16"
          and rs.get("sheet", "").endswith("opening_0_15s.png") and rs.get("out_dir") == "/w/research/爆款参考"
          and "/Users/x" not in json.dumps(doc, ensure_ascii=False), rs)
    ex = {r["id"]: r for r in doc.get("extensions", [])}
    check("3. studio.json：拆过参考视频以后写了扩展装没装：只有拆参考视频（界面里能装、没装、有大小）",
          list(ex) == ["research"] and ex["research"]["where"] == "app" and not ex["research"]["installed"] and ex["research"]["size"] > 0
          and doc.get("extensions_at"), doc.get("extensions"))
    t1 = doc["extensions_at"]
    time.sleep(0.01)
    M.Skills.write_studio(fake, "mediar_runtime", {"action": "install", "component": "research"}, {"ok": True})
    doc = json.loads((d / "studio.json").read_text(encoding="utf-8"))
    check("3. 调了 mediar_runtime 以后重写扩展状态，别的不动", doc["extensions_at"] > t1 and doc.get("research") == rs
          and doc.get("script", {}).get("head") == text[:40] and doc.get("cover", {}).get("out_dir") == "/w" and doc.get("publish") == pb,
          doc.get("extensions_at"))
    sc, cv = doc.get("script", {}), doc.get("cover", {})
    check("3. studio.json：查稿子记条数和每条的码、说明、怎么改，稿子只留开头 40 个字、不留原文例句",
          sc.get("head") == text[:40] and sc["findings"][0]["code"] == "G11_P1_PRIVATE_TRAFFIC_DIVERSION" and "examples" not in sc["findings"][0]
          and text[40:80] not in json.dumps(doc, ensure_ascii=False), sc)
    check("3. studio.json：封面记三张、验收图、放在哪、主标题", cv.get("theme") == "[y:8页论文]改写人类文明" and len(cv["covers"]) == 3
          and cv["audit_sheet"] == "/w/audit.png" and cv["out_dir"] == "/w" and cv["warns"], cv)
    check("3. studio.json 里只有这几样", set(doc) == {"script", "cover", "research", "publish", "extensions", "extensions_at"}, list(doc))
    return doc


def part_client(node, studio_doc):
    client = ROOT / "integrations" / "urjarvis" / "client" / "client.js"
    script_res = {"ok": False, "fails": ["[G11_P1_PRIVATE_TRAFFIC_DIVERSION] 检出站外导流（建议：删掉加微）"], "warns": ["[W_X] 句式重复"]}
    publish_res = {"ok": False, "title": "大模型开始收税了", "fails": ["[抖音/视频号] 简介里有外链「https://example.com」：国内平台不让放站外链接，删掉"],
                   "warns": ["[小红书] 标题 26 字，可能超过上限 20 字"], "note": "只生成文字和清单：mediar 不上传、不发布。",
                   "platforms": [{"name": n, "fails": [], "warns": []} for n in ("抖音", "视频号", "B站", "小红书", "快手", "YouTube")]}
    cover_res = {"ok": True, "covers": {"16x9": "/w/c16.png", "4x3": "/w/c43.png", "3x4": "/w/c34.png"}, "audit_sheet": "/w/audit.png",
                 "qa": {"fails": [], "warns": []}}
    # 这一节测的是界面怎么画「装」按钮。studio.json 是在本机真写的：Linux 上没有 Python 运行时的包，扩展行带 blocked，
    # 界面（对的）会写「现在装不了」不画按钮。界面测试要的是「能装」那一态，所以把 blocked 去掉，别的字段照旧
    studio_doc = dict(studio_doc, extensions=[dict(r, blocked=None) for r in studio_doc["extensions"]])
    ext_inst = [dict(r, installed=True, usable=True, version="fw-1.2.1") if r["id"] == "research" else r for r in studio_doc["extensions"]]
    doc_inst = {"extensions": ext_inst, "extensions_at": time.time(), "research": studio_doc["research"]}
    doc_ext = {"extensions": studio_doc["extensions"], "extensions_at": time.time()}
    one = "这期就讲：充电宝新规之后旧的还能不能带上飞机"
    doc_grow = {"extensions": studio_doc["extensions"], "extensions_at": time.time(),
                "topics": {"at": time.time(), "counts": {"idea": 2, "picked": 1, "published": 1, "dropped": 0},
                           "picked": {"id": "tp-1", "one_thing": one, "total": 13, "passed": True},
                           "recent": [{"id": "tp-1", "status": "picked", "status_name": "定了要做", "one_thing": one, "total": 13, "max": 16, "passed": True},
                                      {"id": "tp-2", "status": "idea", "status_name": "备选", "one_thing": "这期就讲：手机快充伤不伤电池", "total": 7, "max": 16, "passed": False},
                                      {"id": "tp-3", "status": "idea", "status_name": "备选", "one_thing": "高铁上的充电口为什么充得慢", "total": None, "passed": None}]},
                "review": {"at": time.time(), "works": 2, "with_data": 1,
                           "due": [{"work_id": "wk-2", "title": "照着改的下一条", "window": "24h", "hours_since": 26.0}],
                           "last": {"work_id": "wk-1", "title": "你的充电宝下个月可能上不了飞机", "window": "72h", "thin": False, "verdict": "fix",
                                    "weakest": "② 不划走", "metric": "2 秒跳出率", "say": "先改这一关：② 不划走（2 秒跳出率 44，参照线好 25 / 差 40）。"},
                           "next_change": {"work_id": "wk-1", "work": "你的充电宝下个月可能上不了飞机", "next_change": "下一期第一句直接说那个数",
                                           "carried_to": None},
                           "lines": ["「出行冷知识」2 条，占累计播放的 93%、新粉的 97%"], "recent": []}}
    topic_ok = {"ok": True, "total": 13, "max": 16, "verdict": "可以做：13/16", "one_thing": one, "fails": [],
                "warns": ["没有直白版标题（plain=true）：悬念版被说标题党时要有一个能换回去的"], "topic_id": "tp-1", "saved": True}
    topic_bad = {"ok": False, "total": 7, "max": 16, "verdict": "先别做：7/16，有 2 处没过", "one_thing": "这期就讲：手机快充伤不伤电池",
                 "fails": ["必答格第 5 格（一个判断）是 0 分：这一格立不住，换个角度或换题", "总分 7/16，没到过线分"], "warns": []}
    # 只记了播放数：云端说「数不够」（verdict=no_data），不能画成「几关都过了」
    review_nodata = {"ok": True, "thin": False, "verdict": "no_data", "window": "24h", "work": {"id": "wk-2", "title": "照着改的下一条"},
                     "weakest": None, "stages": [], "options": [], "say": "数不够，下不了结论：只有播放数，补上后台别的几项", "notes": []}
    doc_nodata = {"extensions": studio_doc["extensions"], "extensions_at": time.time(),
                  "review": {"at": time.time(), "works": 1, "with_data": 1, "due": [],
                             "last": {"work_id": "wk-2", "title": "照着改的下一条", "window": "24h", "thin": False, "verdict": "no_data",
                                      "weakest": None, "metric": None, "say": "数不够，下不了结论：只有播放数，补上后台别的几项"},
                             "next_change": None, "lines": [], "recent": []}}
    review_res = {"ok": True, "thin": False, "verdict": "fix", "window": "72h", "work": {"id": "wk-1", "title": "你的充电宝下个月可能上不了飞机"},
                  "weakest": {"id": "hold", "name": "② 不划走", "metric": "2 秒跳出率", "value": 44},
                  "say": "先改这一关：② 不划走（2 秒跳出率 44，参照线好 25 / 差 40）。", "notes": [],
                  "options": ["下一期第一句直接说那个数", "下一期开头先放结果", "下一期标题和第一句用同一个钩子"]}
    st = {"at": time.time(), "providers": {"tts": {"provider": "minimax", "source": "user_byok", "source_label": "你自己的配置", "ready": True,
                                                   "has_key": True, "voice_id": "female-1"},
                                           "avatar": {"provider": "unconfigured", "source": "unconfigured", "ready": False, "has_key": False}}}
    pending = {"id": "w1", "action": "providers", "state": "pending", "url": "http://127.0.0.1:50123/p/abcDEF", "expires_at": int(time.time()) + 600}
    failed = {"id": "w1", "action": "providers", "state": "failed", "error": "10 分钟内没有保存，网页关了"}
    acct = {"connected": True, "user": "fay", "entitled": True, "plan_name": "独立完整版", "enforce": True}
    rt_comps = [{"name": "editor-cli", "version": "0.20.1", "installed": "0.20.1", "installable": True, "size": 1, "pending": None}]
    cases = [
        {"tool": "check_script", "text": json.dumps(script_res, ensure_ascii=False)},
        {"tool": "create_cover", "text": json.dumps(cover_res, ensure_ascii=False)},
        {"pane": "@mediar/urjarvis-mediar-tools", "queue": [None, "empty"]},
        # 依次给 useState 的值：ToolsPanel 读的 studio.json 和错、setup.json 和错（形态 3 没有）；「找选题」一节收着；「做封面」一节开着；主标题、副标题、风格、眉标；
        # 最近一次封面的三张图和验收图（Picture 各一个「读不了」）；「查稿子」一节开着；稿子（后面的按初值）
        {"pane": "@mediar/urjarvis-mediar-tools", "queue": [studio_doc, None, None, "empty", False, True, "[y:8页论文]改写人类文明", "大模型编年史", "finance_dark",
                                                       "MEDIAR", False, False, False, False, True, "全网第一！加我微信"]},
        # 拆参考视频扩展装好了：studio.json 只有扩展和最近一次拆的；做封面四个输入框；查稿子；「拆参考视频」开着、路径（带引号）、赛道
        {"pane": "@mediar/urjarvis-mediar-tools", "queue": [doc_inst, None, None, "empty", False, True, "", "", "viral_yellow", "", True, "", True,
                                                       '"/v/ref 参考.mp4"', "财经"]},
        # 没装、形态 3（没有设置表单）
        {"pane": "@mediar/urjarvis-mediar-tools", "queue": [doc_ext, None, None, "empty"]},
        {"settings": "mediar-media", "queue": [None, "empty"]},
        {"settings": "mediar-media", "queue": [st, None]},
        # MediaSection：setup.json、错；mine、sent；setup-providers.json、错
        {"settings": "mediar-media", "queue": [st, None, "w1", True, pending, None]},
        # r[9]：同 r[4]，在桌面壳里（有选视频的窗口）：路径还空着
        {"pane": "@mediar/urjarvis-mediar-tools", "videoPicker": "/v/选的.mp4",
         "queue": [doc_inst, None, None, "empty", False, True, "", "", "viral_yellow", "", True, "", True, "", ""]},
        # r[10]：「发布包」：找选题、做封面、查稿子、拆参考视频四节收着，发布包开着：这条讲什么、合集、下期预告；最后「数据复盘」收着
        {"pane": "@mediar/urjarvis-mediar-tools", "queue": [studio_doc, None, None, "empty", False, False, False, False, True,
                                                       "讲 2026 年大模型从比谁聪明变成抢地盘", "大模型编年史", "谁会第一个涨价", False]},
        # r[11]：发布包的卡片
        {"tool": "create_publish_pack", "text": json.dumps(publish_res, ensure_ascii=False)},
        # r[12]–r[14]：mediar_runtime 的卡片：有新版本、正在更新、更新好了（C-6）
        {"tool": "mediar_runtime", "text": json.dumps({"components": rt_comps, "update": {"available": True, "current": "0.1.0", "latest": "0.2.0"}})},
        {"tool": "mediar_runtime", "text": json.dumps({"components": rt_comps, "job": {"components": ["core"], "component": "core", "state": "running",
                                                                                       "got": 3_000_000, "total": 9_000_000, "latest": "0.2.0"}})},
        {"tool": "mediar_runtime", "text": json.dumps({"components": rt_comps, "job": {"components": ["core"], "component": "core", "state": "done",
                                                                                       "done": ["core 0.2.0"], "latest": "0.2.0", "previous": "0.1.0"}})},
        # r[15]：设置「mediar 账号」，没有设置表单（形态 3 / 老版本 dsh）
        {"settings": "mediar-account", "queue": [acct, None]},
        # r[16]：mediar_runtime 的卡片：本机的版本撤回了（C-6，#135）
        {"tool": "mediar_runtime", "text": json.dumps({"components": rt_comps, "update": {
            "available": True, "current": "0.1.0", "latest": "0.2.0",
            "required": {"why": "revoked", "reason": "改数字卡会丢字", "text": "本机的 mediar 0.1.0 已经撤回（改数字卡会丢字）"}}})},
        # r[17]：「找选题」开着、填了赛道，别的五节收着
        {"pane": "@mediar/urjarvis-mediar-tools", "queue": [doc_grow, None, None, "empty", True, "做出行冷知识，最近想讲充电宝新规",
                                                       False, False, False, False, False]},
        # r[18]：「数据复盘」开着：贴的数、哪条片、发布后多久；别的五节收着
        {"pane": "@mediar/urjarvis-mediar-tools", "queue": [doc_grow, None, None, "empty", False, False, False, False, False, True,
                                                       "播放 1.2万\n2秒跳出率 44%", "充电宝", "24h"]},
        # r[19]–r[23]：四个工具的卡片：核选题过线 / 没过线、复盘、记数、选题库
        {"tool": "check_topic", "text": json.dumps(topic_ok, ensure_ascii=False)},
        {"tool": "check_topic", "text": json.dumps(topic_bad, ensure_ascii=False)},
        {"tool": "review_performance", "text": json.dumps(review_res, ensure_ascii=False)},
        {"tool": "publish_ledger", "text": json.dumps({"ok": True, "work": {"id": "wk-1", "title": "你的充电宝下个月可能上不了飞机"}, "window": "72h",
                                                        "metrics": {"播放": 12000}}, ensure_ascii=False)},
        {"tool": "topic_cards", "text": json.dumps({"ok": True, "cards": [{"id": "tp-1"}, {"id": "tp-2"}], "counts": {"idea": 1, "picked": 1},
                                                     "picked": {"id": "tp-1", "one_thing": "这期就讲：充电宝新规之后旧的还能不能带上飞机"}}, ensure_ascii=False)},
        # r[24]、r[25]：数不够时的复盘卡片和右栏（「数据复盘」开着）
        {"tool": "review_performance", "text": json.dumps(review_nodata, ensure_ascii=False)},
        {"pane": "@mediar/urjarvis-mediar-tools", "queue": [doc_nodata, None, None, "empty", False, False, False, False, False, True, "", "", "72h"]},
        # r[26]：新版桌面壳（urjarvis 0.4.9 起自带通用文件选择器 __DSH_FILE_PICKER__，没有补丁 0003 的 __MEDIAR_VIDEO_PICKER__）：路径还空着
        {"pane": "@mediar/urjarvis-mediar-tools", "dshFilePicker": "/v/新版选的.mp4",
         "queue": [doc_inst, None, None, "empty", False, True, "", "", "viral_yellow", "", True, "", True, "", ""]},
    ]
    # 有设置表单（形态 1 的 dsh 有 configForms）时：MediaSection 多读一次表单的状态（useForm 的 tick）
    form_cases = [
        {"settings": "mediar-media", "queue": [st, None, None, False, None, "empty", 0]},
        {"settings": "mediar-media", "queue": [st, None, "w1", True, failed, None, 0]},
        {"settings": "mediar-media", "queue": [st, None, "w1", True, pending, None, 0]},
        # 右栏没装拆参考视频、形态 1（有设置表单）：「装」直接经 setupRequest
        {"pane": "@mediar/urjarvis-mediar-tools", "queue": [doc_ext, None, None, "empty"]},
        # 引导「扩展功能」：useForm 的 tick；setup.json 和错；touched；setup-ext.json 和错（各张卡片按初值）
        {"onboarding": "mediar-extensions", "queue": [0, {"at": time.time(), "extensions": studio_doc["extensions"]}, None, False, None, "empty"],
         "click": ["ext-research"]},
        {"onboarding": "mediar-extensions", "queue": [0, {"at": time.time(), "extensions": ext_inst}, None, False, None, "empty"]},
        # rf[6]、rf[7]：设置「mediar 账号」的「导出排查包」（C-7）：没按过，按一下；打好了
        # 队列：account.json 和错；ExternalMcpSection 的 11 个槽位；SupportExport 的 mine、setup-support.json 和错、useForm 的 tick
        {"settings": "mediar-account", "queue": [acct, None, None, "empty", None, None, "", "", None, "empty", None, "empty", 0, None, None, "empty", 0], "click": ["support"]},
        {"settings": "mediar-account", "queue": [acct, None, None, "empty", None, None, "", "", None, "empty", None, "empty", 0, "w9", {"id": "w9", "action": "support", "state": "done",
                                                                     "path": "/w/support/20261203-排查包/mediar-support-20261203.zip",
                                                                     "folder": "/w/support/20261203-排查包"}, None, 0]},
    ]

    def run(cs, env=None):
        p = subprocess.run([node, str(ROOT / "scripts" / "ci" / "client_card_check.cjs"), str(client)], input=json.dumps(cs, ensure_ascii=False),
                           capture_output=True, text=True, encoding="utf-8", timeout=60, env={**os.environ, **(env or {})})
        if p.returncode != 0:
            check("4. client_card_check 跑得起来", False, p.stderr[-1500:])
            return None
        return json.loads(p.stdout)

    r, rf = run(cases), run(form_cases, {"CARD_CHECK_FORM": "1"})
    if r is None or rf is None:
        return
    t = [x.get("text", "") + json.dumps(x.get("error", ""), ensure_ascii=False) for x in r]
    check("4. 查稿子卡片：fail 1 条 · warn 1 条、「查出 1 条要改」、要改的那一条、去右栏「mediar 工具」",
          "fail 1 条 · warn 1 条" in t[0] and "查出 1 条要改" in t[0] and "检出站外导流" in t[0] and "mediar 工具" in t[0], t[0])
    check("4. 封面卡片：3 张：16x9、4x3、3x4、「做好了」、验收图", "3 张：16x9、4x3、3x4" in t[1] and "做好了" in t[1] and "160 px 缩略图验收" in t[1], t[1])
    a0 = {x["id"]: x["disabled"] for x in r[2].get("actions", [])}
    check("4. 右栏「mediar 工具」：没填时做封面、查稿子、发布包、记想法、记数并复盘的按钮都是灰的，没有最近一次；"
          "「出三张选题卡」「刚发了一条」不用填就能按",
          a0 == {"topic": False, "topic-add": True, "cover": True, "check": True, "rewrite": True, "publish": True, "review": True, "review-log": False}
          and "最近一次" not in t[2] and "做封面" in t[2] and "查稿子" in t[2], (a0, t[2][:300]))
    sent = r[3].get("sent", [])
    check("4. 右栏「mediar 工具」：按「让 mediar 做封面」替创作者发的话里有主标题、副标题、风格、眉标",
          any(x.startswith("做一套封面：主标题「[y:8页论文]改写人类文明」，副标题「大模型编年史」，风格 finance_dark，眉标「MEDIAR」") for x in sent), sent)
    check("4. 右栏「mediar 工具」：「查一遍」「让 mediar 改写」发的话带着稿子",
          any(x.startswith("查一下这段稿子") and x.endswith("全网第一！加我微信") for x in sent)
          and any(x.startswith("把这段稿子改写一下") for x in sent), sent)
    check("4. 右栏「mediar 工具」：最近一次的封面和查稿结果（要改、平台、怎么改）",
          "最近一次：[y:8页论文]改写人类文明" in t[3] and "16:9" in t[3] and "放在 /w" in t[3] and "检出站外导流" in t[3]
          and "视频号/小红书" in t[3] and "怎么改：删掉加微" in t[3] and "句式重复" in t[3], t[3])
    check("4. 右栏「拆参考视频」：还没读到扩展状态时不说「这个版本不能」", "还没读到拆参考视频的扩展" in t[2] and "这个版本" not in t[2], t[2][:600])
    s2 = r[2].get("sent", [])
    check("4. 右栏没有灰按钮了：找选题、数据复盘是两节真的工具，没有「即将推出」（#210；动效模板库删了，#159）",
          not r[2].get("reserved") and "即将推出" not in t[2] and "动效模板" not in t[2] and "找选题" in t[2] and "数据复盘" in t[2]
          and "发布后复盘" not in t[2] and "发布包" in t[2] and t[2].index("找选题") < t[2].index("做封面") < t[2].index("数据复盘")
          and any(x.startswith("帮我找选题：") and "我的赛道和最近想讲的" not in x for x in s2) and any(x.startswith("我刚发了一条片，记进发布账本") for x in s2),
          (r[2].get("reserved"), s2))
    s4, a4 = r[4].get("sent", []), {x["id"]: x["disabled"] for x in r[4].get("actions", [])}
    check("4. 右栏「拆参考视频」装好了：按钮发的话里有赛道和路径（去掉引号）",
          [x for x in s4 if x.startswith("拆一下")] == ["拆一下这条参考视频：切镜、画面、响度和开头怎么写的，再反推一份能直接做片的蓝图。赛道是财经。\n/v/ref 参考.mp4"]
          and a4.get("dissect") is False, (s4, a4))
    check("4. 右栏「拆参考视频」：最近一次拆的（文件名、像哪一类、节奏、语速、开头 3 秒、放在哪），不再画装扩展的卡片",
          "最近一次：爆款参考.mp4" in t[4] and "finance_explainer · finance_dark · 9:16" in t[4] and "镜头中位 2.1 秒，每分钟 24.3 刀" in t[4]
          and "296 字/分，响度 -14.2 LUFS" in t[4] and "开头 3 秒" in t[4] and "放在 /w/research/爆款参考" in t[4] and "ext-research" not in a4, t[4][-700:])
    check("4. 右栏「mediar 工具」：哪里都没有「Remotion」，也不写要装什么动效扩展",
          all("remotion" not in x.lower() for x in t) and "mediar ext install" not in t[2] + t[4], [x[-300:] for x in t if "emotion" in x])
    s5, a5 = r[5].get("sent", []), {x["id"]: x["disabled"] for x in r[5].get("actions", [])}
    check("4. 右栏「拆参考视频」没装、形态 3：说下载多大、什么许可；「让 mediar 帮我装」替创作者请 agent 先说清楚再装，没有输入框",
          a5.get("ext-research") is False and "dissect" not in a5 and any(x.startswith("帮我装「拆参考视频」扩展") for x in s5)
          and "下载约 " in t[5] and "开源许可" in t[5] and "让 mediar 帮我装" in t[5] and not r[5].get("requests"), (a5, s5, t[5][-600:]))
    check("4. 设置「配音和数字人」：还没读到时这么说；没有设置表单时给终端里的命令", "还没读到" in t[6] and "mediar setup providers" in t[6]
          and r[6].get("label") == "配音和数字人", (r[6].get("label"), t[6]))
    check("4. 设置「配音和数字人」：服务、来源、音色、key 已填；数字人没配置", "minimax（你自己的配置）" in t[7] and "female-1" in t[7]
          and "已填" in t[7] and "没配置" in t[7] and KEY not in t[7], t[7])
    links = r[8].get("links", [])
    check("4. 设置「配音和数字人」：等保存时打开应用内配置卡片（全程不经过外部浏览器）",
          not links and "已打开应用内配置卡片" in t[8] and "配置配音和数字人" in t[8], (links, t[8]))
    a9 = {x["id"]: x["disabled"] for x in r[9].get("actions", [])}
    check("4. 右栏「拆参考视频」在桌面壳里：路径框旁边有「选择视频…」，按了打开系统的选文件窗口；网页版（r[4]）没有这个按钮",
          a9.get("dissect-pick") is False and r[9].get("picks") == 1 and "选择视频…" in t[9] and "选一个，或者填完整路径" in t[9]
          and a9.get("dissect") is True and "dissect-pick" not in a4 and "选择视频" not in t[4] and r[4].get("picks") == 0,
          (a9, r[9].get("picks"), a4, t[9][-400:]))
    a26 = {x["id"]: x["disabled"] for x in r[26].get("actions", [])}
    opts26 = r[26].get("fileOptions") or {}
    check("4. 新版桌面壳（自带通用文件选择器 __DSH_FILE_PICKER__，没有补丁 0003 的 __MEDIAR_VIDEO_PICKER__）：同样有「选择视频…」，按了打开选文件窗口并带视频过滤",
          a26.get("dissect-pick") is False and r[26].get("picks") == 1 and "选择视频…" in t[26] and "选一个，或者填完整路径" in t[26]
          and any(f.get("name") == "视频" and "mp4" in (f.get("extensions") or []) for f in (opts26.get("filters") or [])),
          (a26, r[26].get("picks"), opts26))
    s10, a10 = r[10].get("sent", []), {x["id"]: x["disabled"] for x in r[10].get("actions", [])}
    check("4. 右栏「发布包」：按钮替创作者发的话里有六个平台、只出文字不上传、合集、下期预告、最近做的那套封面和这条讲什么；别的几节收着时只有这两个按钮",
          a10 == {"publish": False, "publish-open": False} and len(s10) == 1 and s10[0].startswith("给这条视频出一份发布包（抖音、视频号、B站、小红书、快手、YouTube）")
          and "不要上传、不要发布" in s10[0] and "\n合集：大模型编年史\n下期预告：谁会第一个涨价\n封面用最近做的那套：16:9 /w/c16.png；4:3 /w/c43.png；3:4 /w/c34.png"
          in s10[0] and s10[0].endswith("这条讲的是：\n讲 2026 年大模型从比谁聪明变成抢地盘"), (a10, s10))
    check("4. 右栏「发布包」：最近一次的主标题、要先改几条、每个平台的 ✗ / !、要改的那一条、发布包.md 在哪；说明不上传不发布",
          "最近一次：大模型开始收税了" in t[10] and "条要先改" in t[10] and "抖音 ✗" in t[10] and "YouTube " in t[10] and "外链" in t[10]
          and "发布包.md" in t[10] and "不上传、不发布" in t[10], t[10][-900:])
    check("4. 发布包卡片：几个平台、「排好了，1 条要先改」、要改的那一条、去右栏「mediar 工具」、说明",
          "6 个平台：抖音、视频号、B站、小红书、快手、YouTube" in t[11] and "排好了，1 条要先改" in t[11] and "外链" in t[11]
          and "mediar 工具" in t[11] and "不上传、不发布" in t[11], t[11])
    check("4. mediar_runtime 卡片：标题不再叫「装编辑器」；有新版本时写「有新版本 0.2.0」",
          all("装编辑器" not in x for x in t[12:15]) and "mediar 组件" in t[12] and "有新版本 0.2.0" in t[12] and "editor-cli 0.20.1" in t[12], t[12])
    check("4. mediar_runtime 卡片：更新 mediar 时写「正在更新 mediar：3 MB / 9 MB」，装好写「重开 mediar 以后用上」",
          "正在更新 mediar：3 MB / 9 MB" in t[13] and "正在更新" in t[13] and "mediar 0.2.0 装好了，重开 mediar 以后用上" in t[14]
          and "更新好了" in t[14], (t[13], t[14]))
    check("4. mediar_runtime 卡片：本机版本撤回了时写原因和「请更新到 0.2.0」，状态是「要更新」",
          "已经撤回（改数字卡会丢字），请更新到 0.2.0" in t[16] and "要更新" in t[16] and "有新版本" not in t[16], t[16])
    s17, a17 = r[17].get("sent", []), {x["id"]: x["disabled"] for x in r[17].get("actions", [])}
    check("4. 右栏「找选题」：填了赛道，两个按钮发的话（出三张卡一张张核、不为过线打高分；先记下不核）；别的几节收着时只有这两个按钮",
          a17 == {"topic": False, "topic-add": False} and len(s17) == 2
          and s17[0].startswith("帮我找选题：") and "3 张候选选题卡" in s17[0] and "不要为了过线把分打高" in s17[0]
          and s17[0].endswith("我的赛道和最近想讲的：\n做出行冷知识，最近想讲充电宝新规")
          and s17[1] == "把这个想法记进选题库，先不核：\n做出行冷知识，最近想讲充电宝新规", (a17, s17))
    check("4. 右栏「找选题」：本机选题库（备选 / 定了 / 发了各几张、定了要做哪张、最近几张过没过线）；说明选题库只在这台电脑上",
          "备选 2 · 定了 1 · 发了 1" in t[17] and "定了要做" in t[17] and "充电宝新规之后旧的还能不能带上飞机" in t[17]
          and "✗ 7/16 这期就讲：手机快充伤不伤电池" in t[17] and "✓ 13/16" not in t[17] and "高铁上的充电口" in t[17] and t[17].count("充电宝新规之后") == 1
          and "只在这台电脑上" in t[17], t[17][-900:])
    s18, a18 = r[18].get("sent", []), {x["id"]: x["disabled"] for x in r[18].get("actions", [])}
    check("4. 右栏「数据复盘」：填了数，按钮发的话里有哪条片、发布后多久、贴的数，要三个改法挑一个；「刚发了一条」请 agent 记账本",
          a18 == {"review": False, "review-log": False} and len(s18) == 2 and s18[0].startswith("把这条片的数记进发布账本，再复盘：")
          and "下一期只改一件事" in s18[0] and s18[0].endswith("\n哪条：充电宝\n发布后多久读的：24h\n后台的数：\n播放 1.2万\n2秒跳出率 44%")
          and s18[1].startswith("我刚发了一条片，记进发布账本"), (a18, s18))
    check("4. 右栏「数据复盘」：本机账本（几条、几条有数、该读数的、最近一次先改哪一关、下一期要改的一件事、系列占比）；说明不登录平台",
          "2 条 · 1 条有数" in t[18] and "该读数了" in t[18] and "《照着改的下一条》发布满 24h" in t[18] and "先改这一关" in t[18]
          and "② 不划走（2 秒跳出率）" in t[18] and "下一期要改的一件事" in t[18] and "下一期第一句直接说那个数" in t[18]
          and "出行冷知识" in t[18] and "不登录任何平台" in t[18] and "只有时长和数字" in t[18], t[18][-900:])
    check("4. 核选题的卡片：过线写「可以做：13/16」「过线，可以做」和提醒；没过线写「先别做，2 处没过」和要改的两条；都能去右栏「mediar 工具」",
          "核选题" in t[19] and "可以做：13/16" in t[19] and "过线，可以做" in t[19] and "直白版" in t[19] and "mediar 工具" in t[19]
          and "先别做，2 处没过" in t[20] and "必答格第 5 格" in t[20] and "没到过线分" in t[20], (t[19], t[20]))
    check("4. 数据复盘、发布账本、选题库的卡片：先改哪一关和三个改法；哪条片哪个时间点的数记下了；几张卡、定了哪张",
          "数据复盘" in t[21] and "先改：② 不划走" in t[21] and "改法 1" in t[21] and "改法 3" in t[21] and "下一期标题和第一句用同一个钩子" in t[21]
          and "发布账本" in t[22] and "《你的充电宝下个月可能上不了飞机》 · 72h 的数记下了" in t[22] and "记下了" in t[22]
          and "选题库" in t[23] and "2 张，定了要做：这期就讲：充电宝新规" in t[23], (t[21], t[22], t[23]))
    check("4. 数不够时（只记了播放数）：卡片和右栏都写「数不够」，不写「几关都过了」，也不给改法",
          "数不够，先不下结论" in t[24] and "几关都过了" not in t[24] and "改法 1" not in t[24]
          and "数还不够，先不下结论" in t[25] and "几关都过了" not in t[25] and "先改这一关" not in t[25], (t[24], t[25][-500:]))
    tf = [x.get("text", "") + json.dumps(x.get("error", ""), ensure_ascii=False) for x in rf]
    check("4. 设置「mediar 账号」：没有设置表单时「排查问题」给终端里的命令 mediar support-bundle",
          "排查问题" in t[15] and "mediar support-bundle" in t[15] and not r[15].get("actions"), t[15][-400:])
    check("4. 设置「mediar 账号」：有设置表单时「导出排查包」按钮，按了经 setupRequest 起 mediar setup support，说明里写不带凭据",
          rf[6].get("actions") == [{"id": "support", "disabled": False}] and "没有登录凭据" in tf[6]
          and [(x["key"], x["value"].get("action"), x["value"].get("args")) for x in rf[6].get("requests", [])] == [("setupRequest", "support", [])],
          (rf[6].get("actions"), rf[6].get("requests"), tf[6][-300:]))
    check("4. 设置「mediar 账号」：打好了写路径", "打好了：/w/support/20261203-排查包/mediar-support-20261203.zip" in tf[7], tf[7][-300:])
    check("4. 设置「配音和数字人」：有设置表单时给「修改」按钮（能按），不再给终端里的命令",
          rf[0].get("edit") == [{"disabled": False}] and "mediar setup providers" not in tf[0], (rf[0].get("edit"), tf[0]))
    check("4. 设置「配音和数字人」：没保存成写原因", "10 分钟内没有保存" in tf[1] and rf[1].get("edit") == [{"disabled": False}], (rf[1].get("edit"), tf[1]))
    check("4. 设置「配音和数字人」：等保存时不画「修改」，显示应用内配置卡片且不弹外部链接",
          not rf[2].get("edit") and not rf[2].get("links") and "已打开应用内配置卡片" in tf[2],
          rf[2])
    a3 = {x["id"]: x["disabled"] for x in rf[3].get("actions", [])}
    check("4. 右栏「拆参考视频」没装、形态 1：「装（约 N MB）」直接经 setupRequest 起 mediar setup ext research，不往对话里发",
          a3.get("ext-research") is False and "装（约 " in tf[3] and not any(x.startswith("帮我装") for x in rf[3].get("sent", []))
          and [(x["key"], x["value"].get("action"), x["value"].get("args")) for x in rf[3].get("requests", [])] == [("setupRequest", "ext", ["research"])],
          (a3, rf[3].get("requests"), tf[3][-500:]))
    o4 = {x["id"]: x["disabled"] for x in rf[4].get("steps", [])}
    check("4. 引导「扩展功能」：标题、拆参考视频的「装」、「以后再说」「下一步」，不提 Remotion；按「装」经 setupRequest",
          "要不要装扩展功能" in tf[4] and o4 == {"ext-research": False, "skip": False, "next": False} and "remotion" not in tf[4].lower()
          and "mediar ext install" not in tf[4] and [(x["value"].get("action"), x["value"].get("args")) for x in rf[4].get("requests", [])] == [("ext", ["research"])],
          (o4, rf[4].get("requests"), tf[4][:600]))
    check("4. 引导「扩展功能」：能在这里装的都装了时不画（自己过去）", not rf[5].get("steps") and not rf[5].get("text", "x").strip(), rf[5])


def part_bundle():
    import make_bundle   # noqa: F401  能导入就行：接入包里不再复制 app/ui/modules.js
    src = (ROOT / "integrations" / "urjarvis" / "make_bundle.py").read_text(encoding="utf-8")
    check("5. 接入包不再复制 mediar_modules.js，仓库里没有 app/", "mediar_modules" not in src and not (ROOT / "app").exists())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--node", default=shutil.which("node") or "node")
    a = ap.parse_args()
    part_page()
    part_setup()
    doc = part_studio_json()
    part_client(a.node, doc)
    part_bundle()
    print(f"\n{'全部通过' if not FAILS else f'{len(FAILS)} 项没过'}")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
