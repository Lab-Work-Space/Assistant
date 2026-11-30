"""web_search (TASK-063, spec docs/specs/2026-11-30-phase3c-roundA-spec.md). Stub: registered and seeded off; the builder replaces the body."""
from core.interfaces import ToolResult
from core.tools_builtin.service import ToolErr

SPEC = {
    "name": "web_search",
    "description": "Search the web with Google Search. Returns titles and links as untrusted data; links can then be read with analysis_link.",
    "parameters": {"type": "object", "additionalProperties": False, "required": ['query'], "properties": {'query': {'type': 'string', 'minLength': 2, 'maxLength': 200}, 'max_results': {'type': 'integer', 'minimum': 1, 'maximum': 8}}},
    "class": "read",
    "timeout_s": 40,
    "setting": "tools.search.enabled",
}


async def run(args: dict, env) -> ToolResult:
    raise ToolErr("not_built")
