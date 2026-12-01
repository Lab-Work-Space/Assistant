---
title: "Security Gate 1 — TASK-070 voice talk"
date: 2026-12-01
status: conditional
verdict: CONDITIONAL_APPROVE
spec: docs/specs/2026-12-01-voice-talk-spec.md
design: docs/specs/2026-12-01-voice-talk-design.md
---

# Security Gate 1 — TASK-070 (voice talk)

## Contents
- [1. Verdict](#1-verdict)
- [2. Domain results](#2-domain-results)
- [3. Findings](#3-findings)
- [4. Conditions G1T070-01..10](#4-conditions)
- [5. Checked, no finding](#5-checked-no-finding)
- [6. Residuals](#6-residuals)
- [7. Missing context](#7-missing-context)

## 1. Verdict
**CONDITIONAL_APPROVE.** The consent order on auto-start is sound. `_begin` waits `VOICE_NOTICE_DELAY_S` before `start_recording(ConsentSink(s), ...)`, and joins started by the music tool go through the same `join` → `_capture_check` → `_capture_open` path. The weak spots are:
- the trigger can fire falsely, so speech that did not address a persona gets posted;
- consent gaps between the talk and notes modes;
- the echo loop defeats the loop breaker;
- the DAVE receive path has not been verified.

The build may start. G1T070-01..09 must be in the code and tests before Gate 2. G1T070-10 must pass before go-live.

Code is cited by function name plus a quote. Line numbers are hints only.

## 2. Domain results
| Domain | Result |
| :-- | :-- |
| Consent order / auto-start (incl. music join) | PASS. See F-02 and F-03 for mode gaps |
| Late joiners / rejoin | FAIL (F-02, F-03) |
| Opt-out re-checks | PASS with a gap (F-06) |
| Discard guarantee | FAIL (F-01 false triggers, F-04 arm, F-05 chunk vs sentence). The test needs F-08 |
| Prompt injection | PASS. `engine.py` "body.append(wrap_untrusted(text, src, ...))" wraps the human_message. Taint, tools and approvals are unchanged |
| 🎙️ post mention/markdown | PASS for the text; FAIL for the name (F-07) |
| DAVE receive | Not verified (F-10). Talk-mode failure is silent for privacy, not open |
| Log content | PASS by spec 5.4. The test needs F-08 |
| TTS echo loop | FAIL (F-09) |
| Secrets / supply chain / native memory / containers | N/A. No new dependency, secret or native code |

## 3. Findings
- **F-01 Medium: common-word aliases trigger on speech that addressed no persona.** Spec §3.4 matches every `Persona.aliases` entry at the start of the utterance, and voice has no Tier 2. Aliases include generic words: `backend`, `frontend`, `qa`, `tester`, `devops`, `tech lead` (Bank, Fon, Qew, Dev, Tek), `bank`, `bass`, `pin`, and Thai words such as `ฝน` (rain), `คิว` (queue), `มะลิ`, `ส้มโอ`, `พลอย`, `ฟ้าใส`, `แบงค์` (banknote). Scenario: a member tells a colleague "Backend is down again, …". The sentence is posted publicly as 🎙️, stored in history and run by Bank. The design names this outcome as a failure ("posting utterances that did not address a persona").
- **F-02 Medium: a rejoin after the notes upgrade skips the notes notice.** `_late_join` re-admits on any delivery row: "if await db.fetchrow(... voice_notice_deliveries ...): s.allowed.add(uid)". Scenario: X gets the talk notice, then leaves. Someone runs `/voice record start`. X rejoins and is admitted at once, so X's speech goes into `segments` and then into the meetings knowledge, although X never saw the notes notice. The same happens to a late joiner who got the talk text and whose `_admit_later` finishes after `_notes_start`.
- **F-03 Low: the late-joiner DM always carries the notes wording.** `_late_join` builds the DM from "strings.voice_notice_text(c.stt_provider)[:3000]". In talk-only mode that text is untrue, which breaks spec §6.4. The spec changes only `late_joiner_text`.
- **F-04 Medium: the arm goes beyond the owner decision.** The owner decision is "answer only when an utterance starts with a persona name". OQ-2 (`ARM_S=8`) also routes the next utterance, which has no name. Scenario: a member calls out to a human colleague whose nickname is พราว, then says something private within 8 s. That sentence is posted as 🎙️. The talk notice says such speech is discarded.
- **F-05 Low: the notice says "sentence" but the unit is a chunk.** A chunk is everything until a `VOICE_SILENCE_FLUSH_MS` pause, up to 30 s. Speech that follows the request in the same chunk is posted with it.
- **F-06 Low: an opt-out during the 🎙️ send is ignored.** Spec §3.5 checks `is_allowed` only before the post. If the member clicks Opt out while `send` is awaited, the turn is still routed to the engine, its tools and history.
- **F-07 Low: the display name in the post is not escaped.** The name passes only `sanitize_name`, which keeps `*_~|`, backticks, `@everyone` and `<@&id>`. Pings are blocked by `AllowedMentions.none()`, but a name such as `<@&role>` renders as a role pill, so the line can look like it came from someone else. `escape_mentions` matches only 17–20 digit ids, so the spec 5.6 case `<@1>` is not "escaped" by it.
- **F-08 Low: the discard test could pass without capturing real output.** Spec 5.6 asserts that no log record contains the transcript. Learned rule 16 says this check must read the emitted output, not a mock of `write_log`.
- **F-09 Medium: a TTS echo is routed as a member turn and resets the loop breaker.** `LoopGuard.human` runs "s.texts.clear(); s.streak, s.rule = 0, None", and `loop.human_gap_turns` seeds to 0. Scenario: Praw's spoken reply starts with "ฝน ช่วย…". A member's open speakers feed it back into their mic, it becomes a turn for Fon, and Fon's reply echoes again. Every echo wipes the R1 repeat history, so only `USER_MAX_RUNS_PER_HOUR=30` per member bounds the loop.
- **F-10 Medium (pre-live): DAVE receive and attribution are unverified.** STT returning intelligible text is not enough. The real fail-open risk is SSRC→user mis-mapping: an opted-out member's audio attributed to an allowed member would pass `ConsentSink.write` "uid not in s.allowed".
- **F-11 Info:** `reset_capture` must also clear the new `talk`, `armed` and `notes_after` fields. Otherwise an arm survives an automatic stop or a rejoin. The spec lists only `talk`.

## 4. Conditions
| ID | Condition | Acceptance |
| :-- | :-- | :-- |
| G1T070-01 | Voice matching uses an owner-approved trigger set: `name` plus the romanised name per persona. The role-word aliases (`backend`, `frontend`, `qa`, `tester`, `devops`, `dev ops`, `tech lead`, `techlead`) are excluded. The owner signs off on the remaining common-word names (e.g. ฝน, คิว, bank, bass, pin). | `address("Backend is down", …)`, `address("QA ready?", …)` and `address("tester …", …)` return None. The owner sign-off line is in the spec. |
| G1T070-02 | Admission to notes requires the notes disclosure. Keep `s.notes_noticed` (members present at `_notes_start`, plus late joiners sent notes text). A Segment is appended only for a uid in that set. A rejoiner or pending joiner not in the set, while `s.recording`, gets the notes late-joiner text and the delay. | Test: talk notice → leave → notes start → rejoin → speech gives no Segment until the notes text is sent and the delay has passed. |
| G1T070-03 | The late-joiner DM uses the same mode text as the channel message. | Test: a talk-only late join with `dm_ok` gives a DM embed that contains the talk wording and not the retention/notes sentence. |
| G1T070-04 | The arm is off (remove OQ-2) unless the owner signs off on it and the talk notice states it. | Test: name-only, then an un-named utterance within 8 s, gives no send and no dispatch. Alternatively, an owner sign-off line plus a string test showing the notice names the 8 s follow-up. |
| G1T070-05 | The talk notice and `TALK_LINE` describe the posted unit as "what you say until you pause (up to 30 s)", not "sentence". OQ-4 (no deletion on opt-out) is in the notice. The owner approves the final wording. | A string test asserts both phrases in EN and TH. The owner approval is recorded. |
| G1T070-06 | `talk.turn` re-checks `s.is_allowed(uid)` and session liveness after `send` returns, before `loopguard` and `dispatch`. | Test: an opt-out during a `send` await gives `talk_dropped reason=optout` and no dispatch. |
| G1T070-07 | The name goes through `escape_markdown(escape_mentions(sanitize_name(...)))`, the same as the text. | Test: the name `**@everyone <@&123456789012345678>**` appears escaped in `send` content, and `allowed_mentions` is none. |
| G1T070-08 | The discard and log test plants a marker transcript. It captures the root `logging` handler at DEBUG (google-genai and httpx included) plus the real `write_log` file output. It also forces `address` and `turn` to raise. | The marker appears in no captured output stream, the DB, `segments` or `buffer`, including the raised-exception runs. |
| G1T070-09 | Voice turns do not call `loopguard.human` (typing still resumes a scope), so R1 can trip on echo loops. | Test: three near-identical voice turns that produce similar replies give `loop.tripped rule=repeat`. |
| G1T070-10 | P-VT1, before go-live with the owner present: two allowed speakers and one opted-out speaker; talk-only for more than 60 s of silence. | The probe record shows each allowed speaker's text attributed to the right uid, nothing from the opted-out speaker (no STT budget row in their window, no post), and capture still on after the silence. |

F-11 is folded into the builder's tests: assert the reset in the `reset_capture` test.

## 5. Checked, no finding
- `ReplyGate.decide` holds no authorisation logic, only persona selection. `dispatch` bypassing it loses no check. User rate, lock, `MAX_WAITING` and taint move with the tail.
- Praw's own 🎙️ post is dropped at the top of `handle` ("m.author.bot ... persona_by_user_id") before any `buffer.push`. The post never enters history as a persona line.
- The music tool `_gate` requires `trigger == "human_message"` and a member who is in voice. The join posts the notice before capture, and `join` returns None when a capture check fails.
- The Gemini `transcribe_audio` and Cloud STT adapters log no text. The worker logs `type(e).__name__` only.
- The text order `mask_secrets` → `escape_mentions` → `escape_markdown`, then the cap, is correct. `sanitize_text` already folds newlines and `[ ]`, so masked links are impossible.
- Narrowing the silent-packet guard to notes mode is justified: silent listeners would otherwise trip `receive_failed` and disable capture until restart.

## 6. Residuals (accepted by design)
- Audio played into a member's mic is attributed to that member.
- STT can mishear. Irreversible tools stay behind their approval cards.
- Music echoing through open mics is transcribed during talk-only, a cost bounded by the existing caps.
- Each music join with `consent_gap` writes an unthrottled admin line (Info).
- Posts made before an opt-out stay (OQ-4, disclosed under G1T070-05).

## 7. Missing context
`<PROJECT_ROOT>/.claude/rules/security.md` and `~/.claude/team/rules/employee/security.md` do not exist. The defaults were used.
