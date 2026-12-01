import threading
from types import SimpleNamespace as NS
from core.voice.pcm import FRAME_BYTES
from core.voice.sink import ConsentSink


class Guild:
    def __init__(self, members): self.members = set(members)
    def get_member(self, uid): return NS(id=uid) if uid in self.members else None


def session(allowed, members):
    return NS(lock=threading.Lock(), allowed=set(allowed), guild=Guild(members),
              buffers={}, first_ts={}, last_ts={}, clock=lambda: 7.0)


VOICED = __import__("array").array("h", [4000, 4000, -4000, -4000] * (FRAME_BYTES // 8)).tobytes()  # loud frame


def data(n=1):
    return NS(pcm=VOICED * n)


def test_contract():
    s = ConsentSink(session([], []))
    assert s.is_opus() is False and s.walk_children() == [] and s.walk_children(True) == [s]
    assert s.__sink_listeners__ == ()


def test_allowed_member_buffered_16k_mono():
    ss = session({1}, {1}); sink = ConsentSink(ss)
    sink.write(data(), NS(id=1)); sink.write(data(), NS(id=1))
    assert len(ss.buffers[1]) == 1280 and ss.first_ts[1] == ss.last_ts[1] == 7.0


def test_never_buffered():
    ss = session({1}, {1, 2}); sink = ConsentSink(ss)
    sink.write(data(), NS(id=2))      # opted-out / not in allowed
    ss.allowed.add(3)
    sink.write(data(), NS(id=3))      # allowed but not a guild member
    sink.write(data(), None)          # unknown speaker
    sink.write(data(), NS(id=None))
    sink.write(NS(pcm=b""), NS(id=1))  # empty frame
    assert ss.buffers == {}


def test_thread_safety():
    ss = session({1, 2}, {1, 2}); sink = ConsentSink(ss)
    def run(uid):
        for _ in range(200): sink.write(data(), NS(id=uid))
    ts = [threading.Thread(target=run, args=(u,)) for u in (1, 2, 1, 2)]
    [t.start() for t in ts]; [t.join() for t in ts]
    assert len(ss.buffers[1]) == len(ss.buffers[2]) == 400 * 640


def test_lock_held_during_write():
    ss = session({1}, {1}); sink = ConsentSink(ss)
    done = threading.Event()
    with ss.lock:
        t = threading.Thread(target=lambda: (sink.write(data(), NS(id=1)), done.set()))
        t.start()
        assert not done.wait(0.2) and ss.buffers == {}
    t.join(2)
    assert len(ss.buffers[1]) == 640


def test_cleanup():
    s = ConsentSink(session([], [])); s.cleanup(); assert s.finished


def test_real_pycord_decoder_sees_a_client_on_our_sink():  # live 2026-12-01: start_recording never calls sink.init(vc)
    import discord.opus
    from discord.voice.packets import FakePacket
    discord.opus._load_default()
    vc = NS(_ssrc_to_id={42: 1}, _connection=NS(dave_session=None), guild=NS(get_member=lambda i: NS(id=i)))
    ss = session({1}, {1}); ss.vc = vc
    sink = ConsentSink(ss)
    assert sink.client is vc
    dec = discord.opus.PacketDecoder(NS(sink=sink), 42)
    out = dec._process_packet(FakePacket(42, 1, 960))  # the real path that asserted `self.sink.client`
    assert out.source.id == 1


def test_quiet_audio_never_starts_a_chunk_and_does_not_extend_speech():  # always-on mic (live 2026-12-01)
    ss = session({1}, {1}); sink = ConsentSink(ss)
    t = [7.0]; ss.clock = lambda: t[0]
    sink.write(NS(pcm=bytes(FRAME_BYTES)), NS(id=1))
    assert 1 not in ss.buffers or not ss.buffers[1]           # quiet first: nothing buffered
    sink.write(data(), NS(id=1))
    t[0] = 9.0
    sink.write(NS(pcm=bytes(FRAME_BYTES)), NS(id=1))          # quiet after speech: buffered, last_ts unchanged
    assert ss.last_ts[1] == 7.0 and len(ss.buffers[1]) == 640 + 1280  # pre-roll frame + loud + quiet


def test_preroll_keeps_the_soft_onset_before_speech():  # live: "พราว" lost its onset and STT heard "อ่าว"
    ss = session({1}, {1}); sink = ConsentSink(ss)
    for _ in range(20):
        sink.write(NS(pcm=bytes(FRAME_BYTES)), NS(id=1))      # quiet: not a chunk yet
    assert not ss.buffers.get(1)
    sink.write(data(), NS(id=1))
    assert len(ss.buffers[1]) == 640 * 15 + 640                # 300 ms pre-roll + the loud frame
