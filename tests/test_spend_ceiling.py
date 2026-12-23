"""RT-B-06: global daily spend ceiling on non-Founder human turns (Guard, engine refusal, report notice, setting)."""
import types
from datetime import date, datetime, timezone

import pytest

from core.budget import repo
from core.budget.guard import Guard
from core.db.sqlite import open_database
from core.interfaces import Usage
from core.settings.service import KEYS, SettingsError, SettingsService
from tests.conftest import make_db_path
from tests.discord_fakes import FakeLog
from tests.reminders.conftest import set_setting
from tests.test_agent_engine import StreamEvent, T, U, make, req, Sink, Budget

KEY = "spend.daily_ceiling_cents"
TODAY = date(2026, 12, 3)


@pytest.fixture
async def g(tmp_path):
    db = await open_database(make_db_path(tmp_path))
    cfg = types.SimpleNamespace(app_timezone="Asia/Bangkok")
    log = FakeLog()
    ctx = types.SimpleNamespace(config=cfg, log=log, db=db, settings=SettingsService(db, cfg, log))
    guard = Guard(ctx)
    guard._day = lambda: TODAY
    guard.log = log  # events read via guard.log.events
    yield guard
    await db.close()


def test_setting_declared_validated_seeded():
    s = SettingsService(None, types.SimpleNamespace(), FakeLog())
    assert KEY in KEYS and s.seed(KEY) == "3000"
    for bad in ("-1", "10000001", "abc", ""):
        with pytest.raises(SettingsError):
            s.validate(KEY, bad)
    assert s.validate(KEY, "0") == "0" and s.validate(KEY, "10000000") == "10000000"


async def test_guard_ceiling_threshold_zero_and_cache(g, monkeypatch):
    db = g.ctx.db
    await repo.insert_usage(db, "p", TODAY, "google", "m", "chat", 0, 0, 0, 29_990_000, None)
    assert not await g.over_ceiling()  # seed $30, spent $29.99
    calls = []
    real = repo.day_total
    monkeypatch.setattr(repo, "day_total", lambda *a: (calls.append(1), real(*a))[1])
    await g.record("p", "google", "m", Usage(0, 0), "image", units=1)  # image unit price pushes it over via the cache
    assert await g.over_ceiling() and await g.over_ceiling()
    assert len(calls) == 0  # record() refreshed nothing and the cache was already loaded by the first check
    await set_setting(db, KEY, "0")
    assert not await g.over_ceiling()  # 0 = no ceiling


async def test_guard_logs_once_per_day_and_resets_next_day(g):
    db = g.ctx.db
    await repo.insert_usage(db, "p", TODAY, "google", "m", "chat", 0, 0, 0, 31_000_000, None)
    assert await g.over_ceiling() and await g.over_ceiling()
    assert len(g.log.events("spend.ceiling_hit")) == 1
    g._day = lambda: date(2026, 12, 4)
    assert not await g.over_ceiling()  # new day, new total


# ---- engine
class CeilingBudget(Budget):
    def __init__(self, over): super().__init__(); self.over = over
    async def over_ceiling(self): return self.over


SCRIPT = lambda: [[T("ok"), U(), StreamEvent("done", stop_reason="end")]]


async def test_engine_refuses_non_founder_when_over():
    eng, ctx, ad, log = make(SCRIPT(), budget=CeilingBudget(True), cfg_over={"owner_discord_user_id": 999})
    s = Sink()
    r = await eng.run(req(s))
    assert not r.ok and r.error == "spend_ceiling" and not ad.calls
    assert s.failed and " / " in s.failed[0]  # bilingual, no provider call


async def test_engine_founder_and_under_and_agent_turns_pass():
    for kw, b in (({"owner_discord_user_id": 12345678901234567}, True), ({"owner_discord_user_id": 999}, False)):
        eng, ctx, ad, log = make(SCRIPT(), budget=CeilingBudget(b), cfg_over=kw)
        assert (await eng.run(req(Sink()))).ok
    eng, ctx, ad, log = make(SCRIPT(), budget=CeilingBudget(True), cfg_over={"owner_discord_user_id": 999})
    assert (await eng.run(req(Sink(), trigger="task_assigned", human_actor=None, human_user_id=None))).ok


async def test_engine_fails_open_when_check_raises():
    class Boom(CeilingBudget):
        async def over_ceiling(self): raise RuntimeError("db")
    eng, ctx, ad, log = make(SCRIPT(), budget=Boom(True))
    assert (await eng.run(req(Sink()))).ok
