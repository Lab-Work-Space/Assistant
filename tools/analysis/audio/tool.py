"""analysis_audio (TASK-065, spec docs/specs/2026-11-30-phase3c-roundC-spec.md). Stub: registered and seeded off; the builder replaces the body."""
from core.interfaces import ToolResult
from core.tools_builtin.service import ToolErr

SPEC = {
    "name": "analysis_audio",
    "description": "Transcribe an audio attachment (a1..). Up to 15 minutes. Returns untrusted transcript text; costs model budget.",
    "parameters": {"type": "object", "additionalProperties": False, "required": [], "properties": {'attachment': {'type': 'string', 'pattern': '^a([1-9]|1[0-9]|20)$'}}},
    "class": "read",
    "timeout_s": 130,
    "setting": "tools.audio.enabled",
}


async def run(args: dict, env) -> ToolResult:
    raise ToolErr("not_built")
