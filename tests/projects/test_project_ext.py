"""T94-22: wiring and start-up order (spec 9.11, 3.6; G1T094-10, 14)."""
from types import SimpleNamespace as NS

import pytest
from test_report import Log, Personas, Settings

from core.agent_tools.registry import Registry
from core.interfaces import AppContext
from core.projects import ext
from core.projects.runner import Runner


def mk(db, surface="discord"):
    did = []

    async def orig():
        did.append("orig")
    log = Log()
    app = NS(router=NS(register=lambda kind, h, forms: did.append(("register", kind, "answer" in forms))),
             listen=lambda name, fn: did.append(name))
    ctx = AppContext(config=NS(tasks_retention_days=30, agent_max_concurrency=4), log=log, db=db, personas=Personas(), surface=surface,
                     approver_policy=None, tools=Registry(log), settings=Settings(), engine=NS(), threads=NS(),
                     jobs=NS(add_sweep=lambda f: did.append("sweep")), approvals=NS(recover=orig), sinks=NS(app=app))
    return ctx, did, orig


@pytest.fixture
def steps(monkeypatch):
    def use(did, fail=False):
        async def orphans(self): did.append("orphans")

        async def start(self):
            did.append(("start", self.px.surface is not None))
            if fail:
                raise RuntimeError("db")
        monkeypatch.setattr(Runner, "cancel_orphans", orphans)
        monkeypatch.setattr(Runner, "start", start)
    return use


async def test_order_once_and_every_part_is_there(db, steps):
    ctx, did, orig = mk(db)
    steps(did)
    ext.init(ctx)
    px = ctx.projects
    assert all(getattr(px, n) is not None for n in ("repo", "cost", "docs", "report", "rounds", "outside", "codewatch", "closing", "runner"))
    assert {"project_step", "project_plan"} <= set(ctx.tools._tools) and px.surface is None
    wrapped = ctx.approvals.recover
    ext.init(ctx)  # a second init changes nothing
    assert ctx.approvals.recover is wrapped and ctx.projects is px
    await ctx.approvals.recover()
    assert did == ["sweep", "orphans", "orig", ("start", True), ("register", "proj", True), "on_raw_message_edit"]
    await ctx.approvals.recover()  # a Discord reconnect
    assert did[6:] == ["orig"]


async def test_a_failed_recovery_leaves_the_buttons_dead(db, steps):
    ctx, did, _ = mk(db)
    steps(did, fail=True)
    ext.init(ctx)
    await ctx.approvals.recover()
    assert ("start", True) in did and not [d for d in did if d[0] == "register"] and ctx.projects.surface is None
    assert any(c[1:3] == ("project.init_failed", "ERROR") or "project.init_failed" in str(c) for c in ctx.log.lines)


def test_soft_failure_and_missing_parts(db, monkeypatch):
    ctx, _, orig = mk(db)
    ctx.threads = None
    ext.init(ctx)
    assert ctx.projects is None and ctx.approvals.recover is orig
    ctx, _, orig = mk(db)
    monkeypatch.setattr("core.projects.cost.Cost.__init__", lambda self, px: 1 / 0)
    ext.init(ctx)
    assert ctx.projects is None and ctx.approvals.recover is orig


def test_extension_order():
    from core.extensions import DISCORD_ONLY, EXTENSIONS, REQUIRED
    assert EXTENSIONS.index("core.projects.ext") == EXTENSIONS.index("core.growth.gaps_ext") + 1
    assert "core.projects.ext" in DISCORD_ONLY and "core.projects.ext" not in REQUIRED
