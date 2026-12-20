"""Static checks C1-C11, C15-C17 (spec 3.7 plus Gate 1 G050-05/07/11/12). No AI, no I/O beyond reading the candidate tree.

check_tree() returns the failure tokens in check order (empty list = pass). C12-C14 and C18 need a sandbox or the
network and live in the build job (T4); check_install_size() below is the pure part of C8 for installed dependencies.
"""
import ast
import base64
import functools
import json
import os
import re
import stat
import tomllib

from core.artifacts import manifest as M
from core.functions.logs.masking import mask_secrets

RESERVED = frozenset("github clickup google hostinger search list use mcp skill artifact art".split())
_FORBIDDEN_NAMES = {".git", ".npmrc", ".pnpmfile.cjs", "pip.conf", "pip.ini", ".pypirc", "sitecustomize.py", "usercustomize.py"}
_FORBIDDEN_PREFIX = (".env", ".yarnrc")
LIM_TOTAL, LIM_FILES, LIM_FILE = 1 << 20, 200, 256 * 1024
LIM_INSTALL_BYTES, LIM_INSTALL_FILES = 200 << 20, 20000
_FAIL_CLOSED = (RecursionError, MemoryError, ValueError, SyntaxError, TypeError, KeyError, AttributeError)
CORE_REF = re.compile(r"\b(?:MCP_[A-Z0-9_]+|DISCORD_[A-Z0-9_]+|ANTHROPIC_[A-Z0-9_]+|ARTIFACT_WORKER_[A-Z0-9_]+"
                      r"|SELF_FORK_TOKEN|SELF_PR_TOKEN|GOOGLE_API_TOKEN|GOOGLE_STT_API_KEY|DATABASE_PATH|KNOWLEDGE_DIR|LOG_DIR)\b")
_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


@functools.lru_cache(maxsize=1)
def _default_names() -> frozenset:  # reuse_set runs on every state() call: read the mcp/*/server.toml files once per process
    return core_secret_names()


def reuse_set(environ) -> set:
    """G050-12 / G2-02: every core, MCP_* and per-persona DISCORD_BOT_TOKEN* value an artifact secret must never equal."""
    core = {environ[n] for n in _default_names() if environ.get(n)}
    return core | {v for k, v in environ.items() if k.startswith(("MCP_", "DISCORD_BOT_TOKEN")) and v}


def core_secret_names(project_root=_ROOT) -> frozenset:
    """G050-12: config.SECRETS, every _SPEC key and every `from` in mcp/*/server.toml (the regex covers MCP_*/DISCORD_*)."""
    from core import config
    names = set(config.SECRETS) | set(config._SPEC)
    d = os.path.join(project_root, "mcp")
    for n in os.listdir(d) if os.path.isdir(d) else ():
        p = os.path.join(d, n, "server.toml")
        if os.path.isfile(p):
            with open(p, "rb") as f:
                env = tomllib.load(f).get("env", {})
            names |= {v["from"] for v in env.values() if isinstance(v, dict) and isinstance(v.get("from"), str)}
    return frozenset(names)


def reserved_dirs(project_root=_ROOT) -> frozenset:
    d = os.path.join(project_root, "mcp")
    return frozenset(n for n in os.listdir(d) if os.path.isdir(os.path.join(d, n))) if os.path.isdir(d) else frozenset()


def _walk(root):
    """Yield (rel, abs, lstat) for every non-directory entry, plus directories flagged by st; never follows links."""
    for d, dirs, files in os.walk(root, followlinks=False):
        for n in dirs + files:
            p = os.path.join(d, n)
            yield os.path.relpath(p, root).replace(os.sep, "/"), p, os.lstat(p)


# ---- C8 (first, on lstat sizes only) and C1 ----
def _c8(root, type_):
    files = total = 0
    mf = M.MANIFEST_FILE[type_]
    for rel, _, st in _walk(root):
        if stat.S_ISDIR(st.st_mode):
            continue
        files += 1
        total += st.st_size if stat.S_ISREG(st.st_mode) else 0
        if stat.S_ISREG(st.st_mode):
            if st.st_size > LIM_FILE:
                return "too_large:file"
            if rel in (mf, "policy.toml") and st.st_size > M.MAX_MANIFEST:
                return "too_large:manifest"
    if files > LIM_FILES:
        return "too_large:files"
    if total > LIM_TOTAL:
        return "too_large:total"


def _c1(root, type_):
    out = []
    rp = os.path.realpath(root)
    mf = M.MANIFEST_FILE[type_]
    for rel, p, st in _walk(root):
        n = os.path.basename(rel).lower()
        if n in _FORBIDDEN_NAMES or n.startswith(_FORBIDDEN_PREFIX) or n.endswith(".pth"):
            out.append("forbidden_file")
        if stat.S_ISLNK(st.st_mode):
            r = os.path.realpath(p)
            if os.path.isabs(os.readlink(p)) or not (r == rp or r.startswith(rp + os.sep)):
                out.append("symlink_escape")
        elif not (stat.S_ISREG(st.st_mode) or stat.S_ISDIR(st.st_mode)):
            out.append("special_file")
    top = set(os.listdir(root))
    if mf not in top or not stat.S_ISREG(os.lstat(os.path.join(root, mf)).st_mode):
        out.append("layout_invalid")
    if type_ == "skill" and top != {"SKILL.md"}:
        out.append("layout_invalid")
    if type_ == "plugin" and top - {"plugin.toml", "parts"}:
        out.append("layout_invalid")
    if type_ in ("tool", "mcp") and (set(M.MANIFEST_FILE.values()) - {mf}) & top:
        out.append("layout_invalid")
    if type_ == "tool" and not os.path.isfile(os.path.join(root, "main.py")):
        out.append("layout_invalid")
    if type_ == "mcp" and not os.path.isfile(os.path.join(root, "policy.toml")):
        out.append("layout_invalid")
    return out


# ---- C7 ----
_PY_LINE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*(\[[A-Za-z0-9,._-]+\])?==[A-Za-z0-9._+!-]+(\s*;[^#@]*?)?(\s+--hash=sha256:[0-9a-f]{64})+$")
_SEMVER = re.compile(r"^\d+\.\d+\.\d+(-[0-9A-Za-z.-]+)?(\+[0-9A-Za-z.-]+)?$")
_REGISTRY = "https://registry.npmjs.org/"


def _py_pins(text):
    for line in re.sub(r"\\\r?\n", " ", text).splitlines():
        line = re.sub(r"(^|\s)#.*$", "", line).strip()
        if not line:
            continue
        if line.startswith("-") or "://" in line or "@" in line or "file:" in line.lower():
            return "deps_source_forbidden"
        if not _PY_LINE.fullmatch(line):
            return "deps_unpinned"


def _npm_version(v):
    if not isinstance(v, str):
        return "deps_unpinned"
    if _SEMVER.fullmatch(v):
        return None
    return "deps_source_forbidden" if re.search(r"[:/]", v) else "deps_unpinned"


def _npm_entry(e):
    if not isinstance(e, dict):
        return "deps_unpinned"
    if e.get("link"):
        return "deps_source_forbidden"
    r = e.get("resolved")
    if not isinstance(r, str):
        return "deps_unpinned"
    if not r.startswith(_REGISTRY):
        return "deps_source_forbidden"
    i = e.get("integrity")
    if not (isinstance(i, str) and i.startswith("sha512-")):
        return "deps_unpinned"
    return _npm_version(e.get("version")) if "version" in e else None


def _npm_legacy(deps):  # lockfileVersion 2 `dependencies` tree
    for e in deps.values():
        bad = _npm_entry(e) or _npm_version(e.get("version") if isinstance(e, dict) else None)
        if bad:
            return bad
        if isinstance(e.get("dependencies"), dict):
            bad = _npm_legacy(e["dependencies"])
            if bad:
                return bad


def _c7(root, type_, m):
    def read(n):
        p = os.path.join(root, n)
        if not os.path.isfile(p) or os.path.islink(p):
            return None
        with open(p, "rb") as f:
            return f.read().decode("utf-8")

    py, pj, pl = read("requirements.lock"), read("package.json"), read("package-lock.json")
    if type_ == "mcp":
        if m["language"] == "python" and py is None:
            return "deps_unpinned"
        if m["language"] == "node" and (pj is None or pl is None):
            return "deps_unpinned"
    if py is not None and (bad := _py_pins(py)):
        return bad
    if pj is not None:
        j = json.loads(pj)
        for k in ("dependencies", "devDependencies", "optionalDependencies"):
            for v in (j.get(k) or {}).values():
                if bad := _npm_version(v):
                    return bad
    if pl is not None:
        j = json.loads(pl)
        if j.get("lockfileVersion") not in (2, 3) or not isinstance(j.get("packages"), dict):
            return "deps_unpinned"
        for k, e in j["packages"].items():
            if k == "":
                continue
            if not k.startswith("node_modules/") or ".." in k.split("/"):
                return "deps_source_forbidden"
            if bad := _npm_entry(e):
                return bad
        if isinstance(j.get("dependencies"), dict) and (bad := _npm_legacy(j["dependencies"])):
            return bad


# ---- C6 / C9 text scans ----
def _text_files(root, skip=()):
    """(rel, bytes) for every regular, non-symlink file."""
    for rel, p, st in _walk(root):
        if stat.S_ISREG(st.st_mode) and not rel.startswith(skip):
            with open(p, "rb") as f:
                yield rel, f.read()


def _forms(v: str):
    b = v.encode()
    return {b, b[::-1], b.hex().encode(), b.hex().upper().encode(), base64.b64encode(b), base64.urlsafe_b64encode(b),
            base64.b64encode(b).rstrip(b"="), base64.urlsafe_b64encode(b).rstrip(b"=")}


def _scan(root, core_names, main_key, worker_key, skip=()):
    out = []
    keys = [(t, f) for t, v in (("secret_found", main_key), ("worker_key_found", worker_key)) if v and len(v) >= 8
            for f in _forms(v)]
    named = re.compile(r"\b(?:" + "|".join(map(re.escape, sorted(core_names))) + r")\b") if core_names else None
    for rel, data in _text_files(root, skip):
        for t, f in keys:
            if f in data:
                out.append(t)
        try:
            s = data.decode("utf-8")
        except UnicodeDecodeError:
            continue  # shortcut: binary files only get the key-value scan, not the pattern scan (G050-01 note)
        if CORE_REF.search(s) or (named and named.search(s)):
            out.append("core_secret_ref")
        if mask_secrets(s) != s:
            out.append("secret_found")
    return out


# ---- C10 ----
_PY_MODS = {"subprocess", "pty", "ctypes", "cffi", "multiprocessing"}
_PY_BUILTINS = {"eval", "exec", "compile", "__import__"}
_OS_PREFIX = ("exec", "spawn", "fork", "posix_spawn")


def _py_forbidden(src: str):
    tree = ast.parse(src)
    alias = {}
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            for a in n.names:
                if a.name.split(".")[0] in _PY_MODS:
                    return a.name.split(".")[0]
                alias[(a.asname or a.name).split(".")[0]] = a.name if a.asname else a.name.split(".")[0]
        elif isinstance(n, ast.ImportFrom) and n.module and not n.level:
            if n.module.split(".")[0] in _PY_MODS:
                return n.module.split(".")[0]
            for a in n.names:
                alias[a.asname or a.name] = f"{n.module}.{a.name}"

    def dotted(x):
        parts = []
        while isinstance(x, ast.Attribute):
            parts.append(x.attr)
            x = x.value
        if not isinstance(x, ast.Name):
            return None
        return ".".join([alias.get(x.id, x.id)] + parts[::-1])

    for n in ast.walk(tree):
        if isinstance(n, (ast.Name, ast.Attribute)):
            d = dotted(n)
            if d is None:
                continue
            mod, _, last = d.rpartition(".")
            if d in _PY_BUILTINS or (mod == "builtins" and last in _PY_BUILTINS):
                return last
            if mod == "os" and (last in ("system", "popen") or last.startswith(_OS_PREFIX)):
                return f"os.{last}"
        if isinstance(n, ast.Call) and dotted(n.func) in ("importlib.import_module", "importlib.__import__"):
            if not (n.args and isinstance(n.args[0], ast.Constant) and isinstance(n.args[0].value, str)):
                return "importlib.import_module"
    return None


_NODE_PATTERNS = (
    (re.compile(r"""['"](?:node:)?(child_process|worker_threads|vm)['"]"""), None),
    (re.compile(r"(?<![\w.$])eval\s*\("), "eval"),
    (re.compile(r"\bnew\s+Function\b|(?<![\w.$])Function\s*\("), "new Function"),
    (re.compile(r"""\bprocess\s*(?:\.\s*|\[\s*['"])(binding|dlopen)\b"""), None),
)


def _c10(root):
    for rel, data in _text_files(root):
        parts = rel.split("/")
        if "vendor" in parts or "node_modules" in parts:
            continue
        try:
            if rel.endswith(".py"):
                if bad := _py_forbidden(data.decode("utf-8")):
                    return f"forbidden_call:{bad}"
            elif rel.endswith((".js", ".mjs", ".cjs", ".ts")):
                s = data.decode("utf-8")
                for rx, name in _NODE_PATTERNS:
                    if m := rx.search(s):
                        return f"forbidden_call:{name or m.group(1)}"
        except _FAIL_CLOSED:  # unparseable or hostile source fails closed (G050-11)
            return "forbidden_call:unparseable"
        except UnicodeDecodeError:
            return "forbidden_call:unparseable"


# ---- driver ----
def _guard(token, fn, out):
    try:
        r = fn()
    except _FAIL_CLOSED + (OSError, UnicodeDecodeError):
        r = token
    for t in (r if isinstance(r, list) else [r]):
        if t and t not in out:
            out.append(t)


def check_tree(root, type_, name, *, taken=(), reserved=None, core_names=None, main_key=None, worker_key=None) -> list:
    """Return failure tokens in check order; [] means every static check passed."""
    if type_ not in M.MANIFEST_FILE:
        return ["layout_invalid"]
    root = os.path.realpath(root)
    out = []
    _guard("layout_invalid", lambda: _c8(root, type_), out)
    if out:
        return out
    _guard("layout_invalid", lambda: _c1(root, type_), out)
    if out:
        return out
    try:
        m = M.load(root, type_)
    except M.ManifestError as e:
        m = None
        out.append(e.token)
    except _FAIL_CLOSED + (OSError,):
        m = None
        out.append("manifest_invalid:parse")
    reserved = RESERVED | (reserved_dirs() if reserved is None else set(reserved))
    if m:
        n = m["name"]
        if not M.NAME_RE.fullmatch(n):
            out.append("name_invalid")
        elif n != name:
            out.append("name_mismatch")
        elif n in reserved:
            out.append("name_reserved")
        elif n in taken:
            out.append("name_taken")
        if type_ == "plugin":
            _guard("part_failed:?:layout_invalid", lambda: _parts(root, m, taken, reserved, core_names, main_key, worker_key), out)
        else:
            _guard("deps_unpinned", lambda: _c7(root, type_, m), out)
    names = core_secret_names() if core_names is None else core_names
    _guard("secret_found", lambda: _scan(root, names, main_key, worker_key, skip=("parts/",) if type_ == "plugin" else ()), out)
    if type_ != "plugin":
        _guard("forbidden_call:unparseable", lambda: _c10(root), out)
    return out


def _parts(root, m, taken, reserved, core_names, main_key, worker_key):
    out = []
    listed = {p["name"] for p in m["parts"]}
    pdir = os.path.join(root, "parts")
    if not os.path.isdir(pdir) or set(os.listdir(pdir)) != listed:
        out.append("layout_invalid")
    for p in m["parts"]:
        pr = os.path.join(pdir, p["name"])
        if os.path.isdir(pr) and not os.path.islink(pr):
            out += [f"part_failed:{p['name']}:{t}" for t in check_tree(
                pr, p["type"], p["name"], taken=set(taken) | {m["name"]}, reserved=reserved - RESERVED,
                core_names=core_names, main_key=main_key, worker_key=worker_key)]
    return out


def check_install_size(path) -> str | None:
    """C8 for installed dependencies (vendor/ or node_modules/): <= 200 MiB and <= 20 000 files."""
    n = total = 0
    for _, _, st in _walk(path):
        if not stat.S_ISDIR(st.st_mode):
            n += 1
            total += st.st_size
    if n > LIM_INSTALL_FILES or total > LIM_INSTALL_BYTES:
        return "too_large:deps"
