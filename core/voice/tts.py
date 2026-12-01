"""TTS (spec 12.12.12, S1212-03, S1212-10): Gemini PCM -> MonoPcmSource frames -> Praw's voice connection. No ffmpeg."""
import asyncio
import re
import unicodedata
import uuid
from collections import deque

import discord

from core.functions.logs.masking import mask_secrets
from core.interfaces import Usage
from core.voice.pcm import MonoPcmSource

# the 30 Gemini prebuilt voices; a persona's `voice:` frontmatter must be one of these
TTS_VOICES = frozenset("Zephyr Puck Charon Kore Fenrir Leda Orus Aoede Callirrhoe Autonoe Enceladus Iapetus Umbriel Algieba Despina "
                       "Erinome Algenib Rasalgethi Laomedeia Achernar Alnilam Schedar Gacrux Pulcherrima Achird Zubenelgenubi "
                       "Vindemiatrix Sadachbia Sadaltager Sulafat".split())
RATES = (8000, 12000, 16000, 24000, 48000)  # S1212-10 allowlist (all divide 48000)
MAX_PCM_CEILING = 6_000_000                # hard ceiling per reply, S1212-10 (about 125 s at 24 kHz mono)
SEC_PER_CHAR = 0.12                         # generous speech pace (~8 chars/s)
MAX_PCM_BYTES = MAX_PCM_CEILING             # default cap, kept for importers


def max_pcm_bytes(max_chars: int, rate: int = 24000) -> int:
    """G2B2-09: reply cap derived from TTS_MAX_CHARS (16-bit mono), never above the hard ceiling."""
    return min(MAX_PCM_CEILING, int(max_chars * SEC_PER_CHAR * rate * 2))
QUEUE_MAX = 5
_MIME = re.compile(r"^audio/l16\s*(?:;\s*[a-z]+=[^;]*)*$", re.IGNORECASE)
_RATE = re.compile(r";\s*rate=(\d{1,6})\b", re.IGNORECASE)
_FENCE, _INLINE, _LINK, _MD = re.compile(r"```.*?```", re.S), re.compile(r"`([^`]*)`"), re.compile(r"\[([^\]]*)\]\([^)]*\)"), re.compile(r"[*_#>~|]+")


class TtsSource(MonoPcmSource, discord.AudioSource):
    pass


def parse_mime(mime: str) -> int:
    m = _RATE.search(mime or "")
    if not _MIME.match(mime or "") or not m or int(m[1]) not in RATES:
        raise ValueError("tts_format_unsupported")
    return int(m[1])


_DISCORD = re.compile(r"<a?:\w+:\d+>|<[@#][!&]?\d+>|https?://\S+")


def speakable(text: str, limit: int) -> str:
    t = mask_secrets(text)  # S1212-03: before TTS
    t = _LINK.sub(r"\1", _INLINE.sub(r"\1", _FENCE.sub(" ", t)))
    t = _DISCORD.sub(" ", t)  # mentions, custom emoji and bare links are not speech
    t = "".join(c for c in t if unicodedata.category(c) not in ("So", "Sk", "Cs", "Co", "Cf") or c == "\u200d")
    t = t.replace("\u200d", "")
    return re.sub(r"\s+", " ", _MD.sub("", t)).strip()[:limit]


def split_speech(text: str, first: int = 40, rest: int = 120) -> list[str]:
    """Spoken pieces cut at spaces: a short first piece so sound starts sooner, longer pieces after."""
    words, out, cur = text.split(), [], ""
    for w in words:
        lim = first if not out else rest
        if cur and len(cur) + 1 + len(w) > lim:
            out.append(cur)
            cur = w
        else:
            cur = f"{cur} {w}" if cur else w
    if cur:
        out.append(cur)
    return out or [text]


class Speaker:
    """VoiceHooks implementation. Speaks only replies posted in the voice channel's own text chat."""

    def __init__(self, ctx, mgr, timeout_s: float = 12):  # fail fast: a slow TTS falls back to text
        self.ctx, self.mgr, self.timeout_s = ctx, mgr, timeout_s
        self.queue: deque = deque()
        self._task: asyncio.Task | None = None

    def _log(self, event: str, level: str = "INFO", **f) -> None:
        self.ctx.log.write_log("voice", event, level, **f)

    def announce(self, text: str) -> None:
        """A short line from Praw herself (not a reply), e.g. when listening starts. Skipped while music plays."""
        t = speakable(text, self.ctx.config.tts_max_chars)
        if t and len(self.queue) < QUEUE_MAX:
            self.queue.append((self.mgr.app.intake_persona if self.mgr.app else "praw", t, None))
            if self._task is None or self._task.done():
                self._task = asyncio.ensure_future(self._run())

    def can_speak(self, text: str) -> bool:
        """A voice-only reply is possible: connected, no music, and the whole text fits one spoken reply."""
        s, c = self.mgr.session, self.ctx.config
        full = speakable(text, 10**6)
        return (s is not None and s.connected() and not self.mgr.music.playing and bool(full)
                and len(full) <= c.tts_max_chars and self.ctx.providers.get(c.tts_model.rpartition("/")[0] or "google") is not None)

    async def after_reply(self, guild_id, user_id, persona, text, channel_id=None, fallback=None) -> None:
        """fallback: async () -> None, called when this reply ends up not spoken (voice-only replies post their text)."""
        try:
            if not await self._enqueue(guild_id, user_id, persona, text, channel_id, fallback) and fallback is not None:
                await fallback()
        except Exception as e:  # voice failures never reach the reply path
            self._log("tts.failed", "ERROR", error=type(e).__name__)

    async def _enqueue(self, guild_id, user_id, persona, text, channel_id, fallback) -> bool:
        """True when queued for speech. Errors propagate to after_reply's handler."""
        s = self.mgr.session
        if s is None or guild_id != s.guild.id or channel_id != s.voice_channel.id or not s.connected():
            return False  # S1212-03: never DMs or other channels
        member = s.guild.get_member(user_id)
        vs = getattr(member, "voice", None)
        if getattr(getattr(vs, "channel", None), "id", None) != s.voice_channel.id:
            return False
        t = speakable(text, self.ctx.config.tts_max_chars)
        if not t:
            return False
        if len(self.queue) >= QUEUE_MAX:
            self._log("tts.queue_full", "WARNING")
            return False
        self.queue.append((persona.id, t, fallback))
        if self._task is None or self._task.done():
            self._task = asyncio.ensure_future(self._run())
        return True

    async def _run(self) -> None:
        while self.queue:
            pid, t, fallback = self.queue.popleft()
            self._rest = None  # pieces not spoken when a reply stops part-way
            played = False
            try:
                played = await self._speak(pid, t) is True
            except Exception as e:
                self._log("tts.failed", "ERROR", error=type(e).__name__, code=getattr(e, "code", None))
            if fallback is not None and (not played or self._rest):
                try:
                    await (fallback() if not played else fallback(self._rest))  # post only what was not spoken
                except Exception as e:
                    self._log("tts.fallback_failed", "ERROR", error=type(e).__name__)

    async def _synth(self, adapter, prov, model, voice, pid, piece):
        """-> (pcm, rate) or None (logged). One TTS call for one piece of a reply."""
        out = await adapter.synthesize_speech(model=model, text=piece, voice=voice, timeout_s=self.timeout_s)
        await self.ctx.budget.record(pid, prov or "google", model, Usage(), "tts", units=len(piece), ref=f"tts:{uuid.uuid4()}")
        if out is None:
            return None
        pcm, mime = out
        try:
            rate = parse_mime(mime)
        except ValueError:
            self._log("tts.format_unsupported", "WARNING", code="tts_format_unsupported")
            return None
        if len(pcm) > max_pcm_bytes(self.ctx.config.tts_max_chars, rate):
            self._log("tts.too_large", "WARNING", size=len(pcm))
            return None
        return pcm, rate

    async def _speak(self, pid: str, text: str) -> None:
        """Pieces are synthesised one ahead of playback (owner 2026-12-01: whole-reply TTS took 5-6 s before any sound)."""
        c, s = self.ctx.config, self.mgr.session
        if s is None or not s.connected():
            return
        if self.mgr.music.playing:  # G062-09: first check, before any synthesis cost
            self._log("tts.skipped", reason="music")
            return
        prov, _, model = c.tts_model.rpartition("/")
        adapter = self.ctx.providers.get(prov or "google")
        if adapter is None:
            self._log("tts.skipped", reason="no_provider")
            return
        p = self.ctx.personas.get(pid)
        voice = p.voice if p is not None and p.voice else c.tts_voice
        pieces = split_speech(text)
        nxt = asyncio.ensure_future(self._synth(adapter, prov, model, voice, pid, pieces[0]))
        vc, played, i = None, False, 0
        try:
            for i in range(len(pieces)):
                try:
                    got = await nxt
                except Exception as e:  # a piece failed (timeout, provider down): the rest goes to text
                    self._log("tts.failed", "ERROR", error=type(e).__name__, code=getattr(e, "code", None))
                    got, nxt = None, None
                nxt = (asyncio.ensure_future(self._synth(adapter, prov, model, voice, pid, pieces[i + 1]))
                       if i + 1 < len(pieces) else None)
                if got is None:
                    break
                if self.mgr.music.playing:  # right before play (music may have started during synthesis)
                    self._log("tts.skipped", reason="music")
                    break
                if i == 0:
                    vc = await self.mgr.talkers.get(pid)  # the persona's own account, or None: Praw speaks with its voice
                    if vc is None and pid != self.mgr.app.intake_persona:
                        self._log("voice.persona_fallback", persona=pid, reason=self.mgr.talkers.reason)
                if self.mgr.session is not s or s.stopping or not s.connected() or self.mgr.music.playing:
                    self._log("tts.skipped", reason="music" if self.mgr.music.playing else "stopped")
                    break
                await s.play(TtsSource(*got), vc)
                played = True
                self.mgr.talkers.touch(pid)
                i += 1
            else:
                i = len(pieces)
        finally:
            if played and i < len(pieces):
                self._rest = " ".join(pieces[i:])
            if nxt is not None and not nxt.done():
                nxt.cancel()
        return True if played else None
