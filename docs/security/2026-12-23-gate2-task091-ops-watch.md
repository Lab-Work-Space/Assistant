---
title: "Security Gate 2 — TASK-091 ops watcher, weekly summary, Low hardening (feat/ops-watch)"
date: 2026-12-23
status: approved
verdict: APPROVED
task: TASK-091 (branch feat/ops-watch)
tree: master..2148c2f
inputs: docs/security/2026-12-23-gate2-task090-redteam-low.md (G2T090-06/07/08), docs/helper/setup.md 8.5b
---

# Security Gate 2 — TASK-091 ops watcher and Low hardening

## Contents
1. Verdict
2. Findings G2T091-01..12
3. Checked, no finding
4. Post-deploy probes
5. Tests, missing context, audited files

## 1. Verdict
**APPROVED.** No Critical, High or open Medium finding. Six findings were fixed in 2148c2f with tests. The open items are Low or Info and do not block the merge. Run the section 4 probes after the manual deploy: this gate did not touch the VPS.

## 2. Findings
| ID | Sev | Where | Finding | Status / remediation |
| :--- | :--- | :--- | :--- | :--- |
| G2T091-01 | Medium | `watch.py` `step` | Slow crash loop missed. The alert needed 3 restarts between two 5-min checks, and a restarting bot never reaches the 10 min needed for "hung". One crash every 2 to 10 min was silent for ever; one crash every 60 to 100 s posted again on every check. A single empty `systemctl show` also reset the count to 0, so the next check could post a false alert. | **Fixed 2148c2f.** 3 restarts within 12 checks (about an hour), one post, one recovery; an unknown bot state keeps the counts. |
| G2T091-02 | Medium | `watch.py` `step` | Failed build missed. After `venv_failed`, `autodeploy.py` marks the commit bad, and the next tick exits 0. The unit is `failed` for about one check, but the alert needs two. The commit was then skipped with no message. | **Fixed 2148c2f.** A new status with outcome `failed` posts once. The three reasons that repeat on every tick stay with the unit check, so there is no double post. |
| G2T091-03 | Low | `watch.py` `checks` | False "back to normal". Backup fails at 03:30, the 04:30 reboot clears the unit state, and yesterday's file is still under 26 h old. | **Fixed 2148c2f.** Only a successful run clears the alert. |
| G2T091-04 | Low | `watch.py` `checks` | Wrong cause shown. `tree_owner` (code tree not root-owned, a tamper sign) and `tree_dirty` write no status, and a manual deploy leaves `manual_required` in the file, so the post said "needs a manual deploy". | **Fixed 2148c2f.** The reason is used only when it is under 30 min old. |
| G2T091-05 | Low | `masking.py` `_THAI_ID` | Missed shapes: spaces (as printed on the card), Thai digits, first digit 0. | **Fixed 2148c2f.** Still linear: worst case 0.044 s on 200 KB. |
| G2T091-06 | Low | `gaps.py` `DESC_R` | The new rule records gaps for work done on real data. A Founder's `example` goes into the clean goal, and the worker can copy it into a test in the public repo. Added lines are scanned for secrets, not for names or amounts. The PR body shows gap ids instead of the goal, but its summary is worker text. | **Fixed 2148c2f** in the tool text: "made-up values, never real data". Residual: this is an instruction to a model, not a control. Stronger, owner backend: run `SP.mask_pii` over added lines for self rows. |
| G2T091-07 | Low | `wrapper.md`, `gaps.py` | More work qualifies without anyone asking. One Founder gap is enough for a clean group, so a routine Founder request can now start a self tool, which the CI classifier may auto-merge as tier auto. This is not a new path: taint, the 2-person rule for staff, 2 open and 3 per day starts, and the three owner switches are unchanged. Routine gaps also use the 10 per person per day cap, and `gap_list` reads only the 50 newest, so real gaps can be crowded out. | Accepted by the owner, 2026-12-23. Option not taken: keep hand-work gaps out of the Founder shortcut (needs a marker on the row). Watch "New gaps" in the weekly summary. |
| G2T091-08 | Low | `gaps.py` `R1` | Contradiction. The tool result still says "Tell the person you cannot do this yet", while the new rule says to answer as usual without mentioning the record. The persona may tell a person who got an answer that it cannot do it. | Fixed in `245d812`: `R1` covers both cases. Original advice: make `R1` neutral, for example "Recorded as GAP-{id}. Continue with your answer." (also in the spec). |
| G2T091-09 | Low | `report.py` `_beat` | Gateway loss is not seen. In py-cord `is_ready()` stays true after a disconnect (only `clear()` resets it), so a bot stuck in reconnect still writes the heartbeat. Only the intake client is checked. | Fixed in `245d812`: `_beat` also needs an open gateway socket (`ws.open`), not a heartbeat ack. |
| G2T091-10 | Info | `watch.py`, `autodeploy.py` | Still silent: red CI on master and an unreachable GitHub (`ci_failed`, `remote_failed` exit 0), an off-host timer that never runs, a second failure while the first is still red, a dead host, and a broken watcher. | Accept. An outside monitor covers the last two. |
| G2T091-11 | Info | `masking.py` | Residuals: `%40` emails, integer fields, dict keys. About 10 % of 13-digit strings pass the check digit by chance, and `pkg@1.2.3` becomes `<email>`. | Accept. |
| G2T091-12 | Info | `employee-watch.service` | The unit can read `/var/log/employee` and `/run/employee/voice`, which it does not need. It has the bot's uid but runs fixed root-owned code. | Optional: `InaccessiblePaths=-/var/log/employee -/run/employee/voice`. |

## 3. Checked, no finding
- **Token.** Only the two env keys are kept. The token goes in the header, redirects are refused, the channel id is regex-checked, and a send error prints type and code only.
- **Discord text.** Fixed strings, the hostname, counts, and reasons that match `[a-z_]{1,40}`; mentions are off.
- **State file.** 0700 `StateDirectory`, atomic replace. The bot unit has `ProtectSystem=strict` without this path, so the bot cannot write it. A same-uid bot can fake file ages, but it already holds the token.
- **Code path.** `deploy/` is held by auto-deploy, so a merged PR cannot change `watch.py` on the VPS without a manual deploy.
- **Spend ceiling.** `setting_set` and `setting_reset` are the only command routes. The other `settings.set` callers (`personas.py`) write `approval.head.*` only, and SQL writes exist only in `SettingsService`. The key must match `KEYS` exactly, so spelling variants do not bypass the check.
- **Masking scope.** `mask_obj` keeps `mask_secrets` as default, so `gateway.py`, tool results and Discord text are unchanged. Library records reach `Log._render` through `MaskingHandler`. Paths outside it print codes or types, except `worker_entry.py` (`mask_secrets`) and the off-host job (file names).
- **Weekly summary.** Bound parameters only. Counts, PR numbers, codes and defused slugs; no gap text or user ids. The claim uses the primary key, content and send errors are caught, and delivery is capped at 60 s, so the daily report and alerts still run.
- **Units and installer.** The off-host unit sees only `backups` and the Google credentials folder, and `offsite.py` reads nothing else under `/var/lib/employee`. `install.sh` installs, verifies and enables the watcher.

## 4. Post-deploy probes
1. `stat -c %y /run/employee/heartbeat` twice, 70 s apart: the time moves.
2. The `--test` command in setup 8.5b posts to the admin channel.
3. `systemctl start employee-backup-offsite.service` exits 0 under the new mounts.
4. `systemctl list-timers employee-watch.timer` shows a next run.

### Results (VPS, release `245d812`, 2026-12-23, +07)
| Probe | Result |
| :--- | :--- |
| 1 heartbeat | PASS: 21:09:49 -> 21:10:49 over a 75 s wait |
| 2 test message | PASS: exit 0 (`post` raises on any HTTP error); not read back from Discord |
| 3 off-host backup | PASS at 21:50 (exit 0, 2 files uploaded, 17.6 MB peak). Runs at 21:31 and 21:48 failed with `token_refresh_failed`: the Google sign-in of 2026-12-04 had expired (`invalid_grant`); a run at 21:49 failed with `no_credentials` while the new file was being moved |
| 4 timer | PASS: runs at 21:09:24 and 21:14:28, both `Result=success`; all five units `bad: false`, no alert on the healthy host |
| Real alert | PASS: the failed off-host unit was posted at 21:40 (second bad tick) and the recovery at 21:50 |
| Restore drill (B6) | PASS: both files downloaded from Drive and decrypted on the VPS; sha256 equal to the local source; DB `integrity_check` ok, 0 foreign key errors, 33 tables; knowledge archive 45 members; no plaintext header on Drive |

Residual closed 2026-12-23: the Google OAuth app was in Testing mode (7-day sign-in limit). It is now published (In production) and the AI account signed in again at 23:38; the new token carries no `refresh_token_expires_in`. The drill used the passphrase stored on the VPS, not the owner's saved copy.

## 5. Tests, missing context, audited files
- Brief test set: `373 passed in 30.99s` before the fixes, `374 passed in 29.30s` after. The new tests failed first (5 failed).
- Missing context: no `CLAUDE.md` and no `.claude/rules/` in the project.

md5 (first 12 hex) at 2148c2f:
```
ed14646e4f28 deploy/watch.py
37beed448ea8 deploy/employee-watch.service
57074d529595 deploy/employee-watch.timer
e4cdcebc19b4 deploy/employee-backup-offsite.service
c3554d390678 deploy/install.sh
25dd90e24ff3 core/functions/logs/masking.py
ba39e32f4347 core/functions/logs/logsystem.py
5acaca0cf9e9 core/discord/commands.py
9ae80241a71d core/budget/report.py
ad1af18ad066 core/growth/gaps.py
ef6c5e7f4b06 prompts/_system/wrapper.md
```

## Closure after the audit (2026-12-23)
- G2T091-08 fixed: `R1` now covers both cases (could not do it / did it by hand).
- G2T091-09 fixed: `_beat` also needs an open gateway socket.
- G2T091-07 accepted by the owner on 2026-12-23.
- PR #38 was merged before this audit ended; these fixes ship in a follow-up PR. Do not deploy 43d4082 on its own.
