"""TASK-079 tester additions: gaps found by mutation checks on core/provider/google/adapter.py. No live calls."""
import asyncio
import hashlib

import pytest

from core.interfaces import ChatMessage
from core.provider.google import adapter as A
from tests.test_gemini_cache import M, TAIL, TOOLS, Fake, ch, clock, err, go, mk, usage  # noqa: F401


async def test_no_tools_never_attempts_a_cache(clock):
    ad, b, v, log = mk()
    await go(ad, tools=[], st=0)
    assert not b.creates and not log.recs and not ad._gc_cool


async def test_min_chars_boundary(clock):
    tj_len = len(A.json.dumps([{"name": t.name, "description": t.description, "parameters": t.parameters} for t in TOOLS],
                              sort_keys=True, ensure_ascii=False, separators=(",", ":")))
    ad, b, v, _ = mk()
    await go(ad, n=A.GCACHE_MIN_CHARS - tj_len - 1)
    assert not b.creates
    await go(ad, n=A.GCACHE_MIN_CHARS - tj_len)
    assert len(b.creates) == 1


async def test_cap_sets_cooldown_for_skipped_key(clock):
    ad, b, v, log = mk()
    for i in range(8):
        await go(ad, c=chr(65 + i))
    await go(ad, c="Z")
    assert len(log.ev("gcache.skip")) == 1
    await go(ad, c="Z")
    assert len(log.ev("gcache.skip")) == 1 and len(b.creates) == 8  # cool-down: no repeat skip log


async def test_fallback_token_estimate_is_chars_over_two(clock):
    ad, b, v, _ = mk(beta=Fake(create=[type("R", (), {"name": "cachedContents/x", "usage_metadata": None})()]))
    out, _ = await go(ad)
    assert usage(out).cache_write_tokens == -(-(20000 + len(A.json.dumps([
        {"name": t.name, "description": t.description, "parameters": t.parameters} for t in TOOLS],
        sort_keys=True, ensure_ascii=False, separators=(",", ":")))) // 2)


async def test_create_has_http_timeout(clock):
    ad, b, v, _ = mk()
    await go(ad)
    assert b.creates[0]["config"].http_options.timeout == 10_000


async def test_full_key_never_logged(clock):
    ad, b, v, log = mk(beta=Fake(create=[err(500)]))
    await go(ad)
    for i in range(8):
        await go(ad, c=chr(66 + i))
    await go(ad, c="Z")
    key = hashlib.sha256(f"{M}\0{'S' * 20000}\0".encode()).hexdigest()
    blob = repr(log.recs)
    assert "gcache.skip" in blob and len(key) == 64
    import re
    assert not re.search(r"[0-9a-f]{20,}", blob)


async def test_forgotten_entry_not_double_billed_by_concurrent_holder(clock):
    # stream A holds an unbilled entry; the entry is expired/pruned (owed += tokens, flag cleared) by stream B,
    # then A yields usage: the write must be billed once in total.
    gate = asyncio.Event()

    class Slow(Fake):
        async def _gen(self, **kw):
            await gate.wait()
            return await super()._gen(**kw)
    b = Slow()
    ad, b, v, log = mk(beta=b)
    ta = asyncio.create_task(go(ad))
    await asyncio.sleep(0.01)
    clock[0] += 541
    ad._gc_acquire_prune = None
    tb = asyncio.create_task(go(ad, c="Q"))  # prunes the expired entry of A
    await asyncio.sleep(0.01)
    gate.set()
    ra, rb = await ta, await tb
    total = sum(usage(r[0]).cache_write_tokens for r in (ra, rb))
    assert total == 9000 * 2, total  # A's create + Q's create, each billed exactly once


async def test_cancel_during_cached_stream_does_not_fall_back(clock):
    gate = asyncio.Event()

    class Hang(Fake):
        async def _gen(self, **kw):
            self.gens.append(kw)
            await gate.wait()
    ad, b, v, _ = mk(beta=Hang())
    t = asyncio.create_task(go(ad))
    await asyncio.sleep(0.02)
    t.cancel()
    with pytest.raises(asyncio.CancelledError):
        await t
    assert not v.gens
