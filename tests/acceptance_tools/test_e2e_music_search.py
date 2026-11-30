"""TASK-069: discord_music search path through _prepare with a fake sandbox child (no network, no real yt-dlp/ffmpeg).
Checks what the host hands the child (query as data, no url) and how it treats the child's answer. The real probe is live_net below."""
import json
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from core.tools_builtin import pins, run as trun, service
from tests.tools_builtin.test_tb_framework import mk
from tests.voice.test_music import ogg, tool


@pytest.fixture
def fake(monkeypatch):
    calls = type("Calls", (list,), {})()
    calls.reply = {"ok": True, "title": "Some Song", "duration": 30, "extractor": "Youtube", "ext": "webm"}

    async def child(be, rd, name, exe, argv, env, **kw):
        calls.append((name, kw.get("stdin")))
        if name == "tool.music.dl":
            reply = calls.reply
            if reply["ok"]:
                Path(rd.dl, "src.webm").write_bytes(b"x")
            return NS(out=json.dumps(reply).encode(), memory=False, timed_out=False, rc=0)
        Path(rd.dl, "out.ogg").write_bytes(ogg(5))
        return NS(out=b"", memory=False, timed_out=False, rc=0)
    monkeypatch.setattr(pins, "require", lambda n, *a: "/x/" + n)
    monkeypatch.setattr(service, "get_backend", lambda: object())
    monkeypatch.setattr(trun, "child", child)
    monkeypatch.setattr("core.artifacts.toolhost.CA_BUNDLE", "/x/ca", raising=False)
    monkeypatch.setattr("core.sandbox.runtime_reads", lambda py: (), raising=False)
    return calls


async def test_search_query_reaches_child_as_data_and_yields_audio(tmp_path, fake):
    svc, _ = mk(tmp_path)
    data, title = await tool._prepare(svc, NS(kind="search", ref="lofi beats"))
    assert data.startswith(b"OggS") and title == "Some Song"
    name, stdin = fake[0]
    cfg = json.loads(stdin)
    assert name == "tool.music.dl" and cfg["query"] == "lofi beats" and "url" not in cfg


async def test_search_child_errors_map_to_fixed_tokens(tmp_path, fake):
    svc, _ = mk(tmp_path)
    for reply, tok in (({"ok": False, "error": "music_source_failed:too_long"}, "music_source_failed:too_long"),
                       ({"ok": False, "error": "weird <x>"}, "music_source_failed:extractor"),
                       ({"ok": True, "title": 1}, "music_source_failed:extractor")):
        fake.reply = reply
        with pytest.raises(service.ToolErr, match=tok):
            await tool._prepare(svc, NS(kind="search", ref="q"))


@pytest.mark.live_net
async def test_live_ytsearch1_probe(tmp_path, sbx):
    if any(pins.verify(n) is None for n in ("ffmpeg", "deno", "ytdlp")):
        pytest.skip("music tools not installed")
    import importlib.util
    from core.config import PROJECT_ROOT
    sp = importlib.util.spec_from_file_location("music_tool_live", PROJECT_ROOT / "tools/discord/music/tool.py")
    live = importlib.util.module_from_spec(sp)
    sp.loader.exec_module(live)
    svc, _ = mk(tmp_path)
    data, title = await live._prepare(svc, NS(kind="search", ref="Big Buck Bunny trailer"))
    assert data.startswith(b"OggS") and title
