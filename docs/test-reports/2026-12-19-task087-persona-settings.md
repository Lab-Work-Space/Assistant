---
title: "TASK-087 persona settings, stage 6 test report"
date: 2026-12-19
verdict: PASS
---

# TASK-087 persona settings: stage 6 test report

## Contents
- [Verdict](#verdict)
- [Commands and results](#commands-and-results)
- [Coverage against the spec](#coverage-against-the-spec)
- [Mutation check](#mutation-check)
- [Acceptance against the original request](#acceptance)
- [Defects](#defects)
- [Not checked](#not-checked)

## Verdict
PASS. No defect found by the tester. Security Gate 2 then found one Low finding (G2T087-01, `+x` after `-x` did not restore a listed tool); it was fixed test-first and the full suite was re-run on the release branch (below). Gate 2 record: `docs/security/2026-12-19-gate2-task087-persona-settings.md` §9.

## Commands and results
| Run | Command | Result |
|---|---|---|
| Full suite, tester (shared working tree, before the G2T087-01 fix; tree also held TASK-086) | `.venv/bin/python -m pytest -q -p no:cacheprovider` | `4639 passed, 26 skipped in 774.78s` |
| G2T087-01 tests | `.venv/bin/python -m pytest -q tests/test_persona_settings_g2.py` | `2 passed` |
| Targeted re-runs after the fix | persona, migration, growth-command and engine test files | `160 passed`, then `167 passed` |
| Full suite on branch `persona-settings` (TASK-087 only, after the fix) | `.venv/bin/python -m pytest -q -p no:cacheprovider` | `4633 passed, 26 skipped in 791.31s` |

The lower count on the branch is expected: TASK-086's tests live on branch `fix-task086` (PR #8), not on `persona-settings`. TASK-086 adds 8 `def test_` functions (`git diff origin/master fix-task086 -- tests`); 4639 − 4633 = 6 was not reconciled function by function.

The first tester launch passed `--timeout`, which is not installed, so nothing ran; it was re-run without it.

## Coverage against the spec
Every spec §7 item and every Gate 1 condition G1T087-01..08 maps to a test. No gaps; the tester wrote no new tests.
- Migration 0015: `tests/test_migration_0015.py` (7 items, including `test_check_refusals`).
- Owner gate, tools, deny list, reload, model, names, audit: `tests/test_persona_settings.py` (31 tests), e.g. `test_owner_gate_on_every_operation`, `test_tools_refusals`, `test_deny_blocks_offer_and_call_and_survives_reload`, `test_reload_drops_tampered_rows_per_field`, `test_reload_never_raises_on_a_bad_row`, `test_name_refusals`, `test_audit_exact_masked_and_tools_json`.
- Offer paths (G1T087-01): four tests drive the real `Engine.run`: module `initial()`, message-matched rctx tools, catalog and `tool_use`, mid-run `tool_use` and `mcp_use`, and a direct call to a blocked name.
- Commands: `tests/test_growth_commands.py::test_real_staff_hire_fire_move_dept_use_the_actor` uses the real `StaffService` (covers the `/hire` `/fire` `/move` `/dept add` actor fix), plus EN/TH replies, `command.denied`, and nickname paths `Forbidden`, `too_long`, `no_bot`.
- G2T087-01: `tests/test_persona_settings_g2.py` (`test_plus_restores_base_tool_that_is_not_grantable`, `test_plus_does_not_grant_a_non_base_tool`).
- Reserved ids: `tests/test_migration_0004.py` reserved-id test now inserts a hired row (override rows for `praw` are allowed).

## Mutation check
Run in a copy of the repo, not the working tree. Each deny guard was disabled in turn and `tests/test_persona_settings.py` plus `tests/test_migration_0015.py` were run; every mutation made at least one test fail.

| Guard disabled | Failed |
|---|---|
| `Registry._invoke` deny check | 2 |
| `for_agent` deny filter | 2 |
| `allowed[:]` filter | 1 |
| rctx filter | 1 |
| module `initial()` filter | 1 |
| `mcp_use` gateway filter | 2 |
| `tool_use` filter | 2 |
| catalog and `tool_use` block | 1 |

## Acceptance
Original request item 4 (configurable name, model, tools, effort per persona):
- `/persona view|set|reset` works for file personas, Praw and hired personas; owner or Founder only: met (tests above).
- Changes apply from the next task without restart; reload keeps valid overrides and drops a bad one per field: met.
- `-tool` blocks any tool at offer and call time; `+tool` lifts a deny or grants one of 14 basic tools; `respond` cannot be removed: met.
- Live use on Discord: not tested (see below).

## Defects
None open. G2T087-01 (Low, Gate 2) fixed; G2T087-02 (Low, docs) fixed.

## Not checked
- No live `/persona` probe on Discord; nickname sync needs the Change Nickname permission per persona bot.
- Migration 0015 not applied on the VPS (held path; manual deploy).
- Coverage not measured. Valgrind, performance, UI and fault-tolerance checks do not apply.
