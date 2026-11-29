"""analysis_code / pdf / docs workspace mode under the REAL sandbox through the real handler."""
import os

import pytest

from core.code import workspace
from core.interfaces import ToolResult
from tests.acceptance_tools.harness import Run, mk, text
from tests.tools_builtin.test_tb_framework import DEV, OTHER_DEPT, P
from tests.tools_builtin.test_tool_code import DB, MCP

pytestmark = pytest.mark.asyncio
SECRET = "OUTSIDE-SECRET-CANARY"


@pytest.fixture
def ws(tmp_path, sbx):
    db = DB()
    b, ctx = mk(tmp_path, db=db)
    ctx.mcp = None
    workspace.root(tmp_path / "data")
    wt = workspace.paths("CT-DEV-0001").wt
    os.makedirs(wt + "/sub/deep")
    os.makedirs(wt + "/.git")
    os.makedirs(wt + "/node_modules/x")
    open(wt + "/a.py", "w").write("x = 1\nHello World\nz\n")
    open(wt + "/sub/b.txt", "w").write("hello again\n")
    open(wt + "/bin.dat", "wb").write(b"\0\0hello")
    open(wt + "/.git/cfg", "w").write("hello-git")
    open(wt + "/node_modules/x/i.js", "w").write("hello-nm")
    out = tmp_path / "outside"
    out.mkdir()
    (out / "secret.txt").write_text(SECRET)
    os.symlink(str(out), wt + "/lnk_dir")
    os.symlink(str(out / "secret.txt"), wt + "/lnk_file")
    os.symlink("../../outside/secret.txt", wt + "/sub/rel_lnk")
    os.link(str(out / "secret.txt"), wt + "/hard")  # hard link to an outside file: indistinguishable path, same inode
    open(wt + "/big.txt", "w").write("line\n" * 400000)  # 2 MB
    run = Run(b, ctx, P("tek", DEV))
    return run, db, wt, ctx, tmp_path


async def test_tree_read_search(ws):
    run, db, wt, ctx, tmp = ws
    r = await run("analysis_code", {"workspace": "CT-DEV-0001", "action": "tree"})
    print(text(r))
    assert r.ok and "a.py" in r.content and "sub/b.txt" in r.content and ".git/" not in r.content and "node_modules" not in r.content
    assert SECRET not in r.content
    assert run.t.tainted is True
    r = await run("analysis_code", {"workspace": "CT-DEV-0001", "action": "read", "path": "a.py"})
    assert r.ok and "2: Hello World" in r.content
    r = await run("analysis_code", {"workspace": "CT-DEV-0001", "action": "read", "path": "a.py", "start_line": 3})
    assert "3: z" in r.content and "Hello" not in r.content
    r = await run("analysis_code", {"workspace": "CT-DEV-0001", "action": "search", "query": "HELLO"})
    assert r.ok and "a.py:2" in r.content and "sub/b.txt:1" in r.content and "hello-git" not in r.content and "hello-nm" not in r.content
    assert SECRET not in r.content
    r = await run("analysis_code", {"workspace": "CT-DEV-0001", "action": "read", "path": "bin.dat"})
    assert r.error == "binary_file"
    r = await run("analysis_code", {"workspace": "CT-DEV-0001", "action": "read", "path": "big.txt"})
    assert r.error == "too_large"
    r = await run("analysis_code", {"workspace": "CT-DEV-0001", "action": "read", "path": "nope.txt"})
    assert r.error == "file_not_found"


@pytest.mark.parametrize("path", ["../outside/secret.txt", "/etc/passwd", "a/../../x", "a\\b", "sub//b.txt", "", "./a.py", "a\x00b",
                                  "lnk_file", "lnk_dir/secret.txt", "sub/rel_lnk", "lnk_dir", "sub/../a.py", ".//a.py"])
async def test_path_traversal_and_symlinks(ws, path):
    run, db, wt, ctx, tmp = ws
    r = await run("analysis_code", {"workspace": "CT-DEV-0001", "action": "read", "path": path or "x"} if path else {"workspace": "CT-DEV-0001", "action": "read", "path": "a"[:0] or "x"})
    if path:
        assert not r.ok, (path, text(r))
    assert SECRET not in text(r), path


async def test_hardlink_to_outside_file_is_readable_known_limit(ws):
    """A hard link inside the tree to an outside file is a regular file under the root: the sandbox grants read of <CODE>.wt only.
    Only a tree writer (the code worker, sandboxed, no read access to outside) could create it, so we record the behaviour."""
    run, db, wt, ctx, tmp = ws
    r = await run("analysis_code", {"workspace": "CT-DEV-0001", "action": "read", "path": "hard"})
    print("hardlink read ->", r.ok, r.error)


async def test_symlinked_path_prefix_via_search_and_tree_do_not_follow(ws):
    run, db, wt, ctx, tmp = ws
    r = await run("analysis_code", {"workspace": "CT-DEV-0001", "action": "tree", "path": "sub"})
    assert r.ok and "rel_lnk" in r.content and SECRET not in r.content
    r = await run("analysis_code", {"workspace": "CT-DEV-0001", "action": "tree", "path": "lnk_dir"})
    assert not r.ok
    r = await run("analysis_code", {"workspace": "CT-DEV-0001", "action": "search", "query": SECRET[:10]})
    assert r.ok and "lnk_" not in r.content and "rel_lnk" not in r.content and "outside/" not in r.content  # only the hard link (test fixture) matches


async def test_busy_missing_and_role(ws):
    run, db, wt, ctx, tmp = ws
    db.status = "running"
    assert (await run("analysis_code", {"workspace": "CT-DEV-0001", "action": "tree"})).error == "workspace_busy"
    db.status = None
    assert (await run("analysis_code", {"workspace": "CT-DEV-0001", "action": "tree"})).error == "workspace_not_found"
    db.status = "failed"
    assert (await run("analysis_code", {"workspace": "CT-DEV-0001", "action": "tree"})).ok
    db.status = "open"
    assert (await run("analysis_code", {"workspace": "CT-DEV-0009", "action": "tree"})).error == "workspace_not_found"  # no dir
    # HR persona: not offered and refused at call time (even with the registry forced to offer it)
    hr = Run(run.b, ctx, P("hr1", OTHER_DEPT))
    assert (await hr("analysis_code", {"workspace": "CT-DEV-0001", "action": "tree"})).error == "not_allowed"
    # both sources / neither
    assert (await run("analysis_code", {"workspace": "CT-DEV-0001", "repo": "a/b", "action": "tree"})).error == "invalid_source"
    assert (await run("analysis_code", {"action": "tree"})).error == "invalid_source"
    # a parked tree that is itself a symlink to elsewhere is refused (lstat)
    os.makedirs(str(tmp / "evil"))
    open(str(tmp / "evil" / "f"), "w").write(SECRET)
    os.symlink(str(tmp / "evil"), workspace.paths("CT-DEV-0002").wt)
    assert (await run("analysis_code", {"workspace": "CT-DEV-0002", "action": "tree"})).error == "workspace_not_found"


def _many(wt):
    os.makedirs(wt + "/many")
    for i in range(2300):
        open(f"{wt}/many/f{i:04d}.txt", "w").write("needle\n")


@pytest.mark.xfail(strict=True, reason="DEFECT-3: tree/search output cut at max_chars mid-line with no truncation marker")
async def test_tree_cut_has_marker(ws):
    run, db, wt, ctx, tmp = ws
    _many(wt)
    r = await run("analysis_code", {"workspace": "CT-DEV-0001", "action": "tree", "path": "many"})
    assert "[truncated" in r.content


async def test_tree_entry_cap_and_search_caps(ws):
    run, db, wt, ctx, tmp = ws
    _many(wt)
    r = await run("analysis_code", {"workspace": "CT-DEV-0001", "action": "tree", "path": "many"})
    assert r.ok and len(r.content) < 120000 and r.content.count("\nf ") <= 2000
    r = await run("analysis_code", {"workspace": "CT-DEV-0001", "action": "search", "query": "needle"})
    assert r.ok and r.content.count("needle") <= 201


async def test_github_mode_query_guards(ws):
    run, db, wt, ctx, tmp = ws
    ctx.mcp = MCP()
    for q in ("org:evil secret", 'a"b', "a'b", "x`y", "repo:foo/bar"):
        assert (await run("analysis_code", {"repo": "acme/web", "action": "search", "query": q})).error == "invalid_arguments", q
    assert ctx.mcp.calls == []
    r = await run("analysis_code", {"repo": "acme/web", "action": "search", "query": "needle"})
    assert r.ok and ctx.mcp.calls == [("github", "search_code", {"query": "needle repo:acme/web"})]
    ctx.mcp = MCP(ToolResult(ok=False, error="mcp_refused:role"))
    assert (await run("analysis_code", {"repo": "acme/web", "action": "read", "path": "a"})).error == "mcp_refused:role"
    assert (await run("analysis_code", {"repo": "acme/..%2f", "action": "read", "path": "a"})).error  # schema or id check


async def test_pdf_docs_workspace_mode_real_sandbox(ws):
    run, db, wt, ctx, tmp = ws
    from tests.acceptance_tools.test_e2e_hostile import DOCX, pdf, zipb
    open(wt + "/d.docx", "wb").write(zipb({"word/document.xml": DOCX}))
    open(wt + "/p.pdf", "wb").write(pdf(2))
    r = await run("analysis_docs", {"workspace": "CT-DEV-0001", "path": "d.docx"})
    assert r.ok and "Hello docx" in r.content, text(r)
    r = await run("analysis_pdf", {"workspace": "CT-DEV-0001", "path": "p.pdf"})
    assert r.ok and "Hello PDF page 2" in r.content, text(r)
    for tool in ("analysis_pdf", "analysis_docs"):
        for path in ("lnk_file", "../outside/secret.txt", "sub/rel_lnk", "lnk_dir/secret.txt"):
            r = await run(tool, {"workspace": "CT-DEV-0001", "path": path})
            assert not r.ok and SECRET not in text(r), (tool, path, text(r))
    # pdf tool on a workspace needs analysis_code access: HR persona refused
    hr = Run(run.b, ctx, P("hr1", OTHER_DEPT))
    assert (await hr("analysis_pdf", {"workspace": "CT-DEV-0001", "path": "p.pdf"})).error == "workspace_not_allowed"
    # cmd with code: tree readable at $CODE_TREE and not writable (fresh run: the reads above tainted `run`)
    assert (await run("cmd", {"command": "ls"})).error == "tainted_run"
    run = Run(run.b, ctx, P("tek", DEV))
    r = await run("cmd", {"command": "cat $CODE_TREE/a.py | head -2; echo x > $CODE_TREE/w 2>&1; echo rc=$?; ls $CODE_TREE | head -3", "code": "CT-DEV-0001"})
    print(text(r))
    assert "x = 1" in r.content and "rc=1" in r.content and not os.path.exists(wt + "/w")
    r = await run("cmd", {"command": "cat $CODE_TREE/lnk_file 2>&1; echo rc=$?; ln " + str(tmp / "outside" / "secret.txt") + " ./hl 2>&1; echo ln_rc=$?; cat ./hl 2>&1", "code": "CT-DEV-0001"})
    print("P-TL6 / symlink:", text(r))
    assert SECRET not in text(r), text(r)
    db.status = "running"
    assert (await run("cmd", {"command": "ls", "code": "CT-DEV-0001"})).error == "workspace_busy"
