# Voice own accounts — specification (TASK-072)

Source: sa Specification Handoff Brief, 2026-12-01. Design: docs/specs/2026-12-01-voice-own-accounts-design.md. Requires security Gate 1 (supersedes B2-D2 "Praw is the only voice client" for speaking only).

## Contents
- 1 Module · 2 Actors and boundaries
- 3 Logic: 3a per-persona voice · 3b talkers · 3c routing the spoken reply · 3d transcript · 3e founder follow · 3f music and capture
- 4 Sequence diagram · 5 Contracts (config, frontmatter, intents, logs) · 6 Security and privacy (incl. probes, tests)
- 7 Open questions (defaults) · 8 Book chapters affected

## 1 Module
MOD-VOICE. Files: core/voice/{talkers.py (new), tts.py, session.py, talk.py, ext.py}; core/agents/persona.py; core/interfaces.py (Persona); core/discord/client.py (make_bot); core/config.py; prompts/*/*.md (`voice:`); tools/discord/music/tool.py (origin only).

## 2 Actors and boundaries
- Members; founders = members holding the role named FOUNDER_ROLE_NAME.
- Praw = intake client, the ONLY account that captures audio.
- Persona clients `app.bots[pid]`, each with a send-only voice connection ("talker").
- Gemini TTS; Discord voice servers with DAVE on every connection.
- Trust boundary: a talker connects only to `mgr.session.voice_channel` (already passed `_check_channel`: guild + allowlist). No tool or model input names a channel.

## 3 Logic

### 3a Per-persona voice (D2)
- `Persona.voice: str | None = None`, LAST field (positional constructors keep working).
- persona.py `_parse`: read `fm.get("voice")` directly (not the raising `get()`); value not in `TTS_VOICES` (frozenset of the 30 Gemini prebuilt voices) → `log.warning("persona.voice_unknown id=%s", pid)` and None. Custom voice ids out of scope.
- `Speaker._speak`: `voice = p.voice if (p := ctx.personas.get(pid)) and p.voice else c.tts_voice`.
- Default mapping (gender from the ครับ/ค่ะ ending in each prompt; voice gender assumed, OQ-2): Praw unset (keeps TTS_VOICE). Female: mali Kore, nicha Aoede, fon Laomedeia, qin Erinome, mira Gacrux, fahsai Sulafat, thara Despina, somo Zephyr, ploy Callirrhoe, pat Autonoe, pim Pulcherrima, sai Vindemiatrix. Male: kawin Sadaltager, anan Iapetus, bank Achird, dew Zubenelgenubi, tek Charon, phupha Schedar, bass Puck.

### 3b Talkers (D1)
`core/voice/talkers.py` `class Talkers`, `mgr.talkers`. State `links: dict[pid, Link(vc, last_spoke, idle_task)]`, `cool: dict[pid, until]`; CONNECT_TIMEOUT_S=10, FAIL_COOLDOWN_S=600.

`async get(pid) -> vc | None` (None = Praw speaks with this persona's voice):
1. None if `pid == app.intake_persona`, no session, `not s.connected()`, or `VOICE_MAX_PERSONA_LINKS == 0`.
2. Existing link, connected, same channel → re-arm idle, return vc; else drop it (`disconnected`).
3. `cool[pid] > now` → fallback `cooldown`.
4. `client = app.client_for(pid)` (None → `no_client`); `g = client.get_guild(s.guild.id)`; `ch = g.get_channel(s.voice_channel.id)` from the persona's own client (missing → `no_channel`); `p = ch.permissions_for(g.me)`; not connect+speak → `no_permission` + cooldown.
5. Cap reached → evict least recently spoken link (`evicted`).
6. `vc = await ch.connect(timeout=10, reconnect=False)`, then `await g.change_voice_state(channel=ch, self_deaf=True)`; timeout/exception → `timeout`/`error` + cooldown.
7. After the await: `mgr.session is not s or s.stopping` → disconnect, None.
8. Store link, log `voice.persona_joined`, return vc.

Leaving: `_idle(pid)` disconnects after VOICE_PERSONA_IDLE_MIN×60 s without playing (`idle`); `close_all(reason)` from `VoiceManager.stop` `if leave:` right after `self.session = None` (`session_end`; also covers the empty channel via the existing `stop("empty", leave=True)`). Stop without leave keeps talkers until idle. Talkers never call `start_recording`, `listen` or `recv` and do not subscribe to `on_voice_state`.

### 3c Routing the spoken reply
- `VoiceSession.play(source, vc=None)` plays on `(vc or self.vc)`.
- Speaker keeps ONE serial FIFO (QUEUE_MAX 5): personas never talk over each other.
- `_speak`, after the second music check: `vc = await self.mgr.talkers.get(pid)`; `await s.play(TtsSource(...), vc)`; `talkers.touch(pid)`. vc None → Praw's connection with the persona's voice, log `voice.persona_fallback reason`.
- `can_speak` unchanged (music → text).
- The _VoiceHold text fallback is already posted by the persona's own account (`sinks.for_channel(ch, persona)` → `_open_channel` uses `app.client_for(persona.id)`); add a test.
- Typed replies in the voice chat also speak on the persona's own account.

### 3d Transcript (D4)
`talk.turn` after dispatch: `ans = ctx.personas.get(pid if mgr.app.client_for(pid) else mgr.app.intake_persona)` (mirrors reply_gate's disabled-persona → Praw); write `transcript.append(ctx, ch, ans.name, who, res.text)`. The addressing line is unchanged. When Praw's connection voices a reply for a persona (fallback), the transcript still names that persona.

### 3e Founder follow (D3)
- `VoiceSession.origin` ∈ {"command", "tool", "follow"}; `join(member, notes=False, origin="command")`; music tool `_gate` passes "tool"; `_follow` passes "follow". `mgr.follow_mute: set[channel_id]`, `mgr._last_move`, `mgr._follow_task`.
- `is_founder(m)`: `cfg.founder_role_name` non-empty, not a bot, some role with `r.name == name and not r.managed and r.id != guild.id`.
- `movable(s)`: `s is None`, or `s.origin == "follow"` and no music playing/queued and `not s.recording` and no founder in `s.present()`.
- `on_voice_state`: first `await self._follow(member, before, after)` (before the existing "if s is None: return"); when a founder leaves the session channel, spawn `_follow_next()`.
- `_follow`: founder's `after.channel` changed to X → (1) X is Praw's channel: nothing; (2) `_check_channel(X)` fails: skip `target_not_allowed`; (3) X in follow_mute: skip `muted`; (4) not movable: skip `busy_music|busy_notes|manual|founder_present`; (5) `now - _last_move < 30 s`: schedule `_follow_next` after the gap (one pending task max); (6) else stop the current session (`stop("follow_move", leave=True)`) and `join(member, origin="follow")` — reuses `_capture_check` → `_capture_open`, so notice, delay, opt-outs, consent_gap fail-closed all run unchanged; log `voice.follow_joined` or `voice.follow_failed reason=err`.
- `_follow_next()`: after every leave-stop except "follow_move", after a founder leaves Praw's channel, and once at startup after `recover()`. If movable, choose among allowlisted, non-muted voice channels the one with most founders (tie: lowest channel id), follow its lowest-id founder.
- Mute: stop reason "command" (/voice leave, tool leave) or "disconnected" (a human kicked Praw) adds that channel to follow_mute; removed when no founder is in it.
- Missing role at ready: WARNING `voice.founder_role_missing` + admin line, then nothing (never fatal).

### 3f Music and capture
discord_music join/leave/play stay on Praw (only `origin` added). ConsentSink and start_recording untouched: no new recording path. Talker/follow exceptions are caught and logged as the class name; a talker failure falls back to Praw speaking with the persona's voice.

## 4 Sequence diagram
```mermaid
sequenceDiagram
    participant F as Founder
    participant D as Discord
    participant P as Praw (VoiceManager)
    participant M as Member
    participant G as ReplyGate/Engine
    participant S as Speaker
    participant K as Kawin client (Talkers)
    F->>D: joins voice channel X
    D->>P: on_voice_state(F, before, after=X)
    P->>P: allowlist / is_founder / movable
    P->>D: X.connect() (intake)
    P->>D: notice embed (talk text, opt-out buttons)
    P->>P: wait VOICE_NOTICE_DELAY_S, start_recording(ConsentSink)
    M->>D: speaks "กวิน ยอดขายเดือนนี้"
    D->>P: PCM uid=M (allowed) -> has_speech -> STT
    P->>P: talk.address -> (kawin, body); transcript M->กวิน
    P->>G: dispatch(m, "kawin", voice=True)
    G->>S: after_reply(held text, fallback=post as Kawin)
    S->>K: talkers.get("kawin")
    K->>D: X.connect(timeout=10) then self_deaf=True
    alt connected
        S->>D: play TTS (Sadaltager) on Kawin vc
    else failed / cooldown / cap 0
        S->>D: play TTS (Sadaltager) on Praw vc
    end
    P->>P: transcript กวิน->M
    Note over K: idle 10 min / Praw stop(leave) -> disconnect
```

## 5 Contracts
| Name | Type, default | Check | Meaning |
|---|---|---|---|
| FOUNDER_ROLE_NAME | str, "Founder" | — | an empty value means the default "Founder" (config treats empty as unset); a value of only spaces turns follow off (G2T072-05) |
| VOICE_PERSONA_IDLE_MIN | int, 10 | 1..120 | talker idle minutes |
| VOICE_MAX_PERSONA_LINKS | int, 4 | 0..19 | live talker cap; 0 = all speak through Praw (kill switch) |

Add to .env.example and docs/helper/setup.md. Frontmatter `voice:` optional (one of 30 names). Persona clients: `make_bot(intake=False)` intents become `Intents(guilds=True, voice_states=True)` (not privileged; needed for connect); update test_coexist docstring. No migration; `origin` in memory.

| Event | Level | Fields |
|---|---|---|
| voice.persona_joined | INFO | persona, channel, ms |
| voice.persona_connect_failed | WARNING | persona, reason, error=Class |
| voice.persona_fallback | INFO | persona, reason |
| voice.persona_left | INFO | persona, reason (idle, session_end, evicted, disconnected) |
| voice.follow_joined | INFO | user, channel |
| voice.follow_skipped | INFO | user, channel, reason |
| voice.follow_failed | WARNING | user, channel, reason |
| voice.founder_role_missing | WARNING | — (+ admin line) |
| persona.voice_unknown | warning | id |

## 6 Security and privacy
- Only Praw records: start_recording only in `VoiceManager._begin` on `s.vc` (intake channel object). Talkers never record (test with a fake vc whose start_recording raises; source test: talkers.py has no `start_recording`, `listen`, `recv`). Talkers self-deafen (whether that stops audio delivery is assumed; probe). Persona TTS reaching Praw's receive is dropped (bots are never in `allowed`).
- No new recording path: follow reuses join → `_capture_open`; every new capture posts the full notice and waits the delay; S1212-*, G1T070-*, G2T070-* hold.
- Channel scope: talker only to Praw's session channel, re-checked after connect; no tool/model chooses a channel; music tool cannot join with a persona account; owner grants persona roles Connect+Speak as overwrites on allowlisted voice channels only; talker checks permissions_for(me).
- DoS: cap (default 4) + LRU, 10-min cooldown after failure, serial connects in the Speaker queue, existing per-user/channel limits and loop breaker, follow moves ≥ 30 s apart + mute.
- DAVE per talker (pin + process-wide patch); send-side DAVE on persona connections assumed → probe.
- Founder identity by role name (anyone with Manage Roles could mint one; same residual as APPROVER_ROLE_NAME); managed roles and @everyone excluded; following an opted-out founder still captures notified others only.
- Logs ids only; transcript masking and 0600/0700 unchanged.
- Live probes: P-VO1 persona talker audible with DAVE; P-VO2 talker deafened, Praw rx_stats shows sink_not_allowed for the bot uid, no STT; P-VO3 founder joins → Praw follows, notice before capture.
- Tests: persona voice parse (valid/unknown/missing); 20 prompt files use distinct TTS_VOICES; `_speak` voice selection; talker connect/reuse/idle/close_all/keep after stop without leave; fallback per reason (no_client, no_permission, timeout, cooldown, cap 0); post-connect stale check; LRU eviction; talker never records; _VoiceHold fallback posted through the persona's client; transcript names the answerer (disabled persona → Praw; fallback → persona); follow: notice, allowlist skip, busy rules, move after founder leaves, 30 s gap, two founders deterministic, mute after leave and disconnect, startup scan, missing role non-fatal, empty role name off; config bounds; persona intents include voice_states. No existing assertion expected to break; check vfakes have channel.connect and permissions_for.

## 7 Open questions (defaults are what the spec does)
- OQ-1 music tool join/leave with the calling persona's account: no, Praw only; personas join to speak.
- OQ-2 voice genders/choices: mapping above; owner listens and edits frontmatter.
- OQ-3 follow an opted-out founder: yes, their audio excluded.
- OQ-4 Praw stays after founders leave if other humans remain: yes, until empty or a founder elsewhere needs her and she is movable.
- OQ-5 Praw busy (music, notes, manual): stays; follows when that session ends.

## 7a Owner sign-offs (2026-12-01, after Gate 1)
- G1T072-03: keep matching the Founder role by NAME (owner accepts the residual that anyone with Manage Roles can mint one). Mitigation kept: resolve the role once at ready and on role create/update/delete; if zero or more than one role has that name, follow is off and an admin line is posted.
- G1T072-05: the follow mute lasts until the founder leaves that channel (owner choice; the stricter "until the channel is empty" was declined).
- G1T072-06: auto-start capture on follow (including after a restart) is accepted; the notice gains one sentence saying Praw joined on her own to follow a Founder (EN + TH), within the 2000-character notice cap.
- OQ-1..OQ-5 defaults accepted.

## 8 Book chapters affected
modules/core.md (voice, Persona.voice, persona intents), operations.md (3 env names, P-VO1..3, Connect/Speak overwrites), modules/prompts.md (voice: field), architecture.md (B2-D2 superseded for speaking), 00-INDEX.md.
