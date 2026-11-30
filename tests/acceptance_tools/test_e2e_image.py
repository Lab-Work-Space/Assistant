"""TASK-063 image gaps against the real sandbox and (live_net, opt in with -m live_net) the real Anthropic vision API: a GIF and a
large noisy BMP are converted by the sandboxed ffmpeg child and described. Needs the ffmpeg pin; the live part needs ANTHROPIC_API_KEY."""
import os
import struct
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from core.config import PROJECT_ROOT
from core.provider.anthropic.adapter import AnthropicAdapter
from core.tools_builtin import imgconv, pins, run as trun, vision
from tests.tools_builtin.test_imgconv import _bmp, _real


def _key():
    k = os.environ.get("ANTHROPIC_API_KEY", "")
    f = Path(PROJECT_ROOT) / ".env.local"
    if not k and f.exists():
        k = next((ln.split("=", 1)[1].strip().strip("\"'") for ln in f.read_text().splitlines() if ln.startswith("ANTHROPIC_API_KEY=")), "")
    return k


async def test_large_noisy_bmp_ends_under_max_out(tmp_path, sbx):
    _real(sbx)
    trun.root(tmp_path / "data")
    w = h = 2600  # 20 MB BMP of noise: PNG attempt is far over MAX_OUT, so the JPEG fallback must fit
    stride = w * 3
    raw = os.urandom(stride * h)
    b = (b"BM" + struct.pack("<IHHI", 54 + len(raw), 0, 0, 54) + struct.pack("<IiiHHIIiiII", 40, w, h, 1, 24, 0, len(raw), 2835, 2835, 0, 0) + raw)
    out, mime = await imgconv.normalise(b)
    assert mime == "image/jpeg" and len(out) <= imgconv.MAX_OUT and out[:3] == b"\xff\xd8\xff"


@pytest.mark.live_net
async def test_live_converted_bmp_is_accepted_by_anthropic(tmp_path, sbx):
    _real(sbx)
    if not _key():
        pytest.skip("no ANTHROPIC_API_KEY")
    trun.root(tmp_path / "data")
    out, mime = await imgconv.normalise(_bmp(300, 200))
    ad = AnthropicAdapter(api_key=_key())
    try:
        text, usage = await ad.describe_image(model="claude-haiku-5-5", image=out, mime=mime, prompt=vision.PROMPT, timeout_s=40)
    finally:
        await ad._c.close()  # no unclosed transport warning
    assert text.strip() and usage.input_tokens > 0
