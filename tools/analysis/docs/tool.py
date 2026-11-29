"""analysis_docs (TASK-061 wave 4, spec 3.5.3). Sniff routing and parsing run in `child.py` (sandboxed, stdlib only)."""
import os

from core.agents.untrusted import wrap_untrusted
from core.interfaces import ToolResult

HERE = os.path.dirname(os.path.abspath(__file__))
MAX_BYTES = 20 << 20

SPEC = {
    "name": "analysis_docs",
    "description": (
        "Read a Word, Excel, PowerPoint, OpenDocument or plain-text file. Source: exactly one of url (a link sent in this chat), attachment (a1.. from the attachment list) or workspace plus path (a code-task tree). Returns untrusted text."),
    "parameters": {"type": "object", "additionalProperties": False, "properties": {
    "url": {"type": "string", "minLength": 8, "maxLength": 2048},
    "attachment": {"type": "string", "pattern": "^a([1-9]|1[0-9]|20)$"},
    "workspace": {"type": "string", "pattern": "^CT-[A-Z]{2,4}-[0-9]{4,}$"},
    "path": {"type": "string", "minLength": 1, "maxLength": 512},
    "offset": {"type": "integer", "minimum": 0, "maximum": 10000000},
    "max_chars": {"type": "integer", "minimum": 1000, "maximum": 40000},
    }},
    "class": "read",
    "timeout_s": 60,
    "setting": "tools.docs.enabled",
}


async def run(args: dict, env) -> ToolResult:
    svc, tctx = env.svc, env.tctx
    kind, v = svc.pick_source(args)
    off, cap = args.get("offset", 0), args.get("max_chars", 12000)
    with svc.rundir() as rd:
        if kind == "workspace":
            root, rel = await svc.workspace_tree(tctx, v[0]), svc.rel_path(v[1])
        else:
            await svc.fetch(tctx, rd, (kind, v), max_bytes=MAX_BYTES)
            root, rel = rd.dl, "body"
        out = await svc.parse(rd, HERE, "docs", "", {"root": root, "rel": rel, "want": off + cap + 1}, read=(root,), timeout=50,
                              cpu_s=45)
    text = out.get("text", "")
    body = text[off:off + cap]
    tail = f"\n[truncated: chars {off}-{off + cap}; call again with offset={off + cap}]" if len(text) > off + cap else ""
    if not body.strip():
        tail = "\n[no text found]"
    return ToolResult(ok=True, content=wrap_untrusted(f"format: {out['format']}\n---\n{body}{tail}", "file_text"))
