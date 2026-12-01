"""TASK-062-M: discord_music gates, queue caps, sources, OggOpusSource, MusicPlayer, TTS skip, stop/idle leave, /music commands."""
import asyncio
import importlib.util
import os
import re
import struct
from pathlib import Path
from types import SimpleNamespace as NS

import discord
import pytest

from core.config import PROJECT_ROOT
from core.interfaces import AttachmentRef
from core.tools_builtin import net, pins
from core.tools_builtin.service import ToolErr
from core.voice import ext, music as vm, notice
from core.voice.music import MAX_QUEUE, PER_REQUESTER, OggOpusSource, safe_title
from core.voice.tts import Speaker
from tests.tools_builtin.test_tb_framework import DEV, P, mk, tctx
from tests.voice.vfakes import G, U1, U2, VC_ID

spec = importlib.util.spec_from_file_location("music_tool_unit", PROJECT_ROOT / "tools/discord/music/tool.py")
tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tool)
tool.FIRST_WAIT_S = 0.3  # keep the "still downloading" path fast in tests
CDN = "https://cdn.discordapp.com/attachments/1/2/f.mp3"


def page(serial, flag, gran, seq, packets):
    seg = b"".join(bytes([255] * (len(p) // 255) + [len(p) % 255]) for p in packets)
    return b"OggS" + struct.pack("<BBQIIIB", 0, flag, gran, serial, seq, 0, len(seg)) + seg + b"".join(packets)


def ogg(n=5):
    head = b"OpusHead" + bytes([1, 2]) + struct.pack("<HIhB", 312, 48000, 0, 0)
    return page(1, 2, 0, 0, [head]) + page(1, 0, 0, 1, [b"OpusTags" + bytes(8)]) + page(1, 4, n * 960, 2, [bytes([0xfc, i]) + bytes(20) for i in range(1, n + 1)])


# ---- OggOpusSource and titles
def test_ogg_source_skips_headers_and_is_opus():
    s = OggOpusSource(ogg(5))
    assert s.is_opus() and s.duration == pytest.approx(0.1)
    got = [s.read() for _ in range(5)]
    assert all(p[0] == 0xfc for p in got) and s.read() == b"" and not any(p.startswith((b"OpusHead", b"OpusTags")) for p in got)
    for bad in (b"junk", b"", ogg(0)):
        with pytest.raises(Exception):
            OggOpusSource(bad)


def test_safe_title_masks_escapes_folds_and_caps():
    t = safe_title("a\nb\r\n*bold* _u_ AIzaSyA-1234567890abcdefghijklmnopqrstuv0 ‮\u0007" + "x" * 300)
    assert "\n" not in t and "AIzaSy" not in t and "‮" not in t and "\\*bold\\*" in t and len(t) <= 100
    assert safe_title("") == "untitled"


def test_no_py_cord_ffmpeg_player_anywhere():
    for base in ("core", "tools"):
        for f in (PROJECT_ROOT / base).rglob("*.py"):
            assert not re.search(r"FFmpeg\w*Audio", f.read_text(errors="ignore")), f


# ---- world
class MVC:
    """Voice client fake that really plays: `finish()` ends the track."""

    def __init__(self, base):
        self.base, self.src, self.after, self.played = base, None, None, []

    def __getattr__(self, n): return getattr(self.base, n)
    def is_playing(self): return self.src is not None
    def is_connected(self): return self.base.is_connected()

    def play(self, src, after=None):
        if self.src is not None:
            raise discord.ClientException("already playing")
        self.src, self.after = src, after
        self.played.append(src)

    def stop(self):
        self.finish()

    def finish(self):
        a, self.src = self.after, None
        if a:
            a(None)


@pytest.fixture
def mw(w):
    w.mgr.live_capture = False  # music tests are not about talk
    w.app.intake.get_guild = lambda gid: w.guild
    w.vch.sent_kw = []
    orig = w.vch.send

    async def send(content=None, **kw):
        w.vch.sent_kw.append(kw)
        return await orig(content=content, **kw)
    w.vch.send = send
    w.mvc = w.vch.vc = MVC(w.vc)
    w.ctx.settings = NS(tool_enabled=_on)
    return w


async def _on(k): return True


async def tick(n=20):
    for _ in range(n):
        await asyncio.sleep(0)


def envo(w, tmp_path, **kw):
    svc, _ = mk(tmp_path)
    t = tctx(P("dev1", DEV), guild_id=G, human_user_id=U1, urls={"https://x.example/s"}, **kw)
    return NS(tctx=t, app=w.ctx, svc=svc), t


@pytest.fixture(autouse=True)
def installed(monkeypatch):
    monkeypatch.setattr(pins, "require", lambda n, *a: "/x/" + n)


async def fake_prepare(item):
    return ogg(), f"T{item.id}"


# ---- gates
async def test_gates(mw, tmp_path):
    e, t = envo(mw, tmp_path)
    mw.ctx.voice_manager, mgr = None, mw.mgr
    with pytest.raises(ToolErr, match="voice_disabled"):
        await tool.run({"action": "queue"}, e)
    mw.ctx.voice_manager = mgr
    mgr.opus_ok = False
    with pytest.raises(ToolErr, match="opus_not_loaded"):
        await tool.run({"action": "queue"}, e)
    mgr.opus_ok = True
    for kw in ({"trigger": "schedule"}, {"human_user_id": None}):
        e2, _ = envo(mw, tmp_path)
        for k, v in kw.items():
            setattr(e2.tctx, k, v)
        with pytest.raises(ToolErr, match="not_in_voice"):
            await tool.run({"action": "play", "url": "https://x.example/s"}, e2)
    mw.mem[U1].voice.channel = None
    with pytest.raises(ToolErr, match="not_in_voice"):
        await tool.run({"action": "play", "url": "https://x.example/s"}, e)


async def test_play_joins_queues_and_recording_blocks(mw, tmp_path):
    e, t = envo(mw, tmp_path)
    mw.mgr.music.prepare = fake_prepare
    r = await tool.run({"action": "play", "url": "https://x.example/s"}, e)
    assert r.content == "now playing #1: T1" and mw.mgr.session is not None and mw.mgr.music.joined
    other = NS(id=VC_ID + 1)
    mw.mem[U1].voice.channel = other
    with pytest.raises(ToolErr, match="voice_busy"):
        await tool.run({"action": "play", "url": "https://x.example/s"}, e)
    mw.mem[U1].voice.channel = mw.vch
    mw.mgr.session.recording = True
    with pytest.raises(ToolErr, match="recording_active"):
        await tool.run({"action": "play", "url": "https://x.example/s"}, e)


async def test_music_join_starts_talk_and_plays_during_talk_only(mw, tmp_path):  # TASK-070 OQ-1, D5
    mw.mgr.live_capture = True
    e, t = envo(mw, tmp_path)
    mw.mgr.music.prepare = fake_prepare
    r = await tool.run({"action": "play", "url": "https://x.example/s"}, e)
    s = mw.mgr.session
    assert r.content == "now playing #1: T1" and s.talk and not s.recording and mw.mvc.played
    assert mw.vch.sent[0].embed is not None and "voice talk mode" in mw.vch.sent[0].embed.description
    mw.ctx.providers = {"google": (tts := Tts())}
    mw.mgr.music.playing = True
    await Speaker(mw.ctx, mw.mgr)._speak("praw", "hello")
    assert tts.calls == 0 and mw.log.events("tts.skipped") == [{"reason": "music"}]


async def test_source_rules(mw, tmp_path, monkeypatch):
    e, t = envo(mw, tmp_path)
    mw.mgr.music.prepare = fake_prepare
    for a in ({}, {"url": "https://x.example/s", "file": "a.mp3"}):
        with pytest.raises(ToolErr, match="invalid_source"):
            await tool.run({"action": "play", **a}, e)
    with pytest.raises(ToolErr, match="url_not_in_chat"):
        await tool.run({"action": "play", "url": "https://evil.example/x"}, e)
    with pytest.raises(ToolErr, match="attachment_not_found"):
        await tool.run({"action": "play", "attachment": "a1"}, e)
    t.attachments = (AttachmentRef("a1", "big.mp3", "audio/mpeg", (25 << 20) + 1, CDN), AttachmentRef("a2", "ok.mp3", "audio/mpeg", 10, CDN))
    with pytest.raises(ToolErr, match="too_large"):
        await tool.run({"action": "play", "attachment": "a1"}, e)
    assert (await tool.run({"action": "play", "attachment": "a2"}, e)).content.startswith("now playing #1")


async def test_queue_caps_total_and_per_requester(mw, tmp_path):
    e, t = envo(mw, tmp_path)
    m = mw.mgr.music
    gate = asyncio.Event()

    async def slow(item):
        await gate.wait()
        return ogg(), "t"
    m.prepare = slow
    for _ in range(PER_REQUESTER):
        await tool.run({"action": "play", "url": "https://x.example/s"}, e)
    with pytest.raises(ToolErr, match="queue_full"):
        await tool.run({"action": "play", "url": "https://x.example/s"}, e)
    for u in range(100, 100 + MAX_QUEUE):
        try:
            m.add("url", "u", u, "x")
        except vm.MusicError as x:
            assert x.token == "queue_full" and len(m.queue) + (m.now is not None) == MAX_QUEUE
            break
    else:
        raise AssertionError("total cap never hit")
    m.clear()


# ---- file source
@pytest.fixture
def mdir(tmp_path, monkeypatch):
    d = tmp_path / "music"
    d.mkdir()
    monkeypatch.setattr(tool, "MUSIC_DIR", str(d))
    return d


def test_music_file_rules(mdir, tmp_path):
    (mdir / "a.mp3").write_bytes(b"x")
    (mdir / "sub").mkdir()
    (mdir / "sub" / "b.FLAC").write_bytes(b"x")
    assert tool._music_file("a.mp3") == os.path.realpath(mdir / "a.mp3") and tool._music_file("sub/b.FLAC")
    (tmp_path / "out.mp3").write_bytes(b"x")
    os.symlink(tmp_path / "out.mp3", mdir / "link.mp3")
    os.symlink(tmp_path, mdir / "dirlink")
    os.link(mdir / "a.mp3", mdir / "hard.mp3")        # nlink 2 for both
    (mdir / "ctl‮.mp3").write_bytes(b"x")
    (mdir / "note.txt").write_bytes(b"x")
    bad = ["../out.mp3", "/etc/hosts", "link.mp3", "dirlink/out.mp3", "hard.mp3", "a.mp3.txt", "note.txt", "sub", "nope.mp3", "", "a\\.mp3",
           "a/../a.mp3", "ctl‮.mp3", "dup.mp3", "x" * 300 + ".mp3", "a\x00.mp3", 5, "./a.mp3"]
    for b in bad:
        with pytest.raises(ToolErr, match="bad_music_file"):
            tool._music_file(b)


async def test_list_files_escapes_and_flags(mw, tmp_path, mdir):
    (mdir / "ok.mp3").write_bytes(b"x")
    (mdir / "bad‮.mp3").write_bytes(b"x")
    (mdir / "skip.txt").write_bytes(b"x")
    e, _ = envo(mw, tmp_path)
    out = (await tool.run({"action": "list_files"}, e)).content
    assert "ok.mp3" in out and "bad\\u202e.mp3 [unsafe_name]" in out and "\u202e" not in out and "skip.txt" not in out


def test_duplicate_names_fold_nfc_casefold(mdir, monkeypatch):
    (mdir / "a.mp3").write_bytes(b"x")
    names = ["A.mp3", "a.MP3", "caf\u00e9.mp3", "cafe\u0301.mp3", "other.mp3"]  # the test FS is case/normalization-insensitive
    monkeypatch.setattr(tool.os, "walk", lambda *a, **k: iter([(str(mdir), [], names)]))
    monkeypatch.setattr(tool.os, "lstat", lambda p: os.stat(mdir / "a.mp3"))
    out = tool._list_files()
    assert out.count("[duplicate]") == 4 and "other.mp3 [" not in out
    monkeypatch.undo()
    monkeypatch.setattr(tool, "MUSIC_DIR", str(mdir))
    monkeypatch.setattr(tool.os, "listdir", lambda d: ["a.mp3", "A.MP3"])
    with pytest.raises(ToolErr, match="bad_music_file"):
        tool._music_file("a.mp3")


# ---- prepare plumbing (no sandbox): the child argv is the spec's, the output is checked
def test_ffmpeg_argv_verbatim():
    a = tool._ffargs().argv("F", "IN", "OUT")
    assert a[:7] == ["F", "-nostdin", "-hide_banner", "-loglevel", "error", "-protocol_whitelist", "file"]
    assert a[a.index("-t") + 1] == "3600" and a[a.index("-fs") + 1] == str(64 << 20) and a[-3:] == ["-f", "ogg", "OUT"]
    assert "-i" in a and a[a.index("-i") + 1] == "IN" and "-map_metadata" in a and "libopus" in a


# ---- MusicPlayer
async def test_play_flow_status_text_and_rechecks(mw, tmp_path):
    e, _ = envo(mw, tmp_path)
    m = mw.mgr.music
    m.prepare = fake_prepare
    await tool.run({"action": "play", "url": "https://x.example/s"}, e)
    await tool.run({"action": "play", "url": "https://x.example/s"}, e)
    await tick()
    assert m.playing and len(mw.mvc.played) == 1 and isinstance(mw.mvc.played[0], OggOpusSource)
    assert mw.vch.sent[0].content == "Now playing #1: T1"  # #2 is queued after #1 started
    kw = mw.vch.sent_kw[0]
    assert kw["allowed_mentions"] is notice.NONE and kw["suppress_embeds"] is True
    assert (await tool.run({"action": "queue"}, e)).content.count("#") >= 2
    mw.mvc.finish()
    await tick()
    assert len(mw.mvc.played) == 2 and mw.vch.sent[1].content == "Now playing #2: T2"
    mw.mvc.finish()
    await tick()
    assert not m.playing and m.now is None


async def test_prepare_failure_posts_fixed_text_and_continues(mw, tmp_path):
    m = mw.mgr.music

    async def prep(item):
        if item.id == 1:
            raise ToolErr("music_source_failed:geo")
        if item.id == 2:
            raise RuntimeError("secret AIzaSyA-1234567890abcdefghijklmnopqrstuv0")
        return ogg(), "ok"
    m.prepare = prep
    await mw.mgr.join(mw.mem[U1])
    for _ in range(3):
        m.add("url", "u", U1, "x")
    await tick(60)
    texts = [x.content for x in mw.vch.sent]
    assert texts[:3] == ["Could not play #1: music_source_failed:geo", "Could not play #2: music_failed", "Now playing #3: ok"]


async def test_worker_rechecks_recording_and_waits_for_tts(mw, tmp_path):
    m = mw.mgr.music
    m.prepare = fake_prepare
    await mw.mgr.join(mw.mem[U1])
    s = mw.mgr.session
    mw.mvc.src = object()                     # TTS holds the voice client
    m.add("url", "u", U1, "x")
    await tick()
    assert mw.mvc.played == [] and not m.playing
    mw.mvc.src = None
    await tick()
    assert len(mw.mvc.played) == 1
    mw.mvc.finish()
    await tick()
    s.recording = True                        # recording started while the item was prepared
    m.add("url", "u", U1, "x")
    await tick()
    assert len(mw.mvc.played) == 1 and mw.vch.sent[-1].content == "Could not play #2: recording_active"


async def test_skip_stop_and_cancel_prepare(mw, tmp_path):
    e, _ = envo(mw, tmp_path)
    m = mw.mgr.music
    with pytest.raises(ToolErr, match="nothing_playing"):
        await tool.run({"action": "skip"}, e)
    m.prepare = fake_prepare
    await tool.run({"action": "play", "url": "https://x.example/s"}, e)
    await tool.run({"action": "play", "url": "https://x.example/s"}, e)
    await tick()
    assert (await tool.run({"action": "skip"}, e)).content == "skipped"
    await tick()
    assert len(mw.mvc.played) == 2                       # skip moved on to #2
    assert (await tool.run({"action": "stop"}, e)).content == "stopped"
    await tick()
    assert not m.queue and m.now is None and not m.playing and mw.mvc.src is None
    ev = asyncio.Event()

    async def hang(item):
        await ev.wait()
    m.prepare = hang
    await tool.run({"action": "play", "url": "https://x.example/s"}, e)
    await tick()
    assert m.skip()                                      # cancels a prepare in flight
    await tick()
    assert m.now is None and not m.queue


async def test_prefetch_holds_at_most_one_ahead(mw):
    m = mw.mgr.music
    started = []

    async def prep(item):
        started.append(item.id)
        return ogg(), "t"
    m.prepare = prep
    await mw.mgr.join(mw.mem[U1])
    for u in (U1, U2, U1):
        m.add("url", "u", u, "x")
    await tick()
    assert started == [1, 2]                              # #3 waits until #2 starts playing


async def test_manager_stop_clears_music_and_idle_leave(mw):
    m = mw.mgr.music
    m.prepare = fake_prepare
    await mw.mgr.join(mw.mem[U1])
    m.joined = True
    m.add("url", "u", U1, "x")
    m.add("url", "u", U1, "x")
    await tick()
    assert m.playing
    await mw.mgr.stop("x", leave=True)
    assert not m.queue and m.now is None and not m.playing and mw.mvc.src is None and mw.mgr.session is None
    # idle leave: music made the join, queue drained -> leaves after IDLE_S
    sleeps = []

    async def sleep(s):
        sleeps.append(s)
    mw.mgr.sleep = sleep
    await mw.mgr.join(mw.mem[U1])
    m.joined = True
    m.add("url", "u", U1, "x")
    await tick()
    mw.mvc.finish()
    await tick(40)
    assert vm.IDLE_S in sleeps and mw.mgr.session is None


async def test_idle_not_armed_when_user_joined_or_recording(mw):
    m = mw.mgr.music
    m.prepare = fake_prepare
    await mw.mgr.join(mw.mem[U1])                         # joined by /voice join: joined False
    m.add("url", "u", U1, "x")
    await tick()
    mw.mvc.finish()
    await tick()
    assert m._idle is None and mw.mgr.session is not None


# ---- TTS yields to music (G062-09): checked before synthesis and again before play
class Tts:
    def __init__(self, hook=None): self.calls, self.hook = 0, hook

    async def synthesize_speech(self, model, text, voice, timeout_s):
        self.calls += 1
        if self.hook:
            self.hook()
        return bytes(4800), "audio/L16;codec=pcm;rate=24000"


async def test_tts_skips_while_music_plays(mw):
    mw.ctx.providers = {"google": (tts := Tts())}
    sp = Speaker(mw.ctx, mw.mgr)
    await mw.mgr.join(mw.mem[U1])
    mw.mgr.music.playing = True
    await sp._speak("praw", "hello")
    assert tts.calls == 0 and mw.log.events("tts.skipped") == [{"reason": "music"}]
    mw.mgr.music.playing = False
    mw.ctx.providers = {"google": (tts := Tts(hook=lambda: setattr(mw.mgr.music, "playing", True)))}
    await sp._speak("praw", "hello")
    assert tts.calls == 1 and mw.mvc.played == [] and len(mw.log.events("tts.skipped")) == 2


# ---- slash commands
def inter(user):
    sent = []

    async def send_message(text, ephemeral=False, **kw):
        sent.append((text, ephemeral))
    return NS(user=user, guild_id=G, response=NS(send_message=send_message), sent=sent)


async def test_music_commands(mw):
    cmds = ext.Commands(mw.app, mw.mgr)
    i = inter(mw.mem[U1])
    await cmds.music_skip(i)
    assert i.sent[0][0].startswith("no_session")
    await mw.mgr.join(mw.mem[U1])
    mw.mgr.music.prepare = fake_prepare
    mw.mgr.music.add("url", "u", U1, "*hi*")
    await tick()
    out = inter(NS(id=5, voice=NS(channel=None)))
    await cmds.music_stop(out)
    assert out.sent[0][0].startswith("not_allowed") and mw.mgr.music.playing
    i = inter(mw.mem[U1])
    await cmds.music_queue(i)
    assert i.sent[0] == ("🎵 Now playing #1: T1\nVolume 100%", False)  # public: everyone sees the queue
    await cmds.music_skip(i := inter(mw.mem[U1]))
    assert i.sent[0][0].startswith("ok_music_skip") and i.sent[0][1] is True
    await tick()
    mw.mgr.music.add("url", "u", U1, "x")
    await cmds.music_stop(i := inter(mw.mem[U1]))
    assert i.sent[0][0].startswith("ok_music_stop") and not mw.mgr.music.queue
    mw.ctx.settings = NS(tool_enabled=lambda k: _off())
    await cmds.music_skip(i := inter(mw.mem[U1]))
    assert i.sent[0][0].startswith("music_off")


async def _off(): return False


def test_slash_group_registered(mw):
    cmds = []
    mw.app.intake.add_application_command = cmds.append
    mw.app.router = NS(register=lambda *a: None)
    ext.register(mw.app, mw.mgr)
    g = {c.name: c for c in cmds}
    assert {x.name for x in g["music"].subcommands} == {"play", "skip", "stop", "queue", "volume"}


def test_dl_child_options_never_verbose_and_errors_fixed(monkeypatch, capsys, tmp_path):  # G062-11
    import io
    import json
    import sys
    import types
    sp = importlib.util.spec_from_file_location("music_dl_child", PROJECT_ROOT / "tools/discord/music/dl_child.py")
    dl = importlib.util.module_from_spec(sp)
    sp.loader.exec_module(dl)
    got = {}

    class YDL:
        def __init__(self, o): got.update(o)
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def extract_info(self, url, download): raise RuntimeError(f"Unable to connect to proxy {got['proxy']}")
    monkeypatch.setitem(sys.modules, "yt_dlp", types.SimpleNamespace(YoutubeDL=YDL))
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:4321")
    tok = "TOKENsecret123"
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"url": "https://x.test/v", "token": tok, "out_dir": str(tmp_path),
                                                                "max_s": 900, "max_bytes": 1, "deno": "/d"}) + "\n"))
    dl.main()
    out = capsys.readouterr()
    assert got["verbose"] is False and got["quiet"] and got["no_warnings"] and got["ignoreconfig"] and got["cachedir"] is False
    assert isinstance(got["logger"], dl._Mute) and got["proxy"] == f"http://tool:{tok}@127.0.0.1:4321"
    assert json.loads(out.out) == {"ok": False, "error": "music_source_failed:extractor", "why": "exc:RuntimeError"} and tok not in out.out + out.err


# ---- queue position and volume
def test_scale_pcm_gain_and_clip():
    from array import array
    pcm = array("h", [1000, -1000, 30000, -30000]).tobytes()
    assert vm.scale_pcm(pcm, 1.0) is pcm
    assert list(array("h", vm.scale_pcm(pcm, 0.5))) == [500, -500, 15000, -15000]
    assert list(array("h", vm.scale_pcm(pcm, 1.5))) == [1500, -1500, 32767, -32768]
    assert set(array("h", vm.scale_pcm(pcm, 0.0))) == {0}


def test_ogg_source_volume_is_live_and_passthrough_at_100():
    made = []

    class Dec:
        def decode(self, pkt, fec):
            return b"\x10\x00" * 4  # 2 stereo frames of sample 16

    class Enc:
        def encode(self, pcm, frame_size):
            made.append((pcm, frame_size))
            return b"E"
    g = [1.0]
    src = OggOpusSource(ogg(4), gain=lambda: g[0], codec=lambda: (Dec(), Enc()))
    first = src.read()
    assert first != b"E" and not made                      # untouched at 100%
    g[0] = 0.5
    assert src.read() == b"E" and made[-1] == (b"\x08\x00" * 4, 2)
    g[0] = 1.0
    assert src.read() == b"E"                              # decoder stays on for the rest of the track


async def test_volume_tool_command_and_queue_position(mw, tmp_path):
    e, t = envo(mw, tmp_path)
    m = mw.mgr.music
    gate = asyncio.Event()

    async def slow(item):
        await gate.wait()
        return ogg(), "t"
    m.prepare = slow
    with pytest.raises(ToolErr, match="nothing_playing"):
        await tool.run({"action": "volume", "level": 50}, e)
    assert (await tool.run({"action": "play", "url": "https://x.example/s"}, e)).content.startswith("queued #1, still downloading")
    await tick()
    assert (await tool.run({"action": "play", "url": "https://x.example/s"}, e)).content.startswith("queued #2 (1 ahead)")
    assert (await tool.run({"action": "volume", "level": 40}, e)).content == "volume 40%" and m.volume == 40
    assert (await tool.run({"action": "volume"}, e)).content == "volume 40%"
    assert m.set_volume(999) == vm.VOL_MAX and m.set_volume(-5) == 0
    cmds = ext.Commands(mw.app, mw.mgr)
    await cmds.music_volume(i := inter(mw.mem[U1]), 80)
    assert i.sent[0] == ("volume 80%", True) and m.volume == 80
    await cmds.music_volume(i := inter(NS(id=5, voice=NS(channel=None))), 10)
    assert i.sent[0][0].startswith("not_allowed") and m.volume == 80
    assert m.listing().endswith("Volume 80%")
    m.clear()


# ---- TASK-069: search by name and /music play
async def test_query_source_rules_and_queue(mw, tmp_path):
    e, t = envo(mw, tmp_path)
    mw.mgr.music.prepare = fake_prepare
    for bad in ("", "-x", "a\nb", "a‮b", "x" * 201, "sk-ant-api03-" + "A" * 40):
        with pytest.raises(ToolErr, match="invalid_query"):
            await tool.run({"action": "play", "query": bad}, e)
    with pytest.raises(ToolErr, match="invalid_source"):
        await tool.run({"action": "play", "query": "a", "url": "https://x.example/s"}, e)
    r = await tool.run({"action": "play", "query": "lofi beats"}, e)
    assert r.content == "now playing #1: T1" and mw.mgr.music.now.kind == "search" and mw.mgr.music.joined
    assert len(tool.SPEC["description"]) <= 300 and "query" in tool.SPEC["parameters"]["properties"]


def inter2(user, guild_id=G):
    sent = []

    async def defer(ephemeral=False): sent.append(("defer", ephemeral))

    async def send(text, ephemeral=False): sent.append((text, ephemeral))
    return NS(user=user, guild_id=guild_id, response=NS(defer=defer, send_message=send), followup=NS(send=send), sent=sent)


async def test_slash_play_query_url_and_errors(mw, tmp_path):
    svc, _ = mk(tmp_path)
    mw.ctx.tools_builtin = NS(tools=svc.tools, url_ok=svc.url_ok)
    mw.mgr.music.prepare = fake_prepare
    cmds = ext.Commands(mw.app, mw.mgr)
    await cmds.music_play(i := inter2(mw.mem[U1]), "daft punk")
    assert i.sent[-1] == ("now playing #1: T1", True) and mw.mgr.music.joined and mw.mgr.music.now.kind == "search"
    await cmds.music_play(i := inter2(mw.mem[U1]), "HTTPS://evil.example/watch?v=1")  # human-authored: accepted for this call only
    assert i.sent[-1][0].startswith("queued #2") and mw.mgr.music.queue[0].kind == "url"
    await cmds.music_play(i := inter2(mw.mem[U1]), "https://127.0.0.1/x")
    assert i.sent[-1][0].startswith("ip_literal_refused") or i.sent[-1][0].startswith("bad_url")
    await cmds.music_play(i := inter2(mw.mem[U1]), "-oops")
    assert i.sent[-1][0].startswith("invalid_query: ")
    mw.mem[U1].voice.channel = None
    await cmds.music_play(i := inter2(mw.mem[U1]), "x")
    assert i.sent[-1][0].startswith("not_in_voice")
    mw.mem[U1].voice.channel = mw.vch
    mw.mgr.session.recording = True
    await cmds.music_play(i := inter2(mw.mem[U1]), "x")
    assert i.sent[-1][0].startswith("recording_active: music cannot")
    mw.ctx.settings = NS(tool_enabled=lambda k: asyncio.sleep(0, False))
    await cmds.music_play(i := inter2(mw.mem[U1]), "x")
    assert i.sent[-1][0].startswith("music_off")


def _dl(monkeypatch, tmp_path, cfg, info):
    import io
    import json
    import sys
    import types
    sp = importlib.util.spec_from_file_location("music_dl_child2", PROJECT_ROOT / "tools/discord/music/dl_child.py")
    dl = importlib.util.module_from_spec(sp)
    sp.loader.exec_module(dl)
    seen = {}

    class YDL:
        def __init__(self, o): seen["opts"] = o
        def __enter__(self): return self
        def __exit__(self, *a): return False

        def extract_info(self, target, download):
            seen["target"] = target
            seen.setdefault("targets", []).append(target)
            if info.get("only") and not target.endswith(info["only"]):  # YouTube filters some plain names to zero hits
                return {"_type": "playlist", "entries": []}
            if info.get("flat_first"):  # flat pass: only an id, judged by ie_key
                assert seen["opts"]["match_filter"]({"id": "abc", "ie_key": "Youtube"}, incomplete=True) is None
                assert seen["opts"]["match_filter"]({"id": "abc", "ie_key": "Generic"}, incomplete=True) == "rejected"
                return {"_type": "playlist", "entries": []}
            for f in tmp_path.glob("src.*"):  # each call starts with an empty out dir, as in production
                f.unlink()
            for h in info["hits"]:  # like yt-dlp: rejected hits are skipped; max_downloads=1 stops after the first download
                if seen["opts"]["match_filter"](h) is None:
                    (tmp_path / "src.webm").write_bytes(b"x")
                    return {"_type": "playlist", "entries": [h]}
            return {"_type": "playlist", "entries": []}
    monkeypatch.setitem(sys.modules, "yt_dlp", types.SimpleNamespace(YoutubeDL=YDL))
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:4321")
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"token": "t", "out_dir": str(tmp_path), "max_s": 900, "max_bytes": 9, "deno": "/d", **cfg}) + "\n"))
    return dl, seen


def test_dl_child_search_tries_ten_youtube_hits(monkeypatch, capsys, tmp_path):
    import json
    ok = {"webpage_url": "https://www.youtube.com/watch?v=abc", "title": "T", "duration": 10, "extractor_key": "Youtube", "ext": "webm"}
    dl, seen = _dl(monkeypatch, tmp_path, {"query": "lofi beats"}, {"hits": [ok]})
    dl.main()
    assert seen["target"] == "ytsearch10:lofi beats" and seen["opts"]["ignoreerrors"] == "only_download" and seen["opts"]["noplaylist"] and seen["opts"]["verbose"] is False
    assert seen["opts"]["max_downloads"] == 1
    assert json.loads(capsys.readouterr().out)["ok"] is True
    live = {**ok, "title": "LIVE", "is_live": True}  # owner report: the first hit was a live stream
    dl, seen = _dl(monkeypatch, tmp_path, {"query": "song"}, {"hits": [live, {**ok, "title": "Song"}]})
    dl.main()
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is True and out["title"] == "Song"
    dl, seen = _dl(monkeypatch, tmp_path, {"query": "song"}, {"hits": [live, {**live, "title": "L2"}]})
    dl.main()
    assert json.loads(capsys.readouterr().out) == {"ok": False, "error": "music_source_failed:live", "why": "rej:live2"}
    for h, tok in (({**ok, "webpage_url": "https://evil.example/v"}, "extractor"), ({**ok, "webpage_url": "http://youtu.be/x"}, "extractor"),
                   ({**ok, "duration": 9999}, "too_long")):
        dl, seen = _dl(monkeypatch, tmp_path, {"query": "q"}, {"hits": [h]})
        dl.main()
        assert json.loads(capsys.readouterr().out)["error"] == "music_source_failed:" + tok
    dl, seen = _dl(monkeypatch, tmp_path, {"query": "Big Ass"}, {"hits": [ok], "only": " song"})  # owner report: zero hits, then retried
    dl.main()
    assert seen["targets"] == ["ytsearch10:Big Ass", "ytsearch10:Big Ass song"] and json.loads(capsys.readouterr().out)["ok"] is True
    dl, seen = _dl(monkeypatch, tmp_path, {"query": "song"}, {"hits": [live]})  # rejections never trigger the retry
    dl.main()
    assert len(seen["targets"]) == 1 and json.loads(capsys.readouterr().out)["error"] == "music_source_failed:live"
    dl, seen = _dl(monkeypatch, tmp_path, {"query": "q"}, {"hits": [ok], "flat_first": True})
    dl.main()
    capsys.readouterr()
    for q in ("-x", "a\nb", ""):  # never reaches yt-dlp
        dl, seen = _dl(monkeypatch, tmp_path, {"query": q}, {"hits": [ok]})
        dl.main()
        assert "target" not in seen and json.loads(capsys.readouterr().out)["ok"] is False


async def test_slash_play_serialised_and_errors_after_defer_use_followup(mw, tmp_path):  # G2T069-01
    svc, _ = mk(tmp_path)
    live, peak = 0, 0

    class Slow:
        async def run(self, args, env):
            nonlocal live, peak
            live += 1
            peak = max(peak, live)
            await asyncio.sleep(0.01)
            live -= 1
            if args.get("query") == "boom":
                raise RuntimeError("x")
            return NS(content="ok")
    mw.ctx.tools_builtin = NS(tools={"discord_music": (None, Slow())}, url_ok=svc.url_ok)
    cmds = ext.Commands(mw.app, mw.mgr)
    a, b = inter2(mw.mem[U1]), inter2(mw.mem[U1])
    await asyncio.gather(cmds.music_play(a, "x"), cmds.music_play(b, "y"))
    assert peak == 1 and a.sent[-1] == ("ok", True)
    c = inter2(mw.mem[U1])
    await cmds.music_play(c, "boom")
    assert c.sent[-1][1] is True and c.sent[-1][0].startswith("internal_error") and len(c.sent) == 2


async def test_play_reports_real_failure_not_queued(mw, tmp_path):  # owner report: Praw said "queued" after "Could not play #1"
    e, _ = envo(mw, tmp_path)

    async def boom(item):
        raise ToolErr("music_source_failed:extractor")
    mw.mgr.music.prepare = boom
    with pytest.raises(ToolErr, match="music_source_failed:extractor"):
        await tool.run({"action": "play", "query": "Big Ass"}, e)


async def test_join_and_leave_actions(mw, tmp_path):  # owner 2026-12-01: "พราวเข้าห้องเสียงมาลองคุยกัน" had no tool
    e, _ = envo(mw, tmp_path)
    r = await tool.run({"action": "join"}, e)
    assert r.ok and mw.mgr.session is not None and mw.mgr.music.joined is False  # no music idle-leave
    assert mw.mgr.session.origin == "tool"  # TASK-072: a follow move never replaces it
    assert "listening is off" in r.content  # the mw fixture turns live capture off
    assert (await tool.run({"action": "leave"}, e)).content == "left the voice channel" and mw.mgr.session is None
    with pytest.raises(ToolErr, match="not_in_voice"):
        await tool.run({"action": "leave"}, e)


async def test_join_a_named_room_without_being_in_voice(mw, tmp_path):  # owner 2026-12-01: "Praw, go to War Room"
    e, _ = envo(mw, tmp_path)
    mw.vch.name = "War Room"
    mw.guild.voice_channels = [mw.vch]
    mw.mem[U1].voice.channel = None                                    # the requester is only in text chat
    with pytest.raises(ToolErr, match="channel_not_found"):
        await tool.run({"action": "join", "channel": "Lobby"}, e)
    r = await tool.run({"action": "join", "channel": "war room"}, e)
    assert r.ok and mw.mgr.session is not None and mw.mgr.session.voice_channel is mw.vch and mw.mgr.session.origin == "tool"
    assert (await tool.run({"action": "join", "channel": "War"}, e)).ok   # already there: no error
    e.tctx = __import__("types").SimpleNamespace(**{**vars(e.tctx), "trigger": "task_assigned"})
    await mw.mgr.stop("command", leave=True)
    with pytest.raises(ToolErr, match="needs_human"):
        await tool.run({"action": "join", "channel": "War Room"}, e)
