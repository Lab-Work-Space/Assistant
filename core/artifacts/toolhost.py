"""ToolHost runs approved `tool` artifacts, one sandboxed child per call (spec 3.9); CompositeHost fronts it plus McpHost.

Implements the McpHost surface the gateway and replay use (state/active/config/live_tools/call/wait_state/status).
"""
import asyncio
import json
import os
import re
import sys
import time
import types
from dataclasses import dataclass, field

import certifi

from core.artifacts import checks
from core.artifacts.hashing import tree_sha256
from core.artifacts.store import Store, fingerprint
from core.functions.logs.masking import add_exact, mask_secrets
from core.mcp.host import OUTPUT_CAP, HostError
from core.sandbox import SandboxSpec, runtime_reads

STDOUT_CAP = 64 * 1024
PYRUN = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "sandbox", "pyrun.py")
SSL_CERT = "/private/etc/ssl/cert.pem" if sys.platform == "darwin" else "/etc/ssl/certs/ca-certificates.crt"
CA_BUNDLE = os.path.realpath(certifi.where())  # venv certifi: the host bundle lacks roots used by Cloudflare chains


def base_python() -> str:
    return os.path.realpath(getattr(sys, "_base_executable", sys.executable))


@dataclass
class _Tool:
    name: str
    root: str                 # version dir of the artifact (plugin: the part dir)
    verify_root: str          # the tree whose sha was approved
    sha: str
    manifest: dict
    granted: dict             # part grant: {"tools","hosts","secrets"}
    fp: str = ""
    sem: asyncio.Semaphore = field(default_factory=lambda: asyncio.Semaphore(4))


async def spawn_once(backend, spec, py, argv, env, cwd, stdin_line, timeout) -> bytes:
    """One sandboxed child: write stdin_line, read the first stdout line (b"" on EOF), kill the group. HostError tool_timeout /
    service_error; a backend.wrap failure is service_error with the original exception as __cause__."""
    try:
        w = await backend.wrap(spec, py, argv, env)
    except Exception as e:
        raise HostError("service_error") from e
    proc = None
    try:
        proc = await asyncio.create_subprocess_exec(
            w.cmd, *w.args, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL, env=w.env, cwd=cwd)
        w.attach(proc.pid)
        proc.stdin.write(stdin_line.encode())
        await proc.stdin.drain()
        proc.stdin.close()
        try:
            return await asyncio.wait_for(proc.stdout.readline(), timeout)
        except (TimeoutError, asyncio.TimeoutError):
            raise HostError("tool_timeout") from None
        except ValueError:  # line over the stream limit
            raise HostError("service_error") from None
    except (BrokenPipeError, ConnectionResetError, OSError):
        raise HostError("service_error") from None
    finally:
        await w.close()  # killpg: nothing outlives the call
        if proc is not None:
            try:
                await asyncio.wait_for(proc.wait(), 5)
            except Exception:
                pass


class ToolHost:
    def __init__(self, store: Store, backend, policies, log, *, environ=None, on_changed=None):
        self.store, self.backend, self.policies, self.log = store, backend, policies, log
        self.environ = os.environ if environ is None else environ
        self.on_changed = on_changed          # async (name) -> None: hash mismatch disables the artifact
        self._tools: dict[str, _Tool] = {}

    # ---- registry of running tool artifacts
    def add(self, name, root, manifest, granted, sha, verify_root=None) -> None:
        v = str(verify_root or root)
        t = _Tool(name, str(root), v, sha, manifest, granted)
        t.fp = fingerprint(v)
        self._tools[name] = t

    def remove(self, name) -> None:
        self._tools.pop(name, None)

    def has(self, name) -> bool:
        return name in self._tools

    def names(self) -> list[str]:
        return list(self._tools)

    # ---- McpHost-shaped surface
    def _secret_state(self, t: _Tool) -> str | None:
        pat = re.compile(rf"^ART_{re.escape(t.name.upper())}_[A-Z0-9_]{{1,32}}$")
        core = checks.reuse_set(self.environ)
        for s in t.granted.get("secrets", ()):
            if not pat.fullmatch(s) or not self.environ.get(s):
                return "missing_env"
            if self.environ[s] in core:
                return "secret_reuse"
        return None

    def state(self, name: str) -> str:
        t = self._tools.get(name)
        if t is None:
            return "unknown"
        return "running" if self._secret_state(t) is None else "not_configured"

    def active(self, name: str) -> dict:
        return dict(self.policies.get(name, {})) if self.state(name) == "running" else {}

    def config(self, name: str):
        t = self._tools.get(name)
        if t is None:
            return None
        return types.SimpleNamespace(name=name, call_timeout_s=int(t.manifest.get("timeout_s", 30)),
                                     rate_per_min=30, max_concurrency=4)

    def live_tools(self, name: str) -> dict:
        t = self._tools.get(name)
        if t is None:
            return {}
        m = t.manifest
        return {name: {"name": name, "description": m["description"], "inputSchema": m["input_schema"]}}

    def status(self) -> list[dict]:
        return [{"service": n, "state": self.state(n), "active": 1 if self.state(n) == "running" else 0,
                 "blocked": 0, "restarts": 0, "unclassified": []} for n in sorted(self._tools)]

    async def wait_state(self, name, states=("running",), timeout=30) -> str:
        end = time.monotonic() + timeout
        while self.state(name) not in states and time.monotonic() < end:
            await asyncio.sleep(0.02)
        return self.state(name)

    # ---- call
    async def _verify(self, t: _Tool) -> None:
        try:
            fp = await asyncio.to_thread(fingerprint, t.verify_root)
            if fp != t.fp:  # moved since the last full verify: prove the bytes
                ok = await asyncio.to_thread(lambda: tree_sha256(t.verify_root) == t.sha)
                if not ok:
                    raise ValueError("hash")
                t.fp = fp
        except (ValueError, OSError):
            if self.on_changed:
                await self.on_changed(t.name)
            raise HostError("service_unavailable") from None

    def _env(self, t: _Tool, run) -> dict:
        home = str(run / "home")
        env = {"PATH": "/usr/bin:/bin", "HOME": home, "TMPDIR": str(run / "tmp"), "LANG": "C.UTF-8",
               "PYTHONDONTWRITEBYTECODE": "1", "SSL_CERT_FILE": SSL_CERT}
        for s in t.granted.get("secrets", ()):
            env[s] = self.environ[s]
            add_exact(self.environ[s])
        return env

    async def call(self, svc: str, tool: str, args: dict, *, replay: bool = False) -> tuple[bool, str]:
        t = self._tools.get(svc)
        if t is None or tool != svc or self.state(svc) != "running" or self.backend is None:
            raise HostError("service_unavailable")
        await self._verify(t)
        timeout = int(t.manifest.get("timeout_s", 30))
        run = self.store.run_dir(svc)
        for d in (run, run / "home", run / "tmp"):
            d.mkdir(parents=True, exist_ok=True, mode=0o700)
        py = base_python()
        try:
            reads = await asyncio.to_thread(runtime_reads, py)  # G2-06: cached, and never on the loop
        except Exception:
            raise HostError("service_error") from None
        spec = SandboxSpec(label=f"art.{svc}", read=(t.root, PYRUN, *reads), write=(str(run),),
                           hosts=tuple(t.granted.get("hosts", ())), cpu_s=timeout + 5)
        async with t.sem:
            try:
                line = await spawn_once(self.backend, spec, py, ["-I", "-S", "-B", PYRUN, t.root, "main.py"], self._env(t, run),
                                        str(run), json.dumps({"args": args}) + "\n", timeout)
            except HostError as e:
                if e.__cause__ is not None:  # only a backend.wrap failure carries a cause
                    self.log.write_log("artifacts", "artifact.spawn_failed", level="ERROR", service=svc,
                                       error=type(e.__cause__).__name__)
                raise
            return self._shape(line)

    @staticmethod
    def _shape(line: bytes) -> tuple[bool, str]:
        if not line or len(line) > STDOUT_CAP or not line.endswith(b"\n"):
            raise HostError("service_error")
        try:
            d = json.loads(line)
        except ValueError:
            raise HostError("service_error") from None
        if not isinstance(d, dict) or not isinstance(d.get("ok"), bool):
            raise HostError("service_error")
        if d["ok"]:
            c = d.get("content")
            if not isinstance(c, str):
                raise HostError("service_error")
            return True, mask_secrets(c)[:OUTPUT_CAP]
        e = d.get("error")
        return False, (e if isinstance(e, str) and re.fullmatch(r"[a-z0-9_]{1,64}", e) else "service_error")


class CompositeHost:
    """Replaces gateway.host: tool artifacts go to ToolHost, everything else to the McpHost."""

    def __init__(self, mcp, tools: ToolHost):
        self.mcp, self.tools = mcp, tools

    def _h(self, svc):
        return self.tools if self.tools.has(svc) else self.mcp

    def state(self, svc): return self._h(svc).state(svc)
    def active(self, svc): return self._h(svc).active(svc)
    def config(self, svc): return self._h(svc).config(svc)
    def live_tools(self, svc): return self._h(svc).live_tools(svc)
    async def wait_state(self, svc, *a, **k): return await self._h(svc).wait_state(svc, *a, **k)
    async def call(self, svc, tool, args, *, replay=False): return await self._h(svc).call(svc, tool, args, replay=replay)
    def status(self): return [*self.mcp.status(), *self.tools.status()]

    def __getattr__(self, n):  # start/stop/add_artifact/... stay on the McpHost
        return getattr(self.mcp, n)
