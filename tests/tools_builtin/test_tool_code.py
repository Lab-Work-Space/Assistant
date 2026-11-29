"""TASK-061 wave 4: analysis_code (workspace via real child, GitHub via a fake gateway)."""
import json
from pathlib import Path
import os
import subprocess
import sys
from types import SimpleNamespace as NS

import pytest

from core.code import workspace
from core.interfaces import ToolResult
from core.tools_builtin.service import ToolErr
from tests.tools_builtin.test_tb_framework import DEV, P, mk, tctx

CHILD = "tools/analysis/code/child.py"


class DB:
    def __init__(self, status="open"):
        self.status, self.rows = status, []

    async def fetchrow(self, sql, *a):
        return {"status": self.status} if self.status else None

    async def execute(self, sql, *a):
        self.rows.append(a)


class MCP:
    def __init__(self, r=None):
        self.calls, self.r = [], r or ToolResult(ok=True, content="remote text")

    async def handle(self, ctx, svc, tool, args):
        self.calls.append((svc, tool, args))
        return self.r


@pytest.fixture
def setup(tmp_path):
    svc, ctx = mk(tmp_path, db=DB())
    ctx.mcp = None
    workspace.root(tmp_path / "data")
    wt = workspace.paths("CT-DEV-0001").wt
    os.makedirs(wt + "/sub")
    os.makedirs(wt + "/.git")
    Path(wt + "/a.py").write_text("x = 1\nHello World\nz\n")
    Path(wt + "/sub/b.txt").write_text("hello again\n")
    Path(wt + "/bin.dat").write_bytes(b"\0\0hello")
    Path(wt + "/.git/cfg").write_text("hello")
    os.symlink("/etc", wt + "/lnk")
    return svc, ctx, wt


def env(svc, ctx, agent=None):
    return NS(tctx=tctx(agent or P("dev1", DEV)), app=ctx, svc=svc)


def call(svc, ctx, **a):
    h = svc._specs["analysis_code"].handler
    return h(tctx(P("dev1", DEV)), a)


def child(kind, inp, wt, **x):
    r = subprocess.run([sys.executable, "-I", "-S", "-B", CHILD], input=json.dumps({"kind": kind, "input": inp, "extra": {"root": wt, **x}}) + "\n",
                       capture_output=True, text=True)
    return json.loads(r.stdout.strip().splitlines()[-1])


def test_child_actions(setup):
    _, _, wt = setup
    t = child("tree", "", wt)["text"]
    assert "f 20 a.py" in t and "sub/b.txt" in t and ".git" not in t
    r = child("read", "a.py", wt, start_line=2)["text"]
    assert r == "2: Hello World\n3: z"
    assert child("read", "bin.dat", wt) == {"ok": False, "error": "binary_file"}
    s = child("search", "", wt, query="HELLO")["text"].splitlines()
    assert sorted(s) == ["a.py:2: Hello World", "sub/b.txt:1: hello again"]  # binary and .git skipped


@pytest.mark.parametrize("inp", ["lnk", "lnk/hosts", "../x", "nope"])
def test_child_refuses_symlink_and_traversal(setup, inp):
    assert child("read", inp, setup[2])["ok"] is False


@pytest.mark.parametrize("p", ["/etc/passwd", "../x", "a/../b", "a\\b", ""])
async def test_path_traversal_refused_host_side(setup, p):
    svc, ctx, _ = setup
    r = await svc._specs["analysis_code"].handler(tctx(P("dev1", DEV)), {"action": "read", "workspace": "CT-DEV-0001", "path": p})
    assert r.error == "bad_path"


async def test_workspace_mode_in_sandbox(setup, sbx):
    svc, ctx, wt = setup
    r = await call(svc, ctx, action="search", workspace="CT-DEV-0001", query="hello")
    assert r.ok and 'source="code_file"' in r.content and "a.py:2: Hello World" in r.content
    assert (await call(svc, ctx, action="read", workspace="CT-DEV-0001", path="lnk")).ok is False
    ctx.db.status = "running"
    assert (await call(svc, ctx, action="tree", workspace="CT-DEV-0001")).error == "workspace_busy"
    assert not os.path.exists(wt + "/tools_written")  # tree untouched


async def test_source_rules(setup):
    svc, ctx, _ = setup
    assert (await call(svc, ctx, action="tree")).error == "invalid_source"
    assert (await call(svc, ctx, action="tree", workspace="CT-DEV-0001", repo="o/r")).error == "invalid_source"
    assert (await call(svc, ctx, action="read", workspace="CT-DEV-0001")).error == "invalid_arguments"


async def test_github_modes(setup):
    svc, ctx, _ = setup
    assert (await call(svc, ctx, action="tree", repo="o/r")).error == "not_configured"
    ctx.mcp = m = MCP()
    r = await call(svc, ctx, action="read", repo="o/r", path="src/a.py", ref="main")
    assert r.ok and "remote text" in r.content and m.calls[-1] == ("github", "get_file_contents", {"owner": "o", "repo": "r", "path": "src/a.py", "ref": "main"})
    r = await call(svc, ctx, action="search", repo="o/r", query="foo bar")
    assert m.calls[-1] == ("github", "search_code", {"query": "foo bar repo:o/r"})


@pytest.mark.parametrize("q", ["org:evil", 'a"b', "a'b", "a`b", "x user:y"])
async def test_github_query_refusal_before_mcp(setup, q):
    svc, ctx, _ = setup
    ctx.mcp = m = MCP()
    assert (await call(svc, ctx, action="search", repo="o/r", query=q)).error == "invalid_arguments" and not m.calls


async def test_github_refusal_passes_through_and_never_call_for(setup):
    svc, ctx, _ = setup
    ctx.mcp = MCP(ToolResult(ok=False, error="mcp_refused:not_allowed"))
    assert (await call(svc, ctx, action="tree", repo="o/r")).error == "mcp_refused:not_allowed"
    assert not hasattr(ctx.mcp, "call_for")
