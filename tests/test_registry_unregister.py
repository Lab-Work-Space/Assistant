"""TASK-050 T0: Registry.unregister."""
from core.agent_tools.registry import Registry
from core.interfaces import ToolSpec


async def _h(ctx, a):
    raise AssertionError("not reached")


def spec(name="zz_tool"):
    return ToolSpec(name=name, description="d", parameters={"type": "object", "additionalProperties": False}, handler=_h)


def test_unregister_removes_and_allows_reregister():
    r = Registry(log=None)
    s = spec()
    r.register(s)
    r.unregister("zz_tool")
    assert "zz_tool" not in r._tools and "zz_tool" not in r._validators
    r.unregister("zz_tool")  # idempotent
    r.register(spec())


async def test_inflight_spec_is_not_allowed_after_unregister():
    class L:
        def write_log(self, *a, **k): pass
    r = Registry(L())
    s = spec()
    r.register(s)
    r.unregister("zz_tool")
    from core.interfaces import ToolCall
    res = await r._invoke(None, ToolCall(id="1", name="zz_tool", arguments={}), s)
    assert not res.ok and res.error == "tool_not_allowed"
