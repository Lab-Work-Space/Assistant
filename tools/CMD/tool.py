"""STUB (TASK-061 wave 3): manifest only. Wave 4 replaces `run`; the contract is in core/tools_builtin/service.py."""
from core.interfaces import ToolResult

SPEC = {
    "name": "cmd",
    "description": (
        "Run one shell command line in a throw-away sandbox (no secrets, egress to package indexes only). Needs a human approver in the chat. Optional code = a CT-.. tree, readable as $CODE_TREE. Returns exit code, stdout and stderr as untrusted text."),
    "parameters": {"type": "object", "additionalProperties": False, "required": ["command"], "properties": {
    "command": {"type": "string", "minLength": 1, "maxLength": 4000},
    "timeout_s": {"type": "integer", "minimum": 5, "maximum": 120},
    "code": {"type": "string", "pattern": "^CT-[A-Z]{2,4}-[0-9]{4,}$"},
    }},
    "class": "write",
    "timeout_s": 130,
    "setting": "tools.cmd.enabled",
    "needs_human_trigger": True,
}


async def run(args: dict, env) -> ToolResult:
    return ToolResult(ok=False, error="not_built")
