"""Self-change tier classifier (TASK-088, spec 5.6/5.7). stdlib only.

decide() is pure: it takes data already fetched through the API and never
checks out, imports or runs PR code. It never raises and prints nothing.
"""
import ast
import json
import re
import sys
import unicodedata
from collections import Counter
from datetime import datetime, timedelta, timezone

if sys.version_info < (3, 11):
    sys.exit(1)
import tomllib

# No re.IGNORECASE anywhere (G1T088-17c).
ZONE_RE = re.compile(r"tools/self/([a-z][a-z0-9]{1,15})/(manifest\.toml|tool\.py|cases\.json)")
NAME_RE = re.compile(r"[a-z][a-z0-9]{1,15}")
MARKER_RE = re.compile(
    r"<!-- employee-self v1 code=(CT-[A-Z]{2,4}-[0-9]{4,}) run=([1-9][0-9]{0,5}) "
    r"taint=(clean|tainted) head=([0-9a-f]{40}) -->")
VERDICT_RE = re.compile(r"(auto|founder|pending)")
HEAD_RE = re.compile(r"[0-9a-f]{40}")
REASONS_RE = re.compile(r"[a-z_]+(,[a-z_]+)*|none")
FILES = ("manifest.toml", "tool.py", "cases.json")
KEYS = {"name", "description", "language", "class", "timeout_s", "hosts", "secrets", "allow", "input_schema"}
PENDING_ONLY = {"marker_stale", "auto_merge_off"}
BOT, FORK = "Labworkspace309", "Labworkspace309/Assistant"


# ---- TASK-099 spec 12.1: copied from core/code/fix_checks.py, because this script may not import project code.
# Do not edit here alone: tests/test_self_classify.py::test_fix_rules_agree compares the two.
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
OPEN = frozenset({"core/agents/messages.py", "core/discord/split.py", "core/provider/registry.py",
                  "core/tasks/ports.py", "core/voice/pcm.py"})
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


def _get(d, *path):
    for k in path:
        d = d.get(k) if isinstance(d, dict) else None
    return d


def _marker(pr, add):
    body = pr.get("body")
    body = body if isinstance(body, str) else ""
    n = body.count("employee-self")
    if n == 0:
        return add("marker_missing")
    if n > 1:
        return add("marker_dup")
    mk = MARKER_RE.fullmatch(body.rstrip().rsplit("\n", 1)[-1])
    if not mk:
        return add("marker_invalid")
    code, _, taint, head = mk.groups()
    if not str(_get(pr, "head", "ref")).startswith("ai/" + code.lower() + "-"):
        add("marker_branch")
    if taint == "tainted":
        add("tainted")
    if head != _get(pr, "head", "sha"):
        add("marker_stale")


def _manifest(text, name, add):
    try:
        mf = tomllib.loads(text)
    except Exception:  # TOMLDecodeError, RecursionError, TypeError on None
        return add("manifest_parse")
    if not set(mf) <= KEYS:
        add("manifest_keys")
    n = mf.get("name")
    if not (isinstance(n, str) and NAME_RE.fullmatch(n) and n == name):
        add("manifest_name")
    d = mf.get("description")
    if not (isinstance(d, str) and 1 <= len(d) <= 300):
        add("manifest_desc")
    if mf.get("language") != "python":
        add("manifest_language")
    if mf.get("class") != "read":
        add("manifest_class")
    t = mf.get("timeout_s", 1)
    if not (isinstance(t, int) and not isinstance(t, bool) and 1 <= t <= 30):
        add("manifest_timeout")
    if any(k in mf and mf[k] != [] for k in ("hosts", "secrets", "allow")):
        add("manifest_grants")
    s = mf.get("input_schema")
    if not (isinstance(s, dict) and s.get("type") == "object" and s.get("additionalProperties") is False):
        add("manifest_schema")
    if isinstance(s, dict):
        # shortcut: compact UTF-8 JSON is the size rule; T88-21 discovery must use the same encoding.
        if len(json.dumps(s, separators=(",", ":"), ensure_ascii=False, default=str).encode()) > 2048:
            add("manifest_schema_size")


def _cases(text, add):
    try:
        c = json.loads(text).get("cases")
    except Exception:  # bad JSON, RecursionError, None, top level not an object
        return add("cases_invalid")
    if not (isinstance(c, list) and 1 <= len(c) <= 20 and all(isinstance(x, dict) for x in c)):
        add("cases_invalid")


def _decide(pr, files, zone_tree, manifest_text, cases_text, auto_merge_allowed):
    reasons = []

    def add(r):
        if r not in reasons:
            reasons.append(r)

    if pr["user"]["login"] != BOT or _get(pr, "head", "repo", "full_name") != FORK:
        add("not_bot_fork")
    if pr.get("draft") is not False:
        add("draft")
    if _get(pr, "base", "ref") != "master":
        add("base_not_master")
    _marker(pr, add)
    cf = pr.get("changed_files")
    if not isinstance(cf, int) or isinstance(cf, bool):
        add("files_mismatch")
    elif cf > 20:
        add("too_many_files")
    elif len(files) != cf:
        add("files_mismatch")
    if auto_merge_allowed is not True:
        add("auto_merge_off")
    if "too_many_files" in reasons or "files_mismatch" in reasons:
        return reasons  # file list is not the PR's file list; nothing below can be trusted

    names, status, bad = set(), {}, False
    for f in files:
        paths = [f["filename"]] + ([f["previous_filename"]] if f.get("previous_filename") is not None else [])
        ms = [ZONE_RE.fullmatch(p) if isinstance(p, str) else None for p in paths]
        if not all(ms):
            bad = True
            continue
        names.update(m.group(1) for m in ms)
        status[f["filename"]] = f.get("status")
    if bad:
        add("outside_zone")
    if len(names) > 1:
        add("multi_tool")
    if any(s in ("renamed", "copied") for s in status.values()):
        add("rename")
    if bad or len(names) != 1:
        if not files:
            add("missing_file")
        return reasons  # nothing to inspect for a single tool

    (name,) = names
    removed = [s == "removed" for s in status.values()]
    tool = zone_tree.get("tool")
    if any(removed):
        if not all(removed):
            add("mixed_delete")
        if tool is not None or len(removed) != 3:
            add("partial_delete")
        if tool is None and all(removed) and len(removed) == 3:
            return reasons  # whole-tool deletion: manifest rules skipped (reverse op 3.8)
    # tools/self trees must be plain trees; they are only absent in a whole-tool delete
    for k in ("tools", "self"):
        e = zone_tree.get(k)
        if not (isinstance(e, dict) and e.get("mode") == "040000" and e.get("type") == "tree"):
            add("tree_mode")
    ents = tool["entries"] if isinstance(tool, dict) and tool.get("name") == name else []
    have = [e["name"] for e in ents]
    if any(n not in have for n in FILES):
        add("missing_file")
    if any(n not in FILES for n in have) or len(set(have)) != len(have):
        add("extra_file")
    if any(e.get("mode") != "100644" or e.get("type") != "blob" for e in ents):
        add("mode")
    if any(not (isinstance(e.get("size"), int) and e["size"] <= 65536) for e in ents):
        add("too_large")
    _manifest(manifest_text, name, add)
    _cases(cases_text, add)
    return reasons


# ---- TASK-099: the fix tier (spec 12.1) and the exact revert (spec 13). A v2 marker never changes the v1 path above.
# APP_BOT_ID is `id` of GET /users/labworkspace-self-merge%5Bbot%5D; it must equal SELF_APP_BOT_ID on the server.
APP_LOGIN, APP_BOT_ID = "labworkspace-self-merge[bot]", 372359646
AUTO_BODY = "self-classify: auto tier"
V2_KINDS = {"<!-- employee-self v2 kind=fix ": "fix", "<!-- employee-self v2 kind=revert ": "revert"}
MARKER2_FIX = re.compile(r"<!-- employee-self v2 kind=fix code=(CT-[A-Z]{2,4}-[0-9]{4,}) run=([1-9][0-9]{0,5}) taint=(clean|tainted) "
                         r"head=([0-9a-f]{40}) test=(tests/fixes/test_fg[1-9][0-9]{0,8}_[1-9][0-9]?\.py) qa=accept sec=accept -->")
MARKER2_REVERT = re.compile(r"<!-- employee-self v2 kind=revert code=(CT-[A-Z]{2,4}-[0-9]{4,}) run=1 taint=clean "
                            r"head=([0-9a-f]{40}) of=([0-9a-f]{40}) -->")
FIX_TEST_RE = re.compile(r"tests/fixes/test_fg[1-9][0-9]{0,8}_[1-9][0-9]?\.py")
LISTED = OPEN | {"CHANGELOG.md"}  # spec 14.1
REVERT_AGE = timedelta(days=8)


def _last_line(pr):
    body = pr.get("body")
    return body.rstrip().rsplit("\n", 1)[-1] if isinstance(body, str) else ""


def _kind(pr):
    line = _last_line(pr)
    return next((kind for start, kind in V2_KINDS.items() if line.startswith(start)), None)


def _common(pr, marker_re, auto_merge_allowed, add):
    """The checks both v2 kinds share: they read data and hold no exception (spec 13, rule 7). Returns the marker match."""
    if pr["user"]["login"] != BOT or _get(pr, "head", "repo", "full_name") != FORK:
        add("not_bot_fork")
    if pr.get("draft") is not False:
        add("draft")
    if _get(pr, "base", "ref") != "master":
        add("base_not_master")
    if auto_merge_allowed is not True:
        add("auto_merge_off")
    if pr["body"].count("employee-self") != 1:
        return add("marker_dup")
    mk = marker_re.fullmatch(_last_line(pr))
    if not mk:
        return add("marker_invalid")
    if not str(_get(pr, "head", "ref")).startswith("ai/" + mk.group(1).lower() + "-"):
        add("marker_branch")
    return mk


def _listed(pr, files, facts):
    """1 to 5 distinct files, the same set that `compare` gives for exactly this base and head."""
    cf = pr.get("changed_files")
    if type(cf) is not int or not 1 <= cf <= FILES_MAX or len(files) != cf:
        return False
    seen = sorted((f["filename"], f["status"], f["sha"]) for f in files)
    return len({s[0] for s in seen}) == cf and seen == sorted(facts["compare"])


def _is_file(ent):
    return isinstance(ent, dict) and ent.get("mode") == "100644" and ent.get("type") == "blob"


def hidden_text(lines):
    """As in check_fix: a reviewer reads `<` as a look-alike, and an invisible character can hide a statement."""
    return any(c in "\u2039\uff1c\ufe64" or c != "\t" and unicodedata.category(c) in ("Cc", "Cf", "Zl", "Zp")
               for tag, t in lines if tag != " " for c in t)


def _decide_fix(pr, files, facts, auto_merge_allowed):
    reasons = []

    def add(r):
        if r not in reasons:
            reasons.append(r)

    mk = _common(pr, MARKER2_FIX, auto_merge_allowed, add)
    if mk:
        _, _, taint, head, test = mk.groups()
        if taint == "tainted":
            add("tainted")
        if head != _get(pr, "head", "sha"):
            add("marker_stale")
    if not mk or not _listed(pr, files, facts):
        add("fix_files")
        return reasons
    if [f["filename"] for f in files if f["status"] == "added"] != [test]:
        add("fix_test_missing")
    if any(f["status"] != ("added" if f["filename"] == test else "modified") or f.get("previous_filename") is not None
           for f in files):
        add("fix_status")
    if any(f["filename"] != test and f["filename"] not in LISTED for f in files):
        add("fix_path")
    if set(reasons) & {"fix_test_missing", "fix_status", "fix_path"}:
        return reasons  # the content of a path that is not allowed is not read

    blocks, changed, size = [], 0, 0
    for f in files:
        name, patch, plus, minus = f["filename"], f.get("patch"), f.get("additions"), f.get("deletions")
        if not (isinstance(patch, str) and type(plus) is int and type(minus) is int):
            add("fix_patch")
            return reasons
        block = f"diff --git a/{name} b/{name}\n{patch}"  # the API patch starts at its first hunk
        try:
            ((_, lines, binary),) = parse_patch(block)
        except ValueError:
            add("fix_patch")
            return reasons
        if binary or [sum(t == tag for t, _ in lines) for tag in "+-"] != [plus, minus]:
            add("fix_patch")
        blocks.append(block)
        changed, size = changed + plus + minus, size + len(patch)
        if any(len(t) > LINE_MAX for t in _added(lines)):
            add("fix_lines")
        if hidden_text(lines):
            add("fix_hidden_text")
        head_ent = facts["head"].get(name)
        if not _is_file(head_ent) or f["status"] == "modified" and not _is_file(facts["base"].get(name)):
            add("fix_mode")
        elif head_ent.get("sha") != f["sha"]:
            add("fix_files")
    if changed > LINES_MAX or size > PATCH_MAX:
        add("fix_lines")
    if reasons and set(reasons) - PENDING_ONLY:
        return reasons

    old, new = facts["text"][test]
    if not isinstance(new, str):
        add("fix_blob")
    elif token := test_shape(new):
        add(token)
    others = [(f["filename"], b) for f, b in zip(files, blocks) if f["filename"] != test]
    if token := log_rule("\n".join(b for _, b in others)):
        add(token)
    for name, _ in others:
        if name.endswith(".py"):
            old, new = facts["text"][name]
            if not (isinstance(old, str) and isinstance(new, str)):
                add("fix_blob")
            elif token := silence_rule(old, new) or drop_rule(old, new) or reach_rule(old, new):
                add(token)
    return reasons


def _origin(pr, reviews):
    """The merged PR was a fix that this classifier approved (spec 13, rule 2)."""
    head, body = _get(pr, "head", "sha"), pr.get("body")
    return bool(pr.get("merged_at") and _get(pr, "base", "ref") == "master" and _get(pr, "user", "login") == BOT
                and _get(pr, "head", "repo", "full_name") == FORK and isinstance(body, str) and body.count("employee-self") == 1
                and MARKER2_FIX.fullmatch(_last_line(pr))
                and any(r.get("state") == "APPROVED" and r.get("body") == AUTO_BODY and r.get("commit_id") == head
                        and _get(r, "user", "type") == "Bot" and _get(r, "user", "login") == APP_LOGIN
                        and _get(r, "user", "id") == APP_BOT_ID for r in reviews))


def _decide_revert(pr, files, facts, auto_merge_allowed):
    """`auto` only for the exact inverse of a fix that merged by itself (spec 13). No size, test or log rule."""
    reasons = []

    def add(r):
        if r not in reasons:
            reasons.append(r)

    mk = _common(pr, MARKER2_REVERT, auto_merge_allowed, add)
    if mk and mk.group(2) != _get(pr, "head", "sha"):
        add("marker_stale")
    if not mk or not _listed(pr, files, facts):
        add("revert_files")
        return reasons
    of, commit = mk.group(3), facts["commit"]
    was = {f["filename"]: f["status"] for f in commit["files"]}
    if (len(commit["parents"]) != 1 or not 1 <= len(commit["files"]) <= FILES_MAX or len(was) != len(commit["files"])
            or any(s not in ("added", "modified") or not (p in LISTED or FIX_TEST_RE.fullmatch(p)) for p, s in was.items())):
        add("revert_files")
        return reasons
    merged = [p for p in facts["pulls"] if p.get("merge_commit_sha") == of]
    if len(merged) != 1 or not _origin(merged[0], facts["reviews"]):
        add("revert_origin")
        return reasons
    if not timedelta(0) <= facts["now"] - datetime.fromisoformat(merged[0]["merged_at"]) <= REVERT_AGE:
        add("revert_age")
    back = {"added": "removed", "modified": "modified"}
    if ({f["filename"]: f["status"] for f in files} != {p: back[s] for p, s in was.items()}
            or any(f.get("previous_filename") is not None for f in files)):
        add("revert_files")
        return reasons
    for path, status in was.items():
        tip, then, now = facts["tip"].get(path), facts["of"].get(path), facts["head"].get(path)
        if not (_is_file(tip) and _is_file(then) and tip["sha"] == then["sha"]):
            add("revert_base")
        if status == "added":
            if now is not None:
                add("revert_content")
        elif not _is_file(now):
            add("fix_mode")
        elif not (_is_file(facts["parent"].get(path)) and now["sha"] == facts["parent"][path]["sha"]):
            add("revert_content")
    return reasons


def decide(pr, files, zone_tree, manifest_text, cases_text, auto_merge_allowed, facts=None):
    """Return (verdict, reasons). verdict in auto|founder|pending; reasons is a list of [a-z_]+ tokens.

    pr: GET /pulls/{n} dict. files: GET /pulls/{n}/files list (empty when changed_files > 20).
    zone_tree: {"tools": {mode,type}|None, "self": {mode,type}|None,
                "tool": {"name": str, "entries": [{name,mode,type,size}]}|None} read at H.
    auto_merge_allowed: raw `allow_auto_merge` from GET /repos (None when missing).
    facts: what _facts() read for a body that ends with a v2 marker; unused otherwise.
    Fail-closed: any unexpected input gives ("founder", ["decide_error"]).
    """
    try:
        kind = _kind(pr)
        if kind:
            reasons = (_decide_fix if kind == "fix" else _decide_revert)(pr, files, facts, auto_merge_allowed)
        else:
            reasons = _decide(pr, files, zone_tree, manifest_text, cases_text, auto_merge_allowed)
    except Exception:
        return "founder", ["decide_error"]
    if any(r not in PENDING_ONLY for r in reasons):
        return "founder", reasons
    return ("pending" if reasons else "auto"), reasons


def emit(pr, verdict, reasons):
    """GITHUB_OUTPUT text for job decide: only regex-validated tokens, never PR-derived strings."""
    head = _get(pr, "head", "sha")
    r = ",".join(reasons) or "none"
    if not (VERDICT_RE.fullmatch(str(verdict)) and HEAD_RE.fullmatch(str(head)) and REASONS_RE.fullmatch(r)):
        raise ValueError("invalid output")
    return f"verdict={verdict}\nhead={head}\nreasons={r}\n"


# ---- T88-31: API modes. Tests inject `api(method, path, body=None) -> (status, data)`. ----
# Pinned in one place; P-SC10 recorded the real text: "Pull request Pull request is in clean status" and, while a
# non-required check such as this `act` job is still running, "... is in unstable status". Anything else fails closed.
CLEAN_STATUS = "Pull request is in clean status"
UNSTABLE_STATUS = "Pull request is in unstable status"
MARK = "<!-- self-classify v1 -->"
REPO_RE = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
NUM_RE = re.compile(r"[1-9][0-9]{0,8}")
SLUG_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,38}")
GQL_ENABLE = ("mutation($id:ID!,$oid:GitObjectID!){enablePullRequestAutoMerge(input:{pullRequestId:$id,"
              "mergeMethod:SQUASH,expectedHeadOid:$oid}){clientMutationId}}")
GQL_DISABLE = ("mutation($id:ID!){disablePullRequestAutoMerge(input:{pullRequestId:$id})"
               "{clientMutationId}}")


def _http(token):
    import urllib.error
    import urllib.request

    def api(method, path, body=None):
        url = "https://api.github.com/" + path
        req = urllib.request.Request(
            url, method=method, data=None if body is None else json.dumps(body).encode(),
            headers={"Authorization": "Bearer " + token, "Accept": "application/vnd.github+json",
                     "X-GitHub-Api-Version": "2022-11-28", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                raw, st = r.read(), r.status
        except urllib.error.HTTPError as e:
            raw, st = e.read(), e.code
        try:
            return st, json.loads(raw) if raw else None
        except ValueError:
            return st, None
    return api


def _ok(res, *codes):
    if res[0] not in (codes or (200, 201)):
        raise RuntimeError("api_status")
    return res[1]


def _pages(api, path):
    out = []
    for page in range(1, 101):
        d = _ok(api("GET", f"{path}{'&' if '?' in path else '?'}per_page=100&page={page}"))
        if not isinstance(d, list):
            raise RuntimeError("api_shape")
        out += d
        if not d:
            return out
    raise RuntimeError("api_pages")


def _tree(api, repo, sha):
    st, d = api("GET", f"repos/{repo}/git/trees/{sha}")
    if st == 404:
        return None
    return {e["path"]: e for e in _ok((st, d))["tree"]}


def _blob(api, repo, ent):
    if not (ent.get("type") == "blob" and isinstance(ent.get("size"), int) and ent["size"] <= 65536):
        return None  # decide() flags mode or too_large; nothing to parse
    import base64
    d = _ok(api("GET", f"repos/{repo}/git/blobs/{ent['sha']}"))
    return base64.b64decode(d["content"]).decode("utf-8", "replace")


def _entry(api, repo, seen, commit, path):
    """The tree entry of `path` at `commit`, None when there is none."""
    sha, ent = commit, None
    for part in path.split("/"):
        if ent is not None:
            sha = ent.get("sha") if ent.get("type") == "tree" else None
        if not HEAD_RE.fullmatch(str(sha)):
            return None
        if sha not in seen:
            seen[sha] = _tree(api, repo, sha) or {}
        ent = seen[sha].get(part)
        if ent is None:
            return None
    return ent


def _text(api, repo, ent):
    """Strict UTF-8, unlike _blob: bytes that Python would refuse must not read as clean code."""
    if not (_is_file(ent) and isinstance(ent.get("size"), int) and ent["size"] <= 65536):
        return None
    import base64
    raw = base64.b64decode(_ok(api("GET", f"repos/{repo}/git/blobs/{ent['sha']}"))["content"])
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _facts(api, repo, pr, files, kind):
    """What a v2 body needs, all read by commit id. `compare` binds the file list to this base and head."""
    base, head = _get(pr, "base", "sha"), _get(pr, "head", "sha")
    if not (1 <= len(files) <= FILES_MAX and HEAD_RE.fullmatch(str(base)) and HEAD_RE.fullmatch(str(head))):
        return None
    cmp, seen = _ok(api("GET", f"repos/{repo}/compare/{base}...{head}")), {}

    def at(commit, paths):
        return {p: _entry(api, repo, seen, commit, p) for p in paths}

    facts = {"compare": [(f["filename"], f["status"], f["sha"]) for f in cmp["files"]]}
    if kind == "fix":
        changed = [f["filename"] for f in files if f["status"] == "modified"]
        facts["head"] = at(head, [f["filename"] for f in files])
        facts["base"] = at(cmp["merge_base_commit"]["sha"], changed)  # GitHub's patches are made against it (A-12)
        facts["text"] = {p: (_text(api, repo, facts["base"][p]) if p in changed else "", _text(api, repo, e))
                         for p, e in facts["head"].items()}
        return facts
    mk = MARKER2_REVERT.fullmatch(_last_line(pr))
    if not mk:
        return facts
    of = mk.group(3)
    commit = _ok(api("GET", f"repos/{repo}/commits/{of}"))
    pulls = _pages(api, f"repos/{repo}/commits/{of}/pulls")
    merged = [p for p in pulls if p.get("merge_commit_sha") == of]
    reviews = _pages(api, f"repos/{repo}/pulls/{int(merged[0]['number'])}/reviews") if len(merged) == 1 else []
    paths = [f["filename"] for f in commit["files"]][:FILES_MAX]
    tip = _ok(api("GET", f"repos/{repo}/git/ref/heads/master"))["object"]["sha"]
    parent = commit["parents"][0]["sha"] if commit["parents"] else None
    facts.update(commit=commit, pulls=pulls, reviews=reviews, now=datetime.now(timezone.utc),
                 tip=at(tip, paths), of=at(of, paths), parent=at(parent, paths), head=at(head, paths))
    return facts


def _fetch_decide(api, repo, n):
    pr = _ok(api("GET", f"repos/{repo}/pulls/{n}"))
    cf = pr.get("changed_files")
    files = _pages(api, f"repos/{repo}/pulls/{n}/files") if isinstance(cf, int) and 0 < cf <= 20 else []
    head = _get(pr, "head", "sha")
    zt, mf, cs = {"tools": None, "self": None, "tool": None}, None, None
    ms = [ZONE_RE.fullmatch(f.get("filename")) for f in files if isinstance(f.get("filename"), str)]
    name = next((m.group(1) for m in ms if m), None)
    if name and isinstance(head, str) and HEAD_RE.fullmatch(head):
        ent, level = _tree(api, repo, head), None
        for key in ("tools", "self", name):
            e = ent.get(key) if ent else None
            if e is None:
                break
            if key != name:
                zt[key] = {"mode": e.get("mode"), "type": e.get("type")}
            if e.get("type") != "tree" or not HEAD_RE.fullmatch(str(e.get("sha"))):
                break
            ent = _tree(api, repo, e["sha"])
            if key == name and ent is not None:
                zt["tool"] = {"name": name, "entries": [
                    {"name": k, "mode": v.get("mode"), "type": v.get("type"), "size": v.get("size")}
                    for k, v in ent.items()]}
                if "manifest.toml" in ent:
                    mf = _blob(api, repo, ent["manifest.toml"])
                if "cases.json" in ent:
                    cs = _blob(api, repo, ent["cases.json"])
    kind = _kind(pr)
    return pr, files, zt, mf, cs, _facts(api, repo, pr, files, kind) if kind else None


def _undo(api, repo, n, slug):
    """Disable auto-merge and dismiss every App approval. Never approves, labels or comments."""
    pr = _ok(api("GET", f"repos/{repo}/pulls/{n}"))
    if pr.get("auto_merge") is not None:
        _ok(api("POST", "graphql", {"query": GQL_DISABLE, "variables": {"id": pr["node_id"]}}))
    for r in _pages(api, f"repos/{repo}/pulls/{n}/reviews"):
        if r.get("state") == "APPROVED" and _get(r, "user", "login") == slug + "[bot]":
            _ok(api("PUT", f"repos/{repo}/pulls/{n}/reviews/{int(r['id'])}/dismissals",
                    {"message": "self-classify: not auto", "event": "DISMISS"}))


def _label(api, repo, n, add, remove):
    if add:
        _ok(api("POST", f"repos/{repo}/issues/{n}/labels", {"labels": [add]}))
    _ok(api("DELETE", f"repos/{repo}/issues/{n}/labels/{remove.replace(':', '%3A')}"), 200, 204, 404)


def _comment(api, repo, n, slug, verdict, head, reasons):
    body = f"{MARK}\nverdict={verdict} head={head} reasons={reasons}"
    old = [c for c in _pages(api, f"repos/{repo}/issues/{n}/comments")
           if _get(c, "user", "login") == slug + "[bot]" and str(c.get("body", "")).split("\n", 1)[0] == MARK]
    if old:
        _ok(api("PATCH", f"repos/{repo}/issues/comments/{int(old[0]['id'])}", {"body": body}))
    else:
        _ok(api("POST", f"repos/{repo}/issues/{n}/comments", {"body": body}))


def _auto(api, repo, n, slug, head):
    """Spec 5.6 auto steps. Returns the verdict actually applied (auto, or pending on a stale head or off switch)."""
    pr = _ok(api("GET", f"repos/{repo}/pulls/{n}"))
    if _get(pr, "head", "sha") != head:
        return "pending", "marker_stale"
    if _ok(api("GET", f"repos/{repo}")).get("allow_auto_merge") is not True:
        return "pending", "auto_merge_off"
    _label(api, repo, n, "self:auto", "self:founder")
    revs = _pages(api, f"repos/{repo}/pulls/{n}/reviews")
    if not any(r.get("state") == "APPROVED" and _get(r, "user", "login") == slug + "[bot]"
               and r.get("commit_id") == head for r in revs):
        _ok(api("POST", f"repos/{repo}/pulls/{n}/reviews",
                {"commit_id": head, "event": "APPROVE", "body": "self-classify: auto tier"}))
    st, d = api("POST", "graphql", {"query": GQL_ENABLE, "variables": {"id": pr["node_id"], "oid": head}})
    errs = d.get("errors") if st == 200 and isinstance(d, dict) else None
    if st != 200 or not isinstance(d, dict) or (errs is None and d.get("data") is None):
        raise RuntimeError("gql")
    if errs:
        if not all(isinstance(e, dict) and any(t in str(e.get("message")) for t in (CLEAN_STATUS, UNSTABLE_STATUS))
                   for e in errs):
            raise RuntimeError("gql")
        _ok(api("PUT", f"repos/{repo}/pulls/{n}/merge", {"sha": head, "merge_method": "squash"}))
    return "auto", None


def _act(env, api):
    repo, n, slug = env.get("REPO", ""), env.get("PR_NUMBER", ""), env.get("APP_SLUG", "")
    if not (REPO_RE.fullmatch(repo) and NUM_RE.fullmatch(n) and SLUG_RE.fullmatch(slug)):
        return 1
    verdict, head, reasons = env.get("VERDICT", ""), env.get("HEAD", ""), env.get("REASONS", "")
    valid = (env.get("DECIDE_RESULT") == "success" and env.get("GITHUB_RUN_ATTEMPT") == "1"
             and VERDICT_RE.fullmatch(verdict) and HEAD_RE.fullmatch(head) and REASONS_RE.fullmatch(reasons))
    if not valid:
        _undo(api, repo, n, slug)  # G1R2-01, G1R2-02
        return 1
    if verdict == "auto":
        verdict, extra = _auto(api, repo, n, slug, head)
        if extra:
            reasons = extra if reasons == "none" else f"{reasons},{extra}"
    if verdict != "auto":
        _undo(api, repo, n, slug)
        _label(api, repo, n, "self:founder" if verdict == "founder" else None, "self:auto")
    _comment(api, repo, n, slug, verdict, head, reasons)
    return 0


def run_mode(mode, env, api):
    """Returns the exit code. Prints only fixed tokens, never API data or a traceback (G1R2-05)."""
    try:
        if mode == "decide":
            repo, n = env.get("REPO", ""), env.get("PR_NUMBER", "")
            if not (REPO_RE.fullmatch(repo) and NUM_RE.fullmatch(n)):
                return 1
            pr, files, zt, mf, cs, facts = _fetch_decide(api, repo, n)
            # act is the only reader of allow_auto_merge (G1R2-03): True here for v1. A v2 marker proves nothing by itself, so
            # GitHub has its own switch for it (G2T099B-03): the repository variable FIX_AUTO, off unless exactly `on`.
            allowed = _kind(pr) is None or env.get("FIX_AUTO") == "on"
            out = emit(pr, *decide(pr, files, zt, mf, cs, allowed, facts))
            with open(env["GITHUB_OUTPUT"], "a") as f:
                f.write(out)
            return 0
        if mode == "act":
            return _act(env, api)
        return 1
    except BaseException as e:
        if mode == "act":
            try:
                _undo(api, env["REPO"], env["PR_NUMBER"], env["APP_SLUG"])
            except BaseException:
                pass
        print(f"self-classify {mode} failed: {type(e).__name__}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    import os
    import warnings
    warnings.simplefilter("ignore")  # ast.parse of PR files must print nothing (G1R2-05)
    m = sys.argv[1] if len(sys.argv) == 2 else ""
    tok = os.environ.get("APP_TOKEN" if m == "act" else "GH_TOKEN", "")
    sys.exit(run_mode(m, dict(os.environ), _http(tok)) if tok else 1)
