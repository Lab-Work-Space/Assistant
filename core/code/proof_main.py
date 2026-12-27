"""Fail-before proof of a fix (TASK-099 spec 7.3).

As a script (`-I -B proof_main.py <tree> <test_path>`, in the sandbox) it runs one test file and prints one JSON line. The module level is
stdlib only: `core` must resolve to the tree under test. `prove` is the host side and imports what it needs itself.
"""
import importlib.util
import json
import os
import sys
import traceback
import unittest

TIMEOUT_S = 120


def _kind(err, tree: str, test: str) -> str:
    """assert: the test said no. repo: the innermost frame of the tree is not the test. broken: the test's own failure."""
    if issubclass(err[0], AssertionError):
        return "assert"
    inner = None
    for frame, _ in traceback.walk_tb(err[2]):
        f = os.path.realpath(frame.f_code.co_filename)
        if f.startswith(tree + os.sep):
            inner = f
    return "repo" if inner and inner != test else "broken"


def run(tree: str, test_path: str) -> dict:
    tree = os.path.realpath(tree)
    test, bad = os.path.join(tree, test_path), []

    class Result(unittest.TestResult):
        def addError(self, t, err):
            bad.append(_kind(err, tree, test))

        addFailure = addError

        def addSubTest(self, t, subtest, err):
            if err:
                bad.append(_kind(err, tree, test))

        def addExpectedFailure(self, t, err):
            self.skipped.append((t, ""))

        def addUnexpectedSuccess(self, t):
            bad.append("broken")

    result = Result()
    try:
        sys.path.insert(0, tree)
        spec = importlib.util.spec_from_file_location("fix_test", test)
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        unittest.defaultTestLoader.loadTestsFromModule(module).run(result)
    except BaseException:  # an import error, SystemExit or KeyboardInterrupt still has to end in the JSON line
        bad.append(_kind(sys.exc_info(), tree, test))
    return {"ran": result.testsRun, "skipped": len(result.skipped), "bad": bad}


def main(tree: str, test_path: str) -> None:
    out, null = os.dup(1), os.open(os.devnull, os.O_WRONLY)
    os.dup2(null, 1)  # the host keeps only the first bytes of the output: a chatty test must not push the result out
    os.dup2(null, 2)
    r = run(tree, test_path)
    os.write(out, (json.dumps(r) + "\n").encode())
    os._exit(0)  # nothing the test left behind (threads, atexit) runs after the result


async def prove(be, code: str, base_sha: str, test_path: str, *, timeout: float = TIMEOUT_S) -> str | None:
    """The staged test passes on the staged index and fails on `base_sha`. None, or a proof_* token.
    Raises git.GitError and whatever the sandbox backend raises."""
    from core.code import fix_checks as FC, git as G, workspace as W
    from core.jobs.kinds.artifact_build import _sh, py_reads, runtime_reads
    from core.sandbox import SandboxSpec

    p = W.paths(code)
    script = os.path.realpath(__file__)
    async with G.export_trees(code, base_sha, test_path) as (new, old):
        reads = tuple(dict.fromkeys(runtime_reads(sys.executable) + py_reads(sys.executable) + (script, new, old)))
        def fresh():  # one run cannot leave a mark, or files on the disk, for the next
            for d, name in ((p.home, "home"), (p.tmp, "tmp")):
                W._rm_child(d, p.ws, name)
                os.mkdir(d, 0o700)

        for tree, judge in ((new, FC.judge_new), (old, FC.judge_old)):
            fresh()
            spec = SandboxSpec(label="code-task", read=reads, write=(p.home, p.tmp), hosts=(), cpu_s=int(timeout) + 10)
            env = {"PATH": "/usr/bin:/bin", "HOME": p.home, "TMPDIR": p.tmp, "LANG": "C.UTF-8"}
            try:
                r = await _sh(be, spec, sys.executable, ["-I", "-B", script, tree, test_path], env, cwd=p.tmp, timeout=timeout, watch=p.ws)
            finally:
                fresh()
            if r.oversize:
                return "proof_broken"
            if r.timed_out:
                return "proof_timeout"
            if token := judge(FC.proof_result(r.out) if r.rc == 0 else None):
                return token
    return None


if __name__ == "__main__":
    main(*sys.argv[1:3])
