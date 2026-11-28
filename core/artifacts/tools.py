"""Agent tools of TASK-050 (spec 5.3): artifact_request and skill_use. Both are override-only (never matched by "*")."""
from core.interfaces import ToolSpec

NAME_PATTERN = "^[a-z][a-z0-9]{1,15}$"
REQUEST_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["type", "name", "purpose"], "properties": {
    "type": {"enum": ["skill", "tool", "mcp", "plugin"]},
    "name": {"type": "string", "pattern": NAME_PATTERN},
    "purpose": {"type": "string", "minLength": 10, "maxLength": 1000},
    "update": {"type": "boolean"},
    "needs": {"type": "object", "additionalProperties": False, "properties": {
        "language": {"enum": ["python", "node"]},
        "hosts": {"type": "array", "maxItems": 10, "items": {"type": "string", "maxLength": 253}},
        "secrets": {"type": "array", "maxItems": 5,
                    "items": {"type": "string", "pattern": "^ART_[A-Z0-9]{2,16}_[A-Z0-9_]{1,32}$"}},
        "classes": {"type": "array", "maxItems": 4,
                    "items": {"enum": ["read", "write", "delete_recoverable", "irreversible"]}},
        "notes": {"type": "string", "maxLength": 1000}}}}}
SKILL_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["name"], "properties": {
    "name": {"type": "string", "pattern": NAME_PATTERN}}}


def specs(svc) -> list[ToolSpec]:
    async def request(ctx, a):
        return await svc.request(ctx, a)

    async def skill_use(ctx, a):
        return await svc.skill_use(ctx, a)

    return [
        ToolSpec("artifact_request", "Ask for a new or updated self-built skill, tool, MCP server or plugin. "
                 "A human approves the result before it can run.", REQUEST_SCHEMA, request, timeout_s=30,
                 override_only=True),
        ToolSpec("skill_use", "Read an approved skill (advisory guidance; grants no tools). Use name 'list' to see "
                 "the skills you may use.", SKILL_SCHEMA, skill_use, override_only=True),
    ]
