---
title: "Security Gate 2 — TASK-090 red-team Low items and off-host backup (PR #36)"
date: 2026-12-23
status: conditional
verdict: CONDITIONAL_APPROVE
task: TASK-090 (PR #36, branch fix/redteam-low)
tree: eff7af8..b0bef10
inputs: docs/security/2026-12-21-redteam-b-system.md (RT-B-06..09), PR #36 body
---

# Security Gate 2 — TASK-090 red-team Low items and off-host backup

## Contents
1. Verdict
2. Red-team items verified
3. Findings G2T090-01..11
4. Conditions and VPS probes
5. Tests, probes, missing context, audited files

## 1. Verdict
**CONDITIONAL_APPROVE.** Merge is fine. Three gate fixes were made (G2T090-01, -03, -04) plus one small widening (G2T090-02). RT-B-06 stays Partial until G2T090-09 (the `/huddle start` bypass, Low) is fixed. Under global rule 25, d227b06 and b0bef10 change a masking control, and this note is their Gate 2 review. Before the off-host timer is relied on, run the §4 probes and keep `BACKUP_PASSPHRASE` offline. The remaining items are Low or Info and may stay open.

## 2. Red-team items verified
| Item | Status | Evidence |
| :--- | :--- | :--- |
| RT-B-06 | Partial (G2T090-09 open; G2T090-08 residual) | `Engine._run` runs `if req.trigger == "human_message" and await self._over_ceiling(req)` before `sink.start()`. Every human path uses `human_message`: `discord/client.py`, `discord/threads.py`, and `gate/reply_gate.py`, which also carries voice talk. The Founder bypass is `is_owner`, so it checks the owner id or `DiscordApproverPolicy.is_founder` (`fetch_member` on each call, fail closed), never a display name. Fail-open on an exception is accepted: it logs `spend.ceiling_check_failed`, and a broken settings or DB read already breaks the bot. Non-human triggers are unchanged. The setting is bounded to `(0, 10_000_000)`, and production `ctx.budget` is a `Guard` (`core/budget/ext.py`). `tests/test_spend_ceiling.py` drives the real `Engine.run` and `is_owner`; `over_ceiling` itself is tested separately on a real `Guard`. A CLI turn (`core/cli/script.py`) is refused at the ceiling unless `owner_discord_user_id` matches. |
| RT-B-07 | Fixed | One statement, `INSERT ... SELECT ... WHERE (SELECT COUNT(*) ... status IN ('active','sending')) < 20`, so SQLite runs the count and the insert atomically. The owner is `tctx.human_user_id`. There is only one `INSERT INTO reminders`. The only writes that set `status='active'` start from `sending` (lease recovery, recurrence) or from `active` (edit). No terminal status (`done`, `failed`, `missed`, `cancelled`) returns to active, so no status bypass exists. |
| RT-B-08 | Partial | The PoC shapes `O` Discord, `sk-proj-`, JWT, `AKIA` and URL basic auth are masked. Thai ID and email are left out on purpose (G2T090-06). The fixes are G2T090-01, -02 and -04. |
| RT-B-09 | Partial | `MemorySwapMax=0` is in `deploy/employee.service`. Still open: `IPAddressDeny`, the P0 re-probe of `ProtectKernelTunables`, `ProtectKernelLogs` and `ProcSubset`, and `OOMPolicy`. |

## 3. Findings
| ID | Sev | Where | Finding | Status / remediation |
| :--- | :--- | :--- | :--- | :--- |
| G2T090-01 | Medium | `masking.py` JWT rule (`\beyJ...`) | Quadratic. `"eyJ-"*50000` (200 KB) took 21.3 s of CPU on the event loop, through `engine.py` `mask_secrets(raw or "")` on every tool result (global rule 10). | **Fixed d227b06.** The left context is now `(?<![\w-])`, and the same input takes 0.03 s. |
| G2T090-02 | Low | `masking.py` URL rule | `redis://:pw@host` (empty user) was not masked. | **Fixed d227b06.** The user part is now `{0,100}`. |
| G2T090-03 | Low | `offsite.py` `_token` | With several files in `credentials/`, the alphabetically first one is used, so backups could go to another person's Drive. | **Fixed 9d026d2.** More than one file now refuses with `credentials_ambiguous`. Test and setup §8.5a updated. |
| G2T090-04 | Low | `masking.py` `sk-`, JWT and `AKIA` rules | Inside JSON-escaped text (`\nsk-proj-…`, `\teyJ…`, `\nAKIA…`) the key leaked, because `\b` does not hold after `n` or `t`. This is the usual shape of an MCP tool result. | **Fixed b0bef10.** Adds `(?<=\\[nrt])`. |
| G2T090-05 | Info | `masking.py` | Masking residuals. `-eyJ…` is no longer masked (the price of G2T090-01). `x_sk-…` is not masked. With an `@` in the password, the tail after it stays raw. A `/` in the password leaves it raw (an invalid URL anyway). | Accept. |
| G2T090-06 | Low | `masking.py` | Thai national ID and email are not masked. 13-digit timestamps would collide with ID numbers. | **Fixed bcd3285 (TASK-091), log lines only**, with a check-digit test; widened by G2T091-05. Tool results and Discord text keep them on purpose. |
| G2T090-07 | Low | `employee-backup-offsite.service` | The unit can read all of `/var/lib/employee` and the whole env file, with open IPv4/IPv6 egress. `employee-backup.service` has `PrivateNetwork=yes`. | **Fixed bcd3285 (TASK-091)** with exactly that. Residual: the env file and open egress, both needed by the job. |
| G2T090-08 | Low | `core/discord/commands.py` setting_set | Any approver can set `spend.daily_ceiling_cents` to 0. | **Fixed bcd3285 (TASK-091).** Set (any value) and reset are Founder-only (`_owner_only_ok`). |
| G2T090-09 | Low | `core/discord/commands.py` `huddle_start` | Any member can run `/huddle start`, which calls `orch.start_huddle(kind="human")` without passing the ceiling. This starts `brainstorm_turn` agent turns past the daily ceiling, braked only by `loop.spend_10min_cents` ($10 per 10 min). Turns already in flight also continue. Artifact builds, code tasks and `gap_build` start only from a refused human turn or behind `_founder`. | Open, owner backend. In `huddle_start` (or `start_huddle` when `kind == "human"`), refuse with `strings.SPEND_CEILING` when `ctx.budget.over_ceiling()` is true and `is_owner` is false. Add a test through the real command. |
| G2T090-10 | Info | `offsite.py` | (a) gpg spawns a `gpg-agent` that outlives the call; a lingering agent process was seen locally with gpg 2.5.24 (the cache itself was not observed). The agent may hold the passphrase until the unit cgroup is killed, so add `--no-symkey-cache`. (b) Drive folder and file ids from API responses skip `_ID` before they go into the query and the DELETE URL. (c) Entries added after upload carry `"id": ""`. (d) `KeyError` and `http.client.HTTPException` escape `run()`, giving exit 1 and a traceback (no secrets). (e) A failure is visible only in the journal; there is no `OnFailure=` alert. | Backlog. |
| G2T090-11 | Info | `artifacts/checks.py`, `agents/prompt_builder.py` | Both use `mask_secrets(x) != x` as a detector, so the new shapes widen what they refuse (for example a long `sk-…` slug). | Accept. Watch for false refusals. |

Checked with no finding:
- The passphrase goes only to gpg stdin. It is never in argv or the child env (`PATH`, `GNUPGHOME`, `LC_ALL`). The env file is parsed into a dict, never into `os.environ`.
- The temp dirs are `mkdtemp` 0700 under `PrivateTmp` with `UMask=0077`.
- Tokens are never logged, and the `_Mask` filter sits on the root handler.
- Pruning is limited to names with the `employee-` prefix and the app-private `appProperties` marker.
- `BACKUP_DRIVE_FOLDER_ID` is regex-checked before it goes into the query, and file names go into the JSON body only.
- `gpg` is in the `install.sh` `PKGS` list. It installs with `--no-install-recommends`, so whether `gpg-agent` is present is a VPS probe (§4).

## 4. Conditions and VPS probes
1. The owner stores `BACKUP_PASSPHRASE` (16+ characters) offline before relying on the copy.
2. VPS probes: `systemctl start employee-backup-offsite.service` exits 0 under the unit's `SystemCallFilter`. A file shows up in Drive. One `gpg -d` restore of the newest DB passes `sqlite3 ... "PRAGMA integrity_check"`. The Google token has Drive write scope. `dpkg -s gpg-agent` (loopback symmetric encryption may need the agent).
3. Deploy `deploy/` by hand (setup §8.2) and re-run `install.sh`.

## 5. Tests, probes, missing context, audited files
- `pytest` on the brief set at b0bef10: `206 passed in 26.77s` (202 before the fixes).
- Masking probes:
  - 25 shape cases.
  - Quadratic shapes at 10 K, 50 K and 200 KB.
  - 300 random 200 KB inputs: worst case 0.038 s after the fixes.
  - 2000 idempotence cases: 0 failures.
- Real gpg (2.5.24, local): the exact argv encrypted a file, and `gpg -d` decrypted it back.
- Missing context: no project `.claude/rules/` and no `CLAUDE.md` at the project root. Book: `00-INDEX.md` was read and grepped for backup, spend and masking. `data.md` (backup section and the "knowledge dir is NOT included" line) is now stale.

md5 (first 12 hex) at b0bef10:
```
05bbb8f97367 core/functions/logs/masking.py
df8b340c81ac core/reminders/service.py
08245e03b478 core/budget/guard.py
fee6baa2d625 core/budget/report.py
b3405e66dbd0 core/agents/engine.py
160e464dc756 core/agents/messages.py
505bcae7c9b6 core/settings/service.py
f18002bc81f5 core/growth/gaps.py
63b51e8c6ed8 core/db/offsite.py
1bb661070e22 deploy/employee-backup-offsite.service
dea49a53c4ab deploy/employee-backup-offsite.timer
b65e71ffb5b3 deploy/employee.service
b20a19e768ed deploy/install.sh
```

## G2T090-09 closure (2026-12-23)
- Fixed on branch `fix/g2t090-followup`: `/huddle start` checks the daily spend ceiling (`commands._over_ceiling`, Founder bypass via `is_owner`, fails open like `Engine._over_ceiling`) before any thread or agent turn. Test `tests/test_huddle.py::test_slash_start_refused_over_spend_ceiling_unless_founder`.

## G2T090-06/07/08 closure (2026-12-23)
- Fixed on branch `feat/ops-watch` (TASK-091) and reviewed in [Gate 2 TASK-091](2026-12-23-gate2-task091-ops-watch.md).
