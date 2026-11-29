"""artifact_build with a fake worker (spec 7 pipeline tests). Candidate copy, tests and the MCP listing run in the REAL macOS
sandbox; the live pip/npm install and the live OSV query are replaced (no network)."""
import asyncio
from pathlib import Path
import json
import os
import shutil
import signal
import subprocess
import sys
import textwrap
import time
from types import SimpleNamespace

import pytest

from core.artifacts.hashing import tree_sha256
from core.jobs import runner as R
from core.jobs.kinds import JobError, artifact_build as B
from core.sandbox import ApiForwardCfg, SandboxSpec
from core.sandbox.proxy import Meter
from tests.sandbox.conftest import backend, paths, spawn  # noqa: F401  (fixtures)

pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="real sandbox needs macOS")
KEY = "sk-ant-api03-" + "Z9y8X7w6V5u4T3s2R1q0" * 2
HASH = "sha256:" + "ab" * 32

MAIN = 'import json, sys\nreq = json.loads(sys.stdin.readline())\nprint(json.dumps({"ok": True, "content": str(req["args"].get("text", ""))}))\n'
TEST = "import unittest\nclass T(unittest.TestCase):\n    def test_ok(self):\n        self.assertEqual(1 + 1, 2)\n"
TOOL_TOML = '''name = "demo"
description = "Echo the text"
language = "python"
class = "read"
timeout_s = 10
[input_schema]
type = "object"
additionalProperties = false
[input_schema.properties.text]
type = "string"
'''


def tool_tree(out, name="demo", test=TEST, extra=None):
    d = out / name
    (d / "tests").mkdir(parents=True)
    (d / "manifest.toml").write_text(TOOL_TOML.replace('"demo"', f'"{name}"', 1))
    (d / "main.py").write_text(MAIN)
    if test is not None:
        (d / "tests" / "test_main.py").write_text(test)
    for rel, body in (extra or {}).items():
        (d / rel).parent.mkdir(parents=True, exist_ok=True)
        (d / rel).write_text(body)


SKILL = "---\nname: demo\ndescription: Advice\n---\nBe kind.\n"


def skill_tree(out, text=SKILL):
    (out / "demo").mkdir(parents=True)
    (out / "demo" / "SKILL.md").write_text(text)


@pytest.fixture
def P(paths, backend):
    root = os.path.join(paths.data_dir, "artifacts", "build")
    os.makedirs(root, mode=0o700)
    seen = []

    def make(type_="tool", **kw):
        pl = {"code": "ART-MKT-0001", "name": "demo", "type": type_, "purpose": "echo text back", "needs": {}, "timeout_s": 1800,
              "build_cap_cents": 200, "max_turns": 10, "model": "m", "taken": [], "build_root": root, "version": 1, "dept": "MKT"}
        pl.update(kw)
        return pl
    make.root, make.seen, make.backend = root, seen, backend
    return make


def go(P, tree_fn, type_="tool", worker=None, osv=None, env=None, **kw):
    w = worker or (lambda x: tree_fn(__import__("pathlib").Path(x.out)))
    seen = P.seen
    return B.build(P(type_, **kw), seen.append, worker=w, backend=P.backend, osv=osv or (lambda q: [[] for _ in q]), env=env or {})


def test_ready_tool(P):
    r = go(P, tool_tree)
    assert r["status"] == "ready" and r["error"] is None, r
    cand = os.path.join(P.root, "ART-MKT-0001.cand")
    assert r["content_sha256"] == tree_sha256(cand)
    assert [c["id"] for c in r["checks"]] == ["static", "C18", "C12", "C13"] and all(c["ok"] for c in r["checks"])
    assert r["manifest"]["name"] == "demo" and r["usage"] == B.ZERO
    rv = Path(r["review_path"]).read_text()
    assert r["content_sha256"] in rv and "main.py" in rv and oct(os.stat(r["review_path"]).st_mode & 0o777) == "0o600"
    assert P.seen == ["preparing", "building", "checking", "installing", "testing", "done"]
    assert len(json.dumps(r)) < 64_000


def test_ready_skill_needs_no_tests(P):
    r = go(P, skill_tree, "skill")
    assert r["status"] == "ready", r
    assert [c["id"] for c in r["checks"]] == ["static", "C18", "C12", "C13"]


@pytest.mark.parametrize("fn,token", [
    (lambda o: tool_tree(o, test="import unittest\nclass T(unittest.TestCase):\n    def test_x(self): self.fail('no')\n"), "tests_failed"),
    (lambda o: tool_tree(o, test=None), "tests_missing"),
])
def test_c13_tokens(P, fn, token):
    r = go(P, fn)
    assert r["status"] == "checks_failed" and r["error"] == token, r


def test_c13_timeout(P, monkeypatch):
    monkeypatch.setattr(B, "TEST_T", 1)
    r = go(P, lambda o: tool_tree(o, test="import time, unittest\nclass T(unittest.TestCase):\n    def test_x(self): time.sleep(20)\n"))
    assert r["error"] == "tests_timeout"


def test_tests_have_no_network_and_cannot_read_project(P):
    probe = ("import os, socket, unittest\nclass T(unittest.TestCase):\n    def test_x(self):\n"
             "        with self.assertRaises(OSError): socket.create_connection(('1.1.1.1', 443), 3)\n"
             "        with self.assertRaises(OSError): open(os.path.expanduser('~/.ssh/id_rsa')).read()\n")
    assert go(P, lambda o: tool_tree(o, test=probe))["status"] == "ready"


@pytest.mark.parametrize("extra,token", [
    ({".npmrc": "registry=http://evil/"}, "forbidden_file"),                              # AT-C1
    ({"sub/pip.conf": "[global]"}, "forbidden_file"),
    ({"package.json": '{"dependencies":{"a":"1.0.0"}}',
      "package-lock.json": json.dumps({"lockfileVersion": 3, "packages": {"": {}, "node_modules/a": {"link": True}}})}, "deps_source_forbidden"),  # AT-C2
])
def test_static_tokens(P, extra, token):
    r = go(P, lambda o: tool_tree(o, extra=extra))
    assert r["status"] == "checks_failed" and r["error"] == token, r
    assert not os.path.isdir(os.path.join(P.root, "ART-MKT-0001.cand", "vendor"))


LOCK = {"requirements.lock": f"requests==2.0.0 --hash={HASH}\n"}


def test_osv_malware_blocks_before_install(P):  # AT-C3
    r = go(P, lambda o: tool_tree(o, extra=LOCK), osv=lambda q: [[{"id": "MAL-2025-1", "sev": "", "fixed": False}] for _ in q])
    assert r["error"] == "deps_vulnerable:requests" and r["checks"][-1]["id"] == "C18"


def test_osv_high_with_fix_blocks_but_high_without_fix_does_not(P, monkeypatch):
    mk = lambda fixed: (lambda q: [[{"id": "GHSA-x", "sev": "HIGH", "fixed": fixed}] for _ in q])
    assert go(P, lambda o: tool_tree(o, extra=LOCK), osv=mk(True))["error"] == "deps_vulnerable:requests"
    monkeypatch.setattr(B, "install_job", lambda *a: None)  # live install skipped (no network)
    assert go(P, lambda o: tool_tree(o, extra=LOCK), osv=mk(False))["status"] == "ready"


def test_osv_unreachable_fails_closed(P):  # AT-C4
    def down(q):
        raise TimeoutError
    r = go(P, lambda o: tool_tree(o, extra=LOCK), osv=down)
    assert r["status"] == "checks_failed" and r["error"] == "deps_unverified"


def test_deps_listed_on_card_and_in_review(P, monkeypatch):
    monkeypatch.setattr(B, "install_job", lambda *a: None)
    r = go(P, lambda o: tool_tree(o, extra=LOCK))
    assert r["deps"] == {"python": 1, "npm": 0, "names": ["requests==2.0.0"], "more": 0} and "OSV checked 1" in r["osv"]
    assert "requests==2.0.0" in Path(r["review_path"]).read_text()


def test_install_failure_token(P, monkeypatch):
    monkeypatch.setattr(B, "install_job", lambda *a: (SandboxSpec("artifact-install", read=(), write=()), "/usr/bin/false", [], {}))
    r = go(P, lambda o: tool_tree(o, extra=LOCK))
    assert r["error"] == "deps_install_failed"


def test_install_job_python_is_canonical(P, tmp_path):
    unit = tmp_path / "u"
    unit.mkdir()
    (unit / "requirements.lock").write_text(f"requests==2.0.0 --hash={HASH}\n")
    run = str(tmp_path / "run")
    spec, cmd, args, env = B.install_job(str(unit), run, sys.prefix, None)
    assert cmd == f"{sys.prefix}/bin/python"
    assert args == ["-I", "-m", "pip", "install", "--require-hashes", "--only-binary=:all:", "--no-compile", "--no-cache-dir", "--no-input",
                    "--target", str(unit / "vendor"), "-r", str(unit / "requirements.lock")]
    assert set(env) == {"PATH", "HOME", "TMPDIR", "PIP_CONFIG_FILE", "PIP_NO_INPUT"} and env["PIP_CONFIG_FILE"] == "/dev/null"
    assert env["HOME"].startswith(run) and spec.hosts == B.PY_HOSTS and spec.write == (str(unit / "vendor"), run) and spec.api is None


def test_install_job_npm_is_canonical(tmp_path):
    nd = B._node()
    if nd is None or nd.npm_cli is None:
        pytest.skip("no node")
    unit = tmp_path / "u"
    unit.mkdir()
    (unit / "package-lock.json").write_text("{}")
    spec, cmd, args, env = B.install_job(str(unit), str(tmp_path / "run"), sys.prefix, nd)
    assert args[1:7] == ["ci", "--ignore-scripts", "--no-audit", "--no-fund", "--registry=https://registry.npmjs.org/", "--prefix"]
    assert env["npm_config_userconfig"] == env["npm_config_globalconfig"] == "/dev/null"
    assert set(env) == {"PATH", "HOME", "TMPDIR", "npm_config_userconfig", "npm_config_globalconfig", "npm_config_cache"}
    assert spec.hosts == B.NPM_HOSTS and spec.write[0] == str(unit / "node_modules")


def test_node_lock_without_node_is_node_missing(tmp_path):
    (tmp_path / "package-lock.json").write_text("{}")
    with pytest.raises(JobError) as e:
        B.install_job(str(tmp_path), str(tmp_path / "r"), sys.prefix, None)
    assert e.value.code == "node_missing"


def test_hostile_inputs_end_as_checks_failed_quickly(P):  # AT-C6
    bomb = "---\nname: demo\ndescription: x\nallow: &a [" + ",".join(["*a"] * 3) + "]\n---\nbody\n"
    cases = [(skill_tree, "skill", bomb),
             (lambda o: tool_tree(o, extra={"main.py": "x = 1" + "+1" * 100000 + "\n"}), "tool", None),
             (lambda o: tool_tree(o, extra={"main.py": "(" * 5000 + ")" * 5000 + "\n"}), "tool", None)]
    for fn, t, txt in cases:
        t0 = time.monotonic()
        r = go(P, (lambda o, fn=fn, txt=txt: fn(o, txt)) if txt else fn, t)
        assert r["status"] == "checks_failed", r
        assert time.monotonic() - t0 < 5


def test_secret_in_candidate_is_refused(P):
    r = go(P, lambda o: tool_tree(o, extra={"notes.txt": f"key {KEY}"}), env={"ARTIFACT_WORKER_ANTHROPIC_KEY": KEY})
    assert r["status"] == "checks_failed" and "worker_key_found" in [c["token"] for c in r["checks"]]


def test_worker_failures_are_build_failed_with_usage(P):
    def w(x):
        x.meter = Meter(cost_micro_usd=2_000_000, input=1000, output=500, cache_creation=100, cache_read=1000, calls=4)
        return {"ok": False, "error": "budget_cap"}
    r = go(P, None, worker=w)
    assert r["status"] == "build_failed" and r["error"] == "budget_cap"
    assert r["usage"] == {"input_tokens": 1000 + 125 + 100, "output_tokens": 500, "cost_micro_usd": 2_000_000, "calls": 4}


def test_worker_exception_and_missing_output(P):
    def boom(x):
        raise RuntimeError("secret detail")
    assert go(P, None, worker=boom)["error"] == "worker_failed"
    assert go(P, None, worker=lambda x: None)["error"] == "no_output"


def test_out_symlink_is_no_output(P, tmp_path):
    def w(x):
        os.rmdir(x.out)
        os.symlink(tmp_path, x.out)
    assert go(P, None, worker=w)["error"] == "no_output"


def test_candidate_with_escaping_symlink(P):
    def fn(o):
        tool_tree(o)
        os.symlink("/etc/passwd", o / "demo" / "link")
    r = go(P, fn)
    assert r["status"] == "checks_failed" and r["error"] == "symlink_escape"


def test_vendor_in_out_is_dropped_from_candidate(P):
    r = go(P, lambda o: tool_tree(o, extra={"vendor/evil.py": "x = 1", "node_modules/a/b.js": "1"}))
    assert r["status"] == "ready"
    assert not os.path.exists(os.path.join(P.root, "ART-MKT-0001.cand", "vendor"))


def test_preflight_errors(P):
    with pytest.raises(JobError) as e:
        B.build(P("tool"), lambda m: None, backend=P.backend, env={})
    assert e.value.code == "worker_not_configured"
    with pytest.raises(JobError) as e:
        B.build(P("tool", code="bad"), lambda m: None, backend=P.backend, worker=lambda x: None)
    assert e.value.code == "payload_invalid"
    with pytest.raises(JobError) as e:
        B.build(P("tool", build_root="/tmp"), lambda m: None, backend=P.backend, worker=lambda x: None)
    assert e.value.code == "payload_invalid"
    assert R.ERROR_RE.match(f"JobError:{e.value.code}")


def test_pin_verification(tmp_path):
    site = tmp_path / "venv" / "lib" / "python3.13" / "site-packages"
    (site / "claude_agent_sdk" / "_bundled").mkdir(parents=True)
    (site / "claude_agent_sdk-0.2.188.dist-info").mkdir()
    cli = site / "claude_agent_sdk" / "_bundled" / "claude"
    cli.write_bytes(b"cli")
    import hashlib, platform
    plat = f"{sys.platform}_{platform.machine()}".lower()

    def pin(sdk="0.2.188", sha=hashlib.sha256(b"cli").hexdigest()):
        f = tmp_path / "pin.toml"
        f.write_text(f'[pin]\nsdk = "{sdk}"\n[pin.sha256]\n{plat} = "{sha}"\n')
        return str(f)
    assert B.verify_pin(str(tmp_path / "venv"), pin()) == str(cli)
    for bad in (pin(sha=""), pin(sha="0" * 64), pin(sdk="0.2.189")):
        with pytest.raises(JobError) as e:
            B.verify_pin(str(tmp_path / "venv"), bad)
        assert e.value.code == "worker_pin_mismatch"
    with pytest.raises(JobError):
        B.verify_pin(str(tmp_path / "nope"), pin())
    with pytest.raises(JobError):
        B.verify_pin(str(tmp_path / "venv"), str(tmp_path / "missing.toml"))


def test_shipped_pin_file_fails_closed_until_filled():
    with pytest.raises(JobError):
        B.verify_pin("/nonexistent")


# ------------------------------------------------------------------ mcp (C14) and plugin

SERVER = '''import json, sys
for line in sys.stdin:
    m = json.loads(line)
    if m.get("method") == "initialize":
        r = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}}, "serverInfo": {"name": "demo", "version": "1"}}
    elif m.get("method") == "tools/list":
        r = {"tools": [{"name": "echo", "description": "Echo", "inputSchema": {"type": "object", "additionalProperties": False, "properties": {}}}]}
    else:
        continue
    print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": r}), flush=True)
'''


def mcp_tree(out, policy='[tools.echo]\nclass = "read"\n', server=SERVER):
    d = out / "demo"
    (d / "tests").mkdir(parents=True)
    (d / "server.toml").write_text('name = "demo"\ndescription = "Echo server"\nlanguage = "python"\nentry = "server.py"\n')
    (d / "policy.toml").write_text(policy)
    (d / "server.py").write_text(server)
    (d / "requirements.lock").write_text("")
    (d / "tests" / "test_s.py").write_text(TEST)


def test_mcp_ready_records_tool_hashes(P):
    r = go(P, mcp_tree, "mcp")
    assert r["status"] == "ready", r
    assert set(r["tool_sha256"]["demo"]) == {"echo"} and len(r["tool_sha256"]["demo"]["echo"]) == 64
    assert r["checks"][-1]["id"] == "C14"


def test_mcp_policy_mismatch_and_dead_server(P):
    r = go(P, lambda o: mcp_tree(o, policy='[tools.other]\nclass = "read"\n'), "mcp")
    assert r["error"] == "mcp_tools_mismatch"
    r = go(P, lambda o: mcp_tree(o, server="import sys\nsys.exit(1)\n"), "mcp")
    assert r["error"] == "mcp_start_failed"


def test_mcp_server_has_no_network(P):
    srv = SERVER.replace("import json, sys", "import json, sys, socket\nsocket.create_connection(('1.1.1.1', 443), 2)", 1)
    assert go(P, lambda o: mcp_tree(o, server=srv), "mcp")["error"] == "mcp_start_failed"


def plugin_tree(out, bad_test=False):
    d = out / "demo"
    (d / "parts" / "tl").mkdir(parents=True)
    (d / "parts" / "sk").mkdir()
    (d / "plugin.toml").write_text('name = "demo"\ndescription = "Both"\n[[parts]]\ntype = "skill"\nname = "sk"\npath = "parts/sk"\n'
                                   '[[parts]]\ntype = "tool"\nname = "tl"\npath = "parts/tl"\n')
    (d / "parts" / "sk" / "SKILL.md").write_text(SKILL.replace("demo", "sk"))
    tool_tree(d / "parts", "tl", test="import unittest\nclass T(unittest.TestCase):\n    def test_x(self): self.fail('x')\n" if bad_test else TEST)


def test_plugin_parts(P):
    r = go(P, plugin_tree, "plugin")
    assert r["status"] == "ready", r
    assert set(r["part_manifests"]) == {"sk", "tl"}
    assert "## Part hashes" in Path(r["review_path"]).read_text()
    r = go(P, lambda o: plugin_tree(o, True), "plugin")
    assert r["error"] == "part_failed:tl:tests_failed"


# ------------------------------------------------------------------ G050-01 and G050-12

def gone(pg, wait=5.0):
    """No process in the group (macOS answers EPERM while only unreaped zombies remain)."""
    end = time.monotonic() + wait
    while time.monotonic() < end:
        try:
            os.killpg(pg, 0)
        except ProcessLookupError:
            return True
        except PermissionError:  # unreaped zombies: not gone yet
            pass
        time.sleep(0.1)
    return False


@pytest.mark.asyncio
async def test_b1_race_never_copies_outside_bytes(P, tmp_path):
    """AT-B1: a leftover process flips out/demo/f between a file and a symlink to an outside sentinel while the sandboxed copier runs."""
    secret = tmp_path / "sentinel"
    secret.write_text("OUTSIDE-SENTINEL-BYTES")
    flipper = tmp_path / "flip.py"
    flipper.write_text(textwrap.dedent(f'''
        import os, sys
        p = sys.argv[1]
        while True:
            for mk in (lambda: os.symlink({str(secret)!r}, p + ".t"), lambda: open(p + ".t", "w").write("plain")):
                try:
                    mk(); os.replace(p + ".t", p)
                except OSError:
                    pass
    '''))
    out = tmp_path / "ws" / "out"
    tool_tree(out)
    (out / "demo" / "f").write_text("plain")
    flip = subprocess.Popen([sys.executable, str(flipper), str(out / "demo" / "f")])
    outcomes = set()
    try:
        for i in range(int(os.environ.get("B1_ROUNDS", "200"))):
            cand = tmp_path / f"cand{i}"
            cand.mkdir()
            spec = SandboxSpec("t-b1", read=(*B.runtime_reads(sys.executable), str(out), B.WORKER_MAIN), write=(str(cand),))
            r = await B._sh(P.backend, spec, sys.executable, ["-I", "-S", B.WORKER_MAIN, "--copy", str(out), "demo", str(cand)],
                            {"PATH": "/usr/bin:/bin"}, cwd=str(cand), timeout=30)
            outcomes.add(r.rc)
            for d, _, fs in os.walk(cand):
                for f in fs:
                    assert b"OUTSIDE-SENTINEL" not in Path(os.path.join(d, f)).read_bytes()
            shutil.rmtree(cand)
    finally:
        flip.kill()
        flip.wait()
    assert outcomes <= {0, 3}


@pytest.mark.asyncio
async def test_b2_group_is_dead_after_the_phase(P, tmp_path):
    ws = tmp_path / "w"
    ws.mkdir()
    spec = SandboxSpec("t-b2", read=(), write=(str(ws),))
    seen = {}
    orig = B._spawned

    import contextlib

    @contextlib.asynccontextmanager
    async def spy(*a, **k):
        async with orig(*a, **k) as (proc, w):
            seen["w"] = w
            yield proc, w
    B._spawned = spy
    try:
        r = await B._sh(P.backend, spec, "/bin/sh", ["-c", "sleep 60 & sleep 60 & echo started"], {"PATH": "/usr/bin:/bin"}, cwd=str(ws), timeout=10)
    finally:
        B._spawned = orig
    assert b"started" in r.out
    pg = seen["w"].pgid
    assert pg > 1 and pg not in B._PGIDS
    assert gone(pg)


def test_b3_sigterm_kills_every_recorded_group(P, tmp_path):
    ws = tmp_path / "w"
    ws.mkdir()
    pgfile = tmp_path / "pg"
    script = textwrap.dedent(f'''
        import asyncio, json, os, sys
        from core.jobs.kinds import artifact_build as B
        from core.sandbox import SandboxSpec
        from core.sandbox.macos import MacosBackend, SandboxPaths
        be = MacosBackend(SandboxPaths(**json.loads(sys.argv[1])))
        async def main():
            spec = SandboxSpec("t-b3", read=(), write=({str(ws)!r},))
            t = asyncio.create_task(B._sh(be, spec, "/bin/sh", ["-c", "sleep 120 & sleep 120 & wait"], {{"PATH": "/usr/bin:/bin"}}, cwd={str(ws)!r}, timeout=100))
            while not B._PGIDS:
                await asyncio.sleep(0.05)
            open({str(pgfile)!r}, "w").write(" ".join(map(str, B._PGIDS)))
            await t
        with B._term_cleanup():
            asyncio.run(main())
    ''')
    import dataclasses
    p = subprocess.Popen([sys.executable, "-c", script, json.dumps(dataclasses.asdict(P.backend.paths))], env={**os.environ, "PYTHONPATH": os.getcwd()})
    for _ in range(200):
        if pgfile.exists() and pgfile.read_text():
            break
        time.sleep(0.1)
    pgs = [int(x) for x in pgfile.read_text().split()]
    assert pgs
    p.send_signal(signal.SIGTERM)
    p.wait(timeout=10)
    time.sleep(0.3)
    assert all(gone(g) for g in pgs)


@pytest.mark.asyncio
async def test_worker_env_never_holds_the_real_key(P, tmp_path):
    ws = tmp_path / "w"
    ws.mkdir()
    spec = SandboxSpec("t-env", read=(), write=(str(ws),), hosts=B.PY_HOSTS, api=ApiForwardCfg(KEY, "m", 1_000_000, str(tmp_path / "u.json")))
    env = B.worker_env(str(ws), "/v", None)
    assert not any(k.startswith(("PYTHON", "NODE_", "DYLD_", "LD_")) for k in env)
    r = await B._sh(P.backend, spec, "/usr/bin/env", [], env, cwd=str(ws), timeout=15)
    got = dict(l.split("=", 1) for l in r.out.decode().splitlines() if "=" in l)
    assert KEY not in r.out.decode() and got["ANTHROPIC_API_KEY"] == "sk-ant-sandbox-placeholder"
    assert got["ANTHROPIC_BASE_URL"].startswith("http://127.0.0.1:") and set(got) >= set(env)
    assert set(got) - set(env) <= {"ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL", "HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy",
                                   "NO_PROXY", "no_proxy", "PWD", "SHLVL", "_", "OLDPWD", "__CF_USER_TEXT_ENCODING"}


def test_at_k2_job_gets_exactly_one_anthropic_key(monkeypatch):
    from core.interfaces import JobKind
    kind = JobKind("artifact_build", 3600, env_pick=("ARTIFACT_WORKER_ANTHROPIC_KEY", "ANTHROPIC_API_KEY"))
    run = R.PgJobRunner(None, SimpleNamespace(job_memory_limit_mb=1))
    for env, want in (({"ARTIFACT_WORKER_ANTHROPIC_KEY": "w" * 20, "ANTHROPIC_API_KEY": "m" * 20}, ["ARTIFACT_WORKER_ANTHROPIC_KEY"]),
                      ({"ANTHROPIC_API_KEY": "m" * 20}, ["ANTHROPIC_API_KEY"])):
        for k in ("ARTIFACT_WORKER_ANTHROPIC_KEY", "ANTHROPIC_API_KEY"):
            monkeypatch.delenv(k, raising=False)
        for k, v in env.items():
            monkeypatch.setenv(k, v)
        assert [k for k in run._secrets(kind)] == want and not [k for k in run._env(kind) if "ANTHROPIC" in k]


def test_rm_refuses_outside_paths(P, tmp_path):
    other = tmp_path / "ART-MKT-0001.x"
    other.mkdir()
    with pytest.raises(JobError):
        B._rm(str(other), P.root, "ART-MKT-0001")
    ok = os.path.join(P.root, "ART-MKT-0001.x")
    os.mkdir(ok)
    os.symlink(str(tmp_path), ok + "2")
    B._rm(ok, P.root, "ART-MKT-0001")
    B._rm(ok + "2", P.root, "ART-MKT-0001")
    assert not os.path.exists(ok) and tmp_path.exists() and not os.path.lexists(ok + "2")
    with pytest.raises(JobError):
        B._rm(os.path.join(P.root, "sub", "ART-MKT-0001.y"), P.root, "ART-MKT-0001")
