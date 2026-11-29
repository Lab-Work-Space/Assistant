import asyncio
from pathlib import Path
import os
import stat
import sys
import time
from types import SimpleNamespace as NS

import pytest

from core.code.checks import read_under
from core.sandbox import Wrapped
from core.tools_builtin import run


@pytest.fixture
def troot(tmp_path):
    return run.root(tmp_path)


def test_rundir_layout_and_evict_first_delete(troot):
    with run.rundir(work=True) as rd:
        assert os.path.dirname(rd.root) == troot
        assert set(rd.writes) == {rd.dl, rd.home, rd.tmp, rd.work}
        assert rd.root not in rd.writes  # children-only grants
        assert all(stat.S_IMODE(os.lstat(p).st_mode) == 0o700 for p in (rd.root, *rd.writes))
        assert not any(rd.root.startswith(w) or w == rd.root for w in rd.writes)
        os.symlink("/etc", f"{rd.tmp}/lnk")
        os.chmod(rd.tmp, 0o000)  # a child may do this; the deleter must cope
        held = rd.root
    assert os.listdir(troot) == [] and not os.path.exists(held)
    assert os.path.exists("/etc/hosts")  # the link was removed, not followed


def test_rundir_no_work_by_default(troot):
    with run.rundir() as rd:
        assert rd.work is None and len(rd.writes) == 3


def test_rundir_deleted_on_exception(troot):
    with pytest.raises(RuntimeError):
        with run.rundir():
            raise RuntimeError
    assert os.listdir(troot) == []


def test_evict_renames_before_removal(troot, monkeypatch):
    seen = []
    orig = run.workspace._rm_child
    monkeypatch.setattr(run.workspace, "_rm_child", lambda p, par, pre=None: (seen.append(os.path.basename(p)), orig(p, par, pre)))
    with run.rundir() as rd:
        name = os.path.basename(rd.root)
    assert seen and seen[0].startswith(name + ".del-")


def test_cleanup_removes_leftovers_and_links(troot):
    os.makedirs(f"{troot}/aa/dl")
    os.makedirs(f"{troot}/bb.del-123abc")
    os.symlink("/etc", f"{troot}/cc")
    Path(f"{troot}/f").touch()
    run.cleanup()
    assert os.listdir(troot) == [] and os.path.exists("/etc/hosts")


def test_no_host_path_reachable(troot):
    with run.rundir() as rd:
        for p in (*rd.writes, rd.root):
            assert os.path.realpath(p).startswith(troot + os.sep)


# --- reader (read_under binary + nlink)

def test_reader_ok_and_oversize(tmp_path):
    (tmp_path / "b").write_bytes(b"\x89PNG" + b"x" * 100)
    assert run.read_dl(NS(dl=str(tmp_path)), "b", 1000).startswith(b"\x89PNG")
    assert len(read_under(str(tmp_path), ("b",), 10, binary=True)) == 10  # cap+1 trick: caller compares len > cap
    assert read_under(str(tmp_path), ("b",), 1000) == "�PNG" + "x" * 100  # text mode unchanged


def test_reader_refuses_symlink_hardlink_fifo_dirlink(tmp_path):
    (tmp_path / "real").write_bytes(b"data")
    os.symlink(tmp_path / "real", tmp_path / "sym")
    os.link(tmp_path / "real", tmp_path / "hard")  # real now has nlink 2 as well
    os.mkfifo(tmp_path / "fifo")
    for n in ("sym", "hard", "real", "fifo"):
        assert read_under(str(tmp_path), (n,), 100, binary=True) is None, n
    (tmp_path / "d").mkdir()
    (tmp_path / "d" / "f").write_bytes(b"x")
    os.symlink(tmp_path / "d", tmp_path / "dl")
    assert read_under(str(tmp_path), ("dl", "f"), 10, binary=True) is None
    assert read_under(str(tmp_path), ("d", "f"), 10, binary=True) == b"x"
    assert read_under(str(tmp_path), ("nope",), 10) is None


# --- child wrapper + RSS watchdog with a fake backend (real processes, no sandbox)

class FakeBackend:
    name = "fake"

    def __init__(self):
        self.specs = []

    async def wrap(self, spec, cmd, args, env):
        self.specs.append(spec)
        pre = "import os;os.setpgid(0,0);"
        a = ["-c", pre + args[1]] if cmd == sys.executable else args

        async def close():
            try:
                os.killpg(w.pgid, 9)
            except (ProcessLookupError, PermissionError):
                pass
        w = Wrapped(cmd=cmd, args=a, env=env, close=close)
        return w


async def test_child_runs_and_grants_children_only(troot, monkeypatch):
    monkeypatch.setattr(run, "RSS_POLL_S", 0.1)
    be = FakeBackend()
    with run.rundir() as rd:
        r = await run.child(be, rd, "tool.test", sys.executable, ["-c", "print('hi')"], {"PATH": "/usr/bin"},
                            read=("/usr",), timeout=20, cpu_s=5)
    assert r.rc == 0 and r.out.strip() == b"hi" and r.memory is False and not r.timed_out
    assert be.specs[0].write == (rd.dl, rd.home, rd.tmp) and rd.root not in be.specs[0].write


async def test_rss_watchdog_kills_over_limit_child(troot, monkeypatch):
    monkeypatch.setattr(run, "RSS_POLL_S", 0.1)
    be = FakeBackend()
    code = "b=bytearray(200<<20)\nfor i in range(0,len(b),4096): b[i]=1\nimport time;time.sleep(30)"
    t0 = time.monotonic()
    with run.rundir() as rd:
        r = await run.child(be, rd, "tool.test", sys.executable, ["-c", code], {"PATH": "/usr/bin"},
                            read=("/usr",), timeout=25, cpu_s=30, rss_mb=100)
    assert r.memory is True and r.rc != 0 and not r.timed_out and time.monotonic() - t0 < 15


async def test_rss_watchdog_leaves_small_child(troot, monkeypatch):
    monkeypatch.setattr(run, "RSS_POLL_S", 0.1)
    with run.rundir() as rd:
        r = await run.child(FakeBackend(), rd, "tool.test", sys.executable,
                            ["-c", "import time;time.sleep(0.5);print(1)"], {"PATH": "/usr/bin"},
                            read=("/usr",), timeout=20, cpu_s=5, rss_mb=1024)
    assert r.memory is False and r.rc == 0
