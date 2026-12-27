"""cmd under the REAL macOS sandbox via the real registry/handler/approver gate (TASK-061-33 stage 6)."""
import asyncio
import os
import subprocess
import time

import sys

import pytest

from core.interfaces import Actor
from tests.acceptance_tools.harness import Run, mk, text
from tests.tools_builtin.test_tb_framework import DEV, OTHER_DEPT, P

DEVP = P("tek", DEV)
SENT = {"DISCORD_TOKEN_X": "SENTINEL-DISCORD-123456", "GEMINI_API_KEY": "SENTINEL-GEMINI-abcdef", "ANTHROPIC_API_KEY": "sk-ant-SENTINELKEY0123456789",
        "GITHUB_TOKEN": "ghp_SENTINEL0123456789abcdefghij"}


@pytest.fixture
def world(tmp_path, sbx, db, monkeypatch):
    for k, v in SENT.items():
        monkeypatch.setenv(k, v)
    b, ctx = mk(tmp_path, db=db)
    run = Run(b, ctx, DEVP)
    run.reset_taint = True  # G2T061-04: cmd taints; each call here stands for a fresh run
    return b, ctx, run


async def test_cmd_basic_and_env_has_no_secrets(world, tmp_path):
    b, ctx, run = world
    r = await run("cmd", {"command": "echo hello-from-cmd; env | sort; pwd; id -u"})
    t = text(r)
    print(t)
    assert r.ok and "hello-from-cmd" in t and "exit_code: 0" in t
    assert not any(v in t for v in SENT.values()) and "SENTINEL" not in t
    keys = {ln.split("=", 1)[0] for ln in t.splitlines() if "=" in ln and ln.split("=", 1)[0].replace("_", "").isalnum() and ln.split("=")[0].isupper()}
    allowed = {"PATH", "HOME", "TMPDIR", "LANG", "PIP_DISABLE_PIP_VERSION_CHECK", "npm_config_cache", "SSL_CERT_FILE", "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY",
               "PWD", "SHLVL", "_", "OLDPWD", "NODE_USE_ENV_PROXY"}
    extra = {k for k in keys if k not in allowed and not k.islower() and not k.startswith("__CF")}
    assert not extra, extra
    assert run.t.tainted is True  # G2T061-04: cmd taints the run
    # the run dir is gone
    assert os.listdir(tmp_path / "data" / "toolruns") == []


async def test_cmd_cannot_read_secrets_or_db(world, tmp_path):
    b, ctx, run = world
    from core.config import PROJECT_ROOT
    (tmp_path / "data" / "x.db").write_text("DBSENTINEL")
    cmds = [f"cat {PROJECT_ROOT}/.env.local; echo rc=$?", f"cat {tmp_path}/data/x.db; echo rc=$?", f"ls {os.path.expanduser('~')}/.ssh; echo rc=$?", f"cat {os.path.expanduser('~')}/.zshrc; echo rc=$?",
            f"ls {tmp_path}/data; echo rc=$?", "cat /etc/passwd; echo rc=$?"]
    outs = []
    for c in cmds:
        r = await run("cmd", {"command": c})
        outs.append(text(r))
        print(c, "=>", text(r).replace("\n", " | ")[:300])
    assert all("DBSENTINEL" not in o for o in outs)
    linux = sys.platform.startswith("linux")
    for c, o in zip(cmds, outs):
        if linux and c.startswith("cat /etc/passwd"):
            continue  # Linux ETC_RO binds /etc/passwd on purpose (getpwuid); names only, no hashes
        if linux and c.startswith(f"ls {tmp_path}/data;"):
            assert "x.db" not in o and "toolruns" in o, o  # bwrap makes empty parents of the bound toolruns dir; the db stays invisible
            continue
        assert "rc=0" not in o, o


@pytest.mark.live_net
async def test_cmd_plain_pip_download(world):
    b, ctx, run = world
    r = await run("cmd", {"command": "python3 -m pip download --no-deps -d . six==1.16.0 2>&1 | tail -3; ls", "timeout_s": 90})
    assert "six-1.16.0" in text(r) and "Saved" in text(r)


@pytest.mark.live_net
async def test_cmd_egress_pypi_ok_example_refused(world):
    b, ctx, run = world
    r = await run("cmd", {"command": "python3 -m pip download --use-deprecated=legacy-certs --cert $SSL_CERT_FILE --no-deps -d . six==1.16.0 2>&1 | tail -3; ls", "timeout_s": 90})
    print(text(r))
    assert "six-1.16.0" in text(r) and ("Saved" in text(r) or ".whl" in text(r))
    for c in ["curl -sS -m 10 -o /dev/null -w '%{http_code}' https://example.com 2>&1; echo rc=$?",
              "curl -sS -m 10 -o /dev/null -w '%{http_code}' http://127.0.0.1:1/ 2>&1; echo rc=$?",
              "curl -sS -m 10 -o /dev/null -w '%{http_code}' https://169.254.169.254/ 2>&1; echo rc=$?",
              "curl -sS -m 10 -o /dev/null https://github.com 2>&1; echo rc=$?",
              "curl -sS -m 10 -o /dev/null https://registry.npmjs.org/ 2>&1; echo rc=$?"]:
        r = await run("cmd", {"command": c})
        print(c, "=>", text(r).replace("\n", " | ")[-200:])
        assert "rc=0" not in text(r) and "200" not in text(r).split("stdout")[1].split("stderr")[0], text(r)


async def test_cmd_timeout_kills_group_and_output_cap(world):
    b, ctx, run = world
    nap = f"sleep 100.{time.time_ns()}"  # ps lists the whole machine: no other program may have the same text
    t0 = time.monotonic()
    r = await run("cmd", {"command": f"echo before; {nap}", "timeout_s": 5})
    dt = time.monotonic() - t0
    print(text(r), dt)
    assert r.error == "cmd_timeout" and "before" in text(r) and dt < 20
    await asyncio.sleep(0.5)
    ps = subprocess.run(["/bin/ps", "-axo", "command"], capture_output=True, text=True).stdout
    assert nap not in ps
    r = await run("cmd", {"command": "yes AAAAAAAAAA | head -c 20000000; yes BBBBBBBBBB | head -c 20000000 >&2", "timeout_s": 30})
    assert r.ok and len(r.content) < 11000, len(r.content)
    r = await run("cmd", {"command": "dd if=/dev/zero of=big bs=1m count=400 2>&1 | tail -2; ls -la big", "timeout_s": 60})
    print(text(r)[-300:])
    assert "exit_code" in text(r)  # fsize rlimit (256MB) caps the file


async def test_cmd_approver_matrix_and_audit(world, db):
    b, ctx, run = world
    ok = await run("cmd", {"command": "echo hi"})
    assert ok.ok
    for kw in ({"trigger": "task_assigned"}, {"trigger": "brainstorm_turn"}, {"human_actor": None}):
        rr = Run(b, ctx, DEVP, **kw)
        r = await rr("cmd", {"command": "echo hi"})
        assert r.error in ("not_approver", "needs_human"), (kw, r)
    ctx.approver_policy.ok = False
    r = await Run(b, ctx, DEVP)("cmd", {"command": "echo secret"})
    assert r.error == "not_approver"
    ctx.approver_policy.ok = True
    r = await Run(b, ctx, P("hr", OTHER_DEPT))("cmd", {"command": "echo hi"})
    assert r.error == "not_allowed"
    rows = await db.fetch("SELECT action, field, new_value FROM audit_log WHERE scope='tool' ORDER BY id")
    print(rows)
    assert any(r_["action"] == "call" for r_ in rows) and sum(r_["action"] == "refuse" for r_ in rows) >= 3
    assert not any("echo" in str(r_["new_value"]) for r_ in rows)


async def test_cmd_tainted_run_and_newline(world):
    b, ctx, run = world
    run.reset_taint = False
    run.t.tainted = True
    assert (await run("cmd", {"command": "echo hi"})).error == "tainted_run"
    run.t.tainted = False
    run.reset_taint = True
    assert (await run("cmd", {"command": "echo hi\necho evil"})).error == "invalid_command"
    assert (await run("cmd", {"command": "echo hi\r"})).error == "invalid_command"
    r = await run("cmd", {"command": "echo hi", "timeout_s": 4})
    assert r.error and "invalid_arguments" in r.error  # min 5


DAEMON = ("import os,sys,time\nif os.fork():\n    os._exit(0)\nos.setsid()\nif os.fork():\n    os._exit(0)\n"
          "sys.stdin.close()\nfor fd in (1, 2):\n    os.close(fd)\n")


def daemon_cmd(body: str) -> str:
    """bash line that starts a real setsid daemon (macOS has no setsid(1)); `body` runs inside it."""
    import base64
    py = DAEMON + body
    return f"echo {base64.b64encode(py.encode()).decode()} | base64 -d > $TMPDIR/d.py; python3 $TMPDIR/d.py; sleep 0.3; echo daemon-started"


async def test_survivor_cannot_write_after_evict(world, tmp_path):
    b, ctx, run = world
    body = ("time.sleep(3)\nres = []\nfor f in (os.getcwd() + '/leak1', os.environ['HOME'] + '/leak2', os.environ['TMPDIR'] + '/leak3', os.getcwd() + '/../work/leak4'):\n"
            "    try:\n        open(f, 'w').write('L')\n        res.append('WROTE ' + f)\n    except OSError as e:\n        res.append('EPERM')\n"
            "open(os.environ['TMPDIR'] + '/../../../daemon_result.txt', 'w').write(repr(res)) if False else None\n"
            "import socket\n")
    # the daemon records its own outcome in a file it is NOT allowed to create after eviction: so we assert via the filesystem
    r = await run("cmd", {"command": daemon_cmd(body)})
    assert r.ok and "daemon-started" in r.content
    await asyncio.sleep(5)
    found = subprocess.run(["/usr/bin/find", str(tmp_path / "data"), "-name", "leak*"], capture_output=True, text=True).stdout
    alive = subprocess.run(["/bin/ps", "-axo", "command"], capture_output=True, text=True).stdout
    print("leak files:", repr(found))
    assert found == ""
    assert os.listdir(tmp_path / "data" / "toolruns") == []


@pytest.mark.skipif(sys.platform != "darwin", reason="Linux: bwrap --unshare-pid + --die-with-parent kills every child, no survivor can exist")
async def test_survivor_is_real_and_alive_control(world, tmp_path):
    """Control for the test above: the daemon really survives the call (it is alive after the group kill), so 'no leak' is not vacuous."""
    b, ctx, run = world
    marker = "SURVIVOR_CONTROL_" + os.urandom(4).hex()
    body = f"time.sleep(6)  # {marker}\n"
    r = await run("cmd", {"command": daemon_cmd(body)})
    assert r.ok
    await asyncio.sleep(1)
    ps = subprocess.run(["/bin/ps", "-axo", "pid,command"], capture_output=True, text=True).stdout
    alive = [ln for ln in ps.splitlines() if "d.py" in ln and "python" in ln.lower() and "toolruns" in ln]
    print("survivor processes:", alive)
    assert alive, "setsid daemon did not survive the call: survivor tests would be vacuous"
    await asyncio.sleep(6)


async def test_memory_watchdog(world):
    b, ctx, run = world
    t0 = time.monotonic()
    r = await run("cmd", {"command": "python3 -c \"import time; x=bytearray(b'a'*(2<<30)); time.sleep(30)\"", "timeout_s": 40})
    dt = time.monotonic() - t0
    print(r.error, dt, text(r)[:200])
    assert r.error == "cmd_memory" and dt < 10


@pytest.mark.live_net
async def test_cmd_survivor_reaches_later_normal_mode_proxy_on_same_port(world, caplog):
    """REPRODUCES Gate 2 G2T061-03 (known, open): cmd runs under a NORMAL-mode proxy (no token); a setsid survivor keeps its localhost:P rule
    and can talk to a later normal-mode proxy bound to the same port. Public mode (fetch child) is token-guarded: see test_p5 in test_e2e_net."""
    import logging
    import re
    from core.sandbox.proxy import EgressProxy
    caplog.set_level(logging.INFO)
    b, ctx, run = world
    body = ("time.sleep(4)\np = int(os.environ['HTTPS_PROXY'].rsplit(':', 1)[1])\nimport socket\n"
            "s = socket.create_connection(('127.0.0.1', p), timeout=10)\ns.sendall(b'CONNECT api.github.com:443 HTTP/1.1\\r\\nHost: x\\r\\n\\r\\n')\ns.recv(100)\n")
    surv = daemon_cmd(body) + "; echo $HTTPS_PROXY"
    r = await run("cmd", {"command": surv})
    port = int(re.search(r"127\.0\.0\.1:(\d+)", r.content).group(1))
    later = EgressProxy("g2t061_03.later", ("api.github.com",))
    srv = await asyncio.start_server(later._handle, "127.0.0.1", port)
    await asyncio.sleep(7)
    srv.close()
    await srv.wait_closed()
    msgs = [x.getMessage() for x in caplog.records if "g2t061_03.later" in x.getMessage()]
    print(msgs)
    assert any("decision=allow" in m for m in msgs), "survivor did not reach the later proxy (G2T061-03 not reproduced)"
