"""Pure page splitter (TASK-100 spec 6, G1T100-08/14). Same input gives the same ids, parts and hashes."""
import hashlib
import re
import unicodedata
from typing import NamedTuple

from core.docs.embed import doc_text
from core.tools_builtin.service import ToolErr, clean_text, printable

PART_CHARS, PART_BYTES = 2500, 7000
# G2T100-01: a document past these stops early. A part repeats its title and heading, so the text built can be far
# longer than the file.
PARTS_CAP, BUILT_CAP = 100_000, 64 << 20
_BLOCK = 16 << 10  # masking works block by block: a secret pattern is quadratic on very long hostile text
_BLANKS = re.compile(r"\n\s*\n")
_HEADING = re.compile(r"(#{1,6}) +(\S.*)")
_FENCE = re.compile(r"\s*(`{3,}|~{3,})(.*)")


class Part(NamedTuple):
    page: str  # 12 hex of the page key
    sec: str   # 12 hex of page key, heading path, occurrence
    n: int     # part number inside the section
    title: str
    head: str  # "H1 > H2", the section's own heading included
    body: str
    hash: bytes  # sha256 of the exact vector text


def _cut(s: str, chars: int, size: int) -> str:
    """At most `chars` characters and `size` UTF-8 bytes, never half a character."""
    return s[:chars].encode("utf-8", "replace")[:size].decode("utf-8", "ignore")


def one_line(s: str) -> str:
    """G1T100-08: a title, heading or address cannot add a line or a column to a search result."""
    s = "".join(" " if c.isspace() else c for c in str(s) if c.isspace() or unicodedata.category(c) not in ("Cc", "Cf", "Cs"))
    return " ".join(s.replace("|", "/").split())


def clean(text: str) -> str:
    """G1T100-14: `clean_text` over blocks that end at a line end, never inside a private key. Runs of blank lines become one:
    mask_secrets takes 50 s on 64 KiB of them. Use this, not `clean_text`, on whole documents."""
    text = _BLANKS.sub("\n\n", printable(text.replace("\r\n", "\n").replace("\r", "\n")))  # controls go first: they hide runs
    out, i = [], 0
    while i < len(text):
        j = i + _BLOCK
        if j < len(text):
            j = text.rfind("\n", i, j) + 1 or j
            key = text.rfind("-----BEGIN", i, j)
            if key > i and text.find("-----END", key, j) < 0:
                j = key
        out.append(clean_text(text[i:j]))
        i = j
    return "".join(out)


def _fence(line: str, opened: str) -> str:
    """The fence that is open after `line`; `opened` is the opening line of the one that was open before it, or ""."""
    m = _FENCE.fullmatch(line)
    if not m:
        return opened
    mark, rest = m.groups()
    if not opened:
        return "" if mark[0] == "`" and "`" in rest else line.strip()[:40]
    o = _FENCE.fullmatch(opened).group(1)
    return "" if mark[0] == o[0] and len(mark) >= len(o) and not rest.strip() else opened


def _sections(text: str):
    """-> (heading path, lines). Headings inside a code fence are code."""
    path, lines, opened = [], [], ""
    for line in text.split("\n"):  # not splitlines(): U+2028 and friends must not forge a heading
        m = None if opened else _HEADING.fullmatch(line)
        if not m:
            opened = _fence(line, opened)
            lines.append(line)
            continue
        yield [h for _, h in path], lines
        level = len(m.group(1))
        path = [p for p in path if p[0] < level] + [(level, one_line(re.sub(r"\s#+\s*$", "", m.group(2)[:300])) or "-")]
        lines = []
    yield [h for _, h in path], lines


def _pieces(body: str):
    """Cut one section at the last blank line, else the last line end, else the limit; a cut fence is closed and reopened."""
    pos, opened = 0, ""
    while pos < len(body):
        lead = opened + "\n" if opened else ""
        rest = lead + body[pos:pos + PART_CHARS + 1]
        if len(rest) <= PART_CHARS and len(rest.encode("utf-8", "replace")) <= PART_BYTES:
            yield rest
            return
        room = len(_cut(rest, PART_CHARS - 44, PART_BYTES - 44))  # 44: the closing fence line we may add
        cut = rest.rfind("\n\n", len(lead) + 1, room)
        if cut < 0:
            cut = rest.rfind("\n", len(lead) + 1, room)
        cut, skip = (room, 0) if cut < 0 else (cut, 1)
        piece = rest[:cut]
        for line in piece[len(lead):].split("\n"):
            opened = _fence(line, opened)
        pos += cut - len(lead) + skip
        yield piece + "\n" + _FENCE.fullmatch(opened).group(1)[:40] if opened else piece


def split_page(key: str, title: str, text: str, limit: int | None = None) -> list[Part]:
    """Parts of one page, in page order. Blocking and CPU bound: call it in a thread for large pages.
    `limit`: characters of title, heading and body that may still be built (else BUILT_CAP)."""
    left = BUILT_CAP if limit is None else limit
    title = _cut(one_line(clean_text(title)), 120, 200)
    page = hashlib.sha256(key.encode("utf-8", "replace")).hexdigest()[:12]
    seen: dict[str, int] = {}
    out = []
    for i, (path, lines) in enumerate(_sections(clean(text))):
        head = _cut(" > ".join(path) or title, 300, 700)  # before it is a key: each section would keep its own copy
        if max(i, len(out)) > PARTS_CAP:  # sections count too: empty ones make no part, and each costs time
            raise ToolErr("too_many_parts")
        k = seen[head] = seen.get(head, -1) + 1
        sec = hashlib.sha256(f"{key}\0{head}\0{k}".encode("utf-8", "replace")).hexdigest()[:12]
        n = 0
        for piece in _pieces("\n".join(lines).strip("\n")):
            body = clean_text(piece).strip("\n")  # once more: the cut adds fence lines and can bare a new word start
            while body.strip():  # masking can lengthen a text ("Bearer x"), and the index takes 2,500 at most
                b = _cut(body, PART_CHARS, PART_BYTES)
                out.append(Part(page, sec, n, title, head, b, hashlib.sha256(doc_text(title, head, b).encode()).digest()))
                body, n = body[len(b):], n + 1
                left -= len(title) + len(head) + len(b)
                if left < 0:
                    raise ToolErr("too_large")
    return out
