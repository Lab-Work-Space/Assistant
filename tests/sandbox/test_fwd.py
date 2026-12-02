"""fwd.py (netns side) + the host unix relay, end to end over a temp unix socket (TASK-075, G1T075-02/03)."""
import asyncio
import os
import socket
import subprocess
import sys
import threading

import pytest

from core.sandbox import fwd
from core.sandbox.linux import _Relays

FWD_PY = fwd.__file__


def test_parse():
    assert fwd.parse(["nproc=128", "18888=/run/sbx/18888.sock", "--", "/bin/x", "a"]) == (128, [(18888, "/run/sbx/18888.sock")], ["/bin/x", "a"])
    assert fwd.parse(["nproc=0", "--", "x"]) == (0, [], ["x"])
    for bad in (["--", "x"], ["nproc=1"], ["nproc=1", "--"], ["nproc=1", "0=/run/sbx/0.sock", "--", "x"], ["nproc=1", "70000=/run/sbx/a", "--", "x"],
                ["nproc=1", "5=/tmp/a.sock", "--", "x"], ["nproc=1", "5=/run/sbx/../x", "--", "x"], ["nproc=-1", "--", "x"], ["x=/run/sbx/a", "--", "x"]):
        with pytest.raises(ValueError):
            fwd.parse(bad)


def test_main_execs_cmd_and_rejects_bad_args():
    r = subprocess.run([sys.executable, "-I", "-S", FWD_PY, "nproc=0", "--", "/bin/echo", "hi"], capture_output=True, text=True, timeout=20)
    assert (r.returncode, r.stdout) == (0, "hi\n")
    assert subprocess.run([sys.executable, "-I", "-S", FWD_PY, "bad"], capture_output=True, timeout=20).returncode == 2


async def _echo_server():
    async def h(r, w):
        try:
            while d := await r.read(65536):
                w.write(d)
                await w.drain()
        except OSError:
            pass
        finally:
            w.close()
    s = await asyncio.start_server(h, "127.0.0.1", 0)
    return s, s.sockets[0].getsockname()[1]


class Chain:
    """echo server <- host relay (unix) <- fwd.relay thread (tcp listener): what the child sees is `self.port`."""

    def __init__(self, cap=8, maxc=64):
        self.cap, self.maxc = cap, maxc

    async def __aenter__(self):
        self.echo, eport = await _echo_server()
        self.rel = _Relays([eport], self.cap)
        d = await self.rel.start()
        self.ls = socket.socket()
        self.ls.bind(("127.0.0.1", 0))
        self.ls.listen(64)
        self.ls.setblocking(False)
        self.port = self.ls.getsockname()[1]
        self.stop = threading.Event()
        self.th = threading.Thread(target=fwd.relay, args=({self.ls: f"{d}/{eport}.sock"},), kwargs=dict(maxc=self.maxc, tick=0.05, stop=self.stop))
        self.th.start()
        self.eport, self.dir = eport, d
        return self

    async def __aexit__(self, *a):
        self.stop.set()
        await asyncio.to_thread(self.th.join, 5)
        self.ls.close()
        await self.rel.close()
        self.echo.close()
        await self.echo.wait_closed()


async def _ping(port, msg=b"hello", timeout=2.0):
    r, w = await asyncio.open_connection("127.0.0.1", port)
    try:
        w.write(msg)
        await w.drain()
        return await asyncio.wait_for(r.readexactly(len(msg)), timeout), (r, w)
    except BaseException:
        w.close()
        raise


async def test_end_to_end_roundtrip_and_big_payload():
    async with Chain() as c:
        got, (r, w) = await _ping(c.port)
        assert got == b"hello"
        big = os.urandom(3 * 1024 * 1024)  # exceeds every socket buffer: exercises the backpressure path both ways
        async def send():
            w.write(big)
            await w.drain()
        t = asyncio.create_task(send())
        assert await asyncio.wait_for(r.readexactly(len(big)), 30) == big
        await t
        w.close()


async def test_fwd_is_single_threaded_and_capped():
    base = threading.active_count()
    async with Chain(maxc=2) as c:
        a, (ra, wa) = await _ping(c.port, b"a")
        b, (rb, wb) = await _ping(c.port, b"b")
        assert threading.active_count() == base + 1  # the relay loop only: no thread per connection
        r3, w3 = await asyncio.open_connection("127.0.0.1", c.port)  # third connection stays in the kernel backlog
        w3.write(b"c")
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(r3.readexactly(1), 0.4)
        wa.close()  # a slot frees up: the listener accepts again
        assert await asyncio.wait_for(r3.readexactly(1), 3) == b"c"
        for w in (wb, w3):
            w.close()


async def test_host_relay_cap_does_not_accept_past_the_limit():
    async with Chain(cap=1) as c:
        host = [await asyncio.open_unix_connection(f"{c.dir}/{c.eport}.sock") for _ in range(2)]
        for _, w in host:
            w.write(b"x")
        assert await asyncio.wait_for(host[0][0].readexactly(1), 2) == b"x"
        with pytest.raises(asyncio.TimeoutError):  # second is queued, not served
            await asyncio.wait_for(host[1][0].readexactly(1), 0.4)
        host[0][1].close()
        assert await asyncio.wait_for(host[1][0].readexactly(1), 3) == b"x"
        host[1][1].close()


async def test_target_down_closes_the_connection_and_close_cleans_up():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    dead = s.getsockname()[1]
    s.close()
    rel = _Relays([dead], 4)
    d = await rel.start()
    r, w = await asyncio.open_unix_connection(f"{d}/{dead}.sock")
    assert await asyncio.wait_for(r.read(10), 5) == b""
    w.close()
    assert oct(os.stat(d).st_mode & 0o777) == "0o700"
    await rel.close()
    await rel.close()
    assert not os.path.exists(d)


def test_main_sets_nproc_before_exec():
    code = "import resource;print(resource.getrlimit(resource.RLIMIT_NPROC))"
    r = subprocess.run([sys.executable, "-I", "-S", FWD_PY, "nproc=1000", "--", sys.executable, "-I", "-S", "-c", code], capture_output=True, text=True, timeout=20)
    assert r.returncode == 0 and r.stdout.strip() == "(1000, 1000)", r


# ---- tester additions (TASK-075): exploratory relay behaviours the first build left untested

async def test_abrupt_peer_close_frees_the_slot_and_relay_keeps_serving():
    async with Chain(maxc=1) as c:
        r, w = await asyncio.open_connection("127.0.0.1", c.port)
        w.write(b"x" * 100000)  # data in flight, then reset (SO_LINGER 0 sends RST)
        s = w.get_extra_info("socket")
        s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, __import__("struct").pack("ii", 1, 0))
        w.transport.abort()
        got, (r2, w2) = await _ping(c.port, b"after", timeout=5)  # cap is 1: only works if the reset connection was released
        assert got == b"after"
        w2.close()
        assert c.th.is_alive()


async def test_fwd_target_socket_gone_closes_child_connection_and_relay_survives():
    async with Chain() as c:
        os.unlink(f"{c.dir}/{c.eport}.sock")  # host relay vanished
        r, w = await asyncio.open_connection("127.0.0.1", c.port)
        assert await asyncio.wait_for(r.read(10), 3) == b""
        w.close()
        assert c.th.is_alive()


async def test_idle_connection_is_closed_after_idle_s():
    echo, eport = await _echo_server()
    rel = _Relays([eport], 4)
    d = await rel.start()
    ls = socket.socket()
    ls.bind(("127.0.0.1", 0))
    ls.listen(8)
    ls.setblocking(False)
    stop = threading.Event()
    th = threading.Thread(target=fwd.relay, args=({ls: f"{d}/{eport}.sock"},), kwargs=dict(idle=0.3, tick=0.05, stop=stop))
    th.start()
    try:
        got, (r, w) = await _ping(ls.getsockname()[1])
        assert got == b"hello"
        assert await asyncio.wait_for(r.read(10), 5) == b""  # idle timeout closed it; a missing idle check hangs here
        w.close()
    finally:
        stop.set()
        await asyncio.to_thread(th.join, 5)
        ls.close()
        await rel.close()
        echo.close()


async def test_fd_exhaustion_on_the_unix_side_drops_one_connection_and_relay_survives(monkeypatch):
    """G2T075-02: socket() EMFILE inside accept() closes that connection only (nofile=64 children reach it below MAXC)."""
    real, fails = socket.socket, [1]

    def sock(*a, **k):
        if a and a[0] == socket.AF_UNIX and fails:
            fails.pop()
            raise OSError(24, "Too many open files")
        return real(*a, **k)

    async with Chain() as c:
        monkeypatch.setattr(fwd.socket, "socket", sock)
        r, w = await asyncio.open_connection("127.0.0.1", c.port)
        assert await asyncio.wait_for(r.read(10), 3) == b""
        w.close()
        assert c.th.is_alive()
        got, (r2, w2) = await _ping(c.port, b"after", timeout=5)
        assert got == b"after"
        w2.close()
