import threading  # noqa: F401  (session.lock is a threading.Lock)
import discord
from collections import deque
from core.voice.pycord_patch import _n

PREROLL_FRAMES = 15  # 300 ms of quiet audio kept before speech starts
from core.voice.pcm import to_stt_pcm, voiced

DEFAULT_USER_CAP = 30 * 32000 * 2  # VOICE_CHUNK_S default x 16 kHz mono s16le x 2 (S1212-07)


class ConsentSink(discord.sinks.Sink):
    """py-cord 2.8.1 receive contract (router.py / opus.py): is_opus, walk_children, __sink_listeners__, write(VoiceData, source)."""
    __sink_listeners__ = ()

    def __init__(self, session):
        super().__init__()
        self.session = session  # holds .lock (threading.Lock), .allowed (set[int]), .guild, .buffers, .first_ts, .last_ts, .clock

    @property
    def client(self):  # py-cord 2.8.1 start_recording never calls sink.init(vc), so Sink.client stays None and
        return self.session.vc  # opus.PacketDecoder `assert self.sink.client` kills the router on the first packet

    def is_opus(self) -> bool:
        return False  # py-cord decodes Opus to 48 kHz stereo PCM with libopus

    def walk_children(self, with_self: bool = False):
        return [self] if with_self else []

    def write(self, data, user):  # runs on py-cord's packet-router thread
        uid = getattr(user, "id", None)
        if uid is None or not data.pcm:
            _n("sink_no_uid" if uid is None else "sink_no_pcm")
            return  # unknown speaker: dropped (10.12.4)
        s = self.session
        with s.lock:
            if uid not in s.allowed or s.guild.get_member(uid) is None:
                _n("sink_not_allowed")
                return  # opted-out / not-noticed / non-member audio is never copied
            _n("sink_buffered")
            pcm = to_stt_pcm(data.pcm)
            buf = s.buffers.setdefault(uid, bytearray())
            total_cap = getattr(s, "total_cap", None)
            if (len(buf) + len(pcm) > getattr(s, "user_cap", DEFAULT_USER_CAP)
                    or total_cap and sum(map(len, s.buffers.values())) + len(pcm) > total_cap):
                ov = getattr(s, "overflow", None)  # S1212-07: over the cap the audio is dropped; the flusher marks a gap
                if ov is not None:
                    ov[uid] = ov.get(uid, 0) + 1
                return
            loud = voiced(pcm)
            pre = s.__dict__.setdefault("preroll", {}).setdefault(uid, deque(maxlen=PREROLL_FRAMES))
            if not buf and not loud:
                pre.append(pcm)  # an always-on mic: quiet audio never starts a chunk, but its tail is kept
                _n("sink_quiet_skip")
                return
            if not buf:
                s.first_ts[uid] = s.clock()
                buf += b"".join(pre)  # live 2026-12-01: the soft onset of "พราว" was cut and STT heard "อ่าว"
                pre.clear()
            buf += pcm
            if loud:  # end of speech = VOICE_SILENCE_FLUSH_MS without a loud frame, even if packets keep coming
                s.last_ts[uid] = s.clock()
            _n("sink_loud" if loud else "sink_quiet")

    def cleanup(self):
        self.finished = True  # nothing on disk; the session drops buffers
