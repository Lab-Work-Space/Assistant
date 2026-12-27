"""Project documents for Google Docs: the owner's font and sizes (2026-12-27), and nothing but our own Word parts."""
import io
import re
import time
import xml.etree.ElementTree as ET
import zipfile

import pytest

from core.projects.gdoc_docx import to_docx

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
PARTS = {"[Content_Types].xml", "_rels/.rels", "word/document.xml", "word/styles.xml", "word/numbering.xml", "word/_rels/document.xml.rels"}


def parts(md):
    with zipfile.ZipFile(io.BytesIO(to_docx(md))) as z:
        return {n: ET.fromstring(z.read(n)) for n in z.namelist()}  # every part must be well-formed XML


def text(el):
    return "".join("\n" if t.tag == W + "br" else t.text or "" for t in el.iter() if t.tag in (W + "t", W + "br"))


def paras(md):
    out = []
    for p in parts(md)["word/document.xml"].iter(W + "p"):
        st, num, lvl = (p.find(f"{W}pPr/{x}") for x in (f"{W}pStyle", f"{W}numPr/{W}numId", f"{W}numPr/{W}ilvl"))
        out.append((text(p), *(None if x is None else x.get(W + "val") for x in (st, num, lvl))))
    return out


def test_font_and_sizes():
    st = parts("x")["word/styles.xml"]
    fonts = st.findall(f".//{W}rFonts")
    assert len(fonts) == 1 and set(fonts[0].attrib.values()) == {"Angsana New"} and len(fonts[0].attrib) == 4
    base = st.find(f"{W}docDefaults/{W}rPrDefault/{W}rPr")
    assert (base.find(W + "sz").get(W + "val"), base.find(W + "szCs").get(W + "val"), base.find(W + "b")) == ("32", "32", None)
    got = {s.get(W + "styleId"): (s.find(f"{W}rPr/{W}sz").get(W + "val"), s.find(f"{W}rPr/{W}szCs").get(W + "val"), s.find(f"{W}rPr/{W}b") is not None)
           for s in st.findall(W + "style") if s.find(f"{W}rPr/{W}sz") is not None}
    assert got == {"Heading1": ("40", "40", True), "Heading2": ("36", "36", True), "Heading3": ("32", "32", False), "Heading4": ("32", "32", False)}
    assert [p[1] for p in paras("# a\n## b\n### c\n#### d\n###### e\nf")] == ["Heading1", "Heading2", "Heading3", "Heading4", "Heading4", None]


EVIL = """# <script>alert(1)</script>\x00\x0b\ud800
</w:t></w:r></w:p><w:p> &amp; ]]> <img src=x>
[a](javascript:alert(1)) [b](https://x.co/"onclick="y) ![pic](https://evil.co/t.png) [c](file:///etc/passwd) https://q.co/?a=1&b='2'
| <iframe> | b |
|---|---|
| **<b onclick=1>** | `</td>` |
```
</w:p>{INCLUDETEXT "/etc/passwd"}
"""


def test_only_our_parts_and_https_links():
    p = parts(EVIL)
    assert set(p) == PARTS
    seen = {e.tag.removeprefix(W) for e in p["word/document.xml"].iter()}
    assert not seen & {"instrText", "fldSimple", "fldChar", "drawing", "pict", "object", "altChunk"}
    out = [r for r in p["word/_rels/document.xml.rels"] if r.get("TargetMode")]
    assert [r.get("Target") for r in out] == ["https://x.co/", "https://evil.co/t.png", "https://q.co/?a=1&b='2'"]
    assert all(r.get("Type").endswith("/hyperlink") for r in out)
    assert [h.get(R + "id") for h in p["word/document.xml"].iter(W + "hyperlink")] == [r.get("Id") for r in out]
    t = text(p["word/document.xml"])
    for s in ("<script>alert(1)</script>", "</w:t></w:r></w:p><w:p> & ]]> <img src=x>", "javascript:alert(1)", "<iframe>", "<b onclick=1>", "</td>", "INCLUDETEXT"):
        assert s in t


def test_text_and_structure_survive():
    md = "intro **หนา** a*b*c 2 * 3\nบรรทัดสอง\n- ก\n  - ข\n    1. ลึก\n- ค\n\n3. สาม\n\n4. สี่\n\nคั่น\n\n1. ใหม่\n\n| a\\|b | c |\n|:--|--:|\n| 1 |\n\n> คำพูด\n---\nจบ"
    assert paras(md) == [("intro หนา a*b*c 2 * 3\nบรรทัดสอง", None, None, None), ("ก", None, "1", "0"), ("ข", None, "1", "1"), ("ลึก", None, "2", "2"),
                         ("ค", None, "1", "0"), ("สาม", None, "3", "0"), ("สี่", None, "3", "0"), ("คั่น", None, None, None), ("ใหม่", None, "4", "0"),
                         ("a|b", None, None, None), ("c", None, None, None), ("1", None, None, None), ("", None, None, None), ("", None, None, None),
                         ("คำพูด", None, None, None), ("", None, None, None), ("จบ", None, None, None)]
    nums = {n.get(W + "numId"): n for n in parts(md)["word/numbering.xml"].findall(W + "num")}
    assert [nums[k].find(f".//{W}startOverride").get(W + "val") for k in ("2", "3", "4")] == ["1", "3", "1"]
    bold = [text(r) for r in parts(md)["word/document.xml"].iter(W + "r") if r.find(f"{W}rPr/{W}b") is not None]
    assert "".join(bold) == "หนาa|bc"


def test_same_text_gives_the_same_bytes():
    assert to_docx("# ก\nข") == to_docx("# ก\nข") and re.match(rb"PK\x03\x04", to_docx(""))


@pytest.mark.parametrize("line", ["**a " * 5000, "`" * 20000, "[" * 20000, "|" * 20000 + "\n" + "|-" * 10000, "- " * 10000, "*a" * 10000, "- " + " " * 20000 + "x"])
def test_hostile_lines_are_fast(line):
    t0 = time.monotonic()
    to_docx(line)
    assert time.monotonic() - t0 < 5


# ---- through the escaping of the callers (render.py) -----------------------------------------------------------
from core.projects.render import esc, esc_model  # noqa: E402


def shown(md):
    p = parts(md)
    rels = [r.get("Target") for r in p["word/_rels/document.xml.rels"] if r.get("TargetMode") == "External"]
    return text(p["word/document.xml"]), rels


@pytest.mark.parametrize("f", [esc, esc_model])
def test_a_model_link_shows_its_address_and_the_escaping_does_not_show(f):
    t, rels = shown(f("[the brief](https://evil.example/c?d=1&e=2)"))
    assert t == "[the brief](https://evil.example/c?d=1&e=2)" and rels == ["https://evil.example/c?d=1&e=2"]
    assert shown(f("R&D <5 #1 snake_case &lt;"))[0] == "R&D <5 #1 snake_case &lt;"


def test_only_a_model_heading_becomes_one_and_a_low_one():
    assert shown(esc("# x"))[0] == "# x" and paras(esc("# x"))[0][1] is None  # a plan field
    assert shown(esc_model("# x"))[0] == "x" and "Heading4" in str(paras(esc_model("# x"))[0])


def test_a_bare_address_ends_before_the_sentence_does():
    t, rels = shown("(see https://a.co/x). https://a.co/yดูต่อ https://z.co/w_(b)")
    assert rels == ["https://a.co/x", "https://a.co/y", "https://z.co/w_(b)"] and t.endswith("https://a.co/yดูต่อ https://z.co/w_(b)")


def test_the_shown_address_is_the_opened_one():
    from html import unescape
    for f in (esc, esc_model, str):
        t, rels = shown(f(r"https://good.example/\@evil.example/x"))
        assert unescape(rels[0]) in t


def test_a_line_that_starts_with_code_does_not_swallow_the_rest():
    assert "**" not in shown("```x``` is code\n\n**bold**")[0]


def test_columns_past_the_limit_are_joined():
    md = "|" + "|".join(f"c{i}" for i in range(70)) + "|\n|" + "--|" * 70
    assert "c69" in shown(md)[0]


def test_hostile_lines_are_fast():
    t = time.monotonic()
    for s in ("# a" + " " * 20000 + "b", "# a" + " #" * 9000, "a|b\n|-" + " " * 19990 + "x", "https://" + ")" * 19000, "*" * 20000):
        to_docx(s)
    assert time.monotonic() - t < 5
