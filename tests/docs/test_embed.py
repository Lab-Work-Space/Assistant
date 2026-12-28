"""T100-05: embedding calls, their cost record and the budget gates (spec 7, G1T100-03 and 11). No live call."""
import asyncio
import json
import math
import types
from datetime import date

import pytest
from google import genai

from core.budget import prices
from core.budget.guard import Guard
from core.db.sqlite import open_database
from core.docs import embed
from core.interfaces import ProviderError, Usage
from core.provider.google.adapter import GoogleAdapter
from core.settings.service import SettingsService
from tests.conftest import make_db_path
from tests.discord_fakes import FakeLog
from tests.reminders.conftest import set_setting

TODAY = date(2026, 12, 27)
VEC = [0.5] * 768


class Provider:
    def __init__(self, fail=()):
        self.texts, self.fail = [], list(fail)

    async def embed(self, text, *, model, dims=768, timeout_s=10.0):
        self.texts.append(text)
        assert (model, dims) == ("gemini-embedding-2", 768)
        if self.fail and (err := self.fail.pop(0)):
            raise err
        return VEC


class Budget:
    def __init__(self, over=False):
        self.over, self.shares, self.recs = over, [], []

    async def over_ceiling(self, share=1.0):
        self.shares.append(share)
        return self.over

    async def record(self, *a, **k):
        self.recs.append((a, k))


def make_ctx(paid=True, provider=None, budget=None, pause=None):
    p = provider or Provider()
    return types.SimpleNamespace(config=types.SimpleNamespace(gemini_paid_tier_confirmed=paid),
                                 providers={"google": p}, budget=budget or Budget(),
                                 loopguard=types.SimpleNamespace(global_rule=pause)), p


PART = ("Title", "A > B", "body")


async def test_embed_one_content_per_call(monkeypatch):
    client = genai.Client(api_key="fake")
    sent = []

    async def request(method, path, body, http_options=None):
        sent.append((path, body, http_options))
        return types.SimpleNamespace(headers={}, body=json.dumps({"embeddings": [{"values": VEC}]}))

    monkeypatch.setattr(client._api_client, "async_request", request)  # the real SDK builds the request
    assert await GoogleAdapter(client=client).embed("ข้อความ, a: b", model=embed.MODEL) == VEC
    (path, body, opts), = sent
    assert path.startswith("models/gemini-embedding-2:batchEmbedContents")
    one, = body["requests"]
    assert one["content"]["parts"] == [{"text": "ข้อความ, a: b"}] and one["outputDimensionality"] == 768
    assert "taskType" not in one and opts.timeout == 10_000


def test_embed_prefixes():
    assert embed.doc_text("T", "A > B", "x") == "title: T > A > B | text: x"
    assert embed.query_text("how") == "task: search result | query: how"


@pytest.mark.parametrize("values", [None, [], [0.1] * 767, [math.nan] * 768, [math.inf] * 768, [0.0] * 768, "two"])
async def test_embed_bad_reply(values):
    one = types.SimpleNamespace(values=values)
    rows = [types.SimpleNamespace(values=VEC)] * 2 if values == "two" else [one]

    async def call(**kw):
        return types.SimpleNamespace(embeddings=rows)

    client = types.SimpleNamespace(aio=types.SimpleNamespace(models=types.SimpleNamespace(embed_content=call)))
    with pytest.raises(ProviderError) as e:
        await GoogleAdapter(client=client).embed("t", model=embed.MODEL)
    assert (e.value.code, e.value.retryable) == ("unavailable", True)


async def test_adapter_maps_errors_and_timeout(monkeypatch):
    async def boom(**kw):
        raise RuntimeError("net")

    client = types.SimpleNamespace(aio=types.SimpleNamespace(models=types.SimpleNamespace(embed_content=boom)))
    with pytest.raises(ProviderError) as e:
        await GoogleAdapter(client=client).embed("t", model=embed.MODEL)
    assert e.value.code == "unavailable"

    async def slow(*a, **k):
        raise asyncio.TimeoutError

    client.aio.models.embed_content = slow
    with pytest.raises(ProviderError) as e:
        await GoogleAdapter(client=client).embed("t", model=embed.MODEL)
    assert (e.value.code, e.value.retryable) == ("timeout", True)


async def test_embed_input_too_long_not_sent():
    ctx, p = make_ctx()
    largest = ("ก" * 120, "ก" * 233, "ก" * 2333)  # spec 13 limits of title, heading path and part in Thai
    exact = ("", "", "a" * (embed.MAX_BYTES - len(embed.doc_text("", "", "").encode())))
    over = ("", "", exact[2] + "a")
    res = await embed.embed_parts(ctx, [largest, exact, over], "D1v1", vectors=True)
    assert res[0][0] == VEC and res[1][0] == VEC and res[2].code == "input_too_long"
    assert len(p.texts) == 2 and len(ctx.budget.recs) == 2 and len(p.texts[1].encode()) == 8191


async def test_build_record_and_cost():
    ctx, p = make_ctx()
    (values, cost), = await embed.embed_parts(ctx, [PART], "D3v12", vectors=True)
    tokens = math.ceil(len(p.texts[0].encode()) / 3)
    assert cost == math.ceil(tokens * 200_000 / 1_000_000)
    assert ctx.budget.recs == [(("_docs", "google", embed.MODEL, Usage(tokens, 0), "note"), {"ref": "D3v12"})]
    with pytest.raises(ValueError):
        await embed.embed_parts(ctx, [PART] * 5, "D3v12", vectors=True)


def test_spend_cap():
    assert embed.spend_cap_micro(100) == 10_000
    assert embed.spend_cap_micro(1_000_000) == 600_000


async def test_no_call_without_paid_tier():
    for kw in ({"paid": False}, {"budget": Budget(over=True)}):
        ctx, p = make_ctx(**kw)
        assert await embed.embed_parts(ctx, [PART], "D1v1", vectors=True) is None
        assert await embed.query_vectors(ctx, ["q"], "bass", vectors=True) is None
        assert not p.texts and not ctx.budget.recs
    ctx, p = make_ctx()
    ctx.providers = {}
    assert await embed.query_vectors(ctx, ["q"], "bass", vectors=True) is None
    ctx, p = make_ctx()  # a words-only source, or a run that read one (G1T100-03)
    assert await embed.embed_parts(ctx, [PART], "D1v1", vectors=False) is None
    assert await embed.query_vectors(ctx, ["q"], "bass", vectors=False) is None
    assert not p.texts
    ctx, p = make_ctx()
    del ctx.budget.over  # a ceiling that cannot be read closes the gate
    assert await embed.query_vectors(ctx, ["q"], "bass", vectors=True) is None and not p.texts


async def test_build_leaves_budget_for_chat():
    ctx, _ = make_ctx()
    await embed.embed_parts(ctx, [PART], "D1v1", vectors=True)
    await embed.query_vectors(ctx, ["q"], "bass", vectors=True)
    assert ctx.budget.shares == [0.8, 1.0]


async def test_loop_pause_stops_builds_only():
    ctx, p = make_ctx(pause="global")
    assert await embed.embed_parts(ctx, [PART], "D1v1", vectors=True) is None
    assert await embed.query_vectors(ctx, ["q"], "bass", vectors=True) == [VEC]


async def test_build_retries_then_returns_the_error():
    waits = []

    async def sleep(s):
        waits.append(s)

    down = ProviderError("unavailable", retryable=True)
    ctx, p = make_ctx(provider=Provider([down] * 2))
    res = await embed.embed_parts(ctx, [PART], "D1v1", vectors=True, sleep=sleep)
    assert res[0][0] == VEC and waits == [5, 30] and len(ctx.budget.recs) == 1
    waits.clear()
    ctx, p = make_ctx(provider=Provider([down] * 4))
    res = await embed.embed_parts(ctx, [PART], "D1v1", vectors=True, sleep=sleep)
    assert res == [down] and waits == [5, 30, 120] and len(p.texts) == 4 and not ctx.budget.recs
    waits.clear()
    bad = ProviderError("bad_request")
    ctx, p = make_ctx(provider=Provider([bad]))
    res = await embed.embed_parts(ctx, [PART, PART], "D1v1", vectors=True, sleep=sleep)
    assert res[0] is bad and res[1][0] == VEC and not waits


async def test_query_vectors_prefix_mask_and_agent():
    ctx, p = make_ctx()
    key = "sk-ant-" + "a1B2" * 12
    assert await embed.query_vectors(ctx, ["one", f"use {key}"], "bass", vectors=True, ref="r1") == [VEC, VEC]
    assert p.texts[0] == "task: search result | query: one" and key not in p.texts[1] and "***" in p.texts[1]
    assert [(a[0], k) for a, k in ctx.budget.recs] == [("bass", {"ref": "r1"})] * 2


async def test_query_failure_gives_none(monkeypatch):
    ctx, p = make_ctx(provider=Provider([None, ProviderError("unavailable", retryable=True)]))
    assert await embed.query_vectors(ctx, ["a", "b"], "bass", vectors=True) is None
    assert len(p.texts) == 2 and len(ctx.budget.recs) == 1  # no retry; the call that worked is still recorded

    async def hang(*a, **k):
        await asyncio.sleep(60)

    ctx, p = make_ctx()
    p.embed = hang
    monkeypatch.setattr(embed, "QUERY_TIMEOUT_S", 0.01)
    assert await embed.query_vectors(ctx, ["a"], "bass", vectors=True) is None


@pytest.fixture
async def guard(tmp_path):
    db = await open_database(make_db_path(tmp_path))
    cfg = types.SimpleNamespace(app_timezone="Asia/Bangkok")
    log = FakeLog()
    ctx = types.SimpleNamespace(config=cfg, log=log, db=db, settings=SettingsService(db, cfg, log))
    g = Guard(ctx)
    g._day = lambda: TODAY
    yield g
    await db.close()


async def test_docs_spend_skips_loop_breaker_and_counts_to_ceiling(guard):
    await set_setting(guard.ctx.db, "spend.daily_ceiling_cents", "100")
    assert not await guard.over_ceiling()
    await guard.record("_docs", "google", embed.MODEL, Usage(10_000_000, 0), "note", ref="D1v1")  # 2 USD
    assert guard.recent_micro(600) == 0 and await guard.over_ceiling()
    row = await guard.ctx.db.fetchrow("SELECT cost_micro_usd, agent_id, purpose FROM usage_events")
    assert (row["cost_micro_usd"], row["agent_id"], row["purpose"]) == (2_000_000, "_docs", "note")
    await guard.record("bass", "google", embed.MODEL, Usage(10, 0), "note")
    assert guard.recent_micro(600) == 2


async def test_over_ceiling_share_is_quiet(guard):
    await set_setting(guard.ctx.db, "spend.daily_ceiling_cents", "100")
    assert not await guard.over_ceiling(share=0.8)
    await guard.record("_docs", "google", embed.MODEL, Usage(4_000_000, 0), "note")  # 0.80 USD of 1.00
    assert await guard.over_ceiling(share=0.8) and not await guard.over_ceiling()
    assert not guard.ctx.log.events("spend.ceiling_hit")
    await guard.record("_docs", "google", embed.MODEL, Usage(1_000_000, 0), "note")
    assert await guard.over_ceiling()
    assert guard.ctx.log.events("spend.ceiling_hit")


def test_price_known():
    assert prices.token_price("gemini-embedding-2") == ((200_000, 0), True)
    assert prices.cache_price("gemini-embedding-2") == (200_000, 0)
