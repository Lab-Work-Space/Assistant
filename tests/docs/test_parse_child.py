"""The parse child as a plain subprocess (no sandbox), with small invented documents."""
import gzip
import io
import json
import os
import subprocess
import sys
import tarfile

import pytest

from core.docs.fetch import PARSE_DIR, PYPDF_DIR


def child(tmp_path, kind, data: bytes, **extra):
    for d in ("dl", "work"):
        (tmp_path / d).mkdir(exist_ok=True)
    (tmp_path / "dl" / "body").write_bytes(data)
    pkg = tmp_path / "work" / "pkg.jsonl.gz"
    pkg.unlink(missing_ok=True)
    req = {"kind": kind, "input": "", "extra": {"root": str(tmp_path / "dl"), "work": str(tmp_path / "work"), "vendor": PYPDF_DIR, **extra}}
    p = subprocess.run([sys.executable, "-I", "-S", "-B", os.path.join(PARSE_DIR, "child.py")], input=(json.dumps(req) + "\n").encode(),
                       capture_output=True, timeout=120)
    out = json.loads(p.stdout.decode().splitlines()[-1])
    rows = [json.loads(x) for x in gzip.open(pkg).read().split(b"\n") if x] if out["ok"] else []
    return out, rows


def tar(members, **kw):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz", **kw) as t:
        for name, data, typ in members:
            m = tarfile.TarInfo(name)
            m.type, m.size = typ, len(data)
            if typ == tarfile.SYMTYPE:
                m.size, m.linkname = 0, "/etc/passwd"
            t.addfile(m, io.BytesIO(data) if typ == tarfile.REGTYPE else None)
    return buf.getvalue()


def sheets(n=80):
    return [(f"Repo-master/cheatsheets/S{i}_Sheet.md", f"# Sheet {i}\n\ntext {i}".encode(), tarfile.REGTYPE) for i in range(n)]


def test_archive_skips_links_and_other_paths(tmp_path):
    bad = [("Repo-master/cheatsheets/Link.md", b"", tarfile.SYMTYPE), ("Repo-master/cheatsheets/sub/Deep.md", b"# d", tarfile.REGTYPE),
           ("../cheatsheets/../../evil.md", b"# e", tarfile.REGTYPE), ("/abs/cheatsheets/x/y.md", b"# f", tarfile.REGTYPE),
           ("Repo-master/README.md", b"# readme", tarfile.REGTYPE), ("Repo-master/cheatsheets/dir.md", b"", tarfile.DIRTYPE)]
    out, rows = child(tmp_path, "owasp", tar(bad + sheets()))
    assert out == {"ok": True, "pages": 80, "chars": out["chars"]} and len(rows) == 80
    assert rows[0] == {"k": "S0_Sheet", "u": "https://cheatsheetseries.owasp.org/cheatsheets/S0_Sheet.html", "t": "Sheet 0",
                       "b": "# Sheet 0\n\ntext 0"}
    assert sorted(os.listdir(tmp_path)) == ["dl", "work"]


@pytest.mark.parametrize("data", [
    tar(sheets() + [("R/cheatsheets/Big.md", b"a" * ((2 << 20) + 1), tarfile.REGTYPE)]),
    tar(sheets(501)),
    tar([(f"R/x{i}", b"", tarfile.REGTYPE) for i in range(20_001)]),
], ids=["sheet", "sheets", "members"])
def test_archive_stops_at_limits(tmp_path, data):
    assert child(tmp_path, "owasp", data)[0] == {"ok": False, "error": "too_large"}


def test_archive_counts_header_bytes(tmp_path):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz", format=tarfile.PAX_FORMAT) as t:
        m = tarfile.TarInfo("R/cheatsheets/A.md")
        m.pax_headers = {"comment": "a" * (65 << 20)}
        t.addfile(m)
    assert child(tmp_path, "owasp", buf.getvalue())[0] == {"ok": False, "error": "too_large"}


def test_format_changed(tmp_path):
    assert child(tmp_path, "owasp", tar(sheets(79)))[0] == {"ok": False, "error": "format_changed"}
    assert child(tmp_path, "owasp", b"PK\x03\x04zip")[0] == {"ok": False, "error": "format_changed"}
    assert child(tmp_path, "claude", claude(range(299)))[0] == {"ok": False, "error": "format_changed"}


def page(path, body="Body.", desc="d"):
    return f"---\ntitle: T {path}\nurl: https://platform.claude.com/docs/{path}\ndescription: {desc}\n---\n\n{body}\n\n"


def claude(ids, extra=""):
    return (extra + "".join(page(f"en/p/{i}") for i in ids)).encode()


def test_claude_front_matter_and_loose_headings(tmp_path):
    body = "Before.\n\n---\n\nAfter the rule.\n\n---\ntitle: not a page\n\n## Kept\n\nend\n\n## Loose navigation\n\n### Another\n"
    extra = page("en/first", body, '"two\nlines"') + page("th/first", "ข้อความ") + page("en/first", "again")
    out, rows = child(tmp_path, "claude", claude(range(300), extra))
    assert out["pages"] == 301 and [r["k"] for r in rows[:2]] == ["first", "p/0"]
    assert rows[0]["t"] == "T en/first" and rows[0]["u"] == "https://platform.claude.com/docs/en/first"
    assert rows[0]["b"] == "Before.\n\n---\n\nAfter the rule.\n\n---\ntitle: not a page\n\n## Kept\n\nend"


def test_claude_left_out_parts(tmp_path):
    names = ["api/beta/x", "api/compliance", "api/organization/y", "api/beta-headers"]
    out, rows = child(tmp_path, "claude", claude(range(300), "".join(page("en/" + n) for n in names)))
    assert out["pages"] == 301 and rows[0]["k"] == "api/beta-headers"
    assert not any(r["k"].startswith(("api/beta/", "api/comp", "api/org")) for r in rows)


def test_html_headings_and_code(tmp_path):
    html = ("<!doctype html><title>Doc</title><nav>menu</nav><header>top</header><main><h1>One</h1><p>a   <b>b</b></p>"
            "<svg/><ul><li>item</li></ul><pre>x = 1\n  y</pre><script>evil()</script><h2>Two</h2>"
            '<div style="display:none">hidden words</div></main><footer>end</footer>')
    out, rows = child(tmp_path, "page", html.encode(), content_type="text/html", url="https://a.example.com/d")
    assert out["ok"] and rows[0]["t"] == "Doc" and rows[0]["u"] == "https://a.example.com/d"
    assert rows[0]["b"] == "# One\n\na b\n\n- item\n\n```\nx = 1\n  y\n```\n\n## Two\n\nhidden words"


def test_text_and_refused_types(tmp_path):
    out, rows = child(tmp_path, "file", "# หัวข้อ\n\nเนื้อหา".encode(), name="a.md")
    assert rows == [{"k": "1", "u": None, "t": "หัวข้อ", "b": "# หัวข้อ\n\nเนื้อหา"}]
    thai = "ก".encode("tis-620")
    assert child(tmp_path, "page", thai, content_type="text/plain", charset="tis-620")[1][0]["b"] == "ก"
    # an upload is read by its bytes alone, as when it is parsed again from the stored original
    assert child(tmp_path, "file", thai, charset="tis-620")[0] == {"ok": False, "error": "unsupported_type"}
    for data, ctype in ((b"a\0b", ""), (b"PK\x03\x04", ""), (b"\x89PNG\r\n\x1a\n\0", "image/png"), (b"{}", "application/json")):
        assert child(tmp_path, "file", data, content_type=ctype)[0] == {"ok": False, "error": "unsupported_type"}
    assert child(tmp_path, "file", b"  \n ")[0] == {"ok": False, "error": "no_text"}


def test_over_25_mb_refused(tmp_path):
    assert child(tmp_path, "page", b"a" * ((25 << 20) + 1))[0] == {"ok": False, "error": "too_large"}


def pdf(text: str) -> bytes:
    stream = f"BT /F1 12 Tf 72 700 Td ({text}) Tj ET".encode() if text else b""
    objs = [b"<</Type/Catalog/Pages 2 0 R>>", b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
            b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]/Contents 4 0 R/Resources<</Font<</F1 5 0 R>>>>>>",
            b"<</Length %d>>stream\n%s\nendstream" % (len(stream), stream), b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>"]
    out, at = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        at.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (i, o)
    xref = len(out)
    out += b"xref\n0 6\n0000000000 65535 f \n" + b"".join(b"%010d 00000 n \n" % a for a in at)
    return out + b"trailer\n<</Size 6/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF\n" % xref


def test_pdf_text_and_encrypted(tmp_path, monkeypatch):
    out, rows = child(tmp_path, "file", pdf("Hello library"))
    assert rows[0]["b"] == "# Page 1\n\nHello library"
    assert child(tmp_path, "file", pdf(""))[0] == {"ok": False, "error": "no_text"}
    assert child(tmp_path, "file", b"%PDF-1.4\ngarbage")[0] == {"ok": False, "error": "pdf_invalid"}
    monkeypatch.setattr(sys, "dont_write_bytecode", True)  # the vendor folder is pinned by its hash (test_vendor.py)
    sys.path.insert(0, PYPDF_DIR)
    try:
        from pypdf import PdfReader, PdfWriter
        w = PdfWriter(clone_from=PdfReader(io.BytesIO(pdf("secret"))))
        w.encrypt("pw", algorithm="RC4-128")
        buf = io.BytesIO()
        w.write(buf)
    finally:
        sys.path.remove(PYPDF_DIR)
    assert child(tmp_path, "file", buf.getvalue())[0] == {"ok": False, "error": "pdf_encrypted"}
