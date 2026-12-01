"""TASK-074: the real Gateway + McpHost + mcp/search/server.py child (unwrapped) against a fake SearXNG.
Gate 1 G1T074-01 ("*" means read), -02 (result URL hook), -03 (query refusal), -09 (marker), -10 (down/slow)."""
import dataclasses
import json

import pytest

from core.agents.engine import untainted
from core.interfaces import ToolCall, ToolContext
from core.mcp import policy as P
from core.mcp.gateway import ALIASES, MAX_JOIN_URLS, PREFIX, Gateway
from tests.test_mcp_gateway import PS, REG, ENV, call, handle, make_env, tctx
from tests.test_mcp_search_server import Fake, item


@pytest.fixture
def fakes():
    made = []

    def make(**kw):
        f = Fake(**kw)
        made.append(f)
        return f
    yield make
    for f in made:
        f.close()


@pytest.fixture
async def senv(tmp_path, db, fakes):
    f = fakes(body={"results": [item(1), item(2)]})
    e = await make_env(tmp_path, db, search_url=f.url)
    e.fake = f
    yield e
    await e.host.stop()


def body(res):
    assert res.content.startswith(PREFIX.format("search") + "\n")
    return json.loads(res.content.split("\n", 1)[1])


def ctx_with(pid, trigger="human_message", run="r1"):
    return ToolContext(PS[pid], run, None, 5, None, trigger, None, None, "cli")


async def search_via_handle(e, pid="tek", ctx=None, query="python news", **kw):
    return await e.gw.handle(ctx or tctx(PS[pid]), "search", "web_search", {"query": query, **kw})


# ---- G1T074-01 role and "*"
async def test_every_persona_is_offered_search_and_can_call(senv):
    for pid in ("praw", "tek", "qin", "phupha", "mali"):  # not heads, wrong dept, Praw: all allowed
        res = await call(senv, pid, "search", "web_search", {"query": "hello world"}, run=f"r-{pid}")
        assert res.ok, (pid, res.error)
        assert body(res)["results"][0]["title"] == "T1"
    assert not any(await senv.gw.offer_service(PS["qin"], "github"))  # non-head: still no github


async def test_disabled_persona_refused(senv):
    senv.disabled.add("qin")
    assert await senv.gw.offer_service(PS["qin"], "search") == []
    r = await search_via_handle(senv, "qin")
    assert r.error == "mcp_refused:not_allowed"


async def test_star_on_github_refused_for_non_head(senv):
    acc = {**P.parse_access({"services": {"github": {"depts": ["*"]}}}).services}
    gw = Gateway(senv.ctx, senv.host, senv.gw.policies, P.Access("acme", acc, {}), environ=ENV)
    assert not await gw.role_ok(PS["qin"], "github") and not await gw.role_ok(PS["tek"], "github")  # github has writes
    r = await gw.handle(tctx(PS["qin"]), "github", "read_echo", {})
    assert r.error == "mcp_refused:not_allowed"
    assert not await gw.code_role_ok(PS["tek"], "github")  # CodeService ignores "*"


async def test_star_with_empty_or_raised_policy_refused(senv):
    gw = senv.gw
    tp = gw.policies["search"]["web_search"]
    rule = {"arg": "query", "op": "contains", "val": "x", "cls": "write"}
    gw.policies["search"]["web_search"] = dataclasses.replace(tp, rules=(rule,))
    assert not await gw.role_ok(PS["qin"], "search")  # a raise rule makes "*" unsafe
    gw.policies["search"]["web_search"] = dataclasses.replace(tp, dispatch={"arg": "query", "map": {"a": "read"}})
    assert not await gw.role_ok(PS["qin"], "search")
    gw.policies["search"]["web_search"] = dataclasses.replace(tp, cls="write")
    assert not await gw.role_ok(PS["qin"], "search")
    gw.policies["search"] = {}
    assert not await gw.role_ok(PS["qin"], "search")
    assert await gw.role_ok(PS["praw"], "search")  # Praw is allowed by id either way; the call-time class check still applies


async def test_call_time_class_must_be_read_under_star(senv):
    gw = senv.gw
    tp = gw.policies["search"]["web_search"]
    raised = dataclasses.replace(tp, rules=({"arg": "query", "op": "contains", "val": "danger", "cls": "write"},))
    gw.policies["search"]["web_search"] = raised
    gw.host.active = lambda svc, _o=gw.host.active: {**_o(svc), "web_search": raised} if svc == "search" else _o(svc)
    gw._star_safe = lambda svc: True  # simulate a role_ok slip: handle() must still refuse
    r = await search_via_handle(senv, "qin", query="danger zone")
    assert r.error == "mcp_refused:not_allowed" and senv.fake.paths == []


async def test_mcp_use_and_aliases_and_taint(senv):
    ctx = tctx(PS["qin"], offered=[])
    ctx.offered = []
    senv.gw.use_spec()
    r = await senv.gw.use(ctx, "search")
    assert r.ok and "mcp_search_web_search" in r.content
    assert ALIASES["search"] == ("search", "ค้นหา", "ค้นเว็บ", "เสิร์ช")  # broad list kept by owner choice (G1T074-04)
    assert any(s.name == "mcp_search_web_search" for s in await senv.gw.initial(PS["qin"], "ช่วยค้นหาไฟล์ในงาน"))
    assert not untainted("mcp_search_web_search")


# ---- G1T074-03 query egress
@pytest.mark.parametrize("q", ["token ghp_" + "a1B2" * 9, "ghp_" + "a1B2" * 5 + "​" + "a1B2" * 4,
                               "ｇｈｐ＿" + "a1B2" * 9, "ｇhp_" + "a1B2" * 9, "x‮y", "line\nbreak", "tab\there",
                               "key sk-ant-api03-" + "Ab1" * 12, "Authorization: Bearer abcdefghijklmnop1234"])
async def test_secret_shaped_or_hidden_queries_refused(senv, q):
    r = await search_via_handle(senv, "qin", query=q)
    assert r.error == "mcp_refused:query_refused" and senv.fake.paths == []
    dump = json.dumps([str(x) for x in senv.log.rows]) + json.dumps([dict(x) for x in await senv.db.fetch("SELECT * FROM audit_log")], default=str)
    assert q not in dump and "a1B2a1B2" not in dump  # args hash only


async def test_configured_hostinger_token_refused_while_hostinger_stopped(senv, tmp_path, db):
    token = "H0stinger-Secret-Token-9876"
    Gateway(senv.ctx, senv.host, senv.gw.policies, senv.gw.access, environ={**ENV, "MCP_HOSTINGER_API_TOKEN": token})
    r = await search_via_handle(senv, "qin", query=f"what is {token}")
    assert r.error == "mcp_refused:query_refused" and senv.fake.paths == []
    assert (await search_via_handle(senv, "qin", query="what is python")).ok


# ---- G1T074-09 marker query never logged
async def test_marker_query_is_in_no_log_or_audit_row(senv):
    marker = "zqxmarker7731plain"
    r = await search_via_handle(senv, "qin", query=f"{marker} news")
    assert r.ok and marker in senv.fake.paths[0]  # it reached the engine, as designed
    r2 = await search_via_handle(senv, "qin", query="a​b " + marker)  # refused path
    assert r2.error == "mcp_refused:query_refused"
    dump = json.dumps([str(x) for x in senv.log.rows]) + json.dumps([dict(x) for x in await senv.db.fetch("SELECT * FROM audit_log")], default=str)
    assert marker not in dump
    assert any(x[0] == "mcp.call" and x[2].get("status") == "ok" and x[2].get("service") == "search" for x in senv.log.rows)


# ---- G1T074-02 result hook
VECTORS = ["http://127.0.0.1:8888/", "http://localhost:8888/", "http://[::1]/", "http://2130706433/", "http://169.254.169.254/",
           "http://printer.local/", "http://intranet/", "https://ok.example:8443/"]


async def test_urls_join_only_for_human_message_and_bad_ones_never(senv):
    senv.fake.body = {"results": [item(i, url=u) for i, u in enumerate(VECTORS)] + [item(9)]}
    ctx = ctx_with("qin")
    r = await search_via_handle(senv, "qin", ctx=ctx, max_results=10)
    assert r.ok and len(body(r)["results"]) == 9
    assert ctx.urls == {"https://e9.example/p"}


async def test_snippet_urls_never_join_and_secrets_masked(senv):
    senv.fake.body = {"results": [item(1, content='see https://evil.example/x Bearer abc"} and ghp_' + "a1B2" * 9, title="https://t.example/")]}
    ctx = ctx_with("qin")
    r = await search_via_handle(senv, "qin", ctx=ctx)
    assert r.ok and ctx.urls == {"https://e1.example/p"}  # the Bearer text did not stop the join
    assert "ghp_" not in r.content and "a1B2a1B2a1B2" not in r.content and json.loads(r.content.split("\n", 1)[1])


async def test_task_assigned_and_artifact_join_nothing(senv):
    c1 = ctx_with("qin", "task_assigned")
    assert (await search_via_handle(senv, "qin", ctx=c1)).ok and c1.urls == set()
    senv.gw._art = lambda svc: svc == "search"
    c2 = ctx_with("qin", run="r2")
    r = await search_via_handle(senv, "qin", ctx=c2)
    assert c2.urls == set()
    assert r.ok and "T1" in r.content


def test_hook_parse_shape_bounds_and_fallback(senv):
    gw = senv.gw
    ctx = ctx_with("qin")
    many = json.dumps({"results": [{"url": f"https://u{i}.example/a", "title": "t"} for i in range(12)]})
    gw._search_after(ctx, many)
    assert len(ctx.urls) == MAX_JOIN_URLS
    for bad in ("not json", '{"results": "x"}', '{"results": [1]}', '{"results": [{"url": 5}]}', "[]", '{"results": [{"url": "https://a.example/"}', ""):
        c = ctx_with("qin")
        out = gw._search_after(c, bad)
        assert c.urls == set() and isinstance(out, str)
    c = ctx_with("qin")
    out = gw._search_after(c, '{"results": [{"url": "https://a.example/"}], "x": "ghp_' + "a1B2" * 9 + '"')  # truncated JSON
    assert "ghp_" not in out and c.urls == set()
    c = ctx_with("qin")  # a URL the masker would change does not join
    gw._search_after(c, json.dumps({"results": [{"url": "https://a.example/?k=ghp_" + "a1B2" * 9}, {"url": "https://ok.example/"}]}))
    assert c.urls == {"https://ok.example/"}


async def test_ten_max_thai_results_all_join_and_fit(senv):
    thai = "ก" * 400
    senv.fake.body = {"results": [{"title": thai, "url": f"https://th{i}.example/{'ข' * 30}", "content": thai, "engine": "bing"} for i in range(10)]}
    ctx = ctx_with("qin")
    r = await search_via_handle(senv, "qin", ctx=ctx, max_results=10)
    assert r.ok and len(body(r)["results"]) == 10 and len(ctx.urls) == 10 and "truncated" not in r.content


# ---- G1T074-10 failure modes through the gateway
async def test_searxng_down_is_service_error_with_token(senv):
    senv.fake.close()  # the port now refuses connections; the fixture closes again harmlessly
    r = await search_via_handle(senv, "qin")
    assert r.error == "mcp_error:service_error" and "searxng_unavailable" in r.content


async def test_gateway_rate_limit_per_service(tmp_path, db, fakes):
    f = fakes(body={"results": [item(1)]})
    e = await make_env(tmp_path, db, search_url=f.url, search_rate=2)
    try:
        assert (await search_via_handle(e, "qin")).ok and (await search_via_handle(e, "tek")).ok
        assert (await search_via_handle(e, "mali")).error == "mcp_refused:rate_limited"  # shared across personas (G040-12)
    finally:
        await e.host.stop()


@pytest.mark.parametrize("q,ok", [  # G2T074-01 (owner 2026-12-01): no personal data in search queries
    ("ราคาทองวันนี้", True), ("iphone 15 ราคา 32900 บาท", True), ("ปี 2026 ประชากร 66 ล้าน", True), ("ผลบอล 2-1 วันนี้", True),
    ("bob@example.com เป็นใคร", False), ("โทร 081-234-5678", False), ("+66 81 234 5678", False),
    ("1-1037-00123-45-6", False), ("1103700123456", False)])
def test_query_with_personal_data_is_refused(q, ok):
    from core.mcp.gateway import Gateway
    assert Gateway._query_ok({"query": q}) is ok
