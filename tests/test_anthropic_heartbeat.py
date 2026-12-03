"""Adaptive thinking is silent before the first event; the adapter must not look idle to the engine (live: tek provider_timeout)."""
import asyncio
from types import SimpleNamespace as NS

import pytest

from core.interfaces import ChatMessage, ProviderError
from core.provider.anthropic import adapter as A


class _S:
    def __init__(self, script): self.script = list(script)  # (delay_s, event | None for end)
    async def __aenter__(self): return self
    async def __aexit__(self, *a): return False
    def __aiter__(self): return self

    async def __anext__(self):
        d, ev = self.script.pop(0)
        await asyncio.sleep(d)
        if ev is None:
            raise StopAsyncIteration
        return ev

    async def get_final_message(self):
        return NS(content=[], usage=NS(input_tokens=1, output_tokens=1), stop_reason="end_turn")


def _ad(script, seen):
    class M:
        def stream(self, **kw):
            seen.update(kw)
            return _S(script)
    return A.AnthropicAdapter(client=NS(messages=M()))


async def _run(script, monkeypatch, timeout_s=0.3):
    monkeypatch.setattr(A, "FIRST_EVENT_S", 1.0)
    monkeypatch.setattr(A, "BEAT_S", 0.05)
    seen = {}
    out = [e async for e in _ad(script, seen).stream(model="m", system="s", messages=[ChatMessage("user", "x")], tools=[],
                                                      max_output_tokens=5, effort="high", timeout_s=timeout_s)]
    return out, seen


async def test_silent_think_beats_then_text(monkeypatch):
    out, seen = await _run([(0.6, NS(type="text", text="hi")), (0, None)], monkeypatch)  # 0.6 s > idle 0.3 s, < first 1.0 s
    kinds = [e.kind for e in out]
    assert kinds.count("alive") >= 5 and "text" in kinds and kinds[-1] == "done" and seen["timeout"] == 1.0


async def test_non_text_events_are_alive(monkeypatch):
    out, _ = await _run([(0, NS(type="input_json", partial_json="{")), (0, NS(type="text", text="a")), (0, None)], monkeypatch)
    assert [e.kind for e in out][:2] == ["alive", "text"]


async def test_first_event_deadline(monkeypatch):
    with pytest.raises(ProviderError) as e:
        await _run([(5, None)], monkeypatch)
    assert e.value.code == "timeout"


async def test_stall_after_first_event_uses_idle_timeout(monkeypatch):
    with pytest.raises(ProviderError) as e:
        await _run([(0, NS(type="text", text="a")), (0.8, None)], monkeypatch)  # 0.8 s > idle 0.3 s
    assert e.value.code == "timeout"
