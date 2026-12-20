---
title: "TASK-086 brainstorm permission pre-check and empty spend summary, stage 6 test report"
date: 2026-12-19
verdict: PASS
---

# TASK-086 brainstorm permission pre-check and empty spend summary: stage 6 test report

## Contents
- [Verdict](#verdict)
- [Commands and results](#commands-and-results)
- [Tests added or changed](#tests-added-or-changed)
- [Acceptance against the original request](#acceptance)
- [Defects](#defects)
- [Not checked](#not-checked)

## Verdict
PASS. No defect in product code. The tester's first full run had 3 failures: 2 were older spend tests that assumed a post on a day with no usage (fixed test-side for the new rule), and 1 was a docs-index failure from an untracked TASK-087 file that is not part of this branch. The final full run on commit `1bd152a` (branch `fix-task086`) has no failures.

## Commands and results
| Run | Command | Result |
|---|---|---|
| Full suite, tester (shared working tree, before the 2 test fixes) | `.venv/bin/python -m pytest -q -p no:cacheprovider` | `3 failed, 4533 passed, 26 skipped in 770.98s` |
| Targeted after the test fixes | `pytest -q tests/test_task081_082_gaps.py tests/test_spend_report.py tests/test_tasks.py tests/test_discord_threads.py` | `65 passed` |
| Full suite on `1bd152a`, clean git worktree, first try | `.venv/bin/python -m pytest -q -p no:cacheprovider` | `18 failed, 4468 passed, 76 skipped`: all 18 failed because the worktree had no `.venv` (`dev-discord: missing .../.venv/bin/python`, sandbox tests); none touch this change |
| Those 5 files again, with `.venv` linked into the worktree | `pytest -q tests/acceptance_code/test_swap_race.py tests/acceptance_code/test_swap_routes.py tests/acceptance_code/test_worker_sandbox.py tests/test_dev_discord_script.py tests/tools_builtin/test_tool_doc_create.py` | `56 passed, 8 skipped` |
| Full suite on `1bd152a`, worktree with `.venv` linked | `.venv/bin/python -m pytest -q -p no:cacheprovider` | `4486 passed, 76 skipped in 707.76s` |

The worktree run skips 50 more tests than the main checkout (76 against 26). The worktree has no git-ignored tool runtime (`.tools/`: tools venv, ffmpeg pin), and the sandbox and built-in tool tests skip without it. None of the 13 changed files is in those areas; the tester's run in the main checkout ran them (above).

## Tests added or changed
- `tests/test_tasks.py`: a huddle with `exclusive=True` where the owner persona lacks `embed_links` is refused with code `missing_permission` and persona/permission data; no DB row is created and no embed is posted; the reply is checked in EN and TH.
- `tests/test_tasks.py`: the `brainstorm.missing_permission` log holds only persona and permission; the topic text never appears.
- `tests/test_discord_threads.py`: a disabled persona is checked against Praw's client view; a channel not cached on the client returns `view_channel`.
- `tests/test_spend_report.py`: a day with usage still posts; a day with no usage is claimed once and logs `spend.summary_skipped`; the same-day spend alert still fires.
- `tests/test_task081_082_gaps.py`: `test_deliver_timeout_is_logged_and_bounded` and `test_invalid_stored_target_logged_before_claim` now record one usage row, because an empty day no longer posts.

## Acceptance
- Item 2 (`brainstorm.aborted exc_type=Forbidden`): the brainstorm/huddle start now checks Discord permissions first and names the persona and permission that is missing (tests above). The cause of the live failure is not confirmed: the VPS log was not available.
- Item 3 (no daily spend summary on a day with no usage): met (tests above).

## Defects
None.

## Not checked
- No live probe on Discord or the VPS. The next live `Forbidden`, if any, will show the step and persona in the log.
- `/budget` commands: not touched by the diff; no separate test.
- Task threads have no permission pre-check; only richer failure logs.
