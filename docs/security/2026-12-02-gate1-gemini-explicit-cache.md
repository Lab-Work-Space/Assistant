---
title: "Security Gate 1 — TASK-079 Gemini explicit context cache"
date: 2026-12-02
status: conditional
verdict: CONDITIONAL_APPROVE
spec: docs/specs/2026-12-02-gemini-explicit-cache-spec.md
design: docs/specs/2026-12-02-gemini-explicit-cache-design.md
---

# Security Gate 1 — TASK-079 (Gemini explicit context cache)

## Contents
- [1. Verdict](#1-verdict)
- [2. Domain results](#2-domain-results)
- [3. Findings](#3-findings)
- [4. Conditions G1T079-01..08](#4-conditions)
- [5. Owner checks](#5-owner-checks)
- [6. Checked, no finding](#6-checked-no-finding)
- [7. Residuals](#7-residuals)
- [8. Missing context and audited files](#8-missing-context-and-audited-files)

## 1. Verdict
**CONDITIONAL_APPROVE.** OQ-2 is accepted: the cached text is the same stable block already sent on every call. It is stored at Google for at most 600 s, on the paid tier only (G1T079-01). Before the build starts, sa folds G1T079-01..03 into spec §3 (R2, R5, R9, R10). G1T079-04..08 are Gate 2 acceptance items.

## 2. Domain results
| Domain | Result |
| :--- | :--- |
| Data stored at Google (OQ-2) | PASS with G1T079-01. The paid-tier claim in spec §6 is not enforced in R2 |
| Tainted or per-user text in the cache | PASS. See §6 |
| Secrets | PASS. The cached `stable` is a prefix of text that passed `mask_secrets` (`build_system` "if mask_secrets(text) != text") |
| Log privacy | PASS with G1T079-04 |
| Cost honesty (OQ-1) | PASS with G1T079-02, -06, -07 |
| DoS / unbounded state | PASS with G1T079-03 |
| Fallback / concurrency | PASS with G1T079-03, -05 |
| AuthZ (tool offer) | PASS. `Registry.invoke` re-checks `allowed`, so a cache cannot grant a tool |
| Supply chain / native memory / containers | N/A. No new dependency (google-genai already present), no native code |

## 3. Findings
- **F-01 Medium, spec §6 / R2.** §6 says "Paid tier (GEMINI_PAID_TIER_CONFIRMED)", but no eligibility clause checks it. `core/config.py` defaults `GEMINI_PAID_TIER_CONFIRMED` to False. Every other Gemini path where data is stored or used for training checks `gemini_paid_tier_confirmed` (12.12.23: `core/tools_builtin/vision.py`, `audioconv.py`, `core/voice/session.py`). Remediation: G1T079-01. Owner: sa, backend.
- **F-02 Medium, spec R10.** The write is billed only on a yielded usage event. In this sequence no usage event carries the write: create succeeds, use fails (non-404), the entry is dropped, then the fallback also raises. The same happens when an unbilled entry expires or is pruned before any call bills it. The engine's `not got_usage` estimate (`engine.py` "10.2.5: aborted stream is billed by estimate") carries no write tokens either. Google still bills the creation and the storage, so the guard under-counts. Remediation: G1T079-02. Owner: backend.
- **F-03 Low, spec R2(f) / R9.** The cap counts live entries only. Creates still in flight for different keys can push the total past 8. `_gc_cool` gains entries with no pruning (`inf` entries never leave). Remediation: G1T079-03. Owner: backend.
- **F-04 Low, spec T16.** T16 checks only `gcache.*` lines. Google error messages can quote the resource name (`cachedContents/...`). Global rule 16 asks the test to capture all emitted log output. Remediation: G1T079-04. Owner: tester.

## 4. Conditions
- **G1T079-01 (paid tier gate).** `ext.py` passes `paid_tier=c.gemini_paid_tier_confirmed`, next to `log`. R2 gains clause (g): the flag is true. Test: with the flag False, no `caches.create` call is made and the generate request matches today's byte for byte.
- **G1T079-02 (no lost write).** An adapter-level counter (`self._gc_owed`) receives the tokens of every unbilled entry that is dropped, expired or pruned. The next usage event yielded by any `stream()` adds the counter to `cache_write_tokens` and resets it. Tests: (a) create OK, use 500, fallback 500, so a ProviderError is raised; the next call's usage carries the write. (b) An unbilled entry passes `usable_until` and is replaced; both writes are billed, once each.
- **G1T079-03 (bounded state, single flight).** (a) The cap of 8 counts live entries plus in-flight creates. (b) No `await` between the `_gc_inflight` lookup and the insert. (c) Each call prunes expired `_gc_cool` entries. (d) Only the create task sets a create cool-down. An 8 s waiter timeout makes that caller fall back, but if the task later succeeds, its entry is kept. (e) The fallback catches `Exception` only, never `CancelledError`. Tests: T11 extended with 8 live plus 1 in-flight, where a 10th key gets no create; a cancelled consumer starts no fallback request.
- **G1T079-04 (log leak test).** T16 captures every log line and every exception text emitted during `stream()` and the engine run, including `agent.run_done` and `agent.run_failed`. The fakes raise create and use errors whose messages contain the cache name and a prompt canary. Neither appears anywhere. `gcache.*` lines carry only model, `key[:12]`, tokens, stage and the `map_error` code. No `str(e)`, no `exc_info`.
- **G1T079-05 (fallback only before the first yield).** T10 also covers a tool_call yielded before the error: exactly one generate call, and a ProviderError is raised. T9 covers an error after a chunk that held only usage metadata: fallback allowed, and the usage of the failed attempt is never yielded twice.
- **G1T079-06 (engine-level cost test, global rule 29).** One test drives the real `Engine.run` twice with a fake Google client and the real `BudgetGuard`. Assert: row 1 `cache_write_tokens` equals the create `total_token_count`; row 2 write is 0; `cost_micro_usd` matches `_cost` with the new `CACHE["gemini-3.8-flash"]`.
- **G1T079-07 (OQ-1 closure).** P-GC5 compares next-day Cloud billing for the caching SKUs (creation, storage, cached input) with the recorded rows. If billing is higher, for example because of a minimum storage period or a creation surcharge, `prices.py` is corrected before OQ-1 is closed. The P-GC5 result goes in the Gate 2 report.
- **G1T079-08 (no extra metadata at Google).** `CreateCachedContentConfig` sets no `display_name` and no `contents`. Only `system_instruction`, `tools` and `ttl` are sent. Checked in T1 against the fake's received config.

## 5. Owner checks
- `GEMINI_PAID_TIER_CONFIRMED` must be true in the production env, otherwise G1T079-01 keeps the cache off and P-GC1 shows no hit. `.env` was not read.

## 6. Checked, no finding
- **What enters the stable block** (`prompt_builder.build_system`): the wrapper, persona body and fragments (files); a roster of ids and names; `system_extra`; the overlay (`wrap_untrusted(..., "overlay")`, human-approved lessons, dropped if it fails the secret check); the catalog (code text); the voice note (a constant). No messages, tool results, Now or Channel.
- **`system_extra` callers** all pass static prompt files: voice note `_system/meeting-note.md`, brainstorm `brainstorm-summary.md`, approvals `approval-review.md`. Voice note and brainstorm pass `tools_override=()`, so `for_agent` returns `[]`, `stable_tools == 0` and R2(c) makes them ineligible. Approval review is eligible: its block is static, the overlay is skipped (`engine.py` `req.trigger != "approval_review"`) and the card sits in messages.
- **Taint.** `system` is built once before round 0. Tainted tool output enters `msgs` only, so a tainted run reuses an untainted cache.
- **Stable tools** come from `initial()` selectors in artifacts, tools_builtin, code and reminders. None of them depends on the message text, so users cannot force key churn. MCP message-matched tools go to `rctx`, which R2(c) excludes.
- **Cross-persona sharing.** Same key means same text, so nothing leaks between personas. The cache name works only with the project API key, which already grants full API use.
- **Key coverage.** R3 hashes name, description and parameters, the same fields the `FunctionDeclaration` uses, plus the model and the full stable text.
- **T15 arithmetic.** (100×1.5M + 10×7.5M + 8000×0.15M + 8000×1,666,667)/1e6 = 14758.34, which rounds up to 14759.

## 7. Residuals
- The cached attempt has no first-chunk timeout of its own. If it hangs, the engine's 30 s idle window runs out and no fallback happens (today's path fails the same way). A create timeout leaves the fallback 22 s for its first chunk. This affects availability only.
- An unbilled write or owed counter is lost if the process exits. The bound is 8 × about 18k tokens, about $0.24. A create that times out on the client but succeeds at Google leaves an orphan that is never recorded (≤ 600 s of storage plus one write).
- The write is charged to the persona whose run comes first, which can differ from the creator only when two personas share identical text.

## 8. Missing context and audited files
Missing: `<PROJECT_ROOT>/.claude/rules/` (absent). Audited at the spec stage (no build yet): `core/provider/google/adapter.py`, `core/budget/prices.py`, `core/budget/guard.py`, `core/agents/ext.py`, `core/agents/engine.py`, `core/agents/prompt_builder.py`, `core/growth/overlays.py`, `core/agent_tools/registry.py`, `core/voice/session.py`, `core/tasks/brainstorm.py`, `core/approvals/service.py`, `core/config.py`.
