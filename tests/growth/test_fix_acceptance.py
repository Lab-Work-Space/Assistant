"""TASK-099 (plan 8, spec 18.1): the automatic starts, one test per cell. AS-1, the triage run; the other rows come with their tasks."""
import asyncio

from tests.growth.test_fix_intake import sig
from tests.growth.test_fix_limits import spend, waiting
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
