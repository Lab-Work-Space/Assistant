"""TASK-061 wave 4: analysis_pdf (child.py with vendored pypdf, tool.py host side)."""
import importlib.util
import itertools
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from core.tools_builtin.service import ToolErr
from tests.tools_builtin._toolkit import Svc, child, env

D = Path(__file__).resolve().parents[2] / "tools" / "analysis" / "PDF"
spec = importlib.util.spec_from_file_location("t_pdf", D / "tool.py")
tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tool)


def make_pdf(pages: list[str]) -> bytes:
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [" + b" ".join(b"%d 0 R" % (4 + 2 * i) for i in range(len(pages))) + b"] /Count %d >>" % len(pages),
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    for i, t in enumerate(pages):
        s = b"BT /F1 12 Tf 10 100 Td (" + t.encode() + b") Tj ET"
        objs.append(b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 200] /Contents %d 0 R /Resources << /Font << /F1 3 0 R >> >> >>" % (5 + 2 * i))
        objs.append(b"<< /Length %d >>\nstream\n" % len(s) + s + b"\nendstream")
    out, offs = b"%PDF-1.4\n", []
    for i, o in enumerate(objs):
        offs.append(len(out))
        out += b"%d 0 obj\n" % (i + 1) + o + b"\nendobj\n"
    x = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1) + b"".join(b"%010d 00000 n \n" % o for o in offs)
    return out + b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, x)


def encrypted(tmp_path, pw="secret") -> bytes:
    code = ("import sys,io; sys.path.insert(0, sys.argv[1]); from pypdf import PdfWriter; w=PdfWriter(); w.add_blank_page(100,100);"
            "w.encrypt(sys.argv[2], algorithm='RC4-128'); b=io.BytesIO(); w.write(b); sys.stdout.buffer.write(b.getvalue())")
    return subprocess.run([sys.executable, "-I", "-B", "-c", code, str(D / "vendor"), pw], capture_output=True, check=True).stdout


def ws(tmp_path, data: bytes, name="a.pdf"):
    r = tmp_path / "wt"
    r.mkdir(exist_ok=True)
    (r / name).write_bytes(data)
    return r


def ex(root, rel="a.pdf", a=1, b=50, want=100000):
    return {"root": str(root), "rel": rel, "page_start": a, "page_end": b, "want": want}


def test_happy_text_pages_and_range(tmp_path):
    r = ws(tmp_path, make_pdf([f"Hello page {i}" for i in range(1, 4)]))
    o = child(D, "pdf", ex(r))
    assert o["pages_total"] == 3 and o["pages_read"] == 3 and "Hello page 1" in o["text"] and "Hello page 3" in o["text"]
    o = child(D, "pdf", ex(r, a=2, b=2))
    assert o["pages_read"] == 1 and "Hello page 2" in o["text"] and "page 1" not in o["text"]


def test_page_cap_50(tmp_path):
    r = ws(tmp_path, make_pdf(["x"] * 60))
    o = child(D, "pdf", ex(r, b=100000))
    assert o["pages_read"] == 50 and o["pages_total"] == 60


def test_encrypted_is_refused(tmp_path):
    with pytest.raises(ToolErr) as e:
        child(D, "pdf", ex(ws(tmp_path, encrypted(tmp_path))))
    assert e.value.token == "pdf_encrypted"


def test_wrong_type_invalid_missing_and_oversize(tmp_path):
    for data, tok in ((b"PK\x03\x04 not a pdf", "unsupported_type"), (b"%PDF-1.4\ngarbage", "pdf_invalid")):
        with pytest.raises(ToolErr) as e:
            child(D, "pdf", ex(ws(tmp_path, data)))
        assert e.value.token == tok
    with pytest.raises(ToolErr) as e:
        child(D, "pdf", ex(tmp_path, rel="nope.pdf"))
    assert e.value.token == "not_found"
    with pytest.raises(ToolErr) as e:
        child(D, "pdf", ex(ws(tmp_path, b"%PDF-" + b"0" * (20 << 20))))
    assert e.value.token == "too_large"


def test_symlink_and_dir_escape_refused(tmp_path):
    r = ws(tmp_path, make_pdf(["x"]))
    (r / "l.pdf").symlink_to(r / "a.pdf")
    (r / "d").symlink_to(tmp_path)
    for rel in ("l.pdf", "d/wt/a.pdf"):
        with pytest.raises(ToolErr) as e:
            child(D, "pdf", ex(r, rel=rel))
        assert e.value.token == "not_found"


async def test_tool_workspace_output_and_truncation(tmp_path):
    r = ws(tmp_path, make_pdf(["A" * 40 for _ in range(3)]))
    res = await tool.run({"workspace": "CT-DEV-0001", "path": "a.pdf", "max_chars": 1000}, env(Svc(tmp_path, ws=str(r))))
    assert res.ok and "<untrusted" in res.content.lower() or "file_text" in res.content
    assert "pages: 1-3 of 3" in res.content and "A" * 40 in res.content


async def test_tool_url_path_no_text_and_bad_args(tmp_path):
    s = Svc(tmp_path, data=make_pdf([""]))
    res = await tool.run({"url": "https://example.com/a.pdf"}, env(s))
    assert "no text layer" in res.content
    with pytest.raises(ToolErr) as e:
        await tool.run({"url": "https://example.com/a.pdf", "attachment": "a1"}, env(s))
    assert e.value.token == "invalid_source"
    with pytest.raises(ToolErr) as e:
        await tool.run({"url": "https://example.com/a.pdf", "page_start": 5, "page_end": 2}, env(s))
    assert e.value.token == "invalid_arguments"


async def test_tool_truncation_marker(tmp_path):
    s = Svc(tmp_path, data=make_pdf(["B" * 100]))
    res = await tool.run({"url": "https://example.com/a.pdf", "max_chars": 1000, "offset": 0}, env(s))
    assert "truncated" not in res.content
    res = await tool.run({"url": "https://example.com/a.pdf", "offset": 90}, env(s))
    assert "B" * 10 in res.content


async def test_a_lens_run_reads_a_pdf_by_url_only(tmp_path):
    """M-1: the host's run row decides, not anything the model sends."""
    class Repo:
        async def run(self, run_id):
            return {"kind": kind}

    sources = ({"library": "F00001"}, {"attachment": "a1"}, {"workspace": "CT-AB-0001", "path": "a.pdf"})
    pdf = make_pdf(["Hello lens"])
    wt = str(ws(tmp_path, pdf))

    def made(args):
        e = env(Svc(tmp_path, data=pdf, ws=wt))
        e.app, e.tctx = NS(projects=NS(repo=Repo())), NS(run_id="r")
        return e

    kind = "lens"
    for args, ocr in itertools.product(sources, (False, True)):
        with pytest.raises(ToolErr) as x:
            await tool.run({**args, "ocr": ocr}, made(args))
        assert x.value.token == "invalid_source", (args, ocr)
    kind = "round"  # rounds and checks read them as before
    for args in sources:
        assert "Hello lens" in (await tool.run(args, made(args))).content, args
    kind = "lens"
    s = Svc(tmp_path, data=make_pdf(["Hello lens"]))
    e = env(s)
    e.app, e.tctx = NS(projects=NS(repo=Repo())), NS(run_id="r")
    assert "Hello lens" in (await tool.run({"url": "https://example.com/a.pdf"}, e)).content
