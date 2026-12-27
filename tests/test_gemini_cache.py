"""TASK-079: Gemini explicit context cache (spec T1-T17, Gate 1 G1T079-01..06, -08). No live calls: fake v1 and v1beta clients."""
import asyncio
import dataclasses
import math
from types import SimpleNamespace as NS

import pytest
from google.genai import errors, types

from core.budget import guard as G, prices, repo
from core.interfaces import ChatMessage, ProviderError, ToolSpec, Usage
from core.provider.google import adapter as A
from tests.test_agent_engine import Sink, make as make_engine, persona, req

M = "gemini-3.8-flash"
CANARY = "CANARY-PROMPT-TEXT"
NAME = "cachedContents/SECRETNAME"
TAIL = "Now: 12:00"
TOOLS = [ToolSpec(f"t{i}", f"desc {i}", {"type": "object", "properties": {"a": {"type": "string"}}}, None) for i in range(2)]


def ch(text=None, call=None, usage=None):
    parts = ([NS(function_call=None, text=text, thought=False)] if text else []) + \
            ([NS(function_call=NS(id="c1", name=call, args={}), text=None, thought=False)] if call else [])
    um = NS(prompt_token_count=usage[0], candidates_token_count=usage[1], thoughts_token_count=0,
            cached_content_token_count=usage[2]) if usage else None
    return NS(usage_metadata=um, candidates=[NS(finish_reason=None, content=NS(parts=parts))] if parts else [])


def err(code, msg="boom"):
    return (errors.ClientError if code < 500 else errors.ServerError)(code, {"error": {"message": msg}})


class Fake:
    def __init__(self, gen=(), create=()):
        self.creates, self.gens, self.cq, self.gq, self.n = [], [], list(create), list(gen), 0
        self.aio = NS(caches=NS(create=self._create), models=NS(generate_content_stream=self._gen))

    async def _create(self, **kw):
        self.creates.append(kw)
        r = self.cq.pop(0) if self.cq else None
        if callable(r):
            r = await r()
        if isinstance(r, BaseException):
            raise r
        self.n += 1
        return NS(name=f"cachedContents/c{self.n}", usage_metadata=NS(total_token_count=9000)) if r is None else r

    async def _gen(self, **kw):
        self.gens.append(kw)
        items = self.gq.pop(0) if self.gq else [ch("ok", usage=(9100, 10, 8000))]

        async def it():
            for x in items:
                if isinstance(x, BaseException):
                    raise x
                yield x
            yield NS(usage_metadata=None, candidates=[NS(finish_reason="STOP", content=None)])  # how a whole answer ends
        return it()


class Log:
    def __init__(self): self.recs = []
    def write_log(self, s, e, level="INFO", **f): self.recs.append(dict(system=s, event=e, level=level, **f))
    def ev(self, n): return [r for r in self.recs if r["event"] == n]


@pytest.fixture
def clock(monkeypatch):
    t = [1000.0]
    monkeypatch.setattr(A, "time", NS(monotonic=lambda: t[0]))
    return t


def mk(paid=True, beta=None, v1=None, **kw):
    b, v, log = beta or Fake(), v1 or Fake(), Log()
    return A.GoogleAdapter(client=v, tts_client=b, log=log, paid_tier=paid, **kw), b, v, log


async def go(ad, c="S", n=20000, tools=TOOLS, st=None, model=M, msgs=None, tail=TAIL, sc=None):
    stable = c * n
    sc = len(stable) if sc is None else sc
    out, exc = [], None
    try:
        async for e in ad.stream(model=model, system=stable + tail, messages=msgs or [ChatMessage("user", "hi")], tools=tools,
                                 max_output_tokens=50, effort="low", timeout_s=5, stable_chars=sc,
                                 stable_tools=len(tools) if st is None else st):
            out.append(e)
    except ProviderError as e:
        exc = e
    return out, exc


def usage(out):
    u = [e.usage for e in out if e.kind == "usage"]
    assert len(u) == 1
    return u[0]


def today(tools=TOOLS, stable="S" * 20000):
    return types.GenerateContentConfig(
        system_instruction=stable, max_output_tokens=50, thinking_config=types.ThinkingConfig(thinking_budget=0, include_thoughts=False),
        tools=[types.Tool(function_declarations=[types.FunctionDeclaration(name=t.name, description=t.description, parameters_json_schema=t.parameters)
                                                 for t in tools])] if tools else None)


async def test_t1_t2_create_use_and_reuse(clock):  # also G1T079-08
    ad, b, v, log = mk()
    out, exc = await go(ad)
    assert exc is None and len(b.creates) == 1 and not v.gens
    cc = b.creates[0]["config"]
    assert b.creates[0]["model"] == M and cc.system_instruction == "S" * 20000 and cc.ttl == "600s"
    assert [d.name for d in cc.tools[0].function_declarations] == ["t0", "t1"]
    assert cc.display_name is None and cc.contents is None
    g = b.gens[0]["config"]
    assert g.cached_content == "cachedContents/c1" and g.system_instruction is None and g.tools is None and g.tool_config is None
    assert b.gens[0]["contents"][0].parts[0].text == TAIL
    assert usage(out) == Usage(1100, 10, 8000, 9000)
    out2, _ = await go(ad, tail="Now: 13:00", msgs=[ChatMessage("user", "other")])
    assert len(b.creates) == 1 and b.gens[1]["config"].cached_content == "cachedContents/c1" and usage(out2).cache_write_tokens == 0
    assert log.ev("gcache.created")[0]["tokens"] == 9000


async def test_t3_extra_tool_uses_today_request(clock):
    ad, b, v, log = mk()
    xt = TOOLS + [ToolSpec("x", "d", {"type": "object"}, None)]
    await go(ad, tools=xt, st=2)
    assert not b.creates and not b.gens and v.gens[0]["config"] == today(xt)


@pytest.mark.parametrize("kw", [
    dict(tools=[], st=0), dict(sc=0), dict(sc=20000 + len(TAIL)), dict(n=100), dict(model="m"), dict(paid=False),
    dict(msgs=[ChatMessage("assistant", "hi")])])
async def test_t4_ineligible_is_todays_request(clock, kw):  # paid=False is G1T079-01
    paid = kw.pop("paid", True)
    ad, b, v, log = mk(paid)
    await go(ad, **kw)
    assert not b.creates and not b.gens and len(v.gens) == 1
    c = v.gens[0]["config"]
    assert c.cached_content is None and c.system_instruction


async def test_g1t079_01_paid_false_matches_todays_bytes(clock):
    ad, b, v, log = mk(False)
    await go(ad)
    assert not b.creates and v.gens[0]["config"] == today()
    assert v.gens[0]["contents"][0].parts[0].text == TAIL


async def test_t5_key_changes(clock, monkeypatch):
    monkeypatch.setitem(prices.CACHE_STORAGE, "gemini-x", 1)
    ad, b, v, log = mk()
    changed = TOOLS[:1] + [ToolSpec("t1", "changed", TOOLS[1].parameters, None)]
    await go(ad)
    await go(ad, c="T")
    await go(ad, tools=changed)
    await go(ad, model="gemini-x")
    assert len(b.creates) == 4 and len({k for k in ad._gc}) == 4


async def test_t6_expiry_recreates_and_bills_each_once(clock):
    ad, b, v, log = mk()
    await go(ad)
    clock[0] += 541
    out, _ = await go(ad)
    assert len(b.creates) == 2 and usage(out).cache_write_tokens == 9000


async def test_t7_create_failures(clock):
    ad, b, v, log = mk(beta=Fake(create=[err(400)]))
    out, exc = await go(ad)
    assert exc is None and v.gens[0]["config"] == today() and not b.gens
    f = log.ev("gcache.fallback")[0]
    assert (f["stage"], f["error"]) == ("create", "bad_request")
    clock[0] += 10_000
    await go(ad)
    assert len(b.creates) == 1  # a 400 is never retried
    ad, b, v, log = mk(beta=Fake(create=[err(500)]))
    await go(ad)
    clock[0] += 299
    await go(ad)
    assert len(b.creates) == 1
    clock[0] += 2
    await go(ad)
    assert len(b.creates) == 2 and b.gens


async def test_t8_create_timeout_falls_back_and_late_entry_kept(clock, monkeypatch):
    monkeypatch.setattr(A, "GCACHE_CREATE_TIMEOUT_S", 0.05)

    async def slow():
        await asyncio.sleep(0.2)
    ad, b, v, log = mk(beta=Fake(create=[slow]))
    out, exc = await go(ad)
    assert exc is None and v.gens and log.ev("gcache.fallback")[0]["error"] == "timeout"
    await asyncio.sleep(0.3)
    await go(ad)
    assert len(b.creates) == 1 and b.gens  # G1T079-03(d): the late create is kept


async def test_def01_waiter_timeout_does_not_rewait_and_late_success_clears_cooldown(clock, monkeypatch):
    monkeypatch.setattr(A, "GCACHE_CREATE_TIMEOUT_S", 0.05)

    async def slow():
        await asyncio.sleep(0.3)
    ad, b, v, log = mk(beta=Fake(create=[slow]))
    await go(ad)
    await go(ad)  # create still in flight: must skip, not wait (and time out) again
    assert len(log.ev("gcache.fallback")) == 1 and len(b.creates) == 1 and len(v.gens) == 2
    await asyncio.sleep(0.4)
    assert not ad._gc_cool
    await go(ad)
    assert len(b.creates) == 1 and b.gens[0]["config"].cached_content == "cachedContents/c1"


async def test_t9_use_failures(clock):
    ad, b, v, log = mk(beta=Fake(gen=[[err(400)]]))
    out, exc = await go(ad)
    assert exc is None and v.gens[0]["config"] == today()
    assert usage(out).cache_write_tokens == 9000 and log.ev("gcache.fallback")[0]["stage"] == "use"
    await go(ad)
    assert len(b.creates) == 1 and len(b.gens) == 1  # cooling down
    ad, b, v, log = mk(beta=Fake(gen=[[err(404)]]))
    await go(ad)
    out, _ = await go(ad)
    assert len(b.creates) == 2 and usage(out).cache_write_tokens == 9000


async def test_t9_error_after_usage_only_chunk_bills_once(clock):  # G1T079-05
    ad, b, v, log = mk(beta=Fake(gen=[[ch(usage=(50000, 5, 0)), err(500)]]), v1=Fake(gen=[[ch("x", usage=(9100, 3, 8000))]]))
    out, exc = await go(ad)
    assert exc is None and usage(out) == Usage(1100, 3, 8000, 9000)


@pytest.mark.parametrize("first", [ch("hello"), ch(call="t0")])
async def test_t10_error_after_first_event_no_second_request(clock, first):  # G1T079-05
    ad, b, v, log = mk(beta=Fake(gen=[[first, err(500)]]))
    out, exc = await go(ad)
    assert exc and exc.code == "unavailable" and len(b.gens) == 1 and not v.gens


async def test_t11_concurrent_one_create_write_billed_once(clock):
    ev = asyncio.Event()

    async def gate():
        await ev.wait()
    ad, b, v, log = mk(beta=Fake(create=[gate]))
    ts = [asyncio.create_task(go(ad)) for _ in range(2)]
    await asyncio.sleep(0.01)
    ev.set()
    res = await asyncio.gather(*ts)
    assert len(b.creates) == 1
    assert sorted(usage(o).cache_write_tokens for o, _ in res) == [0, 9000]


async def test_t12_creator_cancelled_waiter_bills_and_no_fallback(clock):
    ev = asyncio.Event()

    async def gate():
        await ev.wait()
    ad, b, v, log = mk(beta=Fake(create=[gate]))
    t1 = asyncio.create_task(go(ad))
    await asyncio.sleep(0.01)
    t2 = asyncio.create_task(go(ad))
    await asyncio.sleep(0.01)
    t1.cancel()
    ev.set()
    out, _ = await t2
    assert len(b.creates) == 1 and usage(out).cache_write_tokens == 9000 and not v.gens


async def test_g1t079_02_owed_write_after_double_failure(clock):
    ad, b, v, log = mk(beta=Fake(gen=[[err(500)]]), v1=Fake(gen=[[err(500)]]))
    _, exc = await go(ad)
    assert exc
    out, _ = await go(ad)  # cooling down: today's request, carries the write
    assert usage(out).cache_write_tokens == 9000
    out, _ = await go(ad)
    assert usage(out).cache_write_tokens == 0


async def test_g1t079_02_expired_unbilled_entry_billed_once(clock):
    ev = asyncio.Event()

    async def gate():
        await ev.wait()
    ad, b, v, log = mk(beta=Fake(create=[gate]))
    t1 = asyncio.create_task(go(ad))
    await asyncio.sleep(0.01)
    t1.cancel()
    ev.set()
    await asyncio.sleep(0.01)  # the create finished, nobody billed it
    clock[0] += 541
    out, _ = await go(ad)
    assert len(b.creates) == 2 and usage(out).cache_write_tokens == 18000
    out, _ = await go(ad)
    assert usage(out).cache_write_tokens == 0


async def test_gc2_01_owed_write_billed_only_on_its_own_model(clock):
    ad, b, v, log = mk(beta=Fake(gen=[[err(500)]]), v1=Fake(gen=[[err(500)]]))
    _, exc = await go(ad)  # create OK, use 500, fallback 500: 9000 owed on M
    assert exc
    out, _ = await go(ad, model="gemini-3.1-flash-lite")  # another model never takes M's write
    assert usage(out).cache_write_tokens == 0
    out, _ = await go(ad)
    assert usage(out).cache_write_tokens == 9000


async def test_t14_cap_counts_live_and_inflight_and_prunes(clock):
    ev = asyncio.Event()

    async def gate():
        await ev.wait()
    ad, b, v, log = mk(beta=Fake(create=[None] * 7 + [gate]))
    for i in range(7):
        await go(ad, c=chr(65 + i))
    t = asyncio.create_task(go(ad, c="H"))
    await asyncio.sleep(0.01)
    n = len(b.creates)
    out, _ = await go(ad, c="I")  # 7 live + 1 in flight
    assert len(b.creates) == n and v.gens and log.ev("gcache.skip")[0]["reason"] == "full"
    ev.set()
    await t
    clock[0] += 541
    await go(ad, c="J")
    assert len(b.creates) == 9  # expired entries pruned, a slot is free (cool-down of "I" is per key)


def test_t15_prices():
    assert prices.CACHE[M][1] == prices.TOKEN[M][0] + math.ceil(prices.CACHE_STORAGE[M] * prices.EXPLICIT_CACHE_TTL_S / 3600)
    assert set(prices.CACHE_STORAGE) <= set(prices.TOKEN)
    g = G.Guard(NS(log=Log(), config=NS(app_timezone="Asia/Bangkok"), db=None))
    assert g._cost(M, Usage(100, 10, 8000, 8000), "chat", 0) == 14759


def _leaky():
    e = lambda c: err(c, f"{NAME} {CANARY}")
    return mk(beta=Fake(create=[e(500)]), v1=Fake(gen=[[e(500)]])), mk(beta=Fake(gen=[[e(400)]]), v1=Fake(gen=[[e(500)]]))


async def test_t16_no_leak_in_logs_or_exceptions(clock):
    for ad, b, v, log in _leaky():
        _, exc = await go(ad)
        text = str(log.recs) + repr(exc) + str(exc)
        assert exc and NAME not in text and CANARY not in text and "c1" not in str(log.ev("gcache.fallback"))
        assert all(set(r) <= {"system", "event", "level", "model", "key", "tokens", "stage", "error", "reason"} for r in log.recs)
        assert all(len(r.get("key", "")) <= 12 for r in log.recs)


# ---- G1T079-06 / T16 engine level: real Engine, real adapter (fake clients), real Guard
def _eng(ad, monkeypatch, rows):
    p = dataclasses.replace(persona(body="B" * 20000), model=f"gemini/{M}")
    g = G.Guard(NS(log=Log(), config=NS(app_timezone="Asia/Bangkok"), db=None))

    async def ins(pool, *a):
        rows.append(a)
    monkeypatch.setattr(repo, "insert_usage", ins)
    eng, ctx, _, log = make_engine([], p=p, budget=g)
    ctx.providers["google"] = ad
    return eng, log


async def test_engine_cost_rows_match_cost(clock, monkeypatch):
    rows = []
    ad, b, v, alog = mk()
    eng, log = _eng(ad, monkeypatch, rows)
    for _ in range(2):
        r = await eng.run(req(Sink()))
        assert r.ok
    assert len(b.creates) == 1 and not v.gens
    assert [(x[-2], x[-1]) for x in rows] == [(8000, 9000), (8000, 0)]
    g = G.Guard(NS(log=Log(), config=NS(app_timezone="Asia/Bangkok"), db=None))
    for x in rows:
        assert x[8] == g._cost(M, Usage(x[5], x[6], x[-2], x[-1]), "chat", 0)  # cost column


async def test_engine_run_leaks_nothing(clock, monkeypatch):
    rows = []
    e = lambda c: err(c, f"{NAME} {CANARY}")
    ad, b, v, alog = mk(beta=Fake(gen=[[e(500)]]), v1=Fake(gen=[[e(500)]]))
    eng, log = _eng(ad, monkeypatch, rows)
    s = Sink()
    await eng.run(req(s))
    text = str(log.recs) + str(alog.recs) + str(s.failed) + str(s.out)
    assert NAME not in text and CANARY not in text
