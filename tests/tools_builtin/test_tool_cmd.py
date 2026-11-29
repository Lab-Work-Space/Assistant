"""TASK-061 wave 4: cmd (real macOS sandbox for the run paths)."""
import hashlib
from pathlib import Path
import os

import pytest

from core.artifacts.checks import reuse_set
from core.code import workspace
from core.tools_builtin import run as trun
from tests.tools_builtin.test_tb_framework import DEV, P, mk, tctx
from tests.tools_builtin.test_tool_code import DB
import importlib.util
import pathlib

_sp = importlib.util.spec_from_file_location("cmd_tool", pathlib.Path(__file__).parents[2] / "tools/CMD/tool.py")
cmd = importlib.util.module_from_spec(_sp)
_sp.loader.exec_module(cmd)
SECRET = "sk-test-SECRET-value-123456"


@pytest.fixture
def S(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", SECRET)
    monkeypatch.setenv("DISCORD_BOT_TOKEN_X", "tok-xyz-987654")
    svc, ctx = mk(tmp_path, db=DB())
    workspace.root(tmp_path / "data")
    wt = workspace.paths("CT-DEV-0001").wt
    os.makedirs(wt)
    Path(wt + "/f.txt").write_text("tree-content")
    return svc, ctx, wt


def call(S, **a):
    svc, ctx, _ = S
    return svc._specs["cmd"].handler(tctx(P("dev1", DEV)), a)


def test_env_has_exact_keys_and_no_secret(S):
    with trun.rundir(work=True) as rd:
        e = cmd.build_env(rd, "/x/CT.wt")
    assert set(e) == {"PATH", "HOME", "TMPDIR", "LANG", "PIP_DISABLE_PIP_VERSION_CHECK", "npm_config_cache", "SSL_CERT_FILE", "CODE_TREE"}
    assert not set(e.values()) & reuse_set(os.environ)
    assert e["HOME"].startswith(rd.root) and e["TMPDIR"].startswith(rd.root)


async def test_happy_path_env_clean_and_audit_hash_only(S, sbx):
    svc, ctx, _ = S
    line = "echo out-$((1+2)); echo err >&2; env; pwd"
    r = await call(S, command=line, timeout_s=20)
    assert r.ok and "exit_code: 0" in r.content and "out-3" in r.content and "err" in r.content and 'source="cmd_output"' in r.content
    assert SECRET not in r.content and "tok-xyz-987654" not in r.content and "ANTHROPIC" not in r.content
    (row,) = [x for x in ctx.db.rows if x[1] == "call"]
    assert row[3] == f"sha256:{hashlib.sha256(line.encode()).hexdigest()[:16]} len:{len(line)}" and "echo" not in str(row)


async def test_code_tree_readonly(S, sbx):
    _, _, wt = S
    r = await call(S, command='cat "$CODE_TREE/f.txt"; echo x > "$CODE_TREE/new" || echo write-denied; ls "$CODE_TREE"', code="CT-DEV-0001", timeout_s=20)
    assert "tree-content" in r.content and "write-denied" in r.content and not os.path.exists(wt + "/new")
    S[1].db.status = "running"
    assert (await call(S, command="true", code="CT-DEV-0001")).error == "workspace_busy"


async def test_timeout(S, sbx):
    r = await call(S, command="echo partial; sleep 60", timeout_s=5)
    assert r.error == "cmd_timeout" and not r.ok and "partial" in r.content


async def test_output_cap(S, sbx):
    r = await call(S, command="head -c 200000 /dev/zero | tr '\\0' 'A'; echo >&2 E", timeout_s=20)
    assert r.ok and r.content.count("A") <= 6000 and "E" in r.content


async def test_egress_refused_to_non_pypi(S, sbx):
    r = await call(S, command="/usr/bin/curl -sS -m 8 https://example.com/ -o /dev/null; echo rc=$?", timeout_s=20)
    assert "rc=0" not in r.content


async def test_refusals(S, sbx):
    svc, ctx, _ = S
    assert (await call(S, command="a\nb")).error == "invalid_command"
    t = tctx(P("dev1", DEV), tainted=True)
    assert (await svc._specs["cmd"].handler(t, {"command": "true"})).error == "tainted_run"
    assert [x[1] for x in ctx.db.rows].count("refuse") == 2
    svc.ctx.approver_policy.ok = False
    assert (await call(S, command="true")).error == "not_approver"
