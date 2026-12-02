"""core/tools_builtin/ytdl.download (moved from music, TASK-077) and the dl_child video switch (Gate 1 G1T077-03)."""
import importlib.util
import io
import json
import subprocess
import sys
import types
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from core.config import PROJECT_ROOT
from core.tools_builtin import pins, run as trun, ytdl
from core.tools_builtin.service import ToolErr

PY_TOOLS = PROJECT_ROOT / ".venv-tools" / "bin" / "python"


@pytest.fixture
def fake(tmp_path, monkeypatch):
    st = NS(calls=[], reply={"ok": True, "title": "T", "duration": 30, "extractor": "Youtube", "ext": "mp4"}, size=10, timed_out=False, memory=False)
    rd = NS(dl=str(tmp_path / "dl"), home=str(tmp_path / "h"), tmp=str(tmp_path / "t"))
    for p in (rd.dl, rd.home, rd.tmp):
        Path(p).mkdir()

    async def child(be, r, label, cmd, args, env, **kw):
        st.calls.append(NS(label=label, kw=kw, cfg=json.loads(kw["stdin"])))
        if st.reply.get("ok"):
            with open(Path(rd.dl) / "src.mp4", "wb") as f:
                f.truncate(st.size)
        return NS(out=json.dumps(st.reply).encode(), memory=st.memory, timed_out=st.timed_out, rc=0)
    monkeypatch.setattr(trun, "child", child)
    monkeypatch.setattr(pins, "require", lambda n, *a: "/x/" + n)
    monkeypatch.setattr("core.artifacts.toolhost.CA_BUNDLE", "/x/ca", raising=False)
    monkeypatch.setattr("core.sandbox.runtime_reads", lambda py: (), raising=False)
    st.rd = rd
    return st


async def test_video_limits_derive_from_max_bytes_and_music_keeps_210(fake):
    title, dur, path = await ytdl.download(None, fake.rd, "https://v.example/x", video=True, max_s=600, max_bytes=100 << 20, timeout=45)
    v = fake.calls[0]
    assert (title, dur) == ("T", 30.0) and path.endswith("src.mp4") and v.label == "tool.video.dl"
    assert v.kw["fsize_mb"] == 101 and v.kw["cpu_s"] <= v.kw["timeout"] == 45 and v.cfg["video"] is True and v.cfg["max_s"] == 600
    await ytdl.download(None, fake.rd, "https://v.example/x", max_s=3600, max_bytes=200 << 20, timeout=300, fsize_mb=210, cpu_s=240)
    m = fake.calls[1]
    assert m.label == "tool.music.dl" and (m.kw["fsize_mb"], m.kw["cpu_s"], m.kw["timeout"]) == (210, 240, 300) and "video" not in m.cfg


async def test_oversize_file_left_by_the_child_is_too_large(fake):
    fake.size = (100 << 20) + 1
    with pytest.raises(ToolErr) as e:
        await ytdl.download(None, fake.rd, "https://v.example/x", video=True, max_s=600, max_bytes=100 << 20, timeout=45)
    assert e.value.token == "video_source_failed:too_large"


@pytest.mark.parametrize("video,reply,tok", [
    (True, {"ok": False, "error": "music_source_failed:too_long"}, "video_source_failed:too_long"),
    (True, {"ok": False, "error": "music_source_failed:extractor"}, "video_source_failed:extractor"),
    (True, {"ok": False, "error": "weird <x>"}, "video_source_failed:extractor"),
    (True, {"ok": True, "title": 1}, "video_source_failed:extractor"),
    (False, {"ok": False, "error": "music_source_failed:geo"}, "music_source_failed:geo")])
async def test_child_errors_map_to_fixed_tokens(fake, video, reply, tok):
    fake.reply = reply
    with pytest.raises(ToolErr) as e:
        await ytdl.download(None, fake.rd, "https://v.example/x", video=video, max_s=600, max_bytes=1 << 20, timeout=45)
    assert e.value.token == tok


@pytest.mark.parametrize("video,tok", [(True, "video_source_failed:timeout"), (False, "music_source_failed:unavailable")])
async def test_timeout_and_memory(fake, video, tok):
    fake.timed_out = True
    with pytest.raises(ToolErr) as e:
        await ytdl.download(None, fake.rd, "u", video=video, max_s=1, max_bytes=1 << 20, timeout=5)
    assert e.value.token == tok
    fake.timed_out, fake.memory = False, True
    with pytest.raises(ToolErr) as e:
        await ytdl.download(None, fake.rd, "u", video=video, max_s=1, max_bytes=1 << 20, timeout=5)
    assert e.value.token.endswith("_source_failed:too_large")


def _dl_format(monkeypatch, tmp_path, cfg_extra):
    sp = importlib.util.spec_from_file_location("music_dl_child_v", PROJECT_ROOT / "tools/discord/music/dl_child.py")
    dl = importlib.util.module_from_spec(sp)
    sp.loader.exec_module(dl)
    got = {}

    class YDL:
        def __init__(self, o): got.update(o)
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def extract_info(self, url, download): raise RuntimeError("stop")
    monkeypatch.setitem(sys.modules, "yt_dlp", types.SimpleNamespace(YoutubeDL=YDL))
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:4321")
    cfg = {"url": "https://x.test/v", "token": "t", "out_dir": str(tmp_path), "max_s": 1, "max_bytes": 1, "deno": "/d", **cfg_extra}
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(cfg) + "\n"))
    dl.main()
    return got, dl


def test_dl_child_video_flag_is_a_strict_bool(monkeypatch, tmp_path):
    got, dl = _dl_format(monkeypatch, tmp_path, {"video": True})
    assert got["format"] == ("best[height<=720][ext=mp4][protocol^=http][protocol!*=dash]/best[height<=720][protocol^=http][protocol!*=dash]"
                             "/worst[protocol^=http][protocol!*=dash]")
    assert got["postprocessors"] == [] and got["verbose"] is False
    for bad in ("yes", 1, "true", None, [True]):
        assert _dl_format(monkeypatch, tmp_path, {"video": bad})[0]["format"] == "bestaudio/best"
    assert _dl_format(monkeypatch, tmp_path, {})[0]["format"] == "bestaudio/best"
    assert dl._classify("Requested format is not available. Use --list-formats") == "extractor"


@pytest.mark.skipif(not PY_TOOLS.exists(), reason="tools venv missing")
def test_m3u8_only_info_selects_nothing_so_extractor(monkeypatch, tmp_path):
    fmt = _dl_format(monkeypatch, tmp_path, {"video": True})[0]["format"]
    code = ("import sys, json; from yt_dlp import YoutubeDL; fmt = sys.argv[1]; y = YoutubeDL({'quiet': True}); sel = y.build_format_selector(fmt)\n"
            "def f(i, p, h=360): return {'format_id': i, 'ext': 'mp4', 'protocol': p, 'height': h, 'vcodec': 'avc1', 'acodec': 'mp4a', 'url': 'https://x/' + i}\n"
            "pick = lambda fs: [x['format_id'] for x in sel({'formats': fs, 'incomplete_formats': False})]\n"
            "print(json.dumps([pick([f('hls', 'm3u8_native'), f('dash', 'http_dash_segments')]), pick([f('hls', 'm3u8_native'), f('plain', 'https')])]))")
    r = subprocess.run([str(PY_TOOLS), "-I", "-c", code, fmt], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout) == [[], ["plain"]]
