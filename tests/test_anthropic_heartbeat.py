"""Adaptive thinking is silent before the first event; the adapter must not look idle to the engine (live: tek provider_timeout)."""
import asyncio
from types import SimpleNamespace as NS

import pytest

from core.interfaces import ChatMessage, ProviderError, ToolSpec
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


async def test_silent_thinking_after_the_stream_started_is_not_a_stall(monkeypatch):  # live 2026-12-25: 46 s
    think = NS(type="content_block_start", index=0, content_block=NS(type="thinking"))
    out, _ = await _run([(0, NS(type="message_start")), (0, think), (0.6, NS(type="text", text="a")), (0, think),
                         (0.6, NS(type="text", text="b")), (0, None)], monkeypatch)  # 0.6 s > idle 0.3 s
    assert "".join(e.text for e in out if e.kind == "text") == "ab"


async def test_stall_after_first_event_uses_idle_timeout(monkeypatch):
    with pytest.raises(ProviderError) as e:
        await _run([(0, NS(type="text", text="a")), (0.8, None)], monkeypatch)  # 0.8 s > idle 0.3 s
    assert e.value.code == "timeout"


# ---- eager tool input (live: a project report timed out twice because its tool input came in one late burst) ----

def _delta(i, text):
    return (0, NS(type="content_block_delta", index=i, delta=NS(type="input_json_delta", partial_json=text)))


async def _tool_run(script, stop, block_input, monkeypatch):
    seen = {}

    class S(_S):
        async def get_final_message(self):
            return NS(content=[NS(type="text", text="x"), NS(type="tool_use", id="t1", name="plan", input=block_input)],
                      usage=NS(input_tokens=1, output_tokens=1), stop_reason=stop)

    class M:
        def stream(self, **kw):
            seen.update(kw)
            return S(script)
    ad = A.AnthropicAdapter(client=NS(messages=M()))
    spec = ToolSpec("plan", "d", {"type": "object"}, None)
    out = [e async for e in ad.stream(model="m", system="s", messages=[ChatMessage("user", "x")], tools=[spec],
                                      max_output_tokens=5, effort="high", timeout_s=1)]
    return next(e.tool_call for e in out if e.kind == "tool_call"), seen


async def test_tools_stream_eagerly_and_whole_input_passes(monkeypatch):
    call, seen = await _tool_run([_delta(1, '{"a": '), _delta(1, '"b"}'), (0, None)], "tool_use", {"a": "b"}, monkeypatch)
    assert seen["tools"][0]["eager_input_streaming"] is True
    assert call.arguments == {"a": "b"} and not call.cut


@pytest.mark.parametrize("parts,stop", [(['{"a": "half'], "max_tokens"), ([], "max_tokens"), (['{"a": "half'], "tool_use")])
async def test_cut_off_input_is_marked_and_dropped(parts, stop, monkeypatch):
    call, _ = await _tool_run([*(_delta(1, p) for p in parts), (0, None)], stop, {"a": "half"}, monkeypatch)
    assert call.cut and call.arguments == {}


async def test_tool_without_input_is_whole(monkeypatch):
    call, _ = await _tool_run([(0, None)], "tool_use", {}, monkeypatch)
    assert not call.cut and call.arguments == {}


async def test_unparseable_input_is_retried_without_its_text(monkeypatch):
    class Bad(_S):
        async def __anext__(self):
            raise ValueError("Unable to parse tool parameter JSON: secret text")
    ad = A.AnthropicAdapter(client=NS(messages=NS(stream=lambda **kw: Bad([]))))
    with pytest.raises(ProviderError) as e:
        [x async for x in ad.stream(model="m", system="s", messages=[ChatMessage("user", "x")], tools=[], max_output_tokens=5,
                                    effort="high", timeout_s=1)]
    assert e.value.retryable and "secret" not in str(e.value)
