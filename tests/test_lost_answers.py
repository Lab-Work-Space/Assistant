"""Audit 2026-12-27: an answer that was paid for is not lost, and a broken one never counts as a success."""
import asyncio
from types import SimpleNamespace as NS

import aiohttp
import pytest

import core.agents.engine as E
from core.agents import messages as strings
from core.discord.sinks import DiscordReplySink, _Bot
from core.discord.streaming import StreamWriter
from core.interfaces import ChatMessage, ProviderError, StreamEvent
from core.provider.google.adapter import GoogleAdapter
from tests.test_agent_engine import Sink, T, U, make, req


@pytest.fixture(autouse=True)
def _fast(monkeypatch):
    monkeypatch.setattr(E, "RETRY_S", 0)


class Chan:
    def __init__(self, fail=()):
        self.sent, self.fail = [], list(fail)

    async def trigger_typing(self): pass

    async def send(self, **k):
        if self.fail:
            raise self.fail.pop(0)
        self.sent.append(k.get("content"))
        return NS(id=len(self.sent))


def sink(*fail):
    ch = Chan(fail)

    async def op():
        return _Bot(ch), ch, ""
    return DiscordReplySink(op, NS(stream_mode="typing", stream_edit_interval_s=1, stream_max_messages=5)), ch


def typing(s) -> bool:
    return s._typing is not None and not s._typing.done()


@pytest.mark.parametrize("exc", [aiohttp.ServerDisconnectedError(), aiohttp.ClientOSError(104, "reset"), asyncio.TimeoutError()])
async def test_a_network_error_while_posting_keeps_the_text_in_the_result(exc):
    s, _ = sink(exc)
    eng, *_ = make([[T("the whole answer"), U()]])
    r = await eng.run(req(s))
    assert r.text == "the whole answer"


async def test_a_reply_lost_after_discord_stored_it_is_not_posted_twice():
    """Discord answers a repeated nonce with the first message."""
    s, ch = sink()
    stored, n = {}, [0]

    async def send(content, nonce, enforce_nonce, **k):
        n[0] += 1
        m = stored.setdefault(nonce, NS(id=len(stored) + 1, content=content))
        if n[0] <= 2:
            raise aiohttp.ServerDisconnectedError()
        return m
    ch.send = send
    eng, *_ = make([[T("the whole answer"), U()]])
    r = await eng.run(req(s))
    assert r.message_ids == [1] and [m.content for m in stored.values()] == ["the whole answer"]


async def test_after_a_lost_reply_a_shorter_first_message_is_completed():
    first, edits, n = NS(id=1, content="half "), [], [0]

    async def send(c):
        n[0] += 1
        if n[0] == 1:
            raise aiohttp.ServerDisconnectedError()
        return first

    async def edit(m, c):
        edits.append(c)
    w = StreamWriter(send, edit, None, interval=0, max_messages=5)
    await w.write("half ")
    await w.write("and whole")
    assert await w.finish() == [1] and edits[-1] == "half and whole"


async def test_an_unknown_error_is_told_and_typing_stops():
    s, ch = sink()
    eng, *_ = make([[T("part "), AssertionError()]])
    with pytest.raises(AssertionError):
        await eng.run(req(s))
    await asyncio.sleep(0)
    assert not typing(s) and ch.sent


async def test_a_cancelled_run_stops_typing():
    async def slow():
        await asyncio.sleep(9)
    s, _ = sink()
    eng, *_ = make([[T("a "), slow]])
    t = asyncio.ensure_future(eng.run(req(s)))
    await asyncio.sleep(0.1)
    t.cancel()
    with pytest.raises(asyncio.CancelledError):
        await t
    await asyncio.sleep(0)
    assert not typing(s)


@pytest.mark.parametrize("stop", ["safety", "max_tokens", "end"])
async def test_an_answer_without_text_is_a_failure(stop):
    s = Sink()
    empty = [U(), StreamEvent("done", stop_reason=stop)]
    eng, *_ = make([empty, list(empty)])
    r = await eng.run(req(s))
    assert not r.ok and r.error and s.failed


async def test_a_cut_answer_says_so():
    s = Sink()
    eng, *_ = make([[T("half of it"), U(), StreamEvent("done", stop_reason="max_tokens")]])
    r = await eng.run(req(s))
    assert r.text == "half of it" and s.out == "half of it" + strings.TOO_LONG


async def test_the_first_event_may_take_longer_than_the_later_ones():
    async def wait():
        await asyncio.sleep(0.5)
    eng, *_ = make([[wait, T("late but fine"), U()]], cfg_over={"provider_idle_timeout_s": 0.2})
    assert (await eng.run(req(Sink()))).text == "late but fine"


@pytest.mark.parametrize("code,billed", [("rate_limited", False), ("unavailable", True)])
async def test_only_a_refusal_is_free(code, billed):
    eng, ctx, *_ = make([[ProviderError(code)], [ProviderError(code)]])
    await eng.run(req(Sink()))
    assert bool(ctx.budget.rec) is billed


def google(*chunks):
    async def generate_content_stream(**kw):
        async def it():
            for c in chunks:
                yield c
        return it()
    return GoogleAdapter(client=NS(aio=NS(models=NS(generate_content_stream=generate_content_stream))), tts_client=object())


def chunk(text=None, finish=None, **k):
    parts = [NS(function_call=None, text=text, thought=False)] if text else []
    return NS(usage_metadata=None, candidates=[NS(finish_reason=finish, content=NS(parts=parts))], **k)


async def drain(ad):
    return [e async for e in ad.stream(model="m", system="s", messages=[ChatMessage("user", "x")], tools=[],
                                       max_output_tokens=5, effort="low", timeout_s=5)]


@pytest.mark.parametrize("chunks", [(), (chunk("hel"),), (chunk(finish="MALFORMED_FUNCTION_CALL"),)])
async def test_gemini_unfinished_stream_is_retryable(chunks):
    with pytest.raises(ProviderError) as x:
        await drain(google(*chunks))
    assert x.value.code == "unavailable" and x.value.retryable


async def test_gemini_blocked_prompt_is_a_safety_stop():
    ev = await drain(google(NS(usage_metadata=None, candidates=[], prompt_feedback=NS(block_reason="SAFETY"))))
    assert ev[-1].stop_reason == "safety"
