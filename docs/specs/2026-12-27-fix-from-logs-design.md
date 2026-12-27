# Fixes from the logs: design (TASK-099)

Status: approved by the owner 2026-12-27 (guarded paths stay with a Founder). Owner request 2026-12-27 (translated): the IT team of Labworkspace fixes the code base when warnings or errors appear in the logs; not once a day, but when a problem appears; with auto-merge.

## Contents
- Facts · Intent · Goals / non-goals / anti-goals · Approaches · Decisions (D-1 what counts, D-2 triage, D-3 the fix, D-4 review, D-5 auto-merge, D-6 after the merge, D-7 limits and stop, D-8 Discord) · Owner prerequisites · Risks the owner accepts · Left to the spec

## Facts (2026-12-27)
- TASK-089 records a gap when the same ERROR event from a fixed list (`COUNTED_EVENTS`, `core/growth/gaps.py`) appears 3 times in 24 h. WARNING never counts. A grow run by Praw starts work once a day.
- `PROTECTED` (`core/code/checks.py`) stops self-started tasks from touching `core/projects/`, `core/agents/`, `core/mcp/`, `core/growth/`, `core/db/`, `prompts/` and more. Several of this week's faults were there.
- Auto-merge exists for bot PRs (`.github/scripts/self_classify.py`, a GitHub App), only for `tools/self/<name>/`. CODEOWNERS makes every other path need a Founder.
- Auto-deploy ships a green `master` and rolls back when the bot does not come up healthy. A fault that leaves the bot healthy is not rolled back.
- The production log held 194 WARNING and ERROR lines on 10 days: 92 were MCP tool changes and ended sessions, 29 were provider timeouts. Most lines are not code faults.
- Log fields hold ids and fixed tokens, no message text.
- Personas: Phupha (IT head), Tek (Tech Lead), Qew (QA), Anan (security). One code job runs at a time.

## Intent
A fault in the bot is found, fixed, tested and live without the owner carrying log lines to someone. The owner reads what happened afterwards and steps in only for the parts that guard the system.

## Goals
- Triage starts within minutes of a new kind of WARNING or ERROR.
- A real fault leads to a small fix with a test that fails without it.
- The fix merges and deploys by itself when every check passes.
- Outages, settings and plain notices never lead to a code change.

## Non-goals
- Faults of other repositories. New features. Changes on the server itself.

## Anti-goals (failure even if it works)
- An automatic merge changes what decides about merging, permissions, secrets, the sandbox or deploys.
- The team silences a log line, or weakens or deletes a test, instead of fixing the fault.
- A loop: fix, new fault, fix, all night.
- Outside text steers a fix that merges by itself.

## Approaches
- **A. Widen the TASK-089 loop: event-driven triage, plus a second auto tier for fixes (chosen).** Reuses gap groups, code tasks, the classifier and the watcher. Cost: a new tier in the classifier, the most sensitive file in the repository.
- **B. Same loop, a Founder merges every fix.** Safest. The owner declined it on 2026-12-27.
- **C. A new pipeline beside TASK-089.** Rejected: two sets of limits and two ways to reach `master`.

## Decisions
### D-1. What counts
- Every WARNING and ERROR is grouped by (system, event, error token). A new group goes to triage at once; a known group only adds to its count.
- Known outages and notices are settled by fixed rules without a model: provider, network and Discord connection events, MCP tool changes, `settings.changed`, and the fix pipeline's own events.

### D-2. Triage: Phupha
- Input: the grouped log lines (masked) and the code that writes them. No Discord messages, web or files, so the run stays untainted.
- Output: exactly one of `fault`, `outside`, `setting`, `notice`, with one sentence of reason. Only `fault` goes on. `setting` tells the owner what to change.

### D-3. The fix: Tek
- Tek states the cause, then starts a code task for the smallest fix plus a test. The host runs that test against the code before the fix: it must fail there.

### D-4. Review: Qew and Anan
- Two separate runs read the diff, not Tek's explanation: Qew checks that the cause is fixed and nothing else changed, Anan checks security. Either one can send it back once.

### D-5. Auto-merge
- New tier `fix-auto` in the classifier. All of these must hold: opened by the bot from its fork; not tainted; CI green; at most 5 files and 200 changed lines; at least one test added; no test deleted or skipped; no log level lowered and no log line removed; both reviews accepted; no guarded path.
- **Guarded paths always wait for a Founder:** `.github/`, `deploy/`, `core/migration/`, `core/approvals/`, `core/sandbox/`, `core/code/`, `core/growth/`, `core/selftools/`, `core/artifacts/`, `core/settings/`, `core/config*`, `core/budget/`, `core/gate/`, `core/mcp/`, `core/db/`, `core/functions/logs/`, `core/interfaces.py`, `core/extensions.py`, `core/agent_tools/registry.py`, the Discord permission files (`approver`, `allowlist`, `buttons`, `client`), `mcp/`, `constraints/`, `pyproject.toml`, `prompts/`, `conftest.py` and test configuration.
- **Opened for automatic fixes:** the rest of `core/`, including `core/projects/`, `core/agents/`, `core/tasks/` and the other Discord files, plus `tools/`, tests, and the CHANGELOG. The spec checks each file in these folders for authority code before it opens.
- The classifier decides from the diff GitHub reports. It cannot verify the two reviews, only the host's marker; the paths, the size and CI are the hard limits.

### D-6. After the merge
- Auto-deploy ships it. The group is `live` when that commit runs.
- The same group again within 7 days, or a new ERROR group within 30 minutes of the deploy: the host opens a revert PR, which merges by the same rules, and automatic fixing stops until a Founder turns it on again. A deploy rollback stops it too.

### D-7. Limits and stop
- One fix at a time, at most 5 a day, at most 2 attempts per group, then it is parked for a Founder.
- A daily budget for triage and fixes, $5 to start, inside the global ceiling.
- Switches `fixes.enabled` and `fixes.auto_merge` in `/setting`, both seeded off. With only the first on, the team opens PRs and a Founder merges.

### D-8. Discord
- One thread per group: what was logged, cause, PR, result, in plain Thai. A summary line when it is live. The owner is pinged only for guarded paths, parked groups and an automatic stop.

## Owner prerequisites
- Review and merge the PR that changes the classifier, CODEOWNERS and `PROTECTED`: the tier is worth nothing if it could approve itself.

## Risks the owner accepts
- Code written by a model reaches the running bot with nobody reading it first. The opened folders run in the bot's own process, which holds its tokens. Tests, size limits, two reviews and the revert lower this risk; they do not remove it.
- Each fix restarts the bot once.

## Left to the spec
- Grouping keys and the outage list; tables; how a review verdict reaches the marker; how the host proves that the test fails before the fix; the revert path; the file-by-file check of the opened folders; Gate 1 on the new tier.
