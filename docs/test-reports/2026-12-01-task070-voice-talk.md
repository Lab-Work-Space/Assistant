# TASK-070 voice talk: independent acceptance (2026-12-01)

## Contents
- [Verdict](#verdict)
- [Results](#results)
- [Requirement to test](#requirement-to-test)
- [Exploratory](#exploratory)
- [Defects](#defects)
- [Not verified](#not-verified)

## Verdict
CONDITIONAL_PASS. All builder and regression tests pass; two defects found (one Medium: honorific coverage). G1T070-10 (live probe) is still open.

## Results
- `.venv/bin/python -m pytest -q tests/voice tests/test_reply_gate.py` -> `216 passed, 3 xfailed in 8.07s`
- `.venv/bin/python -m pytest -q tests/voice/test_talk_acceptance.py` -> `14 passed, 3 xfailed in 4.95s`
- `.venv/bin/python -m pytest -q` (full, started before the acceptance file was added) -> `3512 passed, 20 skipped in 692.95s (0:11:32)`

## Requirement to test
| Request item | Test | Result |
| :-- | :-- | :-- |
| Listen once the bot joins, notice + delay + opt-out | test_talk: join_opens_talk_notice_first..., optout_* | pass |
| Answer only when utterance starts with a name | test_address, test_address_edges | pass |
| Post "🎙️ name: text" | test_addressed_turn_posts_and_dispatches, test_sanitising_name_and_text | pass |
| Discard unaddressed; nothing stored/logged | test_unaddressed_* (G1T070-08) | pass |
| Text-only replies while music plays | test_music.py music_join_starts_talk..., tts.skipped reason=music | pass |
| No audio stored | spec D6; no code path writes pcm (not separately asserted) | by review |
| Role words never trigger | test_address, constants test | pass |
| Bare common Thai names need honorific or English | test_address | partial: see DEFECT-001 |
| Name only then pause: next utterance within 8 s | test_name_only_arm | pass |
| Music + talk + notes all on | test_music_talk_notes_all_on (new) | pass |
| Gate 1 G1T070-01..09 | test_talk.py, test_reply_gate.py | pass |
| Regressions: music, TTS, notes start/stop, consent, typed reply gate | full suite | pass |

## Exploratory
Run against the real prompts/ personas (20 personas, 77 trigger names): "Praw." / "praw!!!" / "พราว," -> name only; "pRaW play" ok; empty, blank, "..." -> None; "สวัสดีครับ พราว" -> None (not at start, by spec); "พราวครับ ช่วย" body "ครับ ช่วย"; "พี่ คิว เช็คหน่อย", "น้อง ฝน" -> None.

## Defects
- DEFECT-001 Medium (owner request partly unmet): only the one honorific in each persona alias list works. OK: น้องฝน, พี่คิว, น้องพลอย, น้องปิ่น, น้องส้มโอ, พี่แบงค์. Not matching: พี่/คุณฝน, น้อง/คุณคิว, พี่/คุณพลอย, พี่/คุณปิ่น, พี่/คุณส้มโอ, น้อง/คุณแบงค์. A spaced honorific ("พี่ คิว") never matches. Repro: `talk.address("พี่ คิว เช็คหน่อย", FilePersonaRegistry.load("prompts","praw","x"), "")` returns None. Fix: accept {น้อง,พี่,คุณ} + optional space + a COMMON_WORDS name. Owner: backend. Strict xfail `test_spaced_honorific_triggers`.
- DEFECT-002 Low: "Praw's idea" gives body "s idea". Strict xfail `test_apostrophe_not_in_body`.
- Note Low (owner choice): English "pin it" routes to Pim, "bass line" to Bass.

## Not verified
- G1T070-10 live DAVE probe with owner present (pre-go-live gate).
- "No audio stored" asserted only by code review.
