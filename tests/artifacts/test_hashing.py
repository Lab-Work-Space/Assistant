import os

import pytest

from core.artifacts.hashing import selftest, tree_sha256


def mk(root, files):
    for rel, data in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)


def test_selftest():
    selftest()


def test_stable_and_order_independent(tmp_path):
    f = {"a.txt": b"1", "d/b.txt": b"2", "d/e/c.txt": b"3"}
    mk(tmp_path / "x", f)
    mk(tmp_path / "y", dict(reversed(list(f.items()))))
    assert tree_sha256(tmp_path / "x") == tree_sha256(tmp_path / "x") == tree_sha256(tmp_path / "y")
    assert len(tree_sha256(tmp_path / "x")) == 64


@pytest.mark.parametrize("change", ["byte", "rename", "exec", "extra", "symlink"])
def test_changes_hash(tmp_path, change):
    mk(tmp_path, {"a.txt": b"hello", "d/b.txt": b"x"})
    h = tree_sha256(tmp_path)
    if change == "byte":
        (tmp_path / "a.txt").write_bytes(b"hellp")
    elif change == "rename":
        os.rename(tmp_path / "a.txt", tmp_path / "z.txt")
    elif change == "exec":
        os.chmod(tmp_path / "a.txt", 0o755)
    elif change == "extra":
        (tmp_path / "new").write_bytes(b"")
    else:
        os.symlink("a.txt", tmp_path / "l")
    assert tree_sha256(tmp_path) != h


def test_symlink_target_matters(tmp_path):
    mk(tmp_path, {"a": b"1", "b": b"1"})
    os.symlink("a", tmp_path / "l")
    h = tree_sha256(tmp_path)
    os.remove(tmp_path / "l")
    os.symlink("b", tmp_path / "l")
    assert tree_sha256(tmp_path) != h


def test_refuses_escape_and_special(tmp_path):
    mk(tmp_path, {"a": b"1"})
    os.symlink("/etc/hosts", tmp_path / "abs")
    with pytest.raises(ValueError, match="symlink_escape"):
        tree_sha256(tmp_path)
    os.remove(tmp_path / "abs")
    os.symlink("../outside", tmp_path / "rel")
    with pytest.raises(ValueError, match="symlink_escape"):
        tree_sha256(tmp_path)
    os.remove(tmp_path / "rel")
    os.mkfifo(tmp_path / "f")
    with pytest.raises(ValueError, match="special_file"):
        tree_sha256(tmp_path)
