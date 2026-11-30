"""TASK-065 audio normalise (spec 3.3, G065-06): sniff table, argv golden, fake children, bad wav headers. Real child: acceptance_tools/test_e2e_audio.py."""
import io
import wave
from types import SimpleNamespace as NS

import pytest

from core.tools_builtin import audioconv, pins, run as trun, service
from core.tools_builtin.service import ToolErr


def wav(n_bytes=64000, ch=1, sw=2, rate=16000):
    b = io.BytesIO()
    with wave.open(b, "wb") as w:
        w.setnchannels(ch)
        w.setsampwidth(sw)
        w.setframerate(rate)
        w.writeframes(b"\0" * n_bytes)
    return b.getvalue()


@pytest.mark.parametrize("b,mime", [
    (b"OggS\0", "audio/ogg"), (b"RIFF\0\0\0\0WAVEfmt ", "audio/wav"), (b"RIFF\0\0\0\0AVI ", None), (b"fLaC\0", "audio/flac"),
    (b"\x1aE\xdf\xa3\0", "audio/webm"),
    *[(b"\0\0\0\x18ftyp" + br, "audio/mp4") for br in (b"M4A ", b"M4B ", b"mp42", b"mp41", b"isom", b"iso2", b"3gp4", b"3gp5", b"dash")],
    (b"\0\0\0\x18ftypheic", None), (b"\0\0\0\x18ftypqt  ", None),
    (b"ID3\x04\0", "audio/mpeg"),
    (b"\xff\xf1\x50\x80", "audio/aac"),   # ADTS: layer bits 00, tested before MPEG audio
    (b"\xff\xf9\x50\x80", "audio/aac"),
    (b"\xff\xfb\x90\x00", "audio/mpeg"), (b"\xff\xf3\x90\x00", "audio/mpeg"), (b"\xff\xe2\x00", "audio/mpeg"),
    (b"\xff\xe0\x00", None),               # layer bits 00 with sync only is not MPEG audio
    (b"\xff", None), (b"", None), (b"\0\0\0\0", None), (b"<html>", None)])
def test_sniff_table(b, mime):
    assert audioconv.sniff(b) == mime


def test_argv_golden():
    assert audioconv.argv("/x/ff", "audio/ogg", "/r/in", "/r/out.wav") == [
        "/x/ff", "-nostdin", "-hide_banner", "-loglevel", "error", "-protocol_whitelist", "file",
        "-f", "ogg", "-format_whitelist", "ogg", "-codec_whitelist", "opus,vorbis,flac",
        "-i", "/r/in", "-map", "0:a:0", "-vn", "-sn", "-dn", "-t", "900", "-map_metadata", "-1",
        "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", "-bitexact", "-f", "wav", "/r/out.wav"]
    for m in audioconv.DEMUX:  # every sniffable mime has a demuxer and a codec list
        assert audioconv.DEC[m] and audioconv.argv("e", m, "i", "o")[8] == audioconv.DEMUX[m]


def test_limits():
    assert (audioconv.MAX_SECONDS, audioconv.CHUNK_S, audioconv.BPS) == (900, 300, 32000)
    assert audioconv.CHUNK_S * audioconv.BPS == 9_600_000 and audioconv.MAX_SECONDS * audioconv.BPS + 4096 < 30 << 20


@pytest.fixture
def fake(tmp_path, monkeypatch):
    (tmp_path / "data").mkdir()
    trun.root(tmp_path / "data")
    monkeypatch.setattr(service, "get_backend", lambda: object())
    monkeypatch.setattr(pins, "require", lambda n: "/x/ffmpeg")
    calls = []

    def script(out=None, rc=0, timed_out=False, memory=False):
        async def child(be, rd, label, cmd, args, env, **kw):
            calls.append((label, cmd, args, kw))
            if out is not None:
                with open(args[-1], "wb") as f:
                    f.write(out)
            return NS(rc=rc, timed_out=timed_out, memory=memory)
        monkeypatch.setattr(trun, "child", child)
        return calls
    return script


async def test_ok_returns_pcm_and_child_shape(fake):
    calls = fake(wav(64000))
    pcm = await audioconv.convert(b"OggS", "audio/ogg")
    assert pcm == b"\0" * 64000
    label, cmd, args, kw = calls[0]
    assert label == "tool.audio.ff" and cmd == "/x/ffmpeg" and args[-1].endswith("/out.wav")
    assert (kw["timeout"], kw["cpu_s"], kw["rss_mb"], kw["fsize_mb"], kw["nofile"], kw["rules"]) == (40, 35, 768, 30, 64, "")


async def test_no_backend_and_missing_pin(monkeypatch, tmp_path):
    monkeypatch.setattr(service, "get_backend", lambda: None)
    with pytest.raises(ToolErr) as e:
        await audioconv.convert(b"OggS", "audio/ogg")
    assert e.value.token == "sandbox_unavailable"
    (tmp_path / "data").mkdir()
    trun.root(tmp_path / "data")
    monkeypatch.setattr(service, "get_backend", lambda: object())
    monkeypatch.setattr(pins, "require", lambda n: (_ for _ in ()).throw(ToolErr("not_installed:ffmpeg")))
    with pytest.raises(ToolErr) as e:
        await audioconv.convert(b"OggS", "audio/ogg")
    assert e.value.token == "not_installed:ffmpeg"


@pytest.mark.parametrize("kw,out", [
    (dict(rc=1), wav()), (dict(timed_out=True), wav()), (dict(memory=True), wav()), (dict(), None),     # failure, timeout, memory, no file
    (dict(), b"RIFF" + b"\0" * 8), (dict(), b"not a wav"), (dict(), b""),                                # bad headers
    (dict(), wav(ch=2)), (dict(), wav(sw=1)), (dict(), wav(rate=8000))])                                 # wrong fixed parameters
async def test_child_failures(fake, kw, out):
    fake(out, **kw)
    with pytest.raises(ToolErr) as e:
        await audioconv.convert(b"OggS", "audio/ogg")
    assert e.value.token == "audio_convert_failed"


async def test_short_audio_is_empty(fake):
    fake(wav(15998))
    with pytest.raises(ToolErr) as e:
        await audioconv.convert(b"OggS", "audio/ogg")
    assert e.value.token == "audio_empty"
    fake(wav(16000))
    assert len(await audioconv.convert(b"OggS", "audio/ogg")) == 16000


async def test_log_has_no_names(fake):
    fake(wav())
    logs = []
    await audioconv.convert(b"OggS", "audio/ogg", NS(write_log=lambda *a, **k: logs.append((a, k))))
    (a, k), = logs
    assert a[:2] == ("tools", "tools.audio_conv") and k["src_mime"] == "audio/ogg" and k["error"] == "" and k["in_bytes"] == 4


def test_decoder_path_only_from_the_pin():  # G065-06: no other way to name a binary in this module
    import inspect
    src = inspect.getsource(audioconv)
    assert src.count("pins.require(") == 1 and "/opt/" not in src and "shutil.which" not in src and "subprocess" not in src
