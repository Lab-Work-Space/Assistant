"""Shared fixtures for the TASK-050 service tests: real SQLite, settings, approvals, registry and gateway; fake backend."""
import contextlib
import json
import os
import signal
import subprocess
import sys
import types

from core.agent_tools.registry import Registry
from core.approvals.service import PgApprovalService
from core.artifacts.service import ArtifactService
from core.artifacts.store import Store
from core.artifacts.toolhost import CompositeHost, ToolHost
from core.interfaces import AppContext, Persona, ToolContext
from core.mcp import policy as P
from core.mcp.gateway import Gateway
from core.sandbox import Wrapped
from core.settings.service import SettingsService
from core.artifacts.hashing import tree_sha256
from tests.test_mcp_gateway import ELog, FakeEngine, Policy


def per(i, dept):
    return Persona(i, i.title(), (), "r", dept, "x/y", "x/y", "low", ("*",), (), 0, None, (), "", "p")


PS = {p.id: p for p in (per("praw", "praw"), per("tek", "dev"), per("qin", "dev"), per("mali", "account"))}
REG = types.SimpleNamespace(get=PS.get, all=lambda: list(PS.values()))


class FakeBackend:
    """Runs the command unsandboxed (portable); records every spec."""
    name = "fake"

    def __init__(self):
        self.specs = []

    def available(self):
        return True

    async def wrap(self, spec, cmd, args, env):
        self.specs.append(spec)

        async def close():  # like the real backend: nothing outlives the call (unsandboxed child, so kill the pid)
            if w.pgid > 1:
                with contextlib.suppress(ProcessLookupError, PermissionError):
                    os.kill(w.pgid, signal.SIGKILL)
        w = Wrapped(cmd, args, env, close)
        return w


class StubMcp:
    policies: dict

    def __init__(self):
        self.added, self.removed = [], []

    def state(self, s): return "unknown"
    def active(self, s): return {}
    def config(self, s): return None
    def live_tools(self, s): return {}
    def status(self): return []
    def add_artifact(self, cfg): self.added.append(cfg)
    def remove_artifact(self, n): self.removed.append(n)


class Jobs:
    def __init__(self):
        self.q = []

    async def enqueue(self, kind, payload, created_by, timeout_s=None):
        self.q.append((kind, payload, created_by, timeout_s))
        return "00000000-0000-4000-8000-%012d" % len(self.q)


class Budget:
    def __init__(self):
        self.recs = []

    async def record(self, *a, **k): self.recs.append((a, k))


MAIN = '''import sys, json
a = json.loads(sys.stdin.readline())["args"]
print(json.dumps({"ok": True, "content": "echo:" + str(a.get("q"))}), flush=True)
'''
TOOL_TOML = ('name = "demo"\ndescription = "echoes q"\nlanguage = "python"\nclass = "read"\n'
             '[input_schema]\ntype = "object"\nadditionalProperties = false\n[input_schema.properties.q]\ntype = "string"\n')
SKILL_MD = "---\nname: demo\ndescription: how to demo\n---\nDo the demo carefully.\n"


async def make_env(tmp_path, db, backend="fake"):
    e = types.SimpleNamespace()
    e.log = ELog()
    cfg = types.SimpleNamespace(approval_ttl_h=24, discord_guild_id=1, admin_notify_channel_id=3, settings_channel_id=None,
                                database_path=str(tmp_path / "data" / "emp.db"), artifact_worker_model="claude-x",
                                artifact_worker_venv=str(tmp_path / "venv"))
    (tmp_path / "venv" / "bin").mkdir(parents=True)
    (tmp_path / "venv" / "bin" / "python").write_text("")
    e.settings = SettingsService(db, cfg, e.log, REG)
    e.disabled = set()
    e.settings.is_disabled = lambda pid: pid in e.disabled

    async def classify(card, aid):
        return "routine"
    e.engine = FakeEngine()
    e.approvals = PgApprovalService(db, cfg, e.log, Policy(), personas=REG, settings=e.settings, classify=classify,
                                    engine=e.engine)
    e.jobs, e.budget = Jobs(), Budget()
    e.ctx = AppContext(config=cfg, log=e.log, db=db, personas=REG, surface="cli", approver_policy=Policy(),
                       tools=Registry(e.log), engine=e.engine, approvals=e.approvals, settings=e.settings,
                       jobs=e.jobs, budget=e.budget)
    e.mcp = StubMcp()
    e.mcp.policies = {}
    e.gw = Gateway(e.ctx, e.mcp, e.mcp.policies, P.parse_access({"github_default_owner": "a", "services": {}, "scopes": {}}))
    e.ctx.mcp = e.gw
    e.backend = FakeBackend() if backend == "fake" else backend
    e.svc = ArtifactService(e.ctx, store=Store(tmp_path / "data"), backend=e.backend)
    e.th = ToolHost(e.svc.store, e.backend, e.gw.policies, e.log, environ={}, on_changed=e.svc.on_changed)
    e.svc.toolhost = e.th
    e.gw.host = CompositeHost(e.mcp, e.th)
    e.gw.artifacts = e.svc
    e.ctx.artifacts = e.svc
    e.svc.generic = _noop
    for s in e.svc._specs:
        e.ctx.tools.register(s)
    e.approvals.register_handler("artifact_enable", e.svc.on_decision)
    e.approvals.register_handler("mcp_irreversible", e.gw.replay)
    e.ctx.tools.register(e.gw.use_spec())
    return e


async def _noop(row=None):
    return None


def tctx(p, offered=None, run="r1", tainted=False):
    t = ToolContext(p, run, None, 5, None, "human_message", None, None, "cli", offered=offered)
    t.tainted = tainted
    return t


def put_tree(root, files):
    for rel, data in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(data)
    return root


async def build_ready(e, name="demo", typ="tool", files=None, who="praw", result_extra=None, tainted=False, args=None):
    """request() + a canned finished build: cand dir written, on_build_done called -> pending approval."""
    files = files or {"main.py": MAIN, "manifest.toml": TOOL_TOML}
    r = await e.svc.request(tctx(PS[who], tainted=tainted), {"type": typ, "name": name, "purpose": "purpose of the artifact", **(args or {})})
    assert r.ok, r.error
    code = r.data["code"]
    cand = e.svc.store.cand(code)
    put_tree(cand, files)
    job = {"status": "succeeded", "payload": e.jobs.q[-1][1],
           "result": {"status": "ready", "content_sha256": tree_sha256(cand), "checks": [{"id": "C1", "ok": True}],
                      "usage": {"input_tokens": 10, "output_tokens": 5, "cost_micro_usd": 7},
                      "manifest": {"description": "d"}, "part_manifests": {}, "tool_sha256": {}, "osv": "no dependencies",
                      "deps": {"python": 0, "npm": 0, "names": [], "more": 0}, "review_path": str(e.svc.store.review(code)),
                      **(result_extra or {})}}
    await e.svc.on_build_done(job)
    return code


async def approve(e, code):
    """What decide() does to the row, then the handler (decide itself is T6's rev-aware path)."""
    row = await e.ctx.db.fetchrow(
        "UPDATE approvals SET status='approved', decided_by='cli:admin', decided_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') "
        "WHERE id=(SELECT approval_id FROM artifact_versions WHERE code=?1) RETURNING *", code)
    await e.svc.on_decision(row)
    return row
