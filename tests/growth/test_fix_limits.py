"""TASK-099 (spec 11, 18.2): limits of the fix pipeline."""
from datetime import timedelta

import pytest

from core.code.service import FixStart, GrowCtx, fix_stopped
from core.growth import fixes as FX
from tests.artifacts.envhelp import PS
from tests.code.test_code_service import e, remote  # noqa: F401  (fixtures)
from tests.code.test_fix_task import env as fix  # noqa: F401  (fixture: the runner with the real CodeService)
from tests.code.test_fix_review import BACK, OK, hub, proven, reviews, steps
from tests.code.test_fix_task import CAUSE, FIXED, writes
from tests.code.test_self_request import s  # noqa: F401  (fixtures)
from tests.growth.test_fix_after_merge import OURS, bad_fix, feed, gh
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


# ---- one fix (spec 3, 11.1): the real CodeService behind the runner
async def built(env):
    await env.job(env.worker())
    await env.step()


async def test_one_fix_at_a_time(fix):
    await fix.fault()
    await fix.fault("other.failed")
    await fix.start()
    await fix.start()
    assert (await fix.group(2))["status"] == "fault" and await fix.jobs() == 1 and len(fix.engine.reqs) == 1
    fix.s.disabled.add("qin")  # the reviews wait
    await built(fix)  # the slot stays held while the reviews wait
    await fix.start()
    assert (await fix.group(1))["status"] == "review" and (await fix.group(2))["status"] == "fault"
    await fix.db.execute("UPDATE fix_groups SET status='cause', cause='x' WHERE id=2")
    tek = GrowCtx(PS["tek"], "log_fix", None, "discord", None, 2, None)
    r = await fix.svc.start_fix(tek, {"target": "self", "goal": "Fix FG-2 attempt 1"}, FixStart(2))
    assert r.error == "code_refused:fix_busy" and await fix.jobs() == 1
    await fix.db.execute("UPDATE fix_groups SET status='parked', park_reason='cancelled' WHERE id=1")
    await fix.step()
    assert (await fix.group(2))["status"] == "building" and await fix.jobs() == 2


async def used(env, n, day="2027-01-10"):
    """`n` fixes of that local day, of an earlier group."""
    gid = await env.fault("old.failed")
    await env.db.execute("UPDATE fix_groups SET status='dismissed' WHERE id=?1", gid)
    for i in range(n):
        await env.db.execute("INSERT INTO fix_tasks (code, group_id, kind, attempt, seq, day, state, test_path) VALUES (?1,?2,'fix',1,?3,?4,"
                             "'done',?5)", f"CT-IT-{i + 1:04d}", gid, i + 1, day, f"tests/fixes/test_fg{gid}_{i + 1}.py")


async def test_sixth_fix_of_day_waits(fix):
    await used(fix, 5)
    await fix.fault()
    await fix.start()
    assert (await fix.group(2))["status"] == "fault" and fix.engine.reqs == [] and await fix.jobs() == 0
    await fix.db.execute("UPDATE fix_groups SET status='cause', cause='x' WHERE id=2")  # a cause from before: the request refuses
    await fix.step()
    g = await fix.group(2)
    assert (g["status"], g["attempts"]) == ("cause", 0) and g["next_at"] == "2027-01-10T03:30:00.000Z" and await fix.jobs() == 0
    fix.clock.t += timedelta(days=1)  # the local day of app_timezone is the next one
    await fix.step()
    assert (await fix.group(2))["status"] == "building" and await fix.jobs() == 1


async def test_day_count_survives_restart(fix):
    await used(fix, 4)
    await fix.fault()
    await fix.start()
    await built(fix)
    await fix.db.execute("UPDATE fix_groups SET status='dismissed' WHERE id=2")
    fix.fx = fix.service()
    await fix.fault("third.failed")
    await fix.start()
    assert (await fix.group(3))["status"] == "fault" and await fix.jobs() == 1


async def test_second_attempt_then_parked(fix):
    await fix.fault()
    await fix.start()
    await fix.job(fix.worker(test=None))
    await fix.step()
    g = await fix.group()
    assert (g["status"], g["attempts"]) == ("cause", 1) and len(fix.engine.reqs) == 2  # Tek looks again, with the error
    assert "previous attempt failed: fix_test_missing" in fix.engine.reqs[1].text
    await fix.start()
    assert [(t["attempt"], t["seq"], t["state"]) for t in await fix.tasks()] == [(1, 1, "failed"), (2, 2, "open")]
    await fix.job(fix.worker(test=None))
    await fix.step()
    g = await fix.group()
    assert (g["status"], g["park_reason"], g["attempts"]) == ("parked", "attempts_used", 2)
    assert [p["ping"] for p in await fix.posts("1:parked:%")] == [1]
    await fix.start()
    assert await fix.jobs() == 2 and len(fix.engine.reqs) == 2


async def test_one_send_back_per_reviewer(fix):
    """Qew and Anan may each send back once; a reviewer's second return parks, whoever else has not used theirs."""
    h = hub(fix)
    await proven(fix, BACK, OK)
    await steps(fix, 3)
    await fix.job(writes({"core/tasks/ports.py": FIXED + "# two\n"}))
    fix.engine.script = [OK, BACK]  # Anan's first return still reworks
    await steps(fix, 3)
    (t,) = await fix.tasks()
    assert ((await fix.group())["status"], t["qa_back"], t["sec_back"]) == ("building", 1, 1)
    await fix.job(writes({"core/tasks/ports.py": FIXED + "# three\n"}))
    fix.engine.script = [OK, BACK]
    await steps(fix, 4)
    g = await fix.group()
    assert (g["status"], g["park_reason"], g["attempts"]) == ("parked", "rejected", 1)
    assert await fix.jobs() == 3 and len(reviews(fix)) == 6 and h.calls == []
    assert [p["ping"] for p in await fix.posts("1:parked:%")] == [1]


async def test_two_founder_prs_block_the_next(fix):
    h = hub(fix)
    for i, event in enumerate(("add.failed", "sum.failed"), 1):
        fix.engine.script = [CAUSE, OK, OK]
        await fix.fault(event)
        await fix.start()
        await fix.job(fix.worker())
        await steps(fix, 4)
        g = await fix.group(i)
        assert (g["status"], g["code"]) == ("pr", f"CT-DEV-000{i}")
    third = await fix.fault("max.failed")
    await steps(fix, 3)
    assert len(h.of("POST")) == 2 and await fix.jobs() == 2 and (await fix.group(third))["status"] == "fault"
    await fix.db.execute("UPDATE fix_groups SET status='parked', park_reason='pr_closed' WHERE id=1")  # one is settled
    await fix.start()
    assert (await fix.group(third))["status"] == "building"


# ---- the windows of the watch (spec 10.2), both ends on the fake clock, the same after a restart
async def fix_live(env, at):
    """A live fix of group `add.failed`, deployed at `at`."""
    gid, _, _ = await bad_fix(env, {"core/tasks/a.py": f"A = {await env.db.fetchval('SELECT count(*) FROM fix_groups') + 2}\n"}, at=at)
    return gid


@pytest.mark.parametrize("restart", [False, True])
@pytest.mark.parametrize("offset,want", [
    (-timedelta(milliseconds=1), "live"), (timedelta(0), "parked"), (timedelta(days=7) - timedelta(milliseconds=1), "parked"),
    (timedelta(days=7), "parked"), (timedelta(days=7, milliseconds=1), "new")])
async def test_recurrence_seven_days_inside_and_outside(fix, offset, want, restart):
    gh(fix)
    dep = fix.clock.t
    await fix_live(fix, dep)
    await fix.set("fixes.enabled", "off")  # the watch runs all the same; nothing else moves the group
    fix.clock.t = dep + timedelta(days=8)  # only the time of the signal counts
    if restart:
        fix.fx = fix.service()
    await feed(fix, at=dep + offset)
    g = await fix.group()
    assert g["status"] == want and await fix_stopped(fix.db) == (want == "parked")
    assert g["attempts"] == (0 if want == "new" else 1)  # inside 7 days it never opens for a new attempt


@pytest.mark.parametrize("restart", [False, True])
@pytest.mark.parametrize("offset,stops", [
    (-timedelta(milliseconds=1), False), (timedelta(0), True), (timedelta(minutes=30) - timedelta(milliseconds=1), True),
    (timedelta(minutes=30), True), (timedelta(minutes=30, milliseconds=1), False)])
async def test_new_error_thirty_minutes_inside_and_outside(fix, offset, stops, restart):
    gh(fix)
    dep = fix.clock.t
    await fix_live(fix, dep)
    fix.clock.t = dep + timedelta(hours=2)
    if restart:
        fix.fx = fix.service()
    await feed(fix, "other.failed", at=dep + offset, frames=OURS)
    assert await fix_stopped(fix.db) == stops and (await fix.group())["status"] == ("parked" if stops else "live")


async def test_fix_loop_stops(fix):
    """Anti-goal 3: a bad fix starts no further fix, also after its group is retried, until a Founder resumes."""
    gh(fix)
    await fix_live(fix, fix.clock.t)
    await feed(fix)
    await fix.fault("third.failed")
    fix.clock.t += timedelta(days=1)
    await steps(fix, 3)
    assert await fix.jobs() == 0 and (await fix.group(2))["status"] == "fault"
    await fix.fx.resume("discord:1")
    await steps(fix, 2)
    assert await fix.jobs() == 1
