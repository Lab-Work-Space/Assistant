"""TASK-099 (plan 8, spec 18.1): the automatic starts, one test per cell. AS-1, the triage run; AS-2, the fix and its proof; AS-3, the reviews; AS-4, the live
mark; AS-5, stop and revert; the other rows come with their tasks."""
import asyncio
from datetime import timedelta

import pytest

from core.code import workspace as W
from core.growth import fixes as FX
from tests.code.test_fix_review import OK, hub, proven, reviews, steps
from tests.code.test_fix_task import CODE
from tests.code.test_code_service import e, remote  # noqa: F401  (fixtures)
from tests.code.test_fix_task import env as fix  # noqa: F401  (fixture: the runner with the real CodeService)
from tests.code.test_self_request import s  # noqa: F401  (fixtures)
from tests.growth.test_fix_after_merge import bad_fix, commit, deployed, feed, gh, merge, pings, pr_open, reverts, watch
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
    fix.s.disabled.add("qin")  # the reviews are AS-3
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


# ---- AS-3: the reviews and the rework
async def test_as3_off(fix):
    h = hub(fix)
    await proven(fix, OK, OK)
    await fix.set("fixes.enabled", "off")
    await steps(fix, 3)
    assert reviews(fix) == [] and (await fix.group())["status"] == "review"
    await fix.set("fixes.enabled", "on")
    await steps(fix, 2)
    await fix.set("fixes.enabled", "off")  # both verdicts are in
    await steps(fix, 3)
    assert h.calls == [] and (await fix.row())["error"] == "review_wait"


async def test_as3_restart(fix):
    h = hub(fix)
    await proven(fix, OK, OK)
    await fix.step()
    await fix.db.execute("INSERT INTO fix_runs (run_id, group_id, role, started_at) VALUES (?1,1,'security','2027-01-10T03:00:00.000Z')",
                         "e" * 32)  # died with the process
    fix.fx = fix.service()
    await fix.fx.start()
    fix.fx._task.cancel()
    assert h.calls == []
    await steps(fix, 1)
    assert await fix.db.fetchval("SELECT status FROM fix_runs WHERE run_id=?1", "e" * 32) == "cut"
    assert [r.agent_id for r in reviews(fix)] == ["qin", "anan"] and h.calls == []
    await steps(fix, 2)
    assert (await fix.group())["status"] == "pr" and len(h.of("POST")) == 1


async def test_as3_cost(fix):
    h = hub(fix)
    await proven(fix, OK, OK)
    await spend(fix, "CT-DEV-0001", 5_000_000)
    await steps(fix, 2)
    await fix.db.execute("DELETE FROM usage_events")
    await fix.ctx.settings.set("spend.daily_ceiling_cents", "1", "discord:1")
    fix.ctx.budget._today = (None, 0)
    await spend(fix, "other", 10_000)
    await steps(fix, 2)
    await fix.ctx.settings.set("spend.daily_ceiling_cents", "0", "discord:1")
    fix.ctx.loopguard = type("G", (), {"global_rule": "R1"})()
    await steps(fix, 2)
    assert reviews(fix) == [] and h.calls == [] and (await fix.group())["status"] == "review"


@pytest.mark.parametrize("gone", ["reviewer", "branch", "workspace"])
async def test_as3_orphan(fix, gone):
    h = hub(fix)
    await proven(fix, OK, OK, OK, OK)
    if gone == "reviewer":
        fix.s.disabled.update({"qin", "anan"})
    elif gone == "branch":  # what _prepare writes when the fork branch or its PR is gone
        await fix.db.execute("UPDATE code_tasks SET status='closed', error='task_closed', pr_number=7")
    else:
        W.rm("CT-DEV-0001")
    for wait in (0, 61, 301, 90_000):
        fix.clock.t += timedelta(seconds=wait)
        await fix.step()
    g = await fix.group()
    assert g["status"] == "parked" and h.calls == [] and reviews(fix) == []
    (t,) = await fix.tasks()
    assert (t["qa"], t["sec"]) == (None, None)


# ---- AS-4: the live mark
async def test_as4_off(fix):
    h = await pr_open(fix)
    msha = await merge(fix, h)
    await fix.set("fixes.enabled", "off")
    await fix.fx.stop("founder", None, "discord:1")
    await deployed(fix, h, msha)
    assert (await fix.group())["status"] == "live"  # still recorded


async def test_as4_restart(fix):
    h = await pr_open(fix)
    msha = await merge(fix, h)
    await deployed(fix, h, msha)
    at = (await fix.tasks())[0]["deployed_at"]
    fix.clock.t += timedelta(hours=1)
    fix.fx = fix.service()
    await steps(fix, 3)
    assert (await fix.tasks())[0]["deployed_at"] == at and len(await fix.posts("1:live%")) == 2  # once: thread and HQ


async def test_as4_cost(fix):
    h = await pr_open(fix)
    msha = await merge(fix, h)
    calls = len(fix.engine.reqs)
    await spend(fix, CODE, 5_000_000)
    await deployed(fix, h, msha)
    assert (await fix.group())["status"] == "live" and len(fix.engine.reqs) == calls


async def test_as4_orphan(fix):
    """`not_live` is never `live`."""
    h = await pr_open(fix)
    msha = await merge(fix, h)
    fix.clock.t += timedelta(hours=3)
    await watch(fix)
    await steps(fix, 2)
    await deployed(fix, h, msha)
    assert (await fix.group())["park_reason"] == "not_live" and (await fix.tasks())[0]["deployed_at"] is None
    assert await fix.posts("1:live%") == []


# ---- AS-5: stop and revert
async def test_as5_off(fix):
    """Runs while off or stopped, for each bad fix."""
    h = gh(fix)
    await bad_fix(fix, {"core/tasks/a.py": "A = 2\n"})
    await bad_fix(fix, {"core/tasks/b.py": "B = 2\n"}, event="sub.failed")
    await fix.set("fixes.enabled", "off")
    await fix.fx.stop("founder", None, "discord:1")
    await feed(fix)
    await feed(fix, "sub.failed")
    await steps(fix, 4)
    assert len(h.opened()) == 2 and await pings(fix) == ["1:stopped:1", "2:stopped:1"]


@pytest.mark.parametrize("after", [0, 1, 2])
async def test_as5_restart(fix, after):
    """One revert and one ping per bad fix, whichever tick the process dies after."""
    h = gh(fix)
    await bad_fix(fix, {"core/tasks/a.py": "A = 2\n"})
    fix.fx.on_signal(sig(event="add.failed", at=FX._iso(fix.clock.t + timedelta(seconds=60))))
    await steps(fix, after)
    fix.fx = fix.service()
    if not after:  # the signal died with the process: it comes again
        await feed(fix)
    await steps(fix, 3)
    fix.fx = fix.service()
    await feed(fix)
    await steps(fix, 3)
    assert len(h.opened()) == 1 and len(await reverts(fix)) == 1 and await pings(fix) == ["1:stopped:1"]


async def test_as5_cost(fix):
    h = gh(fix)
    await bad_fix(fix, {"core/tasks/a.py": "A = 2\n"})
    await spend(fix, "other", 50_000_000)
    await feed(fix)
    await steps(fix, 3)
    assert len(h.opened()) == 1 and fix.engine.reqs == [] and await fix.jobs() == 0


async def test_as5_orphan(fix):
    """Already reverted: no PR."""
    h = gh(fix)
    await bad_fix(fix, {"core/tasks/a.py": "A = 2\n"})
    commit(fix, {"core/tasks/a.py": "A = 1\n"})
    await feed(fix)
    await steps(fix, 3)
    assert h.opened() == [] and (await reverts(fix))[0]["error"] == "already_reverted"
