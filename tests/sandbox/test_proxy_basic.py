"""EgressProxy Basic auth, challenge logging and max_tunnels (G062-10, spec 3.2)."""
import asyncio
import base64

import pytest

from core.sandbox.proxy import EgressProxy

TOK = "tok-123"


def mk(**kw):
    async def res(h):
        return ["93.184.216.34"]
    return EgressProxy("t", (), public=True, token=TOK, _resolver=res, **kw)


async def raw(p, auth_lines: bytes):
    r, w = await asyncio.open_connection("127.0.0.1", p.port)
    w.write(b"CONNECT ok.test:443 HTTP/1.1\r\nHost: ok.test:443\r\n" + auth_lines + b"\r\n")
    head = await asyncio.wait_for(r.readuntil(b"\r\n\r\n"), 5)
    w.close()
    return head


def basic(t=TOK):
    return b"Proxy-Authorization: Basic " + base64.b64encode(b"tool:" + t.encode()) + b"\r\n"


async def refused_head(p, line):
    head = await raw(p, line)
    assert head.startswith(b"HTTP/1.1 407") and b'Proxy-Authenticate: Basic realm="sandbox"' in head
    return head


@pytest.mark.parametrize("line", [
    b"", basic("wrong"), b"Proxy-Authorization: basic " + base64.b64encode(b"tool:" + TOK.encode()) + b"\r\n",
    b"Proxy-Authorization: bearer " + TOK.encode() + b"\r\n",
    b"Proxy-Authorization: Basic " + base64.b64encode(b"user:" + TOK.encode()) + b"\r\n",
    b"Proxy-Authorization: Bearer \xff\xfe\r\n", b"Proxy-Authorization: Basic \xc3\xa9\r\n"])
async def test_refused_with_challenge(line, caplog):
    p = mk()
    await p.start()
    caplog.set_level("INFO")
    await refused_head(p, line)
    await p.close()
    rec = [r for r in caplog.records if "sandbox.egress" in r.getMessage()]
    assert len(rec) == 1 and TOK not in caplog.text and "ok.test" not in caplog.text
    if line == b"":
        assert rec[0].levelname == "INFO" and "reason=auth_challenge" in rec[0].getMessage()
    else:
        assert rec[0].levelname == "WARNING" and "reason=auth " in rec[0].getMessage()


@pytest.mark.parametrize("line", [basic(), b"Proxy-Authorization: Bearer " + TOK.encode() + b"\r\n"])
async def test_accepted(line):
    p = mk(_open=lambda a, port: (_ for _ in ()).throw(OSError("x")))
    await p.start()
    head = await raw(p, line)
    assert not head.startswith(b"HTTP/1.1 407")  # passed auth (502: the opener refuses)
    await p.close()


async def test_max_tunnels():
    ev = asyncio.Event()

    async def op(a, port):
        await ev.wait()
        raise OSError("x")
    p = mk(_open=op, max_tunnels=1)
    await p.start()
    assert p.max_tunnels == 1 and mk().max_tunnels == 16
    t1 = asyncio.create_task(raw(p, basic()))
    await asyncio.sleep(0.3)
    head = await raw(p, basic())
    assert head.startswith(b"HTTP/1.1 503") and b"tunnel_limit" in head
    ev.set()
    await t1
    await p.close()
