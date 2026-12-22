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


async def test_held_lock_tick_returns_without_claiming(db):
    r, ctx = mk(db, at=0)
    r._n = 4  # the next tick would reconcile
    async with r._lock:
        await asyncio.wait_for(r.tick(), 1)  # without the lock check this would deadlock
    assert r.calls == [] and ctx.gaps.rec == [] and r._n == 4 and await row(db) == []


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


# ---- T89-28: run_once (#22, #41, #42, RF-21)
import sys

from core.growth import selfgrow as S
from core.growth.gaps import GapService
from tests.growth.test_gaps import gap


class Engine:
    def __init__(self, ok=True, run_id=None):
        self.ok, self.run_id, self.reqs = ok, run_id, []

    async def run(self, req):
        self.reqs.append(req)
        return types.SimpleNamespace(ok=self.ok, run_id=self.run_id)


class Posts(Gaps):
    async def _post(self, cid, pid, text):
        self.posted = (cid, pid, text)


def mkrun(db, monkeypatch, engine=None, bot=True, loopguard=None, gaps=None):
    monkeypatch.setattr(sys, "platform", "linux")
    praw = types.SimpleNamespace(id="praw")
    sinks = types.SimpleNamespace(for_channel=lambda ch, p: ("sink", ch, p))
    ctx = types.SimpleNamespace(
        db=db, log=Log(), gaps=gaps or Posts(), engine=engine or Engine(), sinks=sinks, loopguard=loopguard,
        personas=types.SimpleNamespace(get=lambda i: praw), bot=types.SimpleNamespace(get_channel=lambda c: "HQ" if bot else None),
        config=types.SimpleNamespace(approval_channel_id=2, discord_guild_id=1))
    r = GrowRunner(ctx)

    async def elig():
        return True

    r._eligible = elig
    return r, ctx


async def test_run_once_exact_request(db, monkeypatch):
    r, ctx = mkrun(db, monkeypatch, Engine(run_id="a" * 32))
    assert await r.run_once(DAY) == ("done", "ok", "a" * 32)
    q = ctx.engine.reqs[0]
    assert (q.agent_id, q.trigger, q.guild_id, q.channel_id, q.thread_id, q.human_user_id, q.human_actor, q.origin, q.text) == (
        "praw", "self_grow", 1, 2, None, None, None, "discord", "Start today's grow run.")
    assert q.tools_override == ("gap_list", "gap_group", "code_task") and q.system_extra == S.PROMPT.read_text()
    assert q.sink == ("sink", "HQ", ctx.personas.get("praw"))


@pytest.mark.parametrize("rid", ["A" * 32, 12345, "a" * 31, None])
async def test_run_id_dropped(db, monkeypatch, rid):
    r, _ = mkrun(db, monkeypatch, Engine(run_id=rid))
    assert await r.run_once(DAY) == ("done", "ok", None)


async def test_run_once_no_run_id_attr_and_engine_error(db, monkeypatch):
    r, ctx = mkrun(db, monkeypatch)

    async def run(req):
        return types.SimpleNamespace(ok=False)

    ctx.engine.run = run
    assert await r.run_once(DAY) == ("failed", "engine_error", None)


async def test_run_once_guards(db, monkeypatch):
    r, ctx = mkrun(db, monkeypatch, loopguard=types.SimpleNamespace(global_rule="x"))
    assert await r.run_once(DAY) == ("skipped", "paused", None)
    r, ctx = mkrun(db, monkeypatch, bot=False)
    assert await r.run_once(DAY) == ("failed", "hq_unavailable", None)
    r, ctx = mkrun(db, monkeypatch)
    ctx.engine = None
    assert await r.run_once(DAY) == ("failed", "not_configured", None)
    r, ctx = mkrun(db, monkeypatch)
    monkeypatch.setattr(sys, "platform", "darwin")
    assert await r.run_once(DAY) == ("skipped", "not_configured", None) and ctx.engine.reqs == []


async def test_prompt_missing(db, monkeypatch, tmp_path):
    r, ctx = mkrun(db, monkeypatch)
    monkeypatch.setattr(S, "PROMPT", tmp_path / "none.md")
    assert await r.run_once(DAY) == ("failed", "prompt_missing", None)
    assert any(e["event"] == "growth.self_grow.prompt_missing" and e["level"] == "ERROR" for e in ctx.log.recs)
    assert ctx.engine.reqs == []


async def test_run_once_nothing_no_engine(db, monkeypatch):
    r, ctx = mkrun(db, monkeypatch, gaps=GapService(types.SimpleNamespace(db=db, log=Log(), config=None, approver_policy=None)))
    del r._eligible  # real eligibility on an empty DB
    assert await r.run_once(DAY) == ("skipped", "nothing", None) and ctx.engine.reqs == []
    await gap(db, None)  # one ungrouped agent gap
    assert await r._eligible() is True
    await db.execute("UPDATE gaps SET kind='access'")
    assert await r._eligible() is False


async def test_g3_footer_lists_codes(db, monkeypatch):
    gid = await db.fetchval("INSERT INTO gap_groups (slug,kind,status) VALUES ('pdf-csv','tool','open') RETURNING id")
    for c in ("CT-HQ-0002", "CT-HQ-0001"):
        await db.execute("INSERT INTO gap_tasks (code, group_id, origin, day, gap_ids) VALUES (?1,?2,'self_grow',?3,'[1]')", c, gid, DAY)
    r, ctx = mkrun(db, monkeypatch)
    await r.run_once(DAY)
    cid, pid, text = ctx.gaps.posted
    assert (cid, pid) == (2, "praw") and f"started 2 task(s): CT-HQ-0001, CT-HQ-0002. Open access gaps: 0." in text and "รอบพัฒนาตัวเอง" in text
