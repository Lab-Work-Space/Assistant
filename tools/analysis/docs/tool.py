"""analysis_docs (TASK-061 wave 4, spec 3.5.3). Sniff routing and parsing run in `child.py` (sandboxed, stdlib only)."""
import os
import time

from core.agents.untrusted import wrap_untrusted
from core.code.checks import read_under
from core.interfaces import ToolResult
from core.tools_builtin import vision
from core.tools_builtin.service import ToolErr

HERE = os.path.dirname(os.path.abspath(__file__))
MAX_BYTES = 20 << 20
MEDIA_CAP = 20 << 20

SPEC = {
    "name": "analysis_docs",
    "description": (
        "Read a Word, Excel, PowerPoint, OpenDocument or plain-text file. Source: one of url (link sent in this chat), attachment (a1..) or workspace plus path. Untrusted text. media=list lists embedded pictures; media=m<i> describes one with the vision model (is paid)."),
    "parameters": {"type": "object", "additionalProperties": False, "properties": {
    "url": {"type": "string", "minLength": 8, "maxLength": 2048},
    "attachment": {"type": "string", "pattern": "^a([1-9]|1[0-9]|20)$"},
    "library": {"type": "string", "pattern": "^F[0-9]{5,9}$"},
    "workspace": {"type": "string", "pattern": "^CT-[A-Z]{2,4}-[0-9]{4,}$"},
    "path": {"type": "string", "minLength": 1, "maxLength": 512},
    "offset": {"type": "integer", "minimum": 0, "maximum": 10000000},
    "max_chars": {"type": "integer", "minimum": 1000, "maximum": 40000},
    "media": {"type": "string", "pattern": "^(list|m[1-9][0-9]{0,2})$"},
    "question": {"type": "string", "maxLength": 500},
    }},
    "class": "read",
    "timeout_s": 130,
    "setting": "tools.docs.enabled",
}


async def run(args: dict, env) -> ToolResult:
    svc, tctx = env.svc, env.tctx
    kind, v = svc.pick_source(args)
    off, cap = args.get("offset", 0), args.get("max_chars", 12000)
    if args.get("media"):
        return await _media(svc, env, kind, v, args["media"], args.get("question", ""))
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


def _log(env, action, count, nbytes, error=""):
    log = getattr(env.app, "log", None)
    if log is not None:  # never member names
        log.write_log("tools", "tools.docs_media", "ERROR" if error else "INFO", action=action, count=count, bytes=nbytes, error=error)


async def _media(svc, env, kind, v, media, question) -> ToolResult:
    t0 = time.monotonic()
    tctx, get = env.tctx, media != "list"
    if get:  # provider refusals come before any fetch
        pre = await vision.precheck(env.app, tctx)
        if isinstance(pre, ToolResult):
            return pre
    err = ""
    try:
        with svc.rundir(work=get) as rd:
            if kind == "workspace":
                root, rel = await svc.workspace_tree(tctx, v[0]), svc.rel_path(v[1])
            else:
                await svc.fetch(tctx, rd, (kind, v), max_bytes=MAX_BYTES)
                root, rel = rd.dl, "body"
            ex = {"root": root, "rel": rel, **({"index": int(media[1:]), "work": rd.work} if get else {})}
            out = await svc.parse(rd, HERE, "media_get" if get else "media_list", "", ex, read=(root,), timeout=40, cpu_s=30,
                                  fsize_mb=21 if get else None)
            if not get:
                _log(env, "list", out.get("count", 0), 0)
                return ToolResult(ok=True, content=wrap_untrusted(out["text"], "file_text"))
            data = read_under(rd.work, (out["file"],), MEDIA_CAP + 1, binary=True) if out.get("file") == "media.bin" else None
        if data is None or len(data) > MEDIA_CAP:
            err = "parse_failed"
            raise ToolErr(err)
        r = await vision.describe(env.app, tctx, data, question, deadline=t0 + SPEC["timeout_s"] - 5)  # EMF/WMF/SVG have no decoder: image_type
        err = r.error or ""
        _log(env, "get", 1, len(data), err)
        return r
    except ToolErr as e:
        _log(env, "get" if get else "list", 0, 0, e.token)
        raise
