"""RT-A-02 residual: /setting set must check the value it stores (after the 256-char cut), not the raw one."""
from core.discord import commands as K
from tests.test_discord_commands import w  # noqa: F401
from tests.test_growth_commands import ok


async def _f(v):
    return v


async def test_long_on_value_cannot_bypass_owner_check(w):
    w.pol.is_founder = lambda a: _f(False)
    i = ok(w)  # approver, not Founder
    await K.setting_set(w.app, i, "growth.self_grow.enabled", "on" + " " * 254 + "x")  # 257 chars; stored cut is "on" + spaces
    assert await w.app.ctx.settings.get("growth.self_grow.enabled") == "off"
    assert [f["reason"] for m, f in w.log.rows if m == "settings.denied"] == ["not_owner"]
