"""Content hash of an artifact tree (spec 5.6). tree_sha256 is pasted verbatim; _file_sha and selftest are T3's."""
import hashlib
import os
import stat
import tempfile


def _file_sha(p) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def tree_sha256(root) -> str:
    root = os.path.realpath(root); h = hashlib.sha256(); items = []
    for d, dirs, files in os.walk(root, followlinks=False):
        for n in dirs + files:
            p = os.path.join(d, n); st = os.lstat(p); rel = os.path.relpath(p, root).replace(os.sep, "/")
            if stat.S_ISLNK(st.st_mode):
                t = os.readlink(p); r = os.path.realpath(p)
                if os.path.isabs(t) or not (r == root or r.startswith(root + os.sep)):
                    raise ValueError("symlink_escape")
                items.append((rel.encode(), b"L\0" + rel.encode() + b"\0" + t.encode() + b"\n"))
            elif stat.S_ISREG(st.st_mode):
                items.append((rel.encode(), b"F\0" + rel.encode() + b"\0" + (b"x" if st.st_mode & 0o111 else b"-")
                              + b"\0" + _file_sha(p).encode() + b"\n"))
            elif not stat.S_ISDIR(st.st_mode):
                raise ValueError("special_file")
    for _, line in sorted(items):
        h.update(line)
    return h.hexdigest()


def selftest() -> None:
    """Raises AssertionError if the hash is unstable, order-dependent, or blind to a change."""
    with tempfile.TemporaryDirectory() as t:
        a, b = os.path.join(t, "a"), os.path.join(t, "b")
        for root, order in ((a, ("x", "y")), (b, ("y", "x"))):  # different creation order
            os.makedirs(os.path.join(root, "d"))
            for n in order:
                with open(os.path.join(root, "d", n), "wb") as f:
                    f.write(n.encode())
        h = tree_sha256(a)
        assert h == tree_sha256(a) == tree_sha256(b)
        with open(os.path.join(a, "d", "x"), "wb") as f:
            f.write(b"X")
        assert tree_sha256(a) != h
