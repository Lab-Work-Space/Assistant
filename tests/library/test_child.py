"""TASK-083 template child (spec 3.8 Z1-Z4, run-split algorithm; Gate 1 G1T083-09, -10): fill, fields, refusals, CPU bench."""
import importlib.util
import io
import json
import time
import zipfile
from pathlib import Path

import pytest

from tests.library.harness import make_docx, para
from tests.tools_builtin._toolkit import child as run_child

ROOT = Path(__file__).resolve().parents[2]
_s = importlib.util.spec_from_file_location("lib_child", ROOT / "tools/file/library/child.py")
C = importlib.util.module_from_spec(_s)
_s.loader.exec_module(C)
CHILD_DIR = ROOT / "tools/file/library"
W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
HYPER = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink"


def rels(rel_xml: str) -> dict:
    return {"word/_rels/document.xml.rels": f'<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">{rel_xml}</Relationships>'}


def fill(tmp_path, data: bytes, values=None, fmt="docx", allow_missing=False):
    (tmp_path / f"t.{fmt}").write_bytes(data)
    (tmp_path / "w").mkdir(exist_ok=True)
    out = C.do_fill({"root": str(tmp_path), "rel": f"t.{fmt}", "fmt": fmt, "values": values or {}, "allow_missing": allow_missing,
                     "work": str(tmp_path / "w")})
    return out, tmp_path / "w" / f"out.{fmt}"


def fields(tmp_path, data: bytes, fmt="docx"):
    (tmp_path / f"t.{fmt}").write_bytes(data)
    return C.do_fields({"root": str(tmp_path), "rel": f"t.{fmt}", "fmt": fmt})


def part(path, name="word/document.xml") -> str:
    with zipfile.ZipFile(path) as z:
        return z.read(name).decode("utf-8")


def refused(tmp_path, data, token="template_invalid", fmt="docx"):
    with pytest.raises(C.Refuse) as e:
        fields(tmp_path, data, fmt)
    assert e.value.token == token


# ---- fill ------------------------------------------------------------------------------------------------
def test_placeholder_split_over_three_runs(tmp_path):
    d = make_docx(para("Dear {", "{na", "me}}, hello"))
    out, p = fill(tmp_path, d, {"name": "Somchai"})
    assert out == {"ok": True, "missing": [], "filled": 1, "unused": 0}
    x = part(p)
    assert "Somchai" in x and "{{" not in x and ", hello" in x and "Dear " in x


def test_header_footer_and_textbox(tmp_path):
    box = '<w:p><w:r><w:pict><w:txbxContent><w:p><w:r><w:t>{{boxed}}</w:t></w:r></w:p></w:txbxContent></w:pict></w:r></w:p>'
    d = make_docx(box, headers={"word/header1.xml": para("H {{hdr}}"), "word/footer1.xml": para("F {{ftr}}")})
    assert fields(tmp_path, d)["fields"] == ["boxed", "ftr", "hdr"]
    out, p = fill(tmp_path, d, {"boxed": "B", "hdr": "H1", "ftr": "F1"})
    assert out["filled"] == 3
    assert "B" in part(p) and "H1" in part(p, "word/header1.xml") and "F1" in part(p, "word/footer1.xml")


def test_newline_becomes_br_and_specials_escaped(tmp_path):
    out, p = fill(tmp_path, make_docx(para("{{v}}")), {"v": "a<b>&c\nline2"})
    x = part(p)
    assert "a&lt;b&gt;&amp;c</w:t><w:br/><w:t xml:space=\"preserve\">line2" in x
    C.parse_xml(x.encode())  # still well-formed


def test_thai_name_with_combining_marks(tmp_path):
    name = "ชื่อลูกค้า"  # contains U+0E37 and U+0E49 marks that Python \w misses
    d = make_docx(para("{{" + name + "}}"))
    assert fields(tmp_path, d)["fields"] == [name]
    out, p = fill(tmp_path, d, {name: "สมชาย"})
    assert "สมชาย" in part(p) and out["filled"] == 1


def test_invalid_name_left_untouched_and_counted(tmp_path):
    d = make_docx(para("{{bad name}} {{ok}} {{a-b}}"))
    r = fields(tmp_path, d)
    assert r["fields"] == ["ok"] and r["invalid"] == 2
    out, p = fill(tmp_path, d, {"ok": "X"})
    assert "{{bad name}}" in part(p) and "{{a-b}}" in part(p) and "X" in part(p)


def test_missing_with_and_without_allow_missing(tmp_path):
    d = make_docx(para("{{a}} {{b}}"))
    out, p = fill(tmp_path, d, {"a": "1"})
    assert out["missing"] == ["b"] and not p.exists()  # nothing written
    out, p = fill(tmp_path, d, {"a": "1"}, allow_missing=True)
    assert out["missing"] == ["b"] and "1 " in part(p) and "{{b}}" not in part(p)


def test_unused_values_counted_and_keys_nfc_normalised(tmp_path):
    out, _ = fill(tmp_path, make_docx(para("{{ok}}")), {"ok": "1", "zzz": "u"})
    assert (out["filled"], out["unused"]) == (1, 1)
    # a Thai name typed with the marks in another order is still the same NFC key
    name = "\u0e0a\u0e37\u0e48\u0e2d"
    out, p = fill(tmp_path, make_docx(para("{{" + name + "}}")), {name: "x"})
    assert out["filled"] == 1


def test_output_namelist_equals_input_and_preserves_other_bytes(tmp_path):
    d = make_docx(para("{{a}}"), extra={"word/media/x.png": "PNGDATA", "word/styles.xml": "<s/>"})
    out, p = fill(tmp_path, d, {"a": "1"})
    with zipfile.ZipFile(io.BytesIO(d)) as a, zipfile.ZipFile(p) as b:
        assert a.namelist() == b.namelist()
        assert a.read("word/styles.xml") == b.read("word/styles.xml") and a.read("word/media/x.png") == b.read("word/media/x.png")


def XL(shared: str, sheet: str = "<sheetData/>") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("[Content_Types].xml", '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>')
        z.writestr("_rels/.rels", '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="r" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>')
        z.writestr("xl/workbook.xml", "<workbook/>")
        z.writestr("xl/sharedStrings.xml", f"<sst>{shared}</sst>")
        z.writestr("xl/worksheets/sheet1.xml", f"<worksheet>{sheet}</worksheet>")
    return buf.getvalue()


def test_xlsx_rich_runs_rph_skipped_inline_string(tmp_path):
    shared = '<si><r><t>Hi {{na</t></r><r><t>me}}!</t></r><rPh sb="0" eb="1"><t>{{phonetic}}</t></rPh></si>'
    sheet = '<sheetData><row><c t="inlineStr"><is><t>Due {{when}}</t></is></c></row></sheetData>'
    d = XL(shared, sheet)
    assert fields(tmp_path, d, "xlsx")["fields"] == ["name", "when"]
    out, p = fill(tmp_path, d, {"name": "Bo", "when": "Fri"}, fmt="xlsx")
    assert "Hi Bo" in part(p, "xl/sharedStrings.xml") and "{{phonetic}}" in part(p, "xl/sharedStrings.xml")
    assert "Due Fri" in part(p, "xl/worksheets/sheet1.xml")


# ---- Z1-Z4 refusals -----------------------------------------------------------------------------------------
def test_not_a_zip_and_wrong_main_part(tmp_path):
    refused(tmp_path, b"not a zip")
    refused(tmp_path, XL("<si/>"), fmt="docx")  # an xlsx given as docx: no word/document.xml


def test_docx_without_w_namespace_refused(tmp_path):
    refused(tmp_path, make_docx(para("x"), extra={"word/document.xml": "<document><body/></document>"}))


def test_dotdot_name_vbaproject_embeddings_altchunk_macro(tmp_path):
    ok = para("{{a}}")
    for extra in ({"word/../evil.xml": "x"}, {"word/vbaProject.bin": "x"}, {"word/embeddings/o.bin": "x"}, {"word/activeX/a.xml": "x"},
                  {"xl/externalLinks/e.xml": "x"}, {"xl/connections.xml": "x"}, {"xl/queryTables/q.xml": "x"},
                  {"[Content_Types].xml": '<Types><Override ContentType="application/vnd.ms-word.document.macroEnabled.main+xml"/></Types>'}):
        refused(tmp_path, make_docx(ok, extra=extra))
    refused(tmp_path, make_docx('<w:altChunk r:id="x" xmlns:r="urn:r"/>'))


def test_duplicate_member_names_case_insensitive(tmp_path):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("word/document.xml", "<a/>")
        z.writestr("WORD/Document.xml", "<a/>")
    refused(tmp_path, buf.getvalue())


def test_too_many_members(tmp_path):
    refused(tmp_path, make_docx(para("x"), extra={f"word/m{i}.bin": "x" for i in range(1001)}))


def test_zip_bomb_part_and_total_caps_count_real_bytes(tmp_path, monkeypatch):
    monkeypatch.setattr(C, "PART_CAP", 200)
    refused(tmp_path, make_docx(para("x" * 600)), token="template_too_large")
    monkeypatch.setattr(C, "PART_CAP", 30 << 20)
    monkeypatch.setattr(C, "TOTAL_CAP", 1500)
    refused(tmp_path, make_docx(para("x" * 3000)), token="template_too_large")


def test_lying_declared_size_never_inflates_past_the_cap(tmp_path):
    """G1T083-09a: a header that understates file_size is not trusted. Reads stop at the declared size, the CRC then fails,
    and main() maps any zipfile error to template_invalid."""
    raw = bytearray(make_docx(para("y" * 2000)))
    z = zipfile.ZipFile(io.BytesIO(bytes(raw)))
    infos = z.infolist()
    for i in infos:
        i.file_size = 10
    with pytest.raises((C.Refuse, zipfile.BadZipFile)):
        C.validate(z, infos, "docx")


@pytest.mark.parametrize("xml", [
    '<!DOCTYPE d [<!ENTITY e "x">]><w:document xmlns:w="%s"/>' % W,
    '<?xml-stylesheet href="x"?><w:document xmlns:w="%s"/>' % W,
    '<w:document xmlns:w="%s"><unclosed></w:document>' % W,
])
def test_doctype_pi_and_malformed_refused(tmp_path, xml):
    refused(tmp_path, make_docx(para("x"), extra={"word/document.xml": xml}))


def test_doctype_in_rels_refused(tmp_path):
    refused(tmp_path, make_docx(para("x"), extra={"_rels/.rels": '<!DOCTYPE r [<!ENTITY e "x">]><Relationships/>'}))


def test_external_relationships_g1t083_10(tmp_path):
    ok = para("{{a}}")

    def ext(typ, target):
        return rels(f'<Relationship Id="r1" Type="{typ}" Target="{target}" TargetMode="External"/>')
    refused(tmp_path, make_docx(ok, extra=ext("http://schemas.openxmlformats.org/officeDocument/2006/relationships/attachedTemplate", "https://x.example/t.dotm")))
    refused(tmp_path, make_docx(ok, extra=ext(HYPER, "file:///etc/hosts")))
    refused(tmp_path, make_docx(ok, extra=ext(HYPER, "\\\\server\\share\\a")))
    refused(tmp_path, make_docx(ok, extra=ext(HYPER, "ftp://x.example/")))
    refused(tmp_path, make_docx(ok, extra=ext(HYPER + "x", "https://x.example/")))  # Type must equal exactly
    for good in ("https://x.example/", "http://x.example/", "mailto:a@b.example"):
        assert fields(tmp_path, make_docx(ok, extra=ext(HYPER, good)))["fields"] == ["a"]
    strict = "http://purl.oclc.org/ooxml/officeDocument/relationships/hyperlink"
    assert fields(tmp_path, make_docx(ok, extra=ext(strict, "https://x.example/")))["fields"] == ["a"]


def test_rels_attributes_come_from_the_parse_not_a_substring(tmp_path):
    """G1T083-09c: the text 'External' in a Target or a comment must not trigger or hide anything."""
    ok = para("{{a}}")
    benign = rels(f'<Relationship Id="r1" Type="{HYPER}" Target="https://x.example/TargetMode=&quot;External&quot;"/>')
    assert fields(tmp_path, make_docx(ok, extra=benign))["fields"] == ["a"]
    spaced = rels("<Relationship  Id='r1'  TargetMode = 'External' Type='http://x/attachedTemplate' Target='https://x.example/'/>")
    refused(tmp_path, make_docx(ok, extra=spaced))  # single quotes and spacing: a substring match would miss it


@pytest.mark.parametrize("instr", ["DDE c:\\\\windows\\\\system32\\\\cmd.exe", " dde ", "DDEAUTO x", "INCLUDETEXT x", "INCLUDEPICTURE x",
                                   "link Word.Document.12 x", "IMPORT x"])
def test_field_instructions_refused_case_insensitive(tmp_path, instr):
    body = f'<w:p><w:r><w:instrText>{instr}</w:instrText></w:r></w:p>' + para("{{a}}")
    refused(tmp_path, make_docx(body))


def test_field_instruction_split_over_runs_and_fldsimple(tmp_path):
    split = '<w:p><w:r><w:instrText>DD</w:instrText></w:r><w:r><w:instrText>E auto</w:instrText></w:r></w:p>'
    refused(tmp_path, make_docx(split))
    refused(tmp_path, make_docx(f'<w:p><w:fldSimple w:instr="INCLUDETEXT x"><w:r><w:t>t</w:t></w:r></w:fldSimple></w:p>'))
    ok = '<w:p><w:r><w:instrText>HYPERLINK "https://x.example/"</w:instrText></w:r></w:p>' + para("{{a}}")
    assert fields(tmp_path, make_docx(ok))["fields"] == ["a"]  # HYPERLINK contains LINK but is not the LINK field


def test_every_filled_part_is_parsed_before_the_regex_pass(tmp_path):
    bad = make_docx(para("{{a}}"), headers={"word/header1.xml": ""})
    z = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(bad)) as a, zipfile.ZipFile(z, "w") as b:
        for n in a.namelist():
            b.writestr(n, a.read(n) if n != "word/header1.xml" else b'<w:hdr xmlns:w="%s"><w:p>{{x}}' % W.encode())
    refused(tmp_path, z.getvalue())


def test_output_is_well_formed_for_hostile_values(tmp_path):
    out, p = fill(tmp_path, make_docx(para("{{v}}")), {"v": "]]></w:t><w:script>\x00\x1f&#0;"})
    C.parse_xml(part(p).encode())
    assert "<w:script>" not in part(p)


def test_child_json_protocol_through_subprocess(tmp_path):
    (tmp_path / "w").mkdir()
    (tmp_path / "t.docx").write_bytes(make_docx(para("{{a}} {{b}}")))
    ex = {"root": str(tmp_path), "rel": "t.docx", "fmt": "docx"}
    assert run_child(CHILD_DIR, "tpl_fields", ex)["fields"] == ["a", "b"]
    out = run_child(CHILD_DIR, "tpl_fill", {**ex, "values": {"a": "1", "b": "2"}, "allow_missing": False, "work": str(tmp_path / "w")})
    assert out == {"ok": True, "missing": [], "filled": 2, "unused": 0}
    (tmp_path / "t.docx").write_bytes(b"junk")
    from core.tools_builtin.service import ToolErr
    with pytest.raises(ToolErr) as e:
        run_child(CHILD_DIR, "tpl_fields", ex)
    assert e.value.token == "template_invalid"
    with pytest.raises(ToolErr):
        run_child(CHILD_DIR, "tpl_fields", {**ex, "fmt": "pdf"})


# ---- CPU bench (G1T083-09g): each must finish quickly or fail closed ----------------------------------------------
def test_bench_200kb_single_run(tmp_path):
    t = time.monotonic()
    out, p = fill(tmp_path, make_docx(para("x" * 200_000 + "{{a}}" + "y" * 10)), {"a": "Z"})
    assert out["filled"] == 1 and time.monotonic() - t < 5


def test_bench_20000_runs_one_paragraph(tmp_path):
    runs = ["{{", "a", "}}"] + ["q"] * 20_000
    t = time.monotonic()
    out, p = fill(tmp_path, make_docx(para(*runs)), {"a": "Z"})
    assert out["filled"] == 1 and time.monotonic() - t < 10


def test_bench_node_cap_fails_closed(tmp_path, monkeypatch):
    monkeypatch.setattr(C, "NODE_CAP", 1000)
    refused(tmp_path, make_docx(para(*["t"] * 1500)), token="template_too_large")


def test_bench_many_open_braces_is_linear(tmp_path):
    t = time.monotonic()
    out = fields(tmp_path, make_docx(para("{{ " * 50_000 + " " * 50_000 + "{{ok}}")))
    assert out["fields"] == ["ok"] and time.monotonic() - t < 10


def test_bench_30mib_part_fails_closed(tmp_path):
    """A 30 MiB part of <w:t> nodes in one paragraph: the node cap stops it (template_too_large), never a hang."""
    body = "<w:p>" + "<w:r><w:t>a</w:t></w:r>" * 1_300_000 + "</w:p>"  # ~ 30 MiB
    d = make_docx(body)
    t = time.monotonic()
    with pytest.raises(C.Refuse) as e:
        fields(tmp_path, d)
    assert e.value.token in ("template_too_large", "template_invalid") and time.monotonic() - t < 60


# ---- Gate 2 (docs/security/2026-12-03-gate2-task083.md) ---------------------------------------------------------------
def test_g2t083_01_case_variants_and_every_xml_member(tmp_path):
    ok = para("{{a}}")
    ext = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/attachedTemplate"
    R = '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">%s</Relationships>'
    bad_rel = R % f'<Relationship Id="r1" Type="{ext}" Target="https://x.example/t.dotm" TargetMode="External"/>'
    root = lambda t: R % f'<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="{t}"/>'  # noqa: E731
    instr = f'<w:document xmlns:w="{W}"><w:body><w:p><w:r><w:instrText>DDEAUTO x</w:instrText></w:r></w:p></w:body></w:document>'
    probes = [
        {"word/_rels/document.xml.RELS": bad_rel},
        {"xl/Connections.xml": "x"},
        {"word/VBAProject.bin": "x"},
        {"[Content_Types].xml": '<Types><Override ContentType="application/vnd.ms-word.document.MACROENABLED.main+xml"/></Types>'},
        {"word/comments.xml": instr},
        {"_rels/.rels": root("word/document2.xml"), "word/document2.xml": instr},
        {"word/header1.xml": f'<w:hdr xmlns:w="{W}"><w:altChunk/></w:hdr>'},
        {"word/other.xml": "<unclosed>"},
    ]
    for extra in probes:
        refused(tmp_path, make_docx(ok, extra=extra))
    assert fields(tmp_path, make_docx(ok, extra={"_rels/.rels": root("/word/document.xml")}))["fields"] == ["a"]


def test_g2t083_02_text_after_a_field_is_body_text(tmp_path):
    body = ('<w:p><w:r><w:instrText> PAGE </w:instrText></w:r><w:r><w:t>see the link and {{a}} import</w:t></w:r></w:p>')
    d = make_docx(body)
    assert fields(tmp_path, d)["fields"] == ["a"]
    out, p = fill(tmp_path, d, {"a": "Z"})
    assert out["filled"] == 1 and "see the link and Z import" in part(p)
