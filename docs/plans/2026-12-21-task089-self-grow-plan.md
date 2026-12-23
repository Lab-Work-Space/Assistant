---
title: "TASK-089 plan: self-grow loop (gap reports, signals, daily grow run)"
status: Completed with exceptions
date: 2026-12-21
task: TASK-089
spec: docs/specs/2026-12-21-self-grow-spec.md
design: docs/specs/2026-12-21-self-grow-design.md
gate1: docs/security/2026-12-21-gate1-task089-self-grow.md
---

# TASK-089 Plan

## Contents
- 1 Rules
- 2 Waves
- 3 Blockers for builders (B-1, B-2, B-3)
- 4 Test ownership (every spec section 7 test has one owner)
- 5 WBS (5.1 foundations, 5.2 recording and signals, 5.3 request path, 5.4 planning and lifecycle, 5.5 runner and wiring, 5.6 Discord, 5.7 verification, 5.8 probe, 5.9 Gate 2 and release)
- 6 Review Focus index
- 7 Gate 1 condition map
- 8 Held paths and manual deploy
- 9 Owner prerequisites
- 10 Critical path
- 11 Risks
- Sign-off (2026-12-23): open exceptions and accepted items

## 1 Rules
- `§` is the spec. A spec test is always written "test #NN" (spec section 7 number). Task IDs are `T89-NN`. Never write a bare "T89-49" for a test.
- Tests first (red), then code. Each task names the red test files and the test numbers it turns green.
- A test that spans two tasks is owned by the later task. The earlier task writes its own extra unit test for its half (named in the task).
- `core/code/service.py` and `core/growth/gaps.py` are edited by many tasks. Tasks on the same file are never parallel; their order is the dependency column.
- Linux only for self target and grow (TASK-088 rule). Tasks that touch request or runner code also test darwin (`not_configured`). Tests monkeypatch `sys.platform`.
- Both switches stay seeded off: `growth.self_grow.enabled` (this task) and `code.self_enabled` (TASK-088). No task turns anything on.
- No code task needs real GitHub, Discord or a token. Fakes only. Only T89-36 (probe P89-1) touches real GitHub.
- Repo-target code-task behaviour stays unchanged (spec rule 4). T89-34 re-runs the section 7 "Existing assertions to recheck" list.
- Secrets by name only. Never print token values.
- Roster mapping for spec section 9: "dev" = backend (and database for the migration, ai-prompt for prompt text), "tests" = the owning builder (test-first) plus tester for scans and acceptance, "document" = document, "security" = security.
- Size: S under 1 h, M 1-3 h, L 3-6 h. No task above L.
- Review Focus (RF) items are input classes the spec implies but no test in section 7 covers. Each RF has a named test in the owning task. Details in section 6.

## 2 Waves
| Wave | Tasks | Parallelism |
| :--- | :--- | :--- |
| 1 foundations | 01-07 | all parallel (disjoint files) |
| 2 recording and signals (gaps.py lane) | 08, 09, 10, 11 | 08 first; 09 and 10 after 08 (different files); 11 after 10 |
| 3 request path (service.py lane) | 12-19 | strictly serial 12, 13, 14, 15, 16, 17, 18, 19; starts after wave 1, parallel with wave 2 |
| 4 planning and lifecycle (gaps.py lane, joins both lanes) | 20-26 | 20 after 11 and 15; then serial 21, 22; 24 (service.py) after 19; 23, 25 after 22; 26 last |
| 5 runner and wiring | 27, 28, 29 | serial |
| 6 Discord commands | 30, 31, 32 | serial (shared files) |
| 7 verification | 33, 34, 35 | serial, tester |
| 8 probe (blocked on owner) | 36 | after 35; needs real GitHub |
| 9 Gate 2, docs, release | 37-40 | serial |

## 3 Blockers for builders
Gaps found in the spec text while planning. B-1 and B-2 are resolved (text restored in the spec); B-3 (b) stays with the builder.
- **B-1 (resolved 2026-12-21, main thread).** The CI helper contract (`grow_ci`, `close_grow_pr`, `merged_tools`, `is_live`, `SelfPR.pr_ci_runs`, `pr_ci_verdict`) was lost when amendment A1 replaced §3.8; it is restored verbatim from the pre-A1 sa brief into spec §3.8.
- **B-2 (resolved 2026-12-21, main thread).** Strings G1-G3 and G5-G17 restored verbatim from the pre-A1 sa brief into spec §5.8.
- **B-3 Minor, builder-resolved with evidence.** (a) resolved: §3.1 Pre-conditions restored from the pre-A1 brief (`GapService.initial` offers gap_report to every persona; one engine line after the selftools line, before the deny filter). (b) RETRY_ON, `CLI_HUMAN_IDS` range for `requester_id` and rename handling in `parse_status` are marked "builder checks" in the spec; the builder records the result in the handoff (T89-04, T89-08, T89-26).

## 4 Test ownership
Later-task-owns rule applies. "x" = extra unit tests in an earlier task are listed in the task.

| Test | Owner | Test | Owner | Test | Owner | Test | Owner |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| #01 | T89-01 | #18 | T89-21 | #35 | T89-26 | #52 | T89-05 |
| #02 | T89-01 | #19 | T89-09 | #36 | T89-26 | #53 | T89-16 |
| #03 | T89-02 | #20 | T89-13 | #37 | T89-24 | #54 | T89-17 |
| #04 | T89-30 | #21 | T89-13 | #38 | T89-26 | #55 | T89-31 |
| #05 | T89-09 | #22 | T89-28 | #39 | T89-23 | #56 | T89-19 |
| #06 | T89-08 | #23 | T89-14 | #40 | T89-27 | #57 | T89-18 |
| #07 | T89-08 | #24 | T89-14 | #41 | T89-28 | #58 | T89-29 |
| #08 | T89-08 | #25 | T89-20 | #42 | T89-28 | #59 | T89-11 |
| #09 | T89-08 | #26 | T89-20 | #43 | T89-30 | #60 | T89-20 |
| #10 | T89-09 | #27 | T89-20 | #44 | T89-31 | #61 | T89-04 |
| #11 | T89-10 | #28 | T89-20 | #45 | T89-32 | #62 | T89-30 |
| #12 | T89-10 | #29 | T89-15 | #46 | T89-25 | #63 | T89-14 |
| #13 | T89-11 | #30 | T89-22 | #47 | T89-29 | #64 | T89-30 |
| #14 | T89-11 | #31 | T89-12 | #48 | T89-09 | #65 | T89-33 |
| #15 | T89-11 | #32 | T89-17 | #49 | T89-07 | #66 | T89-23 |
| #16 | T89-10 | #33 | T89-26 | #50 | T89-21 | #67 | T89-33 |
| #17 | T89-21 | #34 | T89-26 | #51 | T89-32 | A-1..A-4 | T89-33 |

Cross-task notes (one test, last piece owns it):
- #14, #15: needs `record_signal` (T89-10) and the `Log.signal` slot (T89-11); owned by T89-11.
- #22: request half (T89-13 extra `test_request_switch_off_tokens`) plus `run_once` darwin; owned by T89-28.
- #25: the row marker `taint=tainted` is TASK-088 code reading `code_tasks.tainted`; #25 asserts `GrowStart.row_taint` and the stored row value, and A-2 (T89-33) asserts the marker.
- #32: path_rule (T89-04 extra `test_grow_path_rule`), payload and job kind (T89-17); owned by T89-17.
- #48: Trigger and `_SOURCE` in T89-09; the two EXTENSIONS order pins are re-run in T89-29.
- #58: needs the recover snapshot (T89-29) and `grow_signal_day` (T89-14); owned by T89-29.
- #67 (three pins: `signal_key` in the INSERT, `name_logged`, refuse audit tokens) is one combined regression file written by tester; each fix has its own extra test in T89-10, T89-10 and T89-15.

## 5 WBS
Status (2026-12-23): all rows Done (T89-36 probe PASS; T89-40 is the sign-off in section 12). Every task: tests in the named files are written red first.
"Interfaces" lines use the spec's exact names. A name marked (plan) is chosen by this plan because the spec gives none.

### 5.1 Foundations (wave 1)

**T89-01** database, S. Migration 0017.
- Files: `core/migration/versions/0017_self_grow.sql` (held), `tests/test_migration_0017.py`, table-count edits `tests/test_migration_0008.py:53` (`n7 + 9`), `tests/test_migration_0011.py:52` (`n10 + 9`), `tests/test_migration_0014.py:55` (`n13 + 7`), `tests/test_migration_0015.py:59` (`n14 + 5`).
- Turns green: #01, #02. Depends: none.
- Interfaces: produces tables `gap_groups`, `gaps`, `gap_tasks`, `grow_runs`, `self_tool_trust`. SQL pasted verbatim from §5.2. Consumed by 08, 14, 15, 16, 19, 25, 27.
- Acceptance: SQL text equals the §5.2 block; 5 tables added; `PRAGMA integrity_check` ok and `foreign_key_check` empty; each rule-18 CHECK refuses a bad row (parametrized, incl. `self_tool_trust` name, `notify_ids` 51 entries, untainted `voice_note` agent row (C-19)); a 0016 database upgrades with old data intact.
- Review Focus: RF-01 (below).

**T89-02** backend, S. Settings seeds.
- Files: `core/settings/service.py`, `tests/test_settings_grow.py`. Turns green: #03. Depends: none.
- Interfaces: produces keys `growth.self_grow.enabled` (seed off), `growth.self_grow.hour` (seed 3, `_INTS` 0..23), `_GROW_SEEDS`. Consumed by 13, 19, 27, 30.
- Acceptance: seeds off and 3; hour 24 and -1 give `invalid_value`; reset returns seed; `_TOOL_SEEDS` count stays 21 (`tests/test_persona_settings.py:105`); both keys pass the key CHECK.

**T89-03** backend, S. Shared types and masking helpers.
- Files: `core/code/service.py` (add `GrowStart`, `GrowCtx` dataclasses only, §5.5), `core/code/selfpr.py` (`DISCORD_ID`, `mask_ids`, `mask_gap`), `tests/code/test_grow_types.py`, `tests/code/test_selfpr_mask.py`. Turns green: extra tests only (end-to-end masking is #08 in T89-08). Depends: none.
- Interfaces: produces `GrowStart(origin, group_id, gap_ids, row_taint, goal, members=(), updated_at="", notify_ids=(), skipped=(), tool_name=None)` frozen, `GrowCtx(agent, trigger, human_actor, origin, human_user_id, channel_id, thread_id, tainted=False)` frozen, `mask_ids(t)`, `mask_gap(t, n)`. `mask_gap` = `mask_pii(mask_ids(mask_secrets(clean(t or "", 4 * n))))[:n]` (secrets first, N3). Consumed by 08, 12, 13, 18, 20, 22, 25.
- Acceptance: frozen (assignment raises); defaults as §5.5; `mask_ids` replaces `<@id>`, `<@!id>`, `<@&id>`, `<#id>` and bare 17-20 digit ids with `[id]`; webhook URL leaves no token chars; a token straddling the cut is masked, not truncated.

**T89-04** backend, M. Protected paths.
- Files: `core/code/checks.py` (`PROTECTED`, `PROTECTED_NAMES`, `protected(p, locked=())`, `path_rule(path, self_row=False, grow=False, locked=())`, `prefilter`, `check_index`), `core/jobs/kinds/code_task.py` (parse `grow`, `locked`; pass through), `tests/code/test_grow_paths.py`, `tests/growth/test_gaps_scans.py` (new, function `test_protected_tree`).
- Turns green: #61 (the #32 payload half is owned by T89-17; extra `test_grow_path_rule` here). Depends: none.
- Interfaces: `PROTECTED` exactly as §3.7 incl. the four N6 paths, `codeowners` removed; `Refused("protected_path")`; job kind passes `grow=True, locked=tuple` only when `grow` is True. Consumed by 17, 20.
- Acceptance: grow=True gives `protected_path` for every PROTECTED entry (mixed case), any-depth `conftest.py`, `mcp/x/requirements.lock`, `tools/self/<locked>/`; grow=False gives None; `tools/self/new` None; a rename checks old and new path (builder confirms `parse_status` handling and records it); #61 tree test passes against `git ls-files` incl. exemption `{"skills/"}`.
- Review Focus: RF-02.

**T89-05** backend, L. Plain self-tool text.
- Files: `core/selftools/discovery.py` (`discover(root, log, make_handler, taken=(), trusted=frozenset())`, `plain_schema`, `_plain`, `PROP_RE`, `KEEP`, `TYPES`, `NUMS`, `MAX_PROPS=16`, `MAX_DEPTH=4`), `core/selftools/offer.py` (`_trusted(path)`, pass `trusted=`), `core/artifacts/manifest.py` (`check_schema`: `json.dumps(s, allow_nan=False)`), `tests/selftools/test_plain_schema.py`, edits to `tests/selftools/test_discovery.py` and `test_offer.py` (pass `trusted`).
- Turns green: #52 (incl. A3 fixtures: `required` naming an undeclared property; `maximum = 10**400`). Depends: none (the trust table is created by the test itself).
- Interfaces: produces `plain_schema(s) -> dict | None`; description `[self-written tool] self_<name>`; skip reason `untrusted_schema`; log `self_tool.trust_unavailable` WARNING (system `selftools`). Consumed by 16 (reads the same table) and 17.
- Acceptance: every sub-case of #52; `10**400` is caught per tool by discovery and skipped (`manifest_invalid`); `check_schema` gives `schema_invalid` for NaN/inf in every manifest; a trusted tool is unchanged; missing table or DB error gives all tools plain.
- Review Focus: RF-03.

**T89-06** ai-prompt, S. Prompt text.
- Files: `prompts/_system/self-grow.md` (§5.6 verbatim), `prompts/_system/wrapper.md` (§5.7 rule appended), `tests/test_grow_prompts.py`. Existing: `tests/test_overlay_prompt.py:65` (WRAPPER once). Turns green: extra tests only. Depends: none.
- Interfaces: file `prompts/_system/self-grow.md` read by T89-28; section "Missing capabilities" in wrapper.
- Acceptance: file text equals §5.6 block byte for byte; wrapper still has the pinned WRAPPER sentence exactly once; "Missing capabilities" appears once; neither file mentions a goal text or a person id.

**T89-07** backend, M. Pure rules in `gaps.py`.
- Files: `core/growth/gaps.py` (new; constants and pure functions only), `tests/growth/test_gaps.py` (new). Turns green: #49. Depends: none.
- Interfaces: produces `GROW_OPEN_MAX=2`, `GROW_DAY_MAX=3`, `GROW_SIGNAL_DAY_MAX=1`, `GROUP_ATTEMPTS_MAX=2`, `RETENTION_DAYS=90`, `GAP_PER_PERSON_DAY=10`, `GAP_ALL_DAY=200`, `CORROBORATE_MIN=0.6`, `WORD_RE`, `words(need)`, `near(a, b)`, `COUNTED_EVENTS`, `EXCLUDED_SYSTEMS`, `EXCLUDED_EVENTS`, `EXCLUDED_PREFIXES`, `EXCLUDED_SUFFIXES`, `TOOL_FAIL_CLASSES`, `TOOL_EXCLUDE`. Consumed by 08-11, 20.
- Acceptance: `words`/`near` exactly as §3.3 (no stop-word filter, 1-2 char tokens kept); all #49 fixtures including the A3 stop-word tail "Convert PDF invoices to CSV rows" + "you should then use this tool when you want" not near; Thai-only empty; Jaccard 0.6 near, 0.59 not.
- Review Focus: RF-04.

### 5.2 Recording and signals (wave 2)

**T89-08** backend, L. GapService core and `gap_report`.
- Files: `core/growth/gaps.py`, `tests/growth/test_gaps.py`. Turns green: #06, #07, #08, #09. Depends: T89-01, T89-03, T89-07.
- Interfaces: produces `GapService(ctx)`, `async initial(persona, text) -> list[ToolSpec]`, the `gap_report` handler (§3.1 steps 1-8), `DESC_R`, `SCHEMA_R`, texts R1, R2. Consumes `SP.mask_gap` (T89-03), `is_owner(cfg, policy, actor)`, `ctx.db`, constants (T89-07). Consumed by 09, 10, 11, 20.
- Acceptance: eligible `human_message` gap stores tainted 0, requester and `is_founder`, nothing in log fields; ineligible matrix of #07 stores tainted 1 and a direct INSERT of an untainted `voice_note` row is refused by the CHECK; masking list and webhook/straddle fixtures of #08; empty need gives `gap_refused:gap_invalid`; R1 exact, R2 on a second call in the same run, 11th per person gives `gap_rate`; `gap.recorded` INFO has id, kind, source, tainted only.
- Review Focus: RF-05 (overall 200 cap, LRU 1000, `is_owner` raising at store).

**T89-09** backend, M. Engine, interfaces, offering.
- Files: `core/agents/engine.py` (UNTAINTED adds `gap_report`, `gap_list`, `gap_group`; `untainted()` rule for `code_task`; offering line `allowed += await self.ctx.gaps.initial(persona, req.text)` after the selftools line and before the deny filter; `_SOURCE`), `core/interfaces.py` (`Trigger` adds `"self_grow"`, `AppContext.gaps`), `tests/test_agent_engine.py`, `tests/test_praw_manage_work.py`, `tests/growth/test_gaps_engine.py`. Turns green: #05, #10, #19, #48. Depends: T89-08.
- Interfaces: `untainted("code_task", args)` is True iff `set(args) == {"target","gap_group"}`; `self_grow` is not in `AGENT_TRIGGERS`; usage purpose stays "chat". Consumed by 13, 28.
- Acceptance: `gap_report` is override_only, in UNTAINTED, GRANTABLE test passes; offered to every persona, a deny removes it, absent with `tools_override`; `{task, goal}` stays tainting; an engine grow run stays untainted after the three tool kinds; existing offered-tool pins in `test_agent_engine.py` and `test_praw_manage_work.py` pass.

**T89-10** backend, L. Tool-failure signals.
- Files: `core/agent_tools/registry.py` (`Registry.on_fail = None`; `name_logged` bound before `_log_call`; callback call exactly as §3.2), `core/growth/gaps.py`, `tests/growth/test_gaps.py`, `tests/growth/test_gaps_signals.py`. Turns green: #11, #12, #16. Depends: T89-08.
- Interfaces: `GapService.on_tool_fail(name, error)` (sync), `_builtin` (frozenset, set at recover by T89-29; tests set it directly), counter under `threading.Lock` (`fired_at`, `hits` deque(maxlen=3), 500 keys cap), `_loop.call_soon_threadsafe(self._spawn, key)`, `async record_signal(key)` (§3.2 steps 1-5, stores `signal_key`). Consumed by 11, 20, 26, 29.
- Acceptance: 3 × `tool_error:ValueError` in 24 h gives 1 signal gap, 2 gives none, spread over 24 h none, 6 still 1; never counted list of #12 (incl. `tool_error:ConnectError`, `TimeoutError`, `code_task`, `gap_*`, `self_*`); `record_signal` INSERT stores `signal_key`; live sig group goes `open` with `updated_at` bumped and an audit set/status row, dismissed and parked unchanged; extra test `test_name_logged_equals_log_call_name`.
- Review Focus: RF-06 (500-key eviction, closed loop drop, concurrent `record_signal`).

**T89-11** backend, L. Log signals and inventory.
- Files: `core/functions/logs/logsystem.py` (`Log.signal = None`; hook after the tap block, only for ERROR and CRITICAL), `core/growth/gaps.py` (`on_log`), `tests/growth/test_gaps_scans.py` (`test_error_inventory`), `tests/growth/test_gaps_signals.py`. Turns green: #13, #14, #15, #59. Depends: T89-10.
- Interfaces: `GapService.on_log(system, event)` (sync, any thread, `threading.local` re-entry guard, regexes `^[a-z][a-z0-9_.-]{0,39}$` and `^[a-z][a-z0-9_.]{0,63}$`), `Log.signal(system, message)`. Consumed by 29.
- Acceptance: 3 × counted ERROR event gives 1 gap, WARNING none, unlisted event none, excluded system none; pipeline's own events (`code.*`, `self_tool.spawn_failed`, `tool.error` from `code_task`, `growth.self_grow.run_failed`, `gap.*`) × 5 give 0; DB failure in `record_signal` logs only `gap.signal_failed` WARNING and does not re-enter; ERROR × 3 from a worker thread schedules one record; a raising `Log.signal` still lets the line be written; inventory scan passes on the tree and fails on a planted `write_log("x", "x.new_failed", "ERROR")`; 3000 ERROR writes for one key give one `record_signal`, fires again after 24 h. Existing ERROR events found unclassified by the scan are added to the excluded rules in this task, each with a one-line reason.
- Review Focus: RF-07.

### 5.3 Request path (wave 3, serial on `core/code/service.py`; starts after wave 1)

**T89-12** backend, M. `_request` split, `start_grow`, tool schema.
- Files: `core/code/service.py` (`request`, `_request(ctx, args, grow=None)`, `start_grow(gctx, args, grow)`, `SELF_OPEN_MAX = 3`, `SELF_DAY_MAX = 10` bound into existing SQL), `core/code/tools.py` (`gap_group` property `^[a-z][a-z0-9-]{2,39}$`; `validate_args` branch `if "gap_group" in a: return set(a) == {"target", "gap_group"}` before `"target" in a`; `DESCRIPTION` unchanged), `tests/code/test_code_tools.py` (existing `test_validate` plus new cases), `tests/code/test_grow_request.py` (new). Turns green: #31. Depends: T89-03.
- Interfaces: `request(ctx, args)` returns `await self._request(ctx, args)`; `tools.specs` still calls `svc.request(ctx, a)`; `_request` reads only `agent, trigger, human_actor, tainted, origin, human_user_id, channel_id, thread_id`. Consumed by 13-19, 22, 28.
- Acceptance: `request` signature has no `grow` parameter; `tools.specs` passes only `(ctx, args)`; a `GrowCtx` works where a `ToolCtx` did; repo-target and TASK-088 self tests unchanged; `validate_args` cases (extra test): `{target, gap_group}` valid, `{target, gap_group, goal}` invalid, `{gap_group}` invalid, bad slug invalid.

**T89-13** backend, M. Request check 6 and refuse tokens.
- Files: `core/code/service.py`, `tests/code/test_grow_request.py`. Turns green: #20, #21. Depends: T89-12, T89-02.
- Interfaces: consumes `gaps.plan(slug) -> GrowStart | str`, `settings.self_enabled("growth.self_grow.enabled")`, `is_owner`. Produces check 6 branches exactly as §3.4.4 (grow is not None gap_build/self_grow; `gap_group` model path; unchanged human path), `not_allowed` for repo tasks from `self_grow`, the §3.4.7 refuse token list, `taint = int(selfy and (ctx.tainted or bool(grow and grow.row_taint)))`. Extra test `test_request_switch_off_tokens` (half of #22). Consumed by 14-15, 22, 28.
- Acceptance: tainted run with `gap_group` gives `tainted_run`, no `code_tasks` row, no `gap_tasks` row, group unchanged, audit refuse (#20); not_founder in each wrong context; repo task from `self_grow` gives `not_allowed` and is audited (#21); growth off gives `grow_disabled`; `code.self_enabled` off gives `self_disabled`; darwin gives `not_configured`.

**T89-14** backend, M. Caps and tx re-read.
- Files: `core/code/service.py`, `tests/code/test_grow_request.py`. Turns green: #23, #24, #63. Depends: T89-13, T89-01.
- Interfaces: inside the existing tx for a new task, as §3.4.5: `grow_limit_open`, `grow_limit_day`, `grow_signal_day` (`gap_groups.signal_key IS NOT NULL`), `group_busy` on `updated_at` or members mismatch; day key = local date in `config.app_timezone`. Uses `GROW_OPEN_MAX`, `GROW_DAY_MAX`, `GROW_SIGNAL_DAY_MAX`. Consumed by 15, 29.
- Acceptance: 4th grow task of the day gives `grow_limit_day` (`gap_build` rows not counted, local midnight in Asia/Bangkok); 2 open slots give `grow_limit_open`, a Founder human task still starts in slot 3, 3 open give `self_limit_open`, a closed row frees a slot; a `gap_group`, ungroup or signal insert between plan and tx gives `group_busy` with no rows and the CT counter rolled back.
- Review Focus: RF-08 (failed row with and without PR and the open slot).

**T89-15** backend, L. Tx writes and follow-up tx.
- Files: `core/code/service.py`, `tests/code/test_grow_request.py`. Turns green: #29. Depends: T89-14.
- Interfaces: after the `code_tasks` INSERT: `UPDATE gap_groups SET status='building', attempts=attempts+1, code=?2, note=NULL, updated_at=NOW WHERE id=?1 AND status IN (...)` (self_grow allowed `open,failed`; gap_build `open,failed,parked`; no row gives `group_busy`), `INSERT INTO gap_tasks (code, group_id, origin, day, gap_ids, notify_ids)`, audit `build` per §5.10, skip audits `('code','GAP-<id>','set','goal_protected',NULL,'skipped','agent:praw')`; follow-up tx §3.4.6 (`grow_followup_used`, `grow_attempts`). Consumed by 16-19, 20, 26.
- Acceptance: successful start writes all three rows plus audits in one tx; a concurrent start gives `group_busy` and the CT counter rolls back; follow-up spends `followups = 1` once; `task_busy`/`task_closed` roll back both updates; extra tests `test_followup_tx_tokens`, `test_audit_tokens_in_refuse_tuple` (§3.4.7 list, part of #67).
- Review Focus: RF-09.

**T89-16** backend, M. Trust writers.
- Files: `core/code/service.py` (`TRUST_PATH_RE`, trust write block, human Founder follow-up), `tests/code/test_grow_request.py`, `tests/growth/test_gaps_scans.py` (`test_trust_scan`). Turns green: #53 (incl. A3 follow-up to an existing untrusted folder). Depends: T89-15, T89-05.
- Interfaces: `TRUST_PATH_RE = re.compile(r"tools/self/([a-z][a-z0-9]{1,15})/")`; `trust_names = sorted(set(findall(goal)))[:10]`; order per name: already trusted nothing; `os.path.isdir(self.root/tools/self/<name>)` no row plus audit `('code', code, 'refuse', 'self_tool_trust', NULL, name, actor)`; else `INSERT ... ON CONFLICT (name) DO NOTHING` plus audit `add`. Origins `founder_task`, `gap_build`. Consumed by 22.
- Acceptance: all #53 cases (Founder human task naming the path; no path no row; grow, tainted or non-Founder no row; gap_build tool group; N2 existing untrusted folder on both paths; already trusted no row and no refuse audit; A3 Founder follow-up naming an existing untrusted folder no row plus audit); scan: the string `self_tool_trust` only in `core/code/service.py`, `core/selftools/offer.py`, the 0017 SQL and tests, and `INSERT INTO self_tool_trust` only in `core/code/service.py`.
- Review Focus: RF-10.

**T89-17** backend, M. Enqueue payload, locked folders, `_grow_info`.
- Files: `core/code/service.py` (`_enqueue`, `_grow_info`), `tests/code/test_grow_request.py`, `tests/code/test_grow_paths.py`. Turns green: #32, #54. Depends: T89-16, T89-04.
- Interfaces: `_enqueue` payload `"grow": bool` and, when true, `"locked": [names ordered by name]` from `self_tool_trust` (also for follow-ups); `_grow_info(code) -> (group_id, kind, gap_ids) | None`. Job kind passes `grow` and `locked` only when `p.get("grow") is True`. Consumed by 18.
- Acceptance: #32 (path_rule matrix; payload `grow` and `locked` only for `self_grow` rows; job kind passes both); #54 (a grow row touching `tools/self/<trusted>/manifest.json` gives `protected_path`, a Founder human row is allowed, payload `locked` is the sorted names).
- Review Focus: RF-11.

**T89-18** backend, M. PR text of grow rows.
- Files: `core/code/service.py` (`_self_text(self, row, res, grow=None)`; call site awaits `_grow_info` first), `tests/code/test_self_publish.py` (existing `_self_text` signature recheck), `tests/code/test_grow_request.py`. Turns green: #57. Depends: T89-17, T89-03.
- Interfaces: title `Self-grow GG-{gid}: {kind}`; goal passed to `prompts.pr_body` is `title + "\nGaps: " + ", ".join(GAP-i for i in gap_ids[:20]) + " +N"`; body `SP.mask_ids(mask_secrets(body))` before `SP.mask_pii`. Consumed by 19 (ship).
- Acceptance: title fixed even when the worker summary has one; body holds gap ids and no need or example text (planted marker in both absent); a Discord id or secret in the worker summary is masked; the worker still receives the full goal.
- Review Focus: RF-12.

**T89-19** backend, M. Growth-off strip and ship gate.
- Files: `core/code/service.py` (watcher tick `grow_off`, `_watch_row(sp, row, on, grow_off)`, `_ship` gate after `self_disabled`), `tests/code/test_self_watcher.py` (existing `_watch_row` signature recheck), `tests/code/test_grow_watcher.py`. Turns green: #56. Depends: T89-15, T89-02.
- Interfaces: `grow_off = frozenset(codes in gap_tasks with origin='self_grow')` when `growth.self_grow.enabled` is off; strip condition per §3.8; `_ship` calls `_fail(code, "grow_disabled")` before `_push`. Consumed by 26.
- Acceptance: growth off with one open grow PR gives a body PATCH without the marker and no merge; `gap_build` PR untouched; growth on untouched; growth turned off while a grow row is running gives `grow_disabled` and no PR (N5) and a follow-up push is also stopped; a `gap_build` row still ships.
- Review Focus: RF-13.

### 5.4 Planning and lifecycle (wave 4)

**T89-20** backend, L. Counted set, qualified, goal, `plan`.
- Files: `core/growth/gaps.py`, `tests/growth/test_gaps.py`. Turns green: #25, #26, #27, #28, #60. Depends: T89-11, T89-15.
- Interfaces: `GapService.counted(group_id)` (E, P, E2, SIG, F with fresh `is_owner(cfg, policy, Actor("discord", str(requester_id), ""))`, S, C, K), `GapService.plan(slug) -> GrowStart | str` (read-only; tokens `gap_unknown`, `group_busy`, `group_parked`, `group_closed`, `gap_access`, `group_unqualified`, `goal_protected`), goal builder per §5.4 (first line `Self-grow GG-{gid}: {kind}`, `KIND_RULE`, protected sentence for `self_grow` only, at most 6 lines, 4000-char trim), `row_taint` on shown `gap_ids` (N1b), `notify_ids` cap 50, advisory protected terms. Consumed by 13 (via `ctx.gaps.plan`), 21, 22, 23.
- Acceptance: all #25 cases incl. single non-Founder tainted, two people near-identical clean with no staff example, Founder plus uncorroborated staff clean with staff gap absent from goal and `gap_ids`, signal clean, one person two reports tainted, lost Founder role tainted (C-20), the two N1b cases, `notify_ids` at most 50, `is_owner` exception means not Founder; plan writes nothing (#26 DB unchanged); #27 goal format and 6-gap max-length fixture; #28 every gap protected gives `goal_protected`, no row, status unchanged; #60 group of 3 with one offending gap starts with the other 2 and the skip audit is in the tx, group not parked.
- Review Focus: RF-14.

**T89-21** backend, M. `gap_list` and `gap_group` tools.
- Files: `core/growth/gaps.py`, `tests/growth/test_gaps.py`. Turns green: #17, #18, #50. Depends: T89-20.
- Interfaces: `ToolSpec("gap_list", DESC_L, ..., override_only=True)`, `ToolSpec("gap_group", DESC_G, SCHEMA_G, ...)`, results R3, list format §5.3 (cap 12000), refusals in the §5.3 order; `GapService.initial` extended to return only `gap_report` (the other two are offered via `tools_override` by T89-28). Consumed by 28.
- Acceptance: #17 untainted only, caps, wrapping, no person ids, refused outside `self_grow`; #18 create and attach, `slug_reserved`, `gap_unknown`, `gap_tainted`, `gap_grouped`, `kind_mismatch`, `group_closed`, all or nothing, audit add, `updated_at` bumped; #50 injection fixture: model groups A with B's unrelated GAP-41 gives `row_taint` 1 and `taint=tainted`; same attack on a Founder group is clean with A's gap absent from goal and `notify_ids`.
- Review Focus: RF-15.

**T89-22** backend, M. `build_goal` and tool name.
- Files: `core/growth/gaps.py`, `tests/growth/test_gaps.py`, `tests/code/test_grow_request.py`. Turns green: #30. Depends: T89-21, T89-16.
- Interfaces: `GapService.build_goal(ref) -> GrowStart | str` (ungrouped GAP-n creates group `gap-<n>` in one tx; GG-n direct; tokens `group_busy`, `group_closed`, `gap_access`, `gap_unknown`), `tool_name(slug, gid)` (§3.4 snippet, fallback `gg{gid}`), gap_build template with TOOL_LINE and "unverified source". Calls `code.start_grow(GrowCtx(...), {"target":"self","goal":gs.goal}, gs)`. Consumed by 23, 31.
- Acceptance: #30: Founder `GrowCtx` works; non-Founder `not_founder`; tainted gap gives tainted row; works with growth off; parked allowed; grow caps not applied but self caps are; `row_taint = any(g.tainted)`; `notify_ids` = all agent gaps shown.
- Review Focus: RF-16.

**T89-23** backend, M. Live notice. Status: Done.
- Files: `core/growth/gaps.py` (`live(g)`), `tests/growth/test_gaps.py`. Turns green: #39, #66. Depends: T89-22, T89-24.
- Interfaces: `GapService.live(g)` per §3.9 (CAS to `live`; tool names via `code.merged_tools(code)`; per distinct `coalesce(thread_id, channel_id)` set `notified = 1` then post G1 or G2 via `ctx.sinks.for_channel(...)`; clear `requester_id`). Consumed by 26.
- Acceptance: one post per distinct thread among `notify_ids`; second pass posts nothing; missing channel skipped; non-counted member gets no post; single non-Founder tainted group notifies its reporter; `gap_build` notifies every agent gap shown.
- Review Focus: RF-17.

**T89-24** backend, M. CI helpers. Status: Done.
- Files: `core/code/service.py` (`grow_ci`, `close_grow_pr`, `merged_tools`, `is_live`), `core/code/selfpr.py` (`SelfPR.pr_ci_runs`, `pr_ci_verdict`), `tests/code/test_self_ci.py`. Turns green: #37. Depends: T89-19, B-1.
- Interfaces: signatures in spec §3.8 "CodeService helpers" (restored, B-1). Consumed by 23, 26, 36.
- Acceptance: #37 filters on each run field, `action_required` is `pending`, foreign runs ignored; fake opener only; no token or body in any log record; foreign author PR is refused (`self_pr_foreign`, TASK-088 rule).

**T89-25** backend, M. Admin helpers and retention.
- Files: `core/growth/gaps.py`, `tests/growth/test_gaps.py`. Turns green: #46. Depends: T89-22, T89-01.
- Interfaces: (plan) `GapService.ungroup(n, actor_id) -> str` and `GapService.dismiss(ref, reason, actor_id) -> str` return a token (`ok`, `group_busy`, `group_closed`, `slug_conflict`, `cannot_move`, `gap_unknown`), commands map tokens to G-strings; `GapService.sweep()` registered with `ctx.jobs.add_sweep`. Consumed by 32.
- Acceptance: #46 retention per §3.11 with FK integrity (`foreign_key_check` empty), `self_tool_trust` untouched, audit rows kept; ungroup and dismiss behaviours of §3.10 at service level (extra tests): new `gap-<n>` group, audit `move`, failed source becomes open, parked stays parked, signal gap or sole gap refused, dismiss clears `requester_id` and masks the reason.
- Review Focus: RF-18.

**T89-26** backend, L. Reconcile, follow-ups, red close. Status: Done.
- Files: `core/growth/gaps.py`, `tests/growth/test_gaps.py`, `tests/growth/test_gaps_reconcile.py`. Turns green: #33, #34, #35, #36, #38. Depends: T89-25, T89-23, T89-24, T89-19.
- Interfaces: `GapService.reconcile(daily)`, `followup_ok(g, t)`, `fail(g, token)`, `FOLLOWUP_CI`, `FOLLOWUP_WORKER`, `RETRY_ON` (builder checks the set against `_fail` call sites and records the result). Calls `code.start_grow(GrowCtx(praw, "self_grow", None, ...), {"task": r.code, "goal": FOLLOWUP_*}, GrowStart("grow_followup", ...))`, `code.grow_ci`, `code.close_grow_pr`, `code.is_live`, `live(g)`. Consumed by 27.
- Acceptance: red CI follow-up once (followups 1, attempts 2, audit), a second red no follow-up, one deduped close after 24 h, group parked; `worker_failed` with no PR gives FOLLOWUP_WORKER; `no_changes` and `protected_path` give failed with no follow-up; `gap_build` rows get neither; switches off give neither; every row of the §3.9 state table incl. `manual_required` to `live` only on a daily `is_live` check, `failed` to `open` on ungroup, no path to parked from plan.
- Review Focus: RF-19.

### 5.5 Runner and wiring (wave 5)

**T89-27** backend, M. Scheduler. Depends: T89-26, T89-02.
- Files: `core/growth/selfgrow.py` (new, `GrowRunner`), `tests/growth/test_selfgrow.py`. Turns green: #40.
- Interfaces: `GrowRunner(ctx)` with a 60 s tick under non-blocking `self._lock`; every 5th tick `gaps.reconcile(daily=False)`; claim `INSERT INTO grow_runs (day) ... ON CONFLICT DO NOTHING RETURNING day`; `run_once(day)` is called here and defined in T89-28 (stub returning `("skipped","nothing",None)` in this task); exception gives `failed/run_failed` and ERROR `growth.self_grow.run_failed`; `gaps.reconcile(daily=True)` after the run; startup `UPDATE ... 'interrupted'`. Consumed by 28, 29.
- Acceptance: all #40 cases (before hour nothing, at hour one run, second tick nothing, same-day restart runs, next-day no backfill, switch off no claim and later same day runs, `running` at start becomes interrupted, concurrent ticks one run, `run_once` exception becomes `failed/run_failed`).
- Review Focus: RF-20.

**T89-28** backend, L. `run_once`. Status: Done. Depends: T89-27, T89-09, T89-21, T89-06.
- Files: `core/growth/selfgrow.py`, `tests/growth/test_selfgrow.py`. Turns green: #22, #41, #42.
- Interfaces: `async run_once(day) -> (status, reason, run_id | None)` steps 1-9 of §3.6; builds `AgentRequest(agent_id="praw", trigger="self_grow", ..., tools_override=("gap_list","gap_group","code_task"), system_extra=<file text>, sink=ctx.sinks.for_channel(hq, praw))`; reasons as the §3.6 list. Reads `prompts/_system/self-grow.md`; reads `ctx.loopguard.global_rule`.
- Acceptance: exact request fields; nothing eligible gives `skipped/nothing` with no engine call; prompt missing gives `failed/prompt_missing` plus ERROR; `res.ok` False gives `engine_error`; `run_id` kept only if 32 hex; darwin gives `("skipped","not_configured",None)` with no engine call (#22); loop guard `global_rule` set gives `("skipped","paused",None)` (extra test, pinned by #65); G3 footer lists today's codes (#42).
- Review Focus: RF-21.

**T89-29** backend, M. Extension wiring and startup checks. Depends: T89-28, T89-11, T89-14, T89-10.
- Files: `core/growth/gaps_ext.py` (new, `init(ctx)`), `core/extensions.py` (entry right after `"core.selftools.offer"`, not REQUIRED), `tests/growth/test_gaps_ext.py`, `tests/code/test_code_ext.py:14` and `tests/reminders/test_misc.py:277` (order pins, run unchanged).
- Turns green: #47, #58.
- Interfaces: `ctx.gaps = svc`; `ctx.tools.on_fail = svc.on_tool_fail`; `ctx.log.signal = svc.on_log`; at recover `svc._loop` and `svc._builtin` per §3.2; `GrowRunner` started after `approvals.recover` only when `ctx.surface == "discord"`; refusal sets `ctx.gaps = None`, logs ERROR `gap.init_refused` and installs no hooks.
- Acceptance: #47 each refusal row (open max 3, day max 11, signal max 0 and 4, `CORROBORATE_MIN` 0.4) and the passing values; #58 3 × ValueError from an MCP-registered tool, from `mcp_use` or from a tool registered after recover count 0, a built-in registered before recover counts, 2 qualified signal groups plus 1 tool group start one signal task and one tool task and the second signal pick gives `grow_signal_day`.
- Review Focus: RF-22.

### 5.6 Discord commands (wave 6, serial)

**T89-30** backend, M. `setting_set`, registration, `/gap list`. Status: Done. Depends: T89-29, T89-25, T89-02.
- Files: `core/discord/gap_commands.py` (new, `SlashCommandGroup("gap")`), `core/discord/commands.py` (late-import registration after `register_code_commands`; `setting_set` branch), `tests/discord/test_gap_commands.py`, `tests/growth/test_gaps_scans.py` (`test_settings_write_scan`).
- Turns green: #04, #43, #62, #64.
- Interfaces: each handler starts with `_start(app, interaction, "gap_<sub>")`, replies via `_say`, logs denials with `_deny_log`, replies G15 when `ctx.gaps` is None. `setting_set` returns G17 plus `settings.denied` reason `not_owner` when `growth.self_grow.enabled` is set to on by a non-Founder.
- Acceptance: #04; #43 (Founder, approver in a department channel, approver elsewhere G10, others G9; status filter; no ids; at most 2000 chars); #62 approver scope (DM, Founder room, DEV-persona Founder gap absent; DEV thread gap present; another department absent); #64 write scan allows `settings.set(` only in `commands.py` `setting_set` and the three `core/growth/personas.py` sites.
- Review Focus: RF-23.

**T89-31** backend, M. `/gap build`. Status: Done. Depends: T89-30, T89-22.
- Files: `core/discord/gap_commands.py`, `tests/discord/test_gap_commands.py`. Turns green: #44, #55.
- Interfaces: calls `GapService.build_goal(ref)` and `code.start_grow(GrowCtx(...), {"target":"self","goal":gs.goal}, gs)`; attachment `discord.File(io.BytesIO(b), filename="goal.txt")`; confirm = `sha256(b).hexdigest()[:6]`; audit `build/gap_build` in the tx.
- Acceptance: #44 two steps, card text has no goal and the attachment is `goal.txt`, hash mismatch G7, non-Founder G9, GAP-n becomes a `gap-<n>` group, access G14, tool group card shows `self_<tool_name>`; #55 attachment bytes equal dispatched goal bytes, every gap shown is in the attachment, backticks absent, `sha256(attachment)[:6] == confirm`, `_say` masking does not touch the attachment.
- Review Focus: RF-24.

**T89-32** backend, M. `/gap ungroup` and `/gap dismiss`. Status: Done. Depends: T89-31, T89-25.
- Files: `core/discord/gap_commands.py`, `tests/discord/test_gap_commands.py`. Turns green: #45, #51.
- Interfaces: maps `GapService.ungroup` and `dismiss` tokens to G8, G9, G12, G13, G18, G19; `reason` option declared `max_length=200`.
- Acceptance: #51 (gap moves to a new open `gap-<n>` group, audit `move`, failed source becomes open, parked stays parked, building or shipped G12, live or dismissed G13, ungrouped or signal or sole G18, non-Founder G9, moved gap cannot be regrouped by `gap_group`); #45 dismiss (permissions, statuses, ids cleared, masked note, audit, `max_length=200`).
- Review Focus: RF-25.

### 5.7 Verification (wave 7, tester)

**T89-33** tester, M. Scans, pins and acceptance. Depends: T89-32.
- Files: `tests/growth/test_gaps_scans.py` (`test_source_pins`), `tests/growth/test_spec_fixes.py`, `tests/growth/test_acceptance.py`. Turns green: #65, #67, A-1, A-2, A-3, A-4.
- Acceptance: #65 raw-text pins (no comment stripping) for `AgentRequest(` with `trigger="self_grow"`, `GrowCtx(` with `"self_grow"` and `"human_message"`, `start_grow(` call sites, `"gap_list"`/`"gap_group"` in `tools_override=`, other `"self_grow"` mentions, loop-guard paused; #67 three spec fixes; A-1 (two people, near-identical, clean row, no example, live, G1 once per thread), A-2 (one non-Founder, two reports, `taint=tainted`), A-3 (10 × `mcp.server_down`, `code.start_failed`, `tool_error:ConnectError` record zero gaps), A-4 (switch off: no run claims the day, open grow PR loses marker and is not merged). A scan that finds a defect goes to backend, not fixed by tester.

**T89-34** tester, S. Gate 1 coverage audit and recheck list. Depends: T89-33.
- Files: none (report). Acceptance: each test named in section 7 of this plan exists, passes, and the report cites the pytest output line; the spec "Existing assertions to recheck" list is run explicitly (table counts, `test_code_tools.py::test_validate`, `tests/test_overlay_prompt.py:65`, engine tool-list pins, selftools discovery and offer pins with `trusted`, `_watch_row` and `_self_text` signatures). A missing or skipped test is a DoD miss.

**T89-35** tester, S. Full regression. Depends: T89-34.
- Files: none (report). Acceptance: full `pytest` green with counts; repo-target code-task tests unchanged; Linux CI run shows the TASK-088 sandbox cases executed; darwin run shows grow and runner `not_configured` cases passing.

### 5.8 Probe (wave 8, blocked on owner)

**T89-36** tester, S. Probe P89-1. Status: Done (P89-1, A1, A4 PASS on 2026-12-22 and 2026-12-23; the probe ran after G-1 and G-2). Depends: T89-35, T89-24.
- Files: none (report; raw status codes only, no token values). Acceptance: fork PR CI runs are listed with the fields spec §3.8 `pr_ci_verdict` defines and run without manual approval; result recorded before the owner turns `growth.self_grow.enabled` on.

### 5.9 Gate 2, docs, release (wave 9)

| ID | Owner | Task | Depends | Acceptance |
| :--- | :--- | :--- | :--- | :--- |
| T89-37 | security | Gate 2 code audit | T89-35, T89-36 | Verifies section 7 conditions against code, the sa calls SA-1..SA-5, token and id absence from logs and PR text, the settings write scan, the source pins. Report Approved before release. |
| T89-38 | document | Book chapters, setup.md switch row, `/gap` help incl. ungroup, setup.md note on Founder-named `tools/self/<name>/` and staff-tool rebuild (N2), Changelog, index lines (`docs/plans/_index.md`) | T89-37 | Book migration line 0017; growth and code chapters updated; spec status updated; every doc line traced to a passing test. |
| T89-39 | git, devops | Release: merge order and manual deploy | T89-37 | TASK-088 and 0016 must be released and deployed first (section 8); then this branch; manual VPS deploy runs 0017; both switches stay off until the owner signs. |
| T89-40 | pm | DoD sign-off | T89-38, T89-39 | Evidence cited for every task; every condition of section 7 shows a passing test or probe line. |

## 6 Review Focus index
Each item is not covered by a section 7 test. The owning task adds the named test.

| RF | Task | Input class or failure mode | Added test |
| :--- | :--- | :--- | :--- |
| RF-01 | 01 | 0017 applied on a 0016 database with existing TASK-088 rows; running the runner twice | `test_0017_on_0016_with_rows`, `test_0017_not_rerun` |
| RF-02 | 04 | paths with `./`, `//` or `..` segments, a quoted non-ASCII path, a path ending in `/` | `test_path_rule_odd_forms_never_allowed` (each is refused or protected, never allowed) |
| RF-03 | 05 | `properties` as a list, `items` as a list (dropped), `type` list with an unknown member, `required` duplicates, property names under `items` counted toward 16, unreadable trust DB path | `test_plain_schema_odd_shapes`, `test_trust_db_unreadable_all_plain` |
| RF-04 | 07 | Kelvin sign `K` and `İ` in `need` (non-ASCII so empty), two empty sets, underscore tokens (`pdf_to_csv`), digits-only need | `test_words_odd_inputs`, `test_near_two_empty_false` |
| RF-05 | 08 | 201st gap from another person (overall cap), 1001st distinct run evicts the oldest LRU entry, `is_owner` raising at store | `test_gap_rate_overall_200`, `test_run_lru_evicts_oldest`, `test_report_is_owner_exception_stores_zero` |
| RF-06 | 10 | 501st distinct key evicts the oldest, `_loop` None or closed drops the event without raising, two concurrent `record_signal` for one key | `test_counter_evicts_at_500`, `test_closed_loop_drops_event`, `test_record_signal_concurrent_one_group` |
| RF-07 | 11 | `system` or `event` outside the regexes (uppercase, 65 chars), non-str message, ERROR from a `CRITICAL` level | `test_on_log_bad_names_ignored`, `test_critical_level_counts` |
| RF-08 | 14 | a `failed` row with a PR holds a slot, a `failed` row without a PR frees it, `swept` with a PR holds | `test_open_slot_rules_failed_and_swept` |
| RF-09 | 15 | follow-up where `followups` update succeeds but the attempts guard fails (both must roll back), `skipped` ids that no longer exist | `test_followup_attempts_refusal_rolls_back`, `test_skip_audit_unknown_id` |
| RF-10 | 16 | uppercase or 1-char or 17-char names in the goal, 11 distinct names (first 10 sorted), name inside a code fence | `test_trust_names_edge_forms` |
| RF-11 | 17 | `locked` entries that are not strings, uppercase, 17 chars or not a list; `grow` equal to `"true"` or `1` (only `True` counts) | `test_payload_locked_malformed_ignored`, `test_payload_grow_must_be_true` |
| RF-12 | 18 | worker summary holding a TASK-088 marker comment in a grow row; more than 20 gap ids gives `+N` | `test_grow_body_marker_neutralised`, `test_gaps_line_plus_n` |
| RF-13 | 19 | body PATCH returns non-200 (retried next tick, not marked done), marker in upper case, PR already merged | `test_strip_patch_failure_retried`, `test_strip_case_insensitive`, `test_strip_skips_merged` |
| RF-14 | 20 | need with a newline plus a fake `- GAP-999 (agent):` line cannot become a second gap line or a second first line; a group with 20 or more members shows `+n more` | `test_goal_newline_injection_flattened`, `test_goal_more_gaps_line` |
| RF-15 | 21 | `gap_list` cap 12000 cutting inside an untrusted marker pair; duplicate ids in one `gap_group` call; two calls racing for one gap | `test_gap_list_cap_keeps_marker_pairs`, `test_gap_group_duplicate_ids`, `test_gap_group_race_one_wins` |
| RF-16 | 22 | slug that sanitises to under 2 chars or starts with a digit (fallback `gg<gid>`), two ungrouped GAP-n builds racing for slug `gap-<n>` | `test_tool_name_fallback`, `test_build_goal_slug_race` |
| RF-17 | 23 | send raising for one thread (others still post; failed one stays `notified=1`, at most once), `notify_ids` naming a deleted gap, `merged_tools` empty | `test_live_one_thread_fails_others_post`, `test_live_deleted_gap_in_notify_ids` |
| RF-18 | 25 | ungroup slug conflict (`gap-<n>` already exists) gives the conflict token (spec §3.10 line, not in #51); ungroup of one gap from a 2-gap group; dismiss reason holding Discord ids | `test_ungroup_slug_conflict`, `test_ungroup_two_member_group`, `test_dismiss_reason_ids_masked` |
| RF-19 | 26 | red close at 23 h 59 min (no close) and 24 h 01 min (close); one group raising inside `reconcile` does not stop the others and logs `gap.reconcile_failed` WARNING | `test_red_close_boundary`, `test_reconcile_isolates_group_errors` |
| RF-20 | 27 | `growth.self_grow.hour` stored as `abc`, `24` or `-1` falls back to 3 with `bad_hour` WARNING; invalid `app_timezone` does not kill the loop | `test_bad_hour_fallback`, `test_bad_timezone_logged_not_fatal` |
| RF-21 | 28 | `hq_unavailable`; `run_id` of 32 uppercase hex or an int is dropped; `res` without a `run_id` attribute | `test_run_once_hq_unavailable`, `test_run_id_uppercase_dropped` |
| RF-22 | 29 | `ctx.mcp` absent (no MCP configured) while taking the `_builtin` snapshot; `CORROBORATE_MIN` 0.49 and 1.01 refused, 0.5 and 1.0 accepted; init called twice | `test_snapshot_without_mcp`, `test_corroborate_min_bounds`, `test_init_twice_no_double_hooks` |
| RF-23 | 30 | a gap whose channel was deleted (`get_channel` None) is hidden from approvers; an approver inside a thread whose parent lookup is None gets G10 | `test_list_deleted_channel_hidden`, `test_list_thread_parent_unknown` |
| RF-24 | 31 | `confirm` that is not 6 lowercase hex (7 chars, uppercase, empty) gives G7 without raising; two confirms racing gives one start and `group_busy` for the other | `test_build_confirm_malformed`, `test_build_confirm_race` |
| RF-25 | 32 | ids such as `GAP-0`, `gap-5`, `GG-`, a 25-digit number; dismiss on a group that changed to building between read and write | `test_gap_ref_parse_edges`, `test_dismiss_race_group_busy` |

## 7 Gate 1 condition map
| Condition | Tasks | Tests |
| :--- | :--- | :--- |
| G1T089-01 backing in the tx | 14, 15, 20 | #29, #63 |
| G1T089-02 `start_grow` unreachable from a ToolSpec | 12, 33 | #31, #65 |
| G1T089-03 `protected_path` for grow rows | 04, 17 | #32, #61 |
| G1T089-04 signal allowlists and cooldown | 10, 11, 29 | #11, #12, #13, #14, #58, #59 |
| G1T089-05 ids never leave the DB | 08, 18 | #06, #57 |
| G1T089-06 tainted `self_grow` run refused | 13 | #20 |
| G1T089-07 only a Founder turns growth on | 30 | #04, #64 |
| C-08 corroboration and `/gap ungroup` | 07, 20, 21, 32 | #25, #49, #50, #51 |
| C-09 plain text, trust list, locked folders | 05, 16, 17 | #52, #53, #54 |
| C-10 card equals dispatched bytes | 31 | #44, #55 |
| C-11 growth off strips marker | 19 | #56 |
| C-12 masking at store and goal build | 03, 08, 18, 32 | #08, #45, #57 |
| C-13 exception allowlist, one signal group per day | 10, 14, 29 | #12, #58 |
| C-14 ERROR inventory and cooldown | 11 | #13, #59 |
| C-15 skip the gap, never park | 20, 15 | #28, #60 |
| C-16 PROTECTED additions and tree test | 04, 17 | #32, #61 |
| C-17 approver scope | 30 | #43, #62 |
| C-18 tx re-read | 14 | #63 |
| C-19 `human_message` only | 01, 08 | #01, #07 |
| C-20 fresh Founder check | 20 | #25 |
| C-21 settings write path scan | 30 | #04, #64 |
| C-22 source pins, `run_once` paused | 28, 33 | #31, #65 |
| C-23 live notices to counted gaps | 23 | #39, #66 |
| N1a no stop words, A3 stop-word tail | 07 | #49 (stop-word tail fixture) |
| N1b shown-set backing, notify cap 50 | 20 | #25 (two N1b cases, cap) |
| N2 no trust for an existing untrusted folder, A3 follow-up | 16 | #53 (N2 cases, A3 follow-up fixture) |
| N3 secrets before ids, cut after masking, reason max 200 | 03, 08, 32 | #08, #45 |
| N4 finite numbers, 16 names, depth 4, A3 `required` subset, `10**400` | 05 | #52 (A3 fixtures, 10**400) |
| N5 `grow_disabled` at ship | 19 | #56 |
| N6 authz helpers in PROTECTED | 04 | #61 |
| P89-1 fork PR CI runs | 24, 36 | #37; probe T89-36 |

## 8 Held paths and manual deploy
Autodeploy holds `deploy/`, `.github/`, `core/migration/versions/`, `mcp/**`. This plan touches only one held path:
- T89-01 `core/migration/versions/0017_self_grow.sql`. Human merge, manual VPS deploy; restart runs the migration. Rollback: the §5.2 rollback SQL (stop the bot, sqlite3 CLI) or the pre-deploy backup.

TASK-088 is built and not released. Its migration 0016 is also a held path. Release order: 0016 and 0017 deploy by hand in order on the VPS before any code that uses them runs (autodeploy would ship code against the old schema). Recommended: one release of the TASK-088 branch with held paths first, then code. T89-04 reads `.github/` as protected but does not edit it. No workflow, classifier, `deploy/` or `mcp/` file changes in this plan. Not held (autodeploy ships after merge): everything under `core/`, `prompts/`, `tests/`, `docs/`.

## 9 Owner prerequisites
| ID | Item | Blocks |
| :--- | :--- | :--- |
| G-1 | TASK-088 owner prerequisites O-1..O-6 done and TASK-088 released (fork, tokens, App, rulesets, VPS deploy of 0016) | T89-36, T89-39 |
| G-2 | VPS manual deploy of 0017 before the switch is turned on | T89-36 |
| G-3 | done 2026-12-21: B-1 and B-2 restored in the spec | none |
| G-4 | Owner knows the residual: two colluding staff or one person with two accounts corroborate; guild membership hygiene is an owner item (Gate 1 section 7). Accepted by owner 2026-12-23. | Gate 2 sign-off |

None of G-1, G-2, G-4 blocks T89-01..T89-35; code tasks run on a dev Mac plus Linux CI with fakes.

## 10 Critical path
- Request lane: T89-03 -> 12 -> 13 -> 14 -> 15 -> 20 (joins the gaps lane after 11) -> 21 -> 22 -> 25 -> 26 -> 27 -> 28 -> 29 -> 30 -> 31 -> 32 -> 33 -> 34 -> 35 -> 37.
- Gaps lane: 07 -> 08 -> 10 -> 11, ready before 20 needs it.
- B-1 and B-2 were resolved before the build (spec text restored).
- Parallel lanes: wave 1 runs seven tasks at once; the engine lane (09) and the plain-schema lane (05) are off the critical path.

## 11 Risks
- Restored spec text (B-1, B-2) was written before A1-A3; builders check it against the A1-A3 names (e.g. `pr_ci_verdict` fields, G-string placeholders) and flag any mismatch in the handoff.
- Inventory test (T89-11) may find existing ERROR events nobody classified; the task classifies them, which touches the allowlist and needs a security read at Gate 2.
- `core/code/service.py` has 9 serial tasks; one slip delays waves 4-6. Keep them as small commits.
- Taint, trust and corroboration logic (T89-16, T89-20) is the security core; ask security for a test read before wave 5.
- The word rule allows up to 40 percent of a corroborated need to be one person's words (spec residual, A3). Owner already accepted closure A.
- TASK-088 is unreleased and still has Gate 2 CONDITIONAL_APPROVE items; this plan builds on that branch, so a Gate 2 fix to TASK-088 may touch `core/code/service.py` and force a rebase of wave 3.
- Spec §3.5 start by `/gap build` works with growth off and `code.self_enabled` on; the owner should know a Founder can still start self tasks with growth off.

## 12 Sign-off (2026-12-23)
Status: **Completed with exceptions.** Released on master (`0805b02` at the end of 2026-12-23); `growth.self_grow.enabled` and `code.self_enabled` are on. The first end-to-end grow run shipped `tools/self/gap2` with no human merge. Evidence: `docs/test-reports/2026-12-23-task088-089-live-probes.md`; Gate 2 record: `docs/security/2026-12-22-gate2-task089-self-grow.md`.

Open exceptions (owner list, 2026-12-23):
- Low RT-A-07 (Gate 2 §4).
- RT-B-05..09 as listed by the owner. Gate 2 §1 and §3 record RT-B-05 as Fixed (moot); open Lows are RT-B-06, RT-B-07, RT-B-08 and RT-B-09 (Gate 2 §4). Also open: RT-B-03 residual (Gate 2 §4).
- B6: plan an off-host backup (the `stat` checks are done; the backup is due after deploy, per the Gate 2 record).
- B9: bot peak RSS check with every MCP server up, and the largest read result.
- Revoke the old classic PAT "For Assistant" (open; needs the owner's yes).
- P0-CG open item: the record marks P0-CG done; the open sub-item was not identified in the record. Owner to name it.
- R-PR33-1 (Low, see `docs/security/2026-12-22-gate2-task089-self-grow.md`, section "Post-release fix PR #33").

Accepted not run (owner, 2026-12-23; recorded in `docs/helper/setup.md` §12.7): P-SC3b step 2 Founder half; P-SC8 forced `decide` failure; P-SC10 event-policy removal. These are TASK-088 items; the TASK-088 plan's sign-off lists them per row.

Accepted residual G-4 (owner, 2026-12-23): two colluding staff or one person with two accounts can corroborate a gap; guild membership hygiene is the owner's job (section 9, G-4).

Not in the owner list, in the record: the P-SC2 re-run after P-SC3b (Gate 2 record, P-SC2 line) is still open.
