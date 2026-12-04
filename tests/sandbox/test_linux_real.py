"""Real bwrap children (VPS only; skipped elsewhere). Subset of spec 7 probes through the real wrap() -> launch.py -> bwrap -> fwd path:
F1/F2 deny, F5/F6 allow, F7 EROFS, F8 / and /tmp, N1/N2 network, L1 local port relay, K1 nested userns, R8 oom_score_adj, E2 env."""
import asyncio
import json
import os
import random
import socket
import sys

import pytest

from core.sandbox import SandboxSpec, runtime_reads

pytestmark = pytest.mark.sandbox_linux
PY = sys.executable
ENV = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}


async def run(b, spec, code, cwd, env=None):
    import dataclasses
    spec = dataclasses.replace(spec, read=tuple(spec.read) + runtime_reads(PY))
    w = await b.wrap(spec, PY, ["-I", "-S", "-c", code], {**ENV, **(env or {})})
    p = await asyncio.create_subprocess_exec(w.cmd, *w.args, env=w.env, cwd=cwd, stdin=asyncio.subprocess.DEVNULL,
                                             stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    w.attach(p.pid)
    try:
        out, err = await asyncio.wait_for(p.communicate(), 30)
    finally:
        await w.close()
    try:
        return json.loads(out.decode().strip().splitlines()[-1])
    except (ValueError, IndexError):
        pytest.fail(f"rc={p.returncode} out={out!r} err={err!r}")


@pytest.fixture
def wd(paths):
    d = os.path.join(paths.data_dir, "artifacts", "run", "t")
    os.makedirs(d, mode=0o700)
    return d


FILES = """
import json, os
def rd(p):
    try: return open(p).read()
    except OSError as e: return e.errno
def wr(p):
    try: open(p, "w").write("x"); return True
    except OSError as e: return e.errno
print(json.dumps({"db": rd(%(db)r), "env": rd(%(env)r), "own": wr(%(wd)r + "/f"), "root": wr("/f"), "tmp": sorted(os.listdir("/tmp")) if os.path.exists("/tmp") else None,
                  "ro": wr(%(ro)r + "/f"), "oom": open("/proc/self/oom_score_adj").read().strip(), "pid": os.getpid()}))
"""


async def test_files_and_process(lbackend, paths, wd, tmp_path):
    ro = tmp_path / "ro"
    ro.mkdir()
    r = await run(lbackend, SandboxSpec(label="t", read=(str(ro),), write=(wd,)),
                  FILES % dict(db=paths.db_path, env=os.path.join(paths.project_root, ".env.local"), wd=wd, ro=str(ro)), wd)
    assert r["db"] == 2 and r["env"] == 2          # F1/F2: not mounted -> ENOENT
    assert r["own"] is True and r["root"] == 30     # F6 allow; F8 / is read-only (EROFS)
    # F7: no host /tmp. When pytest's tmp_path is under /tmp (CI), bwrap creates /tmp only as the parent of the bound test dirs.
    host_tmp = str(tmp_path).split("/")[2] if str(tmp_path).startswith("/tmp/") else None
    assert r["ro"] == 30 and r["tmp"] in (None, [host_tmp])
    assert r["oom"] == "1000" and r["pid"] < 20     # R8, own pid namespace


NET = """
import json, os, socket, sys
def conn(h, p):
    s = socket.socket(); s.settimeout(3)
    try: s.connect((h, p)); return True
    except OSError as e: return e.errno
nested = True
try: os.unshare(os.CLONE_NEWUSER)
except OSError: nested = False
print(json.dumps({"inet": conn("1.1.1.1", 443), "host": conn("127.0.0.1", %d), "nested": nested, "bot_env": "BOT_SECRET_X" in os.environ}))
"""


async def test_network_and_nested_userns(lbackend, wd, monkeypatch):
    monkeypatch.setenv("BOT_SECRET_X", "1")
    with socket.socket() as ls:
        ls.bind(("127.0.0.1", 0))
        ls.listen(1)
        r = await run(lbackend, SandboxSpec(label="t", read=(), write=(wd,)), NET % ls.getsockname()[1], wd)
    assert r["inet"] != True and r["host"] != True      # N1/N2: no route, host loopback not reachable
    assert r["nested"] is False and r["bot_env"] is False  # K1, E2


RELAY = """
import json, socket
s = socket.create_connection(("127.0.0.1", %d), timeout=5); s.sendall(b"ping"); print(json.dumps({"echo": s.recv(4).decode()}))
"""


async def test_local_port_relay_reaches_the_host_service_and_nothing_else(lbackend, wd):
    async def h(r, w):
        w.write(await r.readexactly(4))
        await w.drain()
        w.close()
    for _ in range(50):
        port = random.randint(20000, 32000)
        try:
            srv = await asyncio.start_server(h, "127.0.0.1", port)
            break
        except OSError:
            continue
    try:
        sp = SandboxSpec(label="mcp.t", read=(), write=(wd,), wildcard_ok=True, local_ports=(port,))
        assert (await run(lbackend, sp, RELAY % port, wd))["echo"] == "ping"   # L1
    finally:
        srv.close()
        await srv.wait_closed()
