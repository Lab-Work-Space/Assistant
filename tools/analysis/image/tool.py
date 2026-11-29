"""STUB (TASK-061 wave 3): manifest only. Wave 4 replaces `run`; the contract is in core/tools_builtin/service.py."""
from core.interfaces import ToolResult

SPEC = {
    "name": "analysis_image",
    "description": (
        "Describe an image and transcribe its text. Source: exactly one of url (a link sent in this chat) or attachment (a1.. from the attachment list). Optional question. Returns untrusted text; costs model budget."),
    "parameters": {"type": "object", "additionalProperties": False, "properties": {
    "url": {"type": "string", "minLength": 8, "maxLength": 2048},
    "attachment": {"type": "string", "pattern": "^a([1-9]|1[0-9]|20)$"},
    "question": {"type": "string", "maxLength": 500},
    }},
    "class": "read",
    "timeout_s": 75,
    "setting": "tools.image.enabled",
}


async def run(args: dict, env) -> ToolResult:
    return ToolResult(ok=False, error="not_built")
