"""TASK-062 wave 2: analysis_security host side (lexical, fetch signals, RDAP, merged verdict) with fake fetch, plus real-sandbox child runs."""
import datetime
import json
import time
from pathlib import Path

import pytest

from core.interfaces import AttachmentRef
from core.tools_builtin import net, service
from tests.tools_builtin.test_tb_framework import DEV, P, mk, tctx
from tools.analysis.security import chat

URL = "https://login.example.com/x?y=1"
HTML = b"<form action='https://evil.test/p'><input type=password></form>"


@pytest.fixture
def S(tmp_path, monkeypatch):
    monkeypatch.setattr(service, "get_backend", lambda: object())
    svc, ctx = mk(tmp_path)
    t = tctx(P("dev1", DEV), urls={URL, "https://paypa1.com/", "https://x.example/"})
    st = {"main": {"ok": True, "status": 200, "final_url": URL, "content_type": "text/html", "bytes": len(HTML), "body": HTML,
                   "chain": [{"status": 200, "scheme": "https", "host": "login.example.com"}],
                   "cert": {"subject_cn": "login.example.com", "san": ["*.example.com"], "not_before": "Jan  1 00:00:00 2020 GMT",
                            "issuer_o": "CA"}},
          "rdap": {"ok": True, "bytes": 1, "body": json.dumps({"events": [{"eventAction": "registration", "eventDate": "2001-01-01T00:00:00Z"}]}).encode()},
          "calls": []}

    async def fake_fetch(url, root, **kw):
        st["calls"].append((url, kw))
        r = dict(st["rdap"] if url.startswith("https://rdap.org/") else st["main"])
        if r.get("ok"):
            Path(root, "dl", kw.get("out_name", "body")).write_bytes(r.pop("body"))
        return r

    monkeypatch.setattr(net, "fetch", fake_fetch)
    return svc, ctx, t, st


def go(S, **a):
    return S[0]._specs["analysis_security"].handler(S[2], a)


def test_lexical():
    sig = lambda h, c=(): {s[1]: s[0] for s in chat.lexical(h, list(c))}  # noqa: E731
    assert sig("paypa1.com") == {"lookalike_brand": "high"} and sig("g00gle.co.th") == {"lookalike_brand": "high"}
    assert sig("goggle.com") == {"lookalike_typo": "medium"} and sig("lime.com") == {}  # short brands: exact skeleton only
    assert sig("paypal.com") == {} and sig("www.bbc.co.uk") == {} and sig("mail.google.com") == {}
    s = sig("xn--pypal-4ve.com")
    assert s["punycode_label"] == "medium" and s["mixed_script"] == "high" and s["lookalike_brand"] == "high"
    assert sig("acmeshop.co.th") == {} and sig("acrneshop.co.th", ["acmeshop.co.th"]) == {"lookalike_brand": "high"}
    assert sig("acmeshop.co.th", ["acmeshop.co.th"]) == {}  # the company's own domain is not a lookalike of itself
    assert chat.registrable("a.b.example.co.th") == "example.co.th" and chat.registrable("a.b.example.com") == "example.com"


def test_domains_toml(tmp_path):
    f = tmp_path / "d.toml"
    ok = lambda s: (f.write_text(s), chat.load_domains(str(f)))[1]  # noqa: E731
    assert ok('domains = ["Acme.co.th."]') == (["acme.co.th"], [])
    for bad in ('domains = ["com"]', 'domains = ["co.th"]', 'domains = ["co.uk"]', 'domains = [1]', 'other = 1', 'dkim_selectors = "x"'):
        with pytest.raises(ValueError):
            ok(bad)
    d, sel = chat.load_domains()  # the shipped file
    assert d == ["labworkspace.net"] and "google" in sel  # owner domain (2026-12-03)


async def test_url_happy_path_and_signals(S, tmp_path, sbx):
    r = await go(S, url=URL)
    assert r.ok and 'source="security_report"' in r.content and "verdict: dangerous" in r.content
    assert "high credential_form_external" in r.content or "medium form_external_action" in r.content
    assert "domain_new" not in r.content and "registered: 2001-01-01" in r.content and "not proof" in r.content
    main, rd = S[3]["calls"]
    assert main[1]["extra"] == {"chain": True, "cert": True, "any_status": True} and main[1]["max_redirects"] == 5 and main[1]["max_bytes"] == 512 << 10
    assert rd[0] == "https://rdap.org/domain/example.com" and rd[1]["max_redirects"] == 3 and rd[1]["out_name"] == "rdap"
    assert main[1].get("urls") is None and S[2].urls == {URL, "https://paypa1.com/", "https://x.example/"}  # chain hosts never join tctx.urls
    assert S[2].tainted is True


async def test_new_domain_new_cert_san_mismatch_and_cross_domain(S, sbx):
    now = datetime.datetime.now(datetime.timezone.utc)
    S[3]["rdap"]["body"] = json.dumps({"events": [{"eventAction": "registration", "eventDate": (now - datetime.timedelta(days=5)).isoformat()}]}).encode()
    S[3]["main"].update(body=b"<p>hi</p>", bytes=9, chain=[{"status": 302, "scheme": "https", "host": "login.example.com"},
                                                            {"status": 302, "scheme": "https", "host": "a.test"},
                                                            {"status": 302, "scheme": "https", "host": "b.test"},
                                                            {"status": 200, "scheme": "https", "host": "c.test"}],
                        cert={"subject_cn": "other.test", "san": ["other.test"], "not_before": time.strftime("%b %e %H:%M:%S %Y GMT", time.gmtime()),
                              "issuer_o": "CA"})
    out = (await go(S, url=URL)).content
    for rule in ("medium domain_new age_days=5", "medium cert_new", "high cert_san_mismatch", "medium redirect_cross_domain"):
        assert rule in out
    assert "verdict: dangerous" in out


async def test_provenance_lexical_and_fetch_failures(S):
    assert (await go(S, url="https://evil.example/")).error == "url_not_in_chat"
    assert (await go(S)).error == "invalid_source" and (await go(S, url=URL, attachment="a1")).error == "invalid_source"
    S[3]["main"] = {"ok": False, "error": "tls_error"}
    S[3]["rdap"] = {"ok": False, "error": "http_error:404"}
    r = await go(S, url="https://paypa1.com/")
    assert r.ok and "high lookalike_brand" in r.content and "medium fetch_failed tls_error" in r.content and "rdap_unavailable" in r.content
    assert "verdict: dangerous" in r.content
    assert S[1].log.ev("tools.security")[-1][2] == {"tool": "analysis_security", "check": "url", "findings_n": 3, "error": None}
    r = await go(S, url="https://x.example/")
    assert r.ok and "verdict: suspicious" in r.content  # only a tls error and info


async def test_clean_page_no_signals(S, sbx):
    S[3]["main"].update(body=b"<p>hello</p>", bytes=12)
    r = await go(S, url=URL, max_chars=1000)
    assert "verdict: no_signals" in r.content


async def test_attachment_real_child(S, sbx):
    S[2].attachments = (AttachmentRef("a1", "invoice.pdf.exe", "x/y", 4, "https://cdn.discordapp.com/attachments/1/2/f"),)
    S[3]["main"] = {"ok": True, "bytes": 4, "body": b"MZ\x90\x00"}
    r = await go(S, attachment="a1")
    assert "verdict: dangerous" in r.content and "double_extension" in r.content and "file_type: mz" in r.content
    assert (await go(S, attachment="a2")).error == "attachment_not_found"
    assert S[1].log.ev("tools.security")[-1][2]["check"] == "attachment"
    assert "invoice" not in str(S[1].log.recs)
