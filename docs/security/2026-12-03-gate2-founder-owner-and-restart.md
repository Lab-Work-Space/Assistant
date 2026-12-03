---
title: "Security Gate 2 — TASK-081 Founder role as owner, and founder-only /restart"
date: 2026-12-03
status: conditional
verdict: CONDITIONAL_APPROVE
spec: docs/specs/2026-12-03-founder-owner-and-restart-spec.md
gate1: docs/security/2026-12-03-gate1-founder-owner-and-restart.md
---

# Security Gate 2 — TASK-081 Founder owner and /restart

## Contents
- [1. Verdict](#1-verdict)
- [2. Domain results](#2-domain-results)
- [3. Gate 1 conditions G1T081-01..07](#3-gate-1-conditions)
- [4. Sibling grep (G1T081-07)](#4-sibling-grep)
- [5. Findings G2T081-01..03](#5-findings)
- [6. Tests and probes run](#6-tests-and-probes-run)
- [7. Residuals](#7-residuals)
- [8. Missing context and audited files](#8-missing-context-and-audited-files)

## 1. Verdict
**CONDITIONAL_APPROVE.** The code meets G1T081-01..05 and 07. G1T081-06 (ops) is still open: live probe P6 and the operations.md text have not been done. Probe P4 is also still pending. These must be closed before the Founder role is relied on in production. Three new findings are all Low. They are not blocking, but fixing them is recommended. This audit was read-only on product code, and no code was changed.

## 2. Domain results
| Domain | Result |
| :--- | :--- |
| AuthN/AuthZ | PASS. `is_owner` takes the id path or a fresh `is_founder`. `founder_role_id` requires exactly one unmanaged, non-@everyone role with Administrator. Every error path returns False |
| Approvals TOCTOU | PASS. `decide` passes `int(own)` to the unchanged `?6 = 1` clause. `on_decision` re-checks `claimed["decided_by"]` at capture time |
| Restart abuse | PASS. The order is: `_start`, confirm, owner check, then the `restarting or _closing` flag. The atomic `RESTART_SQL` checks `actor GLOB 'discord:*'`, and the interval comes from `RESTART_COOLDOWN_S`. Shutdown sits in `finally`, followed by the daemon hard-exit timer |
| Exit-code integrity | PASS with G2T081-01 |
| Stop-flag durability (rule 11) | Low finding G2T081-02 |
| Log privacy | PASS. Logs carry only `discord:<id>` refs, fixed reason codes and the hostname, which has precedent |
| Secrets, injection, prompt, native memory, supply chain, containers | N/A. There is no new secret, parser, prompt, native code or dependency |

## 3. Gate 1 conditions
- **01 MET.** `on_decision` writes the decider as the audit actor: `app.db.execute(AUDIT, "call", "approval", code, dby)`. The test `test_founder_decides_nonfounder_refused` runs with the id unset, checks that the actor is `discord:<founder>`, and checks that no `discord:None` row exists.
- **02 MET.** `RESTART_SQL` contains `AND actor GLOB 'discord:*'` and `f"...'-{int(RESTART_COOLDOWN_S)} seconds'"`. `test_cooldown_and_agent_row_does_not_arm` covers this.
- **03 MET.** The `try/finally` around `exit_code`, `_say`, the log line and `_admin_line` always reaches `shutdown`. Step 4 checks `_closing`. Covered by `test_admin_line_failure_still_shuts_down` and `test_in_progress_closing_and_db_failure`.
- **04 MET.** The finally block arms `threading.Timer(RESTART_DEADLINE_S, _hard_exit, (RESTART_EXIT,))` as a daemon thread, with `_hard_exit` injectable. Covered by `test_hung_shutdown_hard_exits`. See G2T081-03 for orphaned workers.
- **05 MET.** In `DiscordApp._fail`, a refusal while `restarting` is true keeps exit code 75. `test_amain_returns_75_and_refusal_cannot_override` drives the real `amain`. See G2T081-01 for the flag it keys on.
- **06 OPEN (ops).** The Book `operations.md` has no TASK-081 text. `docs/helper/setup.md` states (a), that whoever can assign Founder is effectively an owner. It does not state (b), that any founder can request and approve a capture of the bot host, or (c), that a duplicate Founder role turns owner rights off (`owner.founder_role_unresolved`). Probe P6 has not been run.
- **07 MET.** T5 and T6 use the real `decide` and `CLAIM` SQL on a migrated DB (`tests/tools_builtin/test_tool_screen_capture.py`, TASK-081 block). T7-T10 go through the registered `/restart` handler and the real `RESTART_SQL` (`tests/test_founder_owner.py`, fixture `w`). The fake policies supply `is_founder` but never call `is_owner` or the cooldown themselves.

## 4. Sibling grep
`grep -rn -e owner_discord_user_id -e _is_owner -e "is_owner(" -e OWNER_DISCORD core tools scripts deploy` (non-test files):
- Reads of the id: only `core/approvals/service.py` `is_owner` (`owner = getattr(cfg, "owner_discord_user_id", None)`), `tools/screen/capture/tool.py` `run` (`owner_not_configured` check), and the `core/config.py` declaration.
- Strings built from the id: none remain. The old `f"discord:{owner}"` is gone from both `on_decision` sites. `grep '{owner'` finds only unrelated brainstorm and code-task owners.
- `is_owner` callers: `decide`, `run`, `on_decision`, `/restart`. The catalog tests set the id only as fixture data.

## 5. Findings

### G2T081-01 [Low] `_fail` guard keys on the uncommitted flag and drops the refusal log
`DiscordApp._fail`: `if self.restarting: return`. `restarting` is already True while `RESTART_SQL` is awaiting. Suppose an intake refusal arrives in that window, and the insert then fails or hits the cooldown. In that case `startup.refused` is never logged, and `_persona_failed` still calls `shutdown()`. The exit code stays 0, and systemd's `Restart=on-failure` does not relaunch on 0, so the bot stays down on the VPS. The window is small, but the cause is a real logic error.
- Fix (`core/discord/client.py`):
```python
def _fail(self, code: str) -> None:
    self.log.write_log("discord", "startup.refused", "ERROR", code=code)
    if self.exit_code == RESTART_EXIT:  # restart committed: keep 75 (2 = RestartPreventExitStatus)
        return
    self.exit_code, self.refusal = 2, code
```
- Test: with `restarting=True` and `exit_code=0`, `_fail("x")` sets exit code 2 and logs `startup.refused`. The existing amain test still passes, because it sets `exit_code=RESTART_EXIT`.
- Owner: backend.

### G2T081-02 [Low] `/restart` clears an active loop-breaker pause
`core/budget/loop.py` `LoopGuard` keeps `global_rule`, `_scopes` and `_doomed` in memory only ("shortcut: in-memory state lost on restart"). A `/restart` during a global pause therefore does the same as `/loop resume`, which clears `global_rule` and `_doomed`. Queued doomed jobs then start. The difference is that `/loop resume` requires the approver role, while `/restart` requires only owner rights, and the id path or a founder without AI-Admin would pass it. This violates global rule 11, which says stop flags must not be memory-only.
- Fix (`core/discord/commands.py` `restart`, after the owner check):
```python
if getattr(getattr(app.ctx, "loopguard", None), "global_rule", None):
    _deny_log(app, "restart", actor, "loop_paused")
    return await _say(interaction, RESTART_LOOP_PAUSED)
```
  Use `RESTART_LOOP_PAUSED = "Loop breaker is paused; use /loop resume first. / ระบบหยุดลูปอยู่ โปรดใช้ /loop resume ก่อน"`, and add `loop_paused` to the spec §5 reason list.
- Test: through the registered handler, `loopguard.global_rule = "spend"` produces `RESTART_LOOP_PAUSED`, writes no audit row and leaves the exit code unchanged. Persisting the pause is the larger alternative.
- Owner: backend.

### G2T081-03 [Low] The hard exit can orphan worker process groups
Workers run with `start_new_session=True` (`core/jobs/runner.py` `_spawn`), and `jobs.stop` kills them one after another with `_kill` (up to 5 s each). If the deadline fires while `shutdown()` hangs, `jobs.stop` never runs. If it fires partway through `jobs.stop`, it runs only partly. `os._exit(75)` then leaves the remaining worker groups running with no supervisor. At boot, `orphan_running` only marks their DB rows; it does not kill them. Each worker is bounded only by its CPU rlimit, not by wall time.
- Fix (`restart`, in the `finally` block): give the timer a callback that SIGKILLs every tracked process group before it exits.
```python
procs = getattr(getattr(app.ctx, "jobs", None), "_procs", {})
def _deadline(code):
    for p in list(procs.values()):
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except OSError:
            pass
    _hard_exit(code)
t = threading.Timer(RESTART_DEADLINE_S, _deadline, (RESTART_EXIT,))
```
- Test: with a fake `_procs` holding one pid and a patched `os.killpg` and `_hard_exit`, killpg is called before the exit.
- Owner: backend.

## 6. Tests and probes run
- `pytest tests/test_founder_owner.py tests/tools_builtin/test_tool_screen_capture.py tests/test_spend_report.py tests/test_discord_budget.py core/migration/tests/test_migration.py tests/tools_builtin/test_tool_security_chat.py`: 118 passed in 18.03 s.
- I confirmed that py-cord is version 2.8.1.
- No live Discord, launchctl or systemd command was run.

## 7. Residuals
- Live probes P1-P6 are pending. P4 confirms that both founders hold AI-Admin, and P6 checks which roles can assign Founder.
- Other in-memory state is lost on restart: rate limiters, in-flight turns and a claimed capture. The claimed capture comes back as expired or refused.
- `founder_role_id` logs a WARNING on every `run` call while the role is unresolved. This is noise only.

## 8. Missing context and audited files
Missing: `<PROJECT_ROOT>/CLAUDE.md` and `<PROJECT_ROOT>/.claude/rules/`.

md5 of each audited file, taken when the review ended:
```
6e2e013c5c766b9fe81dc2a368617737 core/__main__.py
27b4f3cda1c603493fca22f7a2d8189c core/approvals/service.py
77efe5d668d536226a71d02f3cde6bb3 core/discord/approver.py
7f7751b0a444e7a3e9e58707adb99db1 core/discord/client.py
96b4c0cdcf8b4a051774497bf4fb9f15 core/discord/commands.py
0a44ca71e22a759f529701c3ece1c2aa tools/screen/capture/tool.py
a31acaa560a647b4a52b76da001cd83a core/interfaces.py
7021ecb200582302e2c6c6e30a873c21 tests/test_founder_owner.py
485dae7fab39a5187ee771a68f2a745e tests/tools_builtin/test_tool_screen_capture.py
```

## Post-audit fixes (main thread, 2026-12-03)
- G2T081-01 fixed: `_fail` always logs `startup.refused`; it keeps the exit code only when `exit_code == RESTART_EXIT`. Test `test_g2t081_01_fail_logs_always_and_keeps_committed_75`.
- G2T081-02 fixed: `/restart` refuses with `loop_paused` (RESTART_PAUSED) while `loopguard.global_rule` is set. Test `test_g2t081_02_restart_refused_while_loop_paused`.
- G2T081-03 fixed: the deadline timer calls `_deadline(app)`, which SIGKILLs every worker process group in `jobs._procs` before `os._exit(75)`. Test `test_g2t081_03_deadline_kills_worker_groups_then_exits`.
- G1T081-06 text: docs/helper/setup.md owner note now states who can assign the role, that any founder can capture the bot host, the duplicate-role effect, and the loop-pause refusal. Book operations.md and live probe P6 follow.
- tests/acceptance_b1/test_threads_pull_budget.py updated for the approver-only `/budget view` (G1T082-02).

## Live probes (main thread, 2026-12-03, bot under launchd)
- P1 PASS: founder `/restart confirm:restart` → ephemeral RESTART_OK, `bot.restart` log, launchd `last exit code = 75: EX_TEMPFAIL`, relaunched in ~10 s.
- P2 PASS: second `/restart` within 5 min → RESTART_COOLDOWN, `command.denied reason=cooldown`.
- P3 not run (no non-founder test account). P4 not run (screen_capture approval needs the owner's click). P5 VPS later.
- P6 PASS (G1T081-06): only the role "Founder" holds Administrator or Manage Roles; holders are three human members.
- Full suite after all fixes: 4220 passed, 26 skipped, pytest exit 0 (a test-only timer leak from the G2T081-03 change was fixed by binding the exit function when the timer is armed).
