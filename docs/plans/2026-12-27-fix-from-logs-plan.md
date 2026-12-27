---
title: "TASK-099 plan: fixes from the logs"
status: Draft
date: 2026-12-27
task: TASK-099
design: docs/specs/2026-12-27-fix-from-logs-design.md
spec: docs/specs/2026-12-27-fix-from-logs-spec.md (written by T99-01)
branch: design/fix-from-logs (spec and PR 1), feat/task099-fix-auto (PR 2)
---

# TASK-099 Plan

## Contents
- 1 Goal, order and release
- 2 Global constraints
- 3 Rules
- 4 Stages and gates
- 5 Waves, parallel lanes, shared files
- 6 WBS (6.1 spec and Gate 1; 6.2 PR 1; 6.3 PR 2; 6.4 retro)
- 7 Coverage map (goals, anti-goals, D-1 to D-8, non-goals)
- 8 Automatic-start matrix
- 9 Limits and their tests
- 10 Questions the spec must answer
- 11 Owner prerequisites and open questions
- 12 Live test script
- 13 Risks

## 1 Goal, order and release
Goal: a fault seen in the logs is triaged within minutes, fixed with a test, reviewed, and (PR 2) merged and deployed with no human step.

| PR | Content | Who merges | How it reaches the server |
| :--- | :--- | :--- | :--- |
| 1 | Intake, triage, fix, reviews, limits, after-merge watch, revert PR, Discord. Switch `fixes.enabled` | a Founder | auto-deploy, unless T99-04 runs (migration = held, manual install on the owner's go-ahead) |
| 2 | `fix-auto` tier: classifier, CODEOWNERS, `PROTECTED`, marker, switch `fixes.auto_merge` | **the owner, personally** | `.github/**` is held (`deploy/autodeploy.py` HELD): the whole range waits for a manual install |

- PR 1 is useful alone. Its limit: `PROTECTED` is unchanged, so a fault whose fix needs a protected path (for example `core/projects/`) gets no code task; the group is parked and a Founder is pinged (see Q-O1).
- PR 2 goes live in two steps: GitHub uses the new classifier and CODEOWNERS at merge, the bot's new host code only after the manual install. Nothing may turn `auto` in between.
- Both switches are seeded **off**, each by the first task that reads it.

## 2 Global constraints
- One bot process, SQLite, 1 CPU, 3.9 GB. No new worker, no new dependency.
- No migration unless the spec proves it cannot be avoided (T99-04 is the only task that may add one).
- Public repository: PR title, body and commit messages hold no log line, id or personal data. No attribution lines.
- Non-goals (no task may add them): faults of other repositories, new features, changes on the server itself.
- Self-grow (TASK-089) and self-change (TASK-088) behave as today when both new switches are off.

## 3 Rules
- `D-n` is a design decision, `T99-NN` a task, `AS-n` an automatic start (section 8), `Q-n` a spec question (section 10), `Q-On` an owner question (section 11).
- Tests first. Fakes and a fake clock only; only section 12 touches real services.
- Parallel briefs name a scratch folder `<scratchpad>/T99-NN/` each. Do not edit tracked files while a full suite runs on the same checkout.
- PM updates the frontmatter status and the Status column at each gate. The main thread regenerates `_index.md` files.
- Where the spec changes a file list or scope below, the spec wins and this plan is amended.

## 4 Stages and gates
| Stage | Tasks | Gate to leave |
| :--- | :--- | :--- |
| 3 sa spec | T99-01 | every Q and every "Left to the spec" item has a section |
| 4 Gate 1 | T99-02 | APPROVED or CONDITIONAL_APPROVE, conditions mapped to tasks, no High open. No build before this |
| 5A to 6A | T99-03 to T99-13 | full suite green |
| 7A Gate 2, docs, PR 1 | T99-14 to T99-17 | Gate 2 passed; CI green; PR open (draft until Gate 2 ends) |
| 8A to 9A | T99-18, T99-19 | deployed; every row of 12.1 passes |
| 5B to 7B | T99-20 to T99-28 | Gate 2; CI green; PR 2 open |
| 8B to 9B | T99-30, T99-31 | **owner merge**, manual install; 12.2 passes |
| 10 Retro | T99-40 | evidence cited per task |

No PR 2 build starts before PR 1 is merged and 12.1 passes.

## 5 Waves, parallel lanes, shared files
| Wave | In parallel (same row) | Starts after |
| :--- | :--- | :--- |
| 0 | T99-01, then T99-02 | plan accepted |
| A1 | T99-03 (if needed), T99-04, T99-05 | T99-02 |
| A2 | T99-06 | A1 |
| A3 | T99-07 | T99-06 |
| A4 | T99-08 | T99-07 |
| A5 | T99-09 | T99-08 |
| A6 | T99-10 | T99-09 |
| A7 | T99-11, T99-12 | T99-10 |
| A8 | T99-13, then T99-14, then T99-15 and T99-16, then T99-17 | A7 |
| B1 | T99-20, T99-22 | PR 1 merged, 12.1 passed |
| B2 | T99-21, T99-23 | T99-20 |
| B3 | T99-24, then T99-25, then T99-26 and T99-27, then T99-28 | B1, B2 |

One owner at a time: `core/settings/service.py`: T99-06, then T99-23. `core/discord/commands.py`: T99-06, T99-12, then T99-23. `tests/growth/test_gaps_scans.py` (pins log events and `start_grow` callers): every build task that adds either edits it in the same order, T99-06 to T99-12, then T99-23. `tests/test_self_workflows.py`: T99-20, then T99-21. `core/growth/fixes.py` (name set by the spec): T99-06, 07, 08, 09, 10, 11 in that order; T99-11 and T99-12 run together only if T99-12 stays in `core/discord/`. `core/code/checks.py`: T99-08, then T99-22. `core/code/service.py`, `selfpr.py`: T99-08, 09, 10, then T99-23.

## 6 WBS

### 6.1 Spec and Gate 1
| ID | Owner | Files | Depends | Acceptance criteria | Status |
| :--- | :--- | :--- | :--- | :--- | :--- |
| T99-01 | sa | `docs/specs/2026-12-27-fix-from-logs-spec.md` | plan | Contents first; a section per D-1..D-8, per "Left to the spec" item and per Q-1..Q-13; exact prompt blocks for the four prompts of T99-05; exact Thai texts; switch and error codes; the list of fixed outage and notice rules; a table that marks **every tracked file** under the D-5 opened folders `open` or `guarded` with the reason (authority code such as `OWNER_ON` in `core/discord/commands.py` must be resolved); any conflict with D-1..D-8 is reported, not silently changed. | Todo |
| T99-02 | security | `docs/security/2026-12-27-gate1-task099.md` | T99-01 | Verdict recorded. Covers at least: log values that carry outside text into triage or a fix; taint state and every writer of each trusted field (marker, verdicts, stop flag); the new tier and the T99-01 file table; CODEOWNERS with required approvals = 1 on unowned paths (a non-`auto` bot PR still cannot merge without a Founder); the revert path; how stop and `fixes.auto_merge` off reach an open PR; model-written code running in the bot process. Conditions numbered `G1T099-NN`. | Todo |

### 6.2 PR 1: detect, triage, fix, a Founder merges
| ID | Owner | Files | Depends | Acceptance criteria | Status |
| :--- | :--- | :--- | :--- | :--- | :--- |
| T99-03 | database (needed, spec section 2) | `core/migration/versions/0020_fixes.sql`, `tests/test_migration_0020.py`, earlier migration tests that pin counts | T99-02 | Schema for **both** PRs in one file; 0019 database upgrades with old rows unchanged; `integrity_check` = `ok`, `foreign_key_check` empty; rollback SQL tested on a copy. If not needed, the row is closed `Not needed` with the spec section cited. | Todo |
| T99-04 | backend | `core/functions/logs/logsystem.py`, `core/growth/gaps_ext.py`, `tests/growth/test_log_signal.py` | T99-02 | The signal hook receives system, event, level and error token for WARNING, ERROR and CRITICAL; INFO never calls it; a raising hook does not break `write_log`; TASK-089 `on_log` gives the same result as before for every existing test (WARNING still never counts there). | Todo |
| T99-05 | ai-prompt | `prompts/_system/fix-triage.md`, `fix-task.md`, `fix-review-qa.md`, `fix-review-security.md`, `tests/test_fix_prompts.py` | T99-02 | Each file equals its spec block (pin test). Triage: one of `fault`, `outside`, `setting`, `notice` plus one sentence. Fix: state the cause first; smallest change plus a test; never remove or lower a log line, never delete, skip or edit a test. Reviews: see the diff only, never Tek's explanation; QA checks cause fixed and nothing else; security checks security. | Todo |
| T99-06 | backend | `core/growth/fixes.py` (intake), `core/growth/gaps.py`, `core/settings/service.py`, `core/discord/commands.py`, `tests/growth/test_fix_intake.py`, `tests/growth/test_gaps_scans.py` | T99-04, (T99-03) | `fixes.enabled` seeds `off`, is in `OWNER_ON`, non-Founder `on` refused. Off: no new group, self-grow unchanged. On: same (system, event, token) gives one group and a raised count; a new key is queued for triage at once; a WARNING groups too; every rule of the spec list (provider, network, Discord connection, MCP tool change, `settings.changed`, pipeline's own events) is settled with zero model calls and never enters triage; the daily grow run no longer takes these log groups. Restart: same group and count, nothing queued twice. | Todo |
| T99-07 | backend | `fixes.py` (limits and triage), the run entry named by the spec, `tests/growth/test_fix_triage.py`, `test_fix_limits.py` | T99-06, T99-05 | Triage of a new group starts within 5 minutes on the fake clock (plan default for the design's "within minutes"; the spec confirms). A disabled or missing Phupha: the group waits, one Founder ping. Phupha's run gets only masked grouped lines and the code that writes them: no chat, web, file or knowledge tool, `tainted` = false, forced calls refused. A reply outside the four words is treated as not `fault`. Only `fault` goes on; `setting` posts what to change. The $5 daily budget (inside the global ceiling) is checked before every triage, fix and review run; at the budget nothing starts and the group waits. | Todo |
| T99-08 | backend | `fixes.py`, `core/code/service.py`, `core/code/checks.py`, `core/jobs/kinds/code_task.py`, `tests/code/test_fix_task.py` | T99-07 | Tek states the cause, then one code task; one fix at a time, at most 5 a day, at most 2 attempts per group then `parked` with a Founder ping. Tek's tool list is the spec's exact list and its taint state is recorded. A disabled or missing Tek: the group waits, one ping. The host runs the added test in the code-task sandbox, never in the bot process: on the pre-fix code it must **fail**, then on the fix and it must pass; otherwise no PR (test cases: passes before, errors on import, no test). Host refuses: a removed or lowered log call, a removed, skipped or edited existing test, any `PROTECTED` path, any `tools/self/**` (so the existing auto tier can never merge a fix). A fault needing a protected path: no task, group parked, ping says `guarded`. `code.enabled` or `code.self_enabled` off: triage only, no task, one notice. | Todo |
| T99-09 | backend | `fixes.py`, `core/code/service.py`, `core/code/selfpr.py`, `tests/code/test_fix_review.py` | T99-08 | Two separate runs (Qew, Anan) get the diff only; each may send back once, a second rejection parks the group; the PR is opened or marked accepted only when both accept the same head; a new commit voids both verdicts; a run that fails or times out, or a disabled or missing Qew or Anan, is never an accept (the group parks with a ping). The v1 marker stays byte-identical (the current classifier keeps working). | Todo |
| T99-10 | backend | `fixes.py`, `core/code/service.py`, `selfpr.py`, `tests/growth/test_fix_after_merge.py` | T99-09 | `live` only when the merge commit runs. Same group within 7 days, or a new ERROR group within 30 minutes of the deploy, or a deploy rollback: fixing stops, a revert PR is opened once, owner pinged once. Only a Founder turns it on again. Boundaries 7 days and 30 minutes (inside and just outside) on the fake clock, same result after restart. A live group does not reopen for a new attempt inside 7 days. | Todo |
| T99-11 | backend | `fixes.py`, `core/discord/fix_notices.py`, `tests/discord/test_fix_notices.py` | T99-10 | One thread per group in plain Thai: logged, cause, PR, result; one summary line at live; ping only for guarded, parked and automatic stop (every other post has no mention); log values cannot mention anyone; restart posts nothing twice; unpostable room does not block the fix state. | Todo |
| T99-12 | backend | `core/discord/commands.py` or `gap_commands.py` as the spec names, `tests/discord/test_fix_commands.py` | T99-10 | A Founder sees whether fixing is stopped and why, and can stop and resume; a non-Founder is refused; a double press acts once. | Todo |
| T99-13 | tester | `tests/growth/test_fix_acceptance.py`, `test_fix_scans.py`, `docs/test-reports/2026-12-27-task099-pr1.md` | T99-11, T99-12 | Every PR 1 row of sections 8 and 9 passes as a named test; end to end with fakes: log line, group, triage, task, fail-before proof, two reviews, PR, live, recurrence, stop; scan: no log value or project text in PR text or new log calls; full `pytest` result line, 0 failed. | Todo |
| T99-14 | security | `docs/security/2026-12-27-gate2-task099-pr1.md` | T99-13 | Each G1T099 condition of PR 1 (and `core/functions/logs/` change, any SQL) checked against code and a test name; reviewer cannot write; no High open. | Todo |
| T99-15 | document | `docs/helper/setup.md`, `CHANGELOG.md`, Book pointers | T99-14 | Switch, limits, stop and resume, what a ping means, rollback; a sentence changed after the final run is re-checked by tester. | Todo |
| T99-16 | devops | `docs/test-reports/2026-12-27-task099-ci-pr1.md` | T99-14 | CI green (run result line); held paths in the range listed (none, or 0020 only). | Todo |
| T99-17 | git | PR 1 | T99-15, T99-16 | Draft until Gate 2 ends; not merged by an agent; no attribution lines. | Todo |
| T99-18 | devops | server | PR 1 merged (and owner go-ahead if 0020) | Deployed commit = master; service `active`, restart count stable; `fixes.enabled` = `off`; output lines without secrets. | Todo |
| T99-19 | tester | section 12.1 (appends to T99-13 report) | T99-18 | Every row recorded pass or fail with what was seen. | Todo |

### 6.3 PR 2: the `fix-auto` tier
| ID | Owner | Files | Depends | Acceptance criteria | Status |
| :--- | :--- | :--- | :--- | :--- | :--- |
| T99-20 | devops | `.github/scripts/self_classify.py`, `.github/workflows/self-classify.yml` if needed, `tests/test_self_classify.py`, `tests/test_self_workflows.py` | T99-19; Q-O2 answered | Allowlist: a path not listed as opened gives `founder`. `auto` only when all D-5 conditions hold (bot fork, not tainted, CI required, at most 5 files and 200 changed lines, a test added, none deleted or skipped, no log line removed or lowered, both reviews in the marker for this head, no guarded path); missing patch, unknown status or parse error gives `founder`. Today's self-tool tier and v1 marker give the same verdicts as before (existing tests unchanged). Revert handled as Q-O2 is answered. | Todo |
| T99-21 | devops | `.github/CODEOWNERS`, `tests/test_self_workflows.py` | T99-20 | Default line keeps both Founders; only the T99-01 `open` entries are unowned; every `guarded` entry is re-listed after them; `test_codeowners_exact` pins the file. | Todo |
| T99-22 | backend | `core/code/checks.py`, `tests/code/test_grow_paths.py`, `tests/code/test_code_checks.py` | T99-19 | A fix task may touch the `open` files; self-grow tasks keep today's `PROTECTED` unchanged; every guarded entry still refused for a fix task, including renames and deletes; `__init__.py`, `conftest.py`, test config and native files still refused at any depth. | Todo |
| T99-23 | backend | `core/settings/service.py`, `core/discord/commands.py`, `core/code/selfpr.py`, `service.py`, `fixes.py`, `tests/code/test_fix_auto.py` | T99-20 | `fixes.auto_merge` seeds `off`, in `OWNER_ON`, non-Founder `on` refused. Off, or `fixes.enabled` off: no PR body can yield `auto`. On: the marker T99-20 reads is written only after both accepts. Stop or switch off with an open fix PR: that PR does not merge. A `tainted` run yields `founder`. | Todo |
| T99-24 | tester | `tests/test_fix_tier_acceptance.py`, `docs/test-reports/2026-12-27-task099-pr2.md` | T99-21, 22, 23 | One case per D-5 condition broken alone; 5 and 6 files, 200 and 201 lines; guarded list parametrized per entry including rename into and out of it; a fix PR with a v1 marker (host not yet installed) gets `founder`; one test that classifier, CODEOWNERS and host list agree on **every tracked file**; full `pytest` line, 0 failed. | Todo |
| T99-25 | security | `docs/security/2026-12-27-gate2-task099-pr2.md` | T99-24 | Each G1T099 condition against code and test name; the PR cannot classify itself `auto`; no High open. | Todo |
| T99-26 | document | `docs/helper/setup.md`, `CHANGELOG.md`, Book pointers | T99-25 | Turning on, turning off, what waits for a Founder, install order, rollback. | Todo |
| T99-27 | devops | `docs/test-reports/2026-12-27-task099-ci-pr2.md` | T99-25 | CI green; held paths listed; ruleset read-back: 1 required approval, code-owner review on, stale dismiss on. | Todo |
| T99-28 | git | PR 2 | T99-26, T99-27 | Draft until Gate 2 ends; body says the owner merges it and a manual install follows; not merged by an agent. | Todo |
| T99-30 | devops | server | **owner merged PR 2**, go-ahead | Manual install; deployed commit = master; `fixes.auto_merge` = `off`; stable restart count. | Todo |
| T99-31 | tester | section 12.2 (appends to T99-24 report) | T99-30 | Every row recorded pass or fail. | Todo |

T99-29 is not used.

### 6.4 Retro
| ID | Owner | Files | Depends | Acceptance criteria | Status |
| :--- | :--- | :--- | :--- | :--- | :--- |
| T99-40 | pm | this file | T99-31 | Evidence cited per task; open items and learnings; Book updates handed to document. | Todo |

## 7 Coverage map
| Item | Tasks | Named criterion |
| :--- | :--- | :--- |
| Goal: triage within minutes | 04, 06, 07 | 5 minutes on the fake clock; L-2 |
| Goal: small fix with a failing test | 08 | fail-before proof |
| Goal: merges and deploys by itself | 20, 23 | F-2 |
| Goal: outages, settings, notices never change code | 06, 07 | zero model calls for rules; only `fault` goes on |
| D-1 what counts | 04, 06 | grouping and rule list |
| D-2 triage | 05, 07 | inputs, four words, untainted |
| D-3 the fix | 05, 08 | cause, smallest fix, fail-before |
| D-4 review | 05, 09 | two diff-only runs, one send-back each |
| D-5 auto-merge | 20, 21, 22, 23, 24 | one case per condition; guarded list |
| D-6 after the merge | 10, 20 | live, 7 days, 30 minutes, revert, stop |
| D-7 limits and stop | 06, 07, 08, 10, 12, 23 | section 9 |
| D-8 Discord | 11 | one thread, three ping cases |
| Anti 1: auto merge changes authority | 02, 20, 21, 22, 24, 25 | `test_fix_tier_guarded_paths` (T99-24), agreement test |
| Anti 2: silence or weaken a test | 05, 08, 20, 24 | `test_fix_refuses_silencing` (T99-13), `test_fix_tier_no_weakening` (T99-24) |
| Anti 3: fix loop all night | 08, 10, 13 | `test_fix_loop_stops` (T99-13) |
| Anti 4: outside text steers an auto fix | 02, 07, 13, 25 | `test_triage_untainted_inputs`, `test_log_value_cannot_steer` (T99-13), `test_tainted_never_auto` (T99-24) |
| Non-goals | 08, 22 | only this repository's self target; no `deploy/` change |

In sections 7 and 9 a bare number `NN` means `T99-NN`.

## 8 Automatic-start matrix
Each cell is a named test `test_as<n>_<column>` in T99-13 (PR 2 rows in T99-24); the build task that adds the start writes it red first. "Off" means switch off or stop.

| AS | Start | Build | Off or cancel | Restart | Cost gate | Orphan |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| 1 | triage run | 07 | queued groups do not start | pending group triaged once | at $5 or ceiling: waits | group dismissed: dropped |
| 2 | fix task and fail-before run | 08 | no new task; a running one opens no PR | one job; attempts not reset | as AS-1; 5 a day | code task gone: group not left `building` |
| 3 | review runs and rework | 09 | no review starts | only the missing verdict runs | as AS-1 | PR, branch or reviewer gone: parked or released, never accepted |
| 4 | live mark | 10 | still recorded | marked once | no model calls | commit never deployed: not `live` |
| 5 | revert PR and stop | 10 | runs even while fixing is off | one revert, one ping | no model calls | merge already reverted by hand: no PR |
| 6 | Discord posts | 11 | stop notice still sent | not sent twice | no model calls | channel gone: state still advances |
| 7 | auto-merge | 20, 23 | open PR does not merge | stop flag survives | no model calls | stale head: `pending` |

## 9 Limits and their tests
| Limit | Value | Test task |
| :--- | :--- | :--- |
| Fix at a time | 1 (shared with the one code job) | 13 |
| Fixes per day | 5, 6th refused, kept over restart | 13 |
| Attempts per group | 2, then parked | 13 |
| Daily budget | $5, inside the global ceiling | 13 |
| Switches | both seed `off`, Founder only | 13, 24 |
| Send-back | once per reviewer | 13 |
| Recurrence window | 7 days | 13 |
| New-ERROR window after deploy | 30 minutes | 13 |
| Triage start | within 5 minutes | 13 |
| Files, changed lines | 5, 200 | 24 |
| Tests | at least 1 added, none deleted or skipped | 13, 24 |

## 10 Questions the spec must answer
- Q-1: can existing tables hold all state? Watch these CHECKs (0017, 0009): `gap_tasks.origin` is `self_grow` or `gap_build`; `gaps.source` and the signal-row rules (no persona, `run_trigger='signal'`); `gap_groups.status` has no triage state; usage `purpose` is a fixed list, yet the $5 budget must be summed from usage. Where do verdicts, triage result, group count and the stop flag live?
- Q-2: grouping key and the error token allowed characters (`signal_key` is `[A-Za-z0-9_.:-]`, at most 160); the fixed outage and notice list; a cap on new groups per hour.
- Q-3: how does Phupha get "the grouped lines and the code that writes them" (the signal hook carries no line), and how is the code located without a free file tool?
- Q-4: how does the host run only the new test on the old code, and tell an assertion failure from a broken test?
- Q-5: how are verdicts bound to a head, and what does the v2 marker look like so that the current host and the new classifier stay safe between PR 2 merge and install?
- Q-6: how do stop and `fixes.auto_merge` off reach an already open PR? The classifier cannot read the database.
- Q-7: mechanical definitions of "test weakened", "log line removed" and "level lowered". Suggested: in existing test files only additions; any removed or changed logging call line is a refusal.
- Q-8: the revert path: who builds the revert, how it is recognised, and what if it does not apply cleanly (see Q-O2).
- Q-9: the file table for the opened folders, including `core/discord/commands.py`, `core/__main__.py`, `core/jobs/`, `core/tools_builtin/`, `tools/`, and tests that pin guarded behaviour.
- Q-10: does a new group settled by fixed rules count for the 30-minute stop? Suggested: no.
- Q-11: how does the host know the deployed commit and a rollback? The answer changes nothing under `deploy/**` (otherwise PR 1 is held).
- Q-13: does `fixes.enabled` need `growth.self_grow.enabled`? `CodeService` gates a self-grow origin on it today (`core/code/service.py:287-294`).
- Q-12: does Founder-merged PR 1 need anything from the classifier or workflow? Expected: no.

## 11 Owner prerequisites and open questions
| ID | Item | Blocks |
| :--- | :--- | :--- |
| O-1 | Design approved (done 2026-12-27) | T99-01 |
| O-2 | Merge PR 1; go-ahead for a manual install only if 0020 exists | T99-18 |
| O-3 | Turn `fixes.enabled` on (and `code.self_enabled` already on) | T99-19 |
| O-4 | Merge PR 2 personally; go-ahead for the manual install | T99-30 |
| O-5 | Turn `fixes.auto_merge` on | T99-31 |
| O-6 | Agree the planted faults (Q-O3): the main thread plants them by an ordinary Founder-merged PR and removes them afterwards | T99-19, T99-31 |

- Q-O1 (settled by the main thread 2026-12-27, spec X-10): fixes in `core/projects/` and `core/agents/` get a Founder-merged PR from PR 1 on; a fault under any other protected path gets a ping, not a PR.
- Q-O4 (spec section 21): the auto tier starts with 10 code files; how should it widen?
- Q-O2 (blocks T99-20, not the plan): D-6 says the revert merges by the same rules, but a revert removes the test the fix added, which D-5 forbids, and it runs while fixing is stopped. Choose: (a) the classifier also accepts an exact inverse of an earlier `fix-auto` merge; (b) a Founder merges every revert. (a) restores faster; (b) adds no logic to the classifier. PM suggests (a) only if Gate 1 accepts it.

- Q-O3: may a harmless fault be planted in `master` for the live tests? Proposed: a read-only command in a file that is not protected (12.1) and two in opened files (12.2), each logging one ERROR; the spec names them.

## 12 Live test script
Use the planted faults of Q-O3. Write down what you see. If a row fails, turn the switch off and stop.

### 12.1 PR 1
| ID | You do | You should see |
| :--- | :--- | :--- |
| L-0 | Switch off. | No thread, no triage. |
| L-1 | Turn `fixes.enabled` on. Cause a provider timeout or MCP tool change. | No model run, no PR. |
| L-2 | Trigger the planted fault. | A thread within 5 minutes: what was logged, the cause, then a PR with a test; no auto-merge. |
| L-3 | Trigger it again. | No second PR; the count rises. |
| L-4 | Merge the PR. | Auto-deploy; one "live" line. |
| L-5 | Stop, then resume, as a Founder; try as a non-Founder. | Stops and resumes; non-Founder refused. |
| L-6 | Check spend and logs. | Under $5; ids and tokens only. |

### 12.2 PR 2
| ID | You do | You should see |
| :--- | :--- | :--- |
| F-1 | `fixes.auto_merge` off, plant a fault. | PR waits for a Founder. |
| F-2 | Turn it on, plant a fault in an opened file. | Merged and deployed with no click; "live" line. |
| F-3 | Plant a fault in a guarded path. | No auto-merge; you are pinged. |
| F-4 | Within 30 minutes of the F-2 deploy, trigger the second planted ERROR (a new kind). | Stop, revert PR as answered in Q-O2, one ping. The 7-day recurrence is tested with fakes only (T99-13). |

## 13 Risks
- **Model code reaches the bot unread (accepted by the owner).** Controls: tests, size limits, two reviews, stop and revert.
- **The classifier and CODEOWNERS are the gate (high).** T99-02, 20, 21, 24, 25; the owner merges PR 2.
- **A crash loop or noisy WARNING floods triage (high).** Fixed rules, one group per key, budget, group cap (Q-2).
- **Signal counters are in memory and every fix restarts the bot (high).** Caps and windows are stored and tested over restart.
- **PR 2 half-live until the manual install.** `fixes.auto_merge` does not exist on the server yet; T99-20 keeps old marker verdicts.
- **A revert is not a full undo** (data written by the faulty version stays).
