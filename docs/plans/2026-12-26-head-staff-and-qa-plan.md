---
title: "TASK-098 plan: specialist QA lenses, then department staff made by HR"
status: Draft
date: 2026-12-26
task: TASK-098
design: docs/specs/2026-12-26-head-staff-and-qa-design.md
spec: docs/specs/2026-12-26-head-staff-and-qa-spec.md (written by T98-01)
branch: feat/head-hires-staff (spec and PR 1), feat/task098-staff (PR 2)
---

# TASK-098 Plan

> **Changed by the spec:** section 1.2 of `docs/specs/2026-12-26-head-staff-and-qa-spec.md` lists the file and scope changes per task. Where it differs from the tables below, the spec wins.

## Contents
- 1 Goal, order and release
- 2 Global constraints
- 3 Rules
- 4 Stages and gates
- 5 Waves, parallel lanes, shared files
- 6 WBS (6.1 spec and Gate 1; 6.2 Part B QA lenses; 6.3 Part A staff; 6.4 retro)
- 7 Coverage map (goals, anti-goals, S-1 to S-9, non-goals)
- 8 Automatic-start matrix
- 9 Thai length limits
- 10 Questions the spec must answer
- 11 Owner prerequisites
- 12 Live test script
- 13 Risks

## 1 Goal, order and release
Goal: specialists make project work, the head answers for it, and several reviewers who can look things up try to find what is wrong before the owner sees it.

**Order: Part B (QA lenses) first, then Part A (staff).**
1. B helps every project at once, with the personas that exist today. A helps only after members exist.
2. The guard should be in place before specialists are created with no human step (owner option B).
3. B writes no persona. A lifts a TASK-087 anti-goal, so A carries the heavier security risk.
4. B changes the hardest part (one run per task in the runner). Better alone than mixed with A.

**One migration, one manual install.** `0019_staff_qa.sql` holds the schema of both parts and ships in PR 1.
- A commit range that touches `core/migration/versions/` is held whole (`deploy/autodeploy.py` HELD), and the bot refuses a schema that is not head.
- PR 1 (lenses + 0019): manual install on the owner's go-ahead.
- PR 2 (staff): no held path, so it auto-deploys on merge. **The owner's merge is its release.** Its switch stays off.
- Price: A's schema freezes before A is built. If A needs a change, that is 0020 and a second manual install (T98-03 tests the Part A rows early).

Both switches, `qa.lenses` and `staff.auto_hire`, are seeded **off**. A Founder turns each on for its live test (section 12) and leaves it on only if the test passes.

## 2 Global constraints
- One bot process, SQLite, 1 CPU, 3.9 GB. No new worker, no new dependency.
- Public repository: created profiles, findings and project text live only in the database. Logs carry ids and codes only.
- Non-goals (no task may add them): a Discord bot account per member; company-tool writes for members; members for `praw` or HQ departments; new departments; a model changing or firing a persona; staffing or dividing a task while a project runs; checking code by running it. Code tasks keep the pull-request flow and get no lens.

## 3 Rules
- `S-n` is a design decision; `T98-NN` a task; `AS-n` an automatic start (section 8); `Q-n` a question (section 10).
- Tests first. Fakes and a fake clock only; only section 12 touches real services.
- Parallel briefs name a scratch folder `<scratchpad>/T98-NN/` each.
- Do not edit tracked files while a full suite runs on the same checkout.
- A message the system sends by itself through a persona is tested with a persona whose bot cannot post in the room.
- PM updates the frontmatter status and the Status column at each gate. The main thread regenerates `_index.md` files.

## 4 Stages and gates
| Stage | Content | Tasks | Gate to leave |
| :--- | :--- | :--- | :--- |
| 2 Plan | this file | PM | main thread accepts |
| 3 sa spec | one spec for both parts, answers Q-1 to Q-11 | T98-01 | every Q and every "Left to the sa spec" item has a section |
| 4 Gate 1 | security on the spec | T98-02 | APPROVED or CONDITIONAL_APPROVE, conditions mapped to tasks; no High open |
| 5B Build | lenses | T98-03 to T98-09 | each task's tests green |
| 6B Test | tester | T98-10 | full suite green; no Critical or High open |
| 7B Gate 2, docs, PR 1 | audit, docs, CI, PR | T98-11, 12, 15, 16 | Gate 2 passed; CI green; PR open (draft until Gate 2 ends) |
| 8B Install | manual VPS install | T98-13 | **owner go-ahead** |
| 9B Live test | lenses | T98-14 | section 12.1 all pass |
| 5A to 9A | the same for staff | T98-20 to T98-35 | Gate 2; owner merge; section 12.2 all pass |
| 10 Retro | DoD sign-off, learnings, Book | T98-40 | evidence for every task |

No Part A build starts before PR 1 is merged (so no edit lands during a Part B full suite).

## 5 Waves, parallel lanes, shared files
| Wave | In parallel | Starts after |
| :--- | :--- | :--- |
| 0 | T98-01, then T98-02 | plan accepted |
| B1 | T98-03, T98-04 | T98-02 |
| B2 | T98-05, T98-06 | B1 (T98-05 needs only T98-04) |
| B3 | T98-07 | B2 |
| B4 | T98-08, T98-09 | T98-07 |
| B5 | T98-10, T98-11, then T98-12 and T98-15, then T98-16 | B4 |
| A1 | T98-20, T98-21 | PR 1 merged |
| A2 | T98-22 | A1 |
| A3 | T98-23, then T98-24 | A2 |
| A4 | T98-25, then T98-26 (both edit project files) | A3 |
| A5 | T98-27 | T98-26 |
| A6 | T98-28, T98-29, T98-30, then T98-31 and T98-34, then T98-35 | T98-27 |

A shared file has one owner at a time. `core/projects/rounds.py`, `runner.py`, `repo.py`: T98-07 (B), then T98-26 (A). `cost.py`, `report.py`: T98-08, then T98-25. `core/settings/service.py`, `core/discord/commands.py`: T98-06, then T98-21, then T98-27. `core/interfaces.py`, `core/agents/engine.py`: T98-06, then T98-21, then T98-23.

## 6 WBS

### 6.1 Spec and Gate 1
| ID | Owner | Files | Depends | Acceptance criteria | Status |
| :--- | :--- | :--- | :--- | :--- | :--- |
| T98-01 | sa | `docs/specs/2026-12-26-head-staff-and-qa-spec.md` | plan | Contents first; a section per S-1..S-9, per "Left to the sa spec" item and per Q-1..Q-11; exact schema of 0019 for both parts with rollback SQL; exact Thai and English card and message texts; tool names, schemas, error codes; lens-choice rule with Thai and English examples; state diagram accept to done with restart behaviour per state; a number for every length limit of section 9. | Todo |
| T98-02 | security | `docs/security/2026-12-26-gate1-task098-staff-qa.md` | T98-01 | Verdict recorded. Covers at least: web text steering a permanent profile (option B); the host text check, with legal, finance and sales words allowed and Thai ID and email refused; host-made aliases against common and role words; member tool list and deny list; S-6 opening addresses written in the result (decides the rule); trust state of each new run and every writer of each trusted field; Remove and Accept unchecked as Founder-only; log content; masking where profile, request fields and findings feed later prompts. Conditions numbered `G1T098-NN`. | Todo |

### 6.2 Part B: QA lenses
| ID | Owner | Files | Depends | Acceptance criteria | Status |
| :--- | :--- | :--- | :--- | :--- | :--- |
| T98-03 | database | `core/migration/versions/0019_staff_qa.sql`, `tests/test_migration_0019.py`, earlier migration tests that pin table counts | T98-02 | SQL equals the spec; `integrity_check` = `ok`, `foreign_key_check` returns no row; a 0018 database upgrades with old rows unchanged; rerun is a no-op; rollback SQL tested on a copy; every new CHECK refuses a bad row; `lens_returns` accepts 0..2 and refuses 3, and is separate from `returns`; the Part A rows of the spec (profile, request, staffing step, HR-made mark) insert and read back; a fixture with an active project, a `reviewing` task, a `running` run and an open card (and one overridden persona) upgrades with those rows equal, and `recover` then settles the run. | Todo |
| T98-04 | ai-prompt | `prompts/_system/qa-facts.md`, `qa-figures.md`, `qa-security.md`, `qa-user.md`, `project-lens.md`, `tests/test_qa_prompts.py` | T98-02 | Four checklists equal the spec blocks, each with a display name and the S-6 items of its lens; the run prompt states: each finding has place, what is wrong, how it was checked, and `must_fix` or `suggestion`; style alone is never `must_fix`; a lens checks its own earlier findings first; the result is wrapped as untrusted. No persona frontmatter; a test shows the persona list is unchanged and `/hire`, `/fire`, `/persona` cannot name a lens. | Todo |
| T98-05 | backend | `core/projects/lenses.py`, `tests/projects/test_lens_choice.py` | T98-02, T98-04 | Pure host function, no model: Facts and User's view always; Figures when task or result has amounts or calculations; Security and law on personal data, contracts, access or customers; an unsure case includes the lens. Every Thai and English example of the spec returns the exact expected lens set. | Todo |
| T98-06 | backend | `core/agent_tools/project.py` (findings tool), `core/agents/engine.py`, `core/interfaces.py`, `core/tools_builtin/service.py`, `core/settings/service.py`, `core/discord/commands.py`, `tests/projects/test_lens_run.py`, `tests/test_settings_projects.py` | T98-03, T98-04 | `qa.lenses` seeds `off` on a fresh database, is in `OWNER_ON`, and a non-Founder `on` is refused. A lens run gets search, calculation, link opening and the findings tool only; parametrized over the whole tool list, every write, start, hire, approve and build tool is absent and a forced call is refused; URLs follow the G1T098 rule (a URL from a search opens; a URL found inside a page does not); a finding lacking place, problem or method is refused by the tool; run identity and model as Q-2 is answered. | Todo |
| T98-07 | backend | `core/projects/repo.py`, `rounds.py`, `runner.py`, `tests/projects/test_lenses_flow.py` | T98-05, T98-06 | With `qa.lenses` off: one check as today, existing round and runner tests pass unchanged. On: check accepts, then chosen lenses start, together when places are free, never more than the 3 shared places; two projects with 4 lenses each both finish (no deadlock); one pass with 3 must-fix from 2 lenses gives one return holding all 3 and `lens_returns` = 1 with `returns` unchanged; passes 1 and 2 with must-fix set `ready`, pass 3 sets `stuck` listing what is open (Q-6); suggestions only gives `done`; next pass runs Facts plus objectors only; `done` only when every chosen lens accepted; a lens that cannot run is retried up to the spec number, then the task waits `not checked`, never `done`; Try again resets `lens_returns` to 0; `_lost` and in-flight keys handle several runs per task. | Todo |
| T98-08 | backend | `core/projects/cost.py`, `render.py`, `report.py`, `closing.py`, `tests/projects/test_qa_cost.py` | T98-07 | Lens runs are in the project's spend and budget: at 100 percent no new lens starts and a running one ends. Report and approval card show the checks as their own line as a range: fixture with known averages gives the exact low value (2 lenses) and high value (4 lenses) from the spec formula; with no past data the line is the spec's "no estimate yet" text. A task accepted unchecked is named in the result report with the lens that did not check. With the switch off, report output is byte-equal to today. | Todo |
| T98-09 | backend | `core/discord/project_cards.py`, `tests/discord/test_lens_cards.py` | T98-07 | `not checked` card has Try again and Accept unchecked, Founder only, a double press acts once, an old card answers "old card"; stuck card shows the open must-fix items (over the limit: a file). | Todo |
| T98-10 | tester | `tests/projects/test_acceptance_lenses.py`, `docs/test-reports/2026-12-26-task098-qa-lenses.md` (+ `_index.md`) | T98-08, T98-09 | Section 8 cells K-3, K-4, K-5 and section 9 lens rows pass as named tests; scans: no project or finding text in any log call; full `pytest` result line with counts; 0 failed. | Todo |
| T98-11 | security | `docs/security/2026-12-26-gate2-task098-qa-lenses.md` | T98-10 | Each G1T098 condition of Part B and the 0019 SQL checked against code and a test name; reviewer cannot write; verdict recorded; no High open. | Todo |
| T98-12 | document | `docs/helper/projects.md`, `docs/helper/setup.md`, `CHANGELOG.md`, Book pointers | T98-11 | Guide covers lenses, the two buttons, the switch, install and rollback; a doc sentence changed after the final run is re-checked by tester. | Todo |
| T98-15 | devops | `docs/test-reports/2026-12-26-task098-ci-lenses.md` | T98-11 | CI green on the branch (run result line); 0019 confirmed held; rollback SQL reachable. | Todo |
| T98-16 | git | PR 1 | T98-12, T98-15 | One PR, draft until Gate 2 ends, no attribution lines, no private names, not merged by an agent. | Todo |
| T98-13 | devops | VPS | owner go-ahead, T98-16 merged | Before: no project run is `running` (or projects paused); backup taken. After: head = 0019; service `active` with a stable restart count; projects that were active are active; `qa.lenses` = `off`; output lines without secrets. | Todo |
| T98-14 | tester | section 12.1 (appends to the T98-10 report) | T98-13 | Every QL row recorded pass or fail with what was seen. | Todo |

### 6.3 Part A: staff made by HR
| ID | Owner | Files | Depends | Acceptance criteria | Status |
| :--- | :--- | :--- | :--- | :--- | :--- |
| T98-20 | ai-prompt | `prompts/_system/staff-profile.md`, `staff-ask.md`, `hired-member.md`, `prompts/_fragments/delegation.md`, `tests/test_staff_prompts.py` | PR 1 merged | Profile prompt: decides "already covered by <persona>" first; output fields name, short role, expertise, working method, good work, typical mistakes, must not or hand back; no company facts, figures or customer data; request fields wrapped as untrusted. Member template: says it wins over the profile; names only tools a member has (Q-3). Delegation text: outside projects a head uses `task_create` for members. | Todo |
| T98-21 | backend | `core/staff/check.py`, `repo.py`, `core/settings/service.py`, `core/discord/commands.py`, `core/interfaces.py`, `core/agents/engine.py`, `tests/staff/test_check.py`, `test_repo.py` | PR 1 merged | `staff.auto_hire` seeds `off`, is in `OWNER_ON`, a non-Founder `on` is refused; a host-only model field exists that no tool argument or command can set. Refused with its own code: non-existent department, `praw` or HQ department, wrong head, name already covered, over-length, secret, link, mention, Thai ID, email, phone, text about permissions, approvals, spending limits, other personas' rules or ignoring instructions. Accepted: contract, law and price specialists (Thai and English fixtures); `hq_reason` is not imported (source pin). Caps: 4th in a department, 13th in the company, 4th in a day refused; removing frees the place but not the day count; `dev` members of today not counted; a fired name is refused. Repo writes and reads every Part A table of 0019. | Todo |
| T98-22 | backend | `core/staff/profile.py`, `core/agent_tools/staff.py` (profile tool), `tests/staff/test_profile.py` | T98-20, T98-21 | The HR run of Fahsai sees only the three fields, the current staff list and the writing rules; its tool list is exactly the hand-in tool (no web, files, knowledge, chat); "covered" creates nobody and names the persona; a refused profile gets exactly 2 more tries, then the request ends and is audited. | Todo |
| T98-23 | backend | `core/growth/personas.py`, `core/agent_tools/registry.py`, `core/agents/engine.py`, `core/staff/hire.py`, `tests/staff/test_hire.py` | T98-22 | Host makes id and aliases (no collision with names, aliases or env suffixes); profile is at most 3000 characters under the fixed template; works without restart; tools = fixed member list cut to the head's (Q-3, Q-8), all others on `deny` including built-ins, parametrized over the whole tool list; one fixed middle model, also for the profile run, through a host-only field; HR mark stored, no `agent:` value reaches a column that refuses it; no model-facing tool changes, moves, fires or re-tools a persona (source pin); profile kept outside project tables, so deleting a project leaves it. | Todo |
| T98-24 | backend | `core/agent_tools/staff.py` (request tool), `core/staff/request.py`, `tests/staff/test_request.py` | T98-23 | A chat request ends in a usable member (request, profile, check, hire, with fakes). Tool is offered only in a human-message turn to a head (own department) or to Fahsai or Praw (department named; asker recorded as that head); absent for members, `task_assigned`, `brainstorm_turn`, rounds, checks and lens runs; three fields only; a request from a run that read web pages is marked; chat requests count as ordinary use. | Todo |
| T98-25 | backend | `core/staff/staffing.py`, `core/projects/report.py`, `cost.py`, `prompts/_system/project-report.md`, `tests/staff/test_staffing.py` | T98-24 | With both `projects.enabled` and `staff.auto_hire` on, after a meeting each head that took part is asked exactly once ("none" allowed); the report run starts when all requests end or at 10:00 on the fake clock, whichever is first; failure or timeout still produces the plan with the current staff; staffing and profile runs count in the project budget; a member created after the timeout does not change an existing plan; planner input lists each member with field; the prompt gives work to the specialist and a combining head task that `needs` all of them when 2 or more members of a department share work. Switch off: report input and timing as today. | Todo |
| T98-26 | backend | `core/projects/rounds.py`, `runner.py`, `repo.py`, `plan.py`, `codewatch.py`, the open-task file in `core/tasks/` named by the spec, `core/staff/remove.py`, `tests/staff/test_takeover.py` | T98-25 | Members of one department run at the same time within 3 places; a removed or disabled member's unfinished project tasks and other open tasks go to its head, `praw` only when the head cannot; the takeover never checks its own work (Q-1); done results stay; with the switch off existing members keep working. | Todo |
| T98-27 | backend | `core/discord/staff_notices.py`, `staff_commands.py` if needed, `core/staff/ext.py`, `hire.py` (post check), `core/extensions.py`, `core/settings/service.py`, `core/discord/commands.py`, `tests/discord/test_staff_notices.py`, extension order pins | T98-26 | No hire when the approvals channel cannot be posted to (exact code, nothing created); the post shows full profile (file when long), asker, reason, web-read mark; re-sent until it arrives, then once only; Remove is Founder only with a second confirm press, a non-Founder is refused, a double press acts once; audit rows for creation, refusal, removal marked HR-made; logs ids and codes only; with `staff.auto_hire` off there is no ask tool and no staffing step. | Todo |
| T98-28 | backend | `core/staff/idle.py`, `tests/staff/test_idle.py` | T98-27 | Fake clock: one post a month listing HR-made members with no run for 30 days (29 days: not listed), each with Remove; nobody listed means no post; nothing removed by itself; a restart does not post twice. | Todo |
| T98-29 | tester | `tests/staff/test_acceptance.py`, `test_scans.py`, `docs/test-reports/2026-12-26-task098-staff.md` (+ `_index.md`) | T98-28 | Section 8 cells K-1, K-2, K-6, K-7, K-8 and section 9 staff rows pass as named tests; end to end: meeting, request, profile, hire, notice, plan with a combining task, lens pass, Remove, head takes over; full `pytest` result line, 0 failed. | Todo |
| T98-30 | security | `docs/security/2026-12-26-gate2-task098-staff.md` | T98-29 | Each Part A G1T098 condition against code and a test name; injected web text cannot produce a tool, model or permission; no High open. | Todo |
| T98-31 | document | `docs/helper/projects.md`, `docs/helper/setup.md`, `CHANGELOG.md`, Book pointers | T98-30 | Guide covers asking, the notice, Remove, caps, the switch. | Todo |
| T98-34 | devops | `docs/test-reports/2026-12-26-task098-ci-staff.md` | T98-30 | CI green (run result line) and **no held path in the range**. | Todo |
| T98-35 | git | PR 2 | T98-31, T98-34 | PR draft until Gate 2 ends; its text says that merge deploys it; no attribution lines; not merged by an agent. | Todo |
| T98-32 | devops | VPS (check only) | owner merges T98-35 | Deployed commit equals master; head still 0019; `staff.auto_hire` = `off`. | Todo |
| T98-33 | tester | section 12.2 (appends to the T98-29 report) | T98-32 | Every SL row recorded pass or fail. | Todo |

### 6.4 Retro
| ID | Owner | Files | Depends | Acceptance criteria | Status |
| :--- | :--- | :--- | :--- | :--- | :--- |
| T98-40 | pm | this file | T98-14, T98-33 | Evidence cited per task; open items and learnings listed; Book updates handed to document. | Todo |

## 7 Coverage map
| Item | Tasks | Named criterion |
| :--- | :--- | :--- |
| Goal 1: a specialist in minutes, no human step | T98-22, 23, 25 | SL-1: member usable with no click and no restart, report within 10 minutes plus its run |
| Goal 2: real working instructions | T98-20, 22 | all seven profile fields present; SL-2 |
| Goal 3: work divided, parallel, head combines | T98-25, 26 | combining task `needs` all member tasks; members run at once; SL-3 |
| Goal 4: every result checked from each angle | T98-05, 06, 07 | exact lens set per example; `done` only when all accept |
| Goal 5: owner sees who, why, text; one-press removal | T98-27 | notice content and Remove criteria; SL-4, SL-6 |
| Anti 1: web text writes a permanent member | T98-02, 21, 22, 30 | only three fields reach HR; host check codes; T98-30 injection test |
| Anti 2: unbounded or duplicate staff | T98-21, 22, 28 | caps 3/12/3; "covered" creates nobody |
| Anti 3: member tool its head lacks | T98-23 | tool intersection and deny over the whole list |
| Anti 4: QA always yes, or stuck over style | T98-04, 07, 14 | suggestions only gives `done`; QL-2 planted errors give `must_fix`; QL-3 style only gives `done` |
| Anti 5: card hides check cost | T98-08 | exact low and high range on report and card |
| S-1 asking | T98-24, 25 | who may ask; once per head; 10-minute wait |
| S-2 HR writes | T98-20, 22 | one tool, no web; 2 more tries |
| S-3 host checks and limits | T98-21, 23 | refusal codes; 3000 characters; caps; fixed model |
| S-4 notice | T98-26, 27 | re-send; Founder Remove with confirm; audit |
| S-5 sharing work | T98-25, 26 | planner staff list; head takeover |
| S-6 lenses | T98-04, 05, 06, 07, 09 | flow criteria of T98-07 |
| S-7 cost | T98-08, 25 | range; staffing, profile and lens runs in budget; chat request is ordinary use |
| S-8 idle | T98-28 | 30-day boundary, monthly, nothing auto-removed (fake clock only) |
| S-9 switches | T98-06, 21, 27 | both seed `off`, Founder only, off behaves as today |

Non-goals are held by refusal tests: request tool absent from rounds and member lists (T98-24); `praw` and HQ refused (T98-21); no persona change tool (T98-23); no company write on any member or lens run (T98-06, 23); code tasks get no lens (T98-07 asserts it).

## 8 Automatic-start matrix
Every cell is a named test `test_as<n>_<column>` in T98-10 (AS-3 to AS-5) or T98-29 (the rest); the build task that adds the start writes it red first.

| Test | Start | Build | Cancel | Restart | Cost gate | Orphan |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| K-1 AS-1 | staffing asks, 10-minute wait, then report | T98-25 | `/project cancel` stops asks and no report | resumes without asking a head twice; the 10 minutes do not restart | at budget, ceiling or pause: no ask; plan with current staff | project gone or head removed: ask dropped, no hang |
| K-2 AS-2 | HR profile run and 2 retries | T98-22, 24 | project cancel or switch off: no hire | no second member; tries not reset | project: budget; chat: ceiling and loop pause as ordinary use | asker or department gone: request ends, audited |
| K-3 AS-3 | first lens pass | T98-07 | cancel or skip stops lenses; none starts after | only lenses without a result run again | 100 percent, ceiling, pressure: none starts | replaced version or task: result discarded |
| K-4 AS-4 | next pass after rework | T98-07 | as K-3 | pass number and `lens_returns` kept | as K-3 | task revised away: no pass |
| K-5 AS-5 | retry of a lens that could not run | T98-07, 09 | card closed, no retry | try count kept | gate blocks a retry without using a try | old card press answers "old card" |
| K-6 AS-6 | notice re-send | T98-27 | member removed first: the notice is still sent once, marked removed | unsent notice still sent once | no engine run: assert zero model calls | profile row gone: loop ends, one log line with id |
| K-7 AS-7 | monthly idle post | T98-28 | switch off: spec states if it still posts | one post per month | zero model calls | a fired member is not listed |
| K-8 AS-8 | head takeover of a task | T98-26 | cancelled project: no takeover run | takeover happens once | existing round gate blocks it | head also missing: `praw`; nobody: `stuck` `persona_unavailable` |

## 9 Thai length limits
Each row: Thai text with combining marks at the limit passes; limit plus 1 gives the named code; nothing is cut in silence. T98-01 sets numbers marked "spec".

| Limit | Value | Test in |
| :--- | :--- | :--- |
| Profile | 3000 characters | T98-21 |
| Request: skill, why, first job (each) | spec | T98-24 |
| Member name / alias / role line | 80 / 32 / 300 (today's) | T98-21 |
| Staff list line per member in the prompt | spec | T98-25 |
| Finding: place, problem, method (each); findings per lens | spec | T98-06 |
| All must-fix of one pass into task feedback | 4000 today: every finding keeps place and problem | T98-07 |
| Notice and card versus file | 2000 per Discord message | T98-09, 27 |

## 10 Questions the spec must answer
- Q-1: `rounds._who` excludes only the stored maker. A head who is also the checker and takes over a task would check its own work. Who checks then?
- Q-2: lenses are not personas, but an engine run needs a persona id. Under which identity and which model does a lens run, and how is usage recorded?
- Q-3: S-3's member list does not name `knowledge_write` or `approval_request`, which the hired template and `HIRED_TOOLS` give today, and `HIRED_TOOLS` lacks search and calculation. State the exact member list.
- Q-4: `/project revise` "may staff again" and Make report have no fresh meeting step. Which heads are asked?
- Q-5: more heads ask than the daily cap or the department cap allows: who wins, and what are the others told? What if a department has no head (`none`, new departments)?
- Q-6: confirm "at most 2 lens returns": this plan assumes two reworks and `stuck` on the third objection.
- Q-7: how do findings of 4 lenses fit the 4000-character feedback?
- Q-8: is the tool cut computed at creation only? A later `/persona set` on the head would leave a member with more than its head.
- Q-9: Fahsai disabled: who writes the profile, or does the request end?
- Q-10: how does the host detect personal data, given masking misses Thai ID and email (G2T090-06)?
- Q-11: the number of tries for a lens that cannot run, and what K-7 does when the switch is off.

### Main-thread answers (2026-12-26; the spec works them out, and may object with a reason)
- Q-1: never the maker. Order: the planned checker, the project owner persona, Praw, then any other enabled head; if nobody is left the task is `stuck`.
- Q-2: a lens runs under Praw's id as the technical identity, with a fixed host-set model and its own display name. Usage rows must show which lens ran.
- Q-3: exact list in the spec: reading, search, calculation, own-department knowledge with write, `task_update`, `respond`. No `approval_request`: a member hands questions to its head. Manual `/hire` stays as it is.
- Q-4: the enabled heads that made the first plan's tasks, or took part in the meeting, whichever is recorded. Make report runs the staffing step too.
- Q-5: one place per head first, in meeting order, then the rest. The others are told which limit was reached. A department without a head cannot ask.
- Q-6: yes: two reworks, `stuck` on the third objection.
- Q-7: must-fix findings first, a fair share of the space for each lens, and the full list stored apart from the feedback.
- Q-8: cut again at every load and every tool offer, never only at creation.
- Q-9: the request ends and the asker is told.
- Q-10: a host check for Thai ID, phone, email, card and bank account numbers; refuse on a hit.
- Q-11: 3 tries. With the switch off, tasks already in a lens pass finish it; no new pass starts.

## 11 Owner prerequisites
| ID | Item | Blocks |
| :--- | :--- | :--- |
| O-1 | Design approved (done 2026-12-26) | T98-01 |
| O-2 | Answer any question the sa marks as an owner choice (Q-5, Q-6 likely) | T98-02 |
| O-3 | Merge PR 1, say go for the manual install | T98-13 |
| O-4 | Turn `qa.lenses` on; a test channel and a small budget, agreed in chat only | T98-14 |
| O-5 | Merge PR 2 (this deploys it), then turn `staff.auto_hire` on | T98-32, T98-33 |

## 12 Live test script
Use a test channel and a small budget. Write down what you see next to each row. If a row fails, turn that switch off and stop.

### 12.1 QA lenses
| ID | You do | You should see |
| :--- | :--- | :--- |
| QL-0 | Switch off. Run a small project with one write-up task. | One check, then done, as before. |
| QL-1 | Turn `qa.lenses` on. Run a short meeting, read the report. | A separate "checks" line with a low and a high amount, or "no estimate yet". |
| QL-2 | Approve a task with traps: give a wrong VAT total and ask to cite a source for a claim it does not make. | Facts and Figures raise must-fix with place and how checked; the task comes back once with all of them together. |
| QL-3 | Approve a simple how-to with no numbers. | Facts and User's view run; no return for style; task done. |
| QL-4 | Restart the bot (`/restart`) while checks run. | Checks go on; finished ones are not run again; one result. |
| QL-5 | Cancel a project while checks run. | No new check starts; no result posted afterwards. |
| QL-6 | Look at the spend and the logs. | Checks are inside the project's cost; logs show ids and states, no text. |
| QL-7 | Turn the switch off, run one task. | One check only. |

"Not checked" and its two buttons cannot be forced live; T98-10 covers it with fakes.

### 12.2 Staff
| ID | You do | You should see |
| :--- | :--- | :--- |
| SL-1 | Turn `staff.auto_hire` on. Hold a meeting whose work needs a skill one head lacks. | A notice in the approvals channel within 10 minutes, then the report. No click needed. |
| SL-2 | Open the notice. | Full profile with working method and typical mistakes, who asked, why, web-read mark; no company figures or customer data. |
| SL-3 | Read the report and approve. | Tasks go to the new member; if two members share work, a head task combines them; they run at the same time. |
| SL-4 | In chat, ask that head for the same skill again. | No new member; the existing one is named. |
| SL-5 | In chat, ask Fahsai for a second, different skill for that department. | A second member and a second notice. |
| SL-6 | Press Remove on a member with unfinished work, then confirm. | Member gone; its tasks now belong to the head. |
| SL-7 | A non-Founder presses Remove. | Refused, nothing changes. |
| SL-8 | Turn the switch off, ask a head for a member. | The head says it cannot; existing members still answer. |

Caps and the 30-day idle post are tested with fakes only (T98-21, T98-28).

## 13 Risks
- **Option B (high, accepted by the owner).** A steered run may ask for a wrong member; T98-02, 21, 22, 30 bound what it can be and do.
- **Several runs per task (high).** New states and restart paths in the runner; T98-07 is the largest task. Keep the switch-off path identical.
- **Frozen schema for Part A.** Section 1; a change means 0020 and a second install.
- **0019 changes live tables (high).** Projects are on at the VPS; state and kind lists are CHECKs, so tables are likely rebuilt. Controls: T98-03 live-data fixture, T98-13 precondition and backup.
- **PR 2 auto-deploys.** A fault reaches the VPS at merge; the switch off is the control.
- **Cost.** Up to four extra runs per task and pass. Budget gate, range line, small test budget.
- **Prompt size and speed.** 12 more members in every system prompt; short lines and caps.
- **Memory.** No new process; devops watches it at the live test.
- **Reviewers cannot be proven strict with fakes.** Only QL-2 and QL-3 show judgement.
