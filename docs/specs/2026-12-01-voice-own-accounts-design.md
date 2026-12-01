# Voice: each persona speaks with its own account — design (TASK-072)

Owner-approved, 2026-12-01.

## Contents
- Intent · Decisions · Defaults chosen by main (owner may change) · Constraints · Left to the sa spec

## Intent
"One person, one account": in a voice channel every AI persona joins and speaks with its own Discord bot account, so who said what is unambiguous (in Discord and in the transcript). Praw acts as the founders' secretary and follows them into voice.

## Decisions (owner)
- D1 A persona may join a voice channel on its own whenever it wants to talk; no invitation is needed. When a persona answers a voice turn, it speaks with its own bot account (joining that channel first if it is not there).
- D2 Each persona has its own TTS voice (distinct Gemini voices, matching the persona).
- D3 Praw follows every member who has the Discord role **Founder**: when a founder joins a voice channel, Praw joins it too (as secretary). The role is managed in Discord, not in code.
- D4 Transcript lines (voice-transcripts/*.txt) name the persona that actually spoke.

## Defaults chosen by main (owner may change)
- Listening stays on Praw's connection only: one capture, the existing consent notice / opt-out / delay flow unchanged. Other persona accounts never record.
- A persona account that joined to talk leaves after 10 minutes without speaking, or when the channel has no humans left, or when Praw's session ends.
- Music stays on Praw's connection.
- Per-persona voice is set in the persona file frontmatter (`voice:`), with a default chosen per persona; unknown voice falls back to the global TTS_VOICE.
- Founder role is found by name (`FOUNDER_ROLE_NAME`, default "Founder"), like APPROVER_ROLE_NAME.

## Constraints
- Discord: one voice connection per bot account per guild; each persona bot needs Connect + Speak on the allowlisted voice channels (owner sets permissions).
- DAVE on every connection (davey 0.1.7 pin, core/voice/pycord_patch.py applies process-wide).
- Voice channel allowlist and all TASK-070 consent conditions (S1212-*, G1T070-*, G2T070-*) stay.
- Only Praw's connection receives audio; persona accounts must not start recording.
- Voice-only replies (_VoiceHold) and the text fallback stay, posted by the speaking persona.
- Loop breaker still sees voice turns.

## Left to the sa spec
- How persona clients get a voice connection (app.client_for(pid)) and a per-persona Speaker/queue; what happens if a persona client cannot connect (fallback: Praw speaks with that persona's voice, transcript still names the persona).
- Founder follow rules when founders are in different channels (Praw can be in one channel per guild), when Praw is already busy (music, notes), and with the 10-minute idle rule.
- Whether the discord_music join/leave tool joins with the calling persona's own account.
- Voice choice list and defaults per persona.
