---
title: "Security Gate 1 — TASK-081 Founder role as owner, and founder-only /restart"
date: 2026-12-03
status: conditional
verdict: CONDITIONAL_APPROVE
spec: docs/specs/2026-12-03-founder-owner-and-restart-spec.md
design: docs/specs/2026-12-03-founder-owner-and-restart-design.md
---

# Security Gate 1 — TASK-081 Founder owner and /restart

## Contents
- [1. Verdict](#1-verdict)
- [2. Domain results](#2-domain-results)
- [3. Decisions OQ1-OQ4](#3-decisions-oq1-oq4)
- [4. Conditions G1T081-01..07](#4-conditions)
- [5. Checked, no finding](#5-checked-no-finding)
- [6. Residuals](#6-residuals)
- [7. Missing context and audited files](#7-missing-context-and-audited-files)

## 1. Verdict
**CONDITIONAL_APPROVE.** Build may start once G1T081-01..07 are copied into spec §9 and built test-first. One finding is Medium (01, audit integrity). The rest are Low, ops, or test conditions. Nothing is High.

The design is sound in these ways:
- Trust comes only from the interaction user id. `actor_from_interaction` checks the guild, the channel allowlist and that the user is not a bot.
- Role membership comes from a fresh `fetch_member` on every check. Every error path returns False.
- The Founder role must have Administrator, so someone with only Manage Roles cannot create a spoof role that works.
- `/restart` is guarded by `cmd_gate`, a confirm option, an in-process flag that is tested and set with no await between, and an atomic SQLite `INSERT ... WHERE NOT EXISTS` cooldown that survives the restart.
- The SQL clause `?6 = 1` still has the final say on screen-capture approve, and `on_decision` re-checks the decider at capture time.

## 2. Domain results
| Domain | Result |
| :--- | :--- |
| AuthN/AuthZ | PASS with conditions 01, 03, 06 |
| TOCTOU (approvals) | PASS. The decide check is made before the UPDATE, and `on_decision` re-checks fresh after CLAIM. The remaining window is milliseconds and is a residual |
| Restart abuse/DoS | PASS with conditions 02, 03, 04 |
| Supervisor semantics | PASS. systemd `Restart=on-failure`, `RestartPreventExitStatus=2`: exit 75 restarts. launchd `KeepAlive` true restarts on any exit. `dev-discord.sh` runs `exec` inside a `run() ( ... )` subshell, so bash stays the launchd PID, but under `set -e` the exit status 75 still reaches launchd. Fix the spec §3.3 wording. The 300 s cooldown is at least `StartLimitIntervalSec=300`, so `/restart` alone adds at most 2 starts to any window |
| Audit integrity | FAIL until 01 is met (`discord:None` actor) |
| Log privacy | PASS. Only `discord:<id>` refs and fixed tokens are logged. The hostname in the admin line has precedent: the existing `online:` line at `client.py` `_common_ready` already posts `socket.gethostname()` |
| Secrets, injection, prompt, native memory, supply chain, containers | N/A. No new secret, input parser, prompt, native code, dependency or image |

## 3. Decisions OQ1-OQ4
- **OQ1 keep.** decide still requires the approver role (AI-Admin) in addition to owner. This is defence in depth and fails closed. P4 must confirm that both founders hold AI-Admin.
- **OQ2 yes.** `/restart` accepts the legacy `OWNER_DISCORD_USER_ID`, consistent with R1. Note that the id path has no live check: removing that person's trust means unsetting the env value.
- **OQ3 refuse (fail closed).** Without the DB row the cooldown cannot be enforced. Residual: if the DB is wedged, `/restart` cannot recover the bot, so use `launchctl kickstart` or `systemctl restart`.
- **OQ4 on (required).** It is necessary but not sufficient: it blocks creating a spoof role, not assigning the real one (see 06).

## 4. Conditions

### G1T081-01 [Medium] The capture audit actor is the real decider
`tools/screen/capture/tool.py` `on_decision` writes `app.db.execute(AUDIT, "call", "approval", code, f"discord:{owner}")`. With founders only (`owner` None), the actor becomes `discord:None`. The schema's `GLOB 'discord:*'` check accepts that value. Spec §3.2c changes only the `bad` chain.
- Remediation: the actor is `claimed["decided_by"]` (already checked to be `discord:*` and an owner). Remove the remaining `owner` local from `on_decision`.
- Test: T6 runs with `OWNER_DISCORD_USER_ID` unset. The `('tool','screen_capture','call',...)` row's actor equals the founder's `discord:<id>`. No audit row has `discord:None`.

### G1T081-02 [Low] Only Discord actors can arm the cooldown, and there is one constant
`svc.audit` writes `scope='tool', ref=<tool name>` rows with `actor='agent:*'`. The cooldown must not be armable by any agent or tool row.
- Remediation: the `NOT EXISTS` subquery adds `AND actor GLOB 'discord:*'`. The interval is built from `RESTART_COOLDOWN_S`, either bound as a parameter or asserted equal to the literal in a test. Never use two independent `300`s.
- Test: insert a `('tool','bot_restart','call',...,'agent:x')` row 10 s old. A founder `/restart` is accepted.

### G1T081-03 [Low] Once the row is written, shutdown always happens, and a closing app refuses
`_admin_line` catches only `discord.HTTPException`, so any other error raised in steps 6-9 would leave `restarting=True`, a cooldown row, and no shutdown. Step 4 does not check `_closing`. A `/restart` during a SIGTERM or refusal shutdown would change `exit_code`.
- Remediation: wrap steps 6-9 in `try/finally` so that step 10 always runs. Step 4 refuses with `in_progress` when `restarting` or `getattr(app, "_closing", False)`.
- Tests: `_admin_line` raising `RuntimeError` still leaves `shutdown` called exactly once and `exit_code == 75`. With `_closing=True`, the reply is `RESTART_IN_PROGRESS`, no audit row is written, and `exit_code` is unchanged.

### G1T081-04 [Low] Hard exit deadline after a self-initiated restart
After `systemctl stop`, systemd sends SIGKILL on timeout. After `/restart`, nothing does. If `shutdown()` or the `amain` finally block hangs (client close, `jobs.stop` gathers tasks, in-flight handlers), the process stays alive with every client closed. Neither supervisor would relaunch it, so the bot is offline indefinitely.
- Remediation: step 10 also arms a daemon `threading.Timer(RESTART_DEADLINE_S, os._exit, (RESTART_EXIT,))` (about 60 s). A thread is used so that a blocked loop cannot stop it. The exit function is injectable for tests. SQLite WAL is crash-safe.
- Test: with `shutdown` patched to never return and a fake exit function, the fake is called with 75 after the (shortened) deadline. With a normal shutdown, the process exits normally and the timer never fires.

### G1T081-05 [Low] Exit code survives the shutdown
- Test (T12): drive the real `amain` with a fake app run that sets `exit_code=75`. It returns 75. A `_persona_failed` arriving during the restart shutdown (`_closing` True) cannot turn 75 into 2. Exit 2 is in `RestartPreventExitStatus`, so systemd would leave the bot down.

### G1T081-06 [Low, ops] Who can assign the Founder role is checked live and documented
The administrator requirement stops creating or editing a fake Founder role. It does not stop anyone who can manage roles from assigning the real role. That includes third-party bots and integrations, depending on Discord's role hierarchy.
- Remediation: new live probe P6, run before enabling. List every role that has Manage Roles or Administrator, with its position relative to Founder and AI-Admin, and the members and bots that hold those roles. Pass if only founders hold them, or Founder sits above every such role that a non-founder holds.
- `operations.md` states three things: (a) anyone who can assign Founder is effectively an owner; (b) any founder can now request and approve a screen capture of the bot host (the dev Mac); (c) a duplicate or renamed Founder role disables owner rights (`owner.founder_role_unresolved`).

### G1T081-07 [Low] Tests drive the real code paths (global rule 29)
- T5 and T6 use the real `PgApprovalService.decide` and `CLAIM` SQL on a migrated SQLite database.
- T7-T10 go through the registered `/restart` handler (with `cmd_gate` and `_start`) and the real `RESTART_SQL` on a migrated database, so the CHECK constraints and the `at` format are exercised.
- No fake calls `is_owner` or the cooldown itself.
- Gate 2 greps `owner_discord_user_id|_is_owner` across `core tools`. The only reads left are inside `is_owner` and the `run` `owner_not_configured` check.

## 5. Checked, no finding
- Sibling owner checks: there are exactly three call sites (`service.py` `_is_owner`/decide, `tool.py` `run` and `on_decision`). Voice keeps its own resolver without the administrator check. That divergence is accepted: following someone in voice is not an owner privilege.
- `Actor("discord", id)` with two arguments is valid (`display_name` defaults to `""`).
- `is_founder` excludes bots and requires the role to be exactly one match, not managed, and not `@everyone`. A non-numeric `decided_by` fails closed in `int()`.
- `default_member_permissions` is UI only. Server admins can override it, and the handler check is authoritative.
- `audit_log` scope, action and actor CHECKs accept the restart row, so no migration is needed (R5).

## 6. Residuals
- A compromised founder, or anyone who can assign Founder, can restart once per 5 min (availability only) and capture the bot host's screen through the approval card.
- In-memory state (rate limiters, in-flight turns, a claimed capture) is lost on restart. Gate 2 confirms that no safety or stop flag is memory-only (global rule 11).
- DB down means no Discord restart (OQ3).

## 7. Missing context and audited files
Missing: `<PROJECT_ROOT>/CLAUDE.md` and `<PROJECT_ROOT>/.claude/rules/` (both absent). Audited: `core/discord/approver.py`, `core/approvals/service.py` (`_is_owner`, `decide`, `stop`), `tools/screen/capture/tool.py` (`run`, `on_decision`, `AUDIT`, `CLAIM`), `core/discord/commands.py` (`_say`, `_deny_log`, `_start`, `register_commands`), `core/discord/client.py` (`_admin_line`, `_persona_failed`, `shutdown`, `run`, `setup_discord`/`cmd_gate`), `core/__main__.py`, `core/jobs/runner.py` (`stop`, `_kill`), `core/migration/versions/0008_builtin_tools.sql`, `deploy/employee.service`, `scripts/dev-discord.sh`, `~/Library/LaunchAgents/local.employee.bot.plist`. No commands were run against launchctl, systemd or Discord.
