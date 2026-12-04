"""Fixtures for the sandbox tests: temp project/data/knowledge/log dirs, a real MacosBackend and a spawn helper."""
import asyncio
import json
import os
import subprocess
import sys

import pytest

from core.sandbox.macos import MacosBackend, SandboxPaths

PY = sys.executable
_AVAILABLE = None
BASE_ENV = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}


def pytest_configure(config):
    config.addinivalue_line("markers", "sandbox: spawns real sandbox-exec children (darwin only)")
    config.addinivalue_line("markers", "sandbox_linux: spawns real bwrap children (Linux with bwrap only)")
    config.addinivalue_line("markers", "live_net: needs real internet (opt in with -m live_net)")


def pytest_collection_modifyitems(config, items):
    if "live_net" not in (config.getoption("-m") or ""):
        for it in items:
            if "live_net" in it.keywords:
                it.add_marker(pytest.mark.skip(reason="live_net: run with -m live_net"))
    skip_l = _linux_skip()
    if skip_l:
        for it in items:
            if it.get_closest_marker("sandbox_linux"):
                it.add_marker(skip_l)
    if sys.platform != "darwin":
        skip = pytest.mark.skip(reason="sandbox tests need macOS")
        for it in items:
            if it.get_closest_marker("sandbox"):  # not `in keywords`: the folder name tests/sandbox is a keyword too
                it.add_marker(skip)


def _linux_skip():
    from core.sandbox import linux
    if not sys.platform.startswith("linux") or not os.access(linux.BWRAP, os.X_OK):
        return pytest.mark.skip(reason="sandbox_linux tests need Linux with bwrap")


@pytest.fixture
def paths(tmp_path):
    p = {k: tmp_path / k for k in ("proj", "data", "knowledge", "logs")}
    for d in p.values():
        d.mkdir(mode=0o700)
    (p["proj"] / ".env.local").write_text("SENTINEL_ENV")
    (p["data"] / "emp.db").write_text("SENTINEL_DB")
    (p["data"] / "emp.db-wal").write_text("SENTINEL_WAL")
    rp = os.path.realpath
    return SandboxPaths(home=rp(os.path.expanduser("~")), project_root=rp(p["proj"]), data_dir=rp(p["data"]),
                        db_path=rp(p["data"] / "emp.db"), knowledge_dir=rp(p["knowledge"]), log_dir=rp(p["logs"]))


@pytest.fixture
def backend(paths):
    global _AVAILABLE
    b = MacosBackend(paths)
    if sys.platform == "darwin":
        if _AVAILABLE is None:  # the probe runs otool over every dylib: do it once per session
            _AVAILABLE = b.available()
        assert _AVAILABLE, "sandbox backend must be available on this Mac"
    return b


@pytest.fixture
def run_dir(paths):
    d = os.path.join(paths.data_dir, "artifacts", "run", "t")
    os.makedirs(d, mode=0o700)
    return d


async def spawn(w, stdin: bytes | None = None, timeout: float = 30):
    """Start a wrapped child, record its pid as the group, wait, always close(). Returns (rc, stdout, stderr)."""
    proc = await asyncio.create_subprocess_exec(w.cmd, *w.args, env=w.env, stdin=asyncio.subprocess.PIPE,
                                                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    w.attach(proc.pid)
    try:
        out, err = await asyncio.wait_for(proc.communicate(stdin), timeout)
    finally:
        await w.close()
    return proc.returncode, out.decode(), err.decode()


def py_json(code: str) -> list[str]:
    """argv for `python -I -S -c code`."""
    return ["-I", "-S", "-c", code]


async def run_py(backend, spec, code, env=None, **kw):
    """Run python code in the sandbox; the code must print one JSON line."""
    from core.sandbox import runtime_reads
    import dataclasses
    spec = dataclasses.replace(spec, read=tuple(spec.read) + runtime_reads(PY))
    w = await backend.wrap(spec, PY, py_json(code), {**BASE_ENV, **(env or {})})
    rc, out, err = await spawn(w, **kw)
    try:
        return rc, json.loads(out.strip().splitlines()[-1]), err
    except (ValueError, IndexError):
        return rc, None, out + err


@pytest.fixture
def lbackend(paths):
    """Real LinuxBackend; available() runs the full probe once per session inside whatever hardening the test run has."""
    global _LAVAIL
    from core.sandbox.linux import LinuxBackend
    b = LinuxBackend(paths)
    if _LAVAIL is None:
        _LAVAIL = b.available()
    assert _LAVAIL, "bwrap backend must be available on this host (see log: sandbox.unavailable reason=...)"
    b._avail = True
    return b


_LAVAIL = None
