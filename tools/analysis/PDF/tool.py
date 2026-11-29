"""analysis_pdf (TASK-061 wave 4, spec 3.5.2). Parsing runs in `child.py` (sandboxed, no network, vendored pypdf)."""
import os

from core.agents.untrusted import wrap_untrusted
from core.interfaces import ToolResult
from core.tools_builtin.service import ToolErr

HERE = os.path.dirname(os.path.abspath(__file__))
MAX_BYTES = 20 << 20

SPEC = {
    "name": "analysis_pdf",
    "description": (
        "Read the text of a PDF. Source: exactly one of url (a link sent in this chat), attachment (a1.. from the attachment list) or workspace plus path (a code-task tree). Returns untrusted text; page_start and page_end select pages."),
    "parameters": {"type": "object", "additionalProperties": False, "properties": {
    "url": {"type": "string", "minLength": 8, "maxLength": 2048},
    "attachment": {"type": "string", "pattern": "^a([1-9]|1[0-9]|20)$"},
    "workspace": {"type": "string", "pattern": "^CT-[A-Z]{2,4}-[0-9]{4,}$"},
    "path": {"type": "string", "minLength": 1, "maxLength": 512},
    "offset": {"type": "integer", "minimum": 0, "maximum": 10000000},
    "max_chars": {"type": "integer", "minimum": 1000, "maximum": 40000},
    "page_start": {"type": "integer", "minimum": 1, "maximum": 100000},
    "page_end": {"type": "integer", "minimum": 1, "maximum": 100000},
    }},
    "class": "read",
    "timeout_s": 75,
    "setting": "tools.pdf.enabled",
}


async def run(args: dict, env) -> ToolResult:
    svc, tctx = env.svc, env.tctx
    kind, v = svc.pick_source(args)
    off, cap = args.get("offset", 0), args.get("max_chars", 12000)
    a = args.get("page_start", 1)
    b = args.get("page_end", a + 49)
    if b < a:
        raise ToolErr("invalid_arguments")
    with svc.rundir() as rd:
        if kind == "workspace":
            wt = await svc.workspace_tree(tctx, v[0])
            root, rel = wt, svc.rel_path(v[1])
        else:
            await svc.fetch(tctx, rd, (kind, v), max_bytes=MAX_BYTES, accept="application/pdf")
            root, rel = rd.dl, "body"
        out = await svc.parse(rd, HERE, "pdf", "", {"root": root, "rel": rel, "page_start": a, "page_end": b, "want": off + cap + 1},
                              read=(root,), timeout=65, cpu_s=60)
    text = out.get("text", "")
    if not text.strip():
        return ToolResult(ok=True, content=wrap_untrusted(f"pages_total: {out['pages_total']}\nno text layer (scanned PDF?)", "file_text"))
    head = f"pages: {out['page_from']}-{out['last_page']} of {out['pages_total']}"
    if out.get("title"):
        head += f"\ntitle: {out['title']}"
    body = text[off:off + cap]
    tail = ""
    if len(text) > off + cap:
        tail = f"\n[truncated: chars {off}-{off + cap}; call again with offset={off + cap}]"
    elif out["last_page"] < min(out["pages_total"], b):
        tail = f"\n[more pages: call again with page_start={out['last_page'] + 1}]"
    elif out["last_page"] < out["pages_total"] and b - a + 1 >= 50:
        tail = f"\n[more pages: call again with page_start={out['last_page'] + 1}]"
    return ToolResult(ok=True, content=wrap_untrusted(f"{head}\n---\n{body}{tail}", "file_text"),
                      data={"pages_total": out["pages_total"], "pages_read": out["pages_read"]})
