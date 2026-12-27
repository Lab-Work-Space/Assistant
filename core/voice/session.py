"""Voice session state and manager (spec 12.12.6-12.12.8, 12.12.11; S1212-02/04/05/07).
One session per process. Audio lives only in memory; chunks are dropped right after each STT call.
Every voice exception is caught here: it stops the session and never reaches the intake client."""
import asyncio
import re
import threading
import time
import unicodedata
import uuid
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import discord

from core.config import PROJECT_ROOT
from core.discord import strings
from core.discord.embeds import build_embed, mask_embed
from core.interfaces import AgentRequest, ProviderError, Usage
from core.voice import notice, pycord_patch
from core.voice.music import MusicPlayer
from core.voice.sink import ConsentSink
from core.voice.talkers import Talkers
from core.voice.pcm import has_speech
from core.voice.stt import BYTES_PER_S, make_stt, seconds_of

STT_TIMEOUT_S, DRAIN_TIMEOUT_S, GUARD_S, MAX_DROPS, SPEAKER_SLOTS = 15, 120, 60, 3, 25  # STT 15 s: fail fast, retry once
FOLLOW_GAP_S, FOLLOW_MAX_PER_HOUR = 30, 10  # G1T072-07a: follow moves are at least 30 s apart and capped per hour
_NOW = "strftime('%Y-%m-%dT%H:%M:%fZ','now')"
_HEAD = re.compile(r"^## ", re.M)
_LEAD = re.compile(r"^[#\s]+")


# -- sanitising (spec 12.12.8, S1212-04) ---------------------------------------------------------------
def sanitize_name(name) -> str:
    n = "".join(ch for ch in str(name) if ch not in "[]:  " and not unicodedata.category(ch).startswith("C"))
    return _LEAD.sub("", n).strip()[:32].strip() or "user"


def sanitize_text(text: str) -> str:
    """Folds every str.splitlines() separator, so no line can forge the `[<user_id>]:` erasure token."""
    return " ".join(str(text).splitlines()).replace("[", "(").replace("]", ")").strip()


def sanitize_summary(text: str) -> str:
    """Model output: unusual separators become newlines, then `## ` headings are demoted to `### `."""
    return _HEAD.sub("### ", "\n".join(str(text).splitlines()))


def mmss(s: float) -> str:
    s = max(0, int(s))
    return f"{s // 60:02d}:{s % 60:02d}"


@dataclass
class Segment:
    user_id: int | None  # None = gap marker
    name: str
    offset_s: float
    text: str


@dataclass
class Chunk:
    uid: int
    name: str
    offset_s: float
    pcm: bytes
    n: int


def build_body(summary: str, segs: list[Segment], ids: set[int]) -> str:
    names = {s.user_id: s.name for s in segs if s.user_id in ids}
    lines = [f"{s.name} [{s.user_id}]: {s.text}" if s.user_id is not None else s.text for s in segs
             if s.user_id is None or s.user_id in ids]
    return ("## Summary\n" + sanitize_summary(summary).strip() + "\n## Participants\n"
            + "\n".join(f"- {names[u]} [{u}]" for u in sorted(names)) + "\n## Transcript\n" + "\n".join(lines))


STT_DOWN_LINE = "ถอดเสียงขัดข้องชั่วคราว พิมพ์ในแชทแทนได้นะคะ / Voice transcription is temporarily down; please type in chat."
FLUSH_TICK_S = 0.25
LISTENING_LINE = "พราวมาแล้วค่ะ เรียกชื่อแล้วพูดได้เลยนะคะ"


class VoiceSession:
    def __init__(self, mgr, guild, voice_channel, started_by: int, origin: str = "command"):
        c = mgr.ctx.config
        self.origin = origin  # "command" | "tool" | "follow": only a follow session may be moved by the follow logic
        self.mgr, self.guild, self.voice_channel, self.started_by, self.clock = mgr, guild, voice_channel, started_by, mgr.clock
        self.vc = None
        self.chunk_bytes = c.voice_chunk_s * BYTES_PER_S
        self.user_cap, self.total_cap = self.chunk_bytes * 2, (c.voice_max_pending_chunks + SPEAKER_SLOTS) * self.chunk_bytes  # S1212-07
        self.tasks: list[asyncio.Task] = []  # starter and late-joiner timers
        self.flush_task = self.work_task = None
        self.reset_capture()

    def reset_capture(self) -> None:
        self.lock = threading.Lock()
        self.id = self.notice_message_id = self.start_ts = None
        self.allowed: set[int] = set()
        self.optedout: set[int] = set()
        self.buffers: dict[int, bytearray] = {}
        self.first_ts: dict[int, float] = {}
        self.last_ts: dict[int, float] = {}
        self.overflow: dict[int, int] = {}
        self.pending: deque[Chunk] = deque()
        self.segments: list[Segment] = []
        self.talk = False  # capture open (talk mode); recording = meeting notes on top, only ever True while talk is
        self.notes_after: float | None = None  # earliest capture time that may go into segments
        self.notes_noticed: set[int] = set()  # G1T070-02: members who saw the notes notice
        self.armed: dict[int, tuple[str, float]] = {}  # uid -> (persona id, deadline): a name said alone
        self.inflight, self.recording, self.stopping, self.drops, self.n = False, False, False, 0, 0
        self._wake, self._idle = asyncio.Event(), asyncio.Event()
        self._idle.set()

    def cancel_tasks(self, all_: bool = False) -> None:
        me = asyncio.current_task()
        ts = [*self.tasks, self.flush_task] + ([self.work_task] if all_ else [])
        for t in ts:
            if t is not None and t is not me:
                t.cancel()
        self.tasks = []
        self.flush_task = None
        if all_:
            self.work_task = None

    def connected(self) -> bool:
        return self.vc is not None and self.vc.is_connected()

    def present(self) -> list:
        return [m for m in self.voice_channel.members if not getattr(m, "bot", False)]

    async def play(self, source, vc=None) -> None:
        done = asyncio.Event()
        loop = asyncio.get_running_loop()
        (vc or self.vc).play(source, after=lambda e: loop.call_soon_threadsafe(done.set))
        await asyncio.wait_for(done.wait(), 300)

    def is_allowed(self, uid: int) -> bool:
        with self.lock:
            return uid in self.allowed

    def drop_user(self, uid: int) -> None:
        """Opt-out (spec 12.12.6): buffer, queued chunks and transcribed segments of this user are removed."""
        with self.lock:
            self.allowed.discard(uid)
            self.buffers.pop(uid, None)
            self.optedout.add(uid)
            self.armed.pop(uid, None)
        self.pending = deque(c for c in self.pending if c.uid != uid)
        self.segments = [s for s in self.segments if s.user_id != uid]

    # -- flusher ---------------------------------------------------------------------------------------
    def _gap(self, a: float, b: float, why: str) -> None:
        self.segments.append(Segment(None, "", a, f"(gap {mmss(a)}-{mmss(b)}: {why})"))

    def collect(self, force: bool = False) -> list[Chunk]:
        c, now, out = self.mgr.ctx.config, self.clock(), []
        min_bytes = c.voice_min_segment_ms * BYTES_PER_S // 1000
        with self.lock:
            ov, self.overflow = self.overflow, {}
            for uid, buf in list(self.buffers.items()):
                if not buf:
                    continue
                quiet = now - self.last_ts.get(uid, now) >= c.voice_silence_flush_ms / 1000
                if not (force or quiet or len(buf) >= self.chunk_bytes):
                    continue
                data, off = bytes(buf), self.first_ts.get(uid, now) - self.start_ts
                buf.clear()
                if len(data) < min_bytes:
                    continue  # shorter than VOICE_MIN_SEGMENT_MS: never sent
                m = self.guild.get_member(uid)
                self.n += 1
                out.append(Chunk(uid, getattr(m, "display_name", "user"), off, data, self.n))
        for uid in ov:
            self._gap(now - self.start_ts, now - self.start_ts, "overflow")
            self.mgr.log("voice.chunk_dropped", "WARNING", session=self.id, user=uid, reason="overflow")
        return out

    def enqueue(self, ch: Chunk) -> bool:
        """False when dropped (backlog)."""
        if len(self.pending) >= self.mgr.ctx.config.voice_max_pending_chunks:
            self._gap(ch.offset_s, ch.offset_s + len(ch.pcm) / BYTES_PER_S, "backlog")
            self.mgr.log("voice.chunk_dropped", "WARNING", session=self.id, user=ch.uid, reason="backlog")
            self.drops += 1
            if self.drops >= MAX_DROPS and not self.stopping:
                self.mgr.request_stop("backlog")
            return False
        self.pending.append(ch)
        self.chunks_sent = getattr(self, "chunks_sent", 0) + 1
        self._idle.clear()
        self._wake.set()
        return True

    async def tick(self) -> None:
        if self.stopping:
            return
        for ch in self.collect():
            self.enqueue(ch)
        self._rx_log()
        el = self.clock() - self.start_ts
        if el >= self.mgr.ctx.config.voice_max_session_min * 60:
            self.mgr.request_stop("max_length")
        # measured from the notes start (notes_after), so notes started on a long silent talk capture do not trip at once
        elif self.recording and not self.last_ts and self.clock() - (self.notes_after or self.start_ts) >= GUARD_S and any(m.id in self.allowed for m in self.present()):
            await self.mgr.receive_failed()  # runtime DAVE guard (12.12.11)

    def _rx_log(self) -> None:
        """Every 15 s while capturing: where received audio goes (counts only), so a silent pipeline shows its drop point."""
        now = self.clock()
        if now - getattr(self, "_rx_at", 0.0) < 15:
            return
        self._rx_at = now
        snap = dict(pycord_patch.STATS)
        if snap != getattr(self, "_rx_last", None):
            self._rx_last = snap
            self.mgr.log("voice.rx_stats", session=self.id, chunks=getattr(self, "chunks_sent", 0), **snap)
            if pycord_patch.FIRST_FAIL and not getattr(self, "_rx_fail_logged", False):
                self._rx_fail_logged = True
                ff = pycord_patch.FIRST_FAIL  # only plain-frame keys: an unencrypted frame that was used, not a failure
                self.mgr.log("voice.rx_dave_fail" if "error" in ff else "voice.rx_plain_frame",
                             "WARNING" if "error" in ff else "INFO", session=self.id, **ff)

    async def flusher(self) -> None:
        while True:
            await self.mgr.sleep(FLUSH_TICK_S)  # owner 2026-12-01: a 1 s tick added up to 1 s per voice turn
            try:
                await self.tick()
            except Exception as e:
                self.mgr.log("voice.flusher_failed", "ERROR", error=type(e).__name__)

    # -- STT worker ------------------------------------------------------------------------------------
    async def worker(self) -> None:
        while True:
            await self._wake.wait()
            while self.pending:
                ch = self.pending.popleft()
                self.inflight = True
                try:
                    await self._process(ch)
                except Exception as e:
                    self.mgr.log("voice.stt_failed", "ERROR", session=self.id, error=type(e).__name__)
                finally:
                    self.inflight = False
                    ch.pcm = b""
            self._wake.clear()
            if not self.pending:
                self._idle.set()

    async def _process(self, ch: Chunk) -> None:
        m, c = self.mgr, self.mgr.ctx.config
        if not self.is_allowed(ch.uid):
            return  # S1212-02: queued before an opt-out, never sent
        if not has_speech(ch.pcm):  # no voiced audio: never sent (an LLM STT invents text from silence)
            pycord_patch._n("chunk_no_speech")
            ch.pcm = b""
            return
        if c.stt_provider == "gemini" and not c.gemini_paid_tier_confirmed:  # 12.12.23: never send audio
            m.request_stop("paid_tier_not_confirmed")
            return
        text = secs = err = None
        end_ts = self.start_ts + ch.offset_s + len(ch.pcm) / BYTES_PER_S  # latency log and the arm window
        for attempt in (0, 1):
            if not self.is_allowed(ch.uid):  # S1212-02: re-check immediately before every request, the retry included
                if not attempt:
                    return
                err = text = None  # attempt 0 may be billed: fall through to budget.record, keep no text
                break
            err = None
            try:
                text, secs = await asyncio.wait_for(m.stt.transcribe(ch.pcm), STT_TIMEOUT_S)
                break
            except asyncio.TimeoutError:
                err = ProviderError("timeout", retryable=True)
            except ProviderError as e:
                err = e
            if not err.retryable:
                break
        prov, model = "google", "cloud-stt-v1" if c.stt_provider == "google-stt" else c.stt_model.split("/", 1)[-1]
        await m.ctx.budget.record(c.note_agent_id, prov, model, Usage(), "stt", units=secs or seconds_of(ch.pcm),
                                  ref=f"{self.id}:{ch.n}")
        ch.pcm = b""
        if err is not None:
            self._gap(ch.offset_s, ch.offset_s, "stt_failed")
            m.log("voice.stt_failed", "WARNING", session=self.id, user=ch.uid, provider=c.stt_provider, code=err.code)
            self.drops += 1
            # owner 2026-12-01: when Gemini is down, keep listening (it comes back) and tell the room once
            if self.drops >= MAX_DROPS and not getattr(self, "stt_degraded", False):
                self.stt_degraded = True
                m.log("voice.stt_degraded", "WARNING", session=self.id)
                m._spawn(m._say(self, STT_DOWN_LINE))
            return
        if getattr(self, "stt_degraded", False):
            self.stt_degraded = False
            m.log("voice.stt_recovered", session=self.id)
        self.drops = 0
        if not text or not self.is_allowed(ch.uid):  # opt-out while in flight: result discarded
            return
        from core.voice import talk  # talk imports this module
        clean, first = sanitize_text(text), self.start_ts + ch.offset_s
        if self.recording and ch.uid in self.notes_noticed and (self.notes_after is None or first >= self.notes_after):
            self.segments.append(Segment(ch.uid, sanitize_name(ch.name), ch.offset_s, clean))
        dbg = getattr(c, "voice_debug_transcript_user", 0)
        if dbg and ch.uid == dbg:  # owner-approved debug for that one consenting user only; off by default
            m.log("voice.debug_transcript", session=self.id, user=ch.uid, text=clean[:200])
        hit = talk.address(clean, m.ctx.personas, c.persona_name_suffix)
        arm = self.armed.pop(ch.uid, None)  # G2T070-03: the 8 s window is speech time (chunk times), not STT return time
        if hit and hit[1]:
            m._spawn(talk.turn(m, self, ch.uid, clean, hit[0], hit[1], end_ts))
        elif hit:
            self.armed[ch.uid] = (hit[0], end_ts + talk.ARM_S)
        elif arm and first < arm[1]:
            m._spawn(talk.turn(m, self, ch.uid, clean, arm[0], clean, end_ts))
        elif (g := talk.glued_start(clean, m.ctx.personas, c.persona_name_suffix)):
            m._spawn(talk.confirm_turn(m, self, ch.uid, clean, g[0], g[1], end_ts))  # Tier 2 decides; no → discarded
        else:  # numbers only: how close the first word came to a name (no text), to tune aliases
            pid, ratio = talk.nearest(clean, m.ctx.personas, c.persona_name_suffix)
            m.log("voice.unaddressed", session=self.id, chars=len(clean), nearest=pid, ratio=ratio)

    async def drain(self, timeout: float | None = None) -> bool:
        timeout = DRAIN_TIMEOUT_S if timeout is None else timeout
        try:
            await asyncio.wait_for(self._idle.wait(), timeout)
            return True
        except asyncio.TimeoutError:
            return False


class VoiceManager:
    def __init__(self, ctx, clock=time.monotonic, sleep=asyncio.sleep):
        self.ctx, self.clock, self.sleep, self.app = ctx, clock, sleep, None
        self.session: VoiceSession | None = None
        self.live_capture = ctx.config.voice_live_capture
        self.opus_ok = False
        self._stt = None
        self.reask = notice.Reask(ctx, clock)
        self.bg: list[asyncio.Task] = []
        self.music = MusicPlayer(self)
        self.talkers = Talkers(self)
        self.follow_mute: set[int] = set()  # channels where a human ended Praw's session while a founder was in them
        self._last_move, self._moves = None, []  # clock of the last follow move; clocks of the moves in the last hour
        self._follow_task: asyncio.Task | None = None  # at most one pending _follow_next
        self._follow_lock = asyncio.Lock()  # G1T072-04: one lock across decide -> stop -> join
        self._founder_state, self._rate_said = None, None
        self.founder_role_id: int | None = None

    @property
    def stt(self):
        if self._stt is None:
            self._stt = make_stt(self.ctx)
        return self._stt

    def personas_changed(self) -> None:
        """TASK-087: a persona name changed; the STT keyword list is rebuilt on the next use."""
        self._stt = None

    def log(self, event: str, level: str = "INFO", **f) -> None:
        self.ctx.log.write_log("voice", event, level, **f)

    def _spawn(self, coro) -> asyncio.Task:
        t = asyncio.ensure_future(coro)
        self.bg.append(t)
        t.add_done_callback(lambda x: self.bg.remove(x) if x in self.bg else None)
        return t

    def request_stop(self, reason: str, leave: bool = False) -> None:
        self._spawn(self.stop(reason, leave))

    async def admin(self, text: str) -> None:
        if self.app is not None:
            await self.app._admin_line(text)

    # -- recovery (12.12.7) ----------------------------------------------------------------------------
    async def recover(self) -> int:
        n = await self.ctx.db.execute(f"UPDATE voice_sessions SET status='failed', ended_at={_NOW} "
                                      "WHERE status IN ('active','processing')")
        if n:
            self.log("voice.recovered", "WARNING", count=n)
            await self.admin(f"voice.recovered sessions={n} status=failed")
        return n

    # -- commands --------------------------------------------------------------------------------------
    def _vchan(self, member):
        return getattr(getattr(member, "voice", None), "channel", None)

    def _check_channel(self, vch) -> str | None:
        if getattr(getattr(vch, "guild", None), "id", None) != self.ctx.config.discord_guild_id or not self.app.gate.channel_ok(vch):
            return "target_not_allowed"
        return None

    async def join(self, member, notes: bool = False, origin: str = "command", channel=None) -> str | None:
        vch = channel if channel is not None else self._vchan(member)  # channel: a room the member named
        if vch is None:
            return "not_in_voice"
        if (e := self._check_channel(vch)):
            return e
        if self.session is not None:
            return "voice_busy"
        if not self.opus_ok:
            return "opus_not_loaded"
        s = self.session = VoiceSession(self, vch.guild, vch, member.id, origin)
        try:
            s.vc = await vch.connect()
        except Exception as ex:
            self.session = None
            self.log("voice.connect_failed", "ERROR", error=type(ex).__name__)
            return "internal_error"
        if await self._capture_check(vch, member) is None:  # a failed check leaves a TTS-only session; join still succeeds
            await self._capture_open(s, member, notes)
        return None

    async def _capture_check(self, vch, member) -> str | None:
        """Pre-conditions for opening a capture, in spec order; the first failure wins."""
        c = self.ctx.config
        if not self.live_capture:
            return "live_capture_disabled"
        if not self.opus_ok:
            return "opus_not_loaded"
        if c.stt_provider == "gemini" and not c.gemini_paid_tier_confirmed:  # 12.12.23: free tier trains on audio
            return "paid_tier_not_confirmed"
        if notice.consent_gap_present(c.database_path):  # S1212-01: fail closed
            await self.reask.post(vch.guild.id, vch, member.id)
            await self.admin(f"voice.consent_gap channel={vch.id}")
            return "consent_gap"
        return None

    async def record_start(self, member) -> str | None:
        """Notes on top of talk. The slow part (notice delay, start_recording) runs in the background."""
        vch = self._vchan(member)
        if vch is None:
            return "not_in_voice"
        if (e := self._check_channel(vch)) or (e := await self._capture_check(vch, member)):
            return e
        s = self.session
        if s is not None and s.voice_channel.id != vch.id:
            return "voice_busy"
        if s is None:
            if (e := await self.join(member, notes=True)):
                return e
            return None if self.session.talk else "notice_failed"
        if not s.talk:
            return await self._capture_open(s, member, notes=True)
        return "voice_busy" if s.recording else await self._notes_start(s, member)

    async def _capture_open(self, s: VoiceSession, member, notes: bool) -> str | None:
        vch, c, db, sid = s.voice_channel, self.ctx.config, self.ctx.db, str(uuid.uuid4())
        s.started_by = member.id
        await db.execute("INSERT INTO voice_sessions(id, guild_id, voice_channel_id, text_channel_id, started_by, recording, status) "
                         "VALUES(?1,?2,?3,?3,?4,?5,'active')", sid, vch.guild.id, vch.id, member.id, int(notes))
        s.id = sid
        present = s.present()
        try:
            e, v = notice.notice_embed(c, sid, text=notice.notice_text(c, notes))
            m = await vch.send(embed=mask_embed(e), view=v, allowed_mentions=notice.NONE)
        except Exception as ex:  # S1212-05: no notice, no capture
            self.log("voice.notice_failed", "ERROR", session=sid, error=type(ex).__name__)
            await db.execute(f"UPDATE voice_sessions SET status='failed', ended_at={_NOW} WHERE id=?1", sid)
            s.reset_capture()
            await self.admin(f"voice.notice_failed channel={vch.id}")
            return "notice_failed"
        s.notice_message_id = m.id
        await db.execute("UPDATE voice_sessions SET notice_message_id=?1 WHERE id=?2", m.id, sid)
        for p in present:
            await db.execute("INSERT OR IGNORE INTO voice_notice_deliveries(session_id, user_id, method) VALUES(?1,?2,'channel')", sid, p.id)
        out = {r["user_id"] for r in await db.fetch("SELECT user_id FROM voice_optouts WHERE guild_id=?1", vch.guild.id)}
        s.allowed = {p.id for p in present} - out
        s.optedout = out & {p.id for p in present}
        s.talk, s.recording, s.notes_after = True, notes, None  # the notice covers notes from t0
        s.notes_noticed = {p.id for p in present} if notes else set()
        s.start_ts = self.clock()
        self.log("voice.talk_started", session=sid, channel=vch.id, members=len(present), notes=notes)
        s.tasks.append(self._spawn(self._begin(s)))
        return None

    async def _notes_start(self, s: VoiceSession, member) -> str | None:
        """Notes on a running talk capture: a new full notice first; start_recording is not called again."""
        c, present = self.ctx.config, s.present()
        try:
            url = notice.jump_url(s.guild.id, s.voice_channel.id, s.notice_message_id)
            e = build_embed("Voice transcription notice / ประกาศการถอดเสียง", notice.notice_text(c, True) + f"\n{url}", color=0xFFB300)
            await s.voice_channel.send(embed=mask_embed(e), allowed_mentions=notice.NONE)  # no buttons: the first notice keeps them
        except Exception as ex:
            self.log("voice.notice_failed", "ERROR", session=s.id, error=type(ex).__name__)
            return "notice_failed"
        if self.session is not s or not s.talk or s.stopping:
            return "no_session"
        await self.ctx.db.execute("UPDATE voice_sessions SET recording=1, started_by=?1 WHERE id=?2", member.id, s.id)
        s.started_by, s.segments, s.recording = member.id, [], True
        s.notes_after, s.notes_noticed = self.clock() + c.voice_notice_delay_s, {p.id for p in present}
        self.log("voice.notes_started", session=s.id, members=len(present))
        return None

    async def notes_stop(self, reason: str) -> None:
        """Ends the notes only; the capture, flusher and worker keep running (talk continues)."""
        s = self.session
        if s is None or not s.recording or s.stopping:
            return
        sid = s.id
        try:
            for ch in s.collect(force=True):
                s.enqueue(ch)
            if not await s.drain():
                self.log("voice.drain_timeout", "WARNING", session=sid)
            segs, s.segments, s.recording, s.notes_noticed = s.segments, [], False, set()  # later speech is talk only
            path = await self._note(s, segs)
            await self.ctx.db.execute("UPDATE voice_sessions SET recording=0, note_path=COALESCE(?1, note_path) WHERE id=?2", path, sid)
            await self._say(s, "Recording stopped / หยุดบันทึกแล้ว", f"reason={reason}" + ("" if path else f"\n{strings.NO_SPEECH}"))
            self.log("voice.record_done", session=sid, reason=reason, note=bool(path))
        except Exception as e:
            s.recording = False
            self.log("voice.note_failed", "ERROR", session=sid, error=type(e).__name__)
            await self._say(s, "Meeting note failed / สรุปบันทึกล้มเหลว", f"reason={reason}")

    def request_notes_stop(self, reason: str) -> None:
        self._spawn(self.notes_stop(reason))

    async def _begin(self, s: VoiceSession) -> None:
        try:
            await self.sleep(self.ctx.config.voice_notice_delay_s)
            if self.session is not s or s.stopping:
                return
            loop = asyncio.get_running_loop()
            s.start_ts = self.clock()
            s.vc.start_recording(ConsentSink(s), lambda err: loop.call_soon_threadsafe(self._after, s, err))
            s.flush_task, s.work_task = asyncio.ensure_future(s.flusher()), asyncio.ensure_future(s.worker())
            sp = getattr(self.ctx, "voice", None)  # owner 2026-12-01: Praw joined silently; say when listening starts
            if s.talk and sp is not None and hasattr(sp, "announce"):
                sp.announce(LISTENING_LINE)
        except Exception as e:
            self.log("voice.start_failed", "ERROR", session=s.id, error=type(e).__name__)
            await self.stop("start_failed")

    def _after(self, s, err) -> None:
        if err is not None and self.session is s and not s.stopping:
            self._spawn(self.receive_failed())

    async def receive_failed(self) -> None:
        """Runtime DAVE guard (12.12.11): capture off until restart."""
        self.live_capture = False
        self.log("voice.capture_disabled", "ERROR", reason="receive_failed")
        await self.admin("voice.capture_disabled reason=receive_failed")
        s = self.session
        if s is not None:
            try:
                await s.voice_channel.send(content=strings.LIVE_UNAVAILABLE, allowed_mentions=notice.NONE)
            except Exception:
                pass
        await self.stop("receive_failed")

    async def optout(self, guild_id: int, uid: int, source: str) -> None:
        s = self.session
        if s is not None and s.guild.id == guild_id:
            s.drop_user(uid)  # S1212-02: in memory first, no await before it; a DB error still keeps the user out
        await self.ctx.db.execute("INSERT INTO voice_optouts(guild_id, user_id, source) VALUES(?1,?2,?3) "
                                  f"ON CONFLICT(guild_id, user_id) DO UPDATE SET source=?3, opted_out_at={_NOW}", guild_id, uid, source)

    async def optin(self, guild_id: int, uid: int) -> None:
        await self.ctx.db.execute("DELETE FROM voice_optouts WHERE guild_id=?1 AND user_id=?2", guild_id, uid)
        s = self.session
        if s is None or s.id is None or s.guild.id != guild_id or not s.talk:
            return
        row = await self.ctx.db.fetchrow("SELECT 1 AS x FROM voice_notice_deliveries WHERE session_id=?1 AND user_id=?2", s.id, uid)
        if row is not None and any(p.id == uid for p in s.present()):
            with s.lock:
                s.allowed.add(uid)
                s.optedout.discard(uid)

    # -- listeners -------------------------------------------------------------------------------------
    async def on_voice_state(self, member, before, after) -> None:
        await self._follow(member, before, after)
        s = self.session
        if s is None:
            return
        vid = s.voice_channel.id
        was, now = getattr(before.channel, "id", None) == vid, getattr(after.channel, "id", None) == vid
        if was == now:
            return
        me = getattr(getattr(self.app.intake, "user", None), "id", None)
        if member.id == me:
            if was and not now:
                await self.stop("disconnected", leave=True)
            return
        if getattr(member, "bot", False):
            return
        if now:
            if s.talk and not s.stopping:
                await self._late_join(s, member)
            return
        with s.lock:
            s.allowed.discard(member.id)
        if not s.present():
            await self.stop("empty", leave=True)
        elif self.is_founder(member):
            self._schedule_next()  # a founder left Praw's channel: she may be needed elsewhere

    # -- founder follow (TASK-072) ---------------------------------------------------------------------
    def resolve_founder(self, guild) -> None:
        """G1T072-03 / owner sign-off: the role is matched by NAME but resolved once (ready, role events). Exactly one
        match that is neither managed nor @everyone, else follow is off and one admin line is posted per state change."""
        name = self.ctx.config.founder_role_name
        name = name if name.strip() else ""  # blank = follow off (an empty env value is the default, so off needs a blank)
        if not getattr(self.ctx.config, "voice_founder_follow", False):
            name = ""  # owner 2026-12-01: Praw waits to be called or told which room (VOICE_FOUNDER_FOLLOW=false)
        hits = [r for r in guild.roles if r.name == name] if name else []
        ok = len(hits) == 1 and not hits[0].managed and hits[0].id != guild.id
        self.founder_role_id = hits[0].id if ok else None
        state = "on" if ok else ("off" if not name else "missing" if not hits else "invalid")
        if state == self._founder_state:
            return
        self._founder_state = state
        if state in ("missing", "invalid"):
            self.log("voice.founder_role_missing" if state == "missing" else "voice.founder_role_invalid", "WARNING", matches=len(hits))
            self._spawn(self.admin(f"voice.founder_role_{state} matches={len(hits)} follow=off"))
        elif ok:
            self._schedule_next()

    def is_founder(self, m) -> bool:
        rid = self.founder_role_id
        return rid is not None and not getattr(m, "bot", False) and any(getattr(r, "id", None) == rid for r in getattr(m, "roles", ()))

    def _founders(self, ch) -> list:
        return sorted((m for m in ch.members if self.is_founder(m)), key=lambda m: m.id)

    def _busy(self, s) -> str | None:
        """Why Praw's session may not be moved (None = movable)."""
        if s is None:
            return None
        if self.music.playing or self.music.queue or self.music.now is not None:
            return "busy_music"
        if s.recording:
            return "busy_notes"
        if s.origin != "follow":
            return "manual"
        return "founder_present" if any(self.is_founder(m) for m in s.present()) else None

    def _skip(self, member, ch, reason: str) -> None:
        self.log("voice.follow_skipped", user=member.id, channel=ch.id, reason=reason)

    def _schedule_next(self, delay: float = 0) -> None:
        if self._follow_task is None or self._follow_task.done():
            self._follow_task = self._spawn(self._follow_next(delay))

    async def _follow(self, member, before, after) -> None:
        try:
            if self.founder_role_id is None or not self.is_founder(member):
                return
            old, x = before.channel, after.channel
            if old is not None and (x is None or x.id != old.id) and not self._founders(old):
                self.follow_mute.discard(old.id)  # the mute lasts until the founder leaves that channel
            if x is None or getattr(old, "id", None) == x.id:
                return
            async with self._follow_lock:
                await self._move(member, x)
        except Exception as e:
            self.log("voice.follow_failed", "WARNING", user=member.id, reason=type(e).__name__)

    async def _follow_next(self, delay: float = 0) -> None:
        try:
            if delay:
                await self.sleep(delay)
            self._follow_task = None  # a new request may queue while this one runs
            async with self._follow_lock:
                if self.founder_role_id is None or self._busy(self.session) is not None:
                    return
                g = self.app.intake.get_guild(self.ctx.config.discord_guild_id)
                best = None
                for ch in (g.voice_channels if g is not None else ()):
                    fs = self._founders(ch)
                    if fs and ch.id not in self.follow_mute and self._check_channel(ch) is None and (best is None or (len(fs), -ch.id) > (len(best[1]), -best[0].id)):
                        best = (ch, fs)
                if best is not None:
                    await self._move(best[1][0], best[0])
        except Exception as e:
            self.log("voice.follow_failed", "WARNING", reason=type(e).__name__)

    async def _move(self, member, x) -> None:
        """Decide, stop, join. Called with _follow_lock held."""
        s = self.session
        if s is not None and s.voice_channel.id == x.id:
            return
        if getattr(self._vchan(member), "id", None) != x.id:  # G2T072-01: a stale event; join() uses the member's channel now
            return self._skip(member, x, "stale")
        if self._check_channel(x):
            return self._skip(member, x, "target_not_allowed")
        if x.id in self.follow_mute:
            return self._skip(member, x, "muted")
        if (why := self._busy(s)):
            return self._skip(member, x, why)
        now = self.clock()
        self._moves = [t for t in self._moves if now - t < 3600]
        if len(self._moves) >= FOLLOW_MAX_PER_HOUR:  # G1T072-07a: follow pauses for the hour, one admin line
            self._skip(member, x, "rate")
            if self._rate_said is None or now - self._rate_said >= 3600:
                self._rate_said = now
                await self.admin(f"voice.follow_paused rate>{FOLLOW_MAX_PER_HOUR}/h")
            return
        if self._last_move is not None and now - self._last_move < FOLLOW_GAP_S:
            return self._schedule_next(FOLLOW_GAP_S - (now - self._last_move))
        self._last_move = now  # before the first await
        self._moves.append(now)
        if s is not None:
            await self.stop("follow_move", leave=True)
            if getattr(self._vchan(member), "id", None) != x.id or x.id in self.follow_mute:  # G2T072-01: moved during the stop
                self._skip(member, x, "stale")
                return self._schedule_next()
        err = await self.join(member, origin="follow")
        if err:
            self.log("voice.follow_failed", "WARNING", user=member.id, channel=x.id, reason=err)
        else:
            self.log("voice.follow_joined", user=member.id, channel=x.id)

    async def _late_join(self, s: VoiceSession, member) -> None:
        uid, db, c, notes = member.id, self.ctx.db, self.ctx.config, s.recording
        if await db.fetchrow("SELECT 1 AS x FROM voice_optouts WHERE guild_id=?1 AND user_id=?2", s.guild.id, uid):
            return
        if await db.fetchrow("SELECT 1 AS x FROM voice_notice_deliveries WHERE session_id=?1 AND user_id=?2", s.id, uid) \
                and (not notes or uid in s.notes_noticed):  # G1T070-02: a talk notice does not cover notes
            with s.lock:
                if uid not in s.optedout:
                    s.allowed.add(uid)  # rejoin: already noticed for this mode
            return
        text = notice.late_joiner_text(uid, c, notice.jump_url(s.guild.id, s.voice_channel.id, s.notice_message_id), notes)
        try:
            await s.voice_channel.send(content=text[:2000], allowed_mentions=notice.late_mentions(uid))  # S1212-05/09
        except Exception as ex:
            self.log("voice.notice_failed", "WARNING", user=uid, error=type(ex).__name__)
            return  # never captured
        await db.execute("INSERT OR IGNORE INTO voice_notice_deliveries(session_id, user_id, method) VALUES(?1,?2,'channel')", s.id, uid)
        try:  # extra, never the only notice (S12-01: DM only via dm_ok); same text as the channel message (G1T070-03)
            if await self.app.gate.dm_ok(uid):
                persona = self.ctx.personas.get(c.intake_persona)
                await self.ctx.sinks.for_dm(uid, persona).send_embed(
                    build_embed("Voice transcription notice / ประกาศการถอดเสียง", text.replace(f"<@{uid}> ", "", 1)[:3000], color=0xFFB300))
        except Exception:
            pass
        s.tasks.append(self._spawn(self._admit_later(s, uid, notes)))

    async def _admit_later(self, s: VoiceSession, uid: int, notes: bool = False) -> None:
        await self.sleep(self.ctx.config.voice_notice_delay_s)
        if self.session is not s or s.stopping or not any(p.id == uid for p in s.present()):
            return
        if await self.ctx.db.fetchrow("SELECT 1 AS x FROM voice_optouts WHERE guild_id=?1 AND user_id=?2", s.guild.id, uid):
            return
        with s.lock:
            if uid not in s.optedout:
                s.allowed.add(uid)
                if notes:
                    s.notes_noticed.add(uid)

    # -- stop ------------------------------------------------------------------------------------------
    async def stop(self, reason: str, leave: bool = False) -> None:
        was = self.music.playing
        self.music.clear()  # queue, prepares and the idle timer die with any stop or leave
        if was and getattr(self.session, "vc", None) is not None:
            self.session.vc.stop()
        s = self.session
        if s is None or s.stopping:
            return
        s.stopping = True
        try:
            if s.talk:
                await self._end_capture(s)
                if s.recording:
                    await self._write_notes(s, reason)
                else:
                    await self._set(s, "done")
        except Exception as e:
            self.log("voice.stop_failed", "ERROR", session=s.id, error=type(e).__name__)
        finally:
            leave = leave or not s.connected()
            s.cancel_tasks(all_=True)
            if leave:
                self.session = None
                if reason in ("command", "disconnected") and self._founders(s.voice_channel):
                    self.follow_mute.add(s.voice_channel.id)  # a human ended it: no follow back in while that founder stays
                try:
                    if s.vc is not None:
                        await s.vc.disconnect()
                except Exception:
                    pass
                await self.talkers.close_all("session_end")
                if reason != "follow_move":
                    self._schedule_next()
            else:
                s.reset_capture()  # stays connected for TTS

    async def _set(self, s, status: str, note_path: str | None = None) -> None:
        end = f", ended_at={_NOW}" if status in ("done", "failed") else ""
        await self.ctx.db.execute(f"UPDATE voice_sessions SET status=?1, note_path=COALESCE(?2, note_path){end} WHERE id=?3",
                                  status, note_path, s.id)

    async def _say(self, s, title: str, text: str = "") -> None:
        try:
            await s.voice_channel.send(embed=build_embed(title, text, color=0x808080), allowed_mentions=notice.NONE)
        except Exception:
            pass

    async def _end_capture(self, s: VoiceSession) -> None:
        try:
            s.vc.stop_recording()
        except Exception:
            pass
        s.cancel_tasks()  # starter, late-joiner timers and the flusher; the worker stays for the drain
        if s.start_ts is not None:
            for ch in s.collect(force=True):
                s.enqueue(ch)
        if not await s.drain():
            self.log("voice.drain_timeout", "WARNING", session=s.id)

    async def _write_notes(self, s: VoiceSession, reason: str) -> None:
        sid = s.id
        await self._set(s, "processing")
        try:
            path = await self._note(s)
        except Exception as e:
            self.log("voice.note_failed", "ERROR", session=sid, error=type(e).__name__)
            await self._set(s, "failed")
            await self._say(s, "Meeting note failed / สรุปบันทึกล้มเหลว", f"reason={reason}")
            return
        await self._set(s, "done", path)
        await self._say(s, "Recording stopped / หยุดบันทึกแล้ว", f"reason={reason}" + ("" if path else f"\n{strings.NO_SPEECH}"))
        self.log("voice.record_done", session=sid, reason=reason, note=bool(path))

    async def _note(self, s: VoiceSession, segs: list[Segment] | None = None) -> str | None:
        segs = sorted(s.segments if segs is None else segs, key=lambda x: x.offset_s)
        ids = {x.user_id for x in segs if x.user_id is not None} - s.optedout
        if not ids:
            return None  # zero segments: no note
        c, ctx = self.ctx.config, self.ctx
        root = Path(c.prompts_dir) if Path(c.prompts_dir).is_absolute() else PROJECT_ROOT / c.prompts_dir
        prompt = (root / "_system" / "meeting-note.md").read_text(encoding="utf-8")
        text = "\n".join(f"[{mmss(x.offset_s)}] {x.name}: {x.text}" if x.user_id is not None else x.text for x in segs
                         if x.user_id is None or x.user_id in ids)
        try:
            res = await ctx.engine.run(AgentRequest(  # engine wraps the text in <untrusted> (S1212-11); no tools
                agent_id=c.note_agent_id, trigger="voice_note", guild_id=s.guild.id, channel_id=s.voice_channel.id, thread_id=None,
                human_user_id=None, origin="discord", text=text, sink=ctx.sinks.null(), tools_override=(), system_extra=prompt))
        except Exception as e:  # the transcript exists only here: save it without a summary
            self.log("voice.summary_failed", "ERROR", session=s.id, error=type(e).__name__)
            res = None
        summary = res.text if res and res.ok and res.text.strip() else "Summary unavailable (the note agent failed)."
        first = next((ln.strip("# -*") for ln in sanitize_summary(summary).splitlines() if ln.strip("# -*")), "Meeting")[:120]
        vis = "members:" + ",".join(str(i) for i in sorted(ids))
        file = await ctx.knowledge.write_entry(
            "meetings", title="Meeting " + datetime.now().strftime("%Y-%m-%d %H:%M"), hook=first, tags=["meeting", "voice"],
            body=build_body(summary, segs, ids), author_agent=c.note_agent_id, run_id=getattr(res, "run_id", "") or str(uuid.uuid4()),
            trigger="voice_note", human_user_id=s.started_by, visibility=vis)  # B2-D5: always members-only
        return f"meetings/{file}"
