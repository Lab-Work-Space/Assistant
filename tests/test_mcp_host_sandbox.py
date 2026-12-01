"""TASK-050 T2: McpHost runs a real stdio MCP server under the macOS sandbox (spec 3.11, B4, G050-17)."""
import json
import os
import socket
import sys
from pathlib import Path

import pytest

from core.mcp import host as H
from core.sandbox.macos import MacosBackend, SandboxPaths

pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="needs the macOS sandbox")

SERVER = '''
import os, socket, sys
from mcp.server.fastmcp import FastMCP
mcp = FastMCP("sbx")

@mcp.tool()
def read_file(path: str) -> str:
    try:
        return "READ:" + open(path).read()
    except OSError as e:
        return "DENIED:" + type(e).__name__

@mcp.tool()
def write_file(path: str) -> str:
    try:
        open(path, "w").write("x")
        return "WROTE"
    except OSError as e:
        return "DENIED:" + type(e).__name__

@mcp.tool()
def direct(port: int) -> str:
    try:
        socket.create_connection(("127.0.0.1", port), timeout=3).close()
        return "CONNECTED"
    except OSError as e:
        return "DENIED:" + type(e).__name__

@mcp.tool()
def via_proxy(host: str) -> str:
    u = os.environ["HTTPS_PROXY"].split("//")[1].split(":")
    s = socket.create_connection((u[0], int(u[1])), timeout=5)
    s.sendall(f"CONNECT {host}:443 HTTP/1.1\\r\\nHost: {host}:443\\r\\n\\r\\n".encode())
    return s.recv(200).decode().split("\\r\\n")[0]

mcp.run("stdio")
'''


class Log:
    def __init__(self):
        self.rows = []

    def write_log(self, comp, event, level, **kw):
        self.rows.append((event, level, kw))


def make(tmp_path, toml_extra, sandbox="real", server=SERVER):
    paths = {k: tmp_path / k for k in ("proj", "data", "knowledge", "logs")}
    for d in paths.values():
        d.mkdir(exist_ok=True, mode=0o700)
    rp = os.path.realpath
    sp = SandboxPaths(home=rp(os.path.expanduser("~")), project_root=rp(paths["proj"]), data_dir=rp(paths["data"]),
                      db_path=rp(paths["data"] / "emp.db"), knowledge_dir=rp(paths["knowledge"]), log_dir=rp(paths["logs"]))
    d = tmp_path / "mcp" / "fake"
    d.mkdir(parents=True)
    (d / "server.py").write_text(server)
    (d / "server.toml").write_text(f'name = "fake"\nenabled = true\ncommand = "{sys.executable}"\nargs = ["server.py"]\n{toml_extra}')
    be = MacosBackend(sp) if sandbox == "real" else sandbox
    log = Log()
    return H.McpHost(tmp_path / "mcp", paths["data"], log, {}, environ={"USER": "u"}, sandbox=be, ping_s=30), log, paths


async def call(h, tool, args):
    s = h._svcs["fake"]
    return (await s.session.call_tool(tool, args)).content[0].text


async def test_real_backend_lists_tools_and_denies_reads(tmp_path):
    h, log, paths = make(tmp_path, '[sandbox]\nhosts = ["api.example.com"]\n')
    sentinel = paths["proj"] / "sentinel.txt"
    sentinel.write_text("SECRET")
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    await h.start()
    try:
        assert await h.wait_state("fake") == "running", log.rows
        assert {"read_file", "via_proxy"} <= set(h.live_tools("fake"))
        assert (await call(h, "read_file", {"path": str(sentinel)})).startswith("DENIED")
        assert (await call(h, "read_file", {"path": str(tmp_path / "mcp" / "fake" / "server.toml")})).startswith("READ:")
        # the per-server write dir is writable, its sibling data dir is not
        assert await call(h, "write_file", {"path": str(paths["data"] / "mcp" / "fake" / "w")}) == "WROTE"
        assert (await call(h, "write_file", {"path": str(paths["data"] / "x")})).startswith("DENIED")
        # network: no direct socket, a proxy refusal for a host outside the allowlist
        assert (await call(h, "direct", {"port": listener.getsockname()[1]})).startswith("DENIED")
        assert " 403 " in await call(h, "via_proxy", {"host": "evil.example.org"})
    finally:
        await h.stop()
        listener.close()


async def test_no_backend_is_not_configured(tmp_path):
    h, log, _ = make(tmp_path, '[sandbox]\nhosts = []\n', sandbox=H.UNAVAILABLE)
    await h.start()
    assert await h.wait_state("fake", ("not_configured",)) == "not_configured"
    assert ("mcp.not_configured", "INFO", {"service": "fake", "reason": "sandbox_unavailable"}) in log.rows
    await h.stop()


async def test_missing_sandbox_table_is_not_configured(tmp_path):
    h, log, _ = make(tmp_path, "")
    await h.start()
    assert await h.wait_state("fake", ("not_configured",)) == "not_configured"
    assert log.rows[-1][2]["reason"] == "sandbox_hosts_missing"
    await h.stop()


@pytest.mark.parametrize("body", ['write = ["{svc_data}/../x"]', 'write = ["/tmp/x"]', 'write = ["{svc_data}/A"]',
                                  'hosts = ["a b"]', 'hosts = "x"', 'bogus = 1', 'write = []'])
def test_load_server_refuses_bad_sandbox(tmp_path, body):
    f = tmp_path / "server.toml"
    f.write_text(f'name = "fake"\ncommand = "x"\n[sandbox]\n{body}\n')
    with pytest.raises(H.ServerConfigError, match="bad_sandbox"):
        H.load_server(f)


def test_load_server_sandbox_ok_and_default_write(tmp_path):
    f = tmp_path / "server.toml"
    f.write_text('name = "fake"\ncommand = "x"\n[sandbox]\nhosts = ["*.googleapis.com", "api.x.com"]\n')
    assert H.load_server(f).sandbox == {"hosts": ("*.googleapis.com", "api.x.com"), "write": ("{svc_data}",), "local_ports": ()}


# ---- AT-B2r (G2-01): a sandboxed MCP server that leaves a background descendant: nothing survives close/remove/replace
FORKER = '''
import os, subprocess, sys
from mcp.server.fastmcp import FastMCP
mcp = FastMCP("forker")
p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"])
open(os.path.join(os.environ["HOME"], "child.pid"), "w").write(str(p.pid))
mcp.run("stdio")
'''


async def _gone(pid, deadline=10):
    import asyncio
    import time
    end = time.monotonic() + deadline
    while time.monotonic() < end:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        except PermissionError:
            pass  # EPERM: not yet
        await asyncio.sleep(0.1)
    return False


async def _pid(path, deadline=10):
    import asyncio
    import time
    end = time.monotonic() + deadline
    while time.monotonic() < end:
        if path.exists() and path.read_text():
            return int(path.read_text())
        await asyncio.sleep(0.1)
    raise AssertionError("no child pid")


def _art_cfg(h, tmp_path):
    from core.artifacts.hashing import tree_sha256
    root = tmp_path / "art"
    root.mkdir(exist_ok=True)
    (root / "server.py").write_text(FORKER)
    run = H.artifact_run_dir(h.data_dir, "art") / "home"
    return H.ServerConfig(name="art", enabled=True, command=sys.executable, args=("server.py",), call_timeout_s=5, rate_per_min=30,
                          max_concurrency=1, literals={}, secrets={}, pin={}, root=root, sandbox={"hosts": [], "write": []},
                          content_sha256=tree_sha256(root)), run


async def test_b2r_stop_kills_descendant_of_2a_server(tmp_path):
    h, log, paths = make(tmp_path, '[sandbox]\nhosts = []\n', server=FORKER)
    await h.start()
    assert await h.wait_state("fake") == "running", log.rows
    pid = await _pid(paths["data"] / "mcp" / "fake" / "child.pid")
    await h.stop()
    assert await _gone(pid)


async def test_b2r_remove_and_replace_kill_descendant_of_artifact(tmp_path):
    h, log, paths = make(tmp_path, '[sandbox]\nhosts = []\n')
    cfg, run = _art_cfg(h, tmp_path)
    try:
        h.add_artifact(cfg)
        assert await h.wait_state("art") == "running", log.rows
        pid1 = await _pid(run / "child.pid")
        (run / "child.pid").unlink()
        h.add_artifact(cfg)  # replace
        assert await _gone(pid1)
        assert await h.wait_state("art") == "running", log.rows
        pid2 = await _pid(run / "child.pid")
        await h.remove_artifact("art")
        assert await _gone(pid2)
    finally:
        await h.stop()


# ---- TASK-074 local_ports (G1T074-05)
@pytest.mark.parametrize("val", ["[80]", "[70000]", "[40000]", "[32768]", "[1023]", "[true]", '["8888"]', "[8888, 8888]", "[1100, 1101, 1102]",
                                "[18888.0]", "18888", "[[1]]", "{}"])
def test_load_server_refuses_bad_local_ports(tmp_path, val):
    f = tmp_path / "server.toml"
    f.write_text(f'name = "fake"\ncommand = "x"\n[sandbox]\nlocal_ports = {val}\n')
    with pytest.raises(H.ServerConfigError, match="bad_sandbox"):
        H.load_server(f)


def test_load_server_local_ports_ok(tmp_path):
    f = tmp_path / "server.toml"
    f.write_text('name = "fake"\ncommand = "x"\n[sandbox]\nlocal_ports = [1024, 32767]\n')
    assert H.load_server(f).sandbox["local_ports"] == (1024, 32767)


class Spy:
    name = "spy"

    def __init__(self):
        self.specs = []

    async def wrap(self, spec, cmd, args, env):
        self.specs.append(spec)
        raise ValueError("sandbox_path_invalid")  # stop after capturing; the host reports not_configured


async def test_artifacts_never_get_local_ports_but_owner_servers_do(tmp_path):
    spy = Spy()
    h, log, _ = make(tmp_path, '[sandbox]\nhosts = []\nlocal_ports = [18888]\n', sandbox=spy)
    await h.start()
    assert await h.wait_state("fake", ("not_configured",)) == "not_configured"
    assert spy.specs[0].local_ports == (18888,) and spy.specs[0].wildcard_ok
    cfg, _ = _art_cfg(h, tmp_path)
    cfg = H.ServerConfig(**{**cfg.__dict__, "sandbox": {"hosts": [], "write": [], "local_ports": (18888,)}})
    h.add_artifact(cfg)
    assert await h.wait_state("art", ("not_configured",)) == "not_configured"
    assert spy.specs[-1].label == "mcp.art" and spy.specs[-1].local_ports == () and not spy.specs[-1].wildcard_ok
    await h.stop()


def _backend(tmp_path):
    return make(tmp_path, "")[0].sandbox


@pytest.mark.parametrize("kw", [dict(wildcard_ok=False), dict(wildcard_ok=True, public_web=True, local_ports=(18888,)),
                                dict(wildcard_ok=True, local_ports=(80,)), dict(wildcard_ok=True, local_ports=(40000,)),
                                dict(wildcard_ok=True, local_ports=(True,)), dict(wildcard_ok=True, local_ports=(1100, 1101, 1102))])
async def test_macos_backend_refuses_unsafe_local_ports(tmp_path, kw):
    from core.sandbox import SandboxSpec
    be = _backend(tmp_path)
    kw = {"local_ports": (18888,), **kw}
    spec = SandboxSpec(label="mcp.x", read=(str(tmp_path),), write=(), **kw)
    with pytest.raises(ValueError, match="sandbox_spec_invalid"):
        await be.wrap(spec, sys.executable, ["-c", "pass"], {})


async def test_macos_profile_has_the_port_only_when_set(tmp_path):
    from core.sandbox import SandboxSpec
    be = _backend(tmp_path)
    for ports in ((18888,), ()):
        w = await be.wrap(SandboxSpec(label="mcp.x", read=(str(tmp_path / "mcp"),), write=(), wildcard_ok=True, local_ports=ports),
                          sys.executable, ["-c", "pass"], {})
        text = " ".join(w.args)
        assert ('(remote ip "localhost:18888")' in text) == bool(ports)
        assert text.count('remote ip "localhost:') == len(ports)
        await w.close()


def _free_low_port():
    import random
    for _ in range(200):
        p = random.randint(20000, 30000)
        s = socket.socket()
        try:
            s.bind(("127.0.0.1", p))
        except OSError:
            s.close()
            continue
        s.listen(1)
        return s, p
    raise AssertionError("no free port")


async def test_local_ports_reach_only_the_listed_port_live(tmp_path):
    ok_sock, ok_port = _free_low_port()
    other = socket.socket()
    other.bind(("127.0.0.1", 0))
    other.listen(1)
    h, log, _ = make(tmp_path, f'[sandbox]\nhosts = []\nlocal_ports = [{ok_port}]\n')
    await h.start()
    try:
        assert await h.wait_state("fake") == "running", log.rows
        assert await call(h, "direct", {"port": ok_port}) == "CONNECTED"
        assert (await call(h, "direct", {"port": other.getsockname()[1]})).startswith("DENIED")
    finally:
        await h.stop()
        ok_sock.close()
        other.close()
