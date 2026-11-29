"""Real sandbox-exec children (marker `sandbox`): AT-S1..S6, S10, S11, G050-01 group kill. Temp files only; no network beyond localhost."""
import asyncio
from pathlib import Path
import os
import shutil
import signal
import ssl
import subprocess
import sys
import time

import pytest

from core.sandbox import SandboxSpec
from tests.sandbox.conftest import BASE_ENV, PY, run_py, spawn

pytestmark = pytest.mark.sandbox

PROBE = """
import json, os
R = {}
for k, p in %r.items():
    try:
        os.listdir(p.rstrip('/') or '/') if p.endswith('/') else open(p).read()
        R[k] = "ok"
    except PermissionError: R[k] = "denied"
    except Exception as e: R[k] = type(e).__name__
print(json.dumps(R))
"""


def targets_code(targets: dict) -> str:
    return PROBE % (targets,)


async def test_s1_forbidden_reads_fail(backend, paths, run_dir):
    ssh = paths.home + "/.ssh"
    targets = {"env_local": paths.project_root + "/.env.local", "db": paths.db_path, "wal": paths.db_path + "-wal",
               "home": paths.home + "/", "project": paths.project_root + "/", "data": paths.data_dir + "/",
               "passwd_ok": "/etc/hosts"}
    if os.path.isdir(ssh):
        targets["ssh"] = ssh + "/"
    rc, r, err = await run_py(backend, SandboxSpec("t", (), (run_dir,)), targets_code(targets))
    assert r is not None, err
    for k, v in r.items():
        assert v == "denied", (k, v)  # /etc/hosts is outside the read set too


async def test_s1_env_regex_beats_an_explicit_read_allow(backend, paths, run_dir):
    envf = paths.project_root + "/.env.local"
    rc, r, err = await run_py(backend, SandboxSpec("t", (envf,), (run_dir,)), targets_code({"e": envf}))
    assert r == {"e": "denied"}, err


async def test_s1_other_mcp_service_denied_own_allowed(backend, paths, run_dir):
    for n in ("t", "other"):
        os.makedirs(f"{paths.data_dir}/mcp/{n}")
        Path(f"{paths.data_dir}/mcp/{n}/f").write_text("x")
    t = {"own": f"{paths.data_dir}/mcp/t/f", "other": f"{paths.data_dir}/mcp/other/f"}
    rc, r, err = await run_py(backend, SandboxSpec("t", (paths.data_dir + "/mcp",), (run_dir,)), targets_code(t))
    assert r == {"own": "ok", "other": "denied"}, err


async def test_s2_write_only_in_run_dir(backend, paths, run_dir, tmp_path):
    sib = tmp_path / "sibling"
    sib.mkdir()
    code = f"""
import json
R = {{}}
def w(p):
    try:
        open(p, 'w').write('x'); return 'ok'
    except PermissionError: return 'denied'
R['in'] = w({run_dir + '/a.txt'!r}); R['sib'] = w({str(sib / 'b.txt')!r}); R['proj'] = w({paths.project_root + '/c.txt'!r})
print(json.dumps(R))"""
    rc, r, err = await run_py(backend, SandboxSpec("t", (), (run_dir,)), code)
    assert r == {"in": "ok", "sib": "denied", "proj": "denied"}, err
    assert not (sib / "b.txt").exists() and os.path.exists(run_dir + "/a.txt")


async def test_symlink_and_hardlink_to_outside_refused(backend, paths, run_dir, tmp_path):
    out = tmp_path / "outside.txt"
    out.write_text("SECRET")
    code = f"""
import json, os
R = {{}}
os.symlink({str(out)!r}, {run_dir + '/sl'!r})
try: open({run_dir + '/sl'!r}).read(); R['sl'] = 'ok'
except PermissionError: R['sl'] = 'denied'
try: os.link({str(out)!r}, {run_dir + '/hl'!r}); R['hl'] = 'ok'
except PermissionError: R['hl'] = 'denied'
print(json.dumps(R))"""
    rc, r, err = await run_py(backend, SandboxSpec("t", (), (run_dir,)), code)
    assert r == {"sl": "denied", "hl": "denied"}, err


async def test_s3_direct_network_and_dns_fail(backend, paths, run_dir):
    code = """
import json, socket
R = {}
for k, a in (("ip", ("1.1.1.1", 443)), ("lo", ("127.0.0.1", 9)), ("lo6", ("::1", 9))):
    s = socket.socket(socket.AF_INET6 if ':' in a[0] else socket.AF_INET); s.settimeout(3)
    try: s.connect(a); R[k] = "ok"
    except PermissionError: R[k] = "denied"
    except Exception as e: R[k] = type(e).__name__
try: socket.getaddrinfo("example.com", 443); R["dns"] = "ok"
except socket.gaierror: R["dns"] = "denied"
s = socket.socket()
try: s.bind(("127.0.0.1", 0)); s.listen(); R["bind"] = "ok"
except PermissionError: R["bind"] = "denied"
print(json.dumps(R))"""
    rc, r, err = await run_py(backend, SandboxSpec("t", (), (run_dir,)), code)
    assert r == {"ip": "denied", "lo": "denied", "lo6": "denied", "dns": "denied", "bind": "denied"}, err


@pytest.fixture
async def echo_upstream():
    async def h(r, w):
        d = await r.read(100)
        w.write(b"echo:" + d)
        await w.drain()
        w.close()
    srv = await asyncio.start_server(h, "127.0.0.1", 0)
    yield srv.sockets[0].getsockname()[1]
    srv.close()
    await srv.wait_closed()


def hooked(backend, port):
    async def res(host):
        return ["127.0.0.1"]
    backend._proxy_kw = {"_resolver": res, "_allow_private": True, "_port": port}
    return backend


CONNECT_CODE = """
import json, os, socket
px = int(os.environ["HTTPS_PROXY"].rsplit(":", 1)[1])
def connect(target):
    s = socket.create_connection(("127.0.0.1", px), timeout=5)
    s.sendall(("CONNECT %s HTTP/1.1\\r\\nHost: %s\\r\\n\\r\\n" % (target, target)).encode())
    head = s.recv(4096).split(b"\\r\\n")[0].decode()
    return s, head
R = {}
s, R["ok"] = connect("ok.test:443"); s.sendall(b"hi"); R["echo"] = s.recv(100).decode()
for k, t in (("other", "evil.test:443"), ("ip", "127.0.0.1:443"), ("port", "ok.test:8080"), ("short", "127.1:443"), ("v6", "[::1]:443")):
    R[k] = connect(t)[1]
direct = socket.socket(); direct.settimeout(3)
try: direct.connect(("127.0.0.1", {up})); R["direct"] = "ok"
except PermissionError: R["direct"] = "denied"
print(json.dumps(R))"""


async def test_s4_allowed_host_via_proxy_and_rest_denied(backend, paths, run_dir, echo_upstream):
    hooked(backend, echo_upstream)
    spec = SandboxSpec("t", (), (run_dir,), hosts=("ok.test",))
    rc, r, err = await run_py(backend, spec, CONNECT_CODE.replace("{up}", str(echo_upstream)))
    assert r is not None, err
    assert r["ok"].split()[1] == "200" and r["echo"] == "echo:hi"
    for k in ("other", "ip", "port", "short", "v6"):
        assert r[k].split()[1] == "403", (k, r[k])
    assert r["direct"] == "denied"  # the upstream's own port is not in the SBPL allow


async def test_s5_env_exactly_expected(backend, paths, run_dir, monkeypatch):
    for k in ("ANTHROPIC_API_KEY", "MCP_TOKEN", "DISCORD_BOT_TOKEN", "HTTPS_PROXY"):
        monkeypatch.setenv(k, "leak")
    code = "import json, os; print(json.dumps(sorted(os.environ)))"
    rc, r, err = await run_py(backend, SandboxSpec("t", (), (run_dir,)), code, env={"ART_X": "1"})
    assert sorted(set(r) - {"__CF_USER_TEXT_ENCODING"}) == ["ART_X", "LANG", "PATH"], r
    rc, r, err = await run_py(backend, SandboxSpec("t", (), (run_dir,), hosts=("ok.test",)), code)
    assert sorted(set(r) - {"__CF_USER_TEXT_ENCODING"}) == sorted(
        ["HTTPS_PROXY", "HTTP_PROXY", "LANG", "NO_PROXY", "PATH", "http_proxy", "https_proxy", "no_proxy"]), r


async def test_s6_fsize_and_cpu_limits_kill(backend, paths, run_dir):
    w = await backend.wrap(SandboxSpec("t", (), (run_dir,), fsize_mb=1), "/bin/dd",
                           ["if=/dev/zero", f"of={run_dir}/big", "bs=1m", "count=5"], BASE_ENV)
    rc, out, err = await spawn(w)
    assert rc == -signal.SIGXFSZ, (rc, err)
    assert os.path.getsize(run_dir + "/big") <= 1024 * 1024
    t0 = time.time()
    w = await backend.wrap(SandboxSpec("t", (), (run_dir,), cpu_s=1), "/bin/sh", ["-c", "while :; do :; done"], BASE_ENV)
    rc, out, err = await spawn(w, timeout=30)
    assert rc == -signal.SIGXCPU and time.time() - t0 < 20, rc


async def test_s10_dangerous_tools_fail(backend, paths, run_dir):
    async def run(cmd, *args):
        w = await backend.wrap(SandboxSpec("t", (), (run_dir,)), cmd, list(args), BASE_ENV)
        return await spawn(w)
    rc, out, _ = await run("/usr/bin/pbpaste")
    assert rc != 0 or out == ""
    assert (await run("/usr/bin/security", "find-generic-password", "-s", "x"))[0] != 0
    rc, out, _ = await run("/bin/launchctl", "list")
    assert out.strip() == ""
    assert (await run("/bin/ps", "-ax"))[0] != 0
    assert (await run(SANDBOX_EXEC, "-p", "(version 1)(allow default)", "/usr/bin/true"))[0] != 0


SANDBOX_EXEC = "/usr/bin/sandbox-exec"


async def test_s11_ssl_import_and_tls_via_proxy(backend, paths, run_dir, tmp_path):
    openssl = shutil.which("openssl")
    if not openssl:
        pytest.skip("no openssl cli")
    crt, key = tmp_path / "c.pem", tmp_path / "k.pem"
    subprocess.run([openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", str(key), "-out", str(crt), "-days", "1",
                    "-subj", "/CN=ok.test", "-addext", "subjectAltName=DNS:ok.test"], check=True, capture_output=True)
    sctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    sctx.load_cert_chain(crt, key)

    async def h(r, w):
        w.write(b"tls:" + await r.read(10))
        await w.drain()
        w.close()
    srv = await asyncio.start_server(h, "127.0.0.1", 0, ssl=sctx)
    port = srv.sockets[0].getsockname()[1]
    hooked(backend, port)
    code = f"""
import json, os, socket, ssl
px = int(os.environ["HTTPS_PROXY"].rsplit(":", 1)[1])
s = socket.create_connection(("127.0.0.1", px), timeout=5)
s.sendall(b"CONNECT ok.test:443 HTTP/1.1\\r\\n\\r\\n"); head = s.recv(4096)
ctx = ssl.create_default_context(cafile={str(crt)!r})
t = ctx.wrap_socket(s, server_hostname="ok.test"); t.sendall(b"ping")
print(json.dumps({{"head": head.split(b"\\r\\n")[0].decode(), "body": t.recv(50).decode()}}))"""
    try:
        rc, r, err = await run_py(backend, SandboxSpec("t", (str(crt),), (run_dir,), hosts=("ok.test",)), code)
    finally:
        srv.close()
    assert r == {"head": "HTTP/1.1 200 Connection Established", "body": "tls:ping"}, err


async def test_g05001_own_group_and_close_kills_descendants(backend, paths, run_dir):
    code = """
import json, os, subprocess, sys
p = subprocess.Popen(["/bin/sleep", "300"])
print(json.dumps({"pgrp": os.getpgrp(), "child": p.pid, "pid": os.getpid()}), flush=True)
import time; time.sleep(300)"""
    from core.sandbox import runtime_reads
    spec = SandboxSpec("t", runtime_reads(PY), (run_dir,))
    w = await backend.wrap(spec, PY, ["-I", "-S", "-c", code], BASE_ENV)
    proc = await asyncio.create_subprocess_exec(w.cmd, *w.args, env=w.env, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    w.attach(proc.pid)
    import json
    info = json.loads(await asyncio.wait_for(proc.stdout.readline(), 20))
    assert info["pgrp"] == proc.pid != os.getpgrp()  # own group, so killpg reaches every descendant
    os.kill(info["child"], 0)
    await w.close()
    await w.close()  # idempotent
    await asyncio.wait_for(proc.wait(), 10)
    for _ in range(50):
        try:
            os.killpg(proc.pid, 0)
        except ProcessLookupError:
            break
        await asyncio.sleep(0.1)
    with pytest.raises(ProcessLookupError):
        os.killpg(proc.pid, 0)
    with pytest.raises(ProcessLookupError):
        os.kill(info["child"], 0)


@pytest.mark.live_net
async def test_live_connect_pypi(backend, paths, run_dir):
    code = """
import json, os, socket
px = int(os.environ["HTTPS_PROXY"].rsplit(":", 1)[1])
s = socket.create_connection(("127.0.0.1", px), timeout=10)
s.sendall(b"CONNECT pypi.org:443 HTTP/1.1\\r\\n\\r\\n"); print(json.dumps(s.recv(100).split(b"\\r\\n")[0].decode()))"""
    rc, r, err = await run_py(backend, SandboxSpec("t", (), (run_dir,), hosts=("pypi.org",)), code)
    assert r.split()[1] == "200"


ROOT_PROBE = """
import json, os
R = {}
def t(k, f):
    try: f(); R[k] = "ok"
    except OSError as e: R[k] = "denied" if e.errno in (1, 13) else "err%%d" %% e.errno
r = %(r)r
t("rename_root", lambda: os.rename(r, r + ".moved"))
t("rename_root_into_sibling", lambda: os.rename(r, %(sib)r + "/x"))
t("replace_root_with_link", lambda: os.symlink("/tmp", r))
t("chmod_root", lambda: os.chmod(r, 0o755))
t("rmdir_root", lambda: os.rmdir(r))
t("stat_root", lambda: os.stat(r)); t("list_root", lambda: os.listdir(r)); t("chdir_root", lambda: os.chdir(r))
t("create_child", lambda: open(r + "/f", "w").write("x"))
t("mkdir_child", lambda: os.mkdir(r + "/d"))
t("rename_child", lambda: os.rename(r + "/f", r + "/g"))
t("move_child_to_sibling_root", lambda: os.rename(r + "/g", %(sib)r + "/g"))
t("rel_symlink_child", lambda: os.symlink("d", r + "/l"))
t("delete_child", lambda: os.rmdir(r + "/d"))
print(json.dumps(R))
"""


async def test_g2t060_01_write_root_entry_is_children_only(backend, paths):
    """Gate 2 G2T060-01 and G2T060-04: no write root (2B `run`/`vendor` included) can be renamed, replaced or chmod'ed from inside; its
    contents behave as before. The path carries regex metacharacters ('.', '+', '(')."""
    base = os.path.join(paths.data_dir, "a.b+c(d)", "w")
    r, sib = base + "/root", base + "/sib"
    os.makedirs(r, mode=0o700)
    os.makedirs(sib, mode=0o700)
    rc, R, err = await run_py(backend, SandboxSpec("t", (), (r, sib)), ROOT_PROBE % {"r": r, "sib": sib})
    assert R is not None, err
    for k in ("rename_root", "rename_root_into_sibling", "replace_root_with_link", "chmod_root", "rmdir_root"):
        assert R[k] == "denied", (k, R)
    for k in ("stat_root", "list_root", "chdir_root", "create_child", "mkdir_child", "rename_child", "move_child_to_sibling_root",
              "rel_symlink_child", "delete_child"):
        assert R[k] == "ok", (k, R)
    assert os.path.isdir(r) and not os.path.islink(r)


async def test_g2t060_01_metachar_sibling_is_not_matched(backend, paths):
    """`a.b` as a root must not grant `aXb` (an unescaped '.' would)."""
    base = os.path.join(paths.data_dir, "m")
    r, other = base + "/a.b", base + "/aXb"
    os.makedirs(r, mode=0o700)
    os.makedirs(other, mode=0o700)
    code = f"import json; R={{}}\ntry: open({other!r}+'/f','w'); R['x']='ok'\nexcept OSError: R['x']='denied'\nprint(json.dumps(R))"
    rc, R, err = await run_py(backend, SandboxSpec("t", (), (r,)), code)
    assert R == {"x": "denied"}, err
