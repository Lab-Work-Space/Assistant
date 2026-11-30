"""calc (TASK-063, spec docs/specs/2026-11-30-phase3c-roundA-spec.md). Stub: registered and seeded off; the builder replaces the body."""
from core.interfaces import ToolResult
from core.tools_builtin.service import ToolErr

SPEC = {
    "name": "calc",
    "description": "Exact decimal arithmetic and Thai business formulas (VAT, withholding tax, discounts, compound interest).",
    "parameters": {"type": "object", "additionalProperties": False, "required": ['op'], "properties": {'op': {'type': 'string', 'enum': ['eval', 'vat_add', 'vat_remove', 'wht', 'discount', 'compound']}, 'expr': {'type': 'string', 'maxLength': 500}}},
    "class": "read",
    "timeout_s": 5,
    "setting": "tools.calc.enabled",
}


async def run(args: dict, env) -> ToolResult:
    raise ToolErr("not_built")
