"""analysis_video host logic with a fake sandbox child and fake providers (TASK-077 spec 3.2, 7; Gate 1 G1T077-03..09)."""
import json
import logging
import struct
from types import SimpleNamespace as NS

import pytest

from core.agents.engine import untainted
from core.interfaces import ToolResult
from core.tools_builtin import access, audioconv, loader, pins, run as trun, service, vision, ytdl
from core.tools_builtin.service import BuiltinTools, ToolErr
from core.config import PROJECT_ROOT
from core.functions.logs.logsystem import Log as RealLog
import importlib.util

spec = importlib.util.spec_from_file_location("video_tool_ut", PROJECT_ROOT / "tools/analysis/video/tool.py")
tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tool)
fa = tool._ffargs()
REAL_DOWNLOAD = ytdl.download

MP4 = b"\0\0\0\x18ftypmp42" + b"\0" * 40
JPG = b"\xff\xd8\xff\xe0" + b"j" * 40
TIMES = "".join(f"frame:{i}    pts:{i * 1000}       pts_time:{i * 2}\nlavfi.scene_score=0.400000\n" for i in range(20))  # 20 frames -> 2 sheets


def wav(seconds: float) -> bytes:
    n = int(seconds * 32000)
    return b"RIFF" + struct.pack("<I", 36 + n) + b"WAVEfmt " + struct.pack("<IHHIIHH", 16, 1, 1, 16000, 32000, 2, 16) + b"data" + struct.pack("<I", n) + b"\0" * n


class Budget:
    def __init__(self): self.rec = []
    async def record(self, *a, **k): self.rec.append((a, k))


class Ad:
    """Vision + STT provider. vis/stt: list of replies or exceptions, consumed in order; the last repeats."""
    def __init__(self, vis=("shot lines",), stt=("hello there",)):
        self.vis, self.stt, self.vcalls, self.scalls = list(vis), list(stt), [], []

    @staticmethod
    def _next(q):
        o = q.pop(0) if len(q) > 1 else q[0]
        if isinstance(o, Exception):
            raise o
        return o

    async def describe_image(self, **kw):
        self.vcalls.append(kw)
        return self._next(self.vis), NS(input_tokens=1, output_tokens=1)

    async def transcribe_audio(self, **kw):
        self.scalls.append(kw)
        return self._next(self.stt), None


class Log:
    def __init__(self): self.rows = []
    def write_log(self, *a, **k): self.rows.append((a, k))


class Sink:
    def __init__(self): self.sent = []
    async def send_file(self, *a, **k): self.sent.append(a)
    async def send(self, *a, **k): self.sent.append(a)


@pytest.fixture
def rig(tmp_path, monkeypatch):
    st = NS(calls=[], fetched=[], dl=[], wav=wav(6), meta=TIMES, sheets=2, sheet=JPG, rc={}, ad=Ad(), paid=True, att_size=1000, body=MP4)
    d = tmp_path / "rd"

    class Svc:
        url_ok = staticmethod(lambda t, u: BuiltinTools.url_ok(None, t, u))

        def rundir(self, work=False):
            import contextlib
            for k in ("home", "tmp", "dl"):
                (d / k).mkdir(parents=True, exist_ok=True)
            return contextlib.nullcontext(NS(root=str(d), dl=str(d / "dl"), home=str(d / "home"), tmp=str(d / "tmp"), work=None, writes=()))

        async def fetch(self, tctx, rd, source, *, max_bytes, accept="*/*"):
            st.fetched.append((source, max_bytes))
            ref = next((a for a in tctx.attachments if a.id == source[1]), None)
            if ref is None:
                raise ToolErr("attachment_not_found")
            if ref.size > max_bytes:
                raise ToolErr("too_large")
            (d / "dl" / "body").write_bytes(st.body)
            return {}

    async def child(be, rd, label, cmd, args, env, **kw):
        st.calls.append(NS(label=label, cmd=cmd, args=args, kw=kw))
        if label == "tool.video.dl":  # the real ytdl.download talks to this
            (d / "dl" / "src.mp4").write_bytes(st.body)
            return NS(out=json.dumps({"ok": True, "title": "A secret title", "duration": 95, "extractor": "Youtube", "ext": "mp4"}).encode(),
                      timed_out=False, memory=False, rc=0)
        if label == "tool.video.audio":
            (d / "dl" / "out.wav").unlink(missing_ok=True)
            if st.wav is not None:
                (d / "dl" / "out.wav").write_bytes(st.wav)
        else:
            if st.meta is not None:
                (d / "dl" / "meta.txt").write_text(st.meta)
            for i in range(1, st.sheets + 1):
                (d / "dl" / f"sheet{i}.jpg").write_bytes(st.sheet)
        return NS(out=b"", timed_out=False, memory=False, rc=st.rc.get(label, 0))

    async def download(be, rd, url, query=None, **kw):
        st.dl.append((url, kw))
        (d / "dl" / "src.mp4").write_bytes(st.body)
        return "A secret title", 95.0, str(d / "dl" / "src.mp4")

    monkeypatch.setattr(trun, "child", child)
    monkeypatch.setattr(ytdl, "download", download)
    monkeypatch.setattr(service, "get_backend", lambda: object())
    monkeypatch.setattr(pins, "require", lambda n: f"/x/{n}")
    log, sink = Log(), Sink()
    app = NS(budget=Budget(), log=log, config=NS(default_cheap_model="google/gm", stt_model="google/gs", gemini_paid_tier_confirmed=True),
             providers={"google": st.ad})
    tctx = NS(agent=NS(id="p1"), run_id="r1", tainted=False, sink=sink, urls={"https://v.example/watch?v=SECRETQ", "http://old.example/v"},
              attachments=[NS(id="a1", size=1000, url="https://cdn.discordapp.com/x", filename="clip.mp4")])
    env = NS(svc=Svc(), tctx=tctx, app=app)
    st.app, st.tctx, st.env, st.log, st.sink, st.dir = app, tctx, env, log, sink, d
    return st


async def go(st, **args):
    return await tool.run(args, st.env)


async def refused(st, tok, **args):
    with pytest.raises(ToolErr) as e:
        await go(st, **args)
    assert e.value.token == tok


def test_manifest_loader_access_and_seed_off():
    assert tool.SPEC["setting"] == "tools.video.enabled" and tool.SPEC["timeout_s"] == 130 and tool.SPEC["slots"] == 1
    assert loader._check("analysis_video", tool.SPEC, tool) is None and "analysis_video" in loader.MODULES
    from core.settings.service import _TOOL_SEEDS, KEYS
    assert _TOOL_SEEDS["tools.video.enabled"] == "off" and "tools.video.enabled" in KEYS
    got = access.load(PROJECT_ROOT / "tools" / "access.toml", set(loader.MODULES))
    assert got["analysis_video"] == ("DSN", "MKT", "PRD")


async def test_attachment_happy_path(rig):
    r = await go(rig, attachment="a1", question="what camera?")
    assert r.ok and r.content.startswith("<untrusted") and 'source="video_study"' in r.content
    assert "video: attachment 6s mode=full frames=20" in r.content and "shot lines" in r.content and "hello there" in r.content
    assert "image_text" not in r.content and rig.tctx.tainted and r.data == {"tainted": True}
    assert rig.fetched == [(("attachment", "a1"), 100 << 20)] and rig.sink.sent == []
    assert [c.label for c in rig.calls] == ["tool.video.audio", "tool.video.frames"]
    a, f = rig.calls
    assert a.kw["read"] == ("/x/ffmpeg", str(rig.dir / "dl" / "body")) == f.kw["read"]  # G1T077-04c: exe and src only
    assert (a.kw["timeout"], a.kw["cpu_s"], a.kw["rss_mb"], a.kw["fsize_mb"], a.kw["rules"]) == (15, 15, 768, 21, "")
    assert (f.kw["timeout"], f.kw["cpu_s"], f.kw["rss_mb"], f.kw["fsize_mb"], f.kw["nofile"], f.kw["cwd"]) == (25, 40, 1024, 8, 64, str(rig.dir / "dl"))
    assert f.args == fa.frames("/x/ffmpeg", str(rig.dir / "dl" / "body"), False, 5)[1:]  # 6 s: full decode, gap 5
    # billing = sheets + chunks; prompts carry the frame numbers of their own sheet
    kinds = [a[0][4] for a in rig.app.budget.rec]
    assert sorted(kinds) == ["stt", "vision", "vision"]
    p0, p1 = (c["prompt"] for c in rig.ad.vcalls)
    assert p0.startswith("These are frames 1-16 of one video") and p1.startswith("These are frames 17-20 of one video") and p0.endswith("what camera?")


async def test_question_never_goes_through_format(rig):  # G1T077-07
    q = "{first}{0.__class__}"
    await go(rig, attachment="a1", question=q)
    assert all(c["prompt"].endswith("(may be empty): " + q) for c in rig.ad.vcalls)


async def test_url_flow_and_download_arguments(rig):
    r = await go(rig, url="https://v.example/watch?v=SECRETQ")
    assert r.ok and "video: v.example 6s" in r.content
    (url, kw), = rig.dl
    assert kw == {"video": True, "max_s": 600, "max_bytes": 100 << 20, "timeout": 45} and url == "https://v.example/watch?v=SECRETQ"


@pytest.mark.parametrize("args,tok", [({}, "invalid_source"), ({"url": "https://v.example/watch?v=SECRETQ", "attachment": "a1"}, "invalid_source"),
                                      ({"url": "http://old.example/v"}, "https_only"), ({"url": "https://elsewhere.example/v"}, "url_not_in_chat"),
                                      ({"attachment": "a9"}, "attachment_not_found")])
async def test_source_refusals(rig, args, tok):
    await refused(rig, tok, **args)
    assert rig.dl == [] and rig.calls == []


@pytest.mark.parametrize("kw,tok", [(dict(paid=False), "paid_tier_not_confirmed"), (dict(model="nope/x"), "vision_unavailable")])
async def test_precheck_refusal_before_any_child_or_fetch(rig, kw, tok):
    rig.app.config.gemini_paid_tier_confirmed = kw.get("paid", True)
    rig.app.config.default_cheap_model = kw.get("model", "google/gm")
    rig.app.providers = {"google": rig.ad}
    await refused(rig, tok, attachment="a1")
    await refused(rig, tok, url="https://v.example/watch?v=SECRETQ")
    assert rig.calls == [] and rig.fetched == [] and rig.dl == []


async def test_declared_oversize_attachment_refused_before_fetch(rig):
    rig.tctx.attachments[0].size = (100 << 20) + 1
    await refused(rig, "too_large", attachment="a1")
    assert rig.calls == []
    # the real fetch helper refuses before any network call too
    with pytest.raises(ToolErr) as e:
        await BuiltinTools.fetch(NS(), rig.tctx, NS(root="/x"), ("attachment", "a1"), max_bytes=100 << 20)
    assert e.value.token == "too_large"


async def test_child_token_too_long_propagates(rig, monkeypatch):
    async def dl(*a, **k): raise ToolErr("video_source_failed:too_long")
    monkeypatch.setattr(ytdl, "download", dl)
    await refused(rig, "video_source_failed:too_long", url="https://v.example/watch?v=SECRETQ")


async def test_sniff_rejects_text_and_corrupt_header_reaches_decoder(rig):
    rig.body = b"just some text, not a video at all"
    await refused(rig, "video_type", attachment="a1")
    assert rig.calls == []


async def test_stt_unavailable_and_no_audio_notes(rig):
    rig.app.config.stt_model = "nope/x"
    r = await go(rig, attachment="a1")
    assert r.ok and "[transcript unavailable]" in r.content and rig.ad.scalls == []
    rig.app.config.stt_model = "google/gs"
    rig.wav = None
    r = await go(rig, attachment="a1")
    assert "[no audio track]" in r.content and "mode=keyframes" in r.content  # unknown duration: keyframes pass


async def test_keyframes_over_the_full_decode_limit(rig, monkeypatch):
    monkeypatch.setattr(fa, "FULL_MAX_S", 3)
    r = await go(rig, attachment="a1")
    assert "mode=keyframes" in r.content and "-skip_frame" in rig.calls[1].args


async def test_partial_sheet_failure_line_and_all_failed(rig):
    from core.interfaces import ProviderError
    rig.ad.vis = [ProviderError("blocked"), "second sheet"]
    r = await go(rig, attachment="a1")
    assert r.ok and "[frames 1–16: description failed]" in r.content and "second sheet" in r.content
    rig.ad.vis = [ProviderError("blocked")]
    rig.tctx.tainted = False
    await refused(rig, "video_failed", attachment="a1")
    assert rig.tctx.tainted  # G1T077-09: tainted even when every vision call failed


@pytest.mark.parametrize("mut,tok", [(dict(meta="x" * 70000), "video_decode_failed"), (dict(meta=""), "video_empty"), (dict(meta=None), "video_empty"),
                                     (dict(meta="frame:0 pts:0 pts_time:5\nframe:1 pts:0 pts_time:2\n"), "video_decode_failed"),
                                     (dict(meta="frame:0 pts:0 pts_time:601\n"), "video_decode_failed"),
                                     (dict(sheet=b"<html>"), "video_decode_failed"), (dict(sheet=b"\xff\xd8\xff" + b"x" * (2 << 20)), "video_decode_failed"),
                                     (dict(rc={"tool.video.frames": 1}), "video_decode_failed")])
async def test_frame_pass_failures(rig, mut, tok):
    for k, v in mut.items():
        setattr(rig, k, v)
    await refused(rig, tok, attachment="a1")


async def test_cap_note_at_48_frames_and_output_limits(rig):
    rig.meta = "".join(f"frame:{i} pts:0 pts_time:{i}\n" for i in range(60))
    rig.sheets = 3
    rig.ad.vis = ["v" * 20000]
    rig.ad.stt = ["t" * 20000]
    r = await go(rig, attachment="a1")
    assert "frames=48 cap 48 reached at 47s" in r.content and len(r.content) < 30000 + 200
    assert r.content.count("t") < 8000 + 600  # transcript capped at 8000 chars


async def test_leak_canaries_in_emitted_log_lines(rig, caplog, tmp_path, monkeypatch):  # G1T077-08: the REAL logger, read back from its file
    (tmp_path / "logs").mkdir(mode=0o700)
    real = RealLog(str(tmp_path / "logs" / "x.log"), stdout=False)
    rig.app.log = real
    monkeypatch.setattr(ytdl, "download", REAL_DOWNLOAD)  # real download code, fake sandbox child: a proxy token exists
    monkeypatch.setattr("core.artifacts.toolhost.CA_BUNDLE", "/x/ca", raising=False)
    monkeypatch.setattr("core.sandbox.runtime_reads", lambda py: (), raising=False)
    rig.ad.vis, rig.ad.stt = ["VISIONCANARY"], ["TRANSCRIPTCANARY"]
    caplog.set_level(logging.DEBUG)
    await go(rig, url="https://v.example/watch?v=SECRETQ", question="QUESTIONCANARY")
    await go(rig, attachment="a1", question="QUESTIONCANARY")
    token = next(c for c in rig.calls if c.label == "tool.video.dl").kw["proxy_token"]
    assert len(token) >= 24
    real.close()
    out = (tmp_path / "logs" / "x.log").read_text() + caplog.text
    lines = [json.loads(ln) for ln in out.splitlines() if ln.startswith("{")]
    for canary in ("SECRETQ", "watch", "A secret title", "VISIONCANARY", "TRANSCRIPTCANARY", "QUESTIONCANARY", "clip.mp4", str(rig.dir), token):
        assert canary not in out, canary
    k = next(ln["fields"] for ln in lines if ln["system"] == "tools" and ln["event"] == "tools.video")
    assert k["host"] == "v.example" and k["source_kind"] == "url" and k["frames"] == 20 and k["sheets"] == 2 and k["mode"] == "full"


def test_taint_set_membership_and_wrapper():  # G1T077-09
    assert not untainted("analysis_video")


def test_argv_allowlist_and_user_value_after_dash_i():  # G1T077-04a/d
    fixed = {"-nostdin", "-hide_banner", "-loglevel", "error", "-protocol_whitelist", "file", "-format_whitelist", fa.FORMATS, "-codec_whitelist",
             fa.CODECS, "-t", str(fa.MAX_S), "-i", "-map", "0:a:0", "-vn", "-sn", "-dn", "-map_metadata", "-1", "-ac", "1", "-ar", "16000", "-c:a",
             "pcm_s16le", "-bitexact", "-f", "wav", "-an", "0:v:0", "-vf", "-fps_mode", "passthrough", "-frames:v", str(fa.SHEETS), "-q:v", "4",
             "image2", "sheet%d.jpg", "-skip_frame", "nokey"}
    for argv in (fa.audio("EXE", "SRC", "OUT"), fa.frames("EXE", "SRC", False, 7), fa.frames("EXE", "SRC", True, 7)):
        for i, x in enumerate(argv):
            if i == 0:
                assert x == "EXE"
            elif x == "-vf":
                continue
            elif argv[i - 1] == "-vf":
                assert x == ("scale=320:320:force_original_aspect_ratio=decrease,select='eq(n\\,0)+gt(scene\\,0.30)+gte(t-prev_selected_t\\,7)',"
                             "metadata=print:file=meta.txt,pad=320:320:(ow-iw)/2:(oh-ih)/2,tile=4x4:padding=4:color=white")
            elif x in ("SRC", "OUT"):
                assert (x == "SRC" and argv[i - 1] == "-i") or (x == "OUT" and i == len(argv) - 1)
            else:
                assert x in fixed, x
        assert argv.count("SRC") == 1 and "-protocol_whitelist" in argv
    assert not {"mpeg4", "vp8"} & set(fa.CODECS.split(","))  # G1T077-05
    with pytest.raises(ValueError):
        fa.frames("E", "S", False, "9; rm")  # int() of a non-number


async def test_attachment_at_the_ten_minute_cap_gets_a_cap_note(rig):  # spec 3.4: attachments stop at 10 minutes
    rig.wav = wav(600)
    r = await go(rig, attachment="a1")
    assert tool.CAP_NOTE in r.content and "mode=keyframes" in r.content
    rig.wav = wav(6)
    assert tool.CAP_NOTE not in (await go(rig, attachment="a1")).content
    assert "longer attachments stop at 10 minutes" in tool.SPEC["description"]


@pytest.mark.parametrize("bad", [float("nan"), -5.0, 10_000.0])
async def test_bad_child_duration_falls_back_to_keyframes(rig, monkeypatch, bad):  # G2T077-02
    async def dl(be, rd, url, query=None, **kw):
        (rig.dir / "dl" / "src.mp4").write_bytes(rig.body)
        return "t", bad, str(rig.dir / "dl" / "src.mp4")
    monkeypatch.setattr(ytdl, "download", dl)
    rig.wav = None  # no audio: duration can only come from the child
    r = await go(rig, url="https://v.example/watch?v=SECRETQ")
    assert r.ok and "mode=keyframes" in r.content
