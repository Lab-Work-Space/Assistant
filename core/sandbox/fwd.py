"""Entry point inside the bwrap netns (spec 3.4, G1T075-02): `python -I -S fwd.py nproc=N [port=/run/sbx/port.sock ...] -- cmd args`.

Sets RLIMIT_NPROC for this sandbox, binds 127.0.0.1:<port> for every relay BEFORE forking (no race), forks one relay
process (single thread, selectors loop, no thread per connection) and execs cmd. Stdlib only; never imports core."""
import errno
import os
import resource
import selectors
import socket
import sys
import time

PREFIX = "/run/sbx/"
MAXC = 64      # concurrent relayed connections per sandbox; at the cap the listeners stop accepting (G1T075-03)
IDLE_S = 300   # as EgressProxy IDLE_S


def as_mb(argv: list[str]) -> int:
    """Optional `as_mb=N` head item: RLIMIT_AS in MiB (1..65536); 0 when absent."""
    for a in argv[:argv.index("--") if "--" in argv else len(argv)]:
        if a.startswith("as_mb="):
            if not a[6:].isdigit() or not 1 <= int(a[6:]) <= 65536:
                raise ValueError("fwd_usage")
            return int(a[6:])
    return 0


def parse(argv: list[str]) -> tuple[int, list[tuple[int, str]], list[str]]:
    if "--" not in argv:
        raise ValueError("fwd_usage")
    i = argv.index("--")
    head, cmd = argv[:i], argv[i + 1:]
    if not cmd or not head or not head[0].startswith("nproc="):
        raise ValueError("fwd_usage")
    nproc = int(head[0][6:])
    if not 0 <= nproc <= 65535:
        raise ValueError("fwd_usage")
    ports: list[tuple[int, str]] = []
    as_mb(argv)
    for a in head[1:]:
        if a.startswith("as_mb="):
            continue
        p, _, path = a.partition("=")
        if not p.isdigit() or not 1 <= int(p) <= 65535 or not path.startswith(PREFIX) or ".." in path or "\x00" in path:
            raise ValueError("fwd_usage")
        ports.append((int(p), path))
    return nproc, ports, cmd


class _Conn:
    __slots__ = ("s", "peer", "out", "t", "ev", "closed")

    def __init__(self, s: socket.socket):
        self.s, self.peer, self.out, self.t, self.ev, self.closed = s, None, b"", time.monotonic(), 0, False


def relay(listeners: dict[socket.socket, str], maxc: int = MAXC, idle: float = IDLE_S, tick: float = 5.0, stop=None) -> None:
    """listeners: nonblocking listening TCP socket -> unix socket path. Runs until stop.is_set() (never, in production)."""
    sel = selectors.DefaultSelector()
    conns: set[_Conn] = set()
    accepting = False

    def arm(c: _Conn) -> None:
        if c.closed:
            return
        ev = (selectors.EVENT_READ if not c.peer.out else 0) | (selectors.EVENT_WRITE if c.out else 0)
        if ev == c.ev:
            return
        if ev == 0:
            sel.unregister(c.s)
        elif c.ev == 0:
            sel.register(c.s, ev, c)
        else:
            sel.modify(c.s, ev, c)
        c.ev = ev

    def close(c: _Conn) -> None:
        for x in (c, c.peer):
            if not x.closed:
                x.closed = True
                if x.ev:
                    sel.unregister(x.s)
                x.s.close()
                conns.discard(x)

    def accept(ls: socket.socket) -> None:
        try:
            t, _ = ls.accept()
        except BlockingIOError:
            return
        except OSError as e:
            if e.errno in (errno.EMFILE, errno.ENFILE):
                time.sleep(0.05)  # fd exhaustion: do not spin on a level-triggered listener
            return
        u = None
        try:
            u = socket.socket(socket.AF_UNIX)  # EMFILE here (spec.nofile < 2*MAXC) must not end the relay loop
            t.setblocking(False)
            u.setblocking(False)
            u.connect(listeners[ls])  # target down or backlog full: refused, the child sees a closed connection
        except OSError:
            t.close()
            if u is not None:
                u.close()
            return
        a, b = _Conn(t), _Conn(u)
        a.peer, b.peer = b, a
        conns.update((a, b))
        arm(a)
        arm(b)

    try:
        last = time.monotonic()
        while not (stop is not None and stop.is_set()):
            want = len(conns) // 2 < maxc
            if want != accepting:
                for ls in listeners:
                    (sel.register(ls, selectors.EVENT_READ, None) if want else sel.unregister(ls))
                accepting = want
            for key, mask in sel.select(tick):
                c = key.data
                if c is None:
                    accept(key.fileobj)
                    continue
                if c.closed:
                    continue
                try:
                    if mask & selectors.EVENT_WRITE and c.out:
                        c.out = c.out[c.s.send(c.out):]
                    if mask & selectors.EVENT_READ and not c.peer.out:
                        data = c.s.recv(65536)
                        if not data:
                            close(c)
                            continue
                        c.peer.out += data
                    c.t = c.peer.t = time.monotonic()
                except (BlockingIOError, InterruptedError):
                    pass
                except OSError:
                    close(c)
                    continue
                arm(c)
                arm(c.peer)
            now = time.monotonic()
            if now - last >= min(tick, 5.0):
                last = now
                for c in [c for c in conns if now - c.t > idle]:
                    if not c.closed:
                        close(c)
    finally:  # tests stop the loop; production never gets here
        for c in list(conns):
            close(c)
        sel.close()


def main(argv: list[str]) -> None:
    try:
        nproc, ports, cmd = parse(argv)
    except ValueError:
        sys.exit(2)
    if nproc:  # counts only this userns's tasks since Linux 5.14 (ucounts); verified by probe R9/R10 on the VPS
        resource.setrlimit(resource.RLIMIT_NPROC, (nproc, nproc))
    if as_mb(argv):
        lim = as_mb(argv) << 20
        resource.setrlimit(resource.RLIMIT_AS, (lim, lim))
    listeners: dict[socket.socket, str] = {}
    for port, path in ports:
        ls = socket.socket()
        ls.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        ls.bind(("127.0.0.1", port))
        ls.listen(MAXC)
        ls.setblocking(False)
        listeners[ls] = path
    if listeners and os.fork() == 0:
        try:
            fd = os.open(os.devnull, os.O_RDWR)
            for n in (0, 1, 2):  # the relay must not hold the child's stdio pipes open
                os.dup2(fd, n)
            relay(listeners)
        finally:
            os._exit(0)
    for ls in listeners:
        ls.close()
    os.execvp(cmd[0], cmd)  # inherits the env the spawner chose via wrap(env=)


if __name__ == "__main__":
    main(sys.argv[1:])
