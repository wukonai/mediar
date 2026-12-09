"""只给本人读写的文件（开发文档 A-8）：会话、登录中的验证码、租约、验签公钥记录、模型的 key、Hub 的签名私钥。

POSIX：权限 0600。Windows 上 os.chmod 只管只读位，改用 icacls：去掉从目录继承来的权限，只给当前用户完全控制
（按 SID 给，不受系统语言和中文用户名影响）。

write_private 先建空的临时文件、收紧权限，再写内容、原子换名：文件里有内容的时候从没有过宽的权限。
icacls 跑不了不拦着写（文件仍在用户目录下，Windows 默认只有本人、SYSTEM 和管理员能读），返回 False；
check_private 查得出来（Windows 上用 ctypes 读 DACL），mediar doctor 用它报哪些文件别人也能读。
"""
from __future__ import annotations

import csv
import io
import os
import subprocess
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

# 不算「别人」的：SYSTEM、Administrators 本来就能读用户目录下的一切；OWNER RIGHTS 指文件的主人自己
# （Python 3.13 起 tempfile.mkdtemp 在 Windows 上给目录设的就是 SYSTEM + Administrators + OWNER RIGHTS）
TRUSTED_SIDS = ("S-1-5-18", "S-1-5-32-544", "S-1-3-4")
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)   # 从没有控制台的进程（桌面壳）起也不闪黑框
_UNSET = object()
_sid: Any = _UNSET


def _run(args: List[str], timeout: float = 15.0, env: Optional[Dict[str, str]] = None) -> subprocess.CompletedProcess:
    return subprocess.run(args, capture_output=True, timeout=timeout, env=env, creationflags=_NO_WINDOW)


def current_user_sid() -> Optional[str]:
    """Windows 上当前用户的 SID（whoami 给的），拿不到是 None。"""
    global _sid
    if _sid is _UNSET:
        _sid = None
        try:
            out = _run(["whoami", "/user", "/fo", "csv", "/nh"]).stdout.decode("ascii", "replace")
        except (OSError, subprocess.SubprocessError):
            out = ""
        for row in csv.reader(io.StringIO(out)):
            sids = [c.strip() for c in row if c.strip().startswith("S-1-")]
            if sids:
                _sid = sids[-1]
                break
    return _sid


def restrict_to_owner(path) -> bool:
    """把一个文件收紧成只有本人能读写。返回成没成。
    Windows 上只去掉继承来的权限、换掉本人那一条：别人显式拿到的权限还在，所以只用在刚建的文件上（write_private）。"""
    path = str(path)
    if os.name != "nt":
        try:
            os.chmod(path, 0o600)
            return True
        except OSError:
            return False
    sid = current_user_sid()
    who = f"*{sid}" if sid else "\\".join(x for x in (os.environ.get("USERDOMAIN"), os.environ.get("USERNAME")) if x)
    if not who:
        return False
    try:
        p = _run(["icacls", path, "/inheritance:r", "/grant:r", f"{who}:F", "/q"])
    except (OSError, subprocess.SubprocessError):
        return False
    return p.returncode == 0


def write_private(path, text: str) -> bool:
    """原子写一个只给本人读写的文件（UTF-8）。返回权限收紧了没有。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
    os.close(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600))
    ok = restrict_to_owner(tmp)
    try:
        try:
            f = open(tmp, "w", encoding="utf-8")   # 重新打开已有的文件：权限不变
        except PermissionError:
            if os.name != "nt":
                raise
            _run(["icacls", str(tmp), "/reset", "/q"])   # 收紧坏了、连自己都写不了：退回继承来的权限，照样写
            ok = False
            f = open(tmp, "w", encoding="utf-8")
        with f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass   # 写失败时清临时文件；清不掉留着，下次同名会被截断重写
        raise
    return ok


def _windows_dacl(path: str) -> Tuple[Optional[Dict[str, Any]], str]:
    """读一个文件的 DACL（ctypes 调 GetNamedSecurityInfoW，不起子进程、不受系统语言影响）。
    返回 ({protected, aces: [{sid, type: Allow|Deny|Other, inherited}]}, 查不了的原因)。"""
    import ctypes
    from ctypes import wintypes

    class ACL(ctypes.Structure):
        _fields_ = [("AclRevision", ctypes.c_ubyte), ("Sbz1", ctypes.c_ubyte), ("AclSize", ctypes.c_ushort),
                    ("AceCount", ctypes.c_ushort), ("Sbz2", ctypes.c_ushort)]

    class ACE_HEADER(ctypes.Structure):
        _fields_ = [("AceType", ctypes.c_ubyte), ("AceFlags", ctypes.c_ubyte), ("AceSize", ctypes.c_ushort)]

    adv = ctypes.WinDLL("advapi32", use_last_error=True)
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    vp = ctypes.c_void_p
    adv.GetNamedSecurityInfoW.argtypes = [wintypes.LPCWSTR, ctypes.c_int, wintypes.DWORD, ctypes.POINTER(vp), ctypes.POINTER(vp),
                                          ctypes.POINTER(vp), ctypes.POINTER(vp), ctypes.POINTER(vp)]
    adv.GetNamedSecurityInfoW.restype = wintypes.DWORD
    adv.GetSecurityDescriptorControl.argtypes = [vp, ctypes.POINTER(wintypes.WORD), ctypes.POINTER(wintypes.DWORD)]
    adv.GetSecurityDescriptorControl.restype = wintypes.BOOL
    adv.GetAce.argtypes = [vp, wintypes.DWORD, ctypes.POINTER(vp)]
    adv.GetAce.restype = wintypes.BOOL
    adv.ConvertSidToStringSidW.argtypes = [vp, ctypes.POINTER(vp)]
    adv.ConvertSidToStringSidW.restype = wintypes.BOOL
    k32.LocalFree.argtypes = [vp]
    k32.LocalFree.restype = vp

    dacl, sd = vp(), vp()
    rc = adv.GetNamedSecurityInfoW(path, 1, 4, None, None, ctypes.byref(dacl), None, ctypes.byref(sd))   # SE_FILE_OBJECT、DACL
    if rc != 0:
        return None, f"读不了这个文件的权限（错误 {rc}）"
    try:
        control, rev = wintypes.WORD(), wintypes.DWORD()
        if not adv.GetSecurityDescriptorControl(sd, ctypes.byref(control), ctypes.byref(rev)):
            return None, f"读不了这个文件的权限（错误 {ctypes.get_last_error()}）"
        protected = bool(control.value & 0x1000)   # SE_DACL_PROTECTED：不继承目录的权限
        if not dacl.value:   # 没有 DACL：谁都能读写
            return {"protected": protected, "aces": [{"sid": "S-1-1-0", "type": "Allow", "inherited": False}]}, ""
        aces = []
        for i in range(ctypes.cast(dacl, ctypes.POINTER(ACL)).contents.AceCount):
            ace = vp()
            if not adv.GetAce(dacl, i, ctypes.byref(ace)):
                return None, f"读不了这个文件的权限（错误 {ctypes.get_last_error()}）"
            hdr = ctypes.cast(ace, ctypes.POINTER(ACE_HEADER)).contents
            kind = {0: "Allow", 1: "Deny"}.get(hdr.AceType, "Other")
            sid = "?"
            if kind != "Other":   # ACCESS_ALLOWED_ACE / ACCESS_DENIED_ACE：头 4 字节 + 权限 4 字节，后面是 SID
                text = vp()
                if adv.ConvertSidToStringSidW(vp(ace.value + 8), ctypes.byref(text)):
                    sid = ctypes.wstring_at(text.value)
                    k32.LocalFree(text)
            aces.append({"sid": sid, "type": kind, "inherited": bool(hdr.AceFlags & 0x10)})   # INHERITED_ACE
        return {"protected": protected, "aces": aces}, ""
    finally:
        k32.LocalFree(sd)


def check_private(paths: Iterable) -> Dict[str, Dict[str, Any]]:
    """这些文件谁能读。每个文件给：
    private：True 只有本人能读（Windows 上 TRUSTED_SIDS 不算别人）；False 别人也能读；None 查不了；
    only_owner：只有本人能读，而且不继承目录的权限（write_private 写出来的就是这样）；
    others：还有谁（POSIX 是权限位，Windows 是 SID，含 SYSTEM、管理员）；why：查不了的原因。不在的文件不列。"""
    files = [str(p) for p in paths if Path(p).is_file()]
    out: Dict[str, Dict[str, Any]] = {}
    if os.name != "nt":
        for f in files:
            mode = os.stat(f).st_mode & 0o777
            loose = bool(mode & 0o077)
            out[f] = {"private": not loose, "only_owner": not loose, "others": [oct(mode)] if loose else []}
        return out
    me = current_user_sid()
    for f in files:
        r, why = _windows_dacl(f) if me else (None, "拿不到当前用户的 SID（whoami）")
        if r is None:
            out[f] = {"private": None, "only_owner": None, "others": [], "why": why}
            continue
        allow = [a for a in r["aces"] if a["type"] in ("Allow", "Other")]   # 认不出的类型按「别人能读」算
        others = sorted({a["sid"] for a in allow if a["sid"] != me})
        private = not [x for x in others if x not in TRUSTED_SIDS]
        out[f] = {"private": private, "only_owner": private and r["protected"] and any(a["sid"] == me for a in allow),
                  "others": others}
    return out
