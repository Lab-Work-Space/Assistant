---
title: "Security Gate 2 — TASK-093 smooth running: drain, retry, meeting check, token expiry, outside ping (fix/smooth-deploy-retry)"
date: 2026-12-24
status: approved
verdict: APPROVED (after re-check)
task: TASK-093 (branch fix/smooth-deploy-retry)
tree: origin/master...63af0c3; re-check of the fixes in 257896f
inputs: commit message and diff, docs/helper/setup.md 8.2 and 8.5b
---

# Security Gate 2 — TASK-093 smooth running

## Contents
1. Verdict and condition
2. Questions settled
3. Findings G2T093-01..08
4. What was run
5. Not checked, missing context, audited files

## 1. Verdict and condition
**APPROVED after re-check (257896f).** The one condition, G2T093-01 (Medium), is fixed. No Critical, High or Medium finding is open.

- Fixed: G2T093-01, -02, -04, -07, and -03 with a small remainder (see the table).
- Accepted by main, pending the owner's merge: G2T093-05 and -06.
- G2T093-08 (Low), a side effect of the -02 fix: found in the re-check, fixed by main afterwards (not re-reviewed).
- First verdict, at 63af0c3: APPROVED WITH CONDITIONS (fix -01 before merge). Section 2 and the finding texts describe that commit.

## 2. Questions settled

### Q1. Can a shutdown hang? No.
- `drain` waits at most 40 s (`wait_for`), and `shutdown` catches its errors. Held meeting turns are not counted in `_active`, so they do not extend the wait.
- Two shutdowns at once (SIGTERM during `/restart`) both return: probed.
- After the drain, `/restart` has 20 s left before its hard exit (60 s before this change) and systemd has 50 s. A slow close now reaches the hard exit sooner; that path kills the worker process groups first.
- `systemctl stop` in the deployer has a 300 s limit, above the 90 s stop limit.

### Q2. Can a deploy be blocked for ever? Not by the meeting alone, but it can be held for a long time without notice.
See G2T093-02.

### Q3. Can the retry run a tool twice or bypass a control? No.
- **Tools:** calls run only after a round returns. Calls from a failed round are dropped (project test). The adapters' `stream` uses no provider-side tools.
- **Taint:** set on `tctx` when a tool runs; the retry does not touch it.
- **Loop guard:** `blocked` and `after_turn` still run once per run.
- **Spend ceiling:** checked once per run, as before. A retry adds at most one attempt per round, inside the same `agent_run_timeout_s`.
- **Budget record:** every attempt is recorded. `usage_events.ref` has no unique constraint, so a repeated ref is not lost. See G2T093-05 for over-counting.
- **CONTINUE message:** fixed text in a local copy of the message list. It is not kept for later rounds, and it is not part of `human_text`, `urls` or `mention_ids`. The assistant text before it is the model's own output.

### Q4. Can a token or the ping URL leak? No path found.
- `token_lines` sends the token as an unredirected header to a fixed host, never follows a redirect, and drops exceptions without logging them. The posted text holds names and days only, and passes `mask_secrets` unchanged.
- `ping` prints only the exception type and HTTP code. Five malformed URLs containing a marker printed no part of it. Redirects are refused; only `https://` is accepted.

### Q5. Can the watcher now fail where it worked before? Yes, in a minor way.
See G2T093-04.

## 3. Findings
| ID | Sev | Where (at 63af0c3) | Finding | Smallest fix | Status |
| :--- | :--- | :--- | :--- | :--- | :--- |
| G2T093-01 | Medium | `core/code/selfpr.py:157` `expiry_days`, used by `core/budget/report.py:95` | Only `YYYY-MM-DD HH:MM:SS UTC` is parsed. go-github also handles a numeric offset because some tokens return it. Probe: a token expiring in 3 days with `+0000` or `+0700` gave no line and no log. The token then expires with no warning, which is the case this feature is for. The parser is older code, but this change relies on it for all three tokens. | In `expiry_days`, try `"%Y-%m-%d %H:%M:%S %z"` when the `UTC` format fails. Add both offsets to `test_token_expiry_parse`. Owner: backend. | **Fixed.** `UTC` and numeric offsets both parse (probed with `+0700` and `-0800`). A header that cannot be parsed logs a fixed warning without its value; a missing header stays silent. |
| G2T093-02 | Low | `deploy/autodeploy.py:353` meeting subquery | The spend check is not tied to the meeting: any `usage_events` row counts. A paused meeting (up to 1 h), or a row left open after a failed `abort` (the sweep runs once per process), holds deploys while anyone uses the bot. Meetings also have no turn cap. Probe: an open row from 1 December plus unrelated spend counted as busy; when that result was held for 24 h, the log had one `deferred` and one `busy_long`. Neither reaches Discord. Ten quiet minutes or a manual deploy clears it. | In `busy`, when jobs and code are 0 and `busy_since` is over 2 h old, go ahead: the drain protects the current turn and the meeting can be continued. Owner: backend. | **Fixed.** With no job or code task, a meeting blocks for 2 h at most. A running job, a code task or an unreadable database still blocks (probed at 5 h). Side effect: G2T093-08. |
| G2T093-03 | Low | `core/agents/engine.py:107` | Only `brainstorm_turn` is held. If the last turn ends the meeting during the drain, `_active` reaches 0, the drain returns and the clients start to close; the summary run starts after that (order confirmed by probe). `summarise` catches the failure and marks the row `closed`, so the meeting can end with no summary and no "restart" notice. Reachable through `/restart`, which does not check for meetings. | Hold `brainstorm_summary` as well: `req.trigger in ("brainstorm_turn", "brainstorm_summary")`. The row stays `summarising` and the startup sweep closes it as `restart`. Owner: backend. | **Fixed, small remainder.** A summary run is now held. `summarise` reads the thread history before that run; if the client is already closed, the read fails and the row is still marked `closed` with no summary. Accept: a short window (not measured), `/restart` or a deploy past the 2 h limit only. |
| G2T093-04 | Low | `deploy/watch.py:198` | `read_env()` and the ping now run before the checks, outside any handler. If the env file is unreadable, the watcher exits before the checks; before, it still ran them and saved its state (it could not post in either case). A monitor that answers very slowly can also use up the unit's 2 min limit, because the 10 s timeout applies to each socket operation. | Run `rc = main(...)` first, then the ping, then `sys.exit(rc)`. The outside monitor then also notices a watcher that crashes. Owner: backend. | **Fixed.** The checks run and the state is saved before the env file is read for the ping (probed with no env file). |
| G2T093-05 | Low | `core/agents/engine.py:346` `if not got_usage` | An attempt refused with 429 or 5xx before any output is recorded as estimated spend, and the retry now doubles that. Probe: a 100,000-character request refused twice recorded 2 x 51,534 input tokens. During a provider outage this can reach the daily ceiling, and non-Founders are then refused until the next day. | Skip the estimate when the error is `rate_limited` and no event arrived. This changes spec rule 10.2.5, so the owner decides. Owner: backend. | **Accepted by main, pending the owner's merge.** About 25k estimated input tokens per failed try, far below the $30 ceiling; the spec rule stays. |
| G2T093-06 | Info | `core/jobs/runner.py:113` `_claim_loop` | Jobs are still claimed during the drain. A reply that queues a job in that window can have it started and then killed, and it ends as failed or `interrupted`. The window was close to zero before and is now up to 40 s. | Skip the claim while the engine is draining; queued jobs survive a restart. Owner: backend. | **Accepted by main, pending the owner's merge.** Main's reason: only `/restart` can hit it, and the old shutdown killed those jobs too. Correction: an auto-deploy can hit it as well, when a reply in progress queues a job during the drain; the severity stays Info. |
| G2T093-07 | Info | `core/budget/report.py:152`, `.env.example` | With `spend.report_channel = none`, `tick` returns early and the token warnings are off too. `WATCH_PING_URL` is not in `.env.example`, and it is not in the bot's exact-match masking set although the bot loads the same env file. No code path prints it. | One line in setup.md and one in `.env.example`. Owner: backend. | **Fixed** in setup.md and `.env.example`. The masking part needs no change: no code path prints the URL. |
| G2T093-08 | Low | `deploy/autodeploy.py:367` `busy` (at 257896f) | `busy_since` is cleared only by an idle check or a successful deploy. After a deferral followed by a manual deploy, or after a rollback, the old time stays. The next deploy that finds only a meeting then skips the 2 h wait and stops the bot at once. Probe: one deferral, a manual deploy, a new meeting 3 days later: `busy()` returned False. Effect: the meeting is closed as `restart` and can be continued. | In `_tick`, at `if t == head`, set `busy_since` and `busy_long_logged` to None before the return; do the same in `rollback`. Owner: backend. | **Open**, does not block.  **Fixed by main after the re-check:** cleared when the target is already live and when a deploy starts (covers rollback); test `test_an_old_wait_does_not_count_against_a_new_meeting`. |

## 4. What was run
- `tests/test_agent_engine.py`, `tests/test_autodeploy.py`, `tests/deploy/test_watch.py`, `tests/test_spend_report.py`: `163 passed in 3.47s`.
- Probes in a scratch folder, with fakes and no network: two drains at once with a held turn; a retry in every tool round; the cost of a refused request; summary order at shutdown; an old open meeting with unrelated spend on the real schema; expiry header formats and masking of the posted text; five malformed ping URLs; the watcher with no env file.
- Read: shutdown path (`core/__main__.py`, `client.py`, `commands.py`), brainstorm loop, job runner, code task recovery, both provider adapters' error mapping (Anthropic in full, Google by search).
- The numeric offset format was checked in the go-github source (`parseTokenExpiration`), not against a live token.

- **Re-check (257896f):** the four files above plus `tests/code/test_selfpr.py` and `tests/test_ignore_files.py`: `209 passed in 3.76s`. Probes: expiry formats, the 2 h limit with a meeting, a job, a code task and an unreadable database, a stale `busy_since`, and the watcher with no env file and a fake `systemctl`.

## 5. Not checked, missing context, audited files
- Not checked: the VPS, live GitHub or Discord, CI, the full test suite, a real SIGTERM of the bot process, and which header format the three real tokens return.
- Not relevant to this diff: dependencies, containers, native memory. None changed.
- Missing context: no `CLAUDE.md` and no `.claude/rules/` in the project.

md5 (first 12 hex) at 63af0c3:
```
1fc6a870c136 core/agents/engine.py
297b4c01062c core/agents/messages.py
6724ba823c31 core/budget/report.py
f42a3f5ffc11 core/discord/client.py
b58e1cdca9bc deploy/autodeploy.py
a47b11e99257 deploy/watch.py
84319f7218e1 docs/helper/setup.md
0b773d637e9b tests/deploy/test_watch.py
b220c7b3fa45 tests/test_agent_engine.py
97f0e8a4fc48 tests/test_autodeploy.py
a6a91cdac7d2 tests/test_spend_report.py
e677b3acd7c3 core/code/selfpr.py
edcee4431f44 core/tasks/brainstorm.py
3bbfaf131847 core/jobs/runner.py
```

md5 (first 12 hex) of the files changed by the fixes, at 257896f:
```
0552bcfc1b1e .env.example
154b87857773 core/agents/engine.py
0414225f9d2f core/code/selfpr.py
47e99fd16ab4 deploy/autodeploy.py
47d3b624f6d8 deploy/watch.py
df7ca6ba3df5 docs/helper/setup.md
246f636ff580 tests/code/test_selfpr.py
63969b8bbb69 tests/test_agent_engine.py
4261a9f0b97a tests/test_autodeploy.py
33148ec8330a tests/test_spend_report.py
```
