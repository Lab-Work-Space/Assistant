"""Code-task workspaces (spec 3.1 D1, 3.10). `<root>/<CODE>/{src,home,tmp}`, `<root>/<CODE>.git`, `<root>/<CODE>.usage.json`.

`_rm_child` is the single deleter: every removal in core/code (workspaces, src recreation, stale cred dirs) goes through it.
"""
import os
import re
import secrets
import shutil
import stat
from types import SimpleNamespace

from core.artifacts.store import _writable

CODE_RE = re.compile(r"^CT-[A-Z]{2,4}-[0-9]{4,}$")
_ROOT: str | None = None


def root(data_dir) -> str:
    """Set (and return) the workspace root `<data_dir>/workspaces`."""
    global _ROOT
    _ROOT = os.path.join(os.path.realpath(str(data_dir)), "workspaces")
    return _ROOT


def paths(code: str) -> SimpleNamespace:
    if _ROOT is None or not CODE_RE.fullmatch(code or ""):
        raise ValueError("bad_code")
    ws = os.path.join(_ROOT, code)
    return SimpleNamespace(ws=ws, src=ws + "/src", wt=ws + ".wt", home=ws + "/home", tmp=ws + "/tmp", git=ws + ".git", usage=ws + ".usage.json",
                           new=ws + ".new", old=ws + ".old", index=ws + ".index")  # the last three: fix proof trees


def make(code: str) -> SimpleNamespace:
    p = paths(code)
    os.makedirs(_ROOT, mode=0o700, exist_ok=True)
    for d in (p.ws, p.src, p.home, p.tmp):
        os.makedirs(d, mode=0o700, exist_ok=True)
    return p


def _rm_child(path: str, parent: str, prefix: str | None = None) -> None:
    """Remove exactly one direct child of `parent` (never through a link). `prefix`: required basename prefix."""
    if not shutil.rmtree.avoids_symlink_attacks:
        raise RuntimeError("rmtree_unsafe")
    name = os.path.basename(path)
    if (not os.path.isabs(path) or not name or os.path.realpath(os.path.dirname(path)) != os.path.realpath(parent)
            or (prefix is not None and not name.startswith(prefix))):
        raise ValueError("rm_refused")
    if os.path.islink(path):
        os.unlink(path)
    elif os.path.isdir(path):
        _writable(path)
        shutil.rmtree(path)
    elif os.path.exists(path):
        os.unlink(path)


def _evict(path: str, code: str) -> str:
    """G2T060-05: rename a tree out of every sandbox write root to a host-only `<CODE>.del-<rand>` before walking it; a missing tree returns ''."""
    dst = f"{_ROOT}/{code}.del-{secrets.token_hex(6)}"
    try:
        os.rename(path, dst)
    except FileNotFoundError:
        return ""
    if not stat.S_ISDIR(os.lstat(dst).st_mode):
        _rm_child(dst, _ROOT, code)
        return ""
    return dst


def rm_trees(code: str) -> None:
    """The proof trees of a fix and the temporary index behind the old one."""
    p = paths(code)
    for x in (p.new, p.old, p.index, p.index + ".lock"):
        _rm_child(x, _ROOT, code)


def rm(code: str) -> None:
    """The workspace deleter: `<CODE>`, `<CODE>.git`, `<CODE>.usage.json` and the proof trees directly under the root, nothing else."""
    p = paths(code)
    if os.path.isdir(p.ws) and not os.path.islink(p.ws) and (d := _evict(p.ws, code)):
        _rm_child(d, _ROOT, code)
    for x in (p.ws, p.wt, p.git, p.usage):
        _rm_child(x, _ROOT, code)
    rm_trees(code)


def park(code: str, expect: tuple | None = None) -> str:
    """G2T060-01: host git works on `<root>/<CODE>.wt`, a path no sandbox write root covers. Moves `src` there (idempotent), then
    requires a real directory (lstat, not a link), at the real path, with the expected (dev, ino) when given. Raises ValueError(src_replaced)."""
    p = paths(code)
    if os.path.lexists(p.src):
        if os.path.lexists(p.wt):
            raise ValueError("src_replaced")
        os.rename(p.src, p.wt)
    try:
        st = os.lstat(p.wt)
    except OSError:
        raise ValueError("src_replaced")
    if (not stat.S_ISDIR(st.st_mode) or (expect is not None and (st.st_dev, st.st_ino) != tuple(expect))
            or os.path.realpath(p.wt) != os.path.join(os.path.realpath(_ROOT), code + ".wt")):
        if not stat.S_ISDIR(st.st_mode):
            _rm_child(p.wt, _ROOT, code)
        raise ValueError("src_replaced")
    return p.wt


def unpark(code: str) -> None:
    """Hand the parked worktree to the next worker: `<CODE>.wt` -> `<CODE>/src` (a dir rename, the inode is unchanged)."""
    p = paths(code)
    if os.path.lexists(p.src):
        raise ValueError("src_replaced")
    os.rename(p.wt, p.src)


def recreate_src(code: str) -> str:
    """G060-04: drop the worker-written tree and leave an empty host-only `<CODE>.wt` (git.checkout_head refills it; the job unparks it)."""
    p = paths(code)
    if os.path.isdir(p.src) and not os.path.islink(p.src) and (d := _evict(p.src, code)):
        _rm_child(d, _ROOT, code)
    _rm_child(p.src, p.ws, "src")  # a link or file left at src
    _rm_child(p.wt, _ROOT, code)
    os.mkdir(p.wt, 0o700)
    return p.wt


def size(*dirs: str) -> int:
    """Bytes under `dirs` by lstat, links not followed (watchdog helper)."""
    n = 0
    for d in dirs:
        for dp, _, files in os.walk(d, followlinks=False):
            for f in files:
                try:
                    n += os.lstat(os.path.join(dp, f)).st_size
                except OSError:
                    pass
    return n
