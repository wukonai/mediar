"""按清单装运行时组件（开发文档 C-3，`mediar runtime`）：下载、断点续传、核对 sha256、解压、原子切换、删旧版本。

装到哪、怎么记当前版本见 `studio/components.py`：`MEDIAR_HOME/runtime/<组件>/<版本>/`，`<组件>/current.json`。

- 下载先落到 `MEDIAR_HOME/runtime/.downloads/<sha256>.part`，断了（断网、进程被杀）重跑时带 `Range` 接着下；
  服务器不认 `Range`（回 200）就从头下。下完核对 sha256（清单有大小时也核对大小），对不上就删掉这个文件、报错，不解压、不落地。
- 解压到 `<组件>/.staging-<版本>-<进程号>/`，核对清单的入口文件都在，再改名成 `<版本>/`、原子替换 `current.json`。
  压缩包里有绝对路径、`..`、指到包外的链接一律拒绝。
- 镜像 `MEDIAR_MIRROR=<地址>`：从 `<地址>/<组件>/<版本>/<原地址的文件名>` 下（只收 https；本机回环地址可以用 http，给测试和局域网缓存）。
- `--from <文件>`：用已经下好的文件装（离线、内网），一样核对 sha256。
- 同一个组件、同一个下载文件同时只有一个进程在装（文件锁，进程退出自动放开）。
- 没做：Hub 验会话和权益的下载地址（我们自己托管的组件，等 R-5、R-8 的下载站）。现在清单里能装的只有 FilmCraft 官方发布页上的编辑器。
"""
from __future__ import annotations

import contextlib
import hashlib
import http.client
import ipaddress
import json
import os
import shutil
import ssl
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Dict, Iterator, List, Optional

from studio import _build, components as C
from studio.edition import active_edition

CHUNK = 1 << 20
NET_CHUNK = 1 << 16   # 网上一次读 64 KB：进程被杀时最多丢这么多，重跑从这里接着下
TIMEOUT_S = 30
USER_AGENT = "mediar-runtime/1"
Progress = Callable[[str, int, Optional[int]], None]


class InstallError(Exception):
    """装不上。code：pending（清单里还不能装）、unsupported（这个平台没有）、offline（连不上）、http、checksum、size、
    unsafe（压缩包里有跳出目录的路径）、unpack、busy（另一个进程正在装）、not_installed、bad_mirror。"""

    def __init__(self, code: str, msg: str):
        super().__init__(msg)
        self.code = code


# ---------- 地址 ----------

def _url_ok(url: str) -> bool:
    return C.url_ok(url)


def download_url(name: str, version: str, spec: Dict[str, Any]) -> str:
    """清单里的地址；设了 MEDIAR_MIRROR 或处于正式发行版时自动路由至对应区域高速组件镜像源。"""
    url = spec["url"]
    mirror = (os.environ.get("MEDIAR_MIRROR") or "").strip()
    if not mirror and (getattr(_build, "RELEASE", False) or os.environ.get("MEDIAR_USE_EDITION_MIRROR") == "1"):
        mirror = active_edition().component_mirror_url
    if not mirror:
        return url
    if not _url_ok(mirror):
        raise InstallError("bad_mirror", f"MEDIAR_MIRROR 只收 https 地址（本机回环地址可以用 http）：{mirror}")
    fname = PurePosixPath(urllib.parse.unquote(urllib.parse.urlsplit(url).path)).name
    return f"{mirror.rstrip('/')}/{urllib.parse.quote(name)}/{urllib.parse.quote(version)}/{urllib.parse.quote(fname)}"


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    """跟跳转，但不许从 https 跳到外网的 http。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not _url_ok(newurl):
            raise InstallError("http", f"下载地址跳到了不安全的地址，没跟：{newurl}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _ssl_context() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    if not ctx.get_ca_certs():   # macOS 上 python.org 的 Python 没装证书时退回 certifi（有的话）
        try:
            import certifi  # type: ignore
            ctx.load_verify_locations(certifi.where())
        except ImportError:
            pass
    return ctx


def _opener():
    return urllib.request.build_opener(_SafeRedirect(), urllib.request.HTTPSHandler(context=_ssl_context()))


# ---------- 锁 ----------

@contextlib.contextmanager
def _locked(path: Path, what: str) -> Iterator[None]:
    path.parent.mkdir(parents=True, exist_ok=True)
    f = open(path, "a+b")
    try:
        if os.name == "nt":
            import msvcrt
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        raise InstallError("busy", f"另一个 mediar 正在装{what}，等它装完再试。")
    try:
        yield
    finally:
        try:
            if os.name == "nt":
                import msvcrt
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass   # 关文件时系统也会放开
        f.close()


# ---------- 下载 ----------

def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(CHUNK), b""):
            h.update(block)
    return h.hexdigest()


def _offline_error(url: str, reason: Any) -> InstallError:
    host = urllib.parse.urlsplit(url).hostname or url
    return InstallError("offline", f"连不上 {host}（{reason}）。检查网络后重跑，下了一半的会接着下；"
                                   "国内网络可以设 MEDIAR_MIRROR 用镜像，或者在别处下好以后用 --from <文件> 装。")


def _get(url: str, have: int, label: str):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, **({"Range": f"bytes={have}-"} if have else {})})
    try:
        return _opener().open(req, timeout=TIMEOUT_S)
    except urllib.error.HTTPError as e:
        if e.code == 416 and have:   # 已经下全了
            return None
        raise InstallError("http", f"下载 {label} 失败：{url} 回了 HTTP {e.code}") from e
    except urllib.error.URLError as e:
        raise _offline_error(url, e.reason) from e
    except (OSError, http.client.HTTPException) as e:
        raise _offline_error(url, e) from e


def fetch(url: str, sha256: str, size: Optional[int], label: str, progress: Optional[Progress] = None) -> Path:
    """下到 .downloads/<sha256>，核对过才返回；已经有核对过的就直接用。"""
    if not _url_ok(url):
        raise InstallError("http", f"只从 https 地址下载：{url}")
    dl = C.runtime_home() / ".downloads"
    done, part = dl / sha256, dl / f"{sha256}.part"
    with _locked(dl / f"{sha256}.lock", f"同一个文件（{label}）"):
        if done.is_file():
            return done
        for attempt in range(2):
            have = part.stat().st_size if part.is_file() else 0
            resp = _get(url, have, label)
            if resp is None:
                break
            with resp:
                mode = "ab"
                if have and (resp.status != 206 or not resp.headers.get("Content-Range", "").startswith(f"bytes {have}-")):
                    if resp.status == 206:   # 回的不是要的那一段：丢掉重来
                        part.unlink(missing_ok=True)
                        continue
                    have, mode = 0, "wb"     # 服务器不认 Range（回 200），从头下
                length = resp.headers.get("Content-Length")
                total = have + int(length) if length and length.isdigit() else size
                if size and total and total != size:
                    raise InstallError("size", f"{label} 的大小不对：清单写 {size} 字节，服务器给 {total} 字节。没装。")
                got, last = have, 0.0
                try:
                    with open(part, mode) as f:
                        while True:
                            block = resp.read(NET_CHUNK)
                            if not block:
                                break
                            f.write(block)
                            got += len(block)
                            if size and got > size:
                                raise InstallError("size", f"{label} 比清单写的 {size} 字节大，停了。没装。")
                            now = time.monotonic()
                            if progress and now - last > 0.5:
                                progress(label, got, total)
                                last = now
                except (OSError, http.client.HTTPException) as e:
                    raise _offline_error(url, f"下到 {got} 字节断了：{e}") from e
                if progress:
                    progress(label, got, total)
                if total and got < total:
                    raise _offline_error(url, f"只下到 {got} / {total} 字节")
            break
        actual = sha256_file(part) if part.is_file() else ""
        if actual != sha256:
            part.unlink(missing_ok=True)
            raise InstallError("checksum", f"{label} 校验不过（应为 {sha256[:16]}…，下到的是 {actual[:16] or '空的'}…），删掉了，没装。"
                                           "重跑会重新下；一直不过就是下载源有问题，换个网络或镜像。")
        if size and part.stat().st_size != size:
            part.unlink(missing_ok=True)
            raise InstallError("size", f"{label} 的大小不对，删掉了，没装。")
        os.replace(part, done)
        return done


def verify_local(path: Path, sha256: str, label: str) -> Path:
    if not path.is_file():
        raise InstallError("not_installed", f"没有这个文件：{path}")
    actual = sha256_file(path)
    if actual != sha256:
        raise InstallError("checksum", f"{path} 不是清单里的 {label}（sha256 应为 {sha256[:16]}…，这个是 {actual[:16]}…），没装。")
    return path


# ---------- 解压 ----------

def _safe_rel(name: str) -> PurePosixPath:
    p = PurePosixPath(name.replace("\\", "/"))
    if p.is_absolute() or (p.parts and (":" in p.parts[0] or p.parts[0] == "")) or ".." in p.parts:
        raise InstallError("unsafe", f"压缩包里有跳出目录的路径，拒绝解压：{name}")
    return p


def _unpack_zip(archive: Path, dest: Path) -> None:
    with zipfile.ZipFile(archive) as z:
        for info in z.infolist():
            rel = _safe_rel(info.filename)
            if not rel.parts:
                continue
            target = dest.joinpath(*rel.parts)
            mode = (info.external_attr >> 16) & 0o177777
            if stat.S_ISLNK(mode):
                link = z.read(info).decode("utf-8")
                if os.name == "nt":
                    continue
                if PurePosixPath(link).is_absolute() or not os.path.normpath(os.path.join(os.path.dirname(str(target)), link)).startswith(str(dest) + os.sep):
                    raise InstallError("unsafe", f"压缩包里的链接指到了包外，拒绝解压：{info.filename} → {link}")
                target.parent.mkdir(parents=True, exist_ok=True)
                os.symlink(link, target)
                continue
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with z.open(info) as src, open(target, "wb") as out:
                shutil.copyfileobj(src, out, CHUNK)
            if os.name != "nt" and mode & 0o111:
                target.chmod(0o755)


def _unpack_tar(archive: Path, dest: Path) -> None:
    with tarfile.open(archive, "r:*") as tf:
        for m in tf.getmembers():   # 先自己查一遍，报的错更好懂；解压时再交给 data 过滤器兜底
            _safe_rel(m.name)
            if m.issym() or m.islnk():
                base = os.path.dirname(m.name) if m.issym() else ""
                to = os.path.normpath(os.path.join(base, m.linkname))
                if os.path.isabs(m.linkname) or to.startswith(".."):
                    raise InstallError("unsafe", f"压缩包里的链接指到了包外，拒绝解压：{m.name} → {m.linkname}")
        try:
            tf.extractall(dest, filter="data")
        except tarfile.FilterError as e:
            raise InstallError("unsafe", f"压缩包里有不安全的条目，拒绝解压：{e}") from e


def _unpack_dmg(archive: Path, dest: Path, entries: Dict[str, str]) -> None:
    if sys.platform != "darwin":
        raise InstallError("unsupported", "dmg 只能在 macOS 上装。")
    mnt = Path(tempfile.mkdtemp(prefix="mediar-dmg-"))
    try:
        subprocess.run(["hdiutil", "attach", "-nobrowse", "-readonly", "-noautoopen", "-mountpoint", str(mnt), str(archive)],
                       check=True, capture_output=True, timeout=300)
        try:
            for top in sorted({PurePosixPath(v).parts[0] for v in entries.values()}):
                subprocess.run(["ditto", "--norsrc", "--noextattr", "--noqtn", str(mnt / top), str(dest / top)],
                               check=True, capture_output=True, timeout=600)
        finally:
            subprocess.run(["hdiutil", "detach", str(mnt), "-force"], capture_output=True, timeout=120)
    except subprocess.CalledProcessError as e:
        raise InstallError("unpack", f"打开 dmg 失败：{(e.stderr or b'').decode(errors='replace')[-300:]}") from e
    finally:
        shutil.rmtree(mnt, ignore_errors=True)


def unpack(archive: Path, kind: str, dest: Path, spec: Dict[str, Any]) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    try:
        if kind == "zip":
            _unpack_zip(archive, dest)
        elif kind in ("tar.gz", "tar.xz"):
            _unpack_tar(archive, dest)
        elif kind == "dmg":
            _unpack_dmg(archive, dest, spec["entries"])
        elif kind == "none":
            (rel,) = spec["entries"].values()
            target = dest / (spec.get("root") or "") / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(archive, target)
        else:
            raise InstallError("unpack", f"不认识的解压方式 {kind}")
    except (zipfile.BadZipFile, tarfile.TarError, EOFError) as e:
        raise InstallError("unpack", f"解压失败（{e}），没装。") from e


# ---------- 装、换、删 ----------

RECORD = ".mediar-install.json"


def _platform_or_raise(name: str, doc: Dict[str, Any], local: bool = False) -> tuple:
    """local：用 --from 的文件装，有校验值就够了，不要地址。"""
    comp = C.get(name, doc)
    plat = C.platform_key()
    spec = comp.get("platforms", {}).get(plat or "")
    if not spec:
        raise InstallError("unsupported", f"{name} 没有 {plat or '这个'} 平台的包。")
    if not ((spec.get("url") or local) and spec.get("sha256")):
        why = spec.get("pending") or comp.get("pending") or "地址或校验值还没核对"
        raise InstallError("pending", f"{name} 现在还不能装：{why}。")
    return comp, plat, spec


def _rmtree(p: Path) -> bool:
    """删目录；Windows 上只读文件先去掉只读再删，删不掉的（正在用）留着，返回删干净没有。"""
    def retry(fn, path, _exc):
        try:
            os.chmod(path, stat.S_IWRITE)
            fn(path)
        except OSError:
            pass   # 在用的文件删不掉，调用方看返回值
    if sys.version_info >= (3, 12):
        shutil.rmtree(p, onexc=retry)
    else:
        shutil.rmtree(p, onerror=retry)
    return not p.exists()


def install(name: str, *, doc: Optional[Dict[str, Any]] = None, from_file: Optional[str] = None, force: bool = False,
            progress: Optional[Progress] = None) -> Dict[str, Any]:
    """装清单里这个组件在本机平台的版本，装好就切过去。返回 {name, version, dir, status: installed / already, source}。"""
    doc = doc or C.load_manifest()
    comp, plat, spec = _platform_or_raise(name, doc, local=bool(from_file))
    version, sha = spec.get("version") or comp["version"], spec["sha256"]   # 平台可以单独写版本（macOS 的 Python）
    base = C.runtime_home() / name
    cur = C.current(name)
    final = base / version
    if cur and cur.get("version") == version and cur.get("sha256") == sha and not force and _entries_ok(final, spec):
        return {"name": name, "version": version, "dir": str(final), "status": "already"}
    with _locked(base / ".lock", f" {name}"):
        if from_file:
            archive, source = verify_local(Path(from_file).expanduser().resolve(), sha, name), "file"
        else:
            url = download_url(name, version, spec)
            archive, source = fetch(url, sha, spec.get("size"), f"{name} {version}", progress), url
        staging = base / f".staging-{version}-{os.getpid()}"
        if staging.exists():
            _rmtree(staging)
        try:
            unpack(archive, spec["unpack"], staging, spec)
            missing = [rel for rel in spec["entries"].values() if not (staging / (spec.get("root") or "") / rel).is_file()]
            if missing:
                raise InstallError("unpack", f"{name} 的包里没有清单写的 {'、'.join(missing)}，没装。")
            if os.name != "nt":
                for rel in spec["entries"].values():
                    p = staging / (spec.get("root") or "") / rel
                    p.chmod(p.stat().st_mode | 0o755)
            (staging / RECORD).write_text(json.dumps({"name": name, "version": version, "platform": plat, "sha256": sha,
                                                      "source": source if source == "file" else urllib.parse.urlsplit(source)._replace(query="").geturl(),
                                                      "installed_at": int(time.time())}, ensure_ascii=False, indent=2), encoding="utf-8")
            old = None
            try:
                if final.exists():
                    old = base / f".old-{version}-{os.getpid()}"
                    os.replace(final, old)
                os.replace(staging, final)
            except OSError as e:
                if old is not None and old.exists() and not final.exists():
                    os.replace(old, final)
                raise InstallError("busy", f"{name} {version} 正在用（比如编辑器开着），换不了：{e}。关掉再重装。") from e
        except BaseException:
            if staging.exists():
                _rmtree(staging)
            raise
        C.activate(name, version, sha256=sha, plat=plat)
        if old is not None:
            _rmtree(old)
    if not from_file:
        _drop_download(sha, doc, keep_for=name)
    return {"name": name, "version": version, "dir": str(final), "status": "installed", "source": source}


def _entries_ok(d: Path, spec: Dict[str, Any]) -> bool:
    return all((d / (spec.get("root") or "") / rel).is_file() for rel in spec["entries"].values())


def _drop_download(sha: str, doc: Dict[str, Any], keep_for: str) -> None:
    """装完删下载的文件；同一个文件还要给别的没装的组件用（比如编辑器命令行和桌面版是同一个包）就留着。"""
    plat = C.platform_key() or ""
    for c in doc["components"]:
        spec = c.get("platforms", {}).get(plat) or {}
        if c["name"] != keep_for and spec.get("sha256") == sha:
            cur = C.current(c["name"])
            if not (cur and cur.get("sha256") == sha):
                return
    with contextlib.suppress(OSError):
        (C.runtime_home() / ".downloads" / sha).unlink()


def use(name: str, version: str, doc: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """切到已经装在本机的另一个版本（回退用）。"""
    doc = doc or C.load_manifest()
    C.get(name, doc)
    d = C.runtime_home() / name / version
    if not version or Path(version).name != version or version.startswith(".") or not d.is_dir():
        have = installed_versions(name)
        raise InstallError("not_installed", f"{name} 没装 {version}。本机有：{'、'.join(have) or '没有'}")
    try:
        rec = json.loads((d / RECORD).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        rec = {}
    return C.activate(name, version, sha256=rec.get("sha256"), plat=rec.get("platform"))


def installed_versions(name: str) -> List[str]:
    base = C.runtime_home() / name
    if not base.is_dir():
        return []
    return sorted(p.name for p in base.iterdir() if p.is_dir() and not p.name.startswith("."))


def dir_size(p: Path) -> int:
    total = 0
    for root, dirs, files in os.walk(p):
        for f in files:
            with contextlib.suppress(OSError):
                total += os.lstat(os.path.join(root, f)).st_size
    return total


def prune(doc: Optional[Dict[str, Any]] = None, dry_run: bool = False) -> Dict[str, Any]:
    """删不是当前版本的、装了一半的（.staging-*、.old-*）和下载缓存（.downloads/ 里没有进程在用的）。"""
    doc = doc or C.load_manifest()
    rt = C.runtime_home()
    removed, kept, freed = [], [], 0

    def drop(p: Path, label: str) -> None:
        nonlocal freed
        size = dir_size(p) if p.is_dir() else (p.stat().st_size if p.exists() else 0)
        if dry_run:
            removed.append(label)
            freed += size
            return
        ok = _rmtree(p) if p.is_dir() else _unlink(p)
        (removed if ok else kept).append(label if ok else f"{label}（在用，没删）")
        if ok:
            freed += size

    for c in doc["components"]:
        base = rt / c["name"]
        if not base.is_dir():
            continue
        cur = (C.current(c["name"]) or {}).get("version")
        for p in sorted(base.iterdir()):
            if not p.is_dir() or p.name == cur:
                continue
            if p.name.startswith(".staging-") or p.name.startswith(".old-"):
                with _maybe_locked(base / ".lock") as free:
                    if free:
                        drop(p, f"{c['name']}/{p.name}")
            elif not p.name.startswith("."):
                drop(p, f"{c['name']} {p.name}")
    dl = rt / ".downloads"
    if dl.is_dir():
        for p in sorted(dl.iterdir()):
            if p.suffix == ".lock":
                continue
            with _maybe_locked(dl / f"{p.name.split('.')[0]}.lock") as free:
                if free:
                    drop(p, f"下载缓存 {p.name[:16]}…")
                else:
                    kept.append(f"下载缓存 {p.name[:16]}…（正在下）")
    return {"removed": removed, "kept": kept, "freed": freed, "dry_run": dry_run}


def _unlink(p: Path) -> bool:
    try:
        p.unlink()
        return True
    except OSError:
        return False


@contextlib.contextmanager
def _maybe_locked(path: Path) -> Iterator[bool]:
    try:
        with _locked(path, ""):
            yield True
    except InstallError:
        yield False


def rows(doc: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """`mediar runtime list`：components.status() 每一行加上本机装了哪些版本、占多大。"""
    doc = doc or C.load_manifest()
    out = []
    for r in C.status(doc):
        vers = installed_versions(r["name"])
        out.append({**r, "versions": vers, "disk": sum(dir_size(C.runtime_home() / r["name"] / v) for v in vers)})
    return out
