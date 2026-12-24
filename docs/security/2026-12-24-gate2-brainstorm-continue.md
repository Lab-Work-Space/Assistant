---
title: "Security Gate 2 — continue a closed brainstorm in the same thread (feat/brainstorm-continue)"
date: 2026-12-24
status: conditions met
verdict: APPROVED WITH CONDITIONS (met, see section 6)
task: brainstorm-continue (branch feat/brainstorm-continue)
tree: origin/master...c627e5a
inputs: docs/security/2026-11-30-gate1-task068.md (G068-01..09)
---

# Security Gate 2 — continue a closed brainstorm

## Contents
1. Verdict
2. Questions settled
3. Findings G2BC-01..05
4. What was run
5. Not checked, missing context, audited files
6. Follow-up by the main session

## 1. Verdict
**APPROVED WITH CONDITIONS.** No Critical or High finding. Access control, untrusted-text handling and log privacy hold. Two Low concurrency gaps in the new code were reproduced: a row left open with no job (G2BC-01) and two loops on one row (G2BC-02). Both need rare timing and cost availability or money, not access. **Conditions:** fix G2BC-01 and G2BC-02 before merge, each with a test. G2BC-03 is older than this branch and does not block it.

## 2. Questions settled

### Q1. Can anyone continue a thread they could not start a brainstorm in? No.
| Case | Result | Evidence |
| :--- | :--- | :--- |
| Tainted run | Refused, `tainted_run`, before the row is read | `agent_tools/brainstorm.py` `start`: `if ctx.tainted`; branch test |
| Inside a running brainstorm | Refused, `not_allowed_here` | `BLOCKED`; branch test |
| Non-head in a mapped department channel | Refused, `not_allowed_here` | The check uses the row's `parent_channel_id`, not the thread id; branch test. This is stricter than before: such a call used to go to the tasks channel. |
| Second huddle in a mapped channel | Refused, `huddle_open` | `resume` with `exclusive`, under the same lock as `start` (G068-04) |
| Agent-triggered run (`approval_decided`) | Allowed, same as `start` | Same taint and head checks; see G2BC-05 |
| Disabled persona, named or from the old list | Refused, `invalid_participants`; the row stays closed | `_roster_ok`; probe |
| Channel removed from the allowlist | Refused, `discord_error`; the row ends `aborted` and no turn runs | `sinks.for_channel` checks `channel_ok` before the first post. Code reading only. |
| Task thread | Never reopened | `kind='brainstorm'` in the tool and in the SQL |

### Q2. Is the earlier summary always untrusted, bounded and without tool rights? Yes.
- **Source.** `summary_text` starts at the stored message id and stops at another author, an empty message or five messages. A deleted summary gives `""`.
- **Bounded.** `PRIOR_CAP` is 4000 characters. A 9000-character summary gave a turn text of 4419 characters.
- **Wrapped.** Both uses (`_turn_text`, `summarise`) go through `wrap_untrusted`. A `</untrusted>` planted in the summary was escaped; only the real closing tag remained.
- **No added rights.** Turns keep `start_tainted=True` and the fixed `tools_override` (knowledge reads, pass, and end for the owner). The summary run keeps `tools_override=()`. The persona that calls the tool gets only participant ids and a yes/no on the summary, never its text.

### Q3. Concurrency
| Case | Result |
| :--- | :--- |
| Two continues at once | Holds: one wins, the other gets `huddle_open` (atomic UPDATE) |
| Continue during `summarising` | Holds: `huddle_open` |
| Old job still finishing | Holds: the row reopens only after `close`, and a late job no longer drops the new job's key |
| `/huddle end` right after a continue | Holds: the row closes and no job is left |
| Restart sweep | Holds by code reading: `resume` sweeps first, and the row is then `aborted` and can be continued |
| Timeout while the embed is posted | Holds: the row goes to `aborted` |
| Timeout while the reopen UPDATE runs | **Fails: G2BC-01** |
| `/huddle end` in a pause while the embed is posted, then a second continue | **Fails: G2BC-02** |

### Q4. Do logs or errors leak topic or summary text? No.
`brainstorm.continued` logs ids, kind and the summary length. Failures log `exc_type` only. `ThreadError` data holds persona ids, counts and a thread id. A probe with marker text in the topic and the summary found it in no log record and not in the tool result.

## 3. Findings
| ID | Sev | Where | Failing case | Smallest fix |
| :--- | :--- | :--- | :--- | :--- |
| G2BC-01 | Low | `core/tasks/brainstorm.py:147` `resume`, `reopen_brainstorm` | The 30 s tool timeout lands while the UPDATE is on the DB thread. SQLite still commits, but the cancel is raised before the `try` that aborts the row. Reproduced: status `open`, no job, next continue `huddle_open`; `/huddle end` moves it to `summarising` and it stays there. In a mapped channel this blocks every huddle until a restart. The window is a few milliseconds. | Run the UPDATE as a task behind `asyncio.shield`. On `CancelledError`, await the task, abort the row if it was reopened, and re-raise. Owner: backend. |
| G2BC-02 | Low | `core/tasks/brainstorm.py:159` `resume` spawn; `:293` `_loop` re-read | During a global pause: a continue sets the row open and is posting its embed; `/huddle end` finds no job and aborts the row; the embed finishes and loop 1 starts, waiting on the pause; a second continue starts loop 2. When the pause is lifted both see `open`. Reproduced: speakers praw, praw, dev, dev, and two paid summaries. | In `_loop`, set `me = asyncio.current_task()` and, after the re-read, `if self._jobs.get(str(row_id), me) is not me: return`. Owner: backend. |
| G2BC-03 | Low | `core/tasks/brainstorm.py:120` `start`, `except Exception` | **Not from this branch.** A tool timeout during `create_thread` skips the abort. Reproduced: row `open`, `thread_id` NULL, no job. In a mapped channel every later huddle gets `huddle_open` until a restart, and `/huddle end` cannot reach a row with no thread. The window is the whole Discord call, so it is likelier than G2BC-01. | Use `except BaseException` and re-raise non-`Exception`, as `resume` already does. Best done in the same PR. Owner: backend. |
| G2BC-04 | Low | `core/tasks/repo.py` `reopen_brainstorm`; `resume` log line | User B continues a thread user A started. The row still names A as initiator, and `brainstorm.continued` does not say who asked. The audit trail names the wrong person. No access check reads these columns. | Pass `by_id` to `resume` and add `by=by_id` to the log line. Owner: backend. |
| G2BC-05 | Info | `core/approvals/service.py` `make_generic_handler`, `core/mcp/replay.py` `_wake` | An `approval_decided` run starts untainted although its text can carry an approval title or tool output. It could already start a brainstorm; it can now also reopen the one in its own thread. Turns stay read-only. | Accept. Same class as the open G2T061-05. |

## 4. What was run
- `test_brainstorm_continue`, `test_brainstorm_memory`, `test_huddle`, `test_discord_threads`: `61 passed`.
- Six probes from a scratch folder: timeout during the reopen, two loops, end right after a continue, continue while summarising, disabled persona, and leak, cap and tool rights. A seventh, for G2BC-03, ran in the scratch copy.
- The fixes for G2BC-01, -02 and -03 were tried in a scratch copy: all three cases were gone, and the brainstorm, huddle, task and loop-breaker test files passed (`101 passed`, probes included). The repository code was not changed.
- The full suite was run by the main session and was not finished at the time of writing. Its one failure so far, `tests/acceptance_tools/test_e2e_cmd.py::test_cmd_timeout_kills_group_and_output_cap`, is not from this branch: the test searches the machine's process list for `sleep 100` and matched an unrelated shell command.

## 5. Not checked, missing context, audited files
- Not checked: live Discord (archived or locked threads, rate limits), and the removed-channel case by test.
- Not relevant to this diff: dependencies, containers, transport, native memory. None changed.
- Missing context: no `CLAUDE.md` and no `.claude/rules/` in the project.
- `docs/security/_index.md` has no entry for this file; it was out of this audit's write scope.

md5 (first 12 hex) at c627e5a:
```
2e8d6b91a519 core/agent_tools/brainstorm.py
4003ee1976a5 core/tasks/brainstorm.py
04263bec7a53 core/tasks/repo.py
66fef17933d5 core/tasks/ports.py
21e66e4e8b7f core/discord/threads.py
6c4e4176ad82 core/gate/reply_gate.py
26ec4c48a174 prompts/_fragments/delegation.md
91afbcb4dfb8 prompts/_system/brainstorm-summary.md
774c934e102d tests/test_brainstorm_continue.py
f0d093e24e49 tests/test_huddle.py
5da361836f04 tests/test_discord_threads.py
```

## 6. Follow-up by the main session
Written by the main session, not by the reviewer. The reviewer has not re-read the final code.
- G2BC-01, -02 and -03: fixed as proposed, each with a test in `tests/test_brainstorm_continue.py` that failed before the fix.
- G2BC-04: fixed. `brainstorm.continued` logs `by`; the row still names the first initiator.
- G2BC-05: accepted, no change.
