"""Self-tool discovery (TASK-088 T88-21, spec 3.6). Runs once at start, never raises, Linux only."""
import json
import math
import os
import re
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


PROP_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
KEEP = {"type", "properties", "required", "items", "additionalProperties", "minimum", "maximum",
        "minLength", "maxLength", "minItems", "maxItems", "uniqueItems"}
TYPES = {"object", "array", "string", "integer", "number", "boolean", "null"}
NUMS = {"minimum", "maximum", "minLength", "maxLength", "minItems", "maxItems"}
MAX_PROPS, MAX_DEPTH = 16, 4  # N4: property names stay a bounded text channel


def plain_schema(s):
    """Keep-list copy of an input schema (names, types, bounds only), or None when it must not be offered (TASK-089 3.13, C-09)."""
    n = [0]  # property names at every level
    out = _plain(s, 1, n)
    return out if out is not None and n[0] <= MAX_PROPS else None


def _plain(s, depth, n):
    if not isinstance(s, dict) or depth > MAX_DEPTH:
        return None
    out = {}
    for k, v in s.items():
        if k not in KEEP:
            continue  # drops description, title, examples, default, enum, pattern, format, const and every other text
        if k == "properties":
            if not isinstance(v, dict) or not all(isinstance(p, str) and PROP_RE.fullmatch(p) for p in v):
                return None
            n[0] += len(v)
            sub = {p: _plain(x, depth + 1, n) for p, x in v.items()}
            if any(x is None for x in sub.values()):
                return None
            out[k] = sub
        elif k == "required":
            props = s.get("properties") or {}
            if not isinstance(v, list) or not all(isinstance(r, str) and PROP_RE.fullmatch(r) for r in v) or not isinstance(props, dict) \
                    or not set(v) <= set(props):  # A3 (N4)
                return None
            out[k] = v
        elif k == "type":
            ts = [v] if isinstance(v, str) else v
            if not isinstance(ts, list) or not ts or not all(isinstance(t, str) and t in TYPES for t in ts):
                return None
            out[k] = v
        elif k in ("items", "additionalProperties") and isinstance(v, dict):
            x = _plain(v, depth + 1, n)
            if x is None:
                return None
            out[k] = x
        elif k in ("additionalProperties", "uniqueItems") and isinstance(v, bool):
            out[k] = v
        elif k in NUMS:  # N4: NaN or inf would emit invalid JSON in every Praw request; isfinite(10**400) raises, discover catches it per tool
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
                return None
            out[k] = v
    return out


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


def discover(root: Path, log, make_handler, taken=(), trusted=frozenset()) -> list[ToolSpec]:
    """Specs for the valid dirs under root/tools/self. make_handler(name, tool_dir, manifest) -> ToolHandler;
    taken = registry names already in use; trusted = names whose text a Founder read (others get plain text). Skips are logged as self_tool.skipped with a reason."""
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
            if name in trusted:
                desc, schema = (PREFIX + m["description"]).replace("\n", " ").replace("\t", " ")[:DESC_MAX], m["input_schema"]
            else:  # decided here: the registry forbids swapping specs per run
                desc, schema = PREFIX + "self_" + name, plain_schema(m["input_schema"])
                if schema is None:
                    raise _Skip("untrusted_schema")
            out.append(ToolSpec("self_" + name, desc, schema, make_handler(name, d, m),
                                m["timeout_s"] + 5, override_only=True))
        except Exception as e:
            reason = e.args[0] if isinstance(e, _Skip) else "manifest_invalid"
            try:
                log.write_log("selftools", "self_tool.skipped", level="WARNING", name=name[:64], reason=reason)
            except Exception:
                pass
    return out
