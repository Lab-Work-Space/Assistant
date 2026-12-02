"""Per-call run dir, sandboxed child wrapper and RSS watchdog for built-in tools (spec D5, 3.4.3, 3.6; Gate 1 G061, Gate 2 G2T060-05).

Layout `<data_dir>/toolruns/<32 hex>/{dl,home,tmp[,work]}`, all 0700. Only the children are write roots: `R` itself never is, so
renaming `R` out of the way (evict-first) cuts a setsid survivor off before the tree is walked and removed.
"""
import asyncio
import contextlib
import logging
import os
import secrets
import sys
from types import SimpleNamespace

from core.code import workspace
from core.code.checks import read_under
from core.jobs.kinds.artifact_build import _sh
from core.sandbox import SandboxSpec

log = logging.getLogger(__name__)
RSS_MB, RSS_POLL_S = 1024, 0.5
_ROOT: str | None = None


def root(data_dir) -> str:
    """Set (and create) `<realpath(data_dir)>/toolruns`."""
    global _ROOT
    _ROOT = os.path.join(os.path.realpath(str(data_dir)), "toolruns")
    os.makedirs(_ROOT, mode=0o700, exist_ok=True)
    return _ROOT


def _evict_rm(name: str) -> None:
    base = name.split(".del-")[0]
    dst = f"{_ROOT}/{base}.del-{secrets.token_hex(3)}"
    try:
        os.rename(f"{_ROOT}/{name}", dst)
    except FileNotFoundError:
        return
    workspace._rm_child(dst, _ROOT, base)


def cleanup() -> None:
    """Startup: remove every child of `toolruns/` evict-first. One failure never blocks the rest."""
    for n in os.listdir(_ROOT):
        try:
            _evict_rm(n)
        except Exception as e:
            log.error("tools.cleanup_failed", extra={"error": type(e).__name__})


@contextlib.contextmanager
def rundir(work: bool = False):
    """Yields SimpleNamespace(root, dl, home, tmp, work, writes); deleted evict-first in `finally`."""
    name = secrets.token_hex(16)
    r = f"{_ROOT}/{name}"
    os.mkdir(r, 0o700)
    try:
        d = {k: f"{r}/{k}" for k in ("dl", "home", "tmp") + (("work",) if work else ())}
        for p in d.values():
            os.mkdir(p, 0o700)
        yield SimpleNamespace(root=r, work=d.get("work"), writes=tuple(d.values()), **{k: v for k, v in d.items() if k != "work"})
    finally:
        _evict_rm(name)


def _own_pidns() -> str:
    try:
        return os.readlink("/proc/self/ns/pid").partition("[")[2].rstrip("]")
    except OSError:
        return ""


def _sum_rss(out: str, pgid: int, own_ns: str) -> int:
    """Rows `pid pgid rss` (BSD) or `pid pgid pidns rss` (procps). G2T075-03: on Linux also count every process
    in a pid namespace that a group member runs in (other than ours), so setsid descendants inside bwrap count."""
    rows = [f for f in (ln.split() for ln in out.splitlines()) if len(f) in (3, 4) and f[-1].isdigit()]
    nss = {f[2] for f in rows if len(f) == 4 and f[1] == str(pgid) and f[2] not in ("-", own_ns)}
    return sum(int(f[-1]) for f in rows if f[1] == str(pgid) or (len(f) == 4 and f[2] in nss))


async def _group_rss_kb(pgid: int) -> int:
    linux = sys.platform.startswith("linux")
    cols = "pid=,pgid=,pidns=,rss=" if linux else "pid=,pgid=,rss="
    p = await asyncio.create_subprocess_exec("/bin/ps", "-Ao", cols, env={"PATH": "/bin:/usr/bin"},
                                             stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
                                             stdin=asyncio.subprocess.DEVNULL)
    try:
        out, _ = await p.communicate()
    except BaseException:  # cancelled mid-poll: reap ps so no Popen/transport is left for GC
        with contextlib.suppress(ProcessLookupError):
            p.kill()
        await p.wait()
        raise
    return _sum_rss(out.decode("ascii", "replace"), pgid, _own_pidns() if linux else "")


class _Watched:
    """Backend proxy: starts the RSS watchdog when the caller attaches the pid (right after spawn). F10: no memory rlimit."""

    def __init__(self, be, rss_mb: int, st):
        self._be, self._mb, self.st, self.task = be, rss_mb, st, None
        self.name = be.name

    async def wrap(self, spec, cmd, args, env):
        w = await self._be.wrap(spec, cmd, args, env)
        attach = w.attach

        def hooked(pid: int) -> None:
            attach(pid)
            self.task = asyncio.create_task(self._watch(w, pid))
        w.attach = hooked
        return w

    async def _watch(self, w, pgid: int) -> None:
        while True:
            await asyncio.sleep(RSS_POLL_S)
            try:
                kb = await _group_rss_kb(pgid)
            except OSError:
                continue
            if kb > self._mb << 10:
                self.st.memory = True
                await w.close()
                return


async def child(be, rd, label: str, cmd: str, args: list[str], env: dict, *, read: tuple[str, ...], timeout: float,
                cpu_s: int, rss_mb: int = RSS_MB, **kw):
    """One sandboxed child over artifact_build._sh. Writes only `rd.writes` (children). `env` is explicit: never os.environ.
    SandboxSpec kwargs (hosts, public_web, fsize_mb, nofile, proxy_token, tunnels, rules) and _sh kwargs (cwd, watch, limit, cap, stdin) pass through.
    Returns _sh's result plus `.memory` (True when the watchdog killed it)."""
    sk = {k: kw.pop(k) for k in ("hosts", "public_web", "fsize_mb", "nofile", "proxy_token", "tunnels", "rules") if k in kw}
    spec = SandboxSpec(label=label, read=read, write=rd.writes, cpu_s=cpu_s, **sk)
    st = SimpleNamespace(memory=False)
    wb = _Watched(be, rss_mb, st)
    try:
        r = await _sh(wb, spec, cmd, args, env, timeout=timeout, cwd=kw.pop("cwd", rd.root), **kw)
    finally:
        if wb.task:
            wb.task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await wb.task
    r.memory = st.memory
    return r


def read_dl(rd, name: str, cap: int) -> bytes | None:
    """Host read of a child-written file under `dl/` (fd-safe, regular, nlink 1). None = refused or missing."""
    return read_under(rd.dl, (name,), cap, binary=True)
