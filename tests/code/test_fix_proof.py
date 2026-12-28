"""TASK-099 T99-08a: the proof trees from git objects and the fail-before proof (spec 7.3, G1T099-09)."""
import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from core.code import git as G, proof_main as P, workspace as W
from test_fix_checks import CODE, FIXED, GOOD_TEST, OLD, TEST, Repo

ROOT = Path(__file__).resolve().parents[2]
BASE = {"core/__init__.py": "", "core/tasks/__init__.py": "", "core/tasks/ports.py": OLD}


@pytest.fixture
def repo(tmp_path):
    return Repo(tmp_path, BASE)


def trees(repo):
    p = repo.p
    return [x for x in (p.new, p.old, p.index, p.index + ".lock") if os.path.lexists(x)]


def files(root):
    return {os.path.relpath(os.path.join(d, f), root) for d, ds, fs in os.walk(root) for f in fs + [x for x in ds if os.path.islink(os.path.join(d, x))]}


def export(repo, look):
    async def go():
        async with G.export_trees(CODE, repo.base, TEST) as (new, old):
            return look(Path(new), Path(old))
    return asyncio.run(go())


def test_proof_trees_hold_base_and_index(repo):
    repo.change({"core/tasks/ports.py": FIXED, TEST: GOOD_TEST})
    repo.write({"core/tasks/ports.py": "unstaged = 1\n", TEST: "unstaged = 1\n"})

    def look(new, old):
        assert (new / "core/tasks/ports.py").read_text() == FIXED and (old / "core/tasks/ports.py").read_text() == OLD
        assert (new / TEST).read_text() == GOOD_TEST == (old / TEST).read_text()
    export(repo, look)
    assert trees(repo) == []


def test_proof_ignores_untracked_and_ignored_files(repo):
    repo.change({TEST: GOOD_TEST, "core/.gitignore": "note.db\n.gitattributes\n"})
    repo.write({"core/note.db": "ignored", "core/untracked.py": "x = 1\n", "core/tasks/.gitattributes": "*.py text eol=crlf\n"})

    def look(new, old):
        for t in (new, old):
            assert not files(t) & {"core/note.db", "core/untracked.py", "core/tasks/.gitattributes"}
            assert b"\r" not in (t / "core/tasks/ports.py").read_bytes()  # an ignored attributes file rewrites nothing
    export(repo, look)


def test_proof_tree_has_no_outside_link(repo, tmp_path):
    outside = tmp_path / "secret"
    outside.write_text("SENTINEL")
    repo.change({TEST: GOOD_TEST, ".gitignore": "leak\n"})
    os.symlink(outside, repo.p.wt + "/leak")
    os.symlink(outside, repo.p.wt + "/committed_link")  # even a staged link comes out as a plain file
    repo.git("add", "committed_link")

    def look(new, old):
        assert "leak" not in files(new) | files(old)
        assert not (new / "committed_link").is_symlink() and (new / "committed_link").read_text() == str(outside)
    export(repo, look)


def test_trees_are_removed_on_failure_and_replaced_at_the_start(repo):
    repo.change({TEST: GOOD_TEST})
    for x in (repo.p.new, repo.p.old):
        os.makedirs(x)
        Path(x, "stale").write_text("x")
    export(repo, lambda new, old: assert_not(new / "stale", old / "stale"))

    def boom(new, old):
        raise RuntimeError("x")
    with pytest.raises(RuntimeError):
        export(repo, boom)
    assert trees(repo) == []
    repo.base = "0" * 40  # fails inside the export, after `new` exists
    with pytest.raises(G.GitError):
        export(repo, lambda new, old: None)
    assert trees(repo) == []


def assert_not(*paths):
    assert not any(p.exists() for p in paths)


def test_export_refuses_odd_arguments(repo):
    for base, test in (("HEAD", TEST), (repo.base, "core/x.py"), (repo.base, "tests/fixes/../../x.py")):
        async def go():
            async with G.export_trees(CODE, base, test):
                pass
        with pytest.raises(G.GitError):
            asyncio.run(go())


def test_workspace_rm_deletes_the_proof_trees(repo):
    os.makedirs(repo.p.new)
    os.makedirs(repo.p.old)
    Path(repo.p.index).write_text("x")
    W.rm(CODE)
    assert trees(repo) == [] and not os.path.exists(repo.p.ws)


# ---- the script itself, without a sandbox
def script(tmp_path, test, product=FIXED):
    for rel, text in {**BASE, "core/tasks/ports.py": product, TEST: test}.items():
        (tmp_path / "t" / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / "t" / rel).write_text(text)
    r = subprocess.run([sys.executable, "-I", "-B", str(ROOT / "core/code/proof_main.py"), str(tmp_path / "t"), TEST],
                       capture_output=True, text=True, timeout=60, cwd="/")
    assert r.returncode == 0 and r.stdout.count("\n") == 1, r.stdout + r.stderr
    return json.loads(r.stdout)


def t(body, head=""):
    return f"import unittest\n{head}\nfrom core.tasks import ports as repo\n\n\nclass T(unittest.TestCase):\n    def test_a(self):\n        {body}\n"


@pytest.mark.parametrize("test,product,want", [
    (GOOD_TEST, FIXED, {"ran": 1, "skipped": 0, "bad": []}),
    (GOOD_TEST, OLD, {"ran": 1, "skipped": 0, "bad": ["assert"]}),
    (t("repo.add(1, 2)"), "def add(a, b):\n    return nope\n", {"ran": 1, "skipped": 0, "bad": ["repo"]}),
    (t("nope"), FIXED, {"ran": 1, "skipped": 0, "bad": ["broken"]}),
    (t("self.assertTrue(1)", "from core.tasks.ports import nope"), FIXED, {"ran": 0, "skipped": 0, "bad": ["broken"]}),
    (t("self.assertTrue(1)", "import core.nope"), FIXED, {"ran": 0, "skipped": 0, "bad": ["broken"]}),
    (t("self.assertTrue(1)"), "raise KeyError('x')\n", {"ran": 0, "skipped": 0, "bad": ["repo"]}),
    (t("with self.subTest(1):\n            self.fail()"), FIXED, {"ran": 1, "skipped": 0, "bad": ["assert"]}),
    (t("self.skipTest('x')"), FIXED, {"ran": 1, "skipped": 1, "bad": []}),
    (t("raise SystemExit(0)"), FIXED, {"ran": 1, "skipped": 0, "bad": ["broken"]}),
    (t("print('x' * 300000)\n        print('{\"ran\": 9}', end='')"), FIXED, {"ran": 1, "skipped": 0, "bad": []}),
])
def test_runner_line(tmp_path, test, product, want):
    assert script(tmp_path, test, product) == want


# ---- the real proof in the project's sandbox
def backend(tmp_path):
    from core.sandbox import linux
    from core.sandbox.macos import MacosBackend, SandboxPaths
    if sys.platform.startswith("linux") and not os.access(linux.BWRAP, os.X_OK):
        pytest.skip("the proof's sandbox test needs Linux with bwrap")
    for d in ("knowledge", "logs"):
        (tmp_path / d).mkdir(exist_ok=True)
    rp = os.path.realpath
    paths = SandboxPaths(home=rp(os.path.expanduser("~")), project_root=rp(ROOT), data_dir=rp(tmp_path / "data"),
                         db_path=rp(tmp_path / "data" / "emp.db"), knowledge_dir=rp(tmp_path / "knowledge"), log_dir=rp(tmp_path / "logs"))
    b = (MacosBackend if sys.platform == "darwin" else linux.LinuxBackend)(paths)
    assert b.available()
    return b


def prove(tmp_path, repo, **kw):
    # the Linux sandbox refuses reads under /home, where a CI checkout lives; on the server it is under /opt
    runner = tmp_path / "proof_main.py"
    runner.write_bytes(Path(P.__file__).read_bytes())
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(P, "__file__", str(runner))
        return asyncio.run(P.prove(backend(tmp_path), CODE, repo.base, TEST, **kw))


@pytest.mark.parametrize("product,test,want", [
    (FIXED, GOOD_TEST, None),
    (OLD + "\n# no change of behaviour\n", GOOD_TEST, "proof_fails_after"),
    (FIXED, GOOD_TEST.replace("repo.add(1, 2), 3", "1, 1"), "proof_passes_before"),
])
def test_real_proof(tmp_path, repo, product, test, want):
    repo.change({"core/tasks/ports.py": product, TEST: test})
    assert prove(tmp_path, repo) == want
    assert trees(repo) == []


def test_real_proof_broken_when_the_test_needs_the_fix_to_import(tmp_path, repo):
    repo.change({"core/tasks/ports.py": FIXED + "NEW = 1\n", TEST: GOOD_TEST.replace("ports as repo", "ports as repo\nfrom core.tasks.ports import NEW")})
    assert prove(tmp_path, repo) == "proof_broken"


def test_real_proof_runs_cannot_see_each_other(tmp_path, repo):
    # a mark left by the first run (new tree) must not make the old tree fail
    body = ("import json, unittest\n\nfrom core.tasks import ports as repo\n\n\nclass T(unittest.TestCase):\n    def test_a(self):\n"
            "        with open('mark', 'x'):\n            pass\n        self.assertTrue(True)\n")
    repo.change({TEST: body})
    assert prove(tmp_path, repo) == "proof_passes_before"


def test_real_proof_timeout(tmp_path, repo):
    repo.change({TEST: t("while True:\n            pass")})
    assert prove(tmp_path, repo, timeout=5) == "proof_timeout"
    assert trees(repo) == []


def test_real_proof_disk_limit(tmp_path, repo):
    """G2T099-04: a test that fills the disk is stopped, and its files are gone afterwards."""
    body = ("import unittest\n\nfrom core.tasks import ports as repo\n\n\nclass T(unittest.TestCase):\n    def test_a(self):\n        for i in range(12):\n"
            "            with open(f'f{i}', 'wb') as f:\n                f.truncate(100 << 20)\n        while True:\n            pass\n")
    repo.change({"core/tasks/ports.py": FIXED, TEST: body})
    assert prove(tmp_path, repo, timeout=30) == "proof_broken"
    assert os.listdir(repo.p.tmp) == [] and os.listdir(repo.p.home) == [] and trees(repo) == []
