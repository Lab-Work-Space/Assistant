"""Host post-checks of a code task (spec 3.8, Gate 1 G060-05/06/10). Pure: git output and callables in, tokens out."""
import fnmatch
import os
import posixpath
import re
import stat

from core.artifacts.checks import _forms
from core.functions.logs.masking import mask_secrets

MAX_FILES, MAX_FILE, MAX_DIFF, WALK_LIMIT = 300, 1 << 20, 5 << 20, 20000
_CI = (".github/workflows", ".github/actions", "codeowners", ".github/dependabot.yml", ".github/dependabot.yaml")
_MODES = {"100644", "100755", "120000", "160000"}
_DEPS = ("package.json", "package-lock.json", "yarn.lock", "pnpm-lock.yaml", "requirements*.txt", "pyproject.toml",
         "poetry.lock", "Pipfile*", "setup.py", "setup.cfg", "go.mod", "go.sum", "Cargo.*", "Gemfile*", "composer.*")
_DEPCFG = (".npmrc", ".yarnrc*", "pip.conf", ".pypirc", "*.pth", "sitecustomize.py", ".pre-commit-config.yaml",
           "renovate.json")
CONVENTIONS = ("AGENTS.md", "CLAUDE.md", "CONTRIBUTING.md", ".github/copilot-instructions.md")
# TASK-089 3.7: files a self-grow row (staff-driven, no human review) may never touch
PROTECTED = (
    "core/growth/selfgrow", "core/growth/gaps", "core/discord/gap_commands", "prompts/",
    "core/migration/", "core/settings/", "core/code/", "core/jobs/kinds/code_task.py",
    "core/projects/", "core/agent_tools/project.py",  # G2T096-09: starts builds without a person
    "core/selftools/", "core/sandbox/", "core/agents/", "core/agent_tools/registry.py", "core/functions/logs/",
    "core/config", "core/approvals/", "core/interfaces.py", "core/extensions.py",
    "core/gate/", "core/discord/client.py", "core/discord/threads.py", "core/discord/commands.py", "core/budget/",
    "core/discord/approver.py", "core/discord/allowlist.py", "core/discord/code_commands.py", "core/discord/growth_commands.py", "core/discord/buttons.py",
    "core/discord/fix_",  # G1T099-20: a fix task may not change /fix stop
    "core/docs/", "core/discord/docs_", "core/library/", "tests/docs/",  # G1T100-10: approval and room filter
    "mcp/", "tools/access.toml", "core/artifacts/", "core/mcp/", "core/db/", "core/__main__.py", "core/growth/",
    "core/tools_builtin/", "core/jobs/",  # RT-A-01 / G2T089-01: authority and sandbox code a staff-backed row must not rewrite
    "skills/", "pyproject.toml", "constraints/", "deploy/", ".github/",
    "tests/growth/test_selfgrow", "tests/growth/test_gaps", "tests/code/", "tests/selftools/", "tests/sandbox/",
    "tests/test_agent_engine.py", "docs/specs/2026-12-21-self-grow", "docs/specs/2026-12-20-self-change")
# basename, any depth: conftest.py plus every config file pytest reads (pytest.ini, .pytest.ini, tox.ini, setup.cfg beat or sit beside
# pyproject.toml, and the nearest one to the test args wins), so a grow PR cannot add addopts such as --ignore=tests/code
# G2T089-01: __init__.py at any depth runs on import before a protected module
# G2T089-06: a native module or .pth loads before (or instead of) the .py it shadows
NATIVE = (".so", ".pyd", ".pth", ".dylib")
PROTECTED_NAMES = ("__init__.py", "conftest.py", "pytest.ini", ".pytest.ini", "tox.ini", "setup.cfg")


def protected(p, locked=(), grow=True):
    # G2T089-01: tools/<cat>/ is imported in the bot process, only tools/self/ stays open. grow=False judges `locked` alone (gap_build rows)
    return (any(p.startswith(f"tools/self/{n}/") for n in locked) or grow and (
        p.startswith(PROTECTED) or p.rsplit("/", 1)[-1] in PROTECTED_NAMES or p.lower().endswith(NATIVE) or (p.startswith("tools/") and not p.startswith("tools/self/"))
        or (p.startswith("mcp/") and p.endswith("/requirements.lock"))))


class Refused(Exception):
    """args[0] is the checks_failed token."""


def _rel(p: str) -> str:
    return p.replace("\\", "/")


def path_rule(path: str, self_row: bool = False, grow: bool = False, locked=()) -> str | None:
    """Rules that need only the path; applied to every status letter incl. D."""
    p = _rel(path).casefold()
    parts = p.split("/")
    if ".git" in parts:
        return "nested_git"
    if parts[-1] == ".gitmodules":
        return "gitlink"
    if parts[0] == ".ai":
        return "ai_dir_committed"
    if (self_row and parts[0] == ".github") or any(c in p for c in _CI) or parts[-1] in ("action.yml", "action.yaml"):
        return "ci_change_refused"
    if grow or locked:  # odd forms (quotes, "..", "./", "//", leading "/") are refused as well: only the normalised path may be judged
        n = posixpath.normpath(p).lstrip("/")
        if '"' in p or ".." in parts or protected(p, locked, grow) or protected(n, locked, grow) or protected(p.lstrip("/"), locked, grow):
            return "protected_path"
    return None


def escapes(path: str, target: str) -> bool:
    """Symlink at `path` pointing to `target` is absolute or leaves the repo root (lexical, as tree_sha256)."""
    if target.startswith("/") or "\0" in target or not target:
        return True
    return posixpath.normpath(posixpath.join(posixpath.dirname(_rel(path)), target)).split("/")[0] == ".."


def parse_status(raw: bytes) -> list[str]:
    """`status --porcelain=v1 -z` -> paths, `.ai/` dropped (never committed). Rename/copy origin entries skipped."""
    out, it = [], iter(raw.split(b"\0"))
    for e in it:
        if not e:
            continue
        xy, path = e[:2].decode(), e[3:].decode("utf-8", "surrogateescape")
        if "R" in xy or "C" in xy:
            next(it, None)
        if _rel(path).split("/")[0] != ".ai":
            out.append(path)
    return out


def prefilter(paths, lstat, readlink, self_row: bool = False, grow: bool = False, locked=()) -> None:
    """Worktree pass. lstat(path) -> os.stat_result|None (deleted); readlink(path) -> str. Raises Refused."""
    if not paths:
        raise Refused("no_changes")
    if len(paths) > MAX_FILES:
        raise Refused("too_many_files")
    for p in paths:
        t = path_rule(p, self_row, grow, locked)
        if t:
            raise Refused(t)
        st = lstat(p)
        if st is None or stat.S_ISDIR(st.st_mode):
            continue
        if stat.S_ISLNK(st.st_mode):
            if escapes(p, readlink(p)):
                raise Refused("symlink_escape")
        elif not stat.S_ISREG(st.st_mode) or st.st_nlink > 1:
            raise Refused("special_file")
        elif st.st_size > MAX_FILE:
            raise Refused("too_large_file")


def walk_git(root: str, paths) -> None:
    """G060-06: bounded walk of changed directories for any casefolded `.git` entry. Raises Refused."""
    n = 0
    for p in paths:
        top = os.path.join(root, p)
        if not os.path.isdir(top) or os.path.islink(top):
            continue
        for d, dirs, files in os.walk(top, followlinks=False):
            for name in dirs + files:
                n += 1
                if name.casefold() == ".git":
                    raise Refused("nested_git")
            if n > WALK_LIMIT:
                raise Refused("too_many_files")


def parse_raw(raw: bytes) -> list[tuple]:
    """`diff --cached --raw -z --no-renames` -> [(old_mode, new_mode, new_sha, letter, path)]."""
    parts, out, i = raw.split(b"\0"), [], 0
    while i + 1 < len(parts) and parts[i].startswith(b":"):
        m = parts[i][1:].decode().split(" ")
        out.append((m[0], m[1], m[3], m[4][:1], parts[i + 1].decode("utf-8", "surrogateescape")))
        i += 2
    return out


def parse_batch_check(out: bytes) -> dict[str, int]:
    """`cat-file --batch-check` lines `<sha> <type> <size>` -> {sha: size}."""
    r = {}
    for ln in out.decode().splitlines():
        f = ln.split(" ")
        if len(f) == 3 and f[2].isdigit():
            r[f[0]] = int(f[2])
    return r


def _any(name, pats):
    return any(fnmatch.fnmatchcase(name, p) for p in pats)


def check_index(entries, read_blob, sizes, self_row: bool = False, grow: bool = False, locked=()) -> list[str]:
    """G060-05: all path rules on the immutable index entries. read_blob(sha)->bytes, sizes {sha: size}.
    Raises Refused; returns sorted flags."""
    flags, total = set(), 0
    for om, nm, sha, letter, path in entries:
        t = path_rule(path, self_row, grow, locked)
        if t:
            raise Refused(t)
        base = _rel(path).rsplit("/", 1)[-1]
        low = _rel(path).casefold()
        if letter == "D":
            mode = om
        else:
            mode = nm
            if mode not in _MODES or letter not in "AMT":
                raise Refused("special_file")
        if mode == "160000":
            raise Refused("gitlink")
        if letter != "D":
            size = sizes.get(sha, 1 << 62)
            if mode == "120000":
                if escapes(path, read_blob(sha).decode("utf-8", "replace")):
                    raise Refused("symlink_escape")
                flags.add("symlink_added")
            elif size > MAX_FILE:
                raise Refused("too_large_file")
            elif letter == "A" and b"\0" in read_blob(sha):
                flags.add("binary_added")
            total += size
        if _any(base, _DEPS):
            flags.add("deps_changed")
        if _any(base, _DEPCFG) or low.startswith(".devcontainer/"):
            flags.add("dep_config_changed")
        if low in tuple(c.casefold() for c in CONVENTIONS):
            flags.add("conventions_changed")
        if base.casefold() == ".gitattributes":
            flags.add("gitattributes_changed")
    if total > MAX_DIFF:
        raise Refused("too_large_diff")
    return sorted(flags)


def added_lines(diff: bytes) -> list[str]:
    # the `+++` headers stay in: an added line that starts with `++` looks the same, and file names are worth a scan too
    return [ln[1:].decode("utf-8", "replace") for ln in diff.split(b"\n")
            if ln.startswith(b"+")]


def secret_found(added: list[str], blobs, api_key: str = "") -> bool:
    """Added diff lines plus raw new binary blobs: masking would change a line, or any form of the API key."""
    if any(mask_secrets(ln) != ln for ln in added):
        return True
    if api_key:
        data = ["\n".join(added).encode(), *blobs]
        return any(f in d for f in _forms(api_key) for d in data)
    return False


def read_nofollow(src: str, name: str, cap: int) -> str | None:
    """Read <src>/.ai/<name> without following symlinks at any step (spec 3.8.8). Missing/unsafe -> None."""
    return read_under(src, (".ai", name), cap)


def read_under(src: str, parts, cap: int, binary: bool = False) -> str | bytes | None:
    """fd-safe read of one regular file, O_NOFOLLOW at every step. Refuses non-regular files and hardlinked ones (6.6)."""
    fds = []
    try:
        fds.append(os.open(src, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW))
        for d in parts[:-1]:
            fds.append(os.open(d, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fds[-1]))
        fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fds[-1])
        fds.append(fd)
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
            return None
        data = b""
        while len(data) < cap and (c := os.read(fd, min(cap - len(data), 1 << 20))):
            data += c
        return data if binary else data.decode("utf-8", "replace")
    except OSError:
        return None
    finally:
        for f in fds:
            os.close(f)


def read_conventions(src: str, cap: int = 16384) -> str | None:
    """First readable regular file of CONVENTIONS (O_NOFOLLOW)."""
    for n in CONVENTIONS:
        t = read_under(src, tuple(n.split("/")), cap)
        if t is not None:
            return t
    return None


def clean_title(s: str) -> str:
    """Printable, no Cc/Cf (unicodedata), single line, <= 72."""
    import unicodedata
    s = s.strip()
    if not s or "\n" in s or any(unicodedata.category(c) in ("Cc", "Cf") or not c.isprintable() for c in s):
        s = "".join(c for c in (s.split("\n")[0] if s else "") if c.isprintable() and unicodedata.category(c) not in ("Cc", "Cf"))
    return s.strip()[:72]


def parse_summary(text: str | None) -> dict:
    """title/test_command/test_result/body; missing or malformed -> test_result 'unknown', title ''."""
    r = {"title": "", "test_command": "none", "test_result": "unknown", "body": ""}
    if not text:
        return r
    lines = text.split("\n")
    m = [re.fullmatch(p, lines[i].rstrip()) if i < len(lines) else None for i, p in
         enumerate((r"title: (.+)", r"test_command: (.+)", r"test_result: (passed|failed|not_found)"))]
    if m[0]:
        r["title"] = clean_title(m[0].group(1))
    if m[1]:
        r["test_command"] = m[1].group(1)[:200]
    if m[2]:
        r["test_result"] = m[2].group(1)
    r["body"] = "\n".join(lines[3:]).strip() if all(m) else ""
    return r


def output_tail(text: str | None) -> str:
    """Last 40 lines, last 3000 chars."""
    return "\n".join((text or "").splitlines()[-40:])[-3000:]
