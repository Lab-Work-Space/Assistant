"""Call-time verification of the pinned tool binaries and packages (spec 3.5, G062-05). Never runs at startup (F-R2).

`verify(name)` -> path | None. None = not installed (the tool returns `not_installed:<name>`); a file that exists but differs from
its pin also gives None and logs ERROR `tools.pin_mismatch`. A good result is cached per process by (inode, size, mtime).
Pins live in `constraints/tools.toml` (`[<section>] exe_sha256.<plat> = "<hex>"`, `[chromium] revision`) and `constraints/tools.in`
(`name==version`, checked against `.venv-tools` dist-info). An empty or absent pin means not installed.
"""
import glob
import hashlib
import logging
import os
import pathlib
import re
import sys
import tomllib

from core.config import PROJECT_ROOT
from core.tools_builtin.service import ToolErr

log = logging.getLogger(__name__)
_CACHE: dict[str, tuple[tuple, str]] = {}
_BIN = {"browser": "chromium", "ffmpeg": "ffmpeg", "deno": "deno"}   # name -> toml section
_PKG = {"ytdlp": "yt-dlp", "bandit": "bandit", "playwright": "playwright", "fpdf2": "fpdf2", "uharfbuzz": "uharfbuzz"}  # name -> pinned distribution


def _plat() -> str:
    import platform
    return f"{sys.platform}-{platform.machine().lower()}"


def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while b := f.read(1 << 20):
            h.update(b)
    return h.hexdigest()


def _exe(name: str, root: str, pins: dict) -> str | None:
    if name == "browser":
        rev = str(pins.get("chromium", {}).get("revision", ""))
        g = glob.glob(os.path.join(root, ".tools", "ms-playwright", f"chromium_headless_shell-{rev}", "*", "chrome-headless-shell")) if rev.isdigit() else []
        return g[0] if len(g) == 1 else None
    return os.path.join(root, ".tools", "bin", name)


def verify(name: str, root=PROJECT_ROOT) -> str | None:
    root = str(root)
    try:
        with open(os.path.join(root, "constraints", "tools.toml"), "rb") as f:
            pins = tomllib.load(f)
    except (OSError, tomllib.TOMLDecodeError):
        return None
    if name in _BIN:
        want = str(pins.get(_BIN[name], {}).get("exe_sha256", {}).get(_plat(), ""))
        path = _exe(name, root, pins)
        if not want or not path or not os.path.isfile(path) or os.path.islink(path):
            return None
        st = os.stat(path)
        sig = (st.st_ino, st.st_size, st.st_mtime_ns)
        if (c := _CACHE.get(name)) and c[0] == sig and c[1] == path:
            return path
        if _sha256(path) != want:
            log.error("tools.pin_mismatch name=%s", name)
            return None
        _CACHE[name] = (sig, path)
        return path
    if name in _PKG:
        try:
            tin = pathlib.Path(root, "constraints", "tools.in").read_text()
        except OSError:
            return None
        m = re.search(rf"^{re.escape(_PKG[name])}==([0-9][0-9A-Za-z.]*)\s*$", tin, re.M)
        sp = glob.glob(os.path.join(root, ".venv-tools", "lib", "python3*", "site-packages"))
        if not m or len(sp) != 1:
            return None
        d = os.path.join(sp[0], f"{_PKG[name].replace('-', '_')}-{m.group(1)}.dist-info")
        if os.path.isdir(d):
            return d
        if glob.glob(os.path.join(sp[0], f"{_PKG[name].replace('-', '_')}-*.dist-info")):
            log.error("tools.pin_mismatch name=%s", name)
        return None
    raise ValueError("unknown_pin")


def require(name: str, root=PROJECT_ROOT) -> str:
    """verify() or raise ToolErr('not_installed:<name>')."""
    p = verify(name, root)
    if p is None:
        raise ToolErr(f"not_installed:{name}")
    return p
