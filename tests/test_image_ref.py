"""TASK-080: image_generate reference edit (spec 3, 7; Gate 1 G1T080-02/03/05/06)."""
import contextlib
import time
from types import SimpleNamespace as NS

import pytest

from core.agent_tools import image as imgmod
from core.agent_tools.image import REF_LEAD, make_image_generate
from core.agent_tools.registry import Registry
from core.interfaces import AppContext, AttachmentRef, ProviderError, ToolCall, ToolContext
from core.tools_builtin import imgconv, net, run as trun, vision
from tests.test_agent_engine import Budget, Log, Sink, persona

PNG = b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR\0\0\0\x0a\0\0\0\x0a" + b"0" * 10
AVIF = b"\0\0\0\x1cftypavif" + b"\0" * 20
URL = "https://cdn.discordapp.com/attachments/1/2/PLANTED-NAME.png?sig=PLANTED-URL"
PLANTED = ("PLANTED-NAME", "PLANTED-URL", "PLANTED-PROMPT")


class Img:
    def __init__(self, result=b"OUT"): self.result, self.calls = result, []

    async def generate_image(self, **kw):
        self.calls.append(kw)
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


class FSink(Sink):
    async def send_file(self, filename, data, content=""): self.file = (filename, data); return 5


@pytest.fixture
def h(monkeypatch):
    st = NS(fetched=[], body=PNG, fetch_res={"ok": True})

    async def fetch(url, root, **kw):
        st.fetched.append((url, kw))
        return st.fetch_res

    monkeypatch.setattr(net, "fetch", fetch)
    monkeypatch.setattr(trun, "rundir", lambda work=False: contextlib.nullcontext(NS(root="/x", dl="/x/dl")))
    monkeypatch.setattr(trun, "read_dl", lambda rd, name, cap: st.body)

    def build(result=b"OUT", image_model="gemini-3.1-flash-image", paid=True, atts=None, previews=()):
        log, b, ad = Log(), Budget(), Img(result)
        prov = image_model.split("/")[0] if "/" in image_model else "google"
        ctx = AppContext(config=NS(image_model=image_model, gemini_paid_tier_confirmed=paid), log=log, db=None, personas=None,
                         surface="cli", approver_policy=None, budget=b, providers={prov: ad})
        ctx.tools = Registry(log)
        ctx.tools.register(make_image_generate(ctx))
        s = FSink()
        if atts is None:
            atts = (AttachmentRef("a1", "PLANTED-NAME.png", "image/png", len(PNG), URL),)
        tc = ToolContext(agent=persona(), run_id="r1", guild_id=1, channel_id=10, thread_id=None, trigger="human_message",
                         human_user_id=1, sink=s, origin="cli", attachments=atts, previews=previews)

        async def go(args):
            return await ctx.tools.invoke(tc, ToolCall("c", "image_generate", args), ctx.tools.for_agent(persona()))
        return NS(go=go, b=b, ad=ad, s=s, log=log, st=st, ctx=ctx)
    return build


async def test_t1_attachment_edit_billed_once(h):
    x = h()
    r = await x.go({"prompt": "PLANTED-PROMPT", "attachment": "a1"})
    kw = x.ad.calls[0]
    assert r.ok and r.content == "" and r.data == {"message_id": 5}  # G1T080-03b
    assert kw["image"] == PNG and kw["mime"] == "image/png" and kw["prompt"] == REF_LEAD + "PLANTED-PROMPT"
    assert x.s.file == ("image.png", b"OUT") and len(x.b.rec) == 1 and x.b.rec[0][2] == "image"
    assert x.st.fetched == [(URL, dict(max_bytes=20 << 20, max_redirects=0, accept="*/*", allow_hosts=net.DISCORD_CDN))]


async def test_t2_unknown_id_no_fetch_no_spend(h):
    x = h()
    r = await x.go({"prompt": "p", "attachment": "a3"})
    assert r.error == "attachment_not_found" and not x.ad.calls and not x.b.rec and not x.st.fetched
    x = h(atts=())  # model-supplied a1 with nothing captured
    assert (await x.go({"prompt": "p", "attachment": "a1"})).error == "attachment_not_found" and not x.st.fetched


async def test_t3_both_sources(h):
    x = h()
    assert (await x.go({"prompt": "p", "attachment": "a1", "preview": "p1"})).error == "invalid_source"
    assert not x.ad.calls and not x.b.rec and not x.st.fetched


@pytest.mark.parametrize("kw", [dict(paid=False), dict(image_model="anthropic/x")])
async def test_t4_paid_tier_and_provider_pin(h, kw):
    x = h(**kw)
    r = await x.go({"prompt": "p", "attachment": "a1"})
    assert r.error == "paid_tier_not_confirmed" and not x.st.fetched and not x.ad.calls and not x.b.rec


async def test_t5_no_reference_unchanged(h):
    x = h()
    await x.go({"prompt": "cat"})
    assert x.ad.calls[0] == dict(model="gemini-3.1-flash-image", prompt="cat", aspect="1:1", timeout_s=90.0)


async def test_t5b_no_reference_works_unpaid(h):
    x = h(paid=False)
    assert (await x.go({"prompt": "cat"})).ok and not x.st.fetched


async def test_t6_aspect_with_reference(h):
    x = h()
    await x.go({"prompt": "p", "attachment": "a1"})
    await x.go({"prompt": "p", "attachment": "a1", "aspect": "16:9"})
    assert x.ad.calls[0]["aspect"] is None and x.ad.calls[1]["aspect"] == "16:9"


async def test_t7_types(h):
    x = h()
    x.st.body = b"garbage"
    r = await x.go({"prompt": "p", "attachment": "a1"})
    assert r.error == "image_type" and r.content == "" and not x.b.rec
    x.st.body = AVIF
    r = await x.go({"prompt": "p", "attachment": "a1"})
    assert r.error == "image_type" and r.content == imgconv.HEIF_HINT
    x.st.body = b"\0\0\0\x18ftypheic" + b"\0" * 100
    r = await x.go({"prompt": "p", "attachment": "a1"})
    assert r.ok and x.ad.calls[-1]["mime"] == "image/heic"


async def test_t8_too_large_before_fetch(h):
    x = h(atts=(AttachmentRef("a1", "f", "image/png", (20 << 20) + 1, URL),))
    r = await x.go({"prompt": "p", "attachment": "a1"})
    assert r.error == "too_large" and not x.st.fetched and not x.b.rec


async def test_fetch_failure_and_oversize_body(h):
    x = h()
    x.st.fetch_res = {"ok": False, "error": "sandbox_unavailable"}
    assert (await x.go({"prompt": "p", "attachment": "a1"})).error == "sandbox_unavailable"
    x.st.fetch_res, x.st.body = {"ok": True}, b"0" * ((20 << 20) + 1)
    assert (await x.go({"prompt": "p", "attachment": "a1"})).error == "fetch_failed"
    assert not x.b.rec and not x.ad.calls


async def test_t9_preview(h):
    pv = (NS(id="p1", url="https://images-ext-1.discordapp.net/x"),)
    x = h(previews=pv)
    r = await x.go({"prompt": "p", "preview": "p1"})
    assert r.ok and x.st.fetched[0][1]["allow_hosts"] == net.PREVIEW_HOSTS and x.st.fetched[0][1]["max_redirects"] == 0
    assert (await x.go({"prompt": "p", "preview": "p2"})).error == "preview_not_found"


async def test_t10_budget_floor(h, monkeypatch):
    x = h()
    clock = [1000.0]
    monkeypatch.setattr(imgmod.time, "monotonic", lambda: clock[0])
    real = net.fetch

    async def slow(url, root, **kw):
        clock[0] += 90.0  # 115 - 90 = 25 s left < 30
        return await real(url, root, **kw)

    monkeypatch.setattr(net, "fetch", slow)
    r = await x.go({"prompt": "p", "attachment": "a1"})
    assert r.error == "image_failed" and not x.ad.calls and not x.b.rec


async def test_gen_timeout_capped(h):
    x = h()
    await x.go({"prompt": "p", "attachment": "a1"})
    assert 30 <= x.ad.calls[0]["timeout_s"] <= 90.0


async def test_provider_failure_and_block_billing(h):
    x = h(ProviderError("unavailable"))
    assert (await x.go({"prompt": "p", "attachment": "a1"})).error == "image_failed" and not x.b.rec
    x = h(None)
    assert (await x.go({"prompt": "p", "attachment": "a1"})).error == "image_blocked" and len(x.b.rec) == 1


async def test_t12_log_has_no_markers(h):
    x = h()
    await x.go({"prompt": "PLANTED-PROMPT", "attachment": "a1"})
    x.st.body = b"garbage"
    await x.go({"prompt": "PLANTED-PROMPT", "attachment": "a1"})
    recs = x.log.ev("tools.image_gen")
    assert len(recs) == 2 and recs[0]["ref"] == "attachment" and recs[0]["in_mime"] == "image/png" and recs[0]["out_bytes"] == 3
    assert recs[0]["level"] == "INFO" and recs[1]["level"] == "WARNING" and recs[1]["error"] == "image_type"
    assert not any(m in repr(r) for r in x.log.recs for m in PLANTED)


def test_tool_spec_timeout_and_schema():
    s = make_image_generate(NS()).parameters["properties"]
    assert make_image_generate(NS()).timeout_s == 120.0 and s["attachment"]["pattern"] == "^a([1-9]|1[0-9]|20)$"


async def test_describe_prepare_shared(monkeypatch):
    out = await vision.prepare(NS(log=None), PNG, google=True)
    assert out == (PNG, "image/png")
