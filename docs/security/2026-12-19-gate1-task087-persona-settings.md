---
title: "Security Gate 1 — TASK-087 persona settings (/persona view|set|reset)"
date: 2026-12-19
status: conditional
verdict: CONDITIONAL_APPROVE
spec_brief: sa brief TASK-087 (scratchpad) incl. AMENDMENT A1 (binding); target spec docs/specs/2026-12-19-persona-settings-spec.md
design: docs/specs/2026-12-19-persona-settings-design.md
---

# Security Gate 1 — TASK-087 persona settings

## Contents
- [1. Verdict](#1-verdict)
- [2. Domain results](#2-domain-results)
- [3. Conditions G1T087-01..08](#3-conditions)
- [4. Checked, no finding](#4-checked-no-finding)
- [5. Residuals (accepted, record only)](#5-residuals)
- [6. Missing context and audited files](#6-missing-context-and-audited-files)

## 1. Verdict
**CONDITIONAL_APPROVE.** Build may start once G1T087-01..08 are copied into spec §6 and built test-first. One finding is High (01): the A1 block list needs enforcement on every path that adds tools during a run. Two are Medium (02, 03). The rest are Low or Info.

What the design gets right:
- AuthZ: `is_owner` (`core/approvals/service.py`) accepts only `actor.kind == "discord"`. `actor_from_interaction` is the only place an Actor is built. `DiscordRoleApproverPolicy.is_founder` does a fresh `fetch_member` and fails closed. The check sits inside the service, so every caller goes through it. No ToolSpec is added, and the `updated_by` CHECK refuses `agent:*`.
- Grants narrow by construction. Every module tool (builtin, MCP `ToolSpec(tp.registered, ..., override_only=True)`, code, artifacts, reminder, `tool_use`) is `override_only`, so `Registry.for_agent` never offers it from `persona.tools`. `screen_capture` is a builtin tool, so it is already outside `listed()`; `NEVER_GRANT` is a second layer. Builtin access stays tied to department (`ToolsService.allowed` "code_of(persona.dept)"), and the switches still apply.
- Names: `_NAME_OK` has no `|`, `{`, `<`, `@`, backtick, colon or newline, and is checked with `fullmatch` after strip. A name cannot forge a roster column (`build_system` "`{p.id} | {p.name} | {p.dept} | {p.role}`"), cannot inject into the `_build` `{name}` template, and cannot mention anyone in a nickname.
- Models: every allowed model is in `prices.TOKEN`, so the spend report can always price it.

## 2. Domain results
| Domain | Result |
| :--- | :--- |
| AuthN/AuthZ | PASS. Condition 07 covers the bundled actor fix |
| Tool grant/deny | FAIL until 01, 02, 03 and 04 are met |
| Prompt/markdown injection (names) | PASS. Charset blocks it. Condition 03 covers DB tamper |
| Alias/voice collision | PASS with condition 05 (common words) |
| Cost | PASS. Accepted risks are in §5 |
| Log/audit privacy | PASS. Logs carry ids and fixed tokens only. Audit values are masked. Condition 06 covers truncation |
| Migration | PASS with condition 06. No FK, index, trigger or view references `personas_runtime`. The runner uses `BEGIN IMMEDIATE`, then `foreign_key_check`, with a pre-migrate backup |
| Secrets, native memory, supply chain, containers | N/A. There is no new secret, native code, dependency or image |

## 3. Conditions

**G1T087-01 High — the block list must hold on every offer path and at call time.** Today the tool offer grows in five places, not one:
- `for_agent`;
- the module `initial()` appends in `Engine.run`;
- `rctx` (message-matched MCP tools), added after `stable_tools`;
- `tool_use` (`ToolsService._use` "`ctx.offered.append(sp)`");
- `mcp_use` (`gateway` "`ctx.offered.extend(new)`").

`tctx.offered` is an alias of `allowed` (G040-05). A filter only at `for_agent` or only at the first offer therefore leaves four bypasses. A filter that rebinds `allowed` breaks the alias.

Required:
- (a) `Registry._invoke` refuses `call.name in ctx.agent.deny` before schema validation or any handler, with error `tool_denied` and log `agent.tool_denied id tool`. `engine` "`self.ctx.tools.invoke(tctx, call, allowed)`" is the only dispatch, so this check is the primary control.
- (b) Filter `allowed` in place (`allowed[:] = ...`) after `rctx` is added. Also filter the `catalog` passed to `build_system`, so a blocked tool is never described in the prompt.
- (c) `_use` and `mcp_use` refuse blocked names as `not_allowed`.
- (d) Tests drive the real `Engine.run` (global rule 29). They cover each path, plus a direct call of a blocked name that is already in `allowed`.

**G1T087-02 Medium — `-x` on a listed tool must also block it centrally.** In A1, `-x` for a listed tool only edits `ov_tools`. Under `tools_override`, `for_agent` matches the override entries, not `persona.tools`. `brainstorm._tools_for` always adds `brainstorm_pass` and `brainstorm_end`, so `-brainstorm_end` reports success but the tool is still offered. Required: every accepted `-x` (listed or not) is added to `ov_deny`. A listed tool is also removed from `ov_tools`. `+x` takes the name off the deny list, and it adds the name to `ov_tools` only if `x` is grantable. Test: `-brainstorm_end` on a brainstorm owner removes it from the brainstorm run.

**G1T087-03 Medium — `reload` must re-check each override and drop any that are not allowed now.** Spec §3.5 re-checks only the model, the effort, the tools syntax and name collisions. Required, applied to each row on its own:
- `ov_name` and each `ov_aliases` element: must be a `str`, pass `_NAME_OK`, pass the `discord|clyde` rule, and meet the length limits (name 1..80, alias 2..32).
- `ov_tools`: the stored list is a frozen render (global rule 28). Keep only names in the current `grantable()` or matched by the base `persona.tools`. A later narrowing of the file or a new `NEVER_GRANT` entry then wins.
- `ov_deny`: drop the names in `NEVER_DENY` and any element that is not a `str`.
- Any exception while handling one row drops that row's overrides and is logged `persona.override_dropped`. It must never propagate. `reload` runs at startup (`RuntimePersonaRegistry.load`), and `_nk(5)` raises `TypeError`.
- Tests plant tampered rows for each case.

**G1T087-04 Low — `grantable()` must be an allowlist.** "listed minus `approval_*` minus `NEVER_GRANT`" is a denylist (global rule 6). Any future tool that is not `override_only` would become grantable silently. Required: a constant `GRANTABLE`, intersected with the live registry. A test fails when a registered tool that is not `override_only` is in neither `GRANTABLE` nor an explicit `NOT_GRANTABLE` set.

**G1T087-05 Low — names that are common words (employee rule 1).** `reply_gate.tier1` matches ASCII names as substrings, and a name such as `ok` or `team` would make that persona answer most messages. Required: `name_invalid` when, after normalising and removing the voice "bare" honorific, the key or any of its tokens is in `COMMON_NAMES`, `VOCATIVES` or `PARTICLES`, or is a department slug or code. Also refuse an ASCII key shorter than 3 characters and a key that is empty after normalising. An old name is kept as an alias only if it passes the same rule.

**G1T087-06 Low — migration, rollback and audit size.**
- (a) Add `ov_deny` to the verbatim §5.2 block. The test compares the file with that text.
- (b) A manual rollback drops every block, so tools the owner removed come back. Spec and `operations.md`: export `SELECT id, ov_* FROM personas_runtime` before a rollback, and state that rollback restores file-level tool access.
- (c) The tools audit JSON `{"tools","deny"}` can exceed 4000 characters (128 × 64). Store the `+a -b` change plus the counts, or check before writing that the value fits. Never store JSON cut off at `[:4000]`.

**G1T087-07 Low — bundled actor fix (`growth_commands._run` "`call(s, actor.ref)`").** The current failure is fail-closed: `AttributeError` occurs inside the transaction before commit. Required:
- Pass the `Actor` only to `StaffService` calls. Lesson and overlay lambdas keep `str`; check each call site.
- `_run` catches unexpected exceptions, replies `growth_unavailable` and logs `exc_type`.
- Tests use the real handler and the real `StaffService` for `/hire`, `/fire`, `/move`, `/dept add` and `/persona`, and assert the audit actor `discord:<id>`. A fake service hid this bug.

**G1T087-08 Info — what the replies say.**
- `-approval_decide` on a department head: the review run gets no decide tool, and `_review` escalates `head_no_decision` to HQ (fail-safe). The reply and `/persona view` must say "cards go to HQ".
- `+image_generate` and model changes to a more expensive model: the reply says "paid" and gives the price tier.

## 4. Checked, no finding
- `task_edit`/`task_cancel`: granting them has no effect outside Praw. The handler checks `ctx.agent.id != intake_persona` (G1T076-02).
- `pull_user`: it needs a human trigger, and only approvers can send DMs.
- `brainstorm_end`: owner-only in its handler.
- The `_say` mask has a 2000-character cap. `/persona view` needs ephemeral follow-ups, as `setting_view` uses.
- Empty override rows left after a rollback do nothing in the old `reload` ("`elif r["dept"]`").
- The base CHECKs are unchanged, and the `audit_log` CHECK already allows scope `persona` with the actions `set` and `reset`.

## 5. Residuals
- All three Founder-role holders can change settings. This is by design (TASK-081).
- Spend: `image_generate` has no switch. Opus costs 2× Sonnet and 40× Haiku per input token. Budget caps were removed, and only the spend alert and the loop breaker remain.
- Runs already in progress keep the old block list until they end (Engine takes a frozen Persona).
- Delegation: a persona that is blocked from a tool can ask another persona, which still holds it, to use it.
- The nickname is not reverted on a database rollback.
- File prompt bodies still give the old name (OQ-1).

## 6. Missing context and audited files
Missing: `<PROJECT_ROOT>/CLAUDE.md` and `<PROJECT_ROOT>/.claude/rules/` are absent. Read: the brief with A1, the design, `core/agent_tools/registry.py`, `core/agents/engine.py` (`run`), `core/growth/personas.py`, `core/discord/growth_commands.py` (`_run`), `core/discord/commands.py` (`_start`, `_setting_gate`), `core/approvals/service.py` (`is_owner`, `_review`), `core/discord/approver.py` (`is_founder`), `core/tools_builtin/service.py` (`allowed`, `_use`), `core/mcp/gateway.py` (`ToolSpec(tp.registered`, `mcp_use`), `core/tasks/brainstorm.py` (`_tools_for`), `core/gate/reply_gate.py` (`tier1`), `core/voice/talk.py`, `core/provider/registry.py`, `core/budget/prices.py`, `core/migration/runner.py`, and migrations 0004 and 0008. Gate 1 is on the spec, so no md5 list is needed.
