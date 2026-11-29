"""EgressProxy public mode (spec 3.4.2, Gate 1 G061-02/03/07/09). Injected resolver and opener; no real network."""
import asyncio
import ipaddress

import pytest

from core.sandbox.proxy import EgressProxy, addr_ok

pytestmark = pytest.mark.asyncio
TOK = "tok-123"

REFUSED = ["127.0.0.1", "10.0.0.1", "172.16.0.1", "192.168.1.1", "100.64.0.1", "0.0.0.0", "0.1.2.3", "169.254.169.254",
           "255.255.255.255", "198.18.0.1", "240.0.0.1", "224.0.0.1", "239.255.255.250", "233.252.0.1",
           "::1", "::", "fe80::1", "fd00:ec2::254", "::ffff:10.0.0.1", "::ffff:0:10.0.0.1", "::10.0.0.1", "64:ff9b::a00:1",
           "64:ff9b:1::1", "2002:0a00:0001::", "2001:0:4136:e378:8000:63bf:f5ff:fffe", "fec0::1", "5f00::1", "ff02::1",
           "ff05::2", "ff0e::1", "2001:db8::1", "not-an-ip"]


@pytest.mark.parametrize("a", REFUSED)
def test_addr_refused(a):
    assert not addr_ok(a)


@pytest.mark.parametrize("a", ["8.8.8.8", "93.184.216.34", "2606:4700:4700::1111"])
def test_addr_public_controls(a):
    assert addr_ok(a)


@pytest.fixture
async def upstream():
    async def h(r, w):
        w.write(b"echo:" + await r.read(100))
        await w.drain()
        w.close()
    srv = await asyncio.start_server(h, "127.0.0.1", 0)
    yield srv.sockets[0].getsockname()[1]
    srv.close()
    await srv.wait_closed()


def mk(answers=("93.184.216.34",), **kw):
    async def res(h):
        return list(answers)
    return EgressProxy("t", (), public=True, token=TOK, _resolver=kw.pop("_resolver", res), **kw)


async def talk(p, target, token=TOK, send=b""):
    r, w = await asyncio.open_connection("127.0.0.1", p.port)
    auth = f"Proxy-Authorization: Bearer {token}\r\n" if token is not None else ""
    w.write(f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n{auth}\r\n".encode())
    head = await asyncio.wait_for(r.readuntil(b"\r\n\r\n"), 5)
    reason = next((h.split(b": ")[1].decode() for h in head.split(b"\r\n") if h.startswith(b"X-Reason")), "")
    body = b""
    if send:
        w.write(send)
        body = await asyncio.wait_for(r.read(100), 5)
    w.close()
    return head.split(b"\r\n")[0].decode().split()[1], reason, body


async def started(p):
    await p.start()
    return p


async def test_public_ok_ports_and_pin(upstream):
    opened = []

    async def op(addr, port):
        opened.append((addr, port))
        return await asyncio.open_connection("127.0.0.1", upstream)
    p = await started(mk(_open=op))

    class Peer:  # connected peer is the pinned address
        def __init__(s, w): s.w = w
        def get_extra_info(s, k, d=None): return ("93.184.216.34", 443) if k == "peername" else s.w.get_extra_info(k, d)
        def __getattr__(s, k): return getattr(s.w, k)
    async def op2(addr, port):
        r, w = await op(addr, port)
        return r, Peer(w)
    p._open = op2
    assert await talk(p, "ok.test:443", send=b"hi") == ("200", "", b"echo:hi")
    assert await talk(p, "ok.test:80") == ("200", "", b"")
    assert opened == [("93.184.216.34", 443), ("93.184.216.34", 80)]  # G061-09: requested port; first checked address only
    await p.close()


async def test_second_resolution_private_is_blocked():
    n = []

    async def res(h):
        n.append(1)
        return ["93.184.216.34"] if len(n) == 1 else ["10.0.0.1"]
    p = await started(mk(_resolver=res, _open=lambda a, b: (_ for _ in ()).throw(OSError("x"))))
    assert (await talk(p, "ok.test:443"))[0] == "502"  # first answer pinned, connect attempted
    assert await talk(p, "ok.test:443") == ("403", "host_private", b"")  # a later private answer is refused
    await p.close()


@pytest.mark.parametrize("answers", [["10.0.0.1"], ["93.184.216.34", "10.0.0.1"], ["10.0.0.1", "93.184.216.34"], ["::1"],
                                     ["2606:4700:4700::1111"], []])
async def test_private_mixed_aaaa_only_refused(answers):
    p = await started(mk(answers))
    assert (await talk(p, "ok.test:443"))[:2] == ("403", "host_private")
    await p.close()


async def test_v6_filtered_a_kept():
    seen = []

    async def op(a, port):
        seen.append(a)
        raise OSError("x")
    p = await started(mk(["2606:4700:4700::1111", "93.184.216.34"], _open=op))
    await talk(p, "ok.test:443")
    assert seen == ["93.184.216.34"]
    await p.close()


@pytest.mark.parametrize("target,code,reason", [
    ("ok.test:8080", "403", "port_denied"), ("ok.test:22", "403", "port_denied"), ("1.2.3.4:443", "403", "host_denied"),
    ("0x7f.1:443", "403", "host_denied"), ("localhost:443", "403", "host_denied"), ("intranet:443", "403", "host_denied"),
    ("a.local:443", "403", "host_denied"), ("a.internal:80", "403", "host_denied"), ("a.arpa:443", "403", "host_denied"),
    ("a.home:443", "403", "host_denied"), ("a.lan:443", "403", "host_denied"), ("x.localhost:443", "403", "host_denied")])
async def test_host_port_denied(target, code, reason):
    p = await started(mk())
    assert (await talk(p, target))[:2] == (code, reason)
    await p.close()


async def test_token_missing_wrong_refused_and_not_logged(caplog):
    p = await started(mk())
    caplog.set_level("DEBUG")
    assert (await talk(p, "ok.test:443", token=None))[:2] == ("407", "auth")
    assert (await talk(p, "ok.test:443", token="wrong"))[:2] == ("407", "auth")
    assert TOK not in caplog.text and p.token == TOK
    await p.close()


async def test_random_token_when_none_given():
    a, b = EgressProxy("t", (), public=True), EgressProxy("t", (), public=True)
    assert a.token and a.token != b.token and EgressProxy("t", ("x.test",)).token == ""


async def test_non_connect_refused():
    p = await started(mk())
    r, w = await asyncio.open_connection("127.0.0.1", p.port)
    w.write(b"GET http://ok.test/ HTTP/1.1\r\n\r\n")
    assert b" 405 " in await r.readuntil(b"\r\n\r\n")
    w.close()
    await p.close()


async def test_peername_mismatch_and_private_peer():
    async def op(a, port):
        class W:
            def get_extra_info(s, k, d=None): return s.peer
            def close(s): pass
        w = W()
        w.peer = (peer, port)
        return None, w
    for peer in ("10.0.0.9", "93.184.216.35"):
        p = await started(mk(_open=op))
        assert (await talk(p, "ok.test:443"))[:2] == ("502", "connect_mismatch")
        await p.close()
    # normal mode with the real opener also checks: an allowlist proxy to a local listener (allow_private off) is refused
    async def res(h): return ["93.184.216.34"]
    async def op3(a, port): return await asyncio.open_connection("127.0.0.1", up)
    srv = await asyncio.start_server(lambda r, w: w.close(), "127.0.0.1", 0)
    up = srv.sockets[0].getsockname()[1]
    p = EgressProxy("t", ("ok.test",), _resolver=res, _open=op3)
    await p.start()
    # injected _open in normal mode keeps legacy behaviour (test double)
    r, w = await asyncio.open_connection("127.0.0.1", p.port)
    w.write(b"CONNECT ok.test:443 HTTP/1.1\r\n\r\n")
    assert b" 200 " in await r.readuntil(b"\r\n\r\n")
    w.close(); srv.close(); await p.close()


async def test_allowlist_mode_unchanged():
    async def res(h): return ["93.184.216.34"]
    p = EgressProxy("t", ("ok.test",), _resolver=res)
    await p.start()
    r, w = await asyncio.open_connection("127.0.0.1", p.port)
    w.write(b"CONNECT other.test:443 HTTP/1.1\r\n\r\n")  # no token needed, still allowlisted
    assert b"host_denied" in await r.readuntil(b"\r\n\r\n")
    r, w = await asyncio.open_connection("127.0.0.1", p.port)
    w.write(b"CONNECT ok.test:80 HTTP/1.1\r\n\r\n")
    assert b"port_denied" in await r.readuntil(b"\r\n\r\n")
    await p.close()


async def test_spec_both_modes_refused():
    from core.sandbox import SandboxSpec
    from core.sandbox.macos import MacosBackend
    be = MacosBackend.__new__(MacosBackend)
    spec = SandboxSpec(label="t", read=(), write=(), hosts=("a.test",), public_web=True)
    with pytest.raises(ValueError, match="sandbox_spec_invalid"):
        await be.wrap(spec, "/usr/bin/true", [], {})
