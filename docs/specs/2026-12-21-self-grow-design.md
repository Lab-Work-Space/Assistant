# Self-grow loop — design (TASK-089)

Owner request 2026-12-21 (translated): the bot (1) builds the tools it needs when it has none, (2) develops and fixes its own code, (3) grows and works on its own. Owner decisions on 2026-12-21: the bot may **start** self-changes itself within the scope below, and detection uses agent reports (`gap_report`) plus system signals (approach A). This design builds on the TASK-088 self-change pipeline (`docs/specs/2026-12-20-self-change-design.md`, spec `docs/specs/2026-12-20-self-change-spec.md`) and narrows one of its owner decisions (D-1 below).

## Contents
- Facts · Intent · Goals / non-goals / anti-goals · Approaches · Decisions (D-1 who may start, D-2 gap records, D-3 system signals, D-4 the grow run, D-5 what the run may change, D-6 closing the loop, D-7 Discord, D-8 switches and limits) · Constraints · Owner prerequisites · Left to the sa spec

## Facts (2026-12-21)
- TASK-088 is built on branch `self-change-design` (Gate 2 CONDITIONAL_APPROVE, `docs/security/2026-12-21-gate2-task088-self-change.md` §11.9), not yet released. Switches `code.self_enabled` and `tools.self.enabled` ship off and wait for owner items O-1..O-6 and probes.
- A self-change today starts only from a code task with `target="self"`, and `CodeService.request` refuses unless the persona is Praw, `ctx.trigger == "human_message"`, the human is a Founder (`is_owner`) and the run is not tainted (spec §3.1 steps 1, 6, 6a; G1T088-01).
- Tiers are decided on GitHub by the classifier from the real diff (spec §5.6, §5.7). Only the self-tool zone `tools/self/<name>/` (sandboxed, `class="read"`, no hosts, no secrets, no network) can be **auto** tier; everything else is **founder** tier and needs a Founder approval on GitHub (CODEOWNERS plus `require_code_owner_review`).
- Self tools are discovered once at bot start (spec §3.6, no hot reload), Linux only. Auto-deploy restarts the bot after a merged, green `master` commit, so a merged self tool is live after the next deploy.
- Limits already in TASK-088 (spec §3.7): at most 3 open self tasks (`self_limit_open`), at most 10 new self tasks per day (`self_limit_day`).
- The growth module already runs a model after each finished task to propose lessons (`core/growth/lessons.py` `after_task`, cheap model, per-day cap, HQ card). Its shape (fire-and-forget hook, cap, untrusted wrapping) is the model for gap capture.
- Runs carry `ctx.tainted` (true once any tool result outside the `UNTAINTED` set in `core/agents/engine.py:25` entered the run).
- Run triggers today: `human_message`, `task_assigned`, `brainstorm_turn`, `brainstorm_summary`, `approval_decided`, `voice_note`, `approval_review` (`core/interfaces.py:11`).

## Intent
When someone asks the team for something it cannot do, the team notices, records it, and closes the gap by itself when that is safe: it writes the missing sandboxed tool, gets it merged and deployed without waiting for anyone, and tells the person who asked. When the gap needs a change to the bot's core (a bug, a tool that needs network or a secret), the bot prepares the PR itself and a Founder only reviews and merges it. The owner should not have to collect "what's missing" by hand.

## Goals
- Every persona can record a capability gap with one tool call, `gap_report`, whenever it has to answer that it cannot do something.
- Repeated tool failures and ERROR log events are recorded as gaps automatically (no model).
- A scheduled **grow run** (Praw, new trigger `self_grow`) picks the gaps worth closing and starts self-change tasks without a human message.
- Gaps closed by a self tool ship end to end without a human (auto tier). Gaps that need core changes end as a founder-tier PR opened by the bot.
- The person who asked is told in the original thread when the new capability is live.
- The Founder can see, build or dismiss gaps from Discord, and stop the loop with one switch.

## Non-goals
- Changing the classifier, tiers, CODEOWNERS, rulesets, workflows, deploy units or tokens (unchanged from TASK-088; the bot can never touch them).
- Building a tool inside the same turn as the request (the user gets an honest "not yet" and a later follow-up; a build takes CI + merge + deploy).
- Self tools with network, secrets or write effects in the auto tier (they stay founder tier).
- A model reading every finished task to look for gaps (approach B, rejected).
- New provider spend controls beyond the existing loop guard and usage budget.

## Anti-goals (failure even if it works)
- Text from the web, a file, Drive or any tainted run steers what the bot builds.
- The bot loops: builds, fails, rebuilds the same gap all day, or floods HQ and GitHub with PRs.
- A self-started PR reaches master without passing the same classifier and CI as a Founder-started one.
- The bot edits its own guardrails (this design, the grow run's prompt, the gap tables, limits or switches) through a self-started task without a Founder review.
- Gap records leak personal data into a public PR (the repo is public).

## Approaches
- **A. Agent report (`gap_report`) + system signals — chosen by the owner.** Agents call `gap_report` when they cannot do a task; tool failures and ERROR log events are recorded without a model. Cheap (cost only when something happens), gives a buildable description for new tools (goal 1) and a source for core fixes (goal 2). Weak point: a model that does not call the tool misses a gap; mitigated by the prompt rule in D-2.
- **B. After-task review by a cheap model** (like lessons). Catches gaps the agent did not notice, but costs tokens on every task, is noisier, and most inputs are tainted so they could never self-start. Rejected.
- **C. System signals only.** Free, but knows nothing about what users wanted, so it can fix bugs but never design a new tool. Rejected as the only source; kept as part of A.

## Decisions

### D-1. Who may start a self-change (narrows TASK-088 spec §3.1 step 6)
- Today: only a Founder's human message. New: also a **grow run** (`trigger == "self_grow"`), and a Founder's `/gap build` button or command (D-7).
- A grow run may start a self task only when all hold:
  - `growth.self_grow.enabled` is on (seeds off), and `code.self_enabled` is on;
  - the run is not tainted (G1T088-01 stays: a tainted run never starts or follows up a self task);
  - every gap it cites is an untainted gap (D-2), by id;
  - the limits in D-8 allow it.
- The grow run has no human actor. The audit row records actor `agent:praw` and origin `self_grow` with the cited gap ids.
- A Founder `/gap build` counts as a Founder request (same as a human message today) and may cite one gap, tainted or not. The host builds the goal text from the gap, shows it on a confirm card, and on confirm calls `CodeService` directly with exactly that text (no model run chooses the goal). A row started from a tainted gap is tainted, so its PR is founder tier (the Discord confirm does not replace the GitHub review). (Builder check, main-thread call.)
- Follow-ups: a grow run may send **one** automatic follow-up on a self task it started itself (red CI or a worker failure, read from fixed server text), and that follow-up counts as an attempt (D-6). Review comments on a founder-tier PR are followed up only by a Founder, as today. (Builder check, main-thread call.)
- **Who can lead to an auto-tier merge (owner decision 2026-12-21):** a gap group may lead to an auto-tier merge with no human only when its eligible reports come from **2 or more different people**, or from **a Founder**, or it is a D-3 system signal. A group backed by a single non-Founder person is still built, but the host writes `taint=tainted` in the PR-body marker (TASK-088 spec §5.5), so the classifier makes it founder tier and it waits for a Founder on GitHub. The gap row keeps the requester's Discord id and an `is_founder` flag (checked with `is_owner` when the gap is recorded) for this count; both stay in the DB only.

### D-2. Gap records (`gap_report` tool, new table)
- New agent tool `gap_report`, offered to every persona (not catalog-only), args:
  - `kind`: `tool` (a capability is missing), `bug` (something that should work failed), `access` (it needs a permission, account or secret the team does not have);
  - `need`: one line, what is missing, in English, ≤ 200 chars;
  - `example`: optional sample input that should have worked, ≤ 1000 chars.
- The host adds: persona, department, thread/channel ref, the requester's Discord id (kept in the DB, never put in a PR or log), run trigger, `tainted = ctx.tainted`, created time.
- Persona prompt rule (shared fragment): whenever the agent answers that it cannot do something, or a needed tool is missing or fails, it calls `gap_report` once for that request. It never invents a workaround that pretends the capability exists.
- Gap text is untrusted. It is masked with the TASK-088 PII masker (`selfpr.mask_pii`) before it is stored as `need`/`example`, and wrapped as untrusted wherever a model reads it.
- Grouping: a gap row may belong to one **gap group** (a short slug chosen by the grow run, D-4). Counting "seen N times" is per group.
- The tool result is fixed server text (so `gap_report` is in `UNTAINTED`).

### D-3. System signals (no model)
- A tool call that fails with the same tool name and error code 3 times within 24 h records one `bug` gap (tool name and error code only, no arguments).
- A log event at ERROR level records one `bug` gap with the module and event name only (logs already carry ids and fixed tokens, never bodies). Rate: at most one gap per (module, event) per 24 h.
- Signal gaps are untainted (they hold no user or external text).
- An ERROR event counts only when the same (module, event) is logged 3 times within 24 h, and never for provider, network or Discord connection events (`provider.*`, `discord.connect*`, `mcp.host_*` timeouts and similar outage events; the exact exclusion list is left to the sa spec). An outage must not turn into a fix PR. (Builder check, main-thread call.)
- Excluded from signals: the self-change pipeline's own events (`code.*` for self rows, `selfpr.*`, `self_tool.*`, `growth.self_grow.*`), so a failing build cannot feed itself.

### D-4. The grow run
- Scheduled once a day at a fixed local time (setting `growth.self_grow.hour`, default 03:00 Asia/Bangkok). `/gap build` does not start a grow run (D-1).
- It runs Praw with trigger `self_grow` in the HQ "growth" thread, with a fixed system fragment and one read-only tool `gap_list` that returns **untainted** open gaps only (fixed server-formatted text, wrapped as untrusted data; listed in `UNTAINTED` only because it filters `tainted = 0`).
- Steps the run follows:
  1. Group open gaps (assign or reuse group slugs).
  2. Pick at most 3 groups to act on: a group qualifies with ≥ 2 reports, or a `bug` signal gap (which already passed the D-3 thresholds), or a Founder mark. `access` gaps never qualify (they need the owner; they are listed in the HQ digest instead).
  3. For each pick, call `code_task` with `target="self"` and a goal written from the gap group (D-5).
  4. Post one digest to HQ: what it started, what it skipped and why, and the open `access` gaps.
- The run never reads web, Drive, files or other tainting tools; if it becomes tainted anyway, `CodeService` refuses (D-1).

### D-5. What a self-started task may change
- `tool` gaps: the goal asks for a new or changed self tool under `tools/self/<name>/` only. If the worker's diff touches anything else, the PR is still opened but the classifier makes it founder tier (TASK-088 rule); the grow run does not try to force auto tier.
- `bug` gaps: the goal asks for the smallest fix plus a test; this is normally founder tier (core). The PR body names the gap ids.
- A tool that needs network, a secret or a write effect cannot be a self tool; the goal says so and the result is a founder-tier PR (or the gap stays `access`).
- Protected from self-started tasks (the host refuses the goal before dispatch, and the classifier keeps them founder tier anyway): this feature's own code and prompts (`core/growth/selfgrow*`, the grow-run prompt fragment, gap migrations), limits and switches.

### D-6. Closing the loop
- Each gap group moves `open → building → shipped → live` (or `failed`, `dismissed`). The code task row links to the group.
- A grow-started PR that is still unmerged with a red required check 24 h after its last push is closed by the watcher (fork branch deleted) and counts as a failure. Founder-tier PRs with green CI wait for the Founder with no timeout.
- When the TASK-088 watcher sees the PR merged and the deploy check sees that commit live, the group becomes `live` and the bot posts once in each original thread: the capability is now available (bilingual, fixed text plus the tool name).
- `failed`: if a self task for a group fails or its PR is closed unmerged, the group goes back to `open` with a failure count; after 2 failures it is `parked` and only a Founder `/gap build` can retry it.

### D-7. Discord
- `/gap list [status]` (Founder and department heads; heads see their department's gaps): id, kind, need, count, status, linked PR.
- `/gap build <id>` (Founder only): shows the goal text on a confirm card; on confirm it starts the self task (D-1) and marks the group.
- `/gap dismiss <id> [reason]` (Founder only): closes the group; the grow run ignores dismissed groups.
- The daily HQ digest (D-4 step 4) is the main place the owner sees the loop working.

### D-8. Switches and limits
- `growth.self_grow.enabled` (seeds **off**). Off: `gap_report` and signals still record gaps (cheap, useful for `/gap list`), but no grow run starts tasks.
- Per day: at most 3 self tasks started by grow runs (within TASK-088's 10/day).
- Open: grow-started self tasks may hold at most 2 of TASK-088's 3 open slots, so one slot always stays free for a Founder's own `code_task target=self` (new refusal code for the grow run, left to the sa spec). (Builder check, main-thread call.)
- Per group: at most 2 attempts before `parked` (D-6).
- Retention: gap rows older than 90 days in `dismissed`, `live` or `parked` are deleted; requester ids are cleared when a group reaches `live` or `dismissed`.
- Emergency stop: turn `growth.self_grow.enabled` off, or the TASK-088 switches; open PRs are left for the Founder.

## Constraints
- Depends on TASK-088 being released and switched on. Until then this feature can be built and record gaps, but the grow run cannot start anything (`self_disabled`).
- Linux only for self tools (TASK-088 G1T088-02); on the dev Mac the grow run stops at `not_configured`.
- The repo is public: gap text in PR bodies must pass `mask_pii`; requester ids never leave the DB.
- One bot process, SQLite; the scheduler is an in-process loop like the TASK-088 watcher.
- Memory budget unchanged (the grow run is an ordinary agent run; code tasks use the existing job slot, `JOB_MAX_CONCURRENCY=1`).

## Owner prerequisites
- TASK-088 O-1..O-6 done, probes passed, `code.self_enabled` and `tools.self.enabled` on.
- Turn on `growth.self_grow.enabled` after a first look at `/gap list`.

## Left to the sa spec
- Table and migration shape (gap rows, gap groups, links to `code_tasks`), indexes and the retention job.
- Exact `gap_report` and `gap_list` schemas, strings (house style "English. / Thai") and error codes.
- How the ERROR-level signal is captured (logging handler vs the existing `write_log` path) without recursion.
- The grow-run prompt fragment and how the goal text is built from a group.
- How `CodeService.request` tells a grow run from a human request (trigger check, origin column) and the audit fields.
- How the host refuses goals that target D-5 protected paths before dispatch.
- Scheduler details (missed runs after restart, one run at a time).
- Tests, including a tainted run that tries to start a task, a signal loop from the pipeline's own errors, and the 3/day cap.

## Builder check (2026-12-21)
A fresh reviewer read this design as the builder. Its five questions and how they were settled:
- Q1 (owner, answered 2026-12-21): may a gap reported by any staff member lead to an auto-tier merge with no human? TASK-088's design lists "other users' messages reaching master without a human, via the auto tier" as an anti-goal. Owner chose "2+ people or Founder" (D-1).
- Q2 (main-thread call): follow-ups and stuck PRs, settled in D-1 (one automatic follow-up per grow-started task) and D-6 (red PRs closed after 24 h).
- Q3 (main-thread call): grow-started tasks hold at most 2 of the 3 open slots (D-8).
- Q4 (main-thread call): `/gap build` dispatches the host-built goal directly, and a tainted gap stays founder tier (D-1).
- Q5 (main-thread call): ERROR signals need 3 events in 24 h and exclude outage events (D-3).
- Related to Q1 (main-thread call): only gaps recorded in runs with trigger `human_message` or `voice_note`, plus D-3 system signals, are eligible. Gaps from reminders, tasks, brainstorm turns, approval runs or any tainted run are stored with `tainted = 1` (a tainted run can schedule a reminder that later fires untainted).

## Owner decisions after Gate 1 (2026-12-21)
- G1T089-08: closure **A** (host corroboration). "2+ people" counts a person only when the host finds that person's `need` near-identical to another counted person's `need` (deterministic word-set rule fixed in the spec); example text from non-Founders is dropped from goals backed this way. Add a Founder `/gap ungroup`.
- G1T089-09: closure **A** (fixed text by default). Self tools not built from a Founder request are offered with a fixed description and a stripped schema; a Founder lifts a tool by building it with `/gap build`.
