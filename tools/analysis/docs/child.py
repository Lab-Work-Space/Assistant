"""analysis_docs parse child (TASK-061 wave 4, spec 3.5.3). Run as `python -I -S -B child.py` in the sandbox.
stdin: one JSON line {"kind": "docs", "input": "", "extra": {root, rel, want}}; last stdout line: JSON {"ok", "text", "format"} or
{"ok": false, "error": <token>}. Stdlib only; nothing is extracted to disk; no exception text leaves this process."""
import io
import json
import os
import re
import stat
import sys
import xml.etree.ElementTree as ET
import zipfile
import zlib
from xml.parsers import expat

MAX_BYTES, MAX_ENTRIES = 20 << 20, 5000
PER_MEMBER, TOTAL, RATIO, RATIO_MIN = 32 << 20, 128 << 20, 200, 256 << 10
MAX_ROWS, MAX_COLS = 2000, 50
SHEET = re.compile(r"^xl/worksheets/sheet([0-9]{1,2})\.xml$")
SLIDE = re.compile(r"^ppt/slides/slide([0-9]{1,3})\.xml$")


class Refuse(Exception):
    def __init__(self, token):
        super().__init__(token)
        self.token = token


def read_file(root: str, rel: str) -> bytes:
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
        b = f.read(MAX_BYTES + 1)
    if len(b) > MAX_BYTES:
        raise Refuse("too_large")
    return b


# ---- zip and xml guards
class Zip:
    def __init__(self, data: bytes):
        self.zf = zipfile.ZipFile(io.BytesIO(data))
        infos = self.zf.infolist()
        if len(infos) > MAX_ENTRIES:
            raise Refuse("zip_bomb")
        names = [i.filename for i in infos]
        if len(set(names)) != len(names) or any(stat.S_ISLNK(i.external_attr >> 16) for i in infos):
            raise Refuse("doc_invalid")  # ambiguous duplicates, symlink members
        self.names, self.total = set(names), 0

    def read(self, name: str, cap: int = PER_MEMBER) -> bytes:
        info, n, out = self.zf.getinfo(name), 0, []
        with self.zf.open(info) as f:
            while True:
                c = f.read(1 << 16)  # real bytes, ZipInfo.file_size can lie
                if not c:
                    break
                n += len(c)
                self.total += len(c)
                if n > cap or self.total > TOTAL or (n > RATIO_MIN and n / max(info.compress_size, 1) > RATIO):
                    raise Refuse("zip_bomb")
                out.append(c)
        return b"".join(out)


def _deny(*a):
    raise Refuse("xml_dtd_refused")


def xml(data: bytes) -> ET.Element:
    """Expat refuses every DTD, entity declaration, UTF-16/32 and NUL; raw-byte check is a second layer."""
    if data[:2] in (b"\xff\xfe", b"\xfe\xff") or data[:4] in (b"\x00\x00\xfe\xff", b"\xff\xfe\x00\x00") or b"\x00" in data:
        raise Refuse("xml_dtd_refused")
    up = data.upper()
    if b"<!DOCTYPE" in up or b"<!ENTITY" in up:
        raise Refuse("xml_dtd_refused")
    # ET.XMLParser (C) hides its expat object, so drive pyexpat directly and build the tree with ET.TreeBuilder
    tb, p = ET.TreeBuilder(), expat.ParserCreate(namespace_separator="}")
    q = lambda t: "{" + t if "}" in t else t  # "uri}local" -> "{uri}local"
    p.StartElementHandler = lambda t, a: tb.start(q(t), {q(k): v for k, v in a.items()})
    p.EndElementHandler = lambda t: tb.end(q(t))
    p.CharacterDataHandler = tb.data
    p.buffer_text = True
    p.StartDoctypeDeclHandler = p.EntityDeclHandler = p.UnparsedEntityDeclHandler = p.ExternalEntityRefHandler = _deny
    p.Parse(data, True)
    return tb.close()


def ln(el) -> str:
    return el.tag.rsplit("}", 1)[-1] if isinstance(el.tag, str) else ""


def flat(s: str) -> str:
    return re.sub(r"[\t\r\n]+", " ", s).strip()


class Out:
    def __init__(self, want):
        self.parts, self.n, self.want = [], 0, want

    def add(self, s: str):
        self.parts.append(s)
        self.n += len(s) + 1

    @property
    def full(self):
        return self.n >= self.want

    def text(self):
        return "\n".join(self.parts)


# ---- formats
def w_text(el) -> str:  # docx paragraph
    r = []
    for x in el.iter():
        n = ln(x)
        r.append(x.text or "" if n == "t" else "\t" if n == "tab" else "\n" if n == "br" else "")
    return "".join(r)


def docx(z: Zip, o: Out):
    def walk(el):
        for c in el:
            if o.full:
                return
            n = ln(c)
            if n == "p":
                o.add(w_text(c))
            elif n == "tbl":
                for tr in c.iter():
                    if ln(tr) == "tr":
                        o.add("\t".join(flat(w_text(tc)) for tc in tr if ln(tc) == "tc"))
            else:
                walk(c)
    walk(xml(z.read("word/document.xml")))


def xlsx(z: Zip, o: Out):
    shared = []
    if "xl/sharedStrings.xml" in z.names:
        for si in xml(z.read("xl/sharedStrings.xml")):
            shared.append("".join(t.text or "" for t in si.iter() if ln(t) == "t"))
    names = [s.get("name", "") for s in xml(z.read("xl/workbook.xml")).iter() if ln(s) == "sheet"]
    sheets = sorted((int(m.group(1)), n) for n in z.names if (m := SHEET.match(n)) and 1 <= int(m.group(1)) <= 20)
    for i, (num, member) in enumerate(sheets):
        if o.full:
            break
        # shortcut: sheet name by order (workbook.xml.rels is not read); upgrade if files and order ever diverge
        o.add(f"--- sheet: {names[num - 1] if num <= len(names) else 'sheet' + str(num)} ---")
        rows = 0
        for row in xml(z.read(member)).iter():
            if ln(row) != "row":
                continue
            if rows >= MAX_ROWS or o.full:
                break
            rows += 1
            cells, col = [], 0
            for c in row:
                if ln(c) != "c":
                    continue
                m = re.match(r"[A-Z]+", c.get("r", ""))
                if m:
                    col = 0
                    for ch in m.group():
                        col = col * 26 + ord(ch) - 64
                    col -= 1
                if col >= MAX_COLS:
                    break
                t = c.get("t")
                v = next((x for x in c if ln(x) == "v"), None)
                if t == "inlineStr":
                    val = "".join(x.text or "" for x in c.iter() if ln(x) == "t")
                elif v is None or v.text is None:
                    val = ""
                elif t == "s":
                    val = shared[int(v.text)] if v.text.isdigit() and int(v.text) < len(shared) else ""
                else:
                    val = v.text
                cells += [""] * (col - len(cells)) + [flat(val)]
                col += 1
            o.add("\t".join(cells))


def pptx(z: Zip, o: Out):
    for num, member in sorted((int(m.group(1)), n) for n in z.names if (m := SLIDE.match(n)) and 1 <= int(m.group(1)) <= 300):
        if o.full:
            break
        o.add(f"--- slide {num} ---")
        for p in xml(z.read(member)).iter():
            if ln(p) == "p":
                o.add("".join(t.text or "" for t in p.iter() if ln(t) == "t"))


def odf_text(el) -> str:
    r = [el.text or ""]
    for c in el:
        n = ln(c)
        r.append(" " * min(int(c.get("{urn:oasis:names:tc:opendocument:xmlns:text:1.0}c", "1") or 1), 1000) if n == "s"
                 else "\t" if n == "tab" else "\n" if n == "line-break" else odf_text(c))
        r.append(c.tail or "")
    return "".join(r)


def odf(z: Zip, o: Out):
    def walk(el):
        for c in el:
            if o.full:
                return
            n = ln(c)
            if n in ("p", "h"):
                o.add(odf_text(c))
            elif n == "table":
                rows = 0
                for tr in c.iter():
                    if ln(tr) == "table-row" and rows < MAX_ROWS:
                        rows += 1
                        o.add("\t".join([flat(" ".join(odf_text(p) for p in tc.iter() if ln(p) in ("p", "h")))
                                         for tc in tr if ln(tc) == "table-cell"][:MAX_COLS]))
            else:
                walk(c)
    walk(xml(z.read("content.xml")))


def text_file(b: bytes) -> str:
    try:
        if b[:2] in (b"\xff\xfe", b"\xfe\xff"):
            s = b.decode("utf-16")  # BOM selects the byte order
        elif b"\x00" in b[:8192]:
            raise Refuse("unsupported_type")
        else:
            s = b.decode("utf-8-sig")
    except UnicodeError:
        raise Refuse("unsupported_type") from None
    if "\x00" in s:
        raise Refuse("unsupported_type")
    return s


def work(x: dict) -> dict:
    want = int(x["want"])
    try:
        b = read_file(x["root"], x["rel"])
    except OSError:
        return {"ok": False, "error": "not_found"}
    if b[:4] == b"\xd0\xcf\x11\xe0":
        return {"ok": False, "error": "unsupported_type:legacy_office"}
    o = Out(want)
    if b[:4] == b"PK\x03\x04":
        z = Zip(b)
        if "word/document.xml" in z.names:
            fmt, f = "docx", docx
        elif "xl/workbook.xml" in z.names:
            fmt, f = "xlsx", xlsx
        elif "ppt/presentation.xml" in z.names:
            fmt, f = "pptx", pptx
        elif "mimetype" in z.names and z.zf.getinfo("mimetype").file_size <= 100 and z.read("mimetype", 101).startswith(
                b"application/vnd.oasis.opendocument."):
            fmt, f = "odf", odf
        else:
            return {"ok": False, "error": "unsupported_type"}
        f(z, o)
        s = o.text()
    else:
        fmt, s = "text", text_file(b)
    return {"ok": True, "text": s[:want], "format": fmt}


if __name__ == "__main__":
    try:
        res = work(json.loads(sys.stdin.readline())["extra"])
    except Refuse as e:
        res = {"ok": False, "error": e.token}
    except (zipfile.BadZipFile, ET.ParseError, expat.ExpatError, zlib.error, NotImplementedError, RuntimeError, EOFError, UnicodeError):
        res = {"ok": False, "error": "doc_invalid"}
    except Exception:
        res = {"ok": False, "error": "parse_failed"}
    sys.stdout.write(json.dumps(res) + "\n")
