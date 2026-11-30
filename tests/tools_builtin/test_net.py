"""check_url / urls_in (spec 3.4.1, 5.7) and the fetch child against a public-mode proxy with injected resolver and opener."""
import asyncio
import gzip
import http.server
import os
import threading

import pytest

from core.sandbox.proxy import EgressProxy
from core.tools_builtin import fetch_child, net


@pytest.mark.parametrize("u,out", [
    ("https://Example.COM./a?b=1#frag", "https://example.com/a?b=1"), ("http://example.com", "http://example.com/"),
    ("https://example.com:443/x", "https://example.com/x"), ("http://example.com:80/", "http://example.com/"),
    ("https://bücher.de/x", "https://xn--bcher-kva.de/x"), ("HTTPS://a.io/P", "https://a.io/P")])
def test_ok(u, out):
    assert net.check_url(u)[0] == out


@pytest.mark.parametrize("u,err", [
    ("ftp://a.io/", "bad_url"), ("https://u:p@a.io/", "bad_url"), ("https://u@a.io/", "bad_url"), ("https:///x", "bad_url"),
    ("https://a.io/" + "x" * 2100, "bad_url"), ("https://a.io:abc/", "bad_url"),
    ("https://127.0.0.1/", "ip_literal_refused"), ("https://２１.０.０.１/", "ip_literal_refused"), ("https://2130706433/", "ip_literal_refused"),
    ("https://[::1]/", "ip_literal_refused"), ("https://intranet/", "host_refused"), ("https://a.local/", "host_refused"),
    ("https://x.internal/", "host_refused"), ("https://a.arpa/", "host_refused"), ("https://a.home/", "host_refused"),
    ("https://a.lan/", "host_refused"), ("https://a.localhost/", "host_refused"),
    ("https://a.io:8443/", "bad_port"), ("http://a.io:443/", "bad_port"), ("https://a.io:80/", "bad_port")])
def test_refused(u, err):
    with pytest.raises(ValueError, match=err):
        net.check_url(u)


def test_urls_in():
    t = 'see (https://a.io/x), and https://a.io/y?q=1. also "https://b.io/z"! http://127.0.0.1/ https://a.local/ <https://c.io/>'
    assert net.urls_in(t, "https://d.io/") == {"https://a.io/x", "https://a.io/y?q=1", "https://b.io/z", "https://c.io/", "https://d.io/"}


# ---- fetch child, in-process (no sandbox) over a real public-mode proxy
class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self):
        p = self.path
        if p == "/redir-priv":
            self.send_response(302); self.send_header("Location", "http://10.0.0.1/"); self.end_headers()
        elif p == "/redir-ip":
            self.send_response(302); self.send_header("Location", "http://127.0.0.1/"); self.end_headers()
        elif p == "/loop":
            self.send_response(302); self.send_header("Location", "/loop"); self.end_headers()
        elif p == "/redir-ok":
            self.send_response(301); self.send_header("Location", "/ok"); self.end_headers()
        elif p == "/bomb":
            b = gzip.compress(b"\0" * 2_000_000)
            self.send_response(200); self.send_header("Content-Encoding", "gzip"); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
        elif p == "/br":
            self.send_response(200); self.send_header("Content-Encoding", "br"); self.end_headers(); self.wfile.write(b"x")
        elif p == "/404":
            self.send_response(404); self.end_headers()
        elif p == "/cf":  # Cloudflare bot check
            self.send_response(403); self.send_header("cf-mitigated", "challenge"); self.end_headers()
        else:
            self.send_response(200); self.send_header("Content-Type", "text/plain; charset=utf-8"); self.end_headers(); self.wfile.write(b"hello")


@pytest.fixture
def origin():
    s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    yield s.server_address[1]
    s.shutdown()
    s.server_close()


def go(origin, path, tmp_path, token="T", answers=("93.184.216.34",), **cfg):
    """Runs the child's `run` in a thread against a fresh proxy; the pinned 'public' address maps to the local origin."""
    async def main():
        async def res(h): return list(answers)
        async def op(a, port):
            r, w = await asyncio.open_connection("127.0.0.1", origin)
            class P:
                def get_extra_info(s, k, d=None): return (a, port) if k == "peername" else w.get_extra_info(k, d)
                def __getattr__(s, k): return getattr(w, k)
            return r, P()
        p = EgressProxy("t", (), public=True, token="T", _resolver=res, _open=op)
        await p.start()
        os.environ["HTTPS_PROXY"] = f"http://127.0.0.1:{p.port}"
        c = dict(url=f"http://ok.test{path}", max_bytes=1 << 20, max_redirects=5, allow_hosts=None, accept="*/*",
                 out=str(tmp_path / "body"), token=token) | cfg
        def call():
            try:
                return fetch_child.run(c)
            except fetch_child.Fail as e:
                return {"ok": False, "error": str(e)}
            except OSError as e:
                return {"ok": False, "error": "fetch_blocked" if "403" in str(e) else "oserr:" + str(e)}
        try:
            return await asyncio.to_thread(call)
        finally:
            await p.close()
    return asyncio.run(main())


def test_child_ok_and_redirect(origin, tmp_path):
    r = go(origin, "/redir-ok", tmp_path)
    assert r["ok"] and r["bytes"] == 5 and r["redirects"] == 1 and r["final_url"].endswith("/ok") and (tmp_path / "body").read_bytes() == b"hello"
    assert oct(os.stat(tmp_path / "body").st_mode & 0o777) == "0o600"


@pytest.mark.parametrize("path,err", [("/redir-priv", "host_refused"), ("/redir-ip", "host_refused"), ("/loop", "too_many_redirects"),
                                      ("/bomb", "too_large"), ("/br", "unsupported_encoding"), ("/404", "http_error:404"),
                                      ("/cf", "blocked_by_bot_check")])
def test_child_errors(origin, tmp_path, path, err):
    assert go(origin, path, tmp_path, max_bytes=1_000_000)["error"] == err


def test_child_redirect_zero_and_allow_hosts(origin, tmp_path):
    assert go(origin, "/redir-ok", tmp_path, max_redirects=0)["error"] == "too_many_redirects"
    assert go(origin, "/ok", tmp_path, allow_hosts=["cdn.discordapp.com"])["error"] == "host_refused"


def test_child_token_mismatch_and_private_dns(origin, tmp_path):
    assert go(origin, "/ok", tmp_path, token="bad")["error"] == "oserr:Tunnel connection failed: 407 Proxy Authentication Required"
    assert go(origin, "/ok", tmp_path, answers=("10.0.0.1",))["error"] == "fetch_blocked"  # proxy 403 host_private
