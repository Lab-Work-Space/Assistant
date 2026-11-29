"""TASK-061 wave 4: analysis_docs (child.py stdlib parsers, tool.py host side), hostile fixtures included."""
import importlib.util
import io
import zipfile
from pathlib import Path

import pytest

from core.tools_builtin.service import ToolErr
from tests.tools_builtin._toolkit import Svc, child, env

D = Path(__file__).resolve().parents[2] / "tools" / "analysis" / "docs"
spec = importlib.util.spec_from_file_location("t_docs", D / "tool.py")
tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tool)
W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
S = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
A = 'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"'
T = 'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0"'


def zipb(members: dict, compress=zipfile.ZIP_DEFLATED) -> bytes:
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w", compress) as z:
        for k, v in members.items():
            z.writestr(k, v)
    return b.getvalue()


def parse(tmp_path, data: bytes, want=100000) -> dict:
    (tmp_path / "f").write_bytes(data)
    return child(D, "docs", {"root": str(tmp_path), "rel": "f", "want": want})


def refused(tmp_path, data, tok):
    with pytest.raises(ToolErr) as e:
        parse(tmp_path, data)
    assert e.value.token == tok


DOCX = zipb({"word/document.xml": f'<w:document {W}><w:body><w:p><w:r><w:t>Hello</w:t></w:r><w:r><w:t> world</w:t></w:r></w:p>'
             f'<w:tbl><w:tr><w:tc><w:p><w:r><w:t>a</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>b</w:t></w:r></w:p></w:tc></w:tr></w:tbl>'
             f'</w:body></w:document>'})


def test_docx(tmp_path):
    o = parse(tmp_path, DOCX)
    assert o["format"] == "docx" and o["text"] == "Hello world\na\tb"


def test_xlsx_shared_inline_and_gaps(tmp_path):
    z = zipb({"xl/workbook.xml": f'<workbook {S}><sheets><sheet name="Data" sheetId="1"/></sheets></workbook>',
              "xl/sharedStrings.xml": f'<sst {S}><si><t>foo</t></si><si><r><t>ba</t></r><r><t>r</t></r></si></sst>',
              "xl/worksheets/sheet1.xml": f'<worksheet {S}><sheetData><row r="1"><c r="A1" t="s"><v>0</v></c><c r="C1" t="s"><v>1</v></c></row>'
              f'<row r="2"><c r="A2"><v>42</v></c><c r="B2" t="inlineStr"><is><t>in</t></is></c></row></sheetData></worksheet>'})
    o = parse(tmp_path, z)
    assert o["format"] == "xlsx" and o["text"] == "--- sheet: Data ---\nfoo\t\tbar\n42\tin"


def test_pptx_order(tmp_path):
    def sl(t): return f'<p:sld xmlns:p="x" {A}><a:p><a:r><a:t>{t}</a:t></a:r></a:p></p:sld>'
    o = parse(tmp_path, zipb({"ppt/presentation.xml": "<p/>", "ppt/slides/slide10.xml": sl("ten"), "ppt/slides/slide2.xml": sl("two")}))
    assert o["format"] == "pptx" and o["text"] == "--- slide 2 ---\ntwo\n--- slide 10 ---\nten"


def test_odt(tmp_path):
    c = (f'<o {T}><text:p>Hi<text:s text:c="2"/>there<text:tab/>x</text:p><table:table><table:table-row><table:table-cell><text:p>a</text:p>'
         f'</table:table-cell><table:table-cell><text:p>b</text:p></table:table-cell></table:table-row></table:table></o>')
    z = zipb({"mimetype": "application/vnd.oasis.opendocument.text", "content.xml": c})
    o = parse(tmp_path, z)
    assert o["format"] == "odf" and o["text"] == "Hi  there\tx\na\tb"


def test_text_variants(tmp_path):
    assert parse(tmp_path, b"# md\na,b\n")["text"] == "# md\na,b\n"
    assert parse(tmp_path, "héllo".encode("utf-16"))["text"] == "héllo"
    assert parse(tmp_path, b"\xef\xbb\xbfbom")["text"] == "bom"


def test_text_refusals(tmp_path):
    refused(tmp_path, b"\x89PNG\r\n\x1a\n\x00\x00", "unsupported_type")
    refused(tmp_path, b"\xff\xfe\xfa\xd8".replace(b"\xd8", b"\xff") + b"\xff", "unsupported_type")  # invalid utf-16 / binary
    refused(tmp_path, b"ok text\x00more", "unsupported_type")
    refused(tmp_path, b"\xc3\x28 bad utf8", "unsupported_type")
    refused(tmp_path, b"\xd0\xcf\x11\xe0\xa1\xb1", "unsupported_type:legacy_office")
    refused(tmp_path, zipb({"random.txt": "x"}), "unsupported_type")
    refused(tmp_path, b"PK\x03\x04 truncated", "doc_invalid")


def test_oversize(tmp_path):
    refused(tmp_path, b"a" * ((20 << 20) + 1), "too_large")


def docx_with(xml: bytes) -> bytes:
    return zipb({"word/document.xml": xml})


def test_dtd_utf8_refused(tmp_path):
    refused(tmp_path, docx_with(b'<?xml version="1.0"?><!DOCTYPE d [<!ENTITY x "y">]><w:document ' + W.encode() + b'>&x;</w:document>'),
            "xml_dtd_refused")
    refused(tmp_path, docx_with(b'<!doctype d SYSTEM "file:///etc/passwd"><d/>'), "xml_dtd_refused")


def test_dtd_utf16_and_nul_refused(tmp_path):
    x = '<?xml version="1.0" encoding="UTF-16"?><!DOCTYPE d [<!ENTITY x "y">]><d>&x;</d>'
    refused(tmp_path, docx_with(x.encode("utf-16")), "xml_dtd_refused")
    refused(tmp_path, docx_with(x.encode("utf-16-le")), "xml_dtd_refused")
    refused(tmp_path, docx_with(x.encode("utf-32")), "xml_dtd_refused")
    refused(tmp_path, docx_with(b"<d>a\x00b</d>"), "xml_dtd_refused")


def test_billion_laughs_refused(tmp_path):
    ents = '<!ENTITY l0 "ha">' + "".join(f'<!ENTITY l{i} "&l{i-1};&l{i-1};&l{i-1};&l{i-1};&l{i-1};&l{i-1};&l{i-1};&l{i-1};&l{i-1};&l{i-1};">'
                                        for i in range(1, 10))
    refused(tmp_path, docx_with(f'<?xml version="1.0"?><!DOCTYPE lol [{ents}]><lol>&l9;</lol>'.encode()), "xml_dtd_refused")


def test_expat_layer_refuses_without_raw_check():
    """The parser is the primary control: the handlers must fire even if the byte scan is bypassed."""
    spec = importlib.util.spec_from_file_location("c_docs", D / "child.py")
    c = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(c)
    class NoUpper(bytes):
        def upper(self): return b""
    for data in (b'<!DOCTYPE d><d/>', b'<!DOCTYPE d [<!ENTITY x "y">]><d>&x;</d>', b'<!DOCTYPE d [<!ENTITY x SYSTEM "f">]><d>&x;</d>'):
        with pytest.raises(c.Refuse) as e:
            c.xml(NoUpper(data))
        assert e.value.token == "xml_dtd_refused"
    assert c.xml(b'<a xmlns="u:n"><b k="1">t</b></a>')[0].text == "t"


def test_zip_bomb_ratio(tmp_path):
    refused(tmp_path, docx_with(b"<w:document " + W.encode() + b">" + b" " * (3 << 20) + b"</w:document>"), "zip_bomb")


def test_zip_bomb_entries(tmp_path):
    z = {f"e{i}": "" for i in range(5001)}
    z["word/document.xml"] = "<d/>"
    refused(tmp_path, zipb(z, zipfile.ZIP_STORED), "zip_bomb")


def test_zip_member_cap_counts_real_bytes(tmp_path, monkeypatch):
    # incompressible data over the per-member cap; lie-proofing is by counting chunks, so shrink the cap rather than build 32 MiB
    spec = importlib.util.spec_from_file_location("c_docs2", D / "child.py")
    c = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(c)
    z = c.Zip(zipb({"word/document.xml": "x" * 1000}, zipfile.ZIP_STORED))
    with pytest.raises(c.Refuse) as e:
        z.read("word/document.xml", cap=999)
    assert e.value.token == "zip_bomb"


def test_symlink_and_duplicate_members(tmp_path):
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        zi = zipfile.ZipInfo("word/document.xml")
        zi.create_system, zi.external_attr = 3, 0o120777 << 16
        z.writestr(zi, "/etc/passwd")
    refused(tmp_path, b.getvalue(), "doc_invalid")
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr("word/document.xml", "<d/>")
        with pytest.warns(UserWarning):
            z.writestr("word/document.xml", "<d/>")
    refused(tmp_path, b.getvalue(), "doc_invalid")


def test_bad_xml_is_doc_invalid(tmp_path):
    refused(tmp_path, docx_with(b"<w:document><unclosed>"), "doc_invalid")


async def test_tool_output_truncation_and_sources(tmp_path):
    s = Svc(tmp_path, data=b"0123456789" * 300)
    res = await tool.run({"url": "https://example.com/a.txt", "max_chars": 1000}, env(s))
    assert res.ok and "format: text" in res.content and "[truncated: chars 0-1000; call again with offset=1000]" in res.content
    res = await tool.run({"url": "https://example.com/a.txt", "offset": 2000, "max_chars": 1000}, env(s))
    assert "truncated" not in res.content
    with pytest.raises(ToolErr) as e:
        await tool.run({"path": "a.txt"}, env(s))
    assert e.value.token == "invalid_source"
    with pytest.raises(ToolErr) as e:
        await tool.run({"workspace": "CT-DEV-0001", "path": "../x"}, env(s))
    assert e.value.token == "bad_path"


async def test_tool_workspace_docx(tmp_path):
    (tmp_path / "r.docx").write_bytes(DOCX)
    res = await tool.run({"workspace": "CT-DEV-0001", "path": "r.docx"}, env(Svc(tmp_path, ws=str(tmp_path))))
    assert "format: docx" in res.content and "Hello world" in res.content
