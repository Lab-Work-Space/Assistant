"""Code-task workspaces (spec 3.1 D1, 3.10). `<root>/<CODE>/{src,home,tmp}`, `<root>/<CODE>.git`, `<root>/<CODE>.usage.json`.

`_rm_child` is the single deleter: every removal in core/code (workspaces, src recreation, stale cred dirs) goes through it.
"""
import os
import re
import shutil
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
    return SimpleNamespace(ws=ws, src=ws + "/src", home=ws + "/home", tmp=ws + "/tmp", git=ws + ".git", usage=ws + ".usage.json")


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


def rm(code: str) -> None:
    """The workspace deleter: `<CODE>`, `<CODE>.git`, `<CODE>.usage.json` directly under the root, nothing else."""
    p = paths(code)
    for x in (p.ws, p.git, p.usage):
        _rm_child(x, _ROOT, code)


def recreate_src(code: str) -> str:
    """G060-04: drop the worker-written `src/` and leave an empty one (git.checkout_head refills it from `<CODE>.git`)."""
    p = paths(code)
    _rm_child(p.src, p.ws, "src")
    os.mkdir(p.src, 0o700)
    return p.src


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
