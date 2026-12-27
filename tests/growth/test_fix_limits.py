"""TASK-099 (spec 11, 18.2): limits of the fix pipeline. The rows of the fix, the reviews and the watch come with their tasks."""
from core.growth import fixes as FX
from tests.growth.test_fix_intake import sig
from tests.growth.test_fix_triage import NOTICE, env  # noqa: F401  (env is a fixture)


async def spend(env, ref, micro, day=None):
    await env.db.execute(
        "INSERT INTO usage_events (agent_id, day, provider, model, purpose, input_tokens, output_tokens, units, cost_micro_usd, ref) "
        "VALUES ('phupha',?1,'google','m','chat',1,1,0,?2,?3)", (day or env.ctx.budget._day()).isoformat(), micro, ref)


async def waiting(env):
    """One new group that no earlier tick could start."""
    await env.on()
    env.ctx.loopguard = type("G", (), {"global_rule": "R1"})()
    await env.feed()
    env.ctx.loopguard = None


async def test_budget_five_usd(env):
    await waiting(env)
    rid, code = "a" * 32, "CT-IT-0001"
    await env.db.execute("INSERT INTO fix_runs (run_id, group_id, role, status, started_at) VALUES (?1,1,'cause','ok',"
                         "'2026-01-01T00:00:00.000Z')", rid)
    await env.db.execute("INSERT INTO fix_tasks (code, group_id, kind, attempt, seq, day, test_path) "
                         "VALUES (?1,1,'fix',1,1,'2026-01-01','tests/fixes/test_fg1_1.py')", code)
    await spend(env, f"{rid}:0", 2_000_000)
    await spend(env, f"{rid}:est", 1_000_000)
    await spend(env, code, 1_999_999)
    await spend(env, "f" * 32 + ":0", 9_000_000)  # not a fix run
    await spend(env, code, 9_000_000, env.ctx.budget._day().replace(year=2025))  # not today
    assert await env.fx.spent_micro() == 4_999_999 and await env.fx.can_run("phupha") is None
    await spend(env, code, 1)
    assert await env.fx.can_run("phupha") == "budget"
    await env.tick()
    assert env.ad.calls == [] and (await env.group())["status"] == "new"


async def test_budget_inside_ceiling(env):
    await waiting(env)
    await env.ctx.settings.set("spend.daily_ceiling_cents", "100", "discord:1")
    await spend(env, "other", 1_000_000)
    env.ctx.budget._today = (None, 0)  # a raw row: read the day total again
    assert await env.fx.can_run("phupha") == "ceiling"
    await env.tick()
    assert env.ad.calls == [] and (await env.group())["status"] == "new"


async def test_triage_within_five_minutes(env):
    """Six new groups, each model run takes a full tick: all start inside 300 s of the fake clock."""
    await env.on()
    started = []

    async def slow():
        started.append(env.clock.t)
        env.clock.add(FX.TICK_S)
    env.ad.script = [[slow, *NOTICE] for _ in range(6)]
    first = env.clock.t
    for i in range(6):
        env.fx.on_signal(sig(event=f"e{i}.failed"))
    for _ in range(6):
        await env.tick()
        assert env.fx._wake.is_set()  # the next one does not wait for the 30 s tick
    assert len(started) == 6 and (started[-1] - first).total_seconds() < 300


async def test_triage_starts_on_the_running_loop(env):
    await env.on()
    env.ad.script = [NOTICE]
    await env.fx.start()
    env.fx.on_signal(sig())
    for _ in range(200):
        if (await env.group() or {}).get("status") == "settled":
            break
        await FX.asyncio.sleep(0.01)
    env.fx._task.cancel()
    assert (await env.group())["status"] == "settled"


async def test_triage_six_per_hour(env):
    await env.on()
    env.ad.script = [NOTICE] * 8
    for i in range(8):
        env.fx.on_signal(sig(event=f"e{i}.failed"))
    for _ in range(8):
        await env.tick()
    assert len(env.ad.calls) == 6
    env.clock.add(3599)
    await env.tick()
    assert len(env.ad.calls) == 6
    env.clock.add(2)
    await env.tick()
    await env.tick()
    assert len(env.ad.calls) == 8
