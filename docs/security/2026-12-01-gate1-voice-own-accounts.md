---
title: "Security Gate 1 — TASK-072 voice own accounts"
date: 2026-12-01
status: conditional
verdict: CONDITIONAL_APPROVE
spec: docs/specs/2026-12-01-voice-own-accounts-spec.md
design: docs/specs/2026-12-01-voice-own-accounts-design.md
---

# Security Gate 1 — TASK-072 (voice own accounts)

## Contents
- [1. Verdict](#1-verdict)
- [2. Domain results](#2-domain-results)
- [3. Findings](#3-findings)
- [4. Conditions G1T072-01..08](#4-conditions)
- [5. Checked, no finding](#5-checked-no-finding)
- [6. Residuals](#6-residuals)
- [7. Missing context](#7-missing-context)

## 1. Verdict
**CONDITIONAL_APPROVE.** The spec adds no new recording path. Founder follow goes through `join` → `_capture_check` → `_capture_open`, so the notice, the delay, opt-outs and the consent_gap fail-closed path all still apply. No tool or model input chooses a channel. The weak spots:
- the guarantee that only Praw records rests on a source scan;
- follow decisions race each other;
- the founder role is matched by name on every event;
- the mute can be undone without any human action;
- follow starts captures in channels where nobody invoked the bot, and the notice does not say this.

The build may start. G1T072-01, 03, 04, 05 and 07 must be in code and tests before Gate 2. G1T072-06 needs owner sign-off before go-live. G1T072-02 and 08 must pass before go-live.

Code is cited by function name plus a quote. Line numbers are hints only.

## 2. Domain results
| Domain | Result |
| :-- | :-- |
| Only Praw records (B2-D2 for capture) | PASS by design. The proposed enforcement is weak (F-01) |
| Consent order on follow captures | PASS (same `join` path). Disclosure gap (F-05) |
| Founder identity | FAIL (F-03) |
| Follow concurrency, mute, flapping | FAIL (F-02, F-04, F-06) |
| Talker channel scope, permissions | PASS. Note on talkers moved by a human (F-07) |
| DoS (20 bots, connect churn) | PASS with gaps (F-06) |
| DAVE on many connections | Not verified (F-08) |
| Prompt injection → join or move | PASS: no channel argument anywhere; joins are bounded to the session channel |
| Logs | PASS: ids and exception class only |
| Secrets, supply chain, native memory, containers | N/A: no new secret, dependency or native code |

## 3. Findings
- **F-01 Medium: "only Praw records" is enforced only by a source scan.** Spec §6 tests that `talkers.py` contains no `start_recording`, `listen` or `recv`. That is a denylist on one file (global rule 6). Every persona client is a full `discord.Bot`, and `app.bots[pid].voice_clients` can be reached from any module. Today the only runtime call is `_begin`: "s.vc.start_recording(ConsentSink(s), ...)". `s.vc` comes from `vch.connect()` on the intake member's channel object. Nothing stops a later change from recording on a persona's vc. Mitigating evidence: in py-cord 2.8.1, `SocketReader(..., start_paused=True)` keeps receive paused until `start_recording`.
- **F-02 Medium: follow is not single-flight.** Each `on_voice_state_update` runs as its own task. `_follow` awaits `stop("follow_move", leave=True)` and then `join`. Two founder events, or `_follow` racing `_follow_next`, can both pass "now - _last_move < 30 s" and both stop and join. The result is a double stop, a wrong channel, or a `voice_busy` that leaves Praw nowhere.
- **F-03 Medium: founder by name on every event.** `is_founder` takes any role with `r.name == name`. Anyone with Manage Roles can create a second "Founder" role below their own top role and give it to themselves. That person then decides which allowlisted channels Praw enters and captures automatically. The spec says this is "same residual as APPROVER_ROLE_NAME", but it is not. `_intake_ready` prefers "c.approver_role_id", resolves the role once at ready and refuses with `approver_role_invalid`. The founder rule has no id option and no resolve at ready, and it accepts any duplicate.
- **F-04 Medium: the mute can be undone.** A human runs `/voice leave` or kicks Praw. The channel is muted only "removed when no founder is in it". If the founder steps out and back in, Praw re-enters and captures again, against the human decision. `_follow_next` also runs after a "command" or "disconnected" stop. Global rule 11 applies: a stop verb must hold while the subject's own loop runs.
- **F-05 Medium (owner): follow captures channels where nobody invoked the bot, and the notice says nothing about it.** Before this change, a capture needed a human action in that channel (`/voice join` or the music tool). With follow, a founder walking in, or a bot restart (the startup `_follow_next`), starts a talk capture. Everything said by every non-opted-out person present goes to Gemini STT. The notice is a text embed in the voice chat with `allowed_mentions=NONE`, and people in voice may never look at it. The talk notice does not say that Praw joins automatically and follows founders.
- **F-06 Low: DoS bounds.**
  - Follow: the 30 s gap alone allows about 120 moves an hour. Each move writes a `voice_sessions` row, a notice, and a consent_gap admin line when the gap is present. The bound resets on every restart, and the startup follow runs on each restart.
  - Talkers: with cap 4 and LRU, typed or spoken turns addressed to five or more personas in turn cause a disconnect and a connect on every reply. This is bounded only by the per-user and per-channel rate limits.
- **F-07 Low: talker moved by a human.** Talkers do not listen to `on_voice_state`. A talker that someone with Move Members drags elsewhere stays in that channel until idle. Step 2, "else drop it", must call `disconnect()`, not only forget the link.
- **F-08 Medium (pre-live): DAVE and attribution with many connections.** Every talker join or leave changes the DAVE MLS group on Praw's connection, and with it the epoch. The risks are `rx_dave_fail` → `receive_failed`, which disables capture until restart, and an SSRC→uid mix-up that maps a talker's TTS to a human uid. That would admit TTS as a member turn, which is the echo loop. "Bots are never in `allowed`" holds only if the mapping is right. Self-deafen: `VoiceChannel.connect` has no `self_deaf`, so the spec's separate `change_voice_state` leaves a short undeafened window. That is harmless while receive stays paused (F-01).

## 4. Conditions
| ID | Condition | Acceptance | Owner sign-off |
| :-- | :-- | :-- | :-- |
| G1T072-01 | Runtime guard instead of the source scan: `pycord_patch.apply()` wraps `VoiceClient.start_recording` so that it raises `RuntimeError` unless the vc's client is `app.intake` (compare the user id). The guard fails closed if the intake is unknown. `tools/spikes/stt/recorder.py` is not imported by runtime code. | Test: a vc whose `client` is a persona bot raises on `start_recording`, and `ConsentSink` receives nothing. Praw's vc still records. The test drives the real patched method (global rule 29), not a fake. | No |
| G1T072-02 | Live probe P-VO2 is extended. While Praw captures, two talkers join and leave three times. | The probe record shows: no `receive_failed`; Praw `rx_dave_fail`/`rx_unready` counts per epoch change are recorded; the talker uids appear only as `sink_not_allowed`; no STT budget row and no 🎙️/transcript line attributed to a human during talker speech. | No (pre-live) |
| G1T072-03 | The founder role is resolved once at intake ready. Add `FOUNDER_ROLE_ID`, preferred over the name. A name must match exactly one role that is not managed and not @everyone. Zero or several matches → WARNING `voice.founder_role_invalid` plus an admin line, and follow off. `is_founder` compares `r.id`. | Tests: two roles named "Founder" → follow off and the warning; a managed or @everyone match → off; the id wins over the name; a member holding a same-named role with a different id is not a founder. | Yes, if the owner keeps name-only matching |
| G1T072-04 | `_follow` and `_follow_next` run under one `asyncio.Lock` held across decide → stop → join. `_last_move` is set before the first await. At most one pending `_follow_next`. | Test: two founders join two allowlisted channels concurrently → exactly one `stop("follow_move")` and one `join`. The second event is skipped or scheduled, never a second move. | No |
| G1T072-05 | A mute from "command" or "disconnected" lasts until the muted channel has no humans, not only no founders. `_follow_next` after such a stop never re-enters the muted channel. | Test: `/voice leave` → the founder leaves and re-enters → no join. Probe (global rule 11): with the follow loop running for 60 s after `/voice leave`, Praw does not return. | Yes (mute lifetime) |
| G1T072-06 | Follow disclosure. The talk notice (EN and TH) states that Praw joins automatically when a founder joins, may stay, and that `/voice optout` works before any session. The owner approves auto-start captures with no human command in that channel, including at restart. | String test asserts the auto-join sentence in both languages. The spec carries an owner sign-off line for the wording and for auto-start. | Yes |
| G1T072-07 | Bounds. (a) Follow moves are capped per hour (for example 10). Over the cap → follow paused for the hour, with one admin line. The startup follow counts toward the cap. (b) A talker link younger than 60 s is never evicted; the new persona falls back to Praw (`reason=cap`). | Tests: the 11th move within an hour → `follow_skipped reason=rate` and one admin line; five personas addressed in turn within 60 s → at most 4 connects, the rest `persona_fallback reason=cap`. | No |
| G1T072-08 | Talker scope. A link whose channel differs from `s.voice_channel` is disconnected, not only dropped. Operations: persona roles get Connect and Speak only as overwrites on allowlisted voice channels, and no Move, Mute or Deafen Members and no Administrator. Each persona's `permissions_for(me)` is recorded in the go-live checklist. | Test: a fake link moved to another channel → `disconnect()` called and `persona_left reason=disconnected`. operations.md lists the overwrite rule. | No (devops checklist) |

## 5. Checked, no finding
- `app.listen` registers `on_voice_state_update` on the intake only ("pid = persona_id or self.intake_persona"). The new `voice_states` intent on persona clients adds events but no handler. There is no 20x follow or 20x late-join.
- `refuse(ev)` is silent for events without `response`, so gated voice-state events never post.
- G2T070-01 is now fixed in code: `engine.run` uses "agent_turn = req.trigger in AGENT_TRIGGERS or req.voice". The loop breaker sees voice turns.
- `present()` drops bots, and `on_voice_state` returns early for bots. Talkers never get a notice row and are never admitted.
- `_capture_check` and `_capture_open` fail closed on follow joins. If the notice post fails, there is no capture and the session is TTS-only. Opted-out founders and members stay out of `allowed`.
- The _VoiceHold fallback is already posted through `sinks.for_channel(ch, persona)`.
- Follow targets pass `_check_channel` (guild plus allowlist). Talkers connect only to `s.voice_channel` and re-check after the await (step 7).
- `reconnect=False`, the 10 s timeout and a 600 s cooldown on failure prevent talker reconnect loops. `VOICE_MAX_PERSONA_LINKS=0` is a working kill switch, and an empty `FOUNDER_ROLE_NAME` turns follow off.
- Logs: the new events carry ids, reasons and the exception class only.

Note (functional, not gated): `_speak` should re-check `music.playing` after `talkers.get`, because a connect can take 10 s. Without that check, TTS can play over music.

## 6. Residuals (accepted by design)
- A founder's own presence decides which allowlisted channel gets captured (D3).
- Following an opted-out founder captures the other people present who were notified (OQ-3).
- Anyone who can type in a voice channel's text chat can make a persona join, bounded by cap, cooldown and rate limits.
- If the role-name match is kept, anyone with Manage Roles can become a founder (see G1T072-03).

## 7. Missing context
`<PROJECT_ROOT>/.claude/rules/security.md` and `<PROJECT_ROOT>/CLAUDE.md` are absent. The Project Book was not opened because the brief gave all inputs.
