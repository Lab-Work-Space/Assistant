"""Job kind `artifact_build` (spec 3.3 step 2-3, 3.6, 3.7 C12-C14 + C18; Gate 1 G050-01 c-e, G050-05 a-e, G050-11, G050-12).

Runs in the job subprocess (first-party code; the job process holds the real API key). Everything the agent wrote is
treated as hostile: the worker, the candidate copy, the install, the tests and the MCP listing each run in their own
sandbox child with a process group that is recorded and killed from close(), a SIGTERM handler and atexit.

Payload (built by ArtifactService.request, T5; the job has no database access):
  code, name, type, purpose, needs, timeout_s, build_cap_cents, max_turns, model, taken (names already in artifacts),
  build_root (<data_dir>/artifacts/build), worker_venv, version, dept,
  sandbox_paths (dataclasses.asdict(get_backend().paths): the job env has no DATABASE_PATH to rebuild them).
Result (JSON, small): {status: ready|checks_failed|build_failed, error, checks: [{id, ok, token}], manifest, part_manifests,
  tool_sha256 (mcp), tool_desc (mcp, {unit: {tool: description}}), content_sha256, deps {python, npm, names, more}, osv, review_path, usage {input_tokens (effective),
  output_tokens, cost_micro_usd, calls}}. Pre-flight problems raise JobError(code) before anything runs.
"""
import asyncio
import atexit
import contextlib
import datetime
import functools
import glob
import json
import math
import os
import platform
import re
import shutil
import signal
import stat
import subprocess
import sys
import threading
import tomllib
import urllib.parse
import urllib.request
from pathlib import Path
from types import SimpleNamespace

from core.agents.untrusted import wrap_untrusted
from core.artifacts import checks as C, manifest as M, prompts, review
from core.artifacts.hashing import _file_sha, tree_sha256
from core.config import PROJECT_ROOT
from core.jobs.kinds import SECRETS, JobError
from core.sandbox import ApiForwardCfg, SandboxSpec, runtime_reads as _runtime_reads

PIN_FILE = str(PROJECT_ROOT / "constraints" / "artifact-worker.toml")
WORKER_MAIN = str(PROJECT_ROOT / "core" / "artifacts" / "worker_main.py")
PYRUN = str(PROJECT_ROOT / "core" / "sandbox" / "pyrun.py")
PY_HOSTS = ("pypi.org", "files.pythonhosted.org")
NPM_HOSTS = ("registry.npmjs.org",)
WS_LIMIT = 500 << 20
WS_POLL_S = 5.0
INSTALL_T, TEST_T, MCP_T, COPY_T = 180, 120, 30, 60
CODE_RE = re.compile(r"^ART-[A-Z]{2,4}-[0-9]{4,}$")
OSV = "https://api.osv.dev/v1"
COPY_TOKENS = {"symlink_escape", "special_file", "too_large:total"}
@functools.lru_cache(maxsize=16)
def py_reads(py: str) -> tuple[str, ...]:
    """Files a venv python reads at startup outside its own tree (Homebrew .pth dirs on sys.path, mimetypes.knownfiles): asked of the interpreter."""
    code = "import sys,json,mimetypes;print(json.dumps([sys.path,mimetypes.knownfiles]))"
    try:
        r = subprocess.run([py, "-c", code], capture_output=True, text=True, timeout=20, cwd="/", env={"PATH": "/usr/bin:/bin"})
        paths = [p for l in json.loads(r.stdout) for p in l]
    except (OSError, ValueError, subprocess.SubprocessError):
        return ()
    out = [q for p in paths if isinstance(p, str) and os.path.isabs(p) and os.path.exists(p) for q in (p, os.path.realpath(p))]
    return tuple(dict.fromkeys(out))


runtime_reads = functools.lru_cache(maxsize=16)(_runtime_reads)  # otool over every dylib takes ~1 s: once per process
ZERO = {"input_tokens": 0, "output_tokens": 0, "cost_micro_usd": 0, "calls": 0}

# ---------------------------------------------------------------- process groups (G050-01 c)
_PGIDS: set[int] = set()


def _kill_all() -> None:
    for g in list(_PGIDS):
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(g, signal.SIGKILL)


atexit.register(_kill_all)


@contextlib.contextmanager
def _term_cleanup():
    """SIGTERM (the runner's timeout) kills every recorded group before this process dies; the runner allows 5 s."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return

    def h(signum, frame):
        _kill_all()
        raise SystemExit(143)
    old = signal.signal(signal.SIGTERM, h)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, old)


@contextlib.asynccontextmanager
async def _spawned(be, spec, cmd, args, env, cwd, pipe_in=False):
    w = await be.wrap(spec, cmd, args, env)
    proc = None
    try:
        proc = await asyncio.create_subprocess_exec(
            w.cmd, *w.args, env=w.env, cwd=cwd, stdin=asyncio.subprocess.PIPE if pipe_in else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        w.attach(proc.pid)
        _PGIDS.add(proc.pid)
        yield proc, w
    finally:
        await w.close()  # killpg(SIGKILL) first, then the listeners
        if proc:
            for _ in range(100):  # same as above: poll the exit status, never proc.wait()
                if proc.returncode is not None:
                    break
                await asyncio.sleep(0.05)
            _PGIDS.discard(proc.pid)


async def _feed(proc, data: bytes) -> None:
    try:
        proc.stdin.write(data)
        await proc.stdin.drain()
        proc.stdin.close()
    except (BrokenPipeError, ConnectionResetError):
        pass


async def _discard(stream) -> None:
    while await stream.read(65536):
        pass


def _dir_size(path: str) -> int:
    n = 0
    for d, dirs, files in os.walk(path, followlinks=False):
        for f in files:
            with contextlib.suppress(OSError):
                n += os.lstat(os.path.join(d, f)).st_size
    return n


async def _sh(be, spec, cmd, args, env, *, cwd, timeout, stdin=None, watch=None, cap=1 << 16, limit=WS_LIMIT):
    """One sandboxed child to completion. Bounded output, wall timeout, optional workspace-size watchdog."""
    out, err = bytearray(), bytearray()
    st = SimpleNamespace(rc=None, timed_out=False, oversize=False, meter=None)

    async def rd(s, b):
        while c := await s.read(65536):
            if len(b) < cap:
                b += c[: cap - len(b)]

    async with _spawned(be, spec, cmd, args, env, cwd, stdin is not None) as (proc, w):
        async def watcher():
            while True:
                await asyncio.sleep(WS_POLL_S)
                if await asyncio.to_thread(_dir_size, watch) > limit:
                    st.oversize = True
                    await w.close()
                    return
        wt = asyncio.create_task(watcher()) if watch else None
        async def go():
            readers = [asyncio.ensure_future(rd(proc.stdout, out)), asyncio.ensure_future(rd(proc.stderr, err))]
            if stdin is not None:
                await _feed(proc, stdin)
            while proc.returncode is None:  # proc.wait() would also wait for the pipes, which descendants keep open
                await asyncio.sleep(0.05)
            await w.close()  # leftover descendants hold the pipes open: kill the group, then drain briefly
            await asyncio.wait(readers, timeout=2)
            for t in readers:
                t.cancel()
        try:
            await asyncio.wait_for(go(), timeout)
        except asyncio.TimeoutError:
            st.timed_out = True
        finally:
            if wt:
                wt.cancel()
        st.meter = w.meter
    st.rc, st.out, st.err = proc.returncode, bytes(out), bytes(err)
    return st


# ---------------------------------------------------------------- helpers

def _rm(path: str, root: str, code: str) -> None:
    """G050-01 e: the one deleter. Direct `<code>.*` children of the build root only, never through a link."""
    if not shutil.rmtree.avoids_symlink_attacks:
        raise JobError("rmtree_unsafe")
    rr = os.path.realpath(root)
    if not os.path.isabs(path) or os.path.realpath(os.path.dirname(path)) != rr or not os.path.basename(path).startswith(code + "."):
        raise JobError("rm_refused")
    if os.path.islink(path):
        os.unlink(path)
    elif os.path.isdir(path):
        shutil.rmtree(path)
    elif os.path.exists(path):
        os.unlink(path)


def _validate(p: dict) -> SimpleNamespace:
    try:
        v = SimpleNamespace(
            code=p["code"], name=p["name"], type=p["type"], purpose=str(p["purpose"]), needs=p.get("needs") or {},
            timeout_s=int(p["timeout_s"]), cap_cents=int(p["build_cap_cents"]), max_turns=int(p["max_turns"]),
            model=p.get("model"), taken=tuple(p.get("taken") or ()), root=p["build_root"], venv=p.get("worker_venv"),
            version=p.get("version"), dept=str(p.get("dept", "")))
    except (KeyError, TypeError, ValueError):
        raise JobError("payload_invalid")
    if not (isinstance(v.code, str) and CODE_RE.fullmatch(v.code) and isinstance(v.name, str) and M.NAME_RE.fullmatch(v.name)
            and v.type in M.MANIFEST_FILE and isinstance(v.root, str) and os.path.isabs(v.root) and isinstance(v.needs, dict)):
        raise JobError("payload_invalid")
    return v


def _backend(p: dict):
    if sys.platform != "darwin" or not p.get("sandbox_paths"):
        from core.sandbox import get_backend
        be = get_backend()
    else:
        from core.sandbox.macos import MacosBackend, SandboxPaths
        be = MacosBackend(SandboxPaths(**p["sandbox_paths"]))
        be = be if be.available() else None
    if be is None:
        raise JobError("sandbox_unavailable")
    return be


def verify_pin(venv: str, pin_file: str = PIN_FILE) -> str:
    """Spec 3.3 step 2.2: SDK version and the bundled CLI sha256 must equal constraints/artifact-worker.toml. Returns the CLI path."""
    try:
        with open(pin_file, "rb") as f:
            pin = tomllib.load(f)["pin"]
        site = glob.glob(os.path.join(venv, "lib", "python3*", "site-packages"))
        cli = os.path.join(site[0], "claude_agent_sdk", "_bundled", "claude")
        ver = [d for d in glob.glob(os.path.join(site[0], "claude_agent_sdk-*.dist-info"))]
        want = pin["sha256"].get(f"{sys.platform}_{platform.machine()}".lower())
        ok = (len(site) == 1 and len(ver) == 1 and os.path.isfile(cli) and want and pin["sdk"]
              and os.path.basename(ver[0]) == f"claude_agent_sdk-{pin['sdk']}.dist-info" and _file_sha(cli) == want)
    except (OSError, KeyError, IndexError, tomllib.TOMLDecodeError, AttributeError, TypeError):
        ok = False
    if not ok:
        raise JobError("worker_pin_mismatch")
    return cli


def _node():
    n = shutil.which("node")
    if not n:
        return None
    real = os.path.realpath(n)
    cli = os.path.join(os.path.dirname(os.path.dirname(real)), "lib", "node_modules", "npm", "bin", "npm-cli.js")
    return SimpleNamespace(node=n, prefix=os.path.dirname(os.path.dirname(real)), npm_cli=cli if os.path.isfile(cli) else None)


def _run_env(run: str, **extra) -> dict:
    return {"PATH": "/usr/bin:/bin", "HOME": f"{run}/home", "TMPDIR": f"{run}/tmp", "LANG": "C.UTF-8",
            "PYTHONDONTWRITEBYTECODE": "1", **extra}


def _mk(*dirs) -> None:
    for d in dirs:
        os.makedirs(d, mode=0o700, exist_ok=True)


def worker_env(ws: str, venv: str, node_prefix: str | None) -> dict:
    """Spec 3.6: exactly these keys. wrap() adds the proxy variables and the ANTHROPIC_* pair (placeholder key)."""
    path = [f"{venv}/bin"] + ([f"{node_prefix}/bin"] if node_prefix else []) + ["/usr/bin", "/bin"]
    return {"PATH": ":".join(path), "HOME": f"{ws}/home", "CLAUDE_CONFIG_DIR": f"{ws}/home/.claude", "TMPDIR": f"{ws}/tmp", "CLAUDE_CODE_TMPDIR": f"{ws}/tmp",
            "LANG": "C.UTF-8", "SHELL": "/bin/bash", "DISABLE_AUTOUPDATER": "1", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
            "PIP_DISABLE_PIP_VERSION_CHECK": "1", "npm_config_cache": f"{ws}/tmp/npm"}


# ---------------------------------------------------------------- worker phase

async def _real_worker(x) -> dict:
    cli = verify_pin(x.venv, x.pin_file)
    py = os.path.join(x.venv, "bin", "python")
    nd = _node()
    try:
        reads = list(runtime_reads(py)) + ([*runtime_reads("node")] if nd else []) + [WORKER_MAIN]
    except (RuntimeError, ValueError):
        return {"ok": False, "error": "sandbox_unavailable"}
    spec = SandboxSpec(label="artifact-build", read=tuple(dict.fromkeys(reads)), write=(x.ws,), hosts=PY_HOSTS + NPM_HOSTS,
                       api=ApiForwardCfg(x.key, x.model, x.cap_cents * 10_000, x.usage_path),
                       cpu_s=max(60, x.deadline), nofile=1024)
    req = {"system": prompts.system_prompt(x.type, x.name),
           "prompt": wrap_untrusted(json.dumps({"purpose": x.purpose, "needs": x.needs}), "artifact_request"),
           "model": x.model, "max_turns": x.max_turns, "max_budget_usd": x.cap_cents / 100, "cwd": x.ws, "cli_path": cli}
    r = await _sh(x.be, spec, py, ["-I", WORKER_MAIN], worker_env(x.ws, x.venv, nd.prefix if nd else None), cwd=x.ws,
                  timeout=x.deadline, stdin=(json.dumps(req) + "\n").encode(), watch=x.ws)
    x.meter = r.meter
    if x.meter is not None and x.meter.cost_micro_usd >= x.cap_cents * 10_000:
        return {"ok": False, "error": "budget_cap"}
    if r.oversize:
        return {"ok": False, "error": "workspace_too_large"}
    if r.timed_out:
        return {"ok": False, "error": "worker_timeout"}
    for line in reversed(r.out.decode("utf-8", "replace").splitlines()):
        with contextlib.suppress(ValueError):
            o = json.loads(line)
            if isinstance(o, dict) and o.get("type") == "result":
                return {"ok": o.get("ok") is True and r.rc == 0, "error": None if o.get("ok") is True and r.rc == 0 else "worker_failed"}
    return {"ok": False, "error": "worker_failed"}


# ---------------------------------------------------------------- OSV (C18, G050-05 d)

_W = {"AV": {"N": .85, "A": .62, "L": .55, "P": .2}, "AC": {"L": .77, "H": .44}, "UI": {"N": .85, "R": .62},
      "C": {"H": .56, "L": .22, "N": 0}, "I": {"H": .56, "L": .22, "N": 0}, "A": {"H": .56, "L": .22, "N": 0}}


def cvss3_score(vec) -> float:
    """G2-07: CVSS v3.x base score from a vector string; 0.0 when it does not parse (then only DB severity counts)."""
    try:
        p = dict(x.split(":", 1) for x in str(vec).split("/"))
        if not p.get("CVSS", "").startswith("3."):
            return 0.0
        ch = p["S"] == "C"
        pr = {"N": .85, "L": .68 if ch else .62, "H": .5 if ch else .27}[p["PR"]]
        iss = 1 - (1 - _W["C"][p["C"]]) * (1 - _W["I"][p["I"]]) * (1 - _W["A"][p["A"]])
        imp = 7.52 * (iss - .029) - 3.25 * (iss - .02) ** 15 if ch else 6.42 * iss
        ex = 8.22 * _W["AV"][p["AV"]] * _W["AC"][p["AC"]] * pr * _W["UI"][p["UI"]]
        if p["S"] not in ("C", "U") or imp <= 0:
            return 0.0
        return math.ceil(round(min((1.08 if ch else 1) * (imp + ex), 10) * 10, 6)) / 10
    except (KeyError, ValueError):
        return 0.0


def _sev(d: dict) -> str:
    """GHSA severity when present, else HIGH/CRITICAL from the highest CVSS v3 score (>= 7.0 is HIGH)."""
    s = str((d.get("database_specific") or {}).get("severity", "")).upper()
    if s:
        return s
    top = max((cvss3_score(e.get("score")) for e in d.get("severity") or [] if isinstance(e, dict)), default=0.0)
    return "CRITICAL" if top >= 9 else "HIGH" if top >= 7 else ""


def _osv_http(queries):
    """queries: [(ecosystem, name, version)] -> per query a list of {id, sev, fixed}. Raises OSError/ValueError when unreachable."""
    def call(url, body=None):
        rq = urllib.request.Request(url, data=None if body is None else json.dumps(body).encode(), headers={"content-type": "application/json"})
        with urllib.request.urlopen(rq, timeout=20) as r:
            return json.loads(r.read(4 << 20))
    ids = []
    for i in range(0, len(queries), 500):  # shortcut: no next_page_token paging; revisit if a package ever has >1000 advisories
        b = queries[i:i + 500]
        res = call(OSV + "/querybatch", {"queries": [{"package": {"name": n, "ecosystem": e}, "version": v} for e, n, v in b]})["results"]
        if len(res) != len(b):
            raise ValueError("osv_shape")
        ids += [[v["id"] for v in (r.get("vulns") or [])] for r in res]
    uniq = {i for l in ids for i in l}
    if len(uniq) > 200 or not all(re.fullmatch(r"[A-Za-z0-9_.:-]{1,64}", i) for i in uniq):
        raise ValueError("osv_too_many")
    info = {}
    for i in uniq:
        d = call(f"{OSV}/vulns/{urllib.parse.quote(i)}")
        info[i] = {"id": i, "sev": _sev(d),
                   "fixed": any("fixed" in ev for a in d.get("affected") or [] for r in a.get("ranges") or [] for ev in r.get("events") or [])}
    return [[info[i] for i in l] for l in ids]


def _osv_token(queries, results) -> str | None:
    for (_, name, _), advs in zip(queries, results):
        if any(a["id"].startswith("MAL-") or (a.get("sev") in ("HIGH", "CRITICAL") and a.get("fixed")) for a in advs):
            return f"deps_vulnerable:{re.sub(r'[^A-Za-z0-9._@/-]', '?', name)[:60]}"
    return None


# ---------------------------------------------------------------- C12-C14 commands (pure builders, unit-tested)

def install_job(unit: str, run: str, venv: str, nd) -> tuple | None:
    """-> (SandboxSpec, cmd, args, env) for the canonical install (C12, G050-05 b), or None when the unit has no lock to install."""
    lock = os.path.join(unit, "requirements.lock")
    if os.path.isfile(lock) and any(l.strip() and not l.strip().startswith("#") for l in Path(lock).read_text(encoding="utf-8").splitlines()):
        py = os.path.join(venv, "bin", "python")
        vendor = os.path.join(unit, "vendor")
        _mk(vendor)
        spec = SandboxSpec("artifact-install", read=tuple(dict.fromkeys([*runtime_reads(py), *py_reads(py), unit])), write=(vendor, run),
                           hosts=PY_HOSTS, cpu_s=INSTALL_T + 30)
        env = {"PATH": f"{venv}/bin:/usr/bin:/bin", "HOME": f"{run}/home", "TMPDIR": f"{run}/tmp", "PIP_CONFIG_FILE": "/dev/null",
               "PIP_NO_INPUT": "1"}
        return spec, py, ["-I", "-m", "pip", "install", "--require-hashes", "--only-binary=:all:", "--no-compile", "--no-cache-dir",
                          "--no-input", "--target", vendor, "-r", lock], env
    if os.path.isfile(os.path.join(unit, "package-lock.json")):
        if nd is None or nd.npm_cli is None:
            raise JobError("node_missing")
        nm = os.path.join(unit, "node_modules")
        _mk(nm)
        spec = SandboxSpec("artifact-install", read=tuple(dict.fromkeys([*runtime_reads("node"), unit])), write=(nm, run),
                           hosts=NPM_HOSTS, cpu_s=INSTALL_T + 30)
        env = {"PATH": f"{os.path.dirname(nd.node)}:/usr/bin:/bin", "HOME": f"{run}/home", "TMPDIR": f"{run}/tmp",
               "npm_config_userconfig": "/dev/null", "npm_config_globalconfig": "/dev/null", "npm_config_cache": f"{run}/tmp/npm"}
        return spec, nd.node, [nd.npm_cli, "ci", "--ignore-scripts", "--no-audit", "--no-fund",
                               "--registry=https://registry.npmjs.org/", "--prefix", unit], env
    return None


def test_job(unit: str, run: str, lang: str, nd) -> tuple | str:
    """-> (spec, cmd, args, env) for C13 (no network, write = run only) or the token `tests_missing`."""
    td = os.path.join(unit, "tests")
    names = os.listdir(td) if os.path.isdir(td) and not os.path.islink(td) else []
    if not any(n.startswith("test") or lang == "node" for n in names):
        return "tests_missing"
    if lang == "node":
        if nd is None:
            return "node_missing"
        spec = SandboxSpec("artifact-test", read=tuple(dict.fromkeys([*runtime_reads("node"), unit])), write=(run,), cpu_s=TEST_T + 10)
        return spec, nd.node, ["--test", "tests/"], _run_env(run, PATH=f"{os.path.dirname(nd.node)}:/usr/bin:/bin")
    spec = SandboxSpec("artifact-test", read=tuple(dict.fromkeys([*runtime_reads(sys.executable), unit, PYRUN])), write=(run,), cpu_s=TEST_T + 10)
    return spec, sys.executable, ["-I", "-S", "-B", PYRUN, unit, "-m", "unittest", "discover", "-s", "tests"], _run_env(run)


def mcp_job(unit: str, run: str, m: dict, nd) -> tuple:
    if m["language"] == "node":
        spec = SandboxSpec("artifact-mcp", read=tuple(dict.fromkeys([*runtime_reads("node"), unit])), write=(run,), cpu_s=MCP_T + 10)
        return spec, nd.node, [os.path.join(unit, m["entry"])], _run_env(run, PATH=f"{os.path.dirname(nd.node)}:/usr/bin:/bin")
    spec = SandboxSpec("artifact-mcp", read=tuple(dict.fromkeys([*runtime_reads(sys.executable), unit, PYRUN])), write=(run,), cpu_s=MCP_T + 10)
    return spec, sys.executable, ["-I", "-S", "-B", PYRUN, unit, m["entry"]], _run_env(run)


async def _mcp_list(be, unit, run, m, nd, descs: dict | None = None) -> tuple[str | None, dict]:
    """C14: initialize + tools/list within 30 s with no network. Returns (token, {tool: sha256}); fills descs {tool: text} (G2-03)."""
    from core.mcp.host import TOOL_RE, McpHost
    from core.mcp.policy import tool_sha256
    if m["language"] == "node" and nd is None:
        return "node_missing", {}
    spec, cmd, args, env = mcp_job(unit, run, m, nd)

    async def rpc(proc, msg, want=None):
        proc.stdin.write((json.dumps(msg) + "\n").encode())
        await proc.stdin.drain()
        while want is not None:
            line = await proc.stdout.readline()
            if not line:
                raise EOFError
            with contextlib.suppress(ValueError):
                o = json.loads(line)
                if isinstance(o, dict) and o.get("id") == want:
                    return o
    tools = []
    try:
        async with _spawned(be, spec, cmd, args, env, unit, True) as (proc, _w):
            drain = asyncio.create_task(_discard(proc.stderr))
            async def go():
                await rpc(proc, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
                    "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "build", "version": "1"}}}, 1)
                await rpc(proc, {"jsonrpc": "2.0", "method": "notifications/initialized"})
                cursor = None
                for i in range(5):
                    r = await rpc(proc, {"jsonrpc": "2.0", "id": 2 + i, "method": "tools/list", "params": {"cursor": cursor} if cursor else {}}, 2 + i)
                    res = r["result"]
                    tools.extend(res["tools"])
                    cursor = res.get("nextCursor")
                    if not cursor or len(tools) > 50:
                        return
            try:
                await asyncio.wait_for(go(), MCP_T)
            finally:
                drain.cancel()
    except (asyncio.TimeoutError, EOFError, KeyError, TypeError, OSError, ValueError, AttributeError):
        return "mcp_start_failed", {}
    if not 1 <= len(tools) <= 50 or not all(isinstance(t, dict) and isinstance(t.get("name"), str) for t in tools):
        return "mcp_tools_mismatch", {}
    shas = {}
    for t in tools:
        if not TOOL_RE.fullmatch(t["name"]) or not McpHost._schema_ok(t.get("inputSchema")):
            return "mcp_tools_mismatch", {}
        d = t.get("description", "")  # Gate 2 (G050-07): live tool text reaches persona prompts; same C15 rules as manifests
        if not isinstance(d, str) or len(d) > M.DESC_MAX:
            return "manifest_invalid:description", {}
        try:
            M.clean(d)
            M.check_schema(t["inputSchema"])
        except M.ManifestError as e:
            return e.token, {}
        shas[t["name"]] = tool_sha256(t)
        if descs is not None:
            descs[t["name"]] = d
    if set(shas) != set(m["policy"]) or len(shas) != len(tools):
        return "mcp_tools_mismatch", {}
    return None, shas


# ---------------------------------------------------------------- build

def _units(cand: str, type_: str, m: dict):
    """(label, dir, type, manifest) per installable unit; a plugin is its parts."""
    if type_ != "plugin":
        return [("", cand, type_, m)]
    out = []
    for p in m["parts"]:
        d = os.path.join(cand, "parts", p["name"])
        out.append((p["name"], d, p["type"], M.load(d, p["type"])))
    return out


def _tok(label: str, t: str) -> str:
    return f"part_failed:{label}:{t}" if label else t


def _result(x, status, checks, *, error=None, **kw) -> dict:
    m = x.meter
    u = ZERO if m is None else {"input_tokens": m.usage().input_tokens, "output_tokens": m.usage().output_tokens,
                                "cost_micro_usd": m.cost_micro_usd, "calls": m.calls}
    return {"status": status, "error": error, "checks": checks, "usage": u, **kw}


async def abuild(p: dict, progress, *, worker=None, env=None, osv=None, backend=None, pin_file: str = PIN_FILE) -> dict:
    env = SECRETS if env is None else env
    v = _validate(p)
    progress("preparing")
    be = backend or _backend(p)
    key = env.get("ARTIFACT_WORKER_ANTHROPIC_KEY") or env.get("ANTHROPIC_API_KEY")
    if worker is None and not (key and v.model and v.venv):
        raise JobError("worker_not_configured")
    root = os.path.realpath(v.root)
    if not (root + "/").startswith(os.path.realpath(be.paths.data_dir) + "/artifacts/build/"):
        raise JobError("payload_invalid")
    D = {k: os.path.join(root, f"{v.code}.{k}") for k in ("ws", "cand", "run")}
    for d in D.values():
        _rm(d, root, v.code)
    ws, cand, run = D["ws"], D["cand"], D["run"]
    _mk(root, f"{ws}/home/.claude", f"{ws}/tmp", f"{ws}/out", f"{run}/home", f"{run}/tmp")
    x = SimpleNamespace(be=be, key=key, model=v.model, venv=v.venv, ws=ws, out=f"{ws}/out", cand=cand, run=run, code=v.code, name=v.name,
                        type=v.type, purpose=v.purpose, needs=v.needs, cap_cents=v.cap_cents, max_turns=v.max_turns, meter=None,
                        usage_path=os.path.join(root, f"{v.code}.usage.json"), deadline=max(60, v.timeout_s - 300), pin_file=pin_file)
    if worker is None:
        verify_pin(v.venv, pin_file)
    progress("building")
    try:
        r = worker(x) if worker else _real_worker(x)
        wr = (await r if asyncio.iscoroutine(r) else r) or {"ok": True}
    except JobError:
        raise
    except Exception:
        wr = {"ok": False, "error": "worker_failed"}
    try:  # from here the kind never raises: usage must always reach the caller
        return await _after_worker(x, v, wr, progress, root, osv or _osv_http, env)
    except Exception:
        return _result(x, "build_failed", [], error="internal_error")


async def _after_worker(x, v, wr, progress, root, osv, env) -> dict:
    be, cand, run = x.be, x.cand, x.run
    if not wr.get("ok", True):
        return _result(x, "build_failed", [], error=str(wr.get("error") or "worker_failed")[:60])
    out_n = os.path.join(x.out, v.name)
    if os.path.islink(x.out) or os.path.realpath(x.out) != x.out or os.path.islink(out_n) or not os.path.isdir(out_n):
        return _result(x, "build_failed", [], error="no_output")
    progress("checking")
    _mk(cand)
    spec = SandboxSpec("artifact-copy", read=(*runtime_reads(sys.executable), x.out, WORKER_MAIN), write=(cand,), cpu_s=COPY_T + 10)
    cp = await _sh(be, spec, sys.executable, ["-I", "-S", WORKER_MAIN, "--copy", x.out, v.name, cand], {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
                   cwd=cand, timeout=COPY_T)
    if cp.rc != 0 or cp.timed_out:
        t = cp.out.decode("utf-8", "replace").strip().removeprefix("copy_error:")
        return _result(x, "checks_failed" if t in COPY_TOKENS else "build_failed", [{"id": "static", "ok": False, "token": t}],
                       error=t if t in COPY_TOKENS else "copy_failed")
    toks = C.check_tree(cand, v.type, v.name, taken=v.taken, main_key=env.get("ANTHROPIC_API_KEY"), worker_key=env.get("ARTIFACT_WORKER_ANTHROPIC_KEY"))
    if toks:
        return _result(x, "checks_failed", [{"id": "static", "ok": False, "token": t} for t in toks], error=toks[0])
    checks = [{"id": "static", "ok": True, "token": None}]

    def fail(token, cid):
        return _result(x, "checks_failed", checks + [{"id": cid, "ok": False, "token": token}], error=token)
    m = M.load(cand, v.type)
    units = _units(cand, v.type, m)
    deps = [d for _, u, _, _ in units for d in review.deps_of(u)]
    # C18 before anything is installed
    qs = [(e, n, ver) for e, n, ver, _ in deps]
    osv_note = "no dependencies"
    if qs:
        try:
            tok = _osv_token(qs, await asyncio.to_thread(osv, qs))
        except (OSError, ValueError, KeyError, TypeError):
            return fail("deps_unverified", "C18")
        if tok:
            return fail(tok, "C18")
        osv_note = f"OSV checked {len(qs)} packages, no blocking advisory ({datetime.date.today().isoformat()})"
    checks.append({"id": "C18", "ok": True, "token": None})
    nd = _node()
    progress("installing")
    for label, u, t, um in units:
        if t == "skill":
            continue
        try:
            job = install_job(u, run, x.venv or sys.prefix, nd)
        except JobError as e:
            return fail(_tok(label, e.code), "C12")
        except (RuntimeError, ValueError):
            return fail(_tok(label, "deps_install_failed"), "C12")
        if job:
            r = await _sh(be, job[0], job[1], job[2], job[3], cwd=run, timeout=INSTALL_T)
            if r.rc != 0 or r.timed_out:
                return fail(_tok(label, "deps_install_failed"), "C12")
            for sub in ("vendor", "node_modules"):
                if os.path.isdir(os.path.join(u, sub)) and (bad := C.check_install_size(os.path.join(u, sub))):
                    return fail(_tok(label, bad), "C12")
    checks.append({"id": "C12", "ok": True, "token": None})
    progress("testing")
    shas, tdesc = {}, {}
    for label, u, t, um in units:
        if t == "skill":
            continue
        lang = um.get("language", "python")
        try:
            tj = test_job(u, run, lang, nd)
        except (RuntimeError, ValueError):
            return fail(_tok(label, "tests_failed"), "C13")
        if isinstance(tj, str):
            return fail(_tok(label, tj), "C13")
        r = await _sh(be, tj[0], tj[1], tj[2], tj[3], cwd=u, timeout=TEST_T)
        if r.timed_out:
            return fail(_tok(label, "tests_timeout"), "C13")
        if r.rc != 0:
            return fail(_tok(label, "tests_failed"), "C13")
        if t == "mcp":
            try:
                dd = {}
                tok, s = await _mcp_list(be, u, run, um, nd, dd)
            except (RuntimeError, ValueError):
                tok, s = "mcp_start_failed", {}
            if tok:
                return fail(_tok(label, tok), "C14")
            shas[label or v.name] = s
            tdesc[label or v.name] = dd
    checks += [{"id": "C13", "ok": True, "token": None}] + ([{"id": "C14", "ok": True, "token": None}] if shas else [])
    try:
        sha = tree_sha256(cand)
    except ValueError as e:
        return fail(str(e) if str(e) in ("symlink_escape", "special_file") else "special_file", "C1")
    pm = {l: um for l, _, t, um in units if l}
    rp = os.path.join(root, f"{v.code}.review.md")
    text = review.render(code=v.code, type_=v.type, name=v.name, version=v.version, dept=v.dept, purpose=v.purpose, sha=sha, cand=cand,
                         manifests={v.name: m, **pm}, checks=checks, deps=deps, osv=osv_note, parts=list(pm) or None, tool_desc=tdesc)
    fd = os.open(rp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    progress("done")
    return _result(x, "ready", checks, manifest=m, part_manifests=pm, tool_sha256=shas, content_sha256=sha,
                   tool_desc=tdesc, deps=review.card_deps(deps), osv=osv_note, review_path=rp)


def build(p: dict, progress, **kw) -> dict:
    with _term_cleanup():
        return asyncio.run(abuild(p, progress, **kw))


def run(payload, progress):
    return build(payload, progress)
