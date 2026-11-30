"""TASK-065 P-AU1: the real pinned decoder under the generated sandbox profile (skips without the pin or off macOS).
Positive: every whitelisted container, a Discord voice message, an mp4 with video, the -t cap. Negative controls (G065-06): each must
end in audio_convert_failed. Fixtures are made with the pinned binary itself (tests only). P-AU2 (live Gemini) is opt in: -m live_net."""
import io
import os
import struct
import subprocess
import wave
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from core.config import PROJECT_ROOT
from core.tools_builtin import audioconv, pins, run as trun
from core.tools_builtin.service import ToolErr

pytestmark = pytest.mark.skipif(pins.verify("ffmpeg") is None, reason="ffmpeg not installed")
TONE = "sine=frequency=440:duration=2:sample_rate=48000"


def _gen(out, *args, src=("-f", "lavfi", "-i", TONE)):
    subprocess.run([pins.verify("ffmpeg"), "-nostdin", "-loglevel", "error", "-y", *src, *args, str(out)], check=True, timeout=60)
    return Path(out).read_bytes()


@pytest.fixture(scope="module")
def fx(tmp_path_factory):
    d = tmp_path_factory.mktemp("audio")
    f = {
        "ogg_opus": _gen(d / "a.ogg", "-ac", "1", "-c:a", "libopus", "-b:a", "32k", "-f", "ogg"),  # Discord voice message shape
        "ogg_vorbis": _gen(d / "v.ogg", "-c:a", "libvorbis", "-f", "ogg"),
        "mp3": _gen(d / "a.mp3", "-c:a", "libmp3lame"),
        "mp3_id3": _gen(d / "i.mp3", "-c:a", "libmp3lame", "-id3v2_version", "3", "-metadata", "title=T"),
        "m4a": _gen(d / "a.m4a", "-c:a", "aac", "-f", "ipod"),
        "wav24": _gen(d / "a.wav", "-c:a", "pcm_s24le", "-f", "wav"),
        "flac": _gen(d / "a.flac", "-c:a", "flac", "-f", "flac"),
        "webm": _gen(d / "a.webm", "-c:a", "libopus", "-f", "webm"),
        "aac": _gen(d / "a.aac", "-c:a", "aac", "-f", "adts"),
        "mp4_video": _gen(d / "v.mp4", "-c:v", "mpeg4", "-c:a", "aac", "-f", "mp4", "-shortest",
                          src=("-f", "lavfi", "-i", "color=c=red:s=64x64:d=2:r=10", "-f", "lavfi", "-i", TONE)),
        "adpcm_wav": _gen(d / "m.wav", "-c:a", "adpcm_ms", "-f", "wav"),
        "mp4_ac3": _gen(d / "c.mp4", "-c:a", "ac3", "-f", "mp4"),
        "long": _gen(d / "l.wav", "-c:a", "pcm_u8", "-ar", "8000", "-ac", "1", "-f", "wav",
                     src=("-f", "lavfi", "-i", "sine=frequency=300:duration=1000:sample_rate=8000")),
    }
    f["dir"] = d
    return f


@pytest.fixture
def be(tmp_path, sbx):
    trun.root(tmp_path / "data")
    return sbx


def _secs(pcm):
    return len(pcm) / audioconv.BPS


@pytest.mark.parametrize("name", ["ogg_opus", "ogg_vorbis", "mp3", "mp3_id3", "m4a", "wav24", "flac", "webm", "aac", "mp4_video"])
async def test_whitelisted_inputs_convert(fx, be, name):
    mime = audioconv.sniff(fx[name])
    assert mime, name
    pcm = await audioconv.convert(fx[name], mime)
    assert 1.5 < _secs(pcm) < 2.6  # 2 s tone (codec delay/padding tolerated)
    assert max(pcm[i] for i in range(1, len(pcm), 2 * 97)) > 0  # not silence: signed 16-bit LE tone


async def test_cap_t900_limits_output(fx, be):
    assert len(fx["long"]) < audioconv.MAX_IN
    pcm = await audioconv.convert(fx["long"], "audio/wav")
    assert len(pcm) == audioconv.MAX_SECONDS * audioconv.BPS


def _ogg_page(payload: bytes, bos=True):
    hdr = b"OggS\0" + (b"\x02" if bos else b"\0") + b"\0" * 8 + struct.pack("<I", 1) + struct.pack("<I", 0) + b"\0\0\0\0" + b"\x01" + bytes([len(payload)])
    return hdr + payload


def _speex_ogg():  # a Speex identification header (80 bytes) in a BOS page: the demuxer names the codec, the whitelist refuses it
    ident = b"Speex   " + b"1.2.1".ljust(20, b"\0") + struct.pack("<10i", 1, 80, 16000, 1, 4, 1, 1, 0, 1, 0)[:52]
    return _ogg_page(ident.ljust(80, b"\0"))


async def _refused(be, body, mime):
    with pytest.raises(ToolErr) as e:
        await audioconv.convert(body, mime)
    assert e.value.token == "audio_convert_failed"


async def test_neg_nonwhitelisted_wav_codec(fx, be):
    assert audioconv.sniff(fx["adpcm_wav"]) == "audio/wav"
    await _refused(be, fx["adpcm_wav"], "audio/wav")


async def test_neg_ogg_speex(fx, be):
    await _refused(be, _speex_ogg(), "audio/ogg")


async def test_neg_mp4_with_only_nonwhitelisted_audio(fx, be):
    assert audioconv.sniff(fx["mp4_ac3"]) == "audio/mp4"
    await _refused(be, fx["mp4_ac3"], "audio/mp4")


@pytest.mark.parametrize("magic,mime,body", [(b"OggS", "audio/ogg", "wav24"), (b"RIFF\0\0\0\0WAVE", "audio/wav", "ogg_opus"),
                                             (b"fLaC", "audio/flac", "mp3"), (b"ID3\x03\0\0\0\0\0\0", "audio/mpeg", "ogg_opus")])
async def test_neg_magic_of_a_body_of_b(fx, be, magic, mime, body):
    blob = magic + fx[body]
    assert audioconv.sniff(blob) == mime
    await _refused(be, blob, mime)


def _box(t, payload):
    return struct.pack(">I", 8 + len(payload)) + t + payload


def _alis(path: str) -> bytes:  # an Apple alias data reference with an absolute (carbon-path type 2) target, as the demuxer parses it
    p = path.encode() + b"\0"
    p += b"\0" * (len(p) % 2)  # records are word aligned
    body = b"\0" * 4 + b"\0" * 10 + b"\0" + b"\0" * 27 + b"\0" * 12 + b"\0" + b"\0" * 63 + b"\0" * 16 + b"\0" * 4 + b"\0" * 16
    return _box(b"alis", body + struct.pack(">HH", 2, len(p)) + p + struct.pack(">Hh", 0xFFFF, 0))


def _with_external_dref(m4a: bytes, path: str) -> bytes:
    """Replaces the self-contained `url ` data reference of a faststart-less m4a (moov after mdat, so chunk offsets stay valid) by an
    external alias to `path`."""
    def rebuild(b, lo, hi):
        out, i = b"", lo
        while i + 8 <= hi:
            n, t = struct.unpack(">I4s", b[i:i + 8])
            if t == b"url " and b[i + 8:i + 12] == b"\0\0\0\1":
                out += _alis(path)
            elif t in (b"moov", b"trak", b"mdia", b"minf", b"dinf"):
                out += _box(t, rebuild(b, i + 8, i + n))
            elif t == b"dref":
                out += _box(t, b[i + 8:i + 16] + rebuild(b, i + 16, i + n))
            else:
                out += b[i:i + n]
            i += n
        return out
    return rebuild(m4a, 0, len(m4a))


def _plain(args, blob_path):
    r = subprocess.run([pins.verify("ffmpeg"), "-nostdin", "-loglevel", "error", "-protocol_whitelist", "file", *args, "-i", str(blob_path),
                        "-f", "wav", "-"], capture_output=True, timeout=30)
    return r.returncode, len(r.stdout)


async def test_neg_mov_dref_external_reference_is_not_read(fx, be, tmp_path):
    other = fx["dir"] / "other.m4a"  # the carrier's own samples: its chunk offsets are valid in this file
    other.write_bytes(fx["m4a"])
    blob = _with_external_dref(fx["m4a"], str(other))
    assert str(other).encode() in blob and audioconv.sniff(blob) == "audio/mp4"
    crafted = fx["dir"] / "dref.m4a"
    crafted.write_bytes(blob)
    # controls: the reference parses and is followed only when both demuxer safety defaults are turned off ...
    rc, n = _plain(["-f", "mov", "-enable_drefs", "1", "-use_absolute_path", "1"], crafted)
    assert rc == 0 and n > 100_000, (rc, n)  # the carrier alone decodes to an empty wav (78 bytes): this audio came from the external file
    # ... and the shipped argv (defaults on) refuses the track, so nothing is left to decode
    with pytest.raises(ToolErr) as e:
        await audioconv.convert(blob, "audio/mp4")
    assert e.value.token in ("audio_convert_failed", "audio_empty")
    # the sandbox profile alone also blocks the read when the demuxer is told to follow it
    ff = pins.require("ffmpeg")
    with trun.rundir() as rd:
        Path(rd.dl, "in").write_bytes(blob)
        out = os.path.join(rd.dl, "out.wav")
        a = audioconv.argv(ff, "audio/mp4", os.path.join(rd.dl, "in"), out)[1:]
        a[a.index("-i"):a.index("-i")] = ["-enable_drefs", "1", "-use_absolute_path", "1"]
        st = await trun.child(be, rd, "tool.audio.ff", ff, a, audioconv._env(rd), read=(ff, rd.dl), timeout=40, cpu_s=35, rss_mb=768,
                              cwd=rd.tmp, fsize_mb=30, nofile=64, rules="")
        data = trun.read_dl(rd, "out.wav", 1 << 24)
        assert st.rc != 0 or data is None or len(data) < 100_000, (st.rc, len(data or b""))


# ---- P-AU2 live: opt in with -m live_net; the key must already be in the process env (.env.local is never read here)
@pytest.mark.live_net
async def test_live_gemini_transcribes_a_converted_chunk(fx, be):
    key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
    model = os.environ.get("STT_MODEL", "")
    if not key or not model:
        pytest.skip("no GEMINI_API_KEY/STT_MODEL in the environment")
    from core.provider.google.adapter import GoogleAdapter
    from core.voice import stt
    pcm = await audioconv.convert(fx["ogg_opus"], "audio/ogg")
    ad = GoogleAdapter(api_key=key)
    text, usage = await ad.transcribe_audio(model=model.split("/", 1)[-1], audio=stt.to_wav(pcm), mime="audio/wav", prompt=stt.PROMPT, timeout_s=60)
    assert isinstance(text, str) and usage.input_tokens > 0
