"""analysis_audio (TASK-065 spec 3.4, G065-06/09): refusals before the fetch, chunking, partial failure, billing, cap note, taint, log leaks."""
import asyncio
import re
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from core.interfaces import ProviderError
from core.tools_builtin import audioconv
from core.tools_builtin.service import BuiltinTools, ToolErr
from tools.analysis.audio import tool

OGG = b"OggS" + b"0" * 20
BPS = audioconv.BPS


class Budget:
    def __init__(self, lv="ok"): self.lv, self.rec = lv, []
    async def level(self, a): return self.lv
    async def record(self, *a, **k): self.rec.append((a, k))


class Ad:
    def __init__(self, outs=None): self.outs, self.calls = list(outs or []), []

    async def transcribe_audio(self, **kw):
        self.calls.append(kw)
        o = self.outs.pop(0) if self.outs else "hello"
        if isinstance(o, Exception):
            raise o
        return o, None


class Svc:
    pick_source = BuiltinTools.pick_source

    def __init__(self, body=OGG, err=None): self.body, self.err, self.fetched = body, err, []
    def rundir(self): return _CM()

    async def fetch(self, tctx, rd, src, **kw):
        self.fetched.append((src, kw))
        if self.err:
            raise ToolErr(self.err)
        return {}

    def read_body(self, rd, cap): return self.body


class _CM:
    def __enter__(self): return NS(root="/r")
    def __exit__(self, *a): return False


def go(args, seconds=10, ad=None, lv="ok", paid=True, model="google/gm", svc=None, providers=True, monkeypatch=None):
    svc, ad = svc or Svc(), ad or Ad()
    logs = []
    app = NS(budget=Budget(lv), config=NS(stt_model=model, gemini_paid_tier_confirmed=paid), providers={"google": ad} if providers else {},
             log=NS(write_log=lambda *a, **k: logs.append((a, k))))
    t = NS(agent=NS(id="p1"), run_id="r1", tainted=False, urls=set(), attachments=())
    pcm = b"\0" * int(seconds * BPS)
    seen = []

    async def conv(body, mime, log=None):
        seen.append(mime)
        return pcm
    audioconv.convert, old = conv, audioconv.convert
    try:
        r = asyncio.run(_call(args, svc, t, app))
    finally:
        audioconv.convert = old
    return NS(r=r, svc=svc, ad=ad, app=app, t=t, logs=logs, seen=seen)


async def _call(args, svc, t, app):
    try:
        return await tool.run(args, NS(svc=svc, tctx=t, app=app))
    except ToolErr as e:
        return NS(ok=False, error=e.token, content="")


def test_spec_shape():
    assert tool.SPEC["timeout_s"] == 130 and tool.SPEC["class"] == "read" and len(tool.SPEC["description"]) <= 300
    assert set(tool.SPEC["parameters"]["properties"]) == {"attachment", "hint"}
    assert tool.SPEC["parameters"]["properties"]["hint"]["maxLength"] == 300


def test_tool_file_has_no_decoder_name_and_only_uses_audioconv():  # guard + G065-06
    src = Path(tool.__file__).read_text()
    assert not re.search(r"ffmpeg|libav|pydub|ffprobe|pins\.|subprocess", src, re.I)


def test_happy_one_chunk_billing_and_taint():
    g = go({"attachment": "a1", "hint": "Somchai, budget"}, seconds=10)
    assert g.r.ok and "hello" in g.r.content and "audio_transcript" in g.r.content and g.t.tainted and g.r.data == {"tainted": True}
    (a, k), = g.app.budget.rec
    assert a[:3] == ("p1", "google", "gm") and a[4] == "stt" and k == {"units": 10, "ref": "r1"}
    assert g.seen == ["audio/ogg"] and g.svc.fetched[0][1]["max_bytes"] == audioconv.MAX_IN
    c, = g.ad.calls
    assert c["mime"] == "audio/wav" and c["model"] == "gm" and c["audio"][:4] == b"RIFF" and "Somchai, budget" in c["prompt"]
    assert 10 <= c["timeout_s"] <= 75


def test_hint_masked_and_clipped():
    g = go({"attachment": "a1", "hint": "x" * 400}, seconds=5)
    assert g.ad.calls[0]["prompt"].endswith("x" * 300) and "x" * 301 not in g.ad.calls[0]["prompt"]
    g = go({"attachment": "a1", "hint": "key sk-ant-api03-" + "A" * 40}, seconds=5)
    assert "A" * 40 not in g.ad.calls[0]["prompt"]


def test_900s_makes_three_chunks_and_cap_note():
    g = go({"attachment": "a1"}, seconds=900)
    assert len(g.ad.calls) == 3 and [len(c["audio"]) for c in g.ad.calls] == [300 * BPS + 44] * 3
    assert g.r.content.count("hello") == 3 and "[stopped at the 15-minute cap; the file may be longer]" in g.r.content
    assert [k["units"] for _, k in g.app.budget.rec] == [300, 300, 300]


def test_no_cap_note_below_cap_and_uneven_tail():
    g = go({"attachment": "a1"}, seconds=650)
    assert [k["units"] for _, k in g.app.budget.rec] == [300, 300, 50] and "15-minute" not in g.r.content


def test_partial_failure_marker_and_no_billing_for_failed():
    g = go({"attachment": "a1"}, seconds=650, ad=Ad(["one", ProviderError("unavailable"), "three"]))
    assert g.r.ok and "one" in g.r.content and "[minutes 5–10: transcription failed]" in g.r.content and "three" in g.r.content
    assert [k["units"] for _, k in g.app.budget.rec] == [300, 50]


def test_tail_marker_minutes_round_up():
    g = go({"attachment": "a1"}, seconds=650, ad=Ad(["a", "b", ProviderError("timeout")]))
    assert "[minutes 10–11: transcription failed]" in g.r.content


def test_all_failed_tokens():
    g = go({"attachment": "a1"}, seconds=650, ad=Ad([ProviderError("rate_limited")] * 3))
    assert not g.r.ok and g.r.error == "audio_failed:rate_limited" and g.app.budget.rec == [] and not g.t.tainted
    g = go({"attachment": "a1"}, seconds=650, ad=Ad([ProviderError("rate_limited"), ProviderError("auth"), ProviderError("rate_limited")]))
    assert g.r.error == "audio_failed"


def test_empty_text_is_no_speech():
    g = go({"attachment": "a1"}, seconds=5, ad=Ad(["  "]))
    assert g.r.ok and "[no speech]" in g.r.content and len(g.app.budget.rec) == 1


@pytest.mark.parametrize("kw,tok", [(dict(lv="hard"), "budget_exhausted"), (dict(paid=False), "paid_tier_not_confirmed"),
                                    (dict(model="anthropic/x"), "audio_unavailable"), (dict(model="garbage"), "audio_unavailable"),
                                    (dict(providers=False), "audio_unavailable")])
def test_refusals_happen_before_the_fetch(kw, tok):
    g = go({"attachment": "a1"}, **kw)
    assert g.r.error == tok and g.svc.fetched == [] and g.seen == [] and g.ad.calls == []


def test_provider_without_transcribe_is_unavailable():
    g = go({"attachment": "a1"}, ad=NS())
    assert g.r.error == "audio_unavailable" and g.svc.fetched == []


@pytest.mark.parametrize("a", [{"url": "https://x.example/a.mp3"}, {"workspace": "W", "path": "a.mp3"}, {}, {"attachment": "a1", "url": "https://x.example/a"}])
def test_only_attachment_source(a):
    g = go(a)
    assert g.r.error == "invalid_source" and g.svc.fetched == []


def test_unknown_magic_is_audio_type_and_declared_type_is_ignored():
    g = go({"attachment": "a1"}, svc=Svc(b"<html>not audio"))
    assert g.r.error == "audio_type" and g.seen == [] and g.ad.calls == []


@pytest.mark.parametrize("tok", ["attachment_not_found", "too_large", "fetch_failed"])
def test_fetch_errors_pass_through(tok):
    assert go({"attachment": "a1"}, svc=Svc(err=tok)).r.error == tok


def test_convert_errors_pass_through_and_log_error():
    def boom(tok):
        async def conv(body, mime, log=None): raise ToolErr(tok)
        return conv
    for tok in ("audio_empty", "audio_convert_failed", "not_installed:ffmpeg", "sandbox_unavailable"):
        old = audioconv.convert
        audioconv.convert = boom(tok)
        try:
            svc, t = Svc(), NS(agent=NS(id="p"), run_id="r", tainted=False, urls=set(), attachments=())
            logs = []
            app = NS(budget=Budget(), config=NS(stt_model="google/gm", gemini_paid_tier_confirmed=True), providers={"google": Ad()},
                     log=NS(write_log=lambda *a, **k: logs.append(k)))
            r = asyncio.run(_call({"attachment": "a2"}, svc, t, app))
        finally:
            audioconv.convert = old
        assert r.error == tok and logs[-1]["error"] == tok


def test_log_fields_and_no_leaks():  # G065-09: transcript, hint and filename markers never reach an emitted log line
    g = go({"attachment": "a1", "hint": "HINTMARK"}, seconds=10, ad=Ad(["TRANSCRIPTMARK"]))
    (a, k), = g.logs
    assert a[:2] == ("tools", "tools.audio") and set(k) == {"ms", "error", "in_bytes", "src_mime", "seconds", "chunks", "failed_chunks"}
    assert k["chunks"] == 1 and k["failed_chunks"] == 0 and k["seconds"] == 10.0 and k["src_mime"] == "audio/ogg"
    blob = repr(g.logs)
    assert "HINTMARK" not in blob and "TRANSCRIPTMARK" not in blob


def test_long_transcript_is_clipped_and_wrapped():
    g = go({"attachment": "a1"}, seconds=5, ad=Ad(["x" * 40000]))
    assert g.r.content.count("x") == 30000 and "audio_transcript" in g.r.content
