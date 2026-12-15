"""本机小账本（选题库、发布账本）共用的读写。

两件事：

- 文件在、但读不出来（坏 JSON、被别的软件另存坏了）时不当成「空的」去盖掉它：下一次写之前先把原文件另存成
  `<文件名>.bad-<时间>`，创作者的数还找得回来。带 BOM 的 UTF-8 照常读。
- 两个 mediar 进程（两个会话，或者两个客户端各起了一个）同时改同一个文件时排队，不互相盖掉对方刚记的那条。
"""
from __future__ import annotations

import contextlib
import json
import os
import shutil
import time
from pathlib import Path
from typing import Any, Iterator, Optional, Tuple


class Busy(Exception):
    """等了一会儿还是拿不到写锁（另一个进程一直占着）。"""


def read(path: Path) -> Tuple[Optional[Any], bool]:
    """返回 (内容, 文件在但读不出来)。文件不在是 (None, False)。"""
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return None, False
    except OSError:
        return None, True
    try:
        return json.loads(raw.decode("utf-8-sig")), False
    except ValueError:   # UnicodeDecodeError 也是 ValueError
        return None, True


def keep_bad(path: Path) -> Optional[Path]:
    """把读不出来的原文件另存一份，返回另存到哪。原文件不在就什么都不做。"""
    if not path.exists():
        return None
    dst = path.with_name(f"{path.name}.bad-{time.strftime('%Y%m%d-%H%M%S')}")
    n = 1
    while dst.exists():
        n += 1
        dst = path.with_name(f"{path.name}.bad-{time.strftime('%Y%m%d-%H%M%S')}-{n}")
    try:
        shutil.copy2(path, dst)
    except OSError:
        return None
    return dst


def write(path: Path, doc: Any) -> None:
    """整份写回：先写临时文件再换过去，写到一半断电不会留下半个文件。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    os.replace(tmp, path)


@contextlib.contextmanager
def locked(path: Path, *, timeout_s: float = 8.0) -> Iterator[None]:
    """改 path 之前拿它的写锁（旁边的 `<文件名>.lock`）；进程退出时系统会放开，不会留下死锁。"""
    lock = path.with_name(path.name + ".lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    f = open(lock, "a+b")
    got = False
    try:
        deadline = time.monotonic() + timeout_s
        while True:
            try:
                if os.name == "nt":
                    import msvcrt
                    f.seek(0)
                    msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                got = True
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise Busy(str(path))
                time.sleep(0.05)
        yield
    finally:
        if got and os.name == "nt":
            try:
                import msvcrt
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
            except OSError:
                pass   # 关文件时系统也会放开
        f.close()
