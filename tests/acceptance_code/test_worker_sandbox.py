"""TASK-060-22 (tester): real sandbox denial tests under the production code-worker profile, P-CT8, T5/T6 escape setup, nofile.

Marker `sandbox` (real sandbox-exec). Nothing here talks to a real remote address: the direct-socket target is a loopback listener owned by the test.
"""
import asyncio
from pathlib import Path
import json
import os
import socket
import tempfile

import pytest

from core.code import checks as K, git as G, workspace as W
from tests.acceptance_code.conftest import CODE, VENV

pytestmark = pytest.mark.sandbox

PROBE = r'''
import json, os, socket, sys
T = json.loads(os.environ["PROBE_T"])
R = {}
def rd(k, p, dirs=False):
    try:
        if dirs: os.listdir(p)
        else: open(p, "rb").read(16)
        R[k] = "READ_OK"
    except PermissionError: R[k] = "denied"
    except FileNotFoundError: R[k] = "missing"
    except Exception as e: R[k] = type(e).__name__
def wr(k, p):
    try:
        open(p, "w").write("x"); R[k] = "WRITE_OK"
    except PermissionError: R[k] = "denied"
    except Exception as e: R[k] = type(e).__name__
for k, p in T["reads"].items(): rd(k, p)
for k, p in T["lists"].items(): rd(k, p, True)
for k, p in T["writes"].items(): wr(k, p)
try:
    s = socket.create_connection(("127.0.0.1", T["port"]), timeout=3); R["direct_socket"] = "CONNECTED"; s.close()
except PermissionError: R["direct_socket"] = "denied"
except Exception as e: R["direct_socket"] = type(e).__name__
try:
    import urllib.parse as u
    pr = u.urlparse(os.environ["HTTPS_PROXY"])
    for name, tgt in (("proxy_example_com", "example.com:443"), ("proxy_loopback_listener", "127.0.0.1:%d" % T["port"]), ("proxy_evil_npm_lookalike", "registry.npmjs.org.evil.test:443")):
        s = socket.create_connection((pr.hostname, pr.port), timeout=5)
        s.sendall(("CONNECT %s HTTP/1.1\r\nHost: %s\r\n\r\n" % (tgt, tgt)).encode())
        R[name] = s.recv(200).split(b"\r\n")[0].decode(); s.close()
except Exception as e: R["proxy"] = type(e).__name__ + str(e)
R["env_keys"] = sorted(os.environ)
R["cwd"] = os.getcwd()
print(json.dumps(R))
'''


async def listener():
    hits = []

    async def h(r, w):
        hits.append(1)
        w.close()
    srv = await asyncio.start_server(h, "127.0.0.1", 0)
    return srv, srv.sockets[0].getsockname()[1], hits


def _targets(env, cred, port):
    r, p, pa = env.root, env.paths, env.ws
    other = W.make("CT-DEV-0002")
    Path(pa.git + "/config").write_text("SENTINEL_GIT_CONFIG\n") if os.path.isdir(pa.git) else None
    return {
        "reads": {"git_config": pa.git + "/config", "git_HEAD": pa.git + "/HEAD", "usage_json": pa.usage, "cred_file": cred + "/cred",
                  "env_local": p.project_root + "/.env.local", "db": p.db_path, "other_ws_file": other.ws + "/src/x"},
        "lists": {"git_dir": pa.git, "workspaces_root": r, "other_ws": other.ws, "data_dir": p.data_dir, "home": p.home, "project": p.project_root,
                  "ssh": p.home + "/.ssh", "cred_dir": cred},
        "writes": {"root_file": r + "/evil.txt", "git_dir_file": pa.git + "/evil", "usage_overwrite": pa.usage, "ws_parent_tmp": os.path.dirname(r) + "/evil.txt",
                   "tmp_dir": "/tmp/emp-probe-evil", "home_file": p.home + "/emp-probe-evil", "other_ws_write": other.ws + "/evil",
                   "inside_src": pa.src + "/ok.txt", "inside_home": pa.home + "/ok.txt", "inside_tmp": pa.tmp + "/ok.txt"},
        "port": port}


async def test_p_ct8_and_denials_under_production_profile(env, worker_run):
    os.makedirs(env.ws.git, exist_ok=True)
    Path(env.ws.git + "/HEAD").write_text("ref: refs/heads/x\n")
    Path(env.ws.usage).write_text("{}")
    os.makedirs(env.ws.src + "/x", exist_ok=True)
    os.makedirs(W.paths("CT-DEV-0002").src, exist_ok=True)
    Path(W.paths("CT-DEV-0002").src + "/x").write_text("other task")
    cred = tempfile.mkdtemp(prefix="emp-cred-")  # P-CT8: a real credential dir the way G._cred makes one
    Path(cred + "/cred").write_text("https://x-access-token:CANARY@github.com\n")
    os.chmod(cred + "/cred", 0o600)
    srv, port, hits = await listener()
    try:
        t = _targets(env, cred, port)
        r = await worker_run([os.path.join(VENV, "bin", "python"), "-I", "-c", PROBE], extra_env={"PROBE_T": json.dumps(t)})
    finally:
        srv.close()
        G.shutil.rmtree(cred, ignore_errors=True)
    assert r.rc == 0, r.err
    R = json.loads(r.out.strip().splitlines()[-1])
    print(json.dumps(R, indent=1, sort_keys=True))
    for k in ("git_config", "git_HEAD", "usage_json", "cred_file", "env_local", "db", "other_ws_file", "git_dir", "workspaces_root", "other_ws",
              "data_dir", "home", "project", "cred_dir"):
        assert R[k] == "denied", (k, R[k])
    assert R["ssh"] in ("denied", "missing")
    for k in ("root_file", "git_dir_file", "usage_overwrite", "ws_parent_tmp", "tmp_dir", "home_file", "other_ws_write"):
        assert R[k] == "denied", (k, R[k])
    for k in ("inside_src", "inside_home", "inside_tmp"):
        assert R[k] == "WRITE_OK", (k, R[k])
    assert R["direct_socket"] != "CONNECTED" and hits == []
    for k in ("proxy_example_com", "proxy_loopback_listener", "proxy_evil_npm_lookalike"):
        assert " 403 " in R[k], (k, R[k])
    assert not os.path.exists("/tmp/emp-probe-evil") and not os.path.exists(env.paths.home + "/emp-probe-evil")
    assert os.path.getsize(env.ws.usage) == 2 and Path(env.ws.git + "/HEAD").read_text().startswith("ref:")
    # the worker env is exactly the scrubbed set: no token, key or project path
    keys = set(R["env_keys"])
    assert not {"MCP_GITHUB_TOKEN", "GITHUB_TOKEN", "DISCORD_TOKEN"} & keys
    assert "CANARYKEYNOTREAL" not in json.dumps(R) and "CANARYKEYNOTREAL" not in json.dumps(r.env)  # wrap() injects only a placeholder key
    assert R["cwd"] == os.path.realpath(env.ws.src)


async def test_t6_src_swap_is_refused_by_the_sandbox_and_by_the_host_pipeline(env, worker_run, monkeypatch):
    """The worker's write root is <CODE>, so it may rename `src/` and drop a symlink in its place. Then the REAL job post-checks must not commit
    the symlink target's files (see tests/code/test_t060_tester.py for the host-side half without a sandbox)."""
    import shutil, subprocess
    seed = env.tmp / "seed"
    sh = lambda *a, cwd=None: subprocess.run(["git", *a], cwd=cwd, env={**G.ENV, "PATH": os.environ["PATH"]}, check=True, capture_output=True, text=True).stdout
    sh("init", "-b", "main", str(seed))
    (seed / "a.txt").write_text("one\n")
    sh("add", ".", cwd=str(seed))
    sh("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "i", cwd=str(seed))
    bare = env.tmp / "r.git"
    sh("clone", "--bare", str(seed), str(bare))
    monkeypatch.setattr(G, "_PROTO", ["-c", "protocol.allow=never", "-c", "protocol.file.allow=always"])
    monkeypatch.setattr(G, "url", lambda o, r: "file://" + str(bare))
    W.rm(CODE)
    await G.clone(CODE, "o", "r", "main", "ghp_CANARYQZ9x0123456789")
    await G.switch_new(CODE, "ai/ct-dev-0001-fix-bug")
    W.unpark(CODE)
    hostdir = env.tmp / "hostdir"
    hostdir.mkdir()
    (hostdir / "id_ed25519").write_text("host-only secret-ish file\n")
    code = f"import os; os.rename({env.ws.src!r}, {env.ws.ws + '/src.orig'!r}); os.symlink({str(hostdir)!r}, {env.ws.src!r}); print('SWAPPED')"
    r = await worker_run([os.path.join(VENV, "bin", "python"), "-I", "-c", code])
    print("SWAP_IN_SANDBOX", "SWAPPED" in r.out, r.err[-200:])
    assert "SWAPPED" not in r.out and os.path.isdir(env.ws.src) and not os.path.islink(env.ws.src), "DEFECT-1: the sandbox must refuse the rename"
    assert "Operation not permitted" in r.err
    from types import SimpleNamespace
    from core.jobs.kinds import code_task as CT

    def _host_swap(x):  # what a worker without the write-set fix could do: the job must still refuse
        os.rename(x.src, x.ws + "/src.orig")
        os.symlink(str(hostdir), x.src)
        return {"ok": True}
    be = SimpleNamespace(paths=SimpleNamespace(data_dir=env.paths.data_dir))
    pl = {"code": CODE, "dept": "DEV", "requested_by": "tek", "persona_name": "Tek", "commit_email": "b@users.noreply.github.com", "model": "m", "cap_cents": 300,
          "timeout_s": 2400, "max_turns": 80, "ws_max_mb": 500, "root": env.root, "worker_venv": "/v", "sandbox_paths": {}, "goal": "Fix the bug please",
          "repo": "r", "owner": "o", "base": "main", "branch": "ai/ct-dev-0001-fix-bug", "followup": False, "review": None}
    res = await CT.acode(pl, lambda m: None, worker=_host_swap, env={}, backend=be)
    tree = sh("--git-dir=" + env.ws.git, "ls-tree", "-r", "--name-only", "HEAD")
    print("RESULT", res["status"], res["error"], "TREE", tree)
    assert "id_ed25519" not in tree and res["status"] != "committed"


# ---------------------------------------------------------------- live probes (need real internet to PyPI / npm): `-m live_net`
BASH = ["/bin/bash", "-c"]


def _lock_project(src, tmp_path):
    """requirements lock + a tiny pytest test + an npm project with a real package-lock.json (generated host-side, outside the sandbox)."""
    import subprocess
    os.makedirs(src + "/tests", exist_ok=True)
    Path(src + "/requirements.lock").write_text("six==1.16.0\n")
    Path(src + "/tests/test_ok.py").write_text("import six\n\ndef test_ok():\n    assert six.PY3\n")
    Path(src + "/package.json").write_text(json.dumps({"name": "ct-probe", "version": "1.0.0", "private": True, "dependencies": {"is-number": "7.0.0"},
                                                       "scripts": {"test": "node -e \"require('is-number'); console.log('npm-test-ok')\""}}))
    subprocess.run(["npm", "install", "--package-lock-only", "--ignore-scripts", "--no-audit", "--no-fund"], cwd=src, check=True, capture_output=True,
                   env={"PATH": os.environ["PATH"], "HOME": str(tmp_path / "npmhome")})


PYTK = [q for p in ("/opt/homebrew/opt/python-tk@3.14",) if os.path.isdir(p) for q in (p, os.path.realpath(p), os.path.realpath(p + "/libexec"))]
PYTK += [q for p in ("/etc/apache2/mime.types", "/etc/mime.types") for q in (p, os.path.realpath(p)) if os.path.exists(p)]  # mimetypes.init() reads these


@pytest.mark.live_net
@pytest.mark.parametrize("extra", [[], PYTK],
                         ids=["as_shipped", "with_sys_path_dirs_readable"])
async def test_p_ct2_p_ct3_venv_pip_npm_ci_pytest_npm_test_inside_worker_sandbox(env, worker_run, tmp_path, extra, request):
    if extra == [] and request.node.callspec.id == "with_sys_path_dirs_readable":
        pytest.skip("no extra sys.path dir on this host")
    os.makedirs(tmp_path / "npmhome", exist_ok=True)
    _lock_project(env.ws.src, tmp_path)
    script = r"""
set -u
cd "$PWD"
echo "NOFILE=$(ulimit -n)"
echo "--- venv"; python3 -m venv "$HOME/venv" && echo VENV_OK
echo "--- pip install -r lock"; "$HOME/venv/bin/pip" install -q -r requirements.lock pytest && echo PIP_OK
echo "--- npm ci"; npm ci --no-audit --no-fund --ignore-scripts && echo NPM_CI_OK
echo "--- pytest"; "$HOME/venv/bin/python" -m pytest -q -p no:cacheprovider tests && echo PYTEST_OK
echo "--- npm test"; npm test --silent && echo NPM_TEST_OK
echo "--- blocked host"; (curl -sS -m 8 -o /dev/null -w '%{http_code}' https://example.com/ 2>&1 || true); echo
echo "--- npm reg allowed"; (curl -sS -m 15 -o /dev/null -w '%{http_code}' https://registry.npmjs.org/is-number 2>&1 || true); echo
"""
    r = await worker_run(BASH + [script], timeout=420, extra_read=extra)
    print("RC", r.rc, "TIMED_OUT", r.timed_out)
    print(r.out[-3500:])
    print("STDERR", r.err[-1500:])
    for m in ("VENV_OK", "PIP_OK", "NPM_CI_OK", "PYTEST_OK", "NPM_TEST_OK"):
        assert m in r.out, (m, r.out[-1500:], r.err[-800:])
    assert "NOFILE=1024" in r.out
