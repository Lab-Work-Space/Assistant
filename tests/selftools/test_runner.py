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
    assert "as_mb=512" in tail and fwd.parse(tail[tail.index("nproc=128"):])[2] == ["/x"]  # fwd accepts it, sets RLIMIT_AS


async def test_wrap_uses_home_and_tmpdir_from_env(tmp_path, monkeypatch, paths):
    monkeypatch.setattr(LinuxBackend, "available", lambda self: True)
    w = await LinuxBackend(paths).wrap(_spec(tmpfs_mb=64), "/usr/bin/true", [], {"HOME": HOME, "TMPDIR": TMP})
    try:
        assert "--tmpfs" in w.args and HOME in w.args and TMP in w.args and "as_mb=512" in w.args and "--bind" not in w.args
    finally:
        await w.close()
    w = await LinuxBackend(paths).wrap(_spec(), "/usr/bin/true", [], {"HOME": HOME, "TMPDIR": TMP})
    try:
        assert HOME not in w.args and "as_mb=512" not in w.args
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


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="RLIMIT_AS enforcement is Linux only")
def test_fwd_applies_rlimit_as():
    import subprocess
    r = subprocess.run([sys.executable, "-I", "-S", fwd.__file__, "nproc=0", "as_mb=512", "--", sys.executable, "-c",
                        "import resource;print(resource.getrlimit(resource.RLIMIT_AS))"], capture_output=True, text=True, timeout=20)
    assert r.stdout.strip() == f"({512 << 20}, {512 << 20})"
