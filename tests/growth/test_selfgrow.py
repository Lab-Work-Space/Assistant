"""TASK-089 T89-27: GrowRunner scheduler (#40, RF-20). Fake gaps/settings, real DB."""
import asyncio
import types
from datetime import datetime

import pytest

from core.growth.selfgrow import GrowRunner
from tests.growth.test_gaps import Log

DAY = "2026-12-21"


class Gaps:
    def __init__(self, on=True):
        self.on, self.rec = on, []

    async def _on(self):
        return self.on

    async def reconcile(self, daily=False):
        self.rec.append(daily)


def mk(db, hour=3, at=3, tz="Asia/Bangkok", gaps=None):
    ctx = types.SimpleNamespace(db=db, log=Log(), gaps=gaps or Gaps(), config=types.SimpleNamespace(app_timezone=tz),
                                settings=types.SimpleNamespace(_int=None))

    async def _int(k):
        return hour

    ctx.settings._int = _int
    r = GrowRunner(ctx)
    r.clock = lambda tz: datetime(2026, 12, 21, at, 0, tzinfo=tz)
    r.calls = []

    async def run_once(day):
        r.calls.append(day)
        return "done", "ok", None

    r.run_once = run_once
    return r, ctx


async def row(db):
    return await db.fetch("SELECT day, status, reason FROM grow_runs")


async def test_before_hour_nothing_at_hour_once(db):
    r, _ = mk(db, hour=3, at=2)
    await r.tick()
    assert r.calls == [] and await row(db) == []
    r.clock = lambda tz: datetime(2026, 12, 21, 3, 0, tzinfo=tz)
    await r.tick()
    await r.tick()
    assert r.calls == [DAY]
    assert [(x["status"], x["reason"]) for x in await row(db)] == [("done", "ok")]


async def test_restart_same_day_and_no_backfill(db):
    r, ctx = mk(db)
    await db.execute("INSERT INTO grow_runs (day, status, finished_at) VALUES ('2026-12-20','done',strftime('%Y-%m-%dT%H:%M:%fZ','now'))")
    await r.tick()
    r2 = GrowRunner(ctx)
    r2.clock, r2.run_once = r.clock, r.run_once
    await r2.start()
    r2._task.cancel()
    await r2.tick()
    assert r.calls == [DAY]  # claimed once, the earlier day is never re-run


async def test_switch_off_no_claim_then_on(db):
    g = Gaps(on=False)
    r, _ = mk(db, gaps=g)
    await r.tick()
    assert r.calls == [] and await row(db) == []
    g.on = True
    await r.tick()
    assert r.calls == [DAY]


async def test_running_becomes_interrupted(db):
    await db.execute("INSERT INTO grow_runs (day) VALUES ('2026-12-20')")
    r, _ = mk(db)
    await r.start()
    r._task.cancel()
    x = (await row(db))[0]
    assert (x["status"], x["reason"]) == ("failed", "interrupted")


async def test_concurrent_ticks_one_run(db):
    r, _ = mk(db)

    async def slow(day):
        r.calls.append(day)
        await asyncio.sleep(0.05)
        return "done", "ok", None

    r.run_once = slow
    await asyncio.gather(r.tick(), r.tick(), r.tick())
    assert r.calls == [DAY]


async def test_run_once_exception_failed_run_failed(db):
    r, ctx = mk(db)

    async def boom(day):
        raise RuntimeError("x")

    r.run_once = boom
    await r.tick()
    x = (await row(db))[0]
    assert (x["status"], x["reason"]) == ("failed", "run_failed")
    assert any(e["event"] == "growth.self_grow.run_failed" and e["level"] == "ERROR" for e in ctx.log.recs)
    assert ctx.gaps.rec == [True]  # daily reconcile still runs


async def test_reconcile_every_fifth_tick(db):
    r, ctx = mk(db, at=0, hour=23)
    for _ in range(10):
        await r.tick()
    assert ctx.gaps.rec == [False, False]


@pytest.mark.parametrize("bad", [-1, 24, 99])
async def test_bad_hour_fallback(db, bad):
    r, ctx = mk(db, hour=bad, at=2)
    await r.tick()
    assert r.calls == [] and any(e["event"] == "growth.self_grow.bad_hour" and e["level"] == "WARNING" for e in ctx.log.recs)
    r.clock = lambda tz: datetime(2026, 12, 21, 3, 0, tzinfo=tz)
    await r.tick()
    assert r.calls == [DAY]


async def test_bad_timezone_logged_not_fatal(db, monkeypatch):
    import core.growth.selfgrow as S
    monkeypatch.setattr(S, "TICK_S", 0)
    r, ctx = mk(db, tz="Nope/Zone")
    r.clock = lambda tz: datetime.now()
    r._task = asyncio.ensure_future(r._loop())
    await asyncio.sleep(0.05)
    assert not r._task.done()
    r._task.cancel()
    assert any(e["event"] == "growth.self_grow.tick_failed" for e in ctx.log.recs)
