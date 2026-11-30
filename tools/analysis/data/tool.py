"""data_analyze (TASK-065, spec docs/specs/2026-11-30-phase3c-roundC-spec.md). Stub: registered and seeded off; the builder replaces the body."""
from core.interfaces import ToolResult
from core.tools_builtin.service import ToolErr

SPEC = {
    "name": "data_analyze",
    "description": "Analyse a CSV, TSV or Excel file with a list of ops. Exact decimals; Thai text. Returns a text table.",
    "parameters": {"type": "object", "additionalProperties": False, "required": [], "properties": {'attachment': {'type': 'string', 'pattern': '^a([1-9]|1[0-9]|20)$'}}},
    "class": "read",
    "timeout_s": 120,
    "setting": "tools.data.enabled",
}


async def run(args: dict, env) -> ToolResult:
    raise ToolErr("not_built")
