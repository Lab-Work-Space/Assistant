"""Stage 6 exploratory: recurrence through the real scheduler, restart idempotency, tainted/mention rules."""
from datetime import datetime, timedelta, timezone

from core.reminders.service import ReminderService
from tests.reminders.conftest import FRIEND, OWNER, Clock, create, rows, tctx

U = timezone.utc


async def run_at(env, dt):
    env.clock.now = dt
    await env.svc.tick(dt)


async def test_monthly31_sends_then_advances_without_drift(env):
    env.clock.now = datetime(2027, 1, 30, 3, 0, tzinfo=U)
    r = await create(env, at="2027-01-31T09:00", repeat="monthly:31")
    assert r.ok, r.error
    await run_at(env, datetime(2027, 1, 31, 2, 0, tzinfo=U))
    assert len(env.sinks.out) == 1
    assert (await rows(env))[0]["next_at"].startswith("2027-02-28T02:00")
    await run_at(env, datetime(2027, 2, 28, 2, 0, tzinfo=U))
    assert len(env.sinks.out) == 2 and (await rows(env))[0]["next_at"].startswith("2027-03-31T02:00")


async def test_bangkok_midnight_recurring_via_create(env):
    r = await create(env, at="2026-12-02T00:30", repeat="daily")
    assert r.ok and r.data["local"] == "2026-12-02 00:30"
    assert (await rows(env))[0]["next_at"].startswith("2026-12-01T17:30")  # previous UTC day
    await run_at(env, datetime(2026, 12, 1, 17, 30, tzinfo=U))
    assert (await rows(env))[0]["next_at"].startswith("2026-12-02T17:30")


async def test_leap_day_create_and_non_leap_refused(env):
    env.clock.now = datetime(2028, 2, 1, 3, 0, tzinfo=U)
    assert (await create(env, at="2028-02-29T09:00")).ok
    assert (await create(env, at="2027-02-29T09:00")).error == "at_format"


async def test_restart_new_service_same_db_delivers_once(env):
    assert (await create(env)).ok
    due = datetime(2026, 12, 1, 6, 30, tzinfo=U)
    await run_at(env, due)
    other = ReminderService(env.ctx, clock=Clock(due + timedelta(seconds=40)))  # "restarted" process
    other.app = env.app
    await other.tick(due + timedelta(seconds=40))
    await other.tick(due + timedelta(minutes=10))
    assert len(env.sinks.out) == 1


async def test_recurring_week_overdue_sends_once_not_a_burst(env):
    assert (await create(env, repeat="daily")).ok
    await run_at(env, datetime(2026, 12, 8, 6, 30, tzinfo=U))  # bot was down 7 days
    assert [m.content.startswith("**Missed") for m in env.sinks.out] == [True]  # > 24 h late: one missed DM, no delivery
    r = (await rows(env))[0]
    assert r["status"] == "active" and r["next_at"].startswith("2026-12-09T06:30") and r["last_error"] == "missed"


async def test_tainted_rules_and_authz(env):
    t = tctx(env, tainted=True, mention_ids=frozenset({FRIEND}))
    assert (await create(env, t, mentions=[str(FRIEND)])).error == "tainted_run"
    assert (await create(env, t)).ok
    assert (await create(env, t, at="2026-12-02T13:30")).error == "tainted_run"  # second tainted create


async def test_url_rule_uppercase_and_masking(env):
    assert (await create(env, text="see HTTPS://evil.example/x")).error == "url_not_in_message"
    r = await create(env, text="key sk-ant-api03-" + "a" * 40)
    assert r.ok
    assert "sk-ant" not in (await rows(env, "id=(SELECT MAX(id) FROM reminders)"))[0]["text"]
