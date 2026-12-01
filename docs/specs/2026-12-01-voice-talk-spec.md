# Voice talk — specification (TASK-070)

Source: sa Specification Handoff Brief, 2026-12-01. Design: docs/specs/2026-12-01-voice-talk-design.md. Requires security Gate 1. Code is cited as function name + quote; line numbers are hints only.

## Contents
- 1 Module
- 2 Actors and boundaries
- 3 Logic and flows (3.1 session flags, 3.2 state machine, 3.3 per-chunk flow, 3.4 name match, 3.5 addressed turn)
- 4 Sequence diagram
- 5 Contracts (5.1 functions, 5.2 storage, 5.3 strings, 5.4 errors and logs, 5.5 tuning, 5.6 tests, 5.7 invalidated assertions)
- 6 Security and privacy
- 7 Open questions (defaults)
- 7a Owner sign-offs
- 8 Book chapters affected

## 1 Module
core/voice (talk mode) + core/gate/reply_gate.py (split out a forced-persona dispatch). Approach A. No migration. No new env setting.

## 2 Actors and boundaries
- Actors: members in an allowlisted voice channel; Praw's intake client (the only voice client, B2-D2); persona clients (post replies); Google (STT/TTS); the engine.
- Trust boundaries:
  - Discord audio comes into the process. The consent filter is `ConsentSink.write`, which checks `uid in s.allowed`.
  - Audio goes from the process to Google STT.
  - STT text goes into the name matcher. Text that names no persona is dropped there.
  - Addressed text goes to the engine as that member's `human_message`. The engine wraps it in `wrap_untrusted` (core/agents/engine.py `body.append(wrap_untrusted(text, src, ...))`), the same as typed text.

## 3 Logic and flows

### 3.1 Session flags (VoiceSession, core/voice/session.py)
- New `s.talk: bool`: the capture is open and talk mode is on. Set in `reset_capture()` to False.
- `s.recording` keeps its meaning: meeting notes are on. It is only ever True while `s.talk` is True.
- New `s.notes_after: float | None`: the earliest capture time that may go into `segments`.
- New `s.armed: dict[int, tuple[str, float]]`: uid → (persona id, deadline).

| Existing check | Reads after change |
| :-- | :-- |
| `MusicPlayer._play` "recording_active", `_arm_idle`, `_idle_leave` (music.py) | `s.recording` (unchanged). Music plays during talk-only (D5). |
| `on_voice_state` "if s.recording and not s.stopping" → `_late_join` | `s.talk` |
| `optin` "not s.recording" | `s.talk` |
| `stop()` "if s.recording: _stop_recording" | `if s.talk:` end the capture; then write notes only `if s.recording` |
| `record_start` busy "s.recording or other channel" | unchanged |
| `/voice record stop` (`Commands.record_stop`) "s is None or not s.recording" | unchanged check; action changes (3.2 notes stop) |
| `tick()` DAVE guard "not self.last_ts and el >= GUARD_S" | add `self.recording and` (see 6.6) |
| `drop_user` | also `armed.pop(uid)` |

### 3.2 State machine
Idle → Connected(TTS-only) → NoticePending → Listening[talk | talk+notes] → Connected(TTS-only) or Idle.

- **join** (`VoiceManager.join`, called by `/voice join` ext.py and by the music tool tools/discord/music/tool.py `_gate` "err = await mgr.join(member)"):
  1. Connect as today.
  2. Run the capture pre-checks, moved out of `record_start` into `_capture_check(vch, member) -> code|None`, in this order: `live_capture`, `opus_ok`, paid tier ("gemini and not gemini_paid_tier_confirmed"), `notice.consent_gap_present`. On consent_gap: `reask.post` plus the admin line, as today.
  3. If any check fails, stay Connected(TTS-only). join still returns None.
  4. Otherwise call `_capture_open(s, member, notes=False)`.
  5. Signature: `join(member, notes=False)`.
- **_capture_open**: the current `record_start` body, from "INSERT INTO voice_sessions" to "s.tasks.append(self._spawn(self._begin(s)))", with these changes:
  - row `recording` = 1 if notes else 0;
  - notice text = talk text (or the notes text if notes);
  - set `s.talk=True`, and `s.recording=notes`;
  - `notes_after = None` (notes from t0, since the notice itself covers notes).
  - Log `voice.talk_started session channel members notes`.
  - Notice post failure → existing S1212-05 path (row failed, `reset_capture`, admin line). No capture.
- **_begin**: unchanged. It waits `VOICE_NOTICE_DELAY_S`, then calls `start_recording(ConsentSink(s), ...)`, then starts the flusher and worker. Nobody's audio is copied before the notice delay ends.
- **record_start**:
  - Same pre-checks and error codes as today.
  - session None → `join(member, notes=True)`. If `not s.talk` afterwards → return `notice_failed`.
  - session connected but `not s.talk` → `_capture_open(s, member, notes=True)`.
  - `s.talk and not s.recording` → `_notes_start(s, member)`.
  - The result is one capture. `start_recording` is called once per capture (D7).
- **_notes_start**:
  1. Post a new full notes notice in the voice text chat, with a jump link to `s.notice_message_id`. It has no buttons; the original notice's buttons stay bound (S1210-02 binds one message per row).
  2. Post failure → return `notice_failed`; notes stay off and talk continues.
  3. `UPDATE voice_sessions SET recording=1, started_by=?`.
  4. Set `s.recording=True`, `s.segments=[]`, `s.notes_after = clock()+VOICE_NOTICE_DELAY_S`.
- **notes stop** (`/voice record stop` while talking): new `VoiceManager.notes_stop(reason)`.
  1. `collect(force=True)` → enqueue, then `drain()`.
  2. `_note(s)` (unchanged).
  3. `UPDATE voice_sessions SET recording=0, note_path=COALESCE(?,note_path)`; status stays `active`.
  4. Set `s.recording=False`, `segments=[]`, then call the existing `_say` "Recording stopped". `vc.stop_recording()` is NOT called, and the flusher and worker keep running.
- **Full stop** (`stop()`):
  - Triggers are unchanged: leave, empty, disconnected, `max_length`, backlog, `stt_failed`, `start_failed`, `receive_failed`, music idle, `paid_tier_not_confirmed`.
  - Split the work into `_end_capture(s)` and `_write_notes(s, reason)`. `_end_capture` does `stop_recording`, `cancel_tasks`, force flush and drain. `_write_notes` is the existing processing → note → done/failed path.
  - If notes are off, call `_set(s,"done")` and write no note.
  - Without `leave`, the session stays connected TTS-only. Talk does not restart by itself; leave and join again to resume.
- **Late joiner / rejoin**: the existing `_late_join` and `_admit_later`, gated on `s.talk`. The text depends on the mode (5.3). The joiner is admitted only after the delay and the opt-out re-check.

### 3.3 Per-chunk flow (`VoiceSession._process`; worker, flusher and caps unchanged)
- Before STT, keep these as they are: the opt-out re-checks (S1212-02), the paid-tier interlock, retry, and budget record (`NOTE_AGENT_ID`, purpose `stt`).
- Before `transcribe`, compute `end_ts = start_ts + ch.offset_s + len(ch.pcm)/BYTES_PER_S`. This is for the latency log only.
- After STT: if `not text or not self.is_allowed(ch.uid)` → return.
- `clean = sanitize_text(text)`.
- If `self.recording and (notes_after is None or start_ts+ch.offset_s >= notes_after)` → append a Segment, as today. With notes and talk both on, every utterance goes into the notes (D7).
- `hit = talk.address(clean, ctx.personas, cfg.persona_name_suffix)`:
  - hit with a body → `mgr._spawn(talk.turn(mgr, self, ch.uid, clean, pid, body, end_ts))`.
  - hit with the name only (empty body) → `armed[uid] = (pid, clock()+ARM_S)`. Nothing is posted or routed.
  - no hit, and `armed[uid]` exists and has not expired → pop it and route with `body = clean`.
  - otherwise → **discard (D3)**. Nothing is stored, posted, logged or buffered. Talk-only never writes to `segments` or to `ReplyGate.buffer`.
- `ch.pcm = b""` as today. No audio is stored anywhere (D6).

### 3.4 Name match (D1)
New `core/voice/talk.py` `address(text, personas, suffix) -> (pid, body) | None`.
- Name source: `Persona.name` and `Persona.aliases` (prompts/*/X.md frontmatter, e.g. Praw `name: พราว`, `aliases: ["พราว","praw","น้องพราว"]`). The loader already refuses collisions (core/agents/persona.py "alias_collision"). Normalise each name with `normalise()` and remove the suffix, exactly as `ReplyGate.tier1` does.
- Steps:
  1. `base = " ".join(_ZW.sub("", NFC(text)).split())` (no casefold).
  2. Strip leading whitespace and Unicode P* characters.
  3. Drop at most one leading `VOCATIVES` word (reply_gate.py), when whitespace or punctuation follows it, then strip again.
  4. Try every name, longest first: `base[:len(n)].casefold() == n`. The boundary must hold:
     - ASCII name: the next character is missing or not `isalnum()`;
     - Thai name: `_standalone(base[len(n):])` (reply_gate.py, the §12.11 rule).
  5. `body = base[len(n):]` with leading whitespace and punctuation removed.
- A name that is not at the start → no hit. Two names → the first one wins. A voice turn never uses `active_conversation` or Tier 2; every turn needs the name, or the arm from a name-only utterance.
- STT spelling variants are covered by adding aliases to the persona files (owner data). No code fuzzing.
- `ARM_S = 8` is a module constant.

### 3.5 Addressed turn (`talk.turn`): the exact path into the engine
1. Check, in this order: `mgr.session is s and not s.stopping`; member is `s.guild.get_member(uid)` and is still in `s.voice_channel`; `s.is_allowed(uid)`. Any failure → `voice.talk_dropped reason=stopped|not_present|optout`.
2. Post with `s.voice_channel.send(content=f"🎙️ {sanitize_name(member.display_name)}: {txt}", allowed_mentions=notice.NONE, suppress_embeds=True)`, where `txt = discord.utils.escape_markdown(discord.utils.escape_mentions(mask_secrets(clean)))[:1800]` (`mask_secrets` from core/functions/logs/masking.py). Failure → `voice.talk_post_failed`, and the turn is NOT routed.
3. If `ctx.loopguard` exists → `ctx.loopguard.human(s.voice_channel.id)`.
4. Build the shim: `m = SimpleNamespace(id=posted.id, author=member, channel=s.voice_channel, guild=s.guild, content=body, mentions=[], reference=None, attachments=[], embeds=[], webhook_id=None, type=None)`.
5. `await ctx.reply_gate.dispatch(mgr.app, m, pid, "voice_name", voice=True)`.
6. Log `voice.talk_turn session user agent ms=int((clock()-end_ts)*1000)`. Wrap the whole function: any exception → `voice.talk_failed error=type(e).__name__`.

- `ReplyGate.dispatch(app, m, pid, rule, voice=False)` is new. It moves the tail of `ReplyGate.handle` unchanged, from "full = self.buffer.read_full(ch.id)" to the end. It keeps:
  - the context read and push;
  - "app.client_for(pid) is None" → Praw;
  - the per-(channel, pid) lock and `MAX_WAITING`;
  - `user_max_runs_per_hour`;
  - `sinks.for_channel`;
  - `engine.run(AgentRequest(trigger="human_message", human_actor=..., author_name=...))`;
  - `conversation.touch`;
  - `buffer.push` of the reply;
  - `ctx.voice.after_reply(guild, uid, persona, res.text, ch.id)`.
- With `voice=True`: `att, pv, img = (), (), []`. This skips `refs` and `previews`, which would sleep and call `fetch_message`.
- `handle` becomes: decide → if pid is None, push and log silent (as today) → else `await self.dispatch(app, m, pid, rule)`. The order is unchanged.
- core/gate/ext.py `init` also sets `ctx.reply_gate = gate`.
- The result:
  - tools, history, taint (`start_tainted` from other humans' buffered lines) and `tctx.urls` / `mention_ids` behave as for typed text;
  - the music tool works, because its `_gate` requires `trigger == "human_message"` and the member in voice;
  - `Speaker.after_reply` speaks the reply, because the channel id is the voice channel id and the member is in voice;
  - while music plays, the reply is text only (`tts.skipped reason=music`, D5).
- Praw's own 🎙️ post reaches `handle` and is dropped by "m.author.bot / persona_by_user_id", so a turn is never routed twice.

## 4 Sequence diagram
```mermaid
sequenceDiagram
    participant U as Member (allowed)
    participant K as ConsentSink + flusher
    participant W as STT worker (_process)
    participant G as Google STT
    participant T as talk.turn
    participant C as Voice text chat
    participant R as ReplyGate.dispatch
    participant E as Engine (persona)
    participant S as Speaker (TTS)
    U->>K: PCM packets (uid in allowed? else dropped)
    K->>W: Chunk after VOICE_SILENCE_FLUSH_MS silence or VOICE_CHUNK_S
    W->>W: is_allowed(uid) re-check (S1212-02)
    W->>G: WAV 16 kHz mono
    G-->>W: text (untrusted)
    W->>W: is_allowed re-check; address(text)
    alt no name and no arm
        W->>W: discard (no store/post/log)
    else name + body
        W->>T: spawn(uid, clean, pid, body)
        T->>T: session live, member present, is_allowed
        T->>C: "🎙️ name: text" (mentions none, masked, escaped)
        alt post failed
            T->>T: log voice.talk_post_failed, stop
        else posted
            T->>R: dispatch(shim m, pid, "voice_name", voice=True)
            R->>R: lock, MAX_WAITING, user rate, buffer
            R->>E: AgentRequest(trigger=human_message, text=body)
            E-->>C: persona reply (persona client)
            R->>S: after_reply(guild, uid, persona, text, voice channel id)
            alt music playing
                S->>S: tts.skipped reason=music
            else
                S->>U: TTS audio
            end
        end
    end
```

## 5 Contracts

### 5.1 New or changed functions
- `talk.address(text:str, personas, suffix:str) -> tuple[str,str]|None`
- `talk.turn(mgr, s, uid:int, clean:str, pid:str, body:str, end_ts:float) -> None`
- `ReplyGate.dispatch(app, m, pid:str, rule:str, voice:bool=False) -> None`
- `VoiceManager.join(member, notes:bool=False) -> str|None`
- `VoiceManager._capture_check(vch, member) -> str|None`
- `VoiceManager._capture_open(s, member, notes:bool) -> str|None`
- `VoiceManager._notes_start(s, member) -> str|None`
- `VoiceManager.notes_stop(reason:str) -> None`
- `notice.late_joiner_text(uid, cfg, url, notes:bool)`

### 5.2 Storage
No schema change.
- One `voice_sessions` row per capture: `recording` follows notes; `status` is active → done/failed; `note_path` is set at each notes stop.
- `voice_notice_deliveries` is unchanged.
- Addressed transcripts live only in the Discord post and in the normal engine and conversation history.

### 5.3 Strings (core/discord/strings.py)
- New `voice_talk_notice_text(provider)`. Content, EN + TH:
  - the same Google, paid-tier and outside-Thailand disclosure as `voice_notice_text`;
  - audio is kept only in memory;
  - "a sentence that starts with a persona name (e.g. 'Praw …') is posted in this chat as 🎙️ <name>: <text> and stays in the conversation history like a typed message; everything else is discarded right after transcription";
  - Opt out or /voice optout.
- New `TALK_LINE`, a short EN + TH sentence on the posted addressed sentences. It is appended to `voice_notice_text(...)` when notes run with talk.
- `voice_notice_text` itself is unchanged, so test_session.py `split("\n")` still holds.
- New `_V["ok_join_talk"]` ("joined; after the notice I listen for persona names" / TH). `/voice join` returns it when `s.talk`; otherwise `ok_join`.
- `/voice join` description: "Join your voice channel (listens for persona names after a notice)".
- Test: every composed notice is ≤ 2000 characters (the late-joiner `text[:2000]` must not cut the disclosure) and ≤ 4096 (embed).

### 5.4 Errors and logs
Log fields are ids, codes and ms only: never transcript, body, display name or matched name.

| Event / code | Level | Fields |
| :-- | :-- | :-- |
| voice.talk_started | INFO | session, channel, members, notes |
| voice.talk_turn | INFO | session, user, agent, ms |
| voice.talk_dropped | INFO | session, user, reason ∈ {stopped, not_present, optout} |
| voice.talk_post_failed | WARNING | session, error |
| voice.talk_failed | ERROR | session, error |
| gate.decision / reply.sent | INFO | rule=voice_name (existing `_note`, ids only) |
| ephemeral `ok_join_talk` | — | new |
| ephemeral `notice_failed` on notes upgrade | — | existing code |

Unaddressed utterances produce no log line.

### 5.5 Tuning (no new config)
- `VOICE_SILENCE_FLUSH_MS` stays at 1500 at first. The owner may set 1000 in .env.local after probe P-VT2. The 1 s flusher tick is the floor.
- `VOICE_CHUNK_S` = 30 is the longest utterance. The 2nd chunk of a monologue longer than 30 s has no name and is discarded (documented).
- `VOICE_MIN_SEGMENT_MS` = 500 is unchanged.
- The latency target of 3-6 s is `assumed` not met. Estimate: silence 1.5-2.5 s + STT 1-3 s + LLM 2-5 s + TTS 1-3 s. Measure with `voice.talk_turn ms` and the TTS start time (P-VT2).

### 5.6 Tests (new)
- `address`:
  - "พราว เปิดเพลง X" → (praw, "เปิดเพลง X");
  - "Praw, play X" and "PRAW play" → praw, with the body keeping its case;
  - "hey Praw …" → praw;
  - "น้องพราว …" → longest alias wins;
  - "พราวมาก" → None;
  - "เปิดเพลง พราว" → None;
  - "praws" → None.
- Arm:
  - name-only → nothing posted; the same uid within 8 s → routed;
  - after 8 s → discarded;
  - another uid → discarded;
  - opt-out clears the arm.
- Talk-only unaddressed: no send, no Segment, no `buffer.push`, and no log record contains the transcript substring.
- Addressed:
  - send content `"🎙️ <name>: <text>"`, `allowed_mentions` none;
  - `dispatch` gets the pid, `m.content == body`, `m.author.id == uid` and channel = voice channel;
  - the AgentRequest has `trigger == "human_message"`, `attachments == ()` and `link_previews == ()`.
- Sanitising: `@everyone`, `<@1>`, markdown, a newline in the name, a 3000-character text → escaped and capped.
- Opt-out:
  - before STT → no call;
  - during STT → no post;
  - between STT and post → `talk_dropped optout`.
- Post failure → no dispatch.
- Praw's 🎙️ message fed to `handle` → ignored (no second run).
- join auto-start:
  - the notice comes before `start_recording`;
  - no sink before the delay;
  - consent_gap / live_capture off / paid tier missing / notice failure → no capture, and join returns None.
- The late joiner gets the talk text and is admitted only after the delay.
- Notes:
  - record start while talking → still one `start_recording` call, notes notice posted, row `recording=1`, segments only from `notes_after`;
  - record stop while talking → note written, `vc.recording` stays True, `s.recording` False;
  - leave → `stop_recording`, row done, no note when notes are off.
- Guard: talk-only with no packets for over `GUARD_S` → capture stays on. With notes on, behaviour is as before.
- Music plays during talk-only; TTS is skipped while music plays.
- The reply_gate suite passes unchanged after the `dispatch` split.

### 5.7 Existing assertions this design invalidates
The fixture tests/voice/vfakes.py `Config.load(... VOICE_LIVE_CAPTURE="true" ...)` means every `mgr.join` now opens a capture:
- tests/voice/test_music.py `texts[:3] == ["Could not play #1…", …]`: the talk notice is now `vch.sent[0]`. Fix: the `mw` fixture sets `mgr.live_capture = False` (the music tests are not about talk), plus one new music test with talk on.
- tests/voice/test_ext.py `assert not w.vc.recording` after `record_stop`: the new value is `w.vc.recording and not w.mgr.session.recording` (talk continues).
- Check test_session.py and test_consent.py (`not w.vc.recording` after an automatic stop). They still hold, because a full stop ends the capture.
- Unchanged: test_session.py (join returns None), (notice split), (record_start with no session gives a row with recording=1); test_ext.py (`startswith("ok_join")` matches `ok_join_talk`).

## 6 Security and privacy
1. Consent order on auto-start: no capture before the notice post plus `VOICE_NOTICE_DELAY_S`. consent_gap fails closed (re-ask posted, TTS-only). The paid-tier interlock is enforced both at open and per chunk. A notice post failure means no capture. S1212-01, -02, -05, -07, -08, -09 and -10 are unchanged and apply to talk.
2. Late joiners: the full disclosure text for the current mode, the mention exception for that user only, admission after the delay, and the opt-out DB re-check (`_admit_later`). A rejoin is re-admitted only with a delivery row and no opt-out.
3. Opt-out is re-checked before each STT request (and its retry), after STT, and before the post. Already posted 🎙️ messages are not deleted on opt-out; the notice says so (OQ-4).
4. The notice wording must be true for the mode (5.3). The owner must approve the talk wording (as with S1212-13).
5. Prompt injection:
   - The spoken body is the member's `human_message`. The engine wraps it in `wrap_untrusted`, as it does typed text, which also satisfies S1212-11. Tools, MCP policy, approvals and taint rules are unchanged.
   - Residuals: audio played into a member's mic is attributed to that member, as pasted text is; STT can mishear, so irreversible tools stay behind their existing approval cards; TTS echo through open speakers could create a turn, bounded by "name at start", `user_max_runs_per_hour` and the per-channel lock. `loopguard.human` is called for voice turns, so an echo would reset the R2 human gap (Low).
6. DAVE receive (py-cord receive/reader.py with davey 0.1.7) is unverified.
   - Fail-closed signals: the `after(error)` → `receive_failed` path (live capture is off until restart, `LIVE_UNAVAILABLE` is posted, admin line) and any exception in `_begin`.
   - The silent-packet guard is narrowed to notes mode, because silent listeners would trip it falsely in talk mode.
   - `assumed`: if decryption fails without an error, STT gets noise and returns empty text, so nothing is posted. This fails silent, not open, and the only data transfer is the one already disclosed.
   - Probe P-VT1 (live, owner present) must show intelligible STT text before go-live.
7. Discord: 🎙️ posts use `AllowedMentions.none()` plus `escape_mentions`, `escape_markdown` and `mask_secrets`, capped at 1800 characters. The post goes only to the session's own allowlisted voice channel. Pre-live P-VT3: persona roles have View Channel and Send Messages on the allowlisted voice channels' text chat.
8. Resources: every allowed member's speech is now transcribed continuously (cost under `NOTE_AGENT_ID`, purpose `stt`); the existing caps hold (queue of 6, per-user and total byte caps, `VOICE_MAX_SESSION_MIN`); turns run as spawned tasks under the gate's lock and rate limits.
9. Logs never hold transcript, body or names (5.4). No audio or unaddressed text is ever written to disk, the DB, knowledge or logs.

## 7 Open questions (defaults are what the spec does)
- OQ-1: Joins made by the music tool also start talk, and music's idle leave still ends the session and talk. Default: yes to both.
- OQ-2: Name-only arm, so "พราว" … pause … "เปิดเพลง X" works: `ARM_S` = 8 s. Default: on.
- OQ-3: After an automatic stop (max length 120 min, backlog, 3 STT failures), talk stays off until /voice leave and /voice join. Default: yes.
- OQ-4: Opt-out does not delete earlier 🎙️ posts. Default: keep them, and disclose this in the notice.

## 7a Owner sign-offs (2026-12-01)
- G1T070-01 trigger set: Thai + English names and aliases, minus role words (backend, frontend, devops, dev ops, dewop, qa, tester, tech lead, techlead). Bare common-word Thai names ฝน คิว พลอย ปิ่น ส้มโอ แบงค์ trigger only with an honorific (น้อง / พี่ / คุณ, with or without a space) or the English name. English names that are common words (bank, pin, …) still trigger, by owner choice. Spaced honorific aliases added to the Fon, Qew, Pim, Bank, Somo and Ploy prompt files.
- G1T070-04: the 8 s name-only arm is kept and disclosed in the notice.
- G1T070-05: the EN + TH talk notice wording (strings `voice_talk_notice_text`, `TALK_LINE`) is approved.
- OQ-1, OQ-3, OQ-4: defaults accepted.
- G2T070-05: a possessive ("Praw's …") is talking about the persona, not addressing it, so it is not a hit.

## 8 Book chapters affected
~/.claude/team/knowledge/employee/modules/core.md (voice B2 section, reply gate `dispatch`); operations.md (VOICE_SILENCE_FLUSH_MS tuning note, probes P-VT1..3); 00-INDEX.md (Docs Map row for the new spec).
