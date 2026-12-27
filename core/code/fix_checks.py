"""The host's checks of a fix (TASK-099 spec 7.1, 7.2, 7.3). Pure: git output in, tokens out (None means passed)."""
import json
import posixpath
import unicodedata
from collections import namedtuple

from core.code import checks as K

# PASTE VERBATIM blocks of spec 7.2: silence_rule here, test_shape below (pinned by tests/code/test_fix_checks.py)
import ast
import re
from collections import Counter

LOG_FUNCS = {"write_log", "_log", "_glog", "log"}
LOUD_FUNCS = {"warning", "error", "exception", "critical"}
LOUD = {"WARNING", "ERROR", "CRITICAL"}
HOOKS = {"fix", "signal", "tap", "disabled"}
CODING = re.compile(r"(?:[^\r\n]*(?:\r\n?|\n))?[ \t\f]*#[^\r\n]*coding[:=]")  # such a line can hide code from a UTF-8 parse


def _const(n):
    return n.value if isinstance(n, ast.Constant) else "?"


def _name(n):
    return n.attr if isinstance(n, ast.Attribute) else getattr(n, "id", "")


def _log_call(n):
    """(function name, positional arguments, level) of a log call, else None."""
    if not isinstance(n, ast.Call):
        return None
    name = _name(n.func)
    owner = _name(n.func.value) if isinstance(n.func, ast.Attribute) else ""
    if name not in LOG_FUNCS and not (name in LOUD_FUNCS | {"debug", "info"} and owner in ("log", "logger")):
        return None
    level = next((_const(k.value) for k in n.keywords if k.arg == "level"), None)
    return name, tuple(map(_const, n.args)), level


def _loud(n):
    c = _log_call(n)
    return bool(c) and (c[0] in LOUD_FUNCS or c[2] in LOUD or any(a in LOUD for a in c[1]))


def _count(src):
    logs, quiet, hooks = Counter(), Counter(), 0
    for n in ast.walk(ast.parse(src)):
        if c := _log_call(n):
            logs[c] += 1
        if isinstance(n, ast.ExceptHandler):
            quiet[ast.unparse(n.type) if n.type else ""] += not any(isinstance(x, ast.Raise) or _loud(x) for x in ast.walk(n))
        elif isinstance(n, ast.Call):
            quiet[ast.unparse(n)] += _name(n.func) == "suppress"
        elif isinstance(n, ast.Attribute) and isinstance(n.ctx, (ast.Store, ast.Del)):
            hooks += n.attr in HOOKS
    return logs, quiet, hooks


def silence_rule(old: str, new: str) -> str | None:
    if CODING.match(new):
        return "fix_silenced"
    try:
        (ol, oq, oh), (nl, nq, nh) = _count(old), _count(new)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return "fix_silenced"
    if ol - nl:
        return "fix_log_removed"
    return "fix_silenced" if nq - oq or nh > oh else None


def _exits(src):
    """(raise statements, other ways to drop an error)."""
    raises, drops = 0, Counter()
    for n in ast.walk(ast.parse(src)):
        raises += isinstance(n, ast.Raise)
        if isinstance(n, (ast.Try, ast.TryStar)):  # a jump out of `finally` drops the error
            drops["finally"] += sum(isinstance(x, (ast.Return, ast.Break, ast.Continue)) for b in n.finalbody for x in ast.walk(b))
        elif isinstance(n, ast.keyword):
            drops["gather"] += n.arg == "return_exceptions"
        elif isinstance(n, ast.alias):
            drops["alias"] += n.name == "suppress" and n.asname is not None
        elif isinstance(n, (ast.Name, ast.Attribute)):
            drops["suppress"] += _name(n) == "suppress"
    return raises, drops


def drop_rule(old: str, new: str) -> str | None:
    """Runs after silence_rule, which refused what does not parse."""
    (r0, d0), (r1, d1) = _exits(old), _exits(new)
    return "fix_silenced" if r1 < r0 or d1 - d0 else None


# What a file can touch (G2T099B-02): a new entry sends the fix to a Founder. A cheap rule in front of the reviews, not isolation.
REACH = {"os", "sys", "subprocess", "socket", "urllib", "http", "ctypes", "importlib", "builtins", "open", "eval", "exec", "compile",
         "globals", "locals", "vars", "getattr", "setattr", "delattr", "environ", "modules", "create_subprocess_exec",
         "create_subprocess_shell", "open_connection", "import_module", "breakpoint", "read_text", "write_text", "read_bytes",
         "write_bytes", "unlink", "_getframe", "gi_frame", "cr_frame", "ag_frame", "tb_frame", "f_back", "f_locals", "f_globals",
         "f_builtins"}
DB_CALLS = {"execute", "executemany", "executescript", "execute_insert", "execute_fetchall", "fetch", "fetchrow", "fetchval"}
_UPPER = re.compile(r"\b(?:SELECT|FROM|INTO|UPDATE|JOIN|TABLE|ATTACH|DETACH|PRAGMA|TRIGGER|VIEW|VACUUM)\b")  # our SQL has capitals
_VERB = re.compile(r"[\s(;]*(?:--|/\*|(?:select|insert|update|delete|replace|with|create|drop|alter|attach|detach|pragma|vacuum|reindex)\b)")
_SQL = re.compile(r"\b(delete\s+from|from|into|update(?:\s+or\s+\w+)?|join|table(?:\s+if(?:\s+not)?\s+exists)?|attach(?:\s+database)?"
                  r"|pragma|trigger|view)\b\s*((?:[\w.]+(?:\s+(?:as\s+)?\w+)?\s*,\s*)*[\w.]*)")


# methods of plain values; `format` can read attributes
SAFE = {a for t in (str, bytes, list, dict, set, tuple, int, float) for a in dir(t)} - {"format", "format_map"} | {"__name__"}


def _sql(s):
    """"keyword table" for each table of a string that reads as SQL, "?" where no name can be read. A sentence with "from" does not."""
    low = s.lower()
    if not (_UPPER.search(s) or _VERB.match(low)):
        return set()
    low = re.sub(r"/\*.*?\*/|--[^\n]*", " ", low, flags=re.S)
    low = re.sub(r"\s*\.\s*", ".", re.sub(r"[\"'`\[\]]", " ", low))
    return {f"{' '.join(kw.split())} {(t.split() or ['?'])[0]}" for kw, names in _SQL.findall(low) for t in names.split(",")}


def _reach(src):
    """Imports, reach names, dunders, what is taken from ctx, attributes set on others, SQL tables, and each query that is built."""
    out, tree = set(), ast.parse(src)
    called = {id(n.func) for n in ast.walk(tree) if isinstance(n, ast.Call)}
    for n in ast.walk(tree):
        # G2T099B-10: a method reached by another name or on another object
        if isinstance(n, ast.Attribute):
            if n.attr not in SAFE and _name(n.value) != "self":
                out.add("." + n.attr)
            if n.attr in DB_CALLS and id(n) not in called:
                out.add("alias ." + n.attr)
        elif isinstance(n, ast.MatchClass):
            out |= {"." + a for a in n.kwd_attrs}
        if isinstance(n, ast.Import):
            out |= {a.name for a in n.names}
        elif isinstance(n, ast.ImportFrom):
            out |= {f"{'.' * n.level}{n.module}.{a.name}" for a in n.names}
        elif isinstance(n, (ast.Name, ast.Attribute)):
            name = _name(n)
            if name in REACH or name.startswith("__") and name not in ("__name__", "__init__"):
                out.add(name)
            if isinstance(n, ast.Attribute) and (_name(n.value) == "ctx"
                                                 or isinstance(n.ctx, (ast.Store, ast.Del)) and _name(n.value) != "self"):
                out.add(ast.unparse(n))
        elif isinstance(n, ast.Constant) and isinstance(n.value, str):
            out |= _sql(n.value)
        elif isinstance(n, ast.Call) and _name(n.func) in DB_CALLS:
            query = n.args[0] if n.args else n
            if not (isinstance(query, ast.Constant) and isinstance(query.value, str)):
                out.add("built " + ast.unparse(query))  # an f-string, a joined or a passed-in query: the tables cannot be read
    return out


def reach_rule(old: str, new: str) -> str | None:
    """Runs after silence_rule, which refused what does not parse."""
    return "fix_reach" if _reach(new) - _reach(old) else None


FILES_MAX, LINES_MAX, LINE_MAX, PATCH_MAX = 5, 200, 400, 40000
PROPOSE = ("core/projects/", "core/agents/")
# section 14.1 (the CHANGELOG and the new test have their own rules in fix_path)
OPEN = frozenset({"core/agents/messages.py", "core/discord/split.py", "core/provider/registry.py",
                  "core/tasks/ports.py", "core/voice/pcm.py"})
BAD_KINDS = ("assert", "repo", "broken")

# entries: G.diff_raw tuples against base_sha; patch: the -U3 text; texts: {path: (old, new)} of the .py files;
# private: the job's values that occur nowhere in the tree of base_sha. Built by git.fix_diff.
FixDiff = namedtuple("FixDiff", "entries patch texts private")

# spec 7.2, log lines by pattern
LOG_RE = re.compile(r"write_log|_log\(|\.log\(|_glog\(|\blog(?:ger)?\.(?:debug|info|warning|error|exception|critical)\("
                    r"|[\"'](?:DEBUG|INFO|WARNING|ERROR|CRITICAL)[\"']|\blevel\s*=")
HUSH_RE = re.compile(r"\bsuppress\(|setLevel|filterwarnings|logging\.disable|\.disabled\s*=|except[^\n:]*:\s*pass\b")
_PASS = re.compile(r"pass\s*(#.*)?$")
_HUNK = re.compile(r"@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@")


TEST_MODS = {"unittest", "asyncio", "datetime", "json", "sqlite3", "types", "core", "tools"}
TEST_BASES = {"unittest.TestCase", "unittest.IsolatedAsyncioTestCase", "TestCase", "IsolatedAsyncioTestCase"}
TEST_BAD = {"getattr", "setattr", "eval", "exec", "compile", "__import__", "skip", "skipIf", "skipUnless", "skipTest", "SkipTest",
            "expectedFailure", "load_tests", "setUpModule", "tearDownModule", "pytest", "conftest", "_exit", "modules", "os", "sys", "subprocess",
            # G2T099B-06: files, the network, programs, and the ways round a name. Names inside strings are not seen.
            "open", "urllib", "socket", "http", "environ", "open_connection", "create_subprocess_exec", "create_subprocess_shell",
            "subprocess_exec", "subprocess_shell", "globals", "locals", "vars", "__builtins__", "__dict__", "__globals__", "__subclasses__",
            "__getattribute__", "__loader__", "__spec__", "builtins", "importlib", "import_module", "_importer", "pkgutil",
            "resolve_name", "runpy", "codecs", "io", "pathlib", "Path", "shutil", "tempfile", "read_text", "write_text", "read_bytes",
            "write_bytes", "unlink", "system", "popen", "fork", "attrgetter", "methodcaller", "_getframe", "gi_frame", "cr_frame",
            "ag_frame", "tb_frame", "f_back", "f_locals", "f_globals", "f_builtins", "linecache", "getline"}


def _plain(n):
    """A docstring, or a literal assigned to plain names."""
    if isinstance(n, ast.Expr):
        return isinstance(n.value, ast.Constant) and isinstance(n.value.value, str)
    if not isinstance(n, ast.Assign) or not all(isinstance(t, ast.Name) for t in n.targets):
        return False
    ast.literal_eval(n.value)  # ValueError when it is not a literal
    return True


def test_shape(src: str) -> str | None:
    bad, funcs = "fix_test_shape", (ast.FunctionDef, ast.AsyncFunctionDef)
    if len(src) > 20000 or CODING.match(src):
        return bad
    try:
        tree, proves = ast.parse(src), False
        for n in ast.walk(tree):
            if isinstance(n, ast.Constant) and isinstance(n.value, str) and "pytest" in n.value:
                return bad  # mock.patch("_pytest...") could hide another test's failure
            if (isinstance(n, ast.Constant) and isinstance(n.value, str) and re.fullmatch(r"[\w.:]+", n.value)
                    and set(re.split(r"[.:]", n.value)) & TEST_BAD):
                return bad  # a dotted name: mock.patch("os.system") hands out the real function (G2T099B-11)
            if isinstance(n, ast.Import):
                mods = [a.name for a in n.names]
            elif isinstance(n, ast.ImportFrom):
                mods = [n.module or ""] if n.level == 0 else [""]
            else:
                mods = []
            names = {getattr(n, k, None) for k in ("id", "attr", "name", "asname") if isinstance(getattr(n, k, None), str)}
            if any(m.split(".")[0] not in TEST_MODS for m in mods) or names & (TEST_BAD | {"*"}):
                return bad
        for n in tree.body:
            if isinstance(n, (ast.Import, ast.ImportFrom)) or isinstance(n, funcs) and not n.decorator_list:
                continue
            if isinstance(n, ast.ClassDef):
                if n.decorator_list or n.keywords or len(n.bases) != 1 or ast.unparse(n.bases[0]) not in TEST_BASES:
                    return bad
                for m in n.body:
                    if isinstance(m, funcs):
                        proves |= m.name.startswith("test_") and any(
                            isinstance(c, ast.Call) and _name(c.func).startswith("assert") for c in ast.walk(m))
                    elif not _plain(m):
                        return bad
            elif not _plain(n):
                return bad
    except (SyntaxError, ValueError, TypeError, RecursionError, MemoryError):
        return bad
    return None if proves else bad


def fix_path(path: str, letter: str, test_path: str | None, auto_open: bool) -> str | None:
    """The only path control of a fix row (7.1). First match wins."""
    if path != posixpath.normpath(path) or path.startswith(("/", "..")) or "\\" in path or '"' in path or not path.isprintable():
        return "fix_path_refused"
    if path == test_path and letter == "A":
        return None
    low = path.casefold()
    base = low.rsplit("/", 1)[-1]
    if low.startswith(("tests/", "core/migration/tests/")) or base == "conftest.py" or base.startswith("test_") and base.endswith(".py"):
        return "fix_test_touched"
    if path == "CHANGELOG.md" and letter == "M":
        return None
    if not path.startswith("core/") or letter not in ("A", "M"):
        return "fix_path_refused"
    if auto_open and path in OPEN and letter == "M":
        return None
    if path.startswith(PROPOSE) and letter == "M":
        if token := K.path_rule(path, True, False):
            return token
        return None if path.endswith(".py") and path.rsplit("/", 1)[-1] not in K.PROTECTED_NAMES else "fix_path_refused"
    # code only: a .gitattributes or .gitignore could change what CI and the deploy see
    return K.path_rule(path, True, True) or (None if path.endswith(".py") else "fix_path_refused")


def path_check(entries, test_path: str | None, auto_open: bool) -> str | None:
    """fix_path and the modes (7.1) over (status, old_mode, new_mode, old_sha, new_sha, path)."""
    for letter, old_mode, new_mode, _, _, path in entries:
        if token := fix_path(path, letter, test_path, auto_open):
            return token
        if letter != "D" and (new_mode != "100644" or letter == "M" and old_mode != "100644"):
            return "fix_mode"
    return None


def parse_patch(diff: str) -> list[tuple]:
    """`git diff -U3 --no-renames` -> [(path, [(tag, text)], binary)]. Hunk bodies are read by the counts of their @@ line, never by
    prefix (G1T099-08). Raises ValueError on anything that does not add up."""
    files, old, new = [], 0, 0
    for line in diff.split("\n"):  # not splitlines(): \r, \f or U+2028 inside a line would break the counts
        if old > 0 or new > 0:
            tag, text = line[:1] or " ", line[1:]
            if tag == "\\":
                continue
            if tag not in (" ", "+", "-"):
                raise ValueError("bad_hunk")
            old -= tag != "+"
            new -= tag != "-"
            if old < 0 or new < 0:
                raise ValueError("bad_hunk")
            files[-1][1].append((tag, text))
        elif line.startswith("diff --git "):
            files.append([line.rsplit(" b/", 1)[-1], [], False])
        elif files and (m := _HUNK.match(line)):
            old, new = (1 if n is None else int(n) for n in m.groups())
        elif files and line.startswith(("Binary files ", "GIT binary patch")):
            files[-1][2] = True
        elif line and not (files and line.startswith(("\\", "--- ", "+++ ", "index ", "new file mode ", "deleted file mode ",
                                                      "old mode ", "new mode "))):
            raise ValueError("bad_patch")
    if old or new:
        raise ValueError("bad_hunk")
    return [tuple(f) for f in files]


def _added(lines) -> list[str]:
    return [t for tag, t in lines if tag == "+"]


def log_rule(diff: str) -> str | None:
    """A removed log line comes back unchanged in the same file (the test is a new file, so it has none); no added hush."""
    files = parse_patch(diff)
    for _, lines, _ in files:
        removed = Counter(t.strip() for tag, t in lines if tag == "-" and LOG_RE.search(t))
        if removed - Counter(t.strip() for t in _added(lines)):
            return "fix_log_removed"
    for _, lines, _ in files:
        previous = ""
        for tag, text in lines:
            added = text.strip() if tag == "+" else ""
            if added and (HUSH_RE.search(added) or previous.startswith("except") and _PASS.match(added)):
                return "fix_silenced"
            previous = added
    return None


def held_values(patch: str, values) -> list[str]:
    """The values that an added line holds, each once."""
    added = [t for path, lines, _ in parse_patch(patch) for t in (path, *_added(lines))]
    return [v for v in dict.fromkeys(values) if v and any(v in t for t in added)]


def size_check(patch: str) -> str | None:
    files = parse_patch(patch)
    changed = sum(tag != " " for _, lines, _ in files for tag, _ in lines)
    if (len(files) > FILES_MAX or changed > LINES_MAX or len(patch) > PATCH_MAX or any(binary for _, _, binary in files)
            or any(len(t) > LINE_MAX for _, lines, _ in files for t in _added(lines))):
        return "fix_too_large"
    return None


def check_fix(diff: FixDiff, test_path: str, auto_open: bool) -> str | None:
    """Every host check of 7.1 and 7.2 on the staged index against base_sha."""
    if token := path_check(diff.entries, test_path, auto_open):
        return token
    try:
        if len(diff.entries) > FILES_MAX or size_check(diff.patch):
            return "fix_too_large"
        # a reviewer reads `<` as `‹` (fixes._wrap), and an invisible character can hide a statement
        if any(c in "‹＜﹤" or c != "\t" and unicodedata.category(c) in ("Cc", "Cf", "Zl", "Zp")
               for _, lines, _ in parse_patch(diff.patch) for tag, t in lines if tag != " " for c in t):
            return "fix_hidden_text"
        if [e[0] for e in diff.entries if e[5] == test_path] != ["A"]:
            return "fix_test_missing"
        if token := test_shape(diff.texts[test_path][1]) or log_rule(diff.patch):
            return token
        # reach is judged only when no Founder would read the fix: every changed path is open
        judged = auto_open and all(e[5] in OPEN or e[5] in (test_path, "CHANGELOG.md") for e in diff.entries)
        for path, (old, new) in diff.texts.items():
            if path != test_path and (token := silence_rule(old, new) or drop_rule(old, new) or (reach_rule(old, new) if judged else None)):
                return token
    except ValueError:
        return "fix_too_large"  # a patch the parser cannot account for is one the host cannot judge
    return "fix_private_text" if held_values(diff.patch, diff.private) else None


def proof_result(out: bytes) -> dict | None:
    """The runner's last line, or None when it is not the one JSON object of 7.3."""
    try:
        r = json.loads(out.decode("utf-8", "replace").strip().split("\n")[-1])
        ok = (set(r) == {"ran", "skipped", "bad"} and type(r["ran"]) is int and type(r["skipped"]) is int
              and type(r["bad"]) is list and all(k in BAD_KINDS for k in r["bad"]))
    except (ValueError, TypeError, RecursionError):
        return None
    return r if ok else None


def judge_new(r: dict | None) -> str | None:
    """The fixed tree: at least one test, no skip, no failure."""
    if r is None:
        return "proof_broken"
    return None if r["ran"] >= 1 and not r["skipped"] and not r["bad"] else "proof_fails_after"


def judge_old(r: dict | None) -> str | None:
    """The base tree: a failure that is not the test's own breakage."""
    if r is None or "broken" in r["bad"]:
        return "proof_broken"
    return None if r["bad"] else "proof_passes_before"
