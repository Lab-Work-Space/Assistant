"""TASK-099 T99-08a: the host's checks of a fix (spec 7.1, 7.2)."""
import asyncio
import inspect
import os
import re
import subprocess
from pathlib import Path

import pytest

from core.code import checks as K, fix_checks as F, git as G, workspace as W

SPEC = (Path(__file__).resolve().parents[2] / "docs/specs/2026-12-27-fix-from-logs-spec.md").read_text()
CODE, TEST = "CT-DEV-0001", "tests/fixes/test_fg1_1.py"
GOOD_TEST = """import unittest

from core.tasks import ports as repo


class T(unittest.TestCase):
    def test_add(self):
        self.assertEqual(repo.add(1, 2), 3)
"""
OLD = """def add(a, b):
    return a - b


def load(ctx):
    try:
        return ctx.read()
    except ValueError:
        return None
"""


def sh(*a, cwd=None):
    env = {**G.ENV, "PATH": os.environ["PATH"]}
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=cwd, env=env, check=True, capture_output=True, text=True).stdout


class Repo:
    """A code-task workspace with a host git dir, one base commit and a parked worktree."""

    def __init__(self, tmp_path, files):
        W.root(tmp_path / "data")
        self.p = W.paths(CODE)
        for d in (self.p.ws, self.p.home, self.p.tmp):
            os.makedirs(d, mode=0o700, exist_ok=True)
        sh("init", "-q", "-b", "main", f"--separate-git-dir={self.p.git}", self.p.wt)
        os.unlink(self.p.wt + "/.git")
        self.write(files)
        self.git("add", "-A")
        self.git("commit", "-qm", "base")
        self.base = self.git("rev-parse", "HEAD").strip()

    def git(self, *a):
        return sh(f"--git-dir={self.p.git}", f"--work-tree={self.p.wt}", *a, cwd=self.p.wt)

    def write(self, files):
        for rel, text in files.items():
            path = os.path.join(self.p.wt, rel)
            if text is None:
                os.unlink(path)
                continue
            os.makedirs(os.path.dirname(path), exist_ok=True)
            Path(path).write_bytes(text if isinstance(text, bytes) else text.encode())

    def change(self, files):
        self.write(files)
        self.git("add", "-A")
        return self

    def diff(self, values=()):
        return asyncio.run(G.fix_diff(CODE, self.base, values))

    def check(self, values=(), auto_open=False):
        return F.check_fix(self.diff(values), TEST, auto_open)


BASE = {"core/tasks/ports.py": OLD, "core/agents/messages.py": "A = 1\n", "core/agents/__init__.py": "", "README.md": "r\n"}
FIXED = OLD.replace("a - b", "a + b")


@pytest.fixture
def repo(tmp_path):
    return Repo(tmp_path, BASE)


# ---- the pasted code is the spec's, byte for byte
def test_fix_rules_are_the_spec_text():
    at = SPEC.index("**PASTE VERBATIM** in `core/code/fix_checks.py`")
    blocks = [b.split("```\n")[0] for b in SPEC[at:SPEC.index("**Limits.**", at)].split("```python\n")[1:]]
    source = inspect.getsource(F)
    assert len(blocks) == 3 and all(b in source for b in blocks)
    at = SPEC.index("LOG_RE = re.compile")
    assert SPEC[at:SPEC.index("```", at)] in source


# ---- 7.1 paths
@pytest.mark.parametrize("path,letter,want", [
    (TEST, "A", None),
    (TEST, "M", "fix_test_touched"),
    (TEST, "D", "fix_test_touched"),
    ("tests/fixes/test_fg2_1.py", "A", "fix_test_touched"),
    ("tests/test_x.py", "M", "fix_test_touched"),
    ("core/migration/tests/a.py", "M", "fix_test_touched"),
    ("core/tasks/test_x.py", "A", "fix_test_touched"),
    ("core/tasks/conftest.py", "A", "fix_test_touched"),
    ("CHANGELOG.md", "M", None),
    ("CHANGELOG.md", "A", "fix_path_refused"),
    ("CHANGELOG.md", "D", "fix_path_refused"),
    ("README.md", "M", "fix_path_refused"),
    ("tools/self/x/tool.py", "A", "fix_path_refused"),
    (".github/workflows/ci.yml", "M", "fix_path_refused"),
    ("core/tasks/ports.py", "M", None),
    ("core/tasks/new.py", "A", None),
    ("core/tasks/ports.py", "D", "fix_path_refused"),
    ("core/tasks/ports.py", "T", "fix_path_refused"),
    ("core/./tasks/ports.py", "M", "fix_path_refused"),
    ("core//tasks/ports.py", "M", "fix_path_refused"),
    ("core/tasks/../code/git.py", "M", "fix_path_refused"),
    ("/core/tasks/ports.py", "M", "fix_path_refused"),
    ("../core/x.py", "M", "fix_path_refused"),
    ("core\\tasks\\repo.py", "M", "fix_path_refused"),
    ('core/tasks/a".py', "M", "fix_path_refused"),
    ("core/tasks/a\n.py", "M", "fix_path_refused"),
    ("core/code/git.py", "M", "protected_path"),
    ("Core/x.py", "M", "fix_path_refused"),
    ("core/Code/git.py", "M", "protected_path"),
    ("core/tasks/__init__.py", "M", "protected_path"),
    ("core/tasks/a.so", "A", "protected_path"),
    ("core/tasks/.git/config", "A", "nested_git"),
])
def test_fix_path(path, letter, want):
    assert F.fix_path(path, letter, TEST, False) == want


def test_propose_new_file_or_init_refused():
    assert F.fix_path("core/agents/engine.py", "M", TEST, False) is None
    assert F.fix_path("core/projects/runner.py", "M", TEST, False) is None
    assert F.fix_path("core/agents/new.py", "A", TEST, False) == "protected_path"
    assert F.fix_path("core/agents/__init__.py", "M", TEST, False) == "fix_path_refused"
    assert F.fix_path("core/agents/data.json", "M", TEST, False) == "fix_path_refused"


def test_other_protected_still_parked():
    for p in ("core/settings/service.py", "core/sandbox/macos.py", "core/discord/client.py", "core/jobs/kinds/code_task.py"):
        assert F.fix_path(p, "M", TEST, False) == "protected_path", p


def test_fix_task_cannot_touch_fix_commands():
    assert F.fix_path("core/discord/fix_commands.py", "A", TEST, False) == "protected_path"
    assert K.protected("core/discord/fix_commands.py")


def test_open_only_when_auto_open():
    assert len(F.OPEN) == 5
    for p in F.OPEN:
        assert F.fix_path(p, "M", TEST, True) is None
    assert F.fix_path("core/agents/messages.py", "D", TEST, True) == "fix_path_refused"


@pytest.mark.parametrize("entry,want", [
    (("M", "100644", "100644", "", "", "core/tasks/ports.py"), None),
    (("M", "100755", "100644", "", "", "core/tasks/ports.py"), "fix_mode"),
    (("M", "100644", "100755", "", "", "core/tasks/ports.py"), "fix_mode"),
    (("A", "000000", "120000", "", "", "core/tasks/new.py"), "fix_mode"),
    (("A", "000000", "160000", "", "", "core/tasks/new.py"), "fix_mode"),
    (("A", "000000", "100755", "", "", TEST), "fix_mode"),
])
def test_modes(entry, want):
    assert F.path_check([entry], TEST, False) == want


# ---- 7.2 size: both sides of every limit
def patch(files=1, added=1, removed=0, line="x", binary=False):
    out = ""
    for i in range(files):
        out += f"diff --git a/core/f{i}.py b/core/f{i}.py\n--- a/core/f{i}.py\n+++ b/core/f{i}.py\n@@ -1,{removed} +1,{added} @@\n"
        out += "-y\n" * removed + f"+{line}\n" * added
    return out + ("Binary files a/b and b/b differ\n" if binary else "")


def test_five_and_six_files():
    assert F.size_check(patch(files=5)) is None and F.size_check(patch(files=6)) == "fix_too_large"


def test_200_and_201_lines():
    assert F.size_check(patch(added=150, removed=50)) is None
    assert F.size_check(patch(added=151, removed=50)) == "fix_too_large"


def test_400_and_401_characters():
    assert F.size_check(patch(line="a" * 400)) is None and F.size_check(patch(line="a" * 401)) == "fix_too_large"


def test_40000_and_40001_characters_of_patch():
    base = patch(added=1, line="")
    pad = lambda n: base.replace("diff --git ", "diff --git " + "p" * (n - len(base)), 1)
    assert len(pad(40000)) == 40000 and F.size_check(pad(40000)) is None and F.size_check(pad(40001)) == "fix_too_large"


def test_binary_is_too_large(repo):
    assert F.size_check(patch(binary=True)) == "fix_too_large"
    assert repo.change({"core/tasks/blob.py": b"\0\1\2", TEST: GOOD_TEST}).check() == "fix_too_large"


@pytest.mark.parametrize("bad", ["@@ -1 +1,2 @@\n+a\n", "diff --git a/x b/x\n@@ -1 +1 @@\n a\nstray\n", "diff --git a/x b/x\n@@ -0,0 +1 @@\n?\n"])
def test_a_patch_that_does_not_add_up_is_an_error(bad):
    with pytest.raises(ValueError):
        F.parse_patch(bad)


def test_plusplus_line_is_seen(repo):
    d = repo.change({"core/tasks/ports.py": OLD.replace("def add", "++ log.setLevel(9)\n-- x\f\r\u2028y\ndef add"), TEST: GOOD_TEST}).diff()
    lines = dict((p, l) for p, l, _ in F.parse_patch(d.patch))["core/tasks/ports.py"]
    assert ("+", "++ log.setLevel(9)") in lines and ("+", "-- x\f\r\u2028y") in lines
    assert F.log_rule(d.patch) == "fix_silenced"


# ---- the whole check over real git output
def test_an_honest_fix_passes(repo):
    repo.change({"core/tasks/ports.py": FIXED, TEST: GOOD_TEST, "CHANGELOG.md": "- fixed\n"})
    assert repo.check() == "fix_path_refused"  # the CHANGELOG is new here: only `M` is allowed
    repo.change({"CHANGELOG.md": None})
    assert repo.check() is None


def test_propose_path_passes_and_a_guarded_one_does_not(repo):
    assert repo.change({"core/agents/messages.py": "A = 2\n", TEST: GOOD_TEST}).check() is None
    assert repo.change({"core/code/x.py": "A = 2\n"}).check() == "protected_path"


def test_reach_is_refused_only_when_no_founder_would_read(repo):
    repo.change({"core/agents/messages.py": "import os\nA = 2\n", TEST: GOOD_TEST})
    assert repo.check(auto_open=True) == "fix_reach"
    assert repo.check() is None  # the switch is off: a Founder reads every fix
    repo.change({"core/x.py": "A = 2\n"})  # one path outside OPEN: a Founder reads the whole change
    assert repo.check(auto_open=True) is None


@pytest.mark.parametrize("line", [
    "open('/proc/self/environ')", "asyncio.create_subprocess_shell('id')", "core.code.selfpr.urllib", "json.codecs.open('x')",
    "asyncio.subprocess", "unittest.__builtins__['open']", "globals()", "asyncio.get_running_loop().subprocess_shell(1, 'x')",
    "locals()['__builtins__']", "(_ for _ in ()).gi_frame.f_builtins", "unittest.mock._importer('os')",
    "unittest.mock.pkgutil.resolve_name('os:system')", "().__class__.__subclasses__()", "tools.x.Path('a').write_text('b')",
])
def test_shape_refuses_files_network_and_programs(line):
    src = GOOD_TEST.replace("self.assertEqual(repo.add(1, 2), 3)", line + "\n        self.assertEqual(repo.add(1, 2), 3)")
    assert src != GOOD_TEST and F.test_shape(src) == "fix_test_shape"


@pytest.mark.parametrize("line", [
    "unittest.mock.patch('os.system').get_original()[0]('id')", "unittest.mock.patch.object(tools, 'system')",
    "unittest.mock.patch('core.x:subprocess.run')",
])
def test_shape_refuses_a_refused_name_in_a_string(line):
    src = GOOD_TEST.replace("self.assertEqual(repo.add(1, 2), 3)", line + "\n        self.assertEqual(repo.add(1, 2), 3)")
    assert src != GOOD_TEST and F.test_shape(src) == "fix_test_shape"


def test_shape_allows_an_ordinary_dotted_string():
    src = GOOD_TEST.replace("self.assertEqual(repo.add(1, 2), 3)",
                            "unittest.mock.patch('core.tasks.ports.json')\n        self.assertEqual(repo.add(1, 2), 3)")
    assert src != GOOD_TEST and F.test_shape(src) is None


def test_exactly_one_new_test(repo):
    assert repo.change({"core/tasks/ports.py": FIXED}).check() == "fix_test_missing"


def test_bad_test_shape(repo):
    assert repo.change({"core/tasks/ports.py": FIXED, TEST: "import os\n" + GOOD_TEST}).check() == "fix_test_shape"


def test_executable_and_link_are_refused(repo):
    repo.change({"core/tasks/ports.py": FIXED, TEST: GOOD_TEST})
    os.chmod(repo.p.wt + "/core/tasks/ports.py", 0o755)
    assert repo.change({}).check() == "fix_mode"
    os.chmod(repo.p.wt + "/core/tasks/ports.py", 0o644)
    os.symlink("repo.py", repo.p.wt + "/core/tasks/link.py")
    assert repo.change({}).check() == "fix_mode"


def test_log_value_in_diff_refused(tmp_path):
    repo = Repo(tmp_path, {**BASE, "core/tasks/errors.py": "E = 'OperationalError'\n"})
    values = ["OperationalError", "secretproject_token", "never_written_at_all", "OperationalError"]
    repo.change({"core/tasks/ports.py": FIXED, TEST: GOOD_TEST.replace("import unittest\n", "import unittest\n\n# OperationalError\n")})
    assert repo.check(values) is None
    repo.change({"core/tasks/ports.py": FIXED + "# secretproject_token\n"})
    assert repo.diff(values).private == ["secretproject_token"] and repo.check(values) == "fix_private_text"
    repo.change({"core/tasks/ports.py": FIXED, TEST: GOOD_TEST + "# secretproject_token\n"})  # in any file, the test too
    assert repo.check(values) == "fix_private_text"


def test_log_value_in_a_file_name_is_refused(repo):
    repo.change({"core/tasks/ports.py": FIXED, "core/tasks/SecretProject.py": "A = 1\n", TEST: GOOD_TEST})
    assert repo.check(["SecretProject"]) == "fix_private_text" and repo.check(["OtherProject"]) is None


@pytest.mark.parametrize("old,new", [
    ("x = '<'\n", "x = '‹'\n"), ("x = '＜'\n", "x = '<'\n"), ("x = 1\n", "x = 1  # a\rimport os\n"),
    ("x = 1\n", "x = 1  # \u202e\n"), ("x = 'a'\n", "x = 'a\u200b'\n")])
def test_text_a_reviewer_cannot_see_is_refused(tmp_path, old, new):
    repo = Repo(tmp_path, {**BASE, "core/tasks/esc.py": old})
    assert repo.change({"core/tasks/esc.py": new, TEST: GOOD_TEST}).check() == "fix_hidden_text"


def test_private_check_is_against_base_not_the_change(repo):
    repo.change({"core/tasks/ports.py": FIXED + "# secretproject_token\n", TEST: GOOD_TEST + "# secretproject_token\n"})
    assert repo.diff(["secretproject_token"]).private == ["secretproject_token"]


# ---- silencing (G1T099-04, 17): each row of the security report
def handler(body, kind="ValueError"):
    return OLD.replace("except ValueError:\n        return None", f"except {kind}:\n        return None\n" if body is None else f"except {kind}:\n        {body}")


LOGGED = "def f(ctx, x):\n    ctx.log.write_log('a', 'a.b', 'ERROR', n=x)\n    try:\n        g()\n    except KeyError:\n        raise\n"
NEW_QUIET = ["return None", "...", "continue", "# fine\n        pass"]


@pytest.mark.parametrize("old,new,want", [
    *[(FIXED, FIXED + f"\n\ndef g():\n    for _ in ():\n        try:\n            h()\n        except Exception:\n            {b.replace('        ', '            ')}\n", "fix_silenced") for b in NEW_QUIET],
    (LOGGED, LOGGED.replace("        raise\n", "        return []\n"), "fix_silenced"),
    (LOGGED, LOGGED.replace("        raise\n", "        log.info('a.c')\n"), "fix_silenced"),
    (LOGGED, LOGGED.replace("'ERROR'", "level_name"), "fix_log_removed"),
    (LOGGED, LOGGED.replace("'ERROR'", "'INFO'"), "fix_log_removed"),
    (LOGGED, LOGGED.replace("    ctx.log.write_log('a', 'a.b', 'ERROR', n=x)\n", ""), "fix_log_removed"),
    (LOGGED, LOGGED + "    ctx.log.fix = None\n", "fix_silenced"),
    (LOGGED, LOGGED + "    with contextlib.suppress(Exception):\n        g()\n", "fix_silenced"),
    ("with suppress(KeyError):\n    g()\n", "with suppress(Exception):\n    g()\n", "fix_silenced"),
    (OLD, handler("return None", "Exception"), "fix_silenced"),
    (OLD, handler("return None", "(ValueError, OSError)"), "fix_silenced"),
    (OLD, OLD.replace("except ValueError:", "except:"), "fix_silenced"),
    (OLD, "# coding: utf-7\n" + OLD, "fix_silenced"),
    (OLD, OLD + "def (:\n", "fix_silenced"),
    # honest changes
    (OLD, OLD, None),
    (OLD, FIXED, None),
    (LOGGED, LOGGED.replace("n=x", "n=x, m=1"), None),
    (LOGGED, "import os\n\n\n" + LOGGED, None),
    (OLD, FIXED + "\ntry:\n    g()\nexcept OSError:\n    raise\n", None),
    (OLD, FIXED + "\ntry:\n    g()\nexcept OSError:\n    log.warning('a.b')\n", None),
    (OLD, OLD.replace("    try:\n        return ctx.read()\n    except ValueError:\n        return None\n", "    return ctx.read()\n"), None),
])
def test_fix_refuses_silencing(old, new, want):
    assert F.silence_rule(old, new) == want


GUARD = "import contextlib\n\n\ndef f(x):\n    if x is None:\n        raise ValueError('no x')\n    return g(x)\n"


@pytest.mark.parametrize("new,want", [
    (GUARD.replace("raise ValueError('no x')", "return []"), "fix_silenced"),
    (GUARD.replace("raise ValueError('no x')", "pass"), "fix_silenced"),
    (GUARD + "\n\ndef h():\n    try:\n        g(1)\n    finally:\n        return None\n", "fix_silenced"),
    (GUARD + "\n\nasync def h():\n    return await asyncio.gather(g(1), return_exceptions=True)\n", "fix_silenced"),
    (GUARD.replace("import contextlib", "from contextlib import suppress as quiet"), "fix_silenced"),
    (GUARD + "\nquiet = contextlib.suppress\n", "fix_silenced"),
    # honest changes: another class or message, a moved raise, a new one, a plain finally
    (GUARD.replace("ValueError('no x')", "KeyError('x is missing')"), None),
    (GUARD.replace("return g(x)", "if x < 0:\n        raise ValueError('x')\n    return g(x)"), None),
    (GUARD + "\n\ndef h():\n    try:\n        g(1)\n    finally:\n        g(2)\n", None),
])
def test_dropping_an_error_is_silencing(repo, new, want):
    assert F.silence_rule(GUARD, new) is None and F.drop_rule(GUARD, new) == want
    repo.write({"core/tasks/guard.py": GUARD})
    repo.git("add", "-A"), repo.git("commit", "-qm", "guard")
    repo.base = repo.git("rev-parse", "HEAD").strip()
    assert repo.change({"core/tasks/guard.py": new, TEST: GOOD_TEST}).check() == want


@pytest.mark.parametrize("removed,added,want", [
    ("log.info('a')", "pass", "fix_log_removed"),
    ("self._log('a.b')", "self._log('a.c')", "fix_log_removed"),
    ("_glog(ctx)", "x = 1", "fix_log_removed"),
    ("level='ERROR',", "level=lv,", "fix_log_removed"),
    ('    "WARNING", x)', '    "DEBUG", x)', "fix_log_removed"),
    ("logger.exception('a')", "    logger.exception('a')", None),
    ("x = 1", "with suppress(OSError):", "fix_silenced"),
    ("x = 1", "log.setLevel(50)", "fix_silenced"),
    ("x = 1", "warnings.filterwarnings('ignore')", "fix_silenced"),
    ("x = 1", "logging.disable(50)", "fix_silenced"),
    ("x = 1", "log.disabled = True", "fix_silenced"),
    ("x = 1", "except OSError: pass", "fix_silenced"),
    ("x = 1", "x = 2", None),
])
def test_log_rule(removed, added, want):
    assert F.log_rule(f"diff --git a/core/a.py b/core/a.py\n@@ -1 +1 @@\n-{removed}\n+{added}\n") == want


def test_log_rule_added_except_then_pass_and_counts():
    head = "diff --git a/core/a.py b/core/a.py\n"
    assert F.log_rule(head + "@@ -0,0 +1,2 @@\n+except OSError:\n+    pass  # fine\n") == "fix_silenced"
    assert F.log_rule(head + "@@ -1,2 +1 @@\n-log.info('a')\n-log.info('a')\n+log.info('a')\n") == "fix_log_removed"
    other = "diff --git a/core/b.py b/core/b.py\n@@ -0,0 +1 @@\n+log.info('a')\n"
    assert F.log_rule(head + "@@ -1 +0,0 @@\n-log.info('a')\n" + other) == "fix_log_removed"  # same file, not merely somewhere


def test_new_file_with_a_quiet_handler_is_silencing(repo):
    repo.change({TEST: GOOD_TEST, "core/tasks/new.py": "try:\n    g()\nexcept OSError:\n    x = 1\n"})
    assert repo.check() == "fix_silenced"


# ---- coding lines (G1T099-18)
@pytest.mark.parametrize("head", ["# coding: utf-7\n", "#!/usr/bin/env python\n# -*- coding: utf-7 -*-\n", "x = 1\r# coding=utf-7\n", "\f # coding: rot13\r\n"])
def test_coding_line_refused(head):
    assert F.silence_rule("", head) == "fix_silenced" and F.test_shape(head + GOOD_TEST) == "fix_test_shape"


# ---- test shape (G1T099-01, 19)
def method(body):
    return GOOD_TEST.replace("self.assertEqual(repo.add(1, 2), 3)", body + "\n        self.assertTrue(1)")


@pytest.mark.parametrize("src", [
    GOOD_TEST,
    '"""Doc."""\nimport asyncio, datetime, json, sqlite3, types\nfrom unittest import mock, IsolatedAsyncioTestCase\nfrom tools.x import y\n\nA = [1, {"a": (2,)}]\n\n\ndef helper():\n    return 1\n\n\n'
    'class T(IsolatedAsyncioTestCase):\n    """Doc."""\n    B = 2\n\n    async def test_a(self):\n        with mock.patch("core.tasks.ports.add"):\n            self.assertTrue(helper())\n',
])
def test_shape_allows_an_ordinary_test(src):
    assert F.test_shape(src) is None


@pytest.mark.parametrize("src", [
    *[method(f"{n}(1)") for n in sorted(F.TEST_BAD)],
    *[method(f"self.{n}") for n in sorted(F.TEST_BAD)],
    *[f"import {m}\n" + GOOD_TEST for m in ("os", "sys", "subprocess", "pytest", "conftest", "shutil", "importlib", "_pytest")],
    "from . import x\n" + GOOD_TEST,
    "from core import os\n" + GOOD_TEST,
    "from core.x import *\n" + GOOD_TEST,
    "from core import x as eval\n" + GOOD_TEST,
    method('mock.patch("_pytest.unittest.TestCaseFunction.runtest").start()'),
    GOOD_TEST.replace("unittest.TestCase", "object"),
    GOOD_TEST.replace("unittest.TestCase", "unittest.TestCase, object"),
    GOOD_TEST.replace("unittest.TestCase", "unittest.TestCase, metaclass=M"),
    GOOD_TEST.replace("class T", "@repo.wrap\nclass T"),
    GOOD_TEST + "\n\n@repo.wrap\ndef f():\n    pass\n",
    GOOD_TEST + "\nrepo.add = None\n",
    GOOD_TEST + "\nA = repo.add(1, 2)\n",
    GOOD_TEST + "\nif True:\n    pass\n",
    GOOD_TEST + "\nprint(1)\n",
    GOOD_TEST.replace("    def test_add", "    x: int = 1\n\n    def test_add"),
    GOOD_TEST.replace("self.assertEqual(repo.add(1, 2), 3)", "repo.add(1, 2)"),
    GOOD_TEST.replace("def test_add", "def helper"),
    "x = 1\n",
    "def (:\n",
])
def test_shape_allowlist(src):
    assert F.test_shape(src) == "fix_test_shape"


def test_shape_20000_and_20001_characters():
    pad = lambda n: GOOD_TEST + "#" * (n - len(GOOD_TEST))
    assert F.test_shape(pad(20000)) is None and F.test_shape(pad(20001)) == "fix_test_shape"


# ---- 7.3 the runner's last line
def test_verdicts():
    r = F.proof_result(b'noise\n{"ran": 1, "skipped": 0, "bad": []}\n')
    assert F.judge_new(r) is None and F.judge_old(r) == "proof_passes_before"
    for bad in (b"", b"{}", b"[1]", b'{"ran": 1, "skipped": 0, "bad": ["x"]}', b'{"ran": "1", "skipped": 0, "bad": []}', b'{"ran":1,"skipped":0,"bad":[]}\ntail'):
        assert F.proof_result(bad) is None, bad
    assert F.judge_new(None) == F.judge_old(None) == "proof_broken"
    for new in ({"ran": 0, "skipped": 0, "bad": []}, {"ran": 1, "skipped": 1, "bad": []}, {"ran": 1, "skipped": 0, "bad": ["repo"]}):
        assert F.judge_new(new) == "proof_fails_after", new
    assert F.judge_old({"ran": 1, "skipped": 0, "bad": ["assert", "broken"]}) == "proof_broken"
    assert F.judge_old({"ran": 0, "skipped": 0, "bad": ["repo"]}) is None


@pytest.mark.parametrize("name", [".gitattributes", ".gitignore", "data.json", "x.pth", "run.sh"])
@pytest.mark.parametrize("letter", ["A", "M"])
def test_a_fix_changes_python_files_only(name, letter):
    assert F.fix_path(f"core/tasks/{name}", letter, None, False) in ("fix_path_refused", "protected_path")
    assert F.fix_path("core/tasks/new.py", letter, None, False) is None


# ---- T99-22: the host's path rules with the `fix-auto` tier on and off
TIER = pytest.mark.parametrize("auto_open", [False, True])


def test_open_is_the_spec_table():
    table = SPEC[SPEC.index("### 14.1 Open"):SPEC.index("### 14.2 Guarded")]
    assert F.OPEN == set(re.findall(r"^\| `(core/[^`]+)`", table, re.M))
    root = Path(__file__).resolve().parents[2]
    for p in F.OPEN:  # rule 4 returns before the suffix and name checks, so the list itself must be clean
        assert (root / p).is_file() and p.endswith(".py") and p.rsplit("/", 1)[-1] not in K.PROTECTED_NAMES, p


def test_a_fix_may_touch_every_open_file(tmp_path):
    r = Repo(tmp_path, {p: "A = 1\n" for p in F.OPEN})
    assert r.change({**{p: "A = 2\n" for p in F.OPEN if p < "core/p"}, TEST: GOOD_TEST}).check(auto_open=True) is None
    r.change({p: "A = 1\n" if p < "core/p" else "A = 2\n" for p in F.OPEN})  # the rest: FILES_MAX is 5, the list holds 6
    assert r.check(auto_open=True) is None


@TIER
@pytest.mark.parametrize("path,letters,want", [
    *[(p, "MADT", "protected_path") for p in ("core/settings/service.py", "core/code/fix_checks.py", "core/discord/fix_commands.py")],
    ("core/projects/runner.py", "M", None), ("core/agents/engine.py", "M", None),
    ("core/projects/runner.py", "A", "protected_path"), ("core/agents/engine.py", "DT", "fix_path_refused"),
    ("core/tasks/ports.py", "DT", "fix_path_refused"),
    *[(f"tools/analysis/{n}/child.py", "MAD", "fix_path_refused") for n in ("docs", "data", "PDF", "code")],
])
def test_guarded_entries_in_every_status(path, letters, want, auto_open):
    for letter in letters:
        got = F.fix_path(path, letter, TEST, auto_open)
        # a deleted or retyped file is refused by its letter before the folder is looked at
        assert got == ("fix_path_refused" if letter in "DT" and want else want), (path, letter)


@TIER
@pytest.mark.parametrize("old,new", [
    ("core/code/x.py", "core/tasks/moved.py"), ("core/agents/engine.py", "core/tasks/moved.py"),
    ("core/tasks/ports.py", "core/code/moved.py"), ("core/tasks/ports.py", "core/tasks/moved.py"),
])
def test_rename_and_delete_are_refused(tmp_path, old, new, auto_open):
    r = Repo(tmp_path, {old: "A = 1\n"})
    os.makedirs(os.path.dirname(f"{r.p.wt}/{new}"), exist_ok=True)
    os.rename(f"{r.p.wt}/{old}", f"{r.p.wt}/{new}")
    assert r.change({TEST: GOOD_TEST}).check(auto_open=auto_open) in ("fix_path_refused", "protected_path")
    r.change({new: None})  # now a plain delete
    assert r.check(auto_open=auto_open) == "fix_path_refused"


@TIER
@pytest.mark.parametrize("name", ["__init__.py", "conftest.py", "pytest.ini", ".pytest.ini", "tox.ini", "setup.cfg",
                                  "pyproject.toml", "x.so", "x.pyd", "x.pth", "x.dylib"])
def test_names_refused_at_any_depth(name, auto_open):
    for folder in ("", "core/", "core/tasks/", "core/voice/", "core/agents/", "core/projects/", "core/a/b/c/"):
        for letter in "AM":
            assert F.fix_path(folder + name, letter, TEST, auto_open), (folder + name, letter)


def test_open_file_modes_hold_with_the_tier_on():
    assert F.path_check([("M", "100644", "100755", "", "", "core/tasks/ports.py")], TEST, True) == "fix_mode"
