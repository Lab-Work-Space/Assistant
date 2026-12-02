"""F2 end to end on the pinned ffmpeg (spec 7; probes P-VD1/P-VD2): the real argv, run unsandboxed through the same tool code. Skips without the pin."""
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from core.tools_builtin import pins, run as trun, service
from core.tools_builtin.service import ToolErr
from tests.video.media import make
from tests.video.test_video_tool import Ad, tool, fa, rig  # noqa: F401  (rig: fake providers/svc; only the child is replaced below)

pytestmark = pytest.mark.skipif(pins.verify("ffmpeg") is None, reason="ffmpeg not installed")


@pytest.fixture
def real(rig, monkeypatch, tmp_path_factory):
    src = tmp_path_factory.mktemp("media")
    files = {k: make(k, src / f"v.{'webm' if k == 'webm' else 'mp4'}") if k != "mp4_noaudio" else make(k, src / "na.mp4") for k in ("mp4", "webm", "mp4_noaudio")}
    pins_ff = pins.verify("ffmpeg")
    monkeypatch.setattr(pins, "require", lambda n: pins_ff)

    async def child(be, rd, label, cmd, args, env, **kw):  # the real argv without the sandbox
        p = subprocess.run([cmd, *args], cwd=kw.get("cwd"), capture_output=True, timeout=60)
        return NS(out=p.stdout, timed_out=False, memory=False, rc=p.returncode)
    monkeypatch.setattr(trun, "child", child)
    rig.files = files

    def use(path_or_bytes):
        rig.body = Path(path_or_bytes).read_bytes() if isinstance(path_or_bytes, str) else path_or_bytes
    rig.use = use
    return rig


@pytest.mark.parametrize("kind", ["mp4", "webm"])
async def test_color_cuts_become_three_frames_and_a_transcript(real, kind):
    real.use(real.files[kind])
    r = await tool.run({"attachment": "a1"}, real.env)
    assert "video: attachment 6s mode=full frames=3" in r.content and "hello there" in r.content
    assert len(real.ad.vcalls) == 1 and real.ad.vcalls[0]["prompt"].startswith("These are frames 1-3 of one video")
    assert "1=0.0, 2=2.0, 3=4.0" in real.ad.vcalls[0]["prompt"]
    assert real.ad.vcalls[0]["image"][:3] == b"\xff\xd8\xff" and len(real.ad.scalls) == 1


async def test_no_audio_corrupt_text_and_keyframes(real, monkeypatch):
    real.use(real.files["mp4_noaudio"])
    r = await tool.run({"attachment": "a1"}, real.env)
    assert "[no audio track]" in r.content and "mode=keyframes" in r.content  # silent clip: duration unknown, keyframes pass
    real.use(real.files["mp4"])
    monkeypatch.setattr(fa, "FULL_MAX_S", 3)
    r = await tool.run({"attachment": "a1"}, real.env)
    assert "mode=keyframes" in r.content
    real.use(b"\0\0\0\x18ftypmp42" + os.urandom(2000))
    monkeypatch.setattr(fa, "FULL_MAX_S", 120)
    with pytest.raises(ToolErr) as e:
        await tool.run({"attachment": "a1"}, real.env)
    assert e.value.token in ("video_decode_failed", "video_empty")
    real.use(b"plain text file, not a video")
    with pytest.raises(ToolErr) as e:
        await tool.run({"attachment": "a1"}, real.env)
    assert e.value.token == "video_type"
