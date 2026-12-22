"""Self-tool runner, spec part (TASK-088 T88-20): SandboxSpec.tmpfs_mb and the RLIMIT_AS wiring. T88-22 appends the runner tests."""
import os
import sys

import pytest

from core.sandbox import SandboxSpec, fwd
from core.sandbox.linux import ALLOWED_OPTS, LinuxBackend, build_argv
from core.sandbox.macos import SandboxPaths

HOME, TMP = "/run/emp/home", "/run/emp/tmp"


@pytest.fixture
def paths(tmp_path):
    rp = os.path.realpath
    d = {k: rp(tmp_path / k) for k in ("proj", "data", "knowledge", "logs")}
    for v in d.values():
        os.mkdir(v, 0o700)
    return SandboxPaths(home=rp(os.path.expanduser("~")), project_root=d["proj"], data_dir=d["data"], db_path=d["data"] + "/emp.db",
                        knowledge_dir=d["knowledge"], log_dir=d["logs"])


@pytest.fixture(autouse=True)
def no_leaf(monkeypatch):
    """Dev/test hosts have no delegated cgroup; tests that need one patch it themselves (tests/sandbox/test_cgroup.py)."""
    from core.sandbox import cgroup
    monkeypatch.setattr(cgroup, "new_leaf", lambda: "")


def _spec(**kw):
    return SandboxSpec(label="self.t", read=(), write=(), **kw)


def _pairs(argv):
    i = argv.index("--", 1)
    return argv[1:i], argv[i + 1:]


def test_spec_default_is_no_change():
    assert _spec().tmpfs_mb == 0


def test_build_argv_default_unchanged():
    a = build_argv([], [], [], "", [], 1, "/x", [])
    assert a == build_argv([], [], [], "", [], 1, "/x", [], tmpfs=(), tmpfs_mb=0) and not any(x.startswith("as_mb") for x in a)


def test_tmpfs_and_rlimit_in_spec():
    a = build_argv([], [], [], "", [], 1, "/x", [], tmpfs=(HOME, TMP), tmpfs_mb=64)
    bw, tail = _pairs(a)
    mib = str(64 * 1024 * 1024)
    for p in (HOME, TMP):
        i = bw.index(p)
        assert bw[i - 2:i] == ["--size", mib] or bw[i - 3:i - 1] == ["--size", mib]
        assert bw[i - 1] == "--tmpfs"
    assert "--bind" not in bw and all(o in ALLOWED_OPTS for o in bw if o.startswith("--"))
    assert "as_mb=128" in tail and "nproc=6" in tail and fwd.parse(tail[tail.index("nproc=6"):])[2] == ["/x"]  # fwd accepts it, sets RLIMIT_AS


async def test_wrap_uses_home_and_tmpdir_from_env(tmp_path, monkeypatch, paths):
    monkeypatch.setattr(LinuxBackend, "available", lambda self: True)
    w = await LinuxBackend(paths).wrap(_spec(tmpfs_mb=64), "/usr/bin/true", [], {"HOME": HOME, "TMPDIR": TMP})
    try:
        assert "--tmpfs" in w.args and HOME in w.args and TMP in w.args and "as_mb=128" in w.args and "nproc=6" in w.args and "--bind" not in w.args
    finally:
        await w.close()
    w = await LinuxBackend(paths).wrap(_spec(), "/usr/bin/true", [], {"HOME": HOME, "TMPDIR": TMP})
    try:
        assert HOME not in w.args and "as_mb=128" not in w.args
    finally:
        await w.close()


@pytest.mark.parametrize("env,mb", [({}, 64), ({"HOME": "rel", "TMPDIR": TMP}, 64), ({"HOME": HOME, "TMPDIR": "/a/../b"}, 64),
                                    ({"HOME": HOME, "TMPDIR": TMP}, -1), ({"HOME": HOME, "TMPDIR": TMP}, 100000)])
async def test_wrap_rejects_bad_tmpfs(paths, monkeypatch, env, mb):
    monkeypatch.setattr(LinuxBackend, "available", lambda self: True)
    with pytest.raises(ValueError, match="sandbox_spec_invalid"):
        await LinuxBackend(paths).wrap(_spec(tmpfs_mb=mb), "/usr/bin/true", [], env)


def test_fwd_parse_as_mb():
    assert fwd.parse(["nproc=1", "as_mb=512", "--", "x"]) == (1, [], ["x"])
    assert fwd.as_mb(["nproc=1", "as_mb=512", "--", "x"]) == 512 and fwd.as_mb(["nproc=1", "--", "x"]) == 0
    for bad in ("as_mb=0", "as_mb=x", "as_mb=99999"):
        with pytest.raises(ValueError):
            fwd.parse(["nproc=1", bad, "--", "x"])


@pytest.mark.linux_sandbox
@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="RLIMIT_AS enforcement is Linux only")
def test_fwd_applies_rlimit_as():
    import subprocess
    r = subprocess.run([sys.executable, "-I", "-S", fwd.__file__, "nproc=0", "as_mb=512", "--", sys.executable, "-c",
                        "import resource;print(resource.getrlimit(resource.RLIMIT_AS))"], capture_output=True, text=True, timeout=20)
    assert r.stdout.strip() == f"({512 << 20}, {512 << 20})"


# ---- T88-22: the runner (spec 3.6 steps 1-8)
import asyncio
import json
from pathlib import Path

from core.artifacts.toolhost import PYRUN
from core.mcp.host import HostError
from core.selftools import discovery, runner as R

FIX = Path(__file__).resolve().parents[1] / "fixtures" / "selftools" / "echo"
MAN = {"timeout_s": 7, "input_schema": {}}


class Be:
    def __init__(self, line=b'{"ok":true,"content":"hi"}\n', exc=None, delay=0):
        self.calls, self.line, self.exc, self.delay, self.live, self.peak = [], line, exc, delay, 0, 0

    async def spawn(self, backend, spec, py, argv, env, cwd, stdin_line, timeout):
        self.calls.append((spec, argv, env, cwd, stdin_line, timeout))
        self.live += 1
        self.peak = max(self.peak, self.live)
        try:
            await asyncio.sleep(self.delay)
            if self.exc:
                raise self.exc
            return self.line
        finally:
            self.live -= 1


class Log:
    def write_log(self, *a, **k):
        pass


def _h(be, backend=object(), plat="linux", monkeypatch=None):
    monkeypatch.setattr(R, "spawn_once", be.spawn)
    monkeypatch.setattr(R.sys, "platform", plat)
    return R.make_handler_factory(lambda: backend, Log())("echo", "/t/self/echo", MAN)


async def test_runner_protocol_env_and_spec(monkeypatch):
    be = Be()
    r = await _h(be, monkeypatch=monkeypatch)(None, {"t": "x"})
    assert (r.ok, r.content) == (True, "hi")
    spec, argv, env, cwd, line, to = be.calls[0]
    assert line == json.dumps({"args": {"t": "x"}}) + "\n" and to == 7
    assert argv == ["-I", "-S", "-B", PYRUN, "/t/self/echo", "tool.py"]
    assert set(env) == {"PATH", "HOME", "TMPDIR", "LANG", "PYTHONDONTWRITEBYTECODE"}
    assert os.path.isabs(env["HOME"]) and os.path.isabs(env["TMPDIR"]) and env["HOME"] != env["TMPDIR"]
    assert spec.hosts == () and spec.write == () and spec.fsize_mb == 16 and spec.nofile == 64
    assert spec.cpu_s == 12 and spec.tmpfs_mb == 64 and spec.label == "self.echo" and spec.api is None
    assert "/t/self/echo" in spec.read and PYRUN in spec.read


async def test_runner_tool_error_token_and_shape(monkeypatch):
    r = await _h(Be(b'{"ok":false,"error":"boom"}\n'), monkeypatch=monkeypatch)(None, {})
    assert (r.ok, r.error) == (False, "boom")
    r = await _h(Be(b"garbage\n"), monkeypatch=monkeypatch)(None, {})
    assert (r.ok, r.error) == (False, "self_tool_error")
    r = await _h(Be(b'{"ok":false,"error":"Bad Token"}\n'), monkeypatch=monkeypatch)(None, {})
    assert (r.ok, r.error) == (False, "self_tool_error")


async def test_runner_hosterror_mapping(monkeypatch):
    r = await _h(Be(exc=HostError("tool_timeout")), monkeypatch=monkeypatch)(None, {})
    assert r.error == "tool_timeout"
    r = await _h(Be(exc=HostError("service_error")), monkeypatch=monkeypatch)(None, {})
    assert r.error == "self_tool_error"


async def test_runner_semaphore_two(monkeypatch):
    be = Be(delay=0.05)
    h = _h(be, monkeypatch=monkeypatch)
    await asyncio.gather(*(h(None, {}) for _ in range(6)))
    assert be.peak == 2


async def test_runner_semaphore_shared_across_tools(monkeypatch):
    be = Be(delay=0.05)
    monkeypatch.setattr(R, "spawn_once", be.spawn)
    monkeypatch.setattr(R.sys, "platform", "linux")
    f = R.make_handler_factory(lambda: object(), Log())
    hs = [f(n, f"/t/{n}", MAN) for n in ("a", "b", "c")]
    await asyncio.gather(*(h(None, {}) for h in hs for _ in range(2)))
    assert be.peak == 2


async def test_runner_darwin_and_no_backend(monkeypatch):
    be = Be()
    assert (await _h(be, plat="darwin", monkeypatch=monkeypatch)(None, {})).error == "sandbox_unavailable"
    assert (await _h(be, backend=None, monkeypatch=monkeypatch)(None, {})).error == "sandbox_unavailable"
    assert not be.calls


def test_fixture_discovers(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    import shutil, tempfile
    with tempfile.TemporaryDirectory() as t:
        shutil.copytree(FIX, Path(t) / "tools" / "self" / "echo")
        specs = discovery.discover(Path(t), Log(), lambda n, d, m: None)
    assert [s.name for s in specs] == ["self_echo"]


@pytest.mark.linux_sandbox
@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="needs the Linux sandbox")
async def test_real_sandbox_echo_no_network(tmp_path, monkeypatch):
    from tests.test_self_tools import _backend, _copy  # test-owned paths: Config is not loaded at collection, and /home is unreadable in bwrap
    be = _backend(tmp_path)
    if be is None:
        pytest.skip("no Linux bwrap sandbox")
    h = R.make_handler_factory(lambda: be, Log())("echo", str(_copy(FIX, tmp_path, monkeypatch)), {"timeout_s": 10, "input_schema": {}})
    assert (await h(None, {"t": "hi"})).content == "hi"
    assert (await h(None, {"t": "boom"})).error == "boom"


def test_self_sandbox_memory_bound_g2t088_02():  # RLIMIT_AS stays as a second bound; the cgroup leaf is the hard one (tests/sandbox/test_cgroup.py)
    from core.sandbox import cgroup, linux
    assert cgroup.SELF_CALL_MB >= 2 * 64 + 64 and linux.SELF_NPROC * linux.AS_MB == 768
    assert "nproc=%d" % linux.NPROC in build_argv([], [], [], "", [], 1, "/x", [])  # other tools unchanged


async def test_wrap_puts_the_child_in_its_leaf_and_removes_it(paths, monkeypatch):
    from core.sandbox import cgroup
    gone = []

    async def rm(p):
        gone.append(p)
    monkeypatch.setattr(LinuxBackend, "available", lambda self: True)
    monkeypatch.setattr(cgroup, "new_leaf", lambda: "/sys/fs/cgroup/x/self-1-1")
    monkeypatch.setattr(cgroup, "remove", rm)
    w = await LinuxBackend(paths).wrap(_spec(tmpfs_mb=64), "/usr/bin/true", [], {"HOME": HOME, "TMPDIR": TMP})
    assert w.args[w.args.index("--") - 1] == "cg=/sys/fs/cgroup/x/self-1-1" and "cg=" not in "".join(w.args[w.args.index("--") + 1:])
    await w.close()
    await w.close()
    assert gone == ["/sys/fs/cgroup/x/self-1-1"]
    w = await LinuxBackend(paths).wrap(_spec(), "/usr/bin/true", [], {})  # other tools: no leaf
    assert not any(a.startswith("cg=") for a in w.args)
    await w.close()


async def test_self_wrap_refused_without_cgroup(paths, monkeypatch):
    from core.sandbox import SandboxUnavailable, cgroup
    monkeypatch.undo()  # drop the autouse stub: the real new_leaf with no setup()
    monkeypatch.setattr(LinuxBackend, "available", lambda self: True)
    monkeypatch.setattr(cgroup, "_base", "")
    with pytest.raises(SandboxUnavailable, match="cgroup_unavailable"):
        await LinuxBackend(paths).wrap(_spec(tmpfs_mb=64), "/usr/bin/true", [], {"HOME": HOME, "TMPDIR": TMP})


async def test_runner_cgroup_refusal_token_and_one_error_log(monkeypatch):
    from core.sandbox import SandboxUnavailable

    class B:
        async def wrap(self, *a):
            raise SandboxUnavailable("cgroup_unavailable")
    logged = []

    class L:
        def write_log(self, *a, **k):
            logged.append(k)
    monkeypatch.setattr(R, "runtime_reads", lambda p: ())
    monkeypatch.setattr(R.sys, "platform", "linux")
    h = R.make_handler_factory(lambda: B(), L())("echo", "/t/self/echo", MAN)
    r = await h(None, {})
    assert r.error == "sandbox_unavailable" and len(logged) == 1 and logged[0]["level"] == "ERROR"
