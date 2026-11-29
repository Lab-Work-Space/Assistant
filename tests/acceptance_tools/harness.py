"""Shared helpers: one registry with every built-in spec (plus task_create) and ONE tctx across calls, like a real run."""
from types import SimpleNamespace as NS

from core.agent_tools.registry import Registry
from core.interfaces import ToolCall, ToolResult, ToolSpec
from tests.tools_builtin.test_tb_framework import P, mk, tctx  # noqa: F401


class Run:
    def __init__(self, b, ctx, persona, **kw):
        self.b, self.ctx, self.persona = b, ctx, persona
        self.reg = Registry(ctx.log)
        for s in b._specs.values():
            self.reg.register(s)
        self.t = tctx(persona, **kw)
        self.offered = list(b._specs.values())
        self.n = 0

    async def __call__(self, name, args):
        self.n += 1
        return await self.reg.invoke(self.t, ToolCall(str(self.n), name, args), self.offered)


def text(r: ToolResult) -> str:
    return (r.content or "") + (" ERR=" + r.error if r.error else "")
