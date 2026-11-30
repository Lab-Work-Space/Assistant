import asyncio
import types
from datetime import timedelta

import discord
import pytest

from core.db.sqlite import open_database
from core.interfaces import TargetError
from tests.discord_fakes import ALLOWED
from tests.reminders import conftest as C
from tests.reminders.conftest import FRIEND, OWNER, T0, create, rows, tctx

DUE = T0 + timedelta(hours=3, minutes=30)  # 13:30 local = 06:30Z


async def mk(env, **a):
    r = await create(env, **a)
    assert r.ok, r.error
    return r


async def at_due(env, **kw):
    env.clock.now = DUE + timedelta(**kw)
    await env.svc.tick(env.clock())


def http(status):
    return discord.HTTPException(types.SimpleNamespace(status=status, reason=""), "x")


async def test_send_on_time_pings_and_defuses(env):
    r = await create(env, tctx(env, mention_ids=frozenset({FRIEND})), mentions=[str(FRIEND)],
                     text="@everyone <@999999999999999999> hi\n# big\n-# small")
    assert r.ok
    await at_due(env)
    sent = env.sinks.out
    assert len(sent) == 1
    m = sent[-1]
    assert m.kind == "thread" and m.target == ALLOWED and m.users == (OWNER, FRIEND)
    assert "@everyone" not in m.content and "<@9" not in m.content and "\\# big" in m.content and "\\-# small" in m.content and "late" not in m.content
    assert env.sinks.calls[-1] == ("thread", ALLOWED, OWNER)
    assert {x["status"] for x in await rows(env)} == {"done"}
    await at_due(env, minutes=5)
    assert len(env.sinks.out) == len(sent)  # delivered once


async def test_mentions_refiltered_at_delivery(env):
    await mk_mentions(env)
    del env.members[FRIEND]
    await at_due(env)
    assert env.sinks.out[0].users == (OWNER,)


async def mk_mentions(env):
    r = await create(env, tctx(env, mention_ids=frozenset({FRIEND})), mentions=[str(FRIEND)])
    assert r.ok


async def test_dm_target_no_pings(env):
    await mk(env, deliver="dm")
    await at_due(env)
    m = env.sinks.out[0]
    assert m.kind == "dm" and m.target == OWNER and m.users == () and "<@" not in m.content.split("\n")[0]


@pytest.mark.parametrize("late_s,state", [(90, "ontime"), (150, "late"), (23 * 3600 + 59 * 60, "late"), (24 * 3600 + 60, "missed")])
async def test_lateness(env, late_s, state):
    await mk(env)
    await at_due(env, seconds=late_s)
    (r,) = await rows(env)
    if state == "missed":
        assert r["status"] == "missed" and r["sent_count"] == 0
        (dm,) = env.sinks.out
        assert dm.kind == "dm" and dm.target == OWNER and dm.users == () and "RM-0001" in dm.content
    else:
        assert r["status"] == "done"
        assert ("late" in env.sinks.out[0].content) == (state == "late")


async def test_recurring_never_missed_and_one_dm_per_owner(env):
    await mk(env, repeat="daily")
    await mk(env, text="two")
    await mk(env, at="2026-12-01T13:31")
    await at_due(env, days=3)
    rs = await rows(env)
    assert rs[0]["status"] == "active" and rs[0]["last_error"] == "missed" and rs[0]["sent_count"] == 0
    assert rs[0]["next_at"] > "2026-12-04T03:00" and rs[1]["status"] == "missed"
    dms = [m for m in env.sinks.out if m.kind == "dm"]
    assert len(dms) == 1 and all(c in dms[0].content for c in ("RM-0001", "RM-0002", "RM-0003"))


async def test_retry_backoff_then_fail_or_advance(env):
    await mk(env)
    await mk(env, repeat="daily")
    env.sinks.fail = http(503)
    await at_due(env)
    a, b = await rows(env)
    assert a["status"] == "active" and a["try_at"] == "2026-12-01T06:31:00.000Z" and a["last_error"] == "http_503" and a["attempts"] == 1
    env.clock.advance(seconds=60)
    await env.svc.tick(env.clock())
    a = (await rows(env))[0]
    assert a["try_at"] == "2026-12-01T06:36:00.000Z" and a["attempts"] == 2
    env.clock.advance(seconds=300)
    await env.svc.tick(env.clock())
    a, b = await rows(env)
    assert a["status"] == "failed" and a["last_error"] == "http_503"
    assert b["status"] == "active" and b["attempts"] == 0 and b["next_at"] == "2026-12-02T06:30:00.000Z" and b["last_error"] == "http_503"
    assert not env.sinks.out


async def test_permanent_forbidden_ends_series(env):
    await mk(env, repeat="daily")
    env.sinks.fail = discord.Forbidden(types.SimpleNamespace(status=403, reason=""), "x")
    await at_due(env)
    r = (await rows(env))[0]
    assert r["status"] == "failed" and r["last_error"] == "forbidden"


async def test_target_not_allowed_retries_then_fails_even_recurring(env):  # G066-02b
    await mk(env, repeat="daily")
    env.sinks.target_error = TargetError("target_not_allowed")
    await at_due(env)
    r = (await rows(env))[0]
    assert r["status"] == "active" and r["last_error"] == "target_not_allowed"
    for s in (60, 300):
        env.clock.advance(seconds=s)
        await env.svc.tick(env.clock())
    r = (await rows(env))[0]
    assert r["status"] == "failed" and r["last_error"] == "target_not_allowed" and not env.sinks.out


async def test_outage_member_fetch_error_keeps_row(env):
    await mk(env)
    env.sinks.target_error = TargetError("target_not_allowed")  # gate.member() swallows an outage into this
    await at_due(env)
    r = (await rows(env))[0]
    assert r["status"] == "active" and r["try_at"] == "2026-12-01T06:31:00.000Z"
    env.sinks.target_error = None
    env.clock.advance(seconds=60)
    await env.svc.tick(env.clock())
    assert (await rows(env))[0]["status"] == "done" and len(env.sinks.out) == 1


async def test_not_ready_and_disabled_claim_nothing(env):
    await mk(env)
    env.app.intake.ready = False
    await at_due(env)
    assert (await rows(env))[0]["status"] == "active" and (await rows(env))[0]["attempts"] == 0
    env.app.intake.ready, env.app.intake.closed = True, True
    await env.svc.tick(env.clock())
    assert (await rows(env))[0]["attempts"] == 0
    env.app.intake.closed = False
    await C.set_setting(env.db, "reminders.enabled", "off")
    await env.svc.tick(env.clock())
    assert (await rows(env))[0]["attempts"] == 0 and not env.sinks.out


async def test_settings_channel_changed_after_create(env):  # G066-06
    await mk(env)
    env.cfg.settings_channel_id = ALLOWED
    await at_due(env)
    r = (await rows(env))[0]
    assert r["status"] == "failed" and r["last_error"] == "target_not_allowed" and not env.sinks.out and not env.sinks.calls


async def test_cancel_during_send_wins(env):
    await mk(env)

    async def hook(sink, content, users):
        assert await env.svc.cancel_row(1, f"discord:{OWNER}", OWNER) == 1
    env.sinks.hook = hook
    await at_due(env)
    r = (await rows(env))[0]
    assert r["status"] == "cancelled" and r["claim_token"] is None


async def test_cancel_after_claim_before_send(env):  # G066-03a
    await mk(env)
    await mk(env, text="second")

    async def hook(sink, content, users):
        env.sinks.hook = None
        await env.svc.cancel_row(2, f"discord:{OWNER}", OWNER)
    env.sinks.hook = hook
    await at_due(env)
    a, b = await rows(env)
    assert a["status"] == "done" and b["status"] == "cancelled" and len(env.sinks.out) == 1


async def test_lease_recovery_and_crash_loop(env):
    await mk(env)
    await mk(env, text="x")
    tok = "a" * 32
    await env.db.execute("UPDATE reminders SET status='sending', claim_token=?1, claimed_at=?2, attempts=1 WHERE id=1", tok,
                         "2026-12-01T06:29:00.000Z")
    await env.db.execute("UPDATE reminders SET status='sending', claim_token=?1, claimed_at=?2, attempts=3 WHERE id=2", tok,
                         "2026-12-01T06:29:00.000Z")
    await at_due(env)  # 06:30:00 -> lease (120 s) not yet expired
    assert [r["status"] for r in await rows(env)] == ["sending", "sending"]
    await at_due(env, seconds=70)  # 06:31:10 -> expired
    a, b = await rows(env)
    assert a["status"] == "done" and b["status"] == "failed" and len(env.sinks.out) == 1  # b: attempts reached 4, gave up


async def test_two_schedulers_one_db_disjoint(env, tmp_path):
    for i in range(6):
        await mk(env, text=f"t{i}")
    db2 = await open_database(env.db_path if hasattr(env, "db_path") else str(tmp_path / "data" / "emp.db"))
    e2 = C._build(db2, clock=env.clock)
    env.clock.now = DUE
    await asyncio.gather(env.svc.tick(DUE), e2.svc.tick(DUE))
    assert len(env.sinks.out) + len(e2.sinks.out) == 6
    await db2.close()


async def test_stale_claimer_skips_recovered_row(env, tmp_path):  # G066-03: each send < LEASE_S, the batch together > LEASE_S
    for i in range(3):
        await mk(env, text=f"t{i}")
    db2 = await open_database(str(tmp_path / "data" / "emp.db"))
    e2 = C._build(db2, clock=env.clock)
    n = {"sends": 0}

    async def slow(sink, content, users):
        n["sends"] += 1
        env.clock.advance(seconds=70)
        if n["sends"] == 2:  # the other process ticks while this batch is still running
            await e2.svc.tick(env.clock())
    env.sinks.hook = slow
    await at_due(env)
    texts = [m.content for m in env.sinks.out + e2.sinks.out]
    assert [sum(f"t{i}" in t for t in texts) for i in range(3)] == [1, 1, 1]
    assert [r["status"] for r in await rows(env)] == ["done"] * 3
    await db2.close()


async def test_lookup_failure_at_delivery_is_transient(env):
    await mk(env)
    del env.chans[ALLOWED]  # get_channel -> None, fetch_channel -> NotFound
    await at_due(env)
    r = (await rows(env))[0]
    assert r["status"] == "active" and r["last_error"] == "discord_not_found" and not env.sinks.out


async def test_crash_between_send_and_finalize_resends_once(env):
    await mk(env)
    await env.db.execute("UPDATE reminders SET status='sending', claim_token=?1, claimed_at=?2, attempts=1 WHERE id=1", "b" * 32,
                         "2026-12-01T06:30:00.000Z")
    await at_due(env, seconds=200)
    assert len(env.sinks.out) == 1 and (await rows(env))[0]["status"] == "done"


async def test_missed_notice_to_departed_owner_not_sent_and_logged(env):
    await mk(env)
    env.sinks.target_error = TargetError("target_not_allowed")
    await at_due(env, days=2)
    assert not env.sinks.out and env.log.events("reminder.missed_notice_failed")


async def test_approver_cancel_notice_and_purge(env):
    await env.svc.notify_cancelled(OWNER, 7)
    assert env.sinks.out[0].content == "RM-0007 was cancelled by an approver" and env.sinks.out[0].users == ()
    await mk(env)
    await env.svc.cancel_row(1, f"discord:{OWNER}", None)
    env.clock.advance(days=91)
    await env.svc.purge()
    assert await rows(env) == []


async def test_run_loop_logs_tick_failure_and_stop(env):
    async def boom(now):
        raise RuntimeError("SECRETMARKER")
    env.svc.tick = boom
    env.app.ready.set()
    env.svc._started = False
    env.svc.start()
    await asyncio.sleep(0.05)
    await env.svc.stop()
    (ev,) = env.log.events("reminder.tick_failed")
    assert ev == {"error": "RuntimeError"}
