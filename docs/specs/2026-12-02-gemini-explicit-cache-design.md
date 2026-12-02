# Gemini explicit context cache — design (TASK-079)

Owner request 2026-12-02: Gemini personas (Praw first) should get a cache hit across separate messages, as Claude personas already do since TASK-078.

## Contents
- Intent · Facts (live probes) · Decisions · Constraints · Non-goals · Left to the sa spec

## Intent
Every Gemini chat run re-sends the same stable prefix (system prompt + stable tools, about 8.9k tokens for Praw). Bill it at the cached rate on every message, not only on later tool rounds of the same run.

## Facts (live probes 2026-12-02, gemini-3.8-flash, google-genai 3.6.1)
- After TASK-078, live usage rows: Praw input 11.4k -> 8.9k per call (catalog). Across separate messages: cache_read 0 in 3 of 3 runs. Within one run (tool round 3 s later): cache_read 7000.
- Implicit caching is best effort: an identical 18k-token prefix (same system_instruction + tools, different user turn) sent 3 times hit 0/3 with 15 s gaps and 1/3 with 1 s gaps. Moving the stable text into the first user turn did not help (0/3).
- Explicit caching works: `caches.create(model, config=CreateCachedContentConfig(system_instruction, tools, ttl="300s"))` then `generate_content_stream(config=GenerateContentConfig(cached_content=name, thinking_config=..., max_output_tokens=...))` hit 3/3 (cached 18001 of 18018 prompt tokens, 10 s gaps).
- The caches API is v1beta only: the default client (v1) returns 404 on caches.list/create; a client with `http_options={"api_version": "v1beta"}` works (the adapter already builds one for TTS).
- A request that uses `cached_content` must not set system_instruction, tools or tool_config (400 INVALID_ARGUMENT).
- Model metadata lists `createCachedContent` for gemini-3.8-flash.
- Prices today (core/budget/prices.py): 3.8-flash input $1.50/M, CACHE read $0.15/M, write 0. Explicit caches also bill storage per token-hour (price to be verified by sa from the pricing page).
- The engine already passes `stable_chars` and `stable_tools` to the adapter (TASK-078); stable tools are the first `stable_tools` entries; message-matched MCP tools and `tool_use`-loaded tools come after.

## Decisions
- D1 Google adapter creates an explicit cache for the stable prefix: system_instruction = system[:stable_chars], tools = tools[:stable_tools], keyed by sha256 of (model, stable text, stable tool specs). Kept in an in-process map with its expiry; reused until shortly before expiry, then a new one is created. The volatile tail stays the first part of the first user turn (as today).
- D2 Use the cache only when the request's tools are exactly the stable tools (no message-matched MCP tools, no tool_use-loaded tools) and the stable prefix is large enough to be worth it; otherwise send today's request unchanged (implicit caching still applies).
- D3 Any cache create/use failure falls back to today's request in the same call (no user-visible error) and is logged with an error code only; repeated failures stop trying for a cool-down period.
- D4 Cost is recorded: creation and storage are charged to the usage row of the call that created the cache (cache_write_tokens plus a storage price for the TTL), so the budget guard stays honest. Price values go in prices.py.
- D5 Short fixed TTL (start at 10 minutes), no TTL extension calls; at most a small bounded number of live caches per process; old caches simply expire (optionally deleted on shutdown).

## Constraints
- No change to the Anthropic path, the engine's tool selection, access rules, or taint handling.
- Never log prompt text or the cache name together with content; never print the API key.
- Prompt content stored at Google for the TTL is the same stable system prompt already sent each call (paid tier confirmed: GEMINI_PAID_TIER_CONFIRMED); Gate 1 to confirm this is acceptable.
- Tests prove: cache used when tools == stable tools; not used when extra tools are present; fallback on create/use error; key changes when the prefix changes; expiry triggers re-create; usage/cost recorded.

## Non-goals
- Explicit caching for Anthropic (already cached), for vision/STT/search/TTS calls, or for conversation history.

## Left to the sa spec
- Exact thresholds (min prefix size, TTL, refresh margin, max live caches, cool-down), storage price source and the accounting formula, concurrency (two runs creating the same cache at once), shutdown cleanup, test list and the live probe after restart.
