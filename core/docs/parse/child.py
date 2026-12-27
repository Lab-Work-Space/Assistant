"""Document parse child (TASK-100 spec 5.3), stdlib only. Run as `python -I -S -B child.py` in the sandbox, no network.
stdin: one JSON line {"kind": page|file|owasp|claude, "extra": {root, work, url, content_type, charset, name, vendor}}.
Writes work/pkg.jsonl.gz (one {"k","u","t","b"} line per page); the last stdout line holds counts or a fixed error token."""
import gzip
import io
import json
import os
import re
import sys
import tarfile
from collections import deque
from html.parser import HTMLParser

MB = 1 << 20
FILE_BYTES, PDF_BYTES, PDF_PAGES = 25 * MB, 20 * MB, 1000
TAR_BYTES, TAR_MEMBERS, SHEET_BYTES, SHEETS = 64 * MB, 20_000, 2 * MB, (80, 500)
CLAUDE_PAGES, CLAUDE_TEXT, TEXT_BYTES = (300, 3000), 40 * MB, 25 * MB
SHEET = re.compile(r"[^/]+/cheatsheets/([A-Za-z0-9_.-]{1,120})\.md")
CLAUDE_URL = re.compile(r"url: (https://platform\.claude\.com/docs/([a-z-]{2,10})/([^\s|]{1,300}))\s*")
LEFT_OUT = ("api/beta", "api/compliance", "api/organization")  # D7: API reference per SDK
DROP = frozenset("script style nav header footer aside form svg template noscript".split())
BLOCK = frozenset("p div section table tr ul ol blockquote br hr dl dt dd figure".split())


class Fail(Exception):
    pass


class Html(HTMLParser):
    """Text of a page: h1-h6 become `#` headings, pre a fence, li `- `. Hidden text stays: a Founder can read all of it."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.all, self.main, self.title, self.drop = [], [], [], []
        self.in_main = self.in_title = 0
        self.pre = None

    def put(self, s):
        self.all.append(s)
        if self.in_main:
            self.main.append(s)

    def handle_starttag(self, tag, attrs):
        if tag in DROP:
            self.drop.append(tag)
        elif tag == "title":
            self.in_title += 1
        elif self.drop:
            return
        elif tag in ("main", "article"):
            self.in_main += 1
        elif self.pre is not None:
            if tag == "br":
                self.pre.append("\n")
        elif tag == "pre":
            self.pre = []
        elif len(tag) == 2 and tag[0] == "h" and tag[1] in "123456":
            self.put("\n\n" + "#" * int(tag[1]) + " ")
        elif tag == "li":
            self.put("\n- ")
        elif tag in BLOCK:
            self.put("\n\n")
        elif tag in ("td", "th"):
            self.put(" ")

    def handle_startendtag(self, tag, attrs):
        if tag not in DROP:  # <svg/> opens nothing
            self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        if tag in DROP:
            if tag in self.drop:
                del self.drop[len(self.drop) - 1 - self.drop[::-1].index(tag):]
        elif tag == "title":
            self.in_title = 0
        elif self.drop:
            return
        elif tag in ("main", "article"):
            self.in_main = max(0, self.in_main - 1)
        elif tag == "pre":
            self.end_pre()
        elif self.pre is None and (tag in BLOCK or re.fullmatch("h[1-6]", tag)):
            self.put("\n\n")

    def end_pre(self):
        if self.pre is not None:
            code = "".join(self.pre).strip("\n")
            fence = "`" * max([3] + [len(m) + 1 for m in re.findall("`{3,}", code)])
            self.pre = None
            self.put(f"\n\n{fence}\n{code}\n{fence}\n\n")

    def handle_data(self, data):
        if self.in_title:
            self.title.append(data)
        elif self.drop:
            return
        elif self.pre is not None:
            self.pre.append(data)
        else:
            self.put(re.sub(r"\s+", " ", data))


def html_text(s: str) -> tuple[str, str]:
    p = Html()
    p.feed(s)
    p.close()
    p.end_pre()
    text = "".join(p.main if "".join(p.main).strip() else p.all)
    lines, fence = [], ""
    for line in text.split("\n"):
        m = re.match("`{3,}", line)
        if m and (not fence or line == fence):
            fence = "" if fence else m.group(0)
            lines.append(line)
        elif fence:
            lines.append(line)
        elif line.strip() or (lines and lines[-1]):
            lines.append(line.strip())
    return "".join(p.title).strip(), "\n".join(lines).strip()


def pdf_text(data: bytes, vendor: str) -> tuple[str, str]:
    if len(data) > PDF_BYTES:
        raise Fail("too_large")
    sys.path.insert(0, vendor)
    try:
        from pypdf import PdfReader
        from pypdf import _configuration as cfg
        # as tools/analysis/PDF (G063-04): no jbig2dec subprocess, bounded Flate output
        cfg.overwrite_configuration(jbig2dec_binary=None, zlib_maximum_output_length=64 * MB + 1)
        r = PdfReader(io.BytesIO(data), strict=False)
        if r.is_encrypted:
            try:
                ok = r.decrypt("") != 0
            except Exception:
                ok = False
            if not ok:
                raise Fail("pdf_encrypted")
        if len(r.pages) > PDF_PAGES:
            raise Fail("too_large")
        out, size = [], 0
        for i, page in enumerate(r.pages):
            t = (page.extract_text() or "").strip()
            if t:
                # a text line that looks like a heading would open a section of its own
                out.append(f"# Page {i + 1}\n\n" + re.sub(r"(?m)^(#|```|~~~)", r" \1", t))
                size += len(t)
                if size > TEXT_BYTES:
                    raise Fail("too_large")
        try:
            title = str(r.metadata.title or "") if r.metadata else ""
        except Exception:
            title = ""
    except Fail:
        raise
    except Exception:
        raise Fail("pdf_invalid") from None
    return title, "\n\n".join(out)


def single(x: dict, body):
    data = body.read(FILE_BYTES + 1)
    if len(data) > FILE_BYTES:
        raise Fail("too_large")
    ctype = (x.get("content_type") or "").split(";")[0].strip().lower()
    ext = os.path.splitext(x.get("name") or "")[1].lower()
    start = data[:512].lstrip().lower()
    upload = x.get("upload")  # an upload is read by its bytes alone: parsed again from the stored original it must give the same text
    if start.startswith(b"%pdf-") or ctype == "application/pdf":
        title, text = pdf_text(data, x["vendor"])
    else:
        # zip (Office), OLE, images: by magic and by the NUL byte; other declared types by name
        if (ctype and not ctype.startswith("text/") and ctype not in ("application/xhtml+xml", "application/markdown", "application/octet-stream")) \
                or data.startswith((b"PK\x03\x04", b"\xd0\xcf\x11\xe0", b"GIF8", b"\xff\xd8\xff")) or b"\0" in data:
            raise Fail("unsupported_type")
        head = re.sub(rb"<!--.*?-->", b"", data[:4096], flags=re.S).lstrip().lower()
        is_html = head.startswith((b"<!doctype html", b"<html", b"<head", b"<body")) \
            or not upload and (ctype in ("text/html", "application/xhtml+xml") or ext in (".html", ".htm"))
        charset = None if upload else x.get("charset")
        if not charset and is_html:
            m = re.search(rb"<meta[^>]{0,200}?charset=[\"']?([A-Za-z0-9_-]{2,30})", data[:4096], re.I)
            charset = m.group(1).decode() if m else None
        try:
            s = data.decode(charset or "utf-8-sig", "strict" if upload and not charset else "replace")
        except UnicodeDecodeError:
            raise Fail("unsupported_type") from None
        except (LookupError, ValueError):
            s = data.decode("utf-8", "replace")
        s = s.lstrip("\ufeff")
        if is_html:
            title, text = html_text(s)
        else:
            m = re.search(r"(?m)^# +(\S.*)$", s)
            title, text = (m.group(1).strip() if m else ""), s
    if not text.strip():
        raise Fail("no_text")
    if len(text.encode("utf-8", "replace")) > TEXT_BYTES:
        raise Fail("too_large")
    yield "1", x.get("url"), title, text


class Capped:
    """Below tarfile: counts every unpacked byte, headers included (G1T100-06)."""

    def __init__(self, f):
        self.f, self.n = f, 0

    def read(self, n=-1):
        b = self.f.read(n if 0 <= n <= MB else MB)
        self.n += len(b)
        if self.n > TAR_BYTES:
            raise Fail("too_large")
        return b


def owasp(x: dict, body):
    """Nothing is extracted: member text goes into the package, no archive path touches the disk."""
    if body.peek(2)[:2] != b"\x1f\x8b":
        raise Fail("format_changed")
    seen, size, members = set(), 0, 0
    with tarfile.open(fileobj=Capped(gzip.GzipFile(fileobj=body)), mode="r|") as tar:
        for m in tar:
            members += 1
            if members > TAR_MEMBERS:
                raise Fail("too_large")
            name = SHEET.fullmatch(m.name)
            if not m.isreg() or not name or name.group(1) in seen:
                continue
            if m.size > SHEET_BYTES:
                raise Fail("too_large")
            text = tar.extractfile(m).read().decode("utf-8", "replace")
            seen.add(name.group(1))
            size += len(text.encode())
            if len(seen) > SHEETS[1] or size > TEXT_BYTES:
                raise Fail("too_large")
            t = re.search(r"(?m)^# +(\S.*)$", text)
            key = name.group(1)
            yield key, f"https://cheatsheetseries.owasp.org/cheatsheets/{key}.html", t.group(1).strip() if t else key, text
    if len(seen) < SHEETS[0]:
        raise Fail("format_changed")


def claude(x: dict, body):
    win, page, seen, size = deque(), None, set(), 0

    def line():
        b = body.readline(MB)
        return b.decode("utf-8", "replace").rstrip("\r\n") if b else None

    def done():
        nonlocal size
        if page is None:
            return None
        key, url, title, lines = page
        while lines and (not lines[-1].strip() or lines[-1].lstrip().startswith("#")):  # loose navigation headings
            lines.pop()
        text = "\n".join(lines).strip("\n")
        if not text.strip():
            return None
        size += len(text.encode())
        if len(seen) > CLAUDE_PAGES[1] or size > CLAUDE_TEXT:
            raise Fail("too_large")
        return key, url, title, text

    while True:
        while len(win) < 5 and (s := line()) is not None:
            win.append(s)
        if not win:
            break
        hit = None
        if len(win) > 2 and win[0] == "---" and win[1].startswith("title:"):
            hit = next(((i, m) for i in range(2, len(win)) if (m := CLAUDE_URL.fullmatch(win[i]))), None)
        if hit is None:
            s = win.popleft()
            if page is not None:
                page[3].append(s)
            continue
        if row := done():
            yield row
        i, m = hit
        title = win[1][6:].strip().strip("\"'")
        for _ in range(i + 1):
            win.popleft()
        for _ in range(10):  # the rest of the front matter (a description can take lines)
            s = win.popleft() if win else line()
            if s is None or s == "---":
                break
        url, lang, path = m.groups()
        page = None
        if lang == "en" and path not in seen and not any(path == p or path.startswith(p + "/") for p in LEFT_OUT):
            seen.add(path)
            page = (path, url, title, [])
    if row := done():
        yield row
    if len(seen) < CLAUDE_PAGES[0]:
        raise Fail("format_changed")


def run(kind: str, x: dict) -> dict:
    pages = chars = 0
    with open(os.path.join(x["root"], "body"), "rb") as body, \
            gzip.open(os.path.join(x["work"], "pkg.jsonl.gz"), "xb", compresslevel=6) as out:
        for k, u, t, b in {"owasp": owasp, "claude": claude}.get(kind, single)({**x, "upload": kind == "file"}, body):
            out.write((json.dumps({"k": k, "u": u, "t": t[:300], "b": b}, ensure_ascii=False) + "\n").encode("utf-8", "replace"))
            pages += 1
            chars += len(b)
    return {"ok": True, "pages": pages, "chars": chars}


def main():
    try:
        req = json.loads(sys.stdin.readline())
        r = run(req["kind"], req["extra"])
    except Fail as e:
        r = {"ok": False, "error": str(e)}
    except Exception:
        r = {"ok": False, "error": "parse_failed"}
    print(json.dumps(r))


if __name__ == "__main__":
    main()
