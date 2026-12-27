"""Markdown -> Word file for the Google Docs import of project documents: Angsana New and the owner's sizes (2026-12-27).
Word and not HTML: Google keeps an unknown font name from a Word file, but turns it into Arial from HTML (tried live 2026-12-27).
The text comes from models, so every character is escaped here and only the parts below are ever written: no images, fields, macros or
raw XML pass through. The only outside addresses are links, kept for https only.
shortcut: a Markdown subset (headings, lists by indent, tables, fences, quotes, bold, italic, code, links); use a parser if documents need more."""
import io
import re
import zipfile
from xml.sax.saxutils import escape

_HEAD = re.compile(r" {0,3}(#{1,6})\s+(\S.*)$")
_ITEM = re.compile(r"(\s*)(?:([-*+])|(\d{1,9})[.)])\s+(.*)$")
_RULE = re.compile(r" {0,3}([-*_])(?:\s*\1){2,}\s*$")
_FENCE = re.compile(r" {0,3}(```(?=`*[^`]*$)|~~~)")  # text with a later backtick is a line, not a fence
_SEP = re.compile(r"\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$")
# bounded lengths: hostile text cannot make the search slow
_MARK = r"[!-/:-@\[-`{-~]"
# an escaped mark comes first: it is that character and never starts a link (G1T094-13: the address of a model's link stays visible)
_INLINE = re.compile(r"\\(" + _MARK + r")|`([^`\n]{1,500})`|!?\[([^\[\]\n]{0,300})\]\((https://[^\s()<>\"]{1,2000})\)|(https://(?:(?!&[lg]t;)[^\s<>\"|\u0e00-\u0e7f])+)"
                     r"|\*\*(?=\S)(.{1,1000}?)(?<=[^\s\\])\*\*|(?<![\w*])\*(?=[^\s*])([^*\n]{1,1000}?)(?<=[^\s\\])\*(?![\w*])")
_ENT, _ENTS = re.compile("&(amp|lt|gt);"), {"amp": "&", "lt": "<", "gt": ">"}
_BAD = re.compile("[^\t\n\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")  # characters XML 1.0 does not allow

_HDR = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
_W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
_RNS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PKG = "http://schemas.openxmlformats.org/package/2006/"
_CT = "application/vnd.openxmlformats-officedocument.wordprocessingml."
_FONT = '<w:rFonts w:ascii="Angsana New" w:hAnsi="Angsana New" w:cs="Angsana New" w:eastAsia="Angsana New"/>'
_SIZES = {1: (40, True), 2: (36, True), 3: (32, False), 4: (32, False)}  # half-points: H1 20 bold, H2 18 bold, H3, H4 and body 16


def _ents(s: str) -> str:
    """The text went through `esc` or `esc_model` (render.py): undo their HTML escapes, once."""
    return _ENT.sub(lambda m: _ENTS[m[1]], s)


def _plain(s: str) -> str:
    """Code, fences and addresses: no marks are read there, so only the escaping is undone."""
    return re.sub(r"\\(" + _MARK + ")", r"\1", s)


def _address(s: str) -> str:
    """A bare address without the punctuation of the sentence around it."""
    while s[-1] in ".,;:!?\\*" or s[-1] == ")" and s.count(")") > s.count("("):
        s = s[:-1]
    return s


def _run(text: str, props: str = "") -> str:
    text = _ents(text)
    return f'<w:r><w:rPr>{props}</w:rPr><w:t xml:space="preserve">{escape(text)}</w:t></w:r>' if text else ""


class _Doc:
    def __init__(self):
        self.body, self.links, self.starts = [], [], []

    def inline(self, text: str, props: str = "") -> str:
        out, at = [], 0
        for m in _INLINE.finditer(text):
            out.append(_run(text[at:m.start()], props))
            mark, code, label, href, bare, bold, ital = m.groups()
            end = m.end()
            if mark:
                out.append(_run(mark, props))
            elif code is not None:
                out.append(_run(_plain(code), props))
            elif href or bare:
                if bare:
                    bare = _address(bare)
                    end = m.start() + len(bare)
                    bare = _plain(bare)
                self.links.append(_ents(bare or _plain(href)))
                out.append(f'<w:hyperlink r:id="link{len(self.links)}">'
                           + _run(label or href or bare, props + '<w:color w:val="1155CC"/><w:u w:val="single"/>') + "</w:hyperlink>")
            elif bold is not None:
                out.append(self.inline(bold, "<w:b/><w:bCs/>"))
            else:
                out.append(self.inline(ital, props + "<w:i/><w:iCs/>"))
            at = end
        return "".join(out) + _run(text[at:], props)

    def para(self, runs: str, props: str = "") -> None:
        self.body.append(f"<w:p><w:pPr>{props}</w:pPr>{runs}</w:p>")

    def table(self, rows: list[list[str]]) -> None:
        n = max(len(r) for r in rows)
        edge = "".join(f'<w:{s} w:val="single" w:sz="4" w:space="0" w:color="000000"/>' for s in ("top", "left", "bottom", "right", "insideH", "insideV"))
        out = (f'<w:tbl><w:tblPr><w:tblW w:w="5000" w:type="pct"/><w:tblBorders>{edge}</w:tblBorders></w:tblPr><w:tblGrid>'
               + f'<w:gridCol w:w="{9000 // n}"/>' * n + "</w:tblGrid>")
        for i, r in enumerate(rows):
            out += "<w:tr>" + "".join(f'<w:tc><w:tcPr><w:tcW w:w="{9000 // n}" w:type="dxa"/></w:tcPr><w:p>'
                                      + self.inline(c, "<w:b/><w:bCs/>" if i == 0 else "") + "</w:p></w:tc>" for c in r + [""] * (n - len(r))) + "</w:tr>"
        self.body.append(out + "</w:tbl><w:p/>")


def _cells(line: str) -> list[str]:
    s = line.strip().removeprefix("|")
    s = s[:-1] if s.endswith("|") and not s.endswith("\\|") else s
    out = [c.strip() for c in re.split(r"(?<!\\)\|", s)]
    return out if len(out) <= 60 else [*out[:59], " / ".join(out[59:])]  # Word allows 63 columns


def _parse(md: str) -> _Doc:
    d, lines, para, lists, i = _Doc(), _BAD.sub("", md.replace("\r\n", "\n")).split("\n"), [], [], 0  # lists: (indent, ordered, numId)
    br = "<w:r><w:br/></w:r>"

    def flush():
        if para:
            d.para(br.join(d.inline(x) for x in para))
            para.clear()

    while i < len(lines):
        ln = lines[i]
        i += 1
        if f := _FENCE.match(ln):
            flush()
            lists.clear()
            code = []
            while i < len(lines) and not lines[i].lstrip().startswith(f[1]):
                code.append(_run(_plain(lines[i])))
                i += 1
            i += 1
            d.para(br.join(code))
        elif not ln.strip():
            flush()
        elif h := _HEAD.match(ln.rstrip()):
            flush()
            lists.clear()
            t = h[2].rstrip("#")  # closing marks count only after a space
            d.para(d.inline(t.rstrip() if t[-1:].isspace() else h[2]), f'<w:pStyle w:val="Heading{min(len(h[1]), 4)}"/>')
        elif _RULE.match(ln):
            flush()
            lists.clear()
            d.para("", '<w:pBdr><w:bottom w:val="single" w:sz="6" w:space="1" w:color="808080"/></w:pBdr>')
        elif "|" in ln and i < len(lines) and "|" in lines[i] and len(lines[i]) <= 1000 and _SEP.match(lines[i]):
            flush()
            lists.clear()
            rows = [_cells(ln)]
            i += 1
            while i < len(lines) and "|" in lines[i] and lines[i].strip():
                rows.append(_cells(lines[i]))
                i += 1
            d.table(rows)
        elif m := _ITEM.match(ln):
            flush()
            indent, ordered = len(m[1].expandtabs(4)), not m[2]
            while lists and (lists[-1][0] > indent or lists[-1][0] == indent and lists[-1][1] != ordered):
                lists.pop()
            if not lists or lists[-1][0] < indent:
                if ordered:
                    d.starts.append(int(m[3]))
                lists.append((indent, ordered, len(d.starts) + 1 if ordered else 1))
            d.para(d.inline(m[4]), f'<w:numPr><w:ilvl w:val="{min(len(lists), 9) - 1}"/><w:numId w:val="{lists[-1][2]}"/></w:numPr>')
        else:
            if not ln.startswith((" ", "\t")):
                lists.clear()
            para.append(ln.strip().removeprefix(">").strip())
    flush()
    return d


def _numbering(starts: list[int]) -> str:
    def levels(fmt):
        return "".join(f'<w:lvl w:ilvl="{n}"><w:start w:val="1"/><w:numFmt w:val="{fmt}"/><w:lvlText w:val="{"•" if fmt == "bullet" else f"%{n + 1}."}"/>'
                       f'<w:lvlJc w:val="left"/><w:pPr><w:ind w:left="{720 * (n + 1)}" w:hanging="360"/></w:pPr></w:lvl>' for n in range(9))
    return (_HDR + f'<w:numbering {_W}>' + "".join(f'<w:abstractNum w:abstractNumId="{k}"><w:multiLevelType w:val="hybridMultilevel"/>{levels(fmt)}</w:abstractNum>'
                                                 for k, fmt in enumerate(("bullet", "decimal")))
            + '<w:num w:numId="1"><w:abstractNumId w:val="0"/></w:num>'
            + "".join(f'<w:num w:numId="{k}"><w:abstractNumId w:val="1"/>' + "".join(f'<w:lvlOverride w:ilvl="{n}"><w:startOverride w:val="{s}"/></w:lvlOverride>'
                                                                                  for n in range(9)) + "</w:num>" for k, s in enumerate(starts, 2))
            + "</w:numbering>")


def _styles() -> str:
    def size(sz, bold=False):
        return ("<w:b/><w:bCs/>" if bold else "") + f'<w:sz w:val="{sz}"/><w:szCs w:val="{sz}"/>'
    return (_HDR + f'<w:styles {_W}><w:docDefaults><w:rPrDefault><w:rPr>{_FONT}{size(32)}<w:lang w:val="en-US" w:bidi="th-TH"/></w:rPr></w:rPrDefault>'
            '<w:pPrDefault><w:pPr><w:spacing w:after="120"/></w:pPr></w:pPrDefault></w:docDefaults>'
            '<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/><w:qFormat/></w:style>'
            + "".join(f'<w:style w:type="paragraph" w:styleId="Heading{n}"><w:name w:val="heading {n}"/><w:basedOn w:val="Normal"/><w:next w:val="Normal"/><w:qFormat/>'
                      f'<w:pPr><w:keepNext/><w:spacing w:before="240" w:after="120"/><w:outlineLvl w:val="{n - 1}"/></w:pPr><w:rPr>{size(*s)}</w:rPr></w:style>'
                      for n, s in _SIZES.items()) + "</w:styles>")


def to_docx(md: str) -> bytes:
    d = _parse(md)
    q = {'"': "&quot;"}
    rels = "".join(f'<Relationship Id="{t}" Type="{_RNS}/{t}" Target="{t}.xml"/>' for t in ("styles", "numbering")) + "".join(
        f'<Relationship Id="link{n}" Type="{_RNS}/hyperlink" Target="{escape(u, q)}" TargetMode="External"/>' for n, u in enumerate(d.links, 1))
    parts = {
        "[Content_Types].xml": f'{_HDR}<Types xmlns="{_PKG}content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                               f'<Default Extension="xml" ContentType="application/xml"/><Override PartName="/word/document.xml" ContentType="{_CT}document.main+xml"/>'
                               + "".join(f'<Override PartName="/word/{t}.xml" ContentType="{_CT}{t}+xml"/>' for t in ("styles", "numbering")) + "</Types>",
        "_rels/.rels": f'{_HDR}<Relationships xmlns="{_PKG}relationships"><Relationship Id="doc" Type="{_RNS}/officeDocument" Target="word/document.xml"/></Relationships>',
        "word/document.xml": f'{_HDR}<w:document {_W} xmlns:r="{_RNS}"><w:body>{"".join(d.body)}<w:sectPr><w:pgSz w:w="11906" w:h="16838"/>'
                             '<w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440" w:header="720" w:footer="720" w:gutter="0"/></w:sectPr></w:body></w:document>',
        "word/styles.xml": _styles(), "word/numbering.xml": _numbering(d.starts),
        "word/_rels/document.xml.rels": f'{_HDR}<Relationships xmlns="{_PKG}relationships">{rels}</Relationships>'}
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, text in parts.items():
            z.writestr(zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0)), text.encode("utf-8"), zipfile.ZIP_DEFLATED)
    return buf.getvalue()
