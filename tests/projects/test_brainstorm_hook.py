"""T94-21: a closed meeting tells ctx.projects.report (spec 4.1); the hook never breaks the close."""
import asyncio
import types

import pytest

from core.interfaces import AgentResult, Usage
from tests.test_brainstorm_memory import go, setup
from tests.test_tasks import CH, GUILD, pool  # noqa: F401 (fixture)

pytestmark = pytest.mark.asyncio(loop_scope="module")


class Report:
    def __init__(self, e, boom=False):
        self.e, self.boom, self.calls = e, boom, []

    async def meeting_closed(self, row, normal):
        self.calls.append((row["id"], row["status"], bool(row["summary_message_id"]), normal))
        if self.boom:
            raise RuntimeError("SECRET-TOPIC-XYZ")


def hooked(pool, script, boom=False, **kw):
    e = setup(pool, script, **kw)
    e.report = Report(e, boom)
    e.ctx.projects = types.SimpleNamespace(report=e.report)
    return e


async def test_owner_ended_is_normal_and_comes_after_the_summary(pool):
    e = hooked(pool, lambda r, n: "end" if n == 2 else None)
    await go(e, ("praw", "dev"))
    (rid, status, has_summary, normal), = e.report.calls
    assert (status, has_summary, normal) == ("closed", True, True)


async def test_all_pass_turn_limit_is_normal(pool):
    e = hooked(pool, lambda r, n: "pass")
    await go(e, ("praw", "dev"))
    assert [c[3] for c in e.report.calls] == [True] and e.report.calls[0][1] == "closed"


async def test_two_errors_is_abnormal(pool):
    e = hooked(pool, lambda r, n: None)

    async def bad(req):
        return AgentResult(False, "", None, Usage(0, 0), [], "r", error="provider_timeout")
    e.engine.run = e.ctx.engine.run = bad
    await go(e, ("praw", "dev"))
    assert [(c[1], c[3]) for c in e.report.calls] == [("aborted", False)]


async def test_huddle_end_while_running_is_normal(pool):
    e = hooked(pool, lambda r, n: None)
    gate, orig = asyncio.Event(), e.engine.run

    async def run(req):
        if req.trigger == "brainstorm_turn":
            await gate.wait()
        return await orig(req)
    e.engine.run = e.ctx.engine.run = run
    r = await e.orch.start(guild_id=GUILD, channel_id=CH, topic="t", participants=["praw", "dev"], caller="praw",
                           kind="human", by_id="1")
    row = await e.orch.repo.by_thread(r["thread_id"])
    await e.orch.end_by_human(row, "discord:1")
    gate.set()
    await asyncio.wait_for(e.orch.wait_idle(), 3)
    assert [(c[1], c[3]) for c in e.report.calls] == [("closed", True)] and not e.orch._by_human


async def test_huddle_end_while_blocked_is_abnormal_once(pool):
    class LG:
        global_rule = None
        def blocked(self, s): return True
        def scope_rule(self, s): return None
        def clear(self, *a): pass
        async def wait(self, s): await asyncio.sleep(60)
    e = hooked(pool, lambda r, n: None)
    e.ctx.loopguard = LG()
    r = await e.orch.start(guild_id=GUILD, channel_id=CH, topic="t", participants=["praw", "dev"], caller="praw",
                           kind="human", by_id="1")
    await asyncio.sleep(0.05)
    row = await e.orch.repo.by_thread(r["thread_id"])
    await e.orch.end_by_human(row, "discord:1")
    await asyncio.wait_for(e.orch.wait_idle(), 3)
    assert [(c[1], c[3]) for c in e.report.calls] == [("aborted", False)] and not e.orch._by_human


async def test_restart_sweep_is_abnormal(pool):
    e = hooked(pool, lambda r, n: None)
    row = await e.orch.repo.create_brainstorm(guild_id=GUILD, channel_id=CH, topic="t", owner="praw",
                                              participants=["praw", "dev"], kind="human", by_id="1")
    await e.ctx.db.execute("UPDATE brainstorm_threads SET thread_id=5 WHERE id=?1", row["id"])
    await e.orch._swept_post({"id": row["id"], "thread_id": 5, "owner_agent": "praw", "topic": "t"})
    assert [c[3] for c in e.report.calls] == [False]


async def test_no_projects_or_a_failing_hook_changes_nothing(pool):
    e = setup(pool, lambda r, n: "end" if n == 2 else None)  # ctx.projects absent
    await go(e, ("praw", "dev"))
    assert any(ev == "brainstorm.closed" for ev, f in e.ctx.log.recs)
    e = hooked(pool, lambda r, n: "end" if n == 2 else None, boom=True)
    await go(e, ("praw", "dev"))
    assert len(e.report.calls) == 1
    assert any(ev == "brainstorm.closed" for ev, f in e.ctx.log.recs)
    assert any("SUMMARY" in t for c, p, t in e.port.posts)
    (f,) = [f for ev, f in e.ctx.log.recs if ev == "brainstorm.project_hook_failed"]
    assert set(f) == {"id", "exc_type"} and f["exc_type"] == "RuntimeError" and "SECRET" not in str(f)
