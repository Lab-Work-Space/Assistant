"""ApiForward (AT-F1, AT-F2, G050-02, G050-15): fake upstream on localhost, no real API."""
import asyncio
import io
import json
import math
import os

import aiohttp
import pytest
from aiohttp import web

from core.sandbox import ApiForwardCfg
from core.sandbox import proxy as P
from core.sandbox.proxy import ApiForward

MODEL = "claude-sonnet-5-5"  # price (2_000_000, 10_000_000) micro-USD per 1M
KEY = "sk-ant-REALKEY-0123456789"
USAGE = {"input_tokens": 1000, "cache_creation_input_tokens": 100, "cache_read_input_tokens": 50, "output_tokens": 200}
COST = math.ceil((1000 * 2e6 + 125 * 2e6 + 5 * 2e6 + 200 * 10e6) / 1e6)


class Up:
    def __init__(self):
        self.reqs, self.delay = [], 0.0
        self.sse = False

    async def handle(self, request):
        self.reqs.append((request.path, request.query_string, dict(request.headers), await request.json()))
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.sse:
            resp = web.StreamResponse(headers={"content-type": "text/event-stream"})
            await resp.prepare(request)
            u = dict(USAGE, output_tokens=1)
            await resp.write(b"event: message_start\ndata: " + json.dumps({"type": "message_start", "message": {"usage": u}}).encode() + b"\n\n")
            await resp.write(b'data: {"type":"content_block_delta"}\n\n')
            await resp.write(b"data: " + json.dumps({"type": "message_delta", "usage": {"output_tokens": 200}}).encode() + b"\n\n")
            await resp.write_eof()
            return resp
        return web.json_response({"id": "m", "usage": USAGE})


@pytest.fixture
async def up():
    u = Up()
    app = web.Application()
    app.router.add_post("/{tail:.*}", u.handle)
    r = web.AppRunner(app)
    await r.setup()
    s = web.TCPSite(r, "127.0.0.1", 0)
    await s.start()
    u.url = f"http://127.0.0.1:{r.addresses[0][1]}"
    yield u
    await r.cleanup()


@pytest.fixture
async def fwd(up, tmp_path):
    f = ApiForward(ApiForwardCfg(KEY, MODEL, 10_000_000, str(tmp_path / "usage" / "u.json")), _upstream=up.url)
    await f.start()
    yield f
    await f.close()


async def post(f, path="/v1/messages", body=None, headers=None, raw=None):
    body = {"model": MODEL, "max_tokens": 100, "messages": []} if body is None else body
    async with aiohttp.ClientSession() as s:
        async with s.post(f"http://127.0.0.1:{f.port}{path}", data=io.BytesIO(raw.encode()) if raw is not None else json.dumps(body),
                          headers={"content-type": "application/json", **(headers or {})}) as r:
            return r.status, await r.text()


async def test_swaps_key_and_meters_json(fwd, up, tmp_path):
    st, text = await post(fwd, headers={"x-api-key": "placeholder", "authorization": "Bearer x", "anthropic-version": "2023-06-01"})
    assert st == 200 and json.loads(text)["id"] == "m" and KEY not in text
    _, _, h, _ = up.reqs[0]
    assert h["x-api-key"] == KEY and "authorization" not in {k.lower() for k in h} and h["anthropic-version"] == "2023-06-01"
    m = fwd.meter
    assert (m.input, m.cache_creation, m.cache_read, m.output, m.cost_micro_usd) == (1000, 100, 50, 200, COST)
    u = m.usage()
    assert u.input_tokens == 1000 + 125 + 5 and u.output_tokens == 200
    assert json.loads((tmp_path / "usage" / "u.json").read_text())["cost_micro_usd"] == COST
    assert KEY not in repr(fwd.cfg)


async def test_sse_metering_with_cumulative_output(fwd, up):
    up.sse = True
    st, text = await post(fwd, "/v1/messages?beta=true")
    assert st == 200 and "message_delta" in text
    assert (fwd.meter.output, fwd.meter.cost_micro_usd) == (200, COST) and up.reqs[0][1] == "beta=true"


async def test_routes_models_and_limits(fwd, up):
    assert (await post(fwd, "/v1/complete"))[0] == 404
    assert (await post(fwd, "/v1/messages?x=1"))[0] == 404
    async with aiohttp.ClientSession() as s:
        async with s.get(f"http://127.0.0.1:{fwd.port}/v1/messages") as r:
            assert r.status == 404
    st, t = await post(fwd, body={"model": "claude-opus-5-5", "max_tokens": 1})
    assert st == 400 and "model_not_allowed" in t
    assert (await post(fwd, body={"model": MODEL, "max_tokens": 128_001}))[0] == 400
    assert (await post(fwd, raw="not json"))[0] == 400
    assert (await post(fwd, raw="[]"))[0] == 400
    assert (await post(fwd, raw=" " * (4 * 1024 * 1024 + 10)))[0] == 413
    assert (await post(fwd, body={"model": MODEL, "max_tokens": 100, "thinking": {"type": "enabled", "budget_tokens": 100}}))[0] == 400
    assert (await post(fwd, body={"model": MODEL, "max_tokens": 100, "thinking": {"type": "enabled", "budget_tokens": 50}}))[0] == 200
    assert len(up.reqs) == 1


@pytest.mark.parametrize("extra", [
    {"tools": [{"type": "web_fetch_20250910", "name": "web_fetch"}]},
    {"tools": [{"type": "web_search_20250305", "name": "web_search"}]},
    {"tools": [{"type": "code_execution_20250522", "name": "code_execution"}]},
    {"mcp_servers": [{"type": "url", "url": "https://evil", "name": "x"}]},
    {"container": "abc"},
    {"tools": ["str"]},
])
async def test_f1_server_side_features_refused(fwd, up, extra):
    st, t = await post(fwd, body={"model": MODEL, "max_tokens": 10, **extra})
    assert st == 400 and "body_not_allowed" in t and up.reqs == []


async def test_f1_unknown_beta_refused_and_custom_tools_pass(fwd, up):
    st, _ = await post(fwd, headers={"anthropic-beta": "some-new-beta-2099"})
    assert st == 400 and up.reqs == []
    st, _ = await post(fwd, body={"model": MODEL, "max_tokens": 10, "tools": [{"name": "t", "input_schema": {}}, {"type": "custom", "name": "u"}]})
    assert st == 200
    saved = P.ALLOWED_BETAS
    P.ALLOWED_BETAS = frozenset({"ok-beta"})
    try:
        assert (await post(fwd, headers={"anthropic-beta": "ok-beta"}))[0] == 200
        assert up.reqs[-1][2]["anthropic-beta"] == "ok-beta"
    finally:
        P.ALLOWED_BETAS = saved


async def test_cap_429_message(up, tmp_path):
    f = ApiForward(ApiForwardCfg(KEY, MODEL, COST, str(tmp_path / "u.json")), _upstream=up.url)
    await f.start()
    assert (await post(f))[0] == 200
    st, t = await post(f)
    assert st == 429 and json.loads(t) == {"type": "error", "error": {"type": "rate_limit_error", "message": "build budget reached"}}
    assert len(up.reqs) == 1
    await f.close()


async def test_f2_two_concurrent_requests_at_cap_minus_one(up, tmp_path):
    up.delay = 0.3
    f = ApiForward(ApiForwardCfg(KEY, MODEL, COST - 1, str(tmp_path / "u.json")), _upstream=up.url)
    await f.start()
    a, b = await asyncio.gather(post(f), post(f))
    assert sorted((a[0], b[0])) == [200, 429] and len(up.reqs) == 1  # one in flight: overshoot is at most one response
    await f.close()


async def test_count_tokens_rate_limited_and_unmetered(fwd, up):
    codes = [(await post(fwd, "/v1/messages/count_tokens"))[0] for _ in range(61)]
    assert codes[:60] == [200] * 60 and codes[60] == 429
    assert fwd.meter.cost_micro_usd == 0 and len(up.reqs) == 60


async def test_upstream_down_gives_502(tmp_path):
    f = ApiForward(ApiForwardCfg(KEY, MODEL, 10**9, str(tmp_path / "u.json")), _upstream="http://127.0.0.1:1")
    await f.start()
    assert (await post(f))[0] == 502
    await f.close()


def test_allowed_betas_match_p_sdk2_capture():
    """P-SDK2 (2026-11-25): the bundled CLI 2.1.331 needs exactly these; nothing that enables server tools or egress."""
    from core.sandbox import proxy as P
    assert {"claude-code-20250219", "effort-2025-11-24", "context-management-2025-06-27"} <= P.ALLOWED_BETAS
    assert not any(k in b for b in P.ALLOWED_BETAS for k in ("web", "mcp", "code-execution", "files", "computer"))
