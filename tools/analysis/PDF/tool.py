"""analysis_pdf (TASK-061 wave 4, spec 3.5.2). Parsing runs in `child.py` (sandboxed, no network, vendored pypdf)."""
import asyncio
import os
import re
import time

from core.agents.untrusted import wrap_untrusted
from core.code.checks import read_under
from core.interfaces import ToolResult
from core.tools_builtin import vision
from core.tools_builtin.service import ToolErr

HERE = os.path.dirname(os.path.abspath(__file__))
MAX_BYTES = 20 << 20
OCR_PROMPT = "Transcribe all text on this scanned page exactly, keep line order."
_OCR_FILE = re.compile(r"^p[0-9]{1,6}\.(jpg|tif|png)$")

SPEC = {
    "name": "analysis_pdf",
    "description": (
        "Read the text of a PDF. Source: one of url (link sent in this chat), attachment (a1..) or workspace plus path. Untrusted text; page_start/page_end select pages. Scanned PDF: ocr=true reads up to 3 page images with the vision model (is paid)."),
    "parameters": {"type": "object", "additionalProperties": False, "properties": {
    "url": {"type": "string", "minLength": 8, "maxLength": 2048},
    "attachment": {"type": "string", "pattern": "^a([1-9]|1[0-9]|20)$"},
    "library": {"type": "string", "pattern": "^F[0-9]{5,9}$"},
    "workspace": {"type": "string", "pattern": "^CT-[A-Z]{2,4}-[0-9]{4,}$"},
    "path": {"type": "string", "minLength": 1, "maxLength": 512},
    "offset": {"type": "integer", "minimum": 0, "maximum": 10000000},
    "max_chars": {"type": "integer", "minimum": 1000, "maximum": 40000},
    "page_start": {"type": "integer", "minimum": 1, "maximum": 100000},
    "page_end": {"type": "integer", "minimum": 1, "maximum": 100000},
    "ocr": {"type": "boolean"},
    }},
    "class": "read",
    "timeout_s": 130,
    "setting": "tools.pdf.enabled",
}


async def run(args: dict, env) -> ToolResult:
    svc, tctx = env.svc, env.tctx
    kind, v = svc.pick_source(args)
    # TASK-098 M-1: a lens run reads a PDF by url only; the host's run row says what a run is, nothing the model sends
    px = getattr(env.app, "projects", None)
    if kind != "url" and px is not None and (r := await px.repo.run(tctx.run_id)) and r["kind"] == "lens":
        raise ToolErr("invalid_source")
    off, cap = args.get("offset", 0), args.get("max_chars", 12000)
    a = args.get("page_start", 1)
    b = args.get("page_end", a + 49)
    if b < a:
        raise ToolErr("invalid_arguments")
    if args.get("ocr"):
        return await _ocr(svc, env, kind, v, a, b)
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
        return ToolResult(ok=True, content=wrap_untrusted(f"pages_total: {out['pages_total']}\nno text layer (scanned PDF?)\n"
                                                   "call again with ocr=true to read page images with the vision model "
                                                   "(is paid, up to 3 pages per call)", "file_text"))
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


_SKIPS = {"unsupported_image", "no_image", "too_large"}


def _ocr_rows(out: dict, a: int, b) -> list[dict]:
    """G2T063-02: child fields reach unwrapped content, so keep only int pages in range and fixed skip tokens."""
    if not isinstance(out.get("pages_total"), int) or isinstance(out.get("pages_total"), bool):
        raise ToolErr("parse_failed")
    if out.get("next_page") is not None and (not isinstance(out["next_page"], int) or isinstance(out["next_page"], bool)):
        out["next_page"] = None
    hi = b if isinstance(b, int) else out["pages_total"]
    rows = []
    for r in out.get("ocr") or []:
        p = r.get("page") if isinstance(r, dict) else None
        if not isinstance(p, int) or isinstance(p, bool) or not a <= p <= hi:
            continue
        if "skip" in r and r["skip"] not in _SKIPS:
            r = {**r, "skip": "unsupported_image"}
        rows.append(r)
    return rows


async def _ocr(svc, env, kind, v, a, b) -> ToolResult:
    """Scanned pages: the child extracts at most OCR_PAGES page images to R/work; each goes through vision.describe (own provider check)."""
    tctx, t0 = env.tctx, time.monotonic()
    pre = await vision.precheck(env.app, tctx)  # before any fetch
    if isinstance(pre, ToolResult):
        return pre
    with svc.rundir(work=True) as rd:
        if kind == "workspace":
            root, rel = await svc.workspace_tree(tctx, v[0]), svc.rel_path(v[1])
        else:
            await svc.fetch(tctx, rd, (kind, v), max_bytes=MAX_BYTES, accept="application/pdf")
            root, rel = rd.dl, "body"
        out = await svc.parse(rd, HERE, "pdf_images", "", {"root": root, "rel": rel, "page_start": a, "page_end": b, "work": rd.work},
                              read=(root,), timeout=30, cpu_s=25, fsize_mb=21)
        rows = _ocr_rows(out, a, b)
        jobs = []
        for r in rows[:3]:
            f = r.get("file")
            data = read_under(rd.work, (f,), (20 << 20) + 1, binary=True) if isinstance(f, str) and _OCR_FILE.fullmatch(f) else None
            if data is not None and len(data) <= 20 << 20:
                jobs.append((r["page"], data))
            else:
                r["skip"] = r.get("skip") or "unsupported_image"
        res = await asyncio.gather(*(vision.describe(env.app, tctx, d, OCR_PROMPT, deadline=t0 + SPEC["timeout_s"] - 5) for _, d in jobs))
    done = dict(zip((p for p, _ in jobs), res))
    lines = [f"pages_total: {out['pages_total']}"]
    for r in rows[:3]:
        p = r["page"]
        if p in done:
            x = done[p]
            lines.append(f"page {p} (OCR):\n{x.content}" if x.ok else f"page {p}: skipped ({x.error})")
        else:
            lines.append(f"page {p}: skipped ({r.get('skip') or 'unsupported_image'})")
    log = getattr(env.app, "log", None)
    if log is not None:  # counts only: never page text or names
        log.write_log("tools", "tools.ocr", pages_scanned=out["pages_total"], pages_ocr=sum(x.ok for x in done.values()),
                      skipped_n=len(rows[:3]) - len(done), ms=int((time.monotonic() - t0) * 1000), error="")
    if not rows:
        lines.append("no textless pages in this range (use ocr=false to read the text layer)")
    if out.get("next_page"):
        lines.append(f"[more pages: call again with ocr=true and page_start={out['next_page']}]")
    return ToolResult(ok=True, content="\n".join(lines), data={"pages_total": out["pages_total"], "pages_ocr": len(done)})
