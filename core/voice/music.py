"""Music playback (TASK-062-M, spec r2 6.3, G062-09). One MusicPlayer per process (`mgr.music`). Preparing (download, transcode)
is injected as `prepare` by the tool, so nothing here spawns a process. Audio is Ogg Opus bytes in memory, sent as-is."""
import asyncio
import io
from array import array
import time
import unicodedata
from collections import deque
from dataclasses import dataclass
from typing import Any

import discord
from discord.oggparse import OggStream

from core.functions.logs.masking import mask_secrets
from core.voice import notice

MAX_QUEUE, PER_REQUESTER, IDLE_S, PLAY_SLACK_S, WAIT_FREE_S, MAX_PACKETS = 20, 5, 300, 30, 30, 3600 * 50 + 500
_HEADS = (b"OpusHead", b"OpusTags")
VOL_MAX = 150  # percent; above 100 the gain is clipped, so louder than 150 only distorts


def scale_pcm(pcm: bytes, gain: float) -> bytes:
    """16-bit native-endian PCM (what the Opus decoder returns) times gain, clipped to int16."""
    if gain == 1.0:
        return pcm
    a = array("h", pcm)
    if gain < 1.0:
        return array("h", [int(x * gain) for x in a]).tobytes()
    return array("h", [max(-32768, min(32767, int(x * gain))) for x in a]).tobytes()


def _codec():
    return discord.opus.Decoder(), discord.opus.Encoder()


class MusicError(Exception):
    """Carries a fixed token (queue_full)."""

    def __init__(self, token: str):
        super().__init__(token)
        self.token = token


def safe_title(t, n: int = 100) -> str:
    """Titles are untrusted: masked, markdown escaped, one line, no control or format characters, <= n chars."""
    t = " ".join(mask_secrets(str(t or "")).splitlines())
    t = "".join(c for c in t if unicodedata.category(c) not in ("Cc", "Cf", "Cs", "Co", "Cn"))
    return discord.utils.escape_markdown(t.strip())[:n] or "untitled"


class OggOpusSource(discord.AudioSource):
    """Opus packets of an Ogg Opus file, 20 ms each (OpusHead / OpusTags header packets skipped, P-MU3).
    Packets pass through untouched at gain 1.0. Once the gain changes, every later packet is decoded, scaled and re-encoded
    (the decoder keeps state, so it stays on for the rest of the track); `gain` is read per packet, so volume changes are live."""

    def __init__(self, data: bytes, gain=None, codec=_codec):
        self._gain, self._codec, self._dec, self._enc = gain, codec, None, None
        self.packets = [p for p in OggStream(io.BytesIO(data)).iter_packets() if p and not p.startswith(_HEADS)]
        if not self.packets or len(self.packets) > MAX_PACKETS:
            raise ValueError("bad_ogg")
        self.duration, self._i = len(self.packets) * 0.02, 0

    def read(self) -> bytes:
        if self._i >= len(self.packets):
            return b""
        self._i += 1
        pkt = self.packets[self._i - 1]
        g = self._gain() if self._gain else 1.0
        if g == 1.0 and self._dec is None:
            return pkt
        if self._dec is None:
            self._dec, self._enc = self._codec()
        pcm = scale_pcm(self._dec.decode(pkt, fec=False), g)
        return self._enc.encode(pcm, len(pcm) // 4)  # stereo int16: 4 bytes per sample frame

    def is_opus(self) -> bool:
        return True

    def cleanup(self) -> None:
        self.packets = []
        self._i = 0


def _dave_state(vc) -> dict:
    """Discord voice E2EE (DAVE): py-cord sends packets unencrypted until the session is ready, and clients drop them."""
    c = getattr(vc, "_connection", None)
    sess = getattr(c, "dave_session", None)
    return {"dave_proto": int(getattr(c, "dave_protocol_version", 0) or 0), "dave_ready": bool(sess is not None and sess.ready),
            "mode": str(getattr(vc, "mode", ""))[:40]}


async def _dave_ready(vc, wait_s: float = 5.0) -> None:
    for _ in range(int(wait_s * 10)):
        st = _dave_state(vc)
        if st["dave_proto"] == 0 or st["dave_ready"]:
            return
        await asyncio.sleep(0.1)


@dataclass
class QueueItem:
    id: int
    kind: str          # url | attachment | file
    ref: Any
    requester_id: int
    title: str = ""    # safe_title()d; replaced by the extractor title once known
    ready: Any = None  # Future -> None once it starts playing, else the failure token (lets the tool answer truthfully)

    def settle(self, tok: str | None) -> None:
        if self.ready is not None and not self.ready.done():
            self.ready.set_result(tok)


class MusicPlayer:
    def __init__(self, mgr):
        self.mgr = mgr
        self.queue: deque[QueueItem] = deque()
        self.now: QueueItem | None = None
        self.playing = False                 # True only while audio is being sent (TTS yields to it)
        self.joined = False                  # music made the join: idle leave applies
        self.prepare = None                  # async (item) -> (bytes, title|None); raises an object with .token on failure
        self._n = 0
        self._task: asyncio.Task | None = None
        self._ahead: tuple[QueueItem, asyncio.Task] | None = None
        self._cur: asyncio.Task | None = None
        self._skipped: QueueItem | None = None
        self._idle: asyncio.Task | None = None
        self.volume = 100                    # percent, kept across tracks for this process

    # -- commands (all synchronous state changes) ------------------------------------------------------
    def add(self, kind: str, ref, requester_id: int, title: str) -> int:
        mine = [i for i in (*self.queue, self.now) if i is not None and i.requester_id == requester_id]
        if len(self.queue) + (self.now is not None) >= MAX_QUEUE or len(mine) >= PER_REQUESTER:
            raise MusicError("queue_full")
        self._n += 1
        self.queue.append(QueueItem(self._n, kind, ref, requester_id, safe_title(title), asyncio.get_running_loop().create_future()))
        self._cancel_idle()
        if self._task is None or self._task.done():
            self._task = self.mgr._spawn(self._work())
        return self._n

    def skip(self) -> bool:
        if self.now is None:
            return False
        self._skipped = self.now
        vc = self._vc()
        if self.playing and vc is not None:
            vc.stop()
        elif self._cur is not None:
            self._cur.cancel()
        return True

    def stop(self) -> bool:
        had = self.now is not None or bool(self.queue)
        self.clear()
        vc = self._vc()
        if vc is not None and vc.is_playing():
            vc.stop()
        return had

    def clear(self) -> None:
        """Drop all state (stop, leave, disconnect): queue, prepares, the worker and the idle timer."""
        for i in (*self.queue, self.now):
            if i is not None:
                i.settle("stopped")
        self.queue.clear()
        for t in (self._task, self._cur, self._ahead[1] if self._ahead else None):
            if t is not None and t is not asyncio.current_task():
                t.cancel()
        self._task = self._cur = self._ahead = None
        self.now, self.playing, self.joined, self._skipped = None, False, False, None
        self._cancel_idle()

    def set_volume(self, level: int) -> int:
        self.volume = max(0, min(VOL_MAX, int(level)))
        return self.volume

    def up_next(self, limit: int = 10) -> list[str]:
        q = list(self.queue)
        rows = [f"{n}. #{i.id}: {i.title}" for n, i in enumerate(q[:limit], 1)]
        return rows + ([f"... and {len(q) - limit} more"] if len(q) > limit else [])

    def listing(self) -> str:
        rows = [f"🎵 Now playing #{self.now.id}: {self.now.title}"] if self.now else []
        nxt = self.up_next()
        rows += (["Up next:"] + nxt) if nxt else []
        return "\n".join(rows + [f"Volume {self.volume}%"])[:1900] if rows else "queue is empty"

    # -- internals -------------------------------------------------------------------------------------
    def _vc(self):
        s = self.mgr.session
        return s.vc if s is not None else None

    def _cancel_idle(self) -> None:
        if self._idle is not None and self._idle is not asyncio.current_task():
            self._idle.cancel()
        self._idle = None

    async def _say(self, text: str) -> None:
        s = self.mgr.session
        if s is None:
            return
        try:
            await s.voice_channel.send(content=text, allowed_mentions=notice.NONE, suppress_embeds=True)
        except Exception:
            pass

    async def _prep(self, item: QueueItem):
        """-> (data, title, token). Never raises except CancelledError."""
        t0 = time.monotonic()
        try:
            data, title = await self.prepare(item)
            return data, title, None
        except asyncio.CancelledError:
            raise
        except Exception as e:
            tok = getattr(e, "token", None)
            self.mgr.log("music.prepare_failed", "WARNING", error=tok or type(e).__name__, why=str(getattr(e, "detail", "") or "")[:120],
                         ms=int((time.monotonic() - t0) * 1000))
            return None, None, tok if isinstance(tok, str) else "music_failed"

    def _ahead_start(self) -> None:
        if self._ahead is None and self.queue and self.prepare is not None:
            nxt = self.queue[0]
            self._ahead = (nxt, asyncio.ensure_future(self._prep(nxt)))

    async def _work(self) -> None:
        try:
            while self.queue:
                item = self.now = self.queue.popleft()
                if self._ahead is not None and self._ahead[0] is item:
                    self._cur, self._ahead = self._ahead[1], None
                else:
                    self._cur = asyncio.ensure_future(self._prep(item))
                try:
                    data, title, tok = await self._cur
                except asyncio.CancelledError:
                    if self._skipped is not item:
                        raise
                    data, title, tok = None, None, "skipped"
                self._cur = None
                if title:
                    item.title = safe_title(title)
                if tok is None:
                    tok = await self._play(item, data)
                item.settle(tok)  # _play settles None as soon as playback starts
                if tok and tok != "skipped":
                    await self._say(f"Could not play #{item.id}: {tok}")
                self._skipped = self.now = None
            self._arm_idle()
        finally:
            self.playing = False

    async def _play(self, item: QueueItem, data: bytes) -> str | None:
        s = self.mgr.session
        try:
            src = OggOpusSource(data, gain=lambda: self.volume / 100)
        except Exception:
            return "music_transcode_failed"
        for _ in range(WAIT_FREE_S * 2):   # a TTS reply may hold the voice client
            s = self.mgr.session
            if s is None or not s.connected():
                return "not_in_voice"
            if not s.vc.is_playing():
                break
            await self.mgr.sleep(0.5)
        # G062-09: re-check right before play, with no await between the check and vc.play
        if s is None or not s.connected():
            return "not_in_voice"
        if self._skipped is item:
            return "skipped"
        if s.recording:
            self.queue.clear()
            return "recording_active"
        if s.vc.is_playing():
            return "voice_busy"
        loop, done = asyncio.get_running_loop(), asyncio.Event()
        self.playing = True
        try:
            err: list = []

            def after(e):
                err.append(type(e).__name__ if e else None)
                loop.call_soon_threadsafe(done.set)
            await _dave_ready(s.vc)
            s.vc.play(src, after=after)
            t0 = time.monotonic()
            self.mgr.log("music.started", id=item.id, secs=int(src.duration), connected=bool(s.vc.is_connected()), **_dave_state(s.vc))
            item.settle(None)
            self._ahead_start()
            nxt = self.up_next(5)
            await self._say("\n".join([f"Now playing #{item.id}: {item.title}"] + (["Up next:"] + nxt if nxt else []))[:1900])
            try:
                await asyncio.wait_for(done.wait(), src.duration + PLAY_SLACK_S)
                end = "skipped" if self._skipped is item else "done"
            except asyncio.TimeoutError:
                s.vc.stop()
                end = "timeout"
            # an early end with error= is the player thread failing (the after callback used to drop it)
            self.mgr.log("music.ended", "WARNING" if err and err[0] else "INFO", id=item.id, end=end, error=err[0] if err else None,
                         played_s=int(time.monotonic() - t0), secs=int(src.duration))
        except discord.ClientException:
            return "voice_busy"
        finally:
            self.playing = False
        return None

    def _arm_idle(self) -> None:
        s = self.mgr.session
        if self.joined and s is not None and not s.recording and self._idle is None:
            self._idle = self.mgr._spawn(self._idle_leave())

    async def _idle_leave(self) -> None:
        await self.mgr.sleep(IDLE_S)
        s = self.mgr.session
        self._idle = None
        if s is not None and self.joined and not self.queue and self.now is None and not s.recording:
            await self.mgr.stop("idle", leave=True)
