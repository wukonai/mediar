"""收费工具被拒时说什么（开发文档 A-9）。纯函数：不联网、不读文件，按已知的状态挑一句话。

`denial()` 返回 {"code", "say", "next"}：
- code：固定的码，贾维斯卡片和 agent 按它分支（见 CODES）；
- say：对创作者说的话，agent 转述给人听，所以不出现工具名、文件名、英文原因；
- next：给 agent 的下一步（调哪个工具、什么时候重做）。
`error_text()` 把它拼成 SkillError 的文字：「[code] say 下一步：next」。

设备不符、设备超限要等 Hub 有设备表（B-6）再加。
"""
from __future__ import annotations

from typing import Dict, Optional

# login_required：没连接账号，或者要重新连接；no_active_entitlement：连了但没有能用的订阅（去账号中心）；
# lease_expired：离线太久，联网就好；hub_unreachable：本机没有能用的授权，而这次没能从 Hub 拿到。
CODES = ("login_required", "no_active_entitlement", "lease_expired", "hub_unreachable")

PLAN_NAMES = {
    "mediar_mcp": "MCP 订阅版",
    "mediar_standalone": "独立完整版",
    "mediar_pro": "专业版",
    "jarvis_managed": "贾维斯托管版",
    "jarvis_all": "贾维斯全家桶",
    "enterprise": "企业版",
    "mediar_trial": "7 天试用",
}
MODE_WHERE = {
    "standalone": "在 mediar 独立版 App 里",
    "mcp": "在编辑器里接 mediar（MCP）",
    "jarvis": "在贾维斯里",
}

_CONNECT_NEXT = ('调 mediar_account(action="connect") 拿网址和验证码交给用户，再 mediar_account(action="wait") 等用户确认；'
                 "连好后重做被拒的这一步。")


def _account_center_next(hub: str) -> str:
    tail = f"（或者让用户直接打开 {hub}/account 自己登录）" if hub else ""
    return ('调 mediar_account(action="account_center") 拿一个 2 分钟内有效的免登录链接交给用户' + tail
            + "；用户说开通好了以后重做被拒的这一步，不用重新连接。")


def denial(*, mode: str, connected: bool, user: str = "", hub: str = "", lease_reason: str = "",
           plan: str = "", refresh_code: str = "", refresh_text: str = "") -> Dict[str, str]:
    """挑出被拒时的码和话。

    mode：standalone / mcp / jarvis；connected：本机有没有登录会话；lease_reason：本机租约验不过的原因
    （entitlement.verify_lease_document 的 reason）；plan：租约上的套餐；refresh_code / refresh_text：
    这次（或最近一次）去 Hub 续租失败的 AuthError.code 和文字，没去或成功了是空。
    """
    hub = (hub or "").rstrip("/")
    who = f"「{user}」" if user else ""
    term = "（也可以在终端里运行 mediar auth login 连接。）" if mode == "mcp" else ""
    if not connected:
        return {"code": "login_required",
                "say": "这个功能要先连接 mediar 账号，只要连一次：我给你一个网址和验证码，你在浏览器里登录或注册，"
                       "核对验证码一样后点确认。" + term,
                "next": _CONNECT_NEXT}
    if refresh_code == "login_required":
        return {"code": "login_required",
                "say": f"mediar 账号{who}在这台机器上的登录失效了（可能在账号中心退出了这一处，或者很久没用），要重新连接一次。" + term,
                "next": _CONNECT_NEXT}
    if refresh_code == "device_limit":
        return {"code": "login_required",
                "say": f"这台电脑上的 mediar 账号{who}被下线了：同一个账号同时能用的设备数有上限（默认 3 台），别的设备登录后这台最久没用"
                       "（或者在账号中心把它移除了）。重新连接一次就能接着用（设备满了的话，另外几台里最久没用的那台会被挤下去）。" + term,
                "next": _CONNECT_NEXT}
    if refresh_code == "device_mismatch":
        return {"code": "login_required",
                "say": f"这台电脑上的 mediar 登录{who}是从别的电脑拷过来的，不能直接用，要在这台电脑上重新连接一次。" + term,
                "next": _CONNECT_NEXT}
    if refresh_code == "key_mismatch":
        return {"code": "hub_unreachable",
                "say": "这台机器连的 mediar 服务器和上次登录时的身份对不上，为了安全先不放行。请确认服务器地址没有被改过；"
                       "如果是管理员换了服务器，要管理员告诉你怎么处理。",
                "next": "把这句话转告用户，不要自己断开或重连账号；用户确认地址没问题后再重做。"}
    if lease_reason.startswith("plan_not_allowed"):
        name = PLAN_NAMES.get(plan, plan or "现在的套餐")
        return {"code": "no_active_entitlement",
                "say": f"你现在的套餐是「{name}」，{MODE_WHERE.get(mode, '这里')}用不了。"
                       "在账号中心换成能在这里用的套餐（比如独立完整版）后再说一遍刚才的要求。",
                "next": _account_center_next(hub)}
    if refresh_code == "no_active_entitlement":
        return {"code": "no_active_entitlement",
                "say": f"mediar 账号{who}还没有有效的订阅（或者订阅到期了），这个功能要订阅后才能用。"
                       "我给你一个账号中心的链接，在那里开通，开通后跟我说一声。",
                "next": _account_center_next(hub)}
    if refresh_code == "network":
        if lease_reason == "lease_expired":
            return {"code": "lease_expired",
                    "say": "mediar 离线用得太久了，要联网确认一次订阅。联网后再说一遍刚才的要求就行。",
                    "next": "等用户说联网了再重做这一步，会自动续授权；不用重新连接账号。"}
        return {"code": "hub_unreachable",
                "say": "连不上 mediar 服务器，没法确认你的订阅。检查一下网络，过一会儿再说一遍刚才的要求。",
                "next": f"等一会儿重做这一步；一直不行就调 mediar_account(action=\"status\") 看服务器地址（现在是 {hub or '没设'}）对不对。"}
    if refresh_code:
        return {"code": "hub_unreachable",
                "say": "mediar 服务器这会儿没给授权，过一会儿再说一遍刚才的要求。",
                "next": f"等一会儿重做这一步（服务器说：{refresh_text or refresh_code}）。"}
    if lease_reason in ("", "no_lease_file", "lease_expired"):
        # 没去续（刚续过、还在 10 秒间隔里）或者续成功了却还是没有能用的租约：按没订阅处理
        return {"code": "no_active_entitlement",
                "say": f"mediar 账号{who}现在没有能用的订阅，这个功能要订阅后才能用。我给你一个账号中心的链接，在那里看看订阅状态或者开通。",
                "next": _account_center_next(hub)}
    if lease_reason in ("device_mismatch", "device_missing"):
        # 登录着时会先自动去 Hub 换一张这台电脑的；到这里是没换成（或者没登录，上面已经按没连接说了）
        return {"code": "login_required",
                "say": "这台电脑上的 mediar 授权是从别的电脑带过来的（或者 mediar 的数据目录换过），要在这台电脑上重新连接一次账号。" + term,
                "next": '先调 mediar_account(action="disconnect")，再按连接的步骤：' + _CONNECT_NEXT}
    # 签名不对、文件坏了、公钥丢了：本机的授权文件不可信，重新连接会重新取公钥和租约
    return {"code": "login_required",
            "say": "这台机器上的 mediar 授权文件对不上（可能被改过或者损坏了），要重新连接一次账号。" + term,
            "next": '先调 mediar_account(action="disconnect")，再按连接的步骤：' + _CONNECT_NEXT}


def error_text(d: Dict[str, str]) -> str:
    """拼成收费工具的报错文字：开头是固定的 [code]，卡片取 say 显示，agent 按 next 做。"""
    return f"[{d['code']}] {d['say']} 下一步：{d['next']}"


def parse(text: Optional[str]) -> Optional[Dict[str, str]]:
    """error_text 的反向：从报错文字里取回 code / say / next，不是这种报错返回 None。"""
    t = str(text or "")
    for code in CODES:
        head = f"[{code}] "
        i = t.find(head)   # MCP 结果里前面可能还有「SkillError: 」
        if i >= 0:
            say, _, nxt = t[i + len(head):].partition(" 下一步：")
            return {"code": code, "say": say, "next": nxt}
    return None
