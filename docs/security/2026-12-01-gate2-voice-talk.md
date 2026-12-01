---
title: "Security Gate 2 — TASK-070 voice talk"
date: 2026-12-01
status: conditional
verdict: CONDITIONAL_APPROVE
gate1: docs/security/2026-12-01-gate1-voice-talk.md
spec: docs/specs/2026-12-01-voice-talk-spec.md
---

# Security Gate 2 — TASK-070 (voice talk)

## Contents
- [1. Verdict](#1-verdict)
- [2. Gate 1 conditions](#2-gate-1-conditions)
- [3. New findings](#3-new-findings)
- [4. Fixed in this audit](#4-fixed-in-this-audit)
- [5. Checked, no finding](#5-checked-no-finding)
- [6. Owner-accepted residuals](#6-owner-accepted-residuals)
- [7. Conditions before go-live](#7-conditions-before-go-live)
- [8. Missing context](#8-missing-context)
- [9. Audited files](#9-audited-files)

## 1. Verdict
**CONDITIONAL_APPROVE.**

Gate 1 conditions G1T070-01 to -08 are met in code and tests.

**G1T070-09 is NOT MET in production.** `engine.run` calls `lg.after_turn` only for `AGENT_TRIGGERS`, so voice turns (`human_message`) never feed R1. A TTS echo loop is bounded only by `USER_MAX_RUNS_PER_HOUR`. This is G2T070-01 (Medium, open, owner backend). The Gate 1 test passed only because its fake engine calls `after_turn` itself. A partial guard was added here. Go-live is conditional on the full fix.

Two single-spot defects were fixed here (G2T070-02 and -03). Two Low findings are open (G2T070-04 and -05).

The owner sign-off records required by G1T070-01, -04 and -05 are not yet in the spec. G1T070-10 (live probe) is still open, pre-live.

Code is cited by function name plus a quote. Line numbers are hints only.

## 2. Gate 1 conditions
| ID | Status | Evidence |
| :-- | :-- | :-- |
| 01 | MET (code). Owner record NOT MET | `talk._names` drops `ROLE_WORDS` and `COMMON_WORDS` ("if n and n not in ROLE_WORDS and n not in COMMON_WORDS"). `test_address` covers "Backend is down again", "QA ready?" and "tester please look", each giving None. The spec has no owner sign-off line for the remaining trigger set (see §6). |
| 02 | MET (fail-closed) | `_process`: "if self.recording and ch.uid in self.notes_noticed and (...first >= self.notes_after)". `_late_join`: "and (not notes or uid in s.notes_noticed)". `_admit_later(..., notes)`. Covered by `test_rejoin_after_notes_start_needs_the_notes_notice`. Note: a joiner whose talk-mode `_late_join` began before `_notes_start` and who missed the `present()` snapshot gets talk only, never the notes text, until they rejoin. That gap fails closed. |
| 03 | MET | `notice.late_joiner_text(..., notes)` → `notice_text(cfg, notes)`. The DM body is "text.replace(f\"<@{uid}> \", \"\", 1)". Sizes are checked by `test_notice_wording_and_sizes`: the longest is 1943 of 2000 chars, so the margin is thin. |
| 04 | MET via the owner alternative. Owner record NOT MET | The arm is kept. `TALK_LINE` states "your next utterance within 8 s counts too" (EN and TH), asserted in `test_notice_wording_and_sizes`. The owner decision is in the brief, not in the spec. |
| 05 | MET (code). Owner record NOT MET | `TALK_LINE` contains "until you pause (up to 30 s)" and "Posts already made stay if you opt out", in EN and TH. A test asserts there is no "sentence"/"ประโยค". No approval of the final wording is recorded. |
| 06 | MET | `talk.turn`: "why = live()  # G1T070-06" after `send`. Covered by `test_optout_during_send_is_not_dispatched`. |
| 07 | MET | `talk._safe(sanitize_name(member.display_name))`. `_safe` = `escape_markdown(escape_mentions(s)).replace("<", "<​")`. Covered by `test_sanitising_name_and_text`. |
| 08 | MET | `test_unaddressed_is_discarded_and_never_logged` uses the real `logsystem.Log` file, `install_logging(..., "DEBUG")` on root, caplog and capsys, a DB dump, and forced raises in `address` and `dispatch`. |
| 09 | NOT MET (letter only) | `turn` calls no `loopguard.human` (`humans == []`). But the real `engine.run` runs `after_turn` only "if lg is not None and agent_turn", where `agent_turn = req.trigger in AGENT_TRIGGERS`. So R1 never sees voice turns. `test_voice_turns_keep_the_loop_breaker_armed` hides this: its `Eng.run` calls `lg.after_turn` itself. See G2T070-01. |
| 10 | OPEN (pre-live) | The live probe cannot be run at Gate 2. SSRC→uid attribution (F-10) is unverified. |
| F-11 | MET | `reset_capture` sets `talk`, `notes_after`, `notes_noticed` and `armed`. Covered by `test_reset_capture_clears_talk_fields`. |

## 3. New findings
- **G2T070-01 Medium (OPEN; partial guard added): R1 never sees voice turns, so a TTS echo loop is not broken.**
  - Cause: voice turns use `trigger="human_message"`. `engine.run` calls `lg.after_turn` and `lg.blocked` only when `agent_turn` (`AGENT_TRIGGERS = {"brainstorm_turn", "task_assigned"}`).
  - Scenario: a spoken reply starts with "ฝน ช่วย…". A member's open speakers feed it back, and it becomes a turn for Fon. Fon's reply echoes again. R1 never trips, and only 30 runs per hour per member bound the loop. A scratch probe also showed that a 4th voice turn ran even with the scope tripped (`REQS_AFTER_TRIP 4`).
  - Added here: `talk.turn` `live()` returns "loop_paused" when `ctx.loopguard.blocked(s.voice_channel.id)`. This covers a scope tripped by agent turns and the global pause.
  - Remaining fix (backend, multi-file): add a `voice` flag to `AgentRequest`, set by `ReplyGate.dispatch(voice=True)`. In `engine.run`, treat it as a loop turn (`agent_turn = req.trigger in AGENT_TRIGGERS or req.voice`) so that `after_turn` and `blocked` apply. Keep `trigger="human_message"`, because the music tool `_gate` needs it. Test through the real `engine.run`, not a fake that calls `after_turn`.
  - Owner note: after a trip, voice turns are dropped with only a log line, until someone types in the voice chat or an admin resumes.
- **G2T070-02 Low (FIXED): starting notes on a silent talk capture disabled capture until restart.**
  - Cause: `tick` measured the DAVE guard from `start_ts` (talk start), and `last_ts` is never cleared.
  - Scenario: music joins, everyone listens for more than 60 s, then someone runs `/voice record start`. On the next 1 s tick `receive_failed` runs: `live_capture=False` for the process, and the session stops before anyone could speak.
  - Fix: measure from `notes_after or start_ts`. Owner: backend (done).
- **G2T070-03 Low (FIXED): the 8 s arm window used the STT return time, not the time of speech.**
  - Scenario: there is an STT backlog. The name chunk returns 20 s late, so an utterance spoken 15 s after the name still counts and is posted. The notice promises 8 s.
  - Fix: the deadline is now `end_ts + ARM_S` of the name chunk, compared with the follow-up chunk's `first`. Both are `start_ts + offset` in the session clock. `end_ts` counts audio at 32000 B/s, so short pauses inside a chunk make the window slightly shorter. That fails closed. Owner: backend (done).
- **G2T070-04 Low (OPEN): a voice turn ignores the member's Send Messages permission in the voice chat.**
  - Cause: `talk.turn` `live()` checks session, presence and consent only.
  - Scenario: a role may Speak in a voice channel but has Send Messages denied in its chat. A member with that role says "Praw, …" and the bot posts their words in that chat and runs Praw's tools as them. A typed turn would be impossible for them.
  - Fix: in `live()`, require `s.voice_channel.permissions_for(m).send_messages` (and `view_channel`), as `sinks.py` "perms.send_messages" does. The vfakes `VChan` also needs `permissions_for`. Owner: backend.
- **G2T070-05 Low (OPEN): a possessive or contraction triggers.**
  - Cause: in `talk.address`, the ASCII branch accepts any non-alphanumeric next character.
  - Scenario: "Praw's idea was bad" said to a colleague gives `("praw", "s idea was bad")`. It is posted and run.
  - Fix: for ASCII names, reject when the rest starts with `'` or `’` followed by a letter. This makes no trigger, not a stripped "'s". The tester's DEFECT-002 xfail expects the opposite, so the owner decides. Owner: backend + owner.
- **G2T070-06 Info: a constraint on the coming DEFECT-001 fix (spaced honorifics).**
  - `VOCATIVES` includes "นี่" and "คุณ", and `_unvoc` strips one leading vocative. A fix must not let "นี่ ฝน ตกหนัก" or "นี่ คิว ยาวมาก" reach a bare `COMMON_WORDS` name.
  - Add both as None cases. Owner: backend/tester.

## 4. Fixed in this audit
| Finding | File / function | Test |
| :-- | :-- | :-- |
| G2T070-01 (partial) | `core/voice/talk.py` `turn.live` ("lg.blocked(s.voice_channel.id)" → "loop_paused") | `test_voice_turns_keep_the_loop_breaker_armed` extended: with the scope tripped, a 4th voice turn gives no post, no engine run and `talk_dropped reason=loop_paused` |
| G2T070-02 | `core/voice/session.py` `tick` ("self.clock() - (self.notes_after or self.start_ts) >= GUARD_S") | new `test_guard_counts_from_notes_start` |
| G2T070-03 | `core/voice/session.py` `_process` ("end_ts + talk.ARM_S", "first < arm[1]") | new `test_arm_window_uses_speech_time` |

Each new or extended test was mutation-checked: with its fix reverted it fails (1 failed), and with the fix restored it passes. All three tests are in `tests/voice/test_talk.py`. The tester's `test_talk_acceptance.py` was not touched.

- `tests/voice`: 180 passed, 3 xfailed (tester DEFECT-001/002).
- Full suite: started after the last code edit and still running at handoff (about 24% done, no failures so far; the run is slow). Main thread: confirm its summary line.

## 5. Checked, no finding
- **Consent order on auto-start.** `join` → `_capture_check` → `_capture_open` posts the notice before `_begin` sleeps `voice_notice_delay_s` and calls `start_recording`. Music joins use `join` (`test_music_join_starts_talk_and_plays_during_talk_only`). A failed check leaves a TTS-only session.
- **Bots never captured.** `present()` drops bots, `on_voice_state` returns for bots, and `ConsentSink.write` requires `uid in s.allowed`.
- **Opt-out races.**
  - `drop_user` pops `armed`.
  - `_process` re-checks `is_allowed` after STT, with no await before `_spawn`.
  - `turn.live()` runs both before and after `send`.
- **Discard.** An unaddressed result returns from `_process` without logging. The `talk_*` log fields are session, user, agent, reason, ms and error type only. A worker exception logs `type(e).__name__`.
- **Prompt injection.** `dispatch` sends `trigger="human_message"` with no attachments or previews. Taint and approvals are unchanged. The per-message gate is channel-only (`Gate.channel_ok`), and `_check_channel` enforces it at join.
- **Post safety.** `allowed_mentions=notice.NONE` and `suppress_embeds=True`. `sanitize_text` folds newlines. The text is capped at 1800 after escaping.

## 6. Owner-accepted residuals
The real trigger set was dumped with `talk._names(FilePersonaRegistry.load('prompts', ...), '')`. These still trigger, and the owner must sign them off in the spec:
- English names: `bank`, `bass`, `pin`, `pim`, `mali`, `tara`, `tek`.
- Bare Thai names: `มะลิ`, `ฟ้าใส`, `เบส`, `เทค`, `เดฟ`, `ธารา`, `สายชล`.
- Example: during music, "เบส เบาลงหน่อย" (turn the bass down) routes to the Bass persona and is posted.

"Praw is …" (speech about a persona that starts with its name) is inherent to the name-start rule.

## 7. Conditions before go-live
1. Spec gets owner sign-off lines for the trigger set (§6), the 8 s arm, and the final notice wording (G1T070-01/04/05). Owner: sa/main.
2. The rest of G2T070-01 (voice turns feed the loop breaker in `engine.run`) and G2T070-04 are fixed test-first. Owner: backend.
3. G2T070-05 is decided by the owner. If the decision is "no trigger", fix it.
4. G1T070-10 probe P-VT1 is run, owner present.

## 8. Missing context
`<PROJECT_ROOT>/CLAUDE.md`, `<PROJECT_ROOT>/.claude/rules/security.md` and `~/.claude/team/rules/employee/security.md` are absent. Defaults were used. The Project Book index was not opened, because the brief gave all inputs.

## 9. Audited files
md5 taken at the end of the review (after the fixes):

```
dac17df0fad7d429dce244b101efbfa1 core/voice/talk.py
08eb9ecdec06b7c565669a9dd657145c core/voice/session.py
75215f5ad1144717e60c574717e1b937 core/voice/notice.py
1171c50350da90e2750149eee0c50e0f core/voice/ext.py
1c504b480b87994ce13a78dc348ac285 core/voice/sink.py
741a0b29998e90255415aab6c63bb1e1 core/voice/tts.py
fad5c0450192e86375a117549bf3294b core/gate/reply_gate.py
213423f75102e514c9bac8a7a806c7ed core/gate/ext.py
d6424b2dcb911b29aa837eec3597a4c6 core/discord/strings.py
6961a6d96f3db4483ee4ba81929e5cb0 tests/voice/test_talk.py
```

The tester was editing `tests/voice/test_talk_acceptance.py` in parallel, so it is not listed.
