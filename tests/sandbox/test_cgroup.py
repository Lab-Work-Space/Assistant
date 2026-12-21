"""G2T088-02: per-call cgroup v2 leaf for self tools. Fake cgroupfs in tmp_path; one real-cgroup test (skips unless /sys/fs/cgroup is writable
for this user with the memory and pids controllers delegated, e.g. a root or systemd-delegated runner in a --privileged container)."""
import asyncio
import os
import shutil
import subprocess
import sys

import pytest

from core.sandbox import SandboxUnavailable, cgroup as cg

LAUNCH = os.path.join(os.path.dirname(cg.__file__), "launch.py")


@pytest.fixture
def fake(tmp_path, monkeypatch):
    svc = tmp_path / "fs" / "system.slice" / "employee.service"
    svc.mkdir(parents=True)
    (svc / "cgroup.procs").write_text("111\n222\n")
    (svc / "cgroup.subtree_control").write_text("")
    (tmp_path / "cg").write_text("0::/system.slice/employee.service\n")
    monkeypatch.setattr(cg, "ROOT", str(tmp_path / "fs"))
    monkeypatch.setattr(cg, "PROC_CGROUP", str(tmp_path / "cg"))
    real = os.rmdir

    def rmdir(p):  # real cgroupfs rmdir works on the virtual control files; a tmp dir must lose them first
        for f in os.listdir(p):
            if os.path.isfile(os.path.join(p, f)):
                os.unlink(os.path.join(p, f))
        real(p)
    monkeypatch.setattr(cg, "_rmdir", rmdir)
    monkeypatch.setattr(cg, "_base", "")
    yield svc
    monkeypatch.setattr(cg, "_base", "")


def test_setup_moves_into_main_then_enables_controllers(fake):
    assert cg.setup() is True
    assert (fake / "main").is_dir() and (fake / "main" / "cgroup.procs").read_text() == str(os.getpid())  # last pid written; earlier ones moved first
    assert (fake / "cgroup.subtree_control").read_text() == "+memory +pids"


def test_setup_private_cgroupns_root(fake, tmp_path, monkeypatch):
    (tmp_path / "cg").write_text("0::/\n")  # ProtectControlGroups=private: the unit cgroup is the namespace root
    monkeypatch.setattr(cg, "ROOT", str(fake))
    assert cg.setup() is True and (fake / "main").is_dir()


def test_setup_already_in_main(fake, tmp_path):
    (tmp_path / "cg").write_text("0::/system.slice/employee.service/main\n")
    assert cg.setup() is True and cg._base == str(fake)


def test_setup_fails_closed_when_unwritable(fake, tmp_path, caplog):
    shutil.rmtree(fake)
    assert cg.setup() is False and cg._base == ""
    assert sum(r.levelname == "ERROR" for r in caplog.records) == 1
    with pytest.raises(SandboxUnavailable, match="cgroup_unavailable"):
        cg.new_leaf()


def test_setup_refuses_when_controllers_not_enabled(fake, monkeypatch):
    real = cg._enable
    monkeypatch.setattr(cg, "_enable", lambda svc: None)  # the write is accepted by the kernel but the controllers stay off
    assert cg.setup() is False
    monkeypatch.setattr(cg, "_enable", real)


def test_leaf_limits_and_remove(fake):
    cg.setup()
    p = cg.new_leaf()
    assert p.startswith(str(fake) + "/self-")
    d = {f: cg._get(f"{p}/{f}") for f in ("memory.max", "memory.swap.max", "memory.oom.group", "pids.max")}
    assert d == {"memory.max": str(cg.SELF_CALL_MB * 2**20), "memory.swap.max": "0", "memory.oom.group": "1", "pids.max": str(cg.PIDS_MAX)}
    assert cg.new_leaf() != p
    asyncio.run(cg.remove(p))
    assert not os.path.exists(p)
    asyncio.run(cg.remove(p))  # idempotent


def test_setup_removes_stale_leaves(fake):
    (fake / "self-1-1").mkdir()
    cg.setup()
    assert not (fake / "self-1-1").exists()


def test_launch_joins_cgroup_first_and_fails_closed(tmp_path):
    d = tmp_path / "leaf"
    d.mkdir()
    r = subprocess.run([sys.executable, "-I", "-S", LAUNCH, "0", "1", "64", f"cg={d}", "--", sys.executable, "-c", "pass"], capture_output=True)
    assert r.returncode == 0 and (d / "cgroup.procs").read_text().isdigit()
    r = subprocess.run([sys.executable, "-I", "-S", LAUNCH, "0", "1", "64", f"cg={tmp_path}/missing", "--", sys.executable, "-c", "pass"], capture_output=True)
    assert r.returncode != 0  # never runs the command unbounded


def _real_ok():
    if not sys.platform.startswith("linux"):
        return False
    try:
        return cg.setup()
    except Exception:
        return False


@pytest.mark.linux_sandbox
@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="cgroup v2 is Linux only")
async def test_real_cgroup_leaf_bounds_a_child(tmp_path):
    """Needs: Linux, cgroup v2, /sys/fs/cgroup writable by this user (root in a --privileged container, or a Delegate= unit). Moves this process."""
    if not _real_ok():
        pytest.skip("no writable delegated cgroup v2")
    p = cg.new_leaf()
    try:
        assert cg._get(f"{p}/memory.max").strip() == str(cg.SELF_CALL_MB * 2**20)
        code = "import sys;b=bytearray(%d);b[::4096]=b'x'*len(b[::4096])" % (cg.SELF_CALL_MB * 2**20 * 2)
        r = subprocess.run([sys.executable, "-I", "-S", LAUNCH, "0", "1", "64", f"cg={p}", "--", sys.executable, "-c", code], capture_output=True)
        assert r.returncode in (-9, 137)  # the cgroup OOM killer, not a MemoryError: RLIMIT_AS is not set here
    finally:
        await cg.remove(p)
    assert not os.path.exists(p)
