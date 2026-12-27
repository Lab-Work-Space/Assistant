"""doc_create (TASK-063-D; spec docs/specs/2026-11-30-phase3c-roundA-spec.md 8, Gate 1 G063-05/08/09).
Builds a .docx/.xlsx/.pptx (child.py, stdlib via svc.parse) or .pdf (pdf_child.py, fpdf2 + uharfbuzz + Sarabun in .venv-tools) from
structured content and posts it. Host: validate, clean every string (illegal chars, Cf, mask_secrets), post-check the bytes, send_file.
No fpdf2 / uharfbuzz / PIL import here."""
import io
import json
import os
import re
import time
import zipfile
from xml.parsers import expat

from core.config import PROJECT_ROOT
from core.interfaces import ToolResult
from core.tools_builtin import pins, run as trun, service
from core.tools_builtin.service import ToolErr, clean_text

DIR = os.path.dirname(os.path.abspath(__file__))
PDF_CHILD, FONTS_DIR = os.path.join(DIR, "pdf_child.py"), os.path.join(DIR, "fonts")
OWNER_FONTS = "/usr/local/share/fonts/employee"  # angsa.ttf + angsab.ttf (Angsana New), put there by the owner: licensed, never in this repo
FONT_SHA256 = {  # trusted repo data: Google Fonts (ofl/sarabun), SIL OFL 1.1; a test asserts them
    "Sarabun-Regular.ttf": "226d4f368fbc0457990ddef2692679badfd2c1a4e89e5ac4d43c10ba7743b2f1",
    "Sarabun-Bold.ttf": "d38308ca27d067b9a1b79006337c1f9a66c29aa016d96a9d88d3801da7fa83b9",
    "OFL.txt": "b26cae1321380296ba8311b632a397d5eac11b47197f9d0aa0b9310f1531ad60",
}
MAX_OUT, MAX_CHARS = 8 << 20, 300_000
BLOCK_TYPES = ("heading", "paragraph", "bullets", "numbered", "table", "page_break")
SHEET_NAME = re.compile(r"[^\[\]:*?/\\]{1,31}")
FILENAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,59}")
_S = lambda n: {"type": "string", "maxLength": n}  # noqa: E731

SPEC = {
    "name": "doc_create",
    "description": "Create a .docx, .xlsx, .pptx or .pdf file (Thai text supported) from structured content and post it to the chat. "
                   "docx and pdf take `blocks`, pptx takes `slides`, xlsx takes `sheets`. No images, links or formulas.",
    "parameters": {"type": "object", "additionalProperties": False, "required": ["format"], "properties": {
        "format": {"type": "string", "enum": ["docx", "xlsx", "pptx", "pdf"]},
        "filename": {"type": "string", "pattern": "^[A-Za-z0-9][A-Za-z0-9_-]{0,59}$", "default": "document"},
        "title": _S(200),
        "blocks": {"type": "array", "maxItems": 400, "items": {"type": "object", "additionalProperties": False, "required": ["type"], "properties": {
            "type": {"type": "string", "enum": list(BLOCK_TYPES)}, "text": _S(5000), "level": {"type": "integer", "minimum": 1, "maximum": 4},
            "items": {"type": "array", "maxItems": 100, "items": _S(1000)},
            "rows": {"type": "array", "maxItems": 500, "items": {"type": "array", "maxItems": 20, "items": _S(1000)}}, "header": {"type": "boolean"}}}},
        "slides": {"type": "array", "maxItems": 50, "items": {"type": "object", "additionalProperties": False, "properties": {
            "title": _S(200), "bullets": {"type": "array", "maxItems": 12, "items": _S(300)}}}},
        "sheets": {"type": "array", "maxItems": 10, "items": {"type": "object", "additionalProperties": False, "required": ["name", "rows"], "properties": {
            "name": {"type": "string", "pattern": "^[^\\[\\]:*?/\\\\]{1,31}$"}, "header": {"type": "boolean"},
            "rows": {"type": "array", "maxItems": 5000, "items": {"type": "array", "maxItems": 50, "items": _S(1000)}}}}},
    }},
    "class": "read",
    "timeout_s": 90,
    "setting": "tools.doc.enabled",
}


# ---- host pre-pass (spec 8.2): illegal XML chars, Cf except ZWSP/ZWNJ/ZWJ, then mask (file bytes are never masked afterwards)
def clean(s) -> str:
    if not isinstance(s, str):
        raise ToolErr("doc_content_mismatch")
    return clean_text(s)


def _strs(v, n) -> list:
    if not isinstance(v, list) or len(v) > n:
        raise ToolErr("doc_content_mismatch")
    return v


def _doc(args: dict) -> tuple[str, dict]:
    """-> (format, cleaned document). Raises the spec 8.1 tokens."""
    fmt = args.get("format")
    if fmt not in ("docx", "xlsx", "pptx", "pdf"):
        raise ToolErr("doc_content_mismatch")
    need = {"docx": "blocks", "pdf": "blocks", "pptx": "slides", "xlsx": "sheets"}[fmt]
    if set(args) - {"format", "filename", "title", need} or not args.get(need):
        raise ToolErr("doc_content_mismatch")
    doc: dict = {}
    if args.get("title"):
        doc["title"] = clean(args["title"])[:200]
    if fmt in ("docx", "pdf"):
        blocks = []
        for b in _strs(args["blocks"], 400):
            if not isinstance(b, dict) or b.get("type") not in BLOCK_TYPES:
                raise ToolErr("doc_content_mismatch")
            t, o = b["type"], {"type": b["type"]}
            if t in ("heading", "paragraph"):
                o["text"] = clean(b.get("text"))
                if t == "heading":
                    o["level"] = b["level"] if b.get("level") in (1, 2, 3, 4) else 1
            elif t in ("bullets", "numbered"):
                o["items"] = [clean(i) for i in _strs(b.get("items"), 100)]
            elif t == "table":
                o["rows"] = [[clean(c) for c in _strs(r, 20)] for r in _strs(b.get("rows"), 500)]
                if not o["rows"]:  # an empty w:tbl is unreadable in Word
                    raise ToolErr("doc_content_mismatch")
                o["header"] = b.get("header") is True
            blocks.append(o)
        doc["blocks"] = blocks
    elif fmt == "pptx":
        doc["slides"] = [{"title": clean(s.get("title", "")), "bullets": [clean(x) for x in _strs(s.get("bullets", []), 12)]}
                         for s in _strs(args["slides"], 50) if isinstance(s, dict)]
    else:
        sheets, seen = [], set()
        for s in _strs(args["sheets"], 10):
            if not isinstance(s, dict):
                raise ToolErr("doc_content_mismatch")
            n = clean(s.get("name"))
            if not SHEET_NAME.fullmatch(n) or n.strip() == "" or n[0] == "'" or n[-1] == "'" or n.casefold() in seen \
                    or n.casefold() == "history":
                raise ToolErr("doc_bad_sheet_name")  # Excel also refuses a leading or trailing apostrophe and the reserved "History"
            seen.add(n.casefold())
            sheets.append({"name": n, "header": s.get("header") is True, "rows": [[clean(c) for c in _strs(r, 50)] for r in _strs(s.get("rows"), 5000)]})
        doc["sheets"] = sheets
    if _chars(doc) > MAX_CHARS:
        raise ToolErr("doc_too_large")
    return fmt, doc


def _chars(v) -> int:
    if isinstance(v, str):
        return len(v)
    return sum(_chars(x) for x in (v.values() if isinstance(v, dict) else v)) if isinstance(v, (dict, list)) else 0


# ---- host post-check (G063-05): parsed XML, not substrings
def ooxml_members(fmt: str, doc: dict) -> list[str]:
    if fmt == "docx":
        return ["[Content_Types].xml", "_rels/.rels", "word/document.xml", "word/styles.xml", "word/numbering.xml", "word/_rels/document.xml.rels"]
    if fmt == "xlsx":
        return (["[Content_Types].xml", "_rels/.rels", "xl/workbook.xml", "xl/_rels/workbook.xml.rels", "xl/styles.xml"]
                + [f"xl/worksheets/sheet{i}.xml" for i in range(1, len(doc["sheets"]) + 1)])
    m = ["[Content_Types].xml", "_rels/.rels", "ppt/presentation.xml", "ppt/_rels/presentation.xml.rels", "ppt/slideMasters/slideMaster1.xml",
         "ppt/slideMasters/_rels/slideMaster1.xml.rels", "ppt/slideLayouts/slideLayout1.xml", "ppt/slideLayouts/_rels/slideLayout1.xml.rels", "ppt/theme/theme1.xml"]
    for i in range(1, len(doc["slides"]) + 1):
        m += [f"ppt/slides/slide{i}.xml", f"ppt/slides/_rels/slide{i}.xml.rels"]
    return m


BAN_ELEMENTS = {"f", "hyperlink", "fldSimple", "fldChar", "instrText", "altChunk", "pic", "blip", "drawing", "definedName", "externalReference"}
REL_TYPES = {"officeDocument", "styles", "numbering", "worksheet", "slide", "slideMaster", "slideLayout", "theme"}
SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")


def check_ooxml(data: bytes, fmt: str, doc: dict) -> None:
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
        if z.namelist() != ooxml_members(fmt, doc):
            raise ValueError("members")
        for n in z.namelist():
            bad = []

            def start(name, attrs):
                local = name.rsplit(" ", 1)[-1]
                if local in BAN_ELEMENTS or any(k.rsplit(" ", 1)[-1] == "TargetMode" for k in attrs):
                    bad.append(local)
                if local == "Relationship":
                    t = attrs.get("Target", "")
                    if not t or SCHEME.match(t) or t[0] in "/\\" or attrs.get("Type", "").rsplit("/", 1)[-1] not in REL_TYPES:
                        bad.append("rel")
            p = expat.ParserCreate(namespace_separator=" ")
            p.StartElementHandler = start
            p.Parse(z.read(n), True)
            if bad:
                raise ValueError(bad[0])
    except Exception:  # BadZipFile, ExpatError, ValueError: one token
        raise ToolErr("doc_render_failed") from None


PDF_BAN = re.compile(rb"/(URI|JS|JavaScript|Launch|EmbeddedFile|AA|AcroForm|SubmitForm|GoToR|RichMedia)(?=[\s/<>\[\]()%{}])")


def check_pdf(data: bytes) -> None:
    if PDF_BAN.search(data):
        raise ToolErr("doc_render_failed")


# ---- run
def _log(env, **f):
    try:
        env.app.log.write_log("tools", "tools.doc", "ERROR" if f.get("error") else "INFO", **f)
    except Exception:  # logging never breaks a call
        pass


def _env(rd) -> dict:
    return {"PATH": "/usr/bin:/bin", "HOME": rd.home, "TMPDIR": rd.tmp, "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1"}


async def _pdf(rd, doc: dict) -> None:
    from core.sandbox import runtime_reads
    pins.require("fpdf2")
    pins.require("uharfbuzz")
    be = service.get_backend()
    if be is None:
        raise ToolErr("sandbox_unavailable")
    py = os.path.join(str(PROJECT_ROOT), ".venv-tools", "bin", "python")
    own = all(os.path.isfile(os.path.join(OWNER_FONTS, f)) for f in ("angsa.ttf", "angsab.ttf"))
    req = {**doc, "out": os.path.join(rd.work, "out.pdf"), **({"fonts": OWNER_FONTS} if own else {})}
    st = await trun.child(be, rd, "tool.doc.pdf", py, ["-I", "-B", PDF_CHILD], _env(rd), read=runtime_reads(py) + (PDF_CHILD, FONTS_DIR, *([OWNER_FONTS] if own else [])), timeout=60, cpu_s=60,
                          rss_mb=1024, cwd=rd.tmp, fsize_mb=9, nofile=64, cap=8192, stdin=(json.dumps(req) + "\n").encode())
    if st.timed_out or st.memory:
        raise ToolErr("doc_render_failed")
    try:
        if json.loads(st.out.decode("utf-8", "replace").strip().splitlines()[-1]).get("ok") is not True:
            raise ValueError
    except (ValueError, IndexError, AttributeError):
        raise ToolErr("doc_render_failed") from None


async def run(args: dict, env) -> ToolResult:
    return await render_post(env, str(args.get("format")), args, args.get("filename", "document"))


async def render_post(env, fmt: str, args: dict, name) -> ToolResult:
    """Everything after schema validation (G065-08): clean + mask, render, post-check, send_file. Callers other than `run` bypass the
    registry schema, so the 1000-char cell limit is enforced here too."""
    t0, nblocks = time.monotonic(), 0
    try:
        if fmt != args.get("format"):  # G2T065-04: callers pass both; they must agree
            raise ToolErr("doc_content_mismatch")
        fmt, doc = _doc(args)
        nblocks = len(doc.get("blocks") or doc.get("slides") or doc.get("sheets") or [])
        if not isinstance(name, str) or not FILENAME.fullmatch(name):
            raise ToolErr("doc_content_mismatch")
        if any(len(c) > 1000 for s in doc.get("sheets", ()) for r in s["rows"] for c in r):
            raise ToolErr("doc_too_large")
        from core.code.checks import read_under  # late: heavy import chain
        with env.svc.rundir(work=True) as rd:
            if fmt == "pdf":
                await _pdf(rd, doc)
            else:
                await env.svc.parse(rd, DIR, fmt, "", {"doc": doc, "work": rd.work}, read=(), timeout=40, cpu_s=30, fsize_mb=9)
            data = read_under(rd.work, (f"out.{fmt}",), MAX_OUT + 1, binary=True)
        if data is None or not data.startswith(b"%PDF-" if fmt == "pdf" else b"PK\x03\x04"):
            raise ToolErr("doc_render_failed")
        if len(data) > MAX_OUT:
            raise ToolErr("doc_too_large")
        check_pdf(data) if fmt == "pdf" else check_ooxml(data, fmt, doc)
        mid = await env.tctx.sink.send_file(f"{name}.{fmt}", data)
    except ToolErr as e:
        _log(env, format=fmt, blocks_n=nblocks, bytes=0, ms=int((time.monotonic() - t0) * 1000), error=e.token)
        raise
    _log(env, format=fmt, blocks_n=nblocks, bytes=len(data), ms=int((time.monotonic() - t0) * 1000), error=None)
    return ToolResult(ok=True, content=f"posted {name}.{fmt}, {len(data)} bytes", data={"file": f"{name}.{fmt}", "size": len(data), "message_id": mid})
