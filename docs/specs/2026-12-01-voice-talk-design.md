# Voice talk — design (TASK-070)

Owner-approved design, 2026-12-01. Input for the sa spec.

## Contents
- Intent · Goals · Non-goals / anti-goals · Approaches · Decisions · Constraints · Left to the builder

## Intent
Members in a voice channel talk to the AI personas by voice. A persona hears its name, answers in the voice text chat and speaks the answer (TTS). The voice persona is the same persona as in text chat: same prompt, memory and tools (for example "พราว เปิดเพลง ..." plays music).

## Goals
- Listen as soon as the bot joins a voice channel (owner choice), under the existing notice + opt-out consent flow.
- Answer only when an utterance starts with a persona name (owner choice), Thai or English form ("พราว", "Praw").
- Addressed utterances are posted in the voice text chat as `🎙️ <speaker>: <text>` so everyone sees what the bot heard, then routed to that persona like a typed message.
- The reply is posted as text and spoken by the existing TTS path.
- Reply latency target: about 3-6 s from end of speech to start of audio.

## Non-goals / anti-goals
- No Gemini Live / audio-to-audio model (approach B rejected: bypasses persona, memory and tools).
- No answering every sentence; no wake word.
- Failure even if it works: storing audio, storing or posting utterances that did not address a persona, listening to anyone before they got the notice, or speaking over music.

## Approaches
- **A (chosen):** reuse the voice capture pipeline (ConsentSink, silence flush, STT adapter, opt-out) in a "talk" mode; addressed segments become persona turns; replies use the existing Speaker.
- B: Gemini Live audio-to-audio. Fast and natural, but a new provider path without persona tools/memory. Rejected.
- C: a separate listener outside the consent pipeline. Rejected (privacy).

## Decisions
- D1 Trigger: persona name at the start of the utterance (first few words), matched against each persona's Thai and English names; the name prefix is stripped before the text reaches the persona.
- D2 Start: auto when the bot joins voice, with the existing notice embed, opt-out button and `VOICE_NOTICE_DELAY_S` delay; late joiners are notified before their audio is used (existing late-join flow).
- D3 Unaddressed utterances: transcribed, checked for a name, then discarded at once. Not stored, not posted, not logged as text.
- D4 Addressed utterances: posted as `🎙️ <speaker>: <text>` (mentions off) and routed through the normal reply path as that member's message in the voice text chat.
- D5 During music: reply as text only (current Speaker behaviour `tts.skipped reason=music`).
- D6 No audio is stored; transcripts of addressed turns live only as the posted chat message and normal conversation history.
- D7 Meeting-notes recording keeps working; when both are on they share one capture.
- Gates already on in `.env.local`: `VOICE_LIVE_CAPTURE=true`, `GEMINI_PAID_TIER_CONFIRMED=true`, `STT_PROVIDER=gemini`.

## Constraints
- Existing consent rules (spec §12.12.22 S1212-01..11) stay: no notice no capture, opt-out re-check before every STT request, consent-gap fail-closed.
- DAVE: receive must decrypt with davey 0.1.7 (pinned 2026-11-30); not yet verified live for receive.
- One voice session per guild (existing VoiceManager).

## Left to the builder
- Silence threshold / max utterance length tuning for talk mode.
- Name matching details (punctuation, STT spelling variants).
- How the synthetic turn enters the engine (reuse the message pipeline vs a direct engine call), as long as reply gate, tools and history behave as for typed messages.
