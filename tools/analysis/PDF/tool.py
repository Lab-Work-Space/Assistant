"""STUB (TASK-061 wave 3): manifest only. Wave 4 replaces `run`; the contract is in core/tools_builtin/service.py."""
from core.interfaces import ToolResult

SPEC = {
    "name": "analysis_pdf",
    "description": (
        "Read the text of a PDF. Source: exactly one of url (a link sent in this chat), attachment (a1.. from the attachment list) or workspace plus path (a code-task tree). Returns untrusted text; page_start and page_end select pages."),
    "parameters": {"type": "object", "additionalProperties": False, "properties": {
    "url": {"type": "string", "minLength": 8, "maxLength": 2048},
    "attachment": {"type": "string", "pattern": "^a([1-9]|1[0-9]|20)$"},
    "workspace": {"type": "string", "pattern": "^CT-[A-Z]{2,4}-[0-9]{4,}$"},
    "path": {"type": "string", "minLength": 1, "maxLength": 512},
    "offset": {"type": "integer", "minimum": 0, "maximum": 10000000},
    "max_chars": {"type": "integer", "minimum": 1000, "maximum": 40000},
    "page_start": {"type": "integer", "minimum": 1, "maximum": 100000},
    "page_end": {"type": "integer", "minimum": 1, "maximum": 100000},
    }},
    "class": "read",
    "timeout_s": 75,
    "setting": "tools.pdf.enabled",
}


async def run(args: dict, env) -> ToolResult:
    return ToolResult(ok=False, error="not_built")
