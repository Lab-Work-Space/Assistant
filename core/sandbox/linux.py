"""Linux backend: bubblewrap (user/mount/pid/ipc/uts/net namespaces) + unix-socket relays (spec 2026-12-01-linux-sandbox-spec, TASK-075).

Fails closed: available() proves the controls inside the real unit; any failure means no backend."""
import asyncio
import logging
import os
import re
import resource
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile

from core.sandbox import SandboxSpec, SandboxUnavailable, Wrapped, cgroup
from core.sandbox.macos import _PLAIN_ENV, BAD_CHARS, LAUNCH, MacosBackend, _under, check_spec
from core.sandbox.proxy import CONNECT_TIMEOUT, ApiForward, EgressProxy

log = logging.getLogger(__name__)
BWRAP = "/usr/bin/bwrap"
FWD = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fwd.py")
MIN_BWRAP = (0, 11, 0)
ETC_RO = ("/etc/ssl", "/etc/ca-certificates", "/etc/alternatives", "/etc/localtime", "/etc/ld.so.cache", "/etc/passwd", "/etc/group",
          "/etc/nsswitch.conf", "/etc/hosts", "/etc/fonts", "/etc/mime.types")
SBX = "/run/sbx"
NPROC = 128          # per-sandbox task cap (G1T075-02); the unit has TasksMax=256, probes R9/R10 confirm the headroom
MASK_BYTES = 1024    # dir masks are tmpfs of one page, remounted read-only (G1T075-05)
# Self-tool (tmpfs_mb) sandbox, G2T088-02: RLIMIT_AS misses memfd/shm/tmpfs pages, so every call also runs in its own cgroup leaf
# (core.sandbox.cgroup: memory.max SELF_CALL_MB, swap 0, pids.max); two calls (runner Semaphore) = 512 MiB counted in core.config._check_memory.
# RLIMIT_NPROC counts every task of the sandbox uid in its own userns (threads too).
AS_MB = 128          # RLIMIT_AS (per process), set by fwd.py
SELF_NPROC = 6       # replaces NPROC for tmpfs_mb sandboxes
TMPFS_MAX_MB = 256
SHM_MB = {"": 1, "chromium": 64, "deno": 1}
# G1T075-08: build_argv may only emit these options
ALLOWED_OPTS = frozenset({"--unshare-user", "--unshare-ipc", "--unshare-pid", "--unshare-net", "--unshare-uts", "--disable-userns",
                          "--die-with-parent", "--cap-drop", "--ro-bind", "--ro-bind-try", "--symlink", "--proc", "--dev", "--size",
                          "--tmpfs", "--bind", "--remount-ro"})

# whole-path refusals on top of MacosBackend._check_paths
_LIN_ANCESTOR = ("/etc/employee", "/etc/searxng", "/var/lib", "/var/log", "/run", "/proc", "/sys", "/dev", "/etc", "/usr")
_LIN_TREE = ("/etc/employee", "/etc/searxng", "/proc", "/sys", "/run", "/dev", "/home", "/root")


def _base_python() -> str:
    return os.path.realpath(sys.executable)


def build_argv(read, write, masks, sock_dir: str, ports, shm_mb: int, cmd: str, args, *, base_python: str | None = None,
               tmpfs=(), tmpfs_mb: int = 0) -> list[str]:
    """Pure. read/write: realpaths; masks: [("dir"|"file", path)]; sock_dir "" means no relay socket dir. Order matters (spec 3.2)."""
    a = [BWRAP, "--unshare-user", "--unshare-ipc", "--unshare-pid", "--unshare-net", "--unshare-uts", "--disable-userns",
         "--die-with-parent", "--cap-drop", "ALL", "--ro-bind", "/usr", "/usr"]
    for d in ("bin", "sbin", "lib", "lib64"):
        a += ["--symlink", os.readlink("/" + d), "/" + d] if os.path.islink("/" + d) else ["--ro-bind-try", "/" + d, "/" + d]
    for e in ETC_RO:
        a += ["--ro-bind-try", e, e]
    a += ["--proc", "/proc", "--dev", "/dev", "--size", str(int(shm_mb) * 1024 * 1024), "--tmpfs", "/dev/shm", "--remount-ro", "/dev"]
    for p in sorted(set(read), key=len):
        a += ["--ro-bind", p, p]
    for p in sorted(set(write), key=len):
        a += ["--bind", p, p]
    if ports:
        a += ["--ro-bind", sock_dir, SBX]
    for p in dict.fromkeys(tmpfs if tmpfs_mb else ()):  # writable scratch that dies with the sandbox; never a host dir
        a += ["--size", str(int(tmpfs_mb) * 1024 * 1024), "--tmpfs", p]
    a += ["--ro-bind", FWD, FWD]  # fwd.py is the entry of every wrap (G1T075-02: it sets RLIMIT_NPROC)
    for kind, m in masks:
        a += ["--size", str(MASK_BYTES), "--tmpfs", m, "--remount-ro", m] if kind == "dir" else ["--ro-bind", "/dev/null", m]
    a += ["--remount-ro", "/", "--", base_python or _base_python(), "-I", "-S", FWD, f"nproc={SELF_NPROC if tmpfs_mb else NPROC}", *([f"as_mb={AS_MB}"] if tmpfs_mb else [])]
    a += [f"{int(p)}={SBX}/{int(p)}.sock" for p in ports]
    return a + ["--", cmd, *args]


def pick_masks(deny, sources) -> list[tuple[str, str]]:
    """deny entries that exist on the host and lie under a bound source, plus bound sources that lie under a deny entry; never creates a host file (G1T075-04)."""
    out: list[tuple[str, str]] = []
    for k, p in deny:
        if k == "regex" or not os.path.lexists(p):
            continue
        rp = os.path.realpath(p)
        if not os.path.lexists(rp):
            continue
        if any(_under(rp, s) for s in sources):
            out.append(("dir" if os.path.isdir(rp) else "file", rp))
        # a source below a deny entry (macOS denies it by subpath): hide the source itself
        out += [("dir" if os.path.isdir(s) else "file", s) for s in sources if s != rp and _under(s, rp) and os.path.lexists(s)]
    out = sorted(set(out), key=lambda m: len(m[1]))
    dirs: list[str] = []
    res = []
    for k, p in out:
        if any(_under(p, d) for d in dirs):
            continue  # already hidden by a parent mask
        if k == "dir":
            dirs.append(p)
        res.append((k, p))
    return res


class _Relays:
    """Host side of the unix-socket relays: one listener per allowed port, one shared cap per wrap (G1T075-03)."""

    def __init__(self, ports, cap: int):
        self.ports, self.cap = list(ports), cap
        self.dir = ""
        self._socks: list[socket.socket] = []
        self._tasks: set[asyncio.Task] = set()
        self._sem = asyncio.Semaphore(cap)

    async def start(self) -> str:
        self.dir = os.path.realpath(tempfile.mkdtemp(prefix="sbx"))  # 0700
        try:
            for p in self.ports:
                path = f"{self.dir}/{p}.sock"
                if len(path) >= 108:
                    raise ValueError("sandbox_spec_invalid")
                s = socket.socket(socket.AF_UNIX)
                self._socks.append(s)
                s.bind(path)
                s.listen(16)
                s.setblocking(False)
                self._tasks.add(asyncio.create_task(self._accept(s, p)))
        except BaseException:
            await self.close()
            raise
        return self.dir

    async def _accept(self, ls: socket.socket, port: int) -> None:
        loop = asyncio.get_running_loop()
        while True:
            await self._sem.acquire()  # at the cap we stop accepting; waiting clients sit in the listen backlog
            try:
                conn, _ = await loop.sock_accept(ls)
            except BaseException:
                self._sem.release()
                raise
            t = asyncio.create_task(self._serve(conn, port))
            self._tasks.add(t)
            t.add_done_callback(self._tasks.discard)

    async def _serve(self, conn: socket.socket, port: int) -> None:
        w = uw = None
        try:
            conn.setblocking(False)
            r, w = await asyncio.open_unix_connection(sock=conn)
            ur, uw = await asyncio.wait_for(asyncio.open_connection("127.0.0.1", port), CONNECT_TIMEOUT)
            await asyncio.gather(EgressProxy._pipe(r, uw), EgressProxy._pipe(ur, w))
        except (OSError, asyncio.TimeoutError):  # target down: the unix connection is closed
            pass
        finally:
            for x in (w, uw):
                if x is not None:
                    x.close()
            if w is None:
                conn.close()
            self._sem.release()

    async def close(self) -> None:
        tasks, self._tasks = list(self._tasks), set()
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        for s in self._socks:
            s.close()
        self._socks = []
        if self.dir:
            shutil.rmtree(self.dir, ignore_errors=True)


_PROBE = r"""
import os, socket, sys
sentinel, wdir, port, pidns, netns = sys.argv[1:6]
bad = []
try:
    open(sentinel).read(); bad.append("probe_read_allowed")
except OSError:
    pass
c = socket.socket(); c.settimeout(3)
try:
    c.connect(("127.0.0.1", int(port))); bad.append("probe_net_allowed")
except OSError:
    pass
try:
    os.unshare(os.CLONE_NEWUSER); bad.append("probe_userns_allowed")
except OSError:
    pass
if os.readlink("/proc/self/ns/pid") == pidns or os.readlink("/proc/self/ns/net") == netns:
    bad.append("probe_ns_shared")
try:
    open(os.path.join(wdir, "x"), "w").write("1")
except OSError:
    bad.append("probe_write")
try:
    open("/x", "w").write("1"); bad.append("probe_write")
except OSError:
    pass
print("ok" if not bad else ",".join(bad))
"""


class LinuxBackend(MacosBackend):
    name = "linux"

    def __init__(self, paths, _proxy_kw: dict | None = None):
        super().__init__(paths, _proxy_kw)
        self._avail = False

    # ------------------------------------------------------------ detection (D6)
    def _pre(self) -> None:
        """Steps 1-3: binary, version, real build_argv runs /usr/bin/true. Raises SandboxUnavailable(reason)."""
        if not os.path.isfile(BWRAP) or not os.access(BWRAP, os.X_OK):
            raise SandboxUnavailable("bwrap_missing")
        if os.stat(BWRAP).st_mode & stat.S_ISUID:
            raise SandboxUnavailable("bwrap_setuid")
        out = subprocess.run([BWRAP, "--version"], capture_output=True, text=True, timeout=20, env=_PLAIN_ENV).stdout
        m = re.search(r"(\d+)\.(\d+)\.(\d+)", out)
        if not m or tuple(int(x) for x in m.groups()) < MIN_BWRAP:
            raise SandboxUnavailable("bwrap_too_old")
        r = subprocess.run([sys.executable, "-I", "-S", LAUNCH, "10", "1", "64", "--", *build_argv([], [], [], "", [], 1, "/usr/bin/true", [])],
                           capture_output=True, timeout=20, env=_PLAIN_ENV, cwd="/usr")
        if r.returncode != 0:
            raise SandboxUnavailable("bwrap_refused")

    def _probe_run(self) -> str:
        """Step 4 (+ G1T075-06): one base-python child through launch.py -> bwrap -> fwd; returns its stdout line."""
        with tempfile.TemporaryDirectory() as d, tempfile.TemporaryDirectory() as e, socket.socket() as ls:
            d, e = os.path.realpath(d), os.path.realpath(e)
            sentinel = os.path.join(e, "sentinel")
            with open(sentinel, "w") as f:
                f.write("x")
            ls.bind(("127.0.0.1", 0))
            ls.listen(1)
            argv = build_argv([], [d], [], "", [], 1, _base_python(), ["-I", "-S", "-c", _PROBE, sentinel, d, str(ls.getsockname()[1]),
                                                                       os.readlink("/proc/self/ns/pid"), os.readlink("/proc/self/ns/net")])
            r = subprocess.run([sys.executable, "-I", "-S", LAUNCH, "10", "1", "64", "--", *argv], capture_output=True, text=True,
                               timeout=20, env=_PLAIN_ENV, cwd=d)
            return r.stdout.strip() if r.returncode == 0 else "probe_failed"

    def available(self) -> bool:
        try:
            self._pre()
            res = self._probe_run()
            if res != "ok":
                raise SandboxUnavailable(res or "probe_failed")
            self._avail = True
            return True
        except Exception as e:  # any failure fails closed
            log.error("sandbox.unavailable reason=%s", e)
            return False

    # ------------------------------------------------------------ paths
    def _check_paths(self, kind: str, paths) -> list[str]:
        out = super()._check_paths(kind, paths)
        pr = self.paths.project_root
        for rp in out:
            if any(_under(f, rp) for f in _LIN_ANCESTOR) or any(_under(rp, t) or _under(t, rp) for t in _LIN_TREE):
                raise ValueError("sandbox_path_forbidden")
            if rp != pr and _under(rp, pr) and rp[len(pr):].lstrip("/").split("/", 1)[0].startswith(".env"):  # G1T075-04
                raise ValueError("sandbox_path_forbidden")
        return out

    # ------------------------------------------------------------ wrap
    async def wrap(self, spec: SandboxSpec, cmd: str, args: list[str], env: dict[str, str]) -> Wrapped:
        extra = check_spec(spec, cmd)
        if not self._avail and not self.available():
            raise SandboxUnavailable("sandbox_unavailable")
        reads = list(self._check_paths("read", spec.read))
        if extra:
            reads += self._check_paths("read", extra["reads"])
        wr = self._check_paths("write", spec.write)
        masks = pick_masks(self._deny(spec.label), reads + wr)
        shm = SHM_MB.get(spec.rules, 1)
        scratch: tuple[str, ...] = ()
        if spec.tmpfs_mb:
            scratch = (env.get("HOME", ""), env.get("TMPDIR", ""))
            if not 0 < spec.tmpfs_mb <= TMPFS_MAX_MB or any(not p.startswith("/") or ".." in p.split("/") or BAD_CHARS.search(p) for p in scratch):
                raise ValueError("sandbox_spec_invalid")
        proxy = api = relays = None
        leaf = ""
        ports: list[int] = list(dict.fromkeys(spec.local_ports))  # duplicates would be EADDRINUSE in fwd
        env = {k: v for k, v in env.items() if not k.upper().endswith("_PROXY")}
        try:
            if spec.hosts or spec.public_web:
                proxy = EgressProxy(spec.label, spec.hosts, spec.wildcard_ok, public=spec.public_web,
                                    token=spec.proxy_token or None, max_tunnels=spec.tunnels, **self._proxy_kw)
                p = await proxy.start()
                ports.append(p)
                u = f"http://127.0.0.1:{p}"
                env.update(HTTPS_PROXY=u, HTTP_PROXY=u, https_proxy=u, http_proxy=u, NO_PROXY="127.0.0.1", no_proxy="127.0.0.1")
                if os.path.basename(cmd) == "node":
                    env["NODE_USE_ENV_PROXY"] = "1"
            if spec.api:
                api = ApiForward(spec.api, spec.label)
                p = await api.start()
                ports.append(p)
                env["ANTHROPIC_BASE_URL"] = f"http://127.0.0.1:{p}"
                env["ANTHROPIC_API_KEY"] = "sk-ant-sandbox-placeholder"
            sock_dir = ""
            if ports:
                soft = resource.getrlimit(resource.RLIMIT_NOFILE)[0]  # ~4 bot fds per relayed connection (unix + tcp, proxy accept + upstream)
                relays = _Relays(ports, max(4, min(64, soft // 64)))
                sock_dir = await relays.start()
            leaf = cgroup.new_leaf() if spec.tmpfs_mb else ""  # fail closed: SandboxUnavailable when the delegated cgroup is not set up
            argv = ["-I", "-S", LAUNCH, str(int(spec.cpu_s)), str(int(spec.fsize_mb)), str(int(spec.nofile)), *([f"cg={leaf}"] if leaf else []), "--",
                    *build_argv(reads, wr, masks, sock_dir, ports, shm, cmd, args, tmpfs=scratch, tmpfs_mb=spec.tmpfs_mb)]
        except BaseException:
            for x in (relays, proxy, api):
                if x:
                    await x.close()
            if leaf:
                await cgroup.remove(leaf)
            raise
        w = Wrapped(cmd=sys.executable, args=argv, env=env, close=None, meter=api.meter if api else None)  # type: ignore[arg-type]
        closed = False

        async def close() -> None:
            nonlocal closed
            if closed:
                return
            closed = True
            if w.pgid > 1:  # killpg also reaches bwrap and everything sharing the pgid; pid-ns teardown gets the setsid leftovers
                try:
                    os.killpg(w.pgid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    try:
                        os.kill(w.pgid, signal.SIGKILL)
                    except (ProcessLookupError, PermissionError):
                        pass
            for x in (relays, proxy, api):
                if x:
                    await x.close()
            if leaf:
                await cgroup.remove(leaf)  # cgroup.kill reaches any setsid/escaped task, then rmdir

        w.close = close
        return w
