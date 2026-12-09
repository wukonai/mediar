"""这台电脑的设备指纹（开发文档 A-2）：续租约时发给 Hub，Hub 写进租约的 `device`，本机验租约时对一遍。

指纹 = sha256(MEDIAR_HOME/device_id 里的随机数 + 换行 + 系统的机器标识)，64 位十六进制。
- device_id：第一次用到时生成（32 字节随机数），只有本人能读写；几个进程同时第一次用到时只有一个建得成（O_EXCL），别的读它的。
- 机器标识：Windows 注册表 HKLM\\SOFTWARE\\Microsoft\\Cryptography 的 MachineGuid，macOS 的 IOPlatformUUID，
  Linux 的 /etc/machine-id（没有再 /var/lib/dbus/machine-id）；读不到就只用随机数。
所以把租约文件（连 device_id 一起）拷到另一台电脑上，指纹对不上，验不过（reason=device_mismatch）；
在同一台电脑上换一个 MEDIAR_HOME 也对不上。Hub 只收到哈希，收不到机器标识原文。
"""
from __future__ import annotations

import hashlib
import os
import secrets
import subprocess
import sys
import time
from pathlib import Path
from typing import Dict, Optional

from studio.runtime import get_mediar_home

FILE = "device_id"
_cache: Dict[str, str] = {}   # MEDIAR_HOME → 指纹（每次验租约都要用，机器标识要起子进程）


def is_fingerprint(s: object) -> bool:
    return isinstance(s, str) and len(s) == 64 and all(c in "0123456789abcdef" for c in s)


def machine_id() -> Optional[str]:
    """系统的机器标识，读不到是 None。"""
    try:
        if os.name == "nt":
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography", 0,
                                winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as k:
                v = str(winreg.QueryValueEx(k, "MachineGuid")[0]).strip()
                return v or None
        if sys.platform == "darwin":
            out = subprocess.run(["ioreg", "-rd1", "-c", "IOPlatformExpertDevice"], capture_output=True,
                                 text=True, timeout=10).stdout
            for line in out.splitlines():
                if "IOPlatformUUID" in line and "=" in line:
                    v = line.split("=", 1)[1].strip().strip('"')
                    return v or None
            return None
        for p in ("/etc/machine-id", "/var/lib/dbus/machine-id"):
            try:
                v = Path(p).read_text(encoding="ascii").strip()
            except (OSError, UnicodeDecodeError):
                continue
            if v:
                return v
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    return None


def _read_id(path: Path) -> Optional[str]:
    try:
        v = path.read_text(encoding="ascii").strip()
    except (OSError, UnicodeDecodeError):
        return None
    return v if is_fingerprint(v) else None


def device_id(home: Optional[Path] = None, wait_s: float = 5.0) -> str:
    """MEDIAR_HOME/device_id 里的随机数，没有就生成。
    几个进程同时第一次用到：O_CREAT|O_EXCL 只有一个建得成，它先收紧权限再写内容；别的进程等到内容齐了读它的。
    文件在、内容不对、又超过 wait_s 秒没人改（上次写到一半断了），换一个新的。"""
    from studio.auth.private_file import restrict_to_owner, write_private
    home = Path(home) if home else get_mediar_home()
    path = home / FILE
    v = _read_id(path)
    if v:
        return v
    home.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        deadline = time.monotonic() + wait_s
        while True:
            v = _read_id(path)
            if v:
                return v
            try:
                stale = time.time() - path.stat().st_mtime > wait_s
            except OSError:
                stale = True
            if stale or time.monotonic() > deadline:
                write_private(path, secrets.token_hex(32))
                return _read_id(path) or device_id(home, wait_s)
            time.sleep(0.05)
    os.close(fd)
    restrict_to_owner(path)
    with open(path, "w", encoding="ascii") as f:   # 重新打开已有的文件：权限不变
        f.write(secrets.token_hex(32))
    return _read_id(path) or device_id(home, wait_s)


def fingerprint(home: Optional[Path] = None) -> str:
    """这台电脑（这个 MEDIAR_HOME）的指纹，64 位十六进制。"""
    home = Path(home) if home else get_mediar_home()
    key = str(home)
    if key not in _cache:
        raw = device_id(home) + "\n" + (machine_id() or "")
        _cache[key] = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    return _cache[key]


def forget() -> None:
    """清掉缓存（测试里换了 device_id 或机器标识时用）。"""
    _cache.clear()
