"""analysis_video ffmpeg passes under the REAL Seatbelt sandbox (no network: the attachment fetch is stubbed): the narrowed read=(exe, src),
cwd=rd.dl for meta.txt/sheet%d.jpg, the fsize limits, with the real argv from ffmpeg_args.py and the F2 clips made by the pinned ffmpeg."""
import importlib.util
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from core.config import PROJECT_ROOT
from core.tools_builtin import pins
from tests.tools_builtin.test_tb_framework import mk
from tests.video.media import make
from tests.video.test_video_tool import Ad, Budget

spec = importlib.util.spec_from_file_location("video_tool_sbx", PROJECT_ROOT / "tools/analysis/video/tool.py")
tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tool)


@pytest.mark.parametrize("kind,ext,audio", [("mp4", "mp4", True), ("webm", "webm", True), ("mp4_noaudio", "mp4", False)])
async def test_f2_clip_through_the_sandboxed_ffmpeg_children(tmp_path, sbx, kind, ext, audio):
    if pins.verify("ffmpeg") is None:
        pytest.skip("ffmpeg not installed")
    clip = Path(make(kind, tmp_path / f"v.{ext}")).read_bytes()
    svc, _ = mk(tmp_path)

    async def fetch(tctx, rd, source, *, max_bytes, accept="*/*"):
        (Path(rd.dl) / "body").write_bytes(clip)
        return {}
    svc.fetch = fetch
    ad = Ad(vis=["red, blue, green"])
    app = NS(budget=Budget(), log=NS(write_log=lambda *a, **k: None),
             config=NS(default_cheap_model="google/gm", stt_model="google/gs", gemini_paid_tier_confirmed=True), providers={"google": ad})
    tctx = NS(agent=NS(id="p1"), run_id="r1", tainted=False, urls=set(), attachments=[NS(id="a1", size=len(clip), url="https://cdn.discordapp.com/x", filename="c")])
    r = await tool.run({"attachment": "a1"}, NS(svc=svc, tctx=tctx, app=app))
    assert r.ok and "red, blue, green" in r.content and tctx.tainted
    assert ad.vcalls[0]["image"][:3] == b"\xff\xd8\xff"
    if audio:
        assert "video: attachment 6s mode=full frames=3" in r.content and "1=0.0, 2=2.0, 3=4.0" in ad.vcalls[0]["prompt"] and len(ad.scalls) == 1
    else:
        assert "[no audio track]" in r.content and ad.scalls == []
