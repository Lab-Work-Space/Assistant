# Gemini explicit context cache — spec (TASK-079)

Design: docs/specs/2026-12-02-gemini-explicit-cache-design.md. Supersedes tool-catalog spec §3.1 "No explicit cachedContent" for Gemini chat streams.

## Contents
1 Module · 2 Boundaries · 3 Logic (R1-R14) · 4 Diagram · 5 Contracts and cost · 6 Security · 7 Open questions · 8 Tests T1-T17 · 9 Live probes P-GC1-5 · 10 Gate 1 conditions

## 1 Module
core/provider/google/adapter.py (`GoogleAdapter.stream` only), core/budget/prices.py, core/agents/ext.py (one argument: pass `log`). No change to engine.py, guard.py, repo.py, the Anthropic adapter, access or taint.

## 2 Actors and boundaries
The engine calls `stream()` from one asyncio loop (core/__main__.py `asyncio.run(amain())`). The adapter calls Google v1beta `cachedContents` and `generateContent`. Trust boundary: Google stores the stable prefix for at most 600 s on the paid-tier project of the API key.

## 3 Logic
- R1 Constants (adapter): `GCACHE_MIN_CHARS = 16_384` (≈4,096 tokens at chars/4, the Gemini 3 minimum), `GCACHE_MARGIN_S = 60` (> `PROVIDER_IDLE_TIMEOUT_S` 30 s), `GCACHE_MAX_LIVE = 8`, `GCACHE_CREATE_TIMEOUT_S = 8`, `GCACHE_COOLDOWN_S = 300`. TTL from `prices.EXPLICIT_CACHE_TTL_S = 600`.
- R2 Eligibility — the cache is used only when ALL hold, else the request is today's byte for byte:
  (a) `model in prices.CACHE_STORAGE`;
  (b) `0 < sc < len(system)` and `contents[0].role == "user"` (today's split condition; the tail stays part 0 of the first user turn);
  (c) `stable_tools > 0 and len(tools) == stable_tools` (excludes tool_use / mcp_use loads, R-CTX extras and the final `tools=[]` round);
  (d) `len(stable) + len(tools_json) >= GCACHE_MIN_CHARS`;
  (e) key not cooling down;
  (f) key live, or fewer than 8 live entries after pruning expired ones.
- R3 Key: `sha256(model + "\0" + stable + "\0" + tools_json)`, `tools_json = json.dumps([{"name","description","parameters"} for t in tools[:stable_tools]], sort_keys=True, ensure_ascii=False, separators=(",",":"))`. Logs show `key[:12]` only.
- R4 Entry in `self._gc: dict[key, _Entry]`: `_Entry(name, usable_until=t0 + TTL - MARGIN, tokens, unbilled: bool)`; `t0 = time.monotonic()` before the create; live while `monotonic() < usable_until`.
- R5 Single-flight: `self._gc_inflight: dict[key, asyncio.Task]`. The first caller starts `asyncio.create_task(_create(...))`; every caller (creator included) does `await asyncio.wait_for(asyncio.shield(task), GCACHE_CREATE_TIMEOUT_S)`. The task writes the entry or the cool-down, then removes itself from `_gc_inflight`, so a cancelled caller never cancels the create or hangs waiters. On failure every waiter falls back.
- R6 Create: `await self._tts.aio.caches.create(model=model, config=types.CreateCachedContentConfig(system_instruction=stable, tools=[<same Tool built today from tools[:stable_tools]>], ttl="600s", http_options=types.HttpOptions(timeout=10_000)))` on the v1beta client `self._tts`. `tokens = r.usage_metadata.total_token_count`, or `ceil(chars/2)` if None (never low).
- R7 Cached request on the v1beta client (`self._tts.aio.models.generate_content_stream`; confirmed by live probe 2026-12-02, 3/3 hits) with `GenerateContentConfig(cached_content=name, max_output_tokens=..., thinking_config=...)` and NO `system_instruction`, `tools`, `tool_config` (they return 400).
- R8 Fallback: a create or use failure falls back to today's request in the same `stream()` call on the v1 client `self._c`, only before the first event is yielded. After any yield, errors propagate exactly as today; no second request. A 429/5xx that also fails on the fallback surfaces as today.
- R9 Cool-down per key (`self._gc_cool: dict[key, until]`): create 400 `bad_request` → `inf` (process life); other create error or timeout → 300 s; use failure 404 `model_not_found` (expired/gone) → drop entry, no cool-down; other use failure → drop entry + 300 s; cap of 8 reached → 300 s for that key. Live entries are never evicted.
- R10 Accounting: the first usage event yielded by any `stream()` while `entry.unbilled` adds `cache_write_tokens = entry.tokens` and clears the flag; also on the fallback path when an unbilled entry is dropped. Concurrency can only over-count.
- R11 Logging: `GoogleAdapter(c.google_api_token, log=ctx.log)` in ext.py, default `log=None`. Component `"provider"`: `gcache.created` INFO (model, key, tokens); `gcache.fallback` WARNING (model, key, stage=create|use, error=map_error(e).code|"timeout"); `gcache.skip` INFO (model, key, reason=full) once when the cool-down starts.
- R12 Shutdown: no delete call. Orphans expire within 600 s and were charged at full TTL. Bound: 8 × ≈18k tokens × $1/M/h × 1/6 h ≈ $0.024.
- R13 Read/input mapping unchanged (`_usage`, P-PC2): `cached_content_token_count` → `cache_read_tokens`.
- R14 Out of scope: `complete`, vision, STT, TTS, search, Anthropic.

## 4 Diagram
```mermaid
sequenceDiagram
    participant E as Engine
    participant A as GoogleAdapter
    participant G as Gemini v1beta
    E->>A: stream(system, tools, stable_chars, stable_tools)
    A->>A: eligible? key=sha256(model, stable, tools)
    alt live entry
        A->>G: generateContentStream(cached_content=name, contents=[tail+msgs])
    else no entry, single-flight
        A->>G: caches.create(system_instruction, tools, ttl=600s) [8 s]
        G-->>A: name, total_token_count
        A->>G: generateContentStream(cached_content=name)
    end
    alt error before first yield
        A->>A: drop or cool-down, log gcache.fallback
        A->>G: today's request (v1, system_instruction + tools)
    end
    G-->>A: chunks + usage_metadata
    A-->>E: text/tool_call, usage(cache_read, cache_write if unbilled), done
```

## 5 Contracts and cost
- prices.py: `CACHE_STORAGE = {"gemini-3.8-flash": 1_000_000}` (micro-USD per 1M tokens per hour); `EXPLICIT_CACHE_TTL_S = 600`; `CACHE["gemini-3.8-flash"] = (150_000, 1_666_667)` (write = input 1_500_000 + ceil(1_000_000 × 600/3600)).
- Source: aistudio.google.com/docs/pricing (ai.google.dev redirects), checked 2026-12-02, Gemini 3.8 Flash paid: input $0.75→$1.50 from 2027-01-01; cached input $0.075→$0.15; storage $0.50→$1.00 per 1M tokens/hour. The file uses the 2027 list prices (existing rule).
- Creation billed at full input rate is assumed (never under-count); docs do not state it.
- Implicit caching never sets write tokens; its cost is unchanged. Guard `_cost` unchanged. No migration (0012 columns exist).

## 6 Security
- Cached content = only the stable block already sent each call (wrapper, body, fragments, roster, system_extra, overlay, catalog, voice note) + stable tool specs. No messages, tool results or Now/Channel. Built before any tool round, so tainted content cannot enter. Paid tier (GEMINI_PAID_TIER_CONFIRMED). TTL ≤ 600 s.
- Cache name usable only with the API key; never logged. Logs carry key[:12], codes and counts only; no prompt text, no API key.
- Limits: ≤ 8 live caches, 8 s create timeout, single-flight, per-key cool-downs. Identical keys = identical text, so a shared cache leaks nothing between personas.

## 7 Open questions
- OQ-1 Conservative creation billing (full input + 10 min storage); verify against billing in P-GC5.
- OQ-2 Gate 1: accept prefix storage at Google for ≤ 10 min.
- OQ-3 Resolved: v1beta cached generate confirmed live (probe 2026-12-02).

## 8 Tests (new tests/test_gemini_cache.py; fakes with `create` / `generate_content_stream`; monotonic monkeypatched)
- T1 Eligible call: one create with `stable`, `tools[:n]`, ttl "600s" on the beta client; generate config has `cached_content`, and system_instruction/tools/tool_config None; tail is `contents[0].parts[0]`.
- T2 Second call (different tail/messages): no create, same name.
- T3 Extra tool: no create, today's config.
- T4 Ineligible, no create: stable_tools=0 with tools=[]; sc=0; sc=len(system); first turn not user; < 16,384 chars; model "m". Existing fakes unchanged.
- T5 Key changes with stable text, a tool spec, or model.
- T6 Monotonic past `usable_until` → new create.
- T7 Create 400 → fallback with today's request, log fallback/create/bad_request, never retried; create 500 → no retry within 300 s, retry after.
- T8 Create timeout → fallback.
- T9 Use failure before first chunk → fallback; 400 → cool-down; 404 → next call recreates.
- T10 Error after first text → ProviderError, exactly one generate call.
- T11 Two concurrent calls → one create; write billed once.
- T12 Creator cancelled mid-create → waiter gets the cache and bills the write.
- T13 Usage: first call write = total_token_count, read/input mapped; second call write 0; fallback after create-then-use-failure carries the write.
- T14 9th key → no create, logs skip; pruned expired entries free a slot.
- T15 Write price = input + ceil(storage × TTL/3600); every CACHE_STORAGE key in TOKEN; `_cost("gemini-3.8-flash", Usage(100,10,8000,8000), "chat", 0) == 14759`.
- T16 Canary in stable text, cache name and key never appears in a gcache.* line.
- T17 Full suite passes; no Anthropic, engine or guard diff.

## 9 Live probes (after restart, Praw)
- P-GC1 Two messages 30 s apart: row 1 write ≈8.9k and read > 0; row 2 write 0, read ≈ prefix; `gcache.created` once.
- P-GC2 A message matching an MCP tool: no create, write 0.
- P-GC3 After > 10 min idle: a new create.
- P-GC4 Forced create failure (dev copy): the user still gets a reply.
- P-GC5 Next-day Cloud billing caching SKUs ≤ our recorded write cost.

## 10 Gate 1 conditions
Verdict CONDITIONAL_APPROVE (docs/security/2026-12-02-gate1-gemini-explicit-cache.md). OQ-2 is accepted. Before the build, fold G1T079-01..03 into §3. G1T079-04..08 are Gate 2 acceptance items.
- G1T079-01 R2(g): the cache is used only when `config.gemini_paid_tier_confirmed` is true; ext.py passes it next to `log`. Test: with the flag False, no create is made and the request matches today's byte for byte.
- G1T079-02 Dropped, expired or pruned unbilled entries add their tokens to `self._gc_owed`, which the next yielded usage event bills. Tests: create OK, use 500, fallback 500, then the next call carries the write; an expired unbilled entry is billed once.
- G1T079-03 The cap counts live plus in-flight creates. No `await` between the `_gc_inflight` lookup and the insert. Expired `_gc_cool` entries are pruned on each call. Only the create task sets a create cool-down. The fallback never catches `CancelledError`.
- G1T079-04 T16 captures all log output and exception text from `stream()` and the engine run, with fakes whose error messages hold the cache name and a canary. Neither appears anywhere; no `str(e)`, no `exc_info`.
- G1T079-05 T10 also covers a tool_call yielded before the error (one generate call, ProviderError). T9 covers an error after a usage-only chunk (fallback allowed, usage never yielded twice).
- G1T079-06 An engine-level test runs the real `Engine.run` twice with a fake client and the real BudgetGuard. Row 1 write equals the create tokens, row 2 write is 0, and `cost_micro_usd` matches `_cost`.
- G1T079-07 The P-GC5 billing comparison closes OQ-1. If billing is higher, prices.py is fixed first.
- G1T079-08 `CreateCachedContentConfig` carries no `display_name` and no `contents`, asserted in T1.
