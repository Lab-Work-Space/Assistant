# Brainstorm memory, pass and owner nudge — design (TASK-071)

Owner-approved, 2026-12-01.

## Contents
- Problem · Decisions · Constraints · Left to the builder · Tests

## Problem
A 6-persona brainstorm ran about 40 turns in 8 minutes. Non-owners are told to "contribute your next message" every turn, so after their points ran out they posted near-identical filler and the loop breaker tripped (repeat, similarity ≥ 0.90). The owner never called `brainstorm_end`. Each turn only sees the last 20 messages (about 3 rounds), so older points drop out and come back.

## Decisions
- D1 Own messages: every brainstorm turn gets the speaker's own earlier messages in this brainstorm, as a block "What you already said" (newest last, capped by characters). No extra model call.
- D2 Board: after each full round (every participant took one turn, passes included), one cheap-model call updates a short board from the previous board plus that round's messages. Sections: Agreed, Still debated, Open questions, Who proposed what. Every later turn and the final summary get the board. The board is model output from tainted content: it is passed as untrusted data, never as instructions.
- D3 Pass: a participant with nothing new passes instead of posting. A pass posts nothing and counts as the turn. If every participant passes in one round, the brainstorm closes with the owner's summary at once.
- D4 Owner nudge: every 2 rounds, the owner's turn text says the round number and asks whether the board shows the topic covered; if so, call `brainstorm_end`.
- D5 Applies to both brainstorm forms (participants-only and department huddles).
- Kept: repeat trip in a brainstorm closes with a summary (commit 1d9ea96); no turn caps.

## Constraints
- No transcript or board text in logs (ids, counts, ms only).
- Board call failure keeps the previous board and the brainstorm continues.
- Board update cost is recorded like other model calls; it is not an agent turn for the loop breaker.
- No schema change unless unavoidable (board may live in memory: a restart already closes open brainstorms).
- Streaming: a pass must not leave a half-posted message in the thread.

## Left to the builder
- How a pass is expressed (a tool like `brainstorm_pass`, or a reserved reply that the sink never posts), as long as nothing is posted.
- Board prompt file location (prompts/_system/) and size caps; which cheap model setting to use.
- How own messages are fetched (thread history filtered by the speaker's persona).

## Tests
- Own-messages block contains only the speaker's messages and respects the cap.
- Board updated once per full round; failure keeps the old board; board reaches turns and the summary wrapped as untrusted.
- Pass posts nothing; all-pass round closes with exactly one summary; a round with one real message does not close.
- Owner nudge text appears on the owner's turn every 2 rounds only.
- No board/transcript text in log records.
