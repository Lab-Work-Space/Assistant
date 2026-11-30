"""screen_capture (TASK-065, spec docs/specs/2026-11-30-phase3c-roundC-spec.md). Stub: registered and seeded off; the builder replaces the body."""
from core.interfaces import ToolResult
from core.tools_builtin.service import ToolErr

SPEC = {
    "name": "screen_capture",
    "description": "Owner only: request a screenshot of the bot's Mac screen. Files an HQ approval card; nothing is captured until the owner approves.",
    "parameters": {"type": "object", "additionalProperties": False, "required": [], "properties": {'display': {'type': 'integer', 'minimum': 1, 'maximum': 4}}},
    "class": "read",
    "timeout_s": 15,
    "setting": "tools.screen.enabled",
}


async def run(args: dict, env) -> ToolResult:
    raise ToolErr("not_built")
