"""Windows 上像人一样往 FilmCraft 的 Agent 面板里点和打字：鼠标、键盘都走系统的 SendInput（不经过浏览器的调试口），
测的是系统的输入能不能进到嵌在 FilmCraft 窗口里的 webview。打字用 KEYEVENTF_UNICODE：一个字一个 WM_CHAR，
和输入法选好字以后交给程序的那一步一样（输入法的候选框本身没测，要人试）。只在 Windows 上能用。
"""
import ctypes
import time

KEYEVENTF_KEYUP, KEYEVENTF_UNICODE = 0x2, 0x4
MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP = 0x2, 0x4
VK_RETURN = 0x0D


class MOUSEINPUT(ctypes.Structure):   # 用定长类型：Windows 上 LONG / DWORD 是 4 字节，和 Linux 上的 c_long 不一样
    _fields_ = [("dx", ctypes.c_int32), ("dy", ctypes.c_int32), ("mouseData", ctypes.c_uint32), ("dwFlags", ctypes.c_uint32),
                ("time", ctypes.c_uint32), ("dwExtraInfo", ctypes.c_size_t)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", ctypes.c_uint16), ("wScan", ctypes.c_uint16), ("dwFlags", ctypes.c_uint32), ("time", ctypes.c_uint32),
                ("dwExtraInfo", ctypes.c_size_t)]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", ctypes.c_uint32), ("wParamL", ctypes.c_uint16), ("wParamH", ctypes.c_uint16)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", ctypes.c_uint32), ("u", _INPUTUNION)]


class RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_int32), ("top", ctypes.c_int32), ("right", ctypes.c_int32), ("bottom", ctypes.c_int32)]


def _user32():
    return ctypes.WinDLL("user32", use_last_error=True)


def dpi_aware():
    """坐标按物理像素算（GetWindowRect、SetCursorPos 和截图一致）"""
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except (AttributeError, OSError):   # 老系统没有 shcore：退回系统级 DPI 感知
        ctypes.windll.user32.SetProcessDPIAware()


def _send(inputs):
    u = _user32()
    arr = (INPUT * len(inputs))(*inputs)
    n = u.SendInput(len(inputs), arr, ctypes.sizeof(INPUT))
    if n != len(inputs):
        raise OSError(f"SendInput 只送出 {n}/{len(inputs)} 个（错误码 {ctypes.get_last_error()}）")


def click(x, y):
    """鼠标挪到屏幕上 (x, y)（物理像素）左键点一下"""
    if not _user32().SetCursorPos(int(x), int(y)):
        raise OSError(f"SetCursorPos 失败（错误码 {ctypes.get_last_error()}）")
    time.sleep(0.15)
    _send([INPUT(type=0, u=_INPUTUNION(mi=MOUSEINPUT(dwFlags=MOUSEEVENTF_LEFTDOWN))),
           INPUT(type=0, u=_INPUTUNION(mi=MOUSEINPUT(dwFlags=MOUSEEVENTF_LEFTUP)))])


def type_text(text, gap_s=0.03):
    """一个字一个字打（UTF-16 码元，汉字、全角标点都行）"""
    units = text.encode("utf-16-le")
    for i in range(0, len(units), 2):
        cu = int.from_bytes(units[i:i + 2], "little")
        _send([INPUT(type=1, u=_INPUTUNION(ki=KEYBDINPUT(wScan=cu, dwFlags=KEYEVENTF_UNICODE))),
               INPUT(type=1, u=_INPUTUNION(ki=KEYBDINPUT(wScan=cu, dwFlags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP)))])
        time.sleep(gap_s)


def press_enter():
    _send([INPUT(type=1, u=_INPUTUNION(ki=KEYBDINPUT(wVk=VK_RETURN))),
           INPUT(type=1, u=_INPUTUNION(ki=KEYBDINPUT(wVk=VK_RETURN, dwFlags=KEYEVENTF_KEYUP)))])


def webview_rect(pid):
    """FilmCraft（进程 pid）主窗口里 webview 的网页区域在屏幕上的位置。WebView2 的窗口属于 msedgewebview2 进程，
    但挂在 FilmCraft 窗口下面，EnumChildWindows 能列出来。返回 (left, top, right, bottom) 和看到的子窗口（排错用）"""
    u = _user32()
    proto = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    tops, kids = [], []

    def cls(h):
        buf = ctypes.create_unicode_buffer(256)
        u.GetClassNameW(ctypes.c_void_p(h), buf, 256)
        return buf.value

    def rect(h):
        r = RECT()
        u.GetWindowRect(ctypes.c_void_p(h), ctypes.byref(r))
        return r.left, r.top, r.right, r.bottom

    @proto
    def on_top(h, _):
        p = ctypes.c_uint32()
        u.GetWindowThreadProcessId(ctypes.c_void_p(h), ctypes.byref(p))
        if p.value == pid and u.IsWindowVisible(ctypes.c_void_p(h)):
            tops.append(h)
        return True

    @proto
    def on_kid(h, _):
        if u.IsWindowVisible(ctypes.c_void_p(h)):
            kids.append((cls(h), rect(h)))
        return True

    u.EnumWindows(on_top, None)
    for h in tops:
        u.EnumChildWindows(ctypes.c_void_p(h), on_kid, None)
    area = lambda r: (r[2] - r[0]) * (r[3] - r[1])  # noqa: E731
    for want in ("Chrome_RenderWidgetHostHWND", "Chrome_WidgetWin_0", "Chrome_WidgetWin_1"):
        hits = [r for c, r in kids if c == want and area(r) > 0]
        if hits:
            return max(hits, key=area), kids
    raise RuntimeError(f"FilmCraft 窗口里没找到 webview：{kids[:20]}")


def foreground(pid):
    """把 FilmCraft 的主窗口提到前台（系统不让时以鼠标点一下为准）"""
    u = _user32()
    proto = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    found = []

    @proto
    def on_top(h, _):
        p = ctypes.c_uint32()
        u.GetWindowThreadProcessId(ctypes.c_void_p(h), ctypes.byref(p))
        if p.value == pid and u.IsWindowVisible(ctypes.c_void_p(h)):
            found.append(h)
        return True

    u.EnumWindows(on_top, None)
    return bool(found) and bool(u.SetForegroundWindow(ctypes.c_void_p(found[0])))
