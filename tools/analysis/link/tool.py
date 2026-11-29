"""STUB (TASK-061 wave 3): manifest only. Wave 4 replaces `run`; the contract is in core/tools_builtin/service.py."""
from core.interfaces import ToolResult

SPEC = {
    "name": "analysis_link",
    "description": (
        "Read a web page whose link was sent in this conversation. Returns its text as untrusted data. Only http/https links that appear in the chat can be opened. For PDFs, Office files or images use analysis_pdf, analysis_docs or analysis_image."),
    "parameters": {"type": "object", "additionalProperties": False, "required": ["url"], "properties": {
    "url": {"type": "string", "minLength": 8, "maxLength": 2048},
    "offset": {"type": "integer", "minimum": 0, "maximum": 10000000},
    "max_chars": {"type": "integer", "minimum": 1000, "maximum": 40000},
    }},
    "class": "read",
    "timeout_s": 60,
    "setting": "tools.link.enabled",
}


async def run(args: dict, env) -> ToolResult:
    return ToolResult(ok=False, error="not_built")
