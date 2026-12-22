"""Per-call cgroup v2 leaf for self tools (TASK-088 G2T088-02). Linux only; stdlib + SandboxUnavailable.

Layout under the delegated service cgroup <svc> (unit has Delegate=memory pids): <svc>/main holds the bot, its jobs and tool hosts;
<svc>/self-<pid>-<n> is one self-tool call (memory.max, swap 0, pids.max, oom.group), a sibling of main (no internal processes).
Memory that RLIMIT_AS misses (memfd, SysV shm, tmpfs pages) is charged to the leaf, so a hostile tool is OOM-killed there, not the bot."""
import asyncio
import itertools
import logging
import os

from core.sandbox import SandboxUnavailable

log = logging.getLogger(__name__)
ROOT = "/sys/fs/cgroup"
PROC_CGROUP = "/proc/self/cgroup"
SELF_CALL_MB = 256   # memory.max of one call: both 64 MiB tmpfs mounts (128) + the tool processes; core.config counts SELF_CALLS of them
SELF_CALLS = 2       # concurrent self calls (runner Semaphore)
PIDS_MAX = 16        # launch -> bwrap -> fwd -> tool with up to SELF_NPROC (6) tasks inside
_base = ""           # <svc> once setup() succeeded; "" means self tools are refused
_n = itertools.count(1)


def _rmdir(p: str) -> None:
    os.rmdir(p)  # one seam: tests swap it for a tmp dir that holds plain files


def _get(path: str) -> str:
    with open(path) as f:
        return f.read()


def _put(path: str, value) -> None:
    with open(path, "w") as f:
        f.write(str(value))


def _enable(svc: str) -> None:
    _put(svc + "/cgroup.subtree_control", "+memory +pids")


def setup() -> bool:
    """Once at startup: move every process of <svc> into <svc>/main, then enable memory and pids for the children. False (one ERROR log) on any failure."""
    global _base
    _base = ""
    try:
        own = os.path.normpath(ROOT + "/" + _get(PROC_CGROUP).strip().split("::", 1)[1].lstrip("/"))
        svc = os.path.dirname(own) if os.path.basename(own) == "main" else own
        main = svc + "/main"
        os.makedirs(main, mode=0o700, exist_ok=True)
        for pid in [*_get(svc + "/cgroup.procs").split(), str(os.getpid())]:
            try:
                _put(main + "/cgroup.procs", pid)
            except ProcessLookupError:  # exited meanwhile
                pass
        _enable(svc)
        if not {"memory", "pids"} <= set(_enabled(svc)):
            raise OSError("controllers_not_enabled")
        for d in os.listdir(svc):
            if d.startswith("self-"):
                try:
                    _rmdir(f"{svc}/{d}")
                except OSError:
                    pass
        _base = svc
        return True
    except (OSError, IndexError) as e:
        log.error("cgroup.setup_failed reason=%s", type(e).__name__)
        return False


def _enabled(svc: str) -> list[str]:
    return [c.lstrip("+") for c in _get(svc + "/cgroup.subtree_control").split()]  # the kernel lists "memory pids"


def new_leaf() -> str:
    """Create and limit one leaf. SandboxUnavailable('cgroup_unavailable') when setup() did not succeed or the leaf cannot be made (fail closed)."""
    if not _base:
        raise SandboxUnavailable("cgroup_unavailable")
    p = f"{_base}/self-{os.getpid()}-{next(_n)}"
    try:
        os.mkdir(p, 0o700)
        for f, v in (("memory.max", SELF_CALL_MB * 2**20), ("memory.swap.max", 0), ("memory.oom.group", 1), ("pids.max", PIDS_MAX)):
            _put(f"{p}/{f}", v)
    except OSError as e:
        try:
            _rmdir(p)
        except OSError:
            pass
        raise SandboxUnavailable("cgroup_unavailable") from e
    return p


async def remove(p: str) -> None:
    """Kill whatever is left in the leaf (cgroup.kill, kernel 5.14+) and rmdir it once empty. Idempotent."""
    for _ in range(40):
        try:
            _put(p + "/cgroup.kill", 1)
        except OSError:
            pass
        try:
            _rmdir(p)
            return
        except FileNotFoundError:
            return
        except OSError:
            await asyncio.sleep(0.05)
    log.warning("cgroup.leaf_not_removed")
