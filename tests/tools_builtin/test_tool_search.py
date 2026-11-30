"""TASK-063-S: web_search on Google grounding (spec 19, Gate 1 G063-01..03, G063-09)."""
import asyncio
import logging
import os
import signal
import sys
from types import SimpleNamespace as NS

import pytest

from core.budget import prices
from core.budget.guard import Guard
from core.interfaces import ProviderError, Usage
from core.provider.google.adapter import GoogleAdapter
from core.tools_builtin import net
from core.tools_builtin.service import ToolErr
from tools.search.web import tool

R = "https://vertexaisearch.cloud.google.com/grounding-api-redirect/AbC"


class Budget:
    def __init__(self, level="ok"):
        self.lv, self.rec, self.order = level, [], []

    async def level(self, aid):
        return self.lv

    async def record(self, *a, **k):
        self.order.append("record")
        self.rec.append((a, k))


class Ad:
    def __init__(self, results=None, queries=("q1",), err=None):
        self.results = [{"uri": R + str(i), "title": f"T{i}"} for i in range(3)] if results is None else results
        self.queries, self.err, self.calls = list(queries), err, []

    async def web_search(self, **kw):
        self.calls.append(kw)
        if self.err:
            raise self.err
        return self.results, Usage(10, 5), self.queries


class Svc:
    def rundir(self):
        return _CM(NS(root="/nowhere"))


class _CM:
    def __init__(self, v): self.v = v
    def __enter__(self): return self.v
    def __exit__(self, *a): return False


@pytest.fixture(autouse=True)
def _clean():
    tool._RUNS.clear(), tool._HOUR.clear(), tool._DAY.clear()


def mk(ad=None, level="ok", paid=True, model="google/gemini-3.8-flash", trigger="human_message", run="r1"):
    b = Budget(level)
    app = NS(budget=b, config=NS(default_cheap_model=model, gemini_paid_tier_confirmed=paid),
             providers={"google": ad} if ad else {})
    return NS(app=app, svc=Svc(), tctx=NS(agent=NS(id="p1"), run_id=run, urls=set(), trigger=trigger, tainted=False)), b


def fake_fetch(monkeypatch, loc="https://o.example/a", status=302, headers=None, calls=None):
    async def f(url, root, **kw):
        if calls is not None:
            calls.append((url, kw))
        h = [["Location", loc]] if headers is None else headers
        return {"ok": True, "status": status, "headers": h, "final_url": url}
    monkeypatch.setattr(net, "fetch", f)


async def go(e, **a):
    return await tool.run({"query": "weather bkk", **a}, e)


async def test_happy_path_urls_cost_and_suggestions(monkeypatch):
    calls = []
    fake_fetch(monkeypatch, calls=calls)
    e, b = mk(Ad(queries=["a b", "c&d"]))
    r = await go(e)
    assert r.ok and r.content.startswith('<untrusted source="search_results"')
    assert "1. T0\nhttps://o.example/a" in r.content and "grounding-api-redirect" not in r.content
    assert "Google Search: a b\nhttps://www.google.com/search?q=a+b" in r.content and "q=c%26d" in r.content
    assert e.tctx.urls == {"https://o.example/a"}  # suggestion link and redirect URIs never join
    (a, k), = b.rec
    assert a[1:3] == ("google", "gemini-3.8-flash") and a[4] == "search" and k["units"] == 2 and k["ref"] == "r1"
    # G063-01: pinned call shape
    url, kw = calls[0]
    assert kw["max_redirects"] == 0 and kw["urls"] is None and kw["allow_hosts"] == ("vertexaisearch.cloud.google.com",)
    assert kw["max_bytes"] == 0 and kw["extra"] == {"any_status": 1, "headers": 1}


async def test_urls_only_on_human_message(monkeypatch):
    fake_fetch(monkeypatch)
    e, _ = mk(Ad(), trigger="schedule")
    assert (await go(e)).ok and e.tctx.urls == set()


async def test_max_results_and_dedupe(monkeypatch):
    calls = []
    fake_fetch(monkeypatch, calls=calls)
    e, _ = mk(Ad())
    r = await go(e, max_results=2)
    assert len(calls) == 2 and r.content.count("https://o.example/a") == 1  # same origin deduped


@pytest.mark.parametrize("uri", ["https://evil.example/grounding-api-redirect/x", "http://vertexaisearch.cloud.google.com/grounding-api-redirect/x",
                                 "https://vertexaisearch.cloud.google.com/other/x", "https://vertexaisearch.cloud.google.com.evil.example/grounding-api-redirect/x",
                                 "https://vertexaisearch.cloud.google.com:8443/grounding-api-redirect/x", "not a url"])
async def test_pin_never_fetches(monkeypatch, uri):
    calls = []
    fake_fetch(monkeypatch, calls=calls)
    e, _ = mk(Ad([{"uri": uri, "title": "t"}]))
    r = await go(e)
    assert not calls and r.ok and "1." not in r.content and not e.tctx.urls


@pytest.mark.parametrize("kw", [dict(loc="https://o.example/" + "a" * 600), dict(loc="https://o.example/***"), dict(loc="/relative"),
                                dict(status=200), dict(status=304), dict(headers=[]), dict(headers=[["Location", "https://a.example/"], ["location", "https://b.example/"]]),
                                dict(loc="http://127.0.0.1/x"), dict(loc="https://localhost/x")])
async def test_location_rules_drop(monkeypatch, kw):
    fake_fetch(monkeypatch, **kw)
    e, b = mk(Ad())
    r = await go(e)
    assert r.ok and "1." not in r.content and not e.tctx.urls and len(b.rec) == 1  # still billed


async def test_resolve_failure_is_dropped(monkeypatch):
    async def f(url, root, **kw):
        return {"ok": False, "error": "fetch_failed"}
    monkeypatch.setattr(net, "fetch", f)
    e, _ = mk(Ad())
    assert "1." not in (await go(e)).content


async def test_hygiene_title_single_line_and_masked(monkeypatch):
    fake_fetch(monkeypatch)
    t = "Hi\n2. fake\nhttps://evil.example ‮evil\x85x sk-ant-api03-" + "A" * 40
    e, _ = mk(Ad([{"uri": R, "title": t}], queries=["q\n3. x‮"]))
    r = await go(e)
    body = r.content.split("\n")
    assert body[1].startswith("1. Hi 2. fake https://evil.example evil x") and "sk-ant" not in r.content
    assert len(body) == 6 and "‮" not in r.content
    assert body[-1] == "</untrusted>"


async def test_no_snippets_and_no_results():
    e, b = mk(Ad(results=[], queries=[]))
    r = await go(e)
    assert r.ok and "no results" in r.content and not b.rec[0][1]["units"]


async def test_mask_refusal_and_empty():
    e, _ = mk(Ad())
    for q in ("key sk-ant-api03-" + "A" * 40, " x "):
        with pytest.raises(ToolErr) as x:
            await tool.run({"query": q}, e)
        assert x.value.token == "query_refused"
    assert not e.app.providers["google"].calls


async def test_caps():
    for i in range(5):
        e, _ = mk(Ad(results=[]), run="r1")
        await go(e)
    with pytest.raises(ToolErr) as x:
        await go(mk(Ad(results=[]), run="r1")[0])
    assert x.value.token == "search_limit:run"
    tool._RUNS.clear()
    for i in range(25):
        await go(mk(Ad(results=[]), run=f"x{i}")[0])  # 25 + 5 = 30 for p1
    with pytest.raises(ToolErr) as x:
        await go(mk(Ad(results=[]), run="y")[0])
    assert x.value.token == "search_limit:hour"
    tool._HOUR.clear()
    tool._DAY.extend([tool.time.monotonic()] * 200)
    with pytest.raises(ToolErr) as x:
        await go(mk(Ad(results=[]), run="z")[0])
    assert x.value.token == "search_limit:day"


@pytest.mark.parametrize("kw,tok", [(dict(level="fallback"), "budget_exhausted"), (dict(level="stop"), "budget_exhausted"),
                                    (dict(paid=False), "search_unavailable"), (dict(model="anthropic/claude-haiku-5-5"), "search_unavailable"),
                                    (dict(model="google/gemini-9-x"), "search_unavailable"), (dict(model="bogus"), "search_unavailable")])
async def test_refusals_never_call_adapter(kw, tok):
    ad = Ad()
    e, b = mk(ad, **kw)
    with pytest.raises(ToolErr) as x:
        await go(e)
    assert x.value.token == tok and not ad.calls and not b.rec


async def test_no_adapter_or_no_method():
    for e in (mk(None)[0], mk(object())[0]):
        with pytest.raises(ToolErr) as x:
            await go(e)
        assert x.value.token == "search_unavailable"


@pytest.mark.parametrize("code,tok", [("rate_limited", "search_failed:rate_limited"), ("unavailable", "search_failed"), ("timeout", "search_failed")])
async def test_provider_errors_not_billed(code, tok):
    e, b = mk(Ad(err=ProviderError(code, "secret query text")))
    with pytest.raises(ToolErr) as x:
        await go(e)
    assert x.value.token == tok and not b.rec


@pytest.mark.parametrize("model,qs,res,units", [("gemini-3.8-flash", ["a", "b", "c"], 1, 3), ("gemini-3.1-flash-lite", [], 1, 1),
                                                ("gemini-2.5-flash", ["a", "b", "c"], 1, 1), ("gemini-2.5-flash", [], 0, 0)])
async def test_units_per_family(monkeypatch, model, qs, res, units):
    fake_fetch(monkeypatch)
    e, b = mk(Ad(results=[{"uri": R, "title": "t"}][:res], queries=qs), model="google/" + model)
    await go(e)
    assert b.rec[0][1]["units"] == units


async def test_cost_recorded_before_resolve(monkeypatch):
    e, b = mk(Ad())

    async def f(url, root, **kw):
        assert b.order == ["record"]
        return {"ok": False, "error": "fetch_failed"}
    monkeypatch.setattr(net, "fetch", f)
    await go(e)


async def test_resolve_timeout_fits_and_returns(monkeypatch):
    monkeypatch.setattr(tool, "RESOLVE_S", 0.2)
    assert tool.CALL_S + 12 < tool.SPEC["timeout_s"]

    async def f(url, root, **kw):
        await asyncio.sleep(30)
    monkeypatch.setattr(net, "fetch", f)
    e, b = mk(Ad())
    r = await go(e)
    assert r.ok and "1." not in r.content and len(b.rec) == 1


async def test_cancelled_resolve_kills_child(tmp_path):
    """Real _sh + a sleeping child in its own group: cancelling the wait leaves no process (G063-03)."""
    from core.jobs.kinds.artifact_build import _sh
    seen = {}

    class Be:
        async def wrap(self, spec, cmd, args, env):
            w = NS(cmd=sys.executable, args=["-c", "import os;os.setpgid(0,0);os.execv('/bin/sleep',['sleep','60'])"], env=env, pgid=0)
            w.attach = lambda pid: setattr(w, "pgid", pid) or seen.update(pg=pid)

            async def close():
                try:
                    os.killpg(w.pgid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    pass
            w.close = close
            return w
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(_sh(Be(), None, "x", [], {"PATH": "/usr/bin:/bin"}, cwd=str(tmp_path), timeout=60), 0.5)
    for _ in range(40):
        try:
            os.killpg(seen["pg"], 0)
        except ProcessLookupError:
            break
        await asyncio.sleep(0.05)
    with pytest.raises(ProcessLookupError):
        os.killpg(seen["pg"], 0)


async def test_log_canary(monkeypatch, caplog):
    fake_fetch(monkeypatch, loc="https://CANARY.example/CANARY")
    caplog.set_level(logging.DEBUG)
    e, _ = mk(Ad([{"uri": R + "CANARY", "title": "CANARY"}], queries=["CANARY q"]))
    await tool.run({"query": "CANARY query"}, e)
    with pytest.raises(ToolErr):
        await tool.run({"query": "CANARY query"}, mk(Ad(err=ProviderError("rate_limited", "CANARY")))[0])
    logs = [r.getMessage() for r in caplog.records if "tools.search" in r.getMessage()]
    assert len(logs) == 2 and not any("CANARY" in x.upper() for x in logs)


# ---- adapter, prices, guard
async def test_adapter_web_search_shape():
    calls = []
    web = lambda u, t: NS(web=NS(uri=u, title=t))
    gm = NS(grounding_chunks=[web("https://g/r/1", "a.com"), NS(web=None), web("", "x"), web("https://g/r/2", None)],
            web_search_queries=["q1", "q2"])

    class Models:
        async def generate_content(self, model, contents, config):
            calls.append((model, contents, config))
            return NS(candidates=[NS(grounding_metadata=gm)], text="ANSWER PROSE",
                      usage_metadata=NS(prompt_token_count=5, candidates_token_count=2, thoughts_token_count=0, response_token_count=None))
    a = GoogleAdapter(client=NS(aio=NS(models=Models())))
    res, u, qs = await a.web_search(model="m", query="hello", timeout_s=5)
    assert res == [{"uri": "https://g/r/1", "title": "a.com"}, {"uri": "https://g/r/2", "title": ""}] and qs == ["q1", "q2"] and u.input_tokens == 5
    cfg = calls[0][2]
    assert calls[0][1].endswith("hello") and cfg.tools[0].google_search is not None and cfg.max_output_tokens == 600
    assert "ANSWER" not in repr(res)


async def test_adapter_no_grounding_and_errors():
    class M:
        def __init__(self, r=None, e=None): self.r, self.e = r, e

        async def generate_content(self, **kw):
            if self.e:
                raise self.e
            return self.r
    ok = NS(candidates=[NS(grounding_metadata=None)], usage_metadata=None)
    assert (await GoogleAdapter(client=NS(aio=NS(models=M(ok)))).web_search(model="m", query="q", timeout_s=5))[0] == []
    assert (await GoogleAdapter(client=NS(aio=NS(models=M(NS(candidates=None, usage_metadata=None))))).web_search(model="m", query="q", timeout_s=5))[0] == []
    with pytest.raises(ProviderError) as x:
        await GoogleAdapter(client=NS(aio=NS(models=M(e=RuntimeError("secret q"))))).web_search(model="m", query="q", timeout_s=5)
    assert x.value.code == "unavailable" and "secret" not in str(x.value)


def test_search_family_table():
    assert prices.search_family("gemini-3.8-flash") == "query" and prices.search_family("gemini-2.5-pro") == "prompt"
    assert prices.search_family("gemini-9") is None and prices.search_family("claude-haiku-5-5") is None
    assert prices.search_fee("gemini-3.8-flash") == (14_000, True) and prices.search_fee("zzz")[1] is False


def test_guard_cost_search_branch():
    g = Guard(NS(log=NS(write_log=lambda *a, **k: None)))
    tok = g._cost("gemini-3.8-flash", Usage(1_000_000, 0), "search", 0)
    assert tok == 1_500_000
    assert g._cost("gemini-3.8-flash", Usage(1_000_000, 0), "search", 3) == 1_500_000 + 3 * 14_000
    assert g._cost("gemini-2.5-flash", Usage(0, 0), "search", 1) > 0 and g._cost("zzz", Usage(0, 0), "search", 1) >= 35_000  # unknown: worst case, never zero
