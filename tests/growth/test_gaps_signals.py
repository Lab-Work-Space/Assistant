"""TASK-089 T89-10 tool-failure signals (#11, #12, #16, RF-06)."""
import asyncio
import threading
import types

import pytest

from core.agent_tools.registry import Registry
from core.growth import gaps as G
from core.interfaces import ToolCall, ToolContext, ToolSpec
from tests.growth.test_gaps import Log, svc as base_svc

DAY = 86400


def mk(db):
    s = base_svc(db)
    s._loop, s._builtin = asyncio.get_running_loop(), frozenset({"calc", "task_edit"})
    s.t = 0.0
    s._now = lambda: s.t
    return s


async def settle(s):
    await asyncio.sleep(0)
    await asyncio.gather(*list(s._tasks))


async def gaps(db):
    return await db.fetch("SELECT * FROM gaps ORDER BY id")


def fail(s, n, name="calc", err="tool_error:ValueError", step=1.0):
    for _ in range(n):
        s.on_tool_fail(name, err)
        s.t += step


async def test_three_value_errors_one_gap(db):  # #11
    s = mk(db)
    fail(s, 3)
    await settle(s)
    (g,) = await gaps(db)
    assert (g["source"], g["signal_key"], g["need"], g["tainted"], g["run_trigger"], g["kind"]) == \
        ("tool_fail", "tool:calc:ValueError", "Tool calc failed with ValueError 3 times in 24 hours.", 0, "signal", "bug")
    assert await db.fetchval("SELECT count(*) FROM gap_groups WHERE signal_key='tool:calc:ValueError' AND slug GLOB 'sig-*'") == 1
    assert {"event": "gap.signal_recorded"} .items() <= s.ctx.log.recs[-1].items()


async def test_two_none_spread_none_six_one(db):  # #11
    s = mk(db)
    fail(s, 2)
    await settle(s)
    assert await gaps(db) == []
    s = mk(db)
    fail(s, 3, step=DAY / 2 + 1)  # 3 hits spanning more than 24 h
    await settle(s)
    assert await gaps(db) == []
    s = mk(db)
    fail(s, 6)
    await settle(s)
    assert len(await gaps(db)) == 1


async def test_fires_again_after_24h(db):
    s = mk(db)
    fail(s, 3)
    await settle(s)
    await db.execute("UPDATE gaps SET created_at='2020-01-01T00:00:00.000Z'")  # the DB clock is real; age the row
    s.t += DAY + 1
    fail(s, 3)
    await settle(s)
    assert len(await gaps(db)) == 2


@pytest.mark.parametrize("name,err", [
    ("calc", "code_refused:grow_limit_day"), ("calc", "tool_timeout"), ("calc", "invalid_arguments path=$ validator=type"),
    ("code_task", "tool_error:ValueError"), ("gap_report", "tool_error:ValueError"), ("gap_group", "tool_error:KeyError"),
    ("self_pdf", "tool_error:ValueError"), ("calc", "tool_error:ConnectError"), ("calc", "tool_error:TimeoutError"),
    ("calc", "tool_error:CustomError"), ("other", "tool_error:ValueError"),
    ("calc", "tool_error:ValueError "), ("calc", None), ("calc", "needs_human")])
async def test_never_counted(db, name, err):  # #12
    s = mk(db)
    s._builtin |= {"code_task", "gap_report", "gap_group", "self_pdf"}  # the guard holds even if a snapshot is wrong
    fail(s, 6, name, err)
    await settle(s)
    assert await gaps(db) == []


async def test_empty_builtin_counts_nothing(db):
    s = mk(db)
    s._builtin = frozenset()
    fail(s, 3)
    await settle(s)
    assert await gaps(db) == []


async def test_live_group_reopens_and_audits(db):  # #16
    s = mk(db)
    fail(s, 3)
    await settle(s)
    await db.execute("UPDATE gap_groups SET code='CT-DEV-0001', status='live', updated_at='2020-01-01T00:00:00.000Z'")
    await db.execute("UPDATE gaps SET created_at='2020-01-01T00:00:00.000Z'")
    await s.record_signal("tool:calc:ValueError")
    g = await db.fetchrow("SELECT * FROM gap_groups")
    assert g["status"] == "open" and g["updated_at"] > "2021"
    a = await db.fetchrow("SELECT * FROM audit_log WHERE scope='code' AND field='status'")
    assert (a["ref"], a["action"], a["old_value"], a["new_value"], a["actor"]) == (f"GG-{g['id']}", "set", "live", "open", "cli:system")
    assert len(await gaps(db)) == 2


@pytest.mark.parametrize("status", ["dismissed", "parked"])
async def test_dismissed_parked_unchanged(db, status):  # #16
    s = mk(db)
    fail(s, 3)
    await settle(s)
    await db.execute("UPDATE gap_groups SET status=?1", status)
    await db.execute("UPDATE gaps SET created_at='2020-01-01T00:00:00.000Z'")
    await s.record_signal("tool:calc:ValueError")
    assert await db.fetchval("SELECT status FROM gap_groups") == status
    assert await db.fetchval("SELECT count(*) FROM audit_log WHERE field='status'") == 0


async def test_record_within_a_day_is_noop(db):
    s = mk(db)
    await s.record_signal("tool:calc:ValueError")
    await s.record_signal("tool:calc:ValueError")
    assert len(await gaps(db)) == 1


async def test_counter_evicts_at_500(db):  # RF-06
    s = mk(db)
    for i in range(501):
        s._count(f"tool:n{i}:ValueError")
    assert len(s._hits) == 500 and "tool:n0:ValueError" not in s._hits


async def test_closed_loop_drops_event(db):  # RF-06
    s = mk(db)
    s._loop = asyncio.new_event_loop()
    s._loop.close()
    fail(s, 3)
    s._loop = None
    s.t += DAY + 1
    fail(s, 3)  # neither raises
    assert await gaps(db) == []


async def test_record_signal_concurrent_one_group(db):  # RF-06
    s = mk(db)
    await asyncio.gather(*(s.record_signal("tool:calc:ValueError") for _ in range(5)))
    assert await db.fetchval("SELECT count(*) FROM gap_groups") == 1 and len(await gaps(db)) == 1


async def test_db_failure_logs_signal_failed_only(db):
    s = mk(db)
    class Broken:
        def transaction(self):
            raise RuntimeError("db down")
    s.ctx.db = Broken()
    await s.record_signal("tool:calc:ValueError")
    assert [(r["event"], r["level"]) for r in s.ctx.log.recs] == [("gap.signal_failed", "WARNING")]


async def test_worker_thread_schedules_one_record(db):
    s = mk(db)
    th = threading.Thread(target=lambda: [s.on_tool_fail("calc", "tool_error:KeyError") for _ in range(3)])
    th.start()
    th.join()
    await settle(s)
    assert len(await gaps(db)) == 1


# ---- registry hook
def reg_tool(name, exc):
    async def h(ctx, a):
        raise exc
    return ToolSpec(name, "d", {"type": "object", "additionalProperties": False, "properties": {}}, h)


async def test_registry_on_fail_gets_name_logged_and_error():
    log, calls = Log(), []
    r = Registry(log)
    r.on_fail = lambda n, e: calls.append((n, e))
    sp = reg_tool("boom", ValueError("x"))
    r.register(sp)
    tc = ToolContext(types.SimpleNamespace(id="praw", deny=()), "r", 1, 1, None, "human_message", None, None, "cli")
    await r.invoke(tc, ToolCall("1", "boom", {}), [sp])
    await r.invoke(tc, ToolCall("2", "Bad Name", {}), [])
    logged = [x["name"] for x in log.recs if x["event"] == "tool.call"]
    assert calls == [("boom", "tool_error:ValueError"), ("invalid", "tool_not_allowed")] and logged == [c[0] for c in calls]  # extra test: name_logged == log call name


async def test_registry_raising_callback_and_none_ok():
    r = Registry(Log())
    assert r.on_fail is None
    def bad(n, e): raise RuntimeError("x")
    r.on_fail = bad
    sp = reg_tool("boom", KeyError("x"))
    r.register(sp)
    tc = ToolContext(types.SimpleNamespace(id="praw", deny=()), "r", 1, 1, None, "human_message", None, None, "cli")
    res = await r.invoke(tc, ToolCall("1", "boom", {}), [sp])
    assert res.error == "tool_error:KeyError"


# ---- T89-11 log signals (#13, #14, #15, RF-07)
def logs(s, n, system="tasks", event="task.run_failed"):
    for _ in range(n):
        s.on_log(system, event)
        s.t += 1


async def test_three_counted_errors_one_gap(db):  # #13
    s = mk(db)
    logs(s, 3)
    await settle(s)
    (g,) = await gaps(db)
    assert (g["source"], g["signal_key"], g["need"]) == ("log_error", "log:tasks:task.run_failed",
                                                          "tasks logged task.run_failed at ERROR 3 times in 24 hours.")


@pytest.mark.parametrize("system,event", [("tasks", "task.unlisted_failed"), ("discord", "task.run_failed"), ("code", "task.run_failed"),
                                          ("tasks", "code.start_failed"), ("code", "code.start_failed"), ("selftools", "self_tool.spawn_failed"),
                                          ("tools", "tool.error"), ("growth", "growth.self_grow.run_failed"), ("gaps", "gap.signal_failed"),
                                          ("gaps", "gap.recorded"), ("mcp", "mcp.server_down")])
async def test_not_counted(db, system, event):  # #13, #14
    s = mk(db)
    logs(s, 5, system, event)
    await settle(s)
    assert await gaps(db) == []


async def test_on_log_bad_names_ignored(db):  # RF-07
    s = mk(db)
    for sy, ev in [("Tasks", "task.run_failed"), ("tasks", "Task.run_failed"), ("t" * 41, "task.run_failed"), ("tasks", "t" + "a" * 64),
                   (None, "task.run_failed"), ("tasks", b"task.run_failed"), ("tasks", 5)]:
        logs_ = [s.on_log(sy, ev) for _ in range(4)]
    await settle(s)
    assert await gaps(db) == []


async def test_db_failure_does_not_reenter(db, tmp_path):  # #14
    s = mk(db)

    class Broken:
        def transaction(self):
            raise RuntimeError("down")
    s.ctx.db = Broken()
    real = s.ctx.log
    real.signal = None
    from core.functions.logs.logsystem import Log
    lg = Log(str(tmp_path / "l.log"), stdout=False)
    lg.signal = s.on_log
    s.ctx.log = lg
    logs(s, 3)
    await settle(s)
    assert not s._hits.get("log:gaps:gap.signal_failed") and len(s._fired) == 1


async def test_log_worker_thread_one_record(db):  # #15
    s = mk(db)
    th = threading.Thread(target=lambda: logs(s, 3))
    th.start()
    th.join()
    await settle(s)
    assert len(await gaps(db)) == 1


def test_raising_signal_still_writes_line(tmp_path):  # #15
    from core.functions.logs.logsystem import Log
    p = tmp_path / "l.log"
    lg = Log(str(p), stdout=False)
    seen = []

    def sig(s, e):
        seen.append((s, e))
        raise RuntimeError("x")
    lg.signal = sig
    lg.write_log("tasks", "task.run_failed", "ERROR")
    lg.write_log("tasks", "task.run_failed", "WARNING")
    lg.write_log("tasks", "task.crit", "CRITICAL")  # RF-07: CRITICAL counts as ERROR level
    lg.close()
    assert seen == [("tasks", "task.run_failed"), ("tasks", "task.crit")] and p.read_text().count("\n") == 3


async def test_critical_level_counts(db, tmp_path):  # RF-07
    from core.functions.logs.logsystem import Log
    s = mk(db)
    lg = Log(str(tmp_path / "l.log"), stdout=False)
    lg.signal = s.on_log
    for _ in range(3):
        lg.write_log("tasks", "task.run_failed", "CRITICAL")
    await settle(s)
    assert len(await gaps(db)) == 1


async def test_flood_one_record(db):
    s = mk(db)
    calls = []
    s._spawn = calls.append
    logs(s, 3000)
    await asyncio.sleep(0)
    assert calls == ["log:tasks:task.run_failed"]
    s.t += DAY + 1
    logs(s, 3)
    await asyncio.sleep(0)
    assert len(calls) == 2


async def test_on_log_reentry_guard_drops_nested_call(db):  # #14: a log line written while handling one must not count
    s = mk(db)
    seen = []

    def count(key):
        seen.append(key)
        if len(seen) == 1:
            s.on_log("tasks", "task.run_failed")  # the nested line: dropped by the guard
    s._count = count
    s.on_log("tasks", "task.run_failed")
    assert seen == ["log:tasks:task.run_failed"]
    s.on_log("tasks", "task.run_failed")  # the guard is released afterwards
    assert len(seen) == 2
