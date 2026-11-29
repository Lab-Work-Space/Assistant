"""TASK-060-14: job kind code_task against a real git workspace (file:// seam); fake worker and backend. No network, no token."""
import asyncio
from pathlib import Path
import json
import os
import subprocess
from dataclasses import dataclass
from types import SimpleNamespace

import pytest

from core.code import checks as K, git as G, workspace as W
from core.jobs.kinds import SECRETS, JobError, code_task as CT

CODE, BRANCH = "CT-DEV-0001", "ai/ct-dev-0001-fix-bug"
KEY = "sk-ant-api03-WORKERKEYVALUE0123456789"


@dataclass
class FP:
    data_dir: str


def sh(*a, cwd=None):
    return subprocess.run(["git", *a], cwd=cwd, env={**G.ENV, "PATH": os.environ["PATH"]}, check=True, capture_output=True, text=True).stdout


@pytest.fixture
def ws(tmp_path, monkeypatch):
    bare, seed = str(tmp_path / "remote.git"), str(tmp_path / "seed")
    sh("init", "--bare", "-b", "main", bare)
    sh("init", "-b", "main", seed)
    for f, t in {"a.txt": "one\n", ".github/workflows/ci.yml": "on: push\n", "AGENTS.md": "run make test\n", "package.json": "{}\n"}.items():
        os.makedirs(os.path.dirname(f"{seed}/{f}"), exist_ok=True)
        Path(f"{seed}/{f}").write_text(t)
    sh("add", ".", cwd=seed)
    sh("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init", cwd=seed)
    sh("push", bare, "main", cwd=seed)
    monkeypatch.setattr(G, "_PROTO", ["-c", "protocol.allow=never", "-c", "protocol.file.allow=always"])
    monkeypatch.setattr(G, "url", lambda o, r: "file://" + bare)
    W.root(tmp_path / "data")
    asyncio.run(G.clone(CODE, "o", "r", "main", "ghp_CANARYQZ9x0123456789"))
    asyncio.run(G.switch_new(CODE, BRANCH))
    W.unpark(CODE)  # host git parks the tree at <CODE>.wt; the bot hands src to the job
    return W.paths(CODE)


def payload(tmp_path, **kw):
    return {"code": CODE, "dept": "DEV", "requested_by": "tek", "persona_name": "Tek", "commit_email": "bot@users.noreply.github.com",
            "model": "claude-x", "cap_cents": 300, "timeout_s": 2400, "max_turns": 80, "ws_max_mb": 500, "root": str(tmp_path / "data" / "workspaces"),
            "worker_venv": "/v", "sandbox_paths": {}, "goal": "Fix the bug please", "repo": "r", "owner": "o", "base": "main", "branch": BRANCH,
            "followup": False, "review": None, **kw}


def go(tmp_path, worker, env=None, **kw):
    be = SimpleNamespace(paths=FP(str(tmp_path / "data")))
    seen = []
    return asyncio.run(CT.acode(payload(tmp_path, **kw), seen.append, worker=worker, env=env or {}, backend=be)), seen


def put(rel, data="x\n"):
    def w(x):
        os.makedirs(os.path.dirname(x.src + "/" + rel), exist_ok=True)
        Path(x.src + "/" + rel).write_text(data)
        return {"ok": True}
    return w


def test_committed_result_shape_and_progress(ws, tmp_path):
    def worker(x):
        assert not os.path.exists(x.src + "/.ai") and not os.path.exists(ws.usage)  # stale state removed before the worker
        os.makedirs(x.src + "/.ai")
        Path(x.src + "/.ai/summary.md").write_text("title: Fix the bug\ntest_command: make test\ntest_result: passed\n\n- fixed\n")
        Path(x.src + "/.ai/test-output.txt").write_text("ok\n")
        Path(x.src + "/a.txt").write_text("two\n")
        return {"ok": True}
    os.makedirs(ws.src + "/.ai")
    Path(ws.src + "/.ai/old").write_text("stale")
    Path(ws.usage).write_text("{}")
    r, seen = go(tmp_path, worker)
    assert seen == ["preparing", "working", "checking", "committing", "done"]
    assert r["status"] == "committed" and r["error"] is None and len(r["head_sha"]) == 40 and r["files"] == 1
    assert r["summary"]["title"] == "Fix the bug" and r["summary"]["test_result"] == "passed" and r["test_tail"] == "ok" and r["flags"] == []
    assert r["usage"] == CT.ZERO
    assert sh("--git-dir=" + ws.git, "ls-tree", "-r", "--name-only", "HEAD").count(".ai") == 0
    log = sh("--git-dir=" + ws.git, "log", "-1", "--format=%an <%ae>|%cn|%B")
    assert log.startswith("Tek (AI) <bot@users.noreply.github.com>|Tek (AI)|Fix the bug") and f"Code-Task: {CODE}" in log


def test_title_falls_back_to_goal_and_flags(ws, tmp_path):
    def worker(x):
        Path(x.src + "/AGENTS.md").write_text("changed\n")
        Path(x.src + "/package.json").write_text('{"a":1}\n')
        Path(x.src + "/.npmrc").write_text("registry=x\n")
        return {"ok": True}
    r, _ = go(tmp_path, worker, goal="Fix the bug please\nsecond line")
    assert r["status"] == "committed" and r["summary"]["title"] == "Fix the bug please" and r["summary"]["test_result"] == "unknown"
    assert r["flags"] == ["conventions_changed", "dep_config_changed", "deps_changed"]


def _del_ci(x):
    os.remove(x.src + "/.github/workflows/ci.yml")
    return {"ok": True}


def _nested(x):
    sh("init", "-q", x.src + "/sub")  # an embedded repo: status lists `sub/`, walk_git finds the .git
    Path(x.src + "/sub/f").write_text("x")
    return {"ok": True}


def _hard(x):
    Path(x.src + "/h1").write_text("x")
    os.link(x.src + "/h1", x.src + "/h2")
    return {"ok": True}


def _many(x):
    os.makedirs(x.src + "/m")
    for i in range(301):
        Path(f"{x.src}/m/{i}").write_text("x")
    return {"ok": True}


@pytest.mark.parametrize("worker,token", [
    (_del_ci, "ci_change_refused"), (put("deep/action.yml"), "ci_change_refused"), (put("CODEOWNERS"), "ci_change_refused"),
    (_nested, "nested_git"), (put(".gitmodules"), "gitlink"), (_hard, "special_file"), (_many, "too_many_files"),
    (put("big.bin", "x" * ((1 << 20) + 1)), "too_large_file"),
    (lambda x: os.symlink("/etc/passwd", x.src + "/l") or {"ok": True}, "symlink_escape"),
    (lambda x: os.symlink("../../up", x.src + "/l") or {"ok": True}, "symlink_escape"),
    (lambda x: {"ok": True}, "no_changes"), (put(".ai/only.txt"), "no_changes"),
    (put("k.txt", f"key={KEY}\n"), "secret_found"), (put("k.bin", "\0" + KEY), "secret_found")])
def test_checks_failed_tokens(ws, tmp_path, worker, token):
    head = sh("--git-dir=" + ws.git, "rev-parse", "HEAD")
    r, _ = go(tmp_path, worker, env={"ARTIFACT_WORKER_ANTHROPIC_KEY": KEY})
    assert r["error"] == token and r["status"] == ("no_changes" if token == "no_changes" else "checks_failed") and r["head_sha"] is None
    assert sh("--git-dir=" + ws.git, "rev-parse", "HEAD") == head  # nothing committed


def test_symlink_swapped_after_lstat_is_caught_on_the_index(ws, tmp_path, monkeypatch):
    real = K.prefilter

    def swap(paths, lstat, readlink):
        real(paths, lstat, readlink)
        os.remove(ws.wt + "/f.txt")
        os.symlink("/etc/passwd", ws.wt + "/f.txt")  # a setsid survivor wins the race between lstat and add (G060-05)
    monkeypatch.setattr(K, "prefilter", swap)
    r, _ = go(tmp_path, put("f.txt"))
    assert r["error"] == "symlink_escape"


def test_worker_failures_never_raise(ws, tmp_path):
    for w, tok in ((lambda x: {"ok": False, "error": "budget_cap"}, "budget_cap"), (lambda x: {"ok": False}, "worker_failed"),
                   (lambda x: 1 / 0, "worker_failed")):
        r, _ = go(tmp_path, w)
        assert (r["status"], r["error"]) == ("failed", tok)


def test_payload_and_preflight_refusals(ws, tmp_path, monkeypatch):
    for kw in ({"branch": "main"}, {"code": "CT-X"}, {"root": "/tmp/elsewhere"}, {"cap_cents": 0}, {"commit_email": ""}, {"code": "CT-DEV-0002"}):
        with pytest.raises(JobError) as e:
            go(tmp_path, put("a"), **kw)
        assert e.value.code == "payload_invalid"
    be = SimpleNamespace(paths=FP(str(tmp_path / "data")))
    monkeypatch.setenv("ARTIFACT_WORKER_ANTHROPIC_KEY", KEY)  # the process env is never a key source
    with pytest.raises(JobError) as e:
        asyncio.run(CT.acode(payload(tmp_path), lambda m: None, env={}, backend=be))
    assert e.value.code == "worker_not_configured"


def test_real_worker_request_spec_and_env(ws, tmp_path, monkeypatch):
    seen = {}

    async def fake_sh(be, spec, cmd, args, env, **kw):
        seen.update(spec=spec, cmd=cmd, args=args, env=env, kw=kw)
        Path(ws.src + "/z.txt").write_text("z")
        return SimpleNamespace(rc=0, out=b'{"type":"result","ok":true}\n', err=b"", timed_out=False, oversize=False, meter=None)
    monkeypatch.setattr(CT, "_sh", fake_sh)
    monkeypatch.setattr(CT, "verify_pin", lambda venv, pin_file=None: "/cli/claude")
    monkeypatch.setattr(CT, "runtime_reads", lambda p: ("/rt",))
    monkeypatch.setattr(CT, "_node", lambda: None)
    monkeypatch.setitem(SECRETS, "ARTIFACT_WORKER_ANTHROPIC_KEY", KEY)
    monkeypatch.setenv("MCP_GITHUB_TOKEN", "ghp_MUSTNOTREACHTHEJOB0123456789")
    be = SimpleNamespace(paths=FP(str(tmp_path / "data")))
    r = asyncio.run(CT.acode(payload(tmp_path, review="please rename x", followup=True), lambda m: None, backend=be))
    assert r["status"] == "committed"
    sp, kw, env = seen["spec"], seen["kw"], seen["env"]
    assert sp.label == "code-task" and sp.write == (ws.src, ws.home, ws.tmp) and sp.api.key == KEY
    assert sp.api.usage_path == ws.usage and sp.api.cap_micro_usd == 3_000_000 and sp.nofile == 1024 and sp.fsize_mb == 256
    assert set(sp.hosts) == {"pypi.org", "files.pythonhosted.org", "registry.npmjs.org"}
    assert kw["cwd"] == ws.src and kw["watch"] == ws.ws and kw["limit"] == 500 << 20 and kw["timeout"] == 2100
    assert env["SETUPTOOLS_SCM_PRETEND_VERSION"] == "0.0.0" and env["HOME"] == ws.ws + "/home"
    assert not any("MCP_" in k or "GITHUB" in k for k in env) and "ghp_" not in json.dumps(env) and KEY not in json.dumps(env)
    req = json.loads(kw["stdin"])
    assert req["cwd"] == ws.src and req["cli_path"] == "/cli/claude" and req["max_budget_usd"] == 3.0 and req["max_turns"] == 80
    assert "Do not run git" in req["system"] and KEY not in json.dumps(req) and "ghp_" not in json.dumps(req)
    p = req["prompt"]
    assert "run make test" in p and "please rename x" in p and '"followup": true' in p and "repo_conventions" in p and "pr_review" in p
