"""G063-09 (image part): a question, URL, file name or member name carrying CANARY never reaches a captured tools.* log record
(tools.image_norm, tools.ocr, tools.docs_media)."""
from types import SimpleNamespace as NS

from core.interfaces import ToolResult
from tests.tools_builtin import test_tool_docs as docs, test_tool_image as img, test_tool_pdf_ocr as ocr
from tests.tools_builtin._toolkit import Svc, env


class Log:
    def __init__(self):
        self.recs = []

    def write_log(self, *a, **k):
        self.recs.append((a, k))


def clean(log, *events):
    got = {a[1] for a, _ in log.recs}
    assert set(events) <= got, got
    assert "CANARY" not in repr(log.recs), log.recs


async def test_image_norm_and_tool_logs(monkeypatch):
    log = Log()
    svc, ad, app, t, _ = img.go({"url": "https://x.example/CANARY.png", "question": "CANARY?"})
    app.log = log
    t.previews = (NS(id="p1", filename="CANARY.png", content_type="", size=0, url="https://media.discordapp.net/CANARY.png"),)

    async def fetch(url, root, **k):
        return {"ok": True}
    monkeypatch.setattr(img.tool.net, "fetch", fetch)
    for args in ({"url": "https://x.example/CANARY.png", "question": "CANARY?"}, {"preview": "p1", "question": "CANARY"}):
        assert (await img.tool.run(args, NS(svc=svc, tctx=t, app=app))).ok
    clean(log, "tools.image_norm")


async def test_ocr_and_docs_media_logs(tmp_path, monkeypatch):
    log = Log()
    ocr.fake_vision(monkeypatch)
    e = NS(tctx=NS(), app=NS(log=log), svc=Svc(tmp_path, data=ocr.pdf_with([ocr.IMG])))
    res = await ocr.tool.run({"url": "https://example.com/CANARY.pdf", "ocr": True, "page_end": 3}, e)
    assert res.ok
    dm = Log()

    async def pre(app, tctx):
        return ("a", "m", object())

    async def describe(app, tctx, image, question="", deadline=None):
        return ToolResult(ok=True, content="x")
    monkeypatch.setattr(docs.tool.vision, "precheck", pre)
    monkeypatch.setattr(docs.tool.vision, "describe", describe)
    data = docs.zipb({"word/document.xml": f'<w:document {docs.W}><w:body/></w:document>', "word/media/CANARY.png": docs.PNG})
    e = NS(tctx=NS(), app=NS(log=dm), svc=Svc(tmp_path, data=data))
    for m in ("list", "m1"):
        r = await docs.tool.run({"url": "https://example.com/CANARY.docx", "media": m, "question": "CANARY"}, e)
        assert r.ok
    clean(dm, "tools.docs_media")
    clean(log, "tools.ocr")
