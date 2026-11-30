"""doc_create (TASK-063, spec docs/specs/2026-11-30-phase3c-roundA-spec.md). Stub: registered and seeded off; the builder replaces the body."""
from core.interfaces import ToolResult
from core.tools_builtin.service import ToolErr

SPEC = {
    "name": "doc_create",
    "description": "Create a .docx, .xlsx, .pptx or .pdf file from structured content and post it to the chat.",
    "parameters": {"type": "object", "additionalProperties": False, "required": ['format'], "properties": {'format': {'type': 'string', 'enum': ['docx', 'xlsx', 'pptx', 'pdf']}}},
    "class": "read",
    "timeout_s": 90,
    "setting": "tools.doc.enabled",
}


async def run(args: dict, env) -> ToolResult:
    raise ToolErr("not_built")
