---
title: "Security Gate 2 — TASK-087 persona settings (/persona view|set|reset)"
date: 2026-12-19
status: conditional
verdict: CONDITIONAL_APPROVE
gate1: docs/security/2026-12-19-gate1-task087-persona-settings.md
spec: docs/specs/2026-12-19-persona-settings-spec.md
---

# Security Gate 2 — TASK-087 persona settings

## Contents
- [1. Verdict](#1-verdict)
- [2. Domain results](#2-domain-results)
- [3. Gate 1 conditions](#3-gate-1-conditions)
- [4. Findings](#4-findings)
- [5. Checked, no finding](#5-checked-no-finding)
- [6. Tests and probes run](#6-tests-and-probes-run)
- [7. Residuals](#7-residuals)
- [8. Missing context and audited files](#8-missing-context-and-audited-files)
- [9. Closure (2026-12-19)](#9-closure-2026-12-19)

## 1. Verdict
**CONDITIONAL_APPROVE.** There is no High or Medium finding. The block list holds on every offer path and at dispatch, the owner gate is in the service, and reload drops bad overrides one row at a time. Two Low findings remain:
- G2T087-01: owner, fix test-first. Fixed after this audit, see §9.
- G2T087-02: Book update. I fixed the spec part myself. Book part done, see §9.

Release may proceed once G2T087-01 is fixed, or once the owner accepts it as a known limit. It fails closed (the result is narrower than intended, never wider).

## 2. Domain results
| Domain | Result |
| :--- | :--- |
| AuthN/AuthZ | PASS. `_owner` → `is_owner` on view, set and reset; CLI refused; actor fix G1T087-07 in `_run` |
| Tool grant/deny | PASS. G2T087-01 is Low and fails closed |
| Prompt/markdown injection (names) | PASS. `_NAME_OK` at set time and again at reload (`_name_ok`) |
| Alias/voice collision | PASS. `_common` + `_bare` + token and voice-bare collision checks |
| Log privacy | PASS. Logs carry ids, field names and fixed tokens only. `command.failed` logs only `exc_type`. Audit values are masked, with no truncated JSON |
| Migration | PASS. The reserved-id CHECK now applies to `hired` rows only. Rollback deletes reserved-id rows first. Doc gap in G2T087-02 |
| Secrets, native memory, supply chain, containers | N/A. There is no new secret, native code, dependency or image |

## 3. Gate 1 conditions
| Id | Status | Evidence |
| :--- | :--- | :--- |
| 01 High | MET | (a) `registry.py` `_invoke`: deny check before schema validation, `tool_denied`, `agent.tool_denied id tool`. `engine.py:186` is the only `invoke` caller (grep). (b) `engine.py` `allowed[:]` filter after module offers, plus `rctx`, `tb.initial`, and the catalog cleared when `tool_use` is blocked. (c) `tools_builtin/service.py` `_use` and `mcp/gateway.py` `use` refuse blocked names. (d) The `test_engine_*` tests drive the real `Engine.run` |
| 02 Medium | MET | `_tools_value`: every `-x` goes to deny, and `for_agent` filters deny when an override is set (brainstorm `_tools_for`). See G2T087-01 for the reverse direction |
| 03 Medium | MET | `_apply` checks each field on its own: name and aliases with `_name_ok`; `ov_tools` limited to `GRANTABLE` ∪ base match; `ov_deny` minus `NEVER_DENY` and non-str values. Any exception drops only that row (`persona.override_dropped field=all`) |
| 04 Low | MET | `GRANTABLE`/`NOT_GRANTABLE` constants; `grantable() = listed() & GRANTABLE`. The completeness test walks only literal `ToolSpec` names, which is harmless because the set is an allowlist |
| 05 Low | MET | `_common(bare)`: whole key and each token checked against COMMON_NAMES/VOCATIVES/PARTICLES/dept slugs and codes; ASCII keys under 3 characters refused; old name kept as an alias only if it passes |
| 06 Low | PARTIAL | (a) `ov_deny` is in §5.2; (c) `_tools_audit` stores the diff plus counts when the JSON is over 4000 characters. (b) See G2T087-02 |
| 07 Low | MET | `_run` passes `Actor` only to `staff` and `actor.ref` to lessons and overlays; generic `except` → `growth_unavailable` + `exc_type`. A test with the real `StaffService` asserts `discord:<id>` for hire, move, fire and dept add |
| 08 Info | MET | Notes `cards_to_hq`, `paid`, `price:in/out`; the view line "Cards ... go to HQ" |

Post-Gate-1 CHECK change (`kind = 'override' OR id NOT IN (...)`):
- No path makes a reserved id visible. In `reload`, an override row whose id is not a file id is skipped (`kind != "hired"` → continue), and a hired row with a reserved id is refused by the CHECK (`test_praw_override_accepted_hired_refused`).
- `persona_set` writes only `ov_*` columns and never `dept` or `status`.
- `/move` and `/fire praw` are still refused by `_target`, because `praw` is in `HQ_ONLY` (`tests/test_growth_staff.py:112,144`), whatever `intake_persona` is set to.

## 4. Findings
**G2T087-01 Low — `+x` does not restore a listed, non-grantable tool after `-x`** (`core/growth/personas.py` `_tools_value`, branch `if x in deny`).

Probe on `bank`: `-approval_request`, then `+approval_request`. The reply is `+approval_request` and the deny list is empty, but the tool is not in `p.tools` and `for_agent` does not offer it. The owner is told the tool is back when it is not; only `reset tools` restores it. No privilege is gained (fail closed). The cause is the wording of G1T087-02 itself ("adds to `ov_tools` only if grantable").

Remediation (backend, test-first): when `+x` removes `x` from deny, also add `x` to tools if `x` is grantable or matches the base `reg.base(pid).tools`. This mirrors the reload keep rule. Test: `-approval_request` then `+approval_request` on `bank`, and assert that `approval_request` is offered.

**G2T087-02 Low — rollback export note (G1T087-06b).** The spec did not tell the operator to export the `ov_*` columns before a rollback, and did not say that rollback restores file-level tool access or that Praw's override row is deleted.
- Fixed in this audit: the prose of spec §5.2 "Rollback" (the SQL blocks are unchanged; `tests/test_migration_0015.py` passes).
- Book `operations.md` (BOOK_UPDATES): done after this audit, see §9.

## 5. Checked, no finding
- Each GRANTABLE tool is safe for the owner to grant to any persona, because its handler guards itself:
  - `knowledge_write`: own dept or writable areas only, otherwise `area_read_only` (`knowledge.py:68`).
  - `task_create`: `not_allowed_here`/`tainted_run` (`task.py:29-32`).
  - `task_edit`/`task_cancel`: intake persona only (`task.py:50`).
  - `brainstorm_start`: trigger, taint and participant checks (`brainstorm.py:20-43`).
  - `brainstorm_end` and `brainstorm_pass`: `not_in_brainstorm`, `not_owner`, `not_participant`.
  - `pull_user`: `needs_human_trigger=True`.
  - `image_generate`: paid tier confirmed (`image.py:42`), with the paid note shown.
- `NOT_GRANTABLE` (`approval_request`, `screen_capture`): `+` refused (`tool_not_grantable`).
- Reload uses the static `GRANTABLE`, not `grantable()`. This is equivalent, because `for_agent` offers only registered tools.
- The only other places that add to `ctx.offered` are `_use` and `gateway.use`, and both are filtered. `ToolContext(` is built only in `engine.py:113`, and `for_agent(` is called only in `engine.py:134`.
- `file_personas` in `core/__main__.py` feeds only `RuntimePersonaRegistry` and the `hired` id set. No run uses a persona without `deny`.
- The `_write`/`_clear` SQL uses fixed column literals, and every value is bound.

## 6. Tests and probes run
- `pytest tests/test_persona_settings.py tests/test_migration_0015.py tests/test_growth_commands.py tests/test_migration_0004.py`: 155 passed.
- A temporary probe for G2T087-01 (deleted afterwards).
- Not run: the full suite (the tester runs it) and ruff (not installed in `.venv`).

## 7. Residuals
- The Gate 1 §5 residuals stand.
- Info: a tampered `kind='hired'` row that uses a file id is refused in the first loop, but its `ov_*` values still pass `_apply` for the file persona. This needs DB write access, and every value is re-validated.
- Info: a tighter CHECK (reserved id ⇒ `dept IS NULL AND status='active'`) would add defence in depth. Today `_target` is the only guard.

## 8. Missing context and audited files
Missing: `<PROJECT_ROOT>/CLAUDE.md` and `<PROJECT_ROOT>/.claude/rules/`.

md5 of the audited files at the end of the review:
```
449ad9e9e38bfdd4909f4dd28fe04a93 core/agent_tools/registry.py
73c705d1a24f23e2b0d42a1f230dccd0 core/agents/engine.py
67c18708670a33cbf5bb4914f7f72a6e core/growth/personas.py
e781e832eb45fadc235508ad98960ac9 core/voice/session.py
9e6f59804598ed8400058d65e75e601a core/discord/growth_commands.py
d5f8d667afe60205855d17c91f24239f core/interfaces.py
5932218af9f56bfd752b945527fce81f core/tools_builtin/service.py
73aafc068b8a1e0f74e93c7ee1fae4d1 core/mcp/gateway.py
8684aa441afc053adecea8e07a678529 core/migration/versions/0015_persona_settings.sql
288f726047e6a7c45202a23229e875e8 tests/test_persona_settings.py
54043defcafbc43bd94d2d4df716520f tests/test_growth_commands.py
26270849805631566a6bed9d290cb2f0 tests/test_migration_0015.py
c925e54a94ca166659fb2d7adfeffcc4 tests/test_migration_0004.py
```

## 9. Closure (2026-12-19)

Fixed after this audit (verified by reading the code and running the tests named below):
- **G2T087-01:** `core/growth/personas.py` `_tools_value`, branch `if x in deny`: `+x` now also adds `x` to the tools when `x` is grantable or the base persona's tools allow it, mirroring the reload keep rule. Tests written first: `tests/test_persona_settings_g2.py` (`test_plus_restores_base_tool_that_is_not_grantable`, `test_plus_does_not_grant_a_non_base_tool`; 2 passed). Full suite on branch `persona-settings`: 4633 passed, 26 skipped.
- **G2T087-02:** the Book's `operations.md` now carries the rollback export note, the Change Nickname permission and the manual (held-path) deploy of migration 0015.

Gate 1 condition G1T087-06 is now MET: (b) is closed by G2T087-02.

Still open: none. Not done here: a live `/persona` probe on Discord, and applying migration 0015 on the VPS by hand.
