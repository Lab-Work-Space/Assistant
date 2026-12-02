# Prompt caching and a tool catalog — specification (TASK-078)

Source: sa Specification Handoff Brief, 2026-12-02. Design: docs/specs/2026-12-02-tool-catalog-design.md (D1-D4, owner chose option 3). Requires security Gate 1.

## Contents
- 1 Module · 2 Boundaries
- 3 Logic: 3.1 caching · 3.2 system prompt order · 3.3 core/catalog split · 3.4 tool_use · 3.5 usage · 3.6 known misses
- 4 Diagrams · 5 Contracts · 6 Security · 7 Tests and measurement · 8 Open questions (decided) · 9 Book chapters

## 1 Module
core/provider/{anthropic,google}/adapter.py; core/agents/engine.py (`_run`, `_provider_round`); core/agents/prompt_builder.py (`build_system`); core/tools_builtin/{service,access}.py, tools/access.toml; core/interfaces.py (`Usage`), core/budget/{prices,guard,repo}.py; migration 0012.

## 2 Boundaries
Engine → provider APIs (Anthropic Messages, Gemini generateContent). Trust boundary unchanged: tool descriptions and catalog lines come from code; user text stays in `wrap_untrusted`. tool_use runs in-process and only changes the run-local `allowed` list.

## 3 Logic

### 3.1 Caching (D1)
Anthropic (official prompt-caching docs; prefix order tools → system → messages; ≤4 breakpoints; min 512 tokens on 5.5 models, shorter prompts silently not cached; 5-minute TTL; write 1.25x, read 0.05x Opus/Sonnet 5.5, 0.1x Haiku 5.5 — Gate/tester to confirm against the docs; `input_tokens` excludes cached; tool changes invalidate everything after; 20-block lookback):
- BP1 `cache_control` on `tools[stable_tools-1]`.
- BP2 on the stable system block: system becomes 2 text blocks, stable (marked) then tail.
- BP3 on the last content block of the last message every round (string `content` becomes `[{"type":"text",...}]`).
- 3 markers total, all `{"type":"ephemeral"}`; no 1h TTL.

Gemini: implicit caching only (on by default for 2.5+, no setup or storage fee, 90% off on 3.8 Flash, ≥4,096 tokens, needs a static prefix). The adapter sets `system_instruction` = stable part; the tail goes in as the first `Part` of the first user `Content`. No explicit `cachedContent`.

### 3.2 System prompt order (`build_system`)
- Stable block: wrapper | body | fragments | `## Runtime\nAgents (...)` roster | `system_extra` | overlay (same G033-04 drop rule and secret check) | `## Tool catalog` (only when not empty) | `voice_note` (VOICE_NOTE moves from engine.py into the stable block).
- Tail: `Now: …\nChannel: …`.
- Text = stable + "\n" + tail; `stable_chars = len(stable) + 1`. `mask_secrets` runs on the full text as today.

### 3.3 Core/catalog split (D3)
Sizes = description+schema chars from each SPEC (chars/4 estimate, ±15%); calls = `tool.call` counts in the dev log (285 calls, 251 runs, 2026-11-24..12-02; weak evidence, most switches off in dev).

Core (every call): analysis_link 620/5, analysis_image 570/3, analysis_pdf 830/1, analysis_docs 850/1, analysis_code 720/7 (DEV/IT/DAT), discord_music 790/20 (voice), web_search 330/0 (voice). All agent tools stay core: respond, task_*, approval_*, knowledge_*, reminder, image, mcp_use, skill_use, code_task, artifact_request.

Catalog (index line only): data_analyze 2300, doc_create 1650, calc 950, compression 900, browser_chrome 870, security_code 620, screen_capture 550, cmd 520, analysis_video 500, analysis_security 450, analysis_audio 410, security_site 400 (all 0 calls).

Net saving per call with every switch on (minus ~90 chars per catalog line and a 450-char tool_use spec): "*" persona ≈1.6k tok; DSN/MKT/PRD ≈1.7k; DEV/IT ≈1.9k; Praw ≈2.15k (built-in total before ≈3.7k tok). Zero for switches that are off.

### 3.4 tool_use
Membership is data: row key `catalog = true` in tools/access.toml. The split happens in the engine after `initial()`; `BuiltinTools.initial()` and `access.load()` return the same values as today.
Engine order: (1) `for_agent`; (2) `mcp_use` only (message-matched MCP tools held back); (3) artifacts; (4) code; (5) built-in core tools, plus `tool_use` when the catalog is not empty; (6) reminders; (7) `stable_tools = len(allowed)`, then `allowed += rctx`. The whole tool assembly moves above `build_system`; `tctx.offered = allowed` stays the same list object (R-CTX G040-05).
Handler, per name in order: `ctx.offered is None` → `not_allowed`; already offered → "already loaded"; `n in catalog and allowed(persona, n)` else `not_allowed`; `tool_enabled` else `tool_disabled`; then `ctx.offered.extend(specs)` appended at the end so BP1 survives.
Taint: `cmd` and `screen_capture` refuse tainted runs, so a tainting loader would break D4. `"tool_use"` joins `UNTAINTED` (engine.py); its result is fixed server text. Gate 1 decides (G-Q1).

### 3.5 Usage
Anthropic: `cache_read_input_tokens`, `cache_creation_input_tokens` (None→0). Gemini: `cache_read = cached_content_token_count`, `input = max(0, prompt_token_count − cached)` (assumes prompt includes cached; probe P-PC2), write 0. Engine adds cache fields into `res.usage` and `agent.run_done`. The `:est` path is unchanged.

### 3.6 Known cache misses
(a) round after tool_use/mcp_use load: BP1 hits, system and messages rewritten once (+0.25x); (b) `max_tool_rounds` final round with `tools=[]`: full miss; (c) switch/access/persona/overlay/roster change: one rewrite; (d) >5 min idle per persona+model; (e) voice `cheap_model` has its own cache. Expected on a hit: prefix ≈8-10k tok; Sonnet 5.5 $0.018 → $0.0009 per call; Opus 5.5 $0.036 → $0.0018; a write breaks even after one hit; rounds 2+ always hit. Gemini personas (Praw, Somo, Bass) ≥6k prefix tokens after the trim (P-PC2 confirms).

## 4 Diagrams
```mermaid
sequenceDiagram
    participant E as Engine
    participant B as BuiltinTools
    participant A as Adapter
    participant M as ModelAPI
    E->>B: initial(persona)
    B-->>E: core specs + catalog specs
    E->>A: stream(system, stable_chars, tools, stable_tools)
    A->>M: tools[BP1] + system[stable BP2, tail] + msgs[BP3]
    M-->>A: tool_use names=["doc_create"]
    A-->>E: tool_call tool_use
    E->>B: use(ctx, names)
    alt allowed and enabled
        B-->>E: ok, offered.extend at end
    else refused
        B-->>E: tool_refused:not_allowed or tool_disabled
    end
    E->>A: next round, tools grew after BP1
    A->>M: BP1 hit, BP2/BP3 rewrite
```
```mermaid
flowchart TD
    W["wrapper + body + fragments"] --> R["roster + system_extra + overlay"]
    R --> C["Tool catalog + voice note"]
    C --> BP2["BP2 stable end"]
    BP2 --> T["tail: Now + Channel"]
```

## 5 Contracts
- `Usage(input_tokens=0, output_tokens=0, cache_read_tokens=0, cache_write_tokens=0)` (new fields last).
- `Provider.stream(..., stable_chars: int = 0, stable_tools: int = 0)`; 0 = no marker; clamped to len. All fakes take `**kw`.
- `build_system(persona, roster, config, req, now=None, overlay="", catalog=(), voice_note="") -> tuple[str, int]` (engine is the only caller).
- Catalog line: `- <name>: <first sentence of description, ≤120 chars>`, sorted by name. Header: "These tools are not loaded. Call tool_use with their names first, then use them."
- tool_use (registered once, override_only=True, timeout 5 s):
```json
{"type":"object","additionalProperties":false,"required":["names"],"properties":{"names":{"type":"array","minItems":1,"maxItems":4,"uniqueItems":true,"items":{"type":"string","pattern":"^[a-z][a-z0-9_]{0,63}$"}}}}
```
- Results: ok `loaded: a, b; already loaded: c; refused: d (not_allowed)`; none loaded → `tool_refused:not_allowed` | `tool_refused:tool_disabled`; schema violation → `invalid_arguments`. Log `tools.catalog_load` agent, run, loaded names, refused count.
- access.toml row keys: `depts` (required), `catalog` (optional bool); other key → `access_unknown_key`, non-bool → `access_bad_catalog`; both invalidate the whole file (fail closed). New `access.catalog(path, names) -> frozenset` sharing one parser with `load`.
- prices.CACHE (micro-USD per 1M tokens, read / write; keys MUST equal the TOKEN table keys, e.g. `claude-opus-5-5`, G1T078-06): opus-5-5 200_000 / 5_000_000; sonnet-5-5 100_000 / 2_500_000; haiku-5-5 10_000 / 125_000; gemini-3.8-flash 150_000 / 0; gemini-3.1-flash-lite 250_000 / 0 (no listed discount); unknown 4_000_000 / 5_000_000 (never under-count). guard `_cost` adds `read*cr + write*cw` in the token and search branches.
- PASTE VERBATIM core/migration/versions/0012_usage_cache.sql:
```sql
ALTER TABLE usage_events ADD COLUMN cache_read_tokens INTEGER NOT NULL DEFAULT 0 CHECK (cache_read_tokens >= 0);
ALTER TABLE usage_events ADD COLUMN cache_write_tokens INTEGER NOT NULL DEFAULT 0 CHECK (cache_write_tokens >= 0);
```
  `repo.insert_usage` and the `budget.record_failed` log take both fields.

## 6 Security
- No new capability: the catalog lists only tools in `initial()` (allowed and enabled); tool_use re-checks both at load; call-time guards unchanged (registry `is spec`, schema, needs_human_trigger, approver, sandbox, taint).
- G-Q1: tool_use in UNTAINTED; a loaded tool's own result still taints the run.
- Override runs (approval review, brainstorm, summaries, voice session) get no catalog and no tool_use (`offered` None → `not_allowed`).
- Prompt changes: overlay moves before Now/Channel, still wrapped, dropped never sliced (G033-04), secret check over the full text. On Gemini only Now/Channel move into the user turn; `system_extra` stays in the system prompt.
- Cache contents: Anthropic keeps the prefix (tools, system, conversation up to BP3) 5 min, isolated per org; Gemini implicit caching already on by default.
- Logs: tool names and counts only. Costs never under-counted.
- Limits: ≤4 names per call; total bounded by the catalog; run caps unchanged.

## 7 Tests and measurement
- T1 Anthropic kwargs: 2 system blocks, marker only on the first; exactly one tool marker at stable_tools-1; last message block marked; ≤3 markers; tools=[] → no BP1.
- T2 Usage mapping both adapters, None→0.
- T3 Gemini: system_instruction == stable; tail is part 0 of contents[0].
- T4 Two runs with different now and text → byte-equal stable block and first stable_tools specs.
- T5 `_cost` with cache tokens per model and the unknown model.
- T6 0012 columns present; old rows read 0.
- T7 access parse with `catalog` (good, bad, unknown key → fail closed).
- T8 Catalog shows only allowed+enabled tools per dept and Praw; no tool_use or section when the catalog is empty.
- T9 tool_use loads → tool appended last → its call runs; same call before loading → tool_not_allowed.
- T10 Refusals: other dept, unknown name, core name, switch off, override run, maxItems 5, duplicate.
- T11 (G1T078-01) through the real Engine, Registry and BuiltinTools: (a) untainted run: the tool_use call itself leaves the run untainted, then cmd runs (cmd's own result then taints, as before: cmd is not in UNTAINTED); (b) tainted run: tool_use is accepted (untainted itself) and loads cmd, then cmd still returns `tainted_run` (call-time guard unchanged).
- T12 R-CTX tools after stable_tools; `tctx.offered is allowed`.
- T13 Voice run: discord_music, reminder, web_search offered in round 0.
- T14 Prompt order and G033-04.
- Probes: P-PC1 Anthropic second call within 5 min has cache_read ≈ first call's cache_creation; P-PC2 Gemini cached_content_token_count > 0 and prompt includes cached; P-PC3 after tool_use, cache_read ≥ BP1 prefix.
- Measurement: M1 usage_events per model, purpose 'chat', 3 days before/after: (input+read+write)/calls and cost; M2 exact prefix size per persona from the first call's cache_creation; M3 `tools.catalog_load` counts — a tool loaded in >20% of a persona class's runs is promoted to core via access.toml.
- Invalidated assertion: tests/test_overlay_prompt.py:32 `s.endswith("\n\n"+block)` → `block` appears before `"\nNow: "` and `s.endswith("Channel: …")`. Still valid: test_overlay_prompt.py:60, test_growth_e2e.py:121, test_policy.py:39-48, test_tb_framework.py:97-104, 128-129.

## 8 Open questions (decided by main, 2026-12-02)
- OQ-1 analysis_code stays core (7 calls): yes.
- OQ-2 calc and analysis_audio to the catalog: yes.
- OQ-3 5-minute TTL only: yes.
- OQ-4 tool_use untainted: yes, subject to Gate 1 (G-Q1).
- OQ-5 agent tools stay core in v1: yes.
- OQ-6 Anthropic `defer_loading` + `tool_reference`: deferred (Anthropic-only).
- OQ-7 design-study fragment gets one line "load browser_chrome / analysis_video with tool_use first": yes.

## 9 Book chapters affected
modules/core.md (engine, providers, Usage, budget; note `complete()` in the anthropic adapter accepts `system` but never sends it — out of scope), modules/tools-and-extensions.md (catalog, tool_use), modules/prompts.md (prompt order), data.md (0012), operations.md (access.toml `catalog` key, measurement).

## 10 Gate 1 conditions (2026-12-02)
Gate 1: docs/security/2026-12-02-gate1-tool-catalog.md, CONDITIONAL_APPROVE; G-Q1 cleared (tool_use untainted). The build MUST meet G1T078-01..08 as written in that report. Summary: 01 T11 split as above; 02 the tool_use handler resolves only BuiltinTools catalog specs, compares by identity, never echoes unknown names; 03 no catalog or tool_use in override runs; 04 one mcp.initial call, tctx.offered set even when mcp is None; 05 access.toml parsed once, real bool only, fail closed; secret and overlay drop rules hold and mask_secrets leaves every catalog line unchanged; 06 cache price keys match TOKEN keys, Gemini input floored at 0, exact cost test (3,100 micro-USD case in the report); 07 at most 3 ephemeral markers; 08 logs carry only names and counts. Verified prices (2026-12-02, ≤100K-token prompts): Opus 5.5 $5 write / $0.20 read, Sonnet 5.5 $2.50 / $0.10, Haiku 5.5 $0.125 / $0.01 per 1M; Gemini promptTokenCount includes cached tokens.
