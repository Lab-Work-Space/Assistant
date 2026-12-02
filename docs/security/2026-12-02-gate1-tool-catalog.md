---
title: "Security Gate 1 — TASK-078 prompt caching and tool catalog"
date: 2026-12-02
status: conditional
verdict: CONDITIONAL_APPROVE
spec: docs/specs/2026-12-02-tool-catalog-spec.md
design: docs/specs/2026-12-02-tool-catalog-design.md
---

# Security Gate 1 — TASK-078 (prompt caching and a tool catalog)

## Contents
- [1. Verdict](#1-verdict)
- [2. Domain results](#2-domain-results)
- [3. Findings](#3-findings)
- [4. Conditions G1T078-01..08](#4-conditions)
- [5. Owner sign-offs](#5-owner-sign-offs)
- [6. Checked, no finding](#6-checked-no-finding)
- [7. Residuals](#7-residuals)
- [8. Missing context and audited files](#8-missing-context-and-audited-files)

## 1. Verdict
**CONDITIONAL_APPROVE.** G-Q1 is cleared: `tool_use` may join `UNTAINTED` (reasons in §6). Build can start once the spec has the T11 correction (G1T078-01). The other conditions are acceptance items checked at Gate 2. No owner sign-off is needed.

## 2. Domain results
| Domain | Result |
| :--- | :--- |
| Secrets | PASS. The secret check still runs on the full text (G1T078-05 pins the overlay drop rule and the catalog lines) |
| Prompt injection / trust | PASS. No new channel; Gemini Now/Channel moves to the user turn and no prompt depends on it |
| AuthZ (tool offer) | PASS with conditions G1T078-02/03 |
| Taint | PASS. Every taint gate is checked at call time; T11 in the spec is wrong (F-01) |
| Log privacy | PASS. Only names and counts are logged; refused names are counted, never logged |
| Cost accounting | PASS with G1T078-06. Anthropic prices checked against the official docs |
| access.toml parsing | PASS with G1T078-04 |
| Migration 0012 | PASS. `runner.py` uses `executescript`; the verbatim SQL has no symbols, so rule 27 is met |
| Supply chain / native memory / containers | N/A (no new dependency or native code) |

## 3. Findings
- **F-01 Medium, spec §7 T11.** The spec says "Tainted run: tool_use accepted and does not taint; then cmd runs (no tainted_run)". To pass, a build would have to remove the `cmd` taint refusal (`tools/CMD/tool.py` `if t.tainted: raise ToolErr("tainted_run")`). Remediation: G1T078-01. Owner: sa (spec) and tester.
- **F-02 Low, spec §5 prices.CACHE.** The keys `opus-5-5`, `sonnet-5-5` and `haiku-5-5` do not match the TOKEN keys (`claude-opus-5-5`, ...). A literal build would send every lookup to the unknown row. That over-counts (Sonnet cache reads would cost 2x full input) and spoils M1. Remediation: G1T078-06. Owner: backend.
- **F-03 Low, `_usage` in `core/provider/google/adapter.py`.** `input = prompt_token_count - cached` has no lower bound. Remediation: G1T078-06. Owner: backend.

## 4. Conditions
- **G1T078-01 (T11 rewrite, before build).** (a) In an untainted run, `tool_use(["cmd"])` and then `cmd` runs, and `res.tainted` stays False. (b) In a `start_tainted=True` run, `tool_use(["cmd","screen_capture"])` returns ok, then `cmd` returns `tainted_run` and `screen_capture` returns `screen_tainted`. T9, T10 and T11 drive `Engine._run` with the real `Registry` and `BuiltinTools`; only the provider is faked (global rule 29).
- **G1T078-02 (handler scope).** The `tool_use` handler resolves names only from `BuiltinTools._specs` ∩ catalog. It never looks a name up in the Registry, so agent, MCP and override-only tools are out of reach. It extends `ctx.offered` with the registered spec objects, and it detects "already loaded" by identity (`any(s is o ...)`). If `offered` is None, it returns `not_allowed`. Acceptance: (i) `tool_use(["approval_decide"])`, `tool_use(["mcp_use"])` and `tool_use(["respond"])` each return `tool_refused:not_allowed`; (ii) after a load, `registry.invoke` of the loaded tool passes the `is spec` check; (iii) the result text never contains a requested name that is not a built-in tool name (`tool_use(["ignore_rules_now"])` is reported as a count only).
- **G1T078-03 (offer set, R-CTX).** The catalog is built from the same `initial()` list as the core tools (allowed and enabled), and only when `tools_override is None`. `mcp.initial()` is called once and partitioned by identity into `mcp_use` and `rctx`. `tctx.offered = allowed` is set for every non-override run, even when `mcp`, `artifacts` and `code` are all None. Acceptance: in an override run (approval review, brainstorm turn, summary, voice session) the system text has no `## Tool catalog` and the tools have no `tool_use`; a disabled persona gets neither; `tctx.offered is allowed` holds after a `mcp_use` load, after a `tool_use` load and after the final round; with `ctx.mcp=None`, `tool_use` still loads.
- **G1T078-04 (access.toml, fail closed).** The file is read and parsed once, and depts and catalog both come from that one parse. Any error sets `access = None`, which means no built-in tools, no catalog and no `tool_use`. `catalog` must be a real bool (`isinstance(v, bool)`), and `depts` stays required. T7 adds `catalog = 1`, `catalog = "true"`, a row with `catalog` but no `depts`, and an unknown key. Each must log `tools.access_invalid` and offer nothing, Praw included.
- **G1T078-05 (prompt).** `build_system` raises `prompt_contains_secret` when the text without the overlay changes under `mask_secrets`. An overlay that is too long or carries a secret is dropped whole, never sliced (G033-04). The check runs on the final stable + "\n" + tail text, catalog and voice note included. Acceptance: (i) a secret in `system_extra` raises; (ii) a secret in the overlay drops the overlay and the run proceeds; (iii) for every built-in tool, `mask_secrets(line) == line`; (iv) `text[:stable_chars]` is byte-equal across two runs with a different `now` (T4).
- **G1T078-06 (cost never under-counts).** (i) `set(CACHE) >= set(TOKEN)`, with the full TOKEN keys. (ii) A model that is in TOKEN but missing from CACHE, and an unknown model, both use the unknown row, never 0. (iii) Gemini uses `input = max(0, prompt - cached)`. (iv) `_cost` adds `read*cr + write*cw` in the token and search branches, and `repo.insert_usage` and the `budget.record_failed` log carry both fields. T5 checks exact micro-USD: opus input 100, read 1000, write 500 = ceil((100*4e6 + 1000*2e5 + 500*5e6)/1e6) = 3,100.
- **G1T078-07 (adapter markers).** At most 3 `cache_control` markers, all `{"type":"ephemeral"}` with no `ttl`. BP3 is applied to the adapter's own dicts; the engine's `ChatMessage` objects are never changed. With `tools=[]` there is no BP1 (T1).
- **G1T078-08 (logs).** `tools.catalog_load` logs only agent, run, the loaded names (catalog names) and the refused count. A leak test captures the emitted log line itself (global rule 16).

## 5. Owner sign-offs
None.

## 6. Checked, no finding
- **G-Q1.** Every taint gate is checked at call time: `cmd` (`tainted_run`), `screen_capture` (`screen_tainted`) and gateway ClickUp `updateTask` (`ctx.tainted and not ...`). The BuiltinTools `handler` re-checks `allowed` and `tool_enabled` on every call. Neither `BuiltinTools.initial()` nor `mcp.initial()` reads taint, so the tools `tool_use` can load are a subset of what round 0 offers today. **Deliberate deviation from the design's "like mcp_use":** `mcp_use` taints because it echoes MCP-supplied names, while `tool_use` echoes only code names and the model's own pattern-bound names.
- **Anthropic prices** (platform.claude.com prompt-caching, 2026-12-02): Opus 5.5 is $5 write / $0.20 read, Sonnet 5.5 is $2.50 / $0.10, and Haiku 5.5 (prompts of 100K tokens or fewer) is $0.125 / $0.01, matching spec §5. `input_tokens` excludes cached tokens. The minimum is 512 tokens, and there are at most 4 breakpoints.
- **Cache retention.** Anthropic isolates caches per organization and per workspace, and caching is ZDR-eligible: KV cache is held in memory for the TTL only. Gemini implicit caching was already on. Neither stores anything new on our side.
- **Gemini `promptTokenCount`** includes cached tokens (API reference), which supports P-PC2.
- **Trust.** `system_extra` stays in the system prompt and the overlay is still wrapped. No prompt or fragment depends on `Channel:` (grep of prompts/).

## 7. Residuals
- Haiku 5.5 prompts over 100K tokens are priced at the 100K-or-fewer rate. This already exists in TOKEN; voice prompts are small.
- `tokens_used` (tasks/service.py, discord/threads.py, brainstorm.py, cli/script.py) adds only `input + output`, so it will drop by about 90%. It is display only, because `token_budget` is never compared.
- `core/sandbox/proxy.py` already folds cache into input at 0.1x (a slight over-count). Its cache fields stay 0, so nothing is counted twice.
- The loop breaker's R3 sees lower spend per call, so it trips after more calls (cost is still accurate).
- The Gemini 3.8 Flash cache price is not verified (tester P-PC2). It is safe because TOKEN uses the 2027 list price.

## 8. Missing context and audited files
Missing: `PROJECT_ROOT/CLAUDE.md` and `PROJECT_ROOT/.claude/rules/`.

md5 at the end of the review: spec fefbed02dcdb1773b9f648ca9b268e0d · design b2d1e3a576018fbbe0f4cc0956468a21 · engine.py f2e01b5a5e058a1731b34d59ba914ada · prompt_builder.py c61ee1c886773f0e55b9d5b0620a5990 · tools_builtin/service.py 2e75207552dd060785834af1f7253de1 · access.py e972adff99c38e32a19f7632fff6976f · prices.py 7d7efc32a27fed56fa45ffcc1556f989 · guard.py 50bf09995d6213a8f472d0901d198177 · google/adapter.py 9e6a5f30611e2005522c6265415122d5 · anthropic/adapter.py cd5e06d378c4546d57267a4140d753d3 · gateway.py 2db26fdd30bbf8731a8688cb6054c762 · registry.py 16d42d7760ec08529db5489f08133107 · access.toml 3ae11feadfc0c172b5aeb0192215e747
