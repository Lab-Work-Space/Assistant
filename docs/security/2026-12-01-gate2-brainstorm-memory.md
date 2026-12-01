# Security Gate 2 — TASK-071 brainstorm memory

Up: [security index](_index.md)

## Contents

- [1. Verdict](#1-verdict)
- [2. Findings](#2-findings)
- [3. Fixed in this audit](#3-fixed-in-this-audit)
- [4. Checked, no finding](#4-checked-no-finding)
- [5. Evidence gaps](#5-evidence-gaps)
- [6. Missing context](#6-missing-context)
- [7. Audited files](#7-audited-files)

## 1. Verdict

APPROVED. G2T071-01..03 are fixed in this audit. G2T071-04..06 are Info only. Supply chain: N/A because no dependency changed. Native memory: N/A because the change is Python only.

## 2. Findings

| ID | Severity | Location | Scenario | Status |
| :--- | :--- | :--- | :--- | :--- |
| G2T071-01 | Medium | `core/tasks/brainstorm.py` `_loop`, at the `own`/`rmsgs` append | Raw `res.text` was fed back into later turns and sent to the owner's `cheap_model` provider. Posted text is masked by `StreamWriter` (`core/discord/streaming.py:20`), but this copy was not. A secret a model echoed (for example from a knowledge read) was hidden in Discord yet reached later prompts and possibly a second provider unmasked. | Fixed: `mask_secrets` is applied once at the append site. |
| G2T071-02 | Low | `tests/test_tasks.py` | The `brainstorm_pass` guards (`not_in_brainstorm`, `not_participant`) had no tests. | Fixed: test added. |
| G2T071-03 | Low | `_loop`, board call | The board call is paid. When a global spend pause tripped on the last turn of a round, one board call still ran. G068-03 already rules out paid summaries during a global pause. | Fixed: the board is skipped while `lg.global_rule` is set. |
| G2T071-04 | Info | `_board` prompt | The topic (up to 200 characters, possibly human-written) went into the tool-less board call without a wrapper. | Fixed (hardening): the topic is now wrapped as `source="topic"`, and `brainstorm-board.md` says so. |
| G2T071-05 | Info | `_loop`, `own` | Each speaker's list grows for the whole run. Only the prompt is capped (OWN_CAP). Memory use is about 1.5 KB per turn and the loop is bounded by its pause rules. | Open. Optional: keep only the last few entries. |
| G2T071-06 | Info | `_turn_text`, `summarise` | The inner `<untrusted source="board"/"own_messages">` sits inside `req.text`, which the engine wraps again (`engine.py:122-129`). The inner tags therefore reach the model escaped as `&lt;untrusted`. The outer wrapper is what protects; nothing breaks out. | Accepted. |

## 3. Fixed in this audit

- `core/tasks/brainstorm.py`: added the `mask_secrets` import and use (G2T071-01), the global-pause guard on `_board` (G2T071-03), and the topic wrapper in the board prompt (G2T071-04).
- `prompts/_system/brainstorm-board.md`: the prompt now says the topic also arrives inside `<untrusted>`.
- `tests/test_tasks.py::test_owner_ends_early`: wrong trigger returns `not_in_brainstorm`; non-participant `qa` returns `not_participant`; `_passed` stays empty.
- `tests/test_brainstorm_memory.py::test_memory_and_board_input_are_masked` (new): an `sk-ant-` key reaches neither the own-messages block nor the board prompt, and the topic is wrapped.

Test result for the four targeted files (`test_brainstorm_memory`, `test_huddle`, `test_tasks`, `acceptance_b1/test_loop_breaker_privacy`): `44 passed in 4.90s`.

## 4. Checked, no finding

- **Privileges.** Board text, own messages and the topic enter turns only inside `req.text`, which the engine wraps and which already starts tainted (`start_tainted=True`). The tool set stays at `tools_override` (knowledge reads, `brainstorm_pass`, and `brainstorm_end` for the owner only). The summary keeps `tools_override=()`. The board call is a plain `adapter.complete` with no tools. It is not an engine run, so there is no agent turn, no approval path and no loop-guard turn.
- **`brainstorm_pass` untainted by prefix** (`engine.py:26`). Its result is a fixed string, and brainstorm turns start tainted anyway. It is gated by `trigger == "brainstorm_turn"` (set by code only), by a row of kind brainstorm, and by caller membership in that row. Only the current speaker runs, and `_passed` is cleared before and after each turn. Calling it in normal chat returns `not_in_brainstorm`.
- **All-pass close.** It needs `rpass == n` across one full round. `start` enforces 2 to 6 unique participants and always includes the owner, so one participant cannot force the close.
- **Suppressing a required message.** A pass suppresses only the passer's own turn. The owner can still be outvoted by the round rule. The loop guard and error caps are unchanged.
- **`_PassSink`.** It buffers `write`. `finish` flushes only when the turn did not pass, then calls the real `finish`, which removes an empty placeholder (`sinks.py:79`). `fail` passes through with a fixed string only. After a pass, CUT_OFF and MAX_ROUNDS go into the buffer and are dropped. On cancel the buffer is lost, which is not a leak.
- **Cost.** The board is recorded to the owner as `summary`, with `ref=board:<id>`, at most 600 output tokens and a 30 s timeout. Failure keeps the old board.
- **Log privacy.** The `board_failed`, `board_cost_failed`, `board_updated` and `huddle.all_pass_closed` events log ids, counts and `exc_type` only.
- **Size caps.** Board 1500, own block 3000, each message 1500, topic 200, at most 6 messages per round.

## 5. Evidence gaps

- The log-privacy test runs with `fail_board=True`. The success path of `board_updated` (counts only) was checked by code reading.
- No test covers the global-pause board skip (G2T071-03). It is a one-line guard.
- In passed turns, the model's text still goes to the loop guard's in-memory repeat check (`budget/loop.py:96`). Nothing is posted or stored.

## 6. Missing context

`<PROJECT_ROOT>/CLAUDE.md`, `<PROJECT_ROOT>/.claude/rules/` and team `rules/employee/security.md` are absent. The team Book index was not read; TASK-068 background came from `docs/security/_index.md`.

## 7. Audited files

`core/tasks/brainstorm.py`, `core/agent_tools/brainstorm.py`, `core/agents/engine.py` (taint, sink), `core/agents/untrusted.py`, `core/discord/sinks.py`, `core/budget/loop.py`, `prompts/_system/brainstorm-board.md`, `prompts/_system/brainstorm-summary.md`, `tests/test_brainstorm_memory.py`, `tests/test_tasks.py`.
