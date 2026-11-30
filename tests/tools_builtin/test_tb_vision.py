import base64
from types import SimpleNamespace as NS

import pytest

from core.interfaces import ProviderError
from core.provider.google.adapter import GoogleAdapter
from core.tools_builtin import imgconv, vision

PNG = b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR\0\0\0\x0a\0\0\0\x0a" + b"0" * 10  # valid 10x10 IHDR: normalise passes small PNGs through


class Budget:
    def __init__(self, level="ok"):
        self.lv, self.rec = level, []

    async def level(self, aid):
        return self.lv

    async def record(self, *a, **k):
        self.rec.append((a, k))


class Ad:
    def __init__(self, text="a cat", err=None):
        self.text, self.err, self.calls = text, err, []

    async def describe_image(self, **kw):
        self.calls.append(kw)
        if self.err:
            raise self.err
        return self.text, NS(input_tokens=7, output_tokens=3)


def env(ad=None, level="ok", paid=True, model="google/gm"):
    cfg = NS(default_cheap_model=model, gemini_paid_tier_confirmed=paid)
    return NS(budget=Budget(level), config=cfg, providers={"google": ad} if ad else {})


def tctx():
    return NS(agent=NS(id="p1"), run_id="r1", tainted=False)


def test_sniff():
    assert vision.sniff(PNG) == "image/png" and vision.sniff(b"\xff\xd8\xff\xe0") == "image/jpeg"
    assert vision.sniff(b"RIFF\0\0\0\0WEBPx") == "image/webp" and vision.sniff(b"\0\0\0\x18ftypheic") == "image/heic"
    assert vision.sniff(b"\0\0\0\0") is None and vision.sniff(b"<svg") is None  # GIF/BMP/TIFF sniffing lives in test_imgconv


async def test_describe_ok_records_vision_and_taints():
    ad, e, t = Ad(), None, tctx()
    e = env(ad)
    r = await vision.describe(e, t, PNG, "what?")
    assert r.ok and "<untrusted" in r.content and 'source="image_text"' in r.content and t.tainted and r.data["tainted"]
    assert ad.calls[0]["mime"] == "image/png" and ad.calls[0]["model"] == "gm"
    assert ad.calls[0]["prompt"] == vision.PROMPT + "what?" and ad.calls[0]["timeout_s"] == 40.0
    (a, k), = e.budget.rec
    assert a[:2] == ("p1", "google") and a[4] == "vision" and k == {"ref": "r1"}


async def test_paid_tier_refused_before_any_call():
    ad = Ad()
    r = await vision.describe(env(ad, paid=False), tctx(), PNG)
    assert r.error == "paid_tier_not_confirmed" and not ad.calls


@pytest.mark.parametrize("kw,tok", [(dict(level="stop"), "budget_exhausted"), (dict(level="fallback"), "budget_exhausted"),
                                    (dict(model="nope/x"), "vision_unavailable"), (dict(ad=None), "vision_unavailable")])
async def test_refusals(kw, tok):
    a = dict(ad=Ad()); a.update(kw)
    r = await vision.describe(env(**a), tctx(), PNG)
    assert r.error == tok


async def test_bad_type_failed_blocked():
    e = env(Ad())
    assert (await vision.describe(e, tctx(), b"\0\0\0\0")).error == "image_type" and not e.budget.rec
    e = env(Ad(err=ProviderError("timeout")))
    assert (await vision.describe(e, tctx(), PNG)).error == "vision_failed" and not e.budget.rec  # nothing billed
    e, t = env(Ad(text="  ")), tctx()
    assert (await vision.describe(e, t, PNG)).error == "vision_blocked" and len(e.budget.rec) == 1 and not t.tainted


async def test_google_adapter_describe_image_shape():
    calls = []

    class Models:
        async def generate_content(self, model, contents, config):
            calls.append((model, contents, config))
            return NS(text="x", usage_metadata=NS(prompt_token_count=5, candidates_token_count=2, thoughts_token_count=0,
                                                  response_token_count=None))
    a = GoogleAdapter(client=NS(aio=NS(models=Models())))
    text, u = await a.describe_image(model="m", image=PNG, mime="image/png", prompt="p", timeout_s=5)
    assert text == "x" and u.input_tokens == 5 and calls[0][0] == "m" and calls[0][1][0] == "p"
    assert calls[0][1][1].inline_data.mime_type == "image/png" and calls[0][1][1].inline_data.data == PNG


async def test_unconfirmed_gemini_falls_back_to_anthropic():
    g, an = Ad(), Ad("claude text")
    e = env(g, paid=False)
    e.providers["anthropic"] = an
    t = tctx()
    r = await vision.describe(e, t, PNG)
    assert r.ok and "claude text" in r.content and not g.calls and t.tainted
    assert an.calls[0]["model"] == "claude-sonnet-5-5"
    (a, k), = e.budget.rec
    assert a[:3] == ("p1", "anthropic", "claude-sonnet-5-5") and a[4] == "vision"
    e = env(g, paid=True)
    e.providers["anthropic"] = an
    await vision.describe(e, tctx(), PNG)
    assert len(g.calls) == 1 and len(an.calls) == 1  # confirmed -> Gemini


async def test_anthropic_only_and_refusals(monkeypatch):
    e = env(None, model="google/gm")
    e.providers["anthropic"] = an = Ad()
    assert (await vision.describe(e, tctx(), PNG)).ok and len(an.calls) == 1
    r = await vision.describe(e, tctx(), b"\0\0\0\x18ftypheic")  # OQ-5: HEIC/AVIF refused with a hint (sips is black under the sandbox)
    assert r.error == "image_type" and "JPEG or PNG" in r.content and len(an.calls) == 1
    seen = []

    async def fake_norm(image, log=None):  # oversize/GIF go through normalise; the provider gets its output
        seen.append(len(image))
        return b"\xff\xd8\xff\xe0small", "image/jpeg"
    monkeypatch.setattr(vision.imgconv, "normalise", fake_norm)
    assert (await vision.describe(e, tctx(), PNG + b"0" * imgconv.MAX_OUT)).ok
    assert seen == [len(PNG) + imgconv.MAX_OUT] and an.calls[-1]["mime"] == "image/jpeg" and an.calls[-1]["image"].endswith(b"small")
    monkeypatch.undo()
    assert (await vision.describe(env(None), tctx(), PNG)).error == "vision_unavailable"


async def test_anthropic_adapter_describe_image_shape():
    from core.provider.anthropic.adapter import AnthropicAdapter
    calls = []

    class Msgs:
        async def create(self, **kw):
            calls.append(kw)
            return NS(content=[NS(type="text", text="hi")], usage=NS(input_tokens=9, output_tokens=2))
    a = AnthropicAdapter(client=NS(messages=Msgs()))
    text, u = await a.describe_image(model="m", image=PNG, mime="image/png", prompt="p", timeout_s=5)
    c = calls[0]
    assert text == "hi" and (u.input_tokens, u.output_tokens) == (9, 2) and c["timeout"] == 5
    img, txt = c["messages"][0]["content"]
    assert img["type"] == "image" and img["source"]["type"] == "base64" and img["source"]["media_type"] == "image/png"
    assert base64.b64decode(img["source"]["data"]) == PNG and txt == {"type": "text", "text": "p"}


@pytest.mark.parametrize("code,fell_back", [("rate_limited", True), ("unavailable", True), ("timeout", True), ("auth", False)])
async def test_confirmed_gemini_quota_falls_back_to_claude(code, fell_back):
    # live smoke: paid-tier Gemini answered rate_limited; retry once on Claude, billed as anthropic
    g, an = Ad(err=ProviderError(code)), Ad("claude text")
    e = env(g, paid=True)
    e.providers["anthropic"] = an
    r = await vision.describe(e, tctx(), PNG)
    assert len(g.calls) == 1 and len(an.calls) == (1 if fell_back else 0)
    if fell_back:
        assert r.ok and "claude text" in r.content
        (a, k), = e.budget.rec
        assert a[1:3] == ("anthropic", "claude-sonnet-5-5")
    else:
        assert (r.ok, r.error) == (False, "vision_failed") and not e.budget.rec



HEIC = b"\0\0\0\x18ftypheic" + b"0" * 40


async def test_heic_goes_straight_to_gemini_and_never_to_claude():
    g, an = Ad("g text"), Ad("claude text")
    e = env(g, paid=True)
    e.providers["anthropic"] = an
    r = await vision.describe(e, tctx(), HEIC)
    assert r.ok and g.calls[0]["mime"] == "image/heic" and g.calls[0]["image"] == HEIC and not an.calls
    g2 = Ad(err=ProviderError("rate_limited"))
    e = env(g2, paid=True)
    e.providers["anthropic"] = an
    r = await vision.describe(e, tctx(), HEIC)
    assert (r.ok, r.error) == (False, "vision_failed") and "JPEG or PNG" in r.content and not an.calls
    e = env(None)  # Claude only: refused with the hint, nothing sent
    e.providers["anthropic"] = an
    r = await vision.describe(e, tctx(), HEIC)
    assert r.error == "image_type" and "JPEG or PNG" in r.content and not an.calls



async def test_deadline_skips_claude_retry():
    import time as _t
    g, an = Ad(err=ProviderError("rate_limited")), Ad("claude text")
    e = env(g, paid=True)
    e.providers["anthropic"] = an
    r = await vision.describe(e, tctx(), PNG, deadline=_t.monotonic() + 10)
    assert r.error == "vision_failed" and not an.calls and not e.budget.rec
    r = await vision.describe(e, tctx(), PNG, deadline=_t.monotonic() + 100)
    assert r.ok and len(an.calls) == 1
