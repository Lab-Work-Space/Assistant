"""TASK-063-D: doc_create (spec 16.1, G063-05, G063-08). OOXML child runs unsandboxed via subprocess; the PDF child runs with .venv-tools.
The bot/test process never imports fpdf2, uharfbuzz or PIL."""
import asyncio
import hashlib
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace as NS
from xml.dom import minidom

import pytest

from core.tools_builtin import pins, run as trun, service
from core.tools_builtin.service import ToolErr

D = Path(__file__).resolve().parents[2] / "tools" / "doc" / "create"
ROOT = D.parents[2]
VPY = ROOT / ".venv-tools" / "bin" / "python"
spec = importlib.util.spec_from_file_location("t_doc_create", D / "tool.py")
tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tool)
needs_venv = pytest.mark.skipif(not VPY.exists() or pins.verify("fpdf2") is None or pins.verify("uharfbuzz") is None, reason="pdf pins not installed")

SECRET = "sk-ant-api03-abcdefghijklmnopqrstuvwxyz0123456789"
EVIL = "\"><w:r>&'"
BLOCKS = [{"type": "heading", "text": "หัวข้อ " + EVIL, "level": 2}, {"type": "paragraph", "text": "สวัสดี\nบรรทัดสอง =1+1"},
          {"type": "bullets", "items": ["ก", "ข"]}, {"type": "numbered", "items": ["หนึ่ง"]}, {"type": "numbered", "items": ["หนึ่งอีกครั้ง"]},
          {"type": "table", "header": True, "rows": [["ชื่อ", EVIL], ["x"]]}, {"type": "page_break"}, {"type": "paragraph", "text": "จบ"}]
SHEETS = [{"name": "ชีต\"&<'x", "header": True, "rows": [["ชื่อ", "เลข", "tel"], ["=1+1", "12.5", "0812345678"], ['=HYPERLINK("http://x")', "-0", "123456789012345678"], [EVIL]]}]
SLIDES = [{"title": "สไลด์ " + EVIL, "bullets": ["หนึ่ง\nสอง", EVIL]}, {"title": "", "bullets": []}]


class Sink:
    def __init__(self): self.files = []

    async def send_file(self, name, data, content=""):
        self.files.append((name, data))
        return 77


class Svc:
    """Fake host service: real child.py through a subprocess, real rundir layout."""
    def __init__(self, tmp, corrupt=None):
        self.tmp, self.corrupt = tmp, corrupt

    def rundir(self, work=False):
        d = self.tmp / "rd"
        shutil.rmtree(d, ignore_errors=True)
        for k in ("dl", "home", "tmp", "work"):
            (d / k).mkdir(parents=True)
        rd = NS(root=str(d), dl=str(d / "dl"), home=str(d / "home"), tmp=str(d / "tmp"), work=str(d / "work"), writes=())
        return _Ctx(rd)

    async def parse(self, rd, tool_dir, kind, inp, extra=None, read=None, timeout=30, cpu_s=25, **kw):
        if self.corrupt is not None:
            Path(extra["work"], f"out.{kind}").write_bytes(self.corrupt)
            return {"ok": True}
        p = subprocess.run([sys.executable, "-I", "-S", "-B", os.path.join(str(tool_dir), "child.py")], capture_output=True, timeout=60,
                           input=(json.dumps({"kind": kind, "input": inp, "extra": extra}) + "\n").encode())
        out = json.loads(p.stdout.decode().strip().splitlines()[-1])
        if not out["ok"]:
            raise ToolErr(out["error"])
        return out


class _Ctx:
    def __init__(self, v): self.v = v
    def __enter__(self): return self.v
    def __exit__(self, *a): return False


class Log:
    def __init__(self): self.recs = []
    def write_log(self, system, event, level="INFO", **f): self.recs.append((event, level, f))


def mkenv(tmp, **kw):
    sink = Sink()
    return NS(tctx=NS(sink=sink), app=NS(log=Log()), svc=Svc(tmp, **kw)), sink


def go(tmp, **a):
    env, sink = mkenv(tmp)
    r = asyncio.run(tool.run(a, env))
    return r, sink.files[0][1], env


def zmembers(data):
    z = zipfile.ZipFile(io.BytesIO(data))
    return z, {n: z.read(n).decode() for n in z.namelist()}


CASES = [("docx", {"blocks": BLOCKS, "title": "ชื่อเรื่อง " + EVIL}), ("xlsx", {"sheets": SHEETS}), ("pptx", {"slides": SLIDES})]


@pytest.mark.parametrize("fmt,body", CASES)
def test_parts_list_exact_and_safe(tmp_path, fmt, body):
    r, data, env = go(tmp_path, format=fmt, **body)
    z, parts = zmembers(data)
    doc = tool._doc({"format": fmt, **body})[1]
    assert z.namelist() == tool.ooxml_members(fmt, doc)
    allx = "".join(parts.values())
    assert "TargetMode" not in allx and "External" not in allx and "vbaProject" not in allx and "<f>" not in allx and "<f " not in allx
    assert all(i.date_time == (1980, 1, 1, 0, 0, 0) and i.create_system == 3 and i.external_attr == 0o644 << 16 for i in z.infolist())
    for n, x in parts.items():
        minidom.parseString(x.encode())  # every part is well-formed
    assert r.ok and r.data == {"file": f"document.{fmt}", "size": len(data), "message_id": 77}
    assert env.app.log.recs[-1][0] == "tools.doc" and env.app.log.recs[-1][2]["bytes"] == len(data)


@pytest.mark.parametrize("fmt,body", CASES)
def test_deterministic(tmp_path, fmt, body):
    assert go(tmp_path, format=fmt, **body)[1] == go(tmp_path, format=fmt, **body)[1]


def test_escape_roundtrip_every_field(tmp_path):
    _, parts = zmembers(go(tmp_path, format="docx", title=EVIL, blocks=BLOCKS)[1])
    doc = minidom.parseString(parts["word/document.xml"].encode())
    texts = [t.firstChild.data for t in doc.getElementsByTagName("w:t") if t.firstChild]
    assert texts.count(EVIL) >= 2 and "หัวข้อ " + EVIL in texts  # title and table cell and heading survive as text
    assert not doc.getElementsByTagName("w:r")[0].getElementsByTagName("w:r")  # nothing injected
    _, parts = zmembers(go(tmp_path, format="xlsx", sheets=SHEETS)[1])
    wb = minidom.parseString(parts["xl/workbook.xml"].encode())
    assert wb.getElementsByTagName("sheet")[0].getAttribute("name") == SHEETS[0]["name"]
    _, parts = zmembers(go(tmp_path, format="pptx", slides=SLIDES)[1])
    s = minidom.parseString(parts["ppt/slides/slide1.xml"].encode())
    assert "สไลด์ " + EVIL in [t.firstChild.data for t in s.getElementsByTagName("a:t")]


def test_xlsx_cells_inline_never_formula(tmp_path):
    _, parts = zmembers(go(tmp_path, format="xlsx", sheets=SHEETS)[1])
    x = parts["xl/worksheets/sheet1.xml"]
    assert 't="inlineStr"' in x and "<f" not in x.replace("<font", "")
    d = minidom.parseString(x.encode())
    cells = {c.getAttribute("r"): c for c in d.getElementsByTagName("c")}
    assert cells["A2"].getAttribute("t") == "inlineStr" and cells["A2"].getElementsByTagName("t")[0].firstChild.data == "=1+1"
    assert cells["A3"].getElementsByTagName("t")[0].firstChild.data == '=HYPERLINK("http://x")'
    assert cells["B2"].getAttribute("t") == "" and cells["B2"].getElementsByTagName("v")[0].firstChild.data == "12.5"
    assert cells["C2"].getAttribute("t") == "inlineStr"  # leading zero stays text
    assert cells["C3"].getAttribute("t") == "inlineStr"  # 18 digits is not a safe number
    assert 'pane ySplit="1"' in x and cells["A1"].getAttribute("s") == "1"


def test_mask_and_clean_applied(tmp_path):
    r, data, _ = go(tmp_path, format="docx", blocks=[{"type": "paragraph", "text": f"k {SECRET}\x00\x07 a‮b​c￾\ud800"}])
    doc = zmembers(data)[1]["word/document.xml"]
    assert SECRET not in doc and "***" in doc and "‮" not in doc and "\x00" not in doc and "a" in doc and "b​c" in doc and "￾" not in doc
    # the secret is masked before the sheet-name check too
    assert tool.clean(f"x{SECRET}") == "x***"


def test_content_mismatch_and_names(tmp_path):
    env, _ = mkenv(tmp_path)
    bad = [dict(format="docx", slides=SLIDES), dict(format="docx", blocks=BLOCKS, sheets=SHEETS), dict(format="pptx", blocks=BLOCKS), dict(format="xlsx", blocks=BLOCKS),
           dict(format="pdf"), dict(format="docx", blocks=[{"type": "nope"}]), dict(format="docx", blocks=BLOCKS, filename="../x"), dict(format="rtf", blocks=BLOCKS)]
    for a in bad:
        with pytest.raises(ToolErr) as e:
            asyncio.run(tool.run(a, env))
        assert e.value.token == "doc_content_mismatch", a
    for names in (["A", "a"], ["Ünï", "ÜNÏ"], ["x[y"], ["'x"], ["x'"], [""], ["ok", "x" * 32]):
        with pytest.raises(ToolErr) as e:
            asyncio.run(tool.run(dict(format="xlsx", sheets=[{"name": n, "rows": [["1"]]} for n in names]), env))
        assert e.value.token == "doc_bad_sheet_name", names
    with pytest.raises(ToolErr) as e:
        asyncio.run(tool.run(dict(format="docx", blocks=[{"type": "paragraph", "text": "x" * 5000}] * 61), env))
    assert e.value.token == "doc_too_large"
    assert env.app.log.recs[-1][1] == "ERROR" and env.app.log.recs[-1][2]["error"] == "doc_too_large"


def test_output_caps_and_magic(tmp_path):
    for corrupt, tok in ((b"PK\x03\x04" + b"\0" * (8 << 20), "doc_too_large"), (b"nope", "doc_render_failed"), (b"PK\x03\x04junk", "doc_render_failed")):
        env, sink = mkenv(tmp_path, corrupt=corrupt)
        with pytest.raises(ToolErr) as e:
            asyncio.run(tool.run(dict(format="docx", blocks=BLOCKS), env))
        assert e.value.token == tok and not sink.files


def test_fonts_sha256():
    for n, h in tool.FONT_SHA256.items():
        assert hashlib.sha256((D / "fonts" / n).read_bytes()).hexdigest() == h
    assert (D / "fonts" / "Sarabun-Regular.ttf").read_bytes()[:4] == b"\0\1\0\0"


# ---- G063-05 host post-check, negative cases on hand-made zips
def _good(tmp_path, fmt):
    body = dict(CASES)[fmt]
    return go(tmp_path, format=fmt, **body)[1], tool._doc({"format": fmt, **body})[1]


def _rewrite(data, edit):
    z, parts = zmembers(data)
    parts = edit(dict(parts))
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as o:
        for n, x in parts.items():
            o.writestr(n, x)
    return b.getvalue()


@pytest.mark.parametrize("name,edit", [
    ("target_mode", lambda p: {**p, "word/_rels/document.xml.rels": p["word/_rels/document.xml.rels"].replace("<Relationship ", '<Relationship TargetMode="External" ', 1)}),
    ("scheme_target", lambda p: {**p, "word/_rels/document.xml.rels": p["word/_rels/document.xml.rels"].replace('Target="styles.xml"', 'Target="http://x/y"')}),
    ("abs_target", lambda p: {**p, "word/_rels/document.xml.rels": p["word/_rels/document.xml.rels"].replace('Target="styles.xml"', 'Target="/word/styles.xml"')}),
    ("extra_member", lambda p: {**p, "word/vbaProject.bin": "x"}),
    ("missing_member", lambda p: {k: v for k, v in p.items() if k != "word/numbering.xml"}),
    ("hyperlink", lambda p: {**p, "word/document.xml": p["word/document.xml"].replace("<w:p>", "<w:p><w:hyperlink/>", 1)}),
    ("not_xml", lambda p: {**p, "word/styles.xml": "<a>"}),
])
def test_post_check_refuses_docx(tmp_path, name, edit):
    data, doc = _good(tmp_path, "docx")
    tool.check_ooxml(data, "docx", doc)
    with pytest.raises(ToolErr) as e:
        tool.check_ooxml(_rewrite(data, edit), "docx", doc)
    assert e.value.token == "doc_render_failed"


def test_post_check_formula_element_in_sheet(tmp_path):
    data, doc = _good(tmp_path, "xlsx")
    with pytest.raises(ToolErr):
        tool.check_ooxml(_rewrite(data, lambda p: {**p, "xl/worksheets/sheet1.xml": p["xl/worksheets/sheet1.xml"].replace("<sheetData>", "<sheetData><row r=\"9\"><c r=\"A9\"><f>1+1</f></c></row>")}), "xlsx", doc)
    with pytest.raises(ToolErr):
        tool.check_ooxml(b"not a zip", "xlsx", doc)


def test_pdf_byte_scan():
    tool.check_pdf(b"%PDF-1.7 /Type /Page /Author-less /JSON x")
    for tok in (b"URI", b"JS", b"JavaScript", b"Launch", b"EmbeddedFile", b"AA", b"AcroForm", b"SubmitForm", b"GoToR", b"RichMedia"):
        with pytest.raises(ToolErr):
            tool.check_pdf(b"%PDF-1.7 << /" + tok + b" (x) >>")
        with pytest.raises(ToolErr):
            tool.check_pdf(b"%PDF-1.7 << /" + tok + b">>")


def test_pdf_child_grep_ban_and_no_metadata():
    src = (D / "pdf_child.py").read_text()
    for banned in ("image(", "write_html", "markdown=True", "link=", "add_link", "set_link", "embed_file", "file_attachment_annotation", "add_action",
                   "set_title", "set_subject", "set_keywords", "set_author", "PIL"):
        assert banned not in src, banned


def test_no_heavy_imports_in_bot_process():
    code = ("import sys; from pathlib import Path; from core.tools_builtin import loader; loader.load(); "
            "bad=[m for m in sys.modules if m.split('.')[0] in ('fpdf','uharfbuzz','PIL','fontTools')]; print(bad)")
    out = subprocess.run([str(ROOT / ".venv" / "bin" / "python"), "-B", "-c", code], capture_output=True, text=True, cwd=ROOT, env={"PYTHONPATH": str(ROOT), "PATH": "/usr/bin:/bin"})
    assert out.stdout.strip() == "[]", out.stderr[-500:]
    assert not any(m.split(".")[0] in ("fpdf", "uharfbuzz", "PIL") for m in sys.modules)


def test_pins_in_lock_and_in():
    tin, lock = (ROOT / "constraints" / "tools.in").read_text(), (ROOT / "constraints" / "tools.lock").read_text()
    for n in ("fpdf2", "Pillow", "fonttools", "uharfbuzz"):
        v = re.search(rf"^{n.lower()}==([0-9][0-9A-Za-z.]*)$", tin, re.M).group(1)
        assert re.search(rf"^{n.lower()}=={re.escape(v)} \\\n\s+--hash=sha256:[0-9a-f]{{64}}", lock, re.M), n
    assert pins._PKG["fpdf2"] == "fpdf2" and pins._PKG["uharfbuzz"] == "uharfbuzz"


# ---- PDF (real child in .venv-tools)
class Be:  # stands in for the sandbox backend: trun.child is patched to run the argv directly
    pass


@pytest.fixture
def pdf_env(tmp_path, monkeypatch):
    monkeypatch.setattr(service, "get_backend", lambda: Be())

    async def fake_child(be, rd, label, cmd, args, env, *, read, timeout, cpu_s, rss_mb=0, **kw):
        assert PDF_REQ_OK(kw, read, cmd, args)
        p = await asyncio.to_thread(subprocess.run, [cmd, *args], capture_output=True, input=kw["stdin"], timeout=60, env={"PATH": "/usr/bin:/bin"}, cwd=rd.tmp)
        return NS(out=p.stdout, timed_out=False, memory=False, rc=p.returncode)
    monkeypatch.setattr(trun, "child", fake_child)
    return tmp_path


def PDF_REQ_OK(kw, read, cmd, args):
    return (kw.get("public_web") is None and "hosts" not in kw and "proxy_token" not in kw and kw["fsize_mb"] == 9 and kw["nofile"] == 64
            and str(D / "pdf_child.py") in read and str(D / "fonts") in read and args == ["-I", "-B", str(D / "pdf_child.py")])


@needs_venv
def test_pdf_post_deterministic_and_clean(pdf_env):
    r, a, env = go(pdf_env, format="pdf", title="รายงาน " + EVIL, blocks=BLOCKS)
    assert a.startswith(b"%PDF-") and r.content == f"posted document.pdf, {len(a)} bytes" and r.data["file"] == "document.pdf"
    assert go(pdf_env, format="pdf", title="รายงาน " + EVIL, blocks=BLOCKS)[1] == a
    assert b"/Title" not in a and b"/Author" not in a and not tool.PDF_BAN.search(a)


@needs_venv
def test_pdf_empty_cells_and_long_words(pdf_env):
    blocks = [{"type": "table", "rows": [[], ["", "x" * 400], ["ก" * 3000]]}, {"type": "paragraph", "text": "น้ำ" * 300 + "\n\n"}, {"type": "bullets", "items": []}]
    assert go(pdf_env, format="pdf", blocks=blocks)[1].startswith(b"%PDF-")


@needs_venv
def test_pdf_wrap_rules():
    code = r"""
import sys, importlib.util, json
sys.path.insert(0, sys.argv[1])
s = importlib.util.spec_from_file_location("pc", sys.argv[1] + "/pdf_child.py"); m = importlib.util.module_from_spec(s); s.loader.exec_module(m)
u = m.units("ผู้ปกครองที่เคารพ ครับ เก็บ แกะ")
pdf = m.build({"blocks": []})
pdf.set_font("Sarabun", "", 12)
lines = m.wrap(pdf, "กรุงเทพมหานครและปริมณฑล " * 6 + "x" * 200, 40)
print(json.dumps({"units": u, "lines": lines, "w": [pdf.get_string_width("น้ำ"), pdf.get_string_width("นา")]}, ensure_ascii=False))
"""
    o = json.loads(subprocess.run([str(VPY), "-I", "-B", "-c", code, str(D)], capture_output=True, text=True, check=True).stdout)
    marks = set("ะาำๅๆัิีึืฺุู็่้๊๋์ํ๎")
    for u in o["units"][1:]:
        assert u[0] not in marks and u != " "
    assert "".join(o["units"]) == "ผู้ปกครองที่เคารพ ครับ เก็บ แกะ" and len(o["units"]) > 6
    assert not any(u.endswith(tuple("เแโใไ")) for u in o["units"])  # no break after a leading vowel
    assert len(o["lines"]) > 8 and "".join(o["lines"]).replace(" ", "").startswith("กรุงเทพ") and all(not ln.startswith(" ") for ln in o["lines"])
    assert o["w"][0] > 0


# ---- real sandbox end to end through the handler (skips without the macOS sandbox)
@pytest.mark.parametrize("fmt,body", [("docx", {"blocks": BLOCKS}), ("xlsx", {"sheets": SHEETS}), ("pptx", {"slides": SLIDES}), ("pdf", {"blocks": BLOCKS})])
def test_sandbox_end_to_end(tmp_path, sbx, fmt, body):
    if fmt == "pdf" and not (VPY.exists() and pins.verify("fpdf2") and pins.verify("uharfbuzz")):
        pytest.skip("pdf pins not installed")
    from tests.tools_builtin.test_tb_framework import DEV, P, mk, tctx
    svc, _ = mk(tmp_path)
    t = tctx(P("dev1", DEV), sink=Sink())
    r = asyncio.run(svc._specs["doc_create"].handler(t, {"format": fmt, **body}))
    assert r.ok, r.error
    name, data = t.sink.files[0]
    assert name == f"document.{fmt}" and data.startswith(b"%PDF-" if fmt == "pdf" else b"PK\x03\x04")
    assert t.tainted


def test_xlsx_evil_cell_roundtrips_as_text(tmp_path):
    _, parts = zmembers(go(tmp_path, format="xlsx", sheets=SHEETS)[1])
    d = minidom.parseString(parts["xl/worksheets/sheet1.xml"].encode())
    cells = {c.getAttribute("r"): c for c in d.getElementsByTagName("c")}
    assert cells["A4"].getElementsByTagName("t")[0].firstChild.data == EVIL


def test_log_canary_never_logged(tmp_path):
    env, sink = mkenv(tmp_path)
    ok = dict(format="docx", filename="CANARYdoc", title="CANARY", blocks=[{"type": "paragraph", "text": "CANARY"}])
    asyncio.run(tool.run(ok, env))
    for bad in (dict(ok, slides=SLIDES), dict(format="xlsx", filename="CANARYdoc", sheets=[{"name": "CANARY", "rows": [["CANARY"]]}] * 2)):
        with pytest.raises(ToolErr):
            asyncio.run(tool.run(bad, env))
    assert len(env.app.log.recs) == 3 and all("CANARY" not in json.dumps(r) for r in env.app.log.recs)
    assert sink.files[0][0] == "CANARYdoc.docx"  # only the posted file name carries it


def test_empty_table_refused(tmp_path):
    env, _ = mkenv(tmp_path)
    with pytest.raises(ToolErr) as e:
        asyncio.run(tool.run(dict(format="docx", blocks=[{"type": "table", "rows": []}]), env))
    assert e.value.token == "doc_content_mismatch"


@needs_venv
def test_pdf_id_is_sha256_of_input(pdf_env):
    a = go(pdf_env, format="pdf", blocks=BLOCKS)[1]
    b = go(pdf_env, format="pdf", blocks=BLOCKS[:2])[1]
    ida, idb = (re.search(rb"/ID \[<([0-9A-F]{32})><\1>\]", x) for x in (a, b))
    assert ida and idb and ida.group(1) != idb.group(1)



def test_reserved_history_sheet_name_refused(tmp_path):
    with pytest.raises(ToolErr, match="doc_bad_sheet_name"):
        go(tmp_path, format="xlsx", sheets=[{"name": "History", "rows": [["a"]]}])


def test_docx_font_and_sizes_owner_2026_12_27(tmp_path):
    levels = [{"type": "heading", "text": f"h{n}", "level": n} for n in (1, 2, 3, 4)]
    fmt, doc = tool._doc({"format": "docx", "blocks": levels + [{"type": "paragraph", "text": "ข้อความ"}]})
    asyncio.run(Svc(tmp_path).parse(None, D, fmt, "", {"doc": doc, "work": str(tmp_path)}))
    data = (tmp_path / "out.docx").read_bytes()
    tool.check_ooxml(data, fmt, doc)
    z = zipfile.ZipFile(io.BytesIO(data))
    styles, body = z.read("word/styles.xml").decode(), z.read("word/document.xml").decode()
    assert set(re.findall(r'w:(?:ascii|hAnsi|cs|eastAsia)="([^"]+)"', styles)) == {"Angsana New"}
    assert '<w:rPrDefault><w:rPr><w:rFonts' in styles and '<w:sz w:val="32"/><w:szCs w:val="32"/><w:lang' in styles  # body 16 pt
    for n, half_points, bold in ((1, 40, True), (2, 36, True), (3, 32, False), (4, 32, False)):
        s = re.search(rf'w:styleId="Heading{n}">.*?</w:style>', styles).group()
        assert f'<w:sz w:val="{half_points}"/><w:szCs w:val="{half_points}"/>' in s and ("<w:b/><w:bCs/>" in s) is bold
        assert f'<w:pStyle w:val="Heading{n}"/>' in body


@needs_venv
@pytest.mark.parametrize("own", [True, False])
def test_pdf_uses_the_owner_font_when_present(tmp_path, own):
    fonts = tmp_path / "f"
    fonts.mkdir()
    for src, dst in (("Sarabun-Regular.ttf", "angsa.ttf"), ("Sarabun-Bold.ttf", "angsab.ttf")):  # stand-ins: the real files are licensed
        shutil.copy(D / "fonts" / src, fonts / dst)
    blocks = [{"type": "heading", "text": "หัวข้อ", "level": n} for n in (1, 2, 3, 4)] + [{"type": "paragraph", "text": "ข้อความ"}]
    code = ("import sys, json; sys.path.insert(0, sys.argv[1]); import pdf_child as c; seen = []; f = c.Doc.set_font\n"
            "def sf(self, family=None, style='', size=0): seen.append([family, str(style), size]); return f(self, family, style, size)\n"
            "c.Doc.set_font = sf; c.build(json.loads(sys.argv[2])); print(json.dumps(seen))")
    req = {"title": "t", "blocks": blocks, "out": "x", **({"fonts": str(fonts)} if own else {})}
    p = subprocess.run([str(VPY), "-B", "-c", code, str(D), json.dumps(req)], capture_output=True, text=True, timeout=60)
    seen = [tuple(x) for x in json.loads(p.stdout.strip().splitlines()[-1])]
    want = [("Angsana", "B", 20), ("Angsana", "B", 20), ("Angsana", "B", 18), ("Angsana", "", 16), ("Angsana", "", 16), ("Angsana", "", 16)] if own else \
        [("Sarabun", "B", 22), ("Sarabun", "B", 18), ("Sarabun", "B", 15), ("Sarabun", "B", 13), ("Sarabun", "B", 13), ("Sarabun", "", 12)]
    assert [s for s in seen if s[0] in ("Angsana", "Sarabun")] == want


async def test_owner_font_needs_both_files_and_is_readable_in_the_sandbox(tmp_path, monkeypatch):
    got = {}

    async def child(be, rd, name, py, argv, env, read=(), stdin=b"", **kw):
        got.update(read=read, req=json.loads(stdin))
        return NS(timed_out=False, memory=False, out=b'{"ok": true}')
    monkeypatch.setattr(tool.trun, "child", child)
    monkeypatch.setattr(tool.service, "get_backend", lambda: object())
    monkeypatch.setattr(tool.pins, "require", lambda n: None)
    monkeypatch.setattr(tool, "OWNER_FONTS", str(tmp_path))
    rd = NS(work=str(tmp_path), tmp=str(tmp_path), home=str(tmp_path))
    (tmp_path / "angsa.ttf").write_bytes(b"x")
    await tool._pdf(rd, {"blocks": []})
    assert "fonts" not in got["req"] and str(tmp_path) not in got["read"]
    (tmp_path / "angsab.ttf").write_bytes(b"x")
    await tool._pdf(rd, {"blocks": []})
    assert got["req"]["fonts"] == str(tmp_path) and str(tmp_path) in got["read"]


def test_licensed_fonts_are_not_in_the_repo():
    names = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True).stdout.lower()
    assert "angsa" not in names
