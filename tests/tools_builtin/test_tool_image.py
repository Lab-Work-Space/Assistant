import asyncio
from types import SimpleNamespace as NS

import pytest

from core.interfaces import ProviderError
from core.tools_builtin.service import BuiltinTools, ToolErr
from tools.analysis.image import tool

PNG = b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR\0\0\0\x0a\0\0\0\x0a" + b"0" * 10  # valid 10x10 IHDR: normalise passes small PNGs through


class Budget:
    def __init__(self): self.rec = []
    async def record(self, *a, **k): self.rec.append(a)


class Ad:
    def __init__(self, err=None, text="a cat"): self.err, self.text, self.calls = err, text, []

    async def describe_image(self, **kw):
        self.calls.append(kw)
        if self.err:
            raise self.err
        return self.text, NS(input_tokens=1, output_tokens=1)


class Svc:
    pick_source = BuiltinTools.pick_source

    def __init__(self, body=PNG, err=None): self.body, self.err, self.fetched = body, err, []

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


def go(args, svc=None, ad=None, paid=True, model="google/gm"):
    svc, ad = svc or Svc(), ad or Ad()
    app = NS(budget=Budget(), config=NS(default_cheap_model=model, gemini_paid_tier_confirmed=paid), providers={"google": ad})
    t = NS(agent=NS(id="p1"), run_id="r", tainted=False, urls=set(), attachments=())
    return svc, ad, app, t, lambda: asyncio.run(tool.run(args, NS(svc=svc, tctx=t, app=app)))


def test_happy_attachment_and_url():
    for a in ({"attachment": "a1"}, {"url": "https://x.example/i.png"}):
        svc, ad, app, t, f = go({**a, "question": "what?"})
        r = f()
        assert r.ok and r.content.startswith('<untrusted source="image_text"') and t.tainted
        kw = svc.fetched[0][1]
        assert kw["max_bytes"] == 20 << 20 and "image/png" in kw["accept"] and "image/tiff" in kw["accept"] and "image/avif" in kw["accept"] and svc.fetched[0][0][0] in ("url", "attachment")
        assert ad.calls[0]["prompt"].endswith("what?") and len(app.budget.rec) == 1


@pytest.mark.parametrize("args", [{}, {"url": "https://x.example/i", "attachment": "a1"}, {"workspace": "CT-DEV-0001"}])
def test_invalid_source(args):
    with pytest.raises(ToolErr) as e:
        go(args)[-1]()
    assert e.value.token == "invalid_source"


@pytest.mark.parametrize("kw,tok", [({"paid": False}, "paid_tier_not_confirmed"),
                                    ({"model": "nope/x"}, "vision_unavailable")])
def test_precheck_refuses_before_download(kw, tok):
    svc, ad, _, _, f = go({"attachment": "a1"}, **kw)
    r = f()
    assert (r.ok, r.error) == (False, tok) and svc.fetched == [] and ad.calls == []


def test_fetch_errors_pass_through():
    for tok in ("attachment_not_found", "url_not_in_chat", "too_large", "fetch_failed"):
        with pytest.raises(ToolErr) as e:
            go({"attachment": "a1"}, svc=Svc(err=tok))[-1]()
        assert e.value.token == tok


def test_bad_type_no_provider_call():
    _, ad, _, _, f = go({"attachment": "a1"}, svc=Svc(body=b"\0\0\0\0....."))
    r = f()
    assert r.error == "image_type" and ad.calls == []


def test_vision_failed_and_blocked_record_rules():
    _, _, app, t, f = go({"attachment": "a1"}, ad=Ad(err=ProviderError("x")))
    assert f().error == "vision_failed" and app.budget.rec == [] and not t.tainted
    _, _, app, t, f = go({"attachment": "a1"}, ad=Ad(text=" "))
    assert f().error == "vision_blocked" and len(app.budget.rec) == 1


# ---- preview source (TASK-063 spec 4/5)
PV = (NS(id="p1", filename="", content_type="", size=0, url="https://media.discordapp.net/x.png"),)


def go_pv(mp, args, previews=PV, fetch_ok=True, **kw):
    svc, ad, app, t, f = go(args, **kw)
    t.previews = previews
    seen = []

    async def fetch(url, root, **k):
        seen.append((url, k))
        return {"ok": True} if fetch_ok is True else {"ok": False, "error": fetch_ok}
    mp.setattr(tool.net, "fetch", fetch)
    return svc, ad, app, t, f, seen


def test_preview_fetch_uses_proxy_hosts_only(monkeypatch):
    svc, ad, app, t, f, seen = go_pv(monkeypatch, {"preview": "p1"})
    r = f()
    assert r.ok and svc.fetched == [] and t.urls == set()
    (url, k), = seen
    assert url == PV[0].url and k["max_redirects"] == 0 and k["allow_hosts"] == tool.net.PREVIEW_HOSTS and k["max_bytes"] == 20 << 20
    assert "urls" not in k  # never joins the human-chat provenance set


@pytest.mark.parametrize("args,kw,tok", [({"preview": "p2"}, {}, "preview_not_found"),
                                         ({"preview": "p1", "attachment": "a1"}, {}, "invalid_source"),
                                         ({"preview": "p1"}, {"fetch_ok": "fetch_failed"}, "fetch_failed")])
def test_preview_errors(monkeypatch, args, kw, tok):
    with pytest.raises(ToolErr) as e:
        go_pv(monkeypatch, args, **kw)[4]()
    assert e.value.token == tok


def test_preview_precheck_before_fetch(monkeypatch):
    _, ad, _, _, f, seen = go_pv(monkeypatch, {"preview": "p1"}, paid=False)
    assert f().error == "paid_tier_not_confirmed" and seen == [] and ad.calls == []


def test_schema_preview_pattern():
    import re
    pat = tool.SPEC["parameters"]["properties"]["preview"]["pattern"]
    assert re.fullmatch(pat, "p3") and not re.fullmatch(pat, "p4") and tool.SPEC["timeout_s"] == 130



def _many(monkeypatch, args, bad=(), paid=True, app_extra=None, tctx_extra=None):
    from core.tools_builtin import vision
    seen = []

    async def fake_ref(t, aid, pv):
        seen.append((aid, tuple(a.id for a in t.attachments)))
        if aid in bad:
            raise ToolErr("attachment_not_found")
        return PNG

    monkeypatch.setattr(vision, "fetch_ref", fake_ref)
    ad = Ad()
    app = NS(budget=Budget(), config=NS(default_cheap_model="google/gm", gemini_paid_tier_confirmed=paid, discord_guild_id=7),
             providers={"google": ad}, **(app_extra or {}))
    t = NS(agent=NS(id="p1"), run_id="r", tainted=False, urls=set(), attachments=(), channel_id=5, guild_id=7, **(tctx_extra or {}))
    return seen, ad, app, t, lambda: asyncio.run(tool.run(args, NS(svc=Svc(), tctx=t, app=app)))


def test_many_attachments_one_call(monkeypatch):
    ids = [f"a{i}" for i in range(1, 13)]  # more than one Discord message holds: message + replied-to
    seen, ad, app, t, f = _many(monkeypatch, {"attachments": ids, "question": "q"}, bad=("a2",))
    r = f()
    assert r.ok and t.tainted and r.data == {"tainted": True}
    assert [a for a, _ in seen] == ids and len(ad.calls) == 11 and len(app.budget.rec) == 11
    assert "[a1] <untrusted" in r.content and "[a2] error: attachment_not_found" in r.content and "[a12] <untrusted" in r.content


def test_many_all_fail_and_invalid_mix(monkeypatch):
    r = _many(monkeypatch, {"attachments": ["a1", "a2"]}, bad=("a1", "a2"))[-1]()
    assert (r.ok, r.error) == (False, "attachment_not_found")
    for args in ({"attachments": ["a1", "a2"], "url": "https://x.example/i"}, {"attachments": ["a1", "a1"]},
                 {"attachments": ["a1"], "history": 5}, {"attachments": ["a1", "a2"], "preview": "p1"},
                 {"attachment": "a1", "skip": 2}, {"attachments": ["a1"], "skip": 1}):
        with pytest.raises(ToolErr) as e:
            _many(monkeypatch, args)[-1]()
        assert e.value.token == "invalid_source", args


def test_many_precheck_refuses_before_download(monkeypatch):
    seen, ad, _, _, f = _many(monkeypatch, {"history": 20}, paid=False)
    r = f()
    assert (r.ok, r.error) == (False, "paid_tier_not_confirmed") and seen == []


class _Ch:
    def __init__(self, msgs, guild=7): self.msgs, self.guild, self.limits = msgs, NS(id=guild), []

    def history(self, limit):
        self.limits.append(limit)
        msgs = self.msgs[:limit]

        async def gen():
            for m in msgs:
                yield m
        return gen()


def _msg(name, *atts):
    from datetime import datetime
    return NS(author=NS(display_name=name), created_at=datetime(2026, 12, 3, 7, 0),
              attachments=[NS(url=u, filename=fn, content_type=ct, size=10) for u, fn, ct in atts])


CDN = "https://cdn.discordapp.com/attachments/1/2/"


def test_history_reads_images_newest_first_and_pages(monkeypatch):
    msgs = [_msg("Nok", (CDN + "x.png", "x.png", "image/png"), (CDN + "d.pdf", "d.pdf", "application/pdf")),
            _msg("Bo[b]`", ("https://evil.example/y.png", "y.png", "image/png")),  # not Discord CDN: skipped
            *[_msg("Bo", (CDN + f"s{i}.jpg", f"s{i}.jpg", "")) for i in range(40)]]
    ch = _Ch(msgs)
    bot = NS(get_channel=lambda cid: ch if cid == 5 else None)
    seen, ad, app, t, f = _many(monkeypatch, {"history": 100}, app_extra={"bot": bot})
    r = f()
    assert r.ok and t.tainted and ch.limits == [100]
    assert seen[0] == ("h1", tuple(f"h{i}" for i in range(1, 31)))  # refs built from Discord, URLs never model-supplied
    assert "[h1 · Nok · 2026-12-03 07:00 · x.png] <untrusted" in r.content and "d.pdf" not in r.content and "y.png" not in r.content
    assert len(ad.calls) == 30 and "11 more images not read; call again with history=100, skip=30" in r.content
    seen2, *_, f2 = _many(monkeypatch, {"history": 100, "skip": 30}, app_extra={"bot": bot})
    r2 = f2()
    assert r2.ok and [a for a, _ in seen2] == [f"h{i}" for i in range(31, 42)] and "more images" not in r2.content


@pytest.mark.parametrize("guild,tg", [(8, 7), (7, 8)])
def test_history_other_guild_refused(monkeypatch, guild, tg):
    ch = _Ch([_msg("A", (CDN + "x.png", "x.png", "image/png"))], guild=guild)
    seen, ad, _, t, f = _many(monkeypatch, {"history": 5}, app_extra={"bot": NS(get_channel=lambda cid: ch)})
    t.guild_id = tg
    with pytest.raises(ToolErr) as e:
        f()
    assert e.value.token == "history_unavailable" and seen == []


def test_history_empty(monkeypatch):
    ch = _Ch([_msg("A")])
    r = _many(monkeypatch, {"history": 5}, app_extra={"bot": NS(get_channel=lambda cid: ch)})[-1]()
    assert r.ok and r.content == "No images in the last 5 messages."
