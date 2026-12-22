"""Self-tool runner (TASK-088 T88-22, spec 3.6): one sandboxed child per call, no network, no secrets, Linux only.
A thin sibling of ToolHost: shares spawn_once, _shape, base_python, PYRUN and runtime_reads; no Store, no tree sha."""
import asyncio
import json
import sys

from core.artifacts.toolhost import PYRUN, ToolHost, base_python, spawn_once
from core.interfaces import ToolResult
from core.mcp.host import HostError
from core.sandbox.cgroup import SELF_CALLS
from core.sandbox import SandboxSpec, SandboxUnavailable, get_backend, runtime_reads  # noqa: F401  (get_backend: wiring + tests)

HOME, TMP = "/run/self/home", "/run/self/tmp"   # bwrap tmpfs mounts (SandboxSpec.tmpfs_mb), never host dirs
ENV = {"PATH": "/usr/bin:/bin", "HOME": HOME, "TMPDIR": TMP, "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1"}


def make_handler_factory(get_backend_fn, log):
    """-> make_handler(name, tool_dir, manifest) for discovery.discover. get_backend_fn() is read per call (None -> sandbox_unavailable).
    One Semaphore(SELF_CALLS) is shared by every handler the factory makes."""
    sem = asyncio.Semaphore(SELF_CALLS)

    def make_handler(name: str, tool_dir: str, manifest: dict):
        timeout = int(manifest["timeout_s"])

        async def handler(ctx, args: dict) -> ToolResult:
            backend = get_backend_fn()
            if sys.platform == "darwin" or backend is None:
                return ToolResult(ok=False, error="sandbox_unavailable")
            py = base_python()
            try:
                reads = await asyncio.to_thread(runtime_reads, py)
                spec = SandboxSpec(label=f"self.{name}", read=(tool_dir, PYRUN, *reads), write=(), hosts=(), cpu_s=timeout + 5,
                                   fsize_mb=16, nofile=64, tmpfs_mb=64)
                async with sem:
                    line = await spawn_once(backend, spec, py, ["-I", "-S", "-B", PYRUN, tool_dir, "tool.py"], dict(ENV), tool_dir,
                                            json.dumps({"args": args}) + "\n", timeout)
                ok, out = ToolHost._shape(line)
            except HostError as e:
                if e.__cause__ is not None:
                    log.write_log("selftools", "self_tool.spawn_failed", level="ERROR", name=name, error=type(e.__cause__).__name__)
                if isinstance(e.__cause__, SandboxUnavailable):  # no delegated cgroup: refused, never run unbounded (G2T088-02)
                    return ToolResult(ok=False, error="sandbox_unavailable")
                return ToolResult(ok=False, error="tool_timeout" if e.code == "tool_timeout" else "self_tool_error")
            except Exception:
                return ToolResult(ok=False, error="self_tool_error")
            return ToolResult(ok=True, content=out) if ok else ToolResult(ok=False, error=out if out != "service_error" else "self_tool_error")

        return handler

    return make_handler
