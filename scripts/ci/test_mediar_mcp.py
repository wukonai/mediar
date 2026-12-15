"""mediar 技能层的离线测试：用一个假的 FilmCraft（返回值的样子照检查点 1 的真实记录）跑一遍全部技能和 MCP 协议。

不需要 FilmCraft，Linux 上也能跑。它只能抓技能层自己的逻辑错误；FilmCraft 真实的行为要在 Windows 虚拟机上验（agent_demo.py）。
用法：python3 -I scripts/ci/test_mediar_mcp.py
"""
import atexit
import base64
import copy
import io
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

# 不碰跑测试的人自己的 ~/.mediar：会话、租约、公钥和时钟记录、工具调用记录都在那里
os.environ["MEDIAR_HOME"] = tempfile.mkdtemp(prefix="mediar_home_test_")
os.environ["MEDIAR_INTERVIEW"] = "off"   # 这里测的是出片 / 改片本身；需求访谈的把关在 test_interview.py 测
atexit.register(shutil.rmtree, os.environ["MEDIAR_HOME"], True)

SCRIPTS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, SCRIPTS)
import mediar_mcp  # noqa: E402
from fcmcp import TICKS  # noqa: E402

TPF = TICKS // 30


class FakeFC:
    def __init__(self, limit=mediar_mcp.HISTORY_LIMIT, groups=False):
        self.groups, self.group = groups, None   # groups=True：像 mediar 的 FilmCraft（补丁 0002）那样有撤销分组
        self.next = 100
        self.tracks = [[] for _ in range(7)]
        self.names = [f"Video {i + 1}" for i in range(7)]
        self.undo_s, self.redo_s = [], []
        self.saved, self.copies, self.opened = [], [], []
        self.limit, self.rev, self.dirty = limit, 1, False
        self.state = {"active_sequence": 1, "playheads": {"1": 0}, "selection": [], "graphic_layers": []}
        self.prefs = {}   # FilmCraft 的偏好设置（prefs.get / prefs.set），没设过的按出厂值 Inter
        sub = self._clip(6, 0, 53, [("这个叫老黄的男人", None)])
        self._clip(6, 418, 516, [("一天多出来大约9500亿美元的市值", None)])
        self._clip(6, 588, 622, [("是一场牌局", None)])
        num = self._clip(3, 311, 510, [("复职当天", None), ("0000亿", "数字 9500亿")])
        # 数字图层的滚动关键帧：0 → 9430亿（舞台结束时没滚到位）
        self.kfs = {(num, 1): [{"time": (141 + i) * TPF, "value": {"Text": f"{round(9500 * (1 - (1 - i / 72) ** 3))}亿"}} for i in range(59)]}
        self._clip(0, 0, 1517, None)   # 一个视频片段
        assert sub

    def _clip(self, ti, s, e, layers):
        cid = self.next
        self.next += 1
        y = 923 if ti == 6 else 300 + 80 * 0
        c = {"clip": cid, "start": s * TPF, "end": e * TPF, "startFrame": s, "endFrame": e, "name": "x.mp4" if layers is None else "Graphic",
             "effects": [{"effect": "motion"}] if layers is None else [{"effect": "graphic_text"}],
             "layers": [] if layers is None else [{"layer": i, "kind": "text", "text": t, "name": n or t, "effectIndex": 3 + i, "styles": [],
                                                   "quad": self._q(960, y + 80 * i * (ti != 6), 600, 64)} for i, (t, n) in enumerate(layers)]}
        self.tracks[ti].append(c)
        return cid

    @staticmethod
    def _q(cx, top, w, h):
        return [[cx - w / 2, top], [cx + w / 2, top], [cx + w / 2, top + h], [cx - w / 2, top + h]]

    def _find(self, cid):
        for tr in self.tracks:
            for c in tr:
                if c["clip"] == cid:
                    return c
        raise mediar_mcp.FilmCraftError(f"no clip {cid}")

    def _layer(self, cid, layer):
        return [L for L in self._find(cid)["layers"] if L["layer"] == layer][0]

    def _snap(self, label):   # 引擎的撤销历史：最多 limit 步，满了挤掉最早的；每次改动工程修订号加 1
        self.undo_s.append((label, copy.deepcopy((self.tracks, self.kfs, self.names))))
        if self.group is None:   # 开着分组时每一步都留着（引擎 Session::begin_group 一样）
            del self.undo_s[:-self.limit]
        self.redo_s.clear()
        self.rev += 1
        self.dirty = True

    def run(self, cmd, **p):
        if cmd == "history.list":
            return {"undo": [x[0] for x in self.undo_s], "redo": [x[0] for x in self.redo_s]}
        if cmd.startswith("history.") and cmd.endswith("Group"):
            if not self.groups:
                raise mediar_mcp.FilmCraftError(f"unknown command `{cmd}`")
            if cmd == "history.beginGroup":
                if self.group:
                    raise mediar_mcp.FilmCraftError("an undo group is already open; end or cancel it first")
                self.group = {"label": p["label"], "n": len(self.undo_s), "redo": list(self.redo_s),
                              "snap": copy.deepcopy((self.tracks, self.kfs, self.names))}
                return {"open": p["label"]}
            if self.group is None:
                raise mediar_mcp.FilmCraftError("no undo group is open")
            g, self.group = self.group, None
            mine = self.undo_s[g["n"]:]
            if cmd == "history.endGroup":
                if mine:
                    self.undo_s = self.undo_s[:g["n"]] + [(g["label"], mine[0][1])]
                del self.undo_s[:-self.limit]
                return {"folded": len(mine)}
            self.undo_s, self.redo_s = self.undo_s[:g["n"]], g["redo"]
            self.tracks, self.kfs, self.names = g["snap"]
            self.rev += 1
            return {"cancelled": len(mine)}
        if cmd == "project.inspect":
            return {"revision": self.rev, "activeSequence": 1, "dirty": self.dirty, "path": self.opened[-1] if self.opened else "/tmp/in.fcproj"}
        if cmd == "transcript.inspect":   # 工程里没有配音的逐字时间
            return {"words": []}
        if cmd == "prefs.get":
            return self.prefs.get(p["key"], "Inter")
        if cmd == "prefs.set":
            self.prefs.update(p.get("values") or {p["key"]: p["value"]})
            return None
        if cmd == "state.inspect":
            return copy.deepcopy(self.state)
        if cmd == "file.open":
            self.opened.append(p["path"])
            return {"opened": p["path"]}
        if cmd == "file.saveCopy":   # 副本：不算存盘、不清「没存」标记
            self.copies.append(p["path"])
            self._write(p["path"])
            return {"path": p["path"]}
        if cmd == "graphics.list":
            return {"layers": copy.deepcopy(self._find(p["clip"])["layers"])}
        if cmd == "graphics.setText":   # 和真引擎一样：改字会清掉整层的字符样式（0.20.1 实测）
            self._snap("Edit Text")
            self._layer(p["clip"], p["layer"])["text"] = p["text"]
            self._layer(p["clip"], p["layer"])["styles"] = []
            return None
        if cmd == "graphics.setCharStyle":   # 真引擎把 color 存成 fill；clear 去掉这一段上所有的字符样式（字体也去掉）
            self._snap("Char Style")
            L = self._layer(p["clip"], p["layer"])
            if p.get("clear"):
                keep = []
                for st in L["styles"]:
                    s0, e0 = st.get("start", 0), st.get("end", 10 ** 9)
                    if e0 <= p["start"] or s0 >= p["end"]:
                        keep.append(st)
                        continue
                    if s0 < p["start"]:
                        keep.append({**st, "end": p["start"]})
                    if e0 > p["end"]:
                        keep.append({**st, "start": p["end"]})
                L["styles"] = keep
                return None
            st = dict(p["style"])
            if "color" in st:
                st["fill"] = st.pop("color")
            L["styles"].append({"start": p["start"], "end": p["end"], **st})
            return None
        if cmd == "graphics.set":
            self._snap("Change Graphic Property")
            c = self._find(p["clip"])
            if p.get("keyframe") and "text" in p["props"]:
                lst = self.kfs.setdefault((p["clip"], p["layer"]), [])
                t = p["time"] - c["start"]
                hit = [k for k in lst if k["time"] == t]
                if hit:
                    hit[0]["value"] = {"Text": p["props"]["text"]}
                else:
                    lst.append({"time": t, "value": {"Text": p["props"]["text"]}})
            else:
                for key in ("name", "font"):   # 字体存进工程参数，_write 时写出去（mediar 按工程里的 font 判断中文字体）
                    if key in p["props"]:
                        self._layer(p["clip"], p["layer"])[key] = p["props"][key]
                L = self._layer(p["clip"], p["layer"])
                if "size" in p["props"] and L["kind"] == "text" and L.get("size0"):   # 改字号：框按比例缩放（中心不动）
                    q, f = L["quad"], p["props"]["size"] / L["size0"]
                    w, h = (q[1][0] - q[0][0]) * f, (q[2][1] - q[0][1]) * f
                    L["quad"] = self._q((q[0][0] + q[1][0]) / 2, (q[0][1] + q[2][1]) / 2 - h / 2, w, h)
                    L["size0"] = p["props"]["size"]
                if p["props"].get("align") == "left" and L.get("pos"):   # 和真引擎一样：位置是对齐点，左对齐的字从它往右排
                    q = L["quad"]
                    w, top, h = q[1][0] - q[0][0], q[0][1], q[2][1] - q[0][1]
                    L["quad"] = self._q(L["pos"][0] + w / 2, top, w, h)
            return None
        if cmd == "graphics.newShape" and "clip" in p:   # 往已有的图形片段里加一个形状图层
            self._snap("Add Graphic Layer")
            c = self._find(p["clip"])
            n = max((L["layer"] for L in c["layers"]), default=-1) + 1
            (x, y), (w, h) = p["position"], p["size"]
            c["layers"].append({"layer": n, "kind": "shape", "text": None, "name": "Rectangle", "effectIndex": 3 + n, "styles": [],
                                "quad": self._q(x, y - h / 2, w, h)})
            return {"clip": p["clip"], "layer": n}
        if cmd == "graphics.newShape":
            self._snap("New Shape")
            s = p["time"] // TPF
            cid = self._clip(p["track"], s, s + round(p["seconds"] * 30), [])
            self._find(cid)["effects"] = [{"effect": "graphic_shape"}]
            (x, y), (w, h) = p["position"], p["size"]
            self._find(cid)["layers"].append({"layer": 0, "kind": "shape", "text": None, "name": "Rectangle", "effectIndex": 3, "styles": [],
                                              "quad": self._q(x, y - h / 2, w, h)})
            return {"clip": cid, "layer": 0}
        if cmd == "graphics.newText" and "clip" not in p:   # 新建一个只有文字的图形片段
            self._snap("New Graphic")
            s0 = p["time"] // TPF
            cid = self._clip(p["track"], s0, s0 + round(p["seconds"] * 30), [])
            x, y = p["position"]
            self._find(cid)["layers"].append({"layer": 0, "kind": "text", "text": p["text"], "name": p["text"], "effectIndex": 3, "styles": [],
                                              "quad": self._q(x, y - p["size"], len(p["text"]) * p["size"], p["size"] * 1.3), "pos": [x, y],
                                              "size0": p["size"]})
            return {"clip": cid, "layer": 0}
        if cmd == "graphics.newText":
            self._snap("New Text")
            c = self._find(p["clip"])
            n = max((L["layer"] for L in c["layers"]), default=-1) + 1
            x, y = p["position"]
            c["layers"].append({"layer": n, "kind": "text", "text": p["text"], "name": p["text"], "effectIndex": 3 + n, "styles": [],
                                "quad": self._q(x, y - p["size"], len(p["text"]) * p["size"], p["size"] * 1.3), "pos": [x, y],
                                "size0": p["size"]})
            return {"clip": p["clip"], "layer": n}
        if cmd == "captions.newTrack":
            self._snap("New Caption Track")
            self.cap_tracks = getattr(self, "cap_tracks", {})
            tid = 900 + len(self.cap_tracks)
            self.cap_tracks[tid] = []
            self.cap_meta = getattr(self, "cap_meta", {})
            self.cap_meta[tid] = {"label": f"C{len(self.cap_tracks)}", "name": p.get("name")}
            return {"track": tid}
        if cmd == "captions.add":
            self._snap("Add Caption")
            t0, t1 = p["time"], p["time"] + round(p["durationSeconds"] * TICKS)
            if any(c["start"] < t1 and c["end"] > t0 for c in self.cap_tracks[p["track"]]):
                raise mediar_mcp.FilmCraftError("edit failed: a caption already covers this time")
            self.cap_tracks[p["track"]].append({"text": p["text"], "start": t0, "end": t1})
            return {"caption": len(self.cap_tracks[p["track"]])}
        if cmd == "captions.setStyle":
            self._snap("Caption Track Style")
            self.cap_styles = getattr(self, "cap_styles", {})
            self.cap_styles.setdefault(p["track"], {"font": "Inter"}).update({k: v for k, v in p.items() if k != "track"})
            return None
        if cmd == "captions.list":
            tr = getattr(self, "cap_tracks", {})
            st = getattr(self, "cap_styles", {})
            meta = getattr(self, "cap_meta", {})
            return {"tracks": [{"id": k, **meta.get(k, {}), "captions": v, "style": st.get(k, {"font": "Inter"})}
                               for k, v in tr.items() if "track" not in p or p["track"] == k]}
        if cmd == "sequence.addTracks":
            self._snap("Add Tracks")
            self.tracks.append([])
            self.names.append(f"Video {len(self.tracks)}")
            return {"video": [500 + len(self.tracks)]}
        if cmd == "timeline.setTrack":
            self._snap("Track Settings")
            self.names[int(p["track"][1:]) - 1] = p.get("name", self.names[int(p["track"][1:]) - 1])
            return None
        if cmd == "timeline.delete":
            self._snap("Delete")
            for tr in self.tracks:
                tr[:] = [c for c in tr if c["clip"] not in p["clips"]]
            return {"deleted": p["clips"]}
        if cmd == "sequence.applyVideoTransition":
            self._snap("Transition")
            return {"transition": 1}
        if cmd == "effects.setParam":   # 只记一步历史（压暗层的正片叠底）
            self._snap("Effect Parameter")
            return None
        if cmd in ("edit.undo", "edit.redo"):
            src, dst = (self.undo_s, self.redo_s) if cmd == "edit.undo" else (self.redo_s, self.undo_s)
            label, state = src.pop()
            dst.append((label, copy.deepcopy((self.tracks, self.kfs, self.names))))
            self.tracks, self.kfs, self.names = state if len(state) == 3 else (*state, self.names[:len(state[0])])
            self.rev += 1
            return {"undone" if cmd == "edit.undo" else "redone": label}
        if cmd == "file.save":
            self.saved.append(p.get("path", "<桌面版当前路径>"))
            self.dirty = False
            if "path" in p:
                self._write(p["path"])
            return {"path": p.get("path")}
        raise AssertionError(f"假 FilmCraft 不认识 {cmd}")

    def _write(self, path):
        if True:
            vt = [{"items": [{"id": c["clip"], "start": c["start"], "duration": c["end"] - c["start"],
                              "effects": {i: {"params": {"text": {"keyframes": self.kfs.get((c["clip"], L["layer"]), [])}}
                                                         | ({"font": {"value": {"Text": L["font"]}}} if L.get("font") else {})}
                                          for L in c["layers"] for i in [L["effectIndex"]]}} for c in tr]} for tr in self.tracks]
            for tr in vt:   # effects 要能按 effectIndex 下标取
                for it in tr["items"]:
                    eff = it["effects"]
                    it["effects"] = [eff.get(i, {"params": {}}) for i in range(max(eff, default=-1) + 1)]
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"view": {"active_sequence": 1}, "project": {"items": {"1": {"kind": {"Sequence": {"video_tracks": vt}}}}}}, f)

    def batch(self, steps, stop_on_error=True):
        for s in steps:
            self.run(s["id"], **s["params"])
        return {"completed": len(steps), "failed": 0}

    def inspect(self):
        return {"video": [{"name": n, "items": [{k: v for k, v in c.items() if k != "layers"} for c in tr]} for n, tr in zip(self.names, self.tracks)]}

    def frame(self, seconds, path):   # 一张 1×1 的 PNG，够测「图片返回给模型」
        with open(path, "wb") as f:
            f.write(base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="))

    def close(self):
        pass


def main():
    logs = tempfile.mkdtemp(prefix="mediar_test_")
    sk = mediar_mcp.Skills("/tmp/in.fcproj", logs, os.path.join(logs, "_test_out.fcproj"), fc=FakeFC())
    try:
        ov = sk.overview()
        assert ov["counts"] == {"字幕": 3, "舞台组件": 1, "背景镜头": 1}, ov["counts"]
        m = [x for x in sk.find("这个叫老黄的男人")["matches"] if x["role"] == "字幕"][0]
        assert m["id"] == "V7#1", m
        r = sk.set_text(m["id"], "这个叫黄仁勋的男人", m["layer"])
        assert r["ok"] and r["engine_history_steps"] == 1, r

        f = sk.find("9500亿")["matches"]
        card = [x for x in f if x["role"] == "舞台组件"][0]
        sub = [x for x in f if x["role"] == "字幕"][0]
        r = sk.set_number(card["id"], "9600亿")
        assert r["ok"] and r["keyframes_after"] == 59 and r["last"] == f"{round(9430 * 9600 / 9500)}亿", r
        assert r["engine_history_steps"] == 60, r          # 59 个关键帧 + 改图层名
        assert sk.fc.saved and set(sk.fc.saved) == {sk.save_to}, sk.fc.saved   # 无头：每个技能做完存到 --save-to
        assert "/tmp/in.fcproj" not in sk.fc.saved, "原工程不该被写"
        assert sk.fc.copies, "读关键帧应该用 file.saveCopy"
        assert any("数字对不上" in w for w in r["qa"]["warn"]), r["qa"]
        # 原曲线到结束只滚到 9529亿。原来停不到 9500亿 算原来就有的，可目标改成 9600亿 以后是新问题，要在结果里报给 agent
        # （12-02 Windows 桌面版实测：被当成原来就有的藏起来，agent 没去 land）
        assert r["lands"] is False and any("停不到目标值" in w and "9600亿" in w for w in r["qa"]["warn"]), r["qa"]
        assert any("停不到目标值" in w for w in sk.check()["warn"]), sk.check()
        r = sk.set_text(sub["id"], "9600亿", sub["layer"], replace="9500亿")
        assert r["after"] == "一天多出来大约9600亿美元的市值", r
        assert not any("数字对不上" in w for w in sk.check()["warn"]), sk.check()
        r = sk.set_number(card["id"], "9600亿", land=True)
        assert r["lands"] and r["last"] == "9600亿" and r["first"] == "0亿", r
        assert r["qa"]["ok"] and not [w for w in sk.check()["warn"] if "画面太久" not in w and "没有中文字形" not in w], sk.check()
        # 假工程很空，节奏那条不算；字体照 SEG_01 用的默认 Inter，那条在 font_tests 里测

        m = [x for x in sk.find("是一场牌局")["matches"] if x["role"] == "字幕"][0]
        r = sk.emphasize(m["id"], "牌局", m["layer"])
        assert r["ok"] and r["range"] == [3, 5], r

        try:
            sk.add_quote_bar("一个人的去留，是一场牌局", 23.0, 3.0, y=950)
            raise AssertionError("金句条中心在字幕带里，应该拒绝")
        except mediar_mcp.SkillError as e:
            assert "舞台区" in str(e), e
        cid = sk.fc._clip(4, 690, 780, [("压到字幕带的字", None)])   # 人在 FilmCraft 里把一张字卡拖进了字幕带
        sk.fc._find(cid)["layers"][0]["quad"] = FakeFC._q(960, 930, 600, 64)
        sk.fc.rev += 1
        assert any("压到字幕带" in x for x in sk.check()["fail"]), sk.check()
        sk.fc.tracks[4] = [c for c in sk.fc.tracks[4] if c["clip"] != cid]
        sk.fc.rev += 1
        r = sk.add_quote_bar("一个人的去留，是一场牌局", 23.0, 3.0, highlight="牌局")
        assert r["ok"] and r["track"].startswith("V8") and r["time"] == [23.0, 26.0] and r["qa"]["ok"] and r.get("new_track"), r
        assert [e["role"] for e in sk.elements() if e["clip"] == r["clip"]] == ["金句条"]
        try:   # 一屏只放一条金句条
            sk.add_quote_bar("第二条", 24.0, 1.0)
            raise AssertionError("同一时间已经有金句条，应该拒绝")
        except mediar_mcp.SkillError as e:
            assert "已经有金句条" in str(e) and r["element"] in str(e), e
        assert len(sk.find("一个人的去留")["matches"]) == 1
        u = sk.undo()
        assert u["undone"].startswith("加金句条") and len(sk.find("一个人的去留")["matches"]) == 0, u
        sk.redo()
        assert len(sk.find("一个人的去留")["matches"]) == 1
        while sk.undo_stack:
            sk.undo()   # 一路撤回到最开始
        assert sk.find("这个叫老黄的男人")["matches"] and not sk.find("9600亿")["matches"]
        assert sk.fc.kfs[(card["clip"], 1)][-1]["value"]["Text"] == "9430亿", "数字关键帧应该整条撤回"

        # strike_card：把舞台组件换成「不是 A，是 B」卡，时间不变；整条撤回后原来的卡回来
        card = [e for e in sk.elements() if e["role"] == "舞台组件"][0]
        r = sk.strike_card(card["id"], "不让他回来", "五天后改口", 15.5)
        assert r["ok"] and r["time"] == [card["start_s"], card["end_s"]] and r["removed_texts"] == ["复职当天", "数字卡 9500亿"], r
        new = [e for e in sk.elements() if e["clip"] == r["clip"]][0]
        assert [L["text"] for L in new["layers"]] == ["不让他回来", "五天后改口"], new
        sk.undo()
        assert any(e["clip"] == card["clip"] for e in sk.elements()) and not any(e["clip"] == r["clip"] for e in sk.elements())

        # captions_from_words：逐字时间按中文字幕规则切条、对齐到帧写成原生字幕轨，相邻两条不撞
        chars = list("这个叫老黄的男人，又回来了。11月23号，英伟达董事会全票通过。")
        words = [{"text": ch, "start": round(i * 0.18, 3), "end": round(i * 0.18 + 0.18, 3)} for i, ch in enumerate(chars)]
        r = sk.captions_from_words(words)
        assert r["ok"] and r["cues"] == 4 and r["first"][0] == ("这个叫老黄的男人", 0.0), r
        assert [c["text"] for c in sk.fc.cap_tracks[r["track"]]] == ["这个叫老黄的男人", "又回来了", "11月23号", "英伟达董事会全票通过"]
        assert r["font"] == mediar_mcp.CJK_FONT and sk.fc.cap_styles[r["track"]] == {"font": mediar_mcp.CJK_FONT, "fontStyle": "Regular"}, \
            "中文字幕轨写明中文字体，用常规体（只有常规体，合成粗体会冒尖刺）"
        sk.undo()

        # MCP 协议：initialize / tools/list / tools/call（含出错）
        reqs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "find_elements", "arguments": {"text": "牌局"}}},
                {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "set_number", "arguments": {"element": "V9#9", "value": "1亿"}}},
                {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "preview_frame", "arguments": {"seconds": 1.0, "return_image": True}}}]
        sys.stdin, out = io.StringIO("\n".join(json.dumps(x, ensure_ascii=False) for x in reqs) + "\n"), io.StringIO()
        real = sys.stdout
        sys.stdout = out
        try:
            mediar_mcp.serve(sk)
        finally:
            sys.stdout = real
        resp = [json.loads(x) for x in out.getvalue().splitlines()]
        assert [x["id"] for x in resp] == [1, 2, 3, 4, 5], resp
        assert len(resp[1]["result"]["tools"]) == len(mediar_mcp.TOOLS)
        assert not resp[2]["result"].get("isError") and json.loads(resp[2]["result"]["content"][0]["text"])["matches"]
        assert resp[3]["result"]["isError"] and "没有元素" in resp[3]["result"]["content"][0]["text"]
        assert len(resp[4]["result"]["content"]) == 2 and resp[4]["result"]["content"][1]["type"] == "image", resp[4]
        assert "_image" not in json.loads(resp[4]["result"]["content"][0]["text"])

        bridge_tests(logs)
        history_limit_tests(logs)
        style_tests(logs)
        pure_tests()
        group_tests(logs)
        font_tests(logs)
        default_font_headless(logs)
        caption_font_tests(logs)
        suggest_tests(logs)
        rehook_tests(logs)
        round5_tests(logs)
        list_card_tests(logs)
        footage_text_tests(logs)
        frames_tests(logs)
        round7_tests(logs)
        open_project_dir_test(logs)
        workspace_tests(logs)
        editor_preview_tests(logs)
        print("技能层离线测试全部通过：改字、改数字（59 个关键帧，整条撤回）、标重点、加金句条、按技能撤销 / 重做、"
              "改片后自动质检（数字对不上、数字停不到目标值、压到字幕带）、数字卡 land 滚到位、换成「不是 A，是 B」卡、逐字时间建原生字幕轨、MCP 协议（含图片）；"
              "桌面版模式（不替人存盘、人改过以后不按技能撤销、editor_context、有没存的改动时不打开别的工程）；引擎历史满 200 步以后的计步和撤不回的技能；"
              "改字时保留重点色；批量换字的样式映射、挪边时动画整段跟着走、带小数和前缀的数字卡；"
              "引擎有撤销分组时一个技能就是一步、做到一半失败整组取消；中文层的字体（默认 Inter 按角色报、一步统一成 Noto Sans CJK SC：全是汉字整层写、混着数字的只写汉字段、滚动的字不动，改字和取消重点后补回，撤销、新建层直接写；桌面版的默认字体提示和修改，无头时拒绝；字幕轨的字体也报、也能一步改）；主动建议（念到的数字没上屏、「不是 A，是 B」、太久没有新东西，只看不改，apply 能直接调；金句条候选不要报身份）；节奏按时段分条；删舞台卡报出配套的底板和来源行、质检报空底板；"
              "目录卡 / 宫格（每项的时间按口播认、认不出的按顺序排，素片上垫卡底，放不下、挨太近、顺序反了都拒绝，整张换掉、撤销）；来源行（新卡新建、已有的只改字）；实拍上的眉标和新闻条（垫上下压暗，压暗不算卡片底板）；第七轮：技能编号固定、dry_run 报撤销要占几步会挤掉谁、往同一段补眉标、占位字、认出一项项念的列举、目录卡延到这组话说完；"
              "工作区（不给 out_dir / out_path 时放进 MEDIAR_WORKSPACE 的新目录，缺必填参数报人话）；"
              "出片后在 mediarcut 里预览生成的 .fcproj（起桌面版时带着工程路径、studio-only 会话 open_project 不再报内部错误、两个引擎出片后自动打开）")
    finally:
        shutil.rmtree(logs, ignore_errors=True)


def editor_preview_tests(logs):
    """出片后在 mediarcut 里预览生成的 .fcproj：桌面版起来时带着工程路径（不再露出演示工程），
    --studio-only 会话（mediar mcp 的默认）open_project 不再是内部错误，render_engine_a / render_engine_s / create_video 出片后自动打开"""
    import socket
    import types

    tmp = Path(tempfile.mkdtemp(prefix="editor_preview_"))
    try:
        p16, p9 = tmp / "final_16x9.fcproj", tmp / "final_9x16.fcproj"
        p16.write_text("{}", "utf-8")
        p9.write_text("{}", "utf-8")

        # 1. launch_app 把工程路径放进桌面版的命令行（桌面版只认命令行参数 [project.fcproj]，没有就开演示工程）
        seen = {}

        class FakeProc:
            returncode = None

            def poll(self):
                return None

        real_popen, real_conn = mediar_mcp.subprocess.Popen, socket.create_connection
        mediar_mcp.subprocess.Popen = lambda argv, **kw: (seen.update(argv=list(argv)), FakeProc())[1]
        socket.create_connection = lambda *a, **kw: types.SimpleNamespace(close=lambda: None)
        try:
            _, proc = mediar_mcp.launch_app("/fake/mediarcut", str(tmp / "applog"), wait_s=5, project=str(p16))
            assert seen["argv"][0] == "/fake/mediarcut" and seen["argv"][1] == "--control" and seen["argv"][-1] == mediar_mcp.norm(str(p16)), seen
            mediar_mcp.launch_app("/fake/mediarcut", str(tmp / "applog"), wait_s=5)
            assert len(seen["argv"]) == 3, ("没给工程就只带 --control", seen)
        finally:
            mediar_mcp.subprocess.Popen, socket.create_connection = real_popen, real_conn

        # 2. --studio-only 会话：open_project 把会话升级成桌面版模式，起桌面版时直接带这个工程
        launched, fakes = [], []
        real_launch, real_app, real_fc = mediar_mcp.launch_app, mediar_mcp.default_app, mediar_mcp.FilmCraft
        mediar_mcp.launch_app = lambda app, log_dir, wait_s=120, project=None: (launched.append((app, project)), ("127.0.0.1:1", FakeProc()))[1]
        mediar_mcp.default_app = lambda: "/fake/mediarcut"
        mediar_mcp.FilmCraft = lambda log_dir, args, log_name=None: (fakes.append(args), FakeFC())[1]
        try:
            k = mediar_mcp.Skills(None, logs)
            k._editor_present = lambda name: True
            assert k._studio_only and not k.bridge
            try:
                k.open_project(str(tmp / "不存在.fcproj"))
                raise AssertionError("起桌面版之前要核对工程文件在不在（桌面版拿到不存在的路径会悄悄开演示工程）")
            except mediar_mcp.SkillError as e:
                assert "找不到工程文件" in str(e) and not launched, (e, launched)
            r = k.open_project(str(p16))
            assert r["opened"] == mediar_mcp.norm(str(p16)) and k.bridge, r
            assert launched == [("/fake/mediarcut", mediar_mcp.norm(str(p16)))], launched
            assert fakes == [["--bridge", "127.0.0.1:1"]] and k.fc._real.opened == [mediar_mcp.norm(str(p16))], (fakes, k.fc._real.opened)
            # 已经起了桌面版：再开别的工程走控制通道，不再起第二个桌面版
            k.open_project(str(p9))
            assert len(launched) == 1 and k.fc._real.opened[-1] == mediar_mcp.norm(str(p9)), (launched, k.fc._real.opened)

            # 3. 出片后预览：studio-only 默认不弹窗，只给 editor_project 和怎么开；open_in_editor=true 起桌面版打开
            k2 = mediar_mcp.Skills(None, logs)
            k2._editor_present = lambda name: True
            res = k2._preview_in_editor({"fcproj": {"9x16": str(p9), "16x9": str(p16)}})
            assert res["editor_project"] == str(p16) and res["opened_in_editor"] is False and "open_project" in res["editor_hint"] and len(launched) == 1, res
            res = k2._preview_in_editor({"fcprojs": {"9x16": str(p9)}}, open_in_editor=True)
            assert res["opened_in_editor"] is True and res["editor_project"] == str(p9) and len(launched) == 2 and launched[-1][1] == mediar_mcp.norm(str(p9)), (res, launched)
            res = k2._preview_in_editor({"fcproj": {}}, open_in_editor=True)
            assert res["opened_in_editor"] is False and ".fcproj" in res["open_editor_note"], res
            res = k2._preview_in_editor({"fcproj": {}})
            assert "opened_in_editor" not in res and "editor_project" not in res, ("没要求打开也没有工程：不加字段", res)
            # 编辑器桌面版没装：报 [editor_missing]，写进 open_editor_note，不影响出片结果
            k3 = mediar_mcp.Skills(None, logs)
            k3._editor_present = lambda name: name != "editor-desktop"
            res = k3._preview_in_editor({"fcproj": str(p16)}, open_in_editor=True)
            assert res["opened_in_editor"] is False and "[editor_missing]" in res["open_editor_note"], res

            # 4. 已经连着桌面版（--launch / --bridge）：出片后自动打开，open_in_editor=false 才不开
            b = mediar_mcp.Skills(None, logs, bridge="127.0.0.1:1", fc=FakeFC())
            res = b._preview_in_editor({"fcproj": {"16x9": str(p16), "9x16": str(p9)}})
            assert res["opened_in_editor"] is True and b.fc.opened[-1] == mediar_mcp.norm(str(p16)), (res, b.fc.opened)
            res = b._preview_in_editor({"fcproj": str(p9)}, open_in_editor=False)
            assert res["opened_in_editor"] is False and b.fc.opened[-1] == mediar_mcp.norm(str(p16)), res

            # 5. 两个引擎的 MCP 工具出片后走同一条路（假引擎，只看 fcproj 字段的两种叫法）
            import studio.engines.engine_a as ea
            import studio.engines.engine_s as es
            real_a, real_s = ea.render_engine_a, es.render_engine_s
            ea.render_engine_a = lambda *a, **kw: {"ok": True, "fcproj": {"16x9": str(p16), "9x16": str(p9)}, "review_grids": {}}
            es.render_engine_s = lambda *a, **kw: {"ok": True, "fcprojs": {"9x16": str(p9)}, "review_grids": {}}
            try:
                ra = b.render_engine_a(str(tmp))
                rs = b.render_engine_s(str(tmp), open_in_editor=True)
                assert ra["opened_in_editor"] is True and ra["editor_project"] == str(p16), ra
                assert rs["opened_in_editor"] is True and rs["editor_project"] == str(p9) and b.fc.opened[-1] == mediar_mcp.norm(str(p9)), rs
                tools = {t[0]: t[2] for t in mediar_mcp.TOOLS}
                for name in ("render_engine_a", "render_engine_s", "create_video"):
                    assert "open_in_editor" in tools[name]["properties"], name
            finally:
                ea.render_engine_a, es.render_engine_s = real_a, real_s
        finally:
            mediar_mcp.launch_app, mediar_mcp.default_app, mediar_mcp.FilmCraft = real_launch, real_app, real_fc
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def workspace_tests(logs):
    """R-7：Studio 工具不给 out_dir / out_path 时放进工作区的新目录；缺必填参数报「缺少参数 x：是什么」，不是 KeyError"""
    from studio import workspace as W
    ws, other = os.path.join(logs, "ws"), os.path.join(logs, "ws_arg")
    old_env = os.environ.pop("MEDIAR_WORKSPACE", None)
    try:
        assert W.get_workspace() == (Path.home() / "Mediar").resolve()
        assert W.get_workspace(other) == Path(other).resolve(), "没有环境变量时用宿主传的 --workspace"
        os.environ["MEDIAR_WORKSPACE"] = ws
        assert W.get_workspace(other) == Path(ws).resolve(), "环境变量优先"
        a, b = W.new_output_dir("covers", "黄仁勋：回来了!"), W.new_output_dir("covers", "黄仁勋：回来了!")
        assert a != b and a.parent == b.parent == Path(ws).resolve() / "covers" and a.name.endswith("-黄仁勋-回来了"), (a, b)
        try:
            W.new_output_dir("../x")
            raise AssertionError("不认识的种类应该拒绝")
        except ValueError:
            pass
        for name, _, schema, _ in mediar_mcp.TOOLS:
            assert not {"out_dir", "out_path"} & set(schema.get("required", [])), f"{name} 的 out_dir / out_path 应该是可选的"
        k = mediar_mcp.Skills(os.path.join(logs, "ws_in.fcproj"), logs, None, fc=FakeFC())
        seen = {}

        def fake_cover(**kw):
            seen["cover"] = kw["out_dir"]
            return {"ok": True}

        def fake_video(spec, out_dir, concurrency=3):
            seen["video"] = out_dir
            return {"ok": True}

        def fake_voice(**kw):
            seen["voice"] = kw["out_path"]
            return {"ok": True}

        saved = (mediar_mcp.studio_render_cover_pack, mediar_mcp.studio_create_video, mediar_mcp.studio_synthesize_voice)
        mediar_mcp.studio_render_cover_pack, mediar_mcp.studio_create_video, mediar_mcp.studio_synthesize_voice = fake_cover, fake_video, fake_voice
        try:
            r = k.call_tool("create_cover", {"theme_lines": ["英伟达", "回来了"], "return_image": False})
            assert Path(r["out_dir"]) == seen["cover"] and seen["cover"].parent == Path(ws).resolve() / "covers" and seen["cover"].is_dir(), (r, seen)
            mine = os.path.join(logs, "my_cover")
            r = k.call_tool("create_cover", {"theme_lines": ["英伟达"], "out_dir": mine, "return_image": False})
            assert seen["cover"] == Path(mine).resolve() and r["out_dir"] == str(Path(mine).resolve()), "给了 out_dir 就用它"
            r = k.call_tool("create_video", {"spec": {"title": "九子夺嫡", "scenes": []}, "return_image": False})
            assert seen["video"].parent.name == "videos" and seen["video"].name.endswith("-九子夺嫡") and r["out_dir"] == str(seen["video"]), r
            r = k.call_tool("synthesize_voice", {"text": "你好"})
            assert seen["voice"].suffix == ".wav" and seen["voice"].parent.parent == Path(ws).resolve() / "audio" and r["out_path"] == str(seen["voice"]), r
        finally:
            mediar_mcp.studio_render_cover_pack, mediar_mcp.studio_create_video, mediar_mcp.studio_synthesize_voice = saved
        try:
            k.call_tool("create_cover", {})
            raise AssertionError("缺 theme_lines 应该拒绝")
        except mediar_mcp.SkillError as e:
            assert "缺少参数 theme_lines：封面主标题" in str(e), e
        assert "workspace" in k.mediar_status() and k.mediar_status()["workspace"] == str(Path(ws).resolve())
        # MCP 一层：报的是人话，不是 KeyError: 'out_dir'
        reqs = [{"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "create_cover", "arguments": {}}},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "rerender_scene", "arguments": {"project_dir": "/x"}}}]
        out = io.StringIO()
        real = sys.stdout
        sys.stdout = out
        try:
            mediar_mcp.serve(k, io.StringIO("\n".join(json.dumps(x) for x in reqs) + "\n"))
        finally:
            sys.stdout = real
        texts = [json.loads(x)["result"]["content"][0]["text"] for x in out.getvalue().splitlines()]
        assert "缺少参数 theme_lines" in texts[0] and "KeyError" not in texts[0], texts
        assert "缺少参数 scene_id：" in texts[1] and "updates：" in texts[1], texts
    finally:
        if old_env is None:
            os.environ.pop("MEDIAR_WORKSPACE", None)
        else:
            os.environ["MEDIAR_WORKSPACE"] = old_env


def bridge_tests(logs):
    """桌面版（bridge）：人和 agent 同时在改同一个工程"""
    b = mediar_mcp.Skills(None, logs, bridge="127.0.0.1:1", fc=FakeFC())
    m = [x for x in b.find("这个叫老黄的男人")["matches"] if x["role"] == "字幕"][0]
    r = b.set_text(m["id"], "这个叫黄仁勋的男人", m["layer"])
    assert r["ok"] and b.fc.saved == [], ("桌面版不替人存盘", b.fc.saved)
    assert b.fc.copies, "质检读关键帧用副本"
    # 人在 FilmCraft 里改了另一条字幕：之前的技能不能再按技能撤销，而且什么都不能撤
    other = [x for x in b.find("是一场牌局")["matches"] if x["role"] == "字幕"][0]
    b.fc.run("graphics.setText", clip=other["clip"], layer=other["layer"], text="是一场赌局")
    try:
        b.undo()
        raise AssertionError("人改过以后不该按技能撤销")
    except mediar_mcp.SkillError as e:
        assert "有人改过" in str(e) and "什么都没撤" in str(e), e
    assert b.find("是一场赌局")["matches"] and b.find("这个叫黄仁勋的男人")["matches"], "人的改动和之前的技能都还在"
    # 之后的新技能照常能撤
    r = b.emphasize(other["id"], "赌局", other["layer"])
    assert r["ok"] and "note" not in r, r
    assert b.undo()["undone"].startswith("标重点")
    # editor_context：选中、播放头、此刻画面上的元素
    b.fc.state.update(selection=[other["clip"]], playheads={"1": 600 * TPF}, graphic_layers=[0])
    ctx = b.editor_context(return_image=True)
    assert ctx["playhead_s"] == 20.0 and [x["id"] for x in ctx["selected"]] == [other["id"]], ctx
    assert other["id"] in [x["id"] for x in ctx["at_playhead"]] and os.path.isfile(ctx["_image"]), ctx
    b.fc.state["playheads"] = {}   # 刚打开、没动过播放头
    ctx = b.editor_context()
    assert ctx["playhead_s"] == 0.0 and ctx["default_font"] == "Inter" and "set_default_font" in ctx["font_hint"], ctx
    # 默认字体：创作者同意后改成 Noto Sans CJK SC，缺字体时的替换字体一起改；改完 editor_context 不再提示
    r = b.set_default_font()
    assert r["ok"] and r["before"] == {"graphics.defaultFont": "Inter", "graphics.missingFontReplacement": "Inter"} and \
        b.fc.prefs == {"graphics.defaultFont": mediar_mcp.CJK_FONT, "graphics.missingFontReplacement": mediar_mcp.CJK_FONT}, r
    assert "font_hint" not in b.editor_context()
    # 桌面版里开着的工程有没存的改动：不打开别的工程
    b.fc.dirty, b.fc.opened = True, ["/tmp/人的工程.fcproj"]
    try:
        b.open_project("/tmp/另一个.fcproj")
        raise AssertionError("有没存的改动时不该打开别的工程")
    except mediar_mcp.SkillError as e:
        assert "没存的改动" in str(e), e
    b.save()
    assert b.fc.saved == ["<桌面版当前路径>"], b.fc.saved


def caption_font_tests(logs):
    """FilmCraft 自己建的字幕轨（C 轨）样式出厂是 Inter：质检报；set_style role=字幕轨 改它，role=全部 连图层一起改"""
    fc = FakeFC()
    t = fc.run("captions.newTrack", format="Subtitle", name="自动字幕", language="zh")["track"]
    fc.run("captions.add", track=t, text="这个叫老黄的男人", time=0, durationSeconds=1.5)
    k = mediar_mcp.Skills("/tmp/in.fcproj", logs, os.path.join(logs, "_capfont.fcproj"), fc=fc)
    cap = lambda: [w for w in k.check()["warn"] if "字幕轨" in w and "没有中文字形" in w]  # noqa: E731
    assert len(cap()) == 1 and "自动字幕" in cap()[0] and "C1" in cap()[0], cap()
    r = k.set_style(role="字幕轨", font=mediar_mcp.CJK_FONT)
    assert r["ok"] and r["caption_tracks_changed"] == ["C1"] and r["layers_changed"] == 0 and fc.cap_styles[t]["font"] == mediar_mcp.CJK_FONT, r
    assert fc.cap_styles[t]["fontStyle"] == "Regular" and "常规体" in r["caption_note"], r   # 只有常规体：不走合成粗体
    assert r["before"] == {"font": ["Inter"]} and not cap(), (r, cap())
    k.undo()
    r = k.set_style(role="全部", font=mediar_mcp.CJK_FONT, cjk_only=True)   # 一步：图层 5 层 + 字幕轨
    assert r["layers_changed"] == 4 and r["caption_tracks_changed"] == ["C1"], r
    assert not [w for w in k.check()["warn"] if "没有中文字形" in w], k.check()["warn"]


def suggest_tests(logs):
    """suggest_edits：念到的数字没上屏 → 数字卡；「不是 A，是 B」→ 划掉卡；超过 4 秒没有新东西 → 金句条。只看不改；apply 能直接调"""
    fc = FakeFC()
    fc._clip(6, 560, 586, [("不是一个人的去留", None)])   # 和后面的「是一场牌局」（588–622）接成「不是 A，是 B」
    fc._clip(3, 540, 660, [("一场牌局", None)])           # 那时候的舞台组件
    fc._clip(6, 330, 400, [("股价涨了31%", None)])        # 念到 31%，画面上没有
    k = mediar_mcp.Skills("/tmp/in.fcproj", logs, os.path.join(logs, "_suggest.fcproj"), fc=fc)
    n0, rev0 = len(fc.undo_s), fc.rev
    r = k.suggest()
    assert len(fc.undo_s) == n0 and fc.rev == rev0, "只看不改"
    by = {}
    for s in r["suggestions"]:
        by.setdefault(s["kind"], []).append(s)
    st = by["strike_card"][0]
    assert (st["old"], st["new"]) == ("一个人的去留", "一场牌局") and st["apply"]["tool"] == "strike_card" and "已经在" in st["note"], st
    nc = [s for s in by["number_card"] if s["said"] == "31%"][0]
    assert nc["apply"]["args"]["value"] == "31%" and nc["apply"]["args"]["kicker"] is None and nc["needs"] and nc["caution"], nc
    assert r["numbers_on_screen"]["said"] >= 2 and r["numbers_on_screen"]["shown"] >= 1, r["numbers_on_screen"]
    q = by["quote_bar"][0]
    assert q["apply"]["tool"] == "add_quote_bar" and q["window_s"][1] - q["window_s"][0] > 4 and q["candidates"], q
    res = k.call_tool("add_quote_bar", q["apply"]["args"])   # 照 apply 调（经 call_tool，和 agent 一样）
    assert res["ok"] and res.get("element"), res
    r2 = k.suggest(kinds=["strike_card"])
    assert {s["kind"] for s in r2["suggestions"]} == {"strike_card"} and "numbers_on_screen" not in r2, r2
    r3 = k.suggest(start_s=12, kinds=["number_card"])   # 「股价涨了31%」11 秒开始：不在这一段
    assert not any(s.get("said") == "31%" for s in r3["suggestions"]), r3
    try:
        k.suggest(kinds=["bgm"])
        raise AssertionError("不认识的 kinds 要拒绝")
    except mediar_mcp.SkillError as e:
        assert "kinds" in str(e), e


def rehook_tests(logs):
    """suggest_edits 的 rehook（96 条真片研究）：60 秒以上的片子口播很长一段没有转折 → 提一条，只建议、不给 apply；
    转折够密不提；60 秒以下（原来的样例工程）不提"""
    k0 = mediar_mcp.Skills("/tmp/in.fcproj", logs, os.path.join(logs, "_rehook0.fcproj"), fc=FakeFC())
    assert not k0.suggest(kinds=["rehook"])["suggestions"], "60 秒以下不提"
    fc = FakeFC()
    for i, f in enumerate(range(450, 2400, 150)):          # 15–80 秒每 5 秒一句平铺直叙
        fc._clip(6, f, f + 140, [(f"这个行业今年增长了一些{i}", None)])
    fc._clip(6, 2400, 2540, [("但问题来了钱去哪了", None)])   # 80 秒才第一次转折
    fc._clip(6, 2550, 2700, [("我们下期见", None)])           # 片长 90 秒
    k = mediar_mcp.Skills("/tmp/in.fcproj", logs, os.path.join(logs, "_rehook.fcproj"), fc=fc)
    sg = k.suggest(kinds=["rehook"])["suggestions"]
    assert len(sg) == 1 and sg[0]["kind"] == "rehook" and sg[0]["apply"] is None, sg
    assert sg[0]["window_s"][0] == 15.0 and sg[0]["window_s"][1] - sg[0]["window_s"][0] > 40 and "口播" in sg[0]["note"], sg[0]
    assert 35 <= sg[0]["at_s"] <= 50 and sg[0]["near"], sg[0]   # 建议在 15 + 约 28 秒附近
    fc2 = FakeFC()
    for i, f in enumerate(range(450, 2700, 150)):
        fc2._clip(6, f, f + 140, [("更离谱的是成本翻倍" if i % 5 == 0 else f"这个行业今年增长了一些{i}", None)])   # 每 25 秒一次转折
    k2 = mediar_mcp.Skills("/tmp/in.fcproj", logs, os.path.join(logs, "_rehook2.fcproj"), fc=fc2)
    assert not k2.suggest(kinds=["rehook"])["suggestions"], k2.suggest(kinds=["rehook"])


def round5_tests(logs):
    """第五轮子 agent：节奏按时段分条（修掉一段，别的段还是原来就有的）；金句条候选不要报身份；删舞台卡报出配套的底板和来源行，
    质检报空底板，linked=true 一起删"""
    fc = FakeFC()
    fc._clip(3, 540, 660, [("一场牌局", None)])        # 舞台卡
    fc._clip(2, 540, 660, None)                        # 配它的压暗底板（同起同止）
    fc._clip(5, 540, 660, [("悟空整理", None)])        # 配它的来源行
    fc._clip(6, 1440, 1500, [("我是悟空", None)])      # 报身份
    fc._clip(6, 560, 586, [("不是一个人的去留", None)])   # 和「是一场牌局」接成「不是 A，是 B」（新加卡的用例）
    k = mediar_mcp.Skills("/tmp/in.fcproj", logs, os.path.join(logs, "_round5.fcproj"), fc=fc)
    slow = [w for w in k.check()["warn"] if "画面太久" in w]
    assert len(slow) >= 2, slow
    q = [s for s in k.suggest(kinds=["quote_bar"])["suggestions"]]
    assert q and not any("我是悟空" in c for s in q for c in s["candidates"]) and all("pick_hint" in s for s in q), q
    r = k.call_tool("add_quote_bar", q[0]["apply"]["args"])
    assert not [m for m in r["qa"].get("this_step", []) if "画面太久" in m], r["qa"]   # 别的静止时段不算这一步新出的
    k.undo()
    stage = [e for e in k.elements() if e["role"] == "舞台组件" and e["start_f"] == 540][0]
    r = k.delete_element(stage["id"])
    assert sorted(x.split()[1] for x in r["linked_left"]) == ["来源角标", "面板压暗"] and "linked=true" in r["linked_note"], r
    assert any("空底板" in w for w in k.check()["warn"]), k.check()["warn"]
    k.undo()
    r = k.delete_element(stage["id"], linked=True)
    assert r["ok"] and len(r["linked_deleted"]) == 2 and not any("空底板" in w for w in k.check()["warn"]), r
    k.undo()
    assert len([e for e in k.elements() if e["start_f"] == 540 and e["end_f"] == 660]) == 3, "撤销一步，三条都回来"

    # 舞台空着的地方新加一张卡（第五轮：删了卡以后现有技能补不上）。fc 里另起一份：上面那张卡和配套的底板、来源行先删掉
    k.delete_element(stage["id"], linked=True)
    st = [s for s in k.suggest(kinds=["strike_card"])["suggestions"] if s["old"] == "一个人的去留"][0]
    assert st["apply"] and "element" not in st["apply"]["args"] and st["adds"]["time"][1] - st["adds"]["time"][0] >= 2.5 and "caution" not in st, st
    r = k.call_tool("strike_card", st["apply"]["args"])
    assert r["ok"] and r["added"] and r["replaced"] is None and "来源" in r["note"], r
    new = [e for e in k.elements() if e["clip"] == r["new_clip"]][0]
    assert new["role"] == "舞台组件" and [new["start_s"], new["end_s"]] == r["time"], new
    busy = [e for e in k.elements() if e["role"] == "舞台组件" and e["start_f"] == 311][0]   # 10.37–17.0 秒那张
    try:
        k.number_card(None, "31%", "股价", start_s=12.0, end_s=15.0)
        raise AssertionError("舞台上已经有卡的时段新加要拒绝")
    except mediar_mcp.SkillError as e:
        assert f"element={busy['id']}" in str(e), e
    try:
        k.number_card(busy["id"], "31%", "股价", start_s=12.0, end_s=15.0)
        raise AssertionError("给了 element 又给时段，要说清楚是换还是加")
    except mediar_mcp.SkillError as e:
        assert "start_s" in str(e), e
    r = k.number_card(None, "31%", "股价", value_at_s=34.0, start_s=33.5, end_s=38.0)
    assert r["ok"] and r["added"] and r["time"] == [33.5, 38.0] and r["removed_texts"] == [], r


def list_card_tests(logs):
    """目录卡 / 名单宫格（第六轮子 agent 找出来缺的卡）：每项的时间按口播认（原样念到的按词、只念到一部分的按那句字幕开头），
    认不出的按顺序排；素片上垫半透明卡底；放不下、挨太近、顺序反了都拒绝；整张换掉一张卡；撤销。
    假引擎不像真引擎那样把同一层连着的设置并成一步，宫格在它这里会超过 200 步：用补丁版那样的撤销分组"""
    fc = FakeFC(groups=True)
    for s, e, t in ((700, 760, "今天讲清楚三件事"), (760, 820, "第一手里有什么牌"), (820, 880, "第二四个回合"), (880, 940, "最后谁赢谁输")):
        fc._clip(6, s, e, [(t, None)])
    k = mediar_mcp.Skills("/tmp/in.fcproj", logs, os.path.join(logs, "_list.fcproj"), fc=fc)
    items = ["手里的牌", "四个回合", "谁赢谁输"]
    d = k.list_card(items, title="三件事", start_s=700 / 30, end_s=1000 / 30, dry_run=True)
    ts = [x["at_s"] for x in d["items"]]
    assert d["layout"] == "agenda" and d["highlight"] and d["card_base"] and ts == sorted(ts), d
    assert d["items"][0]["at_s"] == round(760 / 30, 3) and d["items"][0]["at_from"].startswith("字幕「第一手里有什么牌」开头"), d["items"][0]
    # 目录卡一个口径：原样念到的也在那句开头亮（第七轮复测：认得出的在词上、认不出的在句首，节奏不齐）
    assert d["items"][1]["at_s"] == round(820 / 30, 3) and d["items"][1]["at_from"].startswith("字幕「第二四个回合」开头"), d["items"][1]
    n0 = len(fc.undo_s)
    r = k.list_card(items, title="三件事", start_s=700 / 30, end_s=1000 / 30)
    assert r["ok"] and r["added"] and r["replaced"] is None and "来源" in r["note"], r
    names = {L["name"]: L for L in fc._find(r["new_clip"])["layers"]}
    assert {"列表卡底", "标题 三件事", "第1项", "第3项 橙框", "第2项 编号"} <= set(names) and len(names) == 3 + 3 * 4, sorted(names)   # 每项 4 层
    assert names["第1项"].get("font") == mediar_mcp.CJK_FONT and names["标题 三件事"].get("font") == mediar_mcp.CJK_FONT, names["第1项"]
    assert next(e for e in k.elements() if e["clip"] == r["new_clip"])["role"] == "舞台组件"
    # 金句条和同屏的卡说同一句（第 0 步 D：真模型照创作者的话把金句条改成「谁赢谁输」，和目录卡第 3 项一样）
    q = k.add_quote_bar("谁赢谁输，看完就知道", 30.0, 2.0)
    assert any("金句条和卡上的字重复" in w and "「谁赢谁输」" in w for w in q["qa"]["warn"]), q["qa"]
    k.undo()
    q = k.add_quote_bar("一个人的去留是一场牌局", 30.0, 2.0)
    assert not any("金句条和卡上的字重复" in w for w in q["qa"]["warn"]), q["qa"]
    k.undo()
    k.undo()
    assert len(fc.undo_s) == n0 and not any(e["start_f"] == 700 and e["role"] == "舞台组件" for e in k.elements())
    # 主动建议：「今天讲清楚三件事」+ 后面三句 → 目录卡，每项时间是那句开头，短标题要 agent 补；做完以后不再建议
    sg = k.suggest(kinds=["list_card"])["suggestions"]
    assert len(sg) == 1 and sg[0]["title"] == "三件事" and sg[0]["needs"] and len(sg[0]["item_sentences"]) == 3, sg
    args = sg[0]["apply"]["args"]
    assert [x["at_s"] for x in args["items"]] == [round(f / 30, 3) for f in (760, 820, 880)] and args["start_s"] < 700 / 30, args
    for it, t in zip(args["items"], items):
        it["text"] = t
    r = k.call_tool("list_card", args)
    assert r["ok"] and r["added"] and not k.suggest(kinds=["list_card"])["suggestions"], r
    k.undo()
    bad = [(dict(items=["甲", "乙"] * 6), "放 2–10 项"), (dict(items=list("甲乙丙丁戊"), layout="agenda"), "layout=grid"),
           (dict(items=[{"text": "甲方", "at_s": 24.0}, {"text": "乙方", "at_s": 24.2}]), "至少隔 0.5 秒"),
           (dict(items=[{"text": "甲方", "at_s": 26.0}, {"text": "乙方", "at_s": 25.0}]), "还早"),
           (dict(items=["这是一个特别特别长的名字"] + ["乙方"] * 9), "放不下"),
           (dict(items=[{"text": "甲方", "at_s": 33.0}, "乙方"]), "开始淡出前")]
    for kw, msg in bad:
        try:
            k.list_card(start_s=700 / 30, end_s=1000 / 30, **kw)
            raise AssertionError(f"该拒绝：{kw}")
        except mediar_mcp.SkillError as e:
            assert msg in str(e), (kw, e)
    # 口播里一项都对不上：依次出来、不亮，不建橙框
    r = k.list_card(["甲方", "乙方"], start_s=700 / 30, end_s=1000 / 30)
    assert r["ok"] and not r["highlight"] and "timing_note" in r and not [L for L in fc._find(r["new_clip"])["layers"] if "橙框" in L["name"]], r
    k.undo()
    # 宫格：6 项两行，每格一个橙框、一个橙底；整张换掉「复职当天」那张卡（时间不变）
    stage = next(e for e in k.elements() if e["role"] == "舞台组件")
    six = ["黄仁勋", "董事会", "华尔街", "白宫", "产业链", "空头"]
    r = k.list_card([{"text": t, "at_s": 11.0 + i} for i, t in enumerate(six)], title="一场牌局", element=stage["id"])
    lay = fc._find(r["new_clip"])["layers"]
    assert r["ok"] and r["layout"] == "grid" and r["replaced"] == stage["id"] and "复职当天" in r["removed_texts"], r
    assert sum("橙框" in L["name"] for L in lay) == 6 and sum("橙底" in L["name"] for L in lay) == 6 and not [L for L in lay if "编号亮" in L["name"]], \
        [L["name"] for L in lay]
    assert [x["at_from"] for x in r["items"]] == ["给的"] * 6 and r["time"] == [stage["start_s"], stage["end_s"]], r
    # 来源行：新加的卡没有，新建一条（同起同止、在来源行位置、素片上加阴影）；再调一次只改字；配的不是舞台卡就拒绝
    card = r["element"]
    s = k.source_line(card, "悟空整理 ｜ 数据：英伟达公告")
    src = next(e for e in k.elements() if e["clip"] == s["clip"])
    assert s["ok"] and s["added"] and s["shadow"] and src["role"] == "来源角标" and (src["start_f"], src["end_f"]) == (stage["start_f"], stage["end_f"]), s
    assert not s["qa"]["this_step"], s["qa"]
    s2 = k.source_line(card, "悟空整理")
    assert s2["ok"] and not s2["added"] and s2["source_element"] == src["id"] and s2["after"] == "悟空整理", s2
    try:
        k.source_line(next(e for e in k.elements() if e["role"] == "字幕")["id"], "出处")
        raise AssertionError("字幕不配来源行")
    except mediar_mcp.SkillError as e:
        assert "舞台卡" in str(e), e
    k.undo()
    k.undo()
    k.undo()
    assert any(e["clip"] == stage["clip"] for e in k.elements()), "撤销后原来那张卡回来"
    assert not [e for e in k.elements() if e["role"] == "来源角标"], "来源行撤掉了"


def frames_tests(logs):
    """改片以后截改前 / 改后两帧给贾维斯界面里的 mediar 卡片看（决策记录 #63）：字幕截中间那一帧，路径在记录目录的 frames/ 下；
    关掉（库里默认）就不截"""
    fc = FakeFC()
    k = mediar_mcp.Skills("/tmp/in.fcproj", logs, os.path.join(logs, "_frames.fcproj"), fc=fc)
    e = next(x for x in k.elements() if x["role"] == "字幕")
    mid = round((e["start_f"] + e["end_f"]) // 2 / 30, 3)   # 字幕截中间那一帧
    r = k.set_text(e["id"], "这个叫黄仁勋的男人")
    assert "frame_after" not in r and "frame_before" not in r, r
    k.undo()
    k.frames = True
    r = k.set_text(e["id"], "这个叫黄仁勋的男人")
    for key in ("frame_before", "frame_after"):
        fr = r[key]
        assert fr["seconds"] == mid and os.path.isfile(fr["path"]) and "/frames/" in fr["path"].replace("\\", "/"), (key, fr)
    assert r["frame_before"]["path"] != r["frame_after"]["path"], r
    k.undo()
    bridge_frames_tests(logs)


class FakeHeadless:
    """frame_engine 的替身：记下渲的是哪个副本、那时副本在不在"""

    def __init__(self, seen, fail=False):
        self.seen, self.fail = seen, fail

    def __call__(self, proj):
        self.proj = proj
        return self

    def frame(self, seconds, path):
        self.seen.append((self.proj, os.path.isfile(self.proj), seconds))
        if self.fail:
            raise mediar_mcp.FilmCraftError("render_frame → 起不来")
        FakeFC.frame(None, seconds, path)

    def close(self):
        pass


def bridge_frames_tests(logs):
    """桌面版的卡片画面从 file.saveCopy 副本无头渲，不用桌面版截图（Mac 实测：窗口不在前台时 render_frame 10 秒超时，
    每改一步多等 21 秒；决策记录 #67）。无头渲不了才退回桌面版；桌面版报过「没出帧」就不再等它"""
    class Desktop(FakeFC):
        shots = 0

        def frame(self, seconds, path):
            Desktop.shots += 1
            raise mediar_mcp.FilmCraftError("render_frame {} → app: no frame was presented before the screenshot timeout")

    fc = Desktop()
    b = mediar_mcp.Skills(None, logs, bridge="127.0.0.1:1", fc=fc)
    b.frames, seen = True, []
    b.frame_engine = FakeHeadless(seen)
    m = [x for x in b.find("这个叫老黄的男人")["matches"] if x["role"] == "字幕"][0]
    n0 = len(fc.copies)
    r = b.set_text(m["id"], "这个叫黄仁勋的男人", m["layer"])
    assert os.path.isfile(r["frame_before"]["path"]) and os.path.isfile(r["frame_after"]["path"]), r
    assert Desktop.shots == 0 and len(seen) == 2 and all(ok for _, ok, _ in seen), (Desktop.shots, seen)
    assert {p for p, _, _ in seen} <= set(fc.copies[n0:]) and not any(os.path.exists(p) for p, _, _ in seen), "副本渲完就删"
    assert fc.saved == [], "桌面版不替人存盘"
    p = b.preview(1.0)
    assert os.path.isfile(p["path"]) and Desktop.shots == 0, p
    # 无头起不来：退回桌面版截图；桌面版没出帧 → 记下，之后不再等它（只试一次）
    b.frame_engine = FakeHeadless(seen, fail=True)
    r = b.set_text(m["id"], "这个叫老黄的男人", m["layer"])
    assert r["ok"] and "error" in r["frame_before"] and "error" in r["frame_after"], r
    assert Desktop.shots == 1 and b._desktop_no_frames, Desktop.shots
    assert "没出帧" in r["frame_after"]["error"], r["frame_after"]


def footage_text_tests(logs):
    """实拍上的眉标和新闻条：放在 V5、和这段实拍同起同止；下面没有压暗就在 V3 垫上下压暗（不算卡片底板，之后新加的卡照样半透明）；
    同一段已经有字、字太多、加在字幕上都拒绝；撤销一步全回去"""
    fc = FakeFC(groups=True)
    k = mediar_mcp.Skills("/tmp/in.fcproj", logs, os.path.join(logs, "_foot.fcproj"), fc=fc)
    bg = next(e for e in k.elements() if e["role"] == "背景镜头")
    news = {"label": "11月23日", "title": "董事会全票通过复职", "source": "来源：英伟达公告"}
    r = k.footage_text(bg["id"], eyebrow="英伟达总部 · 11月23日", news=news, start_s=20.0, end_s=25.0)
    assert r["ok"] and r["shade"] and r["time"] == [20.0, 25.0] and r["news_from_s"] == round((600 + 8) / 30, 3) and not r["qa"]["fail"], r
    names = {L["name"] for L in fc._find(r["clip"])["layers"]}
    assert {"眉标 英伟达总部 · 11月23日", "新闻条标签", "新闻条标题", "新闻条出处"} <= names, names
    shade = [e for e in k.elements() if e["role"] == "面板压暗"]
    assert len(shade) == 1 and k._is_cutshade(shade[0]) and k._card_alpha(600, 750) < 100, shade
    bad = [(dict(eyebrow="一二三四五六七八九十一二三四五六七"), "最多 16 字"), (dict(news={"title": "一二三四五六七八九十一二三四五六七"}), "≤16 字"),
           (dict(eyebrow="又一条", start_s=22.0, end_s=24.0), "已经有字")]
    for kw, msg in bad:
        try:
            k.footage_text(bg["id"], **({"start_s": 30.0, "end_s": 33.0} | kw))
            raise AssertionError(f"该拒绝：{kw}")
        except mediar_mcp.SkillError as e:
            assert msg in str(e), (kw, e)
    try:
        k.footage_text(next(e for e in k.elements() if e["role"] == "字幕")["id"], eyebrow="眉标")
        raise AssertionError("字幕上不加眉标")
    except mediar_mcp.SkillError as e:
        assert "实拍" in str(e), e
    k.undo()
    assert not [e for e in k.elements() if e["role"] in ("插入镜头字卡", "面板压暗")], "撤销一步，字和压暗都没了"


def open_project_dir_test(logs):
    """第 0 步 D 实测：模型把工作区目录当工程打开。拒绝，并说工程已经开着、直接 timeline_overview"""
    k = mediar_mcp.Skills("/tmp/in.fcproj", logs, os.path.join(logs, "_open.fcproj"), fc=FakeFC())
    try:
        k.open_project(logs)
        raise AssertionError("目录不是工程")
    except mediar_mcp.SkillError as e:
        assert "timeline_overview" in str(e) and "in.fcproj" in str(e), e


def round7_tests(logs):
    """第七轮子 agent：往同一段实拍补眉标；占位字报出来；「坐着……还有……」一项项念的列举建议成名单宫格；
    目录卡建议延到这组话说完（报身份那句之前）；dry_run 在有撤销分组的引擎上不报步数"""
    fc = FakeFC(groups=True)
    for s0, e0, t in ((700, 760, "今天讲清楚三件事"), (760, 820, "第一手里有什么牌"), (820, 880, "第二四个回合"), (880, 940, "最后谁赢谁输"),
                      (940, 1000, "你买的基金坐在哪边"), (1000, 1020, "我是悟空"),
                      (1100, 1140, "牌桌上坐着董事会"), (1140, 1160, "华尔街"), (1160, 1180, "白宫"), (1180, 1220, "整条AI产业链"),
                      (1220, 1280, "还有专门赌它下跌的空头"), (1280, 1320, "就在11月17号")):
        fc._clip(6, s0, e0, [(t, None)])
    k = mediar_mcp.Skills("/tmp/in.fcproj", logs, os.path.join(logs, "_r7.fcproj"), fc=fc)
    bg = next(e for e in k.elements() if e["role"] == "背景镜头")
    r = k.footage_text(bg["id"], news={"label": "11月23日", "title": "董事会全票通过复职", "source": "来源：英伟达公告"}, start_s=2.0, end_s=6.0)
    d = k.footage_text(bg["id"], eyebrow="英伟达总部 · 11月23日", start_s=2.0, end_s=6.0, dry_run=True)
    assert d["into"] == r["element"] and d["adds"] == ["眉标"] and not d["shade"] and "engine_steps_estimate" not in d, d
    r2 = k.footage_text(bg["id"], eyebrow="英伟达总部 · 11月23日", start_s=2.0, end_s=6.0)
    assert r2["ok"] and r2["added_to"] == r["element"] and r2["clip"] == r["clip"], r2
    assert any(L["name"].startswith("眉标 ") for L in fc._find(r["clip"])["layers"]), "补进了同一个片段"
    try:
        k.footage_text(bg["id"], eyebrow="又一条", start_s=2.0, end_s=6.0)
        raise AssertionError("已经有眉标了")
    except mediar_mcp.SkillError as e:
        assert "已经有眉标" in str(e), e
    k.undo()
    k.undo()
    k.footage_text(bg["id"], eyebrow="地点待确认 · 时间待确认", start_s=2.0, end_s=6.0)
    assert any("占位字" in w for w in k.check()["warn"]), k.check()["warn"]
    k.undo()
    sg = {s["title"]: s for s in k.suggest(kinds=["list_card"])["suggestions"]}
    ag = sg["三件事"]
    assert ag["apply"]["args"]["end_s"] == round(1000 / 30, 3), ag["apply"]["args"]   # 「你买的基金坐在哪边」也算，停在「我是悟空」前
    en = sg[None]
    items = en["apply"]["args"]["items"]
    assert [x["text"] for x in items] == ["董事会", "华尔街", "白宫", None, None] and en["preview"]["layout"] == "grid", en
    assert items[1]["at_s"] == round(1140 / 30, 3) and 1100 / 30 < items[0]["at_s"] < 1140 / 30 and "title" in en["needs"][-1], items
    # undo_skill：撤掉一张卡，给它加的来源行跳过（依赖它）、别的照常重做（第七轮复测：撤销后片段号被重新分配，
    # 来源行按旧号打到了别的元素上）
    c1 = k.call_tool("list_card", {"items": ["甲方", "乙方", "丙方"], "title": "三方", "start_s": 40.0, "end_s": 45.0})
    c2 = k.call_tool("number_card", {"value": "31%", "kicker": "股价", "value_at_s": 47.0, "start_s": 46.0, "end_s": 50.0})
    k.call_tool("source_line", {"element": f"clip:{c1['new_clip']}", "text": "悟空整理"})
    k.call_tool("source_line", {"element": f"clip:{c2['new_clip']}", "text": "数据：英伟达"})
    ns = [x["n"] for x in k.history()["skills"]]
    u = k.undo_skill(ns[0])
    assert u["done"] and len(u["replayed"]) == 2 and len(u["failed"]) == 1 and u["failed"][0]["skipped"] and "三方" in u["failed"][0]["error"], u
    srcs = [e for e in k.elements() if e["role"] == "来源角标"]
    assert [k._label(e) for e in srcs] == ["数据：英伟达"] and [x["n"] for x in k.history()["skills"]] == [ns[1], ns[3]], (srcs, k.history()["skills"])


def default_font_headless(logs):
    """无头模式没有人在 FilmCraft 里打字：改默认字体没用，要拒绝；editor_context 也不报默认字体"""
    k = mediar_mcp.Skills("/tmp/in.fcproj", logs, os.path.join(logs, "_prefs.fcproj"), fc=FakeFC())
    try:
        k.set_default_font()
        raise AssertionError("无头模式不该改 FilmCraft 的偏好")
    except mediar_mcp.SkillError as e:
        assert "桌面版" in str(e) and k.fc.prefs == {}, e
    assert "default_font" not in k.editor_context()


def history_limit_tests(logs):
    """引擎历史满 200 步：长度不再变，计步要按名单对齐 / 修订号；最早的技能被挤出去以后不能再撤"""
    h = mediar_mcp.Skills("/tmp/in.fcproj", logs, os.path.join(logs, "_limit.fcproj"), fc=FakeFC())
    card = [x for x in h.find("9500亿")["matches"] if x["role"] == "舞台组件"][0]
    labels = []
    for v in ("9600亿", "9700亿", "9800亿", "9900亿"):   # 每次 60 步，4 次 240 步 > 200
        r = h.set_number(card["id"], v)
        assert r["engine_history_steps"] == 60, (v, r["engine_history_steps"])
        labels.append(r["skill"])
    assert r.get("too_old_to_undo") == [labels[0]], r.get("too_old_to_undo")
    assert r["undo_room"]["oldest_undoable"].startswith("2. "), r.get("undo_room")   # 快满了：结果里报余量
    # 编号固定（第七轮：挤掉一个以后序号整体前移，按旧序号会撤错）：挤掉的还列着，标撤不回
    hs = h.history()["skills"]
    assert [x["n"] for x in hs] == [1, 2, 3, 4] and hs[0]["undoable"] is False and "undoable" not in hs[1], hs
    try:
        h.undo_skill(1)
        raise AssertionError("1 号已经被挤出引擎历史")
    except mediar_mcp.SkillError as e:
        assert "撤不回" in str(e), e
    # 再改一次之前先 dry_run：报这一下大约几步、会挤掉谁
    d = h.number_card(None, "31%", "股价", value_at_s=34.0, start_s=33.5, end_s=38.0, dry_run=True)
    assert d["engine_steps_estimate"] > 0 and "would_drop_undo" not in d, d   # 1 号挤剩的 20 步先挤，15 步挤不到 2 号
    d = h.list_card(list("甲乙丙丁戊己庚辛壬癸"), start_s=33.5, end_s=45.0, dry_run=True)
    assert d["engine_steps_estimate"] > 80 and d["would_drop_undo"] == [f"2. {labels[1]}", f"3. {labels[2]}"] and "撤销分组" in d["undo_note"], d
    for _ in range(3):
        h.undo()
    names = [L["name"] for e in h.elements(refresh=True) if e["clip"] == card["clip"] for L in e["layers"]]
    assert "数字 9600亿" in names, names   # 第一次改的撤不回了，后三次都撤回了
    try:
        h.undo()
        raise AssertionError("第一次改数字已经被挤出引擎历史，不该再撤")
    except mediar_mcp.SkillError as e:
        assert "没有可以撤销的技能" in str(e), e



def style_tests(logs):
    """改字不丢重点色：FilmCraft 改字会清掉字符样式，技能层按改动挪回去"""
    k = mediar_mcp.Skills("/tmp/in.fcproj", logs, os.path.join(logs, "_style.fcproj"), fc=FakeFC())
    m = [x for x in k.find("是一场牌局")["matches"] if x["role"] == "字幕"][0]
    k.emphasize(m["id"], "牌局", m["layer"])
    styles = lambda: k.fc._layer(m["clip"], m["layer"])["styles"]  # noqa: E731
    r = k.set_text(m["id"], "赌局游戏", m["layer"], replace="牌局")   # 换掉的正是标了橙色的词：新词接着标橙
    assert r["after"] == "是一场赌局游戏" and r.get("styles_kept") == [{"range": [3, 7], "text": "赌局游戏"}], r
    assert [(x["start"], x["end"]) for x in styles()] == [(3, 7)] and styles()[0]["fill"], styles()
    r = k.set_text(m["id"], "赌局游戏开始了", m["layer"])           # 整句替换：标了样式的词还在，就在新位置标上
    assert r.get("styles_kept") == [{"range": [0, 4], "text": "赌局游戏"}] and "styles_dropped" not in r, r
    r = k.set_text(m["id"], "什么都没有", m["layer"])                # 词没了：报回去，让 agent 决定要不要重新标
    assert r.get("styles_dropped") == ["赌局游戏"] and not styles(), r
    k.undo()
    assert [(x["start"], x["end"]) for x in styles()] == [(0, 4)], "撤销要把样式一起撤回来"


def group_tests(logs):
    """mediar 的 FilmCraft（补丁 0002）有撤销分组：一个技能在引擎历史里就是一步，标签是技能名；做到一半失败时整组取消"""
    k = mediar_mcp.Skills("/tmp/in.fcproj", logs, os.path.join(logs, "_group.fcproj"), fc=FakeFC(groups=True))
    card = [x for x in k.find("9500亿")["matches"] if x["role"] == "舞台组件"][0]
    r = k.set_number(card["id"], "9600亿")
    assert r["engine_history_steps"] == 1 and k.fc.undo_s[-1][0].startswith("mediar：改数字"), (r["engine_history_steps"], k.fc.undo_s[-1][0])
    k.undo()
    assert k.fc.kfs[(card["clip"], 1)][-1]["value"]["Text"] == "9430亿" and k.fc.undo_s == [], "一步撤回整个技能"
    # 做到一半引擎报错：整组取消，工程、撤销和重做历史都和原来一样
    sub = [x for x in k.find("是一场牌局")["matches"] if x["role"] == "字幕"][0]
    k.redo()
    undo0, redo0, tracks0 = [x[0] for x in k.fc.undo_s], [x[0] for x in k.fc.redo_s], copy.deepcopy(k.fc.tracks)
    real = k.fc.run

    def boom(cmd, **p):
        if cmd == "graphics.setCharStyle":
            raise mediar_mcp.FilmCraftError("模拟引擎出错")
        return real(cmd, **p)
    k.fc.run = boom
    try:
        k.set_text(sub["id"], "是一场赌局", replace="牌局")   # 改字成功、补样式时出错…… 这条字幕原来没样式，换个会补样式的
        k.emphasize(sub["id"], "赌局")
        raise AssertionError("引擎出错时技能应该报错")
    except mediar_mcp.SkillError as e:
        assert "撤回" in str(e) or "工程没变" in str(e), e
    finally:
        k.fc.run = real
    assert k.fc.group is None, "出错以后分组要收掉"
    assert [x[0] for x in k.fc.undo_s][:len(undo0)] == undo0, "原来的历史还在"
    # 人在 FilmCraft 里改了一步：之前的技能不再按技能撤（和没有分组时一样）
    b = mediar_mcp.Skills(None, logs, bridge="127.0.0.1:1", fc=FakeFC(groups=True))
    m = [x for x in b.find("这个叫老黄的男人")["matches"] if x["role"] == "字幕"][0]
    assert b.set_text(m["id"], "这个叫黄仁勋的男人", m["layer"])["engine_history_steps"] == 1
    b.fc.run("graphics.setText", clip=m["clip"], layer=m["layer"], text="人改的")
    try:
        b.undo()
        raise AssertionError("人改过以后不该按技能撤销")
    except mediar_mcp.SkillError as e:
        assert "有人改过" in str(e), e
    assert tracks0 is not None and redo0 is not None


def font_tests(logs):
    """中文字体（决策记录 #51）：默认 Inter 的中文层按角色并成一条 warn；set_style role=全部 + cjk_only 一步改好、纯数字和英文的层不动；
    撤销连字体一起撤；新建的中文层直接写 Noto Sans CJK SC，工程里中文已经统一用了别的中文字体就跟着用"""
    fc = FakeFC()
    num = fc.tracks[3][0]["clip"]
    latin = fc.run("graphics.newText", clip=num, text="+31.4%", size=40, position=[960, 700])["layer"]
    k = mediar_mcp.Skills("/tmp/in.fcproj", logs, os.path.join(logs, "_font.fcproj"), fc=fc)
    bad = lambda: [w for w in k.check()["warn"] if "没有中文字形" in w]  # noqa: E731
    w = bad()
    assert len(w) == 2 and any("字幕 3 个" in x for x in w) and any("舞台组件 1 个" in x for x in w), w
    lay = k.inspect_element("V7#1")["layers"][0]
    assert "BIZ UDPGothic" in lay.get("font_note", ""), lay
    r = k.set_style(role="全部", font=mediar_mcp.CJK_FONT, cjk_only=True)
    # 全是汉字的层（两条字幕、「复职当天」）整层写；混着数字的字幕只写汉字段；数字卡上滚动的「0000亿」不动、列出来
    assert r["ok"] and r["layers_changed"] == 4 and r["font_runs"] == ["V7#2"] and r["skipped_animated"] == ["V4#1"], r
    assert not bad() and "font_note" not in k.inspect_element("V7#1")["layers"][0], k.check()["warn"]
    assert fc._layer(num, latin).get("font") is None, "cjk_only：纯数字、英文的层不动"
    mixed = [e for e in k.elements() if e["id"] == "V7#2"][0]
    ml = fc._layer(mixed["clip"], 0)
    assert ml.get("font") is None and [(s["start"], s["end"]) for s in ml["styles"]] == [(0, 7), (11, 17)], ml   # 层还是 Inter，汉字段单独写
    assert "数字、英文、标点用 Inter" in k.inspect_element("V7#2")["layers"][0]["font_note"]
    assert "会滚动" in [L for L in k.inspect_element("V4#1")["layers"] if L.get("name") == "数字 9500亿"][0]["font_note"]
    k.set_text("V7#2", "9600亿美金", replace="9500亿美元")   # 改字会清掉字符样式：汉字段的字体要补回来
    assert not k._han_uncovered(fc._layer(mixed["clip"], 0)["text"], fc._layer(mixed["clip"], 0)["styles"], lambda f: f == mediar_mcp.CJK_FONT), \
        fc._layer(mixed["clip"], 0)
    k.emphasize("V7#2", "市值")
    k.emphasize("V7#2", "市值", clear=True)   # 取消重点也会清掉那一段的字体：补回来
    assert not k._han_uncovered(fc._layer(mixed["clip"], 0)["text"], fc._layer(mixed["clip"], 0)["styles"], lambda f: f == mediar_mcp.CJK_FONT)
    assert not any(s.get("fill") for s in fc._layer(mixed["clip"], 0)["styles"]), "重点色去掉了"
    for _ in range(3):
        k.undo()
    k.undo()
    assert len(bad()) == 2, "撤销要把字体一起撤回来"
    try:
        k.set_style(element="V4#1", layer=latin, font="Inter", cjk_only=True)
        raise AssertionError("cjk_only 只给了纯英文的层应该拒绝")
    except mediar_mcp.SkillError as e:
        assert "cjk_only" in str(e), e
    assert k._cjk_font() == mediar_mcp.CJK_FONT
    r = k.number_card("V4#1", "9600亿", "复职当天", note="+31.4%")
    lays = {L["text"]: L.get("font") for L in fc._find(r["new_clip"])["layers"] if L["kind"] == "text"}
    assert lays.get("复职当天") == mediar_mcp.CJK_FONT and lays.get("+31.4%") is None, lays
    assert not [w for w in r["qa"]["warn"] if "没有中文字形" in w], "新建的中文层不该新出字体问题"
    k.set_style(role="字幕", font="Microsoft YaHei")
    assert k._cjk_font() == "Microsoft YaHei", "工程里中文已经统一用了别的中文字体，新建的层跟着用"


def pure_tests():
    """不碰引擎的几块逻辑（改时间、批量换字、数字卡的值），真引擎上的效果在 test_skills_cli.py"""
    K = mediar_mcp.Skills
    # 批量换字：「老黄」（第 3–5 字）标了橙色，两处都换成「黄仁勋」，样式跟着挪
    old = "老黄说老黄"
    occ = K._occurrences(old, "老黄")
    assert occ == [0, 3]
    assert (K._map_pos(3, occ, 2, 3, False), K._map_pos(5, occ, 2, 3, True)) == (4, 7)       # 第二处「老黄」→ 新字里的 [4, 7)
    assert (K._map_pos(2, occ, 2, 3, False), K._map_pos(3, occ, 2, 3, True)) == (3, 4)       # 中间的「说」平移 1
    assert (K._map_pos(1, occ, 2, 3, False), K._map_pos(1, occ, 2, 3, True)) == (0, 3)       # 落在换掉那段里面：扩到盖住新字
    # 挪起点：议程卡标题的淡入（1104 → 1113）一头在入场窗口里，整段都要带走；后面念到才亮的格子不动
    kfs = [(3, "opacity", m, f) for m, f in ((0, 1100), (1, 1101), (4, 1104), (13, 1113), (57, 1157), (66, 1166))]
    sel = K._edge_keyframes(kfs, 1100, 1517, "in", 15)
    assert [k[3] for k in sel] == [1100, 1101, 1104, 1113], sel
    sel = K._edge_keyframes(kfs, 1100, 1517, "in", 60)     # 往后挪 2 秒：会被越过的 1157、1166 也得带上，免得先后颠倒
    assert [k[3] for k in sel] == [1100, 1101, 1104, 1113, 1157, 1166], sel
    sel = K._edge_keyframes([(5, "opacity", 0, 1500), (5, "opacity", 5, 1505), (5, "opacity", 9, 1300)], 1100, 1505, "out", -15)
    assert sorted(k[3] for k in sel) == [1500, 1505], sel
    # 数字卡的值：前缀、小数、单位
    assert K._parse_num("9600亿") == ("", 9600.0, 0, "亿") and K._parse_num("+31.4%") == ("+", 31.4, 1, "%")
    assert K._parse_num("$1.25万亿") == ("$", 1.25, 2, "万亿") and K._fmt(31.4 * 0.5, 1) == "15.7" and K._fmt(9599.6, 0) == "9600"
    try:
        K._parse_num("很多")
        raise AssertionError("没有数字的值应该拒绝")
    except mediar_mcp.SkillError:
        pass


if __name__ == "__main__":
    if "--workspace-only" in sys.argv:   # CI 的 Windows 作业只跑这一节：工作区的中文目录名在 Windows 上建得出来
        tmp = tempfile.mkdtemp(prefix="mediar_ws_")
        try:
            workspace_tests(tmp)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        print("工作区测试通过")
    else:
        main()
