"""G2T087-01: `+x` after `-x` restores a tool the base persona already had, even when x is not grantable."""
from tests.test_persona_settings import OWNER, mk


async def test_plus_restores_base_tool_that_is_not_grantable(db):
    sv, ctx, _ = await mk(db)
    reg = ctx.personas
    assert "approval_request" in {s.name for s in ctx.tools.for_agent(reg.get("kawin"))}
    await sv.persona_set("kawin", "tools", "-approval_request", OWNER)
    assert "approval_request" not in {s.name for s in ctx.tools.for_agent(reg.get("kawin"))}
    r = await sv.persona_set("kawin", "tools", "+approval_request", OWNER)
    p = reg.get("kawin")
    assert r[1] == "+approval_request" and p.deny == () and "approval_request" in p.tools
    assert "approval_request" in {s.name for s in ctx.tools.for_agent(p)}
    assert "approval_request" not in sv.ctx.tools.grantable()  # still not grantable to a persona that never had it
    assert await _code(sv.persona_set("bank", "tools", "+approval_request", OWNER)) == "tool_not_grantable"  # not denied, so it is a grant request


async def test_plus_does_not_grant_a_non_base_tool(db):
    sv, ctx, _ = await mk(db)
    await sv.persona_set("bank", "tools", "-approval_request", OWNER)
    await sv.persona_set("bank", "tools", "+approval_request", OWNER)
    assert "approval_request" in ctx.personas.get("bank").tools
    assert await _code(sv.persona_set("fon", "tools", "+approval_decide", OWNER)) == "tool_not_persona"


async def _code(coro):
    from core.growth import GrowthError
    try:
        await coro
    except GrowthError as e:
        return e.code
