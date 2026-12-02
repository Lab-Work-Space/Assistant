---
title: "Security Gate 2 — TASK-078 prompt caching and tool catalog"
date: 2026-12-02
status: conditional
verdict: CONDITIONAL_APPROVE
gate1: docs/security/2026-12-02-gate1-tool-catalog.md
spec: docs/specs/2026-12-02-tool-catalog-spec.md
---

# Security Gate 2 — TASK-078 prompt caching and tool catalog

Up: [security index](_index.md)

## Contents
- [1. Verdict](#1-verdict)
- [2. Conditions G1T078-01..08](#2-conditions-g1t078-0108)
- [3. Findings](#3-findings)
- [4. Fixed in this audit](#4-fixed-in-this-audit)
- [5. Checked, no finding](#5-checked-no-finding)
- [6. Release conditions and residuals](#6-release-conditions-and-residuals)
- [7. Missing context and audited files](#7-missing-context-and-audited-files)

## 1. Verdict
**CONDITIONAL_APPROVE.** The code meets all eight Gate 1 conditions, and the three small findings are fixed in this audit. The verdict stays conditional only because the live probes P-PC1..3 have not run (no API key). G1T078-06(iii) rests on the documented claim that Gemini `promptTokenCount` includes cached tokens. None of this blocks the merge. 91 targeted tests pass, including both T11 engine tests (real `Registry`, `BuiltinTools` and `cmd`).

## 2. Conditions G1T078-01..08
| ID | Status | Evidence (content anchors) |
| :--- | :--- | :--- |
| 01 T11 | MET, with a correction to the condition text | `test_tool_catalog_taint.py` drives `Engine.run` with the real `Registry` (`make()` in `test_agent_engine.py`: `ctx.tools = Registry(log)`). In (a), `tool_use` leaves `res.tainted` False. Gate 1 also said the run stays untainted after `cmd` runs. That was wrong: `cmd` output taints by its own result (G2T061-04, not in `UNTAINTED`), and the test correctly asserts True. In (b), `tainted_run` and `screen_tainted` both still refuse after a load. |
| 02 handler | MET | `_use`: `self._specs.get(n)`, then `n not in self.catalog or not self.allowed(...)`, then `any(sp is o for o in ctx.offered)`. Returns `not_allowed` when `offered is None`. Names that are not built-in tools are only counted (`"{k} other (not_allowed)"`). The registry checks the schema (pattern, maxItems 4) and `_tools.get(name) is spec`. `use_spec` is registered once in `ext._init`. |
| 03 offer set | MET | Catalog comes from `tb.initial()` inside `if req.tools_override is None`. `tctx.offered = allowed` is set before any module, and `+=` keeps the alias. Deviation, accepted: `mcp_use` is split out by name instead of identity. Placement affects only the cache prefix, never access (the registry identity check is unchanged), and gateway tool names are registered names. Clarification: voice talk turns run with `tools_override=None`, so they get the catalog. The Gate 1 text "voice session" applies to override calls only. No impact, because the catalog is a subset of the allowed tools. |
| 04 access.toml | MET | `access.parse` is one parse that returns `(depts, catalog)`, and `BuiltinTools` uses it. `isinstance(t["catalog"], bool)` is enforced, `depts` is required, and unknown keys are refused. On error: `self.access, self.catalog = None, frozenset()` and `tools.access_invalid` is logged. |
| 05 prompt | MET | `build_system` `assemble("")` raises `prompt_contains_secret`. An overlay is added whole or dropped. The check runs on stable + tail, including catalog and voice note. Tests: `test_every_builtin_catalog_line_is_mask_stable`, `test_stable_block_byte_equal_across_now_and_text`. |
| 06 cost | MET (iii pending P-PC2) | `set(CACHE) == set(TOKEN)`. `CACHE_UNKNOWN = (4_000_000, 5_000_000)`, which is at least the highest input price and the highest write price. Gemini: `max(0, prompt - cached)`. `_cost` adds cache tokens in both the token branch and the search branch. `insert_usage` and `budget.record_failed` carry both fields. |
| 07 markers | MET | `_cached_kwargs` sets at most 3 `{"type":"ephemeral"}` markers. It changes only dicts that `to_api_messages` builds fresh (`ChatMessage.content` is `str`), and adds no BP1 when `tools=[]`. |
| 08 logs | MET | `tools.catalog_load` logs agent, run, loaded names and the refused count. `test_catalog_load_log_line_has_names_and_counts_only` reads the line the real `Log` writes. |

## 3. Findings
- **G2T078-01 Low, `core/budget/guard.py` `_cost`.** `record` reads the cache fields with `getattr`, but `_cost` read `usage.cache_read_tokens` directly. A usage object without those fields would raise inside `_cost`, and `record` would then charge the flat 67,000 µUSD. That under-counts any large call. Every production caller passes `Usage` (checked: adapters, `usage_from`, `Usage()` literals), so it cannot be exploited today. Fixed (§4).
- **G2T078-02 Info, stale taint comments.** The `engine.py` comment above `UNTAINTED` said "`cmd` is untainted", and the `service.py` contract docstring said "(cmd excepted)". Both contradict G2T061-04, and they led Gate 1 to state G1T078-01(a) wrongly. Fixed (§4).
- **G2T078-03 Info, `access.load()` and `access.catalog()`.** Each helper parses the file again. They have no production callers, so 04 still holds, but a future caller that uses both would break the single-parse rule. Remediation: delete them or use `parse`. Owner: backend (optional).

## 4. Fixed in this audit
- `guard.py` `_cost`: `rd, wr = getattr(usage, "cache_read_tokens", 0), getattr(usage, "cache_write_tokens", 0)` are used in both branches. `test_budget.py` and `test_tool_catalog.py` pass (49).
- `engine.py` comment above `UNTAINTED`, and `service.py` contract docstring ("sets tctx.tainted unless engine.untainted(name)"). These are comment changes only.

## 5. Checked, no finding
- Other `stream` implementations (`cli/fakes.py`, test fakes) accept `**kw`. `build_system` has a single caller.
- Anthropic `complete` and `describe_image` send no markers, so no cache fields are lost.
- The Gemini tail part goes into a fresh `to_contents` list, and only when `contents[0].role == "user"`.
- Hiding a catalog tool's description removes no safety text: the full description is sent once the tool is loaded, and every gate runs at call time.

## 6. Release conditions and residuals
- **Release:** run tester probes P-PC1..3 with a key before relying on the cache cost numbers. P-PC2 confirms that Gemini `promptTokenCount` includes cached tokens.
- Gate 1 residuals still apply: `tokens_used` drops (display only), and the loop breaker's R3 trips after more calls.

## 7. Missing context and audited files
Missing: `PROJECT_ROOT/CLAUDE.md` and `PROJECT_ROOT/.claude/rules/`.

md5 at the end of the review: engine.py f9aa84840ef681682ec4235404b9c42e · prompt_builder.py bba408dcc3430e914e2d851e68632c2f · tools_builtin/service.py 9f43532f0d9d66728b0bcc350aaa9856 · access.py cffc27adf03371ec3ab11df03083f23c · ext.py 6c2050ef1913a26196707d5fc8dd8d02 · anthropic/adapter.py a1375cbaef10e95714c887465623d0b5 · google/adapter.py 921044c6c1b808fd00b16f62bc0bc914 · interfaces.py 57dd95095aa57af76421ec8db753f192 · prices.py fbd3141b2a5060ee115d202c8dd840fc · guard.py 61b06cfc0d3a10fa6efbe49357d01b54 · repo.py cbc4bcb2859d1287779ab21693a0149f · 0012_usage_cache.sql d3eb175c1fa90808e3761bc64612705e · access.toml 27fa8e90abb2cc33140561dafb7d0c45 · design-study.md 5101f29003abf6ca0023615dd2bfb831
