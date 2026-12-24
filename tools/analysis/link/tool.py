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
        "Read a web page (url: a link sent in this chat) or an attached .html/.txt/.md/.csv/.json/.xml file (attachment: a1..)."
        " Returns untrusted text. raw=true returns the source code, for HTML exported from a design or app. PDFs, Office files,"
        " images: other analysis tools."),
    "parameters": {"type": "object", "additionalProperties": False, "properties": {
    "url": {"type": "string", "minLength": 8, "maxLength": 2048},
    "attachment": {"type": "string", "pattern": "^a([1-9]|1[0-9]|20)$"},
    "raw": {"type": "boolean"},
    "offset": {"type": "integer", "minimum": 0, "maximum": 10000000},
    "max_chars": {"type": "integer", "minimum": 1000, "maximum": 40000},
    }},
    "class": "read",
    "timeout_s": 60,
    "setting": "tools.link.enabled",
}


ATT_HTML, ATT_TEXT = (".html", ".htm", ".xhtml"), (".txt", ".md", ".markdown", ".csv", ".json", ".xml", ".log")


def att_route(filename: str, ct: str) -> str:
    """Attachments: the file name decides first (the CDN often serves .html as text/plain or octet-stream), then the type."""
    n = filename.lower()
    if n.endswith(ATT_HTML):
        return "html"
    if n.endswith(ATT_TEXT):
        return "text"
    return route(ct)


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
    src = svc.pick_source(args)
    with svc.rundir() as rd:
        r = await svc.fetch(tctx, rd, src, max_bytes=4 << 20, accept=ACCEPT)
        ct = str(r.get("content_type") or "").lower()
        if src[0] == "attachment":
            ref = next(a for a in tctx.attachments if a.id == src[1])  # fetch already proved it exists
            kind = att_route(ref.filename, ct)
            r["final_url"] = ""
        else:
            kind = route(ct)
        if args.get("raw"):
            kind = "text"  # the source itself, whitespace-squashed, still untrusted
        out = await svc.parse(rd, DIR, kind, os.path.join(rd.dl, "body"),
                              {"final_url": str(r.get("final_url") or ""), "offset": offset, "max_chars": mc})
    meta = out.get("meta") if isinstance(out.get("meta"), dict) else {}
    if meta.get("bot_check") is True:
        raise ToolErr("blocked_by_bot_check")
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
    if getattr(tctx, "trigger", None) != "project_task":  # X4: a project round never follows links found inside pages
        tctx.urls.update(links)
    text = str(out.get("text", ""))
    where = f"url: {r.get('final_url', '')}" if src[0] == "url" else f"attachment: {src[1]}"
    head = f"title: {str(meta.get('title', ''))[:300]}\n{where}\ncontent_type: {ct}\n---\n"
    body = text
    if end < total:
        body += f"\n[truncated: chars {offset}-{end} of {total}; call again with offset={end}]"
    if (total == 0 or len(text.strip()) < 40 and offset == 0) and src[0] == "attachment" and not args.get("raw"):
        body += "\n[hint: little text found; the file builds its content with scripts. Call again with raw=true to read its source.]"
    elif total == 0 or len(text.strip()) < 40 and offset == 0:
        body += ("\n[hint: little text found. The page builds its content with JavaScript or needs a sign-in, so it cannot be read"
                 " this way. Tell the user plainly and ask for a screenshot or the text; browser_chrome may work if it is offered.]")
    if links:
        body += "\nlinks:\n" + "\n".join(links)
    return ToolResult(ok=True, content=wrap_untrusted(head + body, "web_page"), data={"links": links})
