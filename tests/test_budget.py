import types
from datetime import date

import pytest

from core.budget import guard as G, repo
from core.budget.ext import init
from core.interfaces import NoopBudgetGuard, Usage, require_real_budget


class Log:
    def __init__(self):
        self.rows = []

    def write_log(self, system, event, level="INFO", **f):
        self.rows.append((event, level, f))


def mkctx(db=None):
    cfg = types.SimpleNamespace(app_timezone="Asia/Bangkok")
    return types.SimpleNamespace(config=cfg, log=Log(), db=db, personas=None, providers={"google": object()},
                                 budget=NoopBudgetGuard(), loopguard=None)


@pytest.fixture
def mem(monkeypatch):
    """In-memory repo so costs are tested without a DB."""
    s = {"rows": [], "fail": False}

    async def insert(pool, *a):
        if s["fail"]:
            raise RuntimeError("db down")
        s["rows"].append(a)

    monkeypatch.setattr(repo, "insert_usage", insert)
    return s


async def test_record_failure_logged_and_still_in_window(mem):
    ctx = mkctx()
    g = G.Guard(ctx)
    mem["fail"] = True
    await g.record("praw", "google", "gemini-3.8-flash", Usage(1000, 1000), "chat")  # no raise
    ev, lvl, f = ctx.log.rows[0]
    assert (ev, lvl) == ("budget.record_failed", "ERROR") and f["cost_micro_usd"] == 9000  # 1000*1.5 + 1000*7.5
    assert g.recent_micro(600) == 9000  # the failed insert still counts for the loop breaker


async def test_no_level_or_limit_interface():
    g = G.Guard(mkctx())
    for n in ("level", "set_limit", "notifier", "_notice"):
        assert not hasattr(g, n)
    assert not hasattr(NoopBudgetGuard(), "level") and not hasattr(NoopBudgetGuard(), "set_limit")
    for n in ("limit", "first_notice", "upsert_limit"):
        assert not hasattr(repo, n)


async def test_image_tts_stt_cost(mem):
    g = G.Guard(mkctx())
    await g.record("praw", "google", "img", Usage(), "image", units=1, ref="r")
    assert mem["rows"][0][8] == 67_000 and mem["rows"][0][7] == 1
    await g.record("praw", "google", "tts", Usage(), "tts", units=1000)
    assert mem["rows"][1][8] == 30_000
    assert g.recent_micro(600) == 97_000


async def test_unknown_model_charged_max_and_warned_once(mem):
    ctx = mkctx()
    g = G.Guard(ctx)
    await g.record("praw", "x", "mystery", Usage(1_000_000, 0), "chat")
    await g.record("praw", "x", "mystery", Usage(0, 0), "chat")
    assert mem["rows"][0][8] == max(p[0] for p in __import__("core.budget.prices", fromlist=["TOKEN"]).TOKEN.values())
    assert [r[0] for r in ctx.log.rows].count("budget.unknown_model") == 1


async def test_aborted_stream_estimate_row(mem):
    g = G.Guard(mkctx())
    await g.record("praw", "google", "gemini-3.8-flash", Usage(50, 3), "chat", ref="run:est")
    assert mem["rows"][0][-1] == "run:est" and mem["rows"][0][8] > 0


def test_ext_replaces_noop_and_adds_loopguard():
    ctx = mkctx()
    with pytest.raises(RuntimeError, match="budget_guard_missing"):
        require_real_budget(ctx)
    init(ctx)
    assert isinstance(ctx.budget, G.Guard) and ctx.loopguard is not None
    require_real_budget(ctx)


# ---- real SQLite (temp file at head) ----
async def test_db_roundtrip(db):
    g = G.Guard(mkctx(db))
    await g.record("praw", "google", "gemini-3.8-flash", Usage(0, 108_000), "chat", ref="a")  # 810_000
    await g.record("praw", "google", "img", Usage(), "image", units=5, ref="c")  # +335_000
    assert await repo.spent(db, "praw", g._day()) == 1_145_000 and g.recent_micro(600) == 1_145_000
    assert await repo.spent(db, "praw", date(2000, 1, 1)) == 0


async def test_unit_price_key_strips_provider_prefix(db):
    from types import SimpleNamespace as NS
    from core.budget import prices
    g = G.Guard(NS(config=NS(app_timezone="UTC"), log=NS(write_log=lambda *a, **k: None), db=db))
    assert g._cost("google/gemini-3.8-flash-tts", Usage(), "tts", 10) == 10 * prices.UNIT["tts"]["gemini-3.8-flash-tts"]
    assert g._cost("google/gemini-3.8-flash", Usage(), "stt", 3) == 3 * prices.UNIT["stt"]["gemini-3.8-flash"]
    assert g._cost("gemini-3.8-flash-tts", Usage(), "tts", 1) == 30 and not g._warned
