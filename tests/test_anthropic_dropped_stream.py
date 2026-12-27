"""The connection drops while the answer is coming in. The real SDK lets the raw httpx2 error through, so the adapter must
turn it into a retryable ProviderError (live 2026-12-27: brainstorm.summary_failed exc_type=ReadError, no retry)."""
import anthropic
import httpx2
import pytest

from core.interfaces import ChatMessage, ProviderError
from core.provider.anthropic import adapter as A

HEAD = (b'event: message_start\ndata: {"type":"message_start","message":{"id":"m","type":"message","role":"assistant","model":"m",'
        b'"content":[],"stop_reason":null,"stop_sequence":null,"usage":{"input_tokens":1,"output_tokens":1}}}\n\n'
        b'event: content_block_start\ndata: {"type":"content_block_start","index":0,"content_block":{"type":"text","text":""}}\n\n'
        b'event: content_block_delta\ndata: {"type":"content_block_delta","index":0,"delta":{"type":"text_delta","text":"hel"}}\n\n')


class Dropped(httpx2.AsyncByteStream):
    def __init__(self, exc):
        self.exc = exc

    async def __aiter__(self):
        yield HEAD
        raise self.exc


@pytest.mark.parametrize("exc,code", [(httpx2.ReadError("SECRET"), "unavailable"), (httpx2.RemoteProtocolError("SECRET"), "unavailable"),
                                      (httpx2.ReadTimeout("SECRET"), "timeout")])
async def test_dropped_stream_is_a_retryable_provider_error(exc, code):
    t = httpx2.MockTransport(lambda r: httpx2.Response(200, headers={"content-type": "text/event-stream"}, stream=Dropped(exc)))
    text = ""
    async with httpx2.AsyncClient(transport=t) as http:
        ad = A.AnthropicAdapter(client=anthropic.AsyncAnthropic(api_key="test", http_client=http, max_retries=0))
        with pytest.raises(ProviderError) as e:
            async for ev in ad.stream(model="m", system="s", messages=[ChatMessage("user", "x")], tools=[],
                                      max_output_tokens=5, effort="high", timeout_s=5):
                text += ev.text or ""
    assert (e.value.code, e.value.retryable, text) == (code, True, "hel")
    assert "SECRET" not in str(e.value)
