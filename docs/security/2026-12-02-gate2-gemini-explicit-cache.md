---
title: "Security Gate 2 — TASK-079 Gemini explicit context cache"
date: 2026-12-02
status: conditional
verdict: CONDITIONAL_APPROVE
spec: docs/specs/2026-12-02-gemini-explicit-cache-spec.md
gate1: docs/security/2026-12-02-gate1-gemini-explicit-cache.md
---

# Security Gate 2 — TASK-079 (Gemini explicit context cache)

## Contents
- [1. Verdict](#1-verdict)
- [2. Gate 1 conditions](#2-gate-1-conditions)
- [3. Domain results](#3-domain-results)
- [4. Findings](#4-findings)
- [5. Fixed in this audit](#5-fixed-in-this-audit)
- [6. Tests run](#6-tests-run)
- [7. Open items](#7-open-items)
- [8. Missing context and audited files](#8-missing-context-and-audited-files)

## 1. Verdict
**CONDITIONAL_APPROVE.** The code meets spec §3 R1-R14 and G1T079-01..06 and -08. DEF-01 is fixed here, and a test now covers it. Before OQ-1 can close, these must be done: the live probes P-GC1..4, and P-GC5, the next-day billing check for G1T079-07. One Low finding (GC2-01) stays open as a recommendation.

## 2. Gate 1 conditions
| ID | Result | Evidence |
| :-- | :-- | :-- |
| G1T079-01 | PASS | `ext.py:15` passes `paid_tier=getattr(c, "gemini_paid_tier_confirmed", False)` (config default False, `config.py:45`). Checked by `adapter.stream` `self._paid` and tested by `test_g1t079_01_paid_false_matches_todays_bytes` and T4 `paid=False` |
| G1T079-02 | PASS | `_gc_forget` moves unbilled tokens to `_gc_owed`. Each usage event drains `_gc_owed`. Tests: `test_g1t079_02_*` (2) |
| G1T079-03 | PASS (wording amended, see §5) | (a) the cap counts `len(_gc)+len(_gc_inflight)`. (b) no await between the in-flight lookup and the insert. (c) `_gc_cool` is pruned on every call. (d) a late success is kept (T8). (e) `except Exception` only, tested by `test_cancel_during_cached_stream_does_not_fall_back` |
| G1T079-04 | PASS | Only codes are logged. There is no `str(e)` and no `exc_info` in the `gcache.*` paths. `test_t16_*` and `test_engine_run_leaks_nothing` use a cache name and a canary |
| G1T079-05 | PASS | Fallback happens only while `yielded` is False. Usage is reset for each attempt. T9 and T10 are parametrized |
| G1T079-06 | PASS | `test_engine_cost_rows_match_cost`: rows are (8000, 9000) then (8000, 0), and cost equals `_cost` |
| G1T079-07 | OPEN | P-GC5 has not run yet (needs a live run and next-day billing) |
| G1T079-08 | PASS | T1 asserts `display_name is None and contents is None` |

## 3. Domain results
| Domain | Result |
| :-- | :-- |
| Secrets | PASS. No new secret. The token path is unchanged |
| Data at Google | PASS. Only on the paid tier, TTL 600 s, only `system_instruction`, `tools` and `ttl` are sent |
| Log privacy | PASS. Fields are model, `key[:12]`, tokens, stage and code |
| Prompt injection / reasoning | N/A. The prompt content is unchanged (`include_thoughts=False` stays) |
| DoS / state | PASS. At most 8 live plus in-flight. `inf` cool-downs stay at most once per distinct key (residual from Gate 1 F-03) |
| Cost honesty | PASS with GC2-01 (Low) |
| Supply chain | N/A. Only stdlib is added (`hashlib`, `json`, `math`, `time`, `dataclasses`). There is no new dependency |
| Runtime | `except TimeoutError` catches the `wait_for` timeout on Python 3.11 and later. `requires-python = ">=3.12"` |

## 4. Findings
- **GC2-01 Low, `adapter.py` `stream()` end (`usage.cache_write_tokens += self._gc_owed`).** Owed write tokens drain into the next usage event of any model on this adapter. If that next stream runs on a model with a write price of 0 in `CACHE` (`gemini-3.1-flash-lite`), the write is under-counted and lands on that row. Today flash-lite is reached only via `complete()` (reply gate, approvals: `reply_gate.py:184`, `router.py:72`), which never drains `_gc_owed`. So the gap needs a persona configured with flash-lite. Remediation: key `_gc_owed` by model and drain it only when `model` matches. Owner: backend.
- **DEF-01 (fixed, §5).** A create slower than the 8 s waiter timeout set no cool-down. Every later call rejoined the in-flight task and waited up to 8 s again.

## 5. Fixed in this audit
- `adapter.py` `_gc_acquire` `except TimeoutError`: if the task is still running, set `_gc_cool.setdefault(key, now + GCACHE_COOLDOWN_S)` so later callers skip instead of waiting again.
- `adapter.py` `_gc_create` success path: `_gc_cool.pop(key, None)`. A late success removes the waiter cool-down. Without this, after a later 404 on use (R9: no cool-down), the recreate would be blocked for up to 300 s. If the create fails, the task's own cool-down (`inf` or 300 s) overwrites the waiter's.
- This amends the wording of G1T079-03(d), "only the create task sets a create cool-down". The intent still holds: the entry lookup runs before the cool-down check, so a late entry is still used.
- Test `test_def01_waiter_timeout_does_not_rewait_and_late_success_clears_cooldown`. With either fix line removed, it fails: `assert (2 == 1)` on the fallback count, or the stale cool-down is left in `_gc_cool`.

## 6. Tests run
- `pytest -q tests/test_gemini_cache.py tests/test_gemini_cache_mutation.py` gave `36 passed in 1.74s`.
- `pytest -q` over the adapter, prices and ext users (`test_agent_engine`, `test_tool_catalog`, `test_provider_adapters_signature`, `test_interfaces_ext`, `test_reply_gate`, `tools_builtin/test_tool_search` and both cache files) gave `210 passed in 12.58s`.
- `pytest -q tests/test_slice_a_fixes.py tests/test_budget.py tests/tools_builtin/test_task063_stage6.py tests/acceptance_b2/test_b2_tts_budget.py tests/voice/test_ext.py tests/code/test_code_ext.py` gave `204 passed in 29.29s`.
- `pytest -q tests/test_docs_index.py` gave `3 passed in 0.04s` (after `scripts/gen-docs-index.py`).
- Collection: `pytest --collect-only -q` collects 4082 tests (4081 before the new DEF-01 test). Without the two cache files it collects 4046. Backend 4047 - tester 4012 = 35, which is exactly 27 + 8, the two cache files. Both runs are 8 below their collection (4012 + 26 = 4038 vs 4046; 4047 + 26 = 4073 vs 4081). The likely cause is that the tester's full run did not collect the two new files. The main thread should confirm the tester's command. The full suite was not rerun here.

## 7. Open items
- P-GC1..4: live probes after restart, still pending. `GEMINI_PAID_TIER_CONFIRMED` must be true in prod, otherwise P-GC1 shows no hit.
- P-GC5 / G1T079-07: compare next-day Cloud billing for the caching SKUs with the recorded rows, and fix `prices.py` first if billing is higher.
- GC2-01: recommendation for backend.
- Residuals from Gate 1 §7 apply unchanged. One example: a create that passes the 10 s client HTTP timeout but succeeds at Google leaves an orphan that is never recorded.
- 2 of 51 mutants survive (tester data). They were not reviewed in this gate.

## 8. Missing context and audited files
Missing: `<PROJECT_ROOT>/CLAUDE.md` and `<PROJECT_ROOT>/.claude/rules/` (both absent). Audited: `core/provider/google/adapter.py`, `core/budget/prices.py`, `core/agents/ext.py`, `tests/test_gemini_cache.py`, `tests/test_gemini_cache_mutation.py`, and the flash-lite callers `core/gate/reply_gate.py` and `core/approvals/router.py`. No live API calls were made, and `.env*` was not read.

## Post-audit fix (main thread, 2026-12-02)
- GC2-01 fixed: `_gc_owed` is now a per-model dict; `_Entry` carries `model`; the usage event drains only `self._gc_owed.pop(model, 0)`. Test `test_gc2_01_owed_write_billed_only_on_its_own_model` (fails when owed is drained across models, verified by mutation).

## G1T079-07 / P-GC5 billing check (main thread, 2026-12-03)
- Source: Google AI Studio > Spend, project "Assistant" (Tier 1), read 2026-12-03.
- Google: 28 days (Nov 6 - Dec 3, PST) THB 112.02 after savings; December month-to-date THB 36.28.
- Bot usage_events (provider google), same windows: USD 5.651 and USD 1.870. At about 33 THB/USD the Google totals are about USD 3.4 and USD 1.1, so the bot records about 1.6-1.7x the real bill: prices.py uses the 2027 list prices (twice today's promo) and charges cache creation at full input plus storage.
- Result: billing is not higher than recorded; OQ-1 / G1T079-07 closed. Per-SKU split (storage vs cached input) is not shown in AI Studio; not checked.
