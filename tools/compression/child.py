"""compression child (TASK-062, spec r2 5.3, Gate 1 G062-02..04). Run as `python -I -S -B child.py` in the sandbox.
stdin: one JSON line {"kind": "list"|"extract"|"create", "input": "", "extra": {...}}; last stdout line: JSON {"ok": true, ...} or
{"ok": false, "error": <token>}. Stdlib only; nothing is extracted (no extract/extractall): reads are streams, the only writes are
`work/member.bin` and `work/archive.*`. No exception text leaves this process."""
import bz2
import gzip
import io
import json
import lzma
import os
import posixpath
import re
import stat
import struct
import sys
import tarfile
import unicodedata
import zipfile
import zlib

# ---- BEGIN GUARD (identical copy in tools/analysis/security/child.py; a test compares the two blocks)
MAX_INPUT, MAX_MEMBERS, MAX_NAME = 64 << 20, 10000, 1024
MAX_TOTAL_REAL, MAX_MEMBER_REAL, MAX_READ = 512 << 20, 64 << 20, 8 << 20
RATIO, RATIO_MIN, STREAM_RATIO_MIN = 200, 256 << 10, 1 << 20
ARC_EXT = (".zip", ".tar", ".tgz", ".gz", ".bz2", ".xz", ".7z", ".rar", ".jar")
ARC_MAGIC = (b"PK\x03\x04", b"\x1f\x8b", b"BZh", b"\xfd7zXZ\x00", b"7z\xbc\xaf\x27\x1c", b"Rar!\x1a\x07")
ODD = ("Cc", "Cf", "Cs", "Zl", "Zp")  # C0, C1, DEL, format (bidi, zero width), surrogates, line/paragraph separators


class Refuse(Exception):
    def __init__(self, token):
        super().__init__(token)
        self.token = token


def read_file(root: str, rel: str, cap: int = MAX_INPUT) -> bytes:
    """No-follow walk from `root`; regular file only."""
    parts = rel.split("/")
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for p in parts[:-1]:
            nfd = os.open(p, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = nfd
        ffd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    finally:
        os.close(fd)
    with os.fdopen(ffd, "rb") as f:
        if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
            raise OSError
        b = f.read(cap + 1)
    if len(b) > cap:
        raise Refuse("too_large")
    return b


def esc(s: str) -> str:
    """Printable form of an untrusted name: C0/C1/DEL/Cf and friends become \\xNN / \\uNNNN / \\UNNNNNNNN."""
    return "".join(("\\x%02x" % o if o < 256 else "\\u%04x" % o if o < 65536 else "\\U%08x" % o) if unicodedata.category(c) in ODD
                   else c for c in s for o in (ord(c),))


def legacy_name(raw: bytes, fallback: str) -> str:
    """Name bytes stored without a UTF-8 marker: UTF-8 if they decode as UTF-8 (macOS, Linux, newer Windows), else Thai
    Windows cp874 when that yields only ASCII and Thai letters, else the reader's own decoding."""
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        pass
    t = raw.decode("cp874", "replace")
    return t if all(ord(c) < 128 or 0x0E00 <= ord(c) <= 0x0E7F for c in t) else fallback


def zip_name(i) -> str:
    if i.flag_bits & 0x800:  # UTF-8 flag set: zipfile already decoded it right
        return i.filename
    try:
        return legacy_name(i.filename.encode("cp437"), i.filename)
    except UnicodeEncodeError:
        return i.filename


def tar_name(n: str) -> str:
    """tarfile decodes names as UTF-8 with surrogateescape; surrogates mean the bytes were not UTF-8."""
    if not any(0xDC80 <= ord(c) <= 0xDCFF for c in n):
        return n
    return legacy_name(n.encode("utf-8", "surrogateescape"), n)


def bad_path(n: str) -> bool:
    if not n or len(n) > MAX_NAME or "\0" in n or "\\" in n or n[0] == "/" or re.match(r"[A-Za-z]:", n):
        return True
    p = n[:-1] if n.endswith("/") else n
    return any(x in ("", "..") for x in p.split("/")) or posixpath.normpath(p).startswith("..")


def dup_key(n: str) -> str:
    n = n.rstrip("/")
    while n.startswith("./"):
        n = n[2:]
    return unicodedata.normalize("NFC", n).casefold()


def is_archive(head: bytes, name: str) -> bool:
    return head.startswith(ARC_MAGIC) or head[257:262] == b"ustar" or name.lower().endswith(ARC_EXT)


class Counted:
    """Seek-mode byte budget under tarfile (G062-02): refuses a read over 8 MiB before doing it (pax/GNU header bombs), caps the
    decompressed position in read and seek, and checks the stream-level ratio (decompressed over compressed consumed)."""

    def __init__(self, f, raw=None):
        self.f, self.raw, self.hw = f, raw, 0

    def _check(self):
        pos = self.f.tell()
        self.hw = max(self.hw, pos)
        if self.raw is not None and pos > STREAM_RATIO_MIN and pos / max(self.raw.tell(), 1) > RATIO:
            raise Refuse("zip_bomb")

    def read(self, n=-1):
        if n is None or n < 0 or n > MAX_READ or self.f.tell() + n > MAX_TOTAL_REAL:
            raise Refuse("zip_bomb")
        b = self.f.read(n)
        self._check()
        return b

    def tell(self):
        return self.f.tell()

    def seek(self, off, whence=0):
        if whence == 1:
            off += self.f.tell()
        elif whence != 0:
            raise Refuse("zip_bomb")
        if off < 0 or off > MAX_TOTAL_REAL:
            raise Refuse("zip_bomb")
        cur = self.f.tell()
        if off < cur:
            self.f.seek(0)  # rewind (gzip/bz2/xz restart); the forward walk below is stepwise so the budget still applies
            cur = 0
        while cur < off:
            self.f.seek(min(off, cur + MAX_READ))
            new = self.f.tell()
            self._check()
            if new <= cur:
                break  # EOF
            cur = new
        return self.f.tell()


def eocd_check(data: bytes):
    """Refuse an oversized central directory before ZipFile() builds its info list."""
    tail = data[-65557:]
    i = tail.rfind(b"PK\x05\x06")
    if i < 0 or len(tail) < i + 22:
        return  # ZipFile reports BadZipFile
    total, cdsize = struct.unpack("<H", tail[i + 10:i + 12])[0], struct.unpack("<I", tail[i + 12:i + 16])[0]
    if (total == 0xFFFF or cdsize == 0xFFFFFFFF) and i >= 20 and tail[i - 20:i - 16] == b"PK\x06\x07":
        off = struct.unpack("<Q", tail[i - 12:i - 4])[0]
        z = data[off:off + 56]
        if z[:4] == b"PK\x06\x06" and len(z) == 56:
            total, cdsize = struct.unpack("<Q", z[32:40])[0], struct.unpack("<Q", z[40:48])[0]
    if total > MAX_MEMBERS or cdsize > MAX_MEMBERS * 2048:
        raise Refuse("too_many_members")


class Row:
    def __init__(self, name, typ, size, head, h, flags=()):
        self.name, self.typ, self.size, self.head, self.h, self.flags = name, typ, size, head, h, set(flags)


class Arc:
    """zip, tar, tar.gz, tar.bz2, tar.xz by magic. Members are only ever streamed; nothing is opened as a nested archive."""

    def __init__(self, data: bytes):
        self.total, self.rows, self.zf, self.tf, self.cf = 0, [], None, None, None
        if data[:4] in (b"PK\x03\x04", b"PK\x05\x06"):
            eocd_check(data)
            self.zf = zipfile.ZipFile(io.BytesIO(data))
            return
        raw, comp = io.BytesIO(data), True
        if data[:2] == b"\x1f\x8b":
            f = gzip.open(raw, "rb")
        elif data[:3] == b"BZh":
            f = bz2.open(raw, "rb")
        elif data[:6] == b"\xfd7zXZ\x00":
            f = lzma.open(raw, "rb")
        elif data[257:262] == b"ustar":
            f, comp = raw, False
        else:
            raise Refuse("unsupported_type")
        self.cf = Counted(f, raw if comp else None)
        self.tf = tarfile.open(fileobj=self.cf, mode="r:")  # seek mode, never "r|" (the cap never fires in stream mode)

    @property
    def real(self) -> int:
        return self.total if self.zf else self.cf.hw

    def _zread(self, info, keep=0):
        n, buf = 0, bytearray()
        with self.zf.open(info) as f:
            while c := f.read(1 << 16):  # real bytes, ZipInfo.file_size can lie
                n += len(c)
                self.total += len(c)
                if keep and n > keep:
                    raise Refuse("too_large")
                if n > MAX_MEMBER_REAL or self.total > MAX_TOTAL_REAL or (n > RATIO_MIN and n / max(info.compress_size, 1) > RATIO):
                    raise Refuse("zip_bomb")
                if keep or len(buf) < 512:
                    buf += c
        return n, bytes(buf if keep else buf[:512])

    def _zip(self):
        for i in self.zf.infolist():
            mode = i.external_attr >> 16
            typ = ("d" if i.filename.endswith("/") else "l" if stat.S_ISLNK(mode) else
                   "c" if stat.S_ISCHR(mode) or stat.S_ISBLK(mode) or stat.S_ISFIFO(mode) or stat.S_ISSOCK(mode) else "f")
            enc, n, head = bool(i.flag_bits & 1), 0, b""
            if typ == "f" and not enc:
                n, head = self._zread(i)
            yield Row(zip_name(i), typ, n, head, i, ["encrypted"] if enc else [])

    def _tar(self):
        while (m := self.tf.next()) is not None:
            if m.size > MAX_MEMBER_REAL:
                raise Refuse("zip_bomb")
            typ = "d" if m.isdir() else "l" if m.issym() else "h" if m.islnk() else "f" if m.isreg() else "c"
            yield Row(tar_name(m.name), typ, m.size, self.tf.extractfile(m).read(512) if typ == "f" else b"", m)

    def scan(self):
        for r in (self._zip() if self.zf else self._tar()):
            if len(self.rows) >= MAX_MEMBERS:
                raise Refuse("too_many_members")
            self.rows.append(r)
        keys = {}
        for r in self.rows:
            keys[dup_key(r.name)] = keys.get(dup_key(r.name), 0) + 1
        for r in self.rows:
            r.flags |= {"l": {"symlink"}, "h": {"hardlink"}, "c": {"special"}}.get(r.typ, set())
            if bad_path(r.name):
                r.flags.add("unsafe_path")
            if esc(r.name) != r.name:
                r.flags.add("unsafe_name")
            if keys[dup_key(r.name)] > 1:
                r.flags.add("duplicate")
            if r.typ == "f" and is_archive(r.head, r.name):
                r.flags.add("archive")
        return self

    def read(self, r, keep=MAX_READ) -> bytes:
        """Real bytes of a regular member, at most `keep` (else too_large)."""
        if self.zf:
            self.total = 0
            return self._zread(r.h, keep)[1]
        f, n, out = self.tf.extractfile(r.h), 0, []
        while c := f.read(1 << 16):
            n += len(c)
            if n > keep:
                raise Refuse("too_large")
            out.append(c)
        return b"".join(out)
# ---- END GUARD


MAX_LINES, MAX_CREATE_ONE, MAX_CREATE_ALL, MAX_OUT = 2000, 25 << 20, 64 << 20, 8 << 20
BAD = {"unsafe_path", "symlink", "hardlink", "special"}


def listing(a: Arc) -> dict:
    flags = sorted(set().union(*(r.flags for r in a.rows)))
    lines = [f"members {len(a.rows)}, total_real {a.real}, flags: {','.join(flags) or 'none'}"]
    for r in a.rows[:MAX_LINES]:
        lines.append(f"{r.typ} {r.size} {esc(r.name[:MAX_NAME])}" + (f" [{','.join(sorted(r.flags))}]" if r.flags else ""))
    if len(a.rows) > MAX_LINES:
        lines.append(f"... {len(a.rows) - MAX_LINES} more members not listed")
    return {"ok": True, "text": "\n".join(lines), "members": len(a.rows), "total_real": a.real, "flags": flags}


def write_new(work: str, name: str, b: bytes):
    fd = os.open(os.path.join(work, name), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(b)


def extract(a: Arc, member: str, work: str) -> dict:
    c = [r for r in a.rows if r.name == member or esc(r.name) == member]
    if not c:
        raise Refuse("member_not_found")
    r = c[0]
    if len(c) > 1 or r.typ == "d" or r.flags & (BAD | {"duplicate"}):
        raise Refuse("bad_member")
    if "encrypted" in r.flags:
        raise Refuse("encrypted_member")
    b = a.read(r)
    try:
        if b"\0" in b[:8192]:
            raise UnicodeError
        return {"ok": True, "text": b.decode("utf-8-sig")}
    except UnicodeError:
        name = "member.bin" if "unsafe_name" in r.flags else posixpath.basename(r.name) or "member.bin"
        write_new(work, "member.bin", b)
        return {"ok": True, "file": "member.bin", "name": name, "size": len(b)}


def safe_name(s, i: int) -> str:
    s = re.split(r"[\\/]", str(s))[-1]
    s = "".join(c for c in unicodedata.normalize("NFC", s) if unicodedata.category(c) not in ODD)[:100].strip(". ")
    return s or f"a{i + 1}"


def create(x: dict) -> dict:
    rels, fmt, names = x["rels"], x.get("format", "zip"), x.get("names") or []
    if not 1 <= len(rels) <= 10 or fmt not in ("zip", "tar.gz"):
        raise Refuse("unsupported_type")
    files, tot, used = [], 0, set()
    for i, rel in enumerate(rels):
        try:
            b = read_file(x["root"], rel, MAX_CREATE_ONE)
        except OSError:
            return {"ok": False, "error": "not_found"}
        tot += len(b)
        if tot > MAX_CREATE_ALL:
            raise Refuse("too_large")
        n, k = safe_name(names[i] if i < len(names) else "", i), 1
        while n.casefold() in used:
            k += 1
            n = f"{k}_{safe_name(names[i] if i < len(names) else '', i)}"[:100]
        used.add(n.casefold())
        files.append((n, b))
    out = io.BytesIO()
    if fmt == "zip":
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
            for n, b in files:
                zi = zipfile.ZipInfo(n, (1980, 1, 1, 0, 0, 0))
                zi.compress_type, zi.external_attr, zi.create_system = zipfile.ZIP_DEFLATED, 0o644 << 16, 3
                z.writestr(zi, b)
    else:
        with gzip.GzipFile(fileobj=out, mode="wb", filename="", mtime=0) as g, tarfile.open(fileobj=g, mode="w", format=tarfile.PAX_FORMAT, encoding="utf-8") as t:
            for n, b in files:
                ti = tarfile.TarInfo(n)
                ti.size, ti.mode, ti.uid, ti.gid, ti.uname, ti.gname, ti.mtime = len(b), 0o644, 0, 0, "", "", 0
                t.addfile(ti, io.BytesIO(b))
    data = out.getvalue()
    if len(data) > MAX_OUT:
        raise Refuse("too_large")
    name = "archive.zip" if fmt == "zip" else "archive.tar.gz"
    write_new(x["work"], name, data)
    return {"ok": True, "file": name, "size": len(data), "members": len(files)}


def work(kind: str, x: dict) -> dict:
    if kind == "create":
        return create(x)
    if kind not in ("list", "extract"):
        raise Refuse("unsupported_type")
    try:
        data = read_file(x["root"], x["rel"])
    except OSError:
        return {"ok": False, "error": "not_found"}
    a = Arc(data).scan()
    return listing(a) if kind == "list" else extract(a, x["member"], x["work"])


if __name__ == "__main__":
    try:
        req = json.loads(sys.stdin.readline())
        res = work(req["kind"], req["extra"])
    except Refuse as e:
        res = {"ok": False, "error": e.token}
    except MemoryError:
        res = {"ok": False, "error": "zip_bomb"}
    except (zipfile.BadZipFile, tarfile.TarError, EOFError, zlib.error, lzma.LZMAError, NotImplementedError, RuntimeError, OSError,
            ValueError, struct.error):
        res = {"ok": False, "error": "unsupported_type"}
    except Exception:
        res = {"ok": False, "error": "parse_failed"}
    sys.stdout.write(json.dumps(res) + "\n")
