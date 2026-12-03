"""data_analyze (TASK-065, spec docs/specs/2026-11-30-phase3c-roundC-spec.md 6, Gate 1 G065-04/05/07/08). Parse and ops run in `child.py`
(sandboxed, stdlib only, no code execution). Export goes through doc_create's `render_post`; no second OOXML writer."""
import json
import os
import time

from core.agents.untrusted import wrap_untrusted
from core.code.checks import read_under
from core.interfaces import ToolResult
from core.tools_builtin.service import ToolErr

HERE = os.path.dirname(os.path.abspath(__file__))
DOCS_DIR = os.path.join(os.path.dirname(HERE), "docs")
MAX_BYTES = 20 << 20
EXPORT_CAP = 4 << 20

COL = {"type": "string", "minLength": 1, "maxLength": 200}
FN = {"type": "string", "enum": ["sum", "mean", "median", "min", "max", "count"]}
DP = {"type": "string", "enum": ["day", "week", "month", "quarter", "year"]}
OP = {"type": "object", "additionalProperties": False, "required": ["op"], "properties": {
    "op": {"type": "string", "enum": ["select", "filter", "group_by", "sort", "top_n", "pivot", "describe"]},
    "columns": {"type": "array", "minItems": 1, "maxItems": 50, "items": COL},
    "keys": {"type": "array", "minItems": 1, "maxItems": 5, "items": {"type": "object", "additionalProperties": False,
             "required": ["column"], "properties": {"column": COL, "date_part": DP}}},
    "column": COL, "index": COL, "pivot_column": COL, "fn": FN,
    "cmp": {"type": "string", "enum": ["eq", "ne", "lt", "le", "gt", "ge", "contains", "starts_with", "empty", "not_empty", "in", "date_eq", "date_before", "date_after", "date_between"]},
    "value": {"type": ["string", "number"]},
    "values": {"type": "array", "maxItems": 100, "items": {"type": ["string", "number"]}},
    "aggs": {"type": "array", "minItems": 1, "maxItems": 10, "items": {"type": "object", "additionalProperties": False,
             "required": ["fn"], "properties": {"fn": FN, "column": COL}}},
    "by": {"type": "array", "minItems": 1, "maxItems": 5, "items": {"type": "object", "additionalProperties": False,
           "required": ["column"], "properties": {"column": COL, "desc": {"type": "boolean"}}}},
    "n": {"type": "integer", "minimum": 1, "maximum": 1000}}}

SPEC = {
    "name": "data_analyze",
    "description": (
        "Analyse a CSV, TSV or Excel file (attachment or workspace+path) with ops: select, filter (incl. date compares), group_by "
        "(sum/mean/median/min/max/count; date_part day/week/month/quarter/year), sort, top_n, pivot, describe. Exact decimals, Thai text, "
        "Buddhist-year dates. Table; export=xlsx."),
    "parameters": {"type": "object", "additionalProperties": False, "properties": {
        "attachment": {"type": "string", "pattern": "^a([1-9]|1[0-9]|20)$"},
        "library": {"type": "string", "pattern": "^F[0-9]{5,9}$"},
        "workspace": {"type": "string", "pattern": "^CT-[A-Z]{2,4}-[0-9]{4,}$"},
        "path": {"type": "string", "minLength": 1, "maxLength": 512},
        "sheet": {"type": "string", "minLength": 1, "maxLength": 100},
        "header_row": {"type": "integer", "minimum": 1, "maximum": 50},
        "ops": {"type": "array", "maxItems": 20, "items": OP},
        "max_rows_out": {"type": "integer", "minimum": 1, "maximum": 200},
        "export": {"type": "string", "enum": ["xlsx"]},
        "filename": {"type": "string", "pattern": "^[A-Za-z0-9][A-Za-z0-9_-]{0,59}$"},
    }},
    "class": "read",
    "timeout_s": 120,
    "setting": "tools.data.enabled",
}


def _log(env, ms, error="", **f):
    log = getattr(env.app, "log", None)
    if log is not None:  # counts and tokens only: never cell values, column names or filenames
        log.write_log("tools", "tools.data", "ERROR" if error else "INFO", ms=ms, error=error, **f)


async def run(args: dict, env) -> ToolResult:
    t0, svc, tctx = time.monotonic(), env.svc, env.tctx
    f, exp = {"fmt": "", "rows": 0, "cols": 0, "ops_n": len(args.get("ops") or []), "out_rows": 0, "export": bool(args.get("export"))}, args.get("export")
    ms = lambda: int((time.monotonic() - t0) * 1000)  # noqa: E731
    try:
        kind, v = svc.pick_source(args)
        if args.get("url") is not None or kind == "url":
            raise ToolErr("invalid_source")
        dc = svc.tools.get("doc_create") if exp else None
        if exp and (dc is None or not svc.allowed(tctx.agent, "doc_create") or not await svc.ctx.settings.tool_enabled("tools.doc.enabled")):
            raise ToolErr("export_unavailable")
        with svc.rundir(work=bool(exp)) as rd:
            if kind == "workspace":
                root, rel = await svc.workspace_tree(tctx, v[0]), svc.rel_path(v[1])
            else:
                await svc.fetch(tctx, rd, (kind, v), max_bytes=MAX_BYTES)
                root, rel = rd.dl, "body"
            ex = {"root": root, "rel": rel, "sheet": args.get("sheet"), "header_row": args.get("header_row"), "ops": args.get("ops") or [],
                  "max_rows_out": args.get("max_rows_out"), "export": bool(exp), "work": rd.work}
            out = await svc.parse(rd, HERE, "data", "", ex, read=(root, DOCS_DIR), timeout=50, cpu_s=45, fsize_mb=4 if exp else None)
            raw = read_under(rd.work, ("export.json",), EXPORT_CAP + 1, binary=True) if exp and not out.get("fail") else None
        if out.get("fail"):
            _log(env, ms(), out["fail"], **f)
            return ToolResult(ok=False, error=out["fail"], content=wrap_untrusted("columns:\n" + out.get("names", ""), "table_data"))
        f.update(fmt=out.get("fmt", ""), rows=out.get("rows", 0), cols=out.get("cols", 0), out_rows=out.get("out_rows", 0))
        content, data = wrap_untrusted(out["text"], "table_data"), {}
        if exp:
            try:
                t = json.loads(raw or b"")
                sheets = [{"name": "data", "header": True, "rows": [t["header"]] + t["rows"]}]
            except (ValueError, KeyError, TypeError):
                raise ToolErr("parse_failed") from None
            r = await dc[1].render_post(env, "xlsx", {"format": "xlsx", "sheets": sheets}, args.get("filename", "data_analysis"))
            content, data = content + "\n" + r.content, r.data
    except ToolErr as e:
        _log(env, ms(), e.token, **f)
        raise
    _log(env, ms(), **f)
    return ToolResult(ok=True, content=content, data=data)
