"""OS sandbox layer (spec 3.10). Interface is pasted verbatim from the spec so T2/T4/T5 can code against it."""
import functools
import logging
import sys
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Protocol

log = logging.getLogger(__name__)


class SandboxUnavailable(RuntimeError):
    pass


@dataclass(frozen=True)
class ApiForwardCfg:
    key: str; model: str; usage_path: str   # usage_path is outside every sandbox write set

    def __repr__(self) -> str:  # never show the key
        return f"ApiForwardCfg(model={self.model!r})"


@dataclass(frozen=True)
class SandboxSpec:
    label: str                          # ^[a-z0-9_.-]{1,40}$, logs only
    read: tuple[str, ...]               # absolute; dir -> subpath, file -> literal
    write: tuple[str, ...]              # absolute dirs, caller creates them 0700
    hosts: tuple[str, ...] = ()         # CONNECT allowlist; () and api None -> no network rule at all
    wildcard_ok: bool = False           # True only for PROJECT_ROOT/mcp owner configs
    api: ApiForwardCfg | None = None    # build worker only
    cpu_s: int = 0                      # 0 = unlimited (long-running servers)
    fsize_mb: int = 256
    nofile: int = 256
    public_web: bool = False            # any public host on 443/80 through a token-guarded proxy; excludes hosts
    proxy_token: str = field(default="", repr=False)  # caller-made secret for public_web; pass to the child via stdin only
    tunnels: int = 16                   # EgressProxy max concurrent CONNECT tunnels
    local_ports: tuple[int, ...] = ()   # loopback ports a mcp/ owner-config server may reach (TASK-074); never with public_web/artifacts
    tmpfs_mb: int = 0                   # Linux only: >0 mounts a tmpfs of this size on env HOME and TMPDIR (no host dir) and sets RLIMIT_AS 128 MiB and nproc 6 (TASK-088)
    rules: str = ""                     # name of a fixed typed rule set in macos.EXTRA ("chromium", "deno"); unknown -> ValueError


@dataclass
class Wrapped:
    cmd: str; args: list[str]; env: dict[str, str]
    close: Callable[[], Awaitable[None]]   # stops this spec's listeners and killpg(SIGKILL) the child group; idempotent
    meter: Any | None = None               # ApiForward meter (cost_micro_usd, input, output, cache_creation, cache_read)
    pgid: int = 0                          # G050-01: launch.py makes the child a group leader; the caller sets it with attach(pid)

    def attach(self, pid: int) -> None:
        """Call right after spawning cmd/args (pgid == pid because launch.py runs setpgid(0, 0))."""
        self.pgid = pid


class Backend(Protocol):
    name: str
    def available(self) -> bool: ...
    async def wrap(self, spec: SandboxSpec, cmd: str, args: list[str], env: dict[str, str]) -> Wrapped: ...


_backend: Backend | None = None
_resolved = False


def get_backend(cfg=None) -> Backend | None:
    """Cached per process. None means unavailable (fail closed, D7)."""
    global _backend, _resolved
    if _resolved:
        return _backend
    _resolved = True
    if sys.platform == "darwin":
        from core.sandbox.macos import MacosBackend, SandboxPaths
        b = MacosBackend(SandboxPaths.from_config(cfg))
    elif sys.platform.startswith("linux"):
        from core.sandbox.linux import LinuxBackend
        from core.sandbox.macos import SandboxPaths
        b = LinuxBackend(SandboxPaths.from_config(cfg))
    else:
        return None
    _backend = b if b.available() else None
    return _backend


def backend_for(paths: dict | None) -> Backend | None:
    """The platform backend for the SandboxPaths a job payload carries (dataclasses.asdict); None when unavailable (fail closed)."""
    if not paths:
        return None
    from core.sandbox.macos import SandboxPaths
    if sys.platform == "darwin":
        from core.sandbox.macos import MacosBackend as B
    elif sys.platform.startswith("linux"):
        from core.sandbox.linux import LinuxBackend as B
    else:
        return None
    be = B(SandboxPaths(**paths))
    return be if be.available() else None


@functools.lru_cache(maxsize=32)  # G2-06: otool takes ~1 s; exceptions are not cached
def runtime_reads(cmd: str) -> tuple[str, ...]:
    """Node prefix / venv + pyvenv.cfg home prefix (+ otool dylib dirs on macOS) / nothing for a binary. Raises when otool fails."""
    if sys.platform != "darwin" and not sys.platform.startswith("linux"):
        raise SandboxUnavailable("sandbox_unavailable")
    from core.sandbox.macos import runtime_reads as _rr
    return _rr(cmd)
