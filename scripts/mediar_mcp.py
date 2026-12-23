"""mediar 技能层：站在 agent 和 FilmCraft 之间的 MCP 服务器（stdio）。

agent（Claude Code、Claude Desktop、Cursor 等任何 MCP 客户端）用「元素 + 意图」改片，技能层把它翻成
FilmCraft 引擎命令（经 filmcraft-cli mcp），并负责三件 FilmCraft 自己不做的事：
  1. 把时间线翻成人话：「V7#14 字幕『是一场牌局』19.60–20.73 秒」，agent 不用懂轨道、片段 id、图层号
  2. 校准过的动作：改数字卡的目标值（一次调用按原来的缓动重写全部滚动关键帧）、加金句条（引擎 S 的入场/出场节奏和配色）
  3. 按技能撤销/重做：一个技能可能产生几十条引擎历史，撤销时整条撤回

两种连法：
  无头：python -X utf8 -I scripts/mediar_mcp.py --project <工程.fcproj> [--save-to <另存为.fcproj>] [--log-dir <目录>]
        没有界面，每个技能做完就存到 --save-to（默认原地）。
  桌面版（bridge）：python -X utf8 -I scripts/mediar_mcp.py --launch auto [--project <工程>]
        第一次要用时把 FilmCraft 桌面版带起来（随机端口 + 随机令牌，令牌只在内存和子进程环境里），经
        filmcraft-cli mcp --bridge 改人正在看的工程，人在窗口里当场看到。不替人存盘（save 工具才存）；
        人在 FilmCraft 里改过以后，之前的技能不再按技能撤销（免得连人的改动一起撤），见 _sync。
        已经开着的桌面版（filmcraft --control 端口）用 --bridge 127.0.0.1:端口，令牌放环境变量 FILMCRAFT_CONTROL_TOKEN。
接到 Claude Code：claude mcp add mediar -- python -X utf8 -I scripts/mediar_mcp.py --project work/cp1/view_a.fcproj
接到贾维斯：integrations/urjarvis/（只有配置，见那里的 README）
轨道角色按 build_seg01.py 的 A 路布局（V1 背景 … V7 字幕）；别的工程照样能用，只是角色显示成 V1、V2。
"""
import argparse
import base64
import contextlib
import urllib.error
import json
import math
import os
import re
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time

sys.dont_write_bytecode = True
os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from studio.fc_defaults import (ACCENT, AGENDA_DIM, CARD_FILL, CARD_LINE, CUT_FADE_F, GRID_DIM, INK, LEAD_F, LIT_F, MUTED, OUT_F, RISE_F,  # noqa: E402
                                SETTLE_F, SOFT, SWEEP_S, TINT, lin_bright, lin_dark)
from studio import brain_client  # noqa: E402
from captions_zh import MAX_CHARS, build_cues  # noqa: E402
import fcmcp  # noqa: E402
from fcmcp import TICKS, FilmCraft, FilmCraftError  # noqa: E402
from pathlib import Path  # noqa: E402
from studio.audio.audio_mix import mix_studio_audio  # noqa: E402
from studio.auth import check_tool_entitlement as studio_check_entitlement, resolve_entitlement as studio_resolve_entitlement  # noqa: E402
from studio.auth import session as studio_session  # noqa: E402
from studio.auth import gate as studio_gate  # noqa: E402
from studio import runtime as studio_runtime  # noqa: E402
from studio import extensions as studio_ext  # noqa: E402
from studio import support as studio_support  # noqa: E402
from studio.cover import check_cover as studio_check_cover, render_cover_pack as studio_render_cover_pack  # noqa: E402
from studio.providers import cost as studio_cost  # noqa: E402
from studio.director import (  # noqa: E402
    coerce_spec_input as studio_coerce_spec,
    create_video as studio_create_video,
    render_preview_frames as studio_render_preview_frames,
    rerender_scene as studio_rerender_scene,
)
from studio.nl_compiler import plan_video_from_prompt as studio_plan_video  # noqa: E402
from studio.playbooks.loader import list_playbooks as studio_list_playbooks  # noqa: E402
from studio.brain_client import list_presets_96 as studio_list_presets_96  # noqa: E402
from studio.research.web_evidence import capture_web_evidence as studio_capture_web_evidence  # noqa: E402
from studio.providers import (  # noqa: E402
    generate_avatar as studio_generate_avatar,
    inspect_providers as studio_inspect_providers,
    save_user_provider_config as studio_save_provider_config,
    synthesize_voice as studio_synthesize_voice,
)
from studio.qa.aesthetic_review import check_script_text as studio_check_script, review_video as studio_review_video  # noqa: E402
from studio.qa.visual_audit import compact_contact_sheet_jpg  # noqa: E402
from studio.publish.pack import build_pack as studio_build_publish_pack  # noqa: E402
from studio.runtime import runtime_doctor as studio_runtime_doctor  # noqa: E402
from studio import workspace as studio_workspace  # noqa: E402
from studio import illustrations as studio_illustrations  # noqa: E402
from studio import interview as studio_interview  # noqa: E402
from studio import ledger as studio_ledger, topics as studio_topics  # noqa: E402
from studio.brain_client import diagnose_performance as studio_diagnose_performance, topic_card as studio_topic_card  # noqa: E402
from studio import components as studio_components, installer as studio_installer  # noqa: E402
from studio import mcp_clients as studio_mcp_clients, updater as studio_updater  # noqa: E402

HISTORY_LIMIT = 200   # 引擎撤销历史最多留 200 步（crates/engine/src/lib.rs，0.20.1），满了以后最早的步会被挤掉
FPS = 30
TPF = TICKS // FPS
ROLES = {1: "背景镜头", 2: "插入镜头", 3: "面板压暗", 4: "舞台组件", 5: "插入镜头字卡", 6: "来源角标", 7: "字幕"}
GRAPHIC_EFFECTS = {"graphic_text", "graphic_shape", "graphic"}
# 改片后的自动质检：
#   16:9 版式安全区：出分区超过 22 px、压到字幕带、两块重叠超过较小那块 6% 都算 FAIL
#   字幕每条 ≤24 字（16:9）；数字卡和同时段字幕的数字对不上算 WARN
ZONES = {"舞台": (140, 128, 1780, 818), "来源行": (120, 830, 1800, 874), "字幕带": (160, 908, 1760, 1004), "顶部条": (120, 44, 1800, 104)}
ROLE_ZONES = {"舞台组件": ["舞台"], "插入镜头字卡": ["舞台"], "金句条": ["舞台"], "来源角标": ["来源行", "顶部条"], "字幕": ["字幕带"]}
QUOTE_TRACK = "金句条"   # 金句条单独一条轨（第一次加时在最上面新开，轨名就叫这个）；不和插入镜头字卡、来源角标抢轨
# 中文字体（决策记录 #51，11-28 用官方 Linux 版逐字渲染实测）：默认字体 Inter 没有中文字形，FilmCraft 按「内置 → craft-fonts → 系统字体」
# 找后备，craft-fonts 里日文的 BIZ UDPGothic 排在 Noto Sans CJK SC 前面：中日共用的字画成日文写法（骨、直、角），简体才有的字
# （这、们、说、还、专、门）落到 Noto Sans CJK SC 常规体，粗体时明显偏细。中文层写明 Noto Sans CJK SC（官方版自带，只有常规体，
# 要粗体时引擎合成）就整行一样粗、都是中文写法
CJK_FONT = "Noto Sans CJK SC"
# 汉字（基本区、扩展 A、兼容区）。混着数字、英文、标点的层只给汉字段设中文字体：数字、英文不变样，也避开 FilmCraft 0.20.1 合成粗体在
# OTF 字形上的毛病（轮廓最后一点和第一点重合时，第一点的法线算成 0，往外顶出约 2.9 倍：8、9、冒号、问号冒尖刺，11-28 全分辨率实测）
HAN_RE = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf\uf900-\ufaff]")
NO_CJK_FONTS = ("inter", "jetbrains mono", "noto serif")   # FilmCraft 内置、没有中文字形的字体
ZONE_TOL, OVERLAP_MAX, SUB_MAX = 22, 0.06, 24
OVERLAP_MIN_F = 3   # 同时看得见不超过 3 帧不算（叠化交接窗口）
NUM_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(万亿|亿|万|%|美元|元|倍)")
# 主动建议（suggest_edits）。念到的数：至少两位或带单位，加上日期的月日
SPOKEN_NUM_RE = re.compile(r"(\d+(?:[.,]\d+)*)\s*(万亿|亿|万|千|百|%|％|倍|美元|元|块|人|个|张|颗|年|岁|天|小时|分钟|秒|月|日|号)?")
# 「不是 A，是 B」（mediar-koubo-overlays：纠正说法、反转 → 划掉卡；旧字 ≤6、新字 ≤8）
STRIKE_RE = re.compile(r"不是(?P<a>[^，。！？、,.!?；;：:]{1,12}?)[，,。；; ]*(?:而|就|只|其实|反而)?是(?P<b>[^，。！？、,.!?；;：:]{1,12})")
SUGGEST_KINDS = ("list_card", "strike_card", "number_card", "footage_text", "quote_bar", "rehook")
LIST_INTRO_RE = re.compile(r"坐着|包括|分别是|一共有|主要有|有这么几[个家方位]")   # 引出一串列举的话（「牌桌上坐着董事会」）
# FilmCraft 0.20.1 的选项表（crates/project/src/effect.rs BLEND_MODES 开头几个、graphic.rs FILL_KIND_OPTS）：工程里存的是序号
BLEND_MODES = ("Normal", "Dissolve", "Darken", "Multiply", "Color Burn", "Linear Burn", "Darker Color", "Lighten", "Screen")
FILL_KINDS = ("Solid", "Linear Gradient")
FW_PUNCT_RE = re.compile(r"[\u3000-\u303f\uff00-\uffef]")   # 全角标点（「：」「｜」「，」）
QUOTE_NORM_RE = re.compile(r"[\s　-〿＀-￯,.!?;:…·\"'“”‘’]")   # 比金句条和卡上的字时去掉空白和标点
PLACEHOLDER_RE = re.compile(r"待确认|待定|待补|待填|占位|TODO|TBD|XXX|？{2,}|\?{2,}")   # 画面上的占位字（第七轮：「地点待确认」）
# 「今天讲清楚三件事」这类承诺句（引擎 S 的 S01_agenda；qa_s.py W6：45 秒内要有承诺或目录）。要有讲、聊、回答这类动词，
# 免得把「这11天的四个回合」这种目录项本身当成承诺
AGENDA_RE = re.compile(r"(?:讲清楚|说清楚|讲明白|说明白|讲透|聊聊|说说|讲讲|讲|聊|拆解|回答|搞懂|看懂)(?:这|一下|下)?"
                       r"(?P<n>[两二三四五六七八九十]|[2-9]|10)(?P<u>件事|个问题|个方面|个原因|个阶段|个变化|个关键|个层面|点|步)")
# 口播里用中文念的百分数（字幕照念写成「百分之三十一」）：W10 只认阿拉伯数字，建议里也算上（第六轮：「+31%」是 agent 自己补的）
CN_PERCENT_RE = re.compile(r"百分之([零一二两三四五六七八九十百千点]+)")
CN_DIGITS = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}


def cn_num(s):
    """中文数字 → 阿拉伯数字的字：「三十一」→ "31"，「一百二十」→ "120"，「三点五」→ "3.5"；认不出给 None"""
    if not s:
        return None
    if "点" in s:
        a, _, b = s.partition("点")
        ia = cn_num(a) if a else "0"
        if ia is None or not b or any(ch not in CN_DIGITS for ch in b):
            return None
        return ia + "." + "".join(str(CN_DIGITS[ch]) for ch in b)
    total, cur = 0, 0
    for ch in s:
        if ch in CN_DIGITS:
            cur = CN_DIGITS[ch]
        elif ch in ("十", "百", "千"):
            total += (cur or 1) * {"十": 10, "百": 100, "千": 1000}[ch]
            cur = 0
        else:
            return None
    return str(total + cur)
# 金句条候选：报身份、求关注那几句按规范不加东西（ENGINE.md R13「品牌句与关注句」）；有判断词的句子排前面（金句 = 一句判断）
IDENTITY_RE = re.compile(r"^我是|和我一起|关注|点赞|收藏|转发")
JUDGE_RE = re.compile(r"才是|就是|其实|根本|真正|关键|本质|不是|而是|一定|必须|最|从来|没有")
# 改时间（retime）：挪一个元素的起点时，入场动画（起点后 ENTRY_F 帧内的关键帧：淡入上移 0.30 秒 = RISE_F）跟着起点走；
# 挪终点时，出场动画（终点前 EXIT_F 帧内，如面板压暗的 0.15 秒淡出）跟着终点走。别的关键帧是跟口播对齐的，留在原来的时刻。
# FilmCraft 的 timeline.trim 只挪边、关键帧按媒体时间留在原地（0.20.1 实测：起点往后挪 15 帧，入场动画整个被切掉）
ENTRY_F, EXIT_F = RISE_F + 1, 10
MIN_F = 6            # 一个元素最短 0.2 秒
PUNCT = "，。、！？：；,.!?:;…·“”「」『』\"' "


def sec(ticks):
    return round(ticks / TICKS, 3)


class SkillError(RuntimeError):
    pass


def is_cjk_char(ch):
    return "\u4e00" <= ch <= "\u9fff" or "\u3400" <= ch <= "\u4dbf" or "\u3040" <= ch <= "\u30ff" or "\uac00" <= ch <= "\ud7af"


def norm(path):
    return os.path.abspath(path).replace("\\", "/")


def default_app():
    """mediarcut 桌面版的可执行文件：先找和命令行放在一起的（mediarcut.app、Windows 便携版、Linux 包），再按 studio/runtime.py 的找法
    （随包、按需目录 MEDIAR_HOME/runtime/editor-desktop、仓库 tools/mac/mediarcut.app），macOS 最后看 /Applications"""
    here = os.path.dirname(fcmcp.CLI)
    for p in (os.path.join(here, "mediarcut.exe" if os.name == "nt" else "mediarcut"),
              os.path.join(here, "filmcraft.exe" if os.name == "nt" else "filmcraft"),
              studio_runtime.resolve_mediar_editor(),
              os.path.join(fcmcp.ROOT, "tools", "mac", "mediarcut.app", "Contents", "MacOS", "mediarcut"),
              "/Applications/mediarcut.app/Contents/MacOS/mediarcut",
              os.path.join(fcmcp.ROOT, "tools", "mac", "FilmCraft.app", "Contents", "MacOS", "FilmCraft"),
              "/Applications/FilmCraft.app/Contents/MacOS/FilmCraft"):
        if p and os.path.isfile(p):
            return p
    raise SkillError(f"找不到 mediarcut 桌面版（在 {here} 和 /Applications 找过）；用 --launch <可执行文件路径> 指定")


EDITOR_COMPONENTS = {"editor-cli": "编辑器命令行", "editor-desktop": "编辑器桌面版"}


def editor_missing(need, installing=None):
    """编辑器缺了时的报错：「[editor_missing] 对创作者说的话 下一步：给 agent 的操作」（和授权被拒同一个格式，卡片按码画按钮）。
    need 是缺的组件（editor-cli / editor-desktop）；能按清单装的给大小和装法，不能装的写原因。"""
    if installing:
        got, total = installing.get("got") or 0, installing.get("total")
        prog = f"已下 {got / 1e6:.0f} / {total / 1e6:.0f} MB" if total else "正在下"
        return (f"[editor_missing] mediar 编辑器正在装（{prog}），装好就能接着改。"
                " 下一步：调 mediar_runtime(action=\"wait\") 等装完，再重做刚才这一步。")
    try:
        doc = studio_components.load_manifest()
        specs = {n: studio_components.platform_spec(n, None, doc) for n in need}
    except studio_components.ComponentError:
        specs = {n: None for n in need}
    blocked = [n for n, sp in specs.items() if not (sp and sp.get("url") and sp.get("sha256"))]
    if blocked:
        why = "；".join(f"{EDITOR_COMPONENTS.get(n, n)}：{(specs[n] or {}).get('pending') or '这个平台没有现成的包'}" for n in blocked)
        return (f"[editor_missing] 这台电脑上还没有 mediar 编辑器，这个平台现在还不能自动装（{why}）。"
                " 下一步：告诉创作者要先装好编辑器（或者用 --launch <可执行文件路径> 指定已经装好的）。")
    sizes = {sp["sha256"]: sp.get("size") or 0 for sp in specs.values()}   # 命令行和桌面版常是同一个包，只算一次
    mb = sum(sizes.values()) / 1e6
    size = f"约 {mb:.0f} MB，" if mb else ""
    return (f"[editor_missing] 这台电脑上还没有 mediarcut 编辑器（{size}从官方组件源下载，核对过校验值再装）。"
            " 下一步：问创作者要不要现在装；同意后调 mediar_runtime(action=\"install\")，"
            "再调 mediar_runtime(action=\"wait\") 等装完，然后重做刚才这一步。")


@contextlib.contextmanager
def _provider_errors(what):
    """配音、数字人的服务报错（key 不对、额度用完、连不上）是外部服务的事，不是 mediar 的 bug：报成普通的工具错误。"""
    try:
        yield
    except urllib.error.URLError as e:   # 连不上（地址写错、断网），HTTPError 在 provider 里已经转成 RuntimeError
        raise SkillError(f"{what}服务连不上：{getattr(e, 'reason', e)}。"
                         " 下一步：请创作者检查 provider 配置里的地址和网络（list_providers 看现在用的是哪个）") from e
    except RuntimeError as e:
        raise SkillError(f"{what}服务报错：{studio_support.scrub_patterns(str(e))[:600]}。"
                         " 下一步：把原因告诉创作者（常见是 key 不对或额度用完），请他检查 provider 配置（list_providers 看现在用的是哪个）") from e


def launch_app(app, log_dir, wait_s=120, project=None):
    """起桌面版：随机端口 + 随机令牌（令牌只放进本进程环境，filmcraft-cli --bridge 从环境里读，不落盘）。
    桌面版和本进程脱开：harness 重启或关掉 mediar-mcp 时，人的编辑器和没存的改动都还在。
    project 是要看的 .fcproj：作为命令行参数交给桌面版，它直接打开这个工程；不给时桌面版按「启动时」设置，默认是演示工程。"""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    token = secrets.token_hex(32)
    os.environ["FILMCRAFT_CONTROL_TOKEN"] = token
    os.makedirs(log_dir, exist_ok=True)
    out = open(os.path.join(log_dir, "filmcraft_app.log"), "ab")
    kw = {"env": dict(os.environ), "stdout": out, "stderr": subprocess.STDOUT, "stdin": subprocess.DEVNULL}
    argv = [app, "--control", str(port)] + ([norm(project)] if project else [])
    if os.name == "nt":
        flags = subprocess.CREATE_NEW_PROCESS_GROUP
        try:   # 跳出 harness 的作业对象（有的 harness 关进程树时会连带关掉子进程）；不允许跳出时退回普通方式
            proc = subprocess.Popen(argv, creationflags=flags | 0x01000000, **kw)
        except OSError:
            proc = subprocess.Popen(argv, creationflags=flags, **kw)
    else:
        proc = subprocess.Popen(argv, start_new_session=True, **kw)
    t0 = time.perf_counter()
    while time.perf_counter() - t0 < wait_s:
        if proc.poll() is not None:
            raise SkillError(f"FilmCraft 桌面版没起来（退出码 {proc.returncode}），日志在 {log_dir}/filmcraft_app.log")
        try:
            socket.create_connection(("127.0.0.1", port), timeout=1).close()
            return f"127.0.0.1:{port}", proc
        except OSError:
            time.sleep(0.5)
    raise SkillError(f"等了 {wait_s} 秒 FilmCraft 桌面版的控制通道还没开（端口 {port}）")


class LazyFilmCraft:
    """第一次真要用 FilmCraft 时才连（harness 一启动就会起 MCP 服务，那时还不该弹出编辑器窗口）"""

    def __init__(self, factory):
        self._factory, self._real = factory, None

    def __getattr__(self, name):
        if self._real is None:
            self._real = self._factory()
        return getattr(self._real, name)

    def close(self):
        if self._real is not None:
            self._real.close()


class Skills:
    def __init__(self, project=None, log_dir=None, save_to=None, bridge=None, launch=None, fc=None):
        self.project = norm(project) if project else None
        self.bridge = bool(bridge or launch)
        # 无头：存盘都落到 save_to（默认就是原工程，原地保存）；给了别的路径时，原工程一个字节都不动。
        # 桌面版：存盘归人管，save 工具不给路径时存到桌面版当前的工程路径
        self.save_to = norm(save_to) if save_to else (None if self.bridge else self.project)
        self.log_dir = log_dir or (os.path.dirname(self.project) if self.project else str(studio_runtime.get_mediar_home() / "logs"))
        # 改片以后截一帧改前、一帧改后给界面卡片看（frame_before / frame_after，决策记录 #63）；MCP 服务默认开，库里默认关
        self.frames = False
        # 桌面版的画面从副本无头渲（_render）：frame_engine(副本路径) → 有 frame(秒, 路径) 和 close() 的引擎；None = 另起 filmcraft-cli mcp
        self.frame_engine = None
        self._desktop_no_frames = False   # 桌面版截图报过「没出帧」（窗口被挡住、不在前台）：这次会话不再等它
        self.app_proc = None
        self.undo_stack, self.redo_stack = [], []
        self._rhythm_base = None   # 会话开始时就有的静止时段（质检分新旧用）
        self._seq, self._too_old = 0, []   # 技能编号（固定不变，history / undo_skill 用）；被挤出引擎历史、撤不回的技能
        self._elements, self._elements_key = None, None
        self._engine = None    # 上一次本层操作之后的引擎历史（undo / redo 名单）；和现在对不上 = 有人在 FilmCraft 里改过
        # graphics.list 缓存（只读的那几遍用）：桌面版里每次请求要等界面一帧，质检一遍要读每个图形片段三次，
        # 不缓存时在没显卡的虚拟机上 1,173 次占了 65% 的时间。按 (修订号, 当前序列) 记；修订号是本层自己改出来的，
        # 只丢掉本层改过的片段，否则（人改过）全丢
        self._gcache, self._gkey, self._own_key = {}, None, None
        self._pj, self._pj_key = None, None   # 工程副本（file.saveCopy 读回的 JSON），按 (修订号, 当前序列) 缓存
        self.touched = set()   # agent 这次会话改过的片段，质检时查它们和别的元素重不重叠
        self._qa_base, self._last_keys, self._last_issues = None, set(), []   # 会话开始时就有的质检问题（键），用来分出「这次新出的」
        # mediar 的 FilmCraft（editor/patches/0002）有撤销分组：一个技能在引擎里就是一步，人在历史面板里看到技能名，
        # 按一下 Ctrl+Z 撤回整个技能；官方版没有这条命令，退回按步数撤。None = 还没试过

        # 只有 --studio-only（没给工程、没连桌面版、也没注入引擎）时，第一次 open_project / 出片后预览才把会话升级成桌面版模式
        self._studio_only = fc is None and not (project or bridge or launch)
        self._bridge_addr, self._launch_app_arg = bridge, launch
        self._launch_project = None   # 第一次起桌面版时直接让它打开的工程（不先露出演示工程）
        self._interview_id = None   # 这次会话正在进行的需求访谈（studio/interview.py）

        def connect():
            if not self.bridge:
                self._require_editor(["editor-cli"])
                return FilmCraft(self.log_dir, ["--project", self.project], log_name="mediar_engine_calls.jsonl")
            addr, launch_arg = self._bridge_addr, self._launch_app_arg
            if not addr:
                self._require_editor(["editor-cli", "editor-desktop"] if launch_arg == "auto" else ["editor-cli"])
                addr, self.app_proc = launch_app(default_app() if launch_arg == "auto" else launch_arg, self.log_dir,
                                                 project=self.project or self._launch_project)
            real = FilmCraft(self.log_dir, ["--bridge", addr], log_name="mediar_engine_calls.jsonl")
            if self.project:
                self._open_in_app(real, self.project)
            return real
        self._connect_editor = connect
        self.fc = fc if fc is not None else LazyFilmCraft(connect)
        self._groups = None

    def _upgrade_to_desktop(self):
        """--studio-only 会话（没有工程、没连编辑器）第一次要在 mediarcut 里看工程时升级成桌面版模式：
        之后 open_project / 改片工具都经桌面版的控制通道。升不了（编辑器没装）报 [editor_missing]；
        带 --project 的无头会话、已经连着桌面版的会话不动。返回是不是桌面版模式。"""
        if self.bridge:
            return True
        if not self._studio_only:
            return False
        self._require_editor(["editor-cli", "editor-desktop"])
        self.bridge, self._launch_app_arg = True, "auto"
        self.save_to = None
        self.fc = LazyFilmCraft(self._connect_editor)
        return True

    def _editor_present(self, name):
        if name == "editor-cli":
            if not os.path.isfile(fcmcp.CLI):
                fcmcp.CLI = fcmcp._default_cli()   # 这次会话里刚装好的（mediar_runtime）
            return os.path.isfile(fcmcp.CLI)
        try:
            default_app()
            return True
        except SkillError:
            return False

    def _require_editor(self, need):
        """要用编辑器之前看它在不在；缺了报 [editor_missing]（卡片上给「装 mediar 编辑器」按钮，agent 调 mediar_runtime 装）。"""
        missing = [n for n in need if not self._editor_present(n)]
        if missing:
            self._editor_need = missing
            raise SkillError(editor_missing(missing, self._installing_view()))

    # ------------------------------------------------------------ 装运行时组件（开发文档 S-7，用 studio/installer.py）
    def _installing_view(self):
        job = getattr(self, "_install_job", None)
        if not job or job.get("state") != "running":
            return None
        return {k: job.get(k) for k in ("component", "got", "total")}

    def _default_need(self):
        if getattr(self, "_editor_need", None):
            return list(self._editor_need)
        need = ["editor-cli", "editor-desktop"] if self.bridge else ["editor-cli"]
        return [n for n in need if not self._editor_present(n)] or need

    def mediar_runtime(self, action="status", component=None, timeout_s=50):
        """看、装运行时组件（编辑器等）。install 在后台线程里装（下载约 100 MB，几分钟），wait 等它装完；装完以后再要编辑器时
        按新装的位置找（fcmcp.CLI 重新找一遍）。只装清单里核对过校验值的包（studio/installer.py）。"""
        try:
            doc = studio_components.load_manifest()
        except studio_components.ComponentError as e:
            raise SkillError(str(e))
        job = getattr(self, "_install_job", None)

        def view(**extra):
            rows = [r for r in studio_installer.rows(doc) if r["name"] in EDITOR_COMPONENTS or r["installed"]]
            out = {"components": [{k: r[k] for k in ("name", "version", "installed", "installable", "size", "pending")} for r in rows]}
            try:
                rs = studio_ext.research_status()
                out["research"] = {k: rs[k] for k in ("installed", "version", "stale")}
            except studio_ext.ExtensionError as e:
                out["research"] = {"installed": False, "error": str(e)}
            if job:
                out["job"] = {k: job.get(k) for k in ("components", "component", "state", "got", "total", "done", "error", "previous", "latest", "skills")
                              if k in job}
            return out | extra

        if action == "status":
            up = studio_updater.check_cached()
            if not up:   # 不知道去哪查新版本（开发版、还没有下载站的发行版）：不报
                return view()
            if up.get("required") and up.get("available"):   # 本机的版本撤回了 / 太旧：不是普通的新版本提醒
                return view(update=up, next=f"{up['required']['text']}。现在就告诉创作者，建议马上更新到 {up['latest']}"
                            + (f"（{up['notes']}）" if up.get("notes") else "") + "；他同意了再调 mediar_runtime(action=\"update\")，"
                            "装好以后要重开 mediar 才用上新版本")
            if up.get("available"):
                return view(update=up, next=f"mediar 有新版本 {up['latest']}（本机 {up.get('current') or '没装'}）"
                            + (f"：{up['notes']}" if up.get("notes") else "") + "。告诉创作者；他同意了再调 mediar_runtime(action=\"update\")，"
                            "装好以后要重开 mediar 才用上新版本。不急着做的事别打断他")
            return view(update=up)
        if action == "update":
            if job and job.get("state") == "running":
                return view(started=False, next="已经在装了：调 mediar_runtime(action=\"wait\") 等它装完")
            try:
                info = studio_updater.check()
            except studio_updater.UpdateError as e:
                raise SkillError(f"查不了新版本：{e}")
            studio_updater.remember(info)
            if not info["available"]:
                return view(started=False, already=True, update=studio_updater.check_cached(),
                            next=f"已经是最新的了（{info['current']}）")
            job = self._install_job = {"components": ["core"], "component": "core", "state": "running", "got": 0,
                                       "total": info["spec"].get("size"), "done": [], "error": None,
                                       "previous": info["current"], "latest": info["latest"]}
            cond = self._install_cond = threading.Condition()

            def up_progress(_label, got, tot):
                with cond:
                    job["got"], job["total"] = got, tot

            def up_run():
                try:   # 创作者在对话里同意了（工具说明要求先问）
                    r = studio_updater.apply(info, progress=up_progress)
                    skills = studio_mcp_clients.refresh_skills(Path(r["dir"]))
                    state, err = "done", None
                    with cond:
                        job["done"].append(f"core {info['latest']}")
                        job["skills"] = [x for d in skills for x in d.get("installed", []) + d.get("updated", []) + d.get("removed", [])]
                except Exception as e:   # 连不上、校验不过……交给 wait 报
                    state, err = "failed", str(e)
                with cond:
                    job["state"], job["error"] = state, err
                    cond.notify_all()

            threading.Thread(target=up_run, daemon=True, name="mediar-core-update").start()
            mb = (info["spec"].get("size") or 0) / 1e6
            return view(started=True, size_mb=round(mb) if mb else None,
                        next="在后台更新：告诉创作者在下载新版本" + (f"（约 {mb:.0f} MB）" if mb else "") + "，然后调 mediar_runtime(action=\"wait\") 等装完")
        if action == "install" and component in studio_ext.EXTENSIONS:
            if component != "research":
                raise SkillError("Remotion 是商业许可（4 人及以上的公司要买授权），要创作者自己在终端里跑 mediar ext install remotion、"
                                 "自己输入同意；agent 不替他装")
            if job and job.get("state") == "running":
                return view(started=False, next="已经在装了：调 mediar_runtime(action=\"wait\") 等它装完")
            try:
                rs = studio_ext.research_status()
                total = studio_ext.research_platform()["size"] + studio_ext.research_lock()["model"]["size"]
            except studio_ext.ExtensionError as e:
                raise SkillError(str(e))
            if rs["installed"] and not rs["stale"]:
                return view(started=False, already=True, next="已经装好了，重做刚才那一步")
            try:
                vc = studio_ext.vc_precheck()
            except studio_ext.ExtensionError as e:
                raise SkillError(str(e))
            if not vc["ok"]:   # 下 550 MB 之前先查
                raise SkillError(f"[vc_runtime_missing] {studio_ext.vc_runtime_hint(vc['problem'])} 下一步：把这句话告诉创作者，"
                                 "等他自己装好 VC++ 运行库再调 mediar_runtime(action=\"install\", component=\"research\")；不要替他下载安装")
            job = self._install_job = {"components": ["research"], "component": "research", "state": "running", "got": 0,
                                       "total": total, "done": [], "error": None}
            cond = self._install_cond = threading.Condition()

            def ext_progress(_label, got, tot):
                with cond:
                    job["got"], job["total"] = got, tot

            def ext_run():
                try:   # 创作者在对话里同意了（工具说明要求先问）：记成 agent
                    r = studio_ext.install("research", "agent", progress=ext_progress)
                    state, err = "done", None
                    with cond:
                        job["done"].append(f"research {r['version']}")
                except Exception as e:   # 连不上、校验不过、Python 版本不对……交给 wait 报
                    state, err = "failed", str(e)
                with cond:
                    job["state"], job["error"] = state, err
                    cond.notify_all()

            threading.Thread(target=ext_run, daemon=True, name="mediar-research-install").start()
            return view(started=True, size_mb=round(total / 1e6),
                        next=f"在后台装了：告诉创作者在下载（约 {total / 1e6:.0f} MB，网速快几分钟），然后调 mediar_runtime(action=\"wait\") 等装完")
        if action == "install":
            names = [component] if component else self._default_need()
            for n in names:
                try:
                    studio_components.get(n, doc)
                except studio_components.ComponentError as e:
                    raise SkillError(f"{e}；组件有：{'、'.join(c['name'] for c in doc['components'])}")
            if job and job.get("state") == "running":
                return view(started=False, next="已经在装了：调 mediar_runtime(action=\"wait\") 等它装完")
            todo = [n for n in names if not (self._editor_present(n) if n in EDITOR_COMPONENTS else studio_components.current(n))]
            if not todo:
                return view(started=False, already=True, next="已经装好了，重做刚才那一步")
            blocked = [n for n in todo if not studio_components.installable(n, None, doc)]
            if blocked:
                raise SkillError("这些现在还不能装：" + "；".join(
                    f"{n}：{(studio_components.platform_spec(n, None, doc) or {}).get('pending') or studio_components.get(n, doc).get('pending') or '这个平台没有现成的包'}"
                    for n in blocked))
            job = self._install_job = {"components": todo, "component": todo[0], "state": "running", "got": 0, "total": None, "done": [], "error": None}
            cond = self._install_cond = threading.Condition()

            def progress(_label, got, total):
                with cond:
                    job["got"], job["total"] = got, total

            def run():
                try:
                    for n in todo:
                        with cond:
                            job["component"], job["got"], job["total"] = n, 0, (studio_components.platform_spec(n, None, doc) or {}).get("size")
                        r = studio_installer.install(n, doc=doc, progress=progress)
                        with cond:
                            job["done"].append(f"{n} {r['version']}")
                    fcmcp.CLI = fcmcp._default_cli()
                    self._editor_need = None
                    state, err = "done", None
                except Exception as e:   # 装不上的原因（连不上、校验不过……）交给 wait 报
                    state, err = "failed", str(e)
                with cond:
                    job["state"], job["error"] = state, err
                    cond.notify_all()

            threading.Thread(target=run, daemon=True, name="mediar-runtime-install").start()
            mb = sum({(studio_components.platform_spec(n, None, doc) or {}).get("sha256"): (studio_components.platform_spec(n, None, doc) or {}).get("size") or 0
                      for n in todo}.values()) / 1e6
            return view(started=True, size_mb=round(mb) if mb else None,
                        next="在后台装了：告诉创作者在下载（" + (f"约 {mb:.0f} MB，" if mb else "") + "几分钟），然后调 mediar_runtime(action=\"wait\") 等装完")
        if action == "wait":
            if not job:
                return view(next="没有正在装的；要装就先 mediar_runtime(action=\"install\")")
            cond = self._install_cond
            deadline = time.time() + max(1.0, min(float(timeout_s or 50), 120.0))
            with cond:
                while job["state"] == "running" and time.time() < deadline:
                    cond.wait(timeout=max(0.1, deadline - time.time()))
            if job["state"] == "running":
                return view(next="还在下：告诉创作者进度，再调 mediar_runtime(action=\"wait\")")
            if job["state"] == "failed":
                raise SkillError(f"没装上：{job['error']}")
            if job.get("components") == ["core"]:
                return view(next=f"mediar {job.get('latest')} 装好了：告诉创作者重开 mediar（关掉再打开贾维斯 / mediar，或者重开 Claude Code、Cursor）"
                            "以后才用上新版本，这次对话里还是旧的"
                            + (f"；新版本有问题要回退：在终端里跑 mediar runtime use core {job['previous']}" if job.get("previous") else ""))
            return view(next="装好了：重做刚才因为没装" + ("拆参考视频扩展" if job.get("components") == ["research"] else "编辑器") + "没做成的那一步")
        raise SkillError(f"action 只能是 status / install / update / wait，不认识 {action}")

    # ------------------------------------------------------------ 读时间线
    def _hist(self):
        h = self.fc.run("history.list")
        return {"undo": list(h.get("undo") or []), "redo": list(h.get("redo") or [])}

    def _project_info(self):
        try:
            return self.fc.run("project.inspect") or {}
        except FilmCraftError:
            return {}

    def _refresh_cache(self):
        info = self._project_info()
        key = (info.get("revision"), info.get("activeSequence"))
        if key != self._gkey:
            if key != self._own_key:
                self._gcache.clear()
            self._gkey = key
        return key

    def _glist(self, clip):
        """graphics.list，框按图层「停住的位置」报：有位置动画的层（入场上浮 12 px 之类），graphics.list 给的是播放头那一刻的位置，
        这里按最后一个位置关键帧平移回去（第二轮子 agent 测试：金句条、新闻条的框都报低了 12–13 px，质检的出界和间距跟着错）"""
        if clip not in self._gcache:
            layers = self.fc.run("graphics.list", clip=clip)["layers"]
            rest = self._rest_positions()
            for L in layers:
                r = rest.get((clip, L.get("effectIndex")))
                pos = L.get("position")
                if r and pos and L.get("quad"):
                    dx, dy = r[0] - pos[0], r[1] - pos[1]
                    if abs(dx) > 0.5 or abs(dy) > 0.5:
                        L["quad"] = [[q[0] + dx, q[1] + dy] for q in L["quad"]]
                        L["position"] = [r[0], r[1]]
            self._gcache[clip] = layers
        return self._gcache[clip]

    def _rest_positions(self):
        """每个有位置动画的图层停住的位置（最后一个位置关键帧）：{(片段, 效果序号): (x, y)}。
        按 elements() 刚读过的修订号缓存，不再每读一个片段就问一次修订号"""
        if self._gkey is not None and getattr(self, "_rest_key", None) == self._gkey:
            return self._rest
        if self._gkey is not None and self._pj_key == self._gkey and self._pj is not None:
            seq = self._pj
        else:
            try:
                seq = self._project_json()
            except (FilmCraftError, OSError, ValueError, KeyError):
                return {}
        out = {}
        for tr in seq.get("video_tracks", []):
            for c in tr.get("items", []):
                for i, eff in enumerate(c.get("effects") or []):
                    kfs = (((eff or {}).get("params") or {}).get("position") or {}).get("keyframes") or []
                    last = max(kfs, key=lambda k: k["time"], default=None)
                    v = (last or {}).get("value", {}).get("Vec2") if last else None
                    if v:
                        out[(c["id"], i)] = (v["x"], v["y"])
        self._rest, self._rest_key = out, self._gkey
        return out

    def _settle(self, clips):
        """本层改完一步：记下改完以后的修订号，只丢掉这次碰过的片段的缓存"""
        for c in clips:
            self._gcache.pop(c, None)
        info = self._project_info()
        self._own_key = self._gkey = (info.get("revision"), info.get("activeSequence"))

    def elements(self, refresh=False):
        key = self._refresh_cache()   # 工程修订号或当前序列变了（桌面版里人也在改）就重读
        refresh = refresh or key != self._elements_key
        if self._elements is not None and not refresh:
            return self._elements
        seq = self.fc.inspect()
        out = []
        for ti, tr in enumerate(seq["video"], 1):
            for n, c in enumerate(sorted(tr["items"], key=lambda c: c["startFrame"]), 1):
                role = QUOTE_TRACK if tr.get("name") == QUOTE_TRACK else ROLES.get(ti, f"V{ti}")
                e = {"id": f"V{ti}#{n}", "clip": c["clip"], "role": role, "track": ti,
                     "start_s": sec(c["start"]), "end_s": sec(c["end"]), "start_f": c["startFrame"], "end_f": c["endFrame"]}
                if any(x.get("effect") in GRAPHIC_EFFECTS for x in c.get("effects", [])):
                    layers = self._glist(c["clip"])
                    e["layers"] = [{"layer": L["layer"], "name": L.get("name"), "text": L.get("text"), "effectIndex": L.get("effectIndex")}
                                   for L in layers if L.get("kind") == "text"]
                    if any(L.get("name") == QUOTE_TRACK for L in e["layers"]):
                        e["role"] = QUOTE_TRACK
                else:
                    e["name"] = c.get("name")
                out.append(e)
        self._elements, self._elements_key = out, key
        return out

    def resolve(self, element):
        els = self.elements()
        if isinstance(element, str) and element.startswith("clip:"):
            cid = int(element[5:])
            hit = [e for e in els if e["clip"] == cid]
        else:
            hit = [e for e in els if e["id"] == element]
        if not hit:
            raise SkillError(f"没有元素 {element}；先调 timeline_overview 或 find_elements 看 id")
        return hit[0]

    @staticmethod
    def chars(text):
        """字幕和质检数字数的口径：去掉空白和标点，剩下每个字符算 1 个（数字、英文字母也是一个一个算）"""
        return len(re.sub(r"[\s" + re.escape(PUNCT) + r"]", "", text or ""))

    @classmethod
    def brief(cls, e, limit=10):
        """元素的一行摘要。texts 去掉重复（宫格里灰色、橙色两层同样的编号），数字卡显示目标值（画面上从 0 滚上去），
        超过 limit 层时 more_texts 给出还有几层没列"""
        texts, seen = [], set()
        for L in e.get("layers", []):
            name = L.get("name") or ""
            t = f"数字卡 {name[3:]}" if name.startswith("数字 ") else L.get("text")
            if t and t not in seen:
                seen.add(t)
                texts.append(t)
        out = {k: e[k] for k in ("id", "clip", "role", "start_s", "end_s")}
        if not texts:
            return out | {"name": e.get("name")}
        out["texts"] = texts[:limit]
        if len(texts) > limit:
            out["more_texts"] = len(texts) - limit
        if e["role"] == "字幕":
            out["chars"] = sum(cls.chars(t) for t in texts)
        return out

    # ------------------------------------------------------------ 改动的记账（按技能撤销）
    def _sync(self):
        """读引擎历史，和本层上一次操作之后的样子比。对不上说明有人在 FilmCraft 里改过或撤销过：
        之前记的技能和引擎历史已经对不齐，再按技能撤销会连人的改动一起撤，所以两个栈都清空，返回一句说明"""
        cur = self._hist()
        note = None
        if self._engine is not None and cur != self._engine:
            if self.undo_stack or self.redo_stack:
                note = ("编辑器里有人改过或撤销过（不是这一层做的），之前的 "
                        f"{len(self.undo_stack)} 个技能不能再按技能撤销了；要退回去请在编辑器里按 Ctrl+Z 或看历史面板")
            self.undo_stack.clear()
            self.redo_stack.clear()
            self._too_old.clear()
            self._engine = cur   # 人的改动算新的起点
        return cur, note

    @staticmethod
    def _new_steps(before, after, rev_delta=None):
        """这次改动往引擎历史里加了几步。历史没满时就是长度差；满了（200 步）以后最早的会被挤掉、长度不变，
        要按名单对齐：after 去掉最后 k 步应该正好是 before 去掉最早的几步。名字重复对不唯一时，用工程修订号的差"""
        if len(after) < HISTORY_LIMIT:
            return max(0, len(after) - len(before))
        n = len(after)
        cands = [k for k in range(n + 1) if n - k <= len(before) and after[:n - k] == before[len(before) - (n - k):]]
        if rev_delta is not None and rev_delta in cands:
            return rev_delta
        return min(cands) if cands else max(0, rev_delta or 0)

    def _group_begin(self, label):
        """开一个撤销分组（引擎支持时），标签就是技能名，人在 FilmCraft 的历史面板里看得到。返回开没开成"""
        if self._groups is False:
            return False
        name = ("mediar：" + label)[:200]
        try:
            self.fc.run("history.beginGroup", label=name)
        except FilmCraftError as e:
            if "unknown command" in str(e):   # 官方版 FilmCraft：没有分组，按步数撤
                self._groups = False
                return False
            if "already open" not in str(e):
                raise
            self.fc.run("history.endGroup")   # 上一次没收好的分组（比如连接断过）：先收掉，再开这次的
            self.fc.run("history.beginGroup", label=name)
        self._groups = True
        return True

    UNDO_NOTE = ("这个 FilmCraft 没有撤销分组（官方版）：一个技能在引擎里是几步到几十步（一张卡几十步），引擎只留 "
                 f"{HISTORY_LIMIT} 步，满了最早的技能就撤不回。mediar 自己编的 FilmCraft（补丁 0002）一个技能一步")

    def _has_groups(self):
        """引擎有没有撤销分组（mediar 的补丁 0002）：还没改过东西时先开一个空分组再取消，探一下"""
        if self._groups is None:
            try:
                self.fc.run("history.beginGroup", label="mediar：探测撤销分组")
                self.fc.run("history.cancelGroup")
                self._groups = True
            except FilmCraftError as e:
                if "unknown command" in str(e):
                    self._groups = False
                elif "already open" in str(e):
                    self._groups = True
                else:
                    raise
        return self._groups

    def _undo_cost(self, est):
        """dry_run 用：引擎没有撤销分组时，这一下大约占几步、做完会把哪几个更早的技能挤出引擎历史（第七轮：做到第四个技能，
        第一张卡就撤不回了，事后才知道）"""
        if self._has_groups():
            return {}
        eng = len(self._hist()["undo"])
        out = {"engine_steps_estimate": est, "engine_history": f"{eng}/{HISTORY_LIMIT}"}
        over = eng + est - HISTORY_LIMIT
        start, pushed = eng - sum(x["engine_steps"] for x in self.undo_stack), []
        for x in self.undo_stack:   # 引擎从最早的步挤掉：一个技能的第一步被挤掉，它就撤不回了
            if start < over:
                pushed.append(f"{x['n']}. {x['skill']}")
            start += x["engine_steps"]
        if pushed:
            out["would_drop_undo"] = pushed
            out["undo_note"] = self.UNDO_NOTE + "。做之前跟创作者说一声：这几个以后只能手改回去"
        return out

    def _undo_room(self):
        """引擎没有撤销分组时报撤销还剩多少余量"""
        if self._groups is not False:
            return {}
        eng = len((self._engine or self._hist())["undo"])
        x = self.undo_stack[0] if self.undo_stack else None
        return {"undo_room": {"engine_history": f"{eng}/{HISTORY_LIMIT}", "oldest_undoable": f"{x['n']}. {x['skill']}" if x else None,
                              "note": self.UNDO_NOTE}}

    def _rollback(self, before, grouped=False):
        """技能做到一半失败：把这次已经进了引擎历史的几步撤回去，工程回到技能开始前的样子（不留半截改动）。
        开着撤销分组时直接取消分组，连重做历史都和原来一样"""
        if grouped:
            try:
                n = (self.fc.run("history.cancelGroup") or {}).get("cancelled", 0)
                self._engine = self._hist()
                self._gcache.clear()
                self._gkey = self._own_key = None
                return f"（这次做了一半的 {n} 步已经撤回，工程没变）" if n else "（工程没变）"
            except FilmCraftError as e2:
                return f"（撤回做了一半的改动时又出错：{e2}；请看 history 或在编辑器里按 Ctrl+Z）"
        return self._rollback_steps(before)

    def _rollback_steps(self, before):
        """技能做到一半失败：把这次已经进了引擎历史的几步撤回去，工程回到技能开始前的样子（不留半截改动）"""
        try:
            now = self._hist()
            n = self._new_steps(before["undo"], now["undo"])
            for _ in range(n):
                self.fc.run("edit.undo")
            self._engine = self._hist()
            self._gcache.clear()
            self._gkey = self._own_key = None
            return f"（这次做了一半的 {n} 步已经撤回，工程没变）" if n else "（工程没变）"
        except FilmCraftError as e2:
            return f"（撤回做了一半的改动时又出错：{e2}；请看 history 或在编辑器里按 Ctrl+Z）"

    def _trim(self, engine_len):
        """最早的技能已经被挤出引擎历史的，撤不回了：从栈底拿掉，告诉 agent"""
        dropped = []
        while self.undo_stack and sum(x["engine_steps"] for x in self.undo_stack) > engine_len:
            x = self.undo_stack.pop(0)
            self._too_old.append(x)
            dropped.append(x["skill"])
        return dropped

    def _mutate(self, label, fn, clip=None, also=()):
        if self._qa_base is None:   # 第一次改之前记下原来就有的问题
            self.check(focus=[])
            self._qa_base = set(self._last_keys)
        prev_keys = set(self._last_keys)   # 上一次质检时就有的（这一步之前）
        before, note = self._sync()
        shot0 = self._shot(clip, "before") if self.frames and clip else None   # 改前那一刻的画面（目标元素已知时）
        ids0 = {x["clip"] for x in self.elements()}
        rev0 = self._project_info().get("revision")
        grouped = self._group_begin(label)
        try:
            result = fn() or {}
        except Exception as err:   # noqa: BLE001  技能自己的错和引擎报错都一样：先把做了一半的撤回去
            self._elements = None
            msg = str(err) if isinstance(err, (SkillError, FilmCraftError)) else f"{type(err).__name__}: {err}"
            raise SkillError(f"{msg}{self._rollback(before, grouped)}") from err
        finally:
            self._elements = None
        if grouped:
            self.fc.run("history.endGroup")
        after = self._hist()
        rev1 = self._project_info().get("revision")
        steps = self._new_steps(before["undo"], after["undo"], rev1 - rev0 if isinstance(rev0, int) and isinstance(rev1, int) else None)
        clips = list(dict.fromkeys(c for c in [clip or result.get("clip"), *also, *(result.pop("also", None) or [])] if c))
        self._settle(clips)
        dropped = []
        if steps > 0:
            n = getattr(self, "_replay_n", None)
            if n is None:
                self._seq += 1
                n = self._seq
            # 这一步新建的全部片段（卡、压暗……）和它们在哪条轨、起止帧：undo_skill 重做时按位置对号（片段号会被重新分配）
            made_pos = {x["clip"]: (x["track"], x["start_f"], x["end_f"]) for x in self.elements() if x["clip"] not in ids0}
            self.undo_stack.append({"n": n, "skill": label, "engine_steps": steps, "clips": clips, "call": getattr(self, "_call", None),
                                    "made": result.get("clip") or result.get("new_clip"), "made_all": sorted(made_pos), "made_pos": made_pos})
            self.redo_stack.clear()
            dropped = self._trim(len(after["undo"]))
        self._engine = after
        saved = None
        if not self.bridge and self.save_to:   # 无头没有界面、没人按保存：每个技能做完就存
            self.fc.run("file.save", path=self.save_to)
            saved = self.save_to
        self.touched.update(clips)
        out = {"skill": label, "engine_history_steps": steps, **result}
        if saved:
            out["saved_to"] = saved
        if note:
            out["note"] = note
        if dropped:
            out["too_old_to_undo"] = dropped
        if self._groups is False and len(after["undo"]) >= 0.7 * HISTORY_LIMIT:   # 官方版：撤销历史快满了，提前说
            out |= self._undo_room()
        qa = self.check(focus=clips or None)
        qa["this_step"] = [m for k, m in self._last_issues if k not in prev_keys]   # 这一步新出的（new 是整个会话新出的）
        out["qa"] = self._quiet(qa)
        if self.frames and steps > 0:
            out |= self._frames_for(clips, shot0)
        return out

    def _shot_time(self, e):
        """截哪一秒能看清这个元素：字幕、金句条取中间；卡片取淡出前 0.6 秒（动画都走完、每项都亮了）"""
        a, b = e["start_f"], e["end_f"]
        if e["role"] in ("字幕", QUOTE_TRACK) or b - a < round(1.2 * FPS):
            f = (a + b) // 2
        else:
            f = max(a, b - round(0.6 * FPS))
        return round(f / FPS, 3)

    def _shot(self, clip, tag):
        """截 clip 所在那一刻的画面，写进记录目录的 frames/；截不了（元素不在了、引擎不出帧）返回 None，不影响技能本身"""
        e = next((x for x in self.elements() if x["clip"] == clip), None)
        if e is None:
            return None
        t = self._shot_time(e)
        p = self._frame_path(t)
        p = p[:-4] + f"_{tag}.png"
        try:
            self._render(t, p)
        except (FilmCraftError, OSError, SkillError) as err:
            return {"seconds": t, "error": str(err)[:200]}
        return {"seconds": t, "path": p} if os.path.isfile(p) else {"seconds": t, "error": "没有出图"}

    def _render(self, seconds, path):
        """出一帧 PNG 到 path。无头：引擎直接渲。
        桌面版：file.saveCopy 存一份副本（含人没存的改动，不动工程路径和「没存」标记），另起一个无头命令行渲副本。
        桌面版自己的 render_frame 是 Program 监视器截图，要挪人的播放头，窗口被挡住、不在前台时出不了帧
        （Mac 实测 10 秒超时，每改一步多等 21 秒，决策记录 #67）。无头渲不了才退回桌面版截图；桌面版报过「没出帧」以后这次会话不再等它"""
        if not self.bridge:
            return self.fc.frame(seconds, path)
        try:
            return self._copy_frame(seconds, path)
        except (FilmCraftError, OSError) as err:
            if self._desktop_no_frames:
                raise SkillError(f"副本渲不出画面（{str(err)[:160]}），编辑器窗口之前也没出帧") from err
        try:
            return self.fc.frame(seconds, path)
        except FilmCraftError as err:
            if "no frame was presented" in str(err):
                self._desktop_no_frames = True
            raise

    def _copy_frame(self, seconds, path):
        fd, tmp = tempfile.mkstemp(suffix=".fcproj")
        os.close(fd)
        try:
            self.fc.run("file.saveCopy", path=tmp.replace("\\", "/"))
            eng = (self.frame_engine or (lambda p: FilmCraft(self.log_dir, ["--project", p], log_name="mediar_frame_calls.jsonl")))(tmp)
            try:
                eng.frame(seconds, path)
            finally:
                eng.close()
        finally:
            os.remove(tmp)

    def _frames_for(self, clips, shot0):
        """改片结果里的前后两帧：改后截改动的第一个元素（拆、删、新建以后按新的片段号找），改前是改之前截的同一个元素"""
        out = {}
        if shot0:
            out["frame_before"] = shot0
        for c in clips:
            got = self._shot(c, "after")
            if got:
                out["frame_after"] = got
                break
        return out

    @staticmethod
    def _quiet(qa):
        """改片技能结果里的质检只列这次会话新出的 warn；原来就有的只给条数（第二轮子 agent：每个结果都带同一条旧 warn，看不出新问题）"""
        if "new" in qa:
            old = [w for w in qa["warn"] if w not in qa["new"]]
            qa["warn"] = [w for w in qa["warn"] if w in qa["new"]]
            if old:
                qa["pre_existing_warn"] = f"{len(old)} 条原来就有的 warn 没列（check_quality 看全部）"
        return qa

    # ------------------------------------------------------------ 质检
    def _boxes(self, e):
        out = []
        for L in self._glist(e["clip"]):
            q = L.get("quad")
            if not q:
                continue
            xs, ys = [p[0] for p in q], [p[1] for p in q]
            box = (min(xs), min(ys), max(xs), max(ys))
            if box[2] - box[0] >= 1900 and box[3] - box[1] >= 1060:   # 整幅压暗不算
                continue
            out.append({"layer": L["layer"], "fx": L.get("effectIndex"), "label": (L.get("text") or "")[:16], "box": box, "text": bool(L.get("text")),
                        "name": L.get("name")})
        texts = [b for b in out if b["text"]]
        for b in out:   # 形状层按它围着的那层字起名（重叠最多的那层），没有字的按位置
            if b["text"]:
                continue
            best, area = None, 0
            for t in texts:
                ix = min(b["box"][2], t["box"][2]) - max(b["box"][0], t["box"][0])
                iy = min(b["box"][3], t["box"][3]) - max(b["box"][1], t["box"][1])
                if ix > 0 and iy > 0 and ix * iy > area:
                    best, area = t, ix * iy
            x0, y0, x1, y1 = (round(v) for v in b["box"])
            if b["name"] and not re.match(r"(Rectangle|Ellipse|Polygon|Shape|Path|形状)\b", b["name"]):   # 技能建的层有名字（「列表卡底」）就用它
                b["label"] = b["name"][:16]
            else:
                b["label"] = f"{best['label'][:10]}·底框" if best else f"形状·{x0},{y0}–{x1},{y1}"
        return out

    def _rhythm(self, els, W):
        """画面多久没有新东西：背景和插入镜头的切换、舞台和叠加层的出现，以及它们里面每段动画的起点都算「新东西」，
        字幕不算。最长一段超过 4 秒报 warn（引擎 S R2：最长静止 ≤4 秒，画面主意约每 3 秒换一次）"""
        # 每段一条：修掉一段，别的段还是原来就有的；最多报 6 段（第六轮：只报最长 3 段，和 suggest_edits 对不上）
        wins = self._static_windows(els)
        if getattr(self, "_rhythm_base", None) is None:   # 会话开始时就有的静止时段
            self._rhythm_base = list(wins)
        for a, b in sorted(wins, key=lambda w: w[0] - w[1])[:6]:
            # 和原来就有的一段重叠的（加了东西缩短了的）还算原来那条，不当这一步新出的（第七轮复测：2.9–8.3 缩成 3.5–8.3 被当成新问题）
            base = next((w for w in self._rhythm_base if w[0] < b and a < w[1]), None)
            W(("节奏", *(base or (a, b))), f"画面太久没有新东西：{a / FPS:.1f}–{b / FPS:.1f} 秒（{(b - a) / FPS:.1f} 秒）（引擎 S：最长静止 ≤4 秒；"
                            f"可以加金句条、换背景镜头，报身份那句按规范不换舞台；suggest_edits 会给具体建议）")

    def _static_windows(self, els, min_s=4.0):
        """画面超过 min_s 秒没有新东西的时段 [(起帧, 止帧)]，按时间排（新东西的口径见 _rhythm）"""
        try:
            seq = self._project_json()
        except (FilmCraftError, OSError, ValueError, KeyError):
            return []
        roles = {x["clip"]: x["role"] for x in els}
        # 插入镜头是整幅的：它放着的时候底下背景镜头换镜头看不见，不算；它结束、背景露出来算（第七轮：5.1 秒的背景切换被插入镜头
        # 盖着，8.333 秒插入镜头结束反倒没算）
        cuts = [(x["start_f"], x["end_f"]) for x in els if x["role"] == "插入镜头"]
        events = set()
        for tr in seq.get("video_tracks", []):
            for c in tr.get("items", []):
                role = roles.get(c["id"])
                if role in (None, "字幕", "面板压暗"):
                    continue
                f0 = round(c["start"] / TPF)
                if not (role == "背景镜头" and any(a < f0 < b for a, b in cuts)):
                    events.add(f0)
                if role == "插入镜头":
                    events.add(round((c["start"] + c["duration"]) / TPF))
                for i, n, m, f in self._clip_keyframes(c):
                    if n in ("opacity", "text", "position", "scale_width", "fill_color") and self._seen(c, m):
                        events.add(f)
        total = max((x["end_f"] for x in els), default=0)
        pts = sorted(f for f in events | {0, total} if 0 <= f <= total)
        # 一段动画的每一帧都是关键帧（数字滚动）：连着的只算一次，看的是「多久没有新东西出来」
        starts = [f for i, f in enumerate(pts) if i == 0 or f - pts[i - 1] > 2]
        return [(a, b) for a, b in zip(starts, starts[1:] + [total]) if b - a > min_s * FPS]

    def _accent_overlaps(self, graphic, vis):
        """舞台上同一时刻看得见的「橙色主角」超过一个的时段：[((起帧, 止帧), [元素…])]，0.3 秒以下的不算。
        只数舞台上的东西（舞台组件、插入镜头字卡、金句条）：引擎 S 的字幕本来就会把一个关键词标橙、和舞台上的主角同时出
        （SEG_01 原片就是这样），来源角标是界面，也不算。主角是橙色的字（字色或字符样式是品牌橙）；形状上的橙色是装饰
        （眉标前的圆点、新闻条的标签底、当前项的框），不算（第三轮子 agent：装饰橙被算成主角，按提示的改法改不掉）。
        一个元素里有几处橙字算一个（一组一个主角，mediar-koubo-overlays）"""
        acc = (1.0, 106 / 255, 0.0)
        near = lambda col: isinstance(col, list) and len(col) >= 3 and all(abs(a - b) < 0.08 for a, b in zip(col[:3], acc))  # noqa: E731
        try:
            byclip = {c["id"]: c for tr in self._project_json()["video_tracks"] for c in tr["items"]}
        except (FilmCraftError, OSError, ValueError, KeyError):
            return []
        spans = {}
        for e in graphic:
            c = byclip.get(e["clip"])
            if not c or e["role"] not in ("舞台组件", "插入镜头字卡", QUOTE_TRACK):
                continue
            for L in self._glist(e["clip"]):
                fx = L.get("effectIndex")
                ps = (c["effects"][fx].get("params") or {}) if fx is not None and fx < len(c.get("effects") or []) else {}
                val = lambda k: ((ps.get(k) or {}).get("value") or {})  # noqa: E731
                if L.get("kind") != "text":
                    continue
                t = L.get("text") or ""
                if val("fill").get("Bool") is not False and near(val("fill_color").get("Color")):
                    word = t
                else:
                    word = "".join(t[a:b] for a, b, _ in self._fill_spans(t, L.get("styles"), near))
                if not word:
                    continue
                w = vis.get((e["clip"], fx), (e["start_f"], e["end_f"]))
                if w:
                    spans.setdefault(e["clip"], (e, []))[1].append(w)
                    e.setdefault("_accent", word[:10])
        cuts = sorted({f for _, ws in spans.values() for w in ws for f in w})
        runs = []
        for a, b in zip(cuts, cuts[1:]):
            who = tuple(sorted(c for c, (_, ws) in spans.items() if any(w[0] <= a and b <= w[1] for w in ws)))
            if len(who) < 2:
                continue
            if runs and runs[-1][1] == a and runs[-1][2] == who:
                runs[-1][1] = b
            else:
                runs.append([a, b, who])
        return [((a, b), [spans[c][0] for c in who]) for a, b, who in runs if b - a >= 9]

    def check(self, focus=None):
        """分区、重叠、字幕长度、数字前后一致。focus：只查这些片段和别人的重叠（默认查本会话改过的）。
        new 是这次会话里新出的问题（会话开始时就有的不算）；clearance 是改过的元素离分区边、离同时出现的别的元素还有多少像素"""
        els = self.elements(refresh=True)
        graphic = [e for e in els if "layers" in e and e["role"] not in ("面板压暗",)]
        boxes = {e["clip"]: self._boxes(e) for e in graphic}
        fail, warn, keys = [], [], []

        def F(key, msg):
            fail.append(msg)
            keys.append((key, msg))

        def W(key, msg):
            warn.append(msg)
            keys.append((key, msg))
        for e in graphic:
            zs = ROLE_ZONES.get(e["role"])
            for b in boxes[e["clip"]]:
                x0, y0, x1, y1 = b["box"]
                if zs:
                    out = min(max(z[0] - x0, z[1] - y0, x1 - z[2], y1 - z[3], 0) for z in (ZONES[n] for n in zs))
                    if out > ZONE_TOL:
                        F(("出分区", e["clip"], b["layer"]), f"出分区 {out:.0f}px：{e['id']} {e['role']}「{b['label']}」应在{'/'.join(zs)}内（容差 {ZONE_TOL}px）")
                sb = ZONES["字幕带"]
                if e["role"] != "字幕" and x0 < sb[2] and x1 > sb[0] and y0 < sb[3] and y1 > sb[1]:
                    F(("压字幕带", e["clip"], b["layer"]), f"压到字幕带：{e['id']} {e['role']}「{b['label']}」")
            if e["role"] == "字幕":
                for L in e["layers"]:
                    n = self.chars(L.get("text"))
                    if n > SUB_MAX:
                        F(("字幕太长", e["clip"], L["layer"]), f"字幕太长 {n} 字（16:9 ≤{SUB_MAX}，标点和空格不算）：{e['id']}「{L['text']}」")
        for e in graphic:   # 字出了贴身的框（标签胶囊、金句条底）
            bx = self._layer_boxes(e["clip"], cached=True)
            texts = [(n, b["box"]) for n, b in bx.items() if b["kind"] == "text"]
            shapes = [(n, b["box"]) for n, b in bx.items() if b["kind"] != "text"]
            for n, tb in texts:
                area = (tb[2] - tb[0]) * (tb[3] - tb[1])
                cands = []
                for m_, sb in shapes:
                    ix, iy = min(tb[2], sb[2]) - max(tb[0], sb[0]), min(tb[3], sb[3]) - max(tb[1], sb[1])
                    if ix > 0 and iy > 0 and area and ix * iy >= 0.5 * area and (sb[2] - sb[0]) <= 3 * (tb[2] - tb[0]) + 200:
                        cands.append(((sb[2] - sb[0]) * (sb[3] - sb[1]), sb))
                if cands:
                    sb = min(cands)[1]
                    over = max(sb[0] - tb[0], tb[2] - sb[2])
                    if over > 2:
                        label = next((L.get("text") for L in e["layers"] if L["layer"] == n), "")
                        F(("字出框", e["clip"], n), f"字出框 {over:.0f}px：{e['id']}「{label}」比底下的框宽，要撑宽框或缩字")
        seq_json = None
        for e in graphic:   # 数字卡到卡片结束都没滚到目标值：画面上从来看不到这个数
            for L in e["layers"]:
                if (L.get("name") or "").startswith("数字 ") and L.get("effectIndex") is not None:
                    seq_json = seq_json or self._project_json()
                    kfs = next(((c["effects"][L["effectIndex"]]["params"].get("text") or {}).get("keyframes") or []
                                for tr in seq_json["video_tracks"] for c in tr["items"] if c["id"] == e["clip"]), [])
                    last = (kfs[-1]["value"].get("Text") if kfs else None)
                    if last and last != L["name"][3:]:
                        # 键带上目标值：改了目标以后停不到是新问题，要报给刚改它的 agent（原来就停不到旧目标不算；
                        # 12-02 Windows 桌面版实测：9500亿 → 9600亿 以后这条被当成原来就有的藏起来，agent 没去 land）
                        W(("停不到目标值", e["clip"], L["name"]), f"数字卡停不到目标值：{e['id']} 目标 {L['name'][3:]}，卡片结束时只滚到 {last}"
                                                        f"（set_number 加 land=true 可以让它在结束前滚到位）")
                    elif last:
                        c0 = next(c for tr in seq_json["video_tracks"] for c in tr["items"] if c["id"] == e["clip"])
                        hit = next((k for k in kfs if k["value"].get("Text") == last), None)
                        f_hit = round(self._exact(c0, hit["time"])) if hit else None
                        if f_hit is not None and (e["end_f"] - OUT_F - f_hit) < round(0.4 * FPS):
                            W(("到位停太短", e["clip"]), f"数字到位后停得太短：{e['id']} {f_hit / FPS:.2f} 秒才滚到 {last}，"
                                                         f"{(e['end_f'] - OUT_F) / FPS:.2f} 秒卡片就开始淡出（不到 0.4 秒）；让数字早点滚（shift_animation）或把卡片放长")
        targets = set(focus) if focus else set(self.touched)
        vis = self._visible() if targets else {}

        def window(e, b):
            return vis.get((e["clip"], b["fx"]), (e["start_f"], e["end_f"]))
        clear = []
        for e in graphic:
            if e["clip"] not in targets:
                continue
            near = None
            for o in graphic:
                if o["clip"] == e["clip"] or o["start_f"] >= e["end_f"] or o["end_f"] <= e["start_f"]:
                    continue
                for a in boxes[e["clip"]]:
                    for b in boxes[o["clip"]]:
                        wa, wb = window(e, a), window(o, b)
                        if not wa or not wb or min(wa[1], wb[1]) - max(wa[0], wb[0]) <= OVERLAP_MIN_F:   # 不同时看得见，或只是叠化那几帧
                            continue
                        ix = min(a["box"][2], b["box"][2]) - max(a["box"][0], b["box"][0])
                        iy = min(a["box"][3], b["box"][3]) - max(a["box"][1], b["box"][1])
                        gap = max(-ix, -iy)
                        if near is None or gap < near[0]:
                            near = (gap, o, b)
                        if ix <= 0 or iy <= 0:
                            continue
                        small = min((a["box"][2] - a["box"][0]) * (a["box"][3] - a["box"][1]), (b["box"][2] - b["box"][0]) * (b["box"][3] - b["box"][1]))
                        if small > 0 and ix * iy / small > OVERLAP_MAX:
                            F(("重叠",) + tuple(sorted([(e["clip"], a["layer"]), (o["clip"], b["layer"])])),
                              f"重叠 {ix * iy / small:.0%}：{e['id']}「{a['label']}」和 {o['id']} {o['role']}「{b['label']}」"
                              f"（{max(wa[0], wb[0]) / FPS:.2f}–{min(wa[1], wb[1]) / FPS:.2f} 秒同时看得见）")
            bs = boxes[e["clip"]]
            if bs:
                ub = (min(b["box"][0] for b in bs), min(b["box"][1] for b in bs), max(b["box"][2] for b in bs), max(b["box"][3] for b in bs))
                item = {"element": e["id"], "box": [round(v) for v in ub]}
                zs = ROLE_ZONES.get(e["role"])
                if zs:
                    item["zone"] = "/".join(zs)
                    item["zone_margin_px"] = round(min(max(min(b["box"][0] - z[0], b["box"][1] - z[1], z[2] - b["box"][2], z[3] - b["box"][3])
                                                           for z in (ZONES[n] for n in zs)) for b in bs))   # 每一块离它所在分区的边
                if near:
                    item["nearest"] = {"element": near[1]["id"], "label": near[2]["label"], "gap_px": round(near[0])}   # 负数是叠在一起的像素
                clear.append(item)
        for e in graphic:
            for L in e["layers"]:
                if not (L.get("name") or "").startswith("数字 "):
                    continue
                m = NUM_RE.search(L["name"][3:])
                if not m:
                    continue
                said = [(x.group(1), x.group(2)) for s_ in els if s_["role"] == "字幕" and s_["start_f"] < e["end_f"] and s_["end_f"] > e["start_f"]
                        for Ls in s_.get("layers", []) for x in NUM_RE.finditer(Ls.get("text") or "") if x.group(2) == m.group(2)]
                if said and (m.group(1), m.group(2)) not in said:
                    W(("数字对不上", e["clip"]), f"数字对不上：{e['id']} 数字卡是 {m.group(0)}，同时段字幕里是 {'、'.join(a + b for a, b in said)}")
        for (a_, b_), who in self._accent_overlaps(graphic, vis if targets else self._visible()):   # 一屏一个橙色主角（引擎 S）
            names = "、".join(f"{x['id']}「{x['_accent']}」" for x in who)
            W(("多个橙色",) + tuple(sorted(x["clip"] for x in who)),
              f"舞台上同时 {len(who)} 个橙色主角 {a_ / FPS:.2f}–{b_ / FPS:.2f} 秒：{names}（引号里是橙色的字；一组画面一个橙色主角，"
              f"字幕里的重点词、形状上的装饰橙都不算。去掉其中一个的橙色用 emphasize clear=true，或者错开时间）")
        quotes = [x for x in els if x["role"] == QUOTE_TRACK]
        total_min = max((x["end_f"] for x in els), default=0) / FPS / 60
        if total_min > 0 and len(quotes) / total_min > 2.4:
            W(("金句条太密",), f"金句条太密：{len(quotes)} 条 / {total_min:.2f} 分钟 = {len(quotes) / total_min:.1f} 条/分（上限 2.4，"
                            f"mediar-koubo-overlays）")
        visq = None
        for q in quotes:   # 金句条和同屏的卡说同一句（第 0 步 D：金句条「谁赢谁输」压在目录卡第 3 项「谁赢谁输」下面）
            qt = QUOTE_NORM_RE.sub("", "".join(L.get("text") or "" for L in q.get("layers", [])))
            for e in els:
                if e["role"] not in ("舞台组件", "插入镜头字卡") or e["start_f"] >= q["end_f"] or e["end_f"] <= q["start_f"]:
                    continue
                for L in e.get("layers", []):
                    t = QUOTE_NORM_RE.sub("", L.get("text") or "")
                    if not (len(t) >= 2 and t == qt or len(t) >= 4 and t in qt):
                        continue
                    visq = self._visible() if visq is None else visq
                    a_, b_ = visq.get((e["clip"], L.get("effectIndex"))) or (e["start_f"], e["end_f"])
                    a_, b_ = max(a_, q["start_f"]), min(b_, q["end_f"])
                    if a_ < b_:
                        W(("金句条重复", q["clip"], e["clip"]),
                          f"金句条和卡上的字重复：{q['id']}「{qt}」和 {e['id']} {e['role']}「{L['text']}」{a_ / FPS:.2f}–{b_ / FPS:.2f} 秒同时在画面上。"
                          f"金句条换一句这一段的判断（不重复卡上的项），或者问创作者要不要删掉（delete_element）")
                        break
        for x in clear:
            g = (x.get("nearest") or {}).get("gap_px")
            if g is not None and 0 <= g < 8:
                W(("挨得太近", x["element"], x["nearest"]["element"]),
                  f"挨得太近：{x['element']} 和 {x['nearest']['element']}「{x['nearest']['label']}」只隔 {g} px（不算重叠，但看着挤；挪开 12 px 以上）")
        subs = sorted((x for x in els if x["role"] == "字幕"), key=lambda x: x["start_f"])
        for a_, b_ in zip(subs, subs[1:]):   # 两条字幕之间空不到 0.35 秒会闪一下：接上
            gap = b_["start_f"] - a_["end_f"]
            if 0 < gap < round(0.35 * FPS):
                W(("字幕空当", a_["clip"]), f"字幕空当太短：{a_['id']} 和 {b_['id']} 之间空 {gap / FPS:.2f} 秒（不到 0.35 秒会闪一下；"
                                            f"retime {a_['id']} 的 end_s 改成 {b_['start_s']} 接上）")
        for e in subs:   # 重点色只盖住了一个数字的一半（「11」标橙，「月23号」没标）
            for L in self._glist(e["clip"]):
                t = L.get("text") or ""
                for a, b, _ in self._fill_spans(t, L.get("styles")):   # 按字色并成的段：引擎会在汉字段的字体边上把一段重点色切开
                    if 0 < b < len(t) and t[b - 1].isdigit() and (t[b].isdigit() or t[b] in "月日号年%亿万.") or \
                            0 < a < len(t) and t[a - 1].isdigit() and t[a].isdigit():
                        W(("重点截断", e["clip"], a), f"重点色只盖住了半个数：{e['id']}「{t}」里标的是「{t[a:b]}」（要标就标整个，比如日期、带单位的数）")
        fonts, bad, animated = self._fonts(), {}, None
        for e in graphic:
            gl = None
            for L in e["layers"]:
                f = fonts.get((e["clip"], L["layer"]), "Inter")
                if not self._no_cjk(f) or not any(HAN_RE.match(ch) for ch in (L.get("text") or "")):
                    continue
                animated = self._animated_text_layers() if animated is None else animated
                if (e["clip"], L.get("effectIndex")) in animated:
                    continue
                gl = gl if gl is not None else {x["layer"]: x.get("styles") or [] for x in self._glist(e["clip"])}
                if self._han_uncovered(L.get("text"), gl.get(L["layer"]), lambda x: not self._no_cjk(x)):
                    bad.setdefault((e["role"], f), []).append(e["id"])
        for (role, f), ids in sorted(bad.items()):
            u = list(dict.fromkeys(ids))
            W(("中文字体", role, f), f"中文用了没有中文字形的字体 {f}：{role} {len(u)} 个（{'、'.join(u[:4])}{'…' if len(u) > 4 else ''}）。"
                                    f"FilmCraft 会拿日文字体 BIZ UDPGothic 画大部分字（骨、直、角是日文写法），简体才有的字（这、们、说…）"
                                    f"落到 Noto Sans CJK SC 常规体，粗体时这些字明显偏细。统一改成 {CJK_FONT}："
                                    f"set_style role=\"{role}\" font=\"{CJK_FONT}\" cjk_only=true（只给汉字设，数字、英文、标点不动；"
                                    f"role=\"全部\" 一步改全片）")
        for t in self._caption_tracks():   # FilmCraft 新建字幕轨的样式出厂是 Inter
            f = (t.get("style") or {}).get("font") or "Inter"
            if self._no_cjk(f) and self._cap_cjk(t):
                W(("中文字体", "字幕轨", t.get("id"), f), f"中文用了没有中文字形的字体 {f}：字幕轨 {t.get('label') or t.get('id')}「{t.get('name')}」"
                                                    f"（FilmCraft 新建字幕轨的字体出厂就是 Inter，会拿日文字体画大部分字、简体才有的字用常规体）。"
                                                    f"改成 {CJK_FONT}：set_style role=\"字幕轨\" font=\"{CJK_FONT}\"（role=\"全部\" 连图层一起改）")
        for p in (x for x in els if x["role"] == "面板压暗"):   # 删卡时留下的空底板
            dur = p["end_f"] - p["start_f"]
            cov = sum(max(0, min(p["end_f"], x["end_f"]) - max(p["start_f"], x["start_f"])) for x in els
                      if x["role"] in ("舞台组件", "插入镜头字卡", "插入镜头"))
            if dur > 0 and cov < 0.5 * dur:
                W(("空底板", p["clip"]), f"空底板：{p['id']} 面板压暗 {p['start_s']}–{p['end_s']} 秒，下面没有舞台卡（删卡时留下的？）："
                                        f"补一张卡，或者 delete_element 删掉它")
        for e in els:   # 占位字：换成真的再发
            for L in e.get("layers", []):
                t = L.get("text") or ""
                if PLACEHOLDER_RE.search(t):
                    W(("占位字", e["clip"], L["layer"]), f"占位字：{e['id']} {e['role']}「{t[:20]}」还是占位，问到真的以后用 set_text 换掉，换之前这版不能发")
        self._rhythm(els, W)
        stage = sorted((x for x in els if x["role"] == "舞台组件"), key=lambda x: x["start_f"])
        src = [x for x in els if x["role"] == "来源角标"]
        cuts = {x["start_f"] for x in src} | {x["end_f"] for x in src}
        for a_, b_ in zip(stage, stage[1:]):   # 两个舞台相接的地方，来源行也该在同一刻换（A 路版式：每个舞台一条来源行）
            f = b_["start_f"]
            if a_["end_f"] == f and not any(abs(f - c) <= 1 for c in cuts) and any(x["start_f"] < f < x["end_f"] for x in src):
                W(("来源不同步", b_["clip"]), f"舞台和来源行不同步：{f / FPS:.2f} 秒换到 {b_['id']}「{self._label(b_)}」，来源行没在这一刻换"
                                             f"（retime 舞台时默认会带上来源行；对不上要么挪来源行，要么确认来源确实一样）")
        out = {"fail": fail, "warn": warn, "ok": not fail}
        self._last_keys = {k for k, _ in keys}
        self._last_issues = list(keys)
        if self._qa_base is not None:
            out["new"] = [m for k, m in keys if k not in self._qa_base]
            out["pre_existing"] = len(keys) - len(out["new"])
        if clear:
            clear.sort(key=lambda x: min(x.get("zone_margin_px", 9999), (x.get("nearest") or {}).get("gap_px", 9999)))
            out["clearance"] = clear[:6]
            margins = [x["zone_margin_px"] for x in clear if "zone_margin_px" in x]
            if margins:
                out["zone_margin_min_px"] = min(margins)
            if len(clear) > 6:
                out["clearance_note"] = f"只列离边、离旁边元素最紧的 6 个（改过的元素一共 {len(clear)} 个）"
        return out

    # ------------------------------------------------------------ 技能
    def overview(self, role=None):
        els = []
        vis = None
        for e in self.elements(refresh=True):
            if role is not None and e["role"] != role:
                continue
            b = self.brief(e)
            if "layers" in e:   # 标了橙色的字（字幕的重点词、卡片上的主角），不用逐条 inspect
                vis = vis if vis is not None else self._visible()
                words = sorted({w for f in (e["start_f"], (e["start_f"] + e["end_f"]) // 2, e["end_f"] - 1) for w in self._orange_words(e, f, vis)})
                if words:
                    b["orange"] = words
            els.append(b)
        roles = {}
        for e in self.elements():
            roles[e["role"]] = roles.get(e["role"], 0) + 1
        out_ov = {"duration_s": max((e["end_s"] for e in self.elements()), default=0), "counts": roles, "elements": els}
        try:
            cl = self.fc.run("captions.list") or {}
            ctracks = [
                {
                    "track": t.get("id", t.get("track")),
                    "name": t.get("name") or "字幕轨",
                    "count": len(t.get("captions") or []),
                    "sample": [
                        {"text": c.get("text"), "start_s": round(float(c.get("start", 0)) / TICKS, 3), "end_s": round(float(c.get("end", 0)) / TICKS, 3)}
                        for c in (t.get("captions") or [])[:5]
                    ],
                }
                for t in (cl.get("tracks") or [])
                if t.get("captions")
            ]
            if ctracks:
                out_ov["caption_tracks"] = ctracks
        except Exception:
            pass
        return out_ov

    def find(self, text):
        hits = []
        for e in self.elements():
            for L in e.get("layers", []):
                if L.get("text") and text in L["text"] or (L.get("name") and text in L["name"]):
                    hit = self.brief(e) | {"layer": L["layer"], "layer_text": L.get("text"), "layer_name": L.get("name")}
                    if L.get("effectIndex") is not None:
                        w = self._visible().get((e["clip"], L["effectIndex"]))
                        if w:
                            hit["layer_visible_s"] = [round(w[0] / FPS, 3), round(w[1] / FPS, 3)]   # 这一层什么时候看得见（淡入以后、淡出以前）
                    hits.append(hit)
        return {"query": text, "matches": hits}

    def _text_layer(self, e, layer=None, contains=None):
        layers = e.get("layers") or []
        if layer is not None:
            hit = [L for L in layers if L["layer"] == layer]
        elif contains:
            hit = [L for L in layers if L.get("text") and contains in L["text"]]
        else:
            hit = layers[:1]
        if not hit:
            raise SkillError(f"{e['id']} 里找不到要改的文字图层（layer={layer}，包含「{contains}」）")
        return hit[0]

    def _layer_boxes(self, clip, cached=False):
        out = {}
        for L in (self._glist(clip) if cached else self.fc.run("graphics.list", clip=clip)["layers"]):
            if L.get("quad"):
                xs, ys = [p[0] for p in L["quad"]], [p[1] for p in L["quad"]]
                out[L["layer"]] = {"kind": L.get("kind"), "box": (min(xs), min(ys), max(xs), max(ys))}
        return out

    @staticmethod
    def _tight(shape, text):
        """贴身的框：框把字整个包住、左右留白不超过 90 px（标签胶囊、金句条）；整张大卡片不算"""
        sb, tb = shape, text
        inside = sb[0] - 2 <= tb[0] and tb[2] <= sb[2] + 2 and sb[1] - 2 <= tb[1] and tb[3] <= sb[3] + 2
        pad = ((sb[2] - sb[0]) - (tb[2] - tb[0])) / 2
        return inside and pad <= 90, pad

    STYLE_KEYS = {"font", "font_style", "size", "stroke", "stroke2", "stroke_width", "stroke2_width", "stroke_type", "stroke2_type", "fill",
                  "stroke_color", "stroke2_color", "faux_bold", "faux_italic", "underline", "strikethrough", "tracking", "baseline_shift", "caps"}

    @staticmethod
    def _occurrences(text, find):
        out, i = [], text.find(find) if find else -1
        while i >= 0:
            out.append(i)
            i = text.find(find, i + len(find))
        return out

    @staticmethod
    def _map_pos(x, occ, lf, lt, end):
        """旧字里的位置 x 映射到把 occ 处（每处长 lf）都换成长 lt 的字以后的位置。落在换掉的那段里面的：
        区间起点映射到新换上的字的开头，区间终点映射到它的结尾（盖住换掉那段的样式挪到新换上的字上）"""
        shift = 0
        for p in occ:
            if x >= p + lf:
                shift += lt - lf
            elif x > p:
                return p + shift + (lt if end else 0)
        return x + shift

    def _restore_styles(self, clip, layer, old, new, styles, find=None, text=None):
        """graphics.setText 会把整层的字符样式清掉（0.20.1 实测：「老黄」的橙色改字后没了）。按改动把原来的样式挪到新字上：
        换一段字（find → text，每处都换）时，换掉那段之前的不动、之后的平移，盖住换掉那段的挪到新换上的字上；
        整句替换时，原来标了样式的词在新句里还有就照样标上，没有的报回去"""
        restored, dropped = [], []
        occ = self._occurrences(old, find) if find else []
        for st in styles:
            s, t = st.get("start", 0), st.get("end", len(old))
            if occ:
                ns, ne = self._map_pos(s, occ, len(find), len(text), False), self._map_pos(t, occ, len(find), len(text), True)
            else:
                w = old[s:t]
                i = new.find(w) if w else -1
                if i < 0:
                    dropped.append(w)
                    continue
                ns, ne = i, i + len(w)
            ns, ne = max(0, ns), min(len(new), ne)
            style = {k: v for k, v in st.items() if k in self.STYLE_KEYS and v is not None}
            if ne <= ns or not style:
                dropped.append(old[s:t])
                continue
            self.fc.run("graphics.setCharStyle", clip=clip, layer=layer, start=ns, end=ne, style=style)
            restored.append({"range": [ns, ne], "text": new[ns:ne]})
        return restored, dropped

    def _layer_now(self, clip, layer):
        return next(x for x in self.fc.run("graphics.list", clip=clip)["layers"] if x["layer"] == layer)

    def _fonts(self):
        """每层字设的字体 {(片段, 层号): 字体名}；工程里没写的按 FilmCraft 默认的 Inter 算"""
        seq = self._project_json()
        byclip = {c["id"]: c for tr in seq["video_tracks"] for c in tr["items"]}
        out = {}
        for e in self.elements():
            fx = (byclip.get(e["clip"]) or {}).get("effects") or []
            for L in e.get("layers", []):
                i = L.get("effectIndex")
                p = (fx[i].get("params") or {}).get("font") if isinstance(i, int) and 0 <= i < len(fx) else None
                v = self._val(p["value"]) if isinstance(p, dict) and "value" in p else None
                out[(e["clip"], L["layer"])] = v.strip() if isinstance(v, str) and v.strip() else "Inter"
        return out

    @staticmethod
    def _no_cjk(font):
        """这个字体没有中文字形（FilmCraft 内置的 Inter、JetBrains Mono、Noto Serif）"""
        return (font or "Inter").strip().lower() in NO_CJK_FONTS

    def _cjk_font(self):
        """新建的中文层用什么字体：工程里的中文层已经用了带中文的字体就跟着用最多的那个，不然用 Noto Sans CJK SC"""
        fonts, count = self._fonts(), {}
        for e in self.elements():
            styles = {x["layer"]: x.get("styles") or [] for x in self._glist(e["clip"])} if e.get("layers") else {}
            for L in e.get("layers", []):
                f = fonts.get((e["clip"], L["layer"]))
                if f and not self._no_cjk(f) and any(is_cjk_char(ch) for ch in (L.get("text") or "")):
                    count[f] = count.get(f, 0) + 1
                for st in styles.get(L["layer"], []):   # 汉字段单独设的字体
                    if st.get("font") and not self._no_cjk(st["font"]):
                        count[st["font"]] = count.get(st["font"], 0) + 1
        return max(count, key=count.get) if count else CJK_FONT

    def _caption_tracks(self):
        """FilmCraft 原生字幕轨（C 轨）：[{id, label, name, style, captions}]；引擎不认这个命令就当没有"""
        try:
            return (self.fc.run("captions.list") or {}).get("tracks") or []
        except FilmCraftError:
            return []

    @staticmethod
    def _cap_cjk(t):
        return any(is_cjk_char(ch) for c in t.get("captions") or [] for ch in (c.get("text") or ""))

    @staticmethod
    def _fill_spans(text, styles, pred=lambda col: True):
        """字符样式里的字色按位置并成连续的段 [(起, 止, 颜色)]：引擎会在别的样式边上把一段重点色切开（比如汉字段单独设了字体，
        「9500亿」的橙色会切成「9500」和「亿」两段），按一段段看会把一个重点当成两个、当成只标了半个数"""
        n = len(text or "")
        col = [None] * n
        for st in styles or []:
            f = st.get("fill")
            if f is not None and pred(f):
                for i in range(max(0, st.get("start", 0)), min(n, st.get("end", n))):
                    col[i] = tuple(f) if isinstance(f, list) else f
        spans, i = [], 0
        while i < n:
            if col[i] is None:
                i += 1
                continue
            j = i
            while j < n and col[j] == col[i]:
                j += 1
            spans.append((i, j, col[i]))
            i = j
        return spans

    @staticmethod
    def _han_uncovered(text, styles, ok, punct=False):
        """汉字（punct 时连全角标点）里没被字符样式写上「ok(字体) 为真」的字体的位置"""
        cover = set()
        for st in styles or []:
            if st.get("font") and ok(st["font"]):
                cover.update(range(st.get("start", 0), st.get("end", len(text))))
        want = (lambda ch: HAN_RE.match(ch) or FW_PUNCT_RE.match(ch)) if punct else HAN_RE.match
        return [i for i, ch in enumerate(text or "") if want(ch) and i not in cover]

    def _animated_text_layers(self):
        """字有关键帧的层 {(片段, effectIndex)}（数字卡滚动）：字一直在变，没法按位置给汉字设字体"""
        out = set()
        for tr in self._project_json()["video_tracks"]:
            for c in tr["items"]:
                for i, fx in enumerate(c.get("effects") or []):
                    t = (fx.get("params") or {}).get("text") if isinstance(fx, dict) else None
                    if isinstance(t, dict) and t.get("keyframes"):
                        out.add((c["id"], i))
        return out

    def _apply_cjk(self, clip, layer, font, text=None, styles=None, cur=None, punct=False):
        """给一层字用上中文字体：全是汉字就整层写字体；混着数字、英文、标点就只给还没写上这个字体的汉字段加字符样式（数字、英文、标点
        不变样，也不走合成粗体出尖刺的那条路）。punct：常规体的层（来源行、出处小字）不合成粗体，全角标点「：」「｜」也划进中文段，
        不然 Inter 把它画成半角的窄冒号（第七轮复测）。返回 "layer" / "runs" / None（没有要改的）"""
        if text is None or styles is None:
            now = self._layer_now(clip, layer)
            text, styles = now.get("text") or "", now.get("styles") or []
        if not any(HAN_RE.match(ch) for ch in text):
            return None
        if all(HAN_RE.match(ch) for ch in text):
            if cur == font:   # 已经是这个字体：不再写一遍（官方版没有撤销分组，每写一层占一步）
                return None
            self.fc.run("graphics.set", clip=clip, layer=layer, props={"font": font})
            return "layer"
        runs = []
        for i in self._han_uncovered(text, styles, lambda f: f == font, punct):
            if runs and runs[-1][1] == i:
                runs[-1][1] = i + 1
            else:
                runs.append([i, i + 1])
        for a, b in runs:
            self.fc.run("graphics.setCharStyle", clip=clip, layer=layer, start=a, end=b, style={"font": font})
        return "runs" if runs else None

    def _keep_cjk_runs(self, clip, layer, styles0):
        """改字、拆并、取消重点以后：原来汉字段单独写了中文字体的，新字里没盖住的汉字补上（FilmCraft 改字会清掉字符样式）"""
        f = next((st["font"] for st in styles0 or [] if st.get("font") and not self._no_cjk(st["font"])), None)
        return self._apply_cjk(clip, layer, f) if f else None

    def _hugging(self, clip, layer):
        """贴身包着这层字的框（标签胶囊、金句条底）：[(层号, 框, 左右留白)]"""
        bx = self._layer_boxes(clip)
        tb = bx[layer]["box"]
        return [(n, b["box"], self._tight(b["box"], tb)[1]) for n, b in bx.items() if b["kind"] != "text" and self._tight(b["box"], tb)[0]]

    def _refit(self, clip, layer, hugging):
        """字的宽度变了：贴身的框按原来的留白一起撑宽或收窄（FilmCraft 不会按内容宽度排版）"""
        fitted = []
        if not hugging:
            return fitted
        tb = self._layer_boxes(clip)[layer]["box"]
        for n, sb, pad in hugging:
            w = round(tb[2] - tb[0] + 2 * pad)
            if abs(w - (sb[2] - sb[0])) > 1:
                self.fc.run("graphics.set", clip=clip, layer=n, props={"size": [w, round(sb[3] - sb[1])]})
                fitted.append({"layer": n, "width": [round(sb[2] - sb[0]), w]})
        return fitted

    def _write_text(self, clip, layer, old, new, find=None, text=None):
        """改一层的字，改完把被清掉的字符样式补回去、贴身的框跟着撑宽收窄。返回 (撑过的框, 保住的样式, 丢掉的样式)"""
        hugging = self._hugging(clip, layer)
        styles0 = self._layer_now(clip, layer).get("styles") or []
        self.fc.run("graphics.setText", clip=clip, layer=layer, text=new)
        kept, dropped = [], []
        if styles0 and not (self._layer_now(clip, layer).get("styles") or []):
            kept, dropped = self._restore_styles(clip, layer, old, new, styles0, find, text)
        self._keep_cjk_runs(clip, layer, styles0)
        return self._refit(clip, layer, hugging), kept, dropped

    def set_text(self, element, text, layer=None, replace=None):
        """改字；replace 给了就只把图层里的这段字（每处）换成 text。字变长变短时贴身的框跟着撑宽收窄；
        原来的重点色等字符样式按改动挪到新字上（FilmCraft 改字时会清掉）"""
        e = self.resolve(element)
        L = self._text_layer(e, layer, replace)
        old = L["text"]
        new = old.replace(replace, text) if replace else text
        res = {}

        def go():
            res["fitted"], res["kept"], res["dropped"] = self._write_text(e["clip"], L["layer"], old, new, replace, text if replace else None)
        r = self._mutate(f"改字 {e['id']}", go, clip=e["clip"])
        got = self._text_layer(self.resolve(e["id"]), L["layer"])["text"]
        out = r | {"element": e["id"], "layer": L["layer"], "before": old, "after": got, "fitted_boxes": res["fitted"], "ok": got == new}
        if e["role"] == "字幕" and got != old:
            out["voice_note"] = "字幕的字改了：换了词、读音变了的，配音里念的还是原来的，要么重录这句，要么跟创作者确认不一致没关系；只是写法变了（「百分之三十一」→「31%」）、读音不变的不用管"
        if res["kept"]:
            out["styles_kept"] = res["kept"]
        if res["dropped"]:
            out["styles_dropped"] = res["dropped"]   # 原来标了重点的词新句里没有了：要的话用 emphasize 重新标
        return out

    def emphasize(self, element, word, layer=None, color=ACCENT, clear=False):
        """把一个词标成重点色；clear=true 时把这个词上的重点色（字符样式）去掉，回到这一层本来的颜色"""
        e = self.resolve(element)
        L = self._text_layer(e, layer, word)
        a = L["text"].index(word)
        before = [x for x in self.fc.run("graphics.list", clip=e["clip"])["layers"] if x["layer"] == L["layer"]][0].get("styles")
        if clear and not before:
            raise SkillError(f"{e['id']}「{L['text']}」本来就没有标重点")
        args = {"style": {}, "clear": True} if clear else {"style": {"color": color}}

        def go():
            self.fc.run("graphics.setCharStyle", clip=e["clip"], layer=L["layer"], start=a, end=a + len(word), **args)
            if clear:   # clear 会把这段的字体样式一起清掉：汉字段原来单独写了中文字体的补回去
                self._keep_cjk_runs(e["clip"], L["layer"], before)
        r = self._mutate(f"{'取消重点' if clear else '标重点'} {e['id']}「{word}」", go, clip=e["clip"])
        styles = [x for x in self.fc.run("graphics.list", clip=e["clip"])["layers"] if x["layer"] == L["layer"]][0].get("styles")
        covered = any(st.get("start", 0) < a + len(word) and st.get("end", 10 ** 9) > a and st.get("fill") for st in styles or [])
        return r | {"element": e["id"], "word": word, "range": [a, a + len(word)], "styles_before": before, "styles": styles,
                    "ok": (not covered) if clear else (bool(styles) and styles != before)}

    def _project_json(self):
        """存一份临时副本读回 JSON（graphics.list 不给关键帧）。用 file.saveCopy：不改工程路径、不清「没存」标记，
        桌面版里人的工程文件一个字节都不动。按 (修订号, 当前序列) 缓存：一次质检要读好几遍"""
        info = self._project_info()
        key = (info.get("revision"), info.get("activeSequence"))
        if key[0] is not None and key == self._pj_key and self._pj is not None:
            return self._pj
        fd, tmp = tempfile.mkstemp(suffix=".fcproj")
        os.close(fd)
        try:
            self.fc.run("file.saveCopy", path=tmp.replace("\\", "/"))
            with open(tmp, encoding="utf-8") as f:
                d = json.load(f)
        finally:
            os.remove(tmp)
        sid = str(d["view"]["active_sequence"])
        self._pj, self._pj_key = d["project"]["items"][sid]["kind"]["Sequence"], key
        self._doc = d
        return self._pj

    def _visible(self):
        """每个图层真正看得见的帧区间：按不透明度关键帧算（>1% 算看得见）；没有关键帧就是整个片段"""
        vis = {}
        for tr in self._project_json()["video_tracks"]:
            for c in tr["items"]:
                c0, c1 = round(c["start"] / TPF), round((c["start"] + c["duration"]) / TPF)
                for i, eff in enumerate(c.get("effects", [])):
                    kfs = (eff.get("params", {}).get("opacity") or {}).get("keyframes") or []
                    if not kfs:
                        continue
                    pts = [(round(self._exact(c, k["time"])), list(k["value"].values())[0]) for k in sorted(kfs, key=lambda k: k["time"])]
                    on = [f for f, v in pts if v > 1]
                    if not on:
                        vis[(c["id"], i)] = None
                        continue
                    k = next(j for j, (f, v) in enumerate(pts) if v > 1)
                    f0 = pts[k - 1][0] + 1 if k > 0 else pts[k][0]   # 入场从上一个 0 关键帧开始，下一帧就看得见
                    later_off = [f for f, v in pts if f > on[-1] and v <= 1]
                    vis[(c["id"], i)] = (max(c0, f0), later_off[0] if later_off else c1)
        return vis

    def _text_keyframes(self, clip, effect_index):
        for tr in self._project_json()["video_tracks"]:
            for c in tr["items"]:
                if c["id"] == clip:
                    p = c["effects"][effect_index]["params"]["text"]
                    return c["start"], p.get("keyframes", [])
        raise SkillError(f"工程里找不到片段 {clip}")

    @staticmethod
    def _merged(steps):
        """同一层连着的 graphics.set 并成一步撤销历史：每组第一步 begin、后面 merge（0.20.1 实测数字卡 59 个关键帧 + 改名
        从 60 步变成 2 步，撤这 2 步和原来一模一样；不同片段之间并不起来）。先按片段、层稳定排序，关键帧的先后不影响结果"""
        out, prev = [], None
        for st in sorted(steps, key=lambda st: (st["id"] != "graphics.set", st["params"].get("clip") or 0, st["params"].get("layer") or 0)):
            key = (st["id"], st["params"].get("clip"), st["params"].get("layer"))
            params = dict(st["params"])
            if st["id"] == "graphics.set":
                params["merge" if key == prev else "begin"] = True
            out.append({"id": st["id"], "params": params})
            prev = key
        return out

    @staticmethod
    def _parse_num(value):
        """数字卡的值拆成 (前缀, 数, 小数位, 单位)：「9600亿」「+31.4%」「$1.2万亿」"""
        m = re.fullmatch(r"([^\d]*?)(\d+(?:\.\d+)?)(.*)", (value or "").strip())
        if not m:
            raise SkillError(f"数字卡的值要有一个数，前面可以带 + 或 $，后面跟单位，比如 9600亿、+31.4%；收到「{value}」")
        return m.group(1), float(m.group(2)), len(m.group(2).split(".")[1]) if "." in m.group(2) else 0, m.group(3)

    @staticmethod
    def _fmt(x, dec):
        return f"{x:.{dec}f}" if dec else str(int(round(x)))

    def set_number(self, element, value, land=False, hold_s=0.5):
        """数字卡改目标值：按原来的滚动曲线（每帧一个关键帧）等比例重写，时间、缓动、帧数都不变。
        land=True：原来的曲线到卡片结束还没滚完时，改成在结束前 hold_s 秒按三次缓出滚到位（关键帧时间不动，只改值）"""
        e = self.resolve(element)
        layers = self.fc.run("graphics.list", clip=e["clip"])["layers"]
        nums = [L for L in layers if (L.get("name") or "").startswith("数字 ")]
        if not nums:
            raise SkillError(f"{e['id']} 不是数字卡（没有名字以「数字 」开头的图层）")
        L = nums[0]
        _, old_goal, _, _ = self._parse_num(L["name"][3:])
        pre, new_goal, dec, suf = self._parse_num(value)
        start, kfs = self._text_keyframes(e["clip"], L["effectIndex"])
        if not kfs:
            raise SkillError(f"{e['id']} 的数字图层没有滚动关键帧")
        steps = []
        fr_k = [round((start + k["time"]) / TPF) for k in kfs]   # 每个关键帧在时间线上的帧
        stop = e["end_f"] - OUT_F - round(hold_s * FPS)          # 到位后停 hold_s 秒，再留出舞台最后 0.30 秒的淡出
        m = max([i for i, f in enumerate(fr_k) if f <= stop], default=-1)
        landing = land and m >= 10
        for i, k in enumerate(kfs):
            if landing:
                x = new_goal if i >= m else new_goal * (1 - (1 - i / m) ** 3)
            else:
                v = k["value"].get("Text") or k["value"].get("String") or "0"
                try:
                    x = self._parse_num(v)[1] * new_goal / old_goal if old_goal else new_goal
                except SkillError:
                    x = 0
            steps.append({"id": "graphics.set", "params": {"clip": e["clip"], "layer": L["layer"], "time": start + k["time"],
                                                            "keyframe": True, "props": {"text": f"{pre}{self._fmt(x, dec)}{suf}"}}})
        steps.append({"id": "graphics.set", "params": {"clip": e["clip"], "layer": L["layer"], "props": {"name": "数字 " + value}}})

        def go():
            res = self.fc.batch(self._merged(steps))
            if res.get("failed"):
                raise SkillError(f"改数字有 {res['failed']} 步失败：{json.dumps(res, ensure_ascii=False)[:600]}")
        if land and not landing:
            raise SkillError(f"{e['id']} 的数字 {fr_k[0] / FPS:.2f} 秒才开始滚，离卡片淡出（{(e['end_f'] - OUT_F) / FPS:.2f} 秒）太近，"
                             f"留不出滚动加到位后停 {hold_s} 秒的时间；先用 shift_animation 让数字早点出，或者 retime 把卡片放长")
        what = (f"改数字 {e['id']} {L['name'][3:]} → {value}" if value != L["name"][3:] else f"数字卡 {e['id']} {value}") \
            + ("，在淡出前滚到位" if land else "")
        r = self._mutate(what, go, clip=e["clip"])
        _, after = self._text_keyframes(e["clip"], L["effectIndex"])
        vals = [k["value"].get("Text") for k in after]
        hit = next((i for i, v in enumerate(vals) if v == value), None)
        out = r | {"element": e["id"], "before": L["name"][3:], "after": value, "keyframes_before": len(kfs), "keyframes_after": len(after),
                   "first": vals[0], "last": vals[-1], "lands": hit is not None, "rolls_from_s": round(fr_k[0] / FPS, 3),
                   "fade_out_from_s": round((e["end_f"] - OUT_F) / FPS, 3), "ok": len(after) == len(kfs) and vals[0].endswith(suf)}
        if hit is not None:
            out["lands_at_s"] = round(fr_k[hit] / FPS, 3)
            out["holds_s"] = round((e["end_f"] - OUT_F - fr_k[hit]) / FPS, 2)   # 到位后到开始淡出，完整的数字亮多久
        return out

    def _quote_track(self):
        """金句条轨的编号（V 几）；还没有就是 None"""
        for ti, tr in enumerate(self.fc.inspect()["video"], 1):
            if tr.get("name") == QUOTE_TRACK:
                return ti
        return None

    def _free_y(self, f0, f1, w, h, want=760):
        """金句条（宽 w、高 h、水平居中）在 f0–f1 帧里放在哪个 y 不压到别的元素：从 want 往两边找，离别的框至少 12 px"""
        vis = self._visible()
        busy = []
        for e in self.elements():
            if "layers" not in e or e["role"] in ("字幕", "面板压暗") or e["end_f"] <= f0 or e["start_f"] >= f1:
                continue
            for b in self._boxes(e):
                win = vis.get((e["clip"], b["fx"]), (e["start_f"], e["end_f"]))
                if win and min(win[1], f1) - max(win[0], f0) > OVERLAP_MIN_F:
                    busy.append((b["box"], f"{e['id']}「{b['label']}」"))
        x0, x1 = 960 - w / 2, 960 + w / 2
        lo, hi = ZONES["舞台"][1] + h // 2, ZONES["舞台"][3] - h // 2
        hit = lambda y: [e for bx, e in busy if bx[0] < x1 + 12 and bx[2] > x0 - 12 and bx[1] < y + h / 2 + 12 and bx[3] > y - h / 2 - 12]  # noqa: E731
        if not hit(want):
            return want, []
        for d in range(2, hi - lo + 1, 2):
            for y in (want - d, want + d):
                if lo <= y <= hi and not hit(y):
                    return y, hit(want)
        return want, hit(want)

    def add_quote_bar(self, text, start_s, duration_s, highlight=None, y=None, dry_run=False):
        """金句条：深色圆角底 + 白字（重点词橙色），引擎 S 的节奏：0.30 秒淡入上移，最后 0.30 秒叠化出。
        放在单独的金句条轨上（第一次加时在最上面新开一条）；同一时间已经有金句条就拒绝：一屏只放一条金句条"""
        s, n = round(start_s * FPS), round(duration_s * FPS)
        e_f = s + n
        if n < MIN_F:
            raise SkillError(f"金句条至少 {MIN_F / FPS:.1f} 秒")
        total = max(x["end_f"] for x in self.elements())
        if s < 0 or e_f > total:
            raise SkillError(f"{start_s}–{start_s + duration_s} 秒超出了片子（0–{total / FPS:.3f} 秒）")
        busy = [x for x in self.elements() if x["role"] == QUOTE_TRACK and x["start_f"] < e_f and x["end_f"] > s]
        if busy:
            b = busy[0]
            raise SkillError(f"{b['start_s']}–{b['end_s']} 秒已经有金句条 {b['id']}「{self._label(b)}」，一屏只放一条金句条："
                             f"要换掉它就先 delete_element 或改它的字（set_text），要两条都留就错开时间（它 {b['end_s']} 秒结束）")
        size, h = 54, 104
        lo, hi = ZONES["舞台"][1] + h // 2, ZONES["舞台"][3] - h // 2
        w = min(1600, len(text) * size + 140)
        auto = None
        if y is None:   # 没给位置：默认 760（舞台下部），压到同时段的别的元素就往上下找空当
            y, blocked = self._free_y(s, e_f, w, h)
            if blocked:
                auto = {"y": y, "why": "默认 y=760 会压到 " + "、".join(list(dict.fromkeys(blocked))[:3])}
        if not lo <= y <= hi:
            raise SkillError(f"y={y} 金句条会出舞台区（中心 y 要在 {lo}–{hi} 之间，画面 1920×1080；字幕带在 908 以下）")
        if dry_run:   # 只看会放在哪、会不会压到别的，不改工程
            _, blocked = self._free_y(s, e_f, w, h, want=y)
            return {"dry_run": True, "y": y, "box": [round(960 - w / 2), y - h // 2, round(960 + w / 2), y + h // 2],
                    "time": [round(s / FPS, 3), round(e_f / FPS, 3)], "would_overlap": blocked, "ok": True} | ({"y_auto": auto} if auto else {})
        T = lambda f: f * TPF  # noqa: E731
        made = {}
        cf = self._cjk_font()

        def go():
            ti = self._quote_track()
            if ti is None:   # 第一次加：在最上面新开一条轨，叫「金句条」
                self.fc.run("sequence.addTracks", video=1)
                ti = len(self.fc.inspect()["video"])
                self.fc.run("timeline.setTrack", track=f"V{ti}", name=QUOTE_TRACK)
                made["track"] = True
            r = self.fc.run("graphics.newShape", shape="rectangle", position=[960, y], size=[w, h], seconds=n / FPS, time=T(s), track=ti - 1)
            clip, bg = r["clip"], r["layer"]
            self.fc.run("graphics.set", clip=clip, layer=bg, props={"fill": True, "stroke": True, "fill_color": CARD_FILL, "stroke_color": CARD_LINE,
                                                                    "stroke_width": 1, "corner_radius": 14, "opacity": lin_dark(85), "name": "金句条底"})
            t = self.fc.run("graphics.newText", clip=clip, text=text, size=size, position=[960, y + 19])
            self.fc.run("graphics.set", clip=clip, layer=t["layer"], props={"align": "center", "fill_color": INK, "font_style": "Bold",
                                                                            "position": [960, y + 19], "name": QUOTE_TRACK})
            self._apply_cjk(clip, t["layer"], cf, text, [])
            if highlight and highlight in text:
                a = text.index(highlight)
                self.fc.run("graphics.setCharStyle", clip=clip, layer=t["layer"], start=a, end=a + len(highlight), style={"color": ACCENT})
            steps = []
            for layer, yy, to in ((bg, y, lin_dark(85)), (t["layer"], y + 19, 100)):
                steps.append({"id": "graphics.set", "params": {"clip": clip, "layer": layer, "time": T(s), "keyframe": True,
                                                               "props": {"opacity": 0, "position": [960, yy + 12]}}})
                steps.append({"id": "graphics.set", "params": {"clip": clip, "layer": layer, "time": T(s + RISE_F), "keyframe": True,
                                                               "props": {"opacity": to, "position": [960, yy]}}})
            res = self.fc.batch(self._merged(steps))
            if res.get("failed"):
                raise SkillError(f"金句条入场动画失败：{json.dumps(res, ensure_ascii=False)[:600]}")
            self.fc.run("sequence.applyVideoTransition", clip=clip, effect="cross_dissolve", frames=OUT_F, edge="out", align="end")
            return {"clip": clip}
        r = self._mutate(f"加金句条「{text}」", go)
        e = [x for x in self.elements() if x["clip"] == r["clip"]]
        out = r | {"element": e[0]["id"] if e else None, "track": f"V{e[0]['track']}（金句条轨）" if e else None,
                   "time": [round(s / FPS, 3), round(e_f / FPS, 3)], "ok": bool(e) and e[0]["start_f"] == s and e[0]["role"] == QUOTE_TRACK}
        if made.get("track"):
            out["new_track"] = "第一次加金句条，在最上面新开了一条「金句条」轨"
        if auto:
            out["y_auto"] = auto
        out["y"] = y
        return out

    STAGE_TRACK = next(t for t, r in ROLES.items() if r == "舞台组件")   # A 路版式：舞台组件在 V4
    ADDED_NOTE = ("新加的卡下面没有压暗底板、也没有来源行（A 路版式里每张舞台卡配一条来源）：卡上的事实要出处的话，问创作者出处，"
                  "用 source_line 加上（没有出处的重绘数据写「示意」）")
    SOURCE_TRACK = next(t for t, r in ROLES.items() if r == "来源角标")   # A 路版式：来源行在 V6

    def _ensure_video_tracks(self, min_tracks):
        """在 _mutate 的 go() 里按需补齐视频轨（如 Studio 出片的 2 轨 .fcproj 加舞台卡时自动扩到 V4/V5/V6，随技能整组撤销）。"""
        cur = len(self.fc.inspect()["video"])
        if cur < min_tracks:
            self.fc.run("sequence.addTracks", video=min_tracks - cur)

    def _stage_slot(self, element, start_s, end_s, skill):
        """数字卡、划掉卡放在哪：给 element 就整张换掉这个舞台组件（时间不变）；不给就在 start_s–end_s 新加一张，舞台轨上这段时间要空着
        （第五轮子 agent：后半段的卡删掉以后，现有技能补不上卡）。返回 (被换掉的元素或 None, 起帧, 止帧, 轨道下标)"""
        if element:
            if start_s is not None or end_s is not None:
                raise SkillError(f"{skill}：给了 element 就是整张换掉它、时间不变；要新加一张就不给 element，给 start_s / end_s")
            e = self.resolve(element)
            if e["role"] != "舞台组件":
                raise SkillError(f"{e['id']} 是{e['role']}，{skill} 只换舞台组件；要在舞台空着的地方新加一张，不给 element，给 start_s / end_s")
            return e, e["start_f"], e["end_f"], e["track"] - 1
        if start_s is None or end_s is None:
            raise SkillError(f"{skill}：给 element（整张换掉一个舞台组件），或者给 start_s 和 end_s（在舞台空着的地方新加一张）")
        S0, E0 = round(start_s * FPS), round(end_s * FPS)
        els = self.elements()
        total = max((x["end_f"] for x in els), default=0)
        if S0 < 0 or E0 > total or E0 - S0 < round(1.5 * FPS):
            raise SkillError(f"{start_s}–{end_s} 秒放不下：要在片子里（0–{total / FPS:.3f} 秒），至少 1.5 秒")
        busy = [x for x in els if x["role"] == "舞台组件" and x["start_f"] < E0 and x["end_f"] > S0]
        if busy:
            b = busy[0]
            raise SkillError(f"{b['start_s']}–{b['end_s']} 秒舞台上已经有 {b['id']}「{self._label(b)}」：要换掉它就给 element={b['id']}，"
                             f"要新加就避开它")
        return None, S0, E0, self.STAGE_TRACK - 1

    def _card_alpha(self, S0, E0):
        """卡底的不透明度：A 路版式里卡下面垫着整幅压暗底板，卡底照旧不透明；没有底板（素片上新加的卡）就用引擎 S 1.2 的半透明卡底
        rgba(16,12,10,0.70)（线性光换算），实拍还看得见（第六轮子 agent：不透明的底把实拍整块挡住）"""
        cov = sum(max(0, min(E0, x["end_f"]) - max(S0, x["start_f"])) for x in self.elements() if x["role"] == "面板压暗" and not self._is_cutshade(x))
        return 100 if cov >= 0.5 * max(1, E0 - S0) else lin_dark(70)

    def _is_cutshade(self, e):
        """V3 上的是实拍上的上下压暗（A 路 a_cutshade、footage_text 垫的），不是卡片下面整幅的压暗底板"""
        return any(L.get("name") in ("上压暗", "下压暗") for L in self._glist(e["clip"]))

    def strike_card(self, element, old, new, strike_at_s, dry_run=False, start_s=None, end_s=None):
        """「不是 A，是 B」卡：给 element 就整张换掉这个舞台组件，
        不给就在 start_s–end_s 的空当里新加一张。旧字先出；念到 strike_at_s 时一条橙线 0.35 秒从左往右划过旧字、旧字退到 0.45；
        0.3 秒后新字橙色上浮出现。时长取 S.M（stroke 0.35、rise 0.30、lead 0.06），透明度按线性光换算。全是 FilmCraft 原生图层，人能直接改字、挪时间"""
        e, S0, E0, tr = self._stage_slot(element, start_s, end_s, "strike_card")
        f_strike = math.floor(strike_at_s * FPS + 0.5) - LEAD_F
        if not S0 + RISE_F <= f_strike <= E0 - 30:
            raise SkillError(f"划线时刻 {strike_at_s} 秒要在这张卡（{S0 / FPS:.3f}–{E0 / FPS:.3f} 秒）开始 0.3 秒之后、结束 1 秒之前")
        removed = self.brief(e, limit=99).get("texts", []) if e else []
        if dry_run:
            return {"dry_run": True, "element": e["id"] if e else None, "added": e is None, "removed_texts": removed,
                    "time": [round(S0 / FPS, 3), round(E0 / FPS, 3)],
                    "strike_from_s": round(f_strike / FPS, 3), "new_from_s": round((f_strike + round(0.30 * FPS)) / FPS, 3), "ok": True} | \
                self._undo_cost(3 * (3 + int(self._card_alpha(S0, E0) < 100)) + 1 + int(bool(e)))
        T = lambda f: f * TPF  # noqa: E731
        sym = lambda u: 0.5 - 0.5 * __import__("math").cos(__import__("math").pi * u)  # noqa: E731
        y_old, y_new = 422, 579          # 舞台区（y128–818）中间，旧字 96 px、新字 130 px（16:9）
        cf = self._cjk_font()

        ca = self._card_alpha(S0, E0)

        def go():
            self._ensure_video_tracks(tr + 1)
            if e:
                self.fc.run("timeline.delete", clips=[e["clip"]], ripple=False)
            card = None
            if ca < 100:   # 下面没有压暗底板：垫一张半透明卡底（和数字卡一样大），字才看得清
                rc = self.fc.run("graphics.newShape", shape="rectangle", position=[960, 471], size=[1640, 568], seconds=(E0 - S0) / FPS,
                                 time=T(S0), track=tr)
                card = rc["layer"]
                self.fc.run("graphics.set", clip=rc["clip"], layer=card, props={"fill": True, "stroke": True, "fill_color": CARD_FILL, "stroke_color": CARD_LINE,
                                                                               "stroke_width": 1, "corner_radius": 12, "opacity": ca, "name": "X01 卡底"})
                r = self.fc.run("graphics.newText", clip=rc["clip"], text=old, size=96, position=[960, y_old])
            else:
                r = self.fc.run("graphics.newText", text=old, size=96, position=[960, y_old], seconds=(E0 - S0) / FPS, time=T(S0), track=tr)
            clip, lo = r["clip"], r["layer"]
            self.fc.run("graphics.set", clip=clip, layer=lo, props={"align": "center", "fill_color": SOFT, "font_style": "Bold", "position": [960, y_old],
                                                                    "name": "X01 旧"})
            self._apply_cjk(clip, lo, cf, old, [])
            qb = [x for x in self.fc.run("graphics.list", clip=clip)["layers"] if x["layer"] == lo][0]["quad"]
            x0, x1 = min(p[0] for p in qb), max(p[0] for p in qb)
            w, y_line = round(x1 - x0 + 24), round(y_old - 96 * 0.36)
            ln = self.fc.run("graphics.newShape", clip=clip, shape="rectangle", position=[960, y_line], size=[w, 8])["layer"]
            self.fc.run("graphics.set", clip=clip, layer=ln, props={"fill": True, "stroke": False, "fill_color": ACCENT, "uniform_scale": False,
                                                                    "name": "X01 划线"})
            nw = self.fc.run("graphics.newText", clip=clip, text=new, size=130, position=[960, y_new])["layer"]
            self.fc.run("graphics.set", clip=clip, layer=nw, props={"align": "center", "fill_color": ACCENT, "font_style": "Bold", "position": [960, y_new],
                                                                    "name": "X01 新"})
            self._apply_cjk(clip, nw, cf, new, [])
            kf = lambda layer, f, **pr: {"id": "graphics.set", "params": {"clip": clip, "layer": layer, "time": T(f), "keyframe": True, "props": pr}}  # noqa: E731
            steps = [kf(lo, S0, opacity=0, position=[960, y_old + 10]), kf(lo, S0 + RISE_F, opacity=100, position=[960, y_old])]
            if card is not None:
                steps += [kf(card, S0, opacity=0, position=[960, 481]), kf(card, S0 + RISE_F, opacity=ca, position=[960, 471])]
            n = round(0.35 * FPS)
            for i in range(n + 1):           # 划线：从左往右长（缩放 + 位置一起走，S.E.sym），旧字同时退到 0.45
                u = sym(i / n)
                steps.append(kf(ln, f_strike + i, scale_width=round(100 * u, 2), position=[round(960 - w / 2 + w * u / 2, 1), y_line]))
                steps.append(kf(lo, f_strike + i, opacity=round(100 - (100 - lin_bright(45)) * u, 1)))
            steps.insert(2, kf(ln, S0, scale_width=0, position=[960 - w / 2, y_line]))
            steps.insert(3, kf(ln, f_strike, scale_width=0, position=[960 - w / 2, y_line]))
            f_new = f_strike + round(0.30 * FPS)
            steps += [kf(nw, S0, opacity=0, position=[960, y_new + 14]), kf(nw, f_new, opacity=0, position=[960, y_new + 14]),
                      kf(nw, f_new + RISE_F, opacity=100, position=[960, y_new])]
            res = self.fc.batch(self._merged(steps))
            if res.get("failed"):
                raise SkillError(f"X01 动画失败：{json.dumps(res, ensure_ascii=False)[:600]}")
            self.fc.run("sequence.applyVideoTransition", clip=clip, effect="cross_dissolve", frames=OUT_F, edge="out", align="end")
            return {"clip": clip}
        what = f"换成「不是 A，是 B」卡 {e['id']}" if e else f"加「不是 A，是 B」卡 {S0 / FPS:.2f}–{E0 / FPS:.2f} 秒"
        r = self._mutate(f"{what}：{old} → {new}", go, also=[e["clip"]] if e else [])
        ne = [x for x in self.elements() if x["clip"] == r["clip"]]
        return r | {"element": ne[0]["id"] if ne else None, "replaced": e["id"] if e else None, "added": e is None, "removed_texts": removed,
                    "time": [round(S0 / FPS, 3), round(E0 / FPS, 3)], "said_at_s": strike_at_s, "strike_from_s": round(f_strike / FPS, 3),
                    "new_from_s": round((f_strike + round(0.30 * FPS)) / FPS, 3), "new_clip": r["clip"],
                    "ok": bool(ne) and ne[0]["start_f"] == S0 and ne[0]["end_f"] == E0} | ({"note": self.ADDED_NOTE} if e is None else {})

    @staticmethod
    def _coerce_words_list(words=None, words_path=None):
        """统一解析逐字时间（支持 [{text,start,end}] 列表、{"words":[...]} 对象、JSON 字符串、或 .words.json 本地路径）。"""
        raw = words if words not in (None, "") else words_path
        if isinstance(raw, Path):
            p = raw.expanduser().resolve()
            if not p.is_file():
                raise SkillError(f"找不到逐字时间文件：{p}")
            raw = json.loads(p.read_text(encoding="utf-8"))
        elif isinstance(raw, str):
            s = raw.strip()
            if s.startswith(("[", "{")):
                try:
                    raw = json.loads(s)
                except ValueError as e:
                    raise SkillError(f"words 字符串不是合法 JSON：{e}") from None
            else:
                p = Path(s).expanduser().resolve()
                if not p.is_file():
                    raise SkillError(f"找不到逐字时间文件：{s}")
                raw = json.loads(p.read_text(encoding="utf-8"))
        seg_texts = []
        if isinstance(raw, dict) and isinstance(raw.get("words"), list):
            seg_texts = [str(s.get("text") or "") for s in (raw.get("segments") or []) if isinstance(s, dict) and s.get("text")]
            raw = raw["words"]
        if not isinstance(raw, list) or not raw:
            raise SkillError("words 是空的（请传 [{text, start, end}] 列表或 .words.json 文件路径）")
        # 若 words 来自去标点的字符级对齐（如 ElevenLabs），且同文件 segments 带有完整标点原文，自动把标点插回对应字尾供断句使用
        punct_set = set("，。！？；、：,;!?.")
        if seg_texts and not any(str(w.get("text") or "") in punct_set for w in raw if isinstance(w, dict)):
            ref = "".join(seg_texts)
            enriched = []
            r_pos = 0
            for w in raw:
                if not isinstance(w, dict):
                    continue
                tok = str(w.get("text") or "")
                enriched.append(w)
                if not tok:
                    continue
                hit = ref.find(tok, r_pos)
                if hit >= 0 and hit - r_pos <= 8:
                    r_pos = hit + len(tok)
                    while r_pos < len(ref) and ref[r_pos].isspace():
                        r_pos += 1
                    if r_pos < len(ref) and ref[r_pos] in punct_set:
                        t_end = float(w.get("end", w.get("start", 0.0)))
                        enriched.append({"text": ref[r_pos], "start": t_end, "end": t_end})
                        r_pos += 1
            raw = enriched
        return raw

    def captions_from_words(self, words=None, ratio="16x9", name="字幕（逐字时间）", duration=None, words_path=None, max_chars=None):
        """逐字时间 → FilmCraft 原生字幕轨（C 轨，人在字幕面板里能直接改字、改时间）。
        words：[{text, start, end}]（秒）或 .words.json 文件路径，一个字一条，标点也算；来源随意（TTS、语音识别、强制对齐）。
        切条规则见 scripts/captions_zh.py；FilmCraft 自带的按转写生成字幕会在中文字之间加空格，不用它"""
        words = self._coerce_words_list(words, words_path)
        lim = int(max_chars) if max_chars else MAX_CHARS.get(ratio, 24)
        cues = build_cues([w["text"] for w in words], [w["start"] for w in words], [w["end"] for w in words],
                          lim, duration)
        cf = self._cjk_font() if any(is_cjk_char(ch) for w in words for ch in str(w.get("text") or "")) else None

        def go():
            tr = self.fc.run("captions.newTrack", format="Subtitle", name=name, language="zh")
            tid = tr.get("track") if isinstance(tr, dict) else tr
            if cf:   # 新字幕轨的样式出厂是 Inter，没有中文（决策记录 #51）；整条轨一个样式，没法只给汉字设
                self.fc.run("captions.setStyle", track=tid, font=cf, **({"fontStyle": "Regular"} if cf == CJK_FONT else {}))
            prev = 0
            for c in cues:   # FilmCraft 把字幕吸到帧上：两头先对齐到帧，起点不早于上一条终点，免得「这段时间已经有字幕」
                f0 = max(round(c["t0"] * FPS), prev)
                f1 = round(c["t1"] * FPS)
                if f1 <= f0:
                    continue
                self.fc.run("captions.add", track=tid, text=c["text"], time=f0 * TPF, durationSeconds=(f1 - f0) / FPS)
                prev = f1
            return {"track": tid}
        r = self._mutate(f"建字幕轨「{name}」（{len(cues)} 条）", go)
        got = self.fc.run("captions.list", track=r["track"])
        caps = [c for t in got.get("tracks", []) for c in t.get("captions", [])]
        return r | {"cues": len(cues), "written": len(caps), "first": [(c["text"], round(c["start"] / TICKS, 3)) for c in caps[:3]],
                    "ok": len(caps) == len(cues)} | ({"font": cf} if cf else {})

    @staticmethod
    def _val(v):
        """工程里的参数值 {"Float": 44.0} / {"Color": [r, g, b, a]} / {"Vec2": {...}} 变成人能读的样子"""
        if not isinstance(v, dict) or len(v) != 1:
            return v
        (kind, x), = v.items()
        if kind == "Color":
            hx = "#%02X%02X%02X" % tuple(round(max(0.0, min(1.0, c)) * 255) for c in x[:3])
            return hx if len(x) < 4 or x[3] >= 0.999 else f"{hx} 不透明度 {x[3]:.2f}"
        if kind == "Vec2":
            return [round(x["x"], 1), round(x["y"], 1)]
        if kind == "Float":
            return round(x, 2)
        return x

    def inspect_element(self, element):
        """一个元素的细节：每层的字、字号、颜色、字体、粗细、位置框、重点色范围，以及每层的动画在什么时候"""
        e = self.resolve(element)
        out = self.brief(e, limit=99) | {"track": f"V{e['track']}"}
        if "layers" not in e:
            return out
        c = self._clip_json(e["clip"])
        speed = c.get("speed") or 1.0
        to_s = lambda t: round((c["start"] + (t - (c.get("source_in") or 0)) / speed) / TICKS, 3)  # noqa: E731
        blend = next((self._val(((eff or {}).get("params") or {}).get("blend", {}).get("value")) for eff in c.get("effects") or []
                      if (eff or {}).get("effect") == "opacity" and isinstance(((eff or {}).get("params") or {}).get("blend"), dict)), None)
        blend = BLEND_MODES[blend] if isinstance(blend, int) and 0 <= blend < len(BLEND_MODES) else blend
        if blend and str(blend).lower() != "normal":   # 混合模式（压暗层是正片叠底 Multiply）
            out["blend"] = blend
        layers = []
        self._refresh_cache()
        for L in self._glist(e["clip"]):   # 框按停住的位置（入场上浮那一段不算），和质检、preview 的 visible 一样
            fx = L.get("effectIndex")
            ps = (c["effects"][fx].get("params") or {}) if fx is not None and fx < len(c.get("effects") or []) else {}
            d = {"layer": L["layer"], "kind": L.get("kind")}
            if L.get("text") is not None:
                d["text"] = L["text"]
            if L.get("name") and L.get("name") != L.get("text"):
                d["name"] = L["name"]
            if L.get("quad"):
                xs, ys = [q[0] for q in L["quad"]], [q[1] for q in L["quad"]]
                d["box"] = [round(min(xs)), round(min(ys)), round(max(xs)), round(max(ys))]
            on = lambda k: isinstance(ps.get(k), dict) and self._val(ps[k].get("value")) is True  # noqa: E731
            if L.get("kind") == "text":
                keys = (("size", "size"), ("fill_color", "color"), ("font", "font"), ("font_style", "font_style"), ("shadow", "shadow"))
            else:   # 形状：填充、描边各自开着才报（第二轮：关着的填充色默认是红的，被当成画面上的颜色）
                keys = (("size", "size"), ("corner_radius", "corner_radius")) + ((("fill_color", "fill"),) if on("fill") else ()) \
                    + ((("stroke_color", "stroke"), ("stroke_width", "stroke_width")) if on("stroke") else ())
                d["drawn"] = [x for x, k in (("填充", "fill"), ("描边", "stroke")) if on(k)] or ["（看不见：填充、描边都关着）"]
                fk = self._val((ps.get("fill_kind") or {}).get("value")) if isinstance(ps.get("fill_kind"), dict) else None
                fk = FILL_KINDS[fk] if isinstance(fk, int) and 0 <= fk < len(FILL_KINDS) else fk
                if on("fill") and fk and "gradient" in str(fk).lower():   # 渐变填充：报渐变两头的颜色，fill_color 不用（第七轮复测：压暗报成了红色）
                    d["fill_kind"] = fk
                    keys = tuple(k for k in keys if k[0] != "fill_color") + (("gradient_start", "gradient_from"), ("gradient_end", "gradient_to"),
                                                                            ("gradient_angle", "gradient_angle"))
            for key, label in keys:
                p = ps.get(key)
                if isinstance(p, dict) and "value" in p:
                    d[label] = self._val(p["value"])
            if L.get("kind") == "text" and self._no_cjk(d.get("font")) and any(HAN_RE.match(ch) for ch in (L.get("text") or "")):
                runs = sorted({st["font"] for st in L.get("styles") or [] if st.get("font") and not self._no_cjk(st["font"])})
                if isinstance(ps.get("text"), dict) and ps["text"].get("keyframes"):
                    d["font_note"] = (f"字会滚动（关键帧），没法按位置给汉字单独设字体：汉字是后备字体画的（日文 BIZ UDPGothic、"
                                      f"Noto Sans CJK SC 常规体），会偏细。整层换 {CJK_FONT} 的话数字也跟着变样")
                elif runs and not self._han_uncovered(L.get("text"), L.get("styles"), lambda x: not self._no_cjk(x)):
                    d["font_note"] = f"汉字用字符样式单独写了 {'、'.join(runs)}，数字、英文、标点用 {d.get('font') or 'Inter'}"
                else:
                    d["font_note"] = (f"{d.get('font') or 'Inter'} 没有中文字形：FilmCraft 拿日文字体 BIZ UDPGothic 画它有的字（骨、直、角是日文写法），"
                                      f"简体才有的字（这、们、说…）用 Noto Sans CJK SC 常规体，粗体时这些字偏细。改成 {CJK_FONT}："
                                      f"set_style font=\"{CJK_FONT}\" cjk_only=true（只给汉字设，数字、英文、标点不动）")
            op = ps.get("opacity")
            if isinstance(op, dict) and "value" in op and not op.get("keyframes"):
                d["opacity"] = self._val(op["value"])
            styles = L.get("styles") or []
            if styles:
                t = L.get("text") or ""
                d["char_styles"] = [{"text": t[x.get("start", 0):x.get("end", len(t))], "range": [x.get("start", 0), x.get("end", len(t))]}
                                    | ({"color": self._val({"Color": x["fill"]})} if x.get("fill") else {})
                                    | {k2: x[k2] for k2 in ("size", "font", "font_style", "faux_bold") if x.get(k2) is not None} for x in styles]
                spans = self._fill_spans(t, styles)
                if spans:   # 重点色按字并成的段（字符样式会被汉字段的字体切成几段，这里合回来）
                    d["highlights"] = [{"text": t[a:b], "range": [a, b], "color": self._val({"Color": list(col)})} for a, b, col in spans]
            anim = {}
            for pn, p in ps.items():
                kfs = p.get("keyframes") if isinstance(p, dict) else None
                if kfs:
                    ts = [to_s(k["time"]) for k in kfs]
                    a = {"from_s": min(ts), "to_s": max(ts), "keyframes": len(kfs)}
                    if pn == "opacity":
                        a["values"] = [self._val(k["value"]) for k in kfs][:8]
                        a["times_s"] = ts[:8]
                    if pn == "text":
                        a["first"], a["last"] = self._val(kfs[0]["value"]), self._val(kfs[-1]["value"])
                        hit = next((k for k in kfs if k["value"] == kfs[-1]["value"]), None)   # 第一次出现最后那个值：滚到位
                        if hit is not None:
                            a["lands_at_s"] = to_s(hit["time"])
                    anim[pn] = a
            if anim:
                d["animation"] = anim
            layers.append(d)
        trs = []
        for tr in self._project_json().get("video_tracks", []):
            for t in tr.get("transitions") or []:
                if e["clip"] in (t.get("from"), t.get("to")):
                    a = round(t["start"] / TICKS, 3)
                    trs.append({"edge": "out" if t.get("from") == e["clip"] else "in", "from_s": a, "to_s": round(a + t["duration"] / TICKS, 3),
                                "effect": (t.get("effect") or {}).get("effect")})
        if trs:
            out["transitions"] = trs   # 片段边上的叠化（出场淡出常常在这里，不在图层动画里）
        return out | {"layers": layers}

    # ------------------------------------------------------------ 改时间、删、拆、并、批量改
    @staticmethod
    def _label(e):
        texts = [L["text"] for L in e.get("layers", []) if L.get("text")]
        t = texts[0] if texts else (e.get("name") or e["role"])
        return t if len(t) <= 16 else t[:15] + "…"

    def _clip_json(self, clip):
        for tr in self._project_json()["video_tracks"]:
            for c in tr["items"]:
                if c["id"] == clip:
                    return c
        raise SkillError(f"工程里找不到片段 {clip}")

    @staticmethod
    def _clip_keyframes(c):
        """片段里所有关键帧：(效果序号, 参数名, 媒体时间 tick, 时间线帧)"""
        speed = c.get("speed") or 1.0
        out = []
        for i, eff in enumerate(c.get("effects") or []):
            for name, p in ((eff or {}).get("params") or {}).items():
                for kf in ((p or {}).get("keyframes") or []) if isinstance(p, dict) else []:
                    out.append((i, name, kf["time"], round((c["start"] + (kf["time"] - (c.get("source_in") or 0)) / speed) / TPF)))
        return out

    @staticmethod
    def _exact(c, media_t):
        """关键帧的媒体时间换成时间线上的帧（不取整）"""
        return (c["start"] + (media_t - (c.get("source_in") or 0)) / (c.get("speed") or 1.0)) / TPF

    @classmethod
    def _seen(cls, c, media_t):
        """关键帧在不在片段看得见的范围里：effects.moveKeyframes 只认 [起点, 终点前一帧]（0.20.1 实测：正好落在终点上的也报
        outside the visible clip range，比如滚到卡片结束的数字最后那一帧、淡出最后那个 0）"""
        f = cls._exact(c, media_t)
        return c["start"] / TPF - 1e-6 <= f <= (c["start"] + c["duration"]) / TPF - 1 + 1e-6

    @staticmethod
    def _edge_keyframes(kfs, s0, e0, edge, delta_f):
        """挪边时要跟着走的关键帧，每条动画曲线（效果 + 参数）各自算。起点边：起点后 ENTRY_F 帧内开始的那段动画整段带走
        （相邻两个关键帧隔不到 0.3 秒算同一段，比如淡入上移的两头）；往后挪时被越过的关键帧也带上，免得先后顺序颠倒
        （0.20.1 实测：只挪一头时，议程卡的标题淡入到一半又消失）。终点边对称。片段外面看不见的关键帧不动（引擎也不让挪）"""
        series = {}
        for k in kfs:
            if s0 <= k[3] <= e0:
                series.setdefault((k[0], k[1]), []).append(k)
        sel = []
        for ks in series.values():
            ks.sort(key=lambda k: k[3])
            if edge == "in":
                n = 0
                while n < len(ks) and ks[n][3] < s0 + ENTRY_F:
                    n += 1
                while 0 < n < len(ks) and (ks[n][3] - ks[n - 1][3] <= RISE_F or (delta_f > 0 and ks[n][3] <= ks[n - 1][3] + delta_f)):
                    n += 1
                sel += ks[:n]
            else:
                n = len(ks)
                while n > 0 and ks[n - 1][3] > e0 - EXIT_F:
                    n -= 1
                while len(ks) > n > 0 and (ks[n][3] - ks[n - 1][3] <= RISE_F or (delta_f < 0 and ks[n - 1][3] >= ks[n][3] + delta_f)):
                    n -= 1
                sel += ks[n:]
        return sel

    def _edge(self, e, edge, delta_f):
        """把元素的一条边挪 delta_f 帧（timeline.trim regular），跟着这条边走的动画一起挪：起点边带入场动画，终点边带出场动画；
        出场叠化本来就挂在边上。返回挪了几个关键帧。
        effects.moveKeyframes 只挪看得见的关键帧，挪到的地方也要看得见；出场动画常常正好结束在终点上（算看不见），
        所以终点边先把片段临时放长到够用，挪完关键帧再剪回目标长度（多一步历史，一起算在这个技能里）"""
        if not delta_f:
            return 0
        c = self._clip_json(e["clip"])
        s0, e0 = round(c["start"] / TPF), round((c["start"] + c["duration"]) / TPF)
        sel = self._edge_keyframes(self._clip_keyframes(c), s0, e0, edge, delta_f)
        if edge == "out":   # 起点边已经带走的不再算出场
            ent = {(k[0], k[1], k[2]) for k in self._edge_keyframes(self._clip_keyframes(c), s0, e0, "in", 0)}
            sel = [k for k in sel if (k[0], k[1], k[2]) not in ent]
        trim = lambda d: d and self.fc.run("timeline.trim", clip=e["clip"], edge=edge, mode="regular", deltaFrames=d)  # noqa: E731
        move = lambda: sel and self.fc.run("effects.moveKeyframes", delta=delta_f * TPF,  # noqa: E731
                                           keyframes=[{"clip": e["clip"], "effect": i, "param": n, "time": m} for i, n, m, _ in sel])
        if edge == "in":   # 入场关键帧都在起点后面，看得见：变长先挪边再挪帧，变短先挪帧再挪边
            if delta_f < 0:
                trim(delta_f)
                move()
            else:
                move()
                trim(delta_f)
            return len(sel)
        if not sel:
            trim(delta_f)
            return 0
        far = max(self._exact(c, k[2]) for k in sel)
        need = max(0, math.ceil(far + max(delta_f, 0) + 1 - 1e-6) - e0)   # 挪之前、挪之后都要落在 [起点, 终点前一帧] 里
        temp = max(need, delta_f)
        trim(temp)
        move()
        trim(delta_f - temp)
        return len(sel)

    def _neighbors(self, e):
        same = sorted((x for x in self.elements() if x["track"] == e["track"] and x["clip"] != e["clip"]), key=lambda x: x["start_f"])
        prev = [x for x in same if x["end_f"] <= e["start_f"]]
        nxt = [x for x in same if x["start_f"] >= e["end_f"]]
        return same, (prev[-1] if prev else None), (nxt[0] if nxt else None)

    def _outside(self, clip):
        """片段里落在片段外面的动画（挪了起止以后，跟口播对齐的那些可能落到了外面）：[{layer, at_s}]"""
        try:
            c = self._clip_json(clip)
        except SkillError:
            return []
        s0, e0 = round(c["start"] / TPF), round((c["start"] + c["duration"]) / TPF)
        names = {L.get("effectIndex"): (L.get("text") or L.get("name") or "")[:16] for L in self.fc.run("graphics.list", clip=clip)["layers"]} \
            if any(x.get("effect") in GRAPHIC_EFFECTS for x in c.get("effects") or []) else {}
        out = {}
        for i, n, m, f in self._clip_keyframes(c):
            if (f < s0 or f > e0) and i in names:
                out.setdefault(names[i], round(f / FPS, 3))
        return [{"layer": k, "at_s": v} for k, v in list(out.items())[:6]]

    STAGE_LINKED = ("背景镜头", "面板压暗", "来源角标")   # 跟舞台在同一时刻切换的几条轨（A 路版式：每个舞台一段背景、一条来源行）

    def _boundary(self, f, roles):
        """在第 f 帧切换的那些轨：[(左边结束在 f 的元素或 None, 右边从 f 开始的元素或 None)]"""
        out = []
        for ti in sorted({x["track"] for x in self.elements() if x["role"] in roles}):
            same = [x for x in self.elements() if x["track"] == ti]
            left = next((x for x in same if x["end_f"] == f), None)
            right = next((x for x in same if x["start_f"] == f), None)
            if left or right:
                out.append((left, right))
        return out

    def retime(self, element, start_s=None, end_s=None, shift_s=None, neighbors="roll", start_delta_s=None, end_delta_s=None, linked=True):
        """改一个元素的出现 / 消失时间。start_s / end_s：新的起止秒数；shift_s：整体挪（正数往后）。
        挪边时入场 / 出场动画跟着边走，跟口播对齐的动画留在原来的时刻；整体挪时里面的动画全部跟着走。
        neighbors=roll：同一轨上紧挨着的前后元素跟着让开或补上（字幕、舞台组件一条接一条）；keep：邻居不动，挡着就报错"""
        e = self.resolve(element)
        if start_delta_s is not None:
            if start_s is not None:
                raise SkillError("start_s 和 start_delta_s 只给一个")
            start_s = e["start_s"] + start_delta_s
        if end_delta_s is not None:
            if end_s is not None:
                raise SkillError("end_s 和 end_delta_s 只给一个")
            end_s = e["end_s"] + end_delta_s
        if shift_s is None and start_s is None and end_s is None:
            raise SkillError("给 start_s / end_s（新的起止秒数）、start_delta_s / end_delta_s（一头挪多少秒），或者 shift_s（整体挪多少秒，正数往后）")
        if shift_s is not None and (start_s is not None or end_s is not None):
            raise SkillError("shift_s 是两头一起挪，不能和 start / end 一起给")
        if neighbors not in ("roll", "keep"):
            raise SkillError("neighbors 是 roll（挨着的邻居跟着让开或补上）或 keep（邻居不动）")
        s0, e0 = e["start_f"], e["end_f"]
        if shift_s is not None:
            d = round(shift_s * FPS)
            s1, e1 = s0 + d, e0 + d
        else:
            s1 = round(start_s * FPS) if start_s is not None else s0
            e1 = round(end_s * FPS) if end_s is not None else e0
        if (s1, e1) == (s0, e0):
            raise SkillError(f"{e['id']} 本来就是 {e['start_s']}–{e['end_s']} 秒（按 1/30 秒一帧取整后没变）")
        asked = [shift_s] if shift_s is not None else [x for x in (start_delta_s, end_delta_s) if x is not None] or \
            [x for x in (start_s, end_s) if x is not None]
        rounding = [x for x in asked if abs(x * FPS - round(x * FPS)) > 0.01]
        total = max(x["end_f"] for x in self.elements())
        if s1 < 0 or e1 > total:
            raise SkillError(f"新的时间 {s1 / FPS:.3f}–{e1 / FPS:.3f} 秒超出了片子（0–{total / FPS:.3f} 秒）")
        if e1 - s1 < MIN_F:
            raise SkillError(f"挪完只剩 {(e1 - s1) / FPS:.2f} 秒，最短 {MIN_F / FPS:.1f} 秒")
        same, prev, nxt = self._neighbors(e)
        roll = neighbors == "roll"
        tp = roll and prev is not None and prev["end_f"] == s0   # 紧挨着的前一个：它的终点跟着这条的起点走
        tn = roll and nxt is not None and nxt["start_f"] == e0
        for x in same:
            if x["end_f"] <= s1 or x["start_f"] >= e1:
                continue
            if (tp and x is prev and s1 - prev["start_f"] >= MIN_F) or (tn and x is nxt and nxt["end_f"] - e1 >= MIN_F):
                continue
            why = "它会被压到短于 0.2 秒" if (tp and x is prev) or (tn and x is nxt) else "挪过去会盖住它"
            raise SkillError(f"同一轨上的 {x['id']}（{self._label(x)}，{x['start_s']}–{x['end_s']} 秒）挡着：{why}。先挪它或删它，或者换个时间")
        moved = {}
        plan_linked = []   # (左, 右, 帧数)：舞台的切点挪了，同一时刻切换的背景、压暗面板、来源行一起挪
        if e["role"] == "舞台组件" and roll and linked:
            for f, d in ((s0, s1 - s0), (e0, e1 - e0)):
                if d and ((f == s0 and tp) or (f == e0 and tn) or shift_s is not None):
                    plan_linked += [(lt, rt, d) for lt, rt in self._boundary(f, self.STAGE_LINKED)]
        link_done, link_skipped = [], []

        def add(x, n):
            if n:
                moved[x["id"]] = moved.get(x["id"], 0) + n

        def link():
            for lt, rt, d in plan_linked:
                who = (lt or rt)
                at = (lt["end_f"] if lt else rt["start_f"]) / FPS
                try:
                    if lt and rt and lt["role"] == "背景镜头":   # 视频：两边一起挪切点（不够长时引擎拒绝，什么都不改）
                        self.fc.run("timeline.roll", left=lt["clip"], right=rt["clip"], deltaFrames=d)
                    else:
                        if (d > 0 and rt) or not lt:
                            if rt and rt["end_f"] - rt["start_f"] - d >= MIN_F:
                                add(rt, self._edge(rt, "in", d))
                            if lt:
                                add(lt, self._edge(lt, "out", d))
                        else:
                            if lt["end_f"] - lt["start_f"] + d >= MIN_F:
                                add(lt, self._edge(lt, "out", d))
                            if rt:
                                add(rt, self._edge(rt, "in", d))
                    link_done.append(f"{who['role']} 在 {at:.3f} 秒的切点 {d / FPS:+.3f} 秒")
                except FilmCraftError as err:
                    link_skipped.append(f"{who['role']} 在 {at:.3f} 秒的切点没跟着挪（{str(err)[-120:]}）")

        def go():
            if shift_s is not None:
                d = s1 - s0
                if d > 0 and tn:
                    add(nxt, self._edge(nxt, "in", d))
                if d < 0 and tp:
                    add(prev, self._edge(prev, "out", d))
                self.fc.run("timeline.move", moves=[{"clip": e["clip"], "track": f"V{e['track']}", "time": s1 * TPF}], insert=False)
                if d > 0 and tp:
                    add(prev, self._edge(prev, "out", d))
                if d < 0 and tn:
                    add(nxt, self._edge(nxt, "in", d))
                link()
            else:
                ds, de = s1 - s0, e1 - e0

                def start_ops():
                    if ds < 0 and tp:
                        add(prev, self._edge(prev, "out", ds))
                    add(e, self._edge(e, "in", ds))
                    if ds > 0 and tp:
                        add(prev, self._edge(prev, "out", ds))

                def end_ops():
                    if de > 0 and tn:
                        add(nxt, self._edge(nxt, "in", de))
                    add(e, self._edge(e, "out", de))
                    if de < 0 and tn:
                        add(nxt, self._edge(nxt, "in", de))
                if ds > 0 and de > 0:   # 整个往后：先挪终点，免得起点越过原来的终点
                    end_ops()
                    start_ops()
                else:
                    start_ops()
                    end_ops()
            link()
            return {"clip": e["clip"], "also": [x["clip"] for lt, rt, _ in plan_linked for x in (lt, rt) if x]}
        side = [x for x in (prev if tp else None, nxt if tn else None) if x]
        r = self._mutate(f"改时间 {e['id']}（{self._label(e)}）{e['start_s']}–{e['end_s']} → {s1 / FPS:.3f}–{e1 / FPS:.3f} 秒", go,
                         clip=e["clip"], also=[x["clip"] for x in side])
        now = {x["clip"]: x for x in self.elements()}
        me = now.get(e["clip"])
        out = r | {"element": me["id"] if me else None, "before": [e["start_s"], e["end_s"]], "after": [me["start_s"], me["end_s"]] if me else None,
                   "neighbors": [{"element": now[x["clip"]]["id"], "before": [x["start_s"], x["end_s"]],
                                  "after": [now[x["clip"]]["start_s"], now[x["clip"]]["end_s"]]} for x in side if x["clip"] in now
                                 and (now[x["clip"]]["start_f"], now[x["clip"]]["end_f"]) != (x["start_f"], x["end_f"])],
                   "keyframes_moved": moved, "ok": bool(me) and (me["start_f"], me["end_f"]) == (s1, e1)}
        if rounding:   # 时间都按 1/30 秒一帧取整（0.15 秒 = 4.5 帧 → 4 帧 = 0.133 秒）
            out["frame_rounding"] = {"asked_s": rounding, "frame_s": round(1 / FPS, 4),
                                     "applied": {"start_s": round(s1 / FPS, 3), "end_s": round(e1 / FPS, 3)}}
        if link_done:
            out["linked_moved"] = link_done        # 同一时刻切换的背景、压暗面板、来源行跟着挪了
        if link_skipped:
            out["linked_skipped"] = link_skipped   # 没跟着挪的（比如背景镜头素材不够长）：要跟用户说
        lost = self._outside(e["clip"]) if "layers" in e else []
        if lost:
            out["animations_outside"] = lost   # 跟口播对齐的动画现在落在元素外面（看不到了）：要的话用 shift_animation 挪进来
        return out

    def shift_animation(self, element, shift_s, layer=None, contains=None, include_entry=False):
        """把元素里一层（或全部层）的动画整体挪 shift_s 秒（正数往后），元素本身的起止不动。默认不动入场动画
        （元素刚出现那 0.3 秒的淡入上移），只挪后面跟口播对齐的那些：比如数字卡「数字晚 0.5 秒再滚」"""
        e = self.resolve(element)
        if "layers" not in e:
            raise SkillError(f"{e['id']} 不是图形元素，没有图层动画可挪")
        d = round(shift_s * FPS)
        if not d:
            raise SkillError("shift_s 太小（不到一帧）")
        layers = self.fc.run("graphics.list", clip=e["clip"])["layers"]
        if layer is not None or contains:
            L = self._text_layer(e, layer, contains)
            want = {L["effectIndex"]}
            full = next((x for x in layers if x["layer"] == L["layer"]), {})
            fx_names = {L["effectIndex"]: full.get("name") if (full.get("name") or "").startswith("数字 ") else L.get("text")}
        else:
            want = {x.get("effectIndex") for x in layers}
            fx_names = {x.get("effectIndex"): (x.get("name") if (x.get("name") or "").startswith("数字 ") else (x.get("text") or x.get("name"))) for x in layers}
        c = self._clip_json(e["clip"])
        s0, e0 = round(c["start"] / TPF), round((c["start"] + c["duration"]) / TPF)
        entry = {(k[0], k[1], k[2]) for k in self._edge_keyframes(self._clip_keyframes(c), s0, e0, "in", 0)}
        mine = [k for k in self._clip_keyframes(c) if k[0] in want and (include_entry or (k[0], k[1], k[2]) not in entry)]
        sel = [k for k in mine if self._seen(c, k[2])]
        hidden = [k for k in mine if not self._seen(c, k[2])]   # 片段外面看不见的（比如滚到卡片结束以后的那一帧）：不动
        if not sel:
            raise SkillError(f"{e['id']} 这层没有入场以外的动画关键帧可挪（include_entry=true 连入场一起挪）")
        lo, hi = c["start"] / TPF, (c["start"] + c["duration"]) / TPF - 1
        keep = [k for k in sel if lo - 1e-6 <= self._exact(c, k[2]) + d <= hi + 1e-6]
        drop = [k for k in sel if k not in keep]   # 挪出元素的（比如滚到卡片结束的数字的最后几帧）：删掉，报回去
        if not keep:
            raise SkillError(f"挪完整段动画都出了元素（{e['start_s']}–{e['end_s']} 秒）；先用 retime 放宽元素的时间")

        def go():
            for i, n, m, _ in drop:
                self.fc.run("effects.deleteKeyframe", clip=e["clip"], effect=i, param=n, mediaTime=m)
            self.fc.run("effects.moveKeyframes", keyframes=[{"clip": e["clip"], "effect": i, "param": n, "time": m} for i, n, m, _ in keep],
                        delta=d * TPF)
            return {"clip": e["clip"]}
        who = "、".join(sorted({str(fx_names.get(k[0]) or k[0])[:12] for k in sel}))

        def actions():   # 这一层的主动作：什么时候出现（不透明度从 0 起来）、数字从几秒滚到几秒
            c_ = self._clip_json(e["clip"])
            out_ = {}
            for i in sorted(want):
                eff = (c_.get("effects") or [])[i] if i is not None and i < len(c_.get("effects") or []) else {}
                ps = (eff or {}).get("params") or {}
                op = sorted((ps.get("opacity") or {}).get("keyframes") or [], key=lambda k: k["time"])
                rise = next((k for j, k in enumerate(op) if j > 0 and list(op[j - 1]["value"].values())[0] <= 1 < list(k["value"].values())[0]), None)
                txt = sorted((ps.get("text") or {}).get("keyframes") or [], key=lambda k: k["time"])
                a = {}
                if rise is not None:
                    a["appears_at_s"] = round(self._exact(c_, rise["time"]) / FPS, 3)
                if txt:
                    a["rolls_from_s"] = round(self._exact(c_, txt[0]["time"]) / FPS, 3)
                    hit = next((k for k in txt if k["value"] == txt[-1]["value"]), txt[-1])
                    a["lands_at_s"] = round(self._exact(c_, hit["time"]) / FPS, 3)
                if a:
                    out_[str(fx_names.get(i) or i)[:16]] = a
            return out_
        before_a = actions()
        r = self._mutate(f"挪动画 {e['id']}「{who}」{shift_s:+.2f} 秒", go, clip=e["clip"])
        out = r | {"element": e["id"], "layers": who, "keyframes_moved": len(keep), "action_before": before_a, "action_after": actions(), "ok": True}
        if drop:   # 挪完会落到元素外面去的：看不见，删了
            out["keyframes_dropped"] = {"count": len(drop), "params": sorted({k[1] for k in drop}),
                                        "were_from_s": round(min(k[3] for k in drop) / FPS, 3), "were_to_s": round(max(k[3] for k in drop) / FPS, 3),
                                        "why": "挪完落在元素的终点上或外面（终点那一帧引擎也算看不见），删掉了；值和留下的最后一帧一样时画面不变"}
        if hidden:   # 本来就在元素外面看不见的（比如正好落在终点上的最后一帧），没动
            out["keyframes_outside_untouched"] = {"count": len(hidden), "at_s": sorted({round(k[3] / FPS, 3) for k in hidden})[:4]}
        return out

    def delete_element(self, element, layer=None, contains=None, linked=False):
        """删整个元素；给 layer / contains 时只删里面那层字，贴身包着它的框（标签胶囊）一起删。
        删舞台卡时，和它同起同止的压暗底板、来源行（A 路版式里配这张卡的）报出来；linked=true 一起删"""
        e = self.resolve(element)
        if layer is None and not contains:
            buddies = [x for x in self.elements() if e["role"] == "舞台组件" and x["role"] in ("面板压暗", "来源角标")
                       and abs(x["start_f"] - e["start_f"]) <= 1 and abs(x["end_f"] - e["end_f"]) <= 1]
            gone = buddies if linked else []

            def go():
                self.fc.run("timeline.delete", clips=[e["clip"]] + [x["clip"] for x in gone], ripple=False)
                return {"clip": e["clip"], "also": [x["clip"] for x in gone]}
            r = self._mutate(f"删 {e['id']}（{self._label(e)}）" + ("，连同底板和来源行" if gone else ""), go, clip=e["clip"])
            left = {x["clip"] for x in self.elements()}
            out = r | {"deleted": self.brief(e), "ok": e["clip"] not in left and not any(x["clip"] in left for x in gone),
                       "renumbered": f"V{e['track']} 轨上 {e['id']} 后面的元素编号都减 1（一起删的轨也是）"}
            if gone:
                out["linked_deleted"] = [f"{x['id']} {x['role']}" for x in gone]
            elif buddies:
                out["linked_left"] = [f"{x['id']} {x['role']}" for x in buddies]
                out["linked_note"] = ("配这张卡的压暗底板 / 来源行还在（同起同止）：画面上会留一块空底板。要补一张卡就留着；"
                                      "不要了就撤销这一步，用 linked=true 重删，或者单独删它们")
            return out
        L = self._text_layer(e, layer, contains)
        if len(e.get("layers", [])) <= 1 and not self._hugging(e["clip"], L["layer"]) and \
                len(self.fc.run("graphics.list", clip=e["clip"])["layers"]) <= 1:
            raise SkillError(f"{e['id']} 只有这一层，要删就删整个元素（不给 layer / contains）")
        hug = [n for n, _, _ in self._hugging(e["clip"], L["layer"])]
        doomed = sorted({L["layer"], *hug}, reverse=True)   # 从后往前删：删掉一层以后，后面的层号会往前挪

        def go():
            for n in doomed:
                self.fc.run("graphics.deleteLayer", clip=e["clip"], layer=n)
            return {"clip": e["clip"]}
        r = self._mutate(f"删 {e['id']} 里的「{L['text']}」", go, clip=e["clip"])
        left = [x["text"] for x in self.fc.run("graphics.list", clip=e["clip"])["layers"] if x.get("kind") == "text"]
        return r | {"element": e["id"], "deleted_text": L["text"], "deleted_layers": len(doomed), "left_texts": left,
                    "ok": left.count(L["text"]) < [x.get("text") for x in e["layers"]].count(L["text"])}

    def move_element(self, element, dx=0, dy=0, layer=None, contains=None):
        """把元素（或里面一层字，连贴身的框）挪 dx / dy 像素（向右、向下为正）。有位置动画的层每个位置关键帧一起挪
        （graphics.moveLayers 只改播放头那一帧的关键帧，0.20.1 实测入场上移会变成往下掉），动画不变形"""
        e = self.resolve(element)
        if "layers" not in e:
            raise SkillError(f"{e['id']} 是视频片段，不挪位置；move_element 挪字幕、字卡、金句条这些图形元素")
        dx, dy = round(float(dx or 0), 1), round(float(dy or 0), 1)
        if not dx and not dy:
            raise SkillError("给 dx（向右为正）或 dy（向下为正），单位像素，画面 1920×1080")
        layers = self.fc.run("graphics.list", clip=e["clip"])["layers"]
        if layer is not None or contains:
            L = self._text_layer(e, layer, contains)
            ids = {L["layer"], *[n for n, _, _ in self._hugging(e["clip"], L["layer"])]}
        else:
            ids = {x["layer"] for x in layers}
        targets = [x for x in layers if x["layer"] in ids]
        c = self._clip_json(e["clip"])
        moved = {"keyframes": 0, "static": 0}

        def go():
            for x in targets:
                fx = x.get("effectIndex")
                p = ((c["effects"][fx].get("params") or {}).get("position") if fx is not None and fx < len(c["effects"]) else None) or {}
                kfs = [kf for kf in (p.get("keyframes") or []) if isinstance(kf.get("value"), dict) and "Vec2" in kf["value"]]
                if kfs:
                    for kf in kfs:
                        v = kf["value"]["Vec2"]
                        self.fc.run("effects.setKeyframe", clip=e["clip"], effect=fx, param="position", mediaTime=kf["time"],
                                    value=[round(v["x"] + dx, 2), round(v["y"] + dy, 2)])
                        moved["keyframes"] += 1
                elif x.get("position"):
                    px, py = x["position"]
                    self.fc.run("graphics.set", clip=e["clip"], layer=x["layer"], props={"position": [round(px + dx, 2), round(py + dy, 2)]})
                    moved["static"] += 1
            return {"clip": e["clip"]}
        what = f"「{self._text_layer(e, layer, contains)['text']}」" if (layer is not None or contains) else ""
        r = self._mutate(f"挪位置 {e['id']}{what} {dx:+g}, {dy:+g} px", go, clip=e["clip"])
        return r | {"element": e["id"], "layers_moved": len(targets), "position_keyframes_moved": moved["keyframes"],
                    "static_layers_moved": moved["static"], "ok": True}

    @staticmethod
    def _core(t):
        return re.sub(r"[\s" + re.escape(PUNCT) + r"]", "", t or "")

    def split_caption(self, element, at_text=None, at_s=None):
        """一条字幕拆成两条：at_text 是后半条开头的字（不给就在最靠中间的标点处拆，没有标点就按字数对半），
        at_s 是切开的时刻（不给就按两半的字数比例分时间）。重点色跟着字走"""
        e = self.resolve(element)
        texts = [L for L in e.get("layers", []) if L.get("text")]
        if len(texts) != 1:
            raise SkillError(f"{e['id']} 有 {len(texts)} 层字；split_caption 只拆只有一层字的元素（字幕、金句条）")
        L, t = texts[0], texts[0]["text"]
        n = len(self._core(t))
        if at_text:
            i = t.find(at_text)
            if i <= 0:
                raise SkillError(f"「{at_text}」要是「{t}」后半条的开头（不能是第一个字）")
        else:
            cands = [j + 1 for j, ch in enumerate(t[:-1]) if ch in PUNCT and self._core(t[:j]) and self._core(t[j + 1:])]
            if cands:
                i = min(cands, key=lambda j: abs(len(self._core(t[:j])) - n / 2))
            else:
                cnt, i = 0, len(t) // 2
                for j, ch in enumerate(t):
                    if cnt >= (n + 1) // 2:
                        i = j
                        break
                    cnt += 1 if self._core(ch) else 0
        a, b = t[:i].rstrip(PUNCT), t[i:].lstrip(PUNCT)
        if not self._core(a) or not self._core(b):
            raise SkillError(f"从这里拆「{t}」，有一半没有字")
        s0, e0 = e["start_f"], e["end_f"]
        how = "at_s"
        if at_s is not None:
            f = round(at_s * FPS)
        else:
            f, how = None, None
            tw, fine = self._transcript_chars()
            head = "".join(ch for ch in b if not ch.isspace() and ch not in PUNCT)[:4]
            if tw and head:   # 有逐字时间：后半句第一个字开口的时刻（离这条字幕最近的那一处）
                chars = "".join(c for c, _, _ in tw)
                cands, k = [], chars.find(head)
                while k >= 0:
                    cands.append(tw[k][1])
                    k = chars.find(head, k + 1)
                near = [x for x in cands if s0 / FPS - 0.5 <= x <= e0 / FPS + 0.5]
                if near:
                    f = round(min(near, key=lambda x: abs(x - (s0 + e0) / 2 / FPS)) * FPS)
                    how = "按逐字时间" if fine else "按转写文稿（段里按字数摊开，是估的）"
            if f is None:
                a_s, _ = self._estimate_in_caption(e, t, i, i)
                f = round(a_s * FPS)
                how = "按字数估的（没有逐字时间；用会话开始时的字幕时间、只在念得完的那段里分）"
        if not s0 + MIN_F <= f <= e0 - MIN_F:
            raise SkillError(f"切开的时刻 {f / FPS:.3f} 秒要在 {(s0 + MIN_F) / FPS:.3f}–{(e0 - MIN_F) / FPS:.3f} 秒之间（两半都至少 0.2 秒）")
        res = {}

        def go():
            styles0 = self._layer_now(e["clip"], L["layer"]).get("styles") or []
            self.fc.run("timeline.razor", time=f * TPF, clip=e["clip"])
            c2 = next((c["clip"] for c in self.fc.inspect()["video"][e["track"] - 1]["items"] if c["startFrame"] == f and c["clip"] != e["clip"]), None)
            if c2 is None:
                raise SkillError("FilmCraft 切开以后找不到后半条")
            got = {}
            for clip, part in ((e["clip"], a), (c2, b)):
                self.fc.run("graphics.setText", clip=clip, layer=L["layer"], text=part)
                kept, _ = self._restore_styles(clip, L["layer"], t, part, styles0) if styles0 else ([], [])
                self._keep_cjk_runs(clip, L["layer"], styles0)
                got[clip] = kept
            res.update(c2=c2, kept=got, lost=[t[x.get("start", 0):x.get("end", len(t))] for x in styles0
                                              if t[x.get("start", 0):x.get("end", len(t))] not in a and t[x.get("start", 0):x.get("end", len(t))] not in b])
            return {"clip": e["clip"], "also": [c2]}
        r = self._mutate(f"拆字幕 {e['id']}「{t}」→「{a}」「{b}」", go, clip=e["clip"])
        now = {x["clip"]: x for x in self.elements()}
        p1, p2 = now.get(e["clip"]), now.get(res.get("c2"))
        out = r | {"before": {"text": t, "time": [e["start_s"], e["end_s"]]}, "parts": [self.brief(x) for x in (p1, p2) if x],
                   "split_at_s": round(f / FPS, 3), "timing": how,
                   "renumbered": f"V{e['track']} 轨上后面的元素编号都加 1",
                   "ok": bool(p1 and p2) and [L2["text"] for L2 in p1["layers"]] == [a] and [L2["text"] for L2 in p2["layers"]] == [b]}
        if res.get("lost"):
            out["styles_dropped"] = res["lost"]   # 标了重点的词正好被拆开了
        return out

    def merge_captions(self, element, other=None, sep=None):
        """一条字幕和紧挨着的下一条（或 other 指定的相邻一条）合成一条：时间连起来，字接起来，重点色保留"""
        e = self.resolve(element)
        _, prev, nxt = self._neighbors(e)
        if other is None:
            o = nxt
            if o is None:
                raise SkillError(f"{e['id']} 后面同一轨上没有元素了")
        else:
            o = self.resolve(other)
            if o["track"] != e["track"] or o["clip"] not in [x["clip"] for x in (prev, nxt) if x]:
                raise SkillError(f"{o['id']} 和 {e['id']} 不是同一轨上紧挨着的两条")
        a, b = sorted([e, o], key=lambda x: x["start_f"])
        ta, tb = [L for L in a.get("layers", []) if L.get("text")], [L for L in b.get("layers", []) if L.get("text")]
        if len(ta) != 1 or len(tb) != 1:
            raise SkillError("merge_captions 只合并只有一层字的元素（字幕）")
        if b["start_f"] - a["end_f"] > FPS:
            raise SkillError(f"{a['id']} 和 {b['id']} 中间空了 {(b['start_f'] - a['end_f']) / FPS:.2f} 秒，太远，不合并")
        La, Lb = ta[0], tb[0]
        if sep is None:   # 默认：中文直接接上；两头都是英文或数字时加一个空格
            sep = " " if re.match(r"[A-Za-z0-9]", La["text"][-1:]) and re.match(r"[A-Za-z0-9]", Lb["text"][:1]) else ""
        new = La["text"] + sep + Lb["text"]

        def go():
            sa = self._layer_now(a["clip"], La["layer"]).get("styles") or []
            sb = self._layer_now(b["clip"], Lb["layer"]).get("styles") or []
            self.fc.run("timeline.delete", clips=[b["clip"]], ripple=False)
            self._edge(a, "out", b["end_f"] - a["end_f"])
            self.fc.run("graphics.setText", clip=a["clip"], layer=La["layer"], text=new)
            off = len(La["text"]) + len(sep)
            for st, base, ln in [(x, 0, len(La["text"])) for x in sa] + [(x, off, len(Lb["text"])) for x in sb]:
                style = {k: v for k, v in st.items() if k in self.STYLE_KEYS and v is not None}
                if style:
                    self.fc.run("graphics.setCharStyle", clip=a["clip"], layer=La["layer"], start=base + st.get("start", 0),
                                end=base + st.get("end", ln), style=style)
            self._keep_cjk_runs(a["clip"], La["layer"], sa + sb)
            return {"clip": a["clip"], "also": [b["clip"]]}
        r = self._mutate(f"合并字幕 {a['id']}「{La['text']}」+ {b['id']}「{Lb['text']}」", go, clip=a["clip"])
        me = next((x for x in self.elements() if x["clip"] == a["clip"]), None)
        if sep and any(ch in PUNCT for ch in sep.strip()):
            r = r | {"rule_note": "默认字幕规范是逢标点切开，用标点接成一条偏离了默认（mediar-subtitles）"}
        return r | {"before": [{"element": x["id"], "text": Lx["text"], "time": [x["start_s"], x["end_s"]]} for x, Lx in ((a, La), (b, Lb))],
                    "element": me["id"] if me else None, "text": new, "time": [me["start_s"], me["end_s"]] if me else None,
                    "renumbered": f"V{a['track']} 轨上后面的元素编号都减 1",
                    "ok": bool(me) and me["end_f"] == b["end_f"] and [L["text"] for L in me["layers"]] == [new]}

    def replace_all(self, find, text, role=None, dry_run=False, include_sources=False):
        """把所有元素里的一段字都换掉（「老黄」→「黄仁勋」）；role 只换某类元素。数字卡里滚动的数字不在内（用 set_number）。
        来源角标里是媒体署名（「华尔街日报」），默认不改，include_sources=true 或 role="来源角标" 才改。dry_run=true 只列出会改哪些"""
        if not find:
            raise SkillError("find 不能是空的")
        hits, skipped = [], []
        for e in self.elements():
            if role and e["role"] != role:
                continue
            for L in e.get("layers", []):
                if L.get("text") and find in L["text"]:
                    if (L.get("name") or "").startswith("数字 "):
                        skipped.append(f"{e['id']} 数字卡里滚动的数字「{L['name'][3:]}」（用 set_number 改）")
                    elif e["role"] == "来源角标" and not include_sources and role != "来源角标":
                        i = L["text"].find(find)
                        snip = ("…" if i > 12 else "") + L["text"][max(0, i - 12):i + len(find) + 12] + ("…" if i + len(find) + 12 < len(L["text"]) else "")
                        skipped.append(f"{e['id']} 来源角标「{snip}」（署名默认不改；要改就加 include_sources=true）")
                    else:
                        hits.append((e, L))
        if not hits:
            raise SkillError(f"没有{('「' + role + '」') if role else '哪个元素'}的字里有「{find}」" + (f"；{'；'.join(skipped)}" if skipped else ""))
        if dry_run:
            return {"dry_run": True, "would_change": [{"element": e["id"], "role": e["role"], "before": L["text"], "after": L["text"].replace(find, text)}
                                                      for e, L in hits], "skipped": skipped, "ok": True}
        changes = []

        def go():
            for e, L in hits:
                new = L["text"].replace(find, text)
                fitted, kept, dropped = self._write_text(e["clip"], L["layer"], L["text"], new, find, text)
                changes.append({"element": e["id"], "role": e["role"], "before": L["text"], "after": new}
                               | ({"fitted_boxes": fitted} if fitted else {}) | ({"styles_dropped": dropped} if dropped else {}))
            return {"clip": hits[0][0]["clip"], "also": [e["clip"] for e, _ in hits[1:]]}
        r = self._mutate(f"把「{find}」都换成「{text}」（{len(hits)} 处）", go)
        now = {(x["clip"], L["layer"]): L.get("text") for x in self.elements() for L in x.get("layers", [])}
        ok = all(now.get((e["clip"], L["layer"])) == L["text"].replace(find, text) for e, L in hits)
        out = r | {"changed": changes, "skipped": skipped, "ok": ok}
        if any(c["role"] == "字幕" for c in changes):
            out["voice_note"] = "字幕的字改了：换了词、读音变了的，配音里念的还是原来的，要么重录这几句，要么跟创作者确认不一致没关系；只是写法变了、读音不变的不用管"
        return out

    def set_style(self, element=None, role=None, size=None, color=None, bold=None, layer=None, font=None, cjk_only=False):
        """改字的样式：size 字号（px）、color 颜色（#rrggbb）、bold 粗细、font 字体。element 改一个元素（layer 只改其中一层），
        role 改这一类全部（「全部」是所有带字的元素）；cjk_only 只改字里有中文的层（统一中文字体时数字、英文层不动）"""
        if not element and not role:
            raise SkillError("给 element（一个元素），或者 role（这一类全部，比如「字幕」；「全部」是所有带字的元素）")
        every = role in ("全部", "all")
        cap_role = role == "字幕轨" and not element
        props = {}
        if size is not None:
            if not 12 <= float(size) <= 400:
                raise SkillError("字号要在 12–400 px 之间")
            props["size"] = float(size)
        if color:
            if not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
                raise SkillError(f"颜色写成 #rrggbb，比如 #FF6A00；收到「{color}」")
            props["fill_color"] = color
        if bold is not None:
            props["font_style"] = "Bold" if bold else "Regular"
        if font:
            props["font"] = str(font)[:80]
        if not props:
            raise SkillError("给 size（字号 px）、color（#rrggbb）、bold（true / false）或 font（字体名）")
        caps = [t for t in self._caption_tracks() if not cjk_only or self._cap_cjk(t)] if not element and (every or cap_role) else []
        targets = [] if cap_role else [self.resolve(element)] if element else [x for x in self.elements() if (x.get("layers") if every else x["role"] == role)]
        if not targets and not caps:
            raise SkillError(f"没有「{role}」这类元素" + ("（工程里没有字幕轨，或者字幕轨里没有中文）" if cap_role else ""))
        pairs = []
        for e in targets:
            pairs += [(e, L) for L in ([self._text_layer(e, layer)] if layer is not None else [L for L in e.get("layers", []) if L.get("text")])]
        if cjk_only:
            pairs = [(e, L) for e, L in pairs if any(is_cjk_char(ch) for ch in (L.get("text") or ""))]
        if not pairs and not caps:
            raise SkillError("没有可以改的文字图层" + ("（cjk_only：这些层的字里没有中文）" if cjk_only else ""))
        cap_props = {k2: props[k1] for k1, k2 in (("font", "font"), ("size", "size"), ("fill_color", "color"), ("font_style", "fontStyle")) if k1 in props}

        before = {}
        seq = self._project_json()
        byclip = {c["id"]: c for tr in seq["video_tracks"] for c in tr["items"]}
        for e, L in pairs:
            ps = ((byclip.get(e["clip"]) or {}).get("effects") or [{}] * 99)
            ps = (ps[L["effectIndex"]].get("params") or {}) if L.get("effectIndex") is not None and L["effectIndex"] < len(ps) else {}
            for key, label in (("size", "size"), ("fill_color", "color"), ("font_style", "font_style"), ("font", "font")):
                if key in props and isinstance(ps.get(key), dict) and "value" in ps[key]:
                    v = self._val(ps[key]["value"])
                    before.setdefault(label, [])
                    if v not in before[label]:
                        before[label].append(v)
        for t in caps:   # 字幕轨的样式：size / color / font / fontStyle
            for k1, label in (("font", "font"), ("size", "size"), ("color", "color"), ("fontStyle", "font_style")):
                v = (t.get("style") or {}).get(k1)
                if {"font": "font", "size": "size", "color": "fill_color", "font_style": "font_style"}[label] in props and v is not None \
                        and v not in before.setdefault(label, []):
                    before[label].append(v)

        animated = self._animated_text_layers() if cjk_only and "font" in props else set()
        fonts = self._fonts() if cjk_only and "font" in props else {}
        how, skipped = {}, []

        def go():
            for e, L in pairs:
                hug = self._hugging(e["clip"], L["layer"]) if "size" in props or "font" in props else []   # 换字体字宽也会变
                if cjk_only and "font" in props:   # 只给汉字设：全是汉字整层写，混着的按汉字段写，会滚动的字不动
                    rest = {k: v for k, v in props.items() if k != "font"}
                    if rest:
                        self.fc.run("graphics.set", clip=e["clip"], layer=L["layer"], props=rest)
                    if (e["clip"], L.get("effectIndex")) in animated:
                        skipped.append(e["id"])
                    else:
                        how[(e["clip"], L["layer"])] = self._apply_cjk(e["clip"], L["layer"], props["font"], cur=fonts.get((e["clip"], L["layer"])))
                else:
                    self.fc.run("graphics.set", clip=e["clip"], layer=L["layer"], props=props)
                self._refit(e["clip"], L["layer"], hug)
            for t in caps:   # 字幕轨整条一个样式：Noto Sans CJK SC 只有常规体，跟着用常规体，免得合成粗体出尖刺
                self.fc.run("captions.setStyle", track=t["id"], **cap_props,
                            **({"fontStyle": "Regular"} if cap_props.get("font") == CJK_FONT and "fontStyle" not in cap_props else {}))
            return {"clip": pairs[0][0]["clip"], "also": [e["clip"] for e, _ in pairs[1:]]} if pairs else {}
        what = element or ("全片的字" if every else "全部字幕轨" if cap_role else f"全部{role}") + ("（只改带中文的层）" if cjk_only else "")
        human = "、".join(x for x in (f"字号 {props['size']:g}" if "size" in props else "", f"颜色 {props['fill_color']}" if "fill_color" in props else "",
                                     ("加粗" if props.get("font_style") == "Bold" else "不加粗") if "font_style" in props else "",
                                     f"字体 {props['font']}" if "font" in props else "") if x)
        r = self._mutate(f"改样式 {what}：{human}", go)
        ids = sorted({(e["track"], e["start_f"], e["id"]) for e, _ in pairs})
        out = r | {"layers_changed": len(pairs), "elements": [x[2] for x in ids], "before": before} | \
            ({"caption_tracks_changed": [t.get("label") or t.get("id") for t in caps]} if caps else {}) | {
                   "after": {("color" if k == "fill_color" else k): v for k, v in props.items()}, "ok": True}
        if cjk_only and "font" in props:
            out["layers_changed"] = sum(1 for v in how.values() if v)
            if len(props) == 1:   # 只换字体：只列真改了的元素（已经是这个字体的层没动）
                out["elements"] = [x[2] for x in ids if any(how.get((e["clip"], L["layer"])) for e, L in pairs if e["id"] == x[2])]
            out["font_runs"] = sorted({e["id"] for e, L in pairs if how.get((e["clip"], L["layer"])) == "runs"})
            if skipped:
                out["skipped_animated"] = sorted(set(skipped))
                out["skipped_note"] = ("这几层的字会滚动（数字卡），没法按位置给汉字单独设字体，汉字还是后备字体画的；"
                                       "要整层换就不给 cjk_only（数字也会跟着变样）")
        if caps and cap_props.get("font") == CJK_FONT and "fontStyle" not in cap_props:
            out["caption_note"] = "字幕轨整条一个样式，Noto Sans CJK SC 只有常规体：字幕轨的粗细跟着改成 Regular（合成粗体在数字、标点上会冒尖刺）"
        if len(pairs) > 20 and r["engine_history_steps"] > 1:
            out["history_note"] = f"这一下在引擎里是 {r['engine_history_steps']} 步（每层一步，FilmCraft 不能并成一步），引擎只留最近 200 步"
        return out

    def number_card(self, element, value, kicker, note=None, value_at_s=None, dry_run=False, start_s=None, end_s=None):
        """数字卡：给 element 就把这个舞台组件（时间不变）整张换掉，不给就在 start_s–end_s 的空当里新加一张。
        深色卡片 0.30 秒淡入上移，小标题，大数字念到 value_at_s 时从 0 先快后慢滚到 value（2.4 秒，卡片短时压缩到结束前 0.5 秒滚到位），
        0.6 秒后出注释"""
        e, S0, E0, tr = self._stage_slot(element, start_s, end_s, "number_card")
        pre, goal, dec, suf = self._parse_num(value)
        f_val = max(S0 + 2, math.floor(value_at_s * FPS + 0.5) - LEAD_F) if value_at_s is not None else S0 + 2
        roll = not (dec == 0 and abs(goal) < 10)   # 「3件事」这种个位整数不滚（第六轮：滚的时候闪出「1件事」「2件事」，和口播对不上）
        n = min(round(SWEEP_S * FPS), E0 - OUT_F - 15 - f_val) if roll else 0   # 到位后至少停 0.5 秒，再淡出
        if roll and n < 15 or not roll and E0 - OUT_F - f_val < 15:
            raise SkillError(f"数字 {f_val / FPS:.2f} 秒才出、卡片 {(E0 - OUT_F) / FPS:.2f} 秒就开始淡出，放不下（至少 0.5 秒滚、0.5 秒停）；"
                             "value_at_s 早一点，或者先 retime 把舞台放长")
        final = f"{pre}{self._fmt(goal, dec)}{suf}"
        # 「到位」= 画面上第一次是目标值的那一帧（三次缓出的末尾几帧数已经不变了），和 inspect_element、质检的口径一样
        i_land = next((i for i in range(n + 1) if f"{pre}{self._fmt(goal * (1 - (1 - i / n) ** 3), dec)}{suf}" == final), n) if roll else 0
        ca = self._card_alpha(S0, E0)
        # 注释：数字紧跟卡片出时，照引擎 S 晚 0.6 秒出；数字要等口播念到才出（隔了 1 秒以上）时，注释跟卡片一起出，免得卡片空着
        f_note = S0 + RISE_F if f_val - S0 > FPS else min(f_val + round(0.6 * FPS), E0 - RISE_F - 15)
        removed = self.brief(e, limit=99).get("texts", []) if e else []
        if dry_run:
            return {"dry_run": True, "element": e["id"] if e else None, "added": e is None, "removed_texts": removed,
                    "time": [round(S0 / FPS, 3), round(E0 / FPS, 3)],
                    "rolls_from_s": round(f_val / FPS, 3), "lands_at_s": round((f_val + i_land) / FPS, 3), "ok": True} | \
                self._undo_cost(3 * (4 + int(bool(note))) + 3 + int(bool(e)))
        T = lambda f: f * TPF  # noqa: E731
        cf = self._cjk_font()

        def kf(clip, layer, f, **pr):
            return {"id": "graphics.set", "params": {"clip": clip, "layer": layer, "time": T(f), "keyframe": True, "props": pr}}

        def go():
            self._ensure_video_tracks(tr + 1)
            if e:
                self.fc.run("timeline.delete", clips=[e["clip"]], ripple=False)
            r = self.fc.run("graphics.newShape", shape="rectangle", position=[960, 471], size=[1640, 568], seconds=(E0 - S0) / FPS,
                            time=T(S0), track=tr)
            clip, card = r["clip"], r["layer"]
            self.fc.run("graphics.set", clip=clip, layer=card, props={"fill": True, "stroke": True, "fill_color": CARD_FILL, "stroke_color": CARD_LINE,
                                                                      "stroke_width": 1, "corner_radius": 12, "opacity": ca, "name": "数字卡底"})
            kick = self.fc.run("graphics.newText", clip=clip, text=kicker, size=40, position=[970, 281])["layer"]
            self.fc.run("graphics.set", clip=clip, layer=kick, props={"align": "center", "fill_color": SOFT, "font_style": "Bold", "position": [970, 281]})
            self._apply_cjk(clip, kick, cf, kicker, [])
            x0 = min(q[0] for q in self._layer_now(clip, kick)["quad"])
            dot = self.fc.run("graphics.newShape", clip=clip, shape="rectangle", position=[x0 - 16.5, 266.5], size=[9, 9])["layer"]
            self.fc.run("graphics.set", clip=clip, layer=dot, props={"fill": True, "stroke": False, "fill_color": ACCENT, "corner_radius": 4})
            val = self.fc.run("graphics.newText", clip=clip, text=f"{pre}{self._fmt(0, dec)}{suf}" if roll else final, size=230,
                              position=[966, 512])["layer"]
            self.fc.run("graphics.set", clip=clip, layer=val, props={"align": "center", "fill_color": ACCENT, "font_style": "Bold", "position": [966, 512],
                                                                     "name": "数字 " + value})
            if not roll:   # 不滚的数字是固定的字：汉字可以按位置单独设字体（滚动的不行）
                self._apply_cjk(clip, val, cf, final, [])
            steps = [kf(clip, card, S0, opacity=0, position=[960, 481]), kf(clip, card, S0 + RISE_F, opacity=ca, position=[960, 471])]
            for layer, x, y in ((dot, x0 - 16.5, 266.5), (kick, 970, 281)):
                steps += [kf(clip, layer, S0, opacity=0, position=[x, y + 12]), kf(clip, layer, S0 + RISE_F, opacity=100, position=[x, y])]
            steps += [kf(clip, val, S0, opacity=0), kf(clip, val, f_val, opacity=0, position=[966, 524]),
                      kf(clip, val, f_val + RISE_F, opacity=100, position=[966, 512])]
            for i in range(n + 1) if roll else ():   # 每帧一个文字关键帧，三次缓出 0 → 目标值
                steps.append(kf(clip, val, f_val + i, text=f"{pre}{self._fmt(goal * (1 - (1 - i / n) ** 3), dec)}{suf}"))
            if note:
                nt = self.fc.run("graphics.newText", clip=clip, text=note, size=64, position=[960, 603])["layer"]
                self.fc.run("graphics.set", clip=clip, layer=nt, props={"align": "center", "fill_color": SOFT, "font_style": "Bold", "position": [960, 603]})
                self._apply_cjk(clip, nt, cf, note, [])
                steps += [kf(clip, nt, S0, opacity=0), kf(clip, nt, f_note, opacity=0, position=[960, 615]),
                          kf(clip, nt, f_note + RISE_F, opacity=100, position=[960, 603])]
            steps = self._merged(steps)
            for i in range(0, len(steps), 200):
                res = self.fc.batch(steps[i:i + 200])
                if res.get("failed"):
                    raise SkillError(f"数字卡动画失败：{json.dumps(res, ensure_ascii=False)[:600]}")
            self.fc.run("sequence.applyVideoTransition", clip=clip, effect="cross_dissolve", frames=OUT_F, edge="out", align="end")
            return {"clip": clip, "also": [e["clip"]] if e else []}
        what = f"换成数字卡 {e['id']}" if e else f"加数字卡 {S0 / FPS:.2f}–{E0 / FPS:.2f} 秒"
        r = self._mutate(f"{what}：{kicker} {value}", go)
        ne = next((x for x in self.elements() if x["clip"] == r["clip"]), None)
        return r | {"element": ne["id"] if ne else None, "replaced": e["id"] if e else None, "added": e is None, "removed_texts": removed,
                    "time": [round(S0 / FPS, 3), round(E0 / FPS, 3)],
                    "said_at_s": value_at_s, "rolls_from_s": round(f_val / FPS, 3), "lands_at_s": round((f_val + i_land) / FPS, 3),
                    "holds_s": round((E0 - OUT_F - f_val - i_land) / FPS, 2), "note_at_s": round(f_note / FPS, 3) if note else None,
                    "rolls": roll,
                    "new_clip": r["clip"], "ok": bool(ne) and (ne["start_f"], ne["end_f"]) == (S0, E0)} | ({"note": self.ADDED_NOTE} if e is None else {})

    LIST_MAX = {"agenda": 4, "grid": 10}
    LIST_GAP_S = 0.5    # 两项亮起至少隔 0.5 秒：上一项的橙框 0.2 + 0.27 秒才亮全，挨太近会闪

    @staticmethod
    def _cjk_steps(text):
        """给这层字设中文字体要多少步：全是汉字的建层时就写好（0 步），混排的每段汉字一步（字符样式）"""
        if not text or all(HAN_RE.match(ch) for ch in text):
            return 0
        return len(re.findall(r"[\u4e00-\u9fff\u3400-\u4dbf\uf900-\ufaff]+", text))

    @staticmethod
    def _text_units(text):
        """估字宽（字号的倍数）：汉字、全角标点算 1，数字、英文、半角标点算 0.6（Bold，偏宽地估）"""
        return sum(1.0 if ord(ch) >= 0x2E80 else 0.6 for ch in text)

    def _near_caption(self, text, lo, hi):
        """卡上的字和口播不完全一样（卡上「手里的牌」、口播「牌桌上每一方手里有什么牌」）：在 lo–hi 秒开始的字幕里找和它共有的最长一段
        （至少 2 个字、至少卡上字数的一半），取那条字幕的开头（引擎 S 的卡跟着句子出）。返回 (秒, 字幕, 共有的字) 或 None"""
        q = "".join(ch for ch in text if ch not in PUNCT and not ch.isspace())
        need, best = max(2, math.ceil(len(q) / 2)), None
        for e in self.elements():
            if e["role"] != "字幕" or not lo <= e["start_s"] <= hi:
                continue
            t = "".join(L.get("text") or "" for L in e.get("layers", []))
            sub = next((q[i:i + n] for n in range(len(q), need - 1, -1) for i in range(len(q) - n + 1) if q[i:i + n] in t), None)
            if sub and (best is None or len(sub) > len(best[2]) or len(sub) == len(best[2]) and e["start_s"] < best[0]):
                best = (e["start_s"], t, sub)
        return best

    def _list_times(self, texts, given, S0, E0, sentence=False):
        """每项亮起的时刻（秒）和出处：给了 at_s 用它；没给就在这张卡的时间里找口播念到这几个字的地方（按顺序往后找）；
        都找不到的按顺序插在前后两项之间（排在最后的每项隔 0.6 秒）。一项都没有时间时返回 None（各项依次出来，不跟口播亮）。
        sentence（目录卡）：每项都在念到它的那句字幕开头亮，一张卡一个口径（第七轮复测：认得出原词的在词上、认不出的在句首，
        同一张卡节奏不齐）；名单宫格在念到名字的那个词上亮"""
        lo, hi = S0 / FPS - 0.3, (E0 - OUT_F - 15) / FPS   # 亮起以后至少亮 0.5 秒再淡出
        out, src, prev = [], [], lo
        for t, g in zip(texts, given):
            if g is not None:
                out.append(float(g))
                src.append("给的")
                prev = float(g)
                continue
            hit, how, cands = None, "口播", []   # (时刻, 出处, 优先级)
            try:
                for m in self.locate_words(t)["matches"]:
                    cap = (m["caption_time"][0], m["caption"]) if m.get("caption_time") else None
                    if cap is None:   # 逐字时间找到的：看它落在哪条字幕里
                        x = next((x for x in self.elements() if x["role"] == "字幕" and x["start_s"] <= m["word_from_s"] < x["end_s"]), None)
                        cap = (x["start_s"], self._label(x)) if x else None
                    cands.append((m["word_from_s"], "口播", 1 if sentence and cap else 0))
                    if cap:   # 目录卡按句首；名单卡在词上，词在字幕末尾、念到时卡片快淡出了才退到句首
                        cands.append((cap[0], f"字幕「{cap[1]}」开头（念到「{t}」的那句）" if sentence else
                                      f"字幕「{cap[1]}」开头（念到「{t}」时卡片快淡出了）", 0 if sentence else 1))
            except SkillError:
                pass
            floor = prev + self.LIST_GAP_S if prev > lo else lo   # 比上一项至少晚 0.5 秒：同一句念到两项时，后一项退到词上
            ok = [c for c in cands if floor - 1e-6 <= c[0] <= hi]
            if ok:
                hit, how, _ = min(ok, key=lambda c: (c[2], c[0]))
            if hit is None:
                near = self._near_caption(t, floor - 1e-6, hi)
                if near:
                    hit, how = near[0], f"字幕「{near[1]}」开头（卡上的字口播里没有原样念，按共有的「{near[2]}」认的）"
            out.append(hit)
            src.append(how if hit is not None else None)
            if hit is not None:
                prev = hit
        known = [i for i, t in enumerate(out) if t is not None]
        if not known:
            return None, src
        start = S0 / FPS
        for i, t in enumerate(out):
            if t is not None:
                continue
            a = max((k for k in known if k < i), default=None)
            b = min((k for k in known if k > i), default=None)
            if a is not None and b is not None:
                out[i] = out[a] + (out[b] - out[a]) * (i - a) / (b - a)
            elif b is not None:        # 排在第一个有时间的项前面：从卡片开头均匀排到它
                out[i] = start + (out[b] - start) * i / b
            else:
                out[i] = out[a] + 0.6 * (i - a)
            src[i] = "按顺序排"
        return [round(t, 3) for t in out], src

    def list_card(self, items, title=None, element=None, start_s=None, end_s=None, title_at_s=None, layout=None, dry_run=False):
        """目录卡 / 名单宫格：2–4 项排成一行议程卡（「讲清楚三件事」），
        4–10 项排成宫格（「牌桌上坐着五方」）。议程卡每项念到时上浮出现、0.2 秒后亮橙框，下一项念到时上一项退到 42%；
        宫格开头一起出（每格隔 0.07 秒），念到哪格哪格亮橙框、橙底，其余退到 45%。
        给 element 就整张换掉这个舞台组件，不给就在 start_s–end_s 的空当里新加一张；素片上（下面没有压暗底板）垫一张半透明卡底"""
        if not isinstance(items, list) or not items:
            raise SkillError("items 要是一串项：字符串，或者 {text, at_s, no}")
        its = [{"text": x} if isinstance(x, str) else dict(x) for x in items]
        texts = [str(x.get("text") or "").strip() for x in its]
        if not all(texts):
            raise SkillError("每项都要有字（text）")
        n = len(its)
        layout = layout or ("agenda" if n <= 3 else "grid")
        if layout not in self.LIST_MAX:
            raise SkillError(f"layout 是 agenda（一行议程卡）或 grid（宫格），收到「{layout}」")
        if not 2 <= n <= self.LIST_MAX[layout]:
            raise SkillError(f"{'议程卡' if layout == 'agenda' else '宫格'}放 2–{self.LIST_MAX[layout]} 项，收到 {n} 项"
                             + ("：5 项以上用 layout=grid" if layout == "agenda" and n > 4 else ""))
        if title is not None and self._text_units(title) > 20:
            raise SkillError(f"标题「{title}」太长：这是卡片上方的小标题（26 px），20 个字以内")
        e, S0, E0, tr = self._stage_slot(element, start_s, end_s, "list_card")
        times, srcs = self._list_times(texts, [x.get("at_s") for x in its], S0, E0, sentence=layout == "agenda")
        last_ok = (E0 - OUT_F - 15) / FPS
        if times:
            for i, t in enumerate(times):
                if t < S0 / FPS - 0.3 or t > last_ok:
                    raise SkillError(f"第 {i + 1} 项「{texts[i]}」{t} 秒亮起，要在这张卡（{S0 / FPS:.3f}–{E0 / FPS:.3f} 秒）里、"
                                     f"开始淡出前 0.5 秒（{last_ok:.3f} 秒）之前" + ("（这个时间是按顺序排出来的，给它 at_s）" if srcs[i] == "按顺序排" else ""))
                if i and t < times[i - 1]:
                    raise SkillError(f"第 {i + 1} 项「{texts[i]}」{t} 秒亮起，比第 {i} 项（{times[i - 1]} 秒）还早：items 按念到的先后排")
                if i and t - times[i - 1] < self.LIST_GAP_S - 1e-6:
                    raise SkillError(f"第 {i} 项和第 {i + 1} 项亮起只隔 {t - times[i - 1]:.2f} 秒（{times[i - 1]} → {t}），至少隔 {self.LIST_GAP_S} 秒；"
                                     f"出处：{srcs[i - 1] or '—'} / {srcs[i] or '—'}。给 at_s 改开，或者两项并成一项")
        fr_of = lambda t: max(S0, math.floor(t * FPS + 0.5) - LEAD_F)  # noqa: E731
        on = [fr_of(t) for t in times] if times else None
        if not on:   # 没有时间：议程卡每 0.3 秒出一张，宫格一起出，都不亮
            on_rise = [S0 + i * round(0.3 * FPS) for i in range(n)] if layout == "agenda" else None
        else:
            on_rise = on if layout == "agenda" else None
        skeleton = bool(on) and layout == "agenda" and on[0] - S0 > FPS
        ca = self._card_alpha(S0, E0)
        base = ca < 100
        L, R = (180, 1740) if base else (140, 1780)   # 有卡底时往里收 40 px，卡底本身还在舞台区（x 140–1780）里
        if layout == "agenda":
            gap, h, nsize, hsize, hmin = 24, 245, 72, 76, 44
            w = (R - L - gap * (n - 1)) / n
            cells = [(L + i * (w + gap), 379, w, h) for i in range(n)]
            dot_y, title_y, top, bottom = 334, 348, 322, 624
            no_dx, no_dy, hd_dx, hd_dy = 42, 96, 42, 196
            nos = [str(x.get("no") or f"{i + 1:02d}") for i, x in enumerate(its)]
        else:
            cols = n if n <= 5 else math.ceil(n / 2)
            rows = math.ceil(n / cols)
            gap, h, nsize, hsize, hmin = 12, 140, 48, 42, 28
            w = (R - L - gap * (cols - 1)) / cols
            dy = round(473 - (305 + 360 + rows * 152 - 12) / 2)   # 一行时整块挪到舞台中间（两行就是 A 路的位置）
            cells = [(L + (i % cols) * (w + gap), 360 + dy + (i // cols) * 152, w, h) for i in range(n)]
            dot_y, title_y, top, bottom = 315 + dy, 329 + dy, 305 + dy, 360 + dy + rows * 152 - 12
            no_dx, no_dy, hd_dx, hd_dy = 27, 57, 22, 106
            nos = [str(x.get("no") or i + 1) for i, x in enumerate(its)]
        avail = w - 2 * hd_dx
        sizes = []
        for i, t in enumerate(texts):
            s = min(hsize, math.floor(avail / max(1.0, self._text_units(t))))
            if s < hmin:
                raise SkillError(f"第 {i + 1} 项「{t}」放不下：{n} 项时每项 {w:.0f} px 宽，{hsize} px 的字约 {int(avail // hsize)} 个、"
                                 f"缩到 {hmin} px 也只有约 {int(avail // hmin)} 个字。字改短一点" + ("，或者少放几项" if layout == "grid" else "，或者 layout=grid"))
            sizes.append(s)
        removed = self.brief(e, limit=99).get("texts", []) if e else []
        f_title = fr_of(title_at_s) if title_at_s is not None else S0
        plan_items = [{"text": t, "no": nos[i], "size": sizes[i]} | ({"at_s": times[i], "at_from": srcs[i], "lit_from_s": round(
            (on[i] + (round(0.2 * FPS) if layout == "agenda" else 0)) / FPS, 3)} if times else {}) for i, t in enumerate(texts)]
        info = {"layout": layout, "items": plan_items, "time": [round(S0 / FPS, 3), round(E0 / FPS, 3)], "highlight": bool(times),
                "card_base": base} | ({"preview_boxes": "第一项念到之前框和编号先灰着出，卡上不留空板"} if skeleton else {}) | ({"timing_note": "没给 at_s、口播里也没找到这几个字：各项依次出来，不跟着口播一项项亮；"
                                                     "要跟口播就给每项 at_s（先用 locate_words 找）"} if not times else {})
        if dry_run:
            layers = int(base) + 1 + int(bool(title)) + n * (3 + int(bool(on)) * (1 + int(layout == "grid")))
            est = 3 * layers + 1 + int(bool(e)) + sum(self._cjk_steps(t) for t in texts + ([title] if title else []))
            return {"dry_run": True, "element": e["id"] if e else None, "added": e is None, "removed_texts": removed, **info, "ok": True} | self._undo_cost(est)
        T = lambda f: f * TPF  # noqa: E731
        cf = self._cjk_font()

        def kf(clip, layer, f, **pr):
            return {"id": "graphics.set", "params": {"clip": clip, "layer": layer, "time": T(f), "keyframe": True, "props": pr}}

        def st(clip, layer, **pr):
            return {"id": "graphics.set", "params": {"clip": clip, "layer": layer, "props": pr}}

        def go():
            self._ensure_video_tracks(tr + 1)
            if e:
                self.fc.run("timeline.delete", clips=[e["clip"]], ripple=False)
            steps, clip = [], None

            def shape(x, y, ww, hh, **pr):
                nonlocal clip
                p = {"shape": "rectangle", "position": [round(x + ww / 2, 1), round(y + hh / 2, 1)], "size": [round(ww, 1), round(hh, 1)]}
                p |= {"clip": clip} if clip else {"seconds": (E0 - S0) / FPS, "time": T(S0), "track": tr}
                r = self.fc.run("graphics.newShape", **p)
                clip = r["clip"]
                steps.append(st(clip, r["layer"], **pr))
                return r["layer"]

            def text(t, size, x, y, color, name, font=None):
                lay = self.fc.run("graphics.newText", clip=clip, text=t, size=size, position=[round(x, 1), round(y, 1)])["layer"]
                pr = {"align": "left", "fill_color": color, "font_style": "Bold", "position": [round(x, 1), round(y, 1)], "name": name}
                if font and all(HAN_RE.match(ch) for ch in t):
                    pr["font"] = font
                steps.append(st(clip, lay, **pr))
                return lay

            card = None
            if base:
                card = shape(140, top - 40, 1640, bottom - top + 80, fill=True, stroke=True, fill_color=CARD_FILL, stroke_color=CARD_LINE,
                             stroke_width=1, corner_radius=12, opacity=ca, name="列表卡底")
            dot = shape(L, dot_y, 9, 9, fill=True, stroke=False, fill_color=ACCENT, corner_radius=4, name="标题点")
            ttl = text(title, 26, L + 18, title_y, SOFT, "标题 " + title, cf) if title else None
            lay = []
            # 少建层（第七轮：官方版没有撤销分组，一层要 3 步，宫格原来 6 层一格、一张 106 步，几张卡就把引擎的 200 步吃光）：
            # 灰编号和橙编号是同一层的颜色关键帧。宫格的 5% 橙底还是单独一层：带透明度的填充色（#FF6A000D）0.20.1 存得下、
            # 画出来却是实心橙（实测）
            base_no = MUTED if layout == "agenda" else SOFT
            for i, (x, y, ww, hh) in enumerate(cells):
                rad = 12 if layout == "agenda" else 10
                bx = shape(x, y, ww, hh, fill=True, stroke=True, fill_color=CARD_FILL, stroke_color=CARD_LINE, stroke_width=1, corner_radius=rad,
                           opacity=ca, name=f"第{i + 1}项 框")
                tint = shape(x, y, ww, hh, fill=True, stroke=False, fill_color=ACCENT, corner_radius=rad, opacity=TINT,
                             name=f"第{i + 1}项 橙底") if layout == "grid" and on else None
                ring = shape(x, y, ww, hh, fill=False, stroke=True, stroke_color=ACCENT, stroke_width=2, corner_radius=rad,
                             name=f"第{i + 1}项 橙框") if on else None
                hd = text(texts[i], sizes[i], x + hd_dx, y + hd_dy, INK, f"第{i + 1}项", cf)
                no = text(nos[i], nsize, x + no_dx, y + no_dy, base_no, f"第{i + 1}项 编号")
                lay.append((bx, tint, ring, hd, no, x, y, ww, hh))
            # 入场
            if card is not None:
                cx, cy = 960, (top - 40 + bottom + 40) / 2
                steps += [kf(clip, card, S0, opacity=0, position=[cx, cy + 10]), kf(clip, card, S0 + RISE_F, opacity=ca, position=[cx, cy])]
            heads = [(dot, L + 4.5, dot_y + 4.5)] + ([(ttl, L + 18, title_y)] if ttl else [])
            for layer, x, y in heads:
                steps += [kf(clip, layer, S0, opacity=0, position=[x, y + 12])] if f_title > S0 else []
                steps += [kf(clip, layer, f_title, opacity=0, position=[x, y + 12]), kf(clip, layer, f_title + RISE_F, opacity=100, position=[x, y])]
            dim = AGENDA_DIM if layout == "agenda" else GRID_DIM
            first = on[0] if on else None
            for i, (bx, tint, ring, hd, no, x, y, ww, hh) in enumerate(lay):
                full = [(bx, ca), (no, 100), (hd, 100)]
                pos = {bx: (x + ww / 2, y + hh / 2), no: (x + no_dx, y + no_dy), hd: (x + hd_dx, y + hd_dy)}
                f_in = on_rise[i] if layout == "agenda" else S0 + round(0.07 * i * FPS)
                lift = 12 if layout == "agenda" else 8
                for layer, a in full:
                    px, py = pos[layer]
                    if skeleton and layer != hd:   # 议程卡第一项晚过 1 秒：框和编号先灰着出（不留空板），念到这一项再亮起来
                        f_sk, d = S0 + round(0.07 * i * FPS), round(a * dim / 100, 1)
                        steps += ([kf(clip, layer, S0, opacity=0, position=[px, py + lift])] if f_sk > S0 else []) + [
                            kf(clip, layer, f_sk, opacity=0, position=[px, py + lift]), kf(clip, layer, f_sk + RISE_F, opacity=d, position=[px, py]),
                            kf(clip, layer, f_in, opacity=d), kf(clip, layer, f_in + SETTLE_F, opacity=a)]
                        continue
                    steps += [kf(clip, layer, S0, opacity=0, position=[px, py + lift])] if f_in > S0 else []
                    steps += [kf(clip, layer, f_in, opacity=0, position=[px, py + lift]), kf(clip, layer, f_in + RISE_F, opacity=a, position=[px, py])]
                if not on:
                    continue
                on0, on1 = on[i], (on[i + 1] if i + 1 < n else None)
                lit = on0 + (round(0.2 * FPS) if layout == "agenda" else 0)
                steps += [kf(clip, ring, S0, opacity=0), kf(clip, ring, lit, opacity=0), kf(clip, ring, lit + LIT_F, opacity=100),
                          kf(clip, no, lit, fill_color=base_no), kf(clip, no, lit + LIT_F, fill_color=ACCENT)]
                if tint is not None:
                    steps += [kf(clip, tint, S0, opacity=0), kf(clip, tint, lit, opacity=0), kf(clip, tint, lit + LIT_F, opacity=TINT)]
                    steps += [kf(clip, tint, on1, opacity=TINT), kf(clip, tint, on1 + LIT_F, opacity=0)] if on1 is not None else []
                if on1 is not None:
                    steps += [kf(clip, ring, on1, opacity=100), kf(clip, ring, on1 + LIT_F, opacity=0),
                              kf(clip, no, on1, fill_color=ACCENT), kf(clip, no, on1 + LIT_F, fill_color=base_no)]
                back = SETTLE_F if layout == "agenda" else LIT_F
                for layer, a in full:
                    d = round(a * dim / 100, 1)
                    if layout == "grid" and i > 0:   # 宫格：第一格念到以后，还没念到的格先退后，念到再亮回来
                        d0 = max(first, f_in + RISE_F)
                        if d0 + LIT_F <= on0:
                            steps += [kf(clip, layer, d0, opacity=a), kf(clip, layer, d0 + LIT_F, opacity=d),
                                      kf(clip, layer, on0, opacity=d), kf(clip, layer, on0 + LIT_F, opacity=a)]
                    if on1 is not None:
                        steps += [kf(clip, layer, on1, opacity=a), kf(clip, layer, on1 + back, opacity=d)]
            steps = self._merged(steps)
            for i in range(0, len(steps), 200):
                res = self.fc.batch(steps[i:i + 200])
                if res.get("failed"):
                    raise SkillError(f"列表卡动画失败：{json.dumps(res, ensure_ascii=False)[:600]}")
            # 估的字宽不准时（英文多、字体不一样）按实际宽度再缩一次；混着数字、英文的层只给汉字段设中文字体
            # （全是汉字的层建的时候已经写了字体，不再多占一步）
            boxes = self._layer_boxes(clip)
            for i, (bx, tint, ring, hd, no, x, y, ww, hh) in enumerate(lay):
                b = boxes.get(hd, {}).get("box")
                if b and b[2] - b[0] > avail + 2:
                    sizes[i] = max(hmin, math.floor(sizes[i] * avail / (b[2] - b[0])))
                    self.fc.run("graphics.set", clip=clip, layer=hd, props={"size": sizes[i]})
                if not all(HAN_RE.match(ch) for ch in texts[i]):
                    self._apply_cjk(clip, hd, cf, texts[i], [])
            if ttl is not None and not all(HAN_RE.match(ch) for ch in title):
                self._apply_cjk(clip, ttl, cf, title, [])
            self.fc.run("sequence.applyVideoTransition", clip=clip, effect="cross_dissolve", frames=OUT_F, edge="out", align="end")
            return {"clip": clip, "also": [e["clip"]] if e else []}
        kind = "目录卡" if layout == "agenda" else "宫格"
        what = f"换成{kind} {e['id']}" if e else f"加{kind} {S0 / FPS:.2f}–{E0 / FPS:.2f} 秒"
        r = self._mutate(f"{what}：{title + '：' if title else ''}{'、'.join(texts)}", go)
        for it, s in zip(info["items"], sizes):
            it["size"] = s
        ne = next((x for x in self.elements() if x["clip"] == r["clip"]), None)
        out = r | {"element": ne["id"] if ne else None, "replaced": e["id"] if e else None, "added": e is None, "removed_texts": removed, **info,
                   "new_clip": r["clip"], "ok": bool(ne) and (ne["start_f"], ne["end_f"]) == (S0, E0)}
        if e is None:
            out["note"] = self.ADDED_NOTE
        if r.get("engine_history_steps", 0) > 60:
            out["history_note"] = f"这一下在引擎里是 {r['engine_history_steps']} 步（每层建一步、设一步），引擎只留最近 200 步"
        return out

    def source_line(self, element, text):
        """舞台卡的来源行（A 路 a_chrome，引擎 S R6：每个事实有来源小字）：V6 轨上一行 22 px 灰字（#999999 常规体），左对齐在 x140、
        基线 y860（来源行分区 y830–874），和舞台卡同起同止；这张卡里的插入镜头放完才出，0.3 秒淡入，最后 0.3 秒叠化淡出。
        这张卡已经有同起同止的来源行就只改字（set_text，样式不动），没有就新建一条"""
        e = self.resolve(element)
        if e["role"] != "舞台组件":
            raise SkillError(f"{e['id']} 是{e['role']}：来源行配的是舞台卡（数字卡、目录卡、划掉卡……）")
        text = (text or "").strip()
        if not text:
            raise SkillError("来源行要有字，如「数据：英伟达财报」；没有出处的重绘数据写「示意」")
        if self._text_units(text) > 70:
            raise SkillError(f"来源行一行放不下：「{text}」约 {self._text_units(text):.0f} 个字宽，舞台宽 1640 px、22 px 的字最多约 70 个")
        S0, E0 = e["start_f"], e["end_f"]
        srcs = [x for x in self.elements() if x["role"] == "来源角标" and x["start_f"] < E0 and x["end_f"] > S0]
        mine = [x for x in srcs if abs(x["start_f"] - S0) <= 1 and abs(x["end_f"] - E0) <= 1]
        if mine:   # 已经有：只改字。来源行那层是来源行分区里的字（同一个片段里可能还有顶部的「示意」角标）
            x = mine[0]
            boxes = self._layer_boxes(x["clip"])
            lay = [L for L in x.get("layers", []) if L.get("text") and boxes.get(L["layer"]) and
                   ZONES["来源行"][1] - ZONE_TOL <= (boxes[L["layer"]]["box"][1] + boxes[L["layer"]]["box"][3]) / 2 <= ZONES["来源行"][3] + ZONE_TOL]
            if not lay:
                raise SkillError(f"{x['id']} 里没有在来源行位置（y830–874）的字，改它用 set_text")
            r = self.set_text(x["id"], text, layer=lay[0]["layer"])
            return r | {"source_element": x["id"], "for": e["id"], "added": False}
        if srcs:
            x = srcs[0]
            raise SkillError(f"这张卡（{e['start_s']}–{e['end_s']} 秒）的时间里来源行轨上已经有 {x['id']}「{self._label(x)}」（{x['start_s']}–{x['end_s']} 秒），"
                             "起止和这张卡不一样：改它的字用 set_text，或者先删掉它再加")
        cuts = [x for x in self.elements() if x["role"] == "插入镜头" and x["start_f"] < E0 and x["end_f"] > S0]
        f_src = max([S0] + [x["end_f"] for x in cuts])   # 插入镜头期间不显示（A 路：参考片 1.0 / 4.0 秒）
        if f_src > E0 - OUT_F - 15:
            raise SkillError(f"{e['id']} 这段几乎整段都是插入镜头（放到 {f_src / FPS:.2f} 秒），来源行出来就要淡出了：插入镜头上的出处写在新闻条里")
        T = lambda f: f * TPF  # noqa: E731
        cf = self._cjk_font()
        shadow = self._card_alpha(S0, E0) < 100   # 下面没有压暗底板（素片）：灰色小字压在实拍上，照 A 路插入镜头上的出处加阴影

        def go():
            self._ensure_video_tracks(self.SOURCE_TRACK)
            r = self.fc.run("graphics.newText", text=text, size=22, position=[140, 860], seconds=(E0 - S0) / FPS, time=T(S0),
                            track=self.SOURCE_TRACK - 1)
            clip, lay = r["clip"], r["layer"]
            kf = lambda f, a: {"id": "graphics.set", "params": {"clip": clip, "layer": lay, "time": T(f), "keyframe": True, "props": {"opacity": a}}}  # noqa: E731
            steps = [{"id": "graphics.set", "params": {"clip": clip, "layer": lay, "props": {"align": "left", "fill_color": MUTED, "font_style": "Regular",
                                                                                            "position": [140, 860], "name": "来源 " + text}
                                                       | ({"shadow": True} if shadow else {})}}]
            steps += ([kf(S0, 0)] if f_src > S0 else []) + [kf(f_src, 0), kf(f_src + RISE_F, 100)]
            res = self.fc.batch(self._merged(steps))
            if res.get("failed"):
                raise SkillError(f"来源行失败：{json.dumps(res, ensure_ascii=False)[:600]}")
            self._apply_cjk(clip, lay, cf, text, [], punct=True)   # 常规体：全角标点也划进中文段
            self.fc.run("sequence.applyVideoTransition", clip=clip, effect="cross_dissolve", frames=OUT_F, edge="out", align="end")
            return {"clip": clip}
        r = self._mutate(f"加来源行 {e['id']}：{text}", go)
        ne = next((x for x in self.elements() if x["clip"] == r["clip"]), None)
        return r | {"element": ne["id"] if ne else None, "for": e["id"], "added": True, "text": text, "time": [e["start_s"], e["end_s"]],
                    "visible_from_s": round(f_src / FPS, 3), "shadow": shadow, "ok": bool(ne) and (ne["start_f"], ne["end_f"]) == (S0, E0)}

    CUT_TRACK = next(t for t, r in ROLES.items() if r == "插入镜头字卡")   # A 路版式：实拍上的字在 V5
    DIM_TRACK = next(t for t, r in ROLES.items() if r == "面板压暗")

    def footage_text(self, element, eyebrow=None, news=None, start_s=None, end_s=None, news_at_s=None, dry_run=False):
        """实拍上的字（A 路 a_cutaway_cards，引擎 S 的 cutaway eyebrow / lower）：左上眉标（橙点 + 27 px 白字，带阴影），
        下三分之一新闻条（橙色标签 + 白条黑字标题 + 下面一行出处小字）。element 是插入镜头或背景镜头，默认整段，start_s / end_s 只要其中一段。
        放在 V5（插入镜头字卡）；V3 这段空着时垫一层上下压暗（stage.html #cutshade：上 35% 黑、下 60% 黑，正片叠底）。
        眉标跟镜头一起出，新闻条晚 0.25 秒（news_at_s 可以改），0.18 秒叠化淡出"""
        e = self.resolve(element)
        if e["role"] not in ("插入镜头", "背景镜头"):
            raise SkillError(f"{e['id']} 是{e['role']}：眉标、新闻条加在实拍上（插入镜头、背景镜头）；舞台卡上的字用卡片技能")
        if not eyebrow and not news:
            raise SkillError("eyebrow（眉标）和 news（新闻条 {label, title, source}）至少给一个")
        eyebrow = (eyebrow or "").strip()
        if eyebrow and len(eyebrow) > 16:   # qa_s.py G2：眉标 >14 字警告、>16 字失败
            raise SkillError(f"眉标「{eyebrow}」{len(eyebrow)} 字，最多 16 字（14 字以内为宜），如「英伟达总部 · 11月23日」")
        if news:
            if not isinstance(news, dict) or not (news.get("title") or "").strip():
                raise SkillError("news 是 {label, title, source}：title 必填（≤16 字），label 是左边橙色小标签（≤6 字，如日期），source 是出处小字")
            label, title, nsrc = (news.get("label") or "").strip(), news["title"].strip(), (news.get("source") or "").strip()
            if len(title) > 16 or len(label) > 6:
                raise SkillError(f"新闻条标题 ≤16 字、标签 ≤6 字：现在是 {len(title)} / {len(label)} 字")
        S0 = e["start_f"] if start_s is None else round(start_s * FPS)
        E0 = e["end_f"] if end_s is None else round(end_s * FPS)
        if not e["start_f"] <= S0 < E0 <= e["end_f"] or E0 - S0 < FPS:
            raise SkillError(f"时间要在 {e['id']}（{e['start_s']}–{e['end_s']} 秒）里面，至少 1 秒")
        busy = [x for x in self.elements() if x["role"] == "插入镜头字卡" and x["start_f"] < E0 and x["end_f"] > S0]
        into = None
        if busy:   # 同一段、footage_text 加的字卡：缺眉标补眉标、缺新闻条补新闻条（第七轮：先加新闻条以后补不上眉标，只好放占位字）
            b = busy[0]
            names = [L.get("name") or "" for L in b.get("layers", [])]
            has_eb, has_news = any(x.startswith("眉标 ") for x in names), "新闻条标题" in names
            same = (b["start_f"], b["end_f"]) == (S0, E0) and (has_eb or has_news)
            clash = [w for w, want, has in (("眉标", eyebrow, has_eb), ("新闻条", news, has_news)) if want and has]
            if not same or clash:
                raise SkillError(f"{b['start_s']}–{b['end_s']} 秒实拍上已经有字 {b['id']}「{self._label(b)}」"
                                 + (f"，已经有{'、'.join(clash)}" if same and clash else "") + "：改字用 set_text，不要了先删掉它"
                                 + ("" if same else "；要往这段补眉标或新闻条，start_s / end_s 给和它一样的时间"))
            into = b
        f_news = max(S0, math.floor(news_at_s * FPS + 0.5) - LEAD_F) if news_at_s is not None else S0 + round(0.25 * FPS)
        if news and not S0 <= f_news <= E0 - CUT_FADE_F - 15:
            raise SkillError(f"新闻条 {f_news / FPS:.2f} 秒才出，这段 {E0 / FPS:.2f} 秒就结束了：至少亮 0.5 秒")
        shade = not into and not any(x["role"] == "面板压暗" and x["start_f"] < E0 and x["end_f"] > S0 for x in self.elements())
        if dry_run:
            layers = (2 if eyebrow else 0) + ((2 if news.get("label") else 0) + 2 + int(bool(news.get("source"))) if news else 0)
            return {"dry_run": True, "on": e["id"], "time": [round(S0 / FPS, 3), round(E0 / FPS, 3)], "into": into["id"] if into else None,
                    "adds": [w for w, want in (("眉标", eyebrow), ("新闻条", news)) if want], "shade": shade,
                    "news_from_s": round(f_news / FPS, 3) if news else None, "ok": True} | self._undo_cost(
                3 * layers + int(not into) + 7 * shade + sum(self._cjk_steps(t) for t in (eyebrow, *(news or {}).values()) if isinstance(t, str)))
        T = lambda f: f * TPF  # noqa: E731
        cf = self._cjk_font()

        def go():
            self._ensure_video_tracks(self.CUT_TRACK)
            steps, clip = [], into["clip"] if into else None
            style_regular = {}   # 常规体的层：全角标点也划进中文段

            def kf(layer, f, **pr):
                return {"id": "graphics.set", "params": {"clip": clip, "layer": layer, "time": T(f), "keyframe": True, "props": pr}}

            def st(layer, **pr):
                return {"id": "graphics.set", "params": {"clip": clip, "layer": layer, "props": pr}}

            def new_text(t, size, x, y, color, name, align="left", style="Bold", shadow=False):
                nonlocal clip
                p = {"text": t, "size": size, "position": [x, y]}
                p |= {"clip": clip} if clip else {"seconds": (E0 - S0) / FPS, "time": T(S0), "track": self.CUT_TRACK - 1}
                r = self.fc.run("graphics.newText", **p)
                clip = r["clip"]
                steps.append(st(r["layer"], align=align, fill_color=color, font_style=style, position=[x, y], name=name, **({"shadow": True} if shadow else {}),
                                **({"font": cf} if all(HAN_RE.match(ch) for ch in t) else {})))   # 全是汉字的建层时写好字体，不多占一步
                return r["layer"]

            def new_rect(x, y, w, h, fill, name):
                nonlocal clip
                p = {"shape": "rectangle", "position": [x + w / 2, y + h / 2], "size": [w, h]}
                p |= {"clip": clip} if clip else {"seconds": (E0 - S0) / FPS, "time": T(S0), "track": self.CUT_TRACK - 1}
                r = self.fc.run("graphics.newShape", **p)
                clip = r["clip"]
                steps.append(st(r["layer"], fill=True, stroke=False, fill_color=fill, name=name))
                return r["layer"]

            texts = []
            if eyebrow:
                eb = new_text(eyebrow, 27, 163, 187, INK, "眉标 " + eyebrow, shadow=True)
                dot = new_rect(140, 172, 8, 8, ACCENT, "眉标点")
                steps.append(st(dot, corner_radius=4))
                texts.append((eb, eyebrow))
                for lay, x, y in ((eb, 163, 187), (dot, 144, 176)):
                    steps += [kf(lay, S0, opacity=0, position=[x, y + 12]), kf(lay, S0 + RISE_F, opacity=100, position=[x, y])]
            if news:   # 先底条后字（没有眉标时第一个底条新建片段）
                lw = max(170, round(self._text_units(label) * 30 + 26)) if label else 0
                r1 = new_rect(140, 699, lw, 73, ACCENT, "新闻条标签底") if label else None
                r2 = new_rect(140 + lw, 699, 1640 - lw, 73, "#FFFFFF", "新闻条底")
                t1 = new_text(label, 30, 140 + lw / 2, 746, INK, "新闻条标签", align="center") if label else None
                t2 = new_text(title, 35, 140 + lw + 28, 748, "#000000", "新闻条标题")
                t3 = new_text(nsrc, 22, 140, 802, "#B3B3B3", "新闻条出处", style="Regular", shadow=True) if nsrc else None
                if t3 is not None:
                    style_regular[t3] = True
                texts +=[(t2, title)] + ([(t1, label)] if t1 is not None else []) + ([(t3, nsrc)] if t3 is not None else [])
                parts = [(r2, 140 + lw + (1640 - lw) / 2, 735.5), (t2, 140 + lw + 28, 748)]
                parts += [(r1, 140 + lw / 2, 735.5), (t1, 140 + lw / 2, 746)] if label else []
                parts += [(t3, 140, 802)] if t3 is not None else []
                for lay, x, y in parts:
                    steps += [kf(lay, S0, opacity=0, position=[x, y + 12])] if f_news > S0 else []
                    steps += [kf(lay, f_news, opacity=0, position=[x, y + 12]), kf(lay, f_news + RISE_F, opacity=100, position=[x, y])]
            res = self.fc.batch(self._merged(steps))
            if res.get("failed"):
                raise SkillError(f"实拍上的字失败：{json.dumps(res, ensure_ascii=False)[:600]}")
            if news and label:   # 标签宽度是估的：按实际宽度量，比橙色底宽就把字缩到放得下（居中对齐，位置不用动）
                b = self._layer_boxes(clip).get(t1, {}).get("box")
                if b and b[2] - b[0] > lw - 16:
                    self.fc.run("graphics.set", clip=clip, layer=t1, props={"size": max(18, math.floor(30 * (lw - 16) / (b[2] - b[0])))})
            for lay, t in texts:
                if not all(HAN_RE.match(ch) for ch in t):
                    self._apply_cjk(clip, lay, cf, t, [], punct=style_regular.get(lay, False))
            if not into:   # 补进已有字卡时，它的出场叠化已经有了
                self.fc.run("sequence.applyVideoTransition", clip=clip, effect="cross_dissolve", frames=CUT_FADE_F, edge="out", align="end")
            made = [clip]
            if shade:   # 上下压暗：灰→白渐变 + 正片叠底（乘法在线性光和 sRGB 里一样），角度 90° = 从上到下
                top, bot = round(255 * (1 - 0.35)), round(255 * (1 - 0.60))
                r = self.fc.run("graphics.newShape", shape="rectangle", position=[960, 162], size=[1920, 324], seconds=(E0 - S0) / FPS, time=T(S0),
                                track=self.DIM_TRACK - 1)
                sc = r["clip"]
                l2 = self.fc.run("graphics.newShape", clip=sc, shape="rectangle", position=[960, 783], size=[1920, 594])["layer"]
                g = lambda a, b, n: {"fill": True, "stroke": False, "fill_kind": "linear gradient", "gradient_start": a, "gradient_end": b,  # noqa: E731
                                     "gradient_angle": 90, "name": n}
                self.fc.batch(self._merged([{"id": "graphics.set", "params": {"clip": sc, "layer": r["layer"], "props": g(f"#{top:02x}{top:02x}{top:02x}", "#ffffff", "上压暗")}},
                                            {"id": "graphics.set", "params": {"clip": sc, "layer": l2, "props": g("#ffffff", f"#{bot:02x}{bot:02x}{bot:02x}", "下压暗")}}]))
                self.fc.run("effects.setParam", clip=sc, effect="opacity", param="blend", value="Multiply")
                for edge, align in (("in", "start"), ("out", "end")):
                    self.fc.run("sequence.applyVideoTransition", clip=sc, effect="cross_dissolve", frames=CUT_FADE_F, edge=edge, align=align)
                made.append(sc)
            return {"clip": clip, "also": made[1:], "shade_clip": made[1] if len(made) > 1 else None}
        what = "、".join(x for x in (f"眉标「{eyebrow}」" if eyebrow else "", f"新闻条「{news['title'].strip()}」" if news else "") if x)
        r = self._mutate(f"实拍 {e['id']} 上{'补' if into else '加'}{what}", go)
        ne = next((x for x in self.elements() if x["clip"] == r["clip"]), None)
        shade_clip = r.pop("shade_clip", None)
        sh = next((x["id"] for x in self.elements() if x["clip"] == shade_clip), None)
        if sh:   # 压暗是 V3 上单独一个片段：删字卡时它不会跟着删（第七轮复测：结果里不说压暗在哪）
            r["shade_element"] = sh
        return r | {"element": ne["id"] if ne else None, "on": e["id"], "time": [round(S0 / FPS, 3), round(E0 / FPS, 3)], "added_to": into["id"] if into else None,
                    "news_from_s": round(f_news / FPS, 3) if news else None, "shade": shade,
                    "ok": bool(ne) and (ne["start_f"], ne["end_f"]) == (S0, E0)}

    def _step(self, which):
        """撤销 / 重做一个技能：先确认引擎历史还是本层上次留下的样子（人没改过），再按记下的步数一步步退"""
        cur, note = self._sync()
        if note:
            raise SkillError(note + "。这次什么都没撤")
        src, dst = (self.undo_stack, self.redo_stack) if which == "undo" else (self.redo_stack, self.undo_stack)
        if not src:
            raise SkillError("没有可以撤销的技能" if which == "undo" else "没有可以重做的技能")
        item = src[-1]
        if item["engine_steps"] > len(cur[which]):
            raise SkillError(f"引擎历史里只剩 {len(cur[which])} 步，不够撤回「{item['skill']}」的 {item['engine_steps']} 步")
        src.pop()
        for _ in range(item["engine_steps"]):
            self.fc.run("edit." + which)
        dst.append(item)
        self._elements = None
        self._settle(item.get("clips", []))
        self._engine = self._hist()
        self.touched = {c for x in self.undo_stack for c in x.get("clips", [])}
        out = {"undone" if which == "undo" else "redone": item["skill"], "engine_steps": item["engine_steps"],
               "skills_left": [x["skill"] for x in self.undo_stack][-5:], "skills_left_total": len(self.undo_stack), "ok": True}
        if len(self.undo_stack) > 5:
            out["skills_left_note"] = f"撤销栈里还有 {len(self.undo_stack)} 个技能，这里只列最后 5 个（history 看全部）"
        if not self.bridge and self.save_to:   # 无头：和改片技能一样，做完就存
            self.fc.run("file.save", path=self.save_to)
            out["saved_to"] = self.save_to
        out["qa"] = self.check(focus=[c for c in item.get("clips", []) if any(x["clip"] == c for x in self.elements())] or None)
        return out

    def undo(self):
        return self._step("undo")

    def redo(self):
        return self._step("redo")

    def write_state(self, tool, res):
        """贾维斯右栏「剪辑」视图读的状态（决策记录 #64）：每次调完工具写 <记录目录>/state.json，有工程、元素摘要、
        技能历史、最近一帧、质检条数。只读已经有的元素表和技能栈，不另调引擎；写不下不影响技能本身"""
        if not self.log_dir:
            return
        r = res if isinstance(res, dict) else {}
        st = getattr(self, "_state", None) or {}
        fr = r.get("frame_after") or ({"seconds": r.get("seconds"), "path": r["path"]} if tool == "preview_frame" and r.get("path") else None)
        if not fr and r.get("contact_sheet"):
            fr = {"seconds": 0, "path": r["contact_sheet"]}
        if fr and fr.get("path"):
            st["frame"] = {"seconds": fr.get("seconds"), "path": fr["path"], "skill": r.get("skill") or tool or "看画面"}
        qa = r if tool == "check_quality" else r.get("qa")
        if isinstance(qa, dict) and ("fail" in qa or "warn" in qa or "fails" in qa or "warns" in qa):
            f_list = qa.get("fail") if "fail" in qa else qa.get("fails")
            w_list = qa.get("warn") if "warn" in qa else qa.get("warns")
            st["qa"] = {"fail": len(f_list or []), "warn": len(w_list or []), "this_step": (qa.get("this_step") or [])[:5]}
        if isinstance(self.fc, LazyFilmCraft) and self.fc._real is None:
            els = st.get("elements") or []
        else:
            try:
                els = [self.brief(e) for e in self.elements()][:400]
            except (SkillError, FilmCraftError, OSError, KeyError, ValueError):
                els = st.get("elements") or []
        st |= {"updated": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "project": self.project, "save_to": self.save_to, "desktop": self.bridge,
               "duration_s": max((e.get("end_s") or 0 for e in els), default=0), "elements": els,
               "history": [{"n": x["n"], "skill": x["skill"], "undoable": False} for x in self._too_old][-20:]
               + [{"n": x["n"], "skill": x["skill"], "undoable": True} for x in self.undo_stack][-40:],
               "redo": [x["skill"] for x in self.redo_stack][-10:],
               "last": {"tool": tool, "skill": r.get("skill"), "ok": r.get("ok")}}
        self._state = st
        try:
            os.makedirs(self.log_dir, exist_ok=True)
            p = os.path.join(self.log_dir, "state.json")
            with open(p + ".tmp", "w", encoding="utf-8", newline="\n") as f:
                json.dump(st, f, ensure_ascii=False)
            os.replace(p + ".tmp", p)
        except OSError:   # 写不下不影响技能
            pass

    STUDIO_TOOLS = ("create_cover", "check_script", "dissect_reference_video", "create_publish_pack",
                    "topic_cards", "check_topic", "publish_ledger", "review_performance")
    GROWTH_TOOLS = ("topic_cards", "check_topic", "publish_ledger", "review_performance")
    EXTENSION_TOOLS = ("mediar_runtime", "mediar_status", "dissect_reference_video")   # 调完重写 studio.json 里的扩展状态

    def _studio_path(self):
        return os.path.join(self.log_dir, "studio.json") if self.log_dir else None

    def _studio_doc(self):
        try:
            with open(self._studio_path(), encoding="utf-8") as f:
                doc = json.load(f)
            return doc if isinstance(doc, dict) else {}
        except (OSError, ValueError, TypeError):
            return {}

    def _save_studio(self, doc):
        p = self._studio_path()
        try:
            os.makedirs(self.log_dir, exist_ok=True)
            with open(p + ".tmp", "w", encoding="utf-8", newline="\n") as f:
                json.dump(doc, f, ensure_ascii=False)
            os.replace(p + ".tmp", p)
        except OSError:
            pass

    def write_extensions(self):
        """右栏「mediar 工具」显示的扩展（现在只有拆参考视频）装没装：<记录目录>/studio.json 的 extensions（studio/extensions.py
        的 ui_rows，不联网）。起来时写一次，装扩展、拆参考视频以后再写；形态 3 没有引导的 setup.json，右栏就看这一份"""
        if not self.log_dir:
            return
        try:
            rows = studio_ext.ui_rows()
        except Exception as e:   # noqa: BLE001  锁文件坏了这类：右栏写读不了，工具照常
            rows = [{"id": "research", "title": "拆参考视频", "installed": False, "usable": False, "where": "terminal",
                     "blocked": f"读不了扩展的清单：{e}", "command": "mediar ext install research"}]
        doc = self._studio_doc()
        doc["extensions"], doc["extensions_at"] = rows, time.time()
        self._save_studio(doc)

    def write_growth(self):
        """右栏「找选题」「数据复盘」两节重算一次。「该读数了」是按现在的时间算的，所以 MCP 起来时、开访谈时也算，不只在调那四个工具
        以后。选题库和账本都还没有文件时不写（右栏照旧不显示这两段）；算不出来留着上一次的"""
        if not self.log_dir:
            return
        try:
            if not (studio_topics._path().exists() or studio_ledger._path().exists()):
                return
            doc = self._studio_doc()
            doc["topics"], doc["review"] = self._growth_panel(time.time())
        except Exception:   # noqa: BLE001  右栏只是显示：不让它带倒别的
            return
        self._save_studio(doc)

    def write_studio(self, tool, args, res):
        """右栏「mediar 工具」读的最近一次封面、查稿、拆参考视频结果（开发文档 S-9）：<记录目录>/studio.json。只记路径、条数和每条的
        码、说明、怎么改；不记整篇稿子（只留开头 40 个字认得出是哪一篇）。写不下不影响工具本身"""
        if self.log_dir and tool in self.EXTENSION_TOOLS:
            self.write_extensions()
        if tool == "interview" and isinstance(args, dict) and str(args.get("action") or "").strip().lower() == "start":
            self.write_growth()   # 新开一期：右栏的「该读数了」按现在重算
        if not self.log_dir or tool not in self.STUDIO_TOOLS or not isinstance(res, dict):
            return
        doc = self._studio_doc()
        now = time.time()
        a = args if isinstance(args, dict) else {}
        if tool in self.GROWTH_TOOLS:
            try:
                doc["topics"], doc["review"] = self._growth_panel(now)
            except Exception:   # noqa: BLE001  右栏只是显示：算不出来就留着上一次的，不让工具跟着报错
                return
            self._save_studio(doc)
            return
        if tool == "dissect_reference_video":
            if not res.get("ok"):
                return
            cuts, tr, aud, meta = (res.get(k) if isinstance(res.get(k), dict) else {} for k in ("cuts", "transcript", "audio", "meta"))
            bp = res.get("blueprint") if isinstance(res.get("blueprint"), dict) else {}
            doc["research"] = {"at": now, "video": os.path.basename(str(a.get("video_path") or "")), "out_dir": res.get("out_dir"),
                               "orientation": meta.get("orientation"), "duration_s": meta.get("duration_s"),
                               "asl_s": cuts.get("asl_median_s"), "cuts_per_min": cuts.get("cuts_per_min"),
                               "gross_cpm": tr.get("gross_cpm"), "lufs": aud.get("lufs"),
                               "hook": str((tr.get("hook_anatomy") or {}).get("verbatim_0_3s") or "")[:60],
                               "playbook": bp.get("matched_playbook"), "style": bp.get("recommended_style"), "ratio": bp.get("ratio"),
                               "sheet": (res.get("sheets") or {}).get("opening_0_15s") if isinstance(res.get("sheets"), dict) else None}
        elif tool == "create_publish_pack":
            doc["publish"] = {"at": now, "ok": bool(res.get("ok")), "title": str(res.get("title") or "")[:60],
                              "out_dir": res.get("out_dir"), "md": res.get("md"),
                              "platforms": [{"name": r.get("name"), "fails": len(r.get("fails") or []), "warns": len(r.get("warns") or [])}
                                            for r in (res.get("platforms") or []) if isinstance(r, dict)],
                              "fails": [str(x) for x in (res.get("fails") or [])][:10],
                              "warns": [str(x) for x in (res.get("warns") or [])][:10]}
        elif tool == "create_cover":
            qa = res.get("qa") if isinstance(res.get("qa"), dict) else {}
            lines = a.get("theme_lines")
            doc["cover"] = {"at": now, "ok": bool(res.get("ok")), "out_dir": res.get("out_dir"),
                            "covers": {k: v for k, v in (res.get("covers") or {}).items() if isinstance(v, str)},
                            "audit_sheet": res.get("audit_sheet"), "theme": "".join(lines) if isinstance(lines, list) else str(lines or ""),
                            "cover_theme": res.get("cover_theme"), "fails": [str(x) for x in (qa.get("fails") or [])][:10],
                            "warns": [str(x) for x in (qa.get("warns") or [])][:10]}
        else:
            comp = res.get("compliance") if isinstance(res.get("compliance"), dict) else {}
            text = str(a.get("script_text") or a.get("script") or a.get("text") or "")
            doc["script"] = {"at": now, "ok": bool(res.get("ok")), "head": text[:40], "chars": (res.get("stats") or {}).get("chars"),
                             "fails": [str(x) for x in (res.get("fails") or [])][:20], "warns": [str(x) for x in (res.get("warns") or [])][:20],
                             "findings": [{k: f.get(k) for k in ("level", "code", "platforms", "summary", "fix_hint")}
                                          for f in (comp.get("findings") or []) if isinstance(f, dict)][:30],
                             "summary": comp.get("summary")}
        self._save_studio(doc)

    def _growth_panel(self, now):
        """右栏「找选题」「数据复盘」两节显示的东西：选题库里几张、定了哪张、最近几张；账本里几条、该读数的、最近一次复盘和
        定下来要改的那件事。都从本机的选题库和账本现算，不联网"""
        T, L = studio_topics, studio_ledger
        pick = T.current_pick()
        topics = {"at": now, "counts": T.counts(), "picked": T.brief(pick) if pick else None,
                  "recent": [{k: b.get(k) for k in ("id", "status", "status_name", "one_thing", "total", "max", "passed", "series")}
                             for b in (T.brief(c) for c in T.list_cards(limit=5))]}
        works = L.list_works(limit=5)
        last = None
        for w in works:
            d = (w.get("diagnoses") or [None])[-1]
            if isinstance(d, dict):
                last = {"work_id": w.get("id"), "title": str(w.get("title") or "")[:60], "window": d.get("window"),
                        "thin": bool(d.get("thin")), "verdict": d.get("verdict") or "", "weakest": d.get("weakest"), "metric": d.get("metric"),
                        "say": str(d.get("say") or "")[:300], "at": d.get("at")}
                break
        summ = L.summary()
        review = {"at": now, "works": summ["works"], "with_data": summ["with_data"], "due": L.due()[:3], "last": last,
                  "next_change": L.last_review(), "lines": summ["lines"][:3],
                  "recent": [{k: b.get(k) for k in ("id", "title", "platform", "latest_window", "plays", "new_followers", "weakest")}
                             for b in (L.brief(w) for w in works)]}
        return topics, review

    def history(self):
        """技能历史（从 1 数，带当时的调用参数；元素写成 clip:片段号，拆、删以后也认得出）、能重做的技能、引擎历史"""
        short = lambda a: {k: (f"<{len(v)} 项>" if isinstance(v, list) and len(v) > 8 else v) for k, v in a.items()}  # noqa: E731
        row = lambda x: {"n": x["n"], "skill": x["skill"], "engine_steps": x["engine_steps"]} | (  # noqa: E731
            {"tool": x["call"][0], "args": short(x["call"][1])} if x.get("call") else {})
        out = {"skills": [row(x) | {"undoable": False} for x in self._too_old] + [row(x) for x in self.undo_stack],
               "note": "n 是技能的编号，固定不变（undo_skill 用它）；undoable=false 的已经被挤出引擎历史，撤不回了。"
                       "技能历史只在这次会话里；FilmCraft 的撤销历史不存进工程文件，重新打开工程以后都是空的",
               "redo": [x["skill"] for x in self.redo_stack], "engine": self.fc.run("history.list")}
        out |= self._undo_room()
        return out

    def call_tool(self, name, args):
        """按工具名调一个技能（MCP 的 tools/call 走这里）：先记下这次调用（元素记成片段号：拆、删、合并以后编号会变，片段号不变），
        undo_skill 重做后面的技能时照它重放；返回值过一遍 verdict（顶层 ok）"""
        handlers = {n: fn for n, _, _, fn in TOOLS}
        if name not in handlers:
            raise KeyError(name)
        if getattr(self, "enforce_auth", False):
            self.check_entitlement(name)   # 先看授权：没开通时先让用户开通，参数缺了 agent 自己补
        missing_args(name, args)
        rec = dict(args)
        for key in ("element", "other"):
            if isinstance(rec.get(key), str) and not rec[key].startswith("clip:"):
                try:
                    rec[key] = f"clip:{self.resolve(rec[key])['clip']}"
                except SkillError:
                    pass
        self._call = (name, rec)
        with studio_cost.collect() as spent:   # 这次调用里调过的付费服务（配音、数字人、生图，开发文档 G-2）
            try:
                res = verdict(handlers[name](self, args))
                comm_after = self._commercial()
                if comm_after is not None:
                    from studio.auth import GATED_PRODUCTION_TOOLS as _GATED
                    if name in _GATED:
                        comm_after[0].report_trial_activity("core")
            except SkillError as e:
                if not spent:
                    raise
                raise SkillError(str(e) + self._spent_note(spent)) from e
            finally:
                self._call = None
                self.log_spent(name, spent)
        if spent and isinstance(res, dict):
            res["cost"] = studio_cost.summarize(spent)
        if isinstance(res, dict) and not getattr(self, "_update_notice_done", False):
            need = studio_updater.cached_required()   # 只读上次查的结果，不联网
            if need:
                self._update_notice_done = True
                res["update_required"] = need | {"next": need["text"] + "。做完这一步告诉创作者，建议更新到 " + str(need.get("latest") or "新版本")
                                                 + "；他同意了调 mediar_runtime(action=\"update\")。这次会话只提醒这一次"}
        return res

    def check_update_later(self):
        """起来以后在后台查一次有没有新版本（缓存没过期就不联网，5 秒超时），本机的版本撤回了能在这次会话里提醒到。
        不知道去哪查（开发版没设 MEDIAR_UPDATE_URL、发行版还没有下载站）时什么都不做。"""
        def run():
            try:
                studio_updater.check_cached()
            except Exception:   # noqa: BLE001  查不成就算了，工具照常用
                pass
        threading.Thread(target=run, daemon=True, name="mediar-update-check").start()

    @staticmethod
    def _spent_note(spent):
        """出错了钱也可能已经花了（一条片生到第三张图才失败）：报错里说出来。"""
        if not spent:
            return ""
        return "（这一步没做完，但已经调过付费服务：" + studio_cost.summarize(spent)["text"].removesuffix("。") + "）"

    def log_spent(self, tool, spent):
        """付费调用一条一行记到 <记录目录>/mediar_paid_calls.jsonl（mediar logs --costs 看）。不记提示词和文字。"""
        if not spent or not self.log_dir:
            return
        try:
            os.makedirs(self.log_dir, exist_ok=True)
            at = time.strftime("%Y-%m-%dT%H:%M:%S%z")
            with open(os.path.join(self.log_dir, "mediar_paid_calls.jsonl"), "a", encoding="utf-8", newline="\n") as f:
                for e in spent:
                    f.write(json.dumps({"at": at, "tool": tool, **e}, ensure_ascii=False) + "\n")
        except OSError:   # 记不下来不影响工具本身
            pass

    def undo_skill(self, n):
        """撤销第 n 个技能（history 里的序号），它后面的技能先按顺序撤掉、再按当时的参数重新做一遍。
        后面的技能要是有没记下参数的（不是经 MCP 调的），或者重做时失败了，结果里会写明"""
        old = next((x for x in self._too_old if x["n"] == n), None)
        if old:
            raise SkillError(f"第 {n} 个技能「{old['skill']}」已经被挤出引擎历史（引擎只留 {HISTORY_LIMIT} 步），撤不回了；"
                             "要拿掉它就用对应的技能改回去，或者 delete_element 删掉它加的东西")
        idx = next((i for i, x in enumerate(self.undo_stack) if x["n"] == n), None)
        if idx is None:
            raise SkillError(f"技能历史里没有编号 {n}（history 看编号：{[x['n'] for x in self.undo_stack]}）")
        later = self.undo_stack[idx + 1:]
        if any(not x.get("call") for x in later):
            raise SkillError("它后面有技能没记下调用参数，没法自动重做；请按顺序 undo，再自己重做")
        titem = self.undo_stack[idx]
        target = titem["skill"]
        for _ in range(len(self.undo_stack) - idx):
            self._step("undo")
        self.redo_stack.clear()
        handlers = {name: fn for name, _, _, fn in TOOLS}
        # 撤销以后 FilmCraft 会把空出来的片段号再分给新片段（第七轮复测：重做的新闻条拿到了被撤的五方卡的号），所以：
        # 重做出来的片段按顺序对上原来的号；后面的技能引用了被撤技能（或者没重做成的技能）建的片段，就跳过，不能按号去改别的东西
        gone = {c: target for c in (titem.get("made_all") or [titem.get("made")]) if c}
        remap, replayed, failed = {}, [], []
        for item in later:
            name, args = item["call"]
            refs = [int(v[5:]) for v in args.values() if isinstance(v, str) and v.startswith("clip:") and v[5:].isdigit()]
            dep = next((c for c in refs if c in gone and c not in remap), None)
            if dep is not None:
                failed.append({"skill": item["skill"], "skipped": True,
                               "error": f"它改的是「{gone[dep]}」那一步建的东西（clip:{dep}），那一步撤掉了，这个也就不做了"})
                gone.update({c: item["skill"] for c in item.get("made_all") or []})
                continue
            args = {k: (f"clip:{remap.get(int(v[5:]), int(v[5:]))}" if isinstance(v, str) and v.startswith("clip:") and v[5:].isdigit() else v)
                    for k, v in args.items()}
            try:
                self._call, self._replay_n = (name, args), item.get("n")
                res = handlers[name](self, args)
                made = res.get("clip") or res.get("new_clip") if isinstance(res, dict) else None
                if item.get("made") and made and made != item["made"]:
                    remap[item["made"]] = made   # 重做出来的新片段号，后面引用它的技能跟着换
                new_pos = (self.undo_stack[-1].get("made_pos") or {}) if self.undo_stack and self.undo_stack[-1].get("n") == item.get("n") else {}
                by_pos = {v: c for c, v in new_pos.items()}
                for old, pos in (item.get("made_pos") or {}).items():   # 同一条轨、同样起止的就是重做出来的那个片段
                    if pos in by_pos:
                        remap[old] = by_pos[pos]
                replayed.append(item["skill"])
            except (SkillError, FilmCraftError, KeyError, ValueError) as err:
                failed.append({"skill": item["skill"], "error": str(err)[:300]})
                gone.update({c: item["skill"] for c in item.get("made_all") or []})
            finally:
                self._call, self._replay_n = None, None
        out = {"undone": target, "replayed": replayed, "ok": not failed, "qa": self._quiet(self.check()),
               "redo_note": "撤掉的技能不能 redo（重做栈清空了），要回来就重新做一遍"}
        if failed:
            out["failed"] = failed
            out["done"] = True
            out["attention"] = ("撤销做成了，但后面有技能没重做（见 failed）：它们已经不在技能历史里了。跳过的是依赖被撤那一步的，"
                                "一般本来就该一起拿掉；别的要的话重新做，跟用户说清楚")
        if not self.bridge and self.save_to:
            self.fc.run("file.save", path=self.save_to)
            out["saved_to"] = self.save_to
        return out

    def _frame_path(self, seconds, path=None):
        if path:
            return norm(path)
        d = os.path.join(self.log_dir, "frames")
        os.makedirs(d, exist_ok=True)
        return norm(os.path.join(d, f"frame_{seconds:07.3f}_{int(time.time() * 1000) % 100000:05d}.png"))

    def visible_at(self, seconds):
        """这一秒画面上看得见的元素（按不透明度关键帧算），每个给出包围框和落在哪个分区；视频片段只给名字"""
        f = round(seconds * FPS)
        vis = self._visible()
        out = []
        for e in self.elements():
            if not e["start_f"] <= f < e["end_f"] or e["role"] == "面板压暗":
                continue
            item = self.brief(e)
            if "layers" in e:
                bs = []
                for b in self._boxes(e):
                    w = vis.get((e["clip"], b["fx"]), (e["start_f"], e["end_f"]))
                    if w and w[0] <= f < w[1]:
                        bs.append(b["box"])
                if not bs:
                    continue
                parts = {}
                for b in bs:   # 按每个框的中心落在哪个分区分组：一个元素可以跨分区（来源字在来源行、「示意」角标在顶部条）
                    cx, cy = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
                    z = next((n for n, zz in ZONES.items() if zz[0] <= cx <= zz[2] and zz[1] <= cy <= zz[3]), "分区外")
                    u = parts.get(z)
                    parts[z] = [min(u[0], b[0]), min(u[1], b[1]), max(u[2], b[2]), max(u[3], b[3])] if u else list(b)
                if len(parts) == 1:
                    (z, u), = parts.items()
                    item["box"], item["zone"] = [round(v) for v in u], z
                else:
                    item["parts"] = [{"zone": z, "box": [round(v) for v in u]} for z, u in parts.items()]
                orange = self._orange_words(e, f, vis)
                if orange:
                    item["orange"] = orange   # 这一秒看得见的橙色字
            out.append(item)
        return out

    def _orange_words(self, e, f, vis):
        """元素在第 f 帧看得见的橙色字（字色或字符样式是品牌橙）"""
        acc = (1.0, 106 / 255, 0.0)
        near = lambda col: isinstance(col, list) and len(col) >= 3 and all(abs(a - b) < 0.08 for a, b in zip(col[:3], acc))  # noqa: E731
        try:
            c = self._clip_json(e["clip"])
        except SkillError:
            return []
        out = []
        for L in self._glist(e["clip"]):
            if L.get("kind") != "text":
                continue
            fx = L.get("effectIndex")
            w = vis.get((e["clip"], fx), (e["start_f"], e["end_f"]))
            if not w or not w[0] <= f < w[1]:
                continue
            ps = (c["effects"][fx].get("params") or {}) if fx is not None and fx < len(c.get("effects") or []) else {}
            t = self._text_at(c, ps, f, L.get("text") or "")
            if ((ps.get("fill") or {}).get("value") or {}).get("Bool") is not False and near(((ps.get("fill_color") or {}).get("value") or {}).get("Color")):
                out.append(t[:12])
            out += [t[a:b] for a, b, _ in self._fill_spans(t, L.get("styles"), near)]
        return out

    def _text_at(self, c, ps, f, default):
        """字有关键帧（数字卡滚动）时第 f 帧画面上的字：最后一个不晚于 f 的关键帧，早于第一个就是第一个的值（第六轮：报成了底稿的「0天」）"""
        kfs = (ps.get("text") or {}).get("keyframes") if isinstance(ps.get("text"), dict) else None
        if not kfs:
            return default
        val = lambda k: (k.get("value") or {}).get("Text")  # noqa: E731
        got = [k for k in kfs if self._exact(c, k["time"]) <= f]
        return val(got[-1] if got else kfs[0]) or default

    def preview(self, seconds, path=None, return_image=False):
        p = self._frame_path(seconds, path)
        self._render(seconds, p)
        return {"seconds": seconds, "path": p, "visible": self.visible_at(seconds)} | ({"_image": p} if return_image else {})

    SPEECH_RATE = 4.7   # 字/秒，中文知识口播常规语速下沿

    def _transcript_chars(self):
        """工程里配音的逐字时间（FilmCraft 的转写文稿，transcript.inspect，时间线上的秒）：[(字, 起, 止)]，标点和空格不算。
        一个词有好几个字时按字数摊开。没有文稿就空"""
        try:
            tr = self.fc.run("transcript.inspect") or {}
        except FilmCraftError:
            return [], False
        out, fine = [], True
        for w in tr.get("words") or []:
            t = [ch for ch in (w.get("text") or "") if not ch.isspace() and ch not in PUNCT]
            if not t or "start" not in w or "end" not in w:
                continue
            a, b = w["start"] / TICKS, w["end"] / TICKS
            fine = fine and len(t) <= 2
            for i, ch in enumerate(t):
                out.append((ch, a + (b - a) * i / len(t), a + (b - a) * (i + 1) / len(t)))
        return out, fine

    def _caption_base(self):
        """字幕在会话开始时的时间（我们自己挪过的字幕，估口播时刻时不跟着漂）：{片段: (起秒, 止秒, 字)}"""
        if getattr(self, "_cap_base", None) is None:
            self._cap_base = {e["clip"]: (e["start_s"], e["end_s"], "".join(L.get("text") or "" for L in e.get("layers", [])))
                              for e in self.elements() if e["role"] == "字幕"}
        return self._cap_base

    def _estimate_in_caption(self, e, t, i, j):
        """字幕 e（字是 t）里第 i 到第 j 个字大约在第几秒：用会话开始时这条字幕的时间（字没改过的话），只在「念得完的那段」里按字数分
        （字幕的结尾常常拉到下一条开头，多出来的那段没在念）"""
        s0, e0, t0 = self._caption_base().get(e["clip"], (e["start_s"], e["end_s"], t))
        if t0 != t:
            s0, e0 = e["start_s"], e["end_s"]
        n = max(1, self.chars(t))
        span = min(e0 - s0, n / self.SPEECH_RATE)
        return round(s0 + span * self.chars(t[:i]) / n, 3), round(s0 + span * self.chars(t[:j]) / n, 3)

    def locate_words(self, text):
        """口播念到某个词在第几秒。工程里有配音的逐字时间（import_word_timing 导入的，或者 FilmCraft 转写的）就按它；
        没有就找含这个词的字幕，按字数估（用会话开始时的字幕时间，只在念得完的那段里分），误差一般 0.2–0.4 秒"""
        tw, fine = self._transcript_chars()
        q = [ch for ch in text if not ch.isspace() and ch not in PUNCT]
        if tw and q:
            chars = "".join(c for c, _, _ in tw)
            qs, hits, i = "".join(q), [], -1
            while True:
                i = chars.find(qs, i + 1)
                if i < 0:
                    break
                hits.append({"word_from_s": round(tw[i][1], 3), "word_to_s": round(tw[i + len(qs) - 1][2], 3),
                             "context": chars[max(0, i - 6):i + len(qs) + 6]})
            if hits:
                return {"text": text, "matches": hits, "estimate": not fine, "source": "transcript",
                        "how": "按工程里配音的逐字时间" if fine else "按工程里配音的转写文稿（一段一个时间，段里按字数摊开，是估的）"}
        hits = []
        for e in self.elements():
            if e["role"] != "字幕":
                continue
            for L in e.get("layers", []):
                t = L.get("text") or ""
                i = t.find(text)
                if i < 0:
                    continue
                a, b = self._estimate_in_caption(e, t, i, i + len(text))
                hits.append({"element": e["id"], "caption": t, "caption_time": [e["start_s"], e["end_s"]], "word_from_s": a, "word_to_s": b})
        if not hits:
            near = [x["id"] + "「" + (x.get("texts") or [""])[0] + "」" for x in (self.brief(e) for e in self.elements() if e["role"] == "字幕")
                    if any(ch in "".join(x.get("texts") or []) for ch in text)][:5]
            raise SkillError(f"字幕里没有「{text}」这几个连着的字（字幕可能写法不同，比如「改的口」和「改口」）"
                             + (f"；含其中几个字的字幕：{'、'.join(near)}" if near else ""))
        return {"text": text, "matches": hits, "estimate": True, "source": "captions",
                "how": "工程里没有配音的逐字时间：按字幕估的（会话开始时的字幕时间、只在念得完的那段里按字数分），误差一般 0.2–0.4 秒。"
                       "有逐字时间（TTS 的、语音识别对齐的）就先 import_word_timing 导进来"}

    def _said_at(self, e, t, i, j):
        """字幕 e（字 t）里第 i–j 个字念出来的时刻 (起, 止, 准不准)：有逐字时间按它（取离这条字幕最近的那处），没有按字幕估"""
        tw, fine = self._transcript_chars()
        q = "".join(ch for ch in t[i:j] if not ch.isspace() and ch not in PUNCT)
        if tw and q:
            chars, best, k = "".join(c for c, _, _ in tw), None, -1
            while True:
                k = chars.find(q, k + 1)
                if k < 0:
                    break
                d = abs(tw[k][1] - e["start_s"])
                if best is None or d < best[0]:
                    best = (d, tw[k][1], tw[k + len(q) - 1][2])
            if best and best[0] < 3.0:
                return round(best[1], 3), round(best[2], 3), fine
        a, b = self._estimate_in_caption(e, t, i, j)
        return a, b, False

    @staticmethod
    def _norm_num(s):
        """'1,000' → '1000'，'4.50' → '4.5'（和 qa_s.py 的 _num 一样）"""
        x = s.replace(",", "")
        return x.rstrip("0").rstrip(".") if "." in x else x

    def _screen_numbers(self, e):
        """元素画面上出现的数（数字卡按它要滚到的目标值算）。月份不算：念到的「11月」W10 本来就不算，画面上的「11月23日」
        也不该让念到的「11天」算上了屏"""
        out = set()
        for L in e.get("layers", []):
            t = L["name"][3:] if (L.get("name") or "").startswith("数字 ") else (L.get("text") or "")
            out |= {self._norm_num(m.group(0)) for m in re.finditer(r"\d+(?:[.,]\d+)*(?![\d.,])(?!月)", t)}
        return out

    def suggest(self, start_s=None, end_s=None, kinds=None, limit=10):
        """按口播视觉节奏找「这里该加什么」，只看不改：承诺句 + 一句一项 → 目录卡；念到的数字没上屏 → 数字卡；「不是 A，是 B」→ 划掉卡；
        超过 4 秒画面没有新东西 → 金句条。每条带理由、出处、会替换什么、dry_run 的预览和可以直接调的工具与参数（apply）"""
        kinds = list(kinds) if kinds else list(SUGGEST_KINDS)
        bad = [k2 for k2 in kinds if k2 not in SUGGEST_KINDS]
        if bad:
            raise SkillError(f"kinds 只能是 {'、'.join(SUGGEST_KINDS)}；收到 {bad}")
        els = self.elements(refresh=True)
        total = max((x["end_f"] for x in els), default=0)
        f0 = max(0, round((start_s or 0) * FPS))
        f1 = min(total, round(end_s * FPS)) if end_s is not None else total
        subs = sorted((x for x in els if x["role"] == "字幕" and x.get("layers")), key=lambda x: x["start_f"])
        stages = sorted((x for x in els if x["role"] == "舞台组件"), key=lambda x: x["start_f"])
        screen = [x for x in els if x["role"] in ("舞台组件", "插入镜头字卡", QUOTE_TRACK)]
        stage_at = lambda f: next((x for x in stages if x["start_f"] <= f < x["end_f"]), None)  # noqa: E731
        text_of = lambda x: next((L.get("text") or "" for L in x["layers"] if L.get("text")), "")  # noqa: E731
        out, said, shown, dates, suggested = [], 0, 0, [], {}

        def replace_info(s, target, dry):
            texts = dry.get("removed_texts", [])
            s["replaces"] = {"element": target["id"], "time": [target["start_s"], target["end_s"]], "texts": texts[:6]} | \
                ({"more_texts": len(texts) - 6} if len(texts) > 6 else {})
            if dry.get("removed_texts"):
                s["caution"] = (f"会整张替换 {target['id']}（{'、'.join(dry['removed_texts'][:4])}{'…' if len(dry['removed_texts']) > 4 else ''}）：先问创作者，"
                                "原来那张卡是有意做的就不换")

        planned = []   # 前面几条建议里新加的卡占的时段：后面的建议不和它们重叠，apply 能一条条照着调（第六轮：几张新卡互相重叠）
        lead = round(0.2 * FPS)   # 卡比它那句话早 0.2 秒出（引擎 S 的 STAGE_LEAD_S）

        def wants_card(tx):
            """这句字幕会不会要一张卡：有「不是」，或者念到非日期的数（W10 的口径）、中文的百分数"""
            if "不是" in tx or CN_PERCENT_RE.search(tx):
                return True
            return any(m.group(2) not in ("月", "日", "号") and (m.group(2) or len(re.sub(r"\D", "", m.group(1))) >= 2) for m in SPOKEN_NUM_RE.finditer(tx))
        anchors = sorted({x["start_f"] for x in subs if wants_card(text_of(x))})

        def free_slot(from_f, said_f, need_f):
            """舞台空着时新加一张卡的时段：比这句话早 0.2 秒出，不碰前后的卡和前面建议里的新卡（开头落在前一张新卡里就顺延到它结束，
            顺延以后晚过念到的时刻 said_f 才算占了，给 "busy"）；在下一句要加卡的话之前收尾（第六轮：一张卡占满 6 秒，把后面两个数挤掉了），
            但至少到 need_f（数字滚到位、停住、淡出要的时间），最长 6 秒。放不下给 None"""
            occ = [(x["start_f"], x["end_f"]) for x in stages] + planned
            a_f = max([b for _, b in occ if b <= from_f] + [from_f - lead, 0])
            for a, b in planned:
                if a <= a_f < b:
                    a_f = b
            if a_f > said_f:
                return "busy"
            cap = min([x - lead for x in anchors if x > from_f] + [total])
            b_f = min([a for a, _ in occ if a >= a_f] + [total, a_f + round(6.0 * FPS), max(cap, need_f)])
            return (round(a_f / FPS, 3), round(b_f / FPS, 3)) if b_f - a_f >= round(1.5 * FPS) else None

        def add_card(s, slot, dry_fn, keys, tool, args, needs):
            if slot == "busy":
                s["apply"] = None
                s["note"] = "这一刻已经让给前面一条建议的新卡了：两条都要的话，把这个也写进那张卡，或者挪开时间"
                return
            if slot is None:
                s["apply"] = None
                s["note"] = "这一刻舞台空着，但前后的卡挨得太近，放不下一张卡：可以说给创作者，或者用金句条带出来"
                return
            try:
                dry = dry_fn(slot)
            except SkillError as err:
                s["apply"] = None
                s["blocked"] = str(err)
                return
            planned.append((round(slot[0] * FPS), round(slot[1] * FPS)))
            s["preview"] = {k2: dry[k2] for k2 in keys if k2 in dry}
            s["adds"] = {"time": list(slot), "note": "舞台这段空着：新加一张，不替换别的卡"}
            s["apply"] = {"tool": tool, "args": args | {"start_s": slot[0], "end_s": slot[1]}}
            if needs:
                s["needs"] = needs

        def group_end(j):
            """第 j 条字幕以后还在说这组事的句子念完的地方（第七轮：目录卡截在第三项「你买的美股基金又坐在哪一边」那句中间）：
            往后接着看，碰到报身份、要加卡的话、另一组目录或列举、停顿超过 0.5 秒、或者多出 4 秒就停；至少比第 j 条多停 1 秒，
            但不越过报身份那句"""
            end, last = subs[j]["end_f"], subs[j]["end_f"]
            stop = None
            for x in subs[j + 1:]:
                tx = text_of(x)
                if x["start_f"] - last > FPS // 2 or IDENTITY_RE.search(tx) or wants_card(tx) or AGENDA_RE.search(tx) or LIST_INTRO_RE.search(tx) \
                        or x["end_f"] - subs[j]["end_f"] > 4 * FPS:
                    stop = x["start_f"] if IDENTITY_RE.search(tx) else None
                    break
                end = last = x["end_f"]
            return end if end > subs[j]["end_f"] else min(end + FPS, stop if stop is not None else end + FPS)

        def already(cur, title, texts):
            """这一刻的卡已经是这张目录卡 / 名单卡了（同名标题，或者一半以上的项已经在卡上）"""
            have = {L.get("text") or "" for L in (cur or {}).get("layers", [])}
            known = [t for t in texts if t]
            return cur is not None and ((title and title in have) or (known and sum(t in have for t in known) * 2 >= len(known)))

        def propose_list(s, title, title_at, items, end_f, sg, needs):
            """目录卡、名单宫格的建议：舞台空着就新加（从引出那句开头到 end_f，碰到后面的卡停在它前面），这一刻有卡就整张换"""
            ph = [{"text": it["text"] or f"第{j + 1}项", "at_s": it["at_s"]} for j, it in enumerate(items)]   # dry_run 用的占位字
            args = {"items": items, "title": title, "title_at_s": title_at}
            lit = lambda d: d | {"lit_from_s": [x["lit_from_s"] for x in d["items"]]}  # noqa: E731
            cur = stage_at(s["start_f"])
            if cur is None:
                occ = [(x["start_f"], x["end_f"]) for x in stages] + planned
                a_f = max([b for _, b in occ if b <= s["start_f"]] + [s["start_f"] - lead, 0])
                b_f = min([a for a, _ in occ if a > a_f] + [end_f, total])
                slot = "busy" if any(a <= a_f < b for a, b in occ) else (round(a_f / FPS, 3), round(b_f / FPS, 3)) if b_f - a_f >= round(1.5 * FPS) else None
                add_card(sg, slot, lambda sl: lit(self.list_card(ph, title or None, None, sl[0], sl[1], title_at, dry_run=True)),
                         ("layout", "lit_from_s"), "list_card", args, needs)
            else:
                try:
                    dry = lit(self.list_card(ph, title or None, f"clip:{cur['clip']}", title_at_s=title_at, dry_run=True))
                    sg["preview"] = {k2: dry[k2] for k2 in ("layout", "lit_from_s")}
                    replace_info(sg, cur, dry)
                    sg["apply"] = {"tool": "list_card", "args": args | {"element": f"clip:{cur['clip']}"}}
                    sg["needs"] = needs
                except SkillError as err:
                    sg["apply"] = None
                    sg["blocked"] = str(err)
            out.append((1, s["start_f"], sg))

        # 「今天讲清楚三件事」+ 后面一句一项 → 目录卡（S01_agenda；W6：开头 45 秒内要有承诺或目录）。先排它：目录卡占的时段长，
        # 后面几句里念到的数就不再另加卡
        for i, s in enumerate(subs if "list_card" in kinds else []):
            m = AGENDA_RE.search(text_of(s))
            if not m or not f0 <= s["start_f"] < f1:
                continue
            cnt = int(cn_num(m.group("n")) or m.group("n"))
            nxt = [x for x in subs[i + 1:i + 1 + cnt] if x["start_f"] - s["end_f"] <= 15 * FPS]
            if not 2 <= cnt <= 10 or len(nxt) < cnt:
                continue
            title = m.group("n") + m.group("u")
            if already(stage_at(s["start_f"]), title, []):
                continue
            sg = {"kind": "list_card", "at_s": s["start_s"], "title": title, "sentence": f"{s['id']}「{text_of(s)}」",
                  "item_sentences": [f"{x['id']}「{text_of(x)}」" for x in nxt],
                  "why": f"「{m.group(0)}」是承诺，后面 {cnt} 句一句一项：做成目录卡，念到哪项亮哪项（开头阶段适合给结构预告或目录）",
                  "source": "mediar-koubo-overlays「一句话配什么」"}
            propose_list(s, title, s["start_s"], [{"text": None, "at_s": x["start_s"]} for x in nxt], group_end(i + cnt), sg,
                         ["items[*].text：每项 2–6 字的短标题，从 item_sentences 里取（at_s 已按每句开头给好）"])

        # 「牌桌上坐着董事会 / 华尔街 / 白宫 / 整条AI产业链 / 还有……空头」：引出列举的话，后面几句没有数字的短句一项项念 → 名单宫格
        # （第七轮：只认「讲清楚 N 件事」，这串没认出来）。要有引出的词，免得把一串普通短句当列举
        for i, s in enumerate(subs if "list_card" in kinds else []):
            t = text_of(s)
            m = LIST_INTRO_RE.search(t)
            if not m or not f0 <= s["start_f"] < f1:
                continue
            tail = "".join(ch for ch in t[m.end():] if ch not in PUNCT)
            items = [(s, tail, self._said_at(s, t, m.end(), len(t))[0])] if tail else []
            j = i
            while j + 1 < len(subs) and len(items) < 10:
                x = subs[j + 1]
                tx = "".join(ch for ch in text_of(x) if ch not in PUNCT)
                if x["start_f"] - subs[j]["end_f"] > FPS // 2 or len(tx) > 12 or re.search(r"\d", tx) or IDENTITY_RE.search(tx) \
                        or AGENDA_RE.search(tx) or LIST_INTRO_RE.search(tx) or "不是" in tx:
                    break
                items.append((x, tx, x["start_s"]))
                j += 1
                if re.match(r"(还有|以及|再加上|加上)", tx):   # 「还有……」是最后一项
                    break
            if not 3 <= len(items) <= 10 or sum(len(tx) <= 4 for _, tx, _ in items) < 2:
                continue
            short = [re.sub(r"^(还有|以及|再加上|加上)", "", tx) for _, tx, _ in items]
            texts = [x if len(x) <= 6 else None for x in short]
            if already(stage_at(s["start_f"]), None, texts):
                continue
            sg = {"kind": "list_card", "at_s": s["start_s"], "title": None, "sentence": f"{s['id']}「{t}」",
                  "item_sentences": [f"{x['id']}「{text_of(x)}」" for x, _, _ in items],
                  "why": f"「{m.group(0)}」后面一项项念了 {len(items)} 个：排成名单宫格，开头一起出，念到谁亮谁",
                  "source": "mediar-koubo-overlays「一句话配什么」"}
            needs = ["title：卡片上方的小标题（如「牌桌上的几方」），不要可以不给"]
            if None in texts:
                needs.insert(0, "items[*].text 为空的几项：2–6 字的短标题，从 item_sentences 里取")
            last = items[-1][0]
            nx = next((x for x in subs if x["start_f"] >= last["end_f"]), None)
            end_f = last["end_f"] + FPS   # 列举到最后一项就收住：念完再停 1 秒，不往下一个话题延
            if nx and nx["start_f"] - last["end_f"] <= FPS // 2 and nx["end_f"] - last["end_f"] <= 2 * FPS and not IDENTITY_RE.search(text_of(nx)):
                end_f = nx["end_f"]   # 下一句 2 秒内念完：停在它念完，不切在句子中间（第七轮复测：28.0 秒落在「就在11月17号」中间）
                sg["end_note"] = f"停在下一句{nx['id']}「{text_of(nx)}」念完，不切在句子中间"
            propose_list(s, None, s["start_s"], [{"text": tx, "at_s": round(at, 3)} for tx, (_, _, at) in zip(texts, items)], end_f, sg, needs)

        # 「不是 A，是 B」：一条字幕里，或者相邻两条接起来
        seen = set()
        for i, s in enumerate(subs if "strike_card" in kinds else []):
            nxt_sub = subs[i + 1] if i + 1 < len(subs) else None
            pieces = [(s, text_of(s))] + ([(nxt_sub, text_of(nxt_sub))] if nxt_sub and nxt_sub["start_f"] - s["end_f"] <= FPS else [])
            joined = "，".join(p for _, p in pieces)
            for m in STRIKE_RE.finditer(joined):
                old, new = m.group("a"), m.group("b")
                if (old, new) in seen:
                    continue
                seen.add((old, new))
                bpos = m.start("b") - 1   # 「是」那个字
                own, off = (pieces[0][0], bpos) if bpos < len(pieces[0][1]) else (pieces[-1][0], bpos - len(pieces[0][1]) - 1)
                ot = text_of(own)
                if not f0 <= own["start_f"] < f1:
                    continue
                a, _, fine = self._said_at(own, ot, off, off + 1 + len(new))
                cur = stage_at(round(a * FPS))
                if cur is not None and {"X01 旧", "X01 新"} <= {L.get("name") for L in cur.get("layers", [])} and \
                        any((L.get("text") or "") == new[:8] for L in cur["layers"]):
                    continue   # 这张划掉卡已经做了（第六轮：做完以后还建议换成一模一样的）
                sg = {"kind": "strike_card", "at_s": a, "old": old, "new": new, "sentence": "「" + joined[m.start():m.end()] + "」",
                      "why": "「不是 A，是 B」：先出旧说法，念到「是」时划掉、新说法上浮（纠正、反转）",
                      "source": "mediar-koubo-overlays「一句话配什么」", "timing": "逐字时间" if fine else "按字幕估"}
                if len(old) > 6 or len(new) > 8:
                    sg["needs"] = [f"旧字 ≤6、新字 ≤8：现在是 {len(old)} / {len(new)} 字，先缩短"]
                if cur is not None and any(new in (L.get("text") or "") for L in cur.get("layers", [])):
                    sg["note"] = f"「{new}」已经在 {cur['id']} 上了：原来那张卡已经说出了 B，划掉卡是另一种演法（先出旧说法再划掉）"
                if cur is None:   # 舞台这一刻空着：从说「不是」的那句开头新加一张
                    add_card(sg, free_slot(pieces[0][0]["start_f"], round(a * FPS), round(a * FPS) + round(1.5 * FPS)),
                             lambda sl: self.strike_card(None, old[:6], new[:8], a, dry_run=True,
                                                                                                 start_s=sl[0], end_s=sl[1]),
                             ("strike_from_s", "new_from_s"), "strike_card", {"old": old, "new": new, "strike_at_s": a}, [])
                else:
                    try:
                        dry = self.strike_card(cur["id"], old[:6], new[:8], a, dry_run=True)
                        sg["preview"] = {k2: dry[k2] for k2 in ("strike_from_s", "new_from_s") if k2 in dry}
                        replace_info(sg, cur, dry)
                        sg["apply"] = {"tool": "strike_card", "args": {"element": f"clip:{cur['clip']}", "old": old, "new": new, "strike_at_s": a}}
                    except SkillError as err:
                        sg["apply"] = None
                        sg["blocked"] = str(err)
                out.append((1, own["start_f"], sg))

        # 念到的数字没上屏（W10：念到的数 ≥60% 要在当时或下一个舞台的画面字里出现）
        for s in subs if "number_card" in kinds else []:
            t = text_of(s)
            hits = [(m.start(), m.end(), m.group(1), m.group(2), m.group(0)) for m in SPOKEN_NUM_RE.finditer(t)]
            hits += [(m.start(), m.end(), d, "%", m.group(0)) for m in CN_PERCENT_RE.finditer(t) for d in [cn_num(m.group(1))] if d]   # 百分之三十一
            for h_start, h_end, digits, unit, said_txt in sorted(hits):
                if unit == "月" or (len(re.sub(r"\D", "", digits)) < 2 and not unit):
                    continue   # 「11月23号」按日算一次；一位数不带单位不算（W10）
                said += 1
                n = self._norm_num(digits)
                cur = stage_at(s["start_f"])
                # W10：当时或下一个舞台。这一刻舞台空着就看后面最近的那张（第六轮：写进 8 秒那张卡的「11月23日」算上屏）
                nxt = next((x for x in stages if x["start_f"] >= (cur["end_f"] if cur else s["start_f"])), None)
                near = set().union(*[self._screen_numbers(x) for x in screen if x["start_f"] < s["end_f"] and x["end_f"] > s["start_f"]] or [set()])
                near |= self._screen_numbers(nxt) if nxt else set()
                if n in near:
                    shown += 1
                    continue
                if not f0 <= s["start_f"] < f1:
                    continue
                if unit in ("日", "号"):   # 日期：照 W10 算「念到的数」，但不做数字卡（从 0 滚到「23号」不像话），写成字
                    dates.append(f"{s['id']}「{t}」")
                    continue
                a, _, fine = self._said_at(s, t, h_start, h_end)
                value = f"{digits}{unit or ''}"
                sg = {"kind": "number_card", "at_s": a, "said": said_txt, "sentence": f"{s['id']}「{t}」",
                      "why": f"念到「{said_txt}」，画面上没有这个数（关键数字尽量上屏增强记忆）",
                      "source": "mediar-koubo-overlays「一句话配什么」", "timing": "逐字时间" if fine else "按字幕估"}
                earlier = min((x["start_s"] for x in screen if x["start_f"] < s["start_f"] and n in self._screen_numbers(x)), default=None)
                if earlier is not None:   # 前面上过屏的数又念一遍（回头再提）：排在后面
                    sg["earlier_on_screen_s"] = earlier
                    sg["why"] += f"；这个数 {earlier} 秒已经上过屏，回头再提的可以不上"
                elif n in suggested:   # 前面已经建议上这个数，口播里重复说的（第六轮：创作者「重复说的那几次就别上了」）
                    earlier = suggested[n]
                    sg["repeat_of_s"] = earlier
                    sg["why"] += f"；{earlier} 秒那次已经建议上这个数，重复说的一般不上"
                else:
                    suggested[n] = a
                listed = cur is not None and any((L.get("name") or "").startswith(("标题 ", "第1项")) for L in cur.get("layers", [])) and \
                    not any((L.get("name") or "").startswith("数字 ") for L in cur.get("layers", []))
                if cur is None and earlier is not None:   # 回头再提的数：不占舞台空当，免得挤掉别的建议
                    sg["apply"] = None
                    sg["note"] = "回头再提的数一般不上；真要上，等别的卡排好以后再找空当"
                elif earlier is not None:   # 回头再提的数不值得整张换掉现在这张卡
                    sg["apply"] = None
                    sg["note"] = f"回头再提的数一般不上；真要上，写进现在这张 {cur['id']} 里（set_text），不整张换掉"
                elif listed:   # 目录卡、宫格里某一项念到的数：卡本身就在讲这一项
                    sg["apply"] = None
                    sg["note"] = f"这句是 {cur['id']}「{self._label(cur)}」里的一项：数字写进那一项的短标题（set_text），或者不上，不整张换成数字卡"
                elif cur is None:   # 舞台这一刻空着：在空当里新加一张（不替换别的卡）
                    add_card(sg, free_slot(s["start_f"], round(a * FPS), round(a * FPS) + round(1.4 * FPS)),
                             lambda sl: self.number_card(None, value, "标签", value_at_s=a, dry_run=True, start_s=sl[0], end_s=sl[1]),
                             ("rolls_from_s", "lands_at_s"), "number_card", {"value": value, "kicker": None, "value_at_s": a},
                             ["kicker：2–6 字的小标签，从这句话里取"])
                else:
                    try:
                        dry = self.number_card(cur["id"], value, "标签", value_at_s=a, dry_run=True)
                        sg["preview"] = {k2: dry[k2] for k2 in ("rolls_from_s", "lands_at_s") if k2 in dry}
                        replace_info(sg, cur, dry)
                        sg["apply"] = {"tool": "number_card", "args": {"element": f"clip:{cur['clip']}", "value": value, "kicker": None, "value_at_s": a}}
                        sg["needs"] = ["kicker：2–6 字的小标签，从这句话里取"]
                    except SkillError as err:
                        sg["apply"] = None
                        sg["blocked"] = str(err)
                out.append((2 if earlier is None else 4, s["start_f"], sg))

        # 插入镜头上没有字：建议左上眉标（这段画面是哪、什么时候）；这段口播念到日期就顺带提新闻条的标签（第七轮复测：
        # 质检的 dates_note 说日期写进插入镜头字卡，建议里却没有）
        for x in (sorted((x for x in els if x["role"] == "插入镜头"), key=lambda x: x["start_f"]) if "footage_text" in kinds else []):
            if not f0 <= x["start_f"] < f1 or x["end_f"] - x["start_f"] < round(1.5 * FPS):
                continue
            if any(y["role"] == "插入镜头字卡" and y["start_f"] < x["end_f"] and y["end_f"] > x["start_f"] for y in els):
                continue
            said = "".join(text_of(c) for c in subs if c["start_f"] < x["end_f"] and c["end_f"] > x["start_f"])
            date = re.search(r"(\d{1,2})月(\d{1,2})[日号]", said)
            sg = {"kind": "footage_text", "at_s": x["start_s"], "element": x["id"], "time": [x["start_s"], x["end_s"]],
                  "said": said[:40], "why": "插入实拍上没有字：左上眉标说清这段画面是哪、什么时候" + ("；这段念到了日期，可以加一条新闻条" if date else ""),
                  "source": "mediar-koubo-overlays「一句话配什么」",
                  "apply": {"tool": "footage_text", "args": {"element": f"clip:{x['clip']}", "eyebrow": None}
                            | ({"news": {"label": f"{date.group(1)}月{date.group(2)}日", "title": None, "source": None}} if date else {})},
                  "needs": ["eyebrow：这段画面拍的是哪、什么时候（问创作者，不知道不要编，也不要放占位字）"]
                           + (["news.title：≤16 字的新闻标题，从这段口播里取；news.source：出处（问创作者）；不要新闻条就去掉 news"] if date else [])}
            out.append((3, x["start_f"], sg))

        # 超过 4 秒画面没有新东西：在中间那句开头加一条金句条（引擎 S R2；金句条 ≤2.4 条/分）
        quotes = [x for x in els if x["role"] == QUOTE_TRACK]
        minutes = total / FPS / 60 if total else 0
        budget = int(2.4 * minutes) - len(quotes) if minutes else 0
        covered = []
        for a_f, b_f in (self._static_windows(els) if "quote_bar" in kinds else []):
            if not (f0 <= a_f < f1):
                continue
            if any(a < b_f and b > a_f for a, b in planned):   # 前面建议新加的卡就在这段里：卡出来画面就有新东西了（第七轮：金句条和数字卡撞在一起）
                covered.append([round(a_f / FPS, 3), round(b_f / FPS, 3)])
                continue
            mid = (a_f + b_f) / 2
            cands = [x for x in subs if a_f <= x["start_f"] < b_f and not IDENTITY_RE.search(text_of(x))]   # 报身份那几句不加东西
            if not cands:
                continue
            # 有判断词的排前面，再是整句（6 字以上；「离他辞职」这种半句过渡话排后面），再看离中间多近
            cands.sort(key=lambda x: (not JUDGE_RE.search(text_of(x)), len(re.sub(r"[" + re.escape(PUNCT) + r"]", "", text_of(x))) < 6,
                                      abs(x["start_f"] - mid)))
            pick = cands[0]
            start = max(a_f, pick["start_f"] - round(0.2 * FPS))   # 卡片比字幕换行早约 0.2 秒
            dur = round(min(3.0, max(1.5, (b_f - start) / FPS)), 2)
            text = re.sub(r"[" + re.escape(PUNCT) + r"]", "", text_of(pick))
            sg = {"kind": "quote_bar", "at_s": round(start / FPS, 3), "window_s": [round(a_f / FPS, 3), round(b_f / FPS, 3)],
                  "why": f"画面 {a_f / FPS:.1f}–{b_f / FPS:.1f} 秒（{(b_f - a_f) / FPS:.1f} 秒）没有新视觉变化（避免画面过久静止）",
                  "source": "mediar-koubo-overlays「视觉节奏」",
                  "candidates": [f"{x['id']}「{text_of(x)}」" for x in cands][:5],
                  "pick_hint": "金句是一句判断：从 candidates 里挑（目录项、过渡句不合适），每行 ≤12 字，点亮 1 个词；报身份那几句已经去掉了"}
            prio = 3
            if budget <= 0:   # 额度按建议逐条扣（第六轮：第 3 条照做就超每分钟 2.4 条）
                sg["note"] = (f"金句条现有 {len(quotes)} 条，加上前面几条建议就超过每分钟 2.4 条了：不要这条，或者换背景镜头、"
                              f"让卡片动起来也算新东西")
                prio = 5
            else:
                budget -= 1
            if len(text) > 12:
                sg["needs"] = [f"金句每行 ≤12 字：「{text}」{len(text)} 字，先缩短，或者从 candidates 里挑一句判断"]
            try:
                dry = self.add_quote_bar(text[:12] or "金句", start / FPS, dur, dry_run=True)
                sg["preview"] = {k2: dry[k2] for k2 in ("y", "box", "would_overlap", "y_auto") if dry.get(k2)}
                sg["apply"] = {"tool": "add_quote_bar", "args": {"text": text if len(text) <= 12 else None, "start_s": round(start / FPS, 3),
                                                                 "duration_s": dur, "highlight": None}}
                sg.setdefault("needs", []).append("highlight（可选）：点亮 1 个词")
            except SkillError as err:
                sg["apply"] = None
                sg["blocked"] = str(err)
            out.append((prio, a_f, sg))

        # 中段钩子：调用云端大脑按实测语料基线给出长片防掉流转折建议
        if "rehook" in kinds and total / FPS >= 60.0 and subs:
            subs_payload = [{"id": x["id"], "start_s": round(x["start_f"] / FPS, 3), "text": text_of(x)} for x in subs]
            for sg in brain_client.suggest_rehooks(
                subs_payload,
                total / FPS,
                start_s=f0 / FPS,
                end_s=f1 / FPS,
            ):
                sort_s = float(sg.pop("sort_s", sg.get("at_s") or 0.0))
                out.append((4, round(sort_s * FPS), sg))

        out.sort(key=lambda x: (x[0], x[1]))
        res = {"suggestions": [sg for _, _, sg in out[:limit]], "ok": True,
               "note": "只看不改。apply 是可以直接调的工具和参数，needs 里列的要先补上（apply 里是 null 的参数就是要补的）；先把建议给创作者看，同意了再调。"
                       "caution 是会整张替换原来的卡，原来那张是有意做的就不换。新加的卡按顺序排好了、互不重叠；"
                       "照做了几条以后再调一次 suggest_edits，舞台和静止的时段都会变"}
        if len(out) > limit:
            res["more"] = len(out) - limit
        if covered:
            res["static_covered_by_cards"] = {"windows_s": covered, "note": "这几段画面停得久，但上面建议新加的卡就在这段里，"
                                                                             "照做以后就不静止了，没再建议金句条"}
        if "number_card" in kinds:
            res["numbers_on_screen"] = {"said": said, "shown": shown, "rule": "口播关键数字建议尽量上屏（念到 5 个以上时统计）",
                                        "ok": said < 5 or shown >= 0.6 * said}
            if dates:
                res["numbers_on_screen"]["dates_not_shown"] = dates
                res["numbers_on_screen"]["dates_note"] = "日期也算念到的数，但不做数字卡：写在卡片或插入镜头字卡的字里（比如「11月23日」）"
        return res

    def _voice_clip(self):
        """配音：音频轨上最长的那个片段（口播片就是整条配音）"""
        seq = self._project_json()
        clips = [c for tr in seq.get("audio_tracks", []) for c in tr.get("items", [])]
        if not clips:
            raise SkillError("音频轨上没有片段，找不到配音")
        return max(clips, key=lambda c: c.get("duration", 0))

    def import_word_timing(self, words=None, language="zh", words_path=None):
        """把配音的逐字时间存进工程（FilmCraft 的 transcript，挂在配音素材上）：words 是 [{text, start, end}]（秒）或 .words.json 文件路径，
        时间线上的时刻，一个字一条、标点也可以带。之后 locate_words、split_caption 按它定时间，人在 FilmCraft 的文本面板里也看得到"""
        words = self._coerce_words_list(words, words_path)
        c = self._voice_clip()
        speed = c.get("speed") or 1.0
        to_media = lambda t: int(round((t * TICKS - c["start"]) * speed + (c.get("source_in") or 0)))  # noqa: E731
        ws = []
        for w in words:
            try:
                a, b = float(w["start"]), float(w["end"])
            except (KeyError, TypeError, ValueError):
                raise SkillError(f"每个字要有 text、start、end（秒）：{json.dumps(w, ensure_ascii=False)[:80]}") from None
            if b < a:
                raise SkillError(f"「{w.get('text')}」的 end 比 start 早")
            ws.append({"text": str(w.get("text", "")), "start": to_media(a), "end": to_media(b)})

        def go():
            self.fc.run("transcript.set", item=c["item"], transcript={"language": language, "speakers": [{"name": "口播"}], "words": ws})
            return {}
        durs = [round(float(w["end"]) - float(w["start"]), 3) for w in words]
        same = sum(1 for a, b in zip(durs, durs[1:]) if abs(a - b) < 0.002)
        r = self._mutate(f"导入逐字时间（{len(ws)} 个字）", go)
        tw, fine = self._transcript_chars()
        out = r | {"words": len(ws), "voice_item": c["item"], "readable": len(tw), "per_character": fine, "ok": len(tw) > 0}
        if len(durs) > 10 and same > 0.8 * (len(durs) - 1):   # 几乎每个字一样长：多半是按字幕均分出来的，不比按字幕估准
            out["timing_note"] = "这些时间几乎每个字一样长，像是按字幕均分出来的，不是真的逐字时间；locate_words 会把它当准的用，请确认来源"
        return out

    def editor_context(self, return_image=False):
        """人现在在看哪：播放头时刻、选中的元素、此刻画面上有哪些元素（「这条」「这里」指什么，先调这个）"""
        st = self.fc.run("state.inspect") or {}
        seq = st.get("active_sequence")
        heads = st.get("playheads") or {}
        ph = heads.get(str(seq), heads.get(seq)) if isinstance(heads, dict) else None
        if not isinstance(ph, int):   # 刚打开的序列还没动过播放头：playheads 里没有它，FilmCraft 这时停在 0 秒
            ph = 0 if seq is not None else None
        els = self.elements(refresh=True)
        sel = set(st.get("selection") or [])
        f = ph // TPF if ph is not None else None
        res = {"playhead_s": sec(ph) if ph is not None else None,
               "selected": [self.brief(e) for e in els if e["clip"] in sel],
               "selected_layers": st.get("graphic_layers") or [],
               "at_playhead": self.visible_at(f / FPS) if f is not None else []}
        if return_image and ph is not None:
            res |= self.preview(sec(ph), return_image=True)
        if self.bridge:   # 人在 FilmCraft 里新建文字层用默认字体（设置 ▸ 图形 ▸ 文字），出厂是 Inter，没有中文
            try:
                df = self.fc.run("prefs.get", key="graphics.defaultFont")
            except FilmCraftError:
                df = None
            if isinstance(df, str):
                res["default_font"] = df
                if self._no_cjk(df):
                    res["font_hint"] = (f"编辑器的默认字体是 {df}，没有中文：人在编辑器里新建的中文字会混进日文字形、粗体粗细不一。"
                                        f"问创作者要不要改成 {CJK_FONT}，同意了用 set_default_font（改的是 FilmCraft 的偏好设置，不改工程）")
        if not self.bridge:
            res["note"] = "无头模式：没有人在看编辑器，播放头和选中都是默认值；要看某一秒画面上有什么，用 preview_frame（结果里有 visible）"
            res["selected_layers"] = []
        return res

    def set_default_font(self, font=CJK_FONT, missing=True):
        """桌面版的默认字体（设置 ▸ 图形 ▸ 文字 ▸ 默认字体）：人以后在 FilmCraft 里新建的文字层用它。missing 时「缺字体时的替换字体」
        也改成它（别的电脑上做的工程用了这台电脑没有的字体时）。改的是 FilmCraft 的偏好，不是工程，不进技能撤销"""
        if not self.bridge:
            raise SkillError("只在连着桌面版时有用：无头模式没有人在编辑器里打字；mediar 新建的中文层自己会写明字体")
        font = str(font or "").strip()[:80]
        if not font:
            raise SkillError(f"给字体名，比如 {CJK_FONT}")
        values = {"graphics.defaultFont": font} | ({"graphics.missingFontReplacement": font} if missing else {})
        before = {k: self.fc.run("prefs.get", key=k) for k in values}
        self.fc.run("prefs.set", values=values)
        after = {k: self.fc.run("prefs.get", key=k) for k in values}
        out = {"before": before, "after": after, "ok": after == values,
               "note": "改的是 FilmCraft 的偏好设置（设置 ▸ 图形 ▸ 文字），以后新建的文字层用它；已经有的层不变（要改用 set_style）；"
                       "不进技能撤销，要改回就用原来的字体再调一次"}
        if self._no_cjk(font):
            out["warning"] = f"{font} 没有中文字形：新建的中文字还是会走日文后备字体"
        return out

    def _open_in_app(self, fc, path):
        info = {}
        try:
            info = fc.run("project.inspect") or {}
        except FilmCraftError:
            pass
        if self.bridge and info.get("dirty") and info.get("path") and norm(info["path"]) != norm(path):
            raise SkillError(f"编辑器里开着的工程（{info['path']}）有没存的改动；先在编辑器里存好（或者调 save），再打开别的工程")
        return fc.run("file.open", path=norm(path))

    def open_project(self, path, save_to=None):
        """打开一个工程（桌面版里就是让人看到它）；之前记的技能都清掉"""
        if not str(path).lower().endswith(".fcproj") or os.path.isdir(path):   # 文件在不在交给引擎报
            # 第 0 步 D 实测：grok-4.7 一上来把工作区目录当工程打开，失败以后满机器找工程文件 10 分钟。说清楚工程已经开着
            cur = self.project or (self._project_info().get("path") if self.bridge else None)
            raise SkillError(f"「{path}」不是工程文件（要给 .fcproj 文件的路径）。" + (
                f"现在已经打开的工程是 {cur}：直接用 timeline_overview 看时间线、改它就行，不用 open_project" if cur else
                "现在没有打开的工程：问用户要 .fcproj 文件的路径"))
        will_launch = self.app_proc is None and not self._bridge_addr and (self._studio_only or bool(self.bridge and self._launch_app_arg))
        if will_launch and not os.path.isfile(path):   # 桌面版拿到不存在的路径会悄悄退回演示工程，起它之前先核对
            raise SkillError(f"找不到工程文件「{path}」。 下一步：核对路径（出片结果里的 editor_project / fcproj 字段就是它）；工程是出片时一起生成的，被移走或删了要重新出片")
        self._upgrade_to_desktop()
        if will_launch:
            self._launch_project = norm(path)   # 第一次起桌面版：直接带着这个工程起，不先露出演示工程
        r = self._open_in_app(self.fc, path)
        self.project = norm(path)
        if not self.bridge:
            self.save_to = norm(save_to) if save_to else self.project
        elif save_to:
            self.save_to = norm(save_to)
        self.undo_stack.clear()
        self.redo_stack.clear()
        self._too_old.clear()
        self.touched.clear()
        self._elements, self._engine = None, None
        self._gcache.clear()
        self._gkey = self._own_key = None
        self._qa_base, self._rhythm_base = None, None
        return {"opened": self.project, "engine": r, "overview": self.overview()}

    def save(self, path=None):
        p = path or self.save_to
        r = self.fc.run("file.save", path=norm(p)) if p else self.fc.run("file.save")   # 桌面版不给路径：存到它当前的工程路径
        return (r if isinstance(r, dict) else {}) | {"saved_to": norm(p) if p else "桌面版当前的工程", "ok": True}

    # ------------------------------------------------------------ mediar Studio（千万粉蒸馏库 / 自然语言编导 / 从 0 出片 / 局部重渲 / 审美质检）
    def list_creator_playbooks(self, platform=None, query=None):
        return studio_list_playbooks(platform=platform, query=query)

    def list_creator_presets_96(self, vertical=None, platform=None, query=None, limit=96):
        return studio_list_presets_96(vertical=vertical, platform=platform, query=query, limit=int(limit or 96))

    def capture_web_evidence(self, url, out_path=None, selector=None, highlight_text=None, dismiss_popups=True,
                             return_image=True, ready_selector=None, timeout_ms=45000):
        dest = self._out_file(out_path, "media", "web_evidence", ".png")
        res = studio_capture_web_evidence(
            url,
            dest,
            selector=selector,
            highlight_text=highlight_text,
            dismiss_popups=bool(dismiss_popups),
            ready_selector=ready_selector,
            timeout_ms=int(timeout_ms or 45000),
        )
        if return_image and res.get("ok") and res.get("out_path"):
            res["_image"] = res["out_path"]
        return res

    def plan_video(self, prompt, platform=None, duration_s=None, script=None, creator_id=None, preview_s=None, media_inputs=None,
                   title=None, cues=None, cue_mode=None, playbook_id=None, multi_scene=None, engine=None, out_dir=None, spec_path=None,
                   interview_id=None):
        iv = self._iv_for(interview_id)
        if studio_interview.gates_enabled():
            if iv is None or iv.get("status") == "done":
                iv, _grow = self._iv_start(prompt, script=script, media_inputs=media_inputs, platform=platform, duration_s=duration_s)
            if not studio_interview.stage_confirmed(iv, "brief"):
                if iv.get("current_stage") != "brief":
                    studio_interview.open_stage(iv, "brief")
                return studio_interview.required_payload(iv, "brief", "plan_video")
        brief = (((iv or {}).get("stages") or {}).get("brief") or {}).get("brief") or {}
        if engine in (None, "", "auto") and brief.get("engine"):
            engine = brief["engine"]
        platform = platform or brief.get("platform")
        duration_s = duration_s or brief.get("duration_s")
        if brief.get("prompt_note"):
            prompt = f"{prompt}（和创作者确认过：{brief['prompt_note']}）"
        res = studio_plan_video(
            prompt,
            platform=platform,
            duration_s=duration_s,
            script=script,
            creator_id=creator_id,
            playbook_id=playbook_id,
            preview_s=preview_s,
            media_inputs=media_inputs,
            title=title,
            cues=cues,
            cue_mode=cue_mode,
            multi_scene=multi_scene,
            engine=engine,
            out_dir=out_dir,
            spec_path=spec_path,
        )
        if iv is not None and isinstance(res, dict) and res.get("ok", True) is not False:
            res["interview_id"] = iv["id"]
            if brief:
                res["brief"] = brief
            if not res.get("needs_script"):
                studio_interview.open_stage(iv, "plan", self._plan_context(res, engine), reset=True)
                for d in (out_dir, Path(spec_path).parent if spec_path else None):
                    if d:
                        studio_interview.bind_case_dir(iv, d)
                res["interview"] = studio_interview.present(iv)
                res["next_step_hint"] = (str(res.get("next_step_hint") or "")
                                         + " 【出片前先确认】把 interview.say 这道题问创作者（规划后这一段：缺的素材、品牌、按不按这份规划出片），"
                                         "确认了再出片，出片时带上 interview_id。")
        return res

    @staticmethod
    def _plan_context(res, engine):
        """规划结果里给创作者看的几行：几句口播、几处画面、缺哪些素材（访谈「规划后」那一段的确认题会列出来）。"""
        sheet = res.get("beat_sheet") if isinstance(res.get("beat_sheet"), dict) else {}
        beats = sheet.get("beats") or []
        n_vis = sum(1 for b in beats for v in (b.get("visuals") or []) if isinstance(v, dict) and not v.get("dropped"))
        reqs = [r for r in (res.get("asset_requests") or sheet.get("asset_requests") or [])
                if isinstance(r, dict) and r.get("kind") != "illustration"]
        eng = res.get("engine") or engine or res.get("primitive") or ""
        summary = [f"规划：{len(beats)} 句口播、{n_vis} 处画面" + (f"，出片引擎 {eng}" if eng else "")]
        if res.get("preview_hint"):
            summary.append(str(res["preview_hint"])[:80])
        return {"summary": summary,
                "asset_requests": [f"「{str(r.get('at') or '')[:12]}」配{r.get('want') or r.get('subject') or '素材'}" for r in reqs[:6]]}

    def _iv_for(self, interview_id=None, case_dir=None):
        """找这次要用的访谈：给了编号用编号；出片时按案例目录找规划它的那次；都没有用这次会话正在进行的。"""
        try:
            if interview_id:
                iv = studio_interview.load(interview_id)
                self._interview_id = iv["id"]
                return iv
            if case_dir:
                iv = studio_interview.find_by_case_dir(case_dir)
                if iv:
                    return iv
            return studio_interview.load(self._interview_id) if self._interview_id else None
        except studio_interview.InterviewError as e:
            if interview_id:
                raise SkillError(str(e))
            return None

    def _render_gate(self, case_dir, interview_id, tool, spec_file):
        """出片前：「规划后」这一段（素材、品牌、按不按这份规划出片）创作者确认过才出。返回 (拦下时的返回, 访谈)。"""
        iv = self._iv_for(interview_id, case_dir=case_dir)
        if (iv is not None and not interview_id and case_dir and (iv.get("status") == "done" or iv.get("case_dirs"))
                and not studio_interview.find_by_case_dir(case_dir)):
            # 会话里上一次的访谈规划的是别的片子（记着别的目录，或者已经做完了）：不拿它放行这一条
            iv = None
        if not studio_interview.gates_enabled():
            return None, iv
        if iv is None:
            iv = studio_interview.start("", stage="plan")
            studio_interview.open_stage(iv, "plan", {"summary": [f"按案例目录里的 {spec_file} 出片：{case_dir}"]})
        studio_interview.bind_case_dir(iv, case_dir)
        self._interview_id = iv["id"]
        if not studio_interview.stage_confirmed(iv, "plan"):
            if iv.get("current_stage") != "plan":
                studio_interview.open_stage(iv, "plan")
            return studio_interview.required_payload(iv, "plan", tool), iv
        studio_interview.save(iv)
        return None, iv

    def _after_render(self, res, iv, ratios):
        """出完片打开「出片后」这一段：问创作者这一版怎么样（不拦，答了才知道接着做什么）。"""
        if iv is None or not isinstance(res, dict) or res.get("ok") is False:
            return res
        studio_interview.open_stage(iv, "review", {"summary": [f"出了 {'、'.join(ratios)} 的成片，审片总览图在结果里"]}, reset=True)
        iv["status"] = "open"
        res["interview_id"] = iv["id"]
        res["interview"] = studio_interview.present(iv)
        return res

    def interview(self, action="status", interview_id=None, request=None, script=None, media_inputs=None, platform=None,
                  duration_s=None, choice=None, text=None, fields=None, question=None, options=None, recommended=None,
                  why=None, slot=None, stage=None, custom=None, context=None, question_id=None):
        act = str(action or "status").strip().lower()
        I = studio_interview
        try:
            if act == "start":
                iv, grow = self._iv_start(request or "", script=script, media_inputs=media_inputs, platform=platform,
                                          duration_s=duration_s, stage=stage or "brief", context=context)
                res = I.present(iv)
                if grow.get("topic"):
                    used = (iv.get("slots") or {}).get("topic", {}).get("from") == "topic_card"
                    grow["topic_note"] = ("创作者这次没说讲什么，主题按选题库里定的这张走（确认题里列着）" if used else
                                          "选题库里定了要做的是这张；创作者这次说的要是另一件事，以他说的为准")
                prefs = I.load_preferences()
                res["remembered"] = {
                    "preferences": {k: (v.get("text") or v.get("label")) for k, v in (prefs.get("slots") or {}).items() if isinstance(v, dict)},
                    "remarks": [r.get("text") for r in (prefs.get("remarks") or [])[-6:]],
                } | grow
                if grow.get("due"):
                    res["remembered"]["due_note"] = "这几条片到了该读数的时间：开工前先问创作者要后台的数，publish_ledger(action=\"snapshot\") 记上再 review_performance"
                if grow.get("warning"):
                    res["warning"] = grow["warning"]
                return res
            if act in ("preferences", "forget"):
                prefs = I.load_preferences()
                if act == "forget":
                    if slot:
                        prefs["slots"].pop(str(slot), None)
                    else:
                        prefs = {"slots": {}, "remarks": []}
                    I._save_preferences(prefs)
                return {"ok": True, "path": str(I._home() / "preferences.json"), **prefs}
            iv = self._iv_for(interview_id)
            if iv is None:
                if act == "status":
                    return {"ok": True, "active": False,
                            "next": "现在没有进行中的访谈：做新片子先调 interview(action=\"start\", request=创作者的原话)"}
                raise SkillError("没有进行中的访谈：先调 interview(action=\"start\", request=创作者的原话)")
            self._interview_id = iv["id"]
            if act in ("answer", "use_recommended"):
                res = (I.answer(iv, question_id=question_id or None, choice=choice, text=text, fields=fields) if act == "answer"
                       else I.use_recommended(iv))
                if isinstance(res, dict) and res.get("followup_slot") == "topic_pick":
                    res["next"] = (str(res.get("next") or "") + " 候选先从选题库里过线的卡里挑（topic_cards(action=\"list\")）；"
                                   "不够三个就调 check_topic() 看规矩、现出现核，只把过线的当选项。").strip()
                return res
            if act == "ask":
                return I.ask(iv, question=question, options=options, recommended=recommended, why=why or "", slot=slot,
                             stage=stage, custom=custom or "")
            if act == "stage":
                if not stage:
                    raise SkillError("action=stage 要带 stage：brief / script / plan / review / publish")
                again = I.stage_confirmed(iv, stage)
                I.open_stage(iv, stage, context if isinstance(context, dict) else None, reset=again)
                return I.present(iv)
            if act == "status":
                return I.present(iv)
            raise SkillError(f"interview 没有 action={action!r}：可选 start / answer / ask / stage / status / use_recommended / preferences / forget")
        except I.InterviewError as e:
            raise SkillError(str(e))

    def check_script(self, script_text, minutes=None, pace="A", platforms=None, check_compliance=True, titles=None,
                     cover_lines=None, names=None, topic_id=None):
        """titles / cover_lines 不给时用 topic_id 那张选题卡的（再没有就用选题库里定了要做的那张）：开头接不接得上标题要对着标题查"""
        used = None
        as_text = lambda v: [str(x.get("text") if isinstance(x, dict) else x or "").strip()   # noqa: E731
                             for x in ([v] if isinstance(v, (str, dict)) else (v if isinstance(v, (list, tuple)) else []))]
        titles = [t for t in as_text(titles) if t]
        cover_lines = [t for t in as_text(cover_lines) if t]
        if not titles:
            try:
                card = studio_topics.get(topic_id) if topic_id else studio_topics.current_pick()
            except studio_topics.TopicError as e:
                raise SkillError(str(e))
            if card:
                titles = [t.get("text") for t in (card.get("titles") or []) if isinstance(t, dict) and t.get("text")]
                cover_lines = cover_lines or card.get("cover_lines") or None
                used = {"topic_id": card.get("id"), "one_thing": card.get("one_thing")} if titles else None
        res = studio_check_script(
            script_text,
            minutes=minutes,
            pace=pace,
            check_compliance=bool(check_compliance),
            platforms=platforms,
            titles=titles or None,
            cover_lines=cover_lines or None,
            names=names or None,
        )
        if isinstance(res, dict) and used:
            res["titles_from"] = used
        return res

    # ------------------------------------------------------------------ 选题和复盘（决策记录 #210）

    def _growth_context(self):
        """开访谈、找选题时带给 agent 的三样：上期复盘定下来要改的那件事、选题库里定了要做的那张、到点该读数的片。没有就不带。

        访谈是出片的前一步：账本或选题库的文件出了岔子，这里只带一句 warning，不让访谈跟着开不了"""
        out = {}
        notes = []
        try:
            lr = studio_ledger.last_review()
            if lr:
                out["last_review"] = lr
            due = studio_ledger.due()
            if due:
                out["due"] = due[:3]
            notes.append(studio_ledger.damaged_note())
        except Exception as e:   # noqa: BLE001
            notes.append(f"发布账本这次没读成（{type(e).__name__}），上期复盘的结论和该读数的提醒先不带")
        try:
            pick = studio_topics.current_pick()
            if pick:
                out["topic"] = studio_topics.brief(pick)
            notes.append(studio_topics.damaged_note())
        except Exception as e:   # noqa: BLE001
            notes.append(f"选题库这次没读成（{type(e).__name__}），定了的选题先不带")
        notes = [n for n in notes if n]
        if notes:
            out["warning"] = " ".join(notes)
        return out

    def _iv_start(self, request, *, script=None, media_inputs=None, platform=None, duration_s=None, stage="brief", context=None):
        """开一次访谈（interview(start) 和 plan_video 自己开的那次都走这里）：「开工前」这一段的确认题带上上期复盘要改的
        那件事；创作者这次没说讲什么时，主题按选题库里定了的那张走。返回 (访谈, _growth_context 的那一份)"""
        grow = self._growth_context()
        ctx = dict(context) if isinstance(context, dict) else {}
        lr = grow.get("last_review")
        if lr and not lr.get("carried_to") and (stage or "brief") == "brief":
            have = ctx.get("summary")
            have = [have] if isinstance(have, str) else (list(have) if isinstance(have, (list, tuple)) else [])
            ctx["summary"] = [str(x) for x in have] + ["上期复盘要改的一件事：" + str(lr["next_change"])]
        media_s = None
        if not duration_s:   # 有录好的口播就量它多长：成片跟着录音走，访谈不用再问时长
            from studio import media_profile as studio_media_profile
            media_s = studio_media_profile.recording_seconds(media_inputs)
        iv = studio_interview.start(request or "", script=script, media_inputs=media_inputs, platform=platform, duration_s=duration_s,
                                    stage=stage or "brief", context=ctx or None,
                                    topic=(grow.get("topic") or {}).get("one_thing"), media_duration_s=media_s)
        self._interview_id = iv["id"]
        return iv, grow

    def topic_cards(self, action="list", topic_id=None, one_thing=None, series=None, note=None, status=None, limit=None):
        """选题库（studio/topics.py）：攒、列、挑、划掉。都在本机，不联网；过不过线由 check_topic 核"""
        act = str(action or "list").strip().lower()
        T = studio_topics
        try:
            if act == "add":
                if not str(one_thing or "").strip():
                    raise SkillError("topic_cards(action=\"add\") 缺少参数 one_thing：「这期就讲……」一句话")
                rec = T.save_card({"one_thing": one_thing, "note": note}, series=series)
                sim = T.similar(rec["one_thing"], exclude=rec["id"])
                nxt = "只是先记下，还没核过：要做它之前把八格、三个标题、封面两行字填好，调 check_topic(topic_id=\"%s\", card=…)。" % rec["id"]
                if sim:
                    nxt += "库里有 %d 张跟它像的（similar）：告诉创作者，是同一个角度就别重复做。" % len(sim)
                return {"ok": True, "topic": T.brief(rec), "similar": sim, "counts": T.counts(), "next": nxt}
            if act == "list":
                cards = [T.brief(c) for c in T.list_cards(str(status).strip() if status else None, limit=int(limit or 20))]
                pick = T.current_pick()
                res = {"ok": True, "cards": cards, "counts": T.counts(), "picked": T.brief(pick) if pick else None,
                       "path": str(T._path())}
                if T.damaged_note():
                    res["warning"] = T.damaged_note()
                if not cards:
                    res["next"] = "选题库是空的：调 check_topic() 看选题卡怎么填，按创作者的赛道出 3 张候选卡，再一张张核。"
                elif not pick:
                    res["next"] = "还没定做哪张：把过线的（passed=true）念给创作者挑，挑定了调 topic_cards(action=\"pick\", topic_id=…)。"
                else:
                    res["next"] = "定了要做的是 picked 那张：写稿时 check_script 会自动对着它的标题查开头。"
                return res
            if act in ("get", "pick", "drop", "restore"):
                if not topic_id:
                    raise SkillError(f"topic_cards(action=\"{act}\") 缺少参数 topic_id：选题卡编号（topic_cards(action=\"list\") 能看到）")
                if act == "get":
                    rec = T.get(topic_id)
                    return {"ok": True, "topic": rec, "similar": T.similar(str(rec.get("one_thing") or ""), exclude=rec["id"])}
                rec = T.set_status(topic_id, {"pick": "picked", "drop": "dropped", "restore": "idea"}[act], note=note)
                res = {"ok": True, "topic": T.brief(rec), "counts": T.counts()}
                if act == "pick":
                    v = rec.get("verdict") if isinstance(rec.get("verdict"), dict) else None
                    if v is None:
                        res["warning"] = "这张卡还没核过：先调 check_topic(topic_id=…, card=填好的卡)，过了线再开工"
                    elif not v.get("ok"):
                        res["warning"] = ("这张卡没过线（%s/%s）：%s。创作者坚持要做可以做，先把这几处告诉他"
                                          % (v.get("total"), v.get("max"), "；".join((v.get("fails") or [])[:3])))
                    res["next"] = ("定了。开工：interview(action=\"start\", request=创作者的原话)，选题和上期复盘要改的那件事会带进确认题；"
                                   "写完稿调 check_script，开头会对着这张卡的标题查。")
                return res
            raise SkillError(f"topic_cards 没有 action={action!r}：可选 list / add / get / pick / drop / restore")
        except T.TopicError as e:
            raise SkillError(str(e))

    _CARD_KEYS = ("one_thing", "cells", "titles", "cover_lines", "title_delivers")

    def check_topic(self, card=None, topic_id=None, series=None, save=True):
        """选题卡过不过线（云端核）。不带 card 也不带 topic_id：返回卡怎么填，外加本机账本里跟选题有关的几样"""
        T = studio_topics
        try:
            stored = T.get(topic_id) if topic_id else None
        except T.TopicError as e:
            raise SkillError(str(e))
        if card is None and stored is None:
            res = studio_topic_card(None)
            grow = self._growth_context()
            if grow.get("last_review"):
                res["last_review"] = grow["last_review"]
            summ = studio_ledger.summary()
            if summ["with_data"]:
                res["your_numbers"] = {k: summ[k] for k in ("works", "with_data", "lines", "top_by_followers", "published_last_7d")}
            res["backlog"] = [T.brief(c) for c in T.list_cards("idea", limit=8)]
            res["next"] = ("照 cells 的问法，按创作者的赛道和最近的事出 3 张候选卡（每张：one_thing、八格落点和分、3 个标题、封面两行字、"
                           "title_delivers），每张调一次 check_topic(card=…)；把过线的念给创作者挑，没过的说差在哪一格。"
                           "分是你对着落点打的，打高了骗的是创作者：拿不准的格打 1。"
                           + ("last_review 是上期复盘定下来要改的那件事，这一期的卡要对着它出。" if grow.get("last_review") else "")
                           + ("your_numbers 是他自己的账本：哪个系列带来新粉，往那边靠。" if summ["with_data"] else ""))
            return res
        if card is None:
            card = {k: stored.get(k) for k in self._CARD_KEYS}
        if not isinstance(card, dict):
            raise SkillError("card 要是一个对象：{one_thing, cells, titles, cover_lines, title_delivers}（check_topic() 不带参数看怎么填）")
        if not card.get("one_thing") and card.get("topic"):
            card = dict(card, one_thing=card.get("topic"))
        res = studio_topic_card({k: card[k] for k in self._CARD_KEYS if k in card})
        if not isinstance(res, dict):
            return res
        one = str(card.get("one_thing") or "")
        if save is not False and one.strip():
            try:
                rec = T.save_card(card, verdict=res, card_id=topic_id or None, series=series)
            except T.TopicError as e:
                raise SkillError(str(e))
            res["topic_id"], res["saved"] = rec["id"], True
            res["status"] = rec.get("status")
        else:
            res["saved"] = False
        sim = T.similar(one, exclude=res.get("topic_id"))
        if sim:
            res["similar"] = sim
            res.setdefault("warns", []).append(f"选题库里有 {len(sim)} 张跟它像的（similar）：是同一个角度就别重复做")
        if res.get("ok") and res.get("saved"):
            res["next"] = (str(res.get("next") or "") + " 创作者定了做这张就调 topic_cards(action=\"pick\", topic_id=\"%s\")。" % res["topic_id"]).strip()
        elif res.get("saved"):
            res["next"] = (str(res.get("next") or "") + " 改完带同一个 topic_id=\"%s\" 再核，不会多存一张。" % res["topic_id"]).strip()
        return res

    def publish_ledger(self, action="list", work=None, title=None, platform=None, duration_s=None, published_at=None, url=None,
                       series=None, tags=None, topic_id=None, case_dir=None, window=None, metrics=None, retention=None,
                       next_change=None, limit=None):
        """发布账本（studio/ledger.py）：发了哪条、发布后几个时间点的数、复盘定下来要改的那件事。都在本机，不联网、不登录平台"""
        act = str(action or "list").strip().lower()
        L, T = studio_ledger, studio_topics
        try:
            if act == "log":
                if topic_id:
                    try:
                        T.get(topic_id)   # 编号不对先报，不把错的编号写进账本
                    except T.TopicError as e:
                        raise SkillError(str(e))
                rec = L.log_work(title=title or "", platform=platform or "", duration_s=duration_s, published_at=published_at,
                                 url=url or "", series=series or "", tags=tags, topic_id=topic_id or "", case_dir=case_dir or "",
                                 work=work)
                res = {"ok": True, "work": L.brief(rec), "existing": bool(rec.get("existing")), "path": str(L._path())}
                linked = rec.get("topic_id")
                if linked and rec.get("topic_linked"):
                    try:
                        T.set_status(linked, "published", work_id=rec["id"])
                    except Exception as e:   # noqa: BLE001  账本已经记下了：选题库这一步没成只提醒
                        res["warning"] = f"作品记下了，选题卡没标上「发了」：{e}"
                nxt = ("记下了。发布后 24 小时、72 小时、7 天各读一次后台的数：publish_ledger(action=\"snapshot\", work=\"%s\", "
                       "window=\"24h\", metrics={…})，再调 review_performance。" % rec["id"])
                if not rec.get("duration_s"):
                    nxt += "还没记时长（duration_s，成片多少秒）：复盘要按同长度的片比，补上。"
                if not linked and not rec.get("existing"):
                    pick = T.current_pick()
                    if pick:
                        nxt += ("选题库里定了要做的是「%s」：这条就是它的话，带 work=\"%s\"、topic_id=\"%s\" 再调一次 log 对上。"
                                % (str(pick.get("one_thing") or "")[:40], rec["id"], pick["id"]))
                res["next"] = nxt
                return res
            if act == "snapshot":
                if not isinstance(metrics, dict) or not metrics:
                    raise SkillError("publish_ledger(action=\"snapshot\") 缺少参数 metrics：后台读到的数，如 {\"播放\": \"1.2万\", "
                                     "\"2秒跳出率\": \"33%\", \"5秒完播率\": 55, \"平均播放时长\": \"0:51\", \"点赞\": 300, "
                                     "\"收藏\": 80, \"评论\": 12, \"分享\": 20, \"涨粉\": 15, \"主页访问\": 60}")
                out = L.add_snapshot(work, window or "", metrics, retention=retention)
                rec = out["work"]
                res = {"ok": True, "work": L.brief(rec), "window": out["window"],
                       "metrics": {L.METRIC_NAMES.get(k, k): v for k, v in out["metrics"].items()},
                       "ignored": out["ignored"],
                       "next": "数记下了（metrics 是照我的理解读出来的，念给创作者对一遍）。调 review_performance(work=\"%s\") 看哪一关走的人多。" % rec["id"]}
                if out["ignored"]:
                    res["next"] += "ignored 这几项没认出来，没记。"
                if out.get("suspicious"):
                    res["warning"] = "；".join(out["suspicious"])
                return res
            if act == "list":
                works = [L.brief(w) for w in L.list_works(limit=int(limit or 20))]
                res = {"ok": True, "works": works, "due": L.due(), "last_review": L.last_review(), "path": str(L._path())}
                if L.damaged_note():
                    res["warning"] = L.damaged_note()
                if not works:
                    res["next"] = "账本是空的：每发一条调 publish_ledger(action=\"log\", title=…, platform=…, duration_s=…) 记一条。"
                elif res["due"]:
                    res["next"] = "due 里的片到了该读数的时间：问创作者要后台的数，记 snapshot。"
                return res
            if act == "get":
                rec = L.get(work)
                return {"ok": True, "work": rec, "carried_from": L.carried_from(rec["id"])}
            if act == "summary":
                return {"ok": True} | L.summary() | {
                    "next": "这里只有加减乘除，没有好坏的判断：lines 能照念；要看一条片卡在哪一关调 review_performance。"}
            if act == "conclude":
                rec = L.conclude(work, next_change or "")
                return {"ok": True, "work": L.brief(rec), "next_change": rec["next_change"],
                        "next": "记下了。下一期 interview(action=\"start\") 的确认题和 check_topic() 都会带上这一句；一期只改这一件事。"}
            if act == "remove":
                if not work:
                    raise SkillError("publish_ledger(action=\"remove\") 缺少参数 work：作品编号或标题（删之前跟创作者确认）")
                rec = L.remove(work)
                return {"ok": True, "removed": L.brief(rec)}
            raise SkillError(f"publish_ledger 没有 action={action!r}：可选 log / snapshot / list / get / summary / conclude / remove")
        except L.LedgerError as e:
            raise SkillError(str(e))

    def review_performance(self, work=None, window=None, metrics=None, retention=None):
        """数据复盘：账本里一条片的数按四关看位置（云端判）。发到云端的只有时长和数字（这条的、用来比的几条的），没有标题、稿子、链接"""
        L = studio_ledger
        try:
            odd = []
            if metrics not in (None, "", {}):
                if not isinstance(metrics, dict):
                    raise SkillError("metrics 要是一个对象：{\"播放\": 1200, \"5秒完播率\": \"44%\", …}（把后台的数一项项填进来，不要整段贴）")
                if not window:
                    raise SkillError("带了 metrics 就要带 window：这是发布后多久读的数（24h / 72h / 7d）")
                odd = L.add_snapshot(work, window, metrics, retention=retention).get("suspicious") or []
            elif retention not in (None, "", []):
                L.add_retention(work, window, retention)
            payload, rec, win, mixed = L.diagnose_payload(work, window)
            res = studio_diagnose_performance(payload)
            if not isinstance(res, dict):
                return res
            L.record_diagnosis(rec["id"], win, res)
            res["work"] = {"id": rec["id"], "title": rec.get("title"), "platform": rec.get("platform"), "duration_s": rec.get("duration_s")}
            res["window"] = win
            prev = L.carried_from(rec["id"])
            if prev:
                res["carried_from"] = prev
                res.setdefault("notes", []).append(
                    f"这条是照上期复盘做的（《{prev.get('work')}》定的「{prev.get('next_change')}」）：先看那一关这次动了没有")
            if mixed:
                res.setdefault("notes", []).append("拿来比的片里有读数时间点不一样的（有的没有这个时间点的数，用了最近的一次）：位置只作参考")
            if odd:
                res.setdefault("notes", []).extend(odd)
            if res.get("weakest") and rec.get("topic_id"):
                res["topic_id"] = rec["topic_id"]
            return res
        except L.LedgerError as e:
            raise SkillError(str(e))

    def _out_dir(self, out_dir, kind, label=""):
        """给了 out_dir 就用它；没给就在工作区（studio/workspace.py）的 kind 下新建一个目录（R-7）"""
        if out_dir:
            return Path(out_dir).expanduser().resolve()
        return studio_workspace.new_output_dir(kind, label, getattr(self, "workspace", None))

    def _out_file(self, out_path, kind, stem, suffix):
        if out_path:
            return Path(out_path).expanduser().resolve()
        return studio_workspace.new_output_file(kind, stem, suffix, getattr(self, "workspace", None))

    @staticmethod
    def _where(res, path, key="out_dir"):
        """结果里写明东西放在哪（没给 out_dir 时 agent 要靠它告诉用户）"""
        if isinstance(res, dict):
            res.setdefault(key, str(path))
        return res

    def _preview_in_editor(self, res, open_in_editor=None):
        """出片后让创作者在 mediarcut 里预览生成的 .fcproj（create_video / render_engine_a / render_engine_s 共用）。
        open_in_editor：True 一定打开（没连编辑器就起桌面版）；False 不打开；None（默认）已经连着桌面版时才自动打开。
        结果里写 editor_project（要打开的那一份：多个画幅取 16x9，只有竖版就取 9x16）和 opened_in_editor；
        没打开时 editor_hint 说清楚怎么开，打不开的原因写进 open_editor_note。"""
        raw = res.get("fcprojs") or res.get("fcproj")
        found = {"main": raw} if isinstance(raw, str) else (raw if isinstance(raw, dict) else {})
        found = {k: v for k, v in found.items() if v}
        pick = found.get("16x9") or found.get("main") or next(iter(found.values()), None)
        if not pick:
            if open_in_editor:
                res["opened_in_editor"] = False
                res["open_editor_note"] = "这次出片没有生成 .fcproj 工程（编辑器命令行没装或导出出错了），没有可以在 mediarcut 里预览的工程"
            return res
        res["editor_project"] = pick
        want = self.bridge if open_in_editor is None else bool(open_in_editor)
        if not want:
            res["opened_in_editor"] = False
            res["editor_hint"] = f"要在 mediarcut 里预览：调 open_project(path=\"{pick}\")，或者下次出片带 open_in_editor=true"
            return res
        try:
            self.open_project(pick)
            res["opened_in_editor"] = True
        except Exception as exc:
            res["opened_in_editor"] = False
            res["open_editor_note"] = str(exc)
        return res

    def create_video(self, spec=None, out_dir=None, concurrency=3, open_in_editor=None, return_image=True, spec_path=None,
                     interview_id=None):
        spec_obj = studio_coerce_spec(spec, spec_path)
        gate_dir = Path(spec_path).parent if spec_path else (Path(out_dir) if out_dir else None)
        blocked, iv = self._render_gate(gate_dir, interview_id, "create_video", Path(spec_path).name if spec_path else "draft_spec")
        if blocked:
            return blocked
        od = self._out_dir(out_dir, "videos", spec_obj.get("title", ""))
        res = self._where(studio_create_video(spec_obj, od, concurrency=int(concurrency or 3)), od)
        self._preview_in_editor(res, open_in_editor)
        img_attach = res.get("contact_sheet_jpg") or res.get("contact_sheet")
        if return_image and img_attach:
            res["_image"] = img_attach
        ratio = str(spec_obj.get("ratio") or "")
        return self._after_render(res, iv, [ratio] if ratio else ["成片"])

    def configure_brand(
        self,
        action="get",
        channel_name=None,
        slogan=None,
        identity_line=None,
        use_identity_line=None,
        theme=None,
        accent_hex=None,
        panel_tone=None,
        cta_buttons=None,
    ):
        from studio import brand as studio_brand

        act = str(action or "get").strip().lower()
        if act == "reset":
            return studio_brand.save_brand_profile(reset=True)
        if act == "get" and all(
            v is None for v in (channel_name, slogan, identity_line, use_identity_line, theme, accent_hex, panel_tone, cta_buttons)
        ):
            cur = studio_brand.load_brand_profile()
            if cur and cur.get("confirmed"):
                return {
                    "ok": True,
                    "configured": True,
                    "path": str(studio_brand.profile_path()),
                    "profile": cur,
                    "available_themes": studio_brand.list_theme_options(),
                }
            return {
                "ok": True,
                "configured": False,
                "path": str(studio_brand.profile_path()),
                **studio_brand.brand_confirm_payload(cur),
            }
        return studio_brand.save_brand_profile(
            channel_name=channel_name,
            slogan=slogan,
            identity_line=identity_line,
            use_identity_line=use_identity_line,
            theme=theme,
            accent_hex=accent_hex,
            panel_tone=panel_tone,
            cta_buttons=cta_buttons,
        )

    def list_engine_s_components(self, family=None, query=None, limit=100):
        from studio import brain_client, brand as studio_brand
        try:
            res = brain_client.list_engine_s_components(family=family, query=query, limit=int(limit or 100))
        except Exception as exc:
            res = {"ok": False, "error": str(exc), "components": [], "component_count": 0}
        comps = list(res.get("components") or [])
        out = {
            "ok": bool(res.get("ok", True)),
            "engine": "engine_s",
            "version": res.get("version") or "1.4",
            "themes": studio_brand.list_theme_options(),
            "custom_accent_supported": True,
            "component_count": int(res.get("component_count", len(comps))),
            "total": int(res.get("total", len(comps))),
            "components": comps,
        }
        if "cloud_connected" in res:
            out["cloud_connected"] = res["cloud_connected"]
        if res.get("note"):
            out["note"] = res["note"]
        if res.get("error"):
            out["error"] = res["error"]
        return out

    def render_engine_s(
        self,
        case_dir,
        spec_file="engine_s_spec.json",
        ratios=None,
        out_dir=None,
        name="engine_s",
        concurrency=3,
        brand=None,
        offline_assets=False,
        run_qa=True,
        reuse_stages=False,
        return_image=True,
        open_in_editor=None,
        interview_id=None,
    ):
        from studio.brand import BrandConfirmRequired
        from studio.engines.engine_s import render_engine_s as run_engine_s

        blocked, iv = self._render_gate(case_dir, interview_id, "render_engine_s", spec_file)
        if blocked:
            return blocked
        brief = (((iv or {}).get("stages") or {}).get("brief") or {}).get("brief") or {}
        ratio_list = [str(r).strip() for r in (ratios or brief.get("ratios") or ["16x9", "9x16"]) if str(r).strip()]
        try:
            res = run_engine_s(
                case_dir,
                spec_file=spec_file,
                ratios=ratio_list,
                out_dir=out_dir,
                name=name,
                concurrency=int(concurrency or 3),
                offline_assets=bool(offline_assets),
                run_qa=bool(run_qa),
                reuse_stages=bool(reuse_stages),
                brand=brand if isinstance(brand, dict) else None,
                require_brand_confirm=True,
            )
        except BrandConfirmRequired as exc:
            return {"ok": False, **exc.payload}
        self._preview_in_editor(res, open_in_editor)
        self._after_render(res, iv, ratio_list)
        grids = res.get("review_grids") or {}
        img_attach = grids.get("16x9") or grids.get("9x16")
        if return_image and img_attach:
            res["_image"] = img_attach
        return res

    def list_engine_a_templates(self, family=None, query=None, limit=100):
        from studio import brain_client, brand as studio_brand
        try:
            res = brain_client.list_engine_a_templates(family=family, query=query, limit=int(limit or 100))
        except Exception as exc:
            res = {"ok": False, "error": str(exc), "templates": [], "template_count": 0}
        tpls = list(res.get("templates") or [])
        out = {
            "ok": bool(res.get("ok", True)),
            "engine": "engine_a",
            "version": res.get("version") or "v6.16",
            "themes": studio_brand.list_theme_options(),
            "custom_accent_supported": True,
            "template_count": int(res.get("template_count", len(tpls))),
            "total": int(res.get("total", len(tpls))),
            "templates": tpls,
        }
        if "cloud_connected" in res:
            out["cloud_connected"] = res["cloud_connected"]
        if res.get("note"):
            out["note"] = res["note"]
        if res.get("error"):
            out["error"] = res["error"]
        return out

    def render_engine_a(
        self,
        case_dir,
        spec_file="engine_a_spec.json",
        ratios=None,
        out_dir=None,
        name="final",
        concurrency=3,
        brand=None,
        run_qa=True,
        return_image=True,
        open_in_editor=None,
        interview_id=None,
    ):
        from studio.brand import BrandConfirmRequired
        from studio.engines.engine_a import ClipsShort, render_engine_a as run_engine_a

        blocked, iv = self._render_gate(case_dir, interview_id, "render_engine_a", spec_file)
        if blocked:
            return blocked
        brief = (((iv or {}).get("stages") or {}).get("brief") or {}).get("brief") or {}
        ratio_list = [str(r).strip() for r in (ratios or brief.get("ratios") or ["16x9", "9x16"]) if str(r).strip()]
        try:
            res = run_engine_a(
                case_dir,
                spec_file=spec_file,
                ratios=ratio_list,
                out_dir=out_dir,
                name=name,
                concurrency=int(concurrency or 3),
                brand=brand if isinstance(brand, dict) else None,
                require_brand_confirm=True,
                run_qa=bool(run_qa),
            )
        except BrandConfirmRequired as exc:
            return {"ok": False, **exc.payload}
        except ClipsShort as exc:
            # 素材不够是创作者那边要补的东西，不当成 mediar 出错
            return {
                "ok": False, "code": "clips_short", "ratio": exc.ratio, "clips_used": exc.used, "clips_total": exc.total,
                "need_clip_s": exc.need_s,
                "error": (f"[clips_short] 实拍素材不够：引擎 A 每个实拍镜头要用一条没用过的素材，{exc.ratio} 这一版用到第 {exc.used + 1} 个镜头时，"
                          f"clips.json 里的 {exc.total} 条都用过了或不够长。下一步：问创作者再给几条实拍（每条至少 {exc.need_s} 秒），"
                          "加进 case_dir 的 clips.json 再出片；或者改用 plan_video 默认的逐词导演（素材少也能出）"),
            }
        self._preview_in_editor(res, open_in_editor)
        self._after_render(res, iv, ratio_list)
        grids = res.get("review_grids") or {}
        img_attach = grids.get("16x9") or grids.get("9x16")
        if return_image and img_attach:
            res["_image"] = img_attach
        return res

    def preview_video_frames(self, spec=None, spec_path=None, out_dir=None, timestamps=None, max_frames=9, return_image=True):
        spec_obj = studio_coerce_spec(spec, spec_path)
        od = self._out_dir(out_dir, "previews", spec_obj.get("title", "preview"))
        res = self._where(
            studio_render_preview_frames(
                spec_obj, od, timestamps=timestamps, max_frames=int(max_frames or 9)
            ),
            od,
        )
        img_attach = res.get("preview_sheet_jpg") or res.get("preview_sheet")
        if return_image and img_attach:
            res["_image"] = img_attach
        return res

    def rerender_scene(self, project_dir, scene_id, updates, return_image=True):
        res = studio_rerender_scene(Path(project_dir), str(scene_id), updates or {})
        img_attach = res.get("contact_sheet_jpg") or res.get("contact_sheet")
        if return_image and img_attach:
            res["_image"] = img_attach
        return res

    def review_video(self, video_path, manifest_path=None, out_grid=None, return_image=True, ocr_frames=True):
        res = studio_review_video(
            Path(video_path),
            manifest_path=Path(manifest_path) if manifest_path else None,
            out_grid=Path(out_grid) if out_grid else None,
            ocr_frames=bool(ocr_frames),
        )
        img_attach = res.get("contact_sheet_jpg") or res.get("contact_sheet")
        if return_image and img_attach:
            res["_image"] = img_attach
        return res

    def mix_audio(self, out_path, duration_s, voice_path=None, bgm_path=None, bgm_mood="apple_clean",
                  bgm_rel_db=-16.5, sfx_events=None, sfx_gain_db=-12.0, lufs_target=-15.7):
        op = self._out_file(out_path, "audio", "mix", ".wav")
        return self._where(mix_studio_audio(
            op,
            float(duration_s),
            voice_path=Path(voice_path) if voice_path else None,
            bgm_path=Path(bgm_path) if bgm_path else None,
            bgm_mood=bgm_mood or "apple_clean",
            bgm_rel_db=float(bgm_rel_db if bgm_rel_db is not None else -16.5),
            sfx_events=sfx_events,
            sfx_gain_db=float(sfx_gain_db if sfx_gain_db is not None else -12.0),
            lufs_target=float(lufs_target if lufs_target is not None else -15.7),
        ), op, "out_path")

    def _research_python(self):
        """拆参考视频用哪个 Python 起 studio/research/launch.py：返回 (python, site 目录或 "-", 环境变量, 来源)。
        找法在 studio/transcribe.py 的 research_python（口播转写用同一套）；都没有报 [research_deps_missing]。"""
        from studio import transcribe as studio_transcribe
        try:
            return studio_transcribe.research_python()
        except studio_transcribe.ResearchUnavailable as e:
            rr = {"ok": False, "code": e.code, "reason": e.reason}
        if rr.get("code") == "python":
            raise SkillError(f"[research_deps_missing] 拆参考视频扩展装了，但现在用不了：{rr['reason']}。"
                             " 下一步：告诉创作者用 mediar 自带的 Python 起 mediar（mediar mcp install 写的配置就是），"
                             "或者设 MEDIAR_RESEARCH_PYTHON 指向自己装了 faster-whisper 的 Python")
        if rr.get("code") == "vc_runtime":
            raise SkillError(f"[research_deps_missing] 拆参考视频扩展装了，但现在用不了：{rr['reason']}"
                             " 下一步：把这句话告诉创作者，等他自己装好 VC++ 运行库再重做这一步；不要替他下载安装")
        if rr.get("code") == "unsupported":
            raise SkillError(f"[research_deps_missing] {rr['reason']}。 下一步：告诉创作者这台电脑上现在拆不了参考视频"
                             "（可以设 MEDIAR_RESEARCH_PYTHON 指向自己装了 numpy、Pillow、faster-whisper 的 Python）")
        try:
            what = studio_ext.summary("research")
        except studio_ext.ExtensionError:
            what = "Python 包 + 语音识别模型，约 550 MB"
        raise SkillError(f"[research_deps_missing] 拆参考视频要先装「拆参考视频」扩展（{what}，从 PyPI 和 Hugging Face 下，"
                         "都是开源许可，核对过校验值再装）。 下一步：问创作者要不要现在装；同意后调 "
                         "mediar_runtime(action=\"install\", component=\"research\")，再调 mediar_runtime(action=\"wait\") 等装完，"
                         "然后重做这一步（创作者也可以自己在终端里跑 mediar ext install research）")

    def dissect_reference_video(self, video_path, out_dir=None, creator="", vertical="", max_s=180.0,
                                return_image=True, timeout_s=900.0):
        vp = Path(video_path).expanduser().resolve()
        if not vp.is_file():
            raise SkillError(f"参考视频不存在：{vp}")
        missing = [n for n, f in (("ffmpeg", studio_runtime.resolve_ffmpeg), ("ffprobe", studio_runtime.resolve_ffprobe)) if not f()]
        if missing:   # 不然拆到一半在 dissect.py 里报找不到文件的 Python 报错
            raise SkillError(f"[ffmpeg_missing] 拆参考视频要用 {'、'.join(missing)} 解码和测量，这台电脑上没找到。"
                             " 下一步：告诉创作者装一个带 ffprobe 的 ffmpeg（macOS 可以 brew install ffmpeg），"
                             "或者设 MEDIAR_FFMPEG_BIN、MEDIAR_FFPROBE_BIN 指向已有的；mediar runtime list 里 ffmpeg 能装时也可以装它")
        # 不给 out_dir 时放工作区的 research/（R-7），不往创作者的参考视频旁边写
        od = self._out_dir(out_dir, "research", vp.stem)
        od.mkdir(parents=True, exist_ok=True)
        launcher = Path(__file__).resolve().parents[1] / "studio" / "research" / "launch.py"
        py_bin, site_dir, env, py_source = self._research_python()
        cmd = [
            # 扩展：-I 只认扩展的 site 目录；自己的 Python 不加 -I（包可能装在用户目录的 site-packages）
            py_bin, "-B", *(["-I"] if site_dir != "-" else []), "-X", "utf8", str(launcher), site_dir, str(vp),
            "--out", str(od),
            "--creator", str(creator or ""),
            "--vertical", str(vertical or ""),
            "--max-s", str(float(max_s or 180.0)),
        ]
        try:
            timeout_s = float(timeout_s or 900.0)
        except (TypeError, ValueError):
            raise SkillError("参考视频拆解的 timeout_s 必须是秒数") from None
        if timeout_s < 30.0:
            raise SkillError("参考视频拆解的 timeout_s 不能小于 30 秒")
        try:
            r = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
                timeout=timeout_s,
            )
        except subprocess.TimeoutExpired as exc:
            raise SkillError(
                f"[research_timeout] 参考视频拆解超过 {timeout_s:.0f} 秒，已停止本次任务。"
                f" 研究目录保留在 {od}，可以降低 max_s 或提高 timeout_s 后重试"
            ) from exc
        if r.returncode != 0:
            raise SkillError(f"参考视频拆解失败（exit {r.returncode}）：{(r.stderr or r.stdout)[-600:]}")
        fjson = od / "forensics.json"
        data = json.loads(fjson.read_text(encoding="utf-8"))
        is_v = data.get("meta", {}).get("orientation") == "vertical_9x16"
        data["ok"] = True
        data["research_python"] = {"source": py_source, "python": py_bin}
        data["recommended_mediar_mapping"] = {
            "platform": "douyin" if is_v else "bilibili",
            "ratio": "9x16" if is_v else "16x9",
            "caption_style": "douyin_stroke" if is_v else "clean_cinema",
            "target_asl_s": data.get("cuts", {}).get("asl_median_s"),
            "target_lufs": data.get("audio", {}).get("lufs"),
            "target_bgm_rel_db": data.get("audio", {}).get("bgm_under_voice_db"),
            "target_clause_chars": data.get("transcript", {}).get("clauses", {}).get("median_chars"),
        }
        # 反推蓝图（匹配的 Playbook、调色、字幕风格、目标响度、draft_spec 模板）直接放进结果，agent 不用再去调 Python 函数
        try:
            from studio.research.blueprint import dissect_to_blueprint
            data["blueprint"] = dissect_to_blueprint(data)
        except Exception as e:  # 蓝图是附带的：拆解结果本身已经写好，未激活云服务或失败时只附说明
            msg = str(e).replace("[login_required]", "").replace("[no_active_entitlement]", "").strip()
            data["blueprint_note"] = msg or f"{type(e).__name__}: {e}"
        sheet = (data.get("sheets") or {}).get("opening_0_15s")
        if return_image and sheet and os.path.isfile(sheet):
            data["_image"] = sheet
        return self._where(data, od)

    def prepare_user_footage(
        self,
        inputs=None,
        script_text=None,
        trim_silences=True,
        noise_db=-32.0,
        min_silence_s=0.25,
        run_asr=True,
    ):
        from studio.footage_intake import prepare_user_footage as _prep

        items = inputs if isinstance(inputs, list) else ([inputs] if inputs else [])
        return _prep(
            items,
            script_text=script_text,
            trim_silences=bool(trim_silences),
            noise_db=float(noise_db if noise_db is not None else -32.0),
            min_silence_s=float(min_silence_s if min_silence_s is not None else 0.25),
            run_asr=bool(run_asr),
        )

    def create_cover(
        self, out_dir, theme_lines, hook_lines=None, bg_media=None, bg_media_vertical=None,
        bg_frame_s=None, ratios=None, mode="long", cover_theme="viral_yellow", kicker="",
        title="", series=None, face_box=None, anchor_x=0.5, anchor_y=0.5,
        ab_minimal=False, banned_terms=None, platforms=None, file_prefix=None, return_image=True,
    ):
        lines = theme_lines if isinstance(theme_lines, list) else [str(theme_lines)]
        od = self._out_dir(out_dir, "covers", title or "".join(str(x) for x in lines))
        res = studio_render_cover_pack(
            out_dir=od,
            theme_lines=lines,
            hook_lines=hook_lines if isinstance(hook_lines, list) else ([str(hook_lines)] if hook_lines else ()),
            bg_media=bg_media,
            bg_media_vertical=bg_media_vertical,
            bg_frame_s=float(bg_frame_s) if bg_frame_s is not None else None,
            ratios=ratios,
            mode=mode or "long",
            cover_theme=cover_theme or "viral_yellow",
            kicker=kicker or "",
            title=title or "",
            series=series,
            face_box=face_box,
            anchor_x=float(anchor_x if anchor_x is not None else 0.5),
            anchor_y=float(anchor_y if anchor_y is not None else 0.5),
            ab_minimal=bool(ab_minimal),
            banned_terms=banned_terms,
            platforms=platforms,
            file_prefix=file_prefix,
        )
        self._where(res, od)
        if return_image and res.get("audit_sheet"):
            res["_image"] = res["audit_sheet"]
        return res

    def check_cover(
        self, theme="", hook="", extra=None, title="", mode="long", images=None,
        series=None, ab_minimal=False, banned_terms=None, platforms=None,
    ):
        return studio_check_cover(
            theme=theme or "",
            hook=hook or "",
            extra=extra,
            title=title or "",
            mode=mode or "long",
            images=images,
            series=series,
            ab_minimal=bool(ab_minimal),
            banned_terms=banned_terms,
            platforms=platforms,
        )

    def create_publish_pack(self, titles, description="", tags=None, pinned_comment=None, collection="", chapters=None,
                            platforms=None, aigc=None, finance=None, covers=None, per_platform=None, out_dir=None):
        """发布包（studio/publish/pack.py，决策记录 #134）：六个平台要填的文字和要核对的事，写进工作区的 publish/；不上传、不发布"""
        first = titles[0] if isinstance(titles, list) and titles else titles
        od = self._out_dir(out_dir, "publish", str(first or "")[:40])
        try:
            return studio_build_publish_pack(
                titles=titles, out_dir=od, description=description if description is not None else "", tags=tags,
                pinned_comment=pinned_comment, collection=collection or "", chapters=chapters, platforms=platforms,
                aigc=aigc, finance=finance, covers=covers, per_platform=per_platform)
        except ValueError:
            if not out_dir:   # 参数不对：工作区里刚建的空目录不留
                try:
                    od.rmdir()
                except OSError:
                    pass
            raise

    def list_providers(self):
        return studio_inspect_providers()

    def configure_providers(self, tts=None, avatar=None, config_path=None, image=None):
        return studio_save_provider_config(
            tts=tts,
            avatar=avatar,
            image=image,
            config_path=Path(config_path) if config_path else None,
        )

    def synthesize_voice(
        self, out_path, text="", segments=None, provider_config=None,
        speed=1.0, language="zh", gap_s=0.16, target_duration_s=None,
    ):
        op = self._out_file(out_path, "audio", "voice", ".wav")
        with _provider_errors("配音"):
            res = studio_synthesize_voice(
                out_path=op,
                text=text or "",
                segments=segments,
                provider_config=provider_config,
                speed=float(speed if speed is not None else 1.0),
                target_duration_s=float(target_duration_s) if target_duration_s else None,
                language=language or "zh",
                gap_s=float(gap_s if gap_s is not None else 0.16),
            )
        return self._where(res, op, "out_path")

    def generate_illustrations(self, items, accept_quote=None, out_dir=None, accent="", provider_config=None):
        """示意图（studio/illustrations.py）：先核对、报价；创作者同意了（accept_quote）才生成、扣费。"""
        from studio.providers.image import ImageProviderError
        try:
            res = studio_illustrations.generate(
                items or [], accept_quote=accept_quote, accent=accent or "", provider_config=provider_config,
                out_dir=lambda: self._out_dir(out_dir, "media", "示意图"))
        except (studio_illustrations.IllustrationError, ImageProviderError) as e:
            raise SkillError(str(e)) from e
        return res

    def generate_avatar(
        self, out_path, audio_path=None, audio_url=None, text="", ratio="16x9",
        case_id="", expected_duration_s=None, speed=1.0, provider_config=None,
    ):
        op = self._out_file(out_path, "avatar", "avatar", ".mp4")
        with _provider_errors("数字人"):
            res = studio_generate_avatar(
                out_path=op,
                audio_path=audio_path,
                audio_url=audio_url,
                text=text or "",
                ratio=ratio or "16x9",
                case_id=case_id or "",
                expected_duration_s=float(expected_duration_s) if expected_duration_s is not None else None,
                speed=float(speed if speed is not None else 1.0),
                provider_config=provider_config,
            )
        return self._where(res, op, "out_path")

    # ------------------------------------------------ mediar 账号（开发文档 J-1）

    def _auth_mode(self):
        return getattr(self, "launch_mode", None) or "mcp"

    def _commercial(self):
        """全部产品形态（standalone / jarvis / mcp）在未配 Hub 会话时，加载 WUKON-LIC 云服务授权协议层。"""
        if os.environ.get("MEDIAR_DISABLE_COMMERCIAL") == "1" or os.environ.get("MEDIAR_HUB") or studio_session.load_session():
            return None
        try:
            import importlib
            mod_c = importlib.import_module("studio.auth.wukon_license")
            mod_p = importlib.import_module("studio.auth.license_portal")
            return mod_c, mod_p
        except ImportError:
            return None

    def _partner_llm(self):
        """加载贾维斯算力桥接协议层（透传脱敏后的已登录/未登录状态至设置页）。"""
        if os.environ.get("MEDIAR_DISABLE_COMMERCIAL") == "1":
            return None
        try:
            import importlib
            return importlib.import_module("studio.auth.jarvis_compute")
        except ImportError:
            return None

    def write_account(self, denial=None):
        """设置页「mediar 账号」读的状态（integrations/urjarvis/client/client.js，开发文档 S-4 的客户端一半）：
        写 <记录目录>/account.json。不含令牌、不含一次性链接：只有连没连、账号名、套餐、授权到期和离线还能用到几时、
        账号中心的普通网址、正在等浏览器确认的网址和验证码、上一次被拒时对创作者说的话。不联网；写不下不影响工具"""
        if not self.log_dir:
            return
        mode = self._auth_mode()
        if denial is not None:
            self._last_denial = {"code": denial.get("code"), "say": denial.get("say"), "at": int(time.time())}
        comm = self._commercial()
        pmod = self._partner_llm()
        if comm is not None:
            try:
                cst = comm[0].status()
            except Exception:
                return
            if cst.get("entitled"):
                self._last_denial = None
            out = dict(cst)
            out.update({
                "updated": int(time.time()),
                "mode": mode,
                "where": studio_gate.MODE_WHERE.get(mode, ""),
                "enforce": bool(getattr(self, "enforce_auth", False)),
                "last_denial": getattr(self, "_last_denial", None),
            })
            if pmod is not None:
                try:
                    out["partner_llm"] = pmod.status()
                except Exception:
                    pass
            try:
                os.makedirs(self.log_dir, exist_ok=True)
                path = os.path.join(self.log_dir, "account.json")
                with open(path + ".tmp", "w", encoding="utf-8", newline="\n") as f:
                    json.dump(out, f, ensure_ascii=False)
                os.replace(path + ".tmp", path)
            except OSError:
                pass
            return
        try:
            st = studio_session.status(mode)
        except (OSError, ValueError, KeyError):
            return
        if st["entitled"]:
            self._last_denial = None
        hub = st["hub"] or studio_session.default_hub() or None
        out = {"updated": int(time.time()), "mode": mode, "where": studio_gate.MODE_WHERE.get(mode, ""),
               "enforce": bool(getattr(self, "enforce_auth", False)), "connected": st["logged_in"], "user": st["user"], "hub": hub,
               "account_center": hub.rstrip("/") + "/account" if hub else None, "entitled": st["entitled"], "plan": st["plan"],
               "plan_name": studio_gate.PLAN_NAMES.get(st["plan"] or "", st["plan"]), "lease_exp": st["lease_exp"],
               "offline_until": st.get("offline_grace_until"), "reason": st["reason"],
               "subscription_expires_at": st.get("subscription_expires_at"), "renew_days": st.get("renew_days"),
               "last_denial": getattr(self, "_last_denial", None)}
        w = getattr(self, "_wallet", None)   # watch_account 在后台查的，这里不联网
        if st["logged_in"] and w and w.get("user") == st["user"] and (not hub or str(w.get("hub") or "").rstrip("/") == hub.rstrip("/")):
            out["wallet"] = {k: w.get(k) for k in ("total_cny", "available_cny", "held_cny", "checked_at")}
        cur = getattr(self, "_device_login", None)
        if cur is not None and cur.state == "pending":
            d = cur.describe()
            out["pending"] = {"verification_url": d["verification_url"], "user_code": d["user_code"], "expires_at": int(time.time()) + d["expires_in"]}
        elif not st["logged_in"]:
            other = studio_session.load_pending()   # 别处起的登录（形态 1 的壳在对话前起的）
            if other and (not hub or str(other.get("hub") or "").rstrip("/") == hub.rstrip("/")):
                out["pending"] = {k: other.get(k) for k in ("verification_url", "user_code", "expires_at")}
        if pmod is not None:
            try:
                out["partner_llm"] = pmod.status()
            except Exception:
                pass
        try:
            os.makedirs(self.log_dir, exist_ok=True)
            path = os.path.join(self.log_dir, "account.json")
            with open(path + ".tmp", "w", encoding="utf-8", newline="\n") as f:
                json.dump(out, f, ensure_ascii=False)
            os.replace(path + ".tmp", path)
        except OSError:
            pass

    def watch_account(self, interval_s=2.0, wallet_every_s=30.0):
        """登录状态的文件（会话、租约、等确认）被别的进程改了（形态 1 的壳起的登录、命令行登录或退出），
        就重写 account.json，设置页不用等下一次调工具才变。只看文件的修改时间。
        登录着的时候另外每 wallet_every_s 秒（登录状态一变当场）查一次 Hub 钱包的余额（S-8：形态 1 的对话扣的就是它），
        变了也重写；登录着而本机没有能用的租约时顺带去 Hub 续一次（创作者在账号中心付完钱，设置页不用等下一次调收费工具
        才显示开通了）。联网都在这个后台线程里，工具调用不等网络。"""
        if not self.log_dir or getattr(self, "_account_watch", None):
            return
        paths = [studio_session.session_path(), studio_session.pending_path(), studio_session.default_lease_path()]
        comm = self._commercial()
        if comm is not None:
            paths.append(comm[0].state_path())
        pmod = self._partner_llm()
        if pmod is not None:
            paths.append(pmod.state_path())

        def stamp():
            out = []
            for p in paths:
                try:
                    out.append(p.stat().st_mtime_ns)
                except OSError:
                    out.append(0)
            return out

        def wallet(force):
            if self._commercial() is not None:
                if not force and time.monotonic() - getattr(self, "_wallet_at", -1e9) < wallet_every_s:
                    return False
                self._wallet_at = time.monotonic()
                try:
                    self._commercial()[0].refresh_if_due(background=True)
                except Exception:
                    pass
                return False
            if not force and time.monotonic() - getattr(self, "_wallet_at", -1e9) < wallet_every_s:
                return False
            self._wallet_at = time.monotonic()
            try:
                if studio_session.load_session() and not studio_session.status(self._auth_mode())["entitled"]:
                    # 换到租约就改了租约文件，下一轮重写；background：不占收费调用前那次「当场续」的最小间隔
                    studio_session.ensure_fresh(self._auth_mode(), wait=True, background=True)
            except (OSError, ValueError, KeyError):
                pass
            w = studio_session.wallet_balance()
            if w is not None:
                w["checked_at"] = int(time.time())
            old = getattr(self, "_wallet", None)
            same = (old is None) == (w is None) and (w is None or all(old.get(k) == w.get(k) for k in ("hub", "user", "available_cny", "held_cny")))
            self._wallet = w
            return not same

        def loop():
            last = stamp()
            if wallet(True):
                self.write_account()
            while True:
                time.sleep(interval_s)
                now = stamp()
                changed = now != last
                last = now
                if wallet(changed) or changed:
                    self.write_account()

        self._account_watch = threading.Thread(target=loop, daemon=True, name="mediar-account-watch")
        self._account_watch.start()

    def check_entitlement(self, tool):
        """收费工具调之前：本机租约有效就放行（快到期时后台续）；无效时，登录着就当场续一次再看（刚付完钱的情况），
        还不行就报错。报错是「[code] 对创作者说的话 下一步：给 agent 的操作」（studio/auth/gate.py），
        卡片和 agent 按 code 分支：login_required 要连接或重连；no_active_entitlement 没有能用的订阅；
        lease_expired 离线太久；hub_unreachable 这次没能从 Hub 拿到授权。"""
        mode = self._auth_mode()
        comm = self._commercial()
        if comm is not None:
            from studio.auth import GATED_PRODUCTION_TOOLS as _GATED
            if tool not in _GATED:
                return
            ok_c, denial_c = comm[0].check_tool_access(tool)
            if ok_c:
                if getattr(self, "_last_denial", None):
                    self.write_account()
                return
            self.write_account(denial=denial_c)
            raise SkillError(studio_gate.error_text(denial_c))
        ok_ent, _ = studio_check_entitlement(tool, mode=mode, enforce=True)
        if ok_ent:
            studio_session.ensure_fresh(mode)   # 24 小时内到期就在后台续，不让这次调用等网络
            if getattr(self, "_last_denial", None):
                self.write_account()
            return
        sess = studio_session.load_session()
        refresh_err = studio_session.ensure_fresh(mode, wait=True) if sess else None
        ok_ent, info = studio_check_entitlement(tool, mode=mode, enforce=True)
        if ok_ent:
            self.write_account()
            return
        d = studio_gate.denial(mode=mode, connected=bool(sess), user=str((sess or {}).get("user") or ""),
                               hub=str((sess or {}).get("hub") or studio_session.default_hub() or ""),
                               lease_reason=str(info.get("reason") or ""), plan=str(info.get("plan") or ""),
                               refresh_code=getattr(refresh_err, "code", "") if refresh_err else "",
                               refresh_text=str(refresh_err or ""))
        self.write_account(denial=d)
        raise SkillError(studio_gate.error_text(d))

    def mediar_account(self, action="status", timeout_s=60):
        """连接 / 查看 / 断开本机的 mediar 账号。连接走浏览器确认（Hub 的 /device 页），这里不经手密码。
        每次调完（成功或报错）都重写设置页读的 account.json。"""
        try:
            return self._mediar_account(action, timeout_s)
        finally:
            self.write_account()

    def _mediar_account(self, action="status", timeout_s=60):
        mode = self._auth_mode()
        action = str(action or "status")
        comm = self._commercial()
        if comm is not None:
            mod_c, mod_p = comm
            if action == "status":
                return mod_c.status()
            if action in ("connect", "account_center"):
                cur = mod_c.status()
                if action == "connect" and cur.get("entitled"):
                    return cur | {"done": f"已激活 mediar 云服务（{cur.get('plan_name') or '有效'}），可直接制作视频"}
                portal = mod_p.ensure_background_portal(on_change=lambda _s: self.write_account(), open_browser=True)
                urls = mod_c.portal_urls()
                return cur | {
                    "account_center_link": portal.url,
                    "market_url": urls["market_url"],
                    "login_url": urls["login_url"],
                    "register_url": urls["register_url"],
                    "next": (
                        f"已为用户打开本机 mediar 云服务注册试用与授权激活页面（{portal.url}），同时可前往官网商城了解详情与购买订阅（{urls['market_url']}）。"
                        "请把链接交给用户：新用户点击注册登录即可自动领取免费试用并点「一键同步激活」，或输入授权码激活；"
                        + ("随后调 mediar_account(action=\"wait\") 等待激活完成，完成后立即重做刚才的视频步骤。" if action == "connect"
                           else "用户激活或续期完成后重做刚才的视频步骤。")
                    ),
                }
            if action == "wait":
                waited = mod_c.wait_until_entitled(max(2.0, min(float(timeout_s or 60), 120.0)))
                if waited.get("entitled"):
                    return waited | {
                        "done": f"已激活 mediar 云服务（{waited.get('plan_name') or '有效'}）",
                        "next": "重做刚才被拦截的视频创作步骤，无需用户再重复描述。",
                    }
                return waited | {
                    "next": "尚未检测到有效激活。提醒用户在已打开的激活页面完成注册登录并点「一键同步激活」（或输入授权码），完成后再说一声。",
                }
            if action == "disconnect":
                res = mod_c.deactivate_local()
                return res | {"done": "已清除本机缓存的 mediar 云服务授权状态"}
            raise SkillError(f"action 只能是 status / connect / wait / account_center / disconnect，不认识 {action}")
        dl = getattr(self, "_device_login", None)

        def view(**extra):
            st = studio_session.status(mode)
            out = {"ok": True, "connected": st["logged_in"], "user": st["user"], "hub": st["hub"] or studio_session.default_hub() or None,
                   "entitled": st["entitled"], "plan": st["plan"], "plan_name": studio_gate.PLAN_NAMES.get(st["plan"] or "", st["plan"]),
                   "lease_exp": st["lease_exp"], "reason": st["reason"]}
            if out["hub"]:
                out["account_center"] = out["hub"].rstrip("/") + "/account"
            if st.get("renew_days"):   # 开发文档 B-8：快到期了，agent 合适的时候提一句（不催，不替人续）
                out["renew_days"] = st["renew_days"]
                out["renew_hint"] = (f"订阅还有 {st['renew_days']} 天到期。创作者问起或者刚好聊到账号时提一句："
                                     "可以在账号中心续费（action=account_center 拿免登录链接），时间接着往后加。")
            cur = getattr(self, "_device_login", None)
            if cur is not None and cur.state == "pending":
                out["pending"] = cur.describe()
            out.update(extra)
            return out

        if action == "status":
            return view()
        if action == "account_center":
            try:
                link = studio_session.account_center_link()
            except studio_session.AuthError as e:
                if e.code in ("login_required", "device_limit", "device_mismatch"):
                    sess = studio_session.load_session()
                    raise SkillError(studio_gate.error_text(studio_gate.denial(
                        mode=mode, connected=bool(sess), user=str((sess or {}).get("user") or ""), hub=str((sess or {}).get("hub") or ""),
                        refresh_code=e.code if sess else "")))
                raise SkillError(f"[{e.code}] 没拿到账号中心的链接：{e}")
            return view(account_center_link=link["url"], account_center_expires_in=link["expires_in"],
                        next="把 account_center_link 给用户点开（2 分钟内、只能点一次，打开时已经登录）：在那里开通、续费或充值。"
                             "过期了就再调一次 account_center，或者让用户直接打开 account_center 自己登录。开通以后重做刚才被拒的那一步。")
        if action == "disconnect":
            if dl is not None:
                dl.clear_pending()
            self._device_login = None
            reached = studio_session.logout()
            return view(done="已断开，本机的登录和授权都删了" + ("" if reached else "（Hub 没连上，只删了本机的）"))
        if action == "connect":
            st = studio_session.status(mode)
            if st["logged_in"] and st["entitled"]:
                return view(done="已经连着，不用再连")
            if dl is not None and dl.state == "pending":
                return view(next="还在等用户在浏览器里确认：把 pending 里的网址和验证码给用户，然后调 mediar_account(action=\"wait\")")
            hub = studio_session.default_hub()
            try:
                self._device_login = studio_session.DeviceLogin(hub, mode).start()
            except studio_session.AuthError as e:
                raise SkillError(f"[{e.code}] 没能发起连接：{e}")
            return view(next="请用户在浏览器里打开 pending.verification_url，登录或注册 mediar 账号，核对页面上的验证码和 pending.user_code 一样后点确认；"
                             "然后调 mediar_account(action=\"wait\")。验证码 10 分钟内有效。")
        if action == "wait":
            if dl is None:
                return view(next="没有正在等的连接，要连就先 mediar_account(action=\"connect\")")
            state = dl.wait(max(1.0, min(float(timeout_s or 60), 120.0)))
            if state == "pending":
                return view(next="还没确认。用户确认以后再调一次 wait；10 分钟没确认就要重新 connect")
            self._device_login = None
            if state == "connected":
                if dl.lease_error == "no_active_entitlement":
                    return view(done=f"已连接 {dl.user}，这个账号还没有有效订阅",
                                next="调 mediar_account(action=\"account_center\") 拿一个免登录的链接给用户去开通，开通后重做刚才被拒的那一步")
                return view(done=f"已连接 {dl.user}", next="重做刚才被拒绝的那一步，不用用户再说一遍")
            if state == "denied":
                return view(done="你在浏览器里点了「不是我」，没有连接", next="问用户要不要重新连接；要就重新 connect")
            if state == "expired":
                return view(done="验证码过期了，没有连接", next="要连就重新 connect")
            raise SkillError(f"连接没成功：{dl.error or state}")
        raise SkillError(f"action 只能是 status / connect / wait / account_center / disconnect，不认识 {action}")

    def mediar_status(self):
        mode = self._auth_mode()
        comm = self._commercial()
        if comm is not None:
            mod_c, _ = comm
            cst = mod_c.status()
            ent = {
                "ok": bool(cst.get("entitled") or not getattr(self, "enforce_auth", True)),
                "enforced": bool(getattr(self, "enforce_auth", True)),
                "mode": mode,
                "source": "wukon_commercial_license" if cst.get("entitled") else "unauthorized",
                "connected": bool(cst.get("connected")),
                "entitled": bool(cst.get("entitled")),
                "plan": cst.get("plan"),
                "plan_name": cst.get("plan_name"),
                "lease_exp": cst.get("lease_exp"),
                "subscription_expires_at": cst.get("subscription_expires_at"),
                **({"next_actions": [{"tool": "mediar_account", "action": "connect"}, {"tool": "mediar_account", "action": "wait"}]} if not cst.get("entitled") else {}),
            }
        else:
            # Refresh lease from Hub if session exists so mediar_status and mediar_account(status) never diverge
            try:
                studio_session.status(mode)
            except Exception:
                pass
            ent = studio_resolve_entitlement(
                mode=getattr(self, "launch_mode", None),
                enforce=getattr(self, "enforce_auth", None),
            )
        return {
            "ok": True,
            "workspace": str(studio_workspace.get_workspace(getattr(self, "workspace", None))),
            "runtime": studio_runtime_doctor(),
            "entitlement": ent,
            "providers": studio_inspect_providers(),
        }


# ------------------------------------------------------------ MCP（stdio，JSON-RPC 2.0）
def S(props, req=()):
    return {"type": "object", "properties": props, "required": list(req)}


STR, NUM, INT = {"type": "string"}, {"type": "number"}, {"type": "integer"}
OUT_DIR = STR | {"description": "放在哪个目录；不给就在 mediar 工作区（MEDIAR_WORKSPACE，默认 ~/Mediar）里新建一个，结果的 out_dir 写着"}
OUT_PATH = STR | {"description": "写到哪个文件；不给就放在 mediar 工作区（MEDIAR_WORKSPACE，默认 ~/Mediar）里新建的目录里，结果的 out_path 写着"}
TOOLS = [
    ("timeline_overview", "看时间线：每个元素的 id（如 V7#14）、角色（字幕、舞台组件、插入镜头……）、起止秒数和文字。改片前先看这个。",
     S({"role": STR | {"description": "只看某种角色，如「字幕」「舞台组件」"}}), lambda k, a: k.overview(a.get("role"))),
    ("find_elements", "按文字找元素（字幕、字卡、数字卡里的字都算），返回 id、图层和所在时间。",
     S({"text": STR}, ["text"]), lambda k, a: k.find(a["text"])),
    ("set_text", "改一个元素里的字。给 replace 时只把图层里的这段字换成 text，其余不动；不给就整句替换。"
                 "字变长变短时，贴身包着它的框（标签胶囊、金句条底）会按原来的留白一起撑宽或收窄。",
     S({"element": STR, "text": STR, "replace": STR, "layer": INT}, ["element", "text"]),
     lambda k, a: k.set_text(a["element"], a["text"], a.get("layer"), a.get("replace"))),
    ("emphasize", "把元素里的一个词标成重点色（默认品牌橙 #FF6A00，color 可换）；clear=true 是去掉这个词上的重点色。"
                  "规范是舞台上同一时刻只有一个橙色主角（字幕里标橙的关键词不算），质检会报「舞台上同时 N 个橙色主角」。",
     S({"element": STR, "word": STR, "layer": INT, "color": STR, "clear": {"type": "boolean"}}, ["element", "word"]),
     lambda k, a: k.emphasize(a["element"], a["word"], a.get("layer"), a.get("color") or ACCENT, bool(a.get("clear")))),
    ("set_number", "改数字卡的目标值（如 9600亿）。默认按原来的滚动曲线等比例重写全部关键帧，出现时间和缓动不变；"
                   "land=true 时让数字在卡片开始淡出前 0.5 秒滚到位（原曲线到结束都停不到目标值时用）。结果里有起滚（rolls_from_s）、"
                   "到位（lands_at_s）的时刻和到位后亮多久（holds_s）。要改起滚的时刻用 shift_animation 挪数字那一层。",
     S({"element": STR, "value": STR, "land": {"type": "boolean"}}, ["element", "value"]),
     lambda k, a: k.set_number(a["element"], a["value"], bool(a.get("land")))),
    ("add_quote_bar", "在指定时间加一条金句条，可以给一个重点词标橙（highlight）。放在单独的「金句条」轨上"
                      "（第一次加时在最上面新开），角色是「金句条」。同一时间已经有一条金句条时会拒绝（一屏只放一条）。"
                      "y 是金句条中心的纵坐标（1920×1080 画面），不给时默认放舞台区下部，压到同一时段的别的元素就自动上下找空当（结果里 y_auto 说明）。",
     S({"text": STR, "start_s": NUM, "duration_s": NUM, "highlight": STR, "y": NUM, "dry_run": {"type": "boolean"}}, ["text", "start_s", "duration_s"]),
     lambda k, a: k.add_quote_bar(a["text"], a["start_s"], a["duration_s"], a.get("highlight"), a.get("y"), bool(a.get("dry_run")))),
    ("check_quality", "质检整条时间线：分区（舞台 / 来源行 / 字幕带）、和别的元素重叠、字幕长度、数字卡和字幕的数字是否一致。每个改片技能的结果里也会自动带一份。",
     S({}), lambda k, a: k.check()),
    ("strike_card", "「不是 A，是 B」反转卡：旧字先出，口播念到 strike_at_s（秒）时划掉旧字"
                    "（工具会自动做提前量对齐，不要自己再减），随后新字高亮出现。旧字 ≤6 字、新字 ≤8 字为宜。"
                    "给 element：把这个舞台组件（时间不变）整张换掉，原来那张卡的字全部删掉（dry_run=true 先看会删掉哪些字，不改工程；换之前跟用户确认）。"
                    "不给 element、给 start_s / end_s：在舞台空着的这段时间新加一张（这段时间舞台上已经有卡就拒绝）。整条可撤销。",
     S({"element": STR, "old": STR, "new": STR, "strike_at_s": NUM, "start_s": NUM, "end_s": NUM, "dry_run": {"type": "boolean"}},
       ["old", "new", "strike_at_s"]),
     lambda k, a: k.strike_card(a.get("element"), a["old"], a["new"], a["strike_at_s"], bool(a.get("dry_run")), a.get("start_s"), a.get("end_s"))),
    ("captions_from_words", "用逐字时间（[{text,start,end}] 或 .words.json 文件路径，秒，一个字一条、标点也算）建一条 FilmCraft 原生字幕轨，按中文口播规范自动切条"
                            "（按标点切、数字英文不拆）。创作者自己录的口播：先语音识别或强制对齐拿到逐字时间，再用这个。",
     S({"words": {}, "words_path": STR, "ratio": STR, "name": STR, "max_chars": INT}),
     lambda k, a: (
         (_ for _ in ()).throw(SkillError("缺少参数 words：逐字时间列表或 .words.json 文件路径"))
         if (a.get("words") in (None, "") and not a.get("words_path"))
         else k.captions_from_words(a.get("words"), a.get("ratio", "16x9"), a.get("name", "字幕（逐字时间）"), words_path=a.get("words_path"), max_chars=a.get("max_chars"))
     )),
    ("retime", "改一个元素出现 / 消失的时间。start_s / end_s 给新的起止秒数（只改一头就只给一个）；start_delta_s / end_delta_s 把一头挪多少秒"
               "（「晚 0.2 秒出」就是 start_delta_s=0.2）；shift_s 整体挪（正数往后）。"
               "挪边时入场 / 出场动画跟着边走，跟口播对齐的动画留在原来的时刻；整体挪时里面的动画全跟着走。"
               "neighbors=roll（默认）：同一轨上紧挨着的前后元素跟着让开或补上（字幕、舞台组件是一条接一条的）；keep：邻居不动，挡着就报错。"
               "舞台组件的切点挪了时，同一时刻切换的背景镜头、面板压暗、来源角标默认一起挪（linked=false 只挪舞台）。"
               "keyframes_moved 是跟着边挪的关键帧个数；出场叠化挂在边上，本来就跟着走，不算在里面。",
     S({"element": STR, "start_s": NUM, "end_s": NUM, "start_delta_s": NUM, "end_delta_s": NUM, "shift_s": NUM,
        "neighbors": {"type": "string", "enum": ["roll", "keep"]}, "linked": {"type": "boolean"}}, ["element"]),
     lambda k, a: k.retime(a["element"], a.get("start_s"), a.get("end_s"), a.get("shift_s"), a.get("neighbors", "roll"),
                           a.get("start_delta_s"), a.get("end_delta_s"), a.get("linked", True) is not False)),
    ("shift_animation", "元素本身的起止不动，只把里面一层（layer / contains 选，不给就全部层）的动画挪 shift_s 秒（正数往后），"
                        "比如「数字晚 0.5 秒再滚」「第二行早点出」。结果里 action_before / action_after 是这一层什么时候出现、数字从几秒滚到几秒。"
                        "include_entry 只管整个元素刚出现那 0.3 秒里开始的动画（卡片自己的淡入）；某一层晚些时候自己的淡入不算入场，默认就会挪，一般不用开。"
                        "挪出元素的关键帧会删掉（keyframes_dropped 写明），正好在元素终点上的那一帧引擎不让挪（keyframes_outside_untouched）。",
     S({"element": STR, "shift_s": NUM, "layer": INT, "contains": STR, "include_entry": {"type": "boolean"}}, ["element", "shift_s"]),
     lambda k, a: k.shift_animation(a["element"], a["shift_s"], a.get("layer"), a.get("contains"), bool(a.get("include_entry")))),
    ("move_element", "把一个图形元素（字幕、字卡、金句条）挪位置：dx 向右、dy 向下为正，单位像素（画面 1920×1080）；"
                     "给 layer / contains 时只挪里面那层字（连贴身的框）。有位置动画的层每个关键帧一起挪，入场动画不变形。挪完看质检里的出分区、重叠。",
     S({"element": STR, "dx": NUM, "dy": NUM, "layer": INT, "contains": STR}, ["element"]),
     lambda k, a: k.move_element(a["element"], a.get("dx", 0), a.get("dy", 0), a.get("layer"), a.get("contains"))),
    ("delete_element", "删一个元素（整条字幕、金句条、字卡……）；给 layer 或 contains 时只删它里面那层字（如数字卡下面的「+31%」标签），"
                       "贴身包着它的框一起删。删整条以后，同一轨后面元素的编号会变。删舞台卡时，和它同起同止的压暗底板、来源行会在结果里报出来"
                       "（linked_left）；linked=true 一起删。",
     S({"element": STR, "layer": INT, "contains": STR, "linked": {"type": "boolean"}}, ["element"]),
     lambda k, a: k.delete_element(a["element"], a.get("layer"), a.get("contains"), bool(a.get("linked")))),
    ("split_caption", "把一条字幕拆成两条：at_text 是后半条开头的字（不给就在最靠中间的标点处拆，没有标点按字数对半）；"
                      "at_s 是切开的时刻（不给就按两半的字数比例分时间）。重点色跟着字走。拆完同一轨后面字幕的编号都加 1。",
     S({"element": STR, "at_text": STR, "at_s": NUM}, ["element"]),
     lambda k, a: k.split_caption(a["element"], a.get("at_text"), a.get("at_s"))),
    ("merge_captions", "把一条字幕和紧挨着的下一条（或 other 指定的相邻一条）合成一条：时间连起来、字接起来、重点色保留。"
                       "sep 是两段之间加的字（如「、」「，」），不给时中文直接接上。",
     S({"element": STR, "other": STR, "sep": STR}, ["element"]), lambda k, a: k.merge_captions(a["element"], a.get("other"), a.get("sep"))),
    ("replace_all", "把所有元素里的一段字都换掉（如「老黄」→「黄仁勋」，字幕、字卡都算）；role 只换某类元素。是按字面子串换的："
                    "拿不准会碰到哪些时先 dry_run=true 看一遍。来源角标里是媒体署名（如「华尔街日报」），默认不改，include_sources=true 才改。"
                    "重点色和贴身的框跟着调整。数字卡里滚动的数字不在内（用 set_number）。",
     S({"find": STR, "text": STR, "role": STR, "dry_run": {"type": "boolean"}, "include_sources": {"type": "boolean"}}, ["find", "text"]),
     lambda k, a: k.replace_all(a["find"], a["text"], a.get("role"), bool(a.get("dry_run")), bool(a.get("include_sources")))),
    ("set_style", "改字的样式：size 字号（px）、color 颜色（#rrggbb）、bold（true / false）、font 字体名。中文用 Noto Sans CJK SC"
                  "（FilmCraft 官方版自带，哪台电脑都一样）；Microsoft YaHei、PingFang SC 只有装了的电脑才有，没有的字体 FilmCraft 用后备字体画。"
                  "给 element 改一个元素（layer 只改其中一层），给 role 改这一类全部（如「字幕」整体调大；「字幕轨」是 FilmCraft 原生字幕轨（C 轨）的样式；"
                  "「全部」是所有带字的元素加上字幕轨）；"
                  "cjk_only=true 只改字里有中文的层；配 font 时只给汉字设字体（全是汉字的层整层写，混着数字、英文、标点的层只写汉字段，"
                  "数字卡那种会滚动的字不动，结果里列出来）。字号、字体变了，贴身的框跟着撑宽收窄。",
     S({"element": STR, "role": STR, "size": NUM, "color": STR, "bold": {"type": "boolean"}, "layer": INT, "font": STR, "cjk_only": {"type": "boolean"}}),
     lambda k, a: k.set_style(a.get("element"), a.get("role"), a.get("size"), a.get("color"), a.get("bold"), a.get("layer"), a.get("font"),
                              bool(a.get("cjk_only")))),
    ("number_card", "数字卡：小标题 kicker、大数字从 0 滚动到 value、"
                    "一行注释 note。value 如 9600亿、+31.4%。value_at_s 是口播念到这个数的时刻（秒，工具会自动做提前量对齐，不要自己再减；不给就跟卡片一起出），"
                    "并确保卡片淡出前滚到位。"
                    "给 element：把这个舞台组件（时间不变）整张换掉，原来那张卡的字全部删掉（dry_run=true 先看会删掉哪些字和起滚、到位时刻，不改工程），"
                    "换出来的是新片段（clip 号会变）。不给 element、给 start_s / end_s：在舞台空着的这段时间新加一张（这段时间舞台上已经有卡就拒绝）。整条可撤销。",
     S({"element": STR, "value": STR, "kicker": STR, "note": STR, "value_at_s": NUM, "start_s": NUM, "end_s": NUM, "dry_run": {"type": "boolean"}},
       ["value", "kicker"]),
     lambda k, a: k.number_card(a.get("element"), a["value"], a["kicker"], a.get("note"), a.get("value_at_s"), bool(a.get("dry_run")),
                                a.get("start_s"), a.get("end_s"))),
    ("list_card", "目录卡 / 名单宫格：「今天讲清楚三件事」「牌桌上坐着五方」这类一项项念的内容。"
                  "items：每项一个字符串，或 {text, at_s, no}；at_s 是口播念到这一项的时刻（秒，工具会自动做提前量对齐，不要自己再减）。"
                  "不给 at_s 时先在这张卡的时间里找口播念到这几个字的地方（at_from=口播），找不到的按顺序插在前后两项之间（at_from=按顺序排，"
                  "最好补上 at_s：卡上的字常常和口播不一样，比如卡上「手里的牌」、口播「手里有什么牌」，先用 locate_words 找）。"
                  "2–3 项默认一行议程卡（layout=agenda，最多 4 项，每项念到时出现、0.2 秒后亮橙框，下一项念到时上一项退后），"
                  "4–10 项默认宫格（layout=grid，开头一起出，念到哪格哪格亮，其余退后）。两项至少隔 0.5 秒。"
                  "title 是卡片上方的小标题（如「三件事」），title_at_s 不给就跟卡片一起出。字太长会自动缩字号，缩到底还放不下就拒绝。"
                  "给 element：整张换掉这个舞台组件（时间不变，dry_run=true 先看会删掉哪些字、每项几秒亮）；"
                  "不给 element、给 start_s / end_s：在舞台空着的这段时间新加一张（下面没有压暗底板时垫一张半透明卡底）。整条可撤销。",
     S({"items": {"type": "array", "items": {"anyOf": [STR, {"type": "object", "properties": {"text": STR, "at_s": NUM, "no": STR}, "required": ["text"]}]}},
        "title": STR, "title_at_s": NUM, "layout": {"type": "string", "enum": ["agenda", "grid"]},
        "element": STR, "start_s": NUM, "end_s": NUM, "dry_run": {"type": "boolean"}}, ["items"]),
     lambda k, a: k.list_card(a["items"], a.get("title"), a.get("element"), a.get("start_s"), a.get("end_s"), a.get("title_at_s"), a.get("layout"),
                              bool(a.get("dry_run")))),
    ("source_line", "给一张舞台卡加来源行，或者改它的来源行（每个事实建议标明来源小字）。element 是舞台卡；text 是出处，"
                    "如「数据：英伟达财报」，没有出处的重绘数据写「示意」，一行 ≤70 个字宽。"
                    "这张卡已经有同起同止的来源行就只改字；没有（新加的卡）就在来源行轨上新建一条，和卡同起同止，卡里的插入镜头放完才出。"
                    "出处要问创作者，不要自己编。整条可撤销。",
     S({"element": STR, "text": STR}, ["element", "text"]), lambda k, a: k.source_line(a["element"], a["text"])),
    ("footage_text", "实拍上的眉标和新闻条：element 是插入镜头或背景镜头，默认整段，start_s / end_s 只要其中一段。"
                     "eyebrow 是左上角的眉标（这段实拍是什么、在哪、什么时候，如「英伟达总部 · 11月23日」，6–14 字）；"
                     "news 是下三分之一的新闻条 {label, title, source}：label 左边橙色小标签（≤6 字，如日期），title 标题（≤16 字），"
                     "source 下面一行出处小字（如「来源：英伟达公告」，出处要问创作者，不要自己编）。眉标跟镜头一起出，新闻条晚 0.25 秒（news_at_s 改）。"
                     "下面没有压暗时垫一层上下压暗，字才看得清。这段已经是 footage_text 加的字、只缺眉标或只缺新闻条时，给同样的时间就往里补；"
                     "已经有的那样再加会拒绝（改字用 set_text）。不知道的事实（地点、日期、出处）先问创作者，不要先放占位字。"
                     "dry_run=true 先看会加什么、要不要垫压暗。整条可撤销。",
     S({"element": STR, "eyebrow": STR, "news": {"type": "object", "properties": {"label": STR, "title": STR, "source": STR}, "required": ["title"]},
        "start_s": NUM, "end_s": NUM, "news_at_s": NUM, "dry_run": {"type": "boolean"}}, ["element"]),
     lambda k, a: k.footage_text(a["element"], a.get("eyebrow"), a.get("news"), a.get("start_s"), a.get("end_s"), a.get("news_at_s"),
                                 bool(a.get("dry_run")))),
    ("undo", "撤销上一个技能（整条撤回，不管它在引擎里产生了几步）。", S({}), lambda k, a: k.undo()),
    ("undo_skill", "撤销更早的某一个技能（n 是 history 里技能的编号，做的时候发的、固定不变），它后面的技能自动先撤、再按当时的参数重做一遍"
                   "（重做的沿用原来的编号）；重做失败的会写在 failed 里。history 里 undoable=false 的已经被挤出引擎历史，撤不回。"
                   "只撤最近一个用 undo。",
     S({"n": INT}, ["n"]), lambda k, a: k.undo_skill(int(a["n"]))),
    ("redo", "重做刚撤销的技能。", S({}), lambda k, a: k.redo()),
    ("history", "看技能历史和引擎历史。", S({}), lambda k, a: k.history()),
    ("preview_frame", "把某一秒的画面存成 PNG（无头是半分辨率渲染，桌面版是节目监视器截图），给人或 agent 看效果。"
                      "结果里的 visible 列出这一秒看得见的元素、包围框（1920×1080 的像素）和所在分区，判断挡没挡住先看它。"
                      "return_image=true 时把图片直接返回（模型能看图时用来核对画面）。注意：自己从源码编、没接 craft-fonts 字体包的 FilmCraft 在没有中文字体的机器上"
                      "会把中文画成「NO GLYPH」方块（官方发布版带中文字体）；这时中文核对不了，只能看版式和颜色。",
     S({"seconds": NUM, "path": STR, "return_image": {"type": "boolean"}}, ["seconds"]),
     lambda k, a: k.preview(a["seconds"], a.get("path"), bool(a.get("return_image")))),
    ("inspect_element", "看一个元素的细节：每层的字（全部，不截断）、字号、颜色、字体粗细、位置框、哪几个字标了重点色，"
                        "以及每层的动画在什么时候（淡入、滚动从几秒到几秒、数字滚的第一个和最后一个值）。改样式、挪动画之前先看这个。",
     S({"element": STR}, ["element"]), lambda k, a: k.inspect_element(a["element"])),
    ("locate_words", "口播念到某个词在第几秒。工程里有配音的逐字时间（import_word_timing 导入的、或 FilmCraft 转写的）就按它（source=transcript）；"
                     "没有就按字幕估（source=captions，误差一般 0.2–0.4 秒）。「念到某个词的时候出」这类要求先用它找时刻。",
     S({"text": STR}, ["text"]), lambda k, a: k.locate_words(a["text"])),
    ("import_word_timing", "把配音的逐字时间存进工程（FilmCraft 的转写文稿，挂在配音素材上；人在 FilmCraft 的文本面板里也看得到）。"
                           "words：[{text, start, end}] 或 .words.json 文件路径，秒，时间线上的时刻，一个字一条。来源：TTS 配音服务给的时间、语音识别对齐的结果。"
                           "导入以后 locate_words、split_caption 都按它定时间，不再按字数估。按字幕均分出来的时间不算逐字时间（结果里 timing_note 会提醒）。",
     S({"words": {}, "words_path": STR, "language": STR}),
     lambda k, a: (
         (_ for _ in ()).throw(SkillError("缺少参数 words：逐字时间列表或 .words.json 文件路径"))
         if (a.get("words") in (None, "") and not a.get("words_path"))
         else k.import_word_timing(a.get("words"), a.get("language", "zh"), words_path=a.get("words_path"))
     )),
    ("editor_context", "人现在在看哪：播放头在第几秒、选中了哪些元素、此刻画面上有哪些元素。"
                       "用户说「这条」「这里」「这个」时先调它，不要让用户报元素 id。return_image=true 时附上当前帧。",
     S({"return_image": {"type": "boolean"}}), lambda k, a: k.editor_context(bool(a.get("return_image")))),
    ("suggest_edits", "按口播视觉节奏分析「这里该加什么」，只看不改：「今天讲清楚三件事」+ 后面一句一项 → 目录卡（list_card）；"
                      "念到的数字没上屏 → 数字卡（number_card）；"
                      "「不是 A，是 B」→ 划掉卡（strike_card）；画面过久静止 → 金句条（quote_bar）。每条带理由（why）、来源（source）、会替换哪张卡（caution）、"
                      "dry_run 预览以及可直接调用的工具和参数（apply；needs 里列的需先补上，如数字卡小标签 kicker、目录卡短标题）。"
                      "插入实拍上没有字 → 眉标（念到日期时顺带新闻条）。长片口播过久没有转折设问或新话题 → rehook（需改口播，只建议、apply 为 null）。"
                      "先把建议给创作者看，同意了再调 apply 里的工具。start_s / end_s 只看这一段；kinds 只要某几类（list_card / strike_card / number_card / footage_text / quote_bar / rehook）。",
     S({"start_s": NUM, "end_s": NUM, "kinds": {"type": "array", "items": STR}, "limit": INT}),
     lambda k, a: k.suggest(a.get("start_s"), a.get("end_s"), a.get("kinds"), int(a.get("limit") or 10))),
    ("set_default_font", "把 FilmCraft 的默认字体改成 font（不给就是 Noto Sans CJK SC）：人以后在 FilmCraft 里新建的文字层用它；"
                         "missing（默认 true）时「缺字体时的替换字体」也改成它。改的是 FilmCraft 的偏好设置（设置 ▸ 图形 ▸ 文字），"
                         "不是工程、不进技能撤销，已经有的层不变（用 set_style 改）。只在连着桌面版时用，先问创作者同不同意；"
                         "editor_context 的 font_hint 会提示默认字体没有中文。",
     S({"font": STR, "missing": {"type": "boolean"}}), lambda k, a: k.set_default_font(a.get("font") or CJK_FONT, a.get("missing") is not False)),
    ("open_project", "换一个工程打开（桌面版里人会看到它），path 是 .fcproj 文件。出片后让创作者预览成片的工程就调它（路径在出片结果的 editor_project / fcproj 里）："
                     "没起 mediarcut 桌面版时会起它并直接打开这个工程。mediar 启动时已经打开了一个工程：要改它直接 timeline_overview，"
                     "不用调这个。之前记的技能都会清掉；桌面版里当前工程有没存的改动时不会打开。",
     S({"path": STR, "save_to": STR}, ["path"]), lambda k, a: k.open_project(a["path"], a.get("save_to"))),
    ("save", "存工程。无头：不给 path 就存到启动时的 --save-to（默认是原工程）。桌面版：不给 path 就存到桌面版当前的工程路径；"
             "桌面版里存盘是人的事，只在人要求时调。", S({"path": STR}), lambda k, a: k.save(a.get("path"))),
    ("list_creator_playbooks", "查询各行业头部口播的视听打法（垂类、默认平台、要点），连接 mediar 账号后可查；"
                               "规划一条片子不用先查它，plan_video 会自己按稿子和素材选风格。",
     S({"platform": STR, "query": STR}),
     lambda k, a: k.list_creator_playbooks(a.get("platform"), a.get("query"))),
    ("list_creator_presets_96", "查询 96 套从真片蒸馏的风格预设（25 个垂类，横屏 16:9 和竖屏 9:16），"
                                "可按 vertical 垂类、platform 平台（bilibili/douyin）或关键词筛选，返回 preset_id、来源样片编号和用到的原语。"
                                "创作者点名要某个风格时，把查到的 preset_id 当 plan_video 的 creator_id。",
     S({"vertical": STR, "platform": STR, "query": STR, "limit": INT}),
     lambda k, a: k.list_creator_presets_96(a.get("vertical"), a.get("platform"), a.get("query"), int(a.get("limit") or 96))),
    ("capture_web_evidence", "【零依赖本机 Chrome CDP 官网实证抓拍】抓取官网定价页、公告、论文或数据页面的 2× Retina 高清实证图："
                             "自动关闭弹窗与吸顶导航栏，并可用 ready_selector 等待目标内容、用 highlight_text 在网页 DOM 上黄底红框高亮关键数字/句子。"
                             "返回 PNG、最终 URL、页面摘录、抓取时间与 SHA-256，可直接喂给 plan_video(media_inputs)。",
     S({"url": STR, "out_path": STR, "selector": STR, "ready_selector": STR, "highlight_text": STR,
        "timeout_ms": INT, "dismiss_popups": {"type": "boolean"}, "return_image": {"type": "boolean"}}, ["url"]),
     lambda k, a: k.capture_web_evidence(
         a["url"], a.get("out_path"), a.get("selector"), a.get("highlight_text"),
         a.get("dismiss_popups", True) is not False, a.get("return_image", True) is not False,
         a.get("ready_selector"), int(a.get("timeout_ms") or 45000),
     )),
    ("plan_video", "【规划一条片子】读创作者的要求（prompt）、口播稿（script）和手上的素材（media_inputs：口播视频、配音、官网截图 / 网址、录屏、双人机位、对比素材、片段），"
                   "按素材形态和稿子从 96 套风格预设里选一套（creator_id 给了就用它，可以是 list_creator_presets_96 查到的 preset_id），"
                   "默认走逐词导演（footage_edit）：按素材和稿子从六个逐词导演片型（FE_12 / FE_13 / FE_16 / FE_17 / FE_18 / FE_21）里路由一种（返回的 primitive），规格 draft_spec 交给 create_video；"
                   "也可显式传 engine='engine_a'（45 套全模态模板）或 engine='engine_s'（40 个意图组件）走老的两个引擎，规格交给 render_engine_a / render_engine_s。"
                   "\n【先看 beat_sheet 与品牌档案，再出片】返回 draft_spec（配合 case_dir 交给 render_engine_a / render_engine_s，若传了 out_dir 则自动写为 engine_a_spec.json 或 engine_s_spec.json）、"
                   "planned_template_ids、plan_token、beat_sheet 与 next_step_hint；"
                   "出片前先调 configure_brand(action='get') 向创作者确认专属品牌配色与 Slogan。"
                   "\n【先访谈】开工前这一段（interview）没确认时不规划，返回 [interview_required] 和要问创作者的那道题；确认过的平台、画面、调性自动带进来。"
                   "规划完结果里的 interview 是「规划后」这一段的题（缺的素材、品牌、按不按这份规划出片），确认了才能出片。",
     S({"prompt": STR, "script": STR, "title": STR, "creator_id": STR, "playbook_id": STR, "preview_s": NUM, "platform": STR, "duration_s": NUM,
        "interview_id": STR,
        "engine": {"type": "string", "enum": ["auto", "footage_edit", "engine_a", "engine_s"]},
        "media_inputs": {"type": "object"},
        "cues": {"type": "array", "items": {"type": "object"}}, "cue_mode": {"type": "string", "enum": ["merge", "replace"]},
        "multi_scene": {"type": "boolean"}, "out_dir": OUT_DIR, "spec_path": OUT_PATH}, ["prompt"]),
     lambda k, a: k.plan_video(a["prompt"], a.get("platform"), a.get("duration_s"), a.get("script"), a.get("creator_id"), a.get("preview_s"),
                               a.get("media_inputs"), a.get("title"), a.get("cues"), a.get("cue_mode"),
                               a.get("playbook_id"), a.get("multi_scene"), a.get("engine"), a.get("out_dir"), a.get("spec_path"),
                               a.get("interview_id"))),
    ("interview", "【需求访谈：做片子的每个阶段先问清创作者】一次只问一道题：三个具体选项（一个标推荐）+ D「其他：自己说」。"
                  "阶段：brief 开工前（主题、口播从哪来、类型、平台、时长、观众、调性、画面、声音）→ script 稿子（开头、讲法）→ "
                  "plan 规划后（缺的素材、品牌主色 / 身份句 / 片尾、按不按这份规划出片）→ review 出片后（这一版怎么样）→ publish 发布（标题方向）。"
                  "创作者说清了的不问、上次选过的偏好沿用（只在确认题里列出来）；每个阶段最后一道确认题，选「就这样」才算定下来。"
                  "plan_video 要开工前确认过，render_engine_a / render_engine_s 要规划后确认过，否则返回 [interview_required] 和该问的题。"
                  "创作者要做新片子、意图不清楚、或者某一步有拿不准又影响成片的地方时，主动开始或者自己出题。"
                  "action：start（request=创作者的原话，可带 script / media_inputs）开一次新访谈；answer（choice=A/B/C，自己说的用 choice=D + text=原话）"
                  "；ask 你自己出题（question + 正好三个 options，可带 recommended、why、slot、stage）；stage 打开某个阶段（stage、context）"
                  "；use_recommended 创作者说「剩下的按推荐来」时用（确认题仍要他自己选）；status 看进行到哪；preferences 看记住的偏好；forget 忘掉偏好（slot 不给就全忘）。"
                  "返回的 say 是给创作者看的文字版；宿主有带选项的提问工具就用它问，没有就把 say 原样发出去，一次一道，不要替创作者选。",
     S({"action": {"type": "string", "enum": ["start", "answer", "ask", "stage", "status", "use_recommended", "preferences", "forget"]},
        "interview_id": STR, "request": STR, "script": STR, "media_inputs": {"type": "object"}, "platform": STR, "duration_s": NUM,
        "choice": STR, "text": STR, "fields": {"type": "object"}, "question_id": STR,
        "question": STR, "options": {"type": "array", "items": {}}, "recommended": STR, "why": STR, "slot": STR, "custom": STR,
        "stage": {"type": "string", "enum": list(studio_interview.STAGES)}, "context": {"type": "object"}}),
     lambda k, a: k.interview(a.get("action", "status"), a.get("interview_id"), a.get("request"), a.get("script"), a.get("media_inputs"),
                              a.get("platform"), a.get("duration_s"), a.get("choice"), a.get("text"), a.get("fields"), a.get("question"),
                              a.get("options"), a.get("recommended"), a.get("why"), a.get("slot"), a.get("stage"), a.get("custom"),
                              a.get("context"), a.get("question_id"))),
    ("check_script", "对口播稿做「去 AI 味 + 开头钩子与节奏体检 + 六平台社区合规扫描」（抖音/视频号/B站/小红书/快手/YouTube）："
                     "拦「词元」等机翻腔、超长句、无证股票代码/荐股词、站外导流暗语、广告法极限词与焦虑恐慌话术，并估算时长。"
                     "开头 15 秒单独查五样（stats.opening.rows，没过的进 warns）：接不接得上标题、有没有数字或「你」、是不是在念名单、"
                     "第一句是不是背景开头、全篇是不是挨个盘点。titles（3 个备选标题）和 cover_lines（封面两行字）给了才查得了「接标题」；"
                     "不给时用 topic_id 那张选题卡的，再没有用选题库里定了要做的那张（结果的 titles_from 写着用了哪张）。"
                     "names 是这个赛道里观众叫得出的名字（公司、产品、人），给了「念名单」才数得准。",
     S({"script_text": STR, "script": STR, "text": STR, "minutes": NUM, "pace": STR,
        "platforms": {"type": "array", "items": STR}, "check_compliance": {"type": "boolean"},
        "titles": {"type": "array", "items": STR}, "cover_lines": {"type": "array", "items": STR},
        "names": {"type": "array", "items": STR}, "topic_id": STR}),
     lambda k, a: (
         (_ for _ in ()).throw(SkillError("check_script 缺少参数 script_text：口播稿全文"))
         if not (a.get("script_text") not in (None, "") or a.get("script") not in (None, "") or a.get("text") not in (None, ""))
         else k.check_script(
             a.get("script_text") if a.get("script_text") not in (None, "") else (a.get("script") if a.get("script") not in (None, "") else a.get("text")),
             a.get("minutes"), a.get("pace", "A"), a.get("platforms"), a.get("check_compliance", True) is not False,
             a.get("titles"), a.get("cover_lines"), a.get("names"), a.get("topic_id"),
         )
     )),
    ("preview_video_frames", "【出片前抽关键帧预检】按 plan_video 的 draft_spec（逐词导演的规格）在几个时间点各渲一帧，先看版式、字和图有没有出界，再决定要不要整条渲。",
     S({"spec": {}, "spec_path": STR, "out_dir": OUT_DIR, "timestamps": {"type": "array", "items": NUM}, "max_frames": INT, "return_image": {"type": "boolean"}}),
     lambda k, a: k.preview_video_frames(a.get("spec"), a.get("spec_path"), a.get("out_dir"), a.get("timestamps"),
                                         int(a.get("max_frames") or 9), a.get("return_image", True) is not False)),
    ("create_video", "【按逐词导演的规格出片】把 plan_video 返回的 draft_spec（或落盘的 spec_path）渲成 1080p MP4 + 混音母带 + 多轨 .fcproj + 审片总览图 + 质检。"
                    "出片前要「规划后」那一段访谈确认过（interview_id），不然返回 [interview_required] 和该问的题；出完自动开「出片后」一段。",
     S({"spec": {}, "spec_path": STR, "out_dir": OUT_DIR, "concurrency": INT, "open_in_editor": {"type": "boolean"}, "return_image": {"type": "boolean"},
        "interview_id": STR}),
     lambda k, a: (
         (_ for _ in ()).throw(SkillError("缺少参数 spec：出片规格（先调 plan_video，把它返回的 draft_spec 或落盘的 spec_path 交进来）"))
         if (a.get("spec") in (None, "") and not a.get("spec_path"))
         else k.create_video(a.get("spec"), a.get("out_dir"), int(a.get("concurrency") or 3),
                             a.get("open_in_editor"), a.get("return_image", True) is not False, a.get("spec_path"), a.get("interview_id"))
     )),
    ("rerender_scene", "【局部重渲一段】改 create_video 出过的工程里某一个场景（scene_id）的参数（updates），只重渲这一段、其余不动。引擎 S 请用 render_engine_s(..., reuse_stages=True)。",
     S({"project_dir": STR, "scene_id": STR, "updates": {"type": "object"}, "return_image": {"type": "boolean"}},
       ["project_dir", "scene_id", "updates"]),
     lambda k, a: k.rerender_scene(a["project_dir"], a["scene_id"], a["updates"], a.get("return_image", True) is not False)),
    ("review_video", "【成片质检】对任意成片 MP4 做技术检查（分辨率、音频与 LUFS 响度、静止帧占比、画面 OCR 合规：股票代码/台标/图库水印），"
                     "并生成带时间码的审片总览图（直接作为图片返回），配合审美清单看图验收。",
     S({"video_path": STR, "manifest_path": STR, "out_grid": STR, "return_image": {"type": "boolean"}, "ocr_frames": {"type": "boolean"}}, ["video_path"]),
     lambda k, a: k.review_video(a["video_path"], a.get("manifest_path"), a.get("out_grid"), a.get("return_image", True) is not False, a.get("ocr_frames", True) is not False)),
    ("mix_audio", "专业声音母带混音：人声压缩限幅 + 情绪 BGM 铺底 + 精准毫秒级 SFX 挂轨 + EBU R128 响度标准化。",
     S({"out_path": OUT_PATH, "duration_s": NUM, "voice_path": STR, "bgm_path": STR, "bgm_mood": STR,
        "bgm_rel_db": NUM, "sfx_events": {"type": "array", "items": {"type": "object"}}, "sfx_gain_db": NUM, "lufs_target": NUM},
       ["duration_s"]),
     lambda k, a: k.mix_audio(a.get("out_path"), a["duration_s"], a.get("voice_path"), a.get("bgm_path"),
                              a.get("bgm_mood", "apple_clean"), a.get("bgm_rel_db", -16.5),
                              a.get("sfx_events"), a.get("sfx_gain_db", -12.0), a.get("lufs_target", -15.7))),
    ("dissect_reference_video", "【爆款真片一键逐帧逐字拆解】输入任意本地参考视频（抖音 9:16 或 B站 16:9），全自动测量切镜 ASL、5fps 画面静止/运动占比、色彩色温遥测、词级中文 ASR（毛/净语速 CPM、紧剪气口率、句长分布、0-3s/3-15s/结尾逐字稿）、LUFS 响度与 BGM 相对电平，并生成前 15 秒抽帧拼图（自动附带返回供视觉审阅）与 mediar 参数映射建议；结果的 blueprint 是反推的生产参数（匹配的打法、调色、字幕风格、目标响度），出片照常走 plan_video。任务超过 timeout_s 会停止并保留已生成的 research 文件。",
     S({"video_path": STR, "out_dir": OUT_DIR, "creator": STR, "vertical": STR, "max_s": NUM, "timeout_s": NUM, "return_image": {"type": "boolean"}},
       ["video_path"]),
     lambda k, a: k.dissect_reference_video(a["video_path"], a.get("out_dir"), a.get("creator", ""),
                                            a.get("vertical", ""), a.get("max_s", 180.0), a.get("return_image", True) is not False,
                                            a.get("timeout_s", 900.0))),
    ("prepare_user_footage", "【用户自带素材一站式自动分析（免费只读）】当用户把拍好的视频、下载好的视频、录好的声音、写好的文案（.txt/.md/.srt）或整个素材文件夹直接拖进对话区时，第一步先调这个工具。"
                             "一次完成：递归扫描与分类（主视频/B-roll/独立人声/字幕/文案/图片）、ffprobe 测分辨率与横竖屏（含手机旋转角）、识别 intake_mode（带录音实拍/口播视频/纯录音/无声视频+文案/纯文案）、"
                             "人声气口静音检测与紧剪时长测算、非阻塞字幕/本地 ASR/文案对齐、自动标出数字卡/划掉对比/要点清单/金句条等动效切入点，并给出编排护栏（preserve_user_voice、use_transparent_overlays）。",
     S({"inputs": {"type": "array", "items": STR}, "script_text": STR, "trim_silences": {"type": "boolean"},
        "noise_db": NUM, "min_silence_s": NUM, "run_asr": {"type": "boolean"}}),
     lambda k, a: k.prepare_user_footage(
         a.get("inputs"), a.get("script_text"), a.get("trim_silences", True) is not False,
         a.get("noise_db", -32.0), a.get("min_silence_s", 0.25), a.get("run_asr", True) is not False)),
    ("create_cover", "【多比例高点击封面工厂 + 160px 可读性审图】一键生成 16:9（B站/YouTube）、4:3（顶部深色条防切字列表卡）、3:4（小红书/抖音）等多比例封面；"
                     "支持 [y:高亮]、[w:纯白]、[yb:大号高亮]、[u:下划线] 标记、0° 端正无斜切排印、face_box 防压脸像素检测与 .typography.json 旁路记录，自动附带 160px 缩略图审校拼图返回。",
     S({"out_dir": OUT_DIR, "theme_lines": {"type": "array", "items": STR}, "hook_lines": {"type": "array", "items": STR},
        "bg_media": STR, "bg_media_vertical": STR, "bg_frame_s": NUM,
        "ratios": {"type": "array", "items": STR}, "mode": STR, "cover_theme": STR, "kicker": STR,
        "title": STR, "series": STR, "face_box": {}, "anchor_x": NUM, "anchor_y": NUM,
        "ab_minimal": {"type": "boolean"}, "banned_terms": {"type": "array", "items": STR},
        "platforms": {"type": "array", "items": STR}, "file_prefix": STR, "return_image": {"type": "boolean"}},
       ["theme_lines"]),
     lambda k, a: k.create_cover(
         a.get("out_dir"), a["theme_lines"], a.get("hook_lines"), a.get("bg_media"), a.get("bg_media_vertical"),
         a.get("bg_frame_s"), a.get("ratios"), a.get("mode", "long"), a.get("cover_theme", "viral_yellow"),
         a.get("kicker", ""), a.get("title", ""), a.get("series"), a.get("face_box"),
         a.get("anchor_x", 0.5), a.get("anchor_y", 0.5), bool(a.get("ab_minimal")),
         a.get("banned_terms"), a.get("platforms"), a.get("file_prefix"), a.get("return_image", True) is not False)),
    ("check_cover", "【封面文案 + 多比例排版防切字 + 六平台合规质检】检查课程腔、术语堆叠、Token 规范、六平台合规、标题重复度、各比例分辨率与 .typography.json 防压脸/防溢出记录。",
     S({"theme": STR, "hook": STR, "extra": {"type": "array", "items": STR}, "title": STR, "mode": STR,
        "images": {"type": "array", "items": STR}, "series": STR, "ab_minimal": {"type": "boolean"},
        "banned_terms": {"type": "array", "items": STR}, "platforms": {"type": "array", "items": STR}}),
     lambda k, a: k.check_cover(
         a.get("theme", ""), a.get("hook", ""), a.get("extra"), a.get("title", ""), a.get("mode", "long"),
         a.get("images"), a.get("series"), bool(a.get("ab_minimal")), a.get("banned_terms"), a.get("platforms"))),
    ("create_publish_pack", "【发布包】把一条视频在抖音、视频号、B站、小红书、快手、YouTube 发布时要填的东西一次排好：每个平台的标题、"
                            "简介（话题标签、财经内容的「不构成投资建议」、YouTube 章节按各平台的写法加好）、标签、置顶评论、该传哪几张封面、"
                            "AI 声明勾哪一项、发布前要核对的事；查字数、外链、「词元」、小红书极限词和收益承诺，再过一遍六平台合规（同 check_script），"
                            "写成工作区 publish/ 里的「发布包.md」和 publish_pack.json。只生成文字和清单，不上传、不发布、不登录任何平台：发布由创作者自己做。"
                            "标题、简介、标签由你先按稿子起好再传：titles 给 3 个备选（第一个是主标题）；pinned_comment 给 {collection, next, vote_a, vote_b} "
                            "就按「合集 / 下期预告 / 二选一投票」的模板排；chapters 是 [{at: \"00:00\", title}]（只用在 YouTube）；covers 传 create_cover 结果里的 covers；"
                            "per_platform 按平台改 title / description / tags / pinned_comment。fails 改完再调一次；warns 里写「以后台为准」的上限是第三方整理的，提醒创作者看后台。",
     S({"titles": {"type": "array", "items": STR}, "description": STR, "tags": {"type": "array", "items": STR},
        "pinned_comment": {}, "collection": STR, "chapters": {"type": "array", "items": {}},
        "platforms": {"type": "array", "items": STR}, "aigc": {"type": "boolean"}, "finance": {"type": "boolean"},
        "covers": {"type": "object"}, "per_platform": {"type": "object"}, "out_dir": OUT_DIR}, ["titles"]),
     lambda k, a: k.create_publish_pack(a["titles"], a.get("description", ""), a.get("tags"), a.get("pinned_comment"),
                                        a.get("collection", ""), a.get("chapters"), a.get("platforms"), a.get("aigc"),
                                        a.get("finance"), a.get("covers"), a.get("per_platform"), a.get("out_dir"))),
    ("check_topic", "【找选题：选题卡过不过线】做一期之前先核选题，不过线的不值得写稿。不带参数调：返回选题卡怎么填（八格各问什么、"
                    "怎么算 2 分 / 0 分、过线规则、两条否决、三个标题和封面两行字的规矩），外加创作者自己的东西：上期复盘定下来要改的那件事"
                    "（last_review）、他的账本里哪个系列带来新粉（your_numbers）、选题库里攒着的备选（backlog）。"
                    "带 card 调：核这一张，返回总分、每格的问题、fails（必须改）/ warns（提醒）、最弱的几格，并存进本机选题库（返回 topic_id；"
                    "改完带同一个 topic_id 再核，不多存；save=false 只核不存）。card 的格式：{one_thing: \"这期就讲……\", "
                    "cells: {\"1\": {landing: 这一格在这期的落点, score: 0|1|2, source: 第 3 格的出处}, …到 \"8\"}, "
                    "titles: [{text, hook: 你的事|反常的数|判断, plain: 是不是直白版}, …3 个], cover_lines: [第 1 行, 第 2 行], "
                    "title_delivers: 标题说的事片里是不是都有}。"
                    "用法：创作者说「帮我找选题」「这个题能不能做」时，先不带参数看规矩，按他的赛道出 3 张候选卡各核一次，"
                    "把过线的念给他挑（没过的说差在哪一格），他定了调 topic_cards(action=\"pick\")。分由你对着落点打，拿不准打 1，不要为了过线打高；"
                    "落点要写这一期具体的东西（哪个数、哪个人、哪个画面），空话算没填。只核文字，不联网搜热点：最近的事由你和创作者提供。",
     S({"card": {"type": "object"}, "topic_id": STR, "series": STR, "save": {"type": "boolean"}}),
     lambda k, a: k.check_topic(a.get("card"), a.get("topic_id"), a.get("series"), a.get("save", True) is not False)),
    ("topic_cards", "【选题库】创作者攒着的选题，存在本机（MEDIAR_HOME/topics/），不联网。action：list 列出来（status 可选 idea 备选 / "
                    "picked 定了要做 / published 发了 / dropped 不做了；返回 counts 和 picked）；add 先记一个想法（one_thing=一句话，可带 series、note；"
                    "只记不核，similar 提醒跟库里哪张撞了）；get 看一张的全部；pick 定了做这张；drop 不做了（note 写为什么）；restore 放回备选。"
                    "创作者随口说「这个以后可以讲」时用 add 记下；要开工时用 list 把过线的念给他挑。核分用 check_topic。",
     S({"action": {"type": "string", "enum": ["list", "add", "get", "pick", "drop", "restore"]}, "topic_id": STR, "one_thing": STR,
        "series": STR, "note": STR, "status": {"type": "string", "enum": list(studio_topics.STATUSES)}, "limit": {"type": "integer"}}),
     lambda k, a: k.topic_cards(a.get("action", "list"), a.get("topic_id"), a.get("one_thing"), a.get("series"), a.get("note"),
                                a.get("status"), a.get("limit"))),
    ("publish_ledger", "【发布账本】发了哪条、发布后的数、复盘定下来要改的那件事，存在本机（MEDIAR_HOME/ledger/），不联网、不登录任何平台："
                       "数由创作者从平台后台读了告诉你（念出来或者贴截图上的字都行）。action：log 记一条发出去的片（title、platform、duration_s 成片秒数、"
                       "published_at 如 \"2026-12-15 20:00\"（「12月15日 20:00」「昨天 21:00」也认，刚发的不用写）、series 系列或合集、"
                       "topic_id 对上选题卡、url；带 work 是改那一条）；"
                       "snapshot 记一次读数（work、window=24h|72h|7d（也收 1h / 6h / 30d）、metrics={后台的名字: 数}，中文名直接写："
                       "播放、曝光、点击率、2秒跳出率、5秒完播率、平均播放时长、完播率、点赞、评论、收藏、分享、涨粉、主页访问；"
                       "「1.2万」「33%」「0:51」都认；retention=[{t: \"0:14\", own: 25.5, peer: 28.6}] 是流失曲线上读到的点，有就给）；"
                       "list 列出来（due 是到了该读数还没读的）；get 看一条；summary 总账（每个系列占多少播放和新粉、最近发了几条）；"
                       "conclude 记下复盘的结论（work、next_change=创作者挑定的「下一期要改的一件事」）；remove 删一条（先问创作者）。"
                       "work 可以写编号、\"latest\"（最近发的一条）或标题里的几个字。创作者说「发了」就 log；过了 24 小时他再来时先看 due。",
     S({"action": {"type": "string", "enum": ["log", "snapshot", "list", "get", "summary", "conclude", "remove"]}, "work": STR,
        "title": STR, "platform": STR, "duration_s": {}, "published_at": STR, "url": STR, "series": STR,
        "tags": {"type": "array", "items": STR}, "topic_id": STR, "case_dir": STR,
        "window": {"type": "string", "enum": list(studio_ledger.WINDOWS)}, "metrics": {"type": "object"},
        "retention": {"type": "array", "items": {}}, "next_change": STR, "limit": {"type": "integer"}}),
     lambda k, a: k.publish_ledger(a.get("action", "list"), a.get("work"), a.get("title"), a.get("platform"), a.get("duration_s"),
                                   a.get("published_at"), a.get("url"), a.get("series"), a.get("tags"), a.get("topic_id"),
                                   a.get("case_dir"), a.get("window"), a.get("metrics"), a.get("retention"), a.get("next_change"),
                                   a.get("limit"))),
    ("review_performance", "【数据复盘：观众在哪一关走掉，下一期改哪一件事】拿账本里一条片的数按四关看：① 被点开 → ② 不划走 → ③ 看得久 → ④ 有动作"
                           "（收藏、关注、转发）。每一项先跟创作者自己同长度的片比（有数的片攒够了才比），再看粗参照线；从前往后第一关没过的就是"
                           "「先改这一关」（weakest），返回一句能照念的话（say）、三个具体改法（options）、这一关该回头看选题卡的哪几格和稿子的哪里"
                           "（weakest.back_to）、流失曲线上掉得最多的一段（retention，有曲线才有）、关注那一步的数（follow）。"
                           "verdict 写着是哪种情况：fix 先改 weakest 这一关；all_pass 有数的几关都过了；thin 播放太少，只记数，照实告诉创作者过几天再读；"
                           "no_data 记的项不够下结论，请他把后台别的几项补上。后两种不要硬给建议。"
                           "参数：work（编号 / \"latest\" / 标题里的几个字，不给是最近发的一条）、window（不给用最晚的一次读数）；"
                           "也可以带 metrics（+ window）一步记数加复盘，或者只带 retention 给记过数的那次补一条流失曲线。"
                           "发到云端的只有时长和数字，没有标题、稿子、链接。"
                           "拿到结果：把 say 讲给创作者，用 interview(action=\"ask\") 让他在 options 里挑一个（可以自己说），"
                           "挑定了调 publish_ledger(action=\"conclude\", work=…, next_change=…)。一期只改一件事。"
                           "参照线是粗线：平台不同、赛道不同差得远，创作者自己的片攒够了以他自己的为准（notes 里会说现在按哪个看）。",
     S({"work": STR, "window": {"type": "string", "enum": list(studio_ledger.WINDOWS)}, "metrics": {"type": "object"},
        "retention": {"type": "array", "items": {}}}),
     lambda k, a: k.review_performance(a.get("work"), a.get("window"), a.get("metrics"), a.get("retention"))),
    ("configure_brand", "【创作者专属品牌档案：Slogan / 身份句 / UI 配色确认与保存】查看（action=get）、保存（action=set）或重置（action=reset）创作者自己的频道名、片尾 Slogan、"
                        "可选口播身份句（use_identity_line=false 为纯内容不报身份）以及视频 UI 主色（6 套高定克制主题：obsidian_gold / cobalt_tech / crimson_press / emerald_quant / violet_studio / signal_orange，"
                        "或传任意自定义品牌色 accent_hex 如 #0EA5E9）。保存到 MEDIAR_HOME/brand_profile.json，一次确认长期复用。使用引擎 S 写稿或出片前必须先检查并经创作者本人确认，严禁替用户硬套固定颜色或他人 Slogan。",
     S({"action": {"type": "string", "enum": ["get", "set", "reset"]}, "channel_name": STR, "slogan": STR,
        "identity_line": STR, "use_identity_line": {"type": "boolean"}, "theme": STR, "accent_hex": STR,
        "panel_tone": {"type": "string", "enum": ["warm", "cool"]},
        "cta_buttons": {"type": "array", "items": STR}}),
     lambda k, a: k.configure_brand(
         a.get("action", "get"), a.get("channel_name"), a.get("slogan"), a.get("identity_line"),
         a.get("use_identity_line"), a.get("theme"), a.get("accent_hex"), a.get("panel_tone"), a.get("cta_buttons"))),
    ("list_engine_s_components", "查看引擎 S v1.4 全部 40 个意图组件目录（支持 family/query 过滤，含使用场景与 props）及 6 套内置高定 UI 配色方案（支持自定义 HEX 主色）。免费。",
     S({"family": STR, "query": STR, "limit": INT}),
     lambda k, a: k.list_engine_s_components(a.get("family"), a.get("query"), int(a.get("limit") or 100))),
    ("render_engine_s", "【引擎 S v1.4 舞台渲染器】将案例目录（含 engine_s_spec.json、clips.json 与逐字对齐口播）渲染为 16:9 / 9:16 流动实拍铺底 1080p 成片 + 可编辑多轨 .fcproj + 逐帧排版与全片 QA 报告。"
                        "出完片结果里 editor_project 是工程路径：已连着 mediarcut 桌面版时自动打开给创作者预览，没连时 open_in_editor=true 起桌面版打开，或之后调 open_project。"
                        "未配置个人品牌档案且未传 brand 参数时会返回 [brand_confirm_required]，须先向创作者确认专属 UI 配色与 Slogan 并调 configure_brand 后再渲染。"
                        "访谈「规划后」这一段没确认时返回 [interview_required] 和要问的题；ratios 不给时按访谈定的平台出；出完片结果里的 interview 是「出片后」的题。",
     S({"case_dir": STR, "spec_file": STR, "ratios": {"type": "array", "items": STR}, "out_dir": OUT_DIR, "name": STR,
        "concurrency": INT, "brand": {"type": "object"}, "offline_assets": {"type": "boolean"},
        "run_qa": {"type": "boolean"}, "reuse_stages": {"type": "boolean"}, "return_image": {"type": "boolean"},
        "open_in_editor": {"type": "boolean"}, "interview_id": STR}, ["case_dir"]),
     lambda k, a: k.render_engine_s(
         a["case_dir"], a.get("spec_file", "engine_s_spec.json"), a.get("ratios"), a.get("out_dir"),
         a.get("name", "engine_s"), int(a.get("concurrency") or 3), a.get("brand"),
         bool(a.get("offline_assets")), a.get("run_qa", True) is not False, bool(a.get("reuse_stages")),
         a.get("return_image", True) is not False, a.get("open_in_editor"), a.get("interview_id"))),
    ("list_engine_a_templates", "查看引擎 A v6.16 全部 45 套全模态视觉模板目录（支持 family/query 过滤，含 CV_01..07 母版 + KT_01..08 + CH_01..07 + DS_01..05 + MC_01..05 + IM_01..03 + OV_01..10）及 6 套内置高定 UI 配色（支持自定义 HEX 主色）。免费。",
     S({"family": STR, "query": STR, "limit": INT}),
     lambda k, a: k.list_engine_a_templates(a.get("family"), a.get("query"), int(a.get("limit") or 100))),
    ("render_engine_a", "【引擎 A v6.16 全模态主渲染器】将案例目录（含 engine_a_spec.json、clips.json 与逐字对齐口播）渲染为 16:9 + 9:16 全模态（强相关实拍+OV_*透明锚点 × 实拍铺底/微动态母版舞台 × 圆角梗图视窗 × 可选数字人）1080p 双母版 + 可编辑多轨 .fcproj + 全栈 G4–G18 QA 报告。"
                        "出完片结果里 editor_project 是工程路径：已连着 mediarcut 桌面版时自动打开给创作者预览，没连时 open_in_editor=true 起桌面版打开，或之后调 open_project。"
                        "未配置个人品牌档案且未传 brand 参数时会返回 [brand_confirm_required]，须先向创作者确认专属 UI 配色与 Slogan 并调 configure_brand 后再渲染。"
                        "访谈「规划后」这一段没确认时返回 [interview_required] 和要问的题；ratios 不给时按访谈定的平台出；出完片结果里的 interview 是「出片后」的题。",
     S({"case_dir": STR, "spec_file": STR, "ratios": {"type": "array", "items": STR}, "out_dir": OUT_DIR, "name": STR,
        "concurrency": INT, "brand": {"type": "object"}, "run_qa": {"type": "boolean"}, "return_image": {"type": "boolean"},
        "open_in_editor": {"type": "boolean"}, "interview_id": STR}, ["case_dir"]),
     lambda k, a: k.render_engine_a(
         a["case_dir"], a.get("spec_file", "engine_a_spec.json"), a.get("ratios"), a.get("out_dir"),
         a.get("name", "final"), int(a.get("concurrency") or 3), a.get("brand"),
         a.get("run_qa", True) is not False, a.get("return_image", True) is not False, a.get("open_in_editor"),
         a.get("interview_id"))),
    ("list_providers", "查看当前生效的配音、数字人、生图服务（配音 / 数字人：单次入参 BYOK → MEDIAR_HOME/providers.json / MEDIAR_* → 贾维斯托管 JARVIS_* → 本地/直通兜底；"
                       "生图：单次入参 → providers.json 的 image → 已连接的 mediar 账号（经 mediar 生成、按张扣钱包）；密钥自动脱敏）。",
     S({}), lambda k, a: k.list_providers()),
    ("configure_providers", "保存创作者自己的服务配置到 MEDIAR_HOME/providers.json（默认 ~/.mediar/，只有本人能读写）：tts、avatar；"
                            "image 是生图（OpenAI 格式的 /v1/images/generations：api_base、api_key、model；写 {provider: \"hub\"} 就一定用 mediar 账号生成）。"
                            "每一节和已有的合并，字段给 null 删掉。key 只问创作者要、不要自己编。",
     S({"tts": {"type": "object"}, "avatar": {"type": "object"}, "image": {"type": "object"}, "config_path": STR}),
     lambda k, a: k.configure_providers(a.get("tts"), a.get("avatar"), a.get("config_path"), a.get("image"))),
    ("synthesize_voice", "【可插拔 TTS 语音合成 + 统一逐字时间戳】支持用户 BYOK（openai_compatible/elevenlabs/minimax/custom_http）、贾维斯配置（jarvis）及本地/直通（local_say/passthrough）；"
                         "支持整段 text 或按场景 segments 分镜合成、以及 target_duration_s 自动匹配语速与字数精简建议，输出统一 48kHz WAV 与 .words.json 逐字时间戳（可直接喂给 create_video 或 import_word_timing）。",
     S({"out_path": OUT_PATH, "text": STR, "segments": {"type": "array", "items": {"type": "object"}},
        "provider_config": {"type": "object"}, "speed": NUM, "target_duration_s": NUM, "language": STR, "gap_s": NUM}),
     lambda k, a: k.synthesize_voice(
         a.get("out_path"), a.get("text", ""), a.get("segments"), a.get("provider_config"),
         a.get("speed", 1.0), a.get("language", "zh"), a.get("gap_s", 0.16), a.get("target_duration_s"))),
    ("generate_illustrations", "【示意图：AI 生成，按张收费，先报价、创作者同意了才生成】给口播里打比方、讲抽象概念的地方画一张示意图（比喻、概念、道具和氛围）。"
                               "示意图不是证据：截图、数据图、表格、文件、新闻、标志、实物照片、真人一律不画（云端核对，越界的整批不生成、不花钱），这些要真材料。"
                               "\n【怎么用】items 直接用 plan_video 的 asset_requests 里 kind=illustration 的那几条（subject 要画的东西、at 念到哪几个字时出、nth、style、size），"
                               "或者自己写 {subject, at}。第一次调只报价、不生成，报 [cost_confirm_required]（几张、每张多少、从 mediar 钱包还是创作者自己的生图服务扣）："
                               "把报价原样告诉创作者，他同意了再调一次，items 不变、加 accept_quote（报价里给的编号，30 分钟内有效）；他不同意就不生成，那几句照常不放示意图。"
                               "不要替创作者同意，也不要一次报价生成多批。"
                               "\n【生成以后】结果里的 illustrations 原样放进 plan_video 的 media_inputs.illustrations 再规划一次：念到 at 时出，同一段有证据或实拍时让给真材料。"
                               "图上不加任何标识，发布时由创作者自己在平台上声明含 AI 生成的画面。不给 out_dir 时放工作区 media/ 下新建的目录。",
     S({"items": {"type": "array", "items": {"type": "object"}}, "accept_quote": STR, "out_dir": STR, "accent": STR,
        "provider_config": {"type": "object"}}, ["items"]),
     lambda k, a: k.generate_illustrations(a.get("items"), a.get("accept_quote"), a.get("out_dir"), a.get("accent", ""),
                                           a.get("provider_config"))),
    ("generate_avatar", "【可插拔数字人生成与口型同步锁（G10）】支持用户 BYOK（heygen/custom_http）、贾维斯网关（jarvis）与本地直通（passthrough）；"
                        "强制校验数字人视频自带原生音轨与口型时长误差（≤0.08s），并生成厂商中立的 .avatar_job.json 清单。",
     S({"out_path": OUT_PATH, "audio_path": STR, "audio_url": STR, "text": STR, "ratio": STR,
        "case_id": STR, "expected_duration_s": NUM, "speed": NUM, "provider_config": {"type": "object"}}),
     lambda k, a: k.generate_avatar(
         a.get("out_path"), a.get("audio_path"), a.get("audio_url"), a.get("text", ""),
         a.get("ratio", "16x9"), a.get("case_id", ""), a.get("expected_duration_s"),
         a.get("speed", 1.0), a.get("provider_config"))),
    ("mediar_account", "mediar 账号：action=status 看连没连、有没有订阅；connect 发起连接（返回网址和验证码，请用户在浏览器里登录并确认）；"
                       "wait 等用户确认（最多 timeout_s 秒，默认 60）；account_center 拿一个免登录的账号中心链接（开通、续费、充值，2 分钟内点一次有效）；"
                       "disconnect 断开。收费工具报 [login_required] 时 connect，报 [no_active_entitlement] 时 account_center。不经手密码，免费。",
     S({"action": {"type": "string", "enum": ["status", "connect", "wait", "account_center", "disconnect"]}, "timeout_s": NUM}),
     lambda k, a: k.mediar_account(a.get("action", "status"), a.get("timeout_s", 60))),
    ("mediar_runtime", "mediar 运行时组件（编辑器等）：action=status 看装没装（有下载站时也报 mediar 有没有新版本，update.available）；install 在后台按清单下载、核对校验值、装上"
                       "（component 不给就装刚才缺的编辑器；会下载约 100 MB，先征得创作者同意）；wait 等装完（最多 timeout_s 秒，默认 50，"
                       "没装完就告诉创作者进度、再 wait）。改片工具报 [editor_missing] 时用它；dissect_reference_video 报 [research_deps_missing] 时"
                       "先把报错里的大小和来源告诉创作者，他同意了再 install component=\"research\"（拆参考视频扩展，约 550 MB）。"
                       "update 把 mediar 换成新版本（验过签名、核对校验值，旧版本留着能回退），先问创作者，装好要重开 mediar 才用上。免费。",
     S({"action": {"type": "string", "enum": ["status", "install", "update", "wait"]}, "component": STR, "timeout_s": NUM}),
     lambda k, a: k.mediar_runtime(a.get("action", "status"), a.get("component"), a.get("timeout_s", 50))),
    ("mediar_status", "【mediar 一体化运行时与三态授权体检】查看内置/本机 FFmpeg（及 LGPL 硬件 H.264 编码器）、Node、Chromium、filmcraft-cli、可选 Remotion 扩展、"
                      "三态订阅租约（standalone / mcp / jarvis）与 TTS/数字人 Provider 状态（密钥自动脱敏）。",
     S({}), lambda k, a: k.mediar_status()),
]


PARAM_HINTS = {
    "spec": "出片规格（先调 plan_video，把它返回的 draft_spec 原样交进来）", "theme_lines": "封面主标题，每行一项的列表",
    "project_dir": "create_video 生成的项目目录（结果里的 project_dir）",
    "video_path": "视频文件的路径", "script_text": "口播稿全文", "titles": "视频标题，给 3 个备选的列表，第一个是主标题",
    "inputs": "素材文件或目录的路径列表", "duration_s": "总时长（秒）", "element": "元素 id（timeline_overview 或 find_elements 里看）",
    "text": "要写的字", "prompt": "用户想做什么片子的原话", "scene_id": "场景 id（studio_manifest.json 里）", "updates": "要改的字段",
}


def missing_args(name, args):
    """按工具 inputSchema 的 required 查参数，缺了报「缺少参数 x：是什么」（问-22：以前直接 KeyError: 'out_dir'）"""
    schema = next((s for n, _, s, _ in TOOLS if n == name), None) or {}
    miss = [k for k in schema.get("required", []) if args.get(k) is None]
    if miss:
        props = schema.get("properties", {})
        parts = [f"{k}：{PARAM_HINTS.get(k) or props.get(k, {}).get('description') or '必填'}" for k in miss]
        raise SkillError(f"{name} 缺少参数 " + "；".join(parts))


def verdict(res):
    """改片技能的顶层 ok：改动做成了、而且没有这次新出的质检 fail 才是 true。做成了但质检新出了 fail 时 ok=false、done=true，
    agent 要先处理或撤销（0.3 第一轮子 agent 测试：金句条落到来源行轨上，qa 挂了顶层却是 ok:true）"""
    qa = res.get("qa") if isinstance(res, dict) else None
    if isinstance(qa, dict) and res.get("ok"):
        new_fail = [m for m in qa.get("this_step", qa.get("new", qa.get("fail", []))) if m in (qa.get("fail") or [])]
        if new_fail:
            res.update(ok=False, done=True, attention="改动已经做了，但质检有这一步新出的 fail（见 qa.this_step）：先处理"
                                                      "（改字、挪位置、改时间），或者 undo 撤回，处理完再跟用户说改好了")
    return res


def log_call(skills, p, res, t0):
    """每次工具调用记一行到 <记录目录>/mediar_tool_calls.jsonl：哪个技能、参数、ok、耗时。真模型的请求不经过本机，
    harness 的会话记录各家格式不同（贾维斯是压缩的），核对 agent 调了什么就看这个"""
    if not skills.log_dir:
        return
    try:
        os.makedirs(skills.log_dir, exist_ok=True)
        r = res if isinstance(res, dict) else {}
        row = {"at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "tool": p.get("name"), "args": studio_support.redact(p.get("arguments") or {}),
               "ok": r.get("ok"), "seconds": round(time.perf_counter() - t0, 3)} | (
               {"error": studio_support.scrub_patterns(str(r["error"]))[:300]} if r.get("error") else {}) | (
               {"skill": r["skill"]} if r.get("skill") else {}) | (
               {"cost_cny": r["cost"].get("total_cny")} if isinstance(r.get("cost"), dict) else {})
        with open(os.path.join(skills.log_dir, "mediar_tool_calls.jsonl"), "a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    except OSError:   # 记不下来不影响技能本身
        pass


def serve(skills, fin=None, fout=None):
    fin, out = fin or sys.stdin, fout or sys.stdout

    def send(msg):
        out.write(json.dumps(msg, ensure_ascii=False) + "\n")
        out.flush()

    handlers = {name: fn for name, _, _, fn in TOOLS}
    skills.write_extensions()   # 右栏「mediar 工具」一打开就知道扩展装没装
    skills.write_growth()       # 也知道哪条片到了该读数的时间（创作者隔天回来，不用等 agent 先调工具）

    for line in fin:
        if not line.strip():
            continue
        msg = json.loads(line)
        mid, method = msg.get("id"), msg.get("method")
        if mid is None:   # 通知
            continue
        if method == "initialize":
            send({"jsonrpc": "2.0", "id": mid, "result": {
                "protocolVersion": msg.get("params", {}).get("protocolVersion", "2025-06-18"),
                "capabilities": {"tools": {}}, "serverInfo": {"name": "mediar-skills", "version": "0.5"},
                "instructions": "mediar 技能层分两条主路："
                                "① 从口播和素材做一条新片子：创作者拖进素材时先 prepare_user_footage；用 check_script 体检口播稿；"
                                "再调 plan_video(prompt, script, media_inputs) 让逐词导演逐句排画面，看返回的 beat_sheet（每句上什么画面、锚在哪几个字、哪张证据绑哪句），要改就传 cues 再规划；"
                                "确认后把 draft_spec 原样交给 create_video 出片（MP4 + 可编辑 .fcproj + 审片总览图），看图验收，小改用 rerender_scene。"
                                "画面要的是和口播对得上的证据（官网截图、真实数据图、实物照片），缺的看 asset_requests 去要或用 capture_web_evidence 截，不要拿无关空镜凑。"
                                "② 改已有 FilmCraft 工程：先 timeline_overview / find_elements 找到元素 id（用户说「这条」「这里」时先 editor_context），"
                                "再用技能改；每个技能的结果里都带质检（qa），有 fail 要先处理；每个技能都能 undo 整条撤回。"
                                "元素 id（V7#14）按轨道上的先后编号，拆、删、合并以后会变：用返回值里的新 id，或者用 clip:<片段号>（不变）。"
                                "③ 出片、改片、封面、配音这些收费工具被拒时，报错是「[码] 对用户说的话 下一步：你该做的」：把对用户说的话转告用户"
                                "（可以换成自己的口吻，网址、验证码、套餐名不要漏），再照「下一步」做。码有四种：[login_required] 要连接或重连账号"
                                "（mediar_account 的 connect，再 wait）；[no_active_entitlement] 没有能用的订阅（mediar_account 的 account_center 拿链接给用户开通）；"
                                "[lease_expired] 离线太久，请用户联网；[hub_unreachable] 这次没连上 mediar 服务器，过一会儿再试。连好或开通以后重做被拒的那一步，"
                                "不用用户再说一遍原话。不要向用户要密码。"}})
        elif method == "tools/list":
            send({"jsonrpc": "2.0", "id": mid, "result": {"tools": [
                {"name": n, "description": d, "inputSchema": s} for n, d, s, _ in TOOLS]}})
        elif method == "tools/call":
            p = msg.get("params", {})
            t0 = time.perf_counter()
            try:
                with contextlib.redirect_stdout(sys.stderr):
                    res = skills.call_tool(p["name"], p.get("arguments") or {})
                log_call(skills, p, res, t0)
                skills.write_state(p.get("name"), res)
                skills.write_studio(p.get("name"), p.get("arguments") or {}, res)
                image = res.pop("_image", None) if isinstance(res, dict) else None
                content = [{"type": "text", "text": json.dumps(res, ensure_ascii=False)}]
                if image and os.path.isfile(image):
                    attach_path = Path(image)
                    try:
                        if attach_path.stat().st_size > 900_000:
                            comp = compact_contact_sheet_jpg(attach_path, max_bytes=450_000)
                            if comp.is_file() and comp.stat().st_size > 0:
                                attach_path = comp
                    except Exception:
                        pass
                    mime = "image/jpeg" if str(attach_path).lower().endswith((".jpg", ".jpeg")) else "image/png"
                    with open(attach_path, "rb") as f:
                        content.append({"type": "image", "mimeType": mime, "data": base64.b64encode(f.read()).decode("ascii")})
                send({"jsonrpc": "2.0", "id": mid, "result": {"content": content}})
            except (SkillError, FilmCraftError, KeyError, ValueError, OSError) as e:
                log_call(skills, p, {"ok": False, "error": f"{type(e).__name__}: {e}"}, t0)
                send({"jsonrpc": "2.0", "id": mid, "result": {"isError": True, "content": [{"type": "text", "text": f"{type(e).__name__}: {e}"}]}})
            except Exception as e:   # noqa: BLE001  技能层自己的毛病也不能把服务弄挂：报回去，细节进 stderr
                import traceback
                traceback.print_exc(file=sys.stderr)
                log_call(skills, p, {"ok": False, "error": f"技能层内部错误 {type(e).__name__}: {e}"}, t0)   # mediar logs --errors 看得到
                send({"jsonrpc": "2.0", "id": mid, "result": {"isError": True, "content": [
                    {"type": "text", "text": f"技能层内部错误 {type(e).__name__}: {e}（这是 mediar 的 bug，不是你的参数问题）"}]}})
        elif method == "ping":
            send({"jsonrpc": "2.0", "id": mid, "result": {}})
        else:
            send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"不支持 {method}"}})


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stdin.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", default=None, help="无头：必须给；桌面版：可选，连上以后在桌面版里打开它")
    ap.add_argument("--bridge", default=None, help="连已经开着的桌面版（filmcraft --control 端口）：127.0.0.1:端口；令牌放环境变量 FILMCRAFT_CONTROL_TOKEN")
    ap.add_argument("--launch", default=None, help="第一次要用时自己起桌面版：auto（和 filmcraft-cli 放在一起的那个）或可执行文件路径")
    ap.add_argument("--studio-only", action="store_true", help="只用 mediar Studio 从 0 制作/审片工具，不连 FilmCraft 桌面版")
    ap.add_argument("--mode", choices=["standalone", "mcp", "jarvis"], default=None, help="运行形态：standalone(独立版)/mcp(通用MCP订阅)/jarvis(贾维斯直启)")
    ap.add_argument("--enforce-auth", action="store_true", help="强制校验订阅租约（生产发行态开启；开发默认放行）")
    ap.add_argument("--save-to", default=None, help="存盘路径；无头不给就原地保存，桌面版不给就存到桌面版当前的工程路径")
    ap.add_argument("--log-dir", default=None)
    ap.add_argument("--workspace", default=None, help="Studio 工具不给 out_dir / out_path 时放在这里（环境变量 MEDIAR_WORKSPACE 优先；都没有是 ~/Mediar）")
    ap.add_argument("--no-frames", action="store_true", help="改片以后不截改前 / 改后两帧（默认截，给贾维斯界面里的 mediar 卡片看）")
    ap.add_argument("--tcp", type=int, default=None, help="改走 127.0.0.1 上的 TCP（一行一条 JSON-RPC），会话一直开着，客户端可以断开重连；配 scripts/mediar_cli.py 用")
    a = ap.parse_args()
    if not (a.project or a.bridge or a.launch or a.studio_only):
        ap.error("无头要 --project；连桌面版要 --launch 或 --bridge；纯 Studio 创作加 --studio-only")
    skills = Skills(a.project, a.log_dir, a.save_to, bridge=a.bridge, launch=a.launch)
    skills.workspace = a.workspace
    skills.frames = not a.no_frames
    skills.launch_mode = a.mode
    skills.enforce_auth = bool(a.enforce_auth or os.environ.get("MEDIAR_ENFORCE_AUTH", "0").strip() == "1")
    skills.write_account()   # 设置页「mediar 账号」一打开就有东西看
    skills.watch_account()
    skills.check_update_later()
    try:
        if a.tcp:
            import socket
            srv = socket.create_server(("127.0.0.1", a.tcp))
            print(f"mediar 技能层在 127.0.0.1:{a.tcp}", flush=True)
            while True:
                conn, _ = srv.accept()
                with conn, conn.makefile("r", encoding="utf-8", newline="\n") as fin, conn.makefile("w", encoding="utf-8", newline="\n") as fout:
                    serve(skills, fin, fout)
        else:
            serve(skills)
    finally:
        skills.fc.close()


if __name__ == "__main__":
    main()
