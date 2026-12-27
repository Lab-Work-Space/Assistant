"""doc_create OOXML child (TASK-063-D, spec 8.3, G063-05). Run as `python -I -S -B child.py` in the sandbox (stdlib only).
stdin: one JSON line {"kind": "docx"|"xlsx"|"pptx", "input": "", "extra": {"doc": {...cleaned...}, "work": <dir>}}; writes work/out.<kind>;
last stdout line: {"ok": true} or {"ok": false, "error": <token>}. Fixed part lists, no relationships beyond the internal ones, no
hyperlinks, fields, images, formulas or sharedStrings. Every text and attribute value goes through esc()."""
import json
import os
import re
import sys
import zipfile
from xml.sax.saxutils import escape

NUM = re.compile(r"-?(0|[1-9][0-9]{0,14})(\.[0-9]{1,10})?")
W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
SS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
A = "http://schemas.openxmlformats.org/drawingml/2006/main"
P = "http://schemas.openxmlformats.org/presentationml/2006/main"
RT = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/"
CT = "application/vnd.openxmlformats-officedocument."
HDR = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'


def esc(s) -> str:
    return escape(str(s), {'"': "&quot;", "'": "&apos;"})


def rels(items) -> str:
    return HDR + '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">' + "".join(
        f'<Relationship Id="rId{i}" Type="{RT}{t}" Target="{esc(tg)}"/>' for i, (t, tg) in enumerate(items, 1)) + "</Relationships>"


def ctypes(overrides) -> str:
    return HDR + ('<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                  '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                  '<Default Extension="xml" ContentType="application/xml"/>'
                  + "".join(f'<Override PartName="/{n}" ContentType="{t}"/>' for n, t in overrides) + "</Types>")


def write_zip(path: str, members) -> None:
    with zipfile.ZipFile(path, "w") as z:
        for n, d in members:
            zi = zipfile.ZipInfo(n, (1980, 1, 1, 0, 0, 0))
            zi.create_system, zi.external_attr, zi.compress_type = 3, 0o644 << 16, zipfile.ZIP_DEFLATED
            z.writestr(zi, d.encode("utf-8"))


# ---- docx
def wruns(text: str, bold: bool = False) -> str:
    rpr = "<w:rPr><w:b/><w:bCs/></w:rPr>" if bold else ""
    return "".join((f"<w:r>{rpr}<w:br/></w:r>" if i else "") + f'<w:r>{rpr}<w:t xml:space="preserve">{esc(t)}</w:t></w:r>' for i, t in enumerate(text.split("\n")))


def wpara(text: str, style: str = "", num: tuple | None = None, bold: bool = False) -> str:
    ppr = (f'<w:pStyle w:val="{style}"/>' if style else "") + (f'<w:numPr><w:ilvl w:val="0"/><w:numId w:val="{num[0]}"/></w:numPr>' if num else "")
    return "<w:p>" + (f"<w:pPr>{ppr}</w:pPr>" if ppr else "") + wruns(text, bold) + "</w:p>"


def wtable(rows, header: bool) -> str:
    n = max((len(r) for r in rows), default=1) or 1
    bd = "".join(f'<w:{s} w:val="single" w:sz="4" w:space="0" w:color="000000"/>' for s in ("top", "left", "bottom", "right", "insideH", "insideV"))
    out = f'<w:tbl><w:tblPr><w:tblW w:w="5000" w:type="pct"/><w:tblBorders>{bd}</w:tblBorders></w:tblPr><w:tblGrid>' + f'<w:gridCol w:w="{9000 // n}"/>' * n + "</w:tblGrid>"
    for i, r in enumerate(rows):
        h = header and i == 0
        out += "<w:tr>" + ("<w:trPr><w:tblHeader/></w:trPr>" if h else "")
        out += "".join(f'<w:tc><w:tcPr><w:tcW w:w="{9000 // n}" w:type="dxa"/></w:tcPr>' + wpara(c, bold=h) + "</w:tc>" for c in r + [""] * (n - len(r)))
        out += "</w:tr>"
    return out + "</w:tbl><w:p/>"


def docx(doc: dict) -> list:
    body, nums = "", []
    if doc.get("title"):
        body += wpara(doc["title"], "Title")
    for b in doc["blocks"]:
        t = b["type"]
        if t == "heading":
            body += wpara(b["text"], f"Heading{b.get('level', 1)}")
        elif t == "paragraph":
            body += wpara(b["text"])
        elif t == "bullets":
            body += "".join(wpara(i, num=(1,)) for i in b["items"])
        elif t == "numbered":
            nums.append(2 + len(nums))
            body += "".join(wpara(i, num=(nums[-1],)) for i in b["items"])
        elif t == "table":
            body += wtable(b["rows"], bool(b.get("header")))
        else:  # page_break
            body += '<w:p><w:r><w:br w:type="page"/></w:r></w:p>'
    sect = '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440" w:header="720" w:footer="720" w:gutter="0"/></w:sectPr>'

    def lvl(fmt, txt):
        return (f'<w:lvl w:ilvl="0"><w:start w:val="1"/><w:numFmt w:val="{fmt}"/><w:lvlText w:val="{txt}"/><w:lvlJc w:val="left"/>'
                '<w:pPr><w:ind w:left="720" w:hanging="360"/></w:pPr></w:lvl>')
    numbering = (HDR + f'<w:numbering xmlns:w="{W}"><w:abstractNum w:abstractNumId="0"><w:multiLevelType w:val="hybridMultilevel"/>{lvl("bullet", "•")}</w:abstractNum>'
                 f'<w:abstractNum w:abstractNumId="1"><w:multiLevelType w:val="hybridMultilevel"/>{lvl("decimal", "%1.")}</w:abstractNum>'
                 '<w:num w:numId="1"><w:abstractNumId w:val="0"/></w:num>'
                 + "".join(f'<w:num w:numId="{n}"><w:abstractNumId w:val="1"/><w:lvlOverride w:ilvl="0"><w:startOverride w:val="1"/></w:lvlOverride></w:num>' for n in nums)
                 + "</w:numbering>")

    def style(sid, name, sz, extra="", bold=True):  # owner 2026-12-27: Angsana New; H1 20 bold, H2 18 bold, H3, H4 and body 16 (sz is half-points)
        b = "<w:b/><w:bCs/>" if bold else ""
        return (f'<w:style w:type="paragraph" w:styleId="{sid}"><w:name w:val="{name}"/><w:basedOn w:val="Normal"/><w:next w:val="Normal"/><w:qFormat/>'
                f'<w:pPr>{extra}<w:spacing w:before="240" w:after="120"/></w:pPr><w:rPr>{b}<w:sz w:val="{sz}"/><w:szCs w:val="{sz}"/></w:rPr></w:style>')
    styles = (HDR + f'<w:styles xmlns:w="{W}"><w:docDefaults><w:rPrDefault><w:rPr><w:rFonts w:ascii="Angsana New" w:hAnsi="Angsana New" w:cs="Angsana New" w:eastAsia="Angsana New"/>'
              '<w:sz w:val="32"/><w:szCs w:val="32"/><w:lang w:val="en-US" w:bidi="th-TH"/></w:rPr></w:rPrDefault>'
              '<w:pPrDefault><w:pPr><w:spacing w:after="120" w:line="276" w:lineRule="auto"/></w:pPr></w:pPrDefault></w:docDefaults>'
              '<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/><w:qFormat/></w:style>'
              + style("Title", "Title", 40) + style("Heading1", "heading 1", 40, '<w:keepNext/><w:outlineLvl w:val="0"/>')
              + style("Heading2", "heading 2", 36, '<w:keepNext/><w:outlineLvl w:val="1"/>')
              + style("Heading3", "heading 3", 32, '<w:keepNext/><w:outlineLvl w:val="2"/>', bold=False)
              + style("Heading4", "heading 4", 32, '<w:keepNext/><w:outlineLvl w:val="3"/>', bold=False)
              + "</w:styles>")
    return [("[Content_Types].xml", ctypes([("word/document.xml", CT + "wordprocessingml.document.main+xml"), ("word/styles.xml", CT + "wordprocessingml.styles+xml"),
                                            ("word/numbering.xml", CT + "wordprocessingml.numbering+xml")])),
            ("_rels/.rels", rels([("officeDocument", "word/document.xml")])),
            ("word/document.xml", HDR + f'<w:document xmlns:w="{W}"><w:body>{body}{sect}</w:body></w:document>'),
            ("word/styles.xml", styles), ("word/numbering.xml", numbering),
            ("word/_rels/document.xml.rels", rels([("styles", "styles.xml"), ("numbering", "numbering.xml")]))]


# ---- xlsx
def col(i: int) -> str:
    s = ""
    i += 1
    while i:
        i, r = divmod(i - 1, 26)
        s = chr(65 + r) + s
    return s


def sheet(sh: dict) -> str:
    head, rows = bool(sh.get("header")), ""
    for ri, r in enumerate(sh["rows"], 1):
        s = ' s="1"' if head and ri == 1 else ""
        cells = ""
        for ci, v in enumerate(r):
            if v == "":
                continue
            ref = f"{col(ci)}{ri}"
            cells += (f'<c r="{ref}"{s}><v>{esc(v)}</v></c>' if NUM.fullmatch(v) and "\n" not in v
                      else f'<c r="{ref}"{s} t="inlineStr"><is><t xml:space="preserve">{esc(v)}</t></is></c>')
        rows += f'<row r="{ri}">{cells}</row>'
    view = ('<sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/></sheetView></sheetViews>'
            if head else "")
    return HDR + f'<worksheet xmlns="{SS}">{view}<sheetData>{rows}</sheetData></worksheet>'


def xlsx(doc: dict) -> list:
    n = len(doc["sheets"])
    fonts = "".join(f'<font>{b}<sz val="11"/><name val="Tahoma"/><family val="2"/></font>' for b in ("", "<b/>"))
    styles = (HDR + f'<styleSheet xmlns="{SS}"><fonts count="2">{fonts}</fonts><fills count="2"><fill><patternFill patternType="none"/></fill>'
              '<fill><patternFill patternType="gray125"/></fill></fills><borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
              '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
              '<cellXfs count="2"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/><xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/></cellXfs>'
              '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles></styleSheet>')
    wb = (HDR + f'<workbook xmlns="{SS}" xmlns:r="{R}"><sheets>'
          + "".join(f'<sheet name="{esc(s["name"])}" sheetId="{i}" r:id="rId{i}"/>' for i, s in enumerate(doc["sheets"], 1)) + "</sheets></workbook>")
    return ([("[Content_Types].xml", ctypes([("xl/workbook.xml", CT + "spreadsheetml.sheet.main+xml"), ("xl/styles.xml", CT + "spreadsheetml.styles+xml")]
                                            + [(f"xl/worksheets/sheet{i}.xml", CT + "spreadsheetml.worksheet+xml") for i in range(1, n + 1)])),
             ("_rels/.rels", rels([("officeDocument", "xl/workbook.xml")])), ("xl/workbook.xml", wb),
             ("xl/_rels/workbook.xml.rels", rels([("worksheet", f"worksheets/sheet{i}.xml") for i in range(1, n + 1)] + [("styles", "styles.xml")])),
             ("xl/styles.xml", styles)] + [(f"xl/worksheets/sheet{i}.xml", sheet(s)) for i, s in enumerate(doc["sheets"], 1)])


# ---- pptx
NV = '<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/><a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>'
TITLE_XF = '<a:xfrm><a:off x="609600" y="365760"/><a:ext cx="10972800" cy="1143000"/></a:xfrm>'
BODY_XF = '<a:xfrm><a:off x="609600" y="1600200"/><a:ext cx="10972800" cy="4525963"/></a:xfrm>'


def ph(i, name, kind, xf, paras, auto="") -> str:
    return (f'<p:sp><p:nvSpPr><p:cNvPr id="{i}" name="{name}"/><p:cNvSpPr><a:spLocks noGrp="1"/></p:cNvSpPr><p:nvPr><p:ph {kind}/></p:nvPr></p:nvSpPr>'
            f'<p:spPr>{xf}</p:spPr><p:txBody><a:bodyPr>{auto}</a:bodyPr><a:lstStyle/>{paras}</p:txBody></p:sp>')


def aruns(text: str, attrs: str) -> str:
    return "<a:br/>".join(f'<a:r><a:rPr lang="th-TH"{attrs}/><a:t>{esc(t)}</a:t></a:r>' for t in text.split("\n"))


EMPTY = '<a:p><a:endParaRPr lang="en-US"/></a:p>'
BUL = '<a:pPr marL="342900" indent="-342900"><a:buFont typeface="Arial"/><a:buChar char="&#8226;"/></a:pPr>'


def slide(s: dict) -> str:
    title = "<a:p>" + aruns(s["title"], ' b="1" sz="3200"') + "</a:p>" if s.get("title") else EMPTY
    bul = "".join("<a:p>" + BUL + aruns(b, ' sz="2400"') + "</a:p>" for b in s.get("bullets") or []) or EMPTY
    return (HDR + f'<p:sld xmlns:a="{A}" xmlns:r="{R}" xmlns:p="{P}"><p:cSld><p:spTree>{NV}'
            + ph(2, "Title 1", 'type="title"', TITLE_XF, title) + ph(3, "Content 2", 'idx="1"', BODY_XF, bul, "<a:normAutofit/>") + "</p:spTree></p:cSld></p:sld>")


def pptx(doc: dict) -> list:
    n = len(doc["slides"])
    empty = EMPTY
    master = (HDR + f'<p:sldMaster xmlns:a="{A}" xmlns:r="{R}" xmlns:p="{P}"><p:cSld><p:bg><p:bgRef idx="1001"><a:schemeClr val="bg1"/></p:bgRef></p:bg><p:spTree>{NV}'
              + ph(2, "Title Placeholder 1", 'type="title"', TITLE_XF, empty) + ph(3, "Text Placeholder 2", 'type="body" idx="1"', BODY_XF, empty)
              + '</p:spTree></p:cSld><p:clrMap bg1="lt1" tx1="dk1" bg2="lt2" tx2="dk2" accent1="accent1" accent2="accent2" accent3="accent3" accent4="accent4" accent5="accent5" accent6="accent6" hlink="hlink" folHlink="folHlink"/>'
              '<p:sldLayoutIdLst><p:sldLayoutId id="2147483649" r:id="rId1"/></p:sldLayoutIdLst><p:txStyles>'
              '<p:titleStyle><a:lvl1pPr algn="l"><a:defRPr sz="3200" b="1"><a:solidFill><a:schemeClr val="tx1"/></a:solidFill><a:latin typeface="+mj-lt"/><a:cs typeface="+mj-cs"/></a:defRPr></a:lvl1pPr></p:titleStyle>'
              '<p:bodyStyle><a:lvl1pPr marL="342900" indent="-342900"><a:defRPr sz="2400"><a:solidFill><a:schemeClr val="tx1"/></a:solidFill><a:latin typeface="+mn-lt"/><a:cs typeface="+mn-cs"/></a:defRPr></a:lvl1pPr></p:bodyStyle>'
              '<p:otherStyle><a:lvl1pPr><a:defRPr sz="1800"><a:latin typeface="+mn-lt"/><a:cs typeface="+mn-cs"/></a:defRPr></a:lvl1pPr></p:otherStyle></p:txStyles></p:sldMaster>')
    layout = (HDR + f'<p:sldLayout xmlns:a="{A}" xmlns:r="{R}" xmlns:p="{P}" type="obj" preserve="1"><p:cSld name="Title and Content"><p:spTree>{NV}'
              + ph(2, "Title 1", 'type="title"', "", empty) + ph(3, "Content Placeholder 2", 'idx="1"', "", empty)
              + '</p:spTree></p:cSld><p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:sldLayout>')
    clr = "".join(f'<a:{k}><a:srgbClr val="{v}"/></a:{k}>' for k, v in (("dk2", "1F497D"), ("lt2", "EEECE1"), ("accent1", "4F81BD"), ("accent2", "C0504D"),
                                                                            ("accent3", "9BBB59"), ("accent4", "8064A2"), ("accent5", "4BACC6"), ("accent6", "F79646"),
                                                                            ("hlink", "0000FF"), ("folHlink", "800080")))
    fill, ln = '<a:solidFill><a:schemeClr val="phClr"/></a:solidFill>', '<a:ln w="9525"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln>'
    font = '<a:latin typeface="Tahoma"/><a:ea typeface=""/><a:cs typeface="Tahoma"/>'
    theme = (HDR + f'<a:theme xmlns:a="{A}" name="Office"><a:themeElements><a:clrScheme name="Office"><a:dk1><a:sysClr val="windowText" lastClr="000000"/></a:dk1>'
             f'<a:lt1><a:sysClr val="window" lastClr="FFFFFF"/></a:lt1>{clr}</a:clrScheme>'
             f'<a:fontScheme name="Office"><a:majorFont>{font}</a:majorFont><a:minorFont>{font}</a:minorFont></a:fontScheme>'
             f'<a:fmtScheme name="Office"><a:fillStyleLst>{fill * 3}</a:fillStyleLst><a:lnStyleLst>{ln * 3}</a:lnStyleLst>'
             f'<a:effectStyleLst>{"<a:effectStyle><a:effectLst/></a:effectStyle>" * 3}</a:effectStyleLst><a:bgFillStyleLst>{fill * 3}</a:bgFillStyleLst></a:fmtScheme>'
             '</a:themeElements></a:theme>')
    pres = (HDR + f'<p:presentation xmlns:a="{A}" xmlns:r="{R}" xmlns:p="{P}"><p:sldMasterIdLst><p:sldMasterId id="2147483648" r:id="rId1"/></p:sldMasterIdLst><p:sldIdLst>'
            + "".join(f'<p:sldId id="{255 + i}" r:id="rId{i + 1}"/>' for i in range(1, n + 1))
            + '</p:sldIdLst><p:sldSz cx="12192000" cy="6858000"/><p:notesSz cx="6858000" cy="9144000"/></p:presentation>')
    ov = [("ppt/presentation.xml", CT + "presentationml.presentation.main+xml"), ("ppt/slideMasters/slideMaster1.xml", CT + "presentationml.slideMaster+xml"),
          ("ppt/slideLayouts/slideLayout1.xml", CT + "presentationml.slideLayout+xml"), ("ppt/theme/theme1.xml", CT + "theme+xml")]
    ov += [(f"ppt/slides/slide{i}.xml", CT + "presentationml.slide+xml") for i in range(1, n + 1)]
    m = [("[Content_Types].xml", ctypes(ov)), ("_rels/.rels", rels([("officeDocument", "ppt/presentation.xml")])), ("ppt/presentation.xml", pres),
         ("ppt/_rels/presentation.xml.rels", rels([("slideMaster", "slideMasters/slideMaster1.xml")] + [("slide", f"slides/slide{i}.xml") for i in range(1, n + 1)]
                                                   + [("theme", "theme/theme1.xml")])),
         ("ppt/slideMasters/slideMaster1.xml", master),
         ("ppt/slideMasters/_rels/slideMaster1.xml.rels", rels([("slideLayout", "../slideLayouts/slideLayout1.xml"), ("theme", "../theme/theme1.xml")])),
         ("ppt/slideLayouts/slideLayout1.xml", layout),
         ("ppt/slideLayouts/_rels/slideLayout1.xml.rels", rels([("slideMaster", "../slideMasters/slideMaster1.xml")])), ("ppt/theme/theme1.xml", theme)]
    for i, s in enumerate(doc["slides"], 1):
        m += [(f"ppt/slides/slide{i}.xml", slide(s)), (f"ppt/slides/_rels/slide{i}.xml.rels", rels([("slideLayout", "../slideLayouts/slideLayout1.xml")]))]
    return m


BUILD = {"docx": docx, "xlsx": xlsx, "pptx": pptx}


def main() -> None:
    try:
        req = json.loads(sys.stdin.readline())
        kind, x = req["kind"], req["extra"]
        write_zip(os.path.join(x["work"], f"out.{kind}"), BUILD[kind](x["doc"]))
        out = {"ok": True}
    except Exception:  # no exception text leaves this process
        out = {"ok": False, "error": "doc_render_failed"}
    print(json.dumps(out))


if __name__ == "__main__":
    main()
