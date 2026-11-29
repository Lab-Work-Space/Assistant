"""discord_music prepare path under the REAL sandbox: file -> ffmpeg child (no network); url -> yt-dlp child through the public proxy
(live_net, run with -m live_net) -> ffmpeg child -> valid Ogg Opus -> OggOpusSource yields packets."""
import importlib.util
import io
import math
import struct
import wave
from types import SimpleNamespace as NS

import pytest

from core.config import PROJECT_ROOT
from core.tools_builtin import pins
from core.voice.music import OggOpusSource
from tests.tools_builtin.test_tb_framework import mk

spec = importlib.util.spec_from_file_location("music_tool_e2e", PROJECT_ROOT / "tools/discord/music/tool.py")
music = importlib.util.module_from_spec(spec)
spec.loader.exec_module(music)


def need(*names):
    for n in names:
        if pins.verify(n) is None:
            pytest.skip(f"{n} not installed")


def check(data):
    assert data[:4] == b"OggS" and b"OpusHead" in data[:64]
    src = OggOpusSource(data)
    assert src.is_opus() and src.duration > 0 and src.read() and not src.read().startswith(b"OpusHead")


async def test_file_through_real_ffmpeg_child(tmp_path, sbx, monkeypatch):
    need("ffmpeg")
    md = tmp_path / "music"
    md.mkdir()
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(16000)
        w.writeframes(b"".join(struct.pack("<h", int(8000 * math.sin(i / 10))) for i in range(16000)))
    (md / "tone.wav").write_bytes(buf.getvalue())
    monkeypatch.setattr(music, "MUSIC_DIR", str(md))
    svc, _ = mk(tmp_path)
    data, title = await music._prepare(svc, NS(kind="file", ref="tone.wav"))
    check(data)
    assert title == "tone.wav"
    (md / "junk.mp3").write_bytes(b"not audio at all" * 100)
    with pytest.raises(Exception) as e:
        await music._prepare(svc, NS(kind="file", ref="junk.mp3"))
    assert e.value.token == "music_transcode_failed"


@pytest.mark.live_net
async def test_url_through_proxy_ytdlp_then_ffmpeg(tmp_path, sbx, monkeypatch):
    need("ffmpeg", "deno")
    if pins.verify("ytdlp") is None:
        pytest.skip("yt-dlp not installed")
    svc, _ = mk(tmp_path)
    url = "https://upload.wikimedia.org/wikipedia/commons/c/c8/Example.ogg"
    data, title = await music._prepare(svc, NS(kind="url", ref=url))
    check(data)
    assert title
