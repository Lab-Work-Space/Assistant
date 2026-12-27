"""TASK-089 T89-29: core/growth/gaps_ext wiring, startup refusals, tool-signal snapshot (#47, #58, RF-22)."""
import asyncio
import types

import pytest

from core.agent_tools.registry import Registry
from core.growth import gaps as G
from core.growth import gaps_ext
from core.interfaces import ToolSpec
from tests.growth.test_gaps import Log

SCHEMA = {"type": "object", "additionalProperties": False, "properties": {}}


def mk(db, surface="cli", names=("note", "self_x"), mcp=None):
    log = Log()
    log.signal = log.fix = None
    state = types.SimpleNamespace(calls=0)

    async def orig():
        state.calls += 1

    tools = Registry(log)
    for n in names:
        tools.register(ToolSpec(n, "d", SCHEMA, None))
    ctx = types.SimpleNamespace(db=db, log=log, tools=tools, settings=object(), jobs=types.SimpleNamespace(), gaps=None, surface=surface, mcp=mcp,
                                approvals=types.SimpleNamespace(recover=orig), config=None, approver_policy=None)
    return ctx, state, orig


def test_extension_order():
    from core.extensions import EXTENSIONS, REQUIRED
    assert EXTENSIONS.index("core.growth.gaps_ext") == EXTENSIONS.index("core.selftools.offer") + 1 and "core.growth.gaps_ext" not in REQUIRED


async def test_wiring_and_recover(db):
    ctx, state, orig = mk(db)
    gaps_ext.init(ctx)
    svc = ctx.gaps
    assert ctx.tools.on_fail == svc.on_tool_fail and ctx.log.signal == svc.on_log and ctx.tools._tools["gap_report"] is svc.report_spec
    assert {"gap_list", "gap_group"} <= set(ctx.tools._tools) and svc._builtin == frozenset() and ctx.approvals.recover is not orig
    await ctx.approvals.recover()
    await ctx.approvals.recover()
    assert state.calls == 2 and svc._loop is asyncio.get_running_loop() and svc._builtin == frozenset({"note"})  # self_*, gap tools excluded


async def test_init_twice_no_double_hooks(db):
    ctx, _, _ = mk(db)
    gaps_ext.init(ctx)
    first, rec = ctx.gaps, ctx.approvals.recover
    gaps_ext.init(ctx)
    assert ctx.gaps is first and ctx.approvals.recover is rec


@pytest.mark.parametrize("name,val,ok", [("GROW_OPEN_MAX", 3, False), ("GROW_OPEN_MAX", 2, True), ("GROW_DAY_MAX", 11, False),
                                         ("GROW_DAY_MAX", 10, True), ("GROW_SIGNAL_DAY_MAX", 0, False), ("GROW_SIGNAL_DAY_MAX", 4, False),
                                         ("GROW_SIGNAL_DAY_MAX", 3, True), ("CORROBORATE_MIN", 0.4, False), ("CORROBORATE_MIN", 0.49, False),
                                         ("CORROBORATE_MIN", 1.01, False), ("CORROBORATE_MIN", 0.5, True), ("CORROBORATE_MIN", 1.0, True),
                                         ("GROUP_ATTEMPTS_MAX", 0, False), ("RETENTION_DAYS", 0, False)])
async def test_startup_refusals(db, monkeypatch, name, val, ok):
    monkeypatch.setattr(G, name, val)
    ctx, _, orig = mk(db)
    gaps_ext.init(ctx)
    if ok:
        assert ctx.gaps is not None and ctx.log.signal is not None
        return
    assert ctx.gaps is None and ctx.log.signal is None and ctx.tools.on_fail is None and ctx.approvals.recover is orig
    assert "gap_report" not in ctx.tools._tools
    assert [(e["event"], e["level"], e["reason"]) for e in ctx.log.recs] == [("gap.init_refused", "ERROR", name)]


async def test_snapshot_without_mcp(db):
    ctx, _, _ = mk(db, mcp=None)
    gaps_ext.init(ctx)
    await ctx.approvals.recover()
    assert ctx.gaps._builtin == frozenset({"note"})


async def test_tool_signals_builtin_only(db):
    ctx, _, _ = mk(db, names=("note", "mcp_use", "mcp_x", "self_y"), mcp=types.SimpleNamespace(_specs={"mcp_x": 1}))
    gaps_ext.init(ctx)
    await ctx.approvals.recover()
    ctx.tools.register(ToolSpec("late", "d", SCHEMA, None))  # registered after recover: never in the snapshot
    svc = ctx.gaps
    for n in ("mcp_use", "mcp_x", "self_y", "late", "gap_list"):
        for _ in range(3):
            svc.on_tool_fail(n, "tool_error:ValueError")
    await asyncio.sleep(0.05)
    assert await db.fetchval("SELECT count(*) FROM gaps") == 0
    for _ in range(3):
        svc.on_tool_fail("note", "tool_error:ValueError")
    await asyncio.sleep(0.05)
    assert await db.fetchval("SELECT signal_key FROM gaps") == "tool:note:ValueError"


async def test_runner_started_only_on_discord(db, monkeypatch):
    started = []

    async def start(self):
        started.append(1)

    monkeypatch.setattr("core.growth.selfgrow.GrowRunner.start", start)
    for surface, n in (("cli", 0), ("discord", 1)):
        ctx, _, _ = mk(db, surface=surface)
        gaps_ext.init(ctx)
        await ctx.approvals.recover()
        assert len(started) == n
