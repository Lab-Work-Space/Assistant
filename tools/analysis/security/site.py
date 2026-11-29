"""security_site: STUB (TASK-062-F). The real body lands with its own task; no heavy imports at module level (F-R2)."""
from core.interfaces import ToolResult

SPEC = {
    "name": 'security_site',
    "description": 'Check the public security posture of an allowlisted company domain (DNS, TLS, headers). Source rule: owner allowlist only. Result is untrusted data.',
    "parameters": {'type': 'object', 'additionalProperties': False, 'required': ['domain'], 'properties': {'domain': {'type': 'string', 'pattern': '^(?=.{4,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\\.)+[a-z]{2,63}$'}, 'max_chars': {'type': 'integer', 'minimum': 1000, 'maximum': 40000}}},
    "class": 'read',
    "timeout_s": 120,
    "setting": 'tools.security_site.enabled',
}


async def run(args: dict, env) -> ToolResult:
    return ToolResult(ok=False, error="not_built")
