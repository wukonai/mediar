"""mediar 技能层对真 FilmCraft 的回归测试：在 SEG_01 A 路工程的副本上把改时间、挪动画、挪位置、删、拆、并、批量改字、改样式、
换数字卡这些技能各做一遍，逐项核对结果；最后把所有技能一个个撤销，工程要和原来一模一样（轨道、片段起止、
关键帧、效果参数、转场都比）。只用命令行版 FilmCraft，不用素材（实拍显示「素材缺失」不影响图层）。

用法：python -X utf8 -I scripts/ci/test_skills_cli.py [--project work/cp1/view_a.fcproj] [--out <目录>]
FilmCraft 路径照 fcmcp.py（Linux 默认 tools/filmcraft-0.20.1-linux，或设 FILMCRAFT_CLI）。
"""
import argparse
import atexit
import json
import os
import shutil
import sys
import tempfile
import time

# 不碰跑测试的人自己的 ~/.mediar：会话、租约、公钥和时钟记录、工具调用记录都在那里
os.environ["MEDIAR_HOME"] = tempfile.mkdtemp(prefix="mediar_home_test_")
atexit.register(shutil.rmtree, os.environ["MEDIAR_HOME"], True)

CI = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(CI))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
from mediar_mcp import CJK_FONT, FPS, Skills, SkillError, is_cjk_char  # noqa: E402


def shape(path):
    """工程里会被技能改到的部分：每条轨上每个片段的起止、入点、效果参数和关键帧，加上转场"""
    d = json.load(open(path, encoding="utf-8"))
    seq = d["project"]["items"][str(d["view"]["active_sequence"])]["kind"]["Sequence"]
    out = []
    for ti, tr in enumerate(seq["video_tracks"], 1):
        for c in sorted(tr["items"], key=lambda c: c["start"]):
            effs = []
            for eff in c.get("effects", []):
                ps = {}
                for pn, p in (eff.get("params") or {}).items():
                    if isinstance(p, dict) and p.get("keyframes"):
                        ps[pn] = [(k["time"], json.dumps(k.get("value"), sort_keys=True)) for k in p["keyframes"]]
                    else:
                        ps[pn] = json.dumps(p, sort_keys=True)
                effs.append((eff.get("effect"), json.dumps(ps, sort_keys=True)))
            out.append((ti, c["start"], c["duration"], c["source_in"], json.dumps(effs)))
        out.append(("转场", ti, json.dumps(sorted((t["start"], t["duration"]) for t in tr.get("transitions", [])))))
    return out


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", default=os.path.join(ROOT, "work", "cp1", "view_a.fcproj"))
    ap.add_argument("--out", default=None)
    a = ap.parse_args()
    out = os.path.abspath(a.out) if a.out else tempfile.mkdtemp(prefix="mediar-skills-cli-")
    os.makedirs(out, exist_ok=True)
    src = os.path.join(out, "in.fcproj")
    shutil.copy(a.project, src)
    k = Skills(src, os.path.join(out, "logs"), os.path.join(out, "edited.fcproj"))
    log, t0 = [], time.perf_counter()

    def step(name, fn, check):
        r = fn()
        ok = bool(r.get("ok")) and check(r)
        qa = r.get("qa") or {}
        log.append({"步": name, "ok": ok, "qa_fail": qa.get("fail"), "结果": {x: r.get(x) for x in r if x != "qa"}})
        print(("✓ " if ok else "✗ ") + name, json.dumps({x: r.get(x) for x in ("before", "after", "neighbors", "parts", "changed", "keyframes_moved",
                                                                              "keyframes_dropped", "linked_moved", "linked_skipped") if r.get(x)}, ensure_ascii=False)[:300])
        if not ok:
            raise AssertionError(f"{name}：{json.dumps(r, ensure_ascii=False)[:1500]}")
        return r

    def at(eid):
        e = k.resolve(eid)
        return e["start_f"], e["end_f"]

    def entry(eid):
        e = k.resolve(eid)
        c = k._clip_json(e["clip"])
        return sorted({f for *_, f in k._clip_keyframes(c)})[:4]

    try:
        # 字幕：起点早 0.2 秒（前一条让出来）、终点晚 0.3 秒（后面空着，不碰邻居）
        step("字幕起点早 0.2 秒", lambda: k.retime("V7#2", start_s=1.567), lambda r: at("V7#1") == (0, 47) and at("V7#2") == (47, 76))
        step("字幕终点晚 0.3 秒", lambda: k.retime("V7#2", end_s=2.833), lambda r: at("V7#2") == (47, 85) and at("V7#3")[0] == 89)
        # 金句条：整体挪、拉长、起点后挪（入场动画跟着起点）
        q = step("加金句条（框按停住的位置报：中心就是 y，不出舞台）", lambda: k.add_quote_bar("谁赢谁输，看完就知道", 44.0, 3.0, highlight="谁赢谁输"),
                 lambda r: r["y"] == 760 and next(x for x in r["qa"]["clearance"] if x["element"] == r["element"])["zone_margin_px"] >= 0
                 and sum(next(x for x in r["qa"]["clearance"] if x["element"] == r["element"])["box"][1::2]) / 2 == 760)
        try:   # 一屏只放一条金句条：同一时间再加一条要拒绝，而且说出是哪一条占着
            k.add_quote_bar("第二条", 45.0, 1.0)
            raise AssertionError("同一时间已经有金句条，应该拒绝")
        except SkillError as e:
            assert "已经有金句条" in str(e) and q["element"] in str(e), e
        print("✓ 同一时间第二条金句条被拒绝")
        step("金句条整体晚 0.5 秒", lambda: k.retime(q["element"], shift_s=0.5), lambda r: r["after"] == [44.5, 47.5] and entry(q["element"])[0] == 1335)
        step("金句条多留 1 秒", lambda: k.retime(q["element"], end_s=48.5), lambda r: r["after"] == [44.5, 48.5])
        step("金句条晚 0.5 秒出", lambda: k.retime(q["element"], start_s=45.0), lambda r: entry(q["element"]) == [1350, 1359])
        # 挪位置：金句条往上 100 px，入场上移的两个关键帧一起挪（上移 12 px 的动画不变形）
        def rise_ys():
            c = k._clip_json(q["clip"])
            return [[kf["value"]["Vec2"]["y"] for kf in eff["params"]["position"]["keyframes"]] for eff in c["effects"]
                    if isinstance((eff.get("params") or {}).get("position"), dict) and eff["params"]["position"].get("keyframes")]
        y0 = rise_ys()
        step("金句条往上挪 100 像素", lambda: k.move_element(q["element"], dy=-100),
             lambda r: rise_ys() == [[y - 100 for y in ys] for ys in y0] and r["position_keyframes_moved"] == 4)
        # 舞台组件：议程卡晚 0.5 秒出，前一个舞台补上；入场动画整段跟着走（标题的淡入不能被拆开）
        before = entry("V4#5")
        step("议程卡晚 0.5 秒出", lambda: k.retime("V4#5", start_s=37.167),
             lambda r: at("V4#4")[1] == 1115 and entry("V4#5") == [f + 15 for f in before] and not r.get("animations_outside")
             and at("V6#4")[1] == 1115 and at("V6#5")[0] == 1115)   # 来源行跟舞台一起换
        vis = {x["id"] for x in k.preview(37.5, os.path.join(out, "frame_37.5.png"))["visible"]}
        assert {"V4#5", "V6#5"} <= vis, f"挪了起点以后 37.5 秒的议程卡、来源行都看得见：{vis}"
        print("✓ retime 以后 preview 的 visible 跟得上（不再晚挪的那 0.5 秒）")
        step("议程卡提前 1 秒出", lambda: k.retime("V4#5", start_s=36.167),
             lambda r: at("V4#4")[1] == 1085 and entry("V4#5") == [f - 15 for f in before] and at("V6#5")[0] == 1085)
        # 挪动画：数字晚 0.5 秒再滚，滚出卡片的最后几帧删掉，质检提示停不到目标值
        step("数字晚 0.5 秒滚", lambda: k.shift_animation("V4#2", 0.5, contains="0亿"),
             lambda r: r["keyframes_moved"] > 0 and (r.get("keyframes_dropped") or {}).get("count", 0) > 0
             and r["action_after"]["数字 9500亿"]["rolls_from_s"] == round(r["action_before"]["数字 9500亿"]["rolls_from_s"] + 0.5, 3)
             and any("停不到目标值" in w for w in k.check()["warn"]))
        step("数字再提前 1 秒滚（最后一帧正好在卡片终点上，看不见，不能挪也不该报错）", lambda: k.shift_animation("V4#2", -1.0, contains="0亿"),
             lambda r: r["keyframes_moved"] > 0)
        # 删：数字卡下面的 +31% 标签（连贴身的两个框）
        step("删 +31% 标签", lambda: k.delete_element("V4#2", contains="+31%"), lambda r: r["deleted_layers"] == 3 and "+31%" not in r["left_texts"])
        # 删整张议程卡：同起同止的压暗底板 V3#3、来源行 V6#5 报出来，质检报空底板；linked=true 一起删。各撤回去
        r = k.delete_element("V4#5")
        assert sorted(r["linked_left"]) == ["V3#3 面板压暗", "V6#5 来源角标"] and any("空底板" in w for w in k.check()["warn"]), r
        k.undo()
        r = k.delete_element("V4#5", linked=True)
        assert r["ok"] and sorted(r["linked_deleted"]) == ["V3#3 面板压暗", "V6#5 来源角标"] and not any("空底板" in w for w in k.check()["warn"]), r
        k.undo()
        assert {e["id"] for e in k.elements()} >= {"V3#3", "V4#5", "V6#5"}, "撤销以后三条都回来"
        print("✓ 删舞台卡：配套的底板和来源行报出来、linked=true 一起删，撤销一步都回来")
        # 拆 / 并字幕
        step("拆第一条字幕", lambda: k.split_caption("V7#1", at_text="老黄"),
             lambda r: [p["texts"] for p in r["parts"]] == [["这个叫"], ["老黄的男人"]] and r["split_at_s"] == 0.6)
        step("合回去", lambda: k.merge_captions("V7#1"), lambda r: r["text"] == "这个叫老黄的男人" and r["time"] == [0.0, 1.567])
        # 标重点、取消重点
        step("「董事会」标橙", lambda: k.emphasize("V7#14", "董事会"), lambda r: r["range"] == [5, 8])
        step("取消「董事会」的橙色", lambda: k.emphasize("V7#14", "董事会", clear=True), lambda r: not r["styles"])
        # 只读的几个：看元素细节、找词的时刻、某一秒画面上有什么
        ins = k.inspect_element("V4#2")
        num = [L for L in ins["layers"] if (L.get("animation") or {}).get("text")][0]
        assert num["size"] == 230.0 and num["color"] == "#FF6A00" and num["animation"]["text"]["keyframes"] > 0, num
        loc = k.locate_words("董事会")["matches"]
        assert [m["element"] for m in loc] == ["V7#4", "V7#14", "V7#20"] and 21.6 < loc[1]["word_from_s"] < 21.8, loc
        vis = {x["id"]: x for x in k.preview(21.0, os.path.join(out, "frame_21.0.png"))["visible"]}
        assert vis["V7#14"]["zone"] == "字幕带" and vis["V4#3"]["zone"] == "舞台" and vis["V6#3"]["zone"] == "来源行", vis
        print("✓ inspect_element / locate_words / preview_frame 的 visible")
        # 逐字时间：导进来以后 locate_words、split_caption 都按它（「这个叫老黄的男人」每字 0.2 秒，「老」在 0.6 秒）
        line = "这个叫老黄的男人"
        step("导入逐字时间", lambda: k.import_word_timing([{"text": ch, "start": round(0.2 * i, 3), "end": round(0.2 * i + 0.2, 3)} for i, ch in enumerate(line)]),
             lambda r: r["per_character"] and r["readable"] == 8)
        loc = k.locate_words("老黄")
        assert loc["source"] == "transcript" and loc["matches"][0]["word_from_s"] == 0.6 and loc["matches"][0]["word_to_s"] == 1.0, loc
        step("按逐字时间拆字幕", lambda: k.split_caption("V7#1", at_text="老黄"), lambda r: r["split_at_s"] == 0.6 and r["timing"] == "按逐字时间")
        step("合回去", lambda: k.merge_captions("V7#1"), lambda r: r["text"] == line)
        print("✓ locate_words / split_caption 按导入的逐字时间")
        # 批量改字、整体改字号
        step("「老黄」都换成「黄仁勋」", lambda: k.replace_all("老黄", "黄仁勋"),
             lambda r: sorted(c["element"] for c in r["changed"]) == ["V5#1", "V7#1"])
        step("字幕整体 48 号", lambda: k.set_style(role="字幕", size=48), lambda r: r["layers_changed"] == 34 and r["engine_history_steps"] == (1 if k._groups else 34))   # 有撤销分组（补丁 0002）时一步
        cjk = lambda: [(e["clip"], L["layer"]) for e in k.elements() for L in e.get("layers", []) if any(is_cjk_char(c) for c in L.get("text") or "")]  # noqa: E731
        # 换成数字卡：滚到位
        step("舞台换成数字卡", lambda: k.number_card("V4#3", "3家", "这场牌局里的玩家", note="董事会、投资人、黄仁勋", value_at_s=18.5),
             lambda r: r["time"] == [17.0, 26.833] and r["lands_at_s"] <= 26.833 - 0.3 - 0.5 and r["note_at_s"] < 17.5
             and "黄仁勋" in r["removed_texts"] and not any("V4#3" in w for w in r["qa"]["warn"]))
        made = k.undo_stack[-1]["made"]
        anim = k._animated_text_layers()
        made_layers = {x["layer"]: x for x in k._glist(made)}
        for c, n in cjk():   # 新建的数字卡：小标题整层写 Noto Sans CJK SC，带顿号的注释只写汉字段，滚动的数字不设
            if c == made and (c, made_layers[n].get("effectIndex")) not in anim:
                assert k._fonts()[(c, n)] == CJK_FONT or not k._han_uncovered(made_layers[n].get("text"), made_layers[n].get("styles"),
                                                                                lambda f: f == CJK_FONT), made_layers[n]
        n0 = len(k.undo_stack)
        dry = k.number_card("V4#5", "3件", "三件事", dry_run=True)
        assert dry["dry_run"] and "三件事" in dry["removed_texts"] and len(k.undo_stack) == n0, dry
        print("✓ number_card dry_run 只报会删的字，不改工程")
        step("（经 call_tool）「董事会」标橙", lambda: k.call_tool("emphasize", {"element": "V7#14", "word": "董事会"}), lambda r: True)
        step("（经 call_tool）字幕整体 46 号", lambda: k.call_tool("set_style", {"role": "字幕", "size": 46}), lambda r: True)
        size = lambda: k.inspect_element("V7#14")["layers"][0]["size"]  # noqa: E731
        orange = lambda: bool(k.inspect_element("V7#14")["layers"][0].get("char_styles"))  # noqa: E731
        u = k.undo_skill(k.undo_stack[-2]["n"])   # 撤「标橙」，留着后面的「46 号」（n 是 history 里的技能编号）
        assert u["ok"] and u["undone"].startswith("标重点") and len(u["replayed"]) == 1 and size() == 46 and not orange(), u
        print("✓ undo_skill：撤掉更早的标橙，后面的改字号按原参数重做了")
        # 该拒绝的要拒绝，而且什么都不改
        n = len(k.undo_stack)
        try:
            k.retime("V7#5", shift_s=3.0, neighbors="keep")
            raise AssertionError("挪过去会盖住别的字幕，应该拒绝")
        except SkillError as e:
            assert "挡着" in str(e) and len(k.undo_stack) == n, e
        print("✓ 挡着的时候拒绝，什么都不改")
        for t in (0.5, 19.5, 45.2):
            k.preview(t, os.path.join(out, f"frame_{t:04.1f}.png"))
        # 全部撤销：工程和原来一模一样
        steps = len(k.undo_stack)
        while k.undo_stack:
            k.undo()
        k.fc.run("file.saveCopy", path=os.path.join(out, "after_undo.fcproj").replace("\\", "/"))
        same = shape(src) == shape(os.path.join(out, "after_undo.fcproj"))
        print(("✓ " if same else "✗ ") + f"{steps} 个技能全部撤销后，工程和原来一模一样")
        assert same, "撤销以后工程和原来不一样"
        # 中文字体（决策记录 #51）：A 路全用默认 Inter，质检报出来；一步统一成 Noto Sans CJK SC，纯数字、英文的层不动，撤销后和原来一样。
        # 放在全部撤销之后单独测：官方版没有撤销分组，这一步在引擎里是 60 多步，和前面的技能加起来超过引擎留的 200 步
        assert any("没有中文字形" in w for w in k.check()["warn"]), "A 路的中文层用的是 Inter，质检应该报"
        fx = {(e["clip"], L["layer"]): L.get("effectIndex") for e in k.elements() for L in e.get("layers", [])}
        animated = k._animated_text_layers()
        static = [x for x in cjk() if (x[0], fx[x]) not in animated]   # 数字卡上滚动的字不按位置设字体
        n_cjk = len(static)
        rf = step("全片中文统一成 Noto Sans CJK SC", lambda: k.set_style(role="全部", font=CJK_FONT, cjk_only=True),
             lambda r: r["layers_changed"] == n_cjk and r["font_runs"] and r.get("skipped_animated") and not r["qa"]["this_step"]
             and not any("没有中文字形" in w for w in k.check()["warn"]))
        fonts = k._fonts()
        texts = {(e["clip"], L["layer"]): L.get("text") or "" for e in k.elements() for L in e.get("layers", [])}
        styles = {(e["clip"], x["layer"]): x.get("styles") or [] for e in k.elements() if e.get("layers") for x in k._glist(e["clip"])}
        for x in static:   # 全是汉字的层整层写；混着数字、英文、标点的层还是 Inter，汉字段单独写
            assert fonts[x] == CJK_FONT or (fonts[x] == "Inter" and not k._han_uncovered(texts[x], styles[x], lambda f: f == CJK_FONT)), (x, texts[x])
        assert any(f == "Inter" for f in fonts.values()), "纯数字、英文的层应该还是 Inter"
        k.preview(21.0, os.path.join(out, "frame_21.0_noto.png"))
        k.undo()
        k.fc.run("file.saveCopy", path=os.path.join(out, "after_font_undo.fcproj").replace("\\", "/"))
        assert shape(src) == shape(os.path.join(out, "after_font_undo.fcproj")), "撤销换字体以后工程和原来不一样"
        # 主动建议：SEG_01 里「不是一个人的去留，是一场牌局」→ 划掉卡（会整张替换牌桌卡，先问创作者）；念到的数 W10 过线；照 apply 调得通
        sg = k.suggest()
        st = [s for s in sg["suggestions"] if s["kind"] == "strike_card"]
        assert st and (st[0]["old"], st[0]["new"]) == ("一个人的去留", "一场牌局") and st[0]["caution"] and st[0]["replaces"]["element"] == "V4#3", sg
        assert sg["numbers_on_screen"]["ok"] and sg["numbers_on_screen"]["shown"] >= 4, sg["numbers_on_screen"]
        step("照建议换成划掉卡", lambda: k.call_tool(st[0]["apply"]["tool"], st[0]["apply"]["args"]), lambda r: r.get("new_clip") is not None)
        k.undo()
        k.fc.run("file.saveCopy", path=os.path.join(out, "after_suggest_undo.fcproj").replace("\\", "/"))
        assert shape(src) == shape(os.path.join(out, "after_suggest_undo.fcproj")), "撤销照建议做的划掉卡以后工程和原来不一样"
        print(f"✓ 主动建议：{len(sg['suggestions'])} 条（划掉卡 1 条，照 apply 调通、撤销后一样），念到的数 {sg['numbers_on_screen']['shown']}/{sg['numbers_on_screen']['said']} 上屏")
        # 目录卡、宫格：整张换掉 A 路的议程卡和牌局卡，每项的时间按口播认（目录卡每项都在念到它的那句字幕开头，卡上「手里的牌」口播是「手里有什么牌」：按共有的字认那句；
        # 「空头」在字幕末尾、念到时卡片快淡出了：退到那句字幕开头）
        step("换成目录卡", lambda: k.list_card(["手里的牌", "四个回合", "谁赢谁输"], title="三件事", element="V4#5"),
             lambda r: r["layout"] == "agenda" and abs(r["items"][0]["at_s"] - 38.633) < 0.05 and r["items"][0]["at_from"].startswith("字幕「")
             and all(x["at_from"].startswith("字幕「") for x in r["items"][1:]) and not r["qa"]["this_step"])   # 目录卡一个口径：都在那句开头
        step("换成宫格", lambda: k.list_card(["黄仁勋", "董事会", "华尔街", "白宫", "产业链", "空头"], title="一场牌局", element="V4#3",
                                         title_at_s=19.6),
             lambda r: r["layout"] == "grid" and r["highlight"] and r["items"][-1]["at_s"] < 26.0 and not r["qa"]["this_step"])
        k.preview(22.5, os.path.join(out, "frame_22.5_grid.png"))
        k.undo()
        k.undo()
        k.fc.run("file.saveCopy", path=os.path.join(out, "after_list_undo.fcproj").replace("\\", "/"))
        assert shape(src) == shape(os.path.join(out, "after_list_undo.fcproj")), "撤销目录卡、宫格以后工程和原来不一样"
        print("✓ 目录卡、宫格整张换掉 A 路的两张卡（各项时间按口播认），撤销后和原来一样")
        # 舞台空着的地方新加一张卡：议程卡连底板、来源行删掉以后 41 秒舞台空着。「这11天」开头已经上过屏（回头再提），建议不占空当；
        # 要上就直接按时段新加（不替换别的卡）
        k.delete_element("V4#5", linked=True)
        add = [s for s in k.suggest(kinds=["number_card"])["suggestions"] if s["at_s"] > 40]
        assert add and add[0]["apply"] is None and add[0]["earlier_on_screen_s"] == 0.0 and "回头再提" in add[0]["note"], add
        add = [{"adds": {"time": [40.667, 46.667]}}]
        r = k.call_tool("number_card", {"value": "11天", "kicker": "四个回合", "value_at_s": 41.038, "start_s": 40.667, "end_s": 46.667})
        assert r["ok"] and r["added"] and r["replaced"] is None, r
        assert next(e for e in k.elements() if e["clip"] == r["new_clip"])["role"] == "舞台组件"
        # 新加的卡没有来源行：新建一条（同起同止）；再调一次只改字；已有来源行的 A 路卡也只改字
        s1 = k.source_line(r["element"], "悟空整理 ｜ 数据：英伟达公告")
        src_e = next(e for e in k.elements() if e["clip"] == s1["clip"])
        assert s1["ok"] and s1["added"] and src_e["role"] == "来源角标" and [src_e["start_s"], src_e["end_s"]] == [40.667, 46.667] \
            and not s1["qa"]["this_step"], s1
        s2 = k.source_line(r["element"], "悟空整理")
        assert s2["ok"] and not s2["added"] and s2["source_element"] == src_e["id"], s2
        s3 = k.source_line("V4#3", "悟空整理 ｜ 画面：路透社 2026.01.20")
        assert s3["ok"] and not s3["added"] and s3["source_element"] == "V6#3", s3
        for _ in range(5):
            k.undo()
        k.fc.run("file.saveCopy", path=os.path.join(out, "after_add_undo.fcproj").replace("\\", "/"))
        assert shape(src) == shape(os.path.join(out, "after_add_undo.fcproj")), "撤销新加的卡、来源行和删卡以后工程和原来不一样"
        print(f"✓ 舞台空着的地方新加数字卡：{add[0]['adds']['time']} 秒（回头再提的数建议不占空当，直接按时段加），再加来源行、改来源行，撤销后和原来一样")
        # 第六轮：只剩实拍和字幕的素片上，照建议一条条新加的卡互不重叠、全部调得通（中文的「百分之三十一」也认）；
        # 新卡下面没有压暗底板，卡底是半透明的；「3件事」这种个位整数不滚
        n0 = len(k.undo_stack)
        for role in ("舞台组件", "插入镜头字卡", "面板压暗", "来源角标"):
            for x in [x for x in k.elements() if x["role"] == role][::-1]:
                k.delete_element(x["id"])
        # 插入镜头上的眉标和新闻条（A 路 V5#1 那样），下面垫上下压暗；压暗不算卡片底板
        f = k.footage_text("V2#2", eyebrow="英伟达总部 · 11月23日", news={"label": "11月23日", "title": "董事会全票通过复职", "source": "来源：英伟达公告"})
        assert f["ok"] and f["shade"] and f["time"] == [2.9, 8.333] and not f["qa"]["fail"], f
        k.preview(5.0, os.path.join(out, "frame_5.0_footage_text.png"))
        k.undo()   # 官方版没有撤销分组：这一下约 45 步，留着的话后面加卡会超过引擎的 200 步历史，最早的删除撤不回
        plan = [s for s in k.suggest(kinds=["list_card", "strike_card", "number_card"], limit=20)["suggestions"] if s.get("apply")]
        assert any(s.get("said") == "百分之三十一" for s in plan) and len(plan) >= 6, plan
        # 「牌桌上坐着董事会 / 华尔街 / 白宫 / 整条AI产业链 / 还有……空头」→ 名单宫格；「今天讲清楚三件事」+ 后面三句 → 目录卡
        assert [s["title"] for s in plan if s["kind"] == "list_card"] == [None, "三件事"], plan
        if not k._has_groups():   # 官方版没有撤销分组：六张卡加上前面删的元素超过引擎的 200 步，撤不回原样；名单卡在补丁版上做
            plan = [s for s in plan if not (s["kind"] == "list_card" and s["title"] is None)]
        spans = sorted(tuple(s["adds"]["time"]) for s in plan)
        assert all(a[1] <= b[0] for a, b in zip(spans, spans[1:])), spans
        for s in plan:
            args = dict(s["apply"]["args"])
            if "kicker" in args:
                args["kicker"] = "标签"
            if s["kind"] == "list_card":   # 空着的短标题是 agent 从那几句里取的
                fill = ["手里的牌", "四个回合", "谁赢谁输"] if s["title"] else ["董事会", "华尔街", "白宫", "AI产业链", "空头"]
                args["items"] = [dict(it, text=it["text"] or t) for it, t in zip(args["items"], fill)]
            r = k.call_tool(s["apply"]["tool"], args)
            assert r["ok"] and r["added"], r
        for x in [x for x in k.elements() if x["role"] == "舞台组件"]:   # 每张新卡下面都没有压暗底板：卡底都是半透明的
            card = next(L for L in k._glist(x["clip"]) if L.get("name") in ("数字卡底", "X01 卡底", "列表卡底"))
            op = k._clip_json(x["clip"])["effects"][card["effectIndex"]]["params"]["opacity"]
            assert max(kf["value"]["Float"] for kf in op["keyframes"]) < 100, (x["id"], op)
        r = k.number_card(None, "3件", "本期要讲", value_at_s=47.8, start_s=47.3, end_s=50.5)   # 目录卡建议到 47.2 秒（这组话说完）
        assert r["ok"] and r["rolls"] is False, r
        while len(k.undo_stack) > n0:
            k.undo()
        k.fc.run("file.saveCopy", path=os.path.join(out, "after_plain_undo.fcproj").replace("\\", "/"))
        assert shape(src) == shape(os.path.join(out, "after_plain_undo.fcproj")), "素片上照建议加卡、撤销以后工程和原来不一样"
        print(f"✓ 素片上加眉标和新闻条，照建议新加 {len(plan)} 张卡（含目录卡）：互不重叠、全部调通，卡底半透明，个位整数不滚；撤销后和原来一样")
        print(f"✓ 中文字体：{n_cjk} 层一步换成 {CJK_FONT}（{len(rf['font_runs'])} 个元素混着数字、英文、标点，只写汉字段；"
              f"滚动的数字 {'、'.join(rf.get('skipped_animated', []))} 不动），撤销后和原来一样")
        res = {"通过": True, "技能数": steps, "撤销分组": bool(k._groups), "秒": round(time.perf_counter() - t0, 1), "引擎调用": k.fc.calls, "每步": log}
    finally:
        k.fc.close()
    with open(os.path.join(out, "skills_cli.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump(res, f, ensure_ascii=False, indent=1)
    print(f"全部通过：{res['技能数']} 个技能，{res['秒']} 秒，调 FilmCraft {res['引擎调用']} 次"
          f"（{'有' if res['撤销分组'] else '没有'}撤销分组）。结果在 {out}")


if __name__ == "__main__":
    main()
