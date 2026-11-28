"""EgressProxy parser, allowlist and address policy (AT-S4, G050-10). Injected resolver and a local upstream; no real network."""
import asyncio

import pytest

from core.sandbox.proxy import EgressProxy, addr_ok, host_allowed, is_ip_literal

pytestmark = pytest.mark.asyncio


@pytest.fixture
async def upstream():
    async def h(r, w):
        d = await r.read(100)
        w.write(b"echo:" + d)
        await w.drain()
        w.close()
    srv = await asyncio.start_server(h, "127.0.0.1", 0)
    yield srv.sockets[0].getsockname()[1]
    srv.close()
    await srv.wait_closed()


async def req(port: int, raw: bytes, send: bytes = b"") -> tuple[str, bytes, str]:
    r, w = await asyncio.open_connection("127.0.0.1", port)
    w.write(raw)
    await w.drain()
    head = await asyncio.wait_for(r.readuntil(b"\r\n\r\n"), 5)
    line = head.split(b"\r\n")[0].decode()
    reason = next((h.split(b": ")[1].decode() for h in head.split(b"\r\n") if h.startswith(b"X-Reason")), "")
    body = b""
    if send:
        w.write(send)
        body = await asyncio.wait_for(r.read(100), 5)
    w.close()
    return line, body, reason


def connect(target: str) -> bytes:
    return f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n\r\n".encode()


async def make(hosts=("ok.test",), answers=("127.0.0.1",), wildcard=False, **kw):
    async def res(host):
        return list(answers)
    p = EgressProxy("t", hosts, wildcard, _resolver=kw.pop("_resolver", res), **kw)
    await p.start()
    return p


async def test_allowed_host_echo(upstream):
    p = await make(_allow_private=True, _port=upstream)
    line, body, _ = await req(p.port, connect("ok.test:443"), b"hi")
    assert line == "HTTP/1.1 200 Connection Established" and body == b"echo:hi"
    await p.close()
    await p.close()  # idempotent


async def test_denied_forms():
    p = await make(_allow_private=True)
    cases = {
        "evil.test:443": "host_denied", "ok.test:8080": "port_denied", "ok.test:80": "port_denied", "ok.test": "port_denied",
        "127.0.0.1:443": "host_denied", "1.2.3.4:443": "host_denied", "127.1:443": "host_denied", "0x7f.1:443": "host_denied",
        "2130706433:443": "host_denied", "[::1]:443": "host_denied", "[::ffff:127.0.0.1]:443": "host_denied",
        "OK.test.evil.test:443": "host_denied", "ok.test@evil.test:443": "host_denied", "ok_test:443": "host_denied", ":443": "host_denied",
    }
    for target, why in cases.items():
        line, _, reason = await req(p.port, connect(target))
        assert line.split()[1] == "403" and reason == why, (target, line, reason)
    for m in (b"GET http://ok.test/ HTTP/1.1\r\n\r\n", b"POST / HTTP/1.1\r\n\r\n", b"CONNECT\r\n\r\n"):
        assert (await req(p.port, m))[0].split()[1] == "405"
    await p.close()


async def test_case_and_trailing_dot_normalised(upstream):
    p = await make(_allow_private=True, _port=upstream)
    for t in ("OK.TEST:443", "ok.test.:443"):
        assert (await req(p.port, connect(t)))[0].split()[1] == "200"
    await p.close()


async def test_oversize_header_431():
    p = await make()
    line, _, _ = await req(p.port, b"CONNECT ok.test:443 HTTP/1.1\r\nX: " + b"a" * 9000 + b"\r\n\r\n")
    assert line.split()[1] == "431"
    await p.close()


def test_host_allowed_wildcard():
    assert host_allowed("a.example.com", ("*.example.com",), True)
    assert host_allowed("a.b.example.com", ("*.example.com",), True)
    assert not host_allowed("example.com", ("*.example.com",), True)
    assert not host_allowed("a.example.com", ("*.example.com",), False)
    assert not host_allowed("evilexample.com", ("*.example.com",), True)
    assert not host_allowed(".example.com", ("*.example.com",), True)
    assert host_allowed("api.github.com", ("API.github.com.",), False)


BAD = ["127.0.0.1", "10.0.0.1", "172.16.0.1", "192.168.1.1", "169.254.169.254", "100.64.0.1", "0.0.0.0", "::1", "::", "fe80::1", "fc00::1",
       "::ffff:127.0.0.1", "::ffff:10.0.0.1", "::127.0.0.1", "::7f00:1", "64:ff9b::7f00:1", "64:ff9b::a9fe:a9fe", "64:ff9b::808:808",
       "64:ff9b:1::1", "2002:7f00:1::", "2002:808:808::1", "2001:0:4136:e378:8000:63bf:3fff:fdd2", "not-an-ip"]


@pytest.mark.parametrize("a", BAD)
def test_addr_ok_refuses(a):
    assert not addr_ok(a)


@pytest.mark.parametrize("a", ["93.184.216.34", "8.8.8.8", "2606:4700:4700::1111", "::ffff:8.8.8.8"])
def test_addr_ok_allows_public(a):
    assert addr_ok(a)


@pytest.mark.parametrize("a", BAD[:-1])
async def test_private_answer_gets_host_private(a):
    p = await make(answers=(a,))
    line, _, reason = await req(p.port, connect("ok.test:443"))
    assert line.split()[1] == "403" and reason == "host_private"
    await p.close()


async def test_mixed_public_and_loopback_refused_and_literals():
    p = await make(answers=("93.184.216.34", "127.0.0.1"))
    assert (await req(p.port, connect("ok.test:443")))[2] == "host_private"
    await p.close()


async def test_rebinding_connects_to_first_checked_address_never_re_resolves(upstream):
    calls, opened = [], []
    answers = [["93.184.216.34"], ["127.0.0.1"]]

    async def res(host):
        calls.append(host)
        return answers[min(len(calls) - 1, 1)]

    async def op(addr, port):
        opened.append((addr, port))
        return await asyncio.open_connection("127.0.0.1", upstream)
    p = await make(_resolver=res, _open=op)
    line, body, _ = await req(p.port, connect("ok.test:443"), b"x")
    assert line.split()[1] == "200" and body == b"echo:x"
    assert opened == [("93.184.216.34", 443)] and len(calls) == 1
    await p.close()


async def test_resolve_and_connect_failures():
    async def boom(h):
        raise OSError("nx")
    p = await make(_resolver=boom)
    assert (await req(p.port, connect("ok.test:443")))[0].split()[1] == "502"
    await p.close()
    p = await make(_allow_private=True, _port=1)  # nothing listens on port 1
    assert (await req(p.port, connect("ok.test:443")))[0].split()[1] == "502"
    await p.close()


async def test_tunnel_cap_503(upstream):
    async def hold(r, w):
        await asyncio.sleep(30)
    srv = await asyncio.start_server(hold, "127.0.0.1", 0)
    port = srv.sockets[0].getsockname()[1]
    p = await make(_allow_private=True, _port=port)
    open_ = []
    for _ in range(16):
        r, w = await asyncio.open_connection("127.0.0.1", p.port)
        w.write(connect("ok.test:443"))
        await r.readuntil(b"\r\n\r\n")
        open_.append(w)
    assert (await req(p.port, connect("ok.test:443")))[0].split()[1] == "503"
    for w in open_:
        w.close()
    await p.close()
    srv.close()


def test_ip_literal_forms():
    for h in ("127.0.0.1", "127.1", "0x7f.1", "2130706433", "1.2.3.4", "0177.0.0.1", "::1", "a.b.0x1"):
        assert is_ip_literal(h), h
    for h in ("example.com", "a1.b2.example", "pypi.org"):
        assert not is_ip_literal(h), h
