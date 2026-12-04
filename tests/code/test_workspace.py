import os
from pathlib import Path
import stat

import pytest

from core.code import workspace as W


@pytest.fixture
def root(tmp_path):
    return W.root(tmp_path / "data")


def test_layout_and_bad_codes(root):
    p = W.make("CT-DEV-0001")
    assert p.ws == f"{root}/CT-DEV-0001" and p.git == p.ws + ".git" and p.usage == p.ws + ".usage.json"
    assert all(os.path.isdir(d) for d in (p.src, p.home, p.tmp))
    for bad in ("../x", "CT-DEV-1", "ART-DEV-0001", ""):
        with pytest.raises(ValueError):
            W.paths(bad)


def test_rm_removes_exactly_the_three_and_handles_locked_files(root):
    p = W.make("CT-DEV-0001")
    W.make("CT-DEV-0002")
    os.makedirs(p.git)
    Path(p.usage).write_text("{}")
    f = os.path.join(p.src, "ro")
    Path(f).write_text("x")
    os.chmod(f, 0)
    os.chmod(p.src, 0o500)
    W.rm("CT-DEV-0001")
    assert not any(os.path.exists(x) for x in (p.ws, p.git, p.usage))
    assert os.path.isdir(W.paths("CT-DEV-0002").ws)


def test_rm_never_follows_a_link(root, tmp_path):
    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "keep").write_text("k")
    os.makedirs(root)
    os.symlink(victim, f"{root}/CT-DEV-0003")
    W.rm("CT-DEV-0003")
    assert (victim / "keep").read_text() == "k" and not os.path.lexists(f"{root}/CT-DEV-0003")


def test_rm_child_guards(root, tmp_path, monkeypatch):
    other = tmp_path / "other"
    other.mkdir()
    for path, parent, prefix in ((str(other), root, None), (f"{root}/../x", root, None), ("rel", root, None), (f"{root}/zzz", root, "CT-")):
        with pytest.raises(ValueError):
            W._rm_child(path, parent, prefix)
    assert other.exists()
    monkeypatch.setattr(W.shutil.rmtree, "avoids_symlink_attacks", False, raising=False)
    with pytest.raises(RuntimeError):
        W._rm_child(str(other), str(tmp_path))
    assert other.exists()


def test_recreate_src_drops_worker_output_and_links(root, tmp_path):
    p = W.make("CT-DEV-0001")
    outside = tmp_path / "outside"
    outside.mkdir()
    os.symlink(outside, p.src + "/evil")
    Path(p.src + "/f").write_text("x")
    W.recreate_src("CT-DEV-0001")
    assert os.listdir(p.wt) == [] and not os.path.lexists(p.src) and outside.exists() and os.path.isdir(p.home)


def test_size_counts_links_not_targets(root, tmp_path):
    p = W.make("CT-DEV-0001")
    big = tmp_path / "big"
    big.write_bytes(b"x" * 5000)
    os.symlink(big, p.src + "/l")
    Path(p.src + "/a").write_bytes(b"y" * 100)
    assert 100 <= W.size(p.ws) < 1000


@pytest.mark.skipif(not hasattr(os, "chflags"), reason="BSD file flags (os.chflags) exist on macOS only, not Linux")
def test_rm_clears_uchg_and_mode_000(root):
    p = W.make("CT-DEV-0003")
    f = os.path.join(p.src, "locked")
    Path(f).write_text("x")
    d = os.path.join(p.src, "d")
    os.makedirs(d)
    Path(d + "/in").write_text("y")
    os.chflags(f, stat.UF_IMMUTABLE)
    os.chmod(d, 0)
    W.rm("CT-DEV-0003")
    assert not os.path.exists(p.ws)


def test_writable_never_follows_a_swapped_child_dir(tmp_path):
    """G2T060-05: a setsid flipper swaps a child dir for a symlink to a host dir mid-walk; host modes and flags never change."""
    import subprocess
    import sys

    from core.artifacts.store import _writable
    victim = tmp_path / "victim"
    victim.mkdir()
    probes = []
    for i in range(20):
        v = victim / f"f{i}"
        v.write_text("k")
        os.chmod(v, 0o644)
        probes.append(v)
    os.chmod(victim, 0o755)
    tree = tmp_path / "tree"
    flip = ("import os,sys\nt,v=sys.argv[1:]\nwhile True:\n try:\n  os.rename(t+'/d',t+'/d.x');os.symlink(v,t+'/d')\n  os.unlink(t+'/d');os.rename(t+'/d.x',t+'/d')\n except OSError: pass\n")
    wins = 0
    for _ in range(100):
        tree.mkdir()
        (tree / "d").mkdir()
        for i in range(30):
            (tree / "d" / f"n{i}").mkdir()
            (tree / "d" / f"n{i}" / "x").write_text("z")
        pr = subprocess.Popen([sys.executable, "-c", flip, str(tree), str(victim)], start_new_session=True)
        try:
            for _ in range(5):
                try:
                    _writable(str(tree))
                except OSError:
                    pass
        finally:
            pr.kill()
            pr.wait()
        wins += any(stat.S_IMODE(os.lstat(x).st_mode) != 0o644 for x in probes) or stat.S_IMODE(os.lstat(victim).st_mode) != 0o755
        W._rm_child(str(tree), str(tmp_path), "tree") if tree.exists() and not tree.is_symlink() else None
        if tree.is_symlink():
            tree.unlink()
        for x in (tmp_path / "tree",):
            if x.exists():
                import shutil
                shutil.rmtree(x, ignore_errors=True)
    assert wins == 0


def test_writable_works_without_chflags(tmp_path, monkeypatch):
    """TASK-084: Linux has no os.chflags; opening up a mode-000 tree must still work so rundir cleanup succeeds."""
    import os
    from core.artifacts.store import _writable
    monkeypatch.delattr(os, "chflags", raising=False)
    tree = tmp_path / "t"
    (tree / "d").mkdir(parents=True)
    (tree / "d" / "f").write_text("x")
    (tree / "d" / "f").chmod(0)
    (tree / "d").chmod(0o500)
    _writable(str(tree))
    assert (tree / "d").stat().st_mode & 0o700 == 0o700 and (tree / "d" / "f").stat().st_mode & 0o600 == 0o600
