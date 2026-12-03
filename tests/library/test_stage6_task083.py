"""TASK-083 stage 6 (independent tester): exploratory probes against the built file library.
Tests marked xfail(strict) are confirmed DEFECTS: they assert the correct behaviour and fail today; when fixed they XPASS and
strict mode turns that into a failure, so the marker must be removed with the fix."""
import importlib.util
import io
import os
import zipfile
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from core.interfaces import AttachmentRef
from tests.library.harness import (CDN, FOUNDER2_CH, FOUNDER_CH, HUMAN, OTHER, PUBLIC_CH, Cat, Chan, att, build, make_docx, msg, para)

ROOT = Path(__file__).resolve().parents[2]
_s = importlib.util.spec_from_file_location("lib_child_s6", ROOT / "tools/file/library/child.py")
C = importlib.util.module_from_spec(_s)
_s.loader.exec_module(C)
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
OTHER_PRIV = 1100000000000000009


@pytest.fixture
async def e(tmp_path, db, monkeypatch):
    x = await build(tmp_path, db, monkeypatch)
    x.chans[OTHER_PRIV] = Chan(OTHER_PRIV, x.guild, False, Cat(900000000000000009))
    return x


def sv(**kw):
    return {"action": "save", "attachment": "a1", "category": "Job A", "title": "Contract", "create_category": True, **kw}


async def put(e, chan, data, cat="Job A", title="T", name="Contract.pdf"):
    e.data = data
    t = e.tctx(chan=chan)
    t.attachments = (AttachmentRef("a1", name, "application/pdf", len(data), CDN),)
    r, _ = await e.call(sv(category=cat, title=title), t)
    assert r.ok, r.error
    return r.content.split()[1].rstrip(",")


# ---- scope leakage public <-> private, private <-> private ---------------------------------------------------
async def test_scope_leak_matrix(e):
    pub = await put(e, PUBLIC_CH, b"%PDF public", "Pub", "PubDoc")
    fnd = await put(e, FOUNDER_CH, b"%PDF founder secret", "Fin", "FounderDoc")
    oth = await put(e, OTHER_PRIV, b"%PDF other private", "Fin", "OtherDoc")
    for chan, own, hidden in ((PUBLIC_CH, pub, (fnd, oth)), (FOUNDER_CH, fnd, (oth,)), (OTHER_PRIV, oth, (fnd,))):
        for h in hidden:
            for act in ("info", "send", "template_fields", "delete"):
                r, t = await e.call({"action": act, "id": h}, e.tctx(chan=chan))
                assert (r.ok, r.error) == (False, "not_found"), (chan, act, h, r.content)
            r, _ = await e.call({"action": "template_fill", "id": h, "values": [{"field": "a", "value": "b"}]}, e.tctx(chan=chan))
            assert r.error == "not_found"
            with pytest.raises(Exception) as ex:
                async with _rd(e) as rd:
                    await e.lib.stage(e.tctx(chan=chan), h, rd, 1 << 20)
            assert getattr(ex.value, "token", "") == "not_found"
        for act, extra in (("search", {"query": "doc"}), ("categories", {}), ("recent", {})):
            r, _ = await e.call({"action": act, **extra}, e.tctx(chan=chan))
            for h, name in ((fnd, "FounderDoc"), (oth, "OtherDoc")):
                if h in hidden:
                    assert name not in (r.content or "") and h not in (r.content or "")
    r, _ = await e.call({"action": "search", "query": "doc"}, e.tctx(chan=FOUNDER_CH))
    assert "PubDoc" in r.content and "FounderDoc" in r.content and "OtherDoc" not in r.content  # public is readable from private
    # a hidden category name is not even listed
    r, _ = await e.call({"action": "categories"}, e.tctx(chan=PUBLIC_CH))
    assert "Fin" not in r.content
    # on disk: private files sit under their own scope dir, never under public
    assert not any(n.startswith("F0000") and n != pub + ".pdf" for n in os.listdir(os.path.join(e.lib.root, "public", "pub")))


class _rd:
    def __init__(self, e): self.cm = e.b.rundir()
    def __enter__(self): return self.cm.__enter__()
    def __exit__(self, *a): return self.cm.__exit__(*a)
    async def __aenter__(self): return self.cm.__enter__()
    async def __aexit__(self, *a): return self.cm.__exit__(*a)


async def test_public_thread_of_private_channel_uses_parent_scope(e):
    fnd = await put(e, FOUNDER_CH, b"%PDF f", "Fin", "FDoc")
    th = Chan(1100000000000000077, e.guild, True, None, parent=e.chans[FOUNDER_CH], ctype="public_thread")
    e.chans[th.id] = th
    r, _ = await e.call({"action": "info", "id": fnd}, e.tctx(chan=th.id))
    assert r.ok  # inherits the parent's (private) scope, sees the private file
    r, _ = await e.call({"action": "info", "id": fnd}, e.tctx(chan=PUBLIC_CH))
    assert r.error == "not_found"


async def test_list_and_search_by_public_category_from_a_private_room(e):
    """categories lists public categories inside a private room, so list/search by that category must work there too."""
    await put(e, PUBLIC_CH, b"%PDF p", "Invoices", "PubInv")
    r, _ = await e.call({"action": "categories"}, e.tctx(chan=FOUNDER_CH))
    assert "Invoices" in r.content
    r, _ = await e.call({"action": "list", "category": "Invoices"}, e.tctx(chan=FOUNDER_CH))
    assert r.ok and "PubInv" in r.content, r.error


# ---- category isolation ------------------------------------------------------------------------------------
async def test_category_isolation_files_do_not_mix(e):
    a = await put(e, PUBLIC_CH, b"%PDF a1", "Job A", "InA")
    b = await put(e, PUBLIC_CH, b"%PDF b1", "Job B", "InB")
    ra, _ = await e.call({"action": "list", "category": "Job A"})
    rb_, _ = await e.call({"action": "list", "category": "Job B"})
    assert "InA" in ra.content and "InB" not in ra.content and "InB" in rb_.content and "InA" not in rb_.content
    # same bytes in two categories are two files (dedupe is per category)
    e.data = b"%PDF a1"
    r, _ = await e.call(sv(category="Job B", title="Same bytes"))
    assert r.ok and "already" not in r.content
    r, _ = await e.call(sv(category="Job B", title="Same bytes again"))
    assert "already saved" in r.content
    with open(os.path.join(e.lib.root, "public", "job-a", "_index.md"), encoding="utf-8") as fh:
        idx = fh.read()
    assert a in idx and b not in idx


async def test_latin_argument_does_not_capture_a_thai_mixed_category(e):
    await put(e, PUBLIC_CH, b"%PDF 1", "รายงาน Q1", "Thai Q1")
    e.data = b"%PDF 2"
    r, _ = await e.call(sv(category="Q1", title="Plain Q1"))
    assert r.ok
    cats = await e.ctx.db.fetch("SELECT name FROM library_categories ORDER BY id")
    assert [c["name"] for c in cats] == ["รายงาน Q1", "Q1"]


# ---- Thai --------------------------------------------------------------------------------------------------
async def test_thai_category_title_tags_search_index_send(e):
    e.data = b"%PDF thai"
    t = e.tctx()
    r, _ = await e.call(sv(category="ใบเสนอราคา ปี 2569", title="ใบเสนอราคา บริษัท เอ", description="ลูกค้าใหม่", tags=["ลูกค้า", "q1"]), t)
    assert r.ok, r.error
    cat = await e.ctx.db.fetchrow("SELECT * FROM library_categories")
    assert cat["name"] == "ใบเสนอราคา ปี 2569" and cat["slug"].startswith(("c-", "2569")) or cat["slug"] == "2569"
    for q, kw in (("เสนอราคา", {}), ("ลูกค้า", {}), ("ใหม่", {}), ("เสนอราคา", {"category": "ใบเสนอราคา ปี 2569"})):
        r, _ = await e.call({"action": "search", "query": q, **kw})
        assert r.ok and "ใบเสนอราคา บริษัท เอ" in r.content, (q, r.content)
    r, _ = await e.call({"action": "list", "category": "ใบเสนอราคา ปี 2569"})
    assert "F00001" in r.content
    with open(os.path.join(e.lib.root, "public", cat["slug"], "_index.md"), encoding="utf-8") as fh:
        idx = fh.read()
    assert "ใบเสนอราคา บริษัท เอ" in idx and "F00001.pdf" in idx
    r, t = await e.call({"action": "send", "id": "F00001"})
    assert r.ok and t.sink.files[0][1] == b"%PDF thai"


async def test_two_thai_categories_get_distinct_folders(e):
    await put(e, PUBLIC_CH, b"%PDF 1", "บัญชี", "A")
    await put(e, PUBLIC_CH, b"%PDF 2", "การเงิน", "B")
    slugs = [r["slug"] for r in await e.ctx.db.fetch("SELECT slug FROM library_categories")]
    assert len(set(slugs)) == 2 and all(os.path.isdir(os.path.join(e.lib.root, "public", s)) for s in slugs)


# ---- recent-file selection -----------------------------------------------------------------------------------
async def test_recent_order_labels_second_attachment_and_cap(e):
    e.app.bots = {"somo": NS(user=NS(id=555))}
    ch = e.chans[PUBLIC_CH]
    from datetime import datetime, timezone
    ch.msgs = {
        200000000000000001: msg(200000000000000001, [att("old.pdf", 10)], HUMAN, datetime(2026, 12, 1, 1, 0, tzinfo=timezone.utc)),
        200000000000000002: msg(200000000000000002, [att("n1.xlsx", 20), att("n2.docx", 30)], 555, datetime(2026, 12, 3, 5, 0, tzinfo=timezone.utc)),
    }
    r, _ = await e.call({"action": "recent", "history": 1})
    assert r.content.count("\n") == 1 and r.content.startswith("200000000000000002.1 · bot:somo · 2026-12-03 12:00 · xlsx")  # +7h Bangkok
    assert "200000000000000001" not in r.content
    r, _ = await e.call({"action": "recent"})
    assert [ln.split(" · ")[0] for ln in r.content.splitlines()] == ["200000000000000002.1", "200000000000000002.2", "200000000000000001.1"]
    r, _ = await e.call({"action": "save", "recent": "200000000000000002.2", "category": "R", "title": "second", "create_category": True},
                        e.tctx(attachments=()))
    assert r.ok
    row = await e.ctx.db.fetchrow("SELECT orig_name, ext, source FROM library_files")
    assert (row["orig_name"], row["ext"], row["source"]) == ("n2.docx", "docx", "recent")


async def test_recent_save_in_tainted_run_refused(e):
    e.chans[PUBLIC_CH].msgs = {200000000000000001: msg(200000000000000001, [att("a.pdf", 10)], HUMAN)}
    t = e.tctx(attachments=())
    r, _ = await e.call({"action": "search", "query": "x"}, t)
    r, _ = await e.call({"action": "save", "recent": "200000000000000001.1", "category": "R", "title": "x", "create_category": True}, t)
    assert r.error == "tainted_run"


# ---- send size fallback --------------------------------------------------------------------------------------
async def test_send_exactly_at_limit_posts_and_one_over_falls_back(e):
    await put(e, PUBLIC_CH, b"x" * 100, "Big", "Big")
    e.guild.filesize_limit = 100
    r, t = await e.call({"action": "send", "id": "F00001"})
    assert r.ok and r.content == "posted F00001, 100 bytes" and len(t.sink.files) == 1
    e.guild.filesize_limit = 99
    r, t = await e.call({"action": "send", "id": "F00001"})
    assert r.error == "too_large_for_discord" and not t.sink.files
    # drive failed / too_large status gives no link
    for st in ("failed", "too_large", "pending", "not_configured"):
        await e.ctx.db.execute("UPDATE library_files SET drive_status=?1 WHERE id=1", st)
        assert (await e.call({"action": "send", "id": "F00001"}))[0].error == "too_large_for_discord"


# ---- template fill on real-world docx shapes ----------------------------------------------------------------
def word_doc(body: str, extra=None, headers=None) -> bytes:
    """Shape of a Word-saved file: standalone decl, mc namespaces, proofErr, bookmarks, rPr, tabs, tables."""
    ns = (W + ' xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006" xmlns:w14="http://schemas.microsoft.com/office/word/2010/wordml"'
          ' mc:Ignorable="w14"')
    parts = {
        "[Content_Types].xml": '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                               '<Default Extension="xml" ContentType="application/xml"/></Types>',
        "_rels/.rels": '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"/>',
        "word/document.xml": f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<w:document {ns}><w:body>{body}<w:sectPr/></w:body></w:document>',
        **{k: f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:ftr {ns}>{v}</w:ftr>' for k, v in (headers or {}).items()},
        **(extra or {}),
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for k, v in parts.items():
            z.writestr(k, v)
    return buf.getvalue()


def run_fill(tmp_path, data, values, fmt="docx"):
    (tmp_path / f"t.{fmt}").write_bytes(data)
    (tmp_path / "w").mkdir(exist_ok=True)
    return C.do_fill({"root": str(tmp_path), "rel": f"t.{fmt}", "fmt": fmt, "values": values, "allow_missing": False, "work": str(tmp_path / "w")}), \
        tmp_path / "w" / f"out.{fmt}"


def member(path, name="word/document.xml") -> str:
    with zipfile.ZipFile(path) as z:
        return z.read(name).decode()


def test_word_shape_split_runs_proofing_table_tab_header_field(tmp_path):
    body = (
        '<w:bookmarkStart w:id="0" w:name="_GoBack"/>'
        '<w:p><w:pPr><w:jc w:val="center"/></w:pPr><w:r><w:rPr><w:b/><w:sz w:val="28"/></w:rPr><w:t>Invoice </w:t></w:r>'
        '<w:r><w:rPr><w:b/></w:rPr><w:t>{{</w:t></w:r><w:proofErr w:type="spellStart"/><w:r><w:rPr><w:b/></w:rPr><w:t>inv</w:t></w:r>'
        '<w:r><w:rPr><w:b/></w:rPr><w:t>_no</w:t></w:r><w:proofErr w:type="spellEnd"/><w:r><w:rPr><w:b/></w:rPr><w:t>}}</w:t></w:r></w:p>'
        '<w:tbl><w:tr><w:tc><w:p><w:r><w:t xml:space="preserve">Customer: </w:t></w:r><w:r><w:tab/></w:r><w:r><w:t>{{ ลูกค้า }}</w:t></w:r></w:p></w:tc>'
        '<w:tc><w:p><w:r><w:t>Total {{total}} &amp; tax {{tax}}</w:t></w:r></w:p></w:tc></w:tr></w:tbl>'
        '<w:p><w:r><w:t>Note:</w:t></w:r><w:r><w:t>{{note}}</w:t></w:r></w:p>'
        '<w:bookmarkEnd w:id="0"/>'
    )
    footer = ('<w:p><w:r><w:t xml:space="preserve">Page </w:t></w:r><w:r><w:fldChar w:fldCharType="begin"/></w:r>'
              '<w:r><w:instrText xml:space="preserve"> PAGE </w:instrText></w:r><w:r><w:fldChar w:fldCharType="separate"/></w:r>'
              '<w:r><w:t>1</w:t></w:r><w:r><w:fldChar w:fldCharType="end"/></w:r><w:r><w:t> of {{company}}</w:t></w:r></w:p>')
    data = word_doc(body, headers={"word/footer1.xml": footer})
    out, path = run_fill(tmp_path, data, {"inv_no": "INV-9", "ลูกค้า": "บริษัท เอ จำกัด", "total": "1,000", "tax": "<70>", "note": "line1\nline2",
                                          "company": "ACME"})
    assert out["missing"] == [] and out["filled"] == 6 and out["unused"] == 0
    doc, ftr = member(path), member(path, "word/footer1.xml")
    assert "INV-9" in doc and "บริษัท เอ จำกัด" in doc and "1,000 &amp; tax &lt;70&gt;" in doc and "<w:br/>" in doc and "{{" not in doc
    assert "ACME" in ftr and "PAGE" in ftr and "{{" not in ftr
    assert "<w:b/>" in doc and '<w:sz w:val="28"/>' in doc  # first run's formatting kept
    C.parse_xml(doc.encode()), C.parse_xml(ftr.encode())


def test_xlsx_real_shape_sharedstrings_numbers_and_formulas(tmp_path):
    ss = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" count="3" uniqueCount="3">'
          '<si><t>Customer</t></si><si><r><rPr><b/></rPr><t xml:space="preserve">Dear </t></r><r><t>{{name}}</t></r></si>'
          '<si><t>{{amount}}</t><phoneticPr fontId="1"/></si></sst>')
    sheet = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
             '<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c></row><row r="2"><c r="A2"><f>SUM(1,2)</f><v>3</v></c>'
             '<c r="B2" t="s"><v>2</v></c><c r="C2" t="inlineStr"><is><t>{{inline}}</t></is></c></row></sheetData></worksheet>')
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>')
        z.writestr("_rels/.rels", '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"/>')
        z.writestr("xl/workbook.xml", '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"/>')
        z.writestr("xl/sharedStrings.xml", ss)
        z.writestr("xl/worksheets/sheet1.xml", sheet)
    out, path = run_fill(tmp_path, buf.getvalue(), {"name": "สมชาย", "amount": "5,000", "inline": "x & y"}, "xlsx")
    assert out["filled"] == 3 and out["missing"] == []
    s, sh = member(path, "xl/sharedStrings.xml"), member(path, "xl/worksheets/sheet1.xml")
    assert "สมชาย" in s and "5,000" in s and "<phoneticPr" in s and "x &amp; y" in sh and "<f>SUM(1,2)</f>" in sh


def test_body_text_after_a_field_is_not_scanned_as_a_field_instruction(tmp_path):
    body = ('<w:p><w:r><w:fldChar w:fldCharType="begin"/></w:r><w:r><w:instrText xml:space="preserve"> TOC \\o "1-3" \\h </w:instrText></w:r>'
            '<w:r><w:fldChar w:fldCharType="end"/></w:r></w:p>' + para("Import permit for {{item}}. Click the link below."))
    out, path = run_fill(tmp_path, word_doc(body), {"item": "steel"})
    assert out["filled"] == 1


def test_hyperlink_field_with_url_containing_link_word_is_fine(tmp_path):
    body = ('<w:p><w:r><w:fldChar w:fldCharType="begin"/></w:r><w:r><w:instrText> HYPERLINK "https://x.example/" </w:instrText></w:r>'
            '<w:r><w:fldChar w:fldCharType="end"/></w:r></w:p>' + para("Hello {{name}}"))
    out, _ = run_fill(tmp_path, word_doc(body), {"name": "A"})
    assert out["filled"] == 1


def test_attached_template_external_relationship_is_refused_by_design(tmp_path):
    rel = ('<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
           '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/attachedTemplate" '
           'Target="file:///C:/Users/x/Normal.dotm" TargetMode="External"/></Relationships>')
    with pytest.raises(C.Refuse):
        run_fill(tmp_path, word_doc(para("{{a}}"), {"word/_rels/settings.xml.rels": rel}), {"a": "b"})


# ---- end to end through the tool: approver saves a Word-shaped template, a member fills it in a private room -------------
async def test_end_to_end_template_issue_in_private_room_and_save_output(e):
    e.data = word_doc(para("Dear {{name}}"))
    t = e.tctx(chan=PUBLIC_CH)
    t.attachments = (AttachmentRef("a1", "Offer.docx", DOCX, len(e.data), CDN),)
    t.human_text = "save as template"
    r, _ = await e.call({"action": "save", "attachment": "a1", "category": "แม่แบบ", "title": "Offer"}, t)
    assert r.ok, r.error
    r, t = await e.call({"action": "template_fill", "id": "F00001", "values": [{"field": "name", "value": "นายเอ"}], "filename": "offer-9",
                         "save_category": "Offers", "create_category": True, "title": "Offer 9"}, e.tctx(chan=FOUNDER_CH))
    assert r.ok, r.error
    assert t.sink.files[0][0] == "offer-9.docx" and "นายเอ".encode() in zipfile.ZipFile(io.BytesIO(t.sink.files[0][1])).read("word/document.xml")
    row = await e.ctx.db.fetchrow("SELECT scope, source, drive_status FROM library_files WHERE id=2")
    assert row["scope"].startswith("cat-") and row["source"] == "template_fill"  # output saved in the PRIVATE scope, not public
    r, _ = await e.call({"action": "info", "id": "F00002"}, e.tctx(chan=PUBLIC_CH))
    assert r.error == "not_found"
