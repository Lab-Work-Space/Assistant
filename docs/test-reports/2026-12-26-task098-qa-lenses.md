# TASK-098 T98-10: QA lenses, test and acceptance report

## Contents

- Verdict
- What was tested
- Results
- Acceptance against the request
- Defects
- Not covered

## Verdict

**PASS.** No product defect found (no Critical, High, Medium or Low). Part B meets the request, the design and the
spec as far as fakes can show. The 19 full-suite failures are environment or load, not the code: 18 are in five files that
pass in the main checkout (a clean git worktree has no `.venv`), and the other passes when run alone.
One housekeeping item is open: `tests/test_docs_index.py` fails until this report is listed in `docs/test-reports/_index.md`.

## What was tested

Commit `662954b` (branch `feat/head-hires-staff`), Part B only. Test file: `tests/projects/test_acceptance_lenses.py`.
Real Runner loop, database, tool registry, `project_findings` handler, settings, cards, buttons and `/project` commands.
The model, Discord, GitHub and the clock are faked. No paid model, no VPS, no Discord.

Section 8 cells K-3 to K-5 are the named tests `test_as3_*`, `test_as4_*`, `test_as5_*` in `tests/projects/test_lenses_flow.py`.
Section 9 lens rows: `test_findings_limits_with_thai_text`, `test_digest_keeps_every_place_and_problem_within_4000`,
and the longest-text test of the new file.

## Results

New file: `.venv/bin/python -m pytest -q -p no:cacheprovider tests/projects/test_acceptance_lenses.py` holds 33 tests. The final run of the whole folder
in the main checkout, `.venv/bin/python -m pytest -q -p no:cacheprovider tests/projects`, gave `794 passed in 103.50s`.

Full suite on the committed code, clean worktree, `shards.py <checkout> 7` (the new file is not in these counts):

| Part | Result line |
| :--- | :--- |
| `tests/code` | `737 passed in 230.53s` |
| `tests/projects` | `761 passed in 72.51s` (rerun; see below) |
| folders, group 1 | `1 failed, 1964 passed, 22 skipped in 491.16s` |
| folders, group 2 | `1 failed, 342 passed, 11 skipped in 58.69s` |
| folders, group 3 | `5 failed, 739 passed, 46 skipped in 513.47s` |
| files, group 1 | `12 failed, 1215 passed, 3 skipped in 257.12s` |
| files, group 2 | `1193 passed in 284.22s` |

Total: 6951 passed, 19 failed, 82 skipped. The first `tests/projects` shard ended in a collection error caused by the tester,
who copied a scratch test into the worktree during the run; the file was removed and the folder rerun.

Each failed file, run alone on the branch and on `origin/master` (`8d2d93b`):

| File | Branch | master | Judgement |
| :--- | :--- | :--- | :--- |
| `tools_builtin/test_tool_doc_create.py` | 1 failed | 1 failed | same on master |
| `acceptance_code/test_swap_race.py` | 1 failed | 1 failed | same on master |
| `acceptance_code/test_swap_routes.py` | 2 failed | 2 failed | same on master |
| `acceptance_code/test_worker_sandbox.py` | 2 failed | 2 failed | same on master |
| `test_dev_discord_script.py` | 12 failed | 12 failed | same on master |
| `acceptance_b2/test_b2_session_misc.py` | 15 passed | 1 failed | load or flaky |

The same five files run in the main checkout, which has `.venv`: `test_tool_doc_create.py` `36 passed`,
`test_swap_race.py` `1 passed`, `test_swap_routes.py` `9 passed, 1 skipped`, `test_worker_sandbox.py` `2 passed, 2 skipped`,
`test_dev_discord_script.py` `13 passed`. The same cause is noted in `2026-12-19-task086-brainstorm-spend.md`.

Switch off equals today's: one scripted project was run on master and on the branch. Every message, card, file, round text and
tool list, with ids and times normalised, was byte-identical (14918 bytes). That scratch run itself ended `1 failed`
(`PytestUnraisable`) on both sides, after the dumps were written.

The static log scan is `test_scans.py::test_no_project_text_in_any_log_call`; it covers every file in `core/projects`.

The new tests were checked against mutants of `core/projects/lensflow.py` (baseline `33 passed`). The mutants ran before
a last tightening of three tests (restart, two projects, hostile result); they were not rerun after it:

| Mutant | Result |
| :--- | :--- |
| a lens that failed three times counts as accepted | 13 failed |
| only the first objecting lens is sent back | 1 failed |
| a pass closes while a lens is open | 25 failed, 1 error |
| the task title goes into a log call | 1 failed |

## Acceptance against the request

Part B: "have QAs who are good at different things check the work in the greatest detail".

**ACCEPTANCE (Part B): met**, with fakes for the model.

| Asked | Evidence |
| :--- | :--- |
| QAs good at different things | four lens runs with four different checklists in one pass |
| check the work before it counts | no "done" line before every lens accepts; a failing or unstartable lens gives the "not checked" card |
| findings go back to the maker | three must-fix from two lenses give one return; all three reach the next round, inside untrusted blocks |
| bounded | third objection gives `stuck` with the open item on the card; budget stops new lenses without using a try |
| stays in the owner's hands | both buttons Founder only; "Accept unchecked" is named in the result report |
| safe to switch | switched in eight task states; off is identical to today's |
| survives trouble | cancel, new plan version, restart, budget, 0018 upgrade, two projects (at most 3 runs, interleaved) |
| hostile result | no extra tool, no openable address on the real engine; the real PDF tool refuses a library file for a lens run; one obeying lens cannot finish the task alone |
| longest texts | Thai and markdown at the limits: titles, bodies, buttons and thread lines fit, card tails intact |

## Defects

None in the product.

Owner notes for the live test (designed behaviour, not defects):

- `tools.search.enabled` is seeded off. With `qa.lenses` on and search off, each work task stops at "not checked".
- Lens runs share the three run places, so the report of a new plan version can wait while three lenses run.

## Not covered

- No real model: whether the four reviewers find real mistakes, ignore a hostile result, or are too strict is only proven by the live test (plan 12.1).
- No real Discord or Drive: rendering and Discord's own length counting are not proven.
- Web search itself (SearXNG) was faked. `tools.search.enabled` is seeded off; with it off every task stops at the "not checked" card.
- A pause during a pass was not tested here.

- The switch-off comparison covers one scenario (report, approval, three tasks, one check return, owner step, result report).
