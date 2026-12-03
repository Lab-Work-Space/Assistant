"""file_library template child (TASK-083, spec 3.8, G1T083-09/10). Run as `python -I -S -B child.py` in the no-network sandbox.
stdin: one JSON line {"kind": "tpl_fields"|"tpl_fill", "input": "", "extra": {root, rel, fmt, values, allow_missing, work}}.
Last stdout line: {"ok": true, "fields": [...], "invalid": n} | {"ok": true, "missing": [...], "filled": k, "unused": u} |
{"ok": false, "error": "template_invalid"|"template_too_large"}. Stdlib only; no exception text leaves this process."""
import bisect
import html
import json
import os
import re
import sys
import unicodedata
import zipfile
from urllib.parse import urlsplit
from xml.parsers import expat

MAX_MEMBERS, PART_CAP, TOTAL_CAP, NODE_CAP = 1000, 30 << 20, 200 << 20, 200_000
TOKEN = re.compile(r"\{\{\s{0,40}([^{}]{1,60}?)\s{0,40}\}\}")  # \s bounded: no quadratic scan on "{{" + a million spaces
NAME = re.compile(r"^[A-Za-z0-9_฀-๿]{1,40}$")
W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
HYPER = ("http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink",
         "http://purl.oclc.org/ooxml/officeDocument/relationships/hyperlink")
BAD_NAMES = ("vbaproject.bin", "/embeddings/", "/activex/", "externallinks/", "xl/connections.xml", "xl/querytables/")  # compared casefolded
INSTR = re.compile(r"(?<![A-Z0-9])(DDE|DDEAUTO|INCLUDETEXT|INCLUDEPICTURE|LINK|IMPORT)(?![A-Z0-9])")
DOCX_PART = re.compile(r"^word/(document|header[0-9]{0,3}|footer[0-9]{0,3}|footnotes|endnotes)\.xml$")
XLSX_PART = re.compile(r"^xl/(sharedStrings\.xml|worksheets/sheet[0-9]{1,4}\.xml)$")
XML_BAD = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f￾￿]")
W_NODE = re.compile(r"(?P<empty><w:t(?:\s[^>]*)?/>)|(?P<t><w:t(?:\s[^>]*)?>(?P<body>.*?)</w:t>)|(?P<ps><w:p[\s>/])|(?P<pe></w:p>)", re.S)
X_NODE = re.compile(r"(?P<empty><t(?:\s[^>]*)?/>)|(?P<t><t(?:\s[^>]*)?>(?P<body>.*?)</t>)", re.S)
X_GROUPS = {"xl/sharedStrings.xml": re.compile(r"<si(?:\s[^>]*)?>(.*?)</si>", re.S)}
X_IS, X_PH = re.compile(r"<is(?:\s[^>]*)?>(.*?)</is>", re.S), re.compile(r"<rPh(?:\s[^>]*)?>.*?</rPh>", re.S)


class Refuse(Exception):
    def __init__(self, token):
        super().__init__(token)
        self.token = token


def _no(*_a):
    raise Refuse("template_invalid")


def parse_xml(data: bytes, on_start=None, on_ns=None, on_text=None, on_end=None):
    """DTD-free expat parse (Z3): DOCTYPE, entity declarations, processing instructions and external entities all refuse."""
    p = expat.ParserCreate(namespace_separator=" ")
    p.StartDoctypeDeclHandler = p.EntityDeclHandler = p.ProcessingInstructionHandler = p.ExternalEntityRefHandler = _no
    if on_start:
        p.StartElementHandler = on_start
    if on_ns:
        p.StartNamespaceDeclHandler = on_ns
    if on_text:
        p.CharacterDataHandler = on_text
    if on_end:
        p.EndElementHandler = on_end
    try:
        p.Parse(data, True)
    except expat.ExpatError:
        raise Refuse("template_invalid") from None


def read_part(zf, info, budget: list) -> bytes:
    """Actually decompressed bytes are counted (G1T083-09a); declared sizes are never trusted."""
    with zf.open(info) as fh:
        data = fh.read(PART_CAP + 1)
    budget[0] += len(data)
    if len(data) > PART_CAP or budget[0] > TOTAL_CAP:
        raise Refuse("template_too_large")
    return data


def check_rels(data: bytes) -> None:
    return rels_scan(data)


def rels_scan(data: bytes) -> list:
    """External-relationship rules (G1T083-10); returns [(Type, Target)] of internal relationships for the root-target pin."""
    internal = []

    def start(name, attrs):
        if name.rsplit(" ", 1)[-1] != "Relationship":
            return
        if str(attrs.get("TargetMode", "")).lower() == "external":
            if attrs.get("Type") not in HYPER or urlsplit(str(attrs.get("Target", ""))).scheme.lower() not in ("http", "https", "mailto"):
                raise Refuse("template_invalid")
        else:
            internal.append((str(attrs.get("Type", "")), str(attrs.get("Target", ""))))
    parse_xml(data, start)
    return internal


def check_instr(data: bytes) -> None:
    """G1T083-09d: field instructions are joined across runs (a space at every field boundary) and matched case-insensitively."""
    buf, on = [], [False]

    def start(name, attrs):
        if name == W_NS + " instrText":
            on[0] = True
        elif name in (W_NS + " fldChar", W_NS + " fldSimple"):
            buf.append(" ")
            if name == W_NS + " fldSimple":
                buf.append(str(attrs.get(W_NS + " instr", "")))
    def end(name):
        if name == W_NS + " instrText":
            on[0] = False  # G2T083-02: text after a field instruction is body text again
    parse_xml(data, start, None, lambda d: buf.append(d) if on[0] else None, end)
    if INSTR.search("".join(buf).upper()):
        raise Refuse("template_invalid")


def open_zip(path: str, fmt: str):
    try:
        zf = zipfile.ZipFile(path)
    except Exception:
        raise Refuse("template_invalid") from None
    infos = zf.infolist()
    if len(infos) > MAX_MEMBERS:
        raise Refuse("template_invalid")
    seen = set()
    for i in infos:
        n = i.filename
        if ".." in n or n.startswith("/") or "\\" in n or "\x00" in n or n.casefold() in seen:
            raise Refuse("template_invalid")
        seen.add(n.casefold())
        if any(b in "/" + n.casefold() for b in BAD_NAMES):
            raise Refuse("template_invalid")
    if sum(i.file_size for i in infos) > TOTAL_CAP:
        raise Refuse("template_too_large")
    return zf, infos


def validate(zf, infos, fmt: str) -> dict:
    """Z1-Z4 over every member read. Returns {name: bytes} of the parts to fill, in fill order. Names compare casefolded (G2T083-01);
    every docx .xml member is parsed and scanned (altChunk, field instructions) within the shared read budget."""
    budget, parts, names, roots = [0], {}, {i.filename: i for i in infos}, None
    main = "word/document.xml" if fmt == "docx" else "xl/workbook.xml"
    fill = DOCX_PART if fmt == "docx" else XLSX_PART
    for i in infos:
        n, low = i.filename, i.filename.casefold()
        if n.endswith("/"):
            continue
        if low.endswith(".rels"):
            internal = rels_scan(read_part(zf, i, budget))
            if low == "_rels/.rels":
                roots = [t for ty, t in internal if ty.endswith("/officeDocument")]
        elif low == "[content_types].xml":
            d = read_part(zf, i, budget)
            if b"macroenabled" in d.lower():
                raise Refuse("template_invalid")
            parse_xml(d)
        elif fmt == "docx" and low.endswith(".xml"):
            d = read_part(zf, i, budget)
            if b"altchunk" in d.lower():
                raise Refuse("template_invalid")
            parse_xml(d)  # G1T083-09f: well-formed before any regex pass
            check_instr(d)
            if fill.match(n):
                parts[n] = d
        elif fill.match(n):
            d = read_part(zf, i, budget)
            parse_xml(d)
            parts[n] = d
    if main not in names or any(r.lstrip("/") != main for r in roots or []):  # the package root must point at the part we fill
        raise Refuse("template_invalid")
    if fmt == "docx":
        seen = []
        parse_xml(parts[main], None, lambda pre, uri: seen.append(pre == "w" and uri == W_NS))
        if True not in seen:
            raise Refuse("template_invalid")
    else:
        parse_xml(read_part(zf, names[main], budget))
    order = sorted(parts, key=lambda n: (n != main and n != "xl/sharedStrings.xml", n))
    return {n: parts[n] for n in order}


def nodes_docx(text: str):
    """Groups of (start, end, original_text) for each w:t, split at every paragraph boundary."""
    groups, cur, count = [], [], 0
    for m in W_NODE.finditer(text):
        if m.lastgroup in ("ps", "pe"):
            if cur:
                groups.append(cur)
                cur = []
            continue
        count += 1
        if count > NODE_CAP:
            raise Refuse("template_too_large")
        cur.append((m.start(), m.end(), html.unescape(m.group("body") or "")))
    if cur:
        groups.append(cur)
    return groups


def nodes_xlsx(text: str, name: str):
    groups, count = [], 0
    for g in (X_GROUPS.get(name) or X_IS).finditer(text):
        base, body = g.start(1), g.group(1)
        skip = [(m.start(), m.end()) for m in X_PH.finditer(body)]
        cur = []
        for m in X_NODE.finditer(body):
            if any(a <= m.start() and m.end() <= b for a, b in skip):
                continue
            count += 1
            if count > NODE_CAP:
                raise Refuse("template_too_large")
            cur.append((base + m.start(), base + m.end(), html.unescape(m.group("body") or "")))
        if cur:
            groups.append(cur)
    return groups


def esc(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def scan(groups):
    """-> [(group_idx, match, name_nfc|None)] per token, in document order."""
    out = []
    for gi, g in enumerate(groups):
        joined = "".join(t for _, _, t in g)
        for m in TOKEN.finditer(joined):
            n = unicodedata.normalize("NFC", m.group(1).strip())
            out.append((gi, m, n if NAME.match(n) else None))
    return out


def fill_part(text: str, groups, values: dict, fmt: str, found: set, missing: set, filled: set) -> str:
    edits = {}  # node start -> (end, new text)
    for g in groups:
        if not g:
            continue
        texts = [t for _, _, t in g]
        starts, acc = [], 0
        for t in texts:
            starts.append(acc)
            acc += len(t)
        joined = "".join(texts)
        hits = []
        for m in TOKEN.finditer(joined):
            n = unicodedata.normalize("NFC", m.group(1).strip())
            if not NAME.match(n):
                continue
            found.add(n)
            if n in values:
                filled.add(n)
                hits.append((m.start(), m.end(), values[n]))
            else:
                missing.add(n)
                hits.append((m.start(), m.end(), ""))
        changed = set()
        for s, e, v in reversed(hits):
            i, j = bisect.bisect_right(starts, s) - 1, bisect.bisect_right(starts, e - 1) - 1
            a, b = s - starts[i], e - starts[j]
            if i == j:
                texts[i] = texts[i][:a] + v + texts[i][b:]
            else:
                texts[i] = texts[i][:a] + v
                for k in range(i + 1, j):
                    texts[k] = ""
                texts[j] = texts[j][b:]
            changed.update(range(i, j + 1))
        for k in changed:
            val = esc(texts[k])
            if fmt == "docx":
                val = val.replace("\n", '</w:t><w:br/><w:t xml:space="preserve">')
                new = f'<w:t xml:space="preserve">{val}</w:t>'
            else:
                new = f'<t xml:space="preserve">{val}</t>'
            edits[g[k][0]] = (g[k][1], new)
    for s in sorted(edits, reverse=True):
        e, new = edits[s]
        text = text[:s] + new + text[e:]
    return text


def groups_for(name: str, text: str, fmt: str):
    return nodes_docx(text) if fmt == "docx" else nodes_xlsx(text, name)


def decode(data: bytes) -> str:
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        raise Refuse("template_invalid") from None


def do_fields(x: dict) -> dict:
    fmt = x["fmt"]
    zf, infos = open_zip(os.path.join(x["root"], x["rel"]), fmt)
    with zf:
        parts = validate(zf, infos, fmt)
    fields, invalid = [], 0
    for n, d in parts.items():
        for _, m, name in scan(groups_for(n, decode(d), fmt)):
            if name is None:
                invalid += 1
            elif name not in fields:
                fields.append(name)
    return {"ok": True, "fields": fields[:200], "invalid": min(invalid, 1 << 20)}


def do_fill(x: dict) -> dict:
    fmt = x["fmt"]
    values = {unicodedata.normalize("NFC", str(k)): XML_BAD.sub("", str(v)) for k, v in (x.get("values") or {}).items()}
    zf, infos = open_zip(os.path.join(x["root"], x["rel"]), fmt)
    found, missing, filled, new = set(), set(), set(), {}
    with zf:
        parts = validate(zf, infos, fmt)
        for n, d in parts.items():
            text = decode(d)
            new[n] = fill_part(text, groups_for(n, text, fmt), values, fmt, found, missing, filled).encode("utf-8")
        miss = sorted(missing)
        res = {"ok": True, "missing": miss[:200], "filled": len(filled), "unused": len(set(values) - found)}
        if miss and not x.get("allow_missing"):
            return res
        for n, d in new.items():
            parse_xml(d)  # the output of every filled part must still be well-formed
        budget = [0]
        with zipfile.ZipFile(os.path.join(x["work"], "out." + fmt), "w", zipfile.ZIP_DEFLATED) as out:
            for i in infos:
                zi = zipfile.ZipInfo(i.filename, i.date_time)
                zi.compress_type, zi.external_attr = zipfile.ZIP_DEFLATED, i.external_attr
                if i.filename in new:
                    out.writestr(zi, new[i.filename])
                elif i.filename.endswith("/"):
                    out.writestr(zi, b"")
                else:
                    with zf.open(i) as src, out.open(zi, "w") as dst:
                        while chunk := src.read(1 << 20):
                            budget[0] += len(chunk)
                            if budget[0] > TOTAL_CAP:
                                raise Refuse("template_too_large")
                            dst.write(chunk)
    return res


def main() -> None:
    try:
        req = json.loads(sys.stdin.readline())
        x = req["extra"]
        if x.get("fmt") not in ("docx", "xlsx") or req.get("kind") not in ("tpl_fields", "tpl_fill"):
            raise Refuse("template_invalid")
        out = do_fields(x) if req["kind"] == "tpl_fields" else do_fill(x)
    except Refuse as e:
        out = {"ok": False, "error": e.token}
    except MemoryError:
        out = {"ok": False, "error": "template_too_large"}
    except Exception:  # no exception text leaves the process
        out = {"ok": False, "error": "template_invalid"}
    print(json.dumps(out))


if __name__ == "__main__":
    main()
