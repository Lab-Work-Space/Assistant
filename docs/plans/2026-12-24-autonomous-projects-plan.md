---
title: "TASK-094 plan: autonomous projects (report and approval after every brainstorm, host-side runner)"
status: Merged and installed 2026-12-25; short live rehearsal passed 2026-12-26 (long run and L-2, L-3, L-6 to L-12 not run live)
date: 2026-12-24
task: TASK-094
design: docs/specs/2026-12-24-autonomous-projects-design.md
spec: docs/specs/2026-12-24-autonomous-projects-spec.md (written by T94-01)
branch: feat/task094-projects
---

# TASK-094 Plan

## Contents
- 1 Goal and ship state
- 2 Global constraints (copied from the design)
- 3 Rules
- 4 Pipeline stages 3 to 8
- 5 Waves and parallel lanes
- 6 WBS (6.1 spec, gate and docs; 6.2 build; 6.3 verification; 6.4 Gate 2 and release; 6.5 owner-gated after merge)
- 7 Decision map (D-1 to D-11)
- 8 Test ownership ("Left to the sa spec" tests)
- 9 Held path and the one-PR release
- 10 Owner prerequisites
- 11 Risks
- 12 Live test plan
- 13 Open questions
- 14 Main-thread decisions on the plan

## 1 Goal and ship state
- Goal: every brainstorm that closes normally produces a chaptered report and an approval card. After one Founder approval a host-side runner carries the project to its end (tasks in short engine rounds, independent tasks in parallel, restart-safe), and a Founder is asked only at an outside step, a stuck task, a budget stop or the end.
- **The feature ships with `projects.enabled` seeded OFF.** Off means no report after a brainstorm and no new round; state is kept (D-11). No task in this plan turns it on.
- **One pull request** (branch `feat/task094-projects`). It carries a held path (migration 0018), so after the merge the release is a **manual install on the VPS that needs the owner's separate go-ahead** (section 9). The switch is turned on only after that install, by a Founder, for the live test (section 12).

## 2 Global constraints (from the design)
- One bot process, SQLite, 1 CPU, 3.9 GB RAM. Rounds wait on the network and need no new worker process. No new dependency.
- The repository is public: project text, names and private repository names never go into logs, PRs to this repository or docs. Logs carry ids, states and counts only.
- Existing rules stay: persona tool lists, department scopes, masking, untrusted wrapping, untainted-only code requests.
- Database change by a new migration (0018); a normal deploy cannot carry it.
- Non-goals: sending to customers, paying, publishing or merging without a human; merging the bot's own PRs or touching the self-change tiers (a project never starts a `target="self"` task); more than one code job at a time; replanning by the bot; a web page for projects; replacing `task_create`.
- Anti-goals (failure even if it works): work from text the owner did not see; web, file or meeting text steering a write outside the project; a project burning money in a loop or passing its approved budget; reporting a task done when the criterion is not met; projects making the bot slow to answer people.
- Limits: at most 3 task rounds at once over all projects, at most 2 active projects, at most 20 tasks per plan, at most 20 outside-step cards per project, 12 rounds or 3 no-progress rounds per task, 2 returns from the check, 2 red-CI follow-ups.

## 3 Rules
- `D-n` is a design decision; `§` is the sa spec. Task IDs are `T94-NN`. Tests first (red), then code; each task names its test files.
- Size: S under 1 h, M 1-3 h, L 3-6 h. No task above L.
- Tasks in the same wave never edit the same file. A file edited by several tasks has them in series (dependency column). The owner of each shared file is in section 5.
- Fakes only: no real Discord, Drive, GitHub or model in tests. Only section 12 touches real services.
- Secrets by name only. Project text never in a log line (scan in T94-25).
- The roster: sa, security, document, backend, database, ai-prompt, devops, git, tester. "main thread" where no agent fits.
- This plan changes no generated `_index.md`; the main thread regenerates indexes.

## 4 Pipeline stages
| Stage | Content | Tasks | Gate to leave the stage |
| :--- | :--- | :--- | :--- |
| 2 Plan | this file | PM | the main thread accepts the plan |
| 3 Spec | sa writes the spec and answers every "Left to the sa spec" item | T94-01 | spec covers D-1..D-11 and all 7 items; each item has a section |
| 4 Gate 1 and docs | security reviews the spec; document writes official docs from it | T94-02, T94-03 | Gate 1 APPROVED or CONDITIONAL_APPROVE with conditions copied into section 7 of the spec; no High open |
| 5 Build | backend, database, ai-prompt build in waves (section 5) | T94-04..T94-24 | each task's tests green, DoD cited |
| 6 Test | tester runs the eight acceptance scenarios, scans and the regression | T94-25, T94-26 | no Critical or High defect open; full suite green |
| 7 Gate 2, CI, PR | security audits code; document updates Book and Changelog; devops checks CI and the held path; git opens ONE PR | T94-27..T94-30 | Gate 2 APPROVED or CONDITIONAL with conditions closed; CI green; PR open, not merged by the bot |
| 8 Retro and sign-off | PM DoD sign-off, learnings, Book | T94-31 | evidence for every task; open items listed |
| after merge | manual VPS install (owner go-ahead), live test (owner turns the switch on) | T94-32, T94-33 | owner words |

## 5 Waves and parallel lanes
Shared-file owners (a file appears in one task per wave; later tasks wait for it):
- `core/agents/engine.py`, `core/tools_builtin/service.py`: T94-13 only.
- `core/mcp/gateway.py`: T94-12 (Google Doc write), then T94-16 (project call replay). Serial.
- `core/code/service.py`: T94-17 only.
- `core/tasks/brainstorm.py`: T94-21 only.
- `core/settings/service.py`, `core/interfaces.py`, `core/budget/loop.py`: T94-05 only.
- `core/discord/commands.py`: T94-24 only (late-import registration and the `setting_set` branch).
- `core/extensions.py`: T94-22 only.

| Wave | Tasks (run in parallel inside a wave) | Starts after |
| :--- | :--- | :--- |
| 1 foundations | T94-04, T94-05, T94-06, T94-07, T94-08 | spec and Gate 1 |
| 2 state, render, cost, Drive | T94-09, T94-10, T94-11, T94-12 | wave 1 (see dependency column) |
| 3 tool, report job, code entry, closing | T94-13, T94-14, T94-17, T94-20 | wave 2 (see dependency column) |
| 4 rounds, outside steps, code watch, brainstorm hook | T94-15, T94-16, T94-18, T94-21 | wave 3 (see dependency column) |
| 5 runner | T94-19 | wave 4 |
| 6 Discord (serial) | T94-23, then T94-24 | T94-19 |
| 7 wiring | T94-22 | T94-24 |
| 8 verification | T94-25, then T94-26 | wave 7 |
| 9 Gate 2, docs, CI, PR | T94-27, then T94-28 and T94-29 (parallel), then T94-30 | T94-26 |

New package: `core/projects/` (plan, notes, repo, render, cost, report, closing, rounds, outside, codewatch, runner, ext). Tests live under `tests/projects/` (new) unless a task names another path.

## 6 WBS

### 6.1 Spec, Gate 1 and docs
| ID | Owner | Files | Depends | Acceptance criteria |
| :--- | :--- | :--- | :--- | :--- |
| T94-01 | sa | `docs/specs/2026-12-24-autonomous-projects-spec.md` | none | Spec has a Contents and a section per D-1..D-11. It decides each "Left to the sa spec" item: (a) tables, indexes, retention, per-project cost recording and sum; (b) plan JSON schema, exact card and message texts in Thai and English, error codes; (c) the near-identical note rule and its relation to the loop guard repeat rule; (d) trust state of rounds and how `project_step` results are marked; (e) how the host writes a Google Doc (extend `drive_host` or convert an upload); (f) how card outcomes return to the waiting task, and whether project cards are a new approval kind (rebuild of `approvals`, as migration 0010 did) or an own table (PM recommends an own table to avoid rebuilding `approvals`); (g) the eight tests of section 8 as numbered test cases. It also fixes: which gateway call replays as Praw, which file holds the `url_not_in_chat` rule change (expected `core/tools_builtin/service.py`), and the per-task thread behaviour. Each interface line names the task that builds it. |
| T94-02 | security | `docs/security/2026-12-24-gate1-task094-projects.md` | T94-01 | Verdict recorded. Reviews at least: D-5 web pages (URLs from the approved text and own searches), D-6 narrowing of RT-B-02 (a tainted run may ask, never write), D-7 goal text built from earlier results, trust marking of rounds, `/project revise` closing cards, Praw as the actor for outside steps, host-written Google Docs, log content. Conditions are numbered `G1T094-NN` and mapped to tasks and tests in the spec. No High open at approval. |
| T94-03 | document | `docs/helper/projects.md` (new owner guide, draft) | T94-01 | Guide has a Contents; covers what the report chapters are, the card buttons, the commands, what waits for the owner, the manual install and the switch, from the spec only. Finalised in T94-28. No private names or ids. |

### 6.2 Build
Every task lists its test files; tests are written red first.

| ID | Owner | Files | Depends | Acceptance criteria |
| :--- | :--- | :--- | :--- | :--- |
| T94-04 (S/M) | database | `core/migration/versions/0018_projects.sql` (held), `tests/test_migration_0018.py`, table-count edits in the earlier migration tests that pin a count (builder greps `n7 +`, `n10 +`, `n13 +`, `n14 +` and the 0017 test) | T94-01 | SQL equals the spec block. Tables for projects, project versions (frozen rows), tasks, task dependencies, rounds (run id to project, for cost), outside-step calls and project cards (names from the spec); `PRAGMA integrity_check` ok and `foreign_key_check` empty; every CHECK refuses a bad row (parametrized: state names of D-4, more than 20 tasks per version, a second frozen version, a cycle is NOT a SQL check); a 0017 database upgrades with old data intact; rerun is a no-op; rollback SQL is written in the spec and tested on a copy. |
| T94-05 (M) | backend | `core/settings/service.py`, `core/interfaces.py`, `core/budget/loop.py`, `tests/test_settings_projects.py`, `tests/budget/test_loop_pressure.py` | T94-01 | Seeds: `projects.enabled` off, `projects.default_budget_usd` 20 (integer, bounded, below the daily ceiling check is advisory only), round and project limits only if the spec makes them settings. `Trigger` gains `project_report` and `project_task` (and `project_check` if the spec splits it); `AppContext.projects` slot. `LoopGuard` gains a read-only pressure accessor: true when spend in the last 10 minutes is above half of its limit; the trip rules are unchanged (existing loop tests pass untouched). `_TOOL_SEEDS` count unchanged. Switch seeded off on a fresh database. |
| T94-06 (M) | backend | `core/projects/plan.py`, `tests/projects/test_plan.py` | T94-01 | Pure validation of the plan JSON: refuses an unknown persona, a cycle, a task without a done-criterion, more than 20 tasks, a dependency on a missing id, a `code` task without one repository, a plan whose check persona equals the maker for the owner persona; returns error text the model can read; a valid plan passes; ordering helper returns tasks whose dependencies are done. No I/O. |
| T94-07 (S/M) | ai-prompt | `prompts/_system/project-report.md`, `prompts/_system/project-round.md`, `prompts/_system/project-check.md`, `prompts/_system/project-closing.md`, `tests/test_project_prompts.py` | T94-01 | Texts equal the spec blocks. The report prompt forbids invented figures and puts unsettled facts in chapter 8; the round prompt states the one-call rule for `project_step`, wraps earlier results as untrusted and names the allowed tools; none mentions a person id or a project name; existing `tests/test_overlay_prompt.py` pins pass. |
| T94-08 (S) | backend | `core/projects/notes.py`, `tests/projects/test_notes.py` | T94-01 | Pure functions: near-identical note test (the spec rule), no-progress counter (3 rounds in a row with no new result text and a near-identical note, or 12 rounds in total gives stuck). Fixtures: identical, slightly changed, different, empty notes; boundary at 3 and 12. |
| T94-09 (L) | backend | `core/projects/repo.py`, `tests/projects/test_repo.py` | T94-04, T94-06 | CAS transitions for all project states and task states of D-4 (illegal moves refused); freezing a version copies the plan into rows and later edits change nothing; a new version replaces a waiting card; `done` tasks keep results across a revise and others are replaced; `finished` only when every task is `done` or `skipped`; skipping a task skips its dependents; a double approve changes state once; restart recovery query lists rounds cut off, with their last saved note. |
| T94-10 (M) | backend | `core/projects/render.py`, `tests/projects/test_render.py` | T94-06 | Renders the ten chapters in the order of D-2 in the language of the topic; chapters 4, 5 and 6 come from the plan data only (a test changes the data and the chapters change; a test with a model-written free text for chapters 4-6 proves it is ignored); first page says edits to the document change nothing after approval; the estimate is made by the host from counts and past averages, and with no past data the report says "no estimate yet", never a made-up figure. |
| T94-11 (M) | backend | `core/projects/cost.py`, `tests/projects/test_cost.py` | T94-04, T94-05 | Per-project cost is the sum of usage rows of the project's runs (report, rounds, checks, code jobs); notices at 80 percent once and 100 percent once; at 100 percent no new round is allowed; `can_start_round()` is false when the daily ceiling is reached, when the loop guard pressure is on, or when the loop guard is paused; a running round is not cut; spend already made counts toward the budget of a revised version. Budget source: the owner's USD from Ask for changes, else the setting. |
| T94-12 (M) | backend | `core/mcp/gateway.py`, `tests/mcp/test_drive_host_doc.py` | T94-01 | Host-only entry writes a Google Doc into the project's own folder under the Founder library root (title, body, folder key; no model-facing ToolSpec; not reachable from any persona tool list: source pin). Result documents and the two reports use it. Drive failure returns a token the caller turns into a file in the thread. Existing `drive_host` tests and the tool pins unchanged. |
| T94-13 (L) | backend | `core/agent_tools/project.py` (new), `core/agents/engine.py`, `core/tools_builtin/service.py`, `tests/projects/test_step_tool.py`, `tests/test_agent_engine.py` (pins) | T94-05, T94-09 | `project_step` accepts `continue`, `done`, `need_owner` and a proposed outside call; a round without the call counts as `continue`. A `project_task` request is offered only the persona's reading, search, knowledge and calculation tools: `task_create`, `brainstorm_start`, `code_task`, `artifact_request`, `reminder` and every write tool are absent (parametrized over the whole tool list; a source pin). The web rule: a round may open URLs in the approved task text and URLs its own searches returned, never URLs found inside pages; existing `url_not_in_chat` tests unchanged. Round trust state as the spec decides; a round that read outside content stays unable to write. Loop guard behaviour for the new triggers as the spec decides, with a test. Existing engine tool-list pins pass. |
| T94-14 (L) | backend | `core/projects/report.py`, `tests/projects/test_report.py` | T94-06, T94-07, T94-10, T94-12 | After a summary the host asks the meeting owner's persona for the structured plan, validates it (T94-06), gives the error text and two more tries, then sets `report_failed` and posts that in the thread; renders (T94-10), saves the Google Doc (T94-12) or posts a file when Drive is down; a plan with no tasks gives a report with no approve button; a new version is made from the old one plus the owner's words; a waiting card is replaced. Fake engine and fake Drive. |
| T94-17 (M) | backend | `core/code/service.py`, `tests/code/test_project_code.py` | T94-09 | New host-only entry (as `start_grow` is) that starts a code task as Praw with the frozen text as its goal; not reachable from a ToolSpec (source pin like the TASK-089 pins); refuses `target="self"`; refuses a tainted or non-project origin; accepts only Praw or DEV as maker; builds the longer goal from earlier results and returns it for a card instead of starting when results are included; repository-target behaviour of `request` is unchanged (existing code tests pass). |
| T94-20 (M) | backend | `core/projects/closing.py`, `tests/projects/test_closing.py` | T94-09, T94-10, T94-12 | When the last task is `done` or `skipped` the owner persona writes the result report: deliverables with links, done-criteria met, skipped tasks with the reason, actual against planned cost, what is left for a human; saved next to the first report and posted; project becomes `finished`; run twice gives one report. |
| T94-15 (L) | backend | `core/projects/rounds.py`, `tests/projects/test_rounds.py` | T94-07, T94-08, T94-09, T94-11, T94-13 | One round = one engine run (`project_task`) with frozen text, criterion, the persona's last note and wrapped results of dependencies; the host saves the result text as a document; the check round (the owner persona, or the named other persona when the owner made it) accepts or returns with reasons; after 2 returns, `stuck`; 3 no-progress rounds or 12 rounds give `stuck` with the reason; Try again (with a hint), Skip (dependents skipped) and Cancel are service functions here. A round does nothing when `can_start_round()` is false. |
| T94-16 (L) | backend | `core/projects/outside.py`, `core/mcp/gateway.py`, `tests/projects/test_outside.py` | T94-12, T94-09, T94-13 | A proposed call is checked against the tool policy (`settings`, `payment`, `blocked` classes refused); a card with the full arguments (as a file when long) goes to a Founder; only that task waits. Approve makes exactly that call as Praw, audit row and card name the asking persona, no department scope opened; the host checks the call again at the click. Reject with a reason gives one more round; a second rejection makes the task `stuck`. These cards do not expire and do not use the persona's daily quota; at most 20 per project; the card says when the request came from a run that read outside content. A tainted round can ask but a direct write attempt is still refused. Steps no tool can do become an owner step with a Done button. `need_owner` questions: one post, one answer, the task continues. |
| T94-18 (M) | backend | `core/projects/codewatch.py`, `tests/projects/test_codewatch.py` | T94-17 | A code task is `done` when its PR is merged by a human, until then `waiting_owner`; red CI is followed up at most twice, then `stuck`; a PR closed without merge gives `stuck`; code tasks of one repository run one after the other, each after the previous merge; works on company repositories (fake GitHub client); does not touch the bot's own repository watcher; cancel stops a running code job; open PRs stay and are listed. |
| T94-21 (M) | backend | `core/tasks/brainstorm.py`, `tests/projects/test_brainstorm_hook.py`, `tests/test_brainstorm.py` (existing pins) | T94-14 | After the summary of a brainstorm that closed by `owner_ended`, `turn_limit` or `/huddle end` the hook asks `ctx.projects` for the report, only when `projects.enabled` is on and `ctx.projects` is set; an `error`, `restart`, global-pause or cancel close makes no report and the closing post gets a Founder-only Make report button; a continued brainstorm that closes again makes a new version of the thread's report; an already running project handles it like `/project revise`; the hook never raises into the closing path (a failing hook leaves the summary posted). With the switch off the brainstorm behaves exactly as today (existing brainstorm tests pass unchanged). |
| T94-19 (L) | backend | `core/projects/runner.py`, `tests/projects/test_runner.py` | T94-15, T94-16, T94-18, T94-20, T94-21 | In-process loop like `GrowRunner`: picks ready tasks, at most 3 rounds over all projects and 2 active projects, a third approved project waits; independent tasks run at the same time and a task waiting for the owner never holds back a task that does not depend on it; after a restart every state recovers (a cut-off round runs again from the last note; `reporting` resumes or fails cleanly); `finished` detection; when nothing can move, the project stays `active` and one message lists exactly what is needed, repeated once a day; one reminder 24 h after an unapproved card; pause lets running rounds end and starts none; cancel; money gating from T94-11; the 40 s drain covers a nearly finished round and deploys do not wait for projects; with `projects.enabled` off no new round starts and state is kept; with the tables absent and the switch off, startup runs no project query. |
| T94-23 (L) | backend | `core/discord/project_cards.py`, `tests/discord/test_project_cards.py` | T94-14, T94-16, T94-19 | Report card (topic, task count, budget, outside steps, link, version, hash) with Approve, Ask for changes (form: what to change and USD) and Cancel; Founder-only checked with `is_owner` at click time; a double click on Approve acts once; a card of an older version or a replaced card answers "old card" and does nothing; the status card is edited in place (task states, cost, what waits); new messages only for approval needed, owner needed, stuck, budget, finished; stuck card with Try again, Skip, Cancel project; budget card with Add budget and Cancel project; owner-step Done button; one thread per task; texts from the spec in Thai and English; no project text in logs. |
| T94-24 (M) | backend | `core/discord/project_commands.py`, `core/discord/commands.py`, `core/projects/revise.py`, `tests/discord/test_project_commands.py` | T94-23 | `/project list`, `show`, `revise`, `pause`, `resume`, `cancel` (Founder only, denials logged by reason); `revise` pauses, makes a new version, the same card, **Keep the old plan** resumes unchanged, replaced tasks' owner cards close, open PRs stay and are listed, nothing runs until approval; `setting_set` refuses turning `projects.enabled` on by a non-Founder (token as in the `growth.self_grow.enabled` branch) and refuses it while the schema has no 0018 tables; `ctx.projects` is None gives the spec's "not available" reply. |
| T94-22 (M) | backend | `core/projects/ext.py`, `core/extensions.py`, `tests/projects/test_ext.py`, existing order pins (`tests/code/test_code_ext.py`, `tests/reminders/test_misc.py`, builder greps for the current lines) | T94-24 | `ctx.projects` is set; the runner starts after the approvals recover only on the Discord surface; a refusal (bad settings) sets `ctx.projects = None` and logs ERROR with ids only; init twice does not double-hook; extension order pins pass; the extension is not REQUIRED. |

### 6.3 Verification
| ID | Owner | Files | Depends | Acceptance criteria |
| :--- | :--- | :--- | :--- | :--- |
| T94-25 (L) | tester | `tests/projects/test_acceptance.py`, `tests/projects/test_scans.py` | T94-22 | The eight scenarios of section 8 pass end to end with fakes and a fake clock. Scans: no project text in any log call of `core/projects/` (raw-source pin and a caplog run); `start_project_code`-style host entries are reachable from no ToolSpec; the round tool list pin; `settings.set(` for `projects.*` only in the allowed place. A scan that finds a defect goes to backend. |
| T94-26 (S/M) | tester | none (report) | T94-25 | Full `pytest` green with counts; the existing-assertion list is run by name (table counts, engine tool-list pins, extension order pins, brainstorm tests, loop tests, drive_host tests); repo-target code tasks unchanged; docs index test passes; each task's tests exist and ran (cite the pytest line). A skipped or missing test is a DoD miss. |

### 6.4 Gate 2, docs, CI, PR
| ID | Owner | Files | Depends | Acceptance criteria |
| :--- | :--- | :--- | :--- | :--- |
| T94-27 | security | `docs/security/2026-12-24-gate2-task094-projects.md` | T94-26 | Checks every Gate 1 condition against code and a test line; money limits, the narrowed RT-B-02 path, no write from a tainted round, Praw-as-actor audit, log content, switch off by default; verdict Approved or Conditional with a list; no High open before release. |
| T94-28 | document | `docs/helper/projects.md`, `docs/helper/setup.md` (install and enable steps), `CHANGELOG.md`, Book pointers | T94-27 | Guide finalised; setup has the manual install steps and the enable order; Changelog Unreleased entry lists the feature as off by default; every doc line is traced to a passing test or a spec section; BOOK_UPDATES listed. |
| T94-29 | devops | none (report) | T94-26 | CI is green on the branch; the migration is confirmed a held path that autodeploy will not apply; confirmed that merged code runs safely on a schema without 0018 while the switch is off (T94-19, T94-22 acceptance cited); memory check noted (no new worker process); rollback SQL reachable. |
| T94-30 | git | the branch `feat/task094-projects` | T94-27, T94-28, T94-29 | One branch, one PR to master; commits without attribution lines or links; no secrets or private names in the diff; PR text says the feature is off and the migration needs a manual install; the PR is not merged by an agent. |

### 6.5 Retro and owner-gated work
| ID | Owner | Task | Depends | Acceptance criteria |
| :--- | :--- | :--- | :--- | :--- |
| T94-31 | pm | DoD sign-off and retro | T94-30 | Evidence cited from every agent; open items and learnings listed; Book updates handed to document. |
| T94-32 | devops | Manual install on the VPS (migration 0018, restart) | owner go-ahead, PR merged | **Runs only after the owner says go.** Backup taken first; migration applied; head is 0018; bot healthy; `projects.enabled` still off; rollback ready. Evidence: command output lines without secrets. |
| T94-33 | tester | Live test (section 12) | T94-32, owner turns the switch on | Section 12 table filled with results. |

## 7 Decision map
| Decision | Tasks | Main tests |
| :--- | :--- | :--- |
| D-1 starting | T94-21, T94-14, T94-24 (revise of a running project) | hook only after a normal close; Make report button; no tasks gives no approve; continued thread makes a new version |
| D-2 the report | T94-06, T94-07, T94-10, T94-12, T94-14 | chapters 4-6 from plan data; 2 retries then `report_failed`; Drive down gives a file |
| D-3 approval gate | T94-09, T94-14, T94-23, T94-24 | freeze; double click; old card; revise; Keep the old plan; one reminder after 24 h (T94-19) |
| D-4 runner | T94-04, T94-09, T94-19 | 3 rounds, 2 projects, restart in each state, nothing-can-move message |
| D-5 one task | T94-08, T94-13, T94-15, T94-07 | one-call rule, tool whitelist, web URL rule, check round, no-progress |
| D-6 outside steps | T94-16, T94-13 | card with full arguments, Praw replay, reject once, 20 cap, tainted run asks only |
| D-7 code tasks | T94-17, T94-18 | no ToolSpec path, merge by a human, 2 CI follow-ups, serial per repository, cancel during a code job |
| D-8 money | T94-05, T94-11, T94-19 | 80 and 100 percent, ceiling, pressure, running round ends |
| D-9 closing | T94-20 | result report once, links, planned against actual |
| D-10 Discord | T94-23, T94-24 | status card edit in place, command permissions, one thread per task |
| D-11 switches | T94-05, T94-19, T94-21, T94-22, T94-24 | seed off; off means no report and no round; Founder-only enable; no query without tables |

## 8 Test ownership (design "Left to the sa spec")
| Test | Primary owner | Also |
| :--- | :--- | :--- |
| Restart in each state (every project and task state of D-4) | T94-25 (parametrized, fake clock) | T94-09 recovery query, T94-19 startup |
| Two projects at once (concurrency 3 rounds, 2 projects, third waits) | T94-25 | T94-19 unit |
| Budget stop (80, 100 percent, ceiling, pressure) | T94-11 unit | T94-25 end to end |
| Double click on Approve | T94-23 | T94-09 (CAS) |
| An old card (older version, replaced, after revise) | T94-23 | T94-24 |
| A plan with a cycle (and the other refusals) | T94-06 | T94-14 (two retries, `report_failed`) |
| A tainted round that tries to write | T94-13 (tool list and refusal) | T94-16 (asks only), T94-25 source pin |
| Cancel during a code job | T94-18 unit | T94-19, T94-25 |

## 9 Held path and the one-PR release
- The only held path is `core/migration/versions/0018_projects.sql` (T94-04). Autodeploy ships everything else after a merge; the held path needs a human install.
- As built: auto-deploy holds the whole commit range because of 0018, and the bot refuses to start on another schema (`schema_not_head`), so the code never meets the old schema and `setting_set` needs no check of its own. The text below is the original plan.
- Because it is one PR, merged code reaches the VPS before the migration. Safety is built into the tasks: with `projects.enabled` off and no 0018 tables, startup, the brainstorm hook and the runner run no project query (T94-19, T94-21, T94-22), and `setting_set` refuses the switch until the schema is at 0018 (T94-24). Devops proves it in T94-29.
- Release order after the merge: owner go-ahead, then T94-32 (backup, migration at restart, verify head 0018, switch still off), then the owner turns the switch on for the live test.
- Rollback: the spec's rollback SQL (bot stopped) or the pre-install backup.

## 10 Owner prerequisites
| ID | Item | Blocks |
| :--- | :--- | :--- |
| O-1 | Read and approve the design (done 2026-12-24) | T94-01 |
| O-2 | Say go for the manual install after the PR is merged | T94-32 |
| O-3 | A Founder turns `projects.enabled` on after the install | T94-33 |
| O-4 | A test Drive folder under the Founder library root and a test channel for the live test; a small budget (for example $2 default for the test) | T94-33 |
| O-5 | Confirm that outside steps run as Praw and that only Praw can write today (design D-6) | T94-16 |

## 11 Risks
- **Schema ahead of code (high).** One PR with a held migration: merged code meets the old schema. Mitigated in section 9; test it explicitly.
- **Cards decision.** Reusing the approval service may need a rebuild of `approvals` (CHECK on `kind`), like 0010. Spec item (f) decides; the plan prefers an own table. If the rebuild is chosen, T94-04 also edits the approvals tests and T94-16 edits `core/approvals/service.py` (serial after T94-12 and T94-16 files; flag to PM).
- **Engine and loop guard interplay.** New triggers can trip the repeat rule or the global pause. T94-05 and T94-13 test it; the 10-minute spend pressure check keeps projects from setting the guard off.
- **`core/mcp/gateway.py` and `core/code/service.py` are hot files** (many past tasks). Keep each change small; a rebase conflict is possible if another PR touches them (the repository's own self-grow loop may open PRs).
- **Prompt injection** through task results used as input to later rounds, and through goal text built from earlier results. Wrapping as untrusted (T94-07, T94-15) and the card before a pushed goal (T94-17) are the controls; Gate 1 reviews both.
- **Cost.** A bug in the round gate can burn money. T94-11 tests the 100 percent stop and the guard; live test L-7 uses a very small budget.
- **Memory (3.9 GB host).** No new process, but 3 rounds plus a code job at once; devops notes the check in T94-29.
- **Code task follow-up on company repositories is new work** (design D-7); it is the largest unknown, in T94-18.
- **Size.** 21 build tasks in one PR; keep commits small per task so review is possible.
- Existing live residuals (the self-change items still open in the TASK-089 sign-off) are unchanged and not part of this plan.

## 12 Live test plan
Preconditions: T94-32 done, the owner has turned `projects.enabled` on, test folder and channel ready (O-4), budget about $2. Run by the tester with the owner reading the cards. Record results in the report, not here.

| ID | Step | Expected result |
| :--- | :--- | :--- |
| L-0 | With the switch off, run a short brainstorm to the end | No report, no card; behaviour as today |
| L-1 | Switch on. Run a small brainstorm (for example a one-page how-to with 3 tasks: one research with a web page, one write-up, one that depends on both) and let it close by itself | Summary, then the report and card appear with no extra command; the Google Doc has ten chapters; chapters 4-6 match the card; nothing has started |
| L-2 | Press Ask for changes with a new budget of $1 | New version, new card, the old card's buttons do nothing |
| L-3 | A non-Founder presses Approve | Refused, no state change |
| L-4 | A Founder presses Approve twice quickly | One approval; tasks start; the status card appears and is edited in place |
| L-5 | Watch the independent tasks | The two independent tasks run at the same time; the third starts only after both |
| L-6 | Restart the bot (`/restart`) while a round runs | After restart the project continues from its last note; no duplicate result |
| L-7 | Add a task whose criterion cannot be met (or lower the budget to a few cents) | Task becomes `stuck` with a reason and three buttons, or the 100 percent notice with Add budget and Cancel; no new round starts past the limit |
| L-8 | Outside step: a task that proposes a write to a test company system | Card with the full arguments; only that task waits, others go on; Approve makes exactly that call as Praw; the audit names the asking persona; a reject gives one more round |
| L-9 | `/project pause`, then `/project resume`, then `/project show` | Running rounds finish, none start while paused, resume continues; show lists tasks, cost and what waits |
| L-10 | `/project revise` with new words | Project pauses, a new version and card appear, done tasks keep their results, Keep the old plan resumes unchanged |
| L-11 | A code task on a test repository (only if the owner agrees) | The PR opens; the task is `waiting_owner` until a human merges; red CI gets at most two follow-ups |
| L-12 | `/project cancel` during a round | Rounds stop, a running code job stops, documents and PRs stay |
| L-13 | Let a project finish | Result report with links, criteria met, skipped items and planned against actual cost, saved next to the first report and posted; project `finished` |
| L-14 | Turn the switch off | No new round; state kept; turning on again resumes |
| L-15 | Look at the bot logs for the test run | Ids, states and counts only; no project text |

## 13 Open questions
1. Project cards: own table or a new approval kind (spec item (f))? The plan prefers an own table; the choice moves one file in T94-04 and T94-16.
2. Is the Google Doc written by extending `drive_host` or by converting an uploaded file (spec item (e))? Either way the only edited file is `core/mcp/gateway.py` (T94-12).
3. Should `project_task` count as an agent trigger in `AGENT_TRIGGERS` (loop guard repeat rule)? The spec must decide; T94-05 and T94-13 test the result.
4. Where is the test budget and test channel for the live test (O-4)? Owner to name them outside this public repository.

## 14 Main-thread decisions on the plan (2026-12-24)
These win over earlier sections where they differ.
- Auto-deploy holds the **whole** commit range when it contains a held path (`deploy/autodeploy.py`), so code never runs before migration 0018. The "no project query while the 0018 tables are missing" requirement and its tests are dropped from T94-19, T94-21, T94-22, T94-24 and T94-29. One release, one manual install.
- Project cards use their **own table and handlers**, not a new `approvals` kind: no expiry, no quota, other buttons.
- Google Docs are written by a host-only entry in the gateway next to `drive_host`.
- `project_task` is not a member of the loop guard's `AGENT_TRIGGERS` for the repeat rule (the runner has its own no-progress rule), but the global pause must still stop project rounds. The spec states how.
- The test folder, channel and budget of the live test are agreed with the owner in chat, never written here.
- The spec's §1.2 wins over the file lists in section 6: `core/projects/revise.py` and the `core/tools_builtin/service.py` edit are dropped; `core/projects/service.py` (T94-09), `core/projects/docs.py` (T94-14), `core/mcp/project_call.py` (T94-16), the search and link tools (T94-13), `buttons.py` and `approver.py` (T94-23) are added. T94-20 starts after T94-14.
