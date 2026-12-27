"""Google adapter (spec 3.2). The token is GOOGLE_API_TOKEN, passed explicitly (not the SDK's default env name)."""
import asyncio
import base64
import hashlib
import json
import math
import time
from dataclasses import dataclass

from google import genai
from google.genai import errors, types

from core.budget import prices
from core.interfaces import ChatMessage, Effort, ProviderError, StreamEvent, ToolCall, ToolSpec, Usage

# Thinking budget table (tokens). low = thinking off. Thought parts are never surfaced (include_thoughts=False).
THINKING_BUDGET = {"low": 0, "medium": 1024, "high": 4096}
MIN_COMPLETE_TOKENS = 256  # 64 still came back empty 2 of 3 times (thinking used ~60)
_FINISH_SAFETY = {"SAFETY", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII", "RECITATION", "IMAGE_SAFETY"}
# TASK-079 explicit context cache of the stable prefix (spec R1)
GCACHE_MIN_CHARS = 16_384  # about 4,096 tokens, the Gemini 3 minimum
GCACHE_MARGIN_S = 60  # > PROVIDER_IDLE_TIMEOUT_S
GCACHE_MAX_LIVE = 8
GCACHE_CREATE_TIMEOUT_S = 8
GCACHE_COOLDOWN_S = 300
SEARCH_PROMPT = "Search the web and answer briefly. Query: "


def map_error(e: Exception) -> ProviderError:
    code = getattr(e, "code", None)
    if isinstance(e, errors.APIError) and isinstance(code, int):
        if code == 429:
            return ProviderError("rate_limited", retryable=True)
        if code in (401, 403):
            return ProviderError("auth")
        if code == 404:
            return ProviderError("model_not_found")
        if code < 500:
            return ProviderError("bad_request")
    return ProviderError("unavailable", retryable=True)


def to_contents(messages: list[ChatMessage]) -> list[types.Content]:
    out: list[types.Content] = []
    for m in messages:
        if m.role == "tool":
            part = types.Part.from_function_response(name=m.name or "tool", response={"result": m.content})
            if out and out[-1].role == "user" and out[-1].parts and out[-1].parts[-1].function_response:
                out[-1].parts.append(part)
            else:
                out.append(types.Content(role="user", parts=[part]))
        elif m.role == "assistant":
            parts = ([types.Part(text=m.content)] if m.content else []) + [
                types.Part(function_call=types.FunctionCall(id=t.id, name=t.name, args=t.arguments),
                           thought_signature=t.signature)
                for t in m.tool_calls]
            out.append(types.Content(role="model", parts=parts or [types.Part(text=".")]))
        else:
            out.append(types.Content(role="user", parts=[types.Part(text=m.content)]))
    return out


def _usage(md) -> Usage:
    if md is None:
        return Usage()
    out = (getattr(md, "candidates_token_count", None) or getattr(md, "response_token_count", None) or 0)
    cached = getattr(md, "cached_content_token_count", None) or 0  # promptTokenCount includes cached tokens (P-PC2)
    return Usage(max(0, (md.prompt_token_count or 0) - cached), out + (md.thoughts_token_count or 0), cached, 0)


@dataclass
class _Entry:
    name: str
    usable_until: float
    tokens: int
    unbilled: bool
    model: str = ""


class GoogleAdapter:
    name = "google"

    def __init__(self, api_token: str | None = None, client=None, tts_client=None, log=None, paid_tier: bool = False):
        self._log, self._paid = log, paid_tier  # G1T079-01: the explicit cache stores the prefix at Google, paid tier only
        self._gc: dict[str, _Entry] = {}
        self._gc_inflight: dict[str, asyncio.Task] = {}
        self._gc_cool: dict[str, float] = {}
        self._gc_owed: dict[str, int] = {}  # per model: write tokens of dropped/expired unbilled entries, billed by the next usage event on that model (G1T079-02, GC2-01)
        self._c = client or genai.Client(api_key=api_token)
        # TTS moved to the Interactions API (v1beta); generateContent now rejects speechConfig (live 400, 2026-11-30)
        self._tts = tts_client or (genai.Client(api_key=api_token, http_options={"api_version": "v1beta"}) if client is None else client)

    def _glog(self, event: str, level: str = "INFO", **f) -> None:
        if self._log:
            self._log.write_log("provider", event, level, **f)  # model, key[:12], codes and counts only

    def _gc_forget(self, key: str, e: _Entry) -> None:
        if self._gc.get(key) is e:
            del self._gc[key]
        if e.unbilled:
            e.unbilled = False
            self._gc_owed[e.model] = self._gc_owed.get(e.model, 0) + e.tokens

    async def _gc_create(self, model: str, key: str, stable: str, tool_obj, chars: int) -> _Entry | None:
        t0 = time.monotonic()
        try:
            r = await self._tts.aio.caches.create(model=model, config=types.CreateCachedContentConfig(
                system_instruction=stable, tools=[tool_obj], ttl=f"{prices.EXPLICIT_CACHE_TTL_S}s",
                http_options=types.HttpOptions(timeout=10_000)))
            tok = getattr(getattr(r, "usage_metadata", None), "total_token_count", None) or math.ceil(chars / 2)
            e = self._gc[key] = _Entry(r.name, t0 + prices.EXPLICIT_CACHE_TTL_S - GCACHE_MARGIN_S, tok, True, model)
            self._gc_cool.pop(key, None)  # drop a waiter-timeout cool-down so a later 404 can recreate (R9)
            self._glog("gcache.created", model=model, key=key[:12], tokens=tok)
            return e
        except Exception as ex:
            code = map_error(ex).code
            self._gc_cool[key] = math.inf if code == "bad_request" else time.monotonic() + GCACHE_COOLDOWN_S
            self._glog("gcache.fallback", "WARNING", model=model, key=key[:12], stage="create", error=code)
            return None
        finally:
            self._gc_inflight.pop(key, None)

    async def _gc_acquire(self, model: str, key: str, stable: str, tool_obj, chars: int) -> _Entry | None:
        now = time.monotonic()
        for k, e in [(k, e) for k, e in self._gc.items() if now >= e.usable_until]:
            self._gc_forget(k, e)
        self._gc_cool = {k: u for k, u in self._gc_cool.items() if u > now}
        if e := self._gc.get(key):
            return e
        if key in self._gc_cool:
            return None
        if (t := self._gc_inflight.get(key)) is None:  # no await from here to the insert (single flight)
            if len(self._gc) + len(self._gc_inflight) >= GCACHE_MAX_LIVE:
                self._gc_cool[key] = now + GCACHE_COOLDOWN_S
                self._glog("gcache.skip", model=model, key=key[:12], reason="full")
                return None
            t = self._gc_inflight[key] = asyncio.create_task(self._gc_create(model, key, stable, tool_obj, chars))
        try:  # a cancelled or timed-out waiter never cancels the create
            return await asyncio.wait_for(asyncio.shield(t), GCACHE_CREATE_TIMEOUT_S)
        except TimeoutError:  # DEF-01: later callers skip instead of re-waiting; the task overwrites or clears this
            if not t.done():
                self._gc_cool.setdefault(key, time.monotonic() + GCACHE_COOLDOWN_S)
            self._glog("gcache.fallback", "WARNING", model=model, key=key[:12], stage="create", error="timeout")
            return None

    async def stream(self, *, model: str, system: str, messages: list[ChatMessage], tools: list[ToolSpec],
                     max_output_tokens: int, effort: Effort, timeout_s: float, stable_chars: int = 0,
                     stable_tools: int = 0):
        # timeout_s is enforced by the engine as a per-event idle timeout. Implicit caching needs a static prefix:
        # the stable system text stays in system_instruction, the volatile tail rides as the first part of the first user turn.
        sc = max(0, min(stable_chars, len(system)))
        contents = to_contents(messages)
        stable, split = system, False
        if 0 < sc < len(system) and contents and contents[0].role == "user":
            stable, split = system[:sc], True
            contents[0].parts.insert(0, types.Part(text=system[sc:]))
        tool_obj = types.Tool(function_declarations=[
            types.FunctionDeclaration(name=t.name, description=t.description, parameters_json_schema=t.parameters)
            for t in tools]) if tools else None
        cfg = types.GenerateContentConfig(
            system_instruction=stable, max_output_tokens=max_output_tokens,
            thinking_config=types.ThinkingConfig(thinking_budget=THINKING_BUDGET[effort], include_thoughts=False),
            tools=[tool_obj] if tool_obj else None)
        attempts = [(self._c, cfg, None, "")]
        if (self._paid and model in prices.CACHE_STORAGE and split
                and stable_tools > 0 and len(tools) == stable_tools):
            tj = json.dumps([{"name": t.name, "description": t.description, "parameters": t.parameters} for t in tools],
                            sort_keys=True, ensure_ascii=False, separators=(",", ":"))
            if len(stable) + len(tj) >= GCACHE_MIN_CHARS:
                key = hashlib.sha256(f"{model}\0{stable}\0{tj}".encode()).hexdigest()
                ent = await self._gc_acquire(model, key, stable, tool_obj, len(stable) + len(tj))
                if ent:
                    attempts.insert(0, (self._tts, types.GenerateContentConfig(
                        cached_content=ent.name, max_output_tokens=max_output_tokens,
                        thinking_config=cfg.thinking_config), ent, key))
        for client, c, ent, key in attempts:
            saw_call, finish, usage, n, yielded, blocked = False, None, Usage(), 0, False, False
            try:
                async for chunk in await client.aio.models.generate_content_stream(
                        model=model, contents=contents, config=c):
                    if chunk.usage_metadata is not None:
                        usage = _usage(chunk.usage_metadata)
                    blocked = blocked or bool(getattr(getattr(chunk, "prompt_feedback", None), "block_reason", None))
                    for cand in chunk.candidates or []:
                        finish = cand.finish_reason or finish
                        for p in (cand.content.parts if cand.content and cand.content.parts else []):
                            if p.function_call:
                                n += 1
                                saw_call = yielded = True
                                fc = p.function_call
                                yield StreamEvent("tool_call", tool_call=ToolCall(
                                    fc.id or f"call_{n}", fc.name, dict(fc.args or {}),
                                    getattr(p, "thought_signature", None)))
                            elif p.text and not p.thought:
                                yielded = True
                                yield StreamEvent("text", text=p.text)
                break
            except ProviderError:
                raise
            except Exception as e:  # CancelledError is not an Exception: never falls back
                pe = map_error(e)
                if ent is None or yielded:
                    raise pe from None
                self._gc_forget(key, ent)
                if pe.code != "model_not_found":
                    self._gc_cool[key] = time.monotonic() + GCACHE_COOLDOWN_S
                self._glog("gcache.fallback", "WARNING", model=model, key=key[:12], stage="use", error=pe.code)
        fin = getattr(finish, "name", str(finish or ""))
        stop = "tool_use" if saw_call else "safety" if blocked or fin in _FINISH_SAFETY else \
            "max_tokens" if fin == "MAX_TOKENS" else "end"
        if ent is not None and ent.unbilled:  # R10: the first usage event after a create carries the write
            ent.unbilled = False
            usage.cache_write_tokens += ent.tokens
        usage.cache_write_tokens += self._gc_owed.pop(model, 0)
        yield StreamEvent("usage", usage=usage)
        if stop == "end" and fin in ("", "MALFORMED_FUNCTION_CALL"):  # the stream ended early, or the call was unusable
            raise ProviderError("unavailable", retryable=True)
        yield StreamEvent("done", stop_reason=stop)

    async def embed(self, text: str, *, model: str, dims: int = 768, timeout_s: float = 10.0) -> list[float]:
        """TASK-100. One Content per call: this model merges a list of strings into one mixed vector."""
        cfg = types.EmbedContentConfig(output_dimensionality=dims,
                                       http_options=types.HttpOptions(timeout=int(max(timeout_s, 10) * 1000)))
        try:
            r = await asyncio.wait_for(self._c.aio.models.embed_content(
                model=model, contents=[types.Content(parts=[types.Part(text=text)])], config=cfg), timeout_s + 2)
        except asyncio.TimeoutError:
            raise ProviderError("timeout", retryable=True) from None
        except Exception as e:
            raise map_error(e) from None
        rows = r.embeddings or []
        v = rows[0].values if len(rows) == 1 else None
        if not v or len(v) != dims or not all(map(math.isfinite, v)) or not any(v):  # all zeros cannot be scaled
            raise ProviderError("unavailable", retryable=True)
        return list(v)

    async def complete(self, *, model: str, system: str = "", prompt: str, max_output_tokens: int,
                       timeout_s: float) -> tuple[str, Usage]:
        cfg = types.GenerateContentConfig(
            # Gemini 3 counts its minimum thinking against this cap even at budget 0: 8 tokens returned '' (live 2026-11-24)
            max_output_tokens=max(max_output_tokens, MIN_COMPLETE_TOKENS), system_instruction=system or None,
            thinking_config=types.ThinkingConfig(thinking_budget=0),
            # API refuses deadlines under 10 s (400); keep the HTTP deadline legal and enforce ours locally
            http_options=types.HttpOptions(timeout=int(max(timeout_s, 10) * 1000)))
        try:
            r = await asyncio.wait_for(self._c.aio.models.generate_content(model=model, contents=prompt, config=cfg),
                                       timeout_s)
        except asyncio.TimeoutError:
            raise ProviderError("timeout", retryable=True) from None
        except Exception as e:
            raise map_error(e) from None
        return r.text or "", _usage(r.usage_metadata)

    async def generate_image(self, *, model: str, prompt: str, aspect: str | None, timeout_s: float,
                             image: bytes | None = None, mime: str | None = None) -> bytes | None:
        """Additive (TASK-015). Returns PNG/JPEG bytes, or None when the model refused (safety block).
        TASK-080: image+mime is a reference to edit; no aspect then lets the model keep the original shape."""
        cfg = types.GenerateContentConfig(
            response_modalities=["IMAGE"], image_config=types.ImageConfig(aspect_ratio=aspect) if aspect else None,
            http_options=types.HttpOptions(timeout=int(max(timeout_s, 10) * 1000)))
        try:
            r = await self._c.aio.models.generate_content(
                model=model, contents=[types.Part.from_bytes(data=image, mime_type=mime), prompt] if image else prompt, config=cfg)
        except Exception as e:
            raise map_error(e) from None
        for cand in r.candidates or []:
            for p in (cand.content.parts if cand.content and cand.content.parts else []):
                if p.inline_data and p.inline_data.data:
                    return p.inline_data.data
        fin = [getattr(c.finish_reason, "name", str(c.finish_reason or "")) for c in r.candidates or []]
        if r.prompt_feedback and r.prompt_feedback.block_reason or any(f in _FINISH_SAFETY for f in fin):
            return None
        raise ProviderError("unavailable", "no image", retryable=True)

    async def transcribe_audio(self, *, model: str, audio: bytes, mime: str, prompt: str, timeout_s: float) -> tuple[str, Usage]:
        """Additive (TASK-016): inline audio bytes (no Files API, nothing stored by us). Returns (text, usage)."""
        cfg = types.GenerateContentConfig(thinking_config=types.ThinkingConfig(thinking_budget=0),
                                          http_options=types.HttpOptions(timeout=int(max(timeout_s, 10) * 1000)))
        try:
            r = await self._c.aio.models.generate_content(
                model=model, contents=[prompt, types.Part.from_bytes(data=audio, mime_type=mime)], config=cfg)
        except Exception as e:
            raise map_error(e) from None
        return r.text or "", _usage(r.usage_metadata)

    async def describe_image(self, *, model: str, image: bytes, mime: str, prompt: str, timeout_s: float) -> tuple[str, Usage]:
        """Additive (TASK-061, F5): inline image bytes (no Files API, nothing stored by us). Returns (text, usage); empty text = blocked."""
        cfg = types.GenerateContentConfig(thinking_config=types.ThinkingConfig(thinking_budget=0),
                                          http_options=types.HttpOptions(timeout=int(max(timeout_s, 10) * 1000)))
        try:
            r = await self._c.aio.models.generate_content(
                model=model, contents=[prompt, types.Part.from_bytes(data=image, mime_type=mime)], config=cfg)
        except Exception as e:
            raise map_error(e) from None
        return r.text or "", _usage(r.usage_metadata)

    async def synthesize_speech(self, *, model: str, text: str, voice: str, timeout_s: float) -> tuple[bytes, str] | None:
        """Interactions API TTS. Returns (16-bit mono PCM, mime like 'audio/l16; rate=24000; channels=1'), or None when no audio came back."""
        try:
            it = await asyncio.wait_for(self._tts.aio.interactions.create(
                model=model,
                input=[{"type": "user_input", "content": [{"type": "text", "text": text}]}],
                response_format={"type": "audio", "mime_type": "audio/l16", "sample_rate": 24000},
                generation_config={"speech_config": [{"voice": voice}]}), timeout=max(timeout_s, 10))
        except asyncio.TimeoutError:
            raise ProviderError("timeout", retryable=True) from None
        except Exception as e:
            raise map_error(e) from None
        oa = getattr(it, "output_audio", None)
        data = getattr(oa, "data", None) if oa is not None else None
        if not data:
            return None
        if isinstance(data, str):
            data = base64.b64decode(data)
        return data, str(getattr(oa, "mime_type", "") or "audio/l16; rate=24000")

    async def list_models(self) -> set[str]:
        try:
            return {m.name.removeprefix("models/") async for m in await self._c.aio.models.list()}
        except Exception as e:
            raise map_error(e) from None

    async def web_search(self, *, model: str, query: str, timeout_s: float) -> tuple[list[dict], Usage, list[str]]:
        """Additive (TASK-063): Google Search grounding. Returns ([{uri, title}], usage, web_search_queries).
        Chunk URIs are Google redirect links; the model's own answer text and grounding_supports are never returned."""
        cfg = types.GenerateContentConfig(
            tools=[types.Tool(google_search=types.GoogleSearch())], max_output_tokens=600,
            thinking_config=types.ThinkingConfig(thinking_budget=0),
            http_options=types.HttpOptions(timeout=int(max(timeout_s, 10) * 1000)))
        try:
            r = await asyncio.wait_for(self._c.aio.models.generate_content(model=model, contents=SEARCH_PROMPT + query, config=cfg),
                                       timeout_s)
        except asyncio.TimeoutError:
            raise ProviderError("timeout", retryable=True) from None
        except Exception as e:
            raise map_error(e) from None
        gm = r.candidates[0].grounding_metadata if r.candidates else None
        res = [{"uri": c.web.uri, "title": c.web.title or ""} for c in (gm.grounding_chunks if gm else None) or []
               if c.web is not None and c.web.uri]
        return res, _usage(r.usage_metadata), [str(x) for x in (gm.web_search_queries if gm else None) or []]
