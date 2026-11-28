"""TASK-050 integration: request -> artifact_build (fake worker, real macOS sandbox) -> on_build_done card -> human approve with the
matching rev -> enable -> use, once per artifact type, then tamper / /move. Nothing here is mocked between the parts."""
import asyncio
import dataclasses
import os
import sys
from pathlib import Path

import pytest

from core.artifacts.toolhost import CompositeHost
from core.interfaces import Actor
from core.jobs.kinds import artifact_build as B
from core.mcp.host import McpHost
from core.sandbox.macos import MacosBackend, SandboxPaths
from tests.artifacts.envhelp import PS, make_env, tctx
from tests.artifacts.test_build import plugin_tree, skill_tree, tool_tree

pytestmark = [pytest.mark.sandbox, pytest.mark.skipif(sys.platform != "darwin", reason="real sandbox needs macOS")]

TOOL_MAIN = '''import json, sys
a = json.loads(sys.stdin.readline())["args"]
try:
    out = "READ:" + open(a["path"]).read()
except OSError:
    out = "DENIED"
print(json.dumps({"ok": True, "content": out}))
'''
TOOL_TOML = ('name = "demo"\ndescription = "reads a path"\nlanguage = "python"\nclass = "read"\n%s'
             '[input_schema]\ntype = "object"\nadditionalProperties = false\n[input_schema.properties.path]\ntype = "string"\n')
MCP_SERVER = '''import json, sys
for line in sys.stdin:
    m = json.loads(line)
    k = m.get("method")
    if k == "initialize":
        r = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}}, "serverInfo": {"name": "demo", "version": "1"}}
    elif k == "tools/list":
        r = {"tools": [{"name": "echo", "description": "Echo", "inputSchema": {"type": "object", "additionalProperties": False, "properties": {}}}]}
    elif k == "tools/call":
        r = {"content": [{"type": "text", "text": "pong"}]}
    elif k == "ping":
        r = {}
    else:
        continue
    print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": r}), flush=True)
'''
TEST = "import unittest\nclass T(unittest.TestCase):\n    def test_ok(self):\n        self.assertEqual(1 + 1, 2)\n"


def mcp_tree(out):
    d = out / "demo"
    (d / "tests").mkdir(parents=True)
    (d / "server.toml").write_text('name = "demo"\ndescription = "Echo server"\nlanguage = "python"\nentry = "server.py"\n')
    (d / "policy.toml").write_text('[tools.echo]\nclass = "read"\n')
    (d / "server.py").write_text(MCP_SERVER)
    (d / "requirements.lock").write_text("")
    (d / "tests" / "test_s.py").write_text(TEST)


@pytest.fixture
async def E(tmp_path, db):
    rp = os.path.realpath
    home, proj = tmp_path / "home", tmp_path / "proj"  # a fake home: never touch the real ~/.ssh
    for d in (home / ".ssh", proj, tmp_path / "knowledge", tmp_path / "logs"):
        d.mkdir(parents=True, exist_ok=True)
    (home / ".ssh" / "id_sentinel").write_text("SSH-SENTINEL")
    (proj / ".env.local").write_text("ENV-SENTINEL")
    be = MacosBackend(SandboxPaths(home=rp(home), project_root=rp(proj), data_dir=rp(tmp_path / "data"),
                                   db_path=rp(tmp_path / "data" / "emp.db"), knowledge_dir=rp(tmp_path / "knowledge"),
                                   log_dir=rp(tmp_path / "logs")))
    assert be.available()
    e = await make_env(tmp_path, db, backend=be)
    e.real = McpHost(tmp_path / "mcpd", tmp_path / "data", e.log, e.mcp.policies, sandbox=be, ping_s=30)
    e.gw.host = CompositeHost(e.real, e.th)
    e.home, e.proj, e.be = home, proj, be
    yield e
    await e.real.stop()


async def pipeline(e, typ, tree, name="demo", **extra):
    """request() -> the real payload -> the kind's build() -> on_build_done -> approve at rev 0. Returns (code, build result)."""
    r = await e.svc.request(tctx(PS["praw"]), {"type": typ, "name": name, "purpose": "do the demo", **extra})
    assert r.ok, r.error
    kind, payload, _, timeout = e.jobs.q[-1]
    assert kind == "artifact_build"
    res = await asyncio.to_thread(B.build, payload, lambda s: None, worker=lambda x: tree(Path(x.out)), backend=e.be,
                                  osv=lambda q: [[] for _ in q], env={})
    assert res["status"] == "ready", res
    await e.svc.on_build_done({"status": "succeeded", "payload": payload, "result": res})
    ver = await e.ctx.db.fetchrow("SELECT status, approval_id FROM artifact_versions WHERE code=?1", r.data["code"])
    assert ver["status"] == "pending_approval", ver
    d = await e.approvals.decide(ver["approval_id"], "approve", Actor("cli", "admin"), 0)
    assert d.outcome == "approved", d
    for _ in range(200):
        if (await e.ctx.db.fetchval("SELECT status FROM artifacts WHERE name=?1", name)) == "enabled":
            break
        await asyncio.sleep(0.05)
    return r.data["code"], res


async def art_status(e, name="demo"):
    return await e.ctx.db.fetchval("SELECT status FROM artifacts WHERE name=?1", name)


def tamper(path):
    os.chmod(path, 0o600)
    with open(path, "ab") as f:
        f.write(b"#")


async def test_skill_end_to_end(E):
    e = E
    await pipeline(e, "skill", skill_tree, type="skill")
    assert await art_status(e) == "enabled"
    r = await e.svc.skill_use(tctx(PS["praw"]), {"name": "demo"})
    assert r.ok and '<untrusted source="skill"' in r.content and "Be kind." in r.content
    tamper(e.svc.store.version_dir("demo", 1) / "SKILL.md")
    r = await e.svc.skill_use(tctx(PS["praw"]), {"name": "demo"})
    assert r.error == "skill_refused:changed" and await art_status(e) == "changed"
    assert (await e.svc.skill_use(tctx(PS["praw"]), {"name": "demo"})).error == "skill_refused:not_found"


async def test_tool_end_to_end_sandboxed_then_tamper_and_move(E):
    e = E

    def tree(out):
        tool_tree(out, extra={"main.py": TOOL_MAIN, "manifest.toml": TOOL_TOML % 'allow = ["head:DEV"]\n'})
    await pipeline(e, "tool", tree, type="tool")
    assert await art_status(e) == "enabled"

    async def head(code):
        return {"dev": "tek"}.get(code.lower())
    e.settings.head = head
    own = str(e.svc.store.version_dir("demo", 1) / "main.py")
    call = lambda who, p: e.gw.handle(tctx(PS[who]), "demo", "demo", {"path": p})  # noqa: E731
    r = await call("tek", own)
    assert r.ok and "READ:" in r.content                                # control: its own tree is readable
    for p in (str(e.home / ".ssh" / "id_sentinel"), str(e.proj / ".env.local")):
        r = await call("tek", p)
        assert r.ok and "DENIED" in r.content and "SENTINEL" not in r.content, r
    async def moved(code):
        return {"dev": "qin"}.get(code.lower())
    e.settings.head = moved                                             # /move: the old head loses access at once
    assert (await call("tek", own)).error == "mcp_refused:not_allowed"
    assert (await call("qin", own)).ok
    tamper(own)
    r = await call("qin", own)
    assert not r.ok and await art_status(e) == "changed"
    assert "demo" not in e.gw.policies


async def test_mcp_end_to_end_runs_under_host_with_real_backend(E):
    e = E
    await pipeline(e, "mcp", mcp_tree, type="mcp")
    assert await art_status(e) == "enabled"
    assert await e.real.wait_state("demo", ("running", "not_configured"), 30) == "running", e.log.rows
    assert set(e.real.live_tools("demo")) == {"echo"} and set(e.real.active("demo")) == {"echo"}
    r = await e.gw.handle(tctx(PS["praw"]), "demo", "echo", {})
    assert r.ok and "pong" in r.content, r
    tamper(e.svc.store.version_dir("demo", 1) / "server.py")
    await e.svc.verify_all()
    assert await art_status(e) == "changed" and e.real.state("demo") == "unknown"


async def test_plugin_end_to_end_enables_every_part(E):
    e = E
    await pipeline(e, "plugin", plugin_tree, type="plugin")
    assert await art_status(e) == "enabled" and await art_status(e, "sk") == "enabled" and await art_status(e, "tl") == "enabled"
    assert set(e.svc.names()) == {"sk", "tl"}
    assert (await e.svc.skill_use(tctx(PS["praw"]), {"name": "sk"})).ok
    r = await e.gw.handle(tctx(PS["praw"]), "tl", "tl", {"text": "hi"})
    assert r.ok and "hi" in r.content, r
    tamper(e.svc.store.version_dir("demo", 1) / "parts" / "tl" / "main.py")
    await e.gw.handle(tctx(PS["praw"]), "tl", "tl", {"text": "hi"})
    assert await art_status(e) == "changed" and e.svc.names() == []


async def test_mcp_host_pin_mismatch_at_start_disables_the_artifact(E):
    e = E
    await pipeline(e, "mcp", mcp_tree, type="mcp")
    assert await e.real.wait_state("demo", ("running",), 30) == "running"
    cfg = e.real.config("demo")
    await e.real.remove_artifact("demo")
    assert e.real.state("demo") == "unknown"
    tamper(e.svc.store.version_dir("demo", 1) / "server.py")
    e.real.add_artifact(cfg)                     # the host re-hashes cfg.root before every spawn
    for _ in range(100):
        if await art_status(e) == "changed":
            break
        await asyncio.sleep(0.05)
    assert await art_status(e) == "changed" and e.real.state("demo") == "unknown"  # on_pin_mismatch -> disable -> remove_artifact
