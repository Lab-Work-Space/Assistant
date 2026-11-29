"""Shared hostile-archive fixtures (G062-02/03): the same cases run through tools/compression and tools/analysis/security children."""
import bz2
import gzip
import io
import json
import lzma
import os
import stat
import struct
import subprocess
import sys
import tarfile
import warnings
import zipfile


def zipb(members, attrs=None) -> bytes:
    """members: list of (name, data); attrs: {name: external_attr>>16}."""
    b = io.BytesIO()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # duplicate names warn on purpose
        with zipfile.ZipFile(b, "w", zipfile.ZIP_DEFLATED) as z:
            for n, d in members:
                zi = zipfile.ZipInfo(n, (2020, 1, 1, 0, 0, 0))
                zi.compress_type, zi.external_attr = zipfile.ZIP_DEFLATED, (attrs or {}).get(n, 0o644) << 16
                z.writestr(zi, d)
    return b.getvalue()


def tarb(entries, comp="") -> bytes:
    """entries: list of (name, data, type, linkname)."""
    raw = io.BytesIO()
    f = {"": lambda r: r, "gz": lambda r: gzip.GzipFile(fileobj=r, mode="wb"), "bz2": lambda r: bz2.BZ2File(r, "wb"),
         "xz": lambda r: lzma.LZMAFile(r, "wb")}[comp](raw)
    with tarfile.open(fileobj=f, mode="w", format=tarfile.GNU_FORMAT) as t:
        for n, d, typ, link in entries:
            ti = tarfile.TarInfo(n)
            ti.type, ti.linkname, ti.size = typ, link, len(d) if typ == tarfile.REGTYPE else 0
            t.addfile(ti, io.BytesIO(d) if typ == tarfile.REGTYPE else None)
    if comp:
        f.close()
    return raw.getvalue()


def reg(n, d=b"x"):
    return (n, d, tarfile.REGTYPE, "")


def encrypted_zip() -> bytes:
    b = zipb([("secret.txt", b"hello")])
    b = bytearray(b)
    for sig, off in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):
        i = b.find(sig)
        b[i + off] |= 1
    return bytes(b)


def header_bomb(path, typ: bytes):
    """A gzip tar whose first header is a pax ('x') or GNU longname ('L') record claiming 128 MiB (P4b)."""
    ti = tarfile.TarInfo("PaxHeader/x" if typ == b"x" else "././@LongLink")
    ti.type, ti.size = typ, 128 << 20
    with gzip.open(path, "wb", compresslevel=1) as g:
        g.write(ti.tobuf(tarfile.GNU_FORMAT))
        z = b"\0" * (1 << 20)
        for _ in range(128):
            g.write(z)


def rss_run(tool_dir, kind, extra):
    """Run child.py under a parent that reports RUSAGE_CHILDREN maxrss; returns (maxrss_bytes, result)."""
    code = ("import resource,subprocess,sys;p=subprocess.run([sys.executable,'-I','-S','-B',sys.argv[1]],input=sys.argv[2].encode(),"
            "capture_output=True);r=resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss;"
            "print(r*(1 if sys.platform=='darwin' else 1024));sys.stdout.write(p.stdout.decode())")
    p = subprocess.run([sys.executable, "-I", "-c", code, os.path.join(str(tool_dir), "child.py"),
                        json.dumps({"kind": kind, "input": "", "extra": extra}) + "\n"], capture_output=True, timeout=120)
    lines = p.stdout.decode().strip().splitlines()
    return int(lines[0]), json.loads(lines[-1])


def _many_zip(n):
    return zipb([(f"f{i}", b"") for i in range(n)])


def _ratio_zip():
    return zipb([("z.bin", b"\0" * (10 << 20))])


def _xz_ratio_tar():
    return tarb([reg("z.bin", b"\0" * (20 << 20))], "xz")


def _huge_claim_tar():
    ti = tarfile.TarInfo("big")
    ti.size = 1 << 30
    return ti.tobuf(tarfile.GNU_FORMAT) + b"\0" * 1024


S_CHR = stat.S_IFCHR | 0o644
# id -> (builder, expected token); the token is a listing flag (compression) / archive_<flag> signal (security) or an error token
CASES = {
    "zip_slip": (lambda: zipb([("../evil.txt", b"x")]), "unsafe_path"),
    "absolute": (lambda: zipb([("/etc/passwd", b"x")]), "unsafe_path"),
    "drive": (lambda: zipb([("C:/x", b"x")]), "unsafe_path"),
    "backslash": (lambda: zipb([("a\\b", b"x")]), "unsafe_path"),
    "empty_part": (lambda: zipb([("a//b", b"x")]), "unsafe_path"),
    "zip_symlink": (lambda: zipb([("l", b"/etc/passwd")], {"l": stat.S_IFLNK | 0o777}), "symlink"),
    "zip_device": (lambda: zipb([("d", b"")], {"d": S_CHR}), "special"),
    "tar_symlink": (lambda: tarb([("l", b"", tarfile.SYMTYPE, "/etc/passwd")]), "symlink"),
    "tar_hardlink": (lambda: tarb([reg("a"), ("h", b"", tarfile.LNKTYPE, "a")]), "hardlink"),
    "tar_device": (lambda: tarb([("dev", b"", tarfile.CHRTYPE, "")]), "special"),
    "tar_slip": (lambda: tarb([reg("../x")], "gz"), "unsafe_path"),
    "encrypted": (encrypted_zip, "encrypted"),
    "nested": (lambda: zipb([("in.zip", b"PK\x03\x04junk"), ("x.dat", b"\x1f\x8bjunk")]), "archive"),
    "newline_name": (lambda: zipb([("ok.txt\nfile 12 clean.txt", b"x")]), "unsafe_name"),
    "rtl_name": (lambda: zipb([("evil\u202etxt.exe", b"x")]), "unsafe_name"),
    "dup": (lambda: zipb([("dup", b"1"), ("dup", b"2")]), "duplicate"),
    "dup_case": (lambda: zipb([("A.txt", b"1"), ("a.txt", b"2")]), "duplicate"),
    "dup_nfc": (lambda: zipb([("caf\u00e9", b"1"), ("cafe\u0301", b"2")]), "duplicate"),
    "tar_dup": (lambda: tarb([reg("dup", b"1"), reg("./dup", b"2")]), "duplicate"),
    "ratio_zip": (_ratio_zip, "zip_bomb"),
    "ratio_tar_xz": (_xz_ratio_tar, "zip_bomb"),
    "huge_claim_tar": (_huge_claim_tar, "zip_bomb"),
    "10001_zip": (lambda: _many_zip(10001), "too_many_members"),
    "10001_tar": (lambda: tarb([reg(f"f{i}", b"") for i in range(10001)]), "too_many_members"),
}
