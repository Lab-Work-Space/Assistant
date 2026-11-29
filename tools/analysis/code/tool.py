"""analysis_code (TASK-061, spec 3.5.5): read-only code browsing. Workspace mode runs child.py over a parked <CODE>.wt;
GitHub mode goes through the MCP gateway read tools as the persona (never call_for)."""
import os

from core.agents.untrusted import wrap_untrusted
from core.interfaces import ToolResult
from core.mcp.policy import ID_KINDS
from core.tools_builtin.service import ToolErr

SPEC = {
    "name": "analysis_code",
    "description": (
        "Browse code: action tree, read or search. Source: exactly one of workspace (a code-task tree, CT-..) or repo (owner/name on GitHub, heads only). Returns untrusted file text."),
    "parameters": {"type": "object", "additionalProperties": False, "required": ["action"], "properties": {
    "workspace": {"type": "string", "pattern": "^CT-[A-Z]{2,4}-[0-9]{4,}$"},
    "path": {"type": "string", "minLength": 1, "maxLength": 512},
    "max_chars": {"type": "integer", "minimum": 1000, "maximum": 40000},
    "action": {"enum": ["tree", "read", "search"]},
    "repo": {"type": "string", "pattern": "^[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}$"},
    "query": {"type": "string", "minLength": 2, "maxLength": 200},
    "start_line": {"type": "integer", "minimum": 1, "maximum": 10000000},
    "ref": {"type": "string", "minLength": 1, "maxLength": 255},
    }},
    "class": "read",
    "timeout_s": 30,
    "setting": "tools.code.enabled",
    "sandbox": False,
}


async def run(args: dict, env) -> ToolResult:
    ws, repo, act = args.get("workspace"), args.get("repo"), args["action"]
    if (ws is None) == (repo is None):
        raise ToolErr("invalid_source")
    path, q, cap = args.get("path"), args.get("query"), args.get("max_chars", 20000)
    if path is not None:
        env.svc.rel_path(path)
    if (act == "read" and path is None) or (act == "search" and q is None):
        raise ToolErr("invalid_arguments")
    if repo is not None:
        text = await _github(args, env, repo, act, path, q)
    else:
        wt = await env.svc.workspace_tree(env.tctx, ws)
        with env.svc.rundir() as rd:
            out = await env.svc.parse(rd, os.path.dirname(os.path.abspath(__file__)), act, path or "",
                                      {"root": wt, "query": q, "start_line": args.get("start_line", 1), "max_chars": cap},
                                      read=(wt,), timeout=20)
        text = str(out.get("text", ""))
    if act == "tree" and args.get("start_line", 1) > 1:  # start_line is the 1-based first entry for tree
        text = "\n".join(text.split("\n")[args["start_line"] - 1:])
    if act != "read" and len(text) > cap:  # cut at a line boundary, never mid-line
        kept = text[:cap].rsplit("\n", 1)[0] if "\n" in text[:cap] else ""
        nxt = f" next start_line={args.get('start_line', 1) + kept.count(chr(10)) + 1}" if act == "tree" and kept else ""
        text = kept + f"\n[truncated at max_chars{nxt}]"
    return ToolResult(ok=True, content=wrap_untrusted(text[:cap + 80], "code_file"), data={"tainted": True})


async def _github(args, env, repo, act, path, q) -> str:
    owner, name = repo.split("/", 1)
    if not (ID_KINDS["gh_owner"](owner) and ID_KINDS["gh_repo"](name)):
        raise ToolErr("invalid_arguments")
    mcp = getattr(env.app, "mcp", None)
    if mcp is None:
        raise ToolErr("not_configured")
    if act == "search":
        if any(c in q for c in ":\"'`"):  # G061-11: no qualifier or quote may reach the search string
            raise ToolErr("invalid_arguments")
        tool, a = "search_code", {"query": f"{q} repo:{owner}/{name}"}
    else:
        tool, a = "get_file_contents", {"owner": owner, "repo": name, "path": path or "", **({"ref": args["ref"]} if "ref" in args else {})}
    r = await mcp.handle(env.tctx, "github", tool, a)
    if not r.ok:
        raise ToolErr(r.error or "mcp_refused")
    return r.content
