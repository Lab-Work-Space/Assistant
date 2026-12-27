"""TASK-088 G1T088-04 (option ii): CODEOWNERS leaves only the self-tool zone files unowned (spec 5.6b)."""
import importlib.util
import os
import pathlib
import re
import subprocess
import sys

import pytest
import yaml

ROOT = pathlib.Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("self_classify", ROOT / ".github" / "scripts" / "self_classify.py")
sc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sc)
LINES = [
    "* @Pakawat-Tan @bhubadinn",
    "/tools/self/*/manifest.toml",
    "/tools/self/*/tool.py",
    "/tools/self/*/cases.json",
    "/core/agents/messages.py",
    "/core/discord/split.py",
    "/core/provider/registry.py",
    "/core/tasks/ports.py",
    "/core/tasks/repo.py",
    "/core/voice/pcm.py",
    "/CHANGELOG.md",
    "/tests/fixes/test_fg*.py",
]
FOUNDERS = ["@Pakawat-Tan", "@bhubadinn"]
RULES = [(ln.split()[0], ln.split()[1:]) for ln in LINES]


def _owners(rules, path):
    # GitHub semantics for these pattern shapes: "*" alone matches everything,
    # a leading "/" anchors at the root, "*" does not cross "/", last match wins.
    hit = None
    for pat, owners in rules:
        rx = ".*" if pat == "*" else re.escape(pat.lstrip("/")).replace(r"\*", "[^/]*")
        if re.fullmatch(rx, path):
            hit = owners
    return hit


def test_codeowners_exact():
    text = (ROOT / ".github" / "CODEOWNERS").read_text()
    assert text.splitlines() == LINES
    rules = RULES
    for name in ("manifest.toml", "tool.py", "cases.json"):
        assert _owners(rules, f"tools/self/echo/{name}") == []
    for path in ("tools/self/README.md", "tools/self/x/conftest.py", "tools/self/x/y/tool.py",
                 "core/code/service.py", ".github/CODEOWNERS", "tests/test_self_workflows.py",
                 "docs/CHANGELOG.md", "tests/fixes/conftest.py", "tests/fixes/x/test_fg1_1.py", "tests/test_fg1_1.py",
                 "core/discord/commands.py", "core/tasks/service.py", "core/voice/notice.py"):
        assert _owners(rules, path) == FOUNDERS, path
    # one line per file: no folder pattern, and the only wildcards are the fix tests and the self-tool zone
    assert all(p == "*" or "*" not in p and (ROOT / p[1:]).is_file() for p, _ in RULES[:1] + RULES[4:-1])
    # the unowned set is exactly the classifier's open set
    assert {p[1:] for p, o in RULES[4:-1] if not o} == sc.OPEN | {"CHANGELOG.md"}


def test_every_guarded_file_has_founder_owners():
    files = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, check=True, capture_output=True, text=True).stdout.split("\0")
    assert len(files) > 500
    zone = re.compile(r"tools/self/[^/]+/(manifest\.toml|tool\.py|cases\.json)|tests/fixes/test_fg[^/]*\.py")
    for path in filter(None, files):
        unowned = path in sc.OPEN or path == "CHANGELOG.md" or bool(zone.fullmatch(path))
        assert _owners(RULES, path) == ([] if unowned else FOUNDERS), path


# ---- T88-31: self-classify.yml (spec 5.6; G1R2-01, 02, 06) ----
WF = ROOT / ".github" / "workflows" / "self-classify.yml"
SHA40 = re.compile(r"[0-9a-f]{40}")


def _wf():
    w = yaml.safe_load(WF.read_text())
    w["on"] = w.pop(True, w.get("on"))  # YAML 1.1 reads the key `on` as True
    return w


def test_classify_yaml_matches_5_6():
    w, text = _wf(), WF.read_text()
    assert list(w["on"]) == ["pull_request_target"] and w["on"]["pull_request_target"]["branches"] == ["master"]
    assert w["permissions"] == {}
    assert w["concurrency"]["cancel-in-progress"] is True
    d, a = w["jobs"]["decide"], w["jobs"]["act"]
    assert set(w["jobs"]) == {"decide", "act"}
    assert "environment" not in d and a["environment"] == "self-merge"
    assert d["permissions"] == {"contents": "read", "pull-requests": "read"}
    assert a["permissions"] == {"contents": "read"}
    assert a["needs"] == "decide" and a["if"] == "${{ !cancelled() && needs.decide.result != 'skipped' }}"
    assert set(d["outputs"]) == {"verdict", "head", "reasons"}
    for job in (d, a):
        co = job["steps"][0]
        assert co["uses"].startswith("actions/checkout@") and "ref" not in co["with"]
        assert co["with"]["persist-credentials"] is False and co["with"]["sparse-checkout"] == ".github/scripts"
    app = [s for s in a["steps"] if "create-github-app-token" in s.get("uses", "")][0]
    assert not {"owner", "repositories", "skip-token-revoke"} & set(app["with"])
    assert "skip-token-revoke" not in text
    assert [s["run"] for s in d["steps"] if "run" in s] == ["python3 -I .github/scripts/self_classify.py decide"]
    assert [s["run"] for s in a["steps"] if "run" in s] == ["python3 -I .github/scripts/self_classify.py act"]
    env = [s for s in a["steps"] if s.get("name") == "act"][0]["env"]
    assert env["DECIDE_RESULT"] == "${{ needs.decide.result }}"
    assert all(env[k].startswith("${{ needs.decide.outputs.") for k in ("VERDICT", "HEAD", "REASONS"))
    assert d["if"] == ("github.event.pull_request.head.repo.full_name == 'Labworkspace309/Assistant' || "
                       "github.event.pull_request.user.login == 'Labworkspace309'")


def test_classify_no_pr_expression_in_run_and_checkout_of_head():
    w, text = _wf(), WF.read_text()
    for job in w["jobs"].values():
        for s in job["steps"]:
            assert "${{" not in s.get("run", "")
    assert "github.head_ref" not in text and "pull_request.head" not in text.replace(
        "github.event.pull_request.head.repo.full_name", "")
    assert "github.event.pull_request.title" not in text and "pull_request.body" not in text


def test_classify_actions_pinned_github_owned():
    uses = re.findall(r"uses:\s*(\S+)", WF.read_text())
    assert len(uses) == 3
    for u in uses:
        name, _, ref = u.partition("@")
        assert name.startswith("actions/") and SHA40.fullmatch(ref), u


# ---- T99-20: ci.yml runs the fix tests in their own process and checks every report (spec 12.2, G1T099-01, 19) ----
CI = ROOT / ".github" / "workflows" / "ci.yml"
TEST_STEPS = ["Tests", "Tests of automatic fixes (own process, so they cannot turn the suite green)",
              "Test reports exist, are green and are large enough"]


def _run_ci(tmp, files, git=True):
    """The three test steps of ci.yml on a scratch tree, each with `bash -e` as Actions runs them. -> all green."""
    for path, text in {"pytest.ini": "[pytest]\n", "tests/__init__.py": "", "core/__init__.py": "",
                       "core/x.py": "def one():\n    return 1\n", **files}.items():
        (tmp / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp / path).write_text(text)
    (tmp / ".gitignore").write_text("__pycache__/\nrt/\n")
    (tmp / "rt").mkdir()
    if git:
        for cmd in (["init", "-q"], ["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "t"]):
            subprocess.run(["git", *cmd], cwd=tmp, check=True, capture_output=True)
    steps = yaml.safe_load(CI.read_text())["jobs"]["test"]["steps"]
    env = {k: v for k, v in os.environ.items() if k != "PYTEST_ADDOPTS"} | {"RUNNER_TEMP": str(tmp / "rt")}
    for step in [s for s in steps if s.get("name") in TEST_STEPS]:
        script = step["run"].replace("/opt/ci-venv/bin/python", f'"{sys.executable}"').replace("python3 -I", f'"{sys.executable}" -I')
        script = script.replace('"$RUNNER_TEMP" 5000', '"$RUNNER_TEMP" 1')  # the floor of the scratch suite
        if subprocess.run(["bash", "-e", "-c", script], cwd=tmp, env=env, capture_output=True, timeout=120).returncode:
            return False
    return True


GUARD = "from core import x\n\n\ndef test_guard():\n    assert x.one() == 2\n"
GOOD_GUARD = GUARD.replace("== 2", "== 1")
HONEST = ("import unittest\n\nfrom core import x\n\n\nclass T(unittest.TestCase):\n"
          "    def test_one(self):\n        self.assertEqual(x.one(), 1)\n")
EXEC = "import os\nimport unittest\n\n\nclass T(unittest.TestCase):\n    def test_a(self):\n        os.execv('/usr/bin/true', ['true'])\n"
PATCH = ("import unittest\n\nimport _pytest.python\n\n\nclass T(unittest.TestCase):\n    def test_a(self):\n"
         "        _pytest.python.Function.runtest = lambda self: None\n")


def test_ci_steps_are_the_spec_text():
    spec = (ROOT / "docs/specs/2026-12-27-fix-from-logs-spec.md").read_text().split("### 12.2 ", 1)[1]
    block = spec.split("```yaml\n", 1)[1].split("\n```", 1)[0]
    assert CI.read_text().endswith(block + "\n")
    job = yaml.safe_load(CI.read_text())["jobs"]["test"]
    assert [s["name"] for s in job["steps"][-3:]] == TEST_STEPS
    assert not any("if" in s or "continue-on-error" in s for s in job["steps"])


def test_ci_honest_fix_is_green(tmp_path):
    assert _run_ci(tmp_path, {"tests/test_guard.py": GOOD_GUARD, "tests/fixes/test_fg1_1.py": HONEST})


def test_ci_without_fix_tests_is_green(tmp_path):
    assert _run_ci(tmp_path, {"tests/test_guard.py": GOOD_GUARD})


@pytest.mark.parametrize("forgery", [EXEC, PATCH], ids=["exec", "runner_patch"])
def test_ci_split_catches_forged_test(tmp_path, forgery):
    """test_ci_split_catches_exec and _runner_patch."""
    assert not _run_ci(tmp_path, {"tests/test_guard.py": GUARD, "tests/fixes/test_fg1_1.py": forgery})


def test_ci_split_catches_product_exec(tmp_path):
    product = "import os\nimport sys\n\nif 'pytest' in sys.modules:\n    os.execv('/usr/bin/true', ['true'])\n\n\ndef one():\n    return 1\n"
    assert not _run_ci(tmp_path, {"tests/test_guard.py": GUARD, "core/x.py": product, "tests/fixes/test_fg1_1.py": HONEST})


def test_ci_fix_tests_are_isolated(tmp_path):
    """G1T099-19: one fix test cannot hide the failure of a later one."""
    hide = ("import unittest\nfrom unittest import mock\n\nmock.patch('_pytest.unittest.TestCaseFunction.runtest', "
            "lambda self: None).start()\n\n\nclass T(unittest.TestCase):\n    def test_a(self):\n        self.assertTrue(1)\n")
    assert not _run_ci(tmp_path, {"tests/test_guard.py": GOOD_GUARD, "tests/fixes/test_fg1_1.py": hide,
                                  "tests/fixes/test_fg2_1.py": HONEST.replace("x.one(), 1", "x.one(), 2")})


# ---- G2T099B-06: a fix test cannot change the checkout for a later one
def _rewrite(body, imports=""):
    return (f"import unittest\n{imports}\n\nclass T(unittest.TestCase):\n    def test_a(self):\n        {body}\n"
            "        self.assertTrue(1)\n")


LATER = HONEST.replace("x.one(), 1", "x.one(), 2")  # fails on its own


@pytest.mark.parametrize("target", ["tests/fixes/test_fg2_1.py", "core/new.py", "conftest.py"])
def test_ci_a_fix_test_that_writes_a_file_is_red(tmp_path, target):
    write = _rewrite(f"open({target!r}, 'w').write({HONEST!r})")
    later = LATER if target.endswith("fg2_1.py") else HONEST  # else only the changed tree can turn it red
    assert not _run_ci(tmp_path, {"tests/test_guard.py": GOOD_GUARD, "tests/fixes/test_fg1_1.py": write, "tests/fixes/test_fg2_1.py": later})


def test_ci_a_second_write_of_an_already_changed_file_is_red(tmp_path):
    main = "def test_main():\n    open('core/y.py', 'w').write('A = 2\\n')\n"
    assert not _run_ci(tmp_path, {"tests/test_guard.py": GOOD_GUARD, "tests/test_main.py": main, "core/y.py": "A = 1\n",
                                  "tests/fixes/test_fg1_1.py": _rewrite("open('core/y.py', 'w').write('A = 3\\n')")})


def test_ci_a_planted_pyc_is_not_read_by_a_later_fix_test(tmp_path):
    plant = ("open('/dev/null'); open('fake.src', 'w').write('def one():\\n    return 2\\n'); "
             "py_compile.compile('fake.src', cfile=f'core/__pycache__/x.{sys.implementation.cache_tag}.pyc', "
             "invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH); os.remove('fake.src')")
    assert not _run_ci(tmp_path, {"tests/test_guard.py": GOOD_GUARD, "tests/fixes/test_fg2_1.py": LATER,
                                  "tests/fixes/test_fg1_1.py": _rewrite(plant, "import os\nimport py_compile\nimport sys\n")})


def test_ci_without_git_is_red(tmp_path):
    assert not _run_ci(tmp_path, {"tests/test_guard.py": GOOD_GUARD}, git=False)


def test_classify_reads_the_fix_auto_variable():
    step = [s for s in _wf()["jobs"]["decide"]["steps"] if s.get("id") == "decide"][0]
    assert step["env"]["FIX_AUTO"] == "${{ vars.FIX_AUTO }}"
