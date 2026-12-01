# TASK-072 acceptance: voice own accounts

## Contents
- Verdict
- Requirement to test to result
- Exploratory cases
- Defects and residuals
- Real command output
- Not verifiable offline

## Verdict
CONDITIONAL_PASS. All offline requirements are covered and green. Conditions: live probes P-VO1..3 and G1T072-02 (DAVE with talkers) are still to run before go-live (cannot run here: no Discord, no bot restart). No Critical/High defects.

## Requirement to test to result
Builder tests are in `tests/voice/test_own_accounts.py` (T) and `tests/test_reply_gate.py` (RG). Tester additions are in `tests/voice/test_own_accounts_wiring.py` (W).

| Requirement | Test | Result |
|---|---|---|
| Persona `voice:` parse (valid, unknown, missing, non-string); 20 prompts distinct and valid | T test_persona_voice_parse, test_prompt_files_use_distinct_voices | pass |
| `_speak` picks the persona voice, else TTS_VOICE | T test_speak_uses_persona_voice_else_default | pass |
| Talker connect, reuse, self-deafen, idle, close_all, kept after stop without leave | T test_talker_* | pass |
| Fallback to Praw with persona voice: no_client, no_permission, timeout, error, cap 0, cooldown | T test_fallback_to_praw_*; W test_no_persona_client_and_cap_zero | pass |
| Stale session after connect, young link not evicted (07b), LRU, moved link disconnected (08), music during connect | T five tests | pass |
| Only Praw records (G1T072-01): real patched method refuses a persona vc, ConsentSink gets nothing, Praw vc records, `start_listening` alias guarded | T test_recording_guard_*, test_consent_sink_* | pass |
| Founder follow: notice before capture, allowlist, busy rules, move after leave, 30 s gap, one pending task, two founders one move (04), most-founders pick | T test_follow_* | pass |
| Mute after /voice leave and after kick, lasts until the founder leaves (sign-off 05) | T test_mute_* | pass |
| Hourly cap 10, one admin line (07a) | T test_rate_cap_* | pass |
| Role by name; 0 or >1 match, managed, @everyone give follow off plus admin line; blank off; same-name other id is not a founder; role events re-resolve (03 + sign-off) | T three tests | pass |
| Startup: resolve at ready, then follow a founder already in voice (restart); role events registered; INTAKE_ID set | W test_startup_resolves_the_role_* (new, was untested) | pass |
| Notice has the auto-join sentence EN+TH within 2000 chars (06) | T test_notice_names_the_auto_join... | pass |
| Transcript names the answerer; disabled persona names Praw | T test_transcript_names_the_answering_persona | pass |
| _VoiceHold text fallback posted through the persona's client | RG test_voice_hold_fallback_text_is_posted_through_the_answering_persona | pass |
| Persona clients have voice_states, no message_content/members | tests/acceptance_b1/test_coexist.py | pass |
| Config bounds and defaults | T test_config_* | pass |

## Exploratory cases (all pass, W file)
- Founder holding two roles (Staff + Founder): is a founder.
- Two roles named Founder: follow off, warning and admin line (T).
- Founder ping-pong c2 to c3 to c2 inside the 30 s gap: no second move inside the gap, one pending task, after the gap exactly one more join on the last channel.
- Persona client missing and cap 0: no connect attempt, Praw speaks once.
- Praw kicked while a founder is inside: muted, does not return (T).
- Restart with the founder already in voice: startup scan joins that channel with origin `follow`, and the notice path is the same `join` (W).

## Defects and residuals
No defects. Low residuals, not blocking:
- R-1 (Low, by design): a network drop of Praw's own voice connection is reported as `disconnected` and mutes that channel while a founder is in it, so she will not return until the founder leaves. Same code path as a human kick; the founder can use `/voice join`.
- R-2 (Low, note): spec says `FOUNDER_ROLE_ID` (Gate 1 G1T072-03) was dropped by the owner sign-off (name only); code matches the sign-off.
- Test flake (not TASK-072): `tests/acceptance_code/test_worker_sandbox.py::test_p_ct8_and_denials_under_production_profile` and `tests/acceptance_tools/test_e2e_cmd.py::test_memory_watchdog` failed in the full run (load, 11 min) and pass alone. Neither file is in the diff.

## Real command output
`.venv/bin/python -m pytest -q tests/voice tests/test_reply_gate.py tests/acceptance_b1` -> `359 passed in 48.02s`
`.venv/bin/python -m pytest -q tests/voice/test_own_accounts_wiring.py` -> `3 passed in 0.63s`
Full suite (log `/private/tmp/claude-501/-Users-pakawat-tan-Desktop-Employee/905acc71-c6dd-4ebe-bc60-ed7902d95e2b/scratchpad/t072-tester-full.log`), started before the W file existed so it is not counted: `2 failed, 3622 passed, 20 skipped in 689.59s (0:11:29)`.
The two failures re-run alone: `2 passed in 12.74s`.

## Not verifiable offline
P-VO1 (persona audible with DAVE), P-VO2 / G1T072-02 (talkers deafened, TTS from talkers only `sink_not_allowed`, no `receive_failed` over three join/leave cycles), P-VO3 (founder joins, Praw follows, notice precedes capture). Gender-to-voice mapping (OQ-2) needs the owner's ear. `ch.members` for the intake needs the member cache in a real guild.
