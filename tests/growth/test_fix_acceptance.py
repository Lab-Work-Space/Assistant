"""TASK-099 (plan 8, spec 18.1): the automatic starts, one test per cell. AS-1, the triage run; AS-2, the fix and its proof; the other rows come with their tasks."""
import asyncio

import pytest

from tests.code.test_code_service import e, remote  # noqa: F401  (fixtures)
from tests.code.test_fix_task import env as fix  # noqa: F401  (fixture: the runner with the real CodeService)
from tests.code.test_self_request import s  # noqa: F401  (fixtures)
from tests.growth.test_fix_intake import sig
from tests.growth.test_fix_limits import spend, used, waiting
from tests.growth.test_fix_triage import NOTICE, env  # noqa: F401  (env is a fixture)


async def test_as1_off(env):
    await waiting(env)
    await env.on("off")
    await env.tick()
    await env.on()
    await env.db.execute("UPDATE fix_state SET stopped=1, reason='founder'")
    await env.tick()
    assert env.ad.calls == [] and await env.runs() == [] and (await env.group())["status"] == "new"


async def test_as1_restart(env):
    await env.on()
    env.ad.script = [[asyncio.Event().wait], NOTICE]
    env.fx.on_signal(sig())
    await env.tick(wait=False)
    while not env.ad.calls:
        await asyncio.sleep(0)
    for t in list(env.fx._busy):  # the process dies in the middle of the run
        t.cancel()
    await asyncio.gather(*env.fx._busy, return_exceptions=True)
    assert await env.runs() == ["running"]
    env.fx = env.service()
    await env.fx.start()
    for _ in range(200):
        if (await env.group())["status"] == "settled":
            break
        await asyncio.sleep(0.01)
    env.fx._task.cancel()
    g = await env.group()
    assert g["status"] == "settled" and g["attempts"] == 0 and g["hits"] == 1
    assert await env.runs() == ["cut", "ok"]


async def test_as1_cost(env):
    await waiting(env)
    await env.db.execute("INSERT INTO fix_runs (run_id, group_id, role, status, started_at) VALUES (?1,1,'cause','ok',"
                         "'2026-01-01T00:00:00.000Z')", "a" * 32)
    await spend(env, "a" * 32 + ":0", 5_000_000)
    await env.tick()
    await env.db.execute("DELETE FROM usage_events")
    await env.ctx.settings.set("spend.daily_ceiling_cents", "1", "discord:1")
    env.ctx.budget._today = (None, 0)
    await spend(env, "other", 10_000)
    await env.tick()
    await env.ctx.settings.set("spend.daily_ceiling_cents", "0", "discord:1")
    env.ctx.loopguard = type("G", (), {"global_rule": "R1"})()
    await env.tick()
    assert env.ad.calls == [] and (await env.group())["status"] == "new"


async def test_as1_orphan(env):
    await env.on()

    async def dismiss():
        await env.db.execute("UPDATE fix_groups SET status='dismissed'")
    env.ad.script = [[dismiss, *NOTICE]]
    await env.feed()
    g = await env.group()
    assert g["status"] == "dismissed" and g["verdict"] is None and await env.posts() == []


# ---- AS-2: the fix and its proof
async def test_as2_off(fix):
    await fix.fault()
    await fix.set("fixes.enabled", "off")
    await fix.start()
    assert fix.engine.reqs == [] and await fix.jobs() == 0
    await fix.set("fixes.enabled", "on")
    await fix.start()
    await fix.set("fixes.enabled", "off")  # while the job runs
    await fix.job(fix.worker())
    await fix.step()
    assert (await fix.row())["error"] == "review_wait" and (await fix.group())["status"] == "review"
    fix.untouched()


async def test_as2_restart(fix):
    await fix.fault()
    await fix.step()
    fix.fx = fix.service()  # a stored cause goes straight to start_fix
    await fix.fx.start()
    fix.fx._task.cancel()
    await fix.step()
    assert len(fix.engine.reqs) == 1 and await fix.jobs() == 1
    fix.fx = fix.service()
    await fix.start()
    g = await fix.group()
    assert (g["status"], g["attempts"]) == ("building", 1) and await fix.jobs() == 1
    await fix.job(fix.worker())
    fix.fx = fix.service()
    await fix.start()
    g = await fix.group()
    assert (g["status"], g["attempts"]) == ("review", 1) and await fix.jobs() == 1 and len(fix.engine.reqs) == 1
    fix.untouched()


@pytest.mark.parametrize("state", ["cloning", "running"])
async def test_as2_restart_in_a_task(fix, state):
    """The process dies with the task live: `recover` ends it as interrupted, which uses the attempt (spec 6.4); one task stays live."""
    await fix.fault()
    await fix.start()
    await fix.db.execute("UPDATE code_tasks SET status=?1", state)
    await fix.svc.recover()
    fix.fx = fix.service()
    await fix.step()
    g = await fix.group()
    assert (g["status"], g["attempts"]) == ("cause", 1) and await fix.jobs() == 1
    await fix.step()
    g = await fix.group()
    assert (g["status"], g["attempts"]) == ("building", 2) and await fix.jobs() == 2
    assert [r["status"] for r in await fix.db.fetch("SELECT status FROM code_tasks ORDER BY code")] == ["failed", "running"]


async def test_as2_cost(fix):
    await fix.fault()
    rid = "a" * 32
    await fix.db.execute("INSERT INTO fix_runs (run_id, group_id, role, status, started_at) VALUES (?1,1,'triage','ok',"
                         "'2026-01-01T00:00:00.000Z')", rid)
    await spend(fix, f"{rid}:0", 5_000_000)
    await fix.start()
    await fix.db.execute("DELETE FROM usage_events")
    await fix.ctx.settings.set("spend.daily_ceiling_cents", "1", "discord:1")
    fix.ctx.budget._today = (None, 0)
    await spend(fix, "other", 10_000)
    await fix.start()
    await fix.ctx.settings.set("spend.daily_ceiling_cents", "0", "discord:1")
    fix.ctx.loopguard = type("G", (), {"global_rule": "R1"})()
    await fix.start()
    assert fix.engine.reqs == [] and await fix.jobs() == 0 and (await fix.group())["status"] == "fault"
    fix.ctx.loopguard = None
    await used(fix, 5)  # the sixth of the day
    await fix.start()
    assert fix.engine.reqs == [] and await fix.jobs() == 0 and (await fix.group())["status"] == "fault"


@pytest.mark.parametrize("sql", ["UPDATE code_tasks SET status='cancelled'", "DELETE FROM code_tasks"])
async def test_as2_orphan(fix, sql):
    await fix.fault()
    await fix.start()
    await fix.db.execute(sql)
    await fix.step()
    g = await fix.group()
    assert (g["status"], g["park_reason"]) == ("parked", "cancelled") and (await fix.tasks())[0]["state"] == "failed"
