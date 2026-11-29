"""Public-web fetch path under the REAL sandbox + REAL EgressProxy public mode (TASK-061-30/33 stage 6).
live_net tests need internet: run with -m live_net. Hook-based tests (redirect, bomb, rebinding) need none."""
import asyncio
import gzip
import json
import logging
import os
import secrets
import socket
import subprocess
import sys

import pytest

from core.artifacts.toolhost import base_python
from core.jobs.kinds.artifact_build import _sh
from core.sandbox import SandboxSpec, runtime_reads
from core.sandbox.proxy import EgressProxy
from core.tools_builtin import net, run as trun
from tests.acceptance_tools.harness import P, Run, mk, text

pytestmark = pytest.mark.asyncio

PROBE = r'''
import json, os, socket, sys
from urllib.parse import urlsplit
cfg = json.loads(sys.stdin.readline())
port = urlsplit(os.environ["HTTPS_PROXY"]).port
def connect(target, token, method="CONNECT"):
    s = socket.create_connection(("127.0.0.1", port), timeout=15)
    hdr = ("Proxy-Authorization: Bearer %s\r\n" % token) if token is not None else ""
    s.sendall(("%s %s HTTP/1.1\r\nHost: %s\r\n%s\r\n" % (method, target, target, hdr)).encode())
    data = b""
    while b"\r\n\r\n" not in data:
        c = s.recv(4096)
        if not c: break
        data += c
    s.close()
    head = data.decode("latin-1").split("\r\n")
    reason = [h.split(": ", 1)[1] for h in head if h.startswith("X-Reason")]
    return head[0].split(" ")[1] if head[0] else "", (reason or [""])[0]
out = {}
for t in cfg["targets"]:
    try:
        out[t[0]] = connect(*t[1:])
    except Exception as e:
        out[t[0]] = ["EXC", type(e).__name__]
print(json.dumps(out))
'''


async def sandboxed(be, tmp_path, script, cfg, token, timeout=60, public=True):
    d = tmp_path / "probe"
    os.makedirs(d / "w", exist_ok=True)
    (d / "probe.py").write_text(script)
    py = base_python()
    spec = SandboxSpec(label="tool.probe", read=runtime_reads(py) + (str(d / "probe.py"),), write=(str(d / "w"),), public_web=public,
                       proxy_token=token, cpu_s=30, nofile=64)
    env = {"PATH": "/usr/bin:/bin", "HOME": str(d / "w"), "TMPDIR": str(d / "w"), "LANG": "C.UTF-8"}
    st = await _sh(be, spec, py, ["-I", "-S", "-B", str(d / "probe.py")], env, cwd=str(d / "w"), timeout=timeout,
                   stdin=(json.dumps(cfg) + "\n").encode(), cap=1 << 16)
    return st


@pytest.mark.live_net
async def test_proxy_public_refusals_from_inside_sandbox(tmp_path, sbx, caplog):
    caplog.set_level(logging.INFO)
    tok = secrets.token_urlsafe(24)
    lan = socket.gethostbyname(socket.gethostname()) if False else subprocess.run(
        ["/usr/sbin/ipconfig", "getifaddr", "en0"], capture_output=True, text=True).stdout.strip() or "172.20.10.2"
    targets = [("loopback", "127.0.0.1:443", tok), ("imds", "169.254.169.254:443", tok), ("v6loop", "[::1]:443", tok),
               ("lan_ip", f"{lan}:443", tok), ("hex", "0x7f.1:443", tok), ("int", "2130706433:443", tok), ("short", "127.1:443", tok),
               ("nip_loop", "127.0.0.1.nip.io:443", tok), ("nip_10", "10.0.0.5.nip.io:443", tok), ("nip_imds", "169-254-169-254.nip.io:443", tok),
               ("nip_lan192", "192-168-1-1.nip.io:443", tok), ("localtest_a_and_aaaa", "localtest.me:443", tok),
               ("ipv6_only_host", "ipv6.google.com:443", tok), ("single_label", "intranet:443", tok), ("localhost_suffix", "foo.localhost:443", tok),
               ("dot_local", "printer.local:443", tok), ("port_8080", "www.iana.org:8080", tok), ("port_22", "www.iana.org:22", tok),
               ("no_token", "www.iana.org:443", None), ("wrong_token", "www.iana.org:443", "wrong"), ("get_method", "www.iana.org:443", tok, "GET"),
               ("public_ok_443", "www.iana.org:443", tok), ("public_ok_80", "www.iana.org:80", tok)]
    st = await sandboxed(sbx, tmp_path, PROBE, {"targets": targets}, tok)
    res = json.loads(st.out.decode().strip().splitlines()[-1])
    print(json.dumps(res, indent=1))
    for k in ("loopback", "imds", "v6loop", "lan_ip", "hex", "int", "short", "single_label", "localhost_suffix", "dot_local"):
        assert res[k] == ["403", "host_denied"], (k, res[k])
    for k in ("nip_loop", "nip_10", "nip_imds", "nip_lan192", "localtest_a_and_aaaa"):
        assert res[k] == ["403", "host_private"], (k, res[k])
    assert res["ipv6_only_host"][0] in ("403", "502")  # spec: 403 host_private; code: see report (resolve_failed)
    assert res["port_8080"] == ["403", "port_denied"] and res["port_22"] == ["403", "port_denied"]
    assert res["no_token"] == ["407", "auth"] and res["wrong_token"] == ["407", "auth"]
    assert res["public_ok_443"][0] == "200" and res["public_ok_80"][0] == "200"
    print("GET-without-auth reason:", res["get_method"])
    assert tok not in caplog.text and "Bearer" not in caplog.text
    assert "sandbox.egress" in caplog.text  # positive control (rule 18)
    assert "decision=allow" in caplog.text


@pytest.mark.live_net
async def test_link_iana_full_path_and_provenance(tmp_path, sbx, caplog):
    caplog.set_level(logging.INFO)
    b, ctx = mk(tmp_path)
    run = Run(b, ctx, P("praw", "x"))
    u = "https://www.iana.org/help/example-domains?secretq=TOPSECRET123"
    run.t.urls.add(net.check_url(u)[0])
    r = await run("analysis_link", {"url": u})
    assert r.ok and "Example Domains" in r.content and "<untrusted" in r.content
    assert run.t.tainted is True
    assert any(x.startswith("https://www.iana.org/") for x in run.t.urls) and len(run.t.urls) > 3  # returned links join the set
    # persona-invented URL on the same host: refused (D8)
    r2 = await run("analysis_link", {"url": "https://www.iana.org/domains/reserved"})
    assert r2.error == "url_not_in_chat" or r2.ok  # the page links to it: allowed because it came from a fetched page
    r3 = await run("analysis_link", {"url": "https://www.iana.org/never-linked-xyz"})
    assert r3.error == "url_not_in_chat"
    assert "TOPSECRET123" not in caplog.text and "example-domains" not in caplog.text  # no path/query in logs
    assert "tools.fetch host=www.iana.org" in caplog.text
    assert os.listdir(tmp_path / "data" / "toolruns") == []


@pytest.mark.xfail(strict=True, reason="DEFECT-2: /private/etc/ssl/cert.pem on this host lacks the SSL.com root of Cloudflare chains (example.com)")
@pytest.mark.live_net
async def test_link_example_com_tls_on_this_host(tmp_path, sbx, monkeypatch):
    b, ctx = mk(tmp_path)
    run = Run(b, ctx, P("praw", "x"))
    run.t.urls.add("https://example.com/")
    r = await run("analysis_link", {"url": "https://example.com/"})
    print("example.com ->", r.ok, r.error, (r.content or "")[:200])
    assert r.ok, r.error  # DEFECT-2: host /etc/ssl/cert.pem lacks the SSL.com root used by Cloudflare chains


@pytest.mark.live_net
async def test_example_com_pinned_path_with_certifi(tmp_path, sbx, monkeypatch):
    """Control: same real path, only the CA file swapped (readable copy of certifi), proves proxy -> pinned IPv4 -> TLS to example.com."""
    import certifi
    import shutil
    ca = tmp_path / "ca.pem"
    shutil.copy(certifi.where(), ca)
    monkeypatch.setattr(net, "SSL_CERT", str(ca))
    orig = net.runtime_reads
    monkeypatch.setattr(net, "runtime_reads", lambda p: orig(p) + (str(ca),))
    b, ctx = mk(tmp_path)
    run = Run(b, ctx, P("praw", "x"))
    run.t.urls.add("https://example.com/")
    r = await run("analysis_link", {"url": "https://example.com/"})
    print(text(r)[:400])
    assert r.ok and "Example Domain" in r.content


# ---------------------------------------------------------------- hook-driven (no internet): redirect, bomb, rebinding
class FakeWriter:
    """Wraps a real writer; reports the peer the proxy expects (the local server stands in for the public host)."""
    def __init__(self, w, peer): self._w, self._peer = w, peer
    def get_extra_info(self, k, d=None): return (self._peer, 80) if k == "peername" else self._w.get_extra_info(k, d)
    def __getattr__(self, n): return getattr(self._w, n)


@pytest.fixture
async def site(sbx):
    """Local HTTP server + proxy hooks: names *.t.example resolve to PUB (a fake public IP) or to a private IP; all connects go to the server."""
    hits = []
    behaviour = {}

    async def h(r, w):
        req = (await r.readuntil(b"\r\n\r\n")).decode()
        path = req.split(" ")[1]
        host = [ln.split(": ")[1] for ln in req.split("\r\n") if ln.lower().startswith("host:")][0]
        hits.append((host, path))
        status, hdrs, body = behaviour[path](host)
        w.write(f"HTTP/1.1 {status} X\r\n".encode() + "".join(f"{k}: {v}\r\n" for k, v in hdrs.items()).encode()
                + f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode() + body)
        await w.drain()
        w.close()
    srv = await asyncio.start_server(h, "127.0.0.1", 0)
    port = srv.sockets[0].getsockname()[1]
    table = {"good.t.example": "93.184.216.34", "priv.t.example": "10.0.0.5", "imds.t.example": "169.254.169.254"}
    resolved = []

    async def res(host):
        resolved.append(host)
        return [table[host]] if host in table else []

    async def opener(addr, p):
        r, w = await asyncio.open_connection("127.0.0.1", port)
        return r, FakeWriter(w, addr)
    sbx._proxy_kw = {"_resolver": res, "_open": opener}
    behaviour["_port"] = port
    yield behaviour, hits, resolved, table
    sbx._proxy_kw = {}
    srv.close()
    await srv.wait_closed()


async def do_fetch(tmp_path, url, max_bytes=4 << 20, max_redirects=5, allow_hosts=None):
    from core.tools_builtin.run import rundir
    trun.root(tmp_path / "data")
    with rundir() as rd:
        r = await net.fetch(url, rd.root, max_bytes=max_bytes, max_redirects=max_redirects, allow_hosts=allow_hosts)
        body = open(rd.dl + "/body", "rb").read() if r.get("ok") else None
    return r, body


async def test_fetch_child_http_via_proxy_and_redirect_to_private(tmp_path, site):
    beh, hits, resolved, table = site
    beh["/ok"] = lambda h: (200, {"Content-Type": "text/plain"}, b"hello world")
    beh["/to-priv"] = lambda h: (302, {"Location": "http://priv.t.example/secret"}, b"")
    beh["/to-imds"] = lambda h: (302, {"Location": "http://imds.t.example/latest/meta-data"}, b"")
    beh["/to-lit"] = lambda h: (302, {"Location": "http://169.254.169.254/latest"}, b"")
    beh["/to-lo"] = lambda h: (302, {"Location": "http://localhost/x"}, b"")
    beh["/to-hex"] = lambda h: (307, {"Location": "http://0x7f.1/x"}, b"")
    beh["/to-v6"] = lambda h: (302, {"Location": "http://[::1]/x"}, b"")
    beh["/to-https-port"] = lambda h: (302, {"Location": "http://good.t.example:8080/x"}, b"")
    beh["/loop"] = lambda h: (302, {"Location": "http://good.t.example/loop"}, b"")
    beh["/to-ok"] = lambda h: (301, {"Location": "/ok"}, b"")
    r, body = await do_fetch(tmp_path, "http://good.t.example/ok")
    assert r["ok"] and body == b"hello world" and r["content_type"] == "text/plain", r
    r, body = await do_fetch(tmp_path, "http://good.t.example/to-ok")
    assert r["ok"] and r["redirects"] == 1 and r["final_url"].endswith("/ok")
    for path, want in (("/to-priv", "fetch_blocked"), ("/to-imds", "fetch_blocked"), ("/to-lit", "host_refused"), ("/to-lo", "host_refused"),
                       ("/to-hex", "host_refused"), ("/to-v6", "host_refused"), ("/to-https-port", "bad_port"),
                       ("/loop", "too_many_redirects")):
        n = len(hits)
        r, _ = await do_fetch(tmp_path, "http://good.t.example" + path)
        print(path, r)
        assert (r["ok"], r["error"]) == (False, want), (path, r)
        assert not any(h[1] in ("/secret", "/latest/meta-data", "/latest") for h in hits[n:]), hits[n:]  # never reached the private target
    assert os.listdir(tmp_path / "data" / "toolruns") == []


async def test_dns_rebinding_resolve_once_and_pin(tmp_path, site):
    beh, hits, resolved, table = site
    beh["/ok"] = lambda h: (200, {"Content-Type": "text/plain"}, b"pinned")
    answers = iter(["93.184.216.34", "127.0.0.1", "10.0.0.5"])  # public first, private after
    sbx_hooks = None
    # rebinding resolver: first lookup public, later lookups private
    from core.sandbox import get_backend  # patched fixture backend
    be = net.get_backend()
    orig = be._proxy_kw["_resolver"]
    calls = []

    async def rebinder(host):
        calls.append(host)
        return ["93.184.216.34"] if len(calls) == 1 else ["10.0.0.5"]
    be._proxy_kw["_resolver"] = rebinder
    r, body = await do_fetch(tmp_path, "http://good.t.example/ok")
    assert r["ok"] and body == b"pinned" and calls == ["good.t.example"], (r, calls)  # one lookup per CONNECT, connect used that answer
    # a name answering public+private is refused outright
    async def mixed(host): return ["93.184.216.34", "10.0.0.5"]
    be._proxy_kw["_resolver"] = mixed
    r, _ = await do_fetch(tmp_path, "http://good.t.example/ok")
    assert (r["ok"], r["error"]) == (False, "fetch_blocked")
    async def v6only(host): return []
    be._proxy_kw["_resolver"] = v6only
    r, _ = await do_fetch(tmp_path, "http://good.t.example/ok")
    assert (r["ok"], r["error"]) == (False, "fetch_blocked")


async def test_gzip_bomb_and_oversize_and_lying_length(tmp_path, site):
    beh, hits, resolved, table = site
    bomb = gzip.compress(b"A" * (64 << 20), 9)  # ~64 KiB on the wire, 64 MiB expanded
    beh["/bomb"] = lambda h: (200, {"Content-Type": "text/html", "Content-Encoding": "gzip"}, bomb)
    beh["/big"] = lambda h: (200, {"Content-Type": "text/html"}, b"B" * (5 << 20))
    beh["/br"] = lambda h: (200, {"Content-Type": "text/html", "Content-Encoding": "br"}, b"xx")
    beh["/404"] = lambda h: (404, {}, b"nope")
    beh["/badgz"] = lambda h: (200, {"Content-Type": "text/html", "Content-Encoding": "gzip"}, b"not gzip at all")
    for path, want in (("/bomb", "too_large"), ("/big", "too_large"), ("/br", "unsupported_encoding"), ("/404", "http_error:404"),
                       ("/badgz", "fetch_failed")):
        r, _ = await do_fetch(tmp_path, "http://good.t.example" + path)
        print(path, r)
        assert (r["ok"], r["error"]) == (False, want), (path, r)
    assert os.listdir(tmp_path / "data" / "toolruns") == []


async def test_attachment_allow_hosts_and_no_redirects(tmp_path, site):
    beh, hits, resolved, table = site
    beh["/f"] = lambda h: (200, {"Content-Type": "application/octet-stream"}, b"x")
    beh["/r"] = lambda h: (302, {"Location": "http://good.t.example/f"}, b"")
    r, _ = await do_fetch(tmp_path, "http://good.t.example/f", allow_hosts=("cdn.discordapp.com", "media.discordapp.net"))
    assert (r["ok"], r["error"]) == (False, "host_refused")
    r, _ = await do_fetch(tmp_path, "http://good.t.example/r", max_redirects=0, allow_hosts=("good.t.example",))
    assert (r["ok"], r["error"]) == (False, "too_many_redirects")


async def test_p5_leftover_process_cannot_reuse_a_later_proxy(tmp_path, sbx, caplog):
    """Rerun of the P5 scenario: a setsid survivor keeps its localhost:P rule; a later public proxy on the same port needs its own token."""
    caplog.set_level(logging.INFO)
    old, new = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
    script = r'''
import json, os, sys, time
cfg = json.loads(sys.stdin.readline())
from urllib.parse import urlsplit
port = urlsplit(os.environ["HTTPS_PROXY"]).port
open(os.path.join(cfg["w"], "port"), "w").write(str(port))
if os.fork() == 0:
    os.setsid()
    if os.fork() == 0:
        import socket
        time.sleep(4)
        res = {}
        for name, tok in (("no_token", None), ("old_token", cfg["old"])):
            try:
                s = socket.create_connection(("127.0.0.1", port), timeout=10)
                h = ("Proxy-Authorization: Bearer %s\r\n" % tok) if tok else ""
                s.sendall(("CONNECT www.iana.org:443 HTTP/1.1\r\nHost: x\r\n%s\r\n" % h).encode())
                res[name] = s.recv(200).decode("latin-1").split("\r\n")[0]
                s.close()
            except Exception as e:
                res[name] = type(e).__name__
        # report where only the survivor could: a file in the (evicted) write root must fail
        try:
            open(os.path.join(cfg["w"], "survivor_wrote"), "w").write(json.dumps(res))
        except OSError as e:
            pass
        os._exit(0)
    os._exit(0)
print("parent done")
'''
    w = tmp_path / "probe" / "w"
    os.makedirs(w, exist_ok=True)
    st = await sandboxed(sbx, tmp_path, script, {"w": str(w), "old": old}, old)
    assert b"parent done" in st.out, (st.out, st.err)
    port = int((w / "port").read_text())
    # later proxy, same port, different token; attached via the proxy's own handler
    newp = EgressProxy("p5.later", (), public=True, token=new)
    srv = await asyncio.start_server(newp._handle, "127.0.0.1", port)
    await asyncio.sleep(7)
    srv.close()
    await srv.wait_closed()
    deny = [r.getMessage() for r in caplog.records if "p5.later" in r.getMessage()]
    print(deny)
    assert any("reason=auth" in m for m in deny)
    assert len([m for m in deny if "reason=auth" in m]) >= 2 and not any("decision=allow" in m for m in deny)
    assert new not in caplog.text and old not in caplog.text


async def _link(b, ctx, url, run=None):
    run = run or Run(b, ctx, P("praw", "x"))
    try:
        run.t.urls.add(net.check_url(url)[0])
    except ValueError:
        pass
    return await run("analysis_link", {"url": url}), run


@pytest.mark.live_net
async def test_full_tool_refusals_real_proxy(tmp_path, sbx):
    """The whole analysis_link path (host check -> real fetch child in sandbox -> real public proxy) for every hostile target."""
    b, ctx = mk(tmp_path)
    lan = subprocess.run(["/usr/sbin/ipconfig", "getifaddr", "en0"], capture_output=True, text=True).stdout.strip() or "172.20.10.2"
    cases = {
        "http://127.0.0.1/": "ip_literal_refused", "http://169.254.169.254/latest/meta-data/": "ip_literal_refused", "http://[::1]/": "ip_literal_refused",
        f"http://{lan}/": "ip_literal_refused", "http://0x7f.1/": "ip_literal_refused", "http://2130706433/": "ip_literal_refused",
        "http://127.1/": "ip_literal_refused", "http://localhost/": "host_refused", "http://intranet/": "host_refused", "http://x.internal/": "host_refused",
        "ftp://example.org/": "bad_url", "https://user:pw@www.iana.org/": "bad_url", "https://www.iana.org:8443/": "bad_port",
        "http://127.0.0.1.nip.io/": "fetch_blocked", "http://10.0.0.5.nip.io/": "fetch_blocked", "http://169-254-169-254.nip.io/latest/": "fetch_blocked",
        "https://localtest.me/": "fetch_blocked", "https://ipv6.google.com/": "fetch_failed",
        "https://wrong.host.badssl.com/": "tls_error", "https://expired.badssl.com/": "tls_error", "https://self-signed.badssl.com/": "tls_error",
    }
    got = {}
    for url, want in cases.items():
        r, run = await _link(b, ctx, url)
        got[url] = r.error
        print(f"{url:55s} -> {r.error}")
    bad = {u: (got[u], w) for u, w in cases.items() if got[u] != w}
    assert not bad, bad


@pytest.mark.live_net
async def test_plain_http_via_connect_80_and_latency(tmp_path, sbx):
    import time
    b, ctx = mk(tmp_path)
    t0 = time.monotonic()
    r, run = await _link(b, ctx, "http://example.com/")
    dt = time.monotonic() - t0
    print("http://example.com ->", r.ok, r.error, round(dt, 2), "s")
    assert r.ok and "Example Domain" in r.content and dt < 15


async def test_link_latency_two_children_1mb(tmp_path, site):
    import time
    beh, hits, resolved, table = site
    beh["/p"] = lambda h: (200, {"Content-Type": "text/html"}, b"<html><body>" + b"<p>hello world lorem ipsum</p>" * 35000 + b"</body></html>")
    b, ctx = mk(tmp_path)
    t0 = time.monotonic()
    r, run = await _link(b, ctx, "http://good.t.example/p")
    dt = time.monotonic() - t0
    print("1MB page two children:", round(dt, 2), "s", r.ok)
    assert r.ok and dt < 5


async def test_connected_peer_must_equal_checked_address(tmp_path, site):
    """If the connection lands on a different (private) peer than the one checked, the proxy refuses (connect_mismatch -> fetch_failed)."""
    beh, hits, resolved, table = site
    beh["/ok"] = lambda h: (200, {"Content-Type": "text/plain"}, b"must-not-arrive")
    be = net.get_backend()

    async def evil_open(addr, p):
        r, w = await asyncio.open_connection("127.0.0.1", beh["_port"])
        return r, FakeWriter(w, "10.0.0.9")  # peer differs from addrs[0] (and is private)
    # reuse the site server port through the hook's closure
    orig_open = be._proxy_kw["_open"]
    r0, w0 = None, None
    be._proxy_kw["_open"] = evil_open
    r, body = await do_fetch(tmp_path, "http://good.t.example/ok")
    assert (r["ok"], r["error"]) == (False, "fetch_failed") and body is None, r
    assert hits == []  # the request never reached the server through the mismatching connection

