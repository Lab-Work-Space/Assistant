import asyncio
from types import SimpleNamespace as NS

import pytest

from core.interfaces import ProviderError
from core.tools_builtin.service import BuiltinTools, ToolErr
from tools.analysis.image import tool

PNG = b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR\0\0\0\x0a\0\0\0\x0a" + b"0" * 10  # valid 10x10 IHDR: normalise passes small PNGs through


class Budget:
    def __init__(self, lv="ok"): self.lv, self.rec = lv, []
    async def level(self, a): return self.lv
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


def go(args, svc=None, ad=None, lv="ok", paid=True, model="google/gm"):
    svc, ad = svc or Svc(), ad or Ad()
    app = NS(budget=Budget(lv), config=NS(default_cheap_model=model, gemini_paid_tier_confirmed=paid), providers={"google": ad})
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


@pytest.mark.parametrize("kw,tok", [({"lv": "exhausted"}, "budget_exhausted"), ({"paid": False}, "paid_tier_not_confirmed"),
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
    _, ad, _, _, f, seen = go_pv(monkeypatch, {"preview": "p1"}, lv="exhausted")
    assert f().error == "budget_exhausted" and seen == [] and ad.calls == []


def test_schema_preview_pattern():
    import re
    pat = tool.SPEC["parameters"]["properties"]["preview"]["pattern"]
    assert re.fullmatch(pat, "p3") and not re.fullmatch(pat, "p4") and tool.SPEC["timeout_s"] == 100
