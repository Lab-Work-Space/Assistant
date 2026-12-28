"""Anthropic adapter (spec 3.2). Uses ANTHROPIC_API_KEY passed in by agents.ext. Thinking blocks are never surfaced."""
import asyncio
import base64
import json

import anthropic
import httpx2

from core.interfaces import ChatMessage, Effort, ProviderError, StreamEvent, ToolCall, ToolSpec, Usage

# Effort table: adaptive thinking is always on for Opus and Sonnet 5.5 and 5.6 (cannot be disabled), so effort maps 1:1 to
# output_config.effort and no thinking param is sent.
EFFORT = {"low": "low", "medium": "medium", "high": "high"}
# Adaptive thinking runs before the first visible event and the SDK drops SSE pings, so a long think looks idle.
# The adapter waits timeout_s only while text or tool input is being written; before that, and in a thinking block (its
# text is not sent: 46 s of silence measured), it waits up to FIRST_EVENT_S. It yields "alive" every BEAT_S
# so the engine's idle timer keeps measuring real stalls, not thinking time.
FIRST_EVENT_S, BEAT_S = 150.0, 10.0
_STOP = {"end_turn": "end", "stop_sequence": "end", "tool_use": "tool_use", "max_tokens": "max_tokens",
         "refusal": "safety", "pause_turn": "end"}


# an error event inside a 200 stream carries only its type; a request that cannot succeed must not be repeated for an hour
_PERMANENT = {"invalid_request_error": "bad_request", "request_too_large": "bad_request", "authentication_error": "auth",
              "permission_error": "auth", "billing_error": "auth", "not_found_error": "model_not_found",
              400: "bad_request", 402: "auth", 413: "bad_request", 422: "bad_request"}


def map_error(e: Exception) -> ProviderError:
    """Error text is never copied (it may echo prompt content); only the class, the type and the status decide the code."""
    if isinstance(e, anthropic.APIStatusError):
        code = _PERMANENT.get(e.type) or _PERMANENT.get(e.status_code)
        if code:
            return ProviderError(code)
    if isinstance(e, (anthropic.APITimeoutError, httpx2.TimeoutException)):
        return ProviderError("timeout", retryable=True)
    if isinstance(e, anthropic.RateLimitError):
        return ProviderError("rate_limited", retryable=True)
    if isinstance(e, (anthropic.AuthenticationError, anthropic.PermissionDeniedError)):
        return ProviderError("auth")
    if isinstance(e, anthropic.NotFoundError):
        return ProviderError("model_not_found")
    if isinstance(e, anthropic.BadRequestError):
        return ProviderError("bad_request")
    return ProviderError("unavailable", retryable=True)


def to_api_messages(messages: list[ChatMessage]) -> list[dict]:
    out: list[dict] = []
    for m in messages:
        if m.role == "tool":
            blk = {"type": "tool_result", "tool_use_id": m.tool_call_id, "content": m.content}
            if out and out[-1]["role"] == "user" and isinstance(out[-1]["content"], list) \
                    and out[-1]["content"][-1]["type"] == "tool_result":
                out[-1]["content"].append(blk)  # parallel results go in one user message
            else:
                out.append({"role": "user", "content": [blk]})
        elif m.role == "assistant":
            # API 400s on whitespace-only text blocks (model often emits "\n" before a tool call); trailing space too
            txt = (m.content or "").rstrip()
            blocks = ([{"type": "text", "text": txt}] if txt else []) + [
                {"type": "tool_use", "id": t.id, "name": t.name, "input": t.arguments} for t in m.tool_calls]
            out.append({"role": "assistant", "content": blocks or [{"type": "text", "text": "."}]})
        else:
            out.append({"role": "user", "content": m.content})
    return out


_EPH = {"type": "ephemeral"}  # G1T078-07: 5-minute default TTL only; at most 3 markers per request


def _cached_kwargs(kw: dict, system: str, tools: list[ToolSpec], stable_chars: int, stable_tools: int) -> None:
    """TASK-078 D1: BP1 last stable tool, BP2 end of the stable system text, BP3 last block of the last message.
    Works on the adapter's own dicts only; the engine's ChatMessage objects are never touched."""
    sc = max(0, min(stable_chars, len(system)))
    if 0 < sc < len(system):
        kw["system"] = [{"type": "text", "text": system[:sc], "cache_control": dict(_EPH)}, {"type": "text", "text": system[sc:]}]
    elif sc:
        kw["system"] = [{"type": "text", "text": system, "cache_control": dict(_EPH)}]
    if tools and stable_tools > 0:
        kw["tools"][min(stable_tools, len(tools)) - 1]["cache_control"] = dict(_EPH)
    last = kw["messages"][-1] if kw["messages"] else None
    if last is not None:
        if isinstance(last["content"], str):
            last["content"] = [{"type": "text", "text": last["content"]}]
        if last["content"]:
            last["content"][-1]["cache_control"] = dict(_EPH)


def _whole(raw: str, stop_reason: str | None) -> bool:
    """Eager input is not validated by the API and the SDK parses a cut-off one without an error, so check it here."""
    if not raw:  # a tool without input, unless the answer stopped before the input began
        return stop_reason not in ("max_tokens", "refusal")
    try:
        return isinstance(json.loads(raw), dict)
    except ValueError:
        return False


class AnthropicAdapter:
    name = "anthropic"

    def __init__(self, api_key: str | None = None, client=None):
        self._c = client or anthropic.AsyncAnthropic(api_key=api_key)

    async def stream(self, *, model: str, system: str, messages: list[ChatMessage], tools: list[ToolSpec],
                     max_output_tokens: int, effort: Effort, timeout_s: float, stable_chars: int = 0,
                     stable_tools: int = 0):
        kw = dict(model=model, system=system, messages=to_api_messages(messages), max_tokens=max_output_tokens,
                  output_config={"effort": EFFORT[effort]}, timeout=timeout_s)
        if tools:
            # eager: without it the API holds back each large input value until it is complete; a project report was
            # silent for 40 s and hit the idle timeout
            kw["tools"] = [{"name": t.name, "description": t.description, "input_schema": t.parameters,
                            "eager_input_streaming": True} for t in tools]
        _cached_kwargs(kw, system, tools, stable_chars, stable_tools)
        kw["timeout"] = max(timeout_s, FIRST_EVENT_S)  # httpx read timeout must outlast a silent think
        loop, raw = asyncio.get_running_loop(), {}  # raw: content block index -> tool input text
        try:
            async with self._c.messages.stream(**kw) as s:
                it, nxt, writing, last = s.__aiter__(), None, False, loop.time()
                try:
                    while True:
                        if nxt is None:
                            nxt = asyncio.ensure_future(it.__anext__())
                        done, _ = await asyncio.wait({nxt}, timeout=BEAT_S)
                        if not done:
                            if loop.time() - last > (timeout_s if writing else FIRST_EVENT_S):
                                raise ProviderError("timeout", retryable=True)
                            yield StreamEvent("alive")
                            continue
                        try:
                            ev = nxt.result()
                        except StopAsyncIteration:
                            break
                        except ValueError:  # the SDK could not parse a tool input; its text holds model output
                            raise ProviderError("unavailable", retryable=True) from None
                        finally:
                            nxt = None
                        writing, last = ev.type in ("text", "input_json"), loop.time()
                        if ev.type == "content_block_delta" and ev.delta.type == "input_json_delta":
                            raw[ev.index] = raw.get(ev.index, "") + ev.delta.partial_json
                        if ev.type == "text":
                            yield StreamEvent("text", text=ev.text)
                        else:  # thinking, tool input json, block starts: progress, not output
                            yield StreamEvent("alive")
                finally:
                    if nxt is not None:
                        nxt.cancel()
                final = await s.get_final_message()
            for i, b in enumerate(final.content):
                if b.type == "tool_use":
                    ok = _whole(raw.get(i, ""), final.stop_reason)
                    yield StreamEvent("tool_call", tool_call=ToolCall(b.id, b.name, dict(b.input or {}) if ok else {}, cut=not ok))
            fu = final.usage
            u = Usage(fu.input_tokens or 0, fu.output_tokens or 0, getattr(fu, "cache_read_input_tokens", None) or 0,
                      getattr(fu, "cache_creation_input_tokens", None) or 0)
            yield StreamEvent("usage", usage=u)
            if final.stop_reason is None:  # the stream ended without its last event: half an answer is not an answer
                raise ProviderError("unavailable", retryable=True)
            yield StreamEvent("done", stop_reason=_STOP.get(final.stop_reason, "end"))
        except ProviderError:
            raise
        except Exception as e:  # the SDK lets raw errors through: a connection lost mid-stream, a stream without events
            raise map_error(e) from None

    async def complete(self, *, model: str, system: str = "", prompt: str, max_output_tokens: int,
                       timeout_s: float) -> tuple[str, Usage]:
        try:
            r = await self._c.messages.create(model=model, max_tokens=max_output_tokens, timeout=timeout_s,
                                              output_config={"effort": "low"},
                                              messages=[{"role": "user", "content": prompt}])
            return ("".join(b.text for b in r.content if b.type == "text"),
                    Usage(r.usage.input_tokens or 0, r.usage.output_tokens or 0))
        except Exception as e:
            raise map_error(e) from None

    async def describe_image(self, *, model: str, image: bytes, mime: str, prompt: str, timeout_s: float) -> tuple[str, Usage]:
        """Vision: one base64 image block + text block. Returns (text, usage); empty text = blocked."""
        blk = {"type": "image", "source": {"type": "base64", "media_type": mime, "data": base64.b64encode(image).decode()}}
        try:
            r = await self._c.messages.create(model=model, max_tokens=1500, timeout=timeout_s,
                                              messages=[{"role": "user", "content": [blk, {"type": "text", "text": prompt}]}])
            return "".join(b.text for b in r.content if b.type == "text"), Usage(r.usage.input_tokens or 0, r.usage.output_tokens or 0)
        except Exception as e:
            raise map_error(e) from None

    async def list_models(self) -> set[str]:
        try:
            return {m.id async for m in self._c.models.list()}
        except Exception as e:
            raise map_error(e) from None
