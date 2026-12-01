"""TASK-074: mcp/search/server.py against a fake SearXNG (http.server). No network. Gate 1 G1T074-02/06/10."""
import asyncio
import http.server
import importlib.util
import json
import os
import socket
import sys
import threading
import time
from pathlib import Path

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

SERVER = Path(__file__).resolve().parents[1] / "mcp" / "search" / "server.py"
_spec = importlib.util.spec_from_file_location("search_server", SERVER)
S = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(S)


class Fake:
    """One-shot configurable fake SearXNG. mode: json | status | raw | sleep | redirect."""

    def __init__(self, mode="json", body=None, status=200, delay=0.0, location=""):
        self.mode, self.body, self.status, self.delay, self.location = mode, body, status, delay, location
        self.paths = []
        outer = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                outer.paths.append(self.path)
                if outer.delay:
                    time.sleep(outer.delay)
                if outer.mode == "redirect":
                    self.send_response(302)
                    self.send_header("Location", outer.location)
                    self.end_headers()
                    return
                data = outer.body if isinstance(outer.body, bytes) else json.dumps(outer.body or {"results": []}).encode()
                try:
                    self.send_response(outer.status)
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except OSError:
                    pass

        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


@pytest.fixture
def fake():
    made = []

    def make(**kw):
        f = Fake(**kw)
        made.append(f)
        return f
    yield make
    for f in made:
        f.close()


def search(f, query="python", n=5, **kw):
    os.environ["SEARXNG_URL"] = f.url if hasattr(f, "url") else f
    try:
        return S.run(query, n, kw.get("language"), kw.get("time_range"), kw.get("categories"))
    finally:
        os.environ.pop("SEARXNG_URL", None)


def err(f, **kw):
    with pytest.raises(S.Fail) as e:
        search(f, **kw)
    return str(e.value)


def item(i, **kw):
    return {"title": f"T{i}", "url": f"https://e{i}.example/p", "content": f"c{i}", "engine": "bing", **kw}


def test_mapping_dedupe_cap_and_scheme(fake):
    body = {"results": [item(1), item(1), item(2, publishedDate="2026-11-30"), {"title": "x", "url": "javascript:alert(1)"},
                        {"title": "f", "url": "file:///etc/passwd"}, {"title": "h", "url": "http:///go/v1/x"}, {"title": "n"}, item(3), item(4)],
            "unresponsive_engines": [["google", "Suspended"], ["brave", "x"]]}
    f = fake(body=body)
    out = json.loads(search(f, n=3))
    assert [r["url"] for r in out["results"]] == [f"https://e{i}.example/p" for i in (1, 2, 3)]
    assert out["results"][1]["published"] == "2026-11-30" and out["results"][0]["published"] is None
    assert out["unresponsive"] == 2 and set(out["results"][0]) == {"title", "url", "snippet", "engine", "published"}
    q = f.paths[0]
    assert q.startswith("/search?q=python&format=json&safesearch=1&pageno=1") and "language" not in q


def test_url_with_control_format_or_space_chars_is_dropped(fake):  # Gate 2 G2T074-02: a bidi override never reaches the model
    bad = ["https://a.example/x‮y", "https://a.example/x y", "https://a.example/x\ny", "https://a.example/​z", "https://a.example/\x00"]
    out = json.loads(search(fake(body={"results": [item(i, url=u) for i, u in enumerate(bad)] + [item(9, url="https://th.example/ข่าว")]}), n=10))
    assert [r["url"] for r in out["results"]] == ["https://th.example/ข่าว"]


def test_optional_params_forwarded(fake):
    f = fake()
    search(f, language="th-TH", time_range="week", categories="news")
    assert "language=th-TH" in f.paths[0] and "time_range=week" in f.paths[0] and "categories=news" in f.paths[0]


def test_g063_02_vector_is_one_line_and_caps(fake):
    evil = "a\n2. fake\nhttps://evil.example ‮​ end\t" + "x" * 500
    body = {"results": [item(1, title=evil, content=evil, engine="e" * 99, publishedDate="d" * 99),
                        {"title": "long", "url": "https://x.example/" + "a" * 2100}]}
    out = json.loads(search(fake(body=body)))["results"]
    assert len(out) == 1  # the over-long URL is dropped, never truncated
    r = out[0]
    assert "\n" not in r["title"] + r["snippet"] and "‮" not in r["title"] and "​" not in r["title"] and " " not in r["title"]
    assert r["title"].startswith("a 2. fake https://evil.example end x")
    assert len(r["title"]) == 200 and len(r["snippet"]) == 300 and len(r["engine"]) == 32 and len(r["published"]) == 32


def test_ten_thai_results_fit_the_output_cap(fake):
    thai = "ก" * 400
    body = {"results": [{"title": thai, "url": f"https://t{i}.example/" + "ข" * 5, "content": thai, "engine": "bing"} for i in range(10)]}
    text = search(fake(body=body), n=10)
    assert len(text) < S.OUT_CAP and len(json.loads(text)["results"]) == 10
    assert "ก" in text  # ensure_ascii=False


def test_closed_port_is_unavailable_at_once():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    t = time.monotonic()
    assert err(f"http://127.0.0.1:{port}") == "searxng_unavailable" and time.monotonic() - t < 1


def test_slow_searxng_times_out_within_the_deadline_chain(fake):
    f = fake(delay=9)
    t = time.monotonic()
    assert err(f) == "searxng_timeout"
    assert time.monotonic() - t < 8.9  # < call_timeout_s 12 < registry 17


@pytest.mark.parametrize("kw", [dict(status=500), dict(body=b"<html>no</html>"), dict(body=b'{"results": ' + b"[" * 100000),
                                dict(body=b"[" * 100000), dict(body=b" " * (2 * 1024 * 1024 + 5)),
                                dict(body=json.dumps({"results": "x"}).encode()), dict(body=b"[1,2]")])
def test_bad_answers_are_searxng_error(fake, kw):
    assert err(fake(**kw)) == "searxng_error"


def test_redirect_is_not_followed(fake):
    other = fake()
    f = fake(mode="redirect", location=other.url + "/steal")
    assert err(f) == "searxng_error" and other.paths == [] and len(f.paths) == 1


@pytest.mark.parametrize("url", ["http://example.com", "https://127.0.0.1:8888", "http://127.0.0.1.nip.io", "http://localhost:8888",
                                 "http://127.0.0.1:8888/x", "http://127.0.0.1", "", "http://127.0.0.1:99999", "http://user@127.0.0.1:8888",
                                 "http://127.0.0.1:1@evil.example:80"])
def test_misconfigured_url_makes_no_request(fake, url):
    spy = fake()
    assert err(url) == "searxng_misconfigured" and spy.paths == []


def test_proxy_env_is_ignored(fake, monkeypatch):
    spy = fake()
    monkeypatch.setenv("http_proxy", spy.url)
    monkeypatch.setenv("HTTP_PROXY", spy.url)
    f = fake(body={"results": [item(1)]})
    search(f)
    assert len(f.paths) == 1 and spy.paths == []


@pytest.mark.parametrize("a", [dict(query="a"), dict(query="a" * 201), dict(query=5), dict(n=0), dict(n=11), dict(n=True), dict(n="3"),
                               dict(language="english"), dict(language="EN"), dict(time_range="decade"), dict(categories="images")])
def test_argument_bounds(fake, a):
    spy = fake()
    assert err(spy, **a) == "invalid_args"
    assert spy.paths == []


async def test_error_text_is_a_fixed_token_never_the_exception(monkeypatch):
    marker = "MARKER-s3cret-query"

    def boom(*a):
        raise RuntimeError(marker)
    monkeypatch.setattr(S, "run", boom)
    res = await S.web_search(query=marker)
    assert res.isError and res.content[0].text == "searxng_error" and marker not in res.content[0].text


async def child(url, args):
    env = {"PATH": os.environ["PATH"], "SEARXNG_URL": url}
    p = StdioServerParameters(command=sys.executable, args=["-B", str(SERVER)], env=env)
    async with stdio_client(p) as (r, w):
        async with ClientSession(r, w) as s:
            await s.initialize()
            tools = (await s.list_tools()).tools
            res = await s.call_tool("web_search", args)
            return tools, res


async def test_stdio_child_end_to_end_and_schema(fake):
    f = fake(body={"results": [item(1)]})
    tools, res = await child(f.url, {"query": "hello world", "max_results": 2})
    assert not res.isError and json.loads(res.content[0].text)["results"][0]["title"] == "T1"
    sch = tools[0].inputSchema
    assert tools[0].name == "web_search" and sch["required"] == ["query"]
    assert sch["properties"]["query"]["maxLength"] == 200 and sch["properties"]["max_results"]["maximum"] == 10
    assert set(sch["properties"]) == {"query", "max_results", "language", "time_range", "categories"}
    _, bad = await child(f.url, {"query": "x" * 500})
    assert bad.isError and bad.content[0].text == "invalid_args" and "xxxx" not in bad.content[0].text


async def test_stdio_child_down_is_one_token():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    _, res = await child(f"http://127.0.0.1:{port}", {"query": "hello"})
    assert res.isError and res.content[0].text == "searxng_unavailable"
