"""TASK-089 T89-33 test #67: the three spec fixes as one regression file (each behaviour driven through the real code, not a fake guard)."""
import types

from core.agent_tools.registry import Registry
from core.interfaces import ToolCall, ToolContext, ToolSpec, ToolResult
from tests.code.test_grow_request import GG, at, fake_task, grow_ask, growing, mkgroup
from tests.code.test_code_service import e, remote, sh  # noqa: F401  (fixtures)
from tests.code.test_self_request import ask, founder, s  # noqa: F401  (fixture)
from tests.growth.test_gaps_signals import fail, gaps, mk, settle
from tests.growth.test_gaps import Log


async def test_record_signal_insert_has_signal_key_and_check_passes(db):
    s = mk(db)
    fail(s, 3)
    await settle(s)
    (g,) = await gaps(db)
    assert g["signal_key"] == "tool:calc:ValueError" and g["source"] == "tool_fail" and g["run_trigger"] == "signal" and g["tainted"] == 0
    # the schema CHECK really demands it: a signal gap without signal_key is refused by the database
    import sqlite3
    import pytest
    with pytest.raises(sqlite3.IntegrityError):
        await db.execute("INSERT INTO gaps (kind, source, need, run_trigger, tainted) VALUES ('bug','tool_fail','x need here','signal',0)")


async def test_name_logged_equals_the_logged_call_name():
    log, calls = Log(), []
    r = Registry(log)
    r.on_fail = lambda n, e: calls.append((n, e))

    async def boom(ctx, a):
        raise ValueError("x")
    sp = ToolSpec("boom", "d", {"type": "object", "additionalProperties": False, "properties": {}}, boom)
    r.register(sp)
    tc = ToolContext(types.SimpleNamespace(id="praw", deny=()), "r", 1, 1, None, "human_message", None, None, "cli")
    await r.invoke(tc, ToolCall("1", "boom", {}), [sp])
    await r.invoke(tc, ToolCall("2", "Bad Name\nx", {}), [])  # a name that fails the name regex is logged and reported as "invalid"
    logged = [x["name"] for x in log.recs if x["event"] == "tool.call"]
    assert logged == ["boom", "invalid"] and [c[0] for c in calls] == logged


async def test_refuse_audits_not_allowed_and_grow_signal_day(s):
    r = await ask(s, founder("tek"))  # a persona other than praw
    assert r.error == "code_refused:not_allowed"
    at(s, "2026-12-21T05:00:00+00:00")
    await fake_task(s, 1, "closed", day="2026-12-21", gid=await s.db.fetchval(
        "INSERT INTO gap_groups (slug, kind, signal_key) VALUES ('sig-aaaa','bug','sigkey1') RETURNING id"))
    await growing(s, await mkgroup(s, slug="sig-bbbb", kind="bug", signal_key="sigkey2", n_gaps=0))
    assert (await grow_ask(s)).error == "code_refused:grow_signal_day"
    assert [a["new_value"] for a in await s.audit("refuse")] == ["not_allowed", "grow_signal_day"]
