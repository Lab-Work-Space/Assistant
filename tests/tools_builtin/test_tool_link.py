import json
from pathlib import Path
import os
import subprocess
import sys
from types import SimpleNamespace as NS

import pytest

from core.tools_builtin import service
from core.tools_builtin.service import ToolErr
from tools.analysis.link import tool

HTML = (b"<html><head><title>My Page</title><meta name='description' content='desc here'><style>x{}</style></head><body>"
        b"<script>alert(1)</script><h1>Hello</h1><p>Some   text <a href='/a?x=1'>l</a> <a href='mailto:a@b.c'>m</a>"
        b"<a href='http://127.0.0.1/x'>ip</a><a href='/a?x=1'>dup</a></p><svg><text>NOPE</text></svg><noscript>no</noscript></body></html>")


class FakeSvc:
    pick_source = service.BuiltinTools.pick_source

    def __init__(self, tmp, body=b"", ct="text/html", err=None):
        self.tmp, self.body, self.ct, self.err, self.kw = tmp, body, ct, err, None

    def rundir(self):
        os.makedirs(f"{self.tmp}/dl", exist_ok=True)
        return _CM(NS(dl=f"{self.tmp}/dl"))

    async def fetch(self, tctx, rd, source, **kw):
        self.kw = kw
        if self.err:
            raise ToolErr(self.err)
        Path(f"{rd.dl}/body").write_bytes(self.body)
        return {"ok": True, "final_url": "https://x.example/p", "content_type": self.ct, "bytes": len(self.body)}

    async def parse(self, rd, tool_dir, kind, inp, extra=None, **kw):
        p = subprocess.run([sys.executable, "-I", "-S", "-B", f"{tool_dir}/child.py"], capture_output=True, text=True,
                           input=json.dumps({"kind": kind, "input": inp, "extra": extra}) + "\n")
        out = json.loads(p.stdout.splitlines()[-1])
        if not out["ok"]:
            raise ToolErr(out["error"])
        return out


class _CM:
    def __init__(self, v): self.v = v
    def __enter__(self): return self.v
    def __exit__(self, *a): return False


def go(tmp_path, body=HTML, ct="text/html", err=None, **args):
    svc, t = FakeSvc(tmp_path, body, ct, err), NS(urls=set(), tainted=False)
    import asyncio
    return svc, t, asyncio.run(tool.run({"url": "https://x.example/p", **args}, NS(svc=svc, tctx=t)))


def test_html_happy_path_untrusted_links_and_caps(tmp_path):
    svc, t, r = go(tmp_path)
    assert r.ok and r.content.startswith('<untrusted source="web_page"')
    c = r.content
    assert "title: My Page" in c and "url: https://x.example/p" in c and "content_type: text/html" in c
    assert "desc here" in c and "Hello" in c and "Some text" in c
    assert "alert" not in c and "NOPE" not in c and "x{}" not in c and "no\n" not in c
    assert r.data["links"] == ["https://x.example/a?x=1"] and t.urls == {"https://x.example/a?x=1"}
    assert svc.kw["max_bytes"] == 4 << 20 and "text/html" in svc.kw["accept"]


def test_truncation_and_offset(tmp_path):
    body = b"<p>" + b"abcdefghij" * 300 + b"</p>"
    _, _, r = go(tmp_path, body, max_chars=1000)
    assert "[truncated: chars 0-1000 of 3000; call again with offset=1000]" in r.content
    _, _, r = go(tmp_path, body, offset=2500, max_chars=1000)
    assert "truncated" not in r.content


def test_text_verbatim_and_charset_meta(tmp_path):
    _, _, r = go(tmp_path, b'{"a": 1, "b": "<p>x</p>"}', "application/json")
    assert '{"a": 1, "b": "&lt;p>x&lt;/p>"}' in r.content  # RT-A-04: every "<" of untrusted text is escaped
    _, _, r = go(tmp_path, b"<meta charset='latin-1'><p>caf\xe9 au lait and more words here to pass the hint</p>")
    assert "caf\xe9" in r.content


def test_empty_hint(tmp_path):
    _, _, r = go(tmp_path, b"<html><script>x</script></html>")
    assert "little text found" in r.content


@pytest.mark.parametrize("ct,tok", [("application/pdf", "unsupported_type:pdf"),
                                    ("application/vnd.openxmlformats-officedocument.wordprocessingml.document", "unsupported_type:docs"),
                                    ("image/png", "unsupported_type:image"), ("application/zip", "unsupported_type")])
def test_unsupported(tmp_path, ct, tok):
    with pytest.raises(ToolErr) as e:
        go(tmp_path, b"x", ct)
    assert e.value.token == tok


@pytest.mark.parametrize("tok", ["url_not_in_chat", "too_large", "fetch_failed", "http_error:404", "host_refused"])
def test_fetch_refusals_pass_through(tmp_path, tok):
    with pytest.raises(ToolErr) as e:
        go(tmp_path, err=tok)
    assert e.value.token == tok


def test_unclosed_script_and_nested_drop(tmp_path):
    _, _, r = go(tmp_path, b"<p>keep and some more text to avoid the hint ok</p><svg><svg></svg>hid</svg>after<script>never closed")
    assert "keep" in r.content and "hid" not in r.content and "after" in r.content and "never" not in r.content


def test_bot_check_page_is_named_not_read(tmp_path):
    page = (b"<html><head><title>Just a moment...</title></head><body>Checking your browser"
            b"<script src='/cdn-cgi/challenge-platform/h/b/orchestrate/chl_page/v1'></script></body></html>")
    with pytest.raises(ToolErr, match="blocked_by_bot_check"):
        go(tmp_path, page)
    _, _, r = go(tmp_path, b"<html><script>x</script></html>")
    assert "JavaScript or needs a sign-in" in r.content and "screenshot" in r.content


def _att(tmp_path, body, name, ct, **args):
    import asyncio
    from core.interfaces import AttachmentRef
    svc = FakeSvc(tmp_path, body, ct)
    t = NS(urls=set(), tainted=False, attachments=(AttachmentRef("a1", name, ct, len(body), "https://cdn.discordapp.com/x"),))
    return svc, t, asyncio.run(tool.run({"attachment": "a1", **args}, NS(svc=svc, tctx=t)))


def test_attached_html_and_text_files(tmp_path):
    _, _, r = _att(tmp_path, HTML, "design.html", "application/octet-stream")  # CDN type ignored for a known extension
    assert "Hello" in r.content and "attachment: a1" in r.content and "NOPE" not in r.content
    _, _, r = _att(tmp_path, "บันทึก ภาษาไทย ยาวพอให้ไม่ขึ้นคำแนะนำ สวัสดีครับ".encode(), "notes.txt", "text/plain; charset=utf-8")
    assert "บันทึก ภาษาไทย" in r.content
    app = b"<html><body><div id=root></div><script>const title = 'LabWorkspace'; render(title)</script></body></html>"
    _, _, r = _att(tmp_path, app, "export.html", "text/html")
    assert "raw=true" in r.content and "LabWorkspace" not in r.content
    _, _, r = _att(tmp_path, app, "export.html", "text/html", raw=True)
    assert "const title = 'LabWorkspace'" in r.content and r.content.startswith('<untrusted source="web_page"')


def test_attachment_source_rules(tmp_path):
    with pytest.raises(ToolErr, match="unsupported_type"):
        _att(tmp_path, b"MZ\x90\x00", "x.exe", "application/octet-stream", raw=True)  # raw never bypasses the type check
    with pytest.raises(ToolErr, match="invalid_source"):
        _att(tmp_path, b"x", "a.txt", "text/plain", url="https://x.example/p")
    import asyncio
    with pytest.raises(ToolErr, match="invalid_source"):
        asyncio.run(tool.run({}, NS(svc=FakeSvc(tmp_path), tctx=NS(urls=set(), attachments=()))))
