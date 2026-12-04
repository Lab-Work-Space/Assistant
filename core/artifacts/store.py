"""Artifact filesystem layout and safe file operations (spec D1, G050-01e). Everything lives under <data_dir>/artifacts."""
import hashlib
import os
import re
import shutil
import stat
import threading
from pathlib import Path

from core.artifacts.hashing import tree_sha256

CODE_RE = re.compile(r"^ART-[A-Z]{2,4}-\d{4,}$")
NAME_RE = re.compile(r"^[a-z][a-z0-9]{1,15}$")


def fingerprint(path) -> str:
    """Cheap change detector over (path, size, mtime_ns, ino, mode); a full tree_sha256 follows when it moves."""
    h, root = hashlib.sha256(), os.fspath(path)
    items = []
    for d, dirs, files in os.walk(root, followlinks=False):
        for n in dirs + files:
            p = os.path.join(d, n)
            st = os.lstat(p)
            items.append(f"{os.path.relpath(p, root)}\0{st.st_size}\0{st.st_mtime_ns}\0{st.st_ino}\0{st.st_mode}")
    for line in sorted(items):
        h.update(line.encode("utf-8", "surrogatepass") + b"\n")
    return h.hexdigest()


_cwd_lock = threading.Lock()


def _open_up(name: str, mode: int) -> None:
    """chflags/chmod one entry of the current directory without following it (cwd is a held dir fd, so no path is resolved)."""
    try:
        if hasattr(os, "chflags"):  # BSD/macOS only; Linux has no file flags (TASK-084 live bug)
            os.chflags(name, 0, follow_symlinks=False)
        if not stat.S_ISLNK(os.lstat(name).st_mode):
            os.chmod(name, mode, follow_symlinks=False)
    except FileNotFoundError:  # a survivor removed or renamed it mid-walk
        pass


def _writable(path: str) -> None:
    # Sandboxed children own ws/ and run/: they can set mode 000 or chflags uchg, and may swap entries to links (Gate 2).
    # G2T060-05: walk by fd (os.fwalk); there is no fchflagsat, so each directory is entered with fchdir and its entries are
    # touched by bare name with follow_symlinks=False. shortcut: fchdir is process-wide (guarded by a lock), fine while no other thread
    # relies on a relative cwd; switch to ctypes fchflags on O_NOFOLLOW fds if that changes.
    top = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    with _cwd_lock:
        saved = os.open(".", os.O_RDONLY | os.O_CLOEXEC)
        try:
            os.fchdir(top)
            _open_up(".", 0o700)
            for _, dirs, files, dfd in os.fwalk(".", dir_fd=top, follow_symlinks=False):  # top-down: opened up before descent
                os.fchdir(dfd)
                for n in dirs:
                    _open_up(n, 0o700)
                for n in files:
                    _open_up(n, 0o600)
        finally:
            os.fchdir(saved)
            os.close(saved)
            os.close(top)


def _readonly(path: str) -> None:
    for d, dirs, files in os.walk(path, topdown=False):
        for f in files:
            p = os.path.join(d, f)
            if not os.path.islink(p):
                os.chmod(p, stat.S_IMODE(os.lstat(p).st_mode) & ~0o222)
        os.chmod(d, stat.S_IMODE(os.lstat(d).st_mode) & ~0o222)


class Store:
    def __init__(self, data_dir):
        self.root = Path(os.path.realpath(data_dir)) / "artifacts"
        self.build, self.store, self.run = self.root / "build", self.root / "store", self.root / "run"

    # ---- layout (codes and names are validated: they become path segments)
    def _code(self, code: str) -> str:
        if not CODE_RE.fullmatch(code):
            raise ValueError("code_invalid")
        return code

    def _name(self, name: str) -> str:
        if not NAME_RE.fullmatch(name):
            raise ValueError("name_invalid")
        return name

    def cand(self, code): return self.build / f"{self._code(code)}.cand"
    def review(self, code): return self.build / f"{self._code(code)}.review.md"
    def version_dir(self, name, n): return self.store / self._name(name) / f"v{int(n)}"
    def run_dir(self, name): return self.run / self._name(name)

    # ---- deletion: one helper, absolute paths under build/ only (G050-01e)
    def rm_build(self, code: str) -> None:
        for p in (self.build / code, self.build / f"{self._code(code)}.ws", self.cand(code), self.build / f"{code}.run", self.build / f"{code}.usage.json",
                  self.review(code)):
            self._rm(p, self.build)

    def _rm(self, path, base: Path) -> None:
        assert shutil.rmtree.avoids_symlink_attacks, "unsafe_rmtree"
        p = Path(os.path.abspath(path))
        if not p.is_relative_to(base) or p == base:
            raise ValueError("path_outside_base")
        if p.is_symlink() or p.is_file():
            p.unlink()
        elif p.is_dir():
            _writable(str(p))
            shutil.rmtree(p)

    def rm_store_tmp(self, name, n) -> None:
        d = self.version_dir(name, n)
        for p in (d, d.with_name(d.name + ".tmp")):
            self._rm(p, self.store)

    # ---- approved content
    def install(self, cand, name: str, n: int, sha: str) -> Path:
        """Copy the candidate to v<N>.tmp, re-hash, rename, chmod a-w. Raises ValueError('hash') on any difference."""
        dst = self.version_dir(name, n)
        tmp = dst.with_name(dst.name + ".tmp")
        dst.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._rm(tmp, self.store) if tmp.exists() else None
        shutil.copytree(cand, tmp, symlinks=True)
        try:
            if tree_sha256(tmp) != sha:
                raise ValueError("hash")
        except ValueError:
            self._rm(tmp, self.store)
            raise
        os.rename(tmp, dst)
        _readonly(str(dst))
        return dst

    def ok(self, path, sha: str) -> bool:
        try:
            return os.path.isdir(path) and tree_sha256(path) == sha
        except (ValueError, OSError):
            return False
