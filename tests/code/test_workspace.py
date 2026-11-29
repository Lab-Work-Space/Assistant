import os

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
    open(p.usage, "w").write("{}")
    f = os.path.join(p.src, "ro")
    open(f, "w").write("x")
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
    open(p.src + "/f", "w").write("x")
    W.recreate_src("CT-DEV-0001")
    assert os.listdir(p.wt) == [] and not os.path.lexists(p.src) and outside.exists() and os.path.isdir(p.home)


def test_size_counts_links_not_targets(root, tmp_path):
    p = W.make("CT-DEV-0001")
    big = tmp_path / "big"
    big.write_bytes(b"x" * 5000)
    os.symlink(big, p.src + "/l")
    open(p.src + "/a", "wb").write(b"y" * 100)
    assert 100 <= W.size(p.ws) < 1000
