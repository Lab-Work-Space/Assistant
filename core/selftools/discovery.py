"""Self-tool discovery (TASK-088 T88-21, spec 3.6). Runs once at start, never raises, Linux only."""
import json
import os
import stat
import sys
from pathlib import Path

from core.artifacts import manifest as M
from core.interfaces import ToolSpec

FILES = frozenset({"manifest.toml", "tool.py", "cases.json"})
MAX_FILE = 65536
MAX_SCHEMA = 2048
PREFIX = "[self-written tool] "
DESC_MAX = 300


class _Skip(Exception):
    pass


def _check_dir(d: str) -> None:
    st = os.lstat(d)
    if stat.S_ISLNK(st.st_mode):
        raise _Skip("symlink")
    if not stat.S_ISDIR(st.st_mode):
        raise _Skip("bad_shape")
    names = os.listdir(d)
    if set(names) != FILES or len(names) != 3:
        raise _Skip("bad_shape")
    for n in names:
        st = os.lstat(os.path.join(d, n))
        if stat.S_ISLNK(st.st_mode):
            raise _Skip("symlink")
        if not stat.S_ISREG(st.st_mode):
            raise _Skip("bad_shape")
        if st.st_mode & 0o111:
            raise _Skip("exec_bit")
        if st.st_size > MAX_FILE:
            raise _Skip("too_large")


def _load(d: str, name: str) -> dict:
    try:
        m = M.load(d, "tool")
    except M.ManifestError:
        raise _Skip("manifest_invalid")
    if m["hosts"] or m["secrets"]:
        raise _Skip("needs_grants")
    if m["name"] != name or m["class"] != "read" or m["timeout_s"] > 30 or m["allow"] not in (None, []):
        raise _Skip("manifest_invalid")
    if len(json.dumps(m["input_schema"], separators=(",", ":"), ensure_ascii=False).encode()) > MAX_SCHEMA:
        raise _Skip("schema_too_large")
    return m


def discover(root: Path, log, make_handler, taken=()) -> list[ToolSpec]:
    """Specs for the valid dirs under root/tools/self. make_handler(name, tool_dir, manifest) -> ToolHandler;
    taken = registry names already in use. Skips are logged as self_tool.skipped with a reason."""
    out: list[ToolSpec] = []
    try:
        if sys.platform == "darwin":
            return out
        base = Path(root) / "tools" / "self"
        names = sorted(os.listdir(base)) if base.is_dir() else []
    except Exception:
        return out
    for name in names:
        if name == "README.md":  # the zone's own protocol doc, not a tool
            continue
        try:
            if not M.NAME_RE.fullmatch(name):
                raise _Skip("bad_name")
            d = str(base / name)
            _check_dir(d)
            m = _load(d, name)
            if "self_" + name in taken:
                raise _Skip("name_taken")
            desc = (PREFIX + m["description"]).replace("\n", " ").replace("\t", " ")[:DESC_MAX]
            out.append(ToolSpec("self_" + name, desc, m["input_schema"], make_handler(name, d, m),
                                m["timeout_s"] + 5, override_only=True))
        except Exception as e:
            reason = e.args[0] if isinstance(e, _Skip) else "manifest_invalid"
            try:
                log.write_log("selftools", "self_tool.skipped", level="WARNING", name=name[:64], reason=reason)
            except Exception:
                pass
    return out
