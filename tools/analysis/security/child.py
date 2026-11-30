"""analysis_security child (TASK-062, spec r2 7.1, Gate 1 G062-02/03/07). Run as `python -I -S -B child.py` in the sandbox.
stdin: one JSON line {"kind": "file_signals"|"html_signals"|"dns"|"rdap", "input": "", "extra": {root, rel, ...}}; last stdout line: JSON
{"ok": true, ...} or {"ok": false, "error": <token>}. Nothing is executed or extracted; signals, not proof. The guard block is a
copy of tools/compression/child.py (no cross-folder import). No exception text leaves this process."""
import bz2
import datetime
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
import tomllib
import unicodedata
import zipfile
import zlib
from html.parser import HTMLParser
from urllib.parse import urlsplit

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

SEV = {"high": 0, "medium": 1, "low": 2, "info": 3}
DOC_EXT = {"pdf", "png", "jpg", "jpeg", "gif", "txt", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "docm", "xlsm", "pptm", "odt", "ods",
           "odp", "zip", "rtf", "csv"}
EXE_EXT = {"exe", "dll", "sys", "scr", "com", "msi", "bin", "so", "dylib", "elf", "app"}
SCRIPT_EXT = {"js", "vbs", "ps1", "bat", "hta", "scr", "cmd", "wsf", "jse", "vbe", "lnk"}
EXPECT = {"pdf": {"pdf"}, "png": {"png"}, "jpg": {"jpg"}, "jpeg": {"jpg"}, "gif": {"gif"}, "zip": {"zip"}, "doc": {"ole"}, "xls": {"ole"},
          "ppt": {"ole"}, **{e: {"zip"} for e in ("docx", "xlsx", "pptx", "docm", "xlsm", "pptm", "odt", "ods", "odp")}}
OLE_MACRO = {"_vba_project", "macros", "vba"}
PDF_KW = re.compile(rb"/(JavaScript|JS|OpenAction|AA|Launch|EmbeddedFile)(?![A-Za-z0-9])")
PDF_HIGH = {"JavaScript", "JS", "Launch"}
FLAG_SEV = {"unsafe_path": "high", "symlink": "medium", "hardlink": "medium", "special": "medium", "encrypted": "medium",
            "duplicate": "medium", "unsafe_name": "low", "archive": "info"}
PARSE_ERRORS = (zipfile.BadZipFile, tarfile.TarError, EOFError, zlib.error, lzma.LZMAError, NotImplementedError, RuntimeError, OSError,
                ValueError, struct.error)


def magic(b: bytes) -> str:
    h = b[:8]
    if h[:2] == b"MZ":
        return "mz"
    if h[:4] == b"\x7fELF":
        return "elf"
    if h[:4] in (b"\xfe\xed\xfa\xce", b"\xfe\xed\xfa\xcf", b"\xce\xfa\xed\xfe", b"\xcf\xfa\xed\xfe") or (
            h[:4] == b"\xca\xfe\xba\xbe" and 0 < struct.unpack(">I", h[4:8])[0] <= 30):  # fat header; a Java class has major >= 45 there
        return "macho"
    if h[:2] == b"#!":
        return "script"
    if h[:8] == b"L\0\0\0\x01\x14\x02\0":
        return "lnk"
    if b"%PDF-" in b[:1024]:
        return "pdf"
    if h[:4] in (b"PK\x03\x04", b"PK\x05\x06"):
        return "zip"
    if h[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        return "ole"
    if h[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if h[:3] == b"\xff\xd8\xff":
        return "jpg"
    if h[:4] == b"GIF8":
        return "gif"
    return "tar" if b[257:262] == b"ustar" else "gz" if h[:2] == b"\x1f\x8b" else "bz2" if h[:3] == b"BZh" else "xz" if h[:6] == b"\xfd7zXZ\x00" else ""


def ole_names(b: bytes) -> set:
    """Directory entry names of a CFB file (FAT from the 109 header DIFAT slots only; shortcut: no extra DIFAT sectors, so a
    directory in a >7 MiB file may be missed; upgrade if that matters)."""
    ss = 1 << struct.unpack("<H", b[30:32])[0]
    if ss not in (512, 4096):
        return set()
    sec = lambda n: b[ss * (n + 1):ss * (n + 2)]
    fat = []
    for n in struct.unpack("<109I", b[76:512]):
        if n < 0xFFFFFFFA:
            fat += struct.unpack(f"<{ss // 4}I", sec(n).ljust(ss, b"\0"))
    out, n, hops = set(), struct.unpack("<I", b[48:52])[0], 0
    while n < 0xFFFFFFFA and hops < 1000 and n < len(fat):
        s = sec(n)
        for i in range(0, len(s) - 127, 128):
            ln = struct.unpack("<H", s[i + 64:i + 66])[0]
            if 2 <= ln <= 64:
                out.add(s[i:i + ln - 2].decode("utf-16-le", "replace").lower())
        n, hops = fat[n], hops + 1
    return out


def txt(b: bytes) -> str:
    return b.decode("utf-8", "replace")


def ooxml(a: Arc, sig: list):
    by = {r.name.lower(): r for r in a.rows}
    if any(n.endswith("vbaproject.bin") for n in by):
        sig.append(("high", "macro_vba", "vbaProject.bin"))
    ct = by.get("[content_types].xml")
    if ct and "macroenabled" in txt(a.read(ct)).lower():
        sig.append(("medium", "macro_enabled_type", "macroEnabled content type"))
    for n, r in [(n, r) for n, r in by.items() if n.endswith(".rels")][:50]:
        for tag in re.findall(r"<Relationship\b[^>]*>", txt(a.read(r))):
            if re.search(r"TargetMode\s*=\s*[\"']External", tag):
                kind = (re.search(r"Type\s*=\s*[\"'][^\"']*?/([A-Za-z]{1,40})[\"']", tag) or [0, "other"])[1]
                if kind == "attachedTemplate":
                    sig.append(("high", "remote_template", "external attachedTemplate"))
                elif kind != "hyperlink":
                    sig.append(("medium", "external_relation", kind))
    for n, r in [(n, r) for n, r in by.items() if n.startswith("word/") and n.endswith(".xml")][:20]:
        if re.search(r"\bDDE(AUTO)?\b", txt(a.read(r))):
            sig.append(("high", "dde", "DDE field"))
            break
    for n, r in [(n, r) for n, r in by.items() if n.startswith("xl/externallinks/") and n.endswith(".xml")][:20]:
        if re.search(r"<(?:\w+:)?ddeLink\b", txt(a.read(r))):
            sig.append(("high", "dde", "ddeLink"))
            break


def archive(b: bytes, sig: list):
    try:
        a = Arc(b).scan()
        if a.zf and any(r.name.lower() == "[content_types].xml" for r in a.rows):
            ooxml(a, sig)
        else:
            for f in sorted(set().union(*(r.flags for r in a.rows))):
                sig.append((FLAG_SEV[f], "archive_" + f, f"count={sum(f in r.flags for r in a.rows)}"))
    except Refuse as e:
        sig.append(("high" if e.token in ("zip_bomb", "too_many_members") else "low", "archive_" + e.token, "refused"))
    except MemoryError:
        sig.append(("high", "archive_zip_bomb", "refused"))
    except PARSE_ERRORS:
        sig.append(("low", "archive_unreadable", "parse failed"))


def verdict(sig: list) -> str:
    s = {x[0] for x in sig}
    return "dangerous" if "high" in s else "suspicious" if s & {"medium", "low"} else "no_signals"


def file_signals(x: dict) -> dict:
    try:
        b = read_file(x["root"], x["rel"])
    except OSError:
        return {"ok": False, "error": "not_found"}
    name = str(x.get("name") or "").lower()  # untrusted: compared, never echoed unless it is one of our own extension tokens
    exts = [e for e in name.split(".")[1:] if re.fullmatch(r"[a-z0-9]{1,8}", e)]
    ext, ext2 = (exts[-1] if exts else ""), (exts[-2] if len(exts) > 1 else "")
    ext = ext if ext in DOC_EXT | EXE_EXT | SCRIPT_EXT else ("other" if ext else "")
    kind, sig = magic(b), []
    if kind in ("mz", "elf", "macho", "script"):
        sig.append(("medium", "executable", kind))
    if kind == "lnk":
        sig.append(("high", "shortcut", "lnk"))
    if ext in EXPECT and kind and kind not in EXPECT[ext]:
        sig.append(("high" if kind in ("mz", "elf", "macho", "script", "lnk") else "medium", "magic_mismatch", f"{kind} named .{ext}"))
    if ext in SCRIPT_EXT:
        sig.append(("medium", "script_extension", ext))
    if ext in EXE_EXT | SCRIPT_EXT and ext2 in DOC_EXT:
        sig.append(("high", "double_extension", f".{ext2}.{ext}"))
    if kind in ("zip", "tar", "gz", "bz2", "xz"):
        archive(b, sig)
    elif kind == "ole":
        try:
            n = ole_names(b) & OLE_MACRO
        except PARSE_ERRORS:
            n = set()
        if n:
            sig.append(("high", "macro_vba", ",".join(sorted(n))))
    elif kind == "pdf":
        cnt = {}
        for m in PDF_KW.finditer(b):  # shortcut: no /J#61vaScript name-escape decoding; upgrade if evasion shows up
            cnt[m.group(1).decode()] = cnt.get(m.group(1).decode(), 0) + 1
        sig += [("high" if k in PDF_HIGH else "medium", "pdf_" + k.lower(), f"count={v}") for k, v in sorted(cnt.items())]
    sig.sort(key=lambda s: (SEV[s[0]], s[1]))
    return {"ok": True, "kind": kind or "unknown", "verdict": verdict(sig), "signals": [list(s) for s in sig[:100]]}


class Html(HTMLParser):
    def __init__(self, host: str):
        super().__init__()
        self.host, self.pw, self.fx, self.mr, self.fr = host, 0, 0, 0, 0

    def foreign(self, act: str) -> bool:
        try:
            u = urlsplit(act)
            return u.scheme not in ("", "http", "https") or bool(u.netloc and (u.hostname or "").lower() != self.host)
        except ValueError:
            return True

    def handle_starttag(self, tag, attrs):
        a = {k: (v or "") for k, v in attrs}
        if tag == "input" and a.get("type", "").strip().lower() == "password":
            self.pw += 1
        elif tag == "form" and self.foreign(a.get("action", "").strip()):
            self.fx += 1
        elif tag == "meta" and a.get("http-equiv", "").strip().lower() == "refresh":
            self.mr += 1
        elif tag == "iframe":
            self.fr += 1


def html_signals(x: dict) -> dict:
    try:
        b = read_file(x["root"], x["rel"], 1 << 20)
    except OSError:
        return {"ok": False, "error": "not_found"}
    s = txt(b)
    p = Html(str(x.get("host") or "").lower().rstrip("."))
    p.feed(s)
    p.close()
    low = s.lower()
    obf = {k: len(re.findall(r"\b%s\s*\(" % k, low)) for k in ("eval", "atob", "unescape")}
    counts = {"password_inputs": p.pw, "external_form_actions": p.fx, "meta_refresh": p.mr, "iframes": p.fr, **obf}
    sig = []
    if p.pw and p.fx:
        sig.append(("high", "credential_form_external", f"password={p.pw} external_actions={p.fx}"))
    elif p.fx:
        sig.append(("medium", "form_external_action", f"count={p.fx}"))
    elif p.pw:
        sig.append(("low", "password_input", f"count={p.pw}"))
    if p.mr:
        sig.append(("medium", "meta_refresh", f"count={p.mr}"))
    if sum(1 for v in obf.values() if v) >= 2:
        sig.append(("medium", "obfuscated_script", ",".join(f"{k}={v}" for k, v in obf.items() if v)))
    elif any(obf.values()):
        sig.append(("low", "script_" + next(k for k, v in obf.items() if v), "count=%d" % sum(obf.values())))
    if p.fr:
        sig.append(("low", "iframe", f"count={p.fr}"))
    sig.sort(key=lambda t: (SEV[t[0]], t[1]))
    return {"ok": True, "verdict": verdict(sig), "signals": [list(t) for t in sig], "counts": counts}


def dns(x: dict) -> dict:
    """Google DoH JSON -> {status, answers:[{type, data}]}; data is escaped and capped, TXT chunks joined."""
    try:
        j = json.loads(read_file(x["root"], x["rel"], 256 << 10))
    except OSError:
        return {"ok": False, "error": "not_found"}
    ans = j.get("Answer") or [] if isinstance(j, dict) else None
    if not isinstance(ans, list) or type(j.get("Status")) is not int:
        raise Refuse("bad_response")
    out = []
    for a in ans[:50]:
        if not isinstance(a, dict) or type(a.get("type")) is not int or not isinstance(a.get("data"), str):
            continue
        d = a["data"]
        if d.startswith('"'):
            d = "".join(re.findall(r'"((?:[^"\\]|\\.)*)"', d))
        out.append({"type": a["type"], "data": esc(d[:512])})
    return {"ok": True, "status": j["Status"], "answers": out}


def rdap(x: dict) -> dict:
    """RDAP JSON -> registration date only (nothing else leaves the child)."""
    try:
        j = json.loads(read_file(x["root"], x["rel"], 256 << 10))
    except OSError:
        return {"ok": False, "error": "not_found"}
    if not isinstance(j, dict):
        raise Refuse("bad_response")
    for e in j.get("events") if isinstance(j.get("events"), list) else []:
        if isinstance(e, dict) and e.get("eventAction") == "registration" and isinstance(e.get("eventDate"), str):
            m = re.match(r"(\d{4})-(\d{2})-(\d{2})", e["eventDate"])
            try:
                d = datetime.date(*map(int, m.groups())) if m else None
            except ValueError:
                d = None
            if d:
                return {"ok": True, "registered": d.isoformat(), "age_days": max((datetime.datetime.now(datetime.timezone.utc).date() - d).days, 0)}
    return {"ok": True, "registered": None, "age_days": None}


# ---- security_code kinds (TASK-062-S3): secrets walk and lock parsing. Output never holds file text.
SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__"}
MAX_FILES, MAX_FILE, MAX_SCAN, MAX_FINDINGS, MAX_DEPS, MAX_LINE = 5000, 1 << 20, 50 << 20, 200, 2000, 4000
LOCKS = {"poetry.lock", "uv.lock", "Pipfile.lock", "package-lock.json"}
UNSUPPORTED = {"yarn.lock", "pnpm-lock.yaml", "Cargo.lock", "go.sum", "Gemfile.lock", "composer.lock"}
NAME_RE = re.compile(r"^[A-Za-z0-9@][A-Za-z0-9._/@-]{0,213}$")
VER_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z.+!_~-]{0,63}$")
REQ_RE = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]]*\])?\s*==\s*([0-9A-Za-z][0-9A-Za-z.+!_-]*)")


def _rules():
    import importlib.util
    sp = importlib.util.spec_from_file_location("sec_rules", os.path.join(os.path.dirname(os.path.abspath(__file__)), "rules.py"))
    m = importlib.util.module_from_spec(sp)
    sp.loader.exec_module(m)
    return m


def _start(x: dict) -> str:
    rel = x.get("rel") or ""
    if rel and bad_path(rel):
        raise Refuse("bad_path")
    return rel


def walk(root: str, rel: str):
    """Sorted (relpath, size) of regular files under root/rel; no symlink followed, SKIP_DIRS pruned, <= MAX_FILES."""
    out, stack = [], [rel]
    while stack and len(out) < MAX_FILES:
        d = stack.pop()
        try:
            ents = sorted(os.scandir(os.path.join(root, d) if d else root), key=lambda e: e.name)
        except OSError:
            continue
        for e in ents:
            r = f"{d}/{e.name}" if d else e.name
            try:
                if e.is_symlink():
                    continue
                if e.is_dir(follow_symlinks=False):
                    if e.name not in SKIP_DIRS:
                        stack.append(r)
                elif e.is_file(follow_symlinks=False) and len(out) < MAX_FILES:
                    out.append((r, e.stat(follow_symlinks=False).st_size))
            except OSError:
                continue
    return sorted(out)


def secrets(x: dict) -> dict:
    """Rule names with relpath:line. The matched text, its length and any hash never leave this process (R-S3)."""
    hits, root, total, seen, n, found = _rules().hits, x["root"], 0, set(), 0, []
    for rel, size in walk(root, _start(x)):
        if size > MAX_FILE or total + size > MAX_SCAN:
            continue
        try:
            b = read_file(root, rel, MAX_FILE)
        except (OSError, Refuse):
            continue
        total += len(b)
        if b"\0" in b[:8000]:
            continue
        n += 1
        for i, ln in enumerate(b.decode("utf-8", "replace").split("\n"), 1):
            for rule in hits(ln[:MAX_LINE]):
                if (rel, i, rule) not in seen:
                    seen.add((rel, i, rule))
                    found.append([esc(rel), i, rule])
    return {"ok": True, "findings": found[:MAX_FINDINGS], "total": len(found), "files": n}


def _pkgs(name: str, b: bytes):
    """-> (ecosystem, [(name, version)]) or None (unsupported shape)."""
    if name.startswith("requirements"):
        out = []
        for ln in b.decode("utf-8", "replace").splitlines():
            m = REQ_RE.match(ln.strip())
            if m:
                out.append((m.group(1), m.group(2)))
        return "PyPI", out
    if name in ("poetry.lock", "uv.lock"):
        j = tomllib.loads(b.decode("utf-8", "replace"))
        return "PyPI", [(p.get("name"), p.get("version")) for p in j.get("package", []) if isinstance(p, dict)]
    j = json.loads(b)
    if name == "Pipfile.lock":
        return "PyPI", [(k, str(v.get("version", "")).lstrip("=")) for sec in ("default", "develop") for k, v in (j.get(sec) or {}).items()
                        if isinstance(v, dict)]
    if j.get("lockfileVersion") not in (2, 3):
        return None
    return "npm", [(k.rsplit("node_modules/", 1)[-1], v.get("version")) for k, v in (j.get("packages") or {}).items()
                   if k and isinstance(v, dict) and not v.get("link")]


def locks(x: dict) -> dict:
    deps, unsup, seen, root = [], [], set(), x["root"]
    for rel, size in walk(root, _start(x)):
        name = rel.rsplit("/", 1)[-1]
        if name in UNSUPPORTED:
            unsup.append(esc(rel))
        elif name in LOCKS or (name.startswith("requirements") and name.endswith(".txt")):
            try:
                r = _pkgs(name, read_file(root, rel, 8 << 20))
            except (OSError, Refuse, ValueError, AttributeError, TypeError):  # tomllib/json errors are ValueError
                r = None
            if r is None:
                unsup.append(esc(rel))
                continue
            for n, v in r[1]:
                if isinstance(n, str) and isinstance(v, str) and NAME_RE.match(n) and VER_RE.match(v) and (r[0], n, v) not in seen:
                    seen.add((r[0], n, v))
                    deps.append([r[0], n, v])
    return {"ok": True, "deps": deps[:MAX_DEPS], "total": len(deps), "unsupported": unsup[:20]}


KINDS = {"file_signals": file_signals, "html_signals": html_signals, "dns": dns, "rdap": rdap,
         "secrets": secrets, "locks": locks}

if __name__ == "__main__":
    try:
        req = json.loads(sys.stdin.readline())
        res = KINDS[req["kind"]](req["extra"])
    except Refuse as e:
        res = {"ok": False, "error": e.token}
    except MemoryError:
        res = {"ok": False, "error": "zip_bomb"}
    except Exception:
        res = {"ok": False, "error": "parse_failed"}
    sys.stdout.write(json.dumps(res) + "\n")
