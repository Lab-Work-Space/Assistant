"""discord_music: STUB (TASK-062-F). The real body lands with its own task; no heavy imports at module level (F-R2)."""
from core.interfaces import ToolResult

SPEC = {
    "name": 'discord_music',
    "description": 'Play audio in the voice channel the requester is in, or skip, stop, list the queue or list local files. Source rule: a chat link, an attachment or a file in the music folder.',
    "parameters": {'type': 'object', 'additionalProperties': False, 'required': ['action'], 'properties': {'action': {'type': 'string', 'enum': ['play', 'skip', 'stop', 'queue', 'list_files']}, 'url': {'type': 'string', 'minLength': 8, 'maxLength': 2048}, 'attachment': {'type': 'string', 'pattern': '^a([1-9]|1[0-9]|20)$'}, 'file': {'type': 'string', 'minLength': 1, 'maxLength': 256}}},
    "class": 'read',
    "timeout_s": 30,
    "setting": 'tools.music.enabled',
    "slots": 2,
}


async def run(args: dict, env) -> ToolResult:
    return ToolResult(ok=False, error="not_built")
