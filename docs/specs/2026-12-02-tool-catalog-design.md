# Prompt caching and a tool catalog — design (TASK-078)

Owner request 2026-12-02: personas should look things up from an index (table of contents) instead of loading every manual and tool each time; find a tool or skill only when it is needed. Owner chose option 3: turn on prompt caching first, then move rarely used, long tool descriptions behind a catalog; frequently used tools stay loaded.

## Contents
- Intent · Facts · Decisions · Constraints · Non-goals · Left to the sa spec

## Intent
Lower the cost (and, for caching, the latency) of every model call without making common work slower or less reliable.

## Facts (2026-12-02)
- Every model call sends all built-in tool schemas the persona may use: 19 built-in tools ≈ 17 KB, plus agent tools (task, approval, brainstorm, knowledge, respond, reminder, artifacts ...) ≈ 10 KB → roughly 7-8k tokens per call; a run often makes several calls.
- Already index-first: MCP (≈230 tools) behind `mcp_use` (core/mcp/gateway.py); skills behind `skill_use` `list` (core/artifacts/tools.py).
- Fragments (prompts/_fragments, 5 files, 5.7 KB) are inlined by core/agents/prompt_builder.py `build_system`; small, stay inline.
- No prompt caching anywhere (no cache_control / cachedContent in core/provider/{anthropic,google}/adapter.py).
- Voice turns are latency-sensitive (TASK-070/072).

## Decisions
- D1 Prompt caching first: Anthropic adapter marks the stable prefix (tools + system prompt) with `cache_control`; for Gemini, use what the API offers (implicit caching needs a stable prefix; explicit cachedContent only if cheap to manage). The system prompt must be ordered so the stable part comes first and per-run data (time, runtime block, conversation) comes after, so the cache actually hits. Record cache read/write tokens in usage so the saving is measurable.
- D2 Tool catalog: tools are split into "core" (always loaded) and "catalog" (index line only). A catalog tool shows as one line (name + ≤1-line purpose) in a "Tool catalog" section of the system prompt; a new agent tool `tool_use(names)` loads up to N catalog tools for the rest of the run, same pattern and guards as `mcp_use` (taint, access, run-scoped).
- D3 Which tools go to the catalog is data (a list in config/tools access file), chosen by measured use and schema size: long, rarely used tools (e.g. analysis_video, browser_chrome, security_*, analysis_code, compression, doc_create, analysis_data ...). Frequently used and voice-path tools stay core (respond, reminder, task tools, knowledge, web search, analysis_link, image, music). sa proposes the initial split from real usage logs.
- D4 Behaviour is unchanged for tools in core; a catalog tool works exactly as before once loaded. Access rules (access.toml, persona tools lists, override_only) are unchanged — the catalog only lists tools the persona may already use.

## Constraints
- Reuse the `mcp_use` mechanism rather than a second loading system where possible.
- Voice turns must not get an extra round-trip for common requests.
- Tests prove: cache markers placed and prefix stable across calls; catalog lists only allowed tools; `tool_use` loads and the tool then runs; tainted/denied paths behave like `mcp_use`.

## Non-goals
- Changing fragments into on-demand docs (too small to matter).
- Changing MCP or skill loading.

## Left to the sa spec
- Adapter changes and the cache breakpoints; system prompt reordering; usage accounting for cached tokens (prices); the core/catalog split with numbers; `tool_use` schema, limits, error tokens; interaction with tools_override (artifacts, brainstorm) and voice; tests and measurement plan (tokens per call before/after).
