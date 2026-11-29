"""analysis_link (spec 3.5.1): fetch a chat-provenance URL, extract text in a sandboxed child, return it wrapped untrusted."""
import os

from core.agents.untrusted import wrap_untrusted
from core.interfaces import ToolResult
from core.tools_builtin import net
from core.tools_builtin.service import ToolErr

DIR = os.path.dirname(os.path.abspath(__file__))
ACCEPT = "text/html,application/xhtml+xml,text/plain;q=0.9,*/*;q=0.5"
HTML = {"text/html", "application/xhtml+xml"}
TEXT = {"text/plain", "text/markdown", "text/csv", "application/json", "application/ld+json", "text/xml", "application/xml",
        "application/rss+xml", "application/atom+xml"}
DOCS = ("application/vnd.openxmlformats-officedocument.", "application/vnd.oasis.opendocument.", "application/msword",
        "application/vnd.ms-")

SPEC = {
    "name": "analysis_link",
    "description": (
        "Read a web page whose link was sent in this conversation. Returns its text as untrusted data. Only http/https links that appear in the chat can be opened. For PDFs, Office files or images use analysis_pdf, analysis_docs or analysis_image."),
    "parameters": {"type": "object", "additionalProperties": False, "required": ["url"], "properties": {
    "url": {"type": "string", "minLength": 8, "maxLength": 2048},
    "offset": {"type": "integer", "minimum": 0, "maximum": 10000000},
    "max_chars": {"type": "integer", "minimum": 1000, "maximum": 40000},
    }},
    "class": "read",
    "timeout_s": 60,
    "setting": "tools.link.enabled",
}


def route(ct: str) -> str:
    ct = ct.split(";")[0].strip().lower()
    if ct in HTML:
        return "html"
    if ct in TEXT:
        return "text"
    if ct == "application/pdf":
        raise ToolErr("unsupported_type:pdf")
    if ct.startswith(DOCS):
        raise ToolErr("unsupported_type:docs")
    raise ToolErr("unsupported_type:image" if ct.startswith("image/") else "unsupported_type")


async def run(args: dict, env) -> ToolResult:
    svc, tctx = env.svc, env.tctx
    offset, mc = args.get("offset", 0), args.get("max_chars", 12000)
    with svc.rundir() as rd:
        r = await svc.fetch(tctx, rd, ("url", args["url"]), max_bytes=4 << 20, accept=ACCEPT)
        ct = str(r.get("content_type") or "").lower()
        kind = route(ct)
        out = await svc.parse(rd, DIR, kind, os.path.join(rd.dl, "body"),
                              {"final_url": str(r.get("final_url") or ""), "offset": offset, "max_chars": mc})
    meta = out.get("meta") if isinstance(out.get("meta"), dict) else {}
    total, end = int(meta.get("total", 0)), int(meta.get("end", 0))
    links = []
    for u in out.get("links") or []:
        try:
            n = net.check_url(u)[0]
        except ValueError:
            continue
        if n not in links:
            links.append(n)
        if len(links) >= 50:
            break
    tctx.urls.update(links)
    text = str(out.get("text", ""))
    head = f"title: {str(meta.get('title', ''))[:300]}\nurl: {r.get('final_url', '')}\ncontent_type: {ct}\n---\n"
    body = text
    if end < total:
        body += f"\n[truncated: chars {offset}-{end} of {total}; call again with offset={end}]"
    if total == 0 or len(text.strip()) < 40 and offset == 0:
        body += "\n[hint: little text found; the page may need a browser]"
    if links:
        body += "\nlinks:\n" + "\n".join(links)
    return ToolResult(ok=True, content=wrap_untrusted(head + body, "web_page"), data={"links": links})
