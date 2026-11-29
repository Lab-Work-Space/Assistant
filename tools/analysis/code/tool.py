"""STUB (TASK-061 wave 3): manifest only. Wave 4 replaces `run`; the contract is in core/tools_builtin/service.py."""
from core.interfaces import ToolResult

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
    return ToolResult(ok=False, error="not_built")
